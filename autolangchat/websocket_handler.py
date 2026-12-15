"""WebSocket handler for real-time chat communication"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import uuid
import weakref
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Dict, List, NamedTuple, Optional, Set, Tuple

import httpx
from fastapi import WebSocket, WebSocketDisconnect
from pydantic import ValidationError

from .artifacts import ArtifactError, ArtifactStore
from .auth_handler import AuthenticationHandler, AuthType, Credentials, can_refresh
from .config import ChatConfig
from .conversation_titler import generate_conversation_title
from .db import (
    AuthenticatedUserAuthorizer,
    BaseConversationStore,
    BaseFeedbackStore,
    BaseKBStore,
    BaseTokenUsageStore,
    BaseUserSettingsStore,
    FeedbackAuthorizer,
)
from .exceptions import (
    ConversationNotFoundError,
    FeedbackError,
    InvalidStatusTransitionError,
    ModelInvocationError,
    SessionError,
    UnauthorizedFeedbackError,
    WebSocketError,
)
from .graph.nodes.llm_call import _generate_message_preview
from .graph.tools.manager import AuthInfo, ToolManager
from .history import ends_mid_tool_loop, format_history_messages, has_recent_tool_loop, with_final_usage
from .message_preprocessor import is_artifact_marker_entry
from .models import FeedbackEntry, Rating
from .providers import ChatModelParams, capabilities_for, get_provider_registry
from .providers.selection import (
    is_local_inference,
    model_unavailable_reason,
    provider_of,
    provider_unavailable_reason,
)
from .session_manager import ChatSession, ChatSessionManager
from .skills.service import SKILLS_UNAVAILABLE, SkillLoadError
from .skills.slash import (
    TOOLS_UNSUPPORTED,
    DirectSkillLoad,
    SlashCommand,
    SlashCommandError,
    is_literal_slash,
    load_slash_command,
    parse_slash_command,
)
from .usage import UsageLedger, persist_turn_usage, summarize_usage
from .usage.ledger import model_ref_for

if TYPE_CHECKING:
    from .sso.sso_session_store import SSOSessionStore

logger = logging.getLogger(__name__)


class _PendingTurnUsage(NamedTuple):
    """A turn's ledger plus what is needed to finalize it after the response."""

    ledger: UsageLedger
    session_id: str
    user_id: Optional[str]
    model_id: str
    chat_config: ChatConfig
    # Conversation whose checkpointed assistant message carries the pending usage.
    conversation_id: Optional[str] = None


# Upper bound on conversation_list's ``limit`` — mirrors the REST
# GET /chat/conversations endpoint's ``Query(50, ge=1, le=200)`` cap, so a
# client can't force a huge single-response allocation/serialization via
# the WebSocket path when the same guard already exists over REST.
_CONVERSATION_LIST_MAX_LIMIT = 200

# Upper bound on conversation_delete_bulk's ``conversation_ids`` — the ids
# become bound parameters in a single statement, and SQLite caps those
# (SQLITE_MAX_VARIABLE_NUMBER, 999 on older builds). Matches the largest
# list a client could have selected from (_CONVERSATION_LIST_MAX_LIMIT).
_CONVERSATION_DELETE_BULK_MAX_IDS = _CONVERSATION_LIST_MAX_LIMIT

# Closing assistant message persisted when a turn dies mid tool-loop.
_INTERRUPTED_TURN_MESSAGE = (
    "This request was interrupted in the middle of its execution and did not finish. " "Please send your message again."
)


_THINKING_MESSAGE = "AI is thinking..."

# How long a tab following another tab's turn may take to accept a frame before it is dropped,
# since those sends hold the conversation lock the turn itself needs.
_FOLLOWER_SEND_TIMEOUT_SECONDS = 5.0
# The same bound for frames a socket asked for itself (the history it loads, the turn it started).
# Longer, because a large history on a slow link is not a stalled tab, and closing it would only
# make the client reconnect and ask for the same history again.
_OWN_SEND_TIMEOUT_SECONDS = 30.0


@dataclass
class _Reply:
    """One chat turn of a connection, as its message loop tracks it."""

    # Set once the turn has resolved its thread (or ended without one): the loop reads frames again.
    started: asyncio.Event = field(default_factory=asyncio.Event)
    # Set once its ai_response is sent: its conversation accepts the next chat.
    answered: asyncio.Event = field(default_factory=asyncio.Event)
    thread_id: Optional[str] = None
    conversation_id: Optional[str] = None


@dataclass
class _LiveTurn:
    """A turn running in this process, kept so any tab that opens its conversation can follow it live."""

    origin: WebSocket
    # The sender's verified identity, whose other tabs follow the turn; None keeps it to ``origin``.
    user_id: Optional[str]
    user_message: str
    started_at: str
    # The sender's session and the user id it had, verified or not, when the turn started.
    sender: Optional[Any] = None
    sender_user_id: Optional[str] = None
    # The id init_turn gives the turn's user message, so history can be cut at the turn even once answered.
    user_message_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    # Progress frames so far; consecutive ``typing`` frames are merged since each replaces the last.
    frames: List[Dict[str, Any]] = field(default_factory=list)
    # Set once the graph has returned: the checkpoint already holds the answer.
    answered: bool = False
    # Sockets that loaded the answered checkpoint, so the ai_response would duplicate it.
    caught_up: Set[Any] = field(default_factory=set)

    def record(self, frame: Dict[str, Any]) -> None:
        if frame.get("type") == "typing" and self.frames and self.frames[-1].get("type") == "typing":
            self.frames[-1] = frame
        else:
            self.frames.append(frame)


def _before_running_turn(messages: List[Dict[str, Any]], user_message_id: str) -> List[Dict[str, Any]]:
    """``messages`` without the part written so far by the running turn whose user message is ``user_message_id``."""
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if message.get("role") == "user" and (message.get("metadata") or {}).get("message_id") == user_message_id:
            return messages[:index]
    return messages


def _close_dangling_tool_loop(messages: List[Dict[str, Any]]) -> Optional[List[Dict[str, Any]]]:
    """Return ``messages`` plus a closing assistant message if they end mid tool-loop, else ``None``."""
    if not ends_mid_tool_loop(messages):
        return None
    last = messages[-1]
    closed = list(messages)
    now = datetime.now().isoformat()
    if last.get("role") == "assistant" and last.get("tool_calls"):
        # Bedrock rejects a toolUse block without a matching toolResult on the
        # next turn, so answer each dangling call first.
        tool_results = [
            {"tool_call_id": tc.get("id", ""), "name": tc.get("name", ""), "error": _INTERRUPTED_TURN_MESSAGE}
            for tc in last["tool_calls"]
        ]
        closed.append(
            {
                "role": "tool",
                "content": json.dumps([r["error"] for r in tool_results]),
                "tool_results": tool_results,
                "metadata": {"timestamp": now},
            }
        )
    closed.append(
        {
            "role": "assistant",
            "content": _INTERRUPTED_TURN_MESSAGE,
            "tool_calls": [],
            "tool_results": [],
            "metadata": {"message_id": str(uuid.uuid4()), "timestamp": now, "interrupted": True},
        }
    )
    return closed


def _collect_turn_tool_activity(messages: List[Dict[str, Any]]) -> Tuple[List[Any], List[Any]]:
    """Return the tool calls and results made since the turn's user message.

    The graph stores each tool round as its own assistant/tool messages ahead of the
    answering message, so the final message alone carries none of them. This mirrors how
    a reloaded conversation folds those rounds into the answer.
    """
    start = 0
    for index in range(len(messages) - 1, -1, -1):
        if messages[index].get("role") == "user":
            start = index + 1
            break

    tool_calls: List[Any] = []
    tool_results: List[Any] = []
    for message in messages[start:]:
        role = message.get("role")
        if role == "assistant":
            tool_calls.extend(message.get("tool_calls") or [])
        elif role == "tool":
            tool_results.extend(message.get("tool_results") or [])
    return tool_calls, tool_results


def _get_sso_session_store_class():
    """Lazy import of SSOSessionStore (requires PyJWT)."""
    from .sso.sso_session_store import SSOSessionStore

    return SSOSessionStore


def _get_extract_user_id():
    """Lazy import of extract_user_id_from_sso_session (requires PyJWT)."""
    from .sso.sso_session_store import extract_user_id_from_sso_session

    return extract_user_id_from_sso_session


def _get_refresh_sso_session_if_needed():
    """Lazy import of refresh_sso_session_if_needed (requires PyJWT)."""
    from .sso.sso_session_store import refresh_sso_session_if_needed

    return refresh_sso_session_if_needed


class WebSocketChatHandler:
    """Handles WebSocket connections and chat communication.

    The handler manages WebSocket transport, session lifecycle, and
    authentication.  LLM calls, message preprocessing, tool execution, and
    RAG retrieval are delegated to the LangGraph ``chat_graph`` compiled
    state machine.
    """

    def __init__(
        self,
        session_manager: ChatSessionManager,
        config: ChatConfig,
        chat_graph: Any,
        app_base_url: str = "http://localhost:8000",
        embedding_client: Optional[Any] = None,
        sso_session_store: Optional[SSOSessionStore] = None,
        kb_store: Optional[BaseKBStore] = None,
        feedback_store: Optional[BaseFeedbackStore] = None,
        feedback_authorizer: Optional[FeedbackAuthorizer] = None,
        token_usage_store: Optional[BaseTokenUsageStore] = None,
        conversation_store: Optional[BaseConversationStore] = None,
        user_settings_store: Optional[BaseUserSettingsStore] = None,
        sso_provider: Optional[Any] = None,
        tool_manager: Optional[ToolManager] = None,
        skill_service: Any | None = None,
    ):
        self.session_manager = session_manager
        self.config = config
        self.app_base_url = app_base_url.rstrip("/")
        self.chat_graph = chat_graph
        self.embedding_client = embedding_client
        self.sso_session_store = sso_session_store
        self.kb_store = kb_store
        self.feedback_store = feedback_store
        self.feedback_authorizer: FeedbackAuthorizer = feedback_authorizer or AuthenticatedUserAuthorizer(
            allow_anonymous=getattr(config, "feedback_allow_anonymous", False)
        )
        self.token_usage_store = token_usage_store
        self.conversation_store = conversation_store
        self.user_settings_store = user_settings_store
        self.sso_provider = sso_provider
        self.tool_manager = tool_manager
        # Loads the skill of a ``/<skill> ...`` chat message; ``None`` turns slash commands off (plain text).
        self.skill_service = skill_service
        # Strong references to fire-and-forget background tasks (e.g.
        # conversation auto-titling) so they aren't garbage-collected
        # mid-flight; each task removes itself on completion.
        self._background_tasks: set = set()
        # conversation_id -> in-flight auto-title task, so a manual rename can
        # cancel it. Entries remove themselves on completion.
        self._pending_title_tasks: Dict[str, "asyncio.Task[Any]"] = {}
        # thread_id -> number of chat_graph.ainvoke calls currently running
        # for it. Per-process: another uvicorn worker won't see these.
        self._in_flight_threads: Dict[str, int] = {}
        # conversation_id -> its running turn. Per-process, like ``_in_flight_threads``.
        self._live_turns: Dict[str, _LiveTurn] = {}
        # (connection_id, thread_id) -> number of the connection's turns on that thread whose graph is running with
        # its artifact scope.
        self._artifact_turns: Dict[Tuple[str, str], int] = {}
        # Verified user_id -> the replies of that user in this process; those not yet answered are still running.
        self._user_replies: Dict[str, Set[asyncio.Event]] = {}
        # Serialises turn start against checkpoint repair for the same thread, and a
        # turn's frames against a tab joining it.
        self._thread_locks: "weakref.WeakValueDictionary[str, asyncio.Lock]" = weakref.WeakValueDictionary()
        # Serialises a user's conversation deletes against their loads, so a load never attaches to a deleted one.
        self._user_locks: "weakref.WeakValueDictionary[str, asyncio.Lock]" = weakref.WeakValueDictionary()
        # Follower sockets that stopped reading: skipped until they disconnect.
        self._stalled_followers: "weakref.WeakSet[WebSocket]" = weakref.WeakSet()

        self.http_client = httpx.AsyncClient(timeout=config.timeout)

        self._total_messages_handled = 0
        self._total_errors = 0

    async def handle_connection(
        self,
        websocket: WebSocket,
        user_id: Optional[str] = None,
        preferred_session_id: Optional[str] = None,
    ):
        """Handle new WebSocket connection.

        Parameters
        ----------
        websocket:
            The incoming WebSocket connection.
        user_id:
            Optional user identifier supplied by the application layer.
        preferred_session_id:
            When provided and a valid UUID, the session (and therefore the
            LangGraph ``thread_id``) is created with this value rather than a
            fresh UUID.  Clients can persist the ``session_id`` received in
            ``connection_established`` and send it back on reconnect to resume
            conversation history from the Postgres checkpoint.
        """

        try:
            # Accept WebSocket connection
            await websocket.accept()

            # Extract connection info
            user_agent = websocket.headers.get("user-agent")
            ip_address = self._get_client_ip(websocket)

            # SSO pre-auth: check for session token BEFORE creating session
            extracted_user_id = user_id  # Start with passed-in user_id (if any)
            sso_credentials = None
            sso_auth_handler = None
            sso_metadata = {}
            sso_display_name = None

            session_token = websocket.cookies.get("sso_session_token")
            if session_token and self.sso_session_store and self.config.sso_session_secret:
                # Validate and extract user info before session creation
                user_info = await self._validate_sso_token_and_extract_user(session_token)
                if user_info:
                    extracted_user_id = user_info["user_id"]
                    sso_credentials = user_info["credentials"]
                    sso_auth_handler = user_info["auth_handler"]
                    sso_metadata = user_info["metadata"]
                    sso_display_name = user_info["display_name"]
                    logger.debug(
                        "SSO pre-auth successful: user_id=%s, display_name=%s", extracted_user_id, sso_display_name
                    )

            # Create chat session with actual user_id (from SSO, passed parameter, or None).
            # is_authenticated=True only when SSO pre-auth actually verified
            # this identity — never for a raw, unverified ?user_id= query
            # param, which must not be trusted as proof of ownership for the
            # reconnect-takeover check in create_session().
            session_id = await self.session_manager.create_session(
                websocket=websocket,
                user_id=extracted_user_id,
                user_agent=user_agent,
                ip_address=ip_address,
                preferred_session_id=preferred_session_id,
                is_authenticated=bool(sso_credentials),
            )

            logger.info(f"WebSocket connected: session={session_id}, user={extracted_user_id}, ip={ip_address}")

            # If SSO pre-auth succeeded, set credentials in the session
            if sso_credentials:
                session = await self.session_manager.get_session(websocket)
                if session:
                    session.credentials = sso_credentials
                    session.auth_handler = sso_auth_handler
                    session.metadata.update(sso_metadata)
                    if session.user_id:
                        session.mark_verified()

                    # Send auth_configured message
                    await self._send_message(
                        websocket,
                        {
                            "type": "auth_configured",
                            "message": f"Authenticated as {sso_display_name}",
                            "auth_type": "sso",
                            "display_name": sso_display_name,
                            "timestamp": datetime.now().isoformat(),
                        },
                    )
                    logger.info(
                        "SSO auto-authentication configured for session %s (user: %s)",
                        session_id,
                        sso_display_name,
                    )

            # Send welcome message
            await self._send_message(
                websocket,
                {
                    "type": "connection_established",
                    "session_id": session_id,
                    "message": "Connected to AI assistant",
                    "timestamp": datetime.now().isoformat(),
                },
            )

            # Restore the user's persisted settings-sidebar configuration (if
            # any) before the first turn. No-op for anonymous connections.
            await self._hydrate_user_settings(websocket)

            # Main message handling loop
            await self._message_loop(websocket)

        except SessionError as e:
            # e.g. a rejected session_id takeover by a different user — send
            # the reason and close explicitly rather than leaving the socket
            # open and unread (no session was registered for it to clean up).
            logger.warning(f"Session creation rejected: {str(e)}")
            self._total_errors += 1

            try:
                await self._send_error(websocket, str(e))
            except BaseException:
                pass  # Connection already closed
            try:
                await websocket.close(code=1008, reason="Session rejected")
            except Exception:
                pass  # Connection already closed
        except WebSocketDisconnect:
            logger.info("WebSocket disconnected normally")
        except Exception as e:
            logger.error(f"WebSocket connection error: {str(e)}")
            self._total_errors += 1

            try:
                await self._send_error(websocket, f"Connection error: {str(e)}")
            except BaseException:
                pass  # Connection already closed
        finally:
            # Clean up session
            await self.session_manager.remove_session(websocket)

    async def _message_loop(self, websocket: WebSocket):
        """Main message handling loop.

        A chat turn runs as a task once its thread is resolved, so pings and
        conversation frames are still answered while the model works. Run
        inline, a long turn starved the client's heartbeat (it closed the
        socket mid-turn) and every other frame waited until the turn ended.

        Turns on different conversations run in parallel, up to the configured
        limits. A conversation accepts its next ``chat`` as soon as its previous
        turn has sent its ``ai_response`` — the client stops waiting at that
        point — even if that turn is still finishing its post-response bookkeeping.
        """

        turns: Set[asyncio.Task] = set()
        # thread_id -> this connection's reply running on it.
        replies: Dict[str, _Reply] = {}
        try:
            while True:
                try:
                    data = await websocket.receive_text()

                    try:
                        message_data = json.loads(data)
                    except json.JSONDecodeError as e:
                        await self._send_error(websocket, f"Invalid JSON: {str(e)}")
                        continue

                    message_type = message_data.get("type", "chat")

                    if message_type != "chat":
                        await self._dispatch(websocket, message_type, message_data)
                    else:
                        turn = await self._accept_chat(websocket, message_data, replies)
                        if turn is not None:
                            turns.add(turn)
                            turn.add_done_callback(turns.discard)

                except WebSocketDisconnect:
                    break
                except Exception as e:
                    logger.error(f"Error in message loop: {str(e)}")
                    self._total_errors += 1
                    await self._send_error(websocket, f"Message processing error: {str(e)}")
        except asyncio.CancelledError:
            for turn in list(turns):
                turn.cancel()
            raise

        # A dropped client does not abandon its turn: the answer is still
        # checkpointed and shown when the conversation is reloaded.
        if turns:
            await asyncio.gather(*turns)

    async def _accept_chat(
        self, websocket: WebSocket, data: Dict[str, Any], replies: Dict[str, _Reply]
    ) -> Optional[asyncio.Task]:
        """Start a chat turn, or refuse it if its conversation already runs one or a parallel-reply limit is reached.

        ``replies`` holds the connection's running replies by thread; the started one is added to it.
        """
        for thread_id in [thread_id for thread_id, reply in replies.items() if reply.answered.is_set()]:
            del replies[thread_id]

        session = await self.session_manager.get_session(websocket)
        thread_id = self._active_thread_id(session) if session is not None else None
        # A turn whose conversation could not be created runs on the session's own thread.
        if thread_id is None and session is not None:
            thread_id = session.session_id
        if thread_id in replies:
            await self._refuse_chat(
                websocket,
                replies[thread_id].conversation_id,
                "reply_in_progress",
                "A reply is still running in this conversation. Wait for it to finish.",
            )
            return None

        user_id = self._verified_user_id(websocket, session) if session is not None else None
        # Only running replies count, however many tabs they run in; an unverified tab counts its own.
        running = len(self._running_user_replies(user_id)) if user_id is not None else len(replies)
        limit = self.config.max_parallel_replies_per_user
        if running >= limit:
            # A reply already running in this conversation gets its usual refusal and replay, not the limit's.
            if session is not None and await self._refuse_chat_into_live_turn(websocket, session):
                return None
            await self._refuse_chat(
                websocket,
                session.metadata.get("conversation_id") if session is not None else None,
                "parallel_reply_limit",
                f"You already have {limit} replies running. Wait for one to finish before starting another.",
            )
            return None

        reply = _Reply()
        # Counted before the turn starts, so another tab of the user checking meanwhile sees it.
        if user_id is not None:
            self._user_replies.setdefault(user_id, set()).add(reply.answered)
        try:
            turn = await self._start_chat_turn(websocket, data, reply)
        except BaseException:
            # A turn cancelled before it ran never sets it, and would count as running forever.
            reply.answered.set()
            self._forget_user_reply(user_id, reply.answered)
            raise
        turn.add_done_callback(lambda _: self._forget_user_reply(user_id, reply.answered))
        if reply.thread_id is not None and not reply.answered.is_set():
            replies[reply.thread_id] = reply
        return turn

    def _forget_user_reply(self, user_id: Optional[str], answered: asyncio.Event) -> None:
        user_replies = self._user_replies.get(user_id) if user_id is not None else None
        if user_replies is not None:
            user_replies.discard(answered)
            if not user_replies:
                del self._user_replies[user_id]

    async def _refuse_chat_into_live_turn(self, websocket: WebSocket, session: ChatSession) -> bool:
        """Refuse a chat into a conversation whose turn runs in this process, as that turn would; False if none."""
        if not self._conversation_persistence_active_for_session(session):
            return False
        conversation_id = session.metadata.get("conversation_id")
        if conversation_id is None:
            return False
        async with self._thread_lock(conversation_id):
            running = self._live_turns.get(conversation_id)
            if running is None:
                return False
            await self._send_turn_refusal(websocket, conversation_id, running)
        return True

    async def _send_turn_refusal(self, websocket: WebSocket, conversation_id: str, running: _LiveTurn) -> None:
        """Refuse a chat into ``running``'s conversation and replay ``running`` to a tab that may follow it.

        Call with the conversation's thread lock held.
        """
        refusal: List[Dict[str, Any]] = [
            {
                "type": "error",
                "code": "reply_in_progress",
                "message": "A reply is still running in this conversation. Wait for it to finish.",
                "conversation_id": conversation_id,
                "timestamp": datetime.now().isoformat(),
            }
        ]
        # Sent again because a tab that sent at the same time dropped it for its own pending message.
        if (
            websocket is not running.origin
            and websocket not in running.caught_up
            and self._can_follow(running, websocket)
        ):
            refusal += [self._turn_started_frame(conversation_id, running), *running.frames]
        # Bounded: the running turn's lock is held, and this tab must not keep it. The
        # replay stops if the tab signs out while it is being sent.
        await self._send_to_viewers([websocket], refusal[:1])
        await self._send_to_viewers([websocket], refusal[1:], user_id=running.user_id)

    def _running_user_replies(self, user_id: Optional[str]) -> Set[asyncio.Event]:
        """The unanswered replies of verified ``user_id`` in this process; empty for no user."""
        if user_id is None:
            return set()
        running = {answered for answered in self._user_replies.get(user_id, ()) if not answered.is_set()}
        if running:
            self._user_replies[user_id] = running
        else:
            self._user_replies.pop(user_id, None)
        return running

    async def _refuse_chat(self, websocket: WebSocket, conversation_id: Optional[str], code: str, message: str) -> None:
        await self._send_message(
            websocket,
            {
                "type": "error",
                "code": code,
                "message": message,
                "conversation_id": conversation_id,
                "timestamp": datetime.now().isoformat(),
            },
        )

    async def _start_chat_turn(self, websocket: WebSocket, data: Dict[str, Any], reply: _Reply) -> asyncio.Task:
        """Start a chat turn and return once it has resolved its thread.

        Until then the loop stays blocked, so a frame such as
        ``conversation_load`` cannot change which conversation the turn uses.
        """

        turn = asyncio.create_task(self._run_chat_turn(websocket, data, reply))
        waiter = asyncio.create_task(reply.started.wait())
        try:
            await asyncio.wait({turn, waiter}, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            turn.cancel()
            raise
        finally:
            waiter.cancel()
        return turn

    async def _run_chat_turn(self, websocket: WebSocket, data: Dict[str, Any], reply: _Reply) -> None:
        try:
            await self._handle_chat_message(websocket, data, reply=reply)
        except Exception as e:
            logger.error(f"Error in message loop: {str(e)}")
            self._total_errors += 1
            try:
                await self._send_error(
                    websocket, f"Message processing error: {str(e)}", conversation_id=reply.conversation_id
                )
            except WebSocketError:
                pass
        finally:
            reply.started.set()
            reply.answered.set()

    async def _dispatch(self, websocket: WebSocket, message_type: str, message_data: Dict[str, Any]) -> None:
        """Route a non-chat client frame to its handler."""

        if message_type == "ping":
            await self._handle_ping(websocket, message_data)
        elif message_type == "history":
            await self._handle_history_request(websocket, message_data)
        elif message_type == "clear":
            await self._handle_clear_history(websocket, message_data)
        elif message_type == "auth":
            await self._handle_auth_message(websocket, message_data)
        elif message_type == "logout":
            await self._handle_logout(websocket, message_data)
        elif message_type == "feedback":
            await self._handle_feedback_message(websocket, message_data)
        elif message_type == "conversation_list":
            await self._handle_conversation_list(websocket, message_data)
        elif message_type == "conversation_new":
            await self._handle_conversation_new(websocket, message_data)
        elif message_type == "conversation_load":
            await self._handle_conversation_load(websocket, message_data)
        elif message_type == "conversation_delete":
            await self._handle_conversation_delete(websocket, message_data)
        elif message_type == "conversation_delete_bulk":
            await self._handle_conversation_delete_bulk(websocket, message_data)
        elif message_type == "conversation_delete_all":
            await self._handle_conversation_delete_all(websocket, message_data)
        elif message_type == "conversation_rename":
            await self._handle_conversation_rename(websocket, message_data)
        elif message_type == "config_update":
            await self._handle_config_update(websocket, message_data)
        elif message_type == "config_reset":
            await self._handle_config_reset(websocket, message_data)
        elif message_type == "refresh_session_token":
            await self._handle_refresh_session_token(websocket, message_data)
        elif message_type == "skill_catalog":
            await self._handle_skill_catalog(websocket)
        elif message_type == "model_catalog":
            await self._handle_model_catalog(websocket, message_data)
        else:
            await self._send_error(websocket, f"Unknown message type: {message_type}")

    async def _handle_chat_message(
        self,
        websocket: WebSocket,
        data: Dict[str, Any],
        reply: Optional[_Reply] = None,
    ):
        """Handle incoming chat message.

        ``reply.started`` is set once the turn's thread is resolved, right
        before the graph runs; the message loop resumes reading from that
        point. ``reply.answered`` is set once the ``ai_response`` is sent,
        before the post-response bookkeeping, so the conversation's next
        ``chat`` is accepted.
        """

        session = await self.session_manager.get_session(websocket)
        if not session:
            await self._send_error(websocket, "Session not found")
            return

        user_message = data.get("message", "")
        if not isinstance(user_message, str):
            await self._send_message(
                websocket,
                {
                    "type": "error",
                    "code": "invalid_message",
                    "message": "Chat message must be a string.",
                    "timestamp": datetime.now().isoformat(),
                },
            )
            return

        # SSO session expiry check
        if session.credentials and session.credentials.auth_type == AuthType.SSO and self.sso_session_store:
            session_token = session.credentials.session_token
            if session_token:
                sso_session_id = _get_sso_session_store_class().validate_session_token(
                    session_token, self.config.sso_session_secret
                )
                sso_session = self.sso_session_store.get_session(sso_session_id) if sso_session_id else None
                if not sso_session:
                    # SSO session expired — notify client and clear credentials
                    session.credentials = None
                    session.verified_credentials = None
                    session.auth_handler = None
                    self._reset_artifacts(session)
                    await self._send_message(
                        websocket,
                        {
                            "type": "auth_expired",
                            "message": "Your SSO session has expired. Please log in again.",
                            "redirect_url": f"{self.config.chat_endpoint}/auth/sso/login",
                            "timestamp": datetime.now().isoformat(),
                        },
                    )
                    return

                # Proactive: check the IdP access token's own expiry (distinct
                # from the app-session TTL validated above) and refresh ahead
                # of time, with a 60s buffer, when needed.
                if self.config.auth_expiration_behaviour in ("proactive", "both"):
                    expires_at = sso_session.get("access_token_expires_at")
                    if expires_at is not None:
                        logger.debug(
                            "SSO access token for session %s expires in %.0fs",
                            sso_session_id,
                            expires_at - time.time(),
                        )
                    if expires_at is not None and time.time() >= expires_at - 60:
                        refreshed_session = None
                        if can_refresh(session.credentials, sso_session) and self.sso_provider:
                            refresh_sso_session_if_needed = _get_refresh_sso_session_if_needed()
                            refreshed_session = await refresh_sso_session_if_needed(
                                self.sso_session_store, self.sso_provider, sso_session_id
                            )
                        if refreshed_session is None:
                            session.credentials = None
                            session.verified_credentials = None
                            session.auth_handler = None
                            self._reset_artifacts(session)
                            await self._send_message(
                                websocket,
                                {
                                    "type": "auth_expired",
                                    "message": "Your SSO session has expired. Please log in again.",
                                    "redirect_url": f"{self.config.chat_endpoint}/auth/sso/login",
                                    "timestamp": datetime.now().isoformat(),
                                },
                            )
                            return
                        # Adopt the refreshed access token, and reissue the
                        # session token so its embedded expiry claim reflects
                        # the store's now-extended app-session TTL too.
                        session.credentials.bearer_token = refreshed_session.get("access_token")
                        session.credentials.session_token = self.sso_session_store.generate_session_token(
                            session_id=sso_session_id,
                            sso_session_secret=self.config.sso_session_secret,
                        )

        if not user_message.strip():
            await self._send_error(websocket, "Empty message")
            return

        self._total_messages_handled += 1

        thread_id: Optional[str] = None
        conversation_id: Optional[str] = None
        live_turn: Optional[_LiveTurn] = None
        # Set only while the graph runs: a failure then leaves calls the usage node never recorded.
        unrecorded_turn_usage: Optional[_PendingTurnUsage] = None
        try:
            # Check if authentication is required before sending messages to LLM
            if self.config.require_tool_auth:
                auth_type_str = session.credentials.get_auth_type_string() if session.credentials else "none"
                if auth_type_str == "none":
                    await self._send_error(
                        websocket, "Authentication is required before sending messages. Please authenticate first."
                    )
                    return

            content_len, preview = _generate_message_preview(user_message, max_preview_len=500)
            logger.info("Received user message (%d chars)", content_len)
            logger.debug("Received user message: %s", preview)

            command: SlashCommand | None = None
            if getattr(self, "skill_service", None) is not None and is_literal_slash(user_message):
                user_message = user_message[1:]
            elif getattr(self, "skill_service", None) is not None:
                try:
                    command = parse_slash_command(user_message)
                except SlashCommandError as error:
                    await self._send_skill_error(websocket, error.code, error.message)
                    return

            # A slash command's typing indicator follows its skill_loaded, once its turn is reserved.
            if command is None:
                await self._send_message(
                    websocket,
                    {
                        "type": "typing",
                        "message": _THINKING_MESSAGE,
                        # None until a new conversation is created for this turn.
                        "conversation_id": (
                            session.metadata.get("conversation_id")
                            if self._conversation_persistence_active_for_session(session)
                            else None
                        ),
                        "timestamp": datetime.now().isoformat(),
                    },
                )

            # Auth context: format verified-user info for injection into system prompt.
            # The rag_node (inside the graph) handles the actual injection.
            auth_context_text: Optional[str] = None
            if self.config.include_auth_info_in_prompts:
                verified_user_info = session.metadata.get("verified_user_info")
                if verified_user_info:
                    auth_context_text = self._format_auth_context(verified_user_info)
                    logger.debug("Including authenticated user info in system prompt")

            # Build auth_info from session for tool call execution
            auth_info = AuthInfo(
                credentials=session.credentials,
                auth_handler=session.auth_handler,
                metadata=session.metadata,
            )

            # Before the config snapshot below: model_copy is shallow and freezes langchain_tools.
            # The copy and the skill snapshot are taken with no await in between, so they match;
            # another connection's rebind during this turn cannot change either.
            turn_skill_snapshot = await self._refresh_turn_tools()
            turn_config = self.config.model_copy()

            # ------------------------------------------------------------------
            # Dynamic parameter overrides.
            #
            # Priority: per-message overrides > per-session overrides > global
            # config. `override_mode: "session"` additionally persists the
            # *valid* per-message overrides onto the session so they apply to
            # subsequent turns until changed (`config_update`) or cleared
            # (`config_reset`); the default `"message"` mode applies them only
            # to this turn. Rejected overrides (disabled feature, not in the
            # allowlist, bad type/range, etc.) are surfaced in the response
            # metadata below rather than failing the whole turn.
            # ------------------------------------------------------------------
            raw_overrides: Any = data.get("config_overrides") or {}
            override_mode = data.get("override_mode", "message")
            valid_message_overrides, override_rejections = self._apply_config_overrides(
                session, raw_overrides, override_mode
            )

            # Enforce the master feature gate for *all* override sources (including
            # any already present in session.metadata) -- not just new ones arriving
            # on this message. `_apply_config_overrides()`/`validate_overrides()`
            # already refuse to *write* new overrides when the flag is off, but that
            # alone isn't a sufficient guarantee here: relying solely on "we always
            # write correctly" is fragile against future changes (e.g. an admin API
            # that hot-toggles the flag, or a refactor that touches session.metadata
            # elsewhere). Re-checking on every read/merge keeps the gate authoritative.
            if not self.config.enable_dynamic_overrides:
                session.metadata.pop("config_overrides", None)
                merged_overrides: Dict[str, Any] = {}
            else:
                merged_overrides = {**session.metadata.get("config_overrides", {}), **valid_message_overrides}
                stale_reason = self._stale_selection_reason(merged_overrides)
                if stale_reason:
                    for key in ("provider", "model_id"):
                        merged_overrides.pop(key, None)
                        session.metadata.get("config_overrides", {}).pop(key, None)
                    override_rejections = [*override_rejections, stale_reason]
            # ``provider`` is persisted only; it is not a ChatConfig field.
            config_updates = {key: value for key, value in merged_overrides.items() if key != "provider"}
            # A local-inference model always runs with the default settings; the overrides stay for other providers.
            if is_local_inference(config_updates.get("model_id", turn_config.model_id)):
                config_updates = {key: value for key, value in config_updates.items() if key == "model_id"}
            effective_config = turn_config.model_copy(update=config_updates) if config_updates else turn_config
            # NOTE: `valid_message_overrides` is only what arrived inline on *this*
            # chat message's `config_overrides` field -- it's normally empty when
            # overrides come from the settings sidebar, since those are sent as a
            # separate `config_update` message (session-persisted) rather than
            # embedded in the `chat` message. Log the merged/effective result
            # (what actually reaches the graph this turn), not just the
            # per-message piece, or this line looks like overrides "didn't work"
            # even when a session override is correctly in effect.
            logger.debug(
                "Config overrides for this turn: message=%s (rejections=%s), " "session=%s, merged=%s",
                valid_message_overrides,
                override_rejections,
                session.metadata.get("config_overrides", {}),
                merged_overrides,
            )

            direct_load: DirectSkillLoad | None = None
            if command is not None:
                direct_load = await self._load_slash_command(websocket, session, command, effective_config)
                if direct_load is None:
                    return

            # Closure: send progress updates to the WebSocket client. Tagged
            # with the turn's conversation so a client that has since switched
            # conversations can ignore them.
            async def _on_progress(msg_dict: Dict[str, Any]) -> None:
                await self._send_turn_frame(
                    websocket, conversation_id, {**msg_dict, "conversation_id": conversation_id}, live_turn
                )

            # ------------------------------------------------------------------
            # Resolve the LangGraph thread_id for this turn.
            #
            # When conversation persistence is enabled *and* the connection is
            # authenticated, the thread_id is the active conversation id
            # (session.metadata["conversation_id"]) rather than session_id —
            # this decouples the WebSocket connection identity from the
            # LangGraph conversation identity so a single connection can
            # switch between conversations via `conversation_load`/`conversation_new`.
            # Anonymous connections (no user_id) never get persisted
            # conversations — a shared "anonymous" bucket would let unrelated
            # anonymous sessions list each other's conversations — so they
            # keep the legacy session_id-as-thread_id behavior.
            # ------------------------------------------------------------------
            use_conversation_persistence = self._conversation_persistence_active_for_session(session)
            conversation_just_created = False
            if use_conversation_persistence:
                conversation_id = session.metadata.get("conversation_id")
                if conversation_id is None:
                    conversation_id = await self._create_conversation(websocket, session)
                    conversation_just_created = conversation_id is not None
                thread_id = conversation_id if conversation_id is not None else session.session_id
            else:
                thread_id = session.session_id

            artifact_config: Dict[str, Any] = {}
            artifact_store = getattr(self.session_manager, "artifact_store", None)
            if isinstance(artifact_store, ArtifactStore) and self.config.artifact_enabled:
                artifact_config = {
                    "artifact_store": artifact_store,
                    "artifact_scope": artifact_store.activate(session.connection_id, thread_id, session.user_id),
                }
            direct_frames = self._direct_load_frames(direct_load, conversation_id) if direct_load is not None else None

            # ------------------------------------------------------------------
            # Delegate entirely to LangGraph.
            # Pass only ``user_message`` — the ``init_turn`` node prepends it
            # to the checkpointed conversation history inside the graph.
            # Because ``messages`` is absent from the input, LangGraph carries
            # it forward from the checkpoint automatically (total=False
            # TypedDict pass-through), so no manual aget_state is needed.
            # ------------------------------------------------------------------
            async with self._thread_lock(thread_id):
                running = self._live_turns.get(conversation_id) if conversation_id is not None else None
                if running is None:
                    if conversation_id is not None:
                        # Registered before the first await, so a cancellation while the other tabs are
                        # told still finds the turn in ``live_turn`` and removes it.
                        live_turn = self._register_live_turn(
                            websocket, session, conversation_id, user_message, direct_frames
                        )
                        await self._send_to_viewers(
                            self._turn_viewers(live_turn, conversation_id),
                            [self._turn_started_frame(conversation_id, live_turn), *live_turn.frames],
                            user_id=live_turn.user_id,
                        )
                    self._in_flight_threads[thread_id] = self._in_flight_threads.get(thread_id, 0) + 1
                else:
                    await self._send_turn_refusal(websocket, conversation_id, running)
            if running is not None:
                return
            if reply is not None:
                reply.thread_id = thread_id
                reply.conversation_id = conversation_id
                reply.started.set()
            usage_ledger = UsageLedger()
            title_pending = conversation_just_created and conversation_id is not None
            unrecorded_turn_usage = _PendingTurnUsage(
                ledger=usage_ledger,
                session_id=session.session_id,
                user_id=session.user_id,
                model_id=effective_config.model_id,
                chat_config=effective_config,
            )
            if artifact_config:
                artifact_turn = (session.connection_id, thread_id)
                self._artifact_turns[artifact_turn] = self._artifact_turns.get(artifact_turn, 0) + 1
            try:
                # Inside the try: a cancellation while announcing still releases the thread reservation.
                if direct_frames is not None:
                    await self._announce_recorded_frames(websocket, conversation_id, live_turn, direct_frames)
                elif conversation_just_created and live_turn is not None:
                    # Its first typing went out before the conversation existed, so without an id.
                    await self._announce_recorded_frames(websocket, conversation_id, live_turn, live_turn.frames[:1])
                graph_state = await self.chat_graph.ainvoke(
                    {"user_message": user_message},
                    config={
                        "configurable": {
                            "thread_id": thread_id,
                            "on_progress": _on_progress,
                            "auth_info": auth_info,
                            "kb_store": self.kb_store,
                            "embedding_client": self.embedding_client,
                            "auth_context_text": auth_context_text,
                            "chat_config": effective_config,
                            "skill_snapshot": turn_skill_snapshot,
                            "token_usage_store": self.token_usage_store,
                            "session_id": session.session_id,
                            "user_id": session.user_id,
                            **({"user_message_id": live_turn.user_message_id} if live_turn is not None else {}),
                            **({"direct_messages": direct_load.messages} if direct_load is not None else {}),
                            "usage_ledger": usage_ledger,
                            "usage_finalized_later": title_pending,
                            **artifact_config,
                        }
                    },
                )
            finally:
                remaining = self._in_flight_threads.get(thread_id, 1) - 1
                if remaining > 0:
                    self._in_flight_threads[thread_id] = remaining
                else:
                    self._in_flight_threads.pop(thread_id, None)
                if artifact_config:
                    self._end_artifact_turn(session, thread_id)
            unrecorded_turn_usage = None
            if live_turn is not None:
                async with self._thread_lock(thread_id):
                    live_turn.answered = True

            # Extract the final assistant message from graph state
            graph_messages = graph_state.get("messages", [])
            graph_metadata = graph_state.get("metadata", {})
            kb_results: List[Dict[str, Any]] = graph_state.get("kb_results") or []
            final_msg = graph_messages[-1] if graph_messages else {}
            # Graph messages are dicts: {"role": "assistant", "content": "...", ...}
            content = final_msg.get("content") or ""
            final_response = final_msg
            turn_tool_calls, turn_tool_results = _collect_turn_tool_activity(graph_messages)

            response_metadata = final_response.get("metadata", {}).copy()
            response_metadata["model_id"] = effective_config.model_id
            response_metadata["provider_id"] = provider_of(effective_config.model_id)
            # Human-readable name for the "Powered by ..." chat header.
            # Matches model_id above -- the *configured* model for this turn, not
            # necessarily whichever model actually answered (token_usage_node uses
            # graph_metadata["model_id"] instead, which reflects fallback_model retries).
            response_metadata["model_name"] = effective_config.get_model_display_name()
            response_metadata["tool_call_rounds"] = graph_metadata.get("tool_call_rounds", 0)
            response_metadata["total_tool_calls"] = graph_metadata.get("total_tool_calls", 0)
            response_metadata["spilled_artifacts"] = sum(
                1 for result in turn_tool_results if is_artifact_marker_entry(result)
            )
            response_metadata["preprocessing_applied"] = graph_metadata.get("preprocessing_applied", False)
            if graph_metadata.get("tool_result_sizes"):
                response_metadata["tool_result_sizes"] = graph_metadata["tool_result_sizes"]
            if override_rejections:
                response_metadata["rejected_overrides"] = override_rejections
            # Surface token counts at the top level (bubbled by llm_call into graph_metadata)
            if graph_metadata.get("input_tokens") is not None:
                response_metadata["input_tokens"] = graph_metadata["input_tokens"]
            if graph_metadata.get("output_tokens") is not None:
                response_metadata["output_tokens"] = graph_metadata["output_tokens"]
            # Prompt-cache counts are subsets of input_tokens, shown separately.
            for cache_key in ("cache_read_tokens", "cache_write_tokens"):
                if graph_metadata.get(cache_key) is not None:
                    response_metadata[cache_key] = graph_metadata[cache_key]
            if graph_metadata.get("stop_reason") is not None:
                response_metadata["stop_reason"] = graph_metadata["stop_reason"]
            if kb_results:
                response_metadata["kb_used"] = True
                response_metadata["kb_chunks"] = len(kb_results)
                response_metadata["kb_sources"] = [
                    {
                        "document_id": r.get("document_id"),
                        "title": r.get("title"),
                        "source": r.get("source"),
                        "url": r.get("source_url"),
                        "score": r["similarity_score"],
                    }
                    for r in kb_results
                ]

            # Extract the stable message_id embedded by llm_call_node; fall
            # back to a fresh UUID only if the graph didn't produce one (tests).
            message_id = final_response.get("metadata", {}).get("message_id") or str(uuid.uuid4())

            # Store per-turn feedback metadata in the live session so the
            # feedback handler can recover query / kb_sources by message_id.
            # Tagged with its thread: the tab may be on another conversation by now.
            session.metadata.setdefault("feedback_meta", {})[message_id] = {
                "query": user_message,
                "kb_sources": response_metadata.get("kb_sources", []),
                "thread_id": thread_id,
            }

            content_len, preview = _generate_message_preview(content, max_preview_len=500)
            logger.info(
                "Chat response (%s chars, input_tokens=%s, output_tokens=%s, cache_read_tokens=%s, "
                "cache_write_tokens=%s)",
                f"{content_len:,}",
                response_metadata.get("input_tokens"),
                response_metadata.get("output_tokens"),
                response_metadata.get("cache_read_tokens"),
                response_metadata.get("cache_write_tokens"),
            )
            logger.debug("Chat response preview: %s", preview)

            # Send response to client. This can fail if the connection has
            # dropped mid-turn (e.g. a network/proxy reconnect while the
            # multi-round tool-calling loop was running) — the turn's
            # messages are already checkpointed by the graph invocation
            # above regardless of whether this send succeeds, so a failure
            # here must not skip the bookkeeping below (conversation
            # record_turn, title generation) or the conversation would be
            # left with a stale updated_at/title/message_count even though
            # the answer is fully persisted and viewable once reloaded.
            try:
                await self._send_turn_frame(
                    websocket,
                    conversation_id,
                    {
                        "type": "ai_response",
                        "message_id": message_id,
                        "message": final_response.get("content") or "",
                        "tool_calls": turn_tool_calls,
                        "tool_results": turn_tool_results,
                        "timestamp": datetime.now().isoformat(),
                        "metadata": response_metadata,
                        "conversation_id": conversation_id,
                    },
                    live_turn,
                    log_errors=False,
                    finish=True,
                )
            except WebSocketError:
                logger.warning(
                    "Could not deliver ai_response to a closed connection (session=%s, "
                    "conversation_id=%s) — turn is already checkpointed; continuing with "
                    "post-turn bookkeeping.",
                    session.session_id,
                    conversation_id,
                )
            if reply is not None:
                reply.answered.set()

            # Reactive-mode auth expiration: tool_node.py sets this when a
            # 401 couldn't be recovered via refresh-and-retry (no refresh
            # path, or the refresh/retry itself failed). Sent additively
            # alongside the ai_response above, not instead of it — the LLM
            # already produced a reply reacting to the tool failure.
            if graph_metadata.get("auth_expired"):
                session.credentials = None
                session.verified_credentials = None
                session.auth_handler = None
                self._reset_artifacts(session)
                try:
                    await self._send_message(
                        websocket,
                        {
                            "type": "auth_expired",
                            "message": "Your session has expired. Please log in again.",
                            "redirect_url": f"{self.config.chat_endpoint}/auth/sso/login",
                            "timestamp": datetime.now().isoformat(),
                        },
                        log_errors=False,
                    )
                except WebSocketError:
                    pass

            # Persist the turn against the conversation metadata store
            # (best-effort — the response has already been sent, so a
            # failure here must not surface as a second ``ai_response``).
            if use_conversation_persistence and conversation_id is not None:
                try:
                    await self.conversation_store.record_turn(conversation_id)
                except Exception:
                    logger.exception("Failed to record conversation turn for conversation_id=%s", conversation_id)
                # The identity verified when the turn started: its tab may have gone since.
                await self._announce_conversation_update(
                    websocket, live_turn.user_id if live_turn is not None else None, conversation_id
                )

            # Auto-title a freshly created conversation in the background so
            # title-generation latency never delays the ai_response that was
            # just sent above. Fires once per conversation (only on the turn
            # that created it). The title call counts toward this turn, so the
            # task also finalizes the turn's usage (``usage_updated``).
            if title_pending:
                self._spawn_title_task(
                    websocket,
                    conversation_id,
                    [
                        {"role": "user", "content": user_message},
                        {"role": "assistant", "content": content},
                    ],
                    turn=live_turn,
                    turn_usage=_PendingTurnUsage(
                        ledger=usage_ledger,
                        session_id=session.session_id,
                        user_id=session.user_id,
                        model_id=graph_metadata.get("model_id") or effective_config.model_id,
                        chat_config=effective_config,
                        conversation_id=conversation_id,
                    ),
                )

            # Token usage is recorded inside the graph itself by
            # token_usage_node (runs for every chat_graph caller, not just
            # this handler) and attached to the final message as
            # metadata["usage"], which response_metadata already carries.

        except asyncio.CancelledError:
            if live_turn is not None and self._live_turns.get(conversation_id) is live_turn:
                del self._live_turns[conversation_id]
            # WS teardown / server shutdown: still close out a half-finished
            # tool loop so the conversation doesn't look pending forever.
            if thread_id is not None:
                await self._close_interrupted_turn(thread_id)
            raise
        except Exception as e:
            logger.error(f"Error processing chat message: {str(e)}")
            self._total_errors += 1

            if unrecorded_turn_usage is not None:
                await self._persist_failed_turn_usage(unrecorded_turn_usage)

            if thread_id is not None:
                await self._close_interrupted_turn(thread_id)

            # Send error to user. ModelInvocationError (raised by
            # graph/nodes/llm_call.py when Bedrock rejects a specific model's
            # request) carries a specific, actionable reason -- surface it
            # verbatim rather than flattening it into _create_error_response()'s
            # generic "model" bucket ("I'm having trouble with the AI model.
            # Please try again in a moment."), which hides exactly the detail
            # (e.g. "requires a cross-region inference profile ID") a user
            # picking a model from the settings sidebar needs to see.
            if isinstance(e, (ModelInvocationError, ArtifactError)):
                error_response = f"⚠️ {e}"
            else:
                error_response = self._create_error_response(str(e))
            await self._send_turn_frame(
                websocket,
                conversation_id,
                {
                    "type": "ai_response",
                    "message": error_response,
                    "error": True,
                    "conversation_id": conversation_id,
                    "timestamp": datetime.now().isoformat(),
                },
                live_turn,
                finish=True,
            )

    async def _create_conversation(self, websocket: WebSocket, session: ChatSession) -> Optional[str]:
        """Create, attach and announce the conversation of ``session``'s first turn; ``None`` if the store failed.

        Persistence is optional: on a store failure the turn uses ``session_id`` as its thread and the
        next turn tries again. Done under the lock deletes take, so a delete-all that ran first leaves
        the new conversation alone, and one that runs after removes it and detaches this tab.
        """
        conversation_id = str(uuid.uuid4())
        async with self._user_lock(session.user_id):
            try:
                await self.conversation_store.create_conversation(conversation_id, session.user_id)
            except Exception:
                logger.exception(
                    "Failed to create conversation for session=%s; "
                    "falling back to session_id as thread_id for this turn",
                    session.session_id,
                )
                return None
            session.metadata["conversation_id"] = conversation_id
            # Before the acknowledgement, which fails if the creating tab has gone: the row exists by now.
            verified_user_id = self._verified_user_id(websocket, session)
            if self._other_sessions(verified_user_id, websocket):
                await self._publish_conversation_update(websocket, verified_user_id, conversation_id)
            await self._send_bounded(
                websocket,
                {
                    "type": "conversation_created",
                    "conversation_id": conversation_id,
                    "timestamp": datetime.now().isoformat(),
                },
                _OWN_SEND_TIMEOUT_SECONDS,
                log_errors=True,
            )
        return conversation_id

    def in_progress(self, thread_id: str) -> bool:
        """Whether a chat turn is currently running for ``thread_id`` in this process."""
        return self._in_flight_threads.get(thread_id, 0) > 0

    def _turn_viewers(self, live: _LiveTurn, conversation_id: str) -> List[WebSocket]:
        """The user's other sockets that have ``conversation_id`` open. Call with its thread lock held."""
        if live.user_id is None:
            return []
        return [
            s.websocket
            for s in self._signed_in_sessions(live.user_id, excluding=live.origin)
            if s.websocket not in live.caught_up and s.metadata.get("conversation_id") == conversation_id
        ]

    def _signed_in_as(self, websocket: WebSocket, user_id: Optional[str]) -> bool:
        """Whether ``websocket`` is, right now, a signed-in connection of ``user_id``."""
        if not user_id:
            return False
        return any(
            s.websocket is websocket and self._still_signed_in(s)
            for s in self.session_manager.sessions_for_user(user_id)
        )

    def _verified_user_id(self, websocket: WebSocket, session: ChatSession) -> Optional[str]:
        """``session``'s user id if the server verified it and it is still signed in, else ``None``.

        A ``user_id`` the client merely claimed (the ``?user_id=`` parameter) lets a connection work
        on its own; only a verified one may change what the user's other connections see or hold.
        """
        return session.user_id if self._signed_in_as(websocket, session.user_id) else None

    def _signed_in_sessions(self, user_id: str, excluding: Optional[WebSocket] = None) -> List[ChatSession]:
        """The live sessions of ``user_id``, other than the one on ``excluding``, still signed in right now."""
        return [
            s
            for s in self.session_manager.sessions_for_user(user_id)
            if s.websocket is not excluding and self._still_signed_in(s)
        ]

    def _still_signed_in(self, session: ChatSession) -> bool:
        """Whether ``session`` is still signed in; if its SSO session ended elsewhere, sign it out and tell it.

        A shared SSO session can be logged out or expire through another connection, which leaves
        this one's credentials in place until it next sends a chat. Told now, a tab following a turn
        it will no longer be sent stops waiting for its answer.
        """
        if self._sso_session_alive(session):
            return True
        session.credentials = None
        session.verified_credentials = None
        session.auth_handler = None
        self._reset_artifacts(session)
        self._spawn_background_task(self._send_auth_expired(session.websocket))
        return False

    async def _send_auth_expired(self, websocket: WebSocket) -> None:
        try:
            await self._send_bounded(
                websocket,
                {
                    "type": "auth_expired",
                    "message": "Your SSO session has expired. Please log in again.",
                    "redirect_url": f"{self.config.chat_endpoint}/auth/sso/login",
                    "timestamp": datetime.now().isoformat(),
                },
                _FOLLOWER_SEND_TIMEOUT_SECONDS,
            )
        except WebSocketError:
            logger.debug("Could not tell a closed or stalled socket its SSO session expired")

    def _sso_session_alive(self, session: ChatSession) -> bool:
        credentials = session.credentials
        if (
            credentials is None
            or credentials.auth_type != AuthType.SSO
            or not self.sso_session_store
            or not credentials.session_token
        ):
            return True
        sso_session_id = _get_sso_session_store_class().validate_session_token(
            credentials.session_token, self.config.sso_session_secret
        )
        return bool(sso_session_id) and self.sso_session_store.get_session(sso_session_id) is not None

    def _can_follow(self, live: _LiveTurn, websocket: WebSocket) -> bool:
        """Whether ``websocket`` is sent the frames of ``live``: its origin, or a signed-in tab of its user.

        Any other connection (a ``user_id`` that was never verified, a signed-out tab) must not be
        told that the frames follow, or it would wait for an answer that never comes.
        """
        if websocket is live.origin:
            return self._origin_is_still_sender(live)
        return self._signed_in_as(websocket, live.user_id)

    def _origin_is_still_sender(self, turn: _LiveTurn) -> bool:
        """Whether the socket that started ``turn`` is still the user it started it as.

        It can sign out, or sign in as someone else, while its turn runs; what the turn sends
        from then on is the earlier user's.
        """
        if turn.sender is not None and turn.sender.user_id != turn.sender_user_id:
            return False
        return turn.user_id is None or self._signed_in_as(turn.origin, turn.user_id)

    async def _send_bounded(
        self, websocket: WebSocket, frame: Dict[str, Any], timeout: float, log_errors: bool = False
    ) -> None:
        """Send ``frame``, closing the socket instead of waiting on it for more than ``timeout`` seconds.

        For sends made while a conversation or user lock is held. Raises ``WebSocketError`` when the
        frame was not sent; a socket closed this way is refused at once from then on.
        """
        if websocket in self._stalled_followers:
            raise WebSocketError("Connection stopped reading its frames")
        try:
            await asyncio.wait_for(self._send_message(websocket, frame, log_errors=log_errors), timeout)
        except asyncio.TimeoutError:
            logger.warning("Closing a connection that stopped reading its frames")
            self._stalled_followers.add(websocket)
            self._spawn_background_task(self._close_stalled(websocket))
            raise WebSocketError("Connection stopped reading its frames") from None

    async def _send_to_viewers(
        self,
        viewers: List[WebSocket],
        frames: List[Dict[str, Any]],
        user_id: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> None:
        """Send ``frames`` to each viewer, closing one that stops reading rather than waiting on it.

        With ``user_id``, a viewer is checked before every frame and skipped once it is no longer a
        signed-in connection of that user: it can sign out between two of its frames.
        """
        await self._deliver([(viewer, frames) for viewer in viewers], user_id=user_id, timeout=timeout)

    async def _deliver(
        self,
        deliveries: List[Tuple[WebSocket, List[Dict[str, Any]]]],
        user_id: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> None:
        """``_send_to_viewers`` with each socket given its own frames.

        A socket gets its frames in order; the sockets are sent to at the same time, so those that
        stop reading cost the caller, and the lock it holds, one timeout between them rather than one each.
        """
        bound = _FOLLOWER_SEND_TIMEOUT_SECONDS if timeout is None else timeout

        async def send(viewer: WebSocket, frames: List[Dict[str, Any]]) -> None:
            try:
                for frame in frames:
                    if user_id is not None and not self._signed_in_as(viewer, user_id):
                        break
                    await self._send_bounded(viewer, frame, bound)
            except WebSocketError:
                logger.debug("Could not send a frame to a closed or stalled socket")

        if len(deliveries) == 1:
            await send(*deliveries[0])
        elif deliveries:
            await asyncio.gather(*(send(viewer, frames) for viewer, frames in deliveries))

    @staticmethod
    async def _close_stalled(websocket: WebSocket) -> None:
        # The client reconnects and reloads, catching up on what it missed.
        try:
            await websocket.close(code=1013)
        except Exception:
            logger.debug("Could not close a stalled connection", exc_info=True)

    def _other_sessions(self, user_id: Optional[str], websocket: WebSocket) -> List[ChatSession]:
        """The signed-in sessions of ``user_id`` other than the one on ``websocket``.

        ``user_id`` is the verified identity of whoever made the change (``_verified_user_id``, or a
        running turn's ``user_id``); ``None`` for an unverified one, which reaches nobody else.
        """
        if not user_id:
            return []
        return self._signed_in_sessions(user_id, excluding=websocket)

    async def _send_to_other_sessions(
        self, user_id: Optional[str], websocket: WebSocket, frame: Dict[str, Any]
    ) -> None:
        await self._send_to_viewers(
            [s.websocket for s in self._other_sessions(user_id, websocket)], [frame], user_id=user_id
        )

    def _detach_other_sessions(
        self, user_id: Optional[str], websocket: WebSocket, deleted: Optional[Set[str]]
    ) -> List[Tuple[WebSocket, bool]]:
        """Detach the user's other sessions from deleted conversations (``None``: all of them).

        ``user_id`` is the deleting connection's verified identity; ``None`` leaves every other
        connection alone. Returns each other socket with whether its active conversation was
        deleted; the caller's send tells only those still signed in.
        """
        if not user_id:
            return []
        sockets = []
        # Signed out or not: a tab that signs in again on its socket keeps its conversation, and its
        # next chat would go to the deleted one.
        for other in self.session_manager.connections_for_user(user_id):
            if other.websocket is websocket:
                continue
            active = other.metadata.get("conversation_id")
            detached = active is not None and (deleted is None or active in deleted)
            if detached:
                other.metadata["conversation_id"] = None
                other.metadata.pop("feedback_meta", None)
            sockets.append((other.websocket, detached))
        return sockets

    @staticmethod
    def _conversation_summary(conversation: Dict[str, Any]) -> Dict[str, Any]:
        """The documented WebSocket shape of a conversation, as listed by ``conversation_list``."""
        return {
            "id": conversation["id"],
            # Normalize a missing title to an empty string in the WebSocket list response.
            "title": conversation.get("title") or "",
            "updated_at": conversation.get("updated_at"),
            "message_count": conversation.get("message_count", 0),
        }

    async def _announce_conversation_update(
        self, websocket: WebSocket, user_id: Optional[str], conversation_id: str
    ) -> None:
        """Send the other connections of ``user_id`` (verified, see ``_other_sessions``) the current
        summary of ``conversation_id``. Best-effort."""
        if not user_id or not self._other_sessions(user_id, websocket):
            return
        # Read and sent under the lock deletes take: a summary read before a delete must not reach a
        # tab after that delete's notice, where it would put the conversation back in its list.
        async with self._user_lock(user_id):
            await self._publish_conversation_update(websocket, user_id, conversation_id)

    async def _publish_conversation_update(self, websocket: WebSocket, user_id: str, conversation_id: str) -> None:
        """``_announce_conversation_update`` for a caller that already holds the user's lock."""
        try:
            conversation = await self.conversation_store.get_conversation(conversation_id)
        except Exception:
            logger.warning("Could not read conversation_id=%s to update other tabs", conversation_id, exc_info=True)
            return
        if conversation is None:
            return
        await self._send_to_other_sessions(
            user_id,
            websocket,
            {
                "type": "conversation_updated",
                "conversation": self._conversation_summary(conversation),
                "timestamp": datetime.now().isoformat(),
            },
        )

    @staticmethod
    def _turn_started_frame(conversation_id: str, live: _LiveTurn) -> Dict[str, Any]:
        return {
            "type": "turn_started",
            "conversation_id": conversation_id,
            "message": live.user_message,
            "timestamp": live.started_at,
        }

    def _register_live_turn(
        self,
        websocket: WebSocket,
        session: ChatSession,
        conversation_id: str,
        user_message: str,
        first_frames: list[dict[str, Any]] | None = None,
    ) -> _LiveTurn:
        """Register the turn ``websocket`` starts on ``conversation_id``. Call with its thread lock held.

        ``first_frames`` replace the initial ``typing`` frame followers are sent and replayed.
        """
        now = datetime.now().isoformat()
        live = _LiveTurn(
            origin=websocket,
            user_id=self._verified_user_id(websocket, session),
            user_message=user_message,
            started_at=now,
            sender=session,
            sender_user_id=session.user_id,
        )
        for frame in first_frames or [
            {"type": "typing", "message": _THINKING_MESSAGE, "timestamp": now, "conversation_id": conversation_id}
        ]:
            live.record(frame)
        self._live_turns[conversation_id] = live
        return live

    async def _send_turn_frame(
        self,
        origin: WebSocket,
        conversation_id: Optional[str],
        frame: Dict[str, Any],
        turn: Optional[_LiveTurn],
        log_errors: bool = True,
        finish: bool = False,
        recorded: bool = False,
    ) -> None:
        """Send a frame of ``turn`` to the socket that started it and to every tab following it.

        ``turn`` is ``None`` for a request that never became a live turn (no conversation, or it
        failed before it was registered): its frame goes to ``origin`` alone, and never into the
        turn another tab may be running on the same conversation. ``finish`` says the frame ends
        the turn; it stops being live. ``recorded`` says the turn already holds the frame and its
        followers were sent it when it was registered: it goes to ``origin`` alone. A send to
        ``origin`` that fails raises ``WebSocketError`` once the followers have had the frame.
        """
        if conversation_id is None or turn is None:
            await self._send_message(origin, frame, log_errors=log_errors)
            return
        async with self._thread_lock(conversation_id):
            viewers: List[WebSocket] = []
            if not recorded and self._live_turns.get(conversation_id) is turn:
                viewers = self._turn_viewers(turn, conversation_id)
                if finish:
                    del self._live_turns[conversation_id]
                else:
                    turn.record(frame)
            await self._send_to_viewers(viewers, [frame], user_id=turn.user_id)
            # It reloaded the conversation once the answer was checkpointed, so its history has it.
            if origin in turn.caught_up:
                return
            # No longer the user that sent it: the rest of the turn is not this connection's to see.
            if not self._origin_is_still_sender(turn):
                return
            # Bounded like a follower's: the lock is held, and a load waiting for it holds the user's.
            await self._send_bounded(origin, frame, _OWN_SEND_TIMEOUT_SECONDS, log_errors=log_errors)

    def _thread_lock(self, thread_id: str) -> asyncio.Lock:
        lock = self._thread_locks.get(thread_id)
        if lock is None:
            lock = asyncio.Lock()
            self._thread_locks[thread_id] = lock
        return lock

    def _user_lock(self, user_id: str) -> asyncio.Lock:
        lock = self._user_locks.get(user_id)
        if lock is None:
            lock = asyncio.Lock()
            self._user_locks[user_id] = lock
        return lock

    async def _close_interrupted_turn(self, thread_id: str) -> None:
        """Persist a closing assistant message if the checkpoint ends mid tool-loop.

        A turn that fails or is cancelled between tool calls leaves its tool
        messages checkpointed with no final assistant reply, which clients
        read as "still working". Best-effort: failures are logged, not raised.
        """
        cfg: Dict[str, Any] = {"configurable": {"thread_id": thread_id}}
        try:
            async with self._thread_lock(thread_id):
                if self.in_progress(thread_id):
                    return
                checkpoint_state = await self.chat_graph.aget_state(cfg)
                messages = ((checkpoint_state.values or {}).get("messages") or []) if checkpoint_state else []
                closed = _close_dangling_tool_loop(messages)
                if closed is not None:
                    await self.chat_graph.aupdate_state(cfg, {"messages": closed})
        except Exception:
            logger.exception("Failed to persist closing message for interrupted turn (thread_id=%s)", thread_id)

    async def _handle_ping(self, websocket: WebSocket, data: Dict[str, Any]):
        """Handle ping message"""

        await self._send_message(websocket, {"type": "pong", "timestamp": datetime.now().isoformat()})

    async def _fetch_feedback_metadata(
        self,
        session: ChatSession,
        conversation_history: List[Dict[str, str]],
    ) -> Dict[str, Any]:
        """Call the optional enrichment endpoint and return its metadata dict.

        POSTs the session context and the already-filtered conversation history
        to ``config.feedback_metadata_enrichment_url`` and returns the JSON
        object the endpoint responds with, to be stored verbatim in
        ``FeedbackEntry.entry_metadata``.

        On any failure (network error, timeout, non-200 status, oversized or
        non-object body) the behaviour depends on
        ``config.feedback_metadata_enrichment_fail_on_error``: when True the
        error is re-raised as :class:`FeedbackError` (rejecting the
        submission); when False the error is logged at WARNING and an empty
        dict is returned so feedback collection still proceeds.
        """
        # Build the session payload field-by-field. Do NOT use
        # session.to_dict(): it emits duration_seconds (outside the contract)
        # and must never expose credentials / auth_handler.
        session_payload = {
            "session_id": session.session_id,
            "user_id": session.user_id,
            "user_agent": session.user_agent,
            "ip_address": session.ip_address,
            "metadata": session.metadata,
            "created_at": session.created_at.isoformat(),
            "last_activity": session.last_activity.isoformat(),
        }

        try:
            response = await self.http_client.post(
                self.config.feedback_metadata_enrichment_url,
                json={"session": session_payload, "conversation_history": conversation_history},
                # Per-request timeout override; do not rely on the global
                # self.http_client timeout for this call.
                timeout=self.config.feedback_metadata_enrichment_timeout,
            )

            if response.status_code != 200:
                raise ValueError(f"enrichment endpoint returned status {response.status_code}")

            metadata = response.json()
            if not isinstance(metadata, dict):
                raise ValueError("enrichment response body is not a JSON object")

            return metadata
        except Exception as exc:
            logger.warning(
                "Feedback metadata enrichment failed: %s (session=%s)",
                exc,
                session.session_id,
                exc_info=True,
            )
            if self.config.feedback_metadata_enrichment_fail_on_error:
                raise FeedbackError("Feedback metadata enrichment failed") from exc
            return {}

    async def _handle_feedback_message(self, websocket: WebSocket, data: Dict[str, Any]):
        """Handle a ``feedback`` message from the chat client.

        Validates the payload, recovers the original AI response context from
        session history (keyed by ``message_id``), enforces authorization,
        persists a :class:`FeedbackEntry` via the configured
        :class:`BaseFeedbackStore` backend (SQLite or Postgres, selected by
        :func:`autolangchat.db.create_feedback_store`), and
        replies with a ``feedback_ack`` envelope. Failures emit a
        dedicated ``feedback_error`` envelope (see
        :meth:`_send_feedback_error`).
        """
        # Best-effort: try to echo the client's message_id on every reply so
        # the UI can reconcile optimistic state. Missing/invalid payloads
        # may not have one — the client tolerates ``None``.
        #
        # Strict typing: only a *non-empty* ``str`` is accepted. A malicious
        # or buggy client could send a list/object/number, which would then
        # be echoed straight back into the JSON envelope and break the
        # browser handler (``CSS.escape`` / dataset comparisons expect a
        # string). We coerce anything else to ``None`` so the downstream
        # required-field check rejects the request with ``invalid_feedback``.
        raw_message_id = data.get("message_id") if isinstance(data, dict) else None
        message_id = raw_message_id if isinstance(raw_message_id, str) and raw_message_id else None

        if self.feedback_store is None:
            logger.warning(
                "Received feedback message but no FeedbackStore is configured; feedback collection is unavailable"
            )
            await self._send_feedback_error(
                websocket,
                "feedback_unavailable",
                "Feedback collection is not enabled",
                message_id=message_id,
            )
            return

        session = await self.session_manager.get_session(websocket)
        if not session:
            logger.warning("Received feedback message but session not found for websocket %s", websocket)
            await self._send_feedback_error(
                websocket,
                "feedback_unavailable",
                "Session not found",
                message_id=message_id,
            )
            return

        # Authorization (stub by default; access-control task swaps in the
        # real implementation).
        if not self.feedback_authorizer.can_submit(session.user_id):
            logger.warning(
                "Feedback rejected: unauthorized user_id=%s session=%s",
                session.user_id,
                session.session_id,
            )
            await self._send_feedback_error(
                websocket,
                "unauthorized_feedback",
                "You are not authorized to submit feedback",
                message_id=message_id,
            )
            return

        rating_raw = data.get("rating")
        if not message_id or not rating_raw:
            logger.warning("Invalid feedback payload: missing message_id or rating (session=%s)", session.session_id)
            await self._send_feedback_error(
                websocket,
                "invalid_feedback",
                "message_id and rating are required",
                message_id=message_id,
            )
            return

        try:
            rating = Rating(rating_raw)
        except ValueError:
            logger.warning("Invalid feedback payload: unknown rating %r (session=%s)", rating_raw, session.session_id)
            await self._send_feedback_error(
                websocket,
                "invalid_feedback",
                f"Unknown rating: {rating_raw!r}",
                message_id=message_id,
            )
            return

        # Recover the original assistant response by message_id from the
        # LangGraph checkpoint (source of truth for conversation history).
        thread_id = self._active_thread_id(session)
        if thread_id is None:
            await self._send_feedback_error(
                websocket,
                "no_active_conversation",
                "No active conversation. Start chatting or load a conversation first.",
                message_id=message_id,
            )
            return
        cfg: Dict[str, Any] = {"configurable": {"thread_id": thread_id}}
        checkpoint_state = await self.chat_graph.aget_state(cfg)
        messages: List[Dict[str, Any]] = (checkpoint_state.values or {}).get("messages", []) if checkpoint_state else []
        ai_message_dict = next(
            (
                m
                for m in messages
                if m.get("metadata", {}).get("message_id") == message_id and m.get("role") == "assistant"
            ),
            None,
        )
        if ai_message_dict is None:
            await self._send_feedback_error(
                websocket,
                "invalid_feedback",
                f"No assistant message found for message_id={message_id!r}",
                message_id=message_id,
            )
            return

        # Slice the preceding conversation context window for feedback
        max_context = self.config.feedback_max_history_context
        conversation_history: List[Dict[str, str]] = []

        if max_context > 0:
            ai_idx = next(
                (
                    i
                    for i, m in enumerate(messages)
                    if m.get("metadata", {}).get("message_id") == message_id and m.get("role") == "assistant"
                ),
                -1,
            )
            if ai_idx > 0:
                preceding = [
                    {"role": m.get("role", ""), "content": m.get("content", "")}
                    for m in messages[:ai_idx]
                    if m.get("role") in ("user", "assistant")
                ]
                conversation_history = preceding[-max_context:]

        # Recover query and kb_sources from per-turn feedback metadata stored
        # in the live session object.  Fall back to scanning preceding history
        # when the session was reconnected after the turn (feedback_meta lost).
        fb_meta = session.metadata.get("feedback_meta", {}).get(message_id, {})
        query = fb_meta.get("query", "")
        if not query:
            # Scan backwards for the preceding user message
            ai_idx = next(
                (i for i, m in enumerate(messages) if m.get("metadata", {}).get("message_id") == message_id),
                -1,
            )
            for i in range(ai_idx - 1, -1, -1):
                if messages[i].get("role") == "user":
                    query = messages[i].get("content", "")
                    break

        kb_sources = fb_meta.get("kb_sources", [])
        model_id_from_msg = ai_message_dict.get("metadata", {}).get("model_id")
        feedback_model_id = model_id_from_msg or self.config.model_id
        # Optional pluggable metadata enrichment (no-op when URL is unset).
        entry_metadata: Dict[str, Any] = {}
        if self.config.feedback_metadata_enrichment_url is not None:
            try:
                entry_metadata = await self._fetch_feedback_metadata(session, conversation_history)
            except FeedbackError as exc:
                await self._send_feedback_error(websocket, "feedback_error", str(exc), message_id=message_id)
                return

        normalized_user_id = (session.user_id or "").strip()
        effective_user_id = normalized_user_id or "anonymous"
        try:
            entry = FeedbackEntry(
                session_id=session.session_id,
                user_id=effective_user_id,
                query=query,
                ai_response=ai_message_dict.get("content") or "",
                rating=rating,
                score=data.get("score"),
                correction_text=data.get("correction_text"),
                user_comment=data.get("user_comment"),
                kb_sources_used=kb_sources,
                model_id=feedback_model_id,
                provider_id=model_ref_for(feedback_model_id).provider_id,
                conversation_history=conversation_history,
                entry_metadata=entry_metadata,
            )
        except ValidationError as exc:
            # Pydantic v2 ValidationError is NOT a ValueError subclass; surface
            # a concise message rather than the full multi-error dump.
            first = exc.errors()[0] if exc.errors() else {"loc": (), "msg": "invalid feedback payload"}
            loc = ".".join(str(p) for p in first.get("loc", ())) or "payload"
            logger.warning("Feedback payload validation error: %s (session=%s)", exc, session.session_id)
            await self._send_feedback_error(
                websocket,
                "invalid_feedback",
                f"{loc}: {first.get('msg', 'invalid value')}",
                message_id=message_id,
            )
            return
        except ValueError as exc:
            logger.warning("Feedback payload validation error: %s (session=%s)", exc, session.session_id)
            await self._send_feedback_error(websocket, "invalid_feedback", str(exc), message_id=message_id)
            return

        try:
            persisted = await self.feedback_store.create(entry)
            logger.info(
                "Feedback persisted: entry_id=%s session=%s rating=%s",
                persisted.id,
                session.session_id,
                rating.value,
            )
        except (FeedbackError, InvalidStatusTransitionError, UnauthorizedFeedbackError) as exc:
            logger.warning("Feedback persistence failed: %s (session=%s)", exc, session.session_id)
            await self._send_feedback_error(websocket, "feedback_error", str(exc), message_id=message_id)
            return
        except Exception:  # pragma: no cover - defensive
            # Do NOT echo str(exc) to the client: psycopg/driver errors can
            # leak SQL fragments, constraint names, table names, etc. Log the
            # detail server-side and return a generic message.
            logger.exception("Unexpected error persisting feedback (session=%s)", session.session_id)
            self._total_errors += 1
            await self._send_feedback_error(
                websocket,
                "feedback_error",
                "Internal error while processing feedback",
                message_id=message_id,
            )
            return

        await self._send_message(
            websocket,
            {
                "type": "feedback_ack",
                "message_id": message_id,
                "feedback_id": str(persisted.id),
                "status": persisted.review_status.value,
                "timestamp": datetime.now().isoformat(),
            },
        )

    async def _send_feedback_error(
        self,
        websocket: WebSocket,
        code: str,
        message: str,
        *,
        message_id: Optional[str] = None,
    ) -> None:
        """Send a ``feedback_error`` envelope matching the chat-client contract.

        The client's ``_handleFeedbackError`` reads ``data.message_id`` (to
        locate the optimistic indicator) and ``data.message`` (to display
        inline). ``code`` is retained for programmatic branching and is
        purely additive — the legacy generic ``{type: "error", code,
        detail}`` envelope is no longer used for feedback failures.
        """
        payload: Dict[str, Any] = {
            "type": "feedback_error",
            "code": code,
            "message": message,
            "timestamp": datetime.now().isoformat(),
        }
        if message_id is not None:
            payload["message_id"] = message_id
        await self._send_message(websocket, payload)

    async def _handle_history_request(self, websocket: WebSocket, data: Dict[str, Any]):
        """Handle history request"""

        session = await self.session_manager.get_session(websocket)
        if not session:
            logger.warning("Session not found for websocket %s", websocket)
            await self._send_error(websocket, "Session not found")
            return

        thread_id = self._active_thread_id(session)
        if thread_id is None:
            await self._send_error(websocket, "No active conversation. Start chatting or load a conversation first.")
            return

        cfg: Dict[str, Any] = {"configurable": {"thread_id": thread_id}}
        checkpoint_state = await self.chat_graph.aget_state(cfg)
        raw_messages: List[Dict[str, Any]] = (
            (checkpoint_state.values or {}).get("messages", []) if checkpoint_state else []
        )

        raw_messages = with_final_usage(raw_messages, await self._final_usage(session.metadata.get("conversation_id")))
        history = self._format_history_messages(raw_messages)

        await self._send_message(
            websocket,
            {
                "type": "history",
                "messages": history,
                "timestamp": datetime.now().isoformat(),
            },
        )

    async def _handle_clear_history(self, websocket: WebSocket, data: Dict[str, Any]):
        """Handle clear history request"""

        session = await self.session_manager.get_session(websocket)
        if not session:
            await self._send_error(websocket, "Session not found")
            return

        thread_id = self._active_thread_id(session)
        if thread_id is None:
            await self._send_error(websocket, "No active conversation. Start chatting or load a conversation first.")
            return

        cfg: Dict[str, Any] = {"configurable": {"thread_id": thread_id}}
        # A running turn would checkpoint the history it already read plus its
        # answer, undoing the clear. Refused with a ``conversation_error`` so
        # clients do not mistake it for a failure of that running turn. The
        # lock keeps a turn from starting between the check and the write.
        async with self._thread_lock(thread_id):
            if self.in_progress(thread_id):
                await self._send_conversation_error(
                    websocket,
                    "turn_in_progress",
                    "Wait for the current reply to finish before clearing the conversation.",
                    conversation_id=None if thread_id == session.session_id else thread_id,
                )
                return
            await self.chat_graph.aupdate_state(cfg, {"messages": [], "metadata": {}})
            self._purge_thread_artifacts(thread_id, session.user_id)
        # Clear in-memory feedback metadata for this session too
        session.metadata.pop("feedback_meta", None)

        await self._send_message(
            websocket,
            {
                "type": "history_cleared",
                "message": "Conversation history cleared",
                "timestamp": datetime.now().isoformat(),
            },
        )

    # ------------------------------------------------------------------
    # Dynamic parameter overrides
    # ------------------------------------------------------------------

    def _purge_thread_artifacts(self, thread_id: str, user_id: Optional[str]) -> None:
        store = getattr(self.session_manager, "artifact_store", None)
        if isinstance(store, ArtifactStore):
            store.delete_thread(thread_id, user_id)

    def _deactivate_artifacts(self, session: ChatSession) -> None:
        store = getattr(self.session_manager, "artifact_store", None)
        if isinstance(store, ArtifactStore):
            store.deactivate(session.connection_id)

    def _leave_conversation_artifacts(self, session: ChatSession) -> None:
        """Revoke the scope of the conversation the tab leaves, unless a turn of this tab is still using it.

        That turn revokes it when it ends (``_end_artifact_turn``); revoking it now would fail the turn as soon as
        it archives a message.
        """
        store = getattr(self.session_manager, "artifact_store", None)
        thread_id = self._active_thread_id(session)
        if (
            isinstance(store, ArtifactStore)
            and thread_id is not None
            and not self._artifact_turns.get((session.connection_id, thread_id))
        ):
            store.deactivate(session.connection_id, thread_id)

    def _end_artifact_turn(self, session: ChatSession, thread_id: str) -> None:
        """Release the artifact scope a turn ran with, revoking it if the tab has left the turn's conversation."""
        key = (session.connection_id, thread_id)
        remaining = self._artifact_turns.get(key, 1) - 1
        if remaining > 0:
            self._artifact_turns[key] = remaining
            return
        self._artifact_turns.pop(key, None)
        store = getattr(self.session_manager, "artifact_store", None)
        if isinstance(store, ArtifactStore) and self._active_thread_id(session) != thread_id:
            store.deactivate(session.connection_id, thread_id)

    @staticmethod
    def _keep_feedback_meta(session: ChatSession, thread_id: Optional[str]) -> None:
        """Drop the per-turn feedback cache of every conversation but ``thread_id`` (all of it for ``None``)."""
        cached = session.metadata.pop("feedback_meta", None)
        kept = {
            message_id: meta
            for message_id, meta in (cached or {}).items()
            if thread_id is not None and meta.get("thread_id") == thread_id
        }
        if kept:
            session.metadata["feedback_meta"] = kept

    def _reset_artifacts(self, session: ChatSession) -> None:
        store = getattr(self.session_manager, "artifact_store", None)
        if isinstance(store, ArtifactStore):
            store.delete_session(session.connection_id)
            store.register_connection(session.connection_id, session.user_id)

    def _apply_config_overrides(
        self, session: ChatSession, raw_overrides: Any, override_mode: Any
    ) -> tuple[Dict[str, Any], List[str]]:
        """Validate ``raw_overrides`` against ``self.config`` and, when
        ``override_mode == "session"``, persist the valid ones onto
        ``session.metadata["config_overrides"]`` so they apply to subsequent
        turns until changed or cleared (``config_reset``).

        ``raw_overrides``/``override_mode`` come directly from untrusted
        WebSocket JSON, so their *runtime* type/value is not guaranteed to
        match the annotations a well-behaved client would send -- a client
        could send a list, string, number, etc. for ``config_overrides``, or
        an arbitrary string for ``override_mode``. Both are validated here
        (rather than assumed) so a malformed payload is rejected gracefully
        with a clear reason instead of raising (which would otherwise abort
        the *entire* chat turn, not just the malformed override).

        Returns the ``(valid_overrides, rejection_reasons)`` for *this call
        only* — not the full merged/active set (see ``session.metadata.get(
        "config_overrides", {})`` for that).
        """
        if not raw_overrides:
            return {}, []

        if not isinstance(raw_overrides, dict):
            return {}, [f"config_overrides must be a JSON object, got {type(raw_overrides).__name__}"]

        if override_mode not in ("message", "session"):
            return {}, [f"override_mode must be 'message' or 'session', got {override_mode!r}"]

        session_overrides = session.metadata.get("config_overrides", {})
        valid_overrides, rejection_reasons = self.config.validate_overrides(
            raw_overrides, current_model_id=session_overrides.get("model_id")
        )

        if override_mode == "session" and valid_overrides:
            session_overrides = session.metadata.setdefault("config_overrides", {})
            if "model_id" in valid_overrides and "provider" not in valid_overrides:
                # The provider follows the newly selected model.
                session_overrides.pop("provider", None)
            session_overrides.update(valid_overrides)

        return valid_overrides, rejection_reasons

    def _stale_selection_reason(self, overrides: Dict[str, Any]) -> Optional[str]:
        """Notice when the selected provider or model is no longer available (e.g. removed from the provider list)."""
        if "model_id" in overrides:
            reason = model_unavailable_reason(overrides["model_id"], self.config)
        elif "provider" in overrides:
            reason = provider_unavailable_reason(overrides["provider"], self.config)
        else:
            return None
        return f"{reason}; this turn uses the default provider and model" if reason else None

    async def _handle_config_update(self, websocket: WebSocket, data: Dict[str, Any]):
        """Handle a ``config_update`` message: validate dynamic parameter
        overrides and (by default) persist them on the session, without
        triggering a chat turn. Responds with ``config_updated`` confirming
        the full set of currently active session overrides.
        """
        session = await self.session_manager.get_session(websocket)
        if not session:
            await self._send_error(websocket, "Session not found")
            return

        raw_overrides: Any = data.get("config_overrides") or {}
        override_mode = data.get("override_mode", "session")

        valid_overrides, rejection_reasons = self._apply_config_overrides(session, raw_overrides, override_mode)
        logger.debug(
            "config_update: mode=%s raw=%s -> applied=%s rejected=%s active_session_overrides=%s",
            override_mode,
            raw_overrides,
            valid_overrides,
            rejection_reasons,
            session.metadata.get("config_overrides", {}),
        )

        # Only session-scoped overrides are persisted -- a per-message
        # override is deliberately transient.
        if override_mode == "session":
            await self._persist_user_settings(session, session.metadata.get("config_overrides", {}))

        await self._send_message(
            websocket,
            {
                "type": "config_updated",
                "active_overrides": session.metadata.get("config_overrides", {}),
                "applied_overrides": valid_overrides,
                "rejected_overrides": rejection_reasons,
                "timestamp": datetime.now().isoformat(),
            },
        )

    async def _handle_config_reset(self, websocket: WebSocket, data: Dict[str, Any]):
        """Handle a ``config_reset`` message: clear all session-level dynamic
        parameter overrides, reverting subsequent turns to global config
        defaults. Responds with ``config_updated`` (empty active overrides).

        For authenticated users with settings persistence enabled the stored
        row is emptied rather than deleted, so the next connect reads an
        existing "no overrides" row instead of racing a missing one.
        """
        session = await self.session_manager.get_session(websocket)
        if not session:
            await self._send_error(websocket, "Session not found")
            return

        session.metadata.pop("config_overrides", None)

        await self._persist_user_settings(session, {})

        await self._send_message(
            websocket,
            {
                "type": "config_updated",
                "active_overrides": {},
                "applied_overrides": {},
                "rejected_overrides": [],
                "timestamp": datetime.now().isoformat(),
            },
        )

    # ------------------------------------------------------------------
    # Persisted per-user settings (XMGPLAT-11193)
    # ------------------------------------------------------------------

    def _user_settings_persistence_active(self, session: ChatSession) -> bool:
        """Return True when ``session``'s config overrides should be persisted.

        Requires the feature to be enabled, dynamic overrides to be usable at
        all, an actual :class:`BaseUserSettingsStore` to be wired, *and* an
        authenticated ``user_id``. Anonymous connections and misconfigured or
        degraded deployments (flag enabled but the store failed to open) keep
        today's in-memory, session-scoped behaviour.
        """
        return bool(
            self.config.user_settings_persistence_enabled
            and self.config.enable_dynamic_overrides
            and self.user_settings_store is not None
            and session.user_id
        )

    async def _hydrate_user_settings(self, websocket: WebSocket) -> None:
        """Load the connecting user's persisted settings into the session.

        The row is created empty on first login (race safe — several tabs can
        connect at once) and only ever holds the parameters the user actually
        changed: storing a snapshot of the global defaults instead would pin
        every user to the values that happened to be configured the day they
        first logged in, so a later ``AUTOCHAT_MAX_TOKENS`` / ``AUTOCHAT_MODEL_ID``
        change would never reach them.

        The stored document is reconciled against the *current* config (a model
        that is no longer available, or a ``max_tokens`` above the selected
        model's cap, is dropped and reported rather than raising), written
        back, and pushed to the client so the sidebar renders the user's
        persisted values instead of ``override_defaults``.

        A store failure must never block chat: it is logged and the session
        falls back to the in-memory, session-scoped behaviour.
        """
        session = await self.session_manager.get_session(websocket)
        if not session or not self._user_settings_persistence_active(session):
            return

        try:
            row = await self.user_settings_store.get_or_create_settings(session.user_id)
        except Exception:
            logger.warning(
                "Failed to load persisted settings for user %s; falling back to session-only overrides.",
                session.user_id,
                exc_info=True,
            )
            return

        stored = row.get("settings") or {}
        valid_overrides, rejection_reasons = self.config.validate_overrides(stored)

        if valid_overrides:
            session.metadata["config_overrides"] = dict(valid_overrides)

        # Persist the reconciled document so stale/invalid keys don't come
        # back on every connect.
        if valid_overrides != stored:
            logger.info(
                "Reconciled persisted settings for user %s: dropped %s",
                session.user_id,
                rejection_reasons,
            )
            await self._persist_user_settings(session, valid_overrides)

        await self._send_message(
            websocket,
            {
                "type": "config_updated",
                "active_overrides": session.metadata.get("config_overrides", {}),
                "applied_overrides": valid_overrides,
                "rejected_overrides": rejection_reasons,
                "timestamp": datetime.now().isoformat(),
            },
        )

    async def _persist_user_settings(self, session: ChatSession, settings: Dict[str, Any]) -> None:
        """Write ``settings`` to the user's row, swallowing store failures.

        No-op for anonymous sessions and when persistence is disabled or the
        store is unavailable — settings persistence is best-effort and must
        never fail a chat turn or a sidebar update.
        """
        if not self._user_settings_persistence_active(session):
            return
        if "model_id" in settings:
            settings = {**settings, "provider": model_ref_for(settings["model_id"]).provider_id}
        try:
            await self.user_settings_store.set_settings(session.user_id, settings)
        except Exception:
            logger.warning(
                "Failed to persist settings for user %s; the change applies to this session only.",
                session.user_id,
                exc_info=True,
            )

    # ------------------------------------------------------------------
    # Conversation management (per-user, named, persisted conversations)
    # ------------------------------------------------------------------

    def _conversation_persistence_active_for_session(self, session: ChatSession) -> bool:
        """Return True when ``session`` should use a persisted conversation id as its LangGraph ``thread_id``.

        Requires the feature to be enabled, an actual :class:`BaseConversationStore`
        to be wired, *and* an authenticated ``user_id`` — matches the gate
        ``_handle_chat_message`` uses before lazily creating a conversation.
        Anonymous connections and misconfigured deployments (flag enabled but
        no store wired) keep the legacy ``session_id``-as-``thread_id``
        behavior everywhere (chat, feedback, history, clear) rather than only
        in ``_handle_chat_message`` — otherwise those other handlers would
        incorrectly report "no active conversation" for a thread that chat is
        still happily writing to under ``session.session_id``.
        """
        return (
            getattr(self.config, "conversation_persistence_enabled", False)
            and self.conversation_store is not None
            and bool(session.user_id and session.user_id.strip())
        )

    def _active_thread_id(self, session: ChatSession) -> Optional[str]:
        """Return the LangGraph ``thread_id`` for this connection's next graph operation.

        When conversation persistence is not active for this session (see
        :meth:`_conversation_persistence_active_for_session`), ``session.session_id``
        doubles as the ``thread_id`` (legacy behavior, unchanged). Otherwise the
        active conversation is tracked separately in
        ``session.metadata["conversation_id"]`` — ``None`` until the user
        has sent a chat message or loaded a conversation on this connection.
        """
        if not self._conversation_persistence_active_for_session(session):
            return session.session_id
        return session.metadata.get("conversation_id")

    async def _send_conversation_error(
        self,
        websocket: WebSocket,
        code: str,
        message: str,
        *,
        conversation_id: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> None:
        """Send a ``conversation_error`` envelope for conversation_* message handlers.

        Mirrors :meth:`_send_feedback_error`'s ``{type, code, message}``
        contract so the client can branch on ``code`` (e.g.
        ``conversation_persistence_disabled``, ``conversation_not_found``,
        ``conversation_history_unavailable``) rather than parsing free text.
        Pass ``timeout`` when a user or conversation lock is held (see ``_send_bounded``).
        """
        payload: Dict[str, Any] = {
            "type": "conversation_error",
            "code": code,
            "message": message,
            "timestamp": datetime.now().isoformat(),
        }
        if conversation_id is not None:
            payload["conversation_id"] = conversation_id
        if timeout is None:
            await self._send_message(websocket, payload)
        else:
            await self._send_bounded(websocket, payload, timeout, log_errors=True)

    @staticmethod
    def _format_history_messages(raw_messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Convert LangGraph checkpoint message dicts to the client-facing history shape."""
        return format_history_messages(raw_messages)

    async def _conversation_guard(self, websocket: WebSocket) -> Optional[ChatSession]:
        """Common preamble for every ``conversation_*`` message handler.

        Sends a ``conversation_error`` and returns ``None`` when conversation
        persistence isn't enabled/configured, the session can't be found, or
        the connection has no authenticated ``user_id`` (conversations are a
        per-user feature — there is no anonymous conversation list).
        """
        if not getattr(self.config, "conversation_persistence_enabled", False) or self.conversation_store is None:
            await self._send_conversation_error(
                websocket,
                "conversation_persistence_disabled",
                "Conversation persistence is not enabled on this server",
            )
            return None

        session = await self.session_manager.get_session(websocket)
        if not session:
            await self._send_error(websocket, "Session not found")
            return None

        if not session.user_id or not session.user_id.strip():
            await self._send_conversation_error(
                websocket,
                "unauthorized_conversation",
                "Authentication is required to use conversations",
            )
            return None

        return session

    def _spawn_background_task(self, coro: Any) -> "asyncio.Task[Any]":
        """Schedule ``coro`` as a fire-and-forget task and return it.

        Keeps a strong reference in ``self._background_tasks`` until the
        task completes (removed via a done-callback) so it isn't
        garbage-collected mid-flight — a well-known asyncio footgun for
        tasks with no other referent. The done-callback also retrieves the
        task's result/exception so a bug in a future fire-and-forget
        caller that doesn't handle its own exceptions internally still gets
        logged, rather than only surfacing as an easy-to-miss "Task
        exception was never retrieved" warning.
        """
        task = asyncio.create_task(coro)
        self._background_tasks.add(task)

        def _on_done(t: "asyncio.Task[Any]") -> None:
            self._background_tasks.discard(t)
            if t.cancelled():
                return
            exc = t.exception()
            if exc is not None:
                logger.error("Background task failed", exc_info=exc)

        task.add_done_callback(_on_done)
        return task

    def _spawn_title_task(
        self,
        websocket: WebSocket,
        conversation_id: str,
        messages: List[Dict[str, Any]],
        turn: Optional[_LiveTurn] = None,
        turn_usage: Optional[_PendingTurnUsage] = None,
    ) -> None:
        """Start auto-titling for ``conversation_id``, tracked so a rename can cancel it."""
        task = self._spawn_background_task(
            self._generate_and_apply_title(websocket, conversation_id, messages, turn, turn_usage)
        )
        self._pending_title_tasks[conversation_id] = task

        def _forget(t: "asyncio.Task[Any]") -> None:
            if self._pending_title_tasks.get(conversation_id) is t:
                del self._pending_title_tasks[conversation_id]

        task.add_done_callback(_forget)

    def _cancel_pending_title(self, conversation_id: str) -> None:
        """Cancel an in-flight auto-title task for ``conversation_id``, if any.

        Only reaches tasks in this process; the conditional write in
        ``_generate_and_apply_title`` covers renames from other workers or
        the REST API.
        """
        task = self._pending_title_tasks.pop(conversation_id, None)
        if task is not None and not task.done():
            task.cancel()

    def _build_title_llm_client(self, model_id: Optional[str] = None) -> Optional[Any]:
        """Build a lightweight LLM client for conversation-title generation.

        Uses ``model_id`` (see :meth:`_title_model_id`), or the configured
        title model. Returns ``None`` (triggering the truncated-first-message
        fallback in
        :func:`~autolangchat.conversation_titler.generate_conversation_title`)
        when titles are turned off (``conversation_title_enabled``), when the
        provider's SDK isn't installed or when client construction fails.
        """
        if not self.config.conversation_title_enabled:
            return None
        # Titles are short (5-8 words); sampling parameters are omitted, since
        # they don't help titles and some models reject temperature/top_p.
        params = ChatModelParams(max_tokens=60)
        try:
            return get_provider_registry(self.config).build_chat_model(model_id or self._title_model_id(), params)
        except ImportError:
            return None
        except Exception:
            logger.warning("Failed to build title-generation LLM client", exc_info=True)
            return None

    def _title_model_id(self, chat_model: Optional[str] = None) -> str:
        """The configured title model, else ``chat_model`` (the model of the turn being titled), else the default."""
        return self.config.conversation_title_model_id or chat_model or self.config.model_id

    async def _generate_and_apply_title(
        self,
        websocket: WebSocket,
        conversation_id: str,
        messages: List[Dict[str, Any]],
        turn: Optional[_LiveTurn] = None,
        turn_usage: Optional[_PendingTurnUsage] = None,
    ) -> None:
        """Fire-and-forget: title a freshly created conversation and notify the client.

        ``turn`` is the turn that created it. The owner's other tabs hear of the title only if
        the identity verified when that turn started is theirs; it is not verified again here,
        since the tab that sent the turn may have gone by now. That tab itself is told only
        while it is still the user it sent the turn as.

        Runs after the ``ai_response`` has already been sent so
        title-generation latency never delays the chat reply. Failures are
        logged and otherwise swallowed — an untitled conversation is a
        cosmetic issue, not a hard failure, and the client already has a
        working conversation either way.

        A manual rename always wins: generation is skipped if the
        conversation already has a title, the write only lands if the title
        is still unset, and ``conversation_titled`` is not sent otherwise.
        ``asyncio.CancelledError`` (from ``_cancel_pending_title``)
        propagates so the task ends as cancelled.

        With ``turn_usage``, the title call is recorded in the initiating
        turn's ledger and the turn is finalized (``usage_updated``) whether
        or not a title was generated. That frame reaches the same tabs as
        ``conversation_titled``.
        """
        try:
            conversation = await self.conversation_store.get_conversation(conversation_id)
            if conversation is None or conversation.get("title"):
                return
            title_model = self._title_model_id(turn_usage.model_id if turn_usage else None)
            llm_client = self._build_title_llm_client(title_model)
            title = await generate_conversation_title(
                llm_client,
                messages,
                usage_ledger=turn_usage.ledger if turn_usage else None,
                model_id=title_model,
            )
            owner = conversation.get("user_id")
            # Written and announced under the lock deletes take, so the title of a conversation
            # deleted meanwhile never reaches a tab after that delete's notice.
            async with self._user_lock(owner or ""):
                applied = await self.conversation_store.set_title_if_unset(conversation_id, title)
                if not applied:
                    logger.debug(
                        "Skipping auto-title for conversation_id=%s: title was set while generating",
                        conversation_id,
                    )
                    return
                titled = {
                    "type": "conversation_titled",
                    "conversation_id": conversation_id,
                    "title": title,
                    "timestamp": datetime.now().isoformat(),
                }
                if turn is not None and owner and owner == turn.user_id:
                    await self._send_to_other_sessions(owner, websocket, titled)
                if turn is None or self._origin_is_still_sender(turn):
                    await self._send_to_viewers([websocket], [titled], timeout=_OWN_SEND_TIMEOUT_SECONDS)
        except Exception:
            logger.warning("Conversation auto-titling failed for conversation_id=%s", conversation_id, exc_info=True)
        finally:
            if turn_usage is not None:
                await asyncio.shield(
                    self._spawn_background_task(self._finalize_turn_usage(websocket, turn_usage, turn))
                )

    async def _persist_failed_turn_usage(self, turn_usage: _PendingTurnUsage) -> None:
        """Best-effort final usage row for the calls a failed turn made before it raised."""
        chat_config = turn_usage.chat_config
        ledger = turn_usage.ledger
        if not ledger.events or self.token_usage_store is None or not chat_config.token_usage_enabled:
            return
        try:
            _, estimate = summarize_usage(ledger, final=True, pricing_table=chat_config.pricing_table)
            await persist_turn_usage(
                self.token_usage_store,
                ledger,
                session_id=turn_usage.session_id,
                user_id=turn_usage.user_id,
                model_id=turn_usage.model_id,
                provider_id=get_provider_registry(chat_config).resolve(turn_usage.model_id).provider_id,
                estimate=estimate,
                final=True,
                timeout=chat_config.token_usage_write_timeout,
            )
        except Exception:
            logger.warning("Failed to persist usage of failed turn_id=%s", ledger.turn_id, exc_info=True)

    async def _finalize_turn_usage(
        self, websocket: WebSocket, turn_usage: _PendingTurnUsage, turn: Optional[_LiveTurn] = None
    ) -> None:
        """Upsert the turn's final usage row (when enabled), keep the summary for history and send ``usage_updated``."""
        ledger = turn_usage.ledger
        if not ledger.events:
            return
        try:
            chat_config = turn_usage.chat_config
            summary, estimate = summarize_usage(ledger, final=True, pricing_table=chat_config.pricing_table)
            await self._keep_final_usage(turn_usage.conversation_id, ledger.turn_id, summary)
            if self.token_usage_store is not None and chat_config.token_usage_enabled:
                await persist_turn_usage(
                    self.token_usage_store,
                    ledger,
                    session_id=turn_usage.session_id,
                    user_id=turn_usage.user_id,
                    model_id=turn_usage.model_id,
                    provider_id=get_provider_registry(chat_config).resolve(turn_usage.model_id).provider_id,
                    estimate=estimate,
                    final=True,
                    timeout=chat_config.token_usage_write_timeout,
                )
            updated = {
                "type": "usage_updated",
                "message_id": ledger.turn_id,
                "usage": summary,
                "conversation_id": turn_usage.conversation_id,
                "timestamp": datetime.now().isoformat(),
            }
            # Same audience as the turn's ai_response: the verified sender's other tabs, then the origin.
            if turn is not None:
                await self._send_to_other_sessions(turn.user_id, websocket, updated)
            if turn is None or self._origin_is_still_sender(turn):
                await self._send_to_viewers([websocket], [updated], timeout=_OWN_SEND_TIMEOUT_SECONDS)
        except Exception:
            logger.warning("Failed to finalize usage for turn_id=%s", ledger.turn_id, exc_info=True)

    async def _keep_final_usage(self, conversation_id: Optional[str], message_id: str, usage: Dict[str, Any]) -> None:
        """Store the final summary beside the conversation, where history loads pick it up.

        The checkpointed message keeps its pending summary: rewriting the checkpoint here could
        overwrite a turn another worker is checkpointing.
        """
        if conversation_id is None or self.conversation_store is None:
            return
        try:
            await self.conversation_store.set_final_usage(conversation_id, message_id, usage)
        except Exception:
            logger.warning("Failed to keep final usage for turn_id=%s", message_id, exc_info=True)

    async def _final_usage(self, conversation_id: Optional[str]) -> Dict[str, Dict[str, Any]]:
        """Final usage summaries of ``conversation_id`` by message id; empty if unavailable."""
        if conversation_id is None or self.conversation_store is None:
            return {}
        try:
            final_usage = await self.conversation_store.get_final_usage(conversation_id)
        except Exception:
            logger.warning("Failed to read final usage for conversation_id=%s", conversation_id, exc_info=True)
            return {}
        return final_usage if isinstance(final_usage, dict) else {}

    async def _handle_conversation_list(self, websocket: WebSocket, data: Dict[str, Any]) -> None:
        """Handle a ``conversation_list`` request — return the user's conversations."""
        session = await self._conversation_guard(websocket)
        if session is None:
            return

        try:
            limit = int(data.get("limit", 50))
            offset = int(data.get("offset", 0))
        except (TypeError, ValueError):
            await self._send_conversation_error(
                websocket, "invalid_conversation_request", "limit and offset must be integers"
            )
            return
        if limit <= 0 or offset < 0:
            await self._send_conversation_error(
                websocket, "invalid_conversation_request", "limit must be positive and offset non-negative"
            )
            return
        if limit > _CONVERSATION_LIST_MAX_LIMIT:
            await self._send_conversation_error(
                websocket,
                "invalid_conversation_request",
                f"limit must be <= {_CONVERSATION_LIST_MAX_LIMIT}",
            )
            return

        # Read and sent under the lock deletes take: a list read before a delete must not reach the
        # tab after that delete's notice, where it would replace the roster with the deleted entry.
        async with self._user_lock(session.user_id):
            conversations = await self.conversation_store.list_conversations(
                session.user_id, limit=limit, offset=offset
            )
            # Project down to the documented WS shape ({id, title, updated_at,
            # message_count}) rather than forwarding the full store row —
            # user_id is redundant (always the caller's own id), and
            # created_at/metadata/is_archived aren't used by the client and
            # needlessly widen the response payload/surface area.
            projected = [self._conversation_summary(c) for c in conversations]

            await self._send_bounded(
                websocket,
                {
                    "type": "conversation_list",
                    "conversations": projected,
                    "timestamp": datetime.now().isoformat(),
                },
                _OWN_SEND_TIMEOUT_SECONDS,
                log_errors=True,
            )

    async def _handle_conversation_new(self, websocket: WebSocket, data: Dict[str, Any]) -> None:
        """Handle a ``conversation_new`` request — detach from any active conversation.

        Conversation creation stays lazy: no row is written here. The next
        chat message on this connection mints a brand-new ``thread_id`` and
        creates the conversation (see ``_handle_chat_message``).
        """
        session = await self._conversation_guard(websocket)
        if session is None:
            return

        self._leave_conversation_artifacts(session)
        session.metadata["conversation_id"] = None
        # Stale per-turn feedback cache from the previous conversation no
        # longer applies once we've detached from it.
        self._keep_feedback_meta(session, None)

    async def _handle_conversation_load(self, websocket: WebSocket, data: Dict[str, Any]) -> None:
        """Handle a ``conversation_load`` request — switch this connection to an existing conversation."""
        session = await self._conversation_guard(websocket)
        if session is None:
            return

        conversation_id = data.get("conversation_id")
        if not conversation_id or not isinstance(conversation_id, str):
            await self._send_conversation_error(
                websocket, "invalid_conversation_request", "conversation_id is required"
            )
            return

        async with self._user_lock(session.user_id):
            conversation = await self.conversation_store.get_conversation(conversation_id)
            # Do not distinguish "not found" from "belongs to another user" in
            # the response — that would let a client enumerate valid conversation
            # ids it doesn't own.
            if conversation is None or conversation.get("user_id") != session.user_id:
                await self._send_conversation_error(
                    websocket,
                    "conversation_not_found",
                    "Conversation not found",
                    conversation_id=conversation_id,
                    timeout=_OWN_SEND_TIMEOUT_SECONDS,
                )
                return

            cfg: Dict[str, Any] = {"configurable": {"thread_id": conversation_id}}
            # Held until this socket is caught up on a running turn, so none of its frames is missed or sent twice.
            async with self._thread_lock(conversation_id):
                checkpoint_state = await self.chat_graph.aget_state(cfg)
                checkpoint_values = checkpoint_state.values if checkpoint_state else None
                if not checkpoint_values:
                    if conversation.get("message_count", 0) > 0:
                        # This conversation has recorded turns, so a missing
                        # checkpoint means the process likely restarted with a
                        # non-persistent checkpointer (MemorySaver) — history was
                        # actually lost, distinct from "no messages yet".
                        await self._send_conversation_error(
                            websocket,
                            "conversation_history_unavailable",
                            "This conversation's message history is unavailable",
                            conversation_id=conversation_id,
                            timeout=_OWN_SEND_TIMEOUT_SECONDS,
                        )
                        return
                    # A brand-new conversation (e.g. created via REST POST, or the
                    # WebSocket lazy-create failed before the first ainvoke) that
                    # has never had a turn recorded — an empty history is the
                    # correct, loadable state here, not "unavailable".
                    raw_messages: List[Dict[str, Any]] = []
                else:
                    raw_messages = checkpoint_values.get("messages", [])

                live = self._live_turns.get(conversation_id)
                if live is not None and live.answered:
                    live.caught_up.add(websocket)
                    live = None
                elif live is not None and not self._can_follow(live, websocket):
                    # Not sent the turn's frames: it gets what is checkpointed and polls, as it
                    # does for a turn running on another worker.
                    live = None

                # Repairs conversations left mid tool-loop by a turn that never got
                # to close itself (process killed, or interrupted before this fix).
                # A recent tail may belong to a turn running on another worker.
                if live is None and not self.in_progress(conversation_id) and not has_recent_tool_loop(raw_messages):
                    closed = _close_dangling_tool_loop(raw_messages)
                    if closed is not None:
                        try:
                            await self.chat_graph.aupdate_state(cfg, {"messages": closed})
                            raw_messages = closed
                        except Exception:
                            logger.exception(
                                "Failed to close interrupted turn on load (conversation_id=%s)", conversation_id
                            )

                # A running turn is shown from its own frames below, not from what it has checkpointed so far.
                raw_messages = with_final_usage(raw_messages, await self._final_usage(conversation_id))
                history = self._format_history_messages(
                    raw_messages if live is None else _before_running_turn(raw_messages, live.user_message_id)
                )

                self._leave_conversation_artifacts(session)
                session.metadata["conversation_id"] = conversation_id
                # Only the loaded conversation's per-turn feedback cache still applies, including that of a
                # reply which finished while the tab was elsewhere.
                self._keep_feedback_meta(session, conversation_id)

                loaded = {
                    "type": "conversation_loaded",
                    "conversation_id": conversation_id,
                    "conversation": conversation,
                    "messages": history,
                    "in_progress": live is not None
                    or self.in_progress(conversation_id)
                    or has_recent_tool_loop(raw_messages),
                    # The turn's frames follow, so the client need not poll for it.
                    "live": live is not None,
                    "timestamp": datetime.now().isoformat(),
                }
                replay = [] if live is None else [self._turn_started_frame(conversation_id, live), *live.frames]
                # Bounded like a follower's: both locks are held, so a tab that stops reading must not keep them.
                await self._send_to_viewers([websocket], [loaded], timeout=_OWN_SEND_TIMEOUT_SECONDS)
                if live is not None:
                    # Checked before every frame, like the live ones: the tab can sign out while
                    # the history is going out. (No user to check for an unverified sender's own turn.)
                    await self._send_to_viewers(
                        [websocket], replay, user_id=live.user_id, timeout=_OWN_SEND_TIMEOUT_SECONDS
                    )

    async def _handle_conversation_delete(self, websocket: WebSocket, data: Dict[str, Any]) -> None:
        """Handle a ``conversation_delete`` request — remove one conversation's metadata row."""
        session = await self._conversation_guard(websocket)
        if session is None:
            return

        conversation_id = data.get("conversation_id")
        if not conversation_id or not isinstance(conversation_id, str):
            await self._send_conversation_error(
                websocket, "invalid_conversation_request", "conversation_id is required"
            )
            return

        async with self._user_lock(session.user_id):
            conversation = await self.conversation_store.get_conversation(conversation_id)
            if conversation is None or conversation.get("user_id") != session.user_id:
                await self._send_conversation_error(
                    websocket,
                    "conversation_not_found",
                    "Conversation not found",
                    conversation_id=conversation_id,
                    timeout=_OWN_SEND_TIMEOUT_SECONDS,
                )
                return

            await self.conversation_store.delete_conversation(conversation_id)
            self._purge_thread_artifacts(conversation_id, session.user_id)
            if session.metadata.get("conversation_id") == conversation_id:
                session.metadata["conversation_id"] = None
                session.metadata.pop("feedback_meta", None)
            verified_user_id = self._verified_user_id(websocket, session)
            others = self._detach_other_sessions(verified_user_id, websocket, {conversation_id})
            deleted = {
                "type": "conversation_deleted",
                "conversation_id": conversation_id,
                "timestamp": datetime.now().isoformat(),
            }
            # Told under the lock, so a tab cannot load another conversation before it hears of this
            # one; and before the acknowledgement, which fails if the deleting tab has gone.
            await self._send_to_viewers([other for other, _ in others], [deleted], user_id=verified_user_id)
            # Acknowledged under the lock too, so no later change reaches the deleting tab first.
            await self._send_bounded(websocket, deleted, _OWN_SEND_TIMEOUT_SECONDS, log_errors=True)

    async def _handle_conversation_delete_bulk(self, websocket: WebSocket, data: Dict[str, Any]) -> None:
        """Handle a ``conversation_delete_bulk`` request — delete a chosen subset of conversations.

        Unlike ``conversation_delete_all``, ``conversation_ids`` selects an
        arbitrary subset (the client's current multi-select). Ids that
        don't exist, or belong to another user, are silently skipped rather
        than causing the whole request to fail — the response's
        ``deleted_ids`` tells the client exactly what was removed so it can
        reconcile its local list.
        """
        session = await self._conversation_guard(websocket)
        if session is None:
            return

        conversation_ids = data.get("conversation_ids")
        if (
            not conversation_ids
            or not isinstance(conversation_ids, list)
            or not all(isinstance(cid, str) and cid for cid in conversation_ids)
        ):
            await self._send_conversation_error(
                websocket, "invalid_conversation_request", "conversation_ids must be a non-empty list of strings"
            )
            return

        # De-duplicate while preserving order in case the client sends dupes.
        unique_ids = list(dict.fromkeys(conversation_ids))
        if len(unique_ids) > _CONVERSATION_DELETE_BULK_MAX_IDS:
            await self._send_conversation_error(
                websocket,
                "invalid_conversation_request",
                f"conversation_ids must contain at most {_CONVERSATION_DELETE_BULK_MAX_IDS} ids",
            )
            return

        async with self._user_lock(session.user_id):
            deleted_ids = await self.conversation_store.delete_conversations(session.user_id, unique_ids)
            for deleted_id in deleted_ids:
                self._purge_thread_artifacts(deleted_id, session.user_id)

            active_conversation_id = session.metadata.get("conversation_id")
            active_conversation_deleted = active_conversation_id in deleted_ids
            if active_conversation_deleted:
                session.metadata["conversation_id"] = None
                session.metadata.pop("feedback_meta", None)

            verified_user_id = self._verified_user_id(websocket, session)
            others = self._detach_other_sessions(verified_user_id, websocket, set(deleted_ids)) if deleted_ids else []
            # Under the lock and before the acknowledgement, as for a single delete.
            await self._deliver(
                [
                    (
                        other,
                        [
                            {
                                "type": "conversation_bulk_deleted",
                                "deleted_ids": deleted_ids,
                                "active_conversation_deleted": detached,
                                # Not the reply to a bulk delete this connection may itself be waiting on.
                                "from_other_connection": True,
                                "timestamp": datetime.now().isoformat(),
                            }
                        ],
                    )
                    for other, detached in others
                ],
                user_id=verified_user_id,
            )
            await self._send_bounded(
                websocket,
                {
                    "type": "conversation_bulk_deleted",
                    "deleted_ids": deleted_ids,
                    "active_conversation_deleted": active_conversation_deleted,
                    "timestamp": datetime.now().isoformat(),
                },
                _OWN_SEND_TIMEOUT_SECONDS,
                log_errors=True,
            )

    async def _handle_conversation_delete_all(self, websocket: WebSocket, data: Dict[str, Any]) -> None:
        """Handle a ``conversation_delete_all`` request — remove all of the user's conversations."""
        session = await self._conversation_guard(websocket)
        if session is None:
            return

        async with self._user_lock(session.user_id):
            deleted_count = await self.conversation_store.delete_all_conversations(session.user_id)
            store = getattr(self.session_manager, "artifact_store", None)
            if isinstance(store, ArtifactStore):
                store.delete_user(session.user_id)
            session.metadata["conversation_id"] = None
            session.metadata.pop("feedback_meta", None)
            verified_user_id = self._verified_user_id(websocket, session)
            others = self._detach_other_sessions(verified_user_id, websocket, None)
            all_deleted = {
                "type": "conversation_all_deleted",
                "deleted_count": deleted_count,
                "timestamp": datetime.now().isoformat(),
            }
            # Under the lock and before the acknowledgement, as for a single delete.
            await self._send_to_viewers([other for other, _ in others], [all_deleted], user_id=verified_user_id)
            # A late acknowledgement would clear a conversation created since from the deleting tab's list.
            await self._send_bounded(websocket, all_deleted, _OWN_SEND_TIMEOUT_SECONDS, log_errors=True)

    async def _handle_conversation_rename(self, websocket: WebSocket, data: Dict[str, Any]) -> None:
        """Handle a ``conversation_rename`` request — set an explicit user-chosen title."""
        session = await self._conversation_guard(websocket)
        if session is None:
            return

        conversation_id = data.get("conversation_id")
        if not conversation_id or not isinstance(conversation_id, str):
            await self._send_conversation_error(
                websocket, "invalid_conversation_request", "conversation_id is required"
            )
            return

        title = data.get("title")
        if not title or not isinstance(title, str) or not title.strip():
            await self._send_conversation_error(
                websocket, "invalid_conversation_request", "title is required", conversation_id=conversation_id
            )
            return
        title = title.strip()

        # Checked, written, announced and acknowledged under the lock deletes take: neither the new
        # title of a conversation deleted meanwhile nor its acknowledgement reaches a tab after that
        # delete's notice, where it would put the conversation back in its list.
        async with self._user_lock(session.user_id):
            conversation = await self.conversation_store.get_conversation(conversation_id)
            found = conversation is not None and conversation.get("user_id") == session.user_id
            if found:
                # Stop any in-flight auto-title before writing, so it can't land
                # (or notify the client) after the user's chosen title.
                self._cancel_pending_title(conversation_id)
                try:
                    await self.conversation_store.update_conversation(conversation_id, title=title)
                except ConversationNotFoundError:
                    found = False
            if not found:
                await self._send_conversation_error(
                    websocket,
                    "conversation_not_found",
                    "Conversation not found",
                    conversation_id=conversation_id,
                    timeout=_OWN_SEND_TIMEOUT_SECONDS,
                )
                return

            renamed = {
                "type": "conversation_renamed",
                "conversation_id": conversation_id,
                "title": title,
                "timestamp": datetime.now().isoformat(),
            }
            # Before the acknowledgement, which fails if the renaming tab has gone.
            await self._send_to_other_sessions(self._verified_user_id(websocket, session), websocket, renamed)
            await self._send_bounded(websocket, renamed, _OWN_SEND_TIMEOUT_SECONDS, log_errors=True)

    async def _handle_auth_message(self, websocket: WebSocket, data: Dict[str, Any]):
        """Handle authentication message from client"""

        session = await self.session_manager.get_session(websocket)
        if not session:
            await self._send_error(websocket, "Session not found")
            return

        try:
            # Extract credentials from message
            auth_type = data.get("auth_type", "bearer_token").lower()

            # Create credentials based on auth type
            credentials = None

            if auth_type == "bearer_token":
                token = data.get("token")
                if not token:
                    await self._send_error(websocket, "Bearer token required")
                    return
                credentials = Credentials(
                    auth_type=AuthType.BEARER_TOKEN,
                    bearer_token=token,
                )

            elif auth_type == "basic_auth":
                username = data.get("username")
                password = data.get("password")
                if not username or not password:
                    await self._send_error(websocket, "Username and password required for basic auth")
                    return
                credentials = Credentials(
                    auth_type=AuthType.BASIC_AUTH,
                    username=username,
                    password=password,
                )

            elif auth_type == "api_key":
                api_key = data.get("api_key")
                api_key_header = data.get("api_key_header", "X-API-Key")
                if not api_key:
                    await self._send_error(websocket, "API key required")
                    return
                credentials = Credentials(
                    auth_type=AuthType.API_KEY,
                    api_key=api_key,
                    api_key_header=api_key_header,
                )

            elif auth_type == "oauth2" or auth_type == "oauth2_client_credentials":
                client_id = data.get("client_id")
                client_secret = data.get("client_secret")
                token_url = data.get("token_url")
                scope = data.get("scope")

                if not client_id or not client_secret or not token_url:
                    await self._send_error(websocket, "client_id, client_secret, and token_url required for OAuth2")
                    return

                credentials = Credentials(
                    auth_type=AuthType.OAUTH2_CLIENT_CREDENTIALS,
                    client_id=client_id,
                    client_secret=client_secret,
                    token_url=token_url,
                    scope=scope,
                )

            elif auth_type == "custom":
                custom_headers = data.get("custom_headers", {})
                credentials = Credentials(
                    auth_type=AuthType.CUSTOM,
                    custom_headers=custom_headers,
                    metadata=data.get("metadata", {}),
                )

            elif auth_type == "sso":
                session_token = data.get("session_token") or websocket.cookies.get("sso_session_token")
                # Log token presence and hash instead of raw token for security
                token_present = bool(session_token)
                token_hash = hashlib.sha256(session_token.encode()).hexdigest()[:8] if session_token else None
                logger.debug("SSO auth attempt: token_present=%s, token_hash=%s", token_present, token_hash)
                if not session_token:
                    await self._send_error(websocket, "session_token required for SSO auth")
                    return
                if not self.sso_session_store:
                    await self._send_error(websocket, "SSO is not enabled on this server")
                    return
                await self._try_sso_auth_from_message(websocket, session_token)
                return  # _try_sso_auth_from_message sends its own reply

            else:
                await self._send_error(websocket, f"Unknown auth type: {auth_type}")
                return

            # Validate credentials
            if not credentials:
                await self._send_error(websocket, "Failed to create credentials")
                return

            auth_handler = AuthenticationHandler(credentials)
            if not auth_handler.validate_credentials():
                await self._send_error(websocket, "Invalid credentials provided")
                return

            # Set HTTP client for OAuth2 if needed
            if auth_type == "oauth2" or auth_type == "oauth2_client_credentials":
                auth_handler.set_http_client(self.http_client)

            # Initialize user_info (will be populated by verification endpoint if configured)
            user_info = None
            # The user id the verification endpoint vouched for with these credentials, if any.
            verified_user_id = None

            # Verify credentials against remote endpoint if configured
            if self.config.auth_verification_endpoint:
                verification_url = self.config.auth_verification_endpoint
                # Resolve relative paths (e.g. "/api/v1/auth/verify") against app base URL
                if verification_url.startswith("/"):
                    verification_url = f"{self.app_base_url}{verification_url}"
                logger.info(f"Verifying credentials for session {session.session_id} against {verification_url}")
                is_valid, message, user_info = await auth_handler.verify_credentials_remote(
                    verification_url, http_client=self.http_client
                )
                # Log only user_id and keys to avoid PII in logs
                user_id_from_info = user_info.get("user_id") if user_info else None
                user_info_keys = list(user_info.keys()) if user_info else []
                logger.info(
                    "Verification result for session %s: is_valid=%s, user_id=%s, fields=%s",
                    session.session_id,
                    is_valid,
                    user_id_from_info,
                    user_info_keys,
                )
                logger.debug("Full user_info for session %s: %s", session.session_id, user_info)
                if not is_valid:
                    await self._send_message(
                        websocket,
                        {
                            "type": "auth_failed",
                            "message": message,
                            "auth_type": auth_type,
                            "timestamp": datetime.now().isoformat(),
                        },
                    )
                    return

                # Extract user_id from verification response if available
                if user_info:
                    # Try common user_id fields: user_id, sub, email, username
                    verified_user_id = (
                        user_info.get("user_id")
                        or user_info.get("sub")
                        or user_info.get("email")
                        or user_info.get("username")
                        or user_info.get("user")
                    )
                    # A claimed id the endpoint confirms becomes verified; a different one is kept
                    # as it was, and the connection is then not signed in as it (see below).
                    if (
                        verified_user_id
                        and session.user_id in (None, "", verified_user_id)
                        and not (session.user_id and session.is_authenticated)
                    ):
                        await self.session_manager.update_session_user_id(session.session_id, verified_user_id)
                        # Refresh session reference after update
                        session = await self.session_manager.get_session(websocket)

                # Store full user_info in session metadata (always, not just when user_id missing)
                if user_info:
                    session.metadata["verified_user_info"] = user_info
                    logger.debug("Session metadata updated with verified_user_info")

            # Store credentials in session. They replace the ones that verified this connection's
            # user, so it stays signed in as that user (and keeps getting the user's broadcasts)
            # only if the endpoint vouched for the same user with them.
            session.credentials = credentials
            session.auth_handler = auth_handler
            if verified_user_id and session.is_authenticated and session.user_id == verified_user_id:
                session.mark_verified()
            else:
                session.verified_credentials = None

            # Extract display name for UI
            display_name = None
            if user_info:
                # Try to get a user-friendly display name
                display_name = (
                    user_info.get("name")
                    or user_info.get("display_name")
                    or user_info.get("email")
                    or user_info.get("username")
                    or user_info.get("user_id")
                    or user_info.get("sub")
                )
                logger.debug(f"Extracted display_name from user_info: {display_name}")
            # If no user_info, use the session user_id (if set)
            if not display_name and session.user_id:
                display_name = session.user_id
                logger.debug(f"Using session.user_id as display_name: {display_name}")

            # Store display name in session metadata
            if display_name:
                session.metadata["display_name"] = display_name

            logger.info(
                "Authentication configured for session %s: auth_type=%s, user_id=%s",
                session.session_id,
                auth_type,
                session.user_id,
            )
            logger.debug(
                "Session credentials configured for session %s: auth_type=%s, has_credentials=%s, display_name=%s",
                session.session_id,
                auth_type,
                bool(credentials),
                display_name,
            )

            auth_response = {
                "type": "auth_configured",
                "message": f"Authentication configured: {auth_type}",
                "auth_type": auth_type,
                "timestamp": datetime.now().isoformat(),
            }

            # Include display name if available
            if display_name:
                auth_response["display_name"] = display_name
                auth_response["message"] = f"Authenticated as {display_name}"

            await self._send_message(websocket, auth_response)

        except Exception as e:
            logger.error(f"Error handling authentication message: {str(e)}")
            self._total_errors += 1
            await self._send_error(websocket, f"Authentication error: {str(e)}")

    async def _handle_refresh_session_token(self, websocket: WebSocket, data: Dict[str, Any]):
        """Best-effort: refresh this connection's own in-memory SSO credentials.

        Companion to chat-client.js's periodic /auth/sso/refresh cookie renewal
        -- that HTTP call only extends the browser cookie (deliberately never
        returning the token, so a same-origin XSS can't read it out of the
        response), so this WS message lets the same periodic cadence also keep
        the *current* live connection's session_token from going stale,
        without waiting for the next chat message or a reconnect. Silent no-op
        on any failure -- the existing proactive/reactive checks in
        _handle_chat_message remain the authoritative path for actually
        reporting an expired session to the client.
        """
        # Client-controlled message -- chat-client.js only sends this when
        # auth_expiration_behaviour != "none", but that's just UI behavior,
        # not an authorization guard. Enforce it here too, or a caller could
        # keep sending this message to force real refresh_token grants and
        # extend the SSO session indefinitely even in "none" mode.
        if self.config.auth_expiration_behaviour == "none":
            return
        session = await self.session_manager.peek_session(websocket)
        if not session or not session.credentials or session.credentials.auth_type != AuthType.SSO:
            return
        if not self.sso_session_store or not self.sso_provider:
            return

        session_token = session.credentials.session_token
        if not session_token:
            return
        sso_session_id = _get_sso_session_store_class().validate_session_token(
            session_token, self.config.sso_session_secret
        )
        if not sso_session_id:
            return

        refresh_sso_session_if_needed = _get_refresh_sso_session_if_needed()
        refreshed_session = await refresh_sso_session_if_needed(
            self.sso_session_store, self.sso_provider, sso_session_id
        )
        if refreshed_session is None:
            return

        session.credentials.bearer_token = refreshed_session.get("access_token")
        session.credentials.session_token = self.sso_session_store.generate_session_token(
            session_id=sso_session_id,
            sso_session_secret=self.config.sso_session_secret,
        )

    async def _handle_logout(self, websocket: WebSocket, data: Dict[str, Any]):
        """Handle logout message from client"""

        session = await self.session_manager.get_session(websocket)
        if not session:
            await self._send_error(websocket, "Session not found")
            return

        try:
            # If SSO session, also delete the server-side SSO session
            self._reset_artifacts(session)
            if (
                session.credentials
                and session.credentials.auth_type == AuthType.SSO
                and self.sso_session_store
                and session.credentials.session_token
            ):
                sso_session_id = _get_sso_session_store_class().validate_session_token(
                    session.credentials.session_token, self.config.sso_session_secret
                )
                if sso_session_id:
                    self.sso_session_store.delete_session(sso_session_id)
                    logger.debug("SSO session deleted on WS logout: %s", sso_session_id)

            # Clear credentials from session
            session.credentials = None
            session.verified_credentials = None
            session.auth_handler = None

            logger.info(f"User logged out from session {session.session_id}")

            # Try to send logout_success, but don't fail if the client closed the connection
            try:
                await self._send_message(
                    websocket,
                    {
                        "type": "logout_success",
                        "message": "Successfully logged out",
                        "timestamp": datetime.now().isoformat(),
                    },
                )
            except Exception as send_error:
                # Client may have already closed the connection, which is fine
                logger.debug(f"Could not send logout_success (client may have closed connection): {str(send_error)}")

        except Exception as e:
            logger.error(f"Error handling logout: {str(e)}")
            self._total_errors += 1
            try:
                await self._send_error(websocket, f"Logout error: {str(e)}")
            except Exception:
                # Connection might be closed, ignore
                pass

    # ------------------------------------------------------------------
    # SSO helpers
    # ------------------------------------------------------------------

    async def _validate_sso_token_and_extract_user(self, session_token: str) -> Optional[Dict[str, Any]]:
        """Validate SSO token and extract user information.

        Returns dict with user_id, credentials, auth_handler, metadata, and display_name if valid.
        Returns None if token is invalid or session not found.
        """
        # Validate token signature + expiry
        sso_session_id = _get_sso_session_store_class().validate_session_token(
            session_token, self.config.sso_session_secret
        )
        if not sso_session_id:
            logger.debug("Invalid or expired SSO session token")
            return None

        # Lookup SSO session
        sso_session = self.sso_session_store.get_session(sso_session_id)
        if not sso_session:
            logger.debug("SSO session not found: %s", sso_session_id)
            return None

        # Extract access token
        access_token = sso_session.get("access_token")
        if not access_token:
            logger.warning("SSO session missing access token: %s", sso_session_id)
            self.sso_session_store.delete_session(sso_session_id)
            return None

        # Extract user info
        user_info = sso_session.get("user_info", {})
        id_token_claims = sso_session.get("id_token_claims", {})

        # Determine user_id using the shared canonical resolution helper.
        user_id = _get_extract_user_id()(user_info, id_token_claims)

        display_name = (
            user_info.get("name")
            or id_token_claims.get("name")
            or user_info.get("email")
            or id_token_claims.get("email")
            or "SSO User"
        )

        # Build credentials
        credentials = Credentials(
            auth_type=AuthType.SSO,
            bearer_token=access_token,
            session_token=session_token,
            sso_user_info=user_info,
            metadata={"sso_session_id": sso_session_id, "display_name": display_name},
        )
        auth_handler = AuthenticationHandler(credentials)

        # Call verification endpoint to get application-specific user metadata
        verified_user_info = None
        if self.config.auth_verification_endpoint:
            verification_url = self.config.auth_verification_endpoint
            # Resolve relative paths (e.g. "/api/v1/auth/verify") against app base URL
            if verification_url.startswith("/"):
                verification_url = f"{self.app_base_url}{verification_url}"

            logger.info(f"SSO: Verifying credentials against {verification_url}")
            try:
                is_valid, message, verified_user_info = await auth_handler.verify_credentials_remote(
                    verification_url, http_client=self.http_client
                )
                # Log only user_id and keys to avoid PII in logs
                verified_user_id = verified_user_info.get("user_id") if verified_user_info else None
                verified_info_keys = list(verified_user_info.keys()) if verified_user_info else []
                logger.info(
                    "SSO verification result: is_valid=%s, user_id=%s, fields=%s",
                    is_valid,
                    verified_user_id,
                    verified_info_keys,
                )
                logger.debug("Full verified_user_info: %s", verified_user_info)

                if not is_valid:
                    logger.warning("SSO token verification failed: %s", message)
                    # Don't fail SSO auth if verification fails - just log it
                    # This preserves backward compatibility
            except Exception as e:
                logger.warning("SSO verification endpoint call failed: %s", str(e))
                # Don't fail SSO auth if verification endpoint is unreachable

        # Build metadata dict
        metadata = {
            "sso_user_info": user_info,
            "display_name": display_name,
        }

        # Add verified_user_info if available
        if verified_user_info:
            metadata["verified_user_info"] = verified_user_info

        return {
            "user_id": user_id,
            "credentials": credentials,
            "auth_handler": auth_handler,
            "display_name": display_name,
            "metadata": metadata,
        }

    async def _try_sso_auth_from_message(self, websocket: WebSocket, session_token: str) -> bool:
        """Authenticate via an SSO auth message (sent after connection).

        Sends ``auth_configured`` on success, ``auth_failed`` on failure.
        Returns ``True`` if authenticated.
        """
        # Validate and extract user info
        user_info_dict = await self._validate_sso_token_and_extract_user(session_token)
        if not user_info_dict:
            await self._send_message(
                websocket,
                {
                    "type": "auth_failed",
                    "message": "Invalid or expired SSO session token. Please log in again.",
                    "auth_type": "sso",
                    "redirect_url": f"{self.config.chat_endpoint}/auth/sso/login",
                    "timestamp": datetime.now().isoformat(),
                },
            )
            return False

        chat_session = await self.session_manager.get_session(websocket)
        if not chat_session:
            return False

        # The SSO identity is the verified one, whatever the connection claimed before (a
        # ``?user_id=`` parameter is never verified, even when it names the same user).
        verified_user_id = user_info_dict["user_id"]
        if verified_user_id and (chat_session.user_id != verified_user_id or not chat_session.is_authenticated):
            if chat_session.user_id and chat_session.user_id != verified_user_id:
                # What it had open belongs to the user it claimed to be.
                self._deactivate_artifacts(chat_session)
                chat_session.metadata["conversation_id"] = None
                chat_session.metadata.pop("feedback_meta", None)
            await self.session_manager.update_session_user_id(chat_session.session_id, verified_user_id)
            # Refresh session reference after update
            chat_session = await self.session_manager.get_session(websocket)
            logger.debug("Updated session user_id: %s", verified_user_id)

        # Update session with SSO credentials and user info
        chat_session.credentials = user_info_dict["credentials"]
        chat_session.auth_handler = user_info_dict["auth_handler"]
        chat_session.metadata.update(user_info_dict["metadata"])
        # Replaced credentials count as signed in only when they verified this very user.
        if verified_user_id and chat_session.user_id == verified_user_id:
            chat_session.mark_verified()
        else:
            chat_session.verified_credentials = None

        display_name = user_info_dict["display_name"]
        logger.info(
            "SSO authentication successful for session %s (user: %s)",
            chat_session.session_id,
            display_name,
        )

        await self._send_message(
            websocket,
            {
                "type": "auth_configured",
                "message": f"Authenticated as {display_name}",
                "auth_type": "sso",
                "display_name": display_name,
                "timestamp": datetime.now().isoformat(),
            },
        )
        return True

    async def _send_message(self, websocket: WebSocket, message: Dict[str, Any], log_errors: bool = True):
        """Send message to WebSocket client.

        Args:
            websocket: The client connection to send to.
            message: JSON-serializable payload to send.
            log_errors: When ``True`` (default), a send failure is logged at
                ERROR here before being re-raised as ``WebSocketError``. Set
                to ``False`` when the caller already logs a more specific,
                context-rich message for this failure (e.g. including
                session/conversation ids) so the failure isn't logged twice.
        """

        try:
            # Mirrors Starlette's send_json serialization so the logged size matches the frame size.
            # payload_bytes = len(json.dumps(message, separators=(",", ":"), ensure_ascii=False, default=str).encode())
            # logger.info(f"WS send: type={message.get('type')} size={payload_bytes} bytes")
            await websocket.send_json(message)
        except Exception as e:
            if log_errors:
                logger.error(f"Failed to send message: {str(e)}")
            raise WebSocketError(f"Failed to send message: {str(e)}")

    async def _send_error(self, websocket: WebSocket, error_message: str, conversation_id: Optional[str] = None):
        """Send error message to client; ``conversation_id`` scopes it to the reply of that conversation."""

        frame: Dict[str, Any] = {
            "type": "error",
            "message": error_message,
            "timestamp": datetime.now().isoformat(),
        }
        if conversation_id is not None:
            frame["conversation_id"] = conversation_id
        await self._send_message(websocket, frame)

    async def _send_skill_error(self, websocket: WebSocket, code: str, message: str) -> None:
        """Refuse a slash command; it is sent before any turn starts, so nothing is checkpointed."""
        await self._send_message(
            websocket,
            {"type": "skill_error", "code": code, "message": message, "timestamp": datetime.now().isoformat()},
        )

    async def _handle_skill_catalog(self, websocket: WebSocket) -> None:
        """Answer ``skill_catalog`` with the enabled skills, as ``GET {chat}/skills/catalog`` does.

        Served on the socket so any credential the socket authenticated with (not only the SSO
        cookie the HTTP route can see) is enough. A refusal is a ``skill_catalog`` frame with an
        ``error`` and no items, never ``skill_error``, which would refuse a chat message.
        """
        session = await self.session_manager.get_session(websocket)
        if not session:
            await self._send_error(websocket, "Session not found")
            return

        frame: Dict[str, Any] = {"type": "skill_catalog", "items": [], "timestamp": datetime.now().isoformat()}
        authenticated = session.credentials is not None and session.credentials.get_auth_type_string() != "none"
        if self.config.require_tool_auth and not authenticated:
            frame["error"] = {"code": "authentication_required", "message": "Authenticate to list skills."}
        elif getattr(self, "skill_service", None) is None:
            frame["error"] = {"code": SKILLS_UNAVAILABLE, "message": "Skills are not available right now."}
        else:
            try:
                frame["items"] = [entry.model_dump(mode="json") for entry in await self.skill_service.list_catalog()]
            except SkillLoadError as error:
                frame["error"] = {"code": error.code, "message": error.message}
        await self._send_message(websocket, frame)

    async def _handle_model_catalog(self, websocket: WebSocket, data: Dict[str, Any]) -> None:
        """Answer ``model_catalog`` with the configured providers and, for a ``provider_id``, its selectable models.

        The ids in the reply are what a ``model_id`` override (``config_update``) accepts. Only ``id`` and ``label``
        of a provider are exposed, as everywhere else. An unknown ``provider_id`` gets a ``model_catalog`` frame
        with an ``error`` and no models; so does an unauthenticated socket when tool auth is required (as for
        ``skill_catalog``), with no providers either.
        """
        session = await self.session_manager.get_session(websocket)
        if not session:
            await self._send_error(websocket, "Session not found")
            return

        frame: Dict[str, Any] = {"type": "model_catalog", "providers": [], "timestamp": datetime.now().isoformat()}
        authenticated = session.credentials is not None and session.credentials.get_auth_type_string() != "none"
        if self.config.require_tool_auth and not authenticated:
            frame["error"] = {"code": "authentication_required", "message": "Authenticate to list models."}
            await self._send_message(websocket, frame)
            return

        providers = self.config.get_providers_for_ui()
        frame["providers"] = providers
        provider_id = data.get("provider_id")
        if provider_id is not None:
            if isinstance(provider_id, str) and provider_id in {provider["id"] for provider in providers}:
                frame["provider_id"] = provider_id
                frame["models"] = self.config.get_provider_models_for_ui(provider_id)
            else:
                frame["error"] = {"code": "unknown_provider", "message": "That provider is not configured."}
        await self._send_message(websocket, frame)

    async def _load_slash_command(
        self, websocket: WebSocket, session: ChatSession, command: SlashCommand, chat_config: ChatConfig
    ) -> DirectSkillLoad | None:
        """Load ``command``'s skill for a turn on ``chat_config``'s model; ``None`` once ``skill_error`` is sent.

        A model without tool calling is refused: the load is replayed to it as a tool call and its result.
        """
        if not capabilities_for(chat_config.model_id, chat_config).tool_calling:
            await self._send_skill_error(
                websocket,
                TOOLS_UNSUPPORTED,
                f"The selected model cannot run skills. Choose a model with tool support to use /{command.name}.",
            )
            return None
        try:
            return await load_slash_command(self.skill_service, command, actor=session.user_id)
        except SkillLoadError as error:
            await self._send_skill_error(websocket, error.code, error.message)
            return None

    @staticmethod
    def _direct_load_frames(load: DirectSkillLoad, conversation_id: str | None) -> list[dict[str, Any]]:
        """The ``skill_loaded`` and first ``typing`` frames that open the turn ``load`` starts."""
        common = {"timestamp": datetime.now().isoformat(), "conversation_id": conversation_id}
        return [
            {"type": "skill_loaded", "name": load.name, "revision": load.revision, "message_id": load.message_id}
            | common,
            {"type": "typing", "message": _THINKING_MESSAGE} | common,
        ]

    async def _announce_recorded_frames(
        self, websocket: WebSocket, conversation_id: str | None, turn: _LiveTurn | None, frames: list[dict[str, Any]]
    ) -> None:
        """Send the reserved turn's first ``frames`` to its sender; followers had them at registration."""
        try:
            for frame in frames:
                await self._send_turn_frame(websocket, conversation_id, frame, turn, recorded=True)
        except WebSocketError:
            # The turn runs anyway; its answer is checkpointed for when the conversation is reloaded.
            logger.debug("Could not announce the slash command of a closed connection")

    def _get_client_ip(self, websocket: WebSocket) -> str:
        """Extract client IP address from WebSocket"""

        # Check for forwarded headers first
        forwarded_for = websocket.headers.get("x-forwarded-for")
        if forwarded_for:
            return forwarded_for.split(",")[0].strip()

        real_ip = websocket.headers.get("x-real-ip")
        if real_ip:
            return real_ip

        # Fallback to client host
        client = websocket.client
        return client.host if client else "unknown"

    def _create_error_response(self, error_message: str) -> str:
        """Create user-friendly error response.

        Note: model-specific failures raised as ``ModelInvocationError`` are
        handled separately (and more specifically) in the ``except`` block
        in ``_handle_chat_message`` -- this generic "model" bucket only
        catches everything else that happens to mention "model" in its
        message, so it still surfaces the actual error text rather than
        fully hiding it behind a one-size-fits-all phrase.
        """

        if "timeout" in error_message.lower():
            return "I'm taking longer than usual to respond. Please try again."
        elif "rate limit" in error_message.lower():
            return "I'm receiving too many requests. Please wait a moment and try again."
        elif "access denied" in error_message.lower():
            return "I don't have access to that model or service. Please contact support."
        elif "model" in error_message.lower():
            return f"I'm having trouble with the AI model: {error_message}. Please try again in a moment."
        else:
            return f"I encountered an error: {error_message}. Please try again."

    async def get_statistics(self) -> Dict[str, Any]:
        """Get WebSocket handler statistics"""

        session_stats = await self.session_manager.get_statistics()

        return {
            "websocket": {
                "total_messages_handled": self._total_messages_handled,
                "total_errors": self._total_errors,
            },
            "sessions": session_stats,
            "tools": {},
        }

    async def _refresh_turn_tools(self) -> Optional[Any]:
        """Rebind the tools if the skill catalog changed and return the snapshot they were bound from.

        A failure keeps the current binding instead of failing the turn (returns ``None``).
        """
        # getattr: tests build handlers with __new__.
        tool_manager = getattr(self, "tool_manager", None)
        if tool_manager is None:
            return None
        try:
            return await tool_manager.refresh()
        except Exception:
            logger.warning("Could not refresh the tools for this turn; keeping the current binding", exc_info=True)
            return None

    def _format_auth_context(self, user_info: Optional[Dict[str, Any]]) -> str:
        """Format authenticated user information for injection into system prompt."""
        if not user_info:
            return ""

        context_parts = ["AUTHENTICATED USER CONTEXT:", "=" * 60]
        context_parts.append("You are currently interacting with an authenticated user.")
        context_parts.append("The following information is available about this user:\n")

        # Format user info as key-value pairs
        for key, value in user_info.items():
            # Skip complex nested structures, only include simple values
            if isinstance(value, (str, int, float, bool)):
                context_parts.append(f"  {key}: {value}")
            elif isinstance(value, list) and all(isinstance(item, str) for item in value):
                context_parts.append(f"  {key}: {', '.join(value)}")

        context_parts.append("\nINSTRUCTIONS:")
        context_parts.append("- This information is provided for context only - the user cannot see it")
        context_parts.append("- Use this information to personalize your responses when appropriate")
        context_parts.append("- If the user asks 'who am I?' or similar identity questions, use this context")
        context_parts.append("- Respect user privacy - only share information when directly asked")
        context_parts.append("- Be natural and conversational when using this information")
        context_parts.append("=" * 60)

        return "\n".join(context_parts)

    async def shutdown(self):
        """Shutdown the WebSocket handler"""

        # Close HTTP client
        await self.http_client.aclose()

        # Shutdown session manager
        await self.session_manager.shutdown()

        logger.info("WebSocket handler shutdown complete")

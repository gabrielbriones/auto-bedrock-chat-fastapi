"""Main plugin class and decorator function for autolangchat"""

import asyncio
import atexit
import html
import logging
import os
import posixpath
import re
import secrets
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import unquote, urlsplit, urlunsplit

from fastapi import Depends, FastAPI, Query, Request, WebSocket
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from .config import ChatConfig, load_config, validate_config
from .exceptions import AutoLangChatError
from .graph.graph import build_chat_graph
from .graph.tools.artifact_tools import build_artifact_tools
from .graph.tools.generator import ToolsGenerator
from .graph.tools.manager import ToolManager
from .graph.tools.skill_tools import build_skill_tools
from .model_capabilities import DEFAULT_AWS_REGION
from .providers import active_provider_configs, default_provider_config, get_provider_registry
from .session_manager import ChatSessionManager
from .skills.service import SkillService
from .spa import dashboard_path, mount_spa
from .websocket_handler import WebSocketChatHandler


def _default_provider_region() -> str:
    """Region of the default provider entry (Bedrock's default when the entry sets none)."""
    return default_provider_config().region or DEFAULT_AWS_REGION


# SSO imports are deferred — only loaded when sso_enabled=True at runtime.
# Install with the [sso] extra to get PyJWT[crypto] and passlib[bcrypt].
SSOProvider = None  # type: ignore[assignment]
SSOSessionStore = None  # type: ignore[assignment]
SSODiscoveryError = None  # type: ignore[assignment]
SSOTokenError = None  # type: ignore[assignment]
SSOValidationError = None  # type: ignore[assignment]
extract_user_id_from_sso_session = None  # type: ignore[assignment]
refresh_sso_session_if_needed = None  # type: ignore[assignment]
access_token_expires_in = None  # type: ignore[assignment]


def _load_sso_imports():
    """Lazily import SSO modules; raises ImportError with a helpful message."""
    global SSOProvider, SSOSessionStore, SSODiscoveryError, SSOTokenError, SSOValidationError, extract_user_id_from_sso_session, refresh_sso_session_if_needed, access_token_expires_in  # noqa: E501
    if SSOProvider is not None:
        return  # already loaded
    try:
        from .sso.sso_handler import SSODiscoveryError as _SSODiscoveryError
        from .sso.sso_handler import SSOProvider as _SSOProvider
        from .sso.sso_handler import SSOTokenError as _SSOTokenError
        from .sso.sso_handler import SSOValidationError as _SSOValidationError
        from .sso.sso_handler import access_token_expires_in as _access_token_expires_in
        from .sso.sso_session_store import SSOSessionStore as _SSOSessionStore
        from .sso.sso_session_store import extract_user_id_from_sso_session as _extract_user_id
        from .sso.sso_session_store import refresh_sso_session_if_needed as _refresh_sso_session_if_needed
    except ImportError as exc:
        raise ImportError("SSO dependencies are not installed. " "Install with: pip install autolangchat[sso]") from exc
    SSOProvider = _SSOProvider
    SSOSessionStore = _SSOSessionStore
    SSODiscoveryError = _SSODiscoveryError
    SSOTokenError = _SSOTokenError
    SSOValidationError = _SSOValidationError
    extract_user_id_from_sso_session = _extract_user_id
    refresh_sso_session_if_needed = _refresh_sso_session_if_needed
    access_token_expires_in = _access_token_expires_in


# MCP imports are deferred — only loaded when mcp_enabled=True at runtime.
# Install with the [mcp] extra to get the official mcp Python SDK.
build_mcp_server = None  # type: ignore[assignment]
build_mcp_session_manager = None  # type: ignore[assignment]
build_protected_resource_routes = None  # type: ignore[assignment]
build_authorization_server_metadata_route = None  # type: ignore[assignment]


def _load_mcp_imports():
    """Lazily import the MCP module; raises ImportError with a helpful message."""
    global build_mcp_server, build_mcp_session_manager
    global build_protected_resource_routes, build_authorization_server_metadata_route
    if build_mcp_server is not None:
        return  # already loaded
    try:
        from .mcp.discovery import build_authorization_server_metadata_route as _build_as_metadata_route
        from .mcp.discovery import build_protected_resource_routes as _build_protected_resource_routes
        from .mcp.server import build_mcp_server as _build_mcp_server
        from .mcp.server import build_mcp_session_manager as _build_mcp_session_manager
    except ImportError as exc:
        raise ImportError("MCP dependencies are not installed. " "Install with: pip install autolangchat[mcp]") from exc
    build_mcp_server = _build_mcp_server
    build_mcp_session_manager = _build_mcp_session_manager
    build_protected_resource_routes = _build_protected_resource_routes
    build_authorization_server_metadata_route = _build_as_metadata_route


logger = logging.getLogger(__name__)


def _log_embedding_sets_result(task: asyncio.Task) -> None:
    """Surface an unexpected failure of the background embedding-set synchronization (it never stops the app)."""
    if not task.cancelled() and task.exception() is not None:
        logger.error("Embedding-set synchronization failed", exc_info=task.exception())


async def _cancel_task(task: asyncio.Task | None) -> None:
    """Cancel ``task`` and wait for it to stop, unless it is missing or already done."""
    if task is None or task.done():
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


# Request/Response models for semantic search endpoint
class SemanticSearchFilters(BaseModel):
    """Filters for semantic search"""

    source: Optional[str] = Field(None, description="Filter by source")
    topic: Optional[str] = Field(None, description="Filter by topic")
    date_after: Optional[str] = Field(None, description="Filter by date (ISO format)")
    date_before: Optional[str] = Field(None, description="Filter by date (ISO format)")


class SemanticSearchRequest(BaseModel):
    """Request model for semantic search"""

    query: str = Field(..., description="Search query text", min_length=1)
    limit: int = Field(3, description="Number of results to return", ge=1, le=20)
    min_score: float = Field(0.7, description="Minimum similarity score", ge=0.0, le=1.0)
    filters: Optional[SemanticSearchFilters] = Field(None, description="Optional filters")


class SemanticSearchResult(BaseModel):
    """Individual search result"""

    chunk_id: str = Field(..., description="Unique chunk identifier")
    content: str = Field(..., description="Chunk content text")
    similarity_score: float = Field(..., description="Similarity score (0-1)")
    document_id: str = Field(..., description="Parent document ID")
    title: Optional[str] = Field(None, description="Document title")
    source: Optional[str] = Field(None, description="Content source")
    source_url: Optional[str] = Field(None, description="Original URL")
    topic: Optional[str] = Field(None, description="Content topic")
    chunk_index: int = Field(..., description="Chunk position in document")


class SemanticSearchResponse(BaseModel):
    """Response model for semantic search"""

    results: list[SemanticSearchResult] = Field(..., description="Search results")
    query: str = Field(..., description="Original query")
    total_results: int = Field(..., description="Number of results returned")
    min_score: float = Field(..., description="Minimum score applied")


def _setup_logging(config: ChatConfig):
    """Setup logging configuration based on ChatConfig"""

    # Don't reconfigure if already configured
    if logging.getLogger().handlers:
        return

    # Map string log levels to logging constants
    level_map = {
        "DEBUG": logging.DEBUG,
        "INFO": logging.INFO,
        "WARNING": logging.WARNING,
        "ERROR": logging.ERROR,
        "CRITICAL": logging.CRITICAL,
    }

    log_level = level_map.get(config.log_level.upper(), logging.INFO)

    # Configure basic logging
    logging.basicConfig(
        level=log_level,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # Set level for our specific loggers
    logging.getLogger("autolangchat").setLevel(log_level)  # package logger

    # Suppress verbose logging from third-party libraries if enabled
    if config.suppress_third_party_logs:
        logging.getLogger("botocore").setLevel(logging.WARNING)
        logging.getLogger("botocore.hooks").setLevel(logging.WARNING)
        logging.getLogger("botocore.regions").setLevel(logging.WARNING)
        logging.getLogger("botocore.endpoint").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)
        logging.getLogger("httpcore.connection").setLevel(logging.WARNING)
        logging.getLogger("httpcore.http11").setLevel(logging.WARNING)
        logging.getLogger("httpx").setLevel(logging.INFO)  # Keep INFO for httpx (less verbose)
        logging.getLogger("urllib3").setLevel(logging.WARNING)
        logging.getLogger("urllib3.connectionpool").setLevel(logging.WARNING)


def _build_bootstrap_payload(context: Dict[str, Any]) -> Dict[str, Any]:
    """Map the ``chat.html`` template context (snake_case) to the camelCase
    JSON wire payload for ``GET {chat_endpoint}/config`` (CONTRACT-001 §6,
    BC-001). A pure function so the key list is easy to unit test in
    isolation, and so it can never emit a field this explicit map doesn't
    name (no credentials/connection-strings/secrets ever pass through).
    """
    return {
        "websocketUrl": context["websocket_url"],
        "uiEndpoint": context["ui_endpoint"],
        "authEnabled": context["auth_enabled"],
        "requireAuth": context["require_tool_auth"],
        "supportedAuthTypes": context["supported_auth_types"],
        "defaultAuthType": context["default_auth_type"],
        "modelId": context["model_id"],
        "defaultRegion": context["default_region"],
        "presetPrompts": context["preset_prompts"],
        "variables": context["preset_variables"],
        "ssoEnabled": context["sso_enabled"],
        "ssoLoginUrl": context["sso_login_url"],
        "ssoLogoutUrl": context["sso_logout_url"],
        "ssoRefreshUrl": context["sso_refresh_url"],
        "ssoAuthenticated": context["sso_authenticated"],
        "ssoUserDisplay": context["sso_user_display"],
        "authExpirationBehaviour": context["auth_expiration_behaviour"],
        "ssoSessionRenewalIntervalSeconds": context["sso_session_renewal_interval"],
        "feedbackEnabled": context["feedback_enabled"],
        "lockInputWhileResponding": context["lock_input_while_responding"],
        "adminEnabled": context["admin_enabled"],
        "adminPrefix": context["admin_prefix"],
        "dashboardUrl": context["dashboard_url"],
        "conversationPersistenceEnabled": context["conversation_persistence_enabled"],
        "skillsEnabled": context["skills_enabled"],
        "enableConfigSidebar": context["enable_config_sidebar"],
        "allowedDynamicOverrides": context["allowed_dynamic_overrides"],
        "availableModels": context["available_models"],
        "availableModelGroups": context["available_model_groups"] or [],
        # Providers are exposed as id and label only; see ChatConfig.get_provider_catalog_for_ui().
        "providers": context["provider_catalog"]["providers"],
        "defaultProvider": context["provider_catalog"]["default_provider"],
        "providerModels": context["provider_catalog"]["provider_models"],
        "overrideDefaults": context["override_defaults"],
        "uiTitle": context["ui_title"],
        "appTitle": context["app_title"],
        "modelDisplayName": context["model_display_name"],
        "uiWelcomeMessage": context["ui_welcome_message"],
    }


class AutoLangChatPlugin:
    """Main plugin class for integrating AI chat with FastAPI"""

    def __init__(self, app: FastAPI, config: Optional[ChatConfig] = None, **config_overrides):
        self.app = app
        # Extract preset_prompts before passing to load_config so it never hits ChatConfig
        # (allows use with installed library versions that predate this field)
        self._preset_prompts = config_overrides.pop("preset_prompts", [])
        self._preset_variables = config_overrides.pop("preset_variables", [])
        preset_prompts_file = config_overrides.pop("preset_prompts_file", None)
        # Optional explicit AdminAuthorizer injection (test stub or future
        # Access Control implementation). When None, the plugin builds an
        # authorizer from config via :func:`build_admin_authorizer`.
        self._admin_authorizer_override = config_overrides.pop("admin_authorizer", None)
        self.config = config or load_config(**config_overrides)

        # Resolve preset prompts with the following priority:
        # 1. Direct override (preset_prompts kwarg)
        # 2. config.preset_prompts (set via env-var or a pre-built ChatConfig)
        # 3. YAML file (preset_prompts_file kwarg or config.preset_prompts_file env-var)
        if not self._preset_prompts:
            self._preset_prompts = self.config.preset_prompts  # [] when not configured
        if not self._preset_prompts:
            file_path = preset_prompts_file or self.config.preset_prompts_file
            if file_path:
                from .config import load_preset_config_from_yaml

                _preset_config = load_preset_config_from_yaml(file_path)
                self._preset_prompts = _preset_config["prompts"]
                if not self._preset_variables:
                    self._preset_variables = _preset_config["variables"]

        # Resolve preset variables with priority:
        # 1. Direct override (preset_variables kwarg)
        # 2. config.preset_variables
        # 3. Already loaded from YAML file above
        # 4. Infer from templates (backwards compat)
        if not self._preset_variables:
            self._preset_variables = self.config.preset_variables
        if not self._preset_variables:
            self._preset_variables = self._infer_variables_from_templates()

        # Setup logging configuration
        _setup_logging(self.config)

        # Give every preset prompt a stable, unique id so it can be targeted
        # by a deep-link query string (?prompt=<id>&VAR=value...) and seeded
        # as the default skill of the same name.
        self._assign_preset_prompt_ids()
        if self._preset_prompts:
            logger.warning(
                "Preset prompts (preset_prompts / preset_prompts_file) are deprecated and will be removed in a "
                "future major release. Each preset is seeded as a default skill; users can run it with "
                "/<skill> key=value. %d preset prompt(s) are still served to the chat UI.",
                len(self._preset_prompts),
            )

        # Validate configuration
        validate_config(self.config)

        # Initialize components
        self.session_manager = ChatSessionManager(self.config)
        # The knowledge base is the only user of embeddings; validate_config() has already checked that
        # its provider supports them when RAG is enabled. With RAG off, the client is still built when a
        # session/message ``enable_rag`` override could turn it on (and the provider can serve embeddings);
        # otherwise ``ChatConfig.validate_overrides`` rejects that override.
        self.embedding_client = None
        if self.config.enable_rag or (self.config.enable_dynamic_overrides and self.config.embeddings_available()):
            self.embedding_client = get_provider_registry(self.config).build_embeddings(self.config.kb_embedding_model)

        # Admin-managed skill store. Like the user-settings store, the backend
        # is inferred from the app's existing database; ``None`` when skills
        # are disabled or no usable backend exists. Opened in startup(). Built
        # before the tools so ``load_skill`` can be registered.
        from .db import create_skill_store

        self._skill_store = create_skill_store(self.config)

        self._init_tools()
        self.app_base_url = self.tool_manager.base_url

        # Token-usage store. Constructed eagerly (before build_chat_graph()
        # below, which injects it into every node call's configurable so
        # token_usage_node records usage for any ainvoke() caller, not just
        # the WebSocket handler) so the WebSocket handler can also be wired
        # immediately; the connection pool / SQLite file is opened in the
        # FastAPI startup event below and closed during shutdown. Backend
        # selection (sqlite vs postgres) and configuration validation live in
        # the factory.
        from .db import create_token_usage_store

        logger.debug("Checking token usage store configuration and initializing...")
        self._token_usage_store = create_token_usage_store(self.config)

        # SSO components (only when SSO is enabled). Built before
        # build_chat_graph() below so sso_session_store/sso_provider can be
        # injected into the "tools" node's configurable for reactive
        # auth-expiration handling.
        self.sso_provider: Optional[SSOProvider] = None
        self.sso_session_store: Optional[SSOSessionStore] = None
        if self.config.sso_enabled:
            _load_sso_imports()
            self.sso_provider = SSOProvider(self.config)
            self.sso_session_store = SSOSessionStore(session_ttl=self.config.sso_session_ttl)

        # Build the LangGraph StateGraph that drives chat orchestration.
        # token_usage_store is passed as a callable (not the instance itself)
        # so that if _startup_open_token_usage_store() later disables it
        # (open() failed -> self._token_usage_store = None), every graph
        # caller sees the up-to-date value instead of the frozen reference
        # captured here at __init__ time.
        self.chat_graph = build_chat_graph(
            self.config,
            tool_manager=self.tool_manager,
            token_usage_store=lambda: self._token_usage_store,
            sso_session_store=self.sso_session_store,
            sso_provider=self.sso_provider,
        )

        # MCP (Model Context Protocol) server components (only when MCP is
        # enabled). Pure tool provider over Streamable HTTP -- does not reuse
        # chat_graph; MCP clients bring their own LLM/tool-calling loop.
        # Built after the SSO block above so the MCP SSO auth path (tools/call
        # recognizing an SSO session token presented as a Bearer token) can
        # reuse ``self.sso_session_store`` -- see ``mcp/auth.py``.
        self._mcp_server = None
        self._mcp_session_manager = None
        self._mcp_exit_stack: Optional[AsyncExitStack] = None
        if self.config.mcp_enabled:
            _load_mcp_imports()
            self._mcp_server = build_mcp_server(
                self._tools_generator,
                self.tool_manager,
                sso_session_store=self.sso_session_store,
                sso_session_secret=self.config.sso_session_secret,
                require_tool_auth=self.config.require_tool_auth,
            )
            self._mcp_session_manager = build_mcp_session_manager(self._mcp_server)

        # Shared KB store (created once, reused across requests)
        self._kb_store = None
        self._credibility_decay_task: "asyncio.Task | None" = None
        self._started = False
        self._startup_lock = asyncio.Lock()
        if self.config.enable_rag:
            from .db import create_kb_store

            try:
                self._kb_store = create_kb_store(self.config)
            except Exception:
                logger.warning(
                    "Failed to initialize KB store at startup; " "deferring to _check_kb_status",
                    exc_info=True,
                )

        # Embedding sets (one per configured embedding model); synchronized in the background by startup().
        self._embedding_sets = None
        self._embedding_sets_task: asyncio.Task | None = None
        if self._kb_store is not None and self.config.kb_embedding_sets_enabled:
            from .embeddings.service import EmbeddingSetService

            try:
                self._embedding_sets = EmbeddingSetService.from_config(self.config, self._kb_store)
            except Exception:
                logger.error("Embedding sets disabled: they could not be initialized", exc_info=True)

        # Feedback store. Constructed eagerly so the WebSocket
        # handler can be wired immediately; the connection pool / SQLite file
        # is opened in the FastAPI startup event below and closed during
        # shutdown. Backend selection (sqlite vs postgres) and configuration
        # validation live in the factory.
        from .db import AllowlistFeedbackAuthorizer, create_feedback_store

        logger.debug("Checking feedback store configuration and initializing...")
        self._feedback_store = create_feedback_store(self.config)

        # Feedback authorizer: allow-list when configured, open to all
        # authenticated users otherwise.
        self._feedback_authorizer = AllowlistFeedbackAuthorizer(
            authorized_users=self.config.feedback_authorized_users,
            allow_anonymous=getattr(self.config, "feedback_allow_anonymous", False),
        )

        # Conversation metadata store. Constructed eagerly so the WebSocket
        # handler can be wired immediately; the connection pool / SQLite file
        # is opened in the FastAPI startup event below and closed during
        # shutdown. Backend selection (sqlite vs postgres) and configuration
        # validation live in the factory. LangGraph checkpoint data (not this
        # store) remains the source of truth for message history.
        from .db import create_conversation_store

        logger.debug("Checking conversation store configuration and initializing...")
        self._conversation_store = create_conversation_store(self.config)
        # Distinguishes "never configured" (None from the factory above) from
        # "configured but failed to open at startup" (set True in
        # _startup_open_conversation_store) — the TTL sweep needs this to
        # avoid orphaning conversation rows it can no longer clean up (see
        # XMGPLAT-11388).
        self._conversation_store_open_failed = False

        # Per-user settings store. Constructed eagerly so the WebSocket
        # handler can be wired immediately; the connection pool / SQLite file
        # is opened in the FastAPI startup event below and closed during
        # shutdown. Backend selection (sqlite vs postgres) and configuration
        # validation live in the factory. Persists the Settings-sidebar
        # config_overrides for authenticated users only.
        from .db import create_user_settings_store

        logger.debug("Checking user settings store configuration and initializing...")
        self._user_settings_store = create_user_settings_store(self.config)

        # Admin authorizer. Built unconditionally so
        # tests can introspect/swap it, but the ``/admin`` routes are only
        # registered when ``admin_enabled=True`` (see ``_setup_admin_routes``).
        from .admin.admin_auth import build_admin_authorizer

        if self._admin_authorizer_override is not None:
            self._admin_authorizer = self._admin_authorizer_override
            logger.info("admin authorizer: caller-supplied override (%s)", type(self._admin_authorizer).__name__)
        else:
            self._admin_authorizer = build_admin_authorizer(
                self.config,
                app_base_url=self.app_base_url,
            )

        self.websocket_handler = WebSocketChatHandler(
            session_manager=self.session_manager,
            config=self.config,
            app_base_url=self.app_base_url,
            chat_graph=self.chat_graph,
            embedding_client=self.embedding_client,
            sso_session_store=self.sso_session_store,
            sso_provider=self.sso_provider,
            kb_store=self._kb_store,
            feedback_store=self._feedback_store,
            feedback_authorizer=self._feedback_authorizer,
            token_usage_store=self._token_usage_store,
            conversation_store=self._conversation_store,
            user_settings_store=self._user_settings_store,
            tool_manager=self.tool_manager,
            skill_service=self._skill_service,
        )

        # Check knowledge base status if RAG is enabled
        self._check_kb_status()
        # Setup routes
        self._setup_routes()
        # Mount the React SPA last so it can never take precedence over an
        # API route registered above (BC-002).
        self.spa_dist_dir = None
        if self.config.enable_ui:
            self.spa_dist_dir = mount_spa(self.app, self.config)

        # Setup shutdown handler
        self._setup_shutdown()

        logger.info(f"AutoLangChat Plugin initialized with model: {self.config.model_id}")

    def _init_tools(self) -> None:
        """Build the tools generator and tool manager from ``self.app`` and ``self.config``.

        The generator parses the OpenAPI spec and produces execution metadata;
        the manager dispatches those over HTTP and the in-process internal
        tools (session artifacts, ``load_skill``) by name. Internal names are
        reserved so a colliding OpenAPI operation is skipped. ``load_skill`` is
        registered whenever a skill store exists, but only bound to the model
        while at least one skill is enabled (see :meth:`ToolManager.refresh`).
        """
        internal_tools = build_artifact_tools() if self.config.artifact_enabled else []
        self._skill_service = None
        if getattr(self, "_skill_store", None) is not None:
            self._skill_service = SkillService(
                lambda: getattr(self, "_skill_store", None),
                param_value_max_chars=self.config.skill_param_value_max_chars,
            )
            internal_tools += build_skill_tools(self._skill_service)
        self._tools_generator = ToolsGenerator(  # retained for update_tools()
            app=self.app,
            config=self.config,
            reserved_names=[tool.name for tool in internal_tools],
        )
        self.tool_manager = ToolManager(
            generated_tools=self._tools_generator._generated_tools,
            config=self.config,
            base_url=self._tools_generator.get_api_base_url(),
            internal_tools=internal_tools,
            skill_service=self._skill_service,
        )

    def _infer_variables_from_templates(self) -> list:
        """Infer variable definitions from ``{{PLACEHOLDER}}`` patterns in preset prompt templates.

        Backwards-compatibility fallback when no explicit ``variables:`` section exists in the
        YAML file.  Each unique placeholder is registered as a bare ``{"name": name}``
        definition; the client-side ``_validateVar`` default (non-empty) applies automatically.
        """
        placeholder_re = re.compile(r"\{\{([A-Z0-9_]+)\}\}")

        # Collect unique placeholder names across all templates (preserving first-seen order).
        seen: dict[str, dict] = {}
        for prompt in self._preset_prompts:
            for name in placeholder_re.findall(prompt.get("template", "")):
                if name not in seen:
                    seen[name] = {"name": name}

        return list(seen.values())

    def _assign_preset_prompt_ids(self) -> None:
        """Give every preset prompt a stable, unique ``id`` derived from its ``label``.

        The ``id`` is both the deep-link key (``?prompt=<id>``) and the name of
        the default skill seeded from the preset, so it is always the slug of
        the label; an explicit ``id`` in the preset is ignored. Duplicate slugs
        are disambiguated with a numeric suffix.
        """
        used_ids: set[str] = set()
        for prompt in self._preset_prompts:
            base_id = self._slugify(prompt.get("label", "prompt"))
            candidate = base_id
            suffix = 2
            while candidate in used_ids:
                candidate = f"{base_id}-{suffix}"
                suffix += 1
            used_ids.add(candidate)
            explicit_id = str(prompt.get("id") or "").strip()
            if explicit_id and explicit_id != candidate:
                logger.warning(
                    "Ignoring explicit id %r of preset prompt %r; using %r derived from its label.",
                    explicit_id,
                    prompt.get("label"),
                    candidate,
                )
            prompt["id"] = candidate

    @staticmethod
    def _slugify(text: str) -> str:
        """Convert a label into a URL/query-string-safe slug (lowercase, hyphenated)."""
        slug = re.sub(r"[^a-z0-9]+", "-", (text or "").strip().lower()).strip("-")
        return slug or "prompt"

    async def _build_chat_bootstrap_context(self, request: Request) -> Tuple[Dict[str, Any], Optional[str]]:
        """Assemble the chat bootstrap context.

        Single source of truth for ``GET {chat_endpoint}/config`` (JSON,
        BC-001), which the React SPA reads before rendering (CONTRACT-001
        §6). Returns ``(context, new_sso_session_token)``
        — the token is only set when a silent external-IdP-cookie session
        was just minted and must be persisted as a ``Set-Cookie`` by the
        caller.
        """
        # Get supported auth types from config
        supported_auth_types = []
        if self.config.enable_tool_auth:
            supported_auth_types = self.config.supported_auth_types

        # Check for active SSO session from HttpOnly cookie
        sso_user_display = ""
        sso_user_id: Optional[str] = None
        sso_authenticated = False
        # Set below only when a silent external-IdP-cookie session was
        # just minted (see _try_silent_external_idp_cookie_auth) — the
        # response must carry this as a new sso_session_token cookie so
        # subsequent requests (including the WebSocket handshake) see it.
        session, new_sso_session_token = await self._resolve_sso_session(request)
        if session:
            sso_authenticated = True
            user_info = session.get("user_info", {})
            claims = session.get("id_token_claims", {})
            # Canonical identity — same precedence as WS handler
            # so allowlist checks match what session.user_id holds.
            sso_user_id = extract_user_id_from_sso_session(user_info, claims)
            # Display name is presentation-only; kept separate.
            sso_user_display = (
                user_info.get("email")
                or claims.get("email")
                or user_info.get("username")
                or claims.get("cognito:username", "")
            )

        # Feedback rendering gate (server-side, feature-only).
        #
        # At HTTP-render time we cannot reliably know the
        # caller's identity: SSO is one mechanism, but tool-
        # auth (oauth2/api_key/…) delivers ``user_id`` via the
        # WebSocket ``auth`` message, not via cookies. Rather
        # than guess, we render the controls whenever the
        # feature is configured and defer per-user
        # authorization to the WebSocket handler, which
        # re-checks every submit against ``session.user_id``
        # via the configured :class:`FeedbackAuthorizer`.
        #
        # Hiding the UI is not a security boundary; the
        # authorizer in ``_handle_feedback_message`` is.
        #
        # Exception: when no mechanism that produces a
        # ``user_id`` is configured (no SSO and no
        # auth_verification_endpoint) AND anonymous feedback
        # is disabled, no submit can ever succeed, so we
        # suppress the UI to avoid showing controls that
        # would always error.
        #
        # Note: ``enable_tool_auth`` alone is NOT a user-
        # identity signal — tool-auth credentials are only
        # turned into ``session.metadata['verified_user_info']``
        # (and therefore a ``user_id``) when an
        # ``auth_verification_endpoint`` is configured.
        user_identity_available = bool(self.config.sso_enabled or self.config.auth_verification_endpoint)
        feedback_enabled = bool(
            self.config.feedback_enabled
            and self._feedback_store is not None
            and (user_identity_available or self.config.feedback_allow_anonymous)
        )
        # Per-user allowlist gate for SSO users: identity is
        # available at render time via cookie, so we can suppress
        # the UI immediately for unlisted users. Non-SSO (tool-auth)
        # identity only arrives via the WebSocket ``auth`` message;
        # those users see the controls but are gated server-side by
        # the FeedbackAuthorizer on every submission.
        if feedback_enabled and self.config.feedback_authorized_users and sso_authenticated:
            feedback_enabled = bool(sso_user_id) and self._feedback_authorizer.can_submit(sso_user_id)
        logger.debug(
            "Feedback UI gate resolved: feedback_enabled=%s",
            feedback_enabled,
        )

        # Same principle as feedback_enabled above: gate on the
        # store actually being configured, not just the raw
        # config flag, so the sidebar isn't shown when the
        # backend failed to construct (misconfiguration, missing
        # optional dependency, etc.).
        conversation_persistence_enabled = bool(
            self.config.conversation_persistence_enabled and self._conversation_store is not None
        )

        context = {
            "websocket_url": self.config.websocket_endpoint,
            "ui_endpoint": self.config.ui_endpoint,
            "auth_enabled": self.config.enable_tool_auth,
            "require_tool_auth": self.config.require_tool_auth,
            "supported_auth_types": supported_auth_types,
            "default_auth_type": self.config.default_auth_type or "",
            "ui_title": self.config.ui_title,
            "model_id": self.config.model_id,
            "default_region": self.config.default_region,
            "model_display_name": self.config.get_model_display_name(),
            "ui_welcome_message": self.config.ui_welcome_message,
            "app_title": self.app.title or "API",
            "preset_prompts": self._preset_prompts,
            "preset_variables": self._preset_variables,
            "sso_enabled": self.config.sso_enabled,
            "sso_login_url": f"{self.config.chat_endpoint}/auth/sso/login",
            "sso_logout_url": f"{self.config.chat_endpoint}/auth/sso/logout",
            "sso_refresh_url": f"{self.config.chat_endpoint}/auth/sso/refresh",
            "sso_authenticated": sso_authenticated,
            "sso_user_display": sso_user_display,
            "auth_expiration_behaviour": self.config.auth_expiration_behaviour,
            "sso_session_renewal_interval": self.config.sso_session_renewal_interval,
            "feedback_enabled": feedback_enabled,
            "lock_input_while_responding": self.config.ui_lock_input_while_responding,
            # Admin Dashboard button visibility probe.
            # When admin_enabled=False the button is never
            # rendered; the capability endpoint is also
            # absent so any stale client request gets 404.
            "admin_enabled": self.config.admin_enabled,
            "admin_prefix": (f"{self.config.chat_endpoint}/admin" if self.config.admin_enabled else ""),
            "dashboard_url": dashboard_path(self.config.ui_endpoint) if self.config.admin_enabled else "",
            "conversation_persistence_enabled": conversation_persistence_enabled,
            # Same gate as ``/admin/_capabilities``; the SPA swaps the preset bar for slash commands.
            "skills_enabled": getattr(self, "_skill_store", None) is not None,
            # Dynamic parameter overrides settings sidebar.
            "enable_config_sidebar": bool(self.config.enable_config_sidebar and self.config.enable_dynamic_overrides),
            "allowed_dynamic_overrides": self.config.allowed_dynamic_overrides,
            # Model choices for the sidebar's model_id dropdown, sourced from
            # AUTOCHAT_AVAILABLE_MODELS (falls back to the full langchain-aws
            # catalog). Each entry is {"id": model_id, "name": display_name,
            # ...} -- the UI only ever renders "name"; the backend keeps using
            # "id" (model_id). The grouped variant drives the two-level
            # model_family -> model dropdown; the flat list is still used for
            # per-model capability lookups by id.
            "available_models": self.config.get_available_models_for_ui(),
            "available_model_groups": self.config.get_available_models_grouped_for_ui(),
            "provider_catalog": self.config.get_provider_catalog_for_ui(),
            # Current global values for every overridable parameter, so the
            # sidebar's controls start at the actual effective defaults rather
            # than an arbitrary client-side fallback.
            "override_defaults": self.config.get_override_defaults(),
        }
        return context, new_sso_session_token

    def _apply_new_sso_cookie(self, response, request: Request, new_sso_session_token: Optional[str]) -> None:
        """Persist a freshly-minted silent-cookie SSO session token, if any.

        Called after the JSON bootstrap route so a session minted via the
        silent-cookie path (see ``_resolve_sso_session``) is set the same way
        as a normal SSO callback.
        """
        if not new_sso_session_token:
            return
        forwarded_proto = request.headers.get("x-forwarded-proto", "").split(",", 1)[0].strip().lower()
        is_secure = forwarded_proto == "https" or request.url.scheme == "https"
        response.set_cookie(
            key="sso_session_token",
            value=new_sso_session_token,
            httponly=True,
            samesite="lax",
            secure=is_secure,
            max_age=self.config.sso_session_ttl,
        )

    def _setup_routes(self):
        """Setup FastAPI routes for chat functionality"""

        # Health check endpoint
        @self.app.get(f"{self.config.chat_endpoint}/health")
        async def chat_health():
            """Health check for autolangchat service"""
            region = _default_provider_region()
            try:
                await get_provider_registry(self.config).health(self.config.model_id)
                llm_status = {
                    "status": "healthy",
                    "model": self.config.model_id,
                    "region": region,
                    "response_received": True,
                }
            except Exception as _hc_err:
                llm_status = {
                    "status": "unhealthy",
                    "error": get_provider_registry(self.config).redact_error(self.config.model_id, _hc_err),
                    "model": self.config.model_id,
                    "region": region,
                }
                return JSONResponse(
                    {
                        "status": "degraded",
                        "llm": llm_status,
                        "config": {
                            "model_id": self.config.model_id,
                            "region": region,
                            "ui_enabled": self.config.enable_ui,
                            "max_sessions": self.config.max_sessions,
                        },
                    }
                )

            return JSONResponse(
                {
                    "status": "healthy",
                    "llm": llm_status,
                    "config": {
                        "model_id": self.config.model_id,
                        "region": region,
                        "ui_enabled": self.config.enable_ui,
                        "max_sessions": self.config.max_sessions,
                    },
                }
            )

        # WebSocket endpoint
        @self.app.websocket(self.config.websocket_endpoint)
        async def websocket_chat(
            websocket: WebSocket,
            user_id: Optional[str] = None,
            session_id: Optional[str] = None,
        ):
            """WebSocket endpoint for real-time chat.

            Pass ``?session_id=<uuid>`` to reconnect to an existing checkpoint
            and resume conversation history (requires Postgres checkpointer).
            """

            await self.websocket_handler.handle_connection(websocket, user_id, preferred_session_id=session_id)

        # Chat UI (BC-001/BC-002): the React SPA is mounted at ``ui_endpoint``
        # after this method returns (see ``mount_spa`` in ``__init__``), so this
        # block only registers the JSON bootstrap endpoint it reads at start-up.
        if self.config.enable_ui:

            # JSON bootstrap endpoint (BC-001): mapped to the camelCase
            # payload in CONTRACT-001 §6, so the SPA can start without any
            # Jinja-interpolated <script> (incompatible with a strict CSP).
            @self.app.get(f"{self.config.chat_endpoint}/config")
            async def chat_bootstrap_config(request: Request):
                """Serve the chat bootstrap configuration as JSON"""
                try:
                    context, new_sso_session_token = await self._build_chat_bootstrap_context(request)
                except Exception as e:
                    logger.error(f"Bootstrap config build failed: {str(e)}")
                    return JSONResponse({"error": str(e)}, status_code=500)

                response = JSONResponse(_build_bootstrap_payload(context))
                # ssoAuthenticated reflects the caller's own per-request session,
                # so this response must never be cached.
                response.headers["Cache-Control"] = "no-store"
                self._apply_new_sso_cookie(response, request, new_sso_session_token)
                return response

        # Statistics endpoint is registered after the admin block, where
        # ``require_admin`` exists, so its security schemes reach OpenAPI.

        # Tools information endpoint
        @self.app.get(f"{self.config.chat_endpoint}/tools")
        async def chat_tools():
            """Get available tools information"""

            try:
                tools_desc = self._tools_generator.generate_tools_desc()
                tools_metadata = self._tools_generator.get_all_tools_metadata()
                tools_stats = self.tool_manager.get_statistics()

                return JSONResponse(
                    {
                        "tools_description": tools_desc,
                        "tools_metadata": tools_metadata,
                        "statistics": tools_stats,
                    }
                )
            except Exception as e:
                logger.error(f"Failed to get tools info: {str(e)}")
                return JSONResponse({"error": str(e)}, status_code=500)

        # Semantic search endpoint (Knowledge Base)
        if self.config.enable_rag:

            @self.app.post(f"{self.config.chat_endpoint}/knowledge/search", response_model=SemanticSearchResponse)
            async def semantic_search(request: SemanticSearchRequest):
                """
                Perform semantic similarity search in the knowledge base.

                Requires ENABLE_RAG=true in configuration.
                Returns top-K most relevant chunks based on the query.
                """
                local_store = None
                try:
                    # Use the shared KB store; create one on-demand if
                    # startup init was deferred (e.g. pg was unreachable).
                    vector_db = self._kb_store
                    if vector_db is None:
                        from .db import create_kb_store

                        vector_db = create_kb_store(self.config)
                        local_store = vector_db

                    # Generate embedding for the query
                    query_embedding = await self.embedding_client.generate_embedding(
                        text=request.query, model_id=self.config.kb_embedding_model
                    )

                    # Build filters dict
                    filters = None
                    if request.filters:
                        filters = {}
                        if request.filters.source:
                            filters["source"] = request.filters.source
                        if request.filters.topic:
                            filters["topic"] = request.filters.topic
                        if request.filters.date_after:
                            filters["date_after"] = request.filters.date_after
                        if request.filters.date_before:
                            filters["date_before"] = request.filters.date_before

                    # Perform search using configured weights
                    results = vector_db.hybrid_search(
                        query=request.query,
                        query_embedding=query_embedding,
                        limit=request.limit,
                        min_score=request.min_score,
                        filters=filters,
                        semantic_weight=self.config.kb_semantic_weight,
                        keyword_weight=self.config.kb_keyword_weight,
                    )

                    # Format results
                    formatted_results = [
                        SemanticSearchResult(
                            chunk_id=r["chunk_id"],
                            content=r["content"],
                            similarity_score=r["similarity_score"],
                            document_id=r["document_id"],
                            title=r.get("title"),
                            source=r.get("source"),
                            source_url=r.get("source_url"),
                            topic=r.get("topic"),
                            chunk_index=r["chunk_index"],
                        )
                        for r in results
                    ]

                    return SemanticSearchResponse(
                        results=formatted_results,
                        query=request.query,
                        total_results=len(formatted_results),
                        min_score=request.min_score,
                    )

                except Exception as e:
                    logger.error(f"Semantic search failed: {str(e)}")
                    return JSONResponse({"error": f"Search failed: {str(e)}"}, status_code=500)
                finally:
                    if local_store is not None:
                        local_store.close()

        # SSO endpoints (only when SSO is enabled)
        if self.config.sso_enabled:
            self._setup_sso_routes()

        # MCP (Model Context Protocol) endpoint (only when MCP is enabled)
        if self.config.mcp_enabled:
            self._setup_mcp_routes()

        # Conversation REST endpoints (per-user, named, persisted
        # conversations). Only registered when a conversation store is
        # actually wired; otherwise every call would 500. Independent of
        # ``admin_enabled`` — this is a regular user-facing feature, not
        # part of the admin surface.
        if self.config.conversation_persistence_enabled and self._conversation_store is not None:
            from .conversation_routes import register_conversation_routes

            register_conversation_routes(
                self.app,
                prefix=self.config.chat_endpoint,
                conversation_store=self._conversation_store,
                chat_graph=self.chat_graph,
                require_conversation_user=self._build_require_conversation_user(),
                in_progress=self.websocket_handler.in_progress,
                artifact_store=self.session_manager.artifact_store,
            )
        else:
            logger.info(
                "Conversation REST routes skipped: conversation_persistence_enabled=False " "or backend not configured"
            )

        # User skill catalog (enabled skills, never their instructions). Only
        # registered when a skill store is wired; independent of
        # ``admin_enabled`` like the conversation routes above. The store is
        # resolved per request because it is opened later, in startup().
        if getattr(self, "_skill_store", None) is not None:
            from .skill_catalog_routes import register_skill_catalog_route

            register_skill_catalog_route(
                self.app,
                prefix=self.config.chat_endpoint,
                get_skill_store=lambda: getattr(self, "_skill_store", None),
                require_catalog_user=self._build_require_skill_catalog_user(),
            )
        else:
            logger.info("Skill catalog route skipped: skills disabled or backend not configured")

        # Admin endpoints. Reserve the
        # ``/admin/synthesis/*`` prefix for the synthesis provenance endpoint(s).
        # registered here so unknown subpaths get a clean 404.
        if self.config.admin_enabled:
            self._setup_admin_routes()

            # Admin only; unregistered (404) when the admin API is disabled,
            # matching the ``/admin/*`` block.
            @self.app.get(f"{self.config.chat_endpoint}/stats")
            async def chat_statistics(identity=Depends(self._require_admin)):  # noqa: B008
                """Get chat statistics"""

                try:
                    stats = await self.websocket_handler.get_statistics()
                    return JSONResponse(stats)
                except Exception as e:
                    logger.error(f"Failed to get statistics: {str(e)}")
                    return JSONResponse({"error": str(e)}, status_code=500)

        logger.info("Chat routes setup complete:")
        logger.info(f"  WebSocket: {self.config.websocket_endpoint}")
        logger.info(f"  Health: {self.config.chat_endpoint}/health")
        logger.info(f"  Stats: {self.config.chat_endpoint}/stats")
        logger.info(f"  Tools: {self.config.chat_endpoint}/tools")
        if self.config.enable_rag:
            search_mode = f"Semantic={self.config.kb_semantic_weight}, Keyword={self.config.kb_keyword_weight}"
            logger.info(f"  Knowledge Search: {self.config.chat_endpoint}/knowledge/search ({search_mode})")
        if self.config.enable_ui:
            logger.info(f"  UI: {self.config.ui_endpoint}")
        if self.config.conversation_persistence_enabled and self._conversation_store is not None:
            logger.info(f"  Conversations: {self.config.chat_endpoint}/conversations")
        if self.config.admin_enabled:
            logger.info(f"  Admin Capabilities: {self.config.chat_endpoint}/admin/_capabilities")
        if self.config.sso_enabled:
            logger.info(f"  SSO Login: {self.config.chat_endpoint}/auth/sso/login")
            logger.info(f"  SSO Callback: {self.config.sso_callback_path}")
        if self.config.mcp_enabled:
            logger.info(f"  MCP: {self.config.mcp_endpoint}")

    def _setup_mcp_routes(self):
        """Mount the MCP (Model Context Protocol) Streamable HTTP endpoint.

        Called by ``_setup_routes`` when ``config.mcp_enabled`` is True.
        ``self._mcp_session_manager.handle_request`` is a raw ASGI callable
        (``(scope, receive, send) -> None``); mounting it directly means
        every HTTP method the Streamable HTTP transport needs (POST for
        JSON-RPC, GET for the SSE stream, DELETE for session termination)
        reaches it, matching how the SPA build is mounted in ``spa.mount_spa``.

        The session manager's ``run()`` context (which starts its internal
        task group) is entered during ``plugin.startup()`` — see
        ``_do_startup`` — and exited during ``plugin.shutdown()``. Routes
        must be mounted before that so the endpoint exists as soon as the
        app starts serving traffic.

        When SSO is also enabled, additionally mounts the RFC 9728
        ``/.well-known/oauth-protected-resource`` and RFC 8414
        ``/.well-known/oauth-authorization-server`` discovery routes so
        spec-compliant MCP clients can auto-discover the IdP and perform
        Authorization Code + PKCE themselves (see ``mcp/discovery.py``). The
        actual login flow is unchanged — MCP clients use the existing
        ``/chat/auth/sso/login`` web route and present the resulting
        ``session_token`` as a Bearer token on MCP requests.

        The protected-resource route needs an *absolute* public URL for
        this endpoint (RFC 9728's ``resource`` field); if neither
        ``sso_public_base_url`` nor ``api_base_url`` is configured, that
        route is skipped (logged, not raised) rather than crashing plugin
        startup with an ``AnyHttpUrl`` validation error on a bare relative
        path. The AS-metadata route is unaffected — it doesn't depend on
        this app's own URL, only on the IdP's resolved endpoints.
        """
        self.app.mount(self.config.mcp_endpoint, self._mcp_session_manager.handle_request)

        if self.config.sso_enabled:
            base_url = (self.config.sso_public_base_url or self.config.api_base_url or "").rstrip("/")
            if base_url:
                resource_url = f"{base_url}{self.config.mcp_endpoint}"
                for route in build_protected_resource_routes(resource_url, self.sso_provider, self.config):
                    self.app.router.routes.append(route)
            else:
                logger.warning(
                    "Skipping /.well-known/oauth-protected-resource: neither "
                    "sso_public_base_url nor api_base_url is configured, so no "
                    "absolute resource URL can be resolved. Set "
                    "AUTOCHAT_SSO_PUBLIC_BASE_URL or AUTOCHAT_API_BASE_URL to enable it."
                )
            self.app.router.routes.append(build_authorization_server_metadata_route(self.sso_provider, self.config))

    def _safe_return_to(self, next_param: Optional[str]) -> Optional[str]:
        """Validate a client-supplied post-SSO-login redirect target.

        Only same-site, relative paths under a configured return prefix are
        allowed. This rejects absolute URLs, protocol-relative URLs
        (``//evil.com``), and any value containing a scheme, which together
        prevent an open-redirect via a crafted ``next`` value.

        The prefix check is done against the *decoded and normalized* path
        (percent-encoding decoded, then dot-segments collapsed via
        ``posixpath.normpath``), not the raw string — browsers normalize
        ``..`` segments (including percent-encoded variants like ``%2e%2e``,
        per the WHATWG URL spec's dot-segment handling) when resolving a
        redirect's ``Location``, so a raw value like
        ``/chat/ui/../../admin`` or ``/chat/ui/%2e%2e/%2e%2e/admin`` would
        otherwise pass a naive prefix check while
        actually navigating outside the UI subtree once resolved
        client-side.

        Returns ``None`` when ``next_param`` is missing or fails validation
        (falls back to the plain chat UI root).
        """

        def reject(reason: str) -> Optional[str]:
            logger.warning("Rejected SSO return target: %s", reason)
            return None

        if not next_param:
            return None
        if "://" in next_param:
            return reject("absolute URL")
        if next_param.startswith("//"):
            return reject("protocol-relative URL")
        if "\\" in next_param:
            return reject("backslash")
        if not next_param.startswith("/"):
            return reject("non-relative path")
        parsed_target = urlsplit(next_param)
        decoded_path = unquote(parsed_target.path)
        normalized_path = posixpath.normpath(decoded_path)
        if not any(
            normalized_path == prefix or normalized_path.startswith(f"{prefix.rstrip('/')}/")
            for prefix in self.config.sso_allowed_return_prefixes
        ):
            return reject("path is not allow-listed")
        return urlunsplit(("", "", parsed_target.path, parsed_target.query, parsed_target.fragment))

    async def _resolve_sso_session(self, request: Request) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        """Resolve the SSO session (if any) that applies to this request.

        Checks the request's own ``sso_session_token`` HttpOnly cookie
        first. If that doesn't yield a live session and
        ``config.sso_trust_external_idp_cookies`` is enabled, falls back to
        minting one from a shared external IdP cookie — see
        ``_try_silent_external_idp_cookie_auth``.

        Returns:
            A ``(session, new_session_token)`` tuple:

            - ``session``: the session dict, or ``None`` if unauthenticated.
            - ``new_session_token``: only set when a *new* session was just
              minted via the silent external-cookie path — the caller must
              persist it as a fresh ``sso_session_token`` response cookie.
              ``None`` when the session came from the request's own
              existing cookie (nothing new to persist), or when there is no
              session at all.
        """
        if not self.config.sso_enabled or not self.sso_session_store:
            return None, None

        _load_sso_imports()
        session_token = request.cookies.get("sso_session_token")
        if session_token:
            session_id = type(self.sso_session_store).validate_session_token(
                session_token,
                self.config.sso_session_secret,
            )
            if session_id:
                session = self.sso_session_store.get_session(session_id)
                if session:
                    return session, None

        if self.config.sso_trust_external_idp_cookies:
            result = await self._try_silent_external_idp_cookie_auth(request)
            if result:
                new_session_token, session = result
                return session, new_session_token

        return None, None

    async def _try_silent_external_idp_cookie_auth(self, request: Request) -> Optional[Tuple[str, Dict[str, Any]]]:
        """Best-effort: mint our own SSO session from an external Cognito IdP cookie.

        Opt-in via ``config.sso_trust_external_idp_cookies`` (default off) —
        see that field's docstring for the full trust-boundary explanation.
        Looks for the exact cookie names Amazon Cognito's JS SDK writes when
        it's configured with ``CookieStorage`` (not its localStorage
        default): ``CognitoIdentityServiceProvider.<client_id>.LastAuthUser``
        to find the active username, then the matching
        ``...<username>.idToken`` / ``...accessToken`` / ``...refreshToken``.

        The ID token is put through the exact same validation as a normal
        SSO callback (JWKS signature, issuer, audience=our own
        ``sso_client_id``, expiry) via ``SSOProvider.validate_id_token`` —
        this is what makes it safe to trust a token this app never
        requested itself: it only succeeds if the token was issued to the
        SAME registered App Client as this app's own SSO config, by the
        SAME issuer. A token minted for a different App Client/issuer fails
        audience/issuer validation and this silently returns ``None``.

        Returns:
            A ``(session_token, session)`` tuple if a valid external session
            was found and adopted — ``session_token`` in the same format
            ``generate_session_token`` returns after a normal callback, and
            ``session`` the freshly created session dict (returned directly
            so the caller doesn't need to decode ``session_token`` again to
            look it back up). Otherwise ``None`` (caller falls through to
            the normal SSO login redirect).
        """
        if not self.config.sso_trust_external_idp_cookies or not self.config.sso_client_id:
            return None

        client_id = self.config.sso_client_id
        cookie_prefix = f"CognitoIdentityServiceProvider.{client_id}"
        last_auth_user = request.cookies.get(f"{cookie_prefix}.LastAuthUser")
        if not last_auth_user:
            return None

        id_token = request.cookies.get(f"{cookie_prefix}.{last_auth_user}.idToken")
        if not id_token:
            return None
        access_token = request.cookies.get(f"{cookie_prefix}.{last_auth_user}.accessToken")
        if not access_token:
            # The normal SSO callback path always has an access_token from
            # the token exchange response, and its presence lets
            # validate_id_token verify the OIDC `at_hash` claim (binding the
            # ID token to this specific access token). Requiring it here
            # too keeps the silent-cookie path at the same validation
            # strength — real Cognito CookieStorage writes all three
            # tokens together, so this should never reject a genuine
            # external session.
            return None
        refresh_token = request.cookies.get(f"{cookie_prefix}.{last_auth_user}.refreshToken")

        _load_sso_imports()
        try:
            await self.sso_provider.discover()
            id_token_claims = await self.sso_provider.validate_id_token(id_token, access_token=access_token)
        except (SSODiscoveryError, SSOValidationError) as exc:
            logger.debug("Silent external IdP cookie auth declined: %s", exc)
            return None

        tokens = {"id_token": id_token, "access_token": access_token, "refresh_token": refresh_token}
        # This access token wasn't obtained via our own token exchange, so
        # there's no IdP-reported expires_in to attach -- read the token's own
        # exp claim instead (trusted via its at_hash binding to the
        # already-validated id_token above). Without this, create_session()
        # would fall back to treating it as valid for the full app-session TTL
        # (hours/days), so proactive/reactive checks would never refresh it
        # before the real (much shorter) IdP expiry hits and a tool call 401s.
        expires_in = access_token_expires_in(access_token)
        if expires_in is not None:
            tokens["expires_in"] = expires_in
        session_id = self.sso_session_store.create_session(
            tokens=tokens,
            user_info={},
            id_token_claims=id_token_claims,
        )
        logger.info("Silent SSO session established from external IdP cookie (session=%s)", session_id)
        session_token = self.sso_session_store.generate_session_token(
            session_id=session_id,
            sso_session_secret=self.config.sso_session_secret,
        )
        return session_token, self.sso_session_store.get_session(session_id)

    def _setup_sso_routes(self):
        """Register SSO HTTP endpoints on the FastAPI app.

        Called by ``_setup_routes`` when ``config.sso_enabled`` is True.
        All four endpoints are registered; an error page is shown for
        callback failures so the browser is never left on a raw 4xx.
        """
        _load_sso_imports()
        sso_login_url = f"{self.config.chat_endpoint}/auth/sso/login"

        @self.app.get(sso_login_url)
        async def sso_login(next: Optional[str] = Query(default=None)):  # noqa: B008
            """Initiate the OAuth2 Authorization Code + PKCE flow.

            Generates a cryptographically random ``state`` and ``code_verifier``,
            stores them in the pending auth store, then redirects the browser
            to the IdP authorization URL.

            The optional ``next`` query parameter lets the caller request a
            post-login redirect back to a specific chat UI URL (e.g. one
            carrying a deep-link ``?prompt=...`` querystring) instead of the
            bare chat root. It is validated against open-redirect abuse
            (must be a same-site relative path under the chat UI endpoint)
            before being stored server-side alongside the PKCE state — never
            trust it directly as a redirect target.
            """
            try:
                await self.sso_provider.discover()
            except SSODiscoveryError as exc:
                logger.error("SSO discovery failed: %s", exc)
                return JSONResponse(
                    {"error": "sso_discovery_failed", "detail": str(exc)},
                    status_code=502,
                )

            state = secrets.token_urlsafe(32)
            auth_url, code_verifier = self.sso_provider.build_authorization_url(state=state)
            return_to = self._safe_return_to(next)
            self.sso_session_store.store_pending(state, code_verifier, return_to=return_to)

            logger.debug("SSO login initiated, redirecting to IdP (state=%s)", state[:8])
            return RedirectResponse(url=auth_url, status_code=302)

        @self.app.get(self.config.sso_callback_path)
        async def sso_callback(
            request: Request,
            code: Optional[str] = None,
            state: Optional[str] = None,
            error: Optional[str] = None,
            error_description: Optional[str] = None,
        ):
            """Handle the OAuth2 authorization code callback from the IdP.

            Validates the state (CSRF), exchanges the code for tokens, validates
            the ID token, creates an SSO session, sets an HttpOnly cookie with
            the session token, and redirects back to the chat UI.
            """
            # Handle IdP-returned errors
            if error:
                logger.warning("IdP returned error in callback: %s — %s", error, error_description)
                return HTMLResponse(
                    content=(
                        f"<html><body><h1>SSO Login Failed</h1>"
                        f"<p><strong>{html.escape(error)}</strong>: "
                        f"{html.escape(error_description or '')}</p>"
                        f"<p><a href='{html.escape(self.config.ui_endpoint)}'>Back to chat</a></p>"
                        "</body></html>"
                    ),
                    status_code=400,
                )

            # Validate required parameters
            if not code or not state:
                return HTMLResponse(
                    content="<html><body><h1>SSO Error</h1><p>Missing code or state parameter.</p></body></html>",
                    status_code=400,
                )

            # Validate state (CSRF protection) — one-time use
            pending = self.sso_session_store.pop_pending(state)
            if pending is None:
                logger.warning("SSO callback received unknown or expired state: %s", state[:8])
                return HTMLResponse(
                    content=(
                        "<html><body><h1>SSO Error</h1>"
                        "<p>Invalid or expired state parameter. Please try logging in again.</p>"
                        f"<p><a href='{html.escape(sso_login_url)}'>Try again</a></p>"
                        "</body></html>"
                    ),
                    status_code=400,
                )
            code_verifier = pending["code_verifier"]
            return_to = pending["return_to"]

            # Exchange authorization code for tokens
            try:
                tokens = await self.sso_provider.exchange_code(code=code, code_verifier=code_verifier)
            except (SSOTokenError, SSODiscoveryError) as exc:
                logger.error("SSO token exchange failed: %s", exc)
                return HTMLResponse(
                    content=(
                        f"<html><body><h1>SSO Error</h1>"
                        f"<p>Token exchange failed: {html.escape(str(exc))}</p>"
                        f"<p><a href='{html.escape(sso_login_url)}'>Try again</a></p>"
                        "</body></html>"
                    ),
                    status_code=502,
                )

            # Validate ID token
            id_token_claims: dict = {}
            if tokens.get("id_token"):
                try:
                    id_token_claims = await self.sso_provider.validate_id_token(
                        tokens["id_token"],
                        access_token=tokens.get("access_token"),
                    )
                except SSOValidationError as exc:
                    logger.error("SSO ID token validation failed: %s", exc)
                    return HTMLResponse(
                        content=(
                            f"<html><body><h1>SSO Error</h1>"
                            f"<p>ID token validation failed: {html.escape(str(exc))}</p>"
                            f"<p><a href='{html.escape(sso_login_url)}'>Try again</a></p>"
                            "</body></html>"
                        ),
                        status_code=401,
                    )

            # Guard: reject tokens without an access_token (IdP misconfiguration)
            if not tokens.get("access_token"):
                logger.error("SSO token exchange returned no access_token")
                return HTMLResponse(
                    content=(
                        "<html><body><h1>SSO Error</h1>"
                        "<p>The identity provider did not return an access token. "
                        "Please check the SSO client configuration.</p>"
                        f"<p><a href='{html.escape(sso_login_url)}'>Try again</a></p>"
                        "</body></html>"
                    ),
                    status_code=502,
                )

            # Fetch user info (best-effort — some IdPs may not have userinfo endpoint)
            user_info: dict = {}
            if self.sso_provider.has_userinfo_endpoint and tokens.get("access_token"):
                try:
                    user_info = await self.sso_provider.get_user_info(tokens["access_token"])
                except (SSOTokenError, SSODiscoveryError) as exc:
                    logger.warning("Could not fetch user info (non-fatal): %s", exc)

            # Create SSO session
            session_id = self.sso_session_store.create_session(
                tokens=tokens,
                user_info=user_info,
                id_token_claims=id_token_claims,
            )
            session_token = self.sso_session_store.generate_session_token(
                session_id=session_id,
                sso_session_secret=self.config.sso_session_secret,
            )

            # Redirect to chat UI; rely on HttpOnly cookie for auth.
            # Avoid placing the session token in the URL, which can leak via
            # browser history, logs, proxies, and referrers.
            # Determine if the original client request was over HTTPS.
            # Behind a TLS-terminating reverse proxy (ALB, nginx, etc.),
            # request.url.scheme is typically "http"; the real scheme
            # is conveyed via the X-Forwarded-Proto header.
            forwarded_proto = request.headers.get("x-forwarded-proto", "").split(",", 1)[0].strip().lower()
            is_secure = forwarded_proto == "https" or request.url.scheme == "https"

            response = RedirectResponse(url=return_to or self.config.ui_endpoint, status_code=302)
            response.set_cookie(
                key="sso_session_token",
                value=session_token,
                httponly=True,
                samesite="lax",
                secure=is_secure,
                max_age=self.config.sso_session_ttl,
            )
            logger.debug("SSO callback complete; session created: %s", session_id)
            return response

        @self.app.post(f"{self.config.chat_endpoint}/auth/sso/refresh")
        async def sso_refresh(request: Request):
            """Refresh SSO tokens using the stored refresh token.

            Expects the session token either as a Bearer Authorization header,
            in the request JSON body as ``{"session_token": "..."}``, or (for
            same-origin browser calls that can't read the HttpOnly cookie
            directly) the ``sso_session_token`` cookie itself. Returns the new
            session expiry on success, and also reissues the ``sso_session_token``
            cookie with a fresh ``max_age`` -- this is what lets a periodic
            client-side call (see chat-client.js) keep a long-lived tab's
            browser cookie from ever reaching its hard expiry, independent of
            the in-memory session_token reissuing done by the proactive/reactive
            WebSocket refresh paths (which only affect the current connection,
            not the cookie the browser will present on a future reconnect).
            """
            # Extract session token
            session_token = None
            from_cookie_only = False
            auth_header = request.headers.get("Authorization", "")
            if auth_header.startswith("Bearer "):
                session_token = auth_header[7:]
            else:
                try:
                    body = await request.json()
                    session_token = body.get("session_token")
                except Exception:
                    pass
            if not session_token:
                session_token = request.cookies.get("sso_session_token")
                from_cookie_only = bool(session_token)

            if not session_token:
                return JSONResponse({"error": "missing_session_token"}, status_code=401)

            session_id = type(self.sso_session_store).validate_session_token(
                session_token, self.config.sso_session_secret
            )
            if not session_id:
                return JSONResponse({"error": "invalid_session_token"}, status_code=401)

            session = self.sso_session_store.get_session(session_id)
            if not session:
                return JSONResponse({"error": "session_not_found"}, status_code=401)

            if not session.get("refresh_token"):
                return JSONResponse({"error": "no_refresh_token"}, status_code=400)

            # Goes through the same lock-guarded helper as the proactive/reactive
            # auto-refresh paths, so a manual refresh here can never race one of
            # those and submit the same (often single-use/rotating) refresh
            # token twice. The helper itself swallows IdP errors and returns
            # None rather than raising -- it doesn't distinguish "no session"/
            # "no refresh token" (already checked above) from an actual IdP
            # failure, so this endpoint can no longer report IdP failure detail.
            updated_session = await refresh_sso_session_if_needed(self.sso_session_store, self.sso_provider, session_id)
            if updated_session is None:
                return JSONResponse({"error": "refresh_failed"}, status_code=502)

            # Issue a new session token reflecting the updated expiry
            new_session_token = self.sso_session_store.generate_session_token(
                session_id=session_id,
                sso_session_secret=self.config.sso_session_secret,
            )
            forwarded_proto = request.headers.get("x-forwarded-proto", "").split(",", 1)[0].strip().lower()
            is_secure = forwarded_proto == "https" or request.url.scheme == "https"
            # When the caller authenticated purely via the HttpOnly cookie (the
            # periodic same-origin renewal call from chat-client.js), the body
            # must NOT also return the raw token -- same-origin JS (e.g. an XSS
            # payload) could otherwise call this endpoint relying solely on the
            # auto-attached cookie and read the token straight out of the JSON
            # response, defeating the whole point of HttpOnly. Only a caller that
            # explicitly supplied the token itself (Bearer header / body field --
            # i.e. already had it, nothing new leaked) gets it echoed back.
            response_body: Dict[str, Any] = {
                "expires_at": updated_session["expires_at"] if updated_session else None,
            }
            if not from_cookie_only:
                response_body["session_token"] = new_session_token
            response = JSONResponse(response_body)
            response.set_cookie(
                key="sso_session_token",
                value=new_session_token,
                httponly=True,
                samesite="lax",
                secure=is_secure,
                max_age=self.config.sso_session_ttl,
            )
            return response

        @self.app.post(f"{self.config.chat_endpoint}/auth/sso/logout")
        async def sso_logout(request: Request):
            """Invalidate the SSO session and clear the session cookie."""
            # Extract session token
            session_token = None
            auth_header = request.headers.get("Authorization", "")
            if auth_header.startswith("Bearer "):
                session_token = auth_header[7:]
            else:
                try:
                    body = await request.json()
                    session_token = body.get("session_token")
                except Exception:
                    pass
            if not session_token:
                session_token = request.cookies.get("sso_session_token")

            if session_token:
                session_id = type(self.sso_session_store).validate_session_token(
                    session_token, self.config.sso_session_secret
                )
                if session_id:
                    self.sso_session_store.delete_session(session_id)
                    logger.debug("SSO session deleted on logout: %s", session_id)

            response = JSONResponse({"logged_out": True})
            response.delete_cookie(key="sso_session_token")
            return response

    def _check_kb_status(self):
        """
        Check knowledge base status on startup if RAG is enabled.

        This method:
        1. Does nothing if ENABLE_RAG=false (default - backward compatible)
        2. Validates config exists if RAG is enabled
        3. Checks if KB has content (via get_stats for any backend)
        4. Defers actual population to async startup event if kb_populate_on_startup=True
        """
        # Skip all KB checks if RAG is disabled (backward compatible)
        if not self.config.enable_rag:
            logger.debug("RAG is disabled (ENABLE_RAG=false) - skipping KB checks")
            return

        logger.info("RAG is enabled (ENABLE_RAG=true) - checking knowledge base status")

        try:
            storage_type = self.config.kb_storage_type

            logger.info(f"  KB Storage: {storage_type}")

            # For SQLite, also log the file path
            if storage_type == "sqlite":
                db_path = self.config.kb_database_path
                db_file_exists = os.path.exists(db_path)
                logger.info(f"  KB Database: {db_path} {'✅ exists' if db_file_exists else '❌ missing'}")

            # Store state for startup event
            self._kb_needs_population = False

            # Try to query the store for content
            kb_has_content = False
            chunk_count = 0
            kb_stats_error = None
            if self._kb_store:
                try:
                    stats = self._kb_store.get_stats()
                    chunk_count = stats.get("chunks", 0)
                    kb_has_content = chunk_count > 0
                except Exception as e:
                    kb_stats_error = e
                    logger.warning(f"Could not query KB stats for {storage_type} backend: {e}")

            if kb_has_content:
                logger.info(f"✅ Knowledge base is ready: {chunk_count} chunks indexed")
                return

            # If the backend is unreachable, report that — not "empty"
            if kb_stats_error is not None:
                error_msg = (
                    f"RAG is enabled (ENABLE_RAG=true) but the {storage_type} backend is unreachable\n"
                    f"Error: {kb_stats_error}\n"
                    "\n"
                    "Check KB backend configuration and connectivity."
                )
                if self.config.kb_allow_empty:
                    logger.warning(error_msg + "\nKB_ALLOW_EMPTY=true — continuing without a verified knowledge base.")
                else:
                    logger.error(error_msg)
                    raise AutoLangChatError(error_msg)
                return

            # KB is empty — decide what to do
            if self.config.kb_populate_on_startup:
                config_path = self.config.kb_sources_config
                config_exists = os.path.exists(config_path)
                logger.info(f"  KB Config: {config_path} {'✅ exists' if config_exists else '❌ missing'}")
                if not config_exists:
                    logger.error(
                        f"Cannot auto-populate: configuration file not found: {config_path}\n"
                        f"Create {config_path} with knowledge base sources"
                    )
                    if not self.config.kb_allow_empty:
                        raise AutoLangChatError(f"RAG is enabled but KB configuration not found: {config_path}")
                else:
                    # Mark for population during startup event
                    self._kb_needs_population = True
                    logger.info("KB_POPULATE_ON_STARTUP=true - will populate during startup event")

            elif self.config.kb_allow_empty:
                logger.warning(
                    "⚠️  Knowledge base is empty but KB_ALLOW_EMPTY=true\n"
                    "   RAG queries will return no results until KB is populated.\n"
                    "   Run: python -m autolangchat.commands.kb populate"
                )
            else:
                error_msg = (
                    f"RAG is enabled (ENABLE_RAG=true) but knowledge base is empty ({storage_type} backend)\n"
                    "\n"
                    "Solutions:\n"
                    "1. Production: Populate KB before starting app\n"
                    "   python -m autolangchat.commands.kb populate\n"
                    "\n"
                    "2. Development: Enable auto-population\n"
                    "   Set KB_POPULATE_ON_STARTUP=true in .env\n"
                    "\n"
                    "3. Allow empty KB (not recommended)\n"
                    "   Set KB_ALLOW_EMPTY=true in .env\n"
                    "\n"
                    "4. Disable RAG (backward compatible)\n"
                    "   Set ENABLE_RAG=false in .env (default)"
                )
                logger.error(error_msg)
                raise AutoLangChatError(error_msg)

        except AutoLangChatError:
            raise
        except Exception as e:
            logger.error(f"Unexpected error checking KB status: {e}")
            if not self.config.kb_allow_empty:
                raise AutoLangChatError(f"Failed to validate knowledge base: {e}")

    def _build_require_conversation_user(self) -> Callable[[Request], Any]:
        """Build the auth dependency for the conversation REST endpoints.

        Resolves the caller's identity from the same two sources used by
        the admin API — an SSO session cookie, then the tool-auth
        ``auth_verification_endpoint`` (see ``_setup_admin_routes`` for the
        full rationale on both). Unlike ``require_admin``, this performs no
        authorization check beyond "is there *any* resolvable identity"
        (401 if not) — each conversation route separately enforces that the
        resolved identity's ``user_id`` matches the resource being accessed
        (403/404), since conversations are a per-user feature with no
        "admin sees everyone's conversations" concept.

        Note: unlike ``require_admin``, this does not synthesize a dynamic
        signature to advertise per-scheme OpenAPI Security metadata — that
        machinery exists purely for a nicer Swagger "Authorize" experience
        on the admin routes and isn't required for the dependency to
        function correctly here.
        """
        from fastapi import HTTPException

        from .admin.admin_auth import (
            AdminIdentity,
            resolve_admin_identity_from_auth_endpoint,
            resolve_admin_identity_from_sso_session,
        )

        sso_configured = bool(
            self.config.sso_enabled and self.sso_session_store is not None and self.config.sso_session_secret
        )
        auth_endpoint_configured = bool(self.config.auth_verification_endpoint)

        async def require_conversation_user(request: Request) -> AdminIdentity:
            identity: Optional[AdminIdentity] = None
            if sso_configured:
                session_token = request.cookies.get("sso_session_token")
                if session_token:
                    sso_session_id = type(self.sso_session_store).validate_session_token(
                        session_token, self.config.sso_session_secret
                    )
                    if sso_session_id:
                        sso_session = self.sso_session_store.get_session(sso_session_id)
                        if sso_session:
                            identity = resolve_admin_identity_from_sso_session(sso_session)
            if identity is None and auth_endpoint_configured:
                endpoint_url = self.config.auth_verification_endpoint
                if endpoint_url.startswith("/") and self.app_base_url:
                    endpoint_url = f"{self.app_base_url}{endpoint_url}"
                identity = await resolve_admin_identity_from_auth_endpoint(request, endpoint_url)

            if identity is None:
                if not sso_configured and not auth_endpoint_configured:
                    logger.warning(
                        "conversation REST endpoint hit but no identity source is configured "
                        "(sso_enabled and auth_verification_endpoint both unset)"
                    )
                raise HTTPException(
                    status_code=401, detail={"code": "not_authenticated", "message": "Not authenticated"}
                )

            return identity

        return require_conversation_user

    def _build_require_skill_catalog_user(self) -> Callable[[Request], Any]:
        """Build the auth dependency for ``GET {chat_endpoint}/skills/catalog``.

        Same identity resolution as the conversation endpoints (401 when no
        identity can be resolved), except that when ``require_tool_auth`` is
        False no authentication is configured at all, so no identity is
        required — mirroring the anonymous-admin behaviour of the admin API.
        """
        require_conversation_user = self._build_require_conversation_user()

        async def require_catalog_user(request: Request) -> Any:
            if not self.config.require_tool_auth:
                return None
            return await require_conversation_user(request)

        return require_catalog_user

    def _setup_admin_routes(self):
        """Register the ``/admin/*`` HTTP block for the Expert Review API.

        Called by :meth:`_setup_routes` only when ``config.admin_enabled``
        is True. Every route under the prefix runs through the
        ``require_admin`` dependency:

        * 401 if the caller's identity cannot be resolved from any
          configured source (SSO cookie or ``auth_verification_endpoint``).
        * 403 if the authenticated user is not recognized as an admin
          by the configured :class:`AdminAuthorizer`.

        Identity resolution tries two sources in order:

        1. **SSO cookie** \u2014 when ``sso_enabled`` is True and the request
           carries a valid ``sso_session_token`` cookie, identity is
           built from the SSO session payload.
        2. **Tool-auth verification endpoint** \u2014 when SSO is not
           configured (or no cookie is present) and
           ``auth_verification_endpoint`` is set, the caller's
           ``Authorization`` / ``X-API-Key`` headers are forwarded to
           the endpoint (mirroring the WebSocket auth flow) and the
           returned user info is used as the admin identity.

        CSRF is defended by the ``sso_session_token`` cookie's
        ``SameSite=lax`` attribute for the SSO path. The header-forwarded
        path is not vulnerable to classic CSRF because browsers do not
        automatically attach ``Authorization`` / ``X-API-Key`` headers
        on cross-site requests \u2014 the caller has to set them explicitly.
        """
        from fastapi import Security
        from fastapi.security import APIKeyCookie, APIKeyHeader, HTTPBasic, HTTPBearer

        from .admin.admin_auth import (
            AdminIdentity,
            resolve_admin_identity_from_auth_endpoint,
            resolve_admin_identity_from_sso_session,
        )
        from .admin.admin_errors import register_admin_error_handlers
        from .exceptions import AdminAPIError

        admin_prefix = f"{self.config.chat_endpoint}/admin"

        # Standardized error envelope for every admin endpoint (T6.2).
        # Registering here means the four admin domain exceptions
        # (AdminAPIError + FeedbackNotFoundError + InvalidStatusTransitionError
        # + KBDocumentNotFoundError) map to ``{code, detail}`` JSON
        # bodies regardless of which route raised them.
        register_admin_error_handlers(self.app)

        # Detect which identity sources are actually wired so we only
        # advertise the matching OpenAPI security schemes. Showing a
        # scheme that can't be used would mislead anyone clicking
        # "Authorize" in SwaggerUI.
        sso_configured = bool(
            self.config.sso_enabled and self.sso_session_store is not None and self.config.sso_session_secret
        )
        auth_endpoint_configured = bool(self.config.auth_verification_endpoint)

        # The header-forwarding identity resolver only fires when the
        # host has wired ``auth_verification_endpoint``. Even then, the
        # **set** of credential shapes the endpoint accepts is dictated
        # by ``config.supported_auth_types`` — that's the list the chat
        # UI offers users and the contract the verification endpoint is
        # written against. Advertising a scheme that's not in that list
        # would just mislead Swagger users into trying credentials the
        # backend will reject.
        supported = {t.lower() for t in (self.config.supported_auth_types or [])} if auth_endpoint_configured else set()

        # ``auth_type`` strings that imply Bearer credentials on the wire.
        _BEARER_TYPES = {
            "bearer_token",
            "oauth2",
            "oauth2_client_credentials",
        }
        wants_bearer = bool(supported & _BEARER_TYPES)
        wants_basic = "basic_auth" in supported
        wants_api_key = "api_key" in supported

        # Build only the security schemes that apply. ``auto_error=False``
        # is required because the schemes are *alternatives* (any one
        # may satisfy ``require_admin``) and we want to deliver our own
        # 401/403 payload rather than FastAPI's default.
        #
        # Scheme names match FastAPI's class defaults ("HTTPBearer",
        # "HTTPBasic", "APIKeyHeader") so they merge with any matching
        # scheme the host app has already declared — preventing
        # duplicate entries in the Swagger Authorize dialog.
        sso_cookie_scheme = (
            APIKeyCookie(
                name="sso_session_token",
                scheme_name="SSOSessionCookie",
                description="Session cookie issued by the SSO callback endpoint.",
                auto_error=False,
            )
            if sso_configured
            else None
        )
        bearer_scheme = (
            HTTPBearer(
                description=(
                    "Bearer token forwarded to the configured auth_verification_endpoint "
                    "to resolve the caller's admin identity."
                ),
                auto_error=False,
            )
            if wants_bearer
            else None
        )
        basic_scheme = (
            HTTPBasic(
                description=(
                    "HTTP Basic credentials forwarded to the configured "
                    "auth_verification_endpoint to resolve the caller's admin identity."
                ),
                auto_error=False,
            )
            if wants_basic
            else None
        )
        api_key_scheme = (
            APIKeyHeader(
                name="X-API-Key",
                description=(
                    "API key forwarded to the configured auth_verification_endpoint "
                    "to resolve the caller's admin identity."
                ),
                auto_error=False,
            )
            if wants_api_key
            else None
        )

        # Ordered list of optional Security dependencies; ``None`` slots
        # are dropped so only the configured schemes flow into the
        # OpenAPI ``security`` list for each admin operation.
        security_deps = [
            Security(s) for s in (sso_cookie_scheme, bearer_scheme, basic_scheme, api_key_scheme) if s is not None
        ]

        async def _resolve_identity(request: Request) -> Optional[AdminIdentity]:
            identity: Optional[AdminIdentity] = None
            if sso_configured:
                session_token = request.cookies.get("sso_session_token")
                if session_token:
                    sso_session_id = type(self.sso_session_store).validate_session_token(
                        session_token, self.config.sso_session_secret
                    )
                    if sso_session_id:
                        sso_session = self.sso_session_store.get_session(sso_session_id)
                        if sso_session:
                            identity = resolve_admin_identity_from_sso_session(sso_session)
            if identity is None and auth_endpoint_configured:
                endpoint_url = self.config.auth_verification_endpoint
                if endpoint_url.startswith("/") and self.app_base_url:
                    endpoint_url = f"{self.app_base_url}{endpoint_url}"
                identity = await resolve_admin_identity_from_auth_endpoint(request, endpoint_url)
            return identity

        async def _enforce_admin(request: Request, identity: Optional[AdminIdentity]) -> AdminIdentity:
            # Anonymous-admin escape hatch: ``require_tool_auth=False`` +
            # ``admin_enabled=True`` means ALL requests are treated as
            # anonymous admin regardless of whether any identity source is
            # configured or whether the caller presented valid credentials.
            # This is a deliberate dev-mode override — identity resolution is
            # irrelevant because there is no auth enforcement at all.
            #
            # SECURITY: anyone who can reach the endpoint becomes admin.
            # Do NOT use ``admin_enabled=True`` + ``require_tool_auth=False``
            # in a publicly-reachable deployment.
            if not self.config.require_tool_auth:
                logger.warning(
                    "admin request accepted as anonymous because "
                    "require_tool_auth=False (method=%s path=%s); do not use "
                    "this combination in production",
                    request.method,
                    request.url.path,
                )
                anon = AdminIdentity(
                    user_id="anonymous",
                    claims={"anonymous": True},
                )
                request.state.admin_identity = anon
                return anon

            if identity is None:
                if not sso_configured and not auth_endpoint_configured:
                    logger.warning(
                        "admin endpoint hit but no identity source is configured "
                        "(sso_enabled and auth_verification_endpoint both unset)"
                    )
                raise AdminAPIError(status_code=401, code="not_authenticated", detail="not authenticated")

            if not await self._admin_authorizer.is_admin(identity):
                logger.info(
                    "admin authorization denied user_id=%s method=%s path=%s",
                    identity.user_id,
                    request.method,
                    request.url.path,
                )
                raise AdminAPIError(status_code=403, code="not_admin", detail="not admin")

            request.state.admin_identity = identity
            return identity

        # FastAPI picks up Security dependencies by inspecting a
        # callable's parameter defaults. To advertise *only* the
        # schemes that apply to the current config we synthesise a
        # signature with one keyword-only parameter per configured
        # Security dependency.
        if security_deps:
            import inspect

            params = [inspect.Parameter("request", inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=Request)]
            for i, dep in enumerate(security_deps):
                params.append(
                    inspect.Parameter(
                        f"_sec_{i}",
                        inspect.Parameter.KEYWORD_ONLY,
                        default=dep,
                    )
                )

            async def require_admin(request: Request, **_kwargs) -> AdminIdentity:
                return await _enforce_admin(request, await _resolve_identity(request))

            require_admin.__signature__ = inspect.Signature(  # type: ignore[attr-defined]
                parameters=params, return_annotation=AdminIdentity
            )
        else:

            async def require_admin(request: Request) -> AdminIdentity:
                # No identity sources configured. The admin block was
                # registered (``admin_enabled=True``) but every request
                # will 401 in ``_enforce_admin``. Surfacing this clearly
                # via the log warning above is more useful than hiding
                # the routes entirely.
                return await _enforce_admin(request, None)

        # Expose the dependency for downstream task wiring (T3, T5).
        self._require_admin = require_admin

        # ----------------------------------------------------------------
        # Capability probe — GET /admin/_capabilities
        #
        # Always returns 200 {is_admin, anonymous, token_usage_enabled,
        # kb_source_ingestion_enabled, skills_enabled}. Never raises a 403 so the Chat UI
        # can silently hide the Dashboard button rather than surfacing an
        # error to non-admin users.  When ``require_tool_auth=False``, the
        # anonymous-admin escape hatch is unconditional: identity is
        # ignored even if credentials are present, and this is reflected
        # as ``anonymous=true`` so the dashboard can render a visible
        # dev-mode warning banner.
        #
        # ``token_usage_enabled`` reflects whether ``_token_usage_store``
        # is configured (independent of admin/auth state) so the
        # dashboard's Token Usage nav item can be hidden when the store
        # isn't set up — mirroring how the four ``/tokens/*`` routes
        # themselves are only registered when the store is configured.
        #
        # ``kb_source_ingestion_enabled`` mirrors that same pattern for the
        # KB Sources nav item: it reflects whether ``_kb_store`` is
        # configured, matching the condition under which
        # ``/admin/kb/sources/*`` is registered at all.
        #
        # ``skills_enabled`` reflects whether ``_skill_store`` is configured
        # and open, matching the condition under which the skill routes are
        # registered.
        # ----------------------------------------------------------------

        @self.app.get(
            f"{admin_prefix}/_capabilities",
            tags=["admin"],
            summary="Capability probe — is the current caller an admin?",
        )
        async def get_admin_capabilities(request: Request) -> JSONResponse:
            """Return ``{is_admin, anonymous, token_usage_enabled, kb_source_ingestion_enabled, skills_enabled}`` — always 200, never 403.

            Used by the Chat UI on page load to decide whether to show
            the Dashboard button.  When ``require_tool_auth=False``, the
            anonymous-admin escape hatch is unconditionally active:
            ``{is_admin: true, anonymous: true}`` is returned regardless
            of whether any identity sources are configured or the caller
            presented credentials. ``token_usage_enabled`` and
            ``kb_source_ingestion_enabled`` are independent of the
            admin/auth outcome — they reflect whether a token-usage store
            and a KB store (respectively) are configured on this plugin
            instance. ``skills_enabled`` likewise reflects whether the skill
            store is configured and open.
            """
            token_usage_enabled = getattr(self, "_token_usage_store", None) is not None
            kb_source_ingestion_enabled = getattr(self, "_kb_store", None) is not None
            skills_enabled = getattr(self, "_skill_store", None) is not None
            caps = {
                "token_usage_enabled": token_usage_enabled,
                "kb_source_ingestion_enabled": kb_source_ingestion_enabled,
                "skills_enabled": skills_enabled,
            }
            if not self.config.require_tool_auth:
                return JSONResponse({"is_admin": True, "anonymous": True, **caps})
            try:
                identity = await _resolve_identity(request)
                if identity is None:
                    return JSONResponse({"is_admin": False, "anonymous": False, **caps})
                is_admin_result = await self._admin_authorizer.is_admin(identity)
                return JSONResponse({"is_admin": is_admin_result, "anonymous": False, **caps})
            except Exception:
                logger.exception("Failed to resolve admin capabilities")
                return JSONResponse({"is_admin": False, "anonymous": False, **caps})

        # Feedback Review endpoints. Only registered when a feedback
        # store is actually wired; otherwise ``/admin/feedback`` would 500
        # on every call. The admin block itself is opt-in via
        # ``admin_enabled``; this nested check just avoids registering
        # routes that can't function.
        if getattr(self, "_feedback_store", None) is not None:
            from .admin.admin_feedback_routes import register_admin_feedback_routes

            register_admin_feedback_routes(
                self.app,
                prefix=admin_prefix,
                feedback_store=self._feedback_store,
                require_admin=require_admin,
                kb_store=getattr(self, "_kb_store", None),
                chat_config=self.config,
            )
        else:
            logger.info(
                "Admin feedback routes skipped: feedback_store is not configured "
                "(feedback_enabled=False or backend init failed)"
            )

        # KB Management endpoints. Only registered when a KB store
        # is wired; otherwise every call would 500. Builds a default
        # re-embed callback wired to the same embedding client +
        # model already used by the populate pipeline.
        #
        # Also builds the FeedbackSynthesizer used by the opt-in
        # ``synthesize=true`` source-ingestion flag here (rather than only
        # in the synthesis-routes block below) since it only needs
        # chat_config/model_id, not a feedback_store — reused below if
        # synthesis routes are also registered, to avoid building it twice.
        kb_synthesizer = None
        if getattr(self, "_kb_store", None) is not None:
            from .admin.admin_kb_routes import build_default_re_embed_callback, register_admin_kb_routes
            from .admin.synthesizer import FeedbackSynthesizer

            re_embed = build_default_re_embed_callback(
                kb_store=self._kb_store,
                bedrock_client=self.embedding_client,
                embedding_model=self.config.kb_embedding_model,
            )
            kb_synthesizer = FeedbackSynthesizer(
                synthesis_system_prompt=self.config.feedback_synthesis_system_prompt or None,
                embedding_model_id=self.config.kb_embedding_model,
                chat_config=self.config,
            )
            register_admin_kb_routes(
                self.app,
                prefix=admin_prefix,
                kb_store=self._kb_store,
                require_admin=require_admin,
                re_embed_document=re_embed,
                embedding_client=self.embedding_client,
                embedding_model=self.config.kb_embedding_model,
                synthesizer=kb_synthesizer,
            )
            if getattr(self, "_embedding_sets", None) is not None:
                from .admin.admin_embedding_set_routes import register_admin_embedding_set_routes

                register_admin_embedding_set_routes(
                    self.app, prefix=admin_prefix, service=self._embedding_sets, require_admin=require_admin
                )
        else:
            logger.info(
                "Admin KB routes skipped: kb_store is not configured " "(ENABLE_RAG=false or backend init failed)"
            )

        # Synthesis routes. Requires both a
        # feedback store and a KB store; without either, synthesis has
        # nothing to read from or write to.
        if getattr(self, "_feedback_store", None) is not None and getattr(self, "_kb_store", None) is not None:
            from .admin.admin_synthesis_routes import register_admin_synthesis_routes
            from .admin.synthesizer import FeedbackSynthesizer

            synth = kb_synthesizer or FeedbackSynthesizer(
                synthesis_system_prompt=self.config.feedback_synthesis_system_prompt or None,
                embedding_model_id=self.config.kb_embedding_model,
                chat_config=self.config,
            )
            register_admin_synthesis_routes(
                self.app,
                prefix=admin_prefix,
                feedback_store=self._feedback_store,
                kb_store=self._kb_store,
                require_admin=require_admin,
                synthesizer=synth,
                embedding_client=self.embedding_client,
            )
        else:
            logger.info("Admin synthesis routes skipped: both feedback_store and kb_store " "must be configured")

        # Token Usage Analytics endpoints. Only registered when a
        # token-usage store is actually wired; otherwise ``/admin/tokens*``
        # would 500 on every call.
        if getattr(self, "_token_usage_store", None) is not None:
            from .admin.admin_token_routes import register_admin_token_routes

            register_admin_token_routes(
                self.app,
                prefix=admin_prefix,
                token_usage_store=self._token_usage_store,
                require_admin=require_admin,
            )
        else:
            logger.info(
                "Admin token routes skipped: token_usage_store is not configured "
                "(token_usage_enabled=False or backend init failed)"
            )

        # Skill management endpoints. Only registered when a skill store is
        # wired; the store is resolved per request (it is opened later, in
        # startup(), and may be disabled if that fails).
        if getattr(self, "_skill_store", None) is not None:
            from .admin.admin_skill_routes import register_admin_skill_routes

            register_admin_skill_routes(
                self.app,
                prefix=admin_prefix,
                get_skill_store=lambda: getattr(self, "_skill_store", None),
                require_admin=require_admin,
                chat_config=self.config,
                on_change=self._skill_service.mark_changed if getattr(self, "_skill_service", None) else None,
            )
        else:
            logger.info("Admin skill routes skipped: skills disabled or backend not configured")

        logger.info("Admin routes registered (prefix=%s)", admin_prefix)

    def _setup_shutdown(self):
        """Register the atexit shutdown fallback and the cleanup-handler list."""

        # Store reference to websocket_handler for cleanup
        if not hasattr(self.app.state, "autolangchat_cleanup_handlers"):
            self.app.state.autolangchat_cleanup_handlers = []

        # Add our shutdown handler to the app state
        self.app.state.autolangchat_cleanup_handlers.append(self.shutdown)

        # Register atexit handler as a fallback
        atexit.register(self._sync_shutdown)

    async def startup(self) -> None:
        """Open all async resources required before the first request.

        Call this from your FastAPI ``lifespan`` startup phase **instead of**
        relying on ``@app.on_event("startup")``.  FastAPI silently skips
        ``on_event`` handlers when a ``lifespan`` context manager is present,
        so any app that defines its own lifespan **must** call this method.

        Example::

            @asynccontextmanager
            async def lifespan(app):
                plugin = getattr(app.state, "autolangchat_plugin", None)
                if plugin:
                    await plugin.startup()
                yield
                if plugin:
                    await plugin.shutdown()

        What this does:
        - Opens the LangGraph checkpointer connection pool and initialises the schema.
        - Schedules the background checkpoint-expiry sweep task.
        - Auto-populates the knowledge base (if configured).
        - Opens the feedback-store connection pool.
        - Opens the token-usage store connection pool.

        Idempotent: safe to call multiple times. If resources are already
        open (or being opened concurrently), subsequent calls are a no-op.
        """
        async with self._startup_lock:
            if self._started:
                logger.debug("AutoLangChatPlugin.startup() called again; already started, skipping.")
                return

            # Mark started up-front so callers can safely invoke shutdown() if startup fails partway.
            self._started = True
            try:
                await self._do_startup()
            except Exception:
                # Best-effort cleanup of any partially-open resources/background tasks.
                await self._do_shutdown()
                self._started = False
                raise

    def _disable_uvicorn_ws_keepalive(self) -> None:
        """Best-effort: disable uvicorn's low-level WebSocket ping/pong keepalive
        for the currently running server process.

        Uvicorn's default ``ws_ping_interval``/``ws_ping_timeout`` (20s/20s) is a
        control-frame liveness check entirely independent of application-level
        WebSocket traffic. Under event-loop scheduling jitter during long
        multi-round agentic chat turns (many concurrent tool calls, LLM
        streaming, etc.), the scheduled pong can be missed even though
        ordinary chat data is flowing the whole time — uvicorn then force
        closes the connection, and the browser silently opens a second
        WebSocket mid-turn with no visibility into the first one's
        in-progress conversation state.

        This is normally only controllable via ``uvicorn.run(...)`` kwargs or
        ``--ws-ping-interval``/``--ws-ping-timeout`` CLI flags at server
        startup — settings the *host* application chooses, not this plugin.
        A bare ``uvicorn app:app`` CLI invocation in particular never runs
        any of the host's own startup code, so the host can't reliably fix
        this for every possible launch method either. Since this plugin has
        no control over how its host process was launched, it instead
        patches the *live* ``uvicorn.Config`` object(s) directly during
        plugin startup: `uvicorn.Server`/each per-connection WebSocket
        protocol instance holds a reference to (not a copy of) that Config
        and re-reads ``ws_ping_interval``/``ws_ping_timeout`` fresh for every
        new connection, so mutating it now takes effect for all connections
        accepted afterward — see uvicorn's ``WSProtocol.__init__`` /
        ``start_keepalive()``, which only schedules the ping when
        ``ping_interval is not None and ping_interval > 0``.

        Best-effort object-graph introspection (uvicorn exposes no public
        registry of live Config instances) — any failure here (non-uvicorn
        ASGI server, internal API changes, etc.) is silently swallowed so it
        never blocks or breaks startup; the worst case is simply that
        uvicorn's default keepalive stays active for this run.
        """
        try:
            import gc

            import uvicorn

            patched = 0
            for obj in gc.get_objects():
                if isinstance(obj, uvicorn.Config) and (obj.ws_ping_interval or obj.ws_ping_timeout):
                    obj.ws_ping_interval = None
                    obj.ws_ping_timeout = None
                    patched += 1
            if patched:
                logger.info(
                    "Disabled uvicorn WebSocket ping/pong keepalive on %d live Config "
                    "object(s) to prevent mid-turn WebSocket reconnects during long chat turns.",
                    patched,
                )
        except Exception:
            logger.debug(
                "Could not patch uvicorn ws_ping settings (non-uvicorn server, or introspection failed)",
                exc_info=True,
            )

    async def _do_startup(self) -> None:
        """Perform the actual startup work. Only called once, guarded by ``startup()``."""
        # 0. Best-effort: disable uvicorn's WS ping/pong keepalive process-wide —
        # see _disable_uvicorn_ws_keepalive's docstring for why this can't be
        # done reliably from a host app's own uvicorn.run(...)/CLI invocation.
        self._disable_uvicorn_ws_keepalive()

        # 0. Narrow the sidebar model catalog to what Bedrock actually offers here
        await self._startup_discover_models()

        # 1. Open the LangGraph checkpointer pool + schema
        from .graph.checkpointer import open_checkpointer as _open_cp

        await _open_cp(self.chat_graph.checkpointer)

        # 3. Auto-populate KB if needed
        if getattr(self, "_kb_needs_population", False):
            try:
                from .commands.kb import kb_populate

                logger.info("Starting knowledge base auto-population...")
                success = await kb_populate(
                    config_path=self.config.kb_sources_config,
                    db_path=self.config.kb_database_path,
                    force=True,
                    config=self.config,
                )
                if success:
                    logger.info("✅ Knowledge base auto-population complete")
                else:
                    logger.error("❌ Knowledge base auto-population failed")
                    if not self.config.kb_allow_empty:
                        raise AutoLangChatError("RAG is enabled but KB auto-population failed. Check logs for details.")
            except Exception as e:
                logger.error(f"Failed to auto-populate KB: {e}")
                if not self.config.kb_allow_empty:
                    raise

        # 4. Open the feedback-store connection pool
        await self._startup_open_feedback_store()

        # 5. Open the token-usage store connection pool
        await self._startup_open_token_usage_store()

        # 6. Open the conversation-store connection pool
        await self._startup_open_conversation_store()
        self._warn_if_memory_saver_with_conversation_persistence()

        # 6b. Open the user-settings-store connection pool
        await self._startup_open_user_settings_store()

        # 6b'. Open the skill store and seed the default skills from the presets
        await self._startup_open_skill_store()
        await self._startup_seed_preset_skills()

        # 6c. Schedule the background checkpoint-expiry sweep. Scheduled only
        # now (after the conversation store is opened, above) so its
        # per-thread conversation cleanup never races against store startup
        # — otherwise a sweep firing mid-startup would delete a checkpoint,
        # fail to delete the matching conversation row (store not open yet),
        # and orphan that row forever (the checkpoint is gone, so it can't be
        # retried on the next sweep).
        #
        # If persistence is enabled but the store failed to open (as opposed
        # to never being configured), skip the sweep entirely rather than
        # just skipping its conversation cleanup step: purging a checkpoint
        # with no way to clean up its conversation row would orphan that row
        # forever once this process can no longer rediscover it (its
        # checkpoint would already be gone by the time the store recovers on
        # a later restart).
        if self._conversation_store_open_failed and self.config.conversation_persistence_enabled:
            logger.warning(
                "Skipping checkpoint TTL sweep: conversation persistence is enabled but its "
                "store failed to open — purging checkpoints now would permanently orphan their "
                "conversation rows. Will resume on the next successful startup."
            )
        else:
            from .graph.checkpointer import purge_expired_checkpoints as _purge

            ttl = self.config.checkpoint_ttl_seconds
            # Never sweep less often than the TTL itself (so a short TTL, e.g.
            # for manual testing, is actually observed promptly), but don't
            # sweep more than every 6h in normal (multi-day TTL) operation.
            _PURGE_INTERVAL = min(ttl, 6 * 3600)

            async def _expiry_loop():
                while True:
                    await asyncio.sleep(_PURGE_INTERVAL)
                    try:
                        purged = await _purge(self.chat_graph.checkpointer, ttl)
                        if purged:
                            logger.info("Checkpoint TTL sweep: purged %d thread(s)", len(purged))
                            await self._purge_conversations_for_threads(purged)
                    except Exception:
                        logger.exception("Checkpoint TTL sweep failed")

            asyncio.create_task(_expiry_loop())

        # 7. Schedule KB credibility decay background task (opt-in)
        if self._kb_store is not None and self.config.kb_credibility_decay_enabled:
            from .kb_credibility import run_credibility_decay_loop

            self._credibility_decay_task = asyncio.create_task(run_credibility_decay_loop(self._kb_store, self.config))

        # 7b. Synchronize the embedding sets in the background: never blocks startup or chat
        if self._embedding_sets is not None:
            self._embedding_sets_task = asyncio.create_task(self._embedding_sets.synchronize())
            self._embedding_sets_task.add_done_callback(_log_embedding_sets_result)

        # 8. Start the MCP Streamable HTTP session manager's task group.
        # ``run()`` is an async context manager that must stay entered for
        # the lifetime of the app; ``_do_shutdown`` exits it via the same
        # exit stack.
        if self.config.mcp_enabled and self._mcp_session_manager is not None:
            self._mcp_exit_stack = AsyncExitStack()
            await self._mcp_exit_stack.enter_async_context(self._mcp_session_manager.run())
            logger.info("MCP session manager started")

    async def _startup_discover_models(self) -> None:
        """Filter the sidebar model catalog down to what each provider can actually invoke.

        A provider's catalog may list models that don't exist for this account or backend: for Bedrock,
        langchain-aws's static profile table, where selecting one fails with "The provided model identifier is
        invalid" (XMGPLAT-11193); for OpenAI-style providers, the declared ``models``. Each provider whose entry
        has ``discovery`` on (Bedrock: also ``AUTOCHAT_MODEL_DISCOVERY_ENABLED``) is asked once for the ids it
        serves, and its models are intersected with them.

        Never raises: a provider's ``discover_models()`` returns ``None`` on any failure, which leaves its
        catalog unfiltered exactly as it behaved before discovery existed.
        """
        registry = get_provider_registry(self.config)
        configs = {config.id: config for config in active_provider_configs()}
        targets = []
        for provider_id in registry.ids:
            config = configs.get(provider_id)
            if config is None or not config.discovery:
                continue
            if config.type == "bedrock" and not getattr(self.config, "model_discovery_enabled", False):
                logger.debug("Bedrock model discovery disabled; using the static model catalog.")
                continue
            targets.append(config)
        if not targets:
            return
        # Only a provider with models in the offered catalog has anything to filter.
        catalog = self.config.get_provider_catalog_for_ui()["provider_models"]
        contributing = set(catalog) | {
            registry.resolve(model).provider_id for model in self.config.get_available_models()
        }
        targets = [config for config in targets if config.id in contributing]
        if not targets:
            return

        results = await asyncio.gather(
            *(registry.get(config.id).discover_models() for config in targets), return_exceptions=True
        )

        def own_models(provider_id: str) -> int:
            offered = self.config.get_provider_catalog_for_ui()["provider_models"].get(provider_id)
            if offered is not None and provider_id != registry.default_id:
                return len(offered)
            return sum(
                1 for model in self.config.get_available_models() if registry.resolve(model).provider_id == provider_id
            )

        for config, invocable in zip(targets, results):
            if isinstance(invocable, BaseException):
                logger.warning(
                    "Model discovery failed for provider '%s' (%s); its catalog stays unfiltered.",
                    config.id,
                    type(invocable).__name__,
                )
                continue
            if invocable is None:
                continue
            before = own_models(config.id)
            self.config.set_invocable_model_ids(invocable, config.id)
            after = own_models(config.id)
            where = f" in {config.region}" if config.region else ""
            logger.info(
                "Model discovery for provider '%s': %d of %d offered model(s) invocable%s",
                config.id,
                after,
                before,
                where,
            )
            if before > after:
                logger.debug("Model discovery dropped %d model(s) the provider does not offer.", before - after)
            default_model = (
                self.config.model_id
                if config.id == registry.default_id
                else registry.resolve(config.default_model).model_id
            )
            if default_model not in invocable:
                logger.warning(
                    "Configured model '%s' of provider '%s' is not listed as invocable%s; it remains "
                    "selected and may fail at call time.",
                    default_model,
                    config.id,
                    where,
                )

    async def _startup_open_feedback_store(self) -> None:
        """Open the FeedbackStore pool; on failure, close the partial pool and disable the feature.

        ``FeedbackStore.open()`` opens the underlying ``AsyncConnectionPool``
        before applying the schema, so a schema-bootstrap exception leaves the
        pool open. Without an explicit ``close()`` the background reconnect
        task and any acquired DB connections leak for the lifetime of the
        process.
        """
        if self._feedback_store is None:
            return
        try:
            await self._feedback_store.open()
            logger.info("FeedbackStore connection pool opened")
        except Exception as exc:
            logger.error(
                "Failed to open FeedbackStore pool: %s; disabling feedback collection.",
                exc,
                exc_info=True,
            )
            try:
                await self._feedback_store.close()
            except Exception:  # pragma: no cover - defensive
                logger.exception("Error while closing partially-opened FeedbackStore pool")
            self._feedback_store = None
            self.websocket_handler.feedback_store = None

    async def _startup_open_token_usage_store(self) -> None:
        """Open the TokenUsageStore; on failure, close the partial resource and disable the feature.

        ``TokenUsageStore.open()`` opens the underlying connection pool /
        SQLite file before applying the schema, so a schema-bootstrap
        exception can leave resources partially open. Without an explicit
        ``close()`` the connection would leak for the lifetime of the
        process.
        """
        if self._token_usage_store is None:
            return
        try:
            await self._token_usage_store.open()
            logger.info("TokenUsageStore opened")
        except Exception as exc:
            logger.error(
                "Failed to open TokenUsageStore: %s; disabling token usage recording.",
                exc,
                exc_info=True,
            )
            try:
                await self._token_usage_store.close()
            except Exception:  # pragma: no cover - defensive
                logger.exception("Error while closing partially-opened TokenUsageStore")
            self._token_usage_store = None
            self.websocket_handler.token_usage_store = None

    async def _startup_open_conversation_store(self) -> None:
        """Open the ConversationStore; on failure, close the partial resource and disable the feature.

        ``ConversationStore.open()`` opens the underlying connection pool /
        SQLite file before applying the schema, so a schema-bootstrap
        exception can leave resources partially open. Without an explicit
        ``close()`` the connection would leak for the lifetime of the
        process.
        """
        if self._conversation_store is None:
            return
        try:
            await self._conversation_store.open()
            logger.info("ConversationStore opened")
        except Exception as exc:
            logger.error(
                "Failed to open ConversationStore: %s; disabling conversation persistence.",
                exc,
                exc_info=True,
            )
            try:
                await self._conversation_store.close()
            except Exception:  # pragma: no cover - defensive
                logger.exception("Error while closing partially-opened ConversationStore")
            self._conversation_store = None
            self._conversation_store_open_failed = True
            self.websocket_handler.conversation_store = None

    async def _startup_open_user_settings_store(self) -> None:
        """Open the UserSettingsStore; on failure, close the partial resource and disable the feature.

        ``UserSettingsStore.open()`` opens the underlying connection pool /
        SQLite file before applying the schema, so a schema-bootstrap
        exception can leave resources partially open. Without an explicit
        ``close()`` the connection would leak for the lifetime of the
        process. A store failure must never block chat — the WebSocket
        handler simply falls back to session-scoped, in-memory overrides.
        """
        if self._user_settings_store is None:
            return
        try:
            await self._user_settings_store.open()
            logger.info("UserSettingsStore opened")
        except Exception as exc:
            logger.error(
                "Failed to open UserSettingsStore: %s; disabling user settings persistence.",
                exc,
                exc_info=True,
            )
            try:
                await self._user_settings_store.close()
            except Exception:  # pragma: no cover - defensive
                logger.exception("Error while closing partially-opened UserSettingsStore")
            self._user_settings_store = None
            self.websocket_handler.user_settings_store = None

    async def _startup_open_skill_store(self) -> None:
        """Open the SkillStore; on failure, close it and disable skills.

        A failure only disables the skills feature (``skills_enabled`` is
        false); chat is unaffected.
        """
        if self._skill_store is None:
            return
        try:
            await self._skill_store.open()
            logger.info("SkillStore opened")
        except Exception as exc:
            logger.error(
                "Failed to open SkillStore: %s; disabling skills.",
                exc,
                exc_info=True,
            )
            try:
                await self._skill_store.close()
            except Exception:  # pragma: no cover - defensive
                logger.exception("Error while closing partially-opened SkillStore")
            self._skill_store = None

    async def _startup_seed_preset_skills(self) -> None:
        """Create the default skill of every preset prompt that has none.

        A failure is logged and leaves chat and the other skills untouched.
        """
        if self._skill_store is None or not self._preset_prompts:
            return
        from .skills.seeding import seed_preset_skills

        try:
            await seed_preset_skills(
                self._skill_store,
                self._preset_prompts,
                self._preset_variables,
                instructions_max_chars=self.config.skill_instructions_max_chars,
                description_max_chars=self.config.skill_description_max_chars,
                max_parameters=self.config.skill_max_parameters,
            )
        except Exception as exc:
            logger.error("Failed to seed default skills from preset prompts: %s", exc, exc_info=True)
        if self._skill_service is not None:
            self._skill_service.mark_changed()

    async def _purge_conversations_for_threads(self, thread_ids: List[str]) -> None:
        """Delete the conversation metadata row for each purged checkpoint thread_id.

        Keeps a conversation's checkpoint TTL purge from orphaning its
        metadata row forever (see XMGPLAT-11388). No-op when persistence is
        disabled or no store is configured. Each per-id delete is isolated
        so a single failure — or a race with another instance's sweep
        having already deleted the row — doesn't abort the rest of the
        batch or the sweep loop.

        Before each delete, re-checks whether a checkpoint now exists for
        that thread_id: the sweep's checkpoint purge and this metadata
        cleanup aren't atomic, so a thread that was expired when purged can
        become active again (a new turn writes a fresh checkpoint) in the
        gap between the two. Deleting the conversation row out from under a
        thread that just became active again would orphan it in the
        opposite direction (checkpoint present, metadata gone), so skip it.
        """
        if not self.config.conversation_persistence_enabled or self._conversation_store is None:
            return
        for thread_id in thread_ids:
            cfg = {"configurable": {"thread_id": thread_id}}
            try:
                checkpoint_state = await self.chat_graph.aget_state(cfg)
            except Exception:
                logger.exception(
                    "Failed to re-check checkpoint state for purged thread_id %s; skipping its "
                    "conversation cleanup this sweep — its checkpoint is already gone, so this "
                    "row won't be rediscovered by a later sweep",
                    thread_id,
                )
                continue
            if checkpoint_state and checkpoint_state.values:
                continue
            try:
                await self._conversation_store.delete_conversation(thread_id)
            except Exception:
                logger.exception("Failed to delete conversation row for purged thread_id %s", thread_id)

    def _warn_if_memory_saver_with_conversation_persistence(self) -> None:
        """Log a one-time degraded-mode warning for MemorySaver + conversation persistence.

        Conversation *metadata* (titles, the sidebar list) always persists
        independently of the LangGraph checkpointer. Conversation *history*
        (``aget_state``) only survives process restarts when the
        checkpointer is ``AsyncPostgresSaver`` — the default ``MemorySaver``
        is in-process only. This is a supported, non-fatal configuration
        (see docs/plans notes on the Postgres checkpointer being a
        recommendation, not a hard precondition) — just one worth surfacing
        to operators.
        """
        if self._conversation_store is None or not self.config.conversation_persistence_enabled:
            return
        try:
            from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

            if isinstance(self.chat_graph.checkpointer, AsyncPostgresSaver):
                return
        except ImportError:
            pass  # langgraph-checkpoint-postgres not installed -> definitely not AsyncPostgresSaver
        logger.warning(
            "conversation_persistence_enabled=True but the LangGraph checkpointer is not "
            "AsyncPostgresSaver (likely MemorySaver, in-process only). Conversation metadata "
            "(titles, the conversation list) will persist normally, but message history for a "
            "conversation will be lost on process restart. Set AUTOCHAT_POSTGRES_URL to use the "
            "Postgres checkpointer if durable history is required."
        )

    async def shutdown(self):
        """Shutdown the Bedrock chat plugin.

        Idempotent: safe to call multiple times, or before ``startup()`` was
        ever called. Subsequent/premature calls are a no-op.
        """
        async with self._startup_lock:
            if not self._started:
                logger.debug("AutoLangChatPlugin.shutdown() called but plugin was not started; skipping.")
                return

            await self._do_shutdown()
            self._started = False

    async def _do_shutdown(self) -> None:
        """Perform the actual shutdown work. Only called once, guarded by ``shutdown()``."""
        try:
            await self._cancel_credibility_decay_task()
            await self._cancel_embedding_sets_task()
            await self.websocket_handler.shutdown()
            await self.tool_manager.shutdown()

            if self._mcp_exit_stack is not None:
                await self._mcp_exit_stack.aclose()
                self._mcp_exit_stack = None
                logger.info("MCP session manager stopped")

            if self._kb_store is not None:
                self._kb_store.close()
                self._kb_store = None

            if self._feedback_store is not None:
                await self._feedback_store.close()
                self._feedback_store = None

            if self._token_usage_store is not None:
                await self._token_usage_store.close()
                self._token_usage_store = None

            if self._conversation_store is not None:
                await self._conversation_store.close()
                self._conversation_store = None

            if self._user_settings_store is not None:
                await self._user_settings_store.close()
                self._user_settings_store = None

            if getattr(self, "_skill_store", None) is not None:
                await self._skill_store.close()
                self._skill_store = None

            from .graph.checkpointer import close_checkpointer as _close_cp

            await _close_cp(self.chat_graph.checkpointer)
            logger.info("Bedrock chat plugin shutdown complete")
        except Exception as e:
            logger.error(f"Error during shutdown: {str(e)}")

    async def _cancel_credibility_decay_task(self) -> None:
        """Cancel and await the background KB credibility-decay task, if running."""
        await _cancel_task(self._credibility_decay_task)
        self._credibility_decay_task = None

    async def _cancel_embedding_sets_task(self) -> None:
        """Stop a running embedding-set build; the next start resumes it."""
        await _cancel_task(getattr(self, "_embedding_sets_task", None))
        self._embedding_sets_task = None

    def _sync_shutdown(self):
        """Synchronous shutdown handler for atexit"""
        try:
            # Try to get the current event loop
            try:
                loop = asyncio.get_running_loop()
                # If we get here, there's a running loop - schedule the task
                asyncio.create_task(self.shutdown())
                return
            except RuntimeError:
                # No running loop, continue to try creating one
                pass

            # Try to get or create an event loop
            try:
                loop = asyncio.get_event_loop()
                if loop.is_closed():
                    # Loop is closed, create a new one
                    asyncio.set_event_loop(asyncio.new_event_loop())
                    loop = asyncio.get_event_loop()

                # Run the shutdown coroutine
                loop.run_until_complete(self.shutdown())
            except RuntimeError:
                # If all else fails, create and run with a new loop
                try:
                    asyncio.run(self.shutdown())
                except RuntimeError:
                    # In test environments or certain contexts, async shutdown may not be possible
                    # Just do synchronous cleanup
                    self._sync_cleanup()
        except Exception as e:
            # Suppress errors during shutdown to avoid noise in logs
            # Only log in debug mode
            logger.debug(f"Error during sync shutdown: {str(e)}")

    def _sync_cleanup(self):
        """Synchronous cleanup without async operations"""
        try:
            # Just log that we attempted cleanup - websocket handler cleanup
            # will be handled by other mechanisms or when the process exits
            logger.debug("Performing synchronous cleanup for Bedrock chat plugin")
        except Exception:
            # Silently ignore any errors during sync cleanup
            pass

    async def update_tools(self):
        """Update tools description from current FastAPI routes.

        Internal tools stay registered on the manager, so ``_sync_config``
        adds their schemas back next to the regenerated OpenAPI tools; the
        generator keeps their names reserved across the rebuild.
        """

        try:
            # Rebuild generator cache, sync manager dict and config
            self._tools_generator.invalidate_cache()
            self.tool_manager._generated_tools = self._tools_generator._generated_tools
            self.tool_manager._langchain_tools = None  # clear cache
            self.tool_manager._sync_config()
            logger.info(f"Updated tools: {len(self.config.tools_desc.get('functions', []))} functions")
        except Exception as e:
            logger.error(f"Failed to update tools: {str(e)}")
            raise AutoLangChatError(f"Tools update failed: {str(e)}")


def add_autolangchat(
    app: FastAPI,
    model_id: Optional[str] = None,
    system_prompt: Optional[str] = None,
    temperature: Optional[float] = None,
    enable_ui: Optional[bool] = None,
    chat_endpoint: Optional[str] = None,
    websocket_endpoint: Optional[str] = None,
    ui_endpoint: Optional[str] = None,
    allowed_paths: Optional[list] = None,
    excluded_paths: Optional[list] = None,
    max_tool_calls: Optional[int] = None,
    feedback_max_history_context: Optional[int] = None,
    timeout: Optional[int] = None,
    auth_dependency: Optional[Callable] = None,
    openapi_spec_file: Optional[str] = None,
    api_base_url: Optional[str] = None,
    preset_prompts: Optional[list] = None,
    preset_prompts_file: Optional[str] = None,
    **kwargs,
) -> AutoLangChatPlugin:
    """
    Add AI chat capabilities to a FastAPI application

    Args:
        app: FastAPI application instance
        model_id: LLM model ID to use (e.g. us.anthropic.claude-sonnet-5)
        system_prompt: Custom system prompt
        temperature: Model temperature (0.0-1.0)
        enable_ui: Whether to enable built-in chat UI
        chat_endpoint: Base endpoint for chat API
        websocket_endpoint: WebSocket endpoint path
        ui_endpoint: Chat UI endpoint path
        allowed_paths: List of API paths to expose as tools
        excluded_paths: List of API paths to exclude from tools
        max_tool_calls: Maximum tool calls per conversation
        feedback_max_history_context: Number of previous user/assistant messages
                      to attach to feedback submissions (0 disables)
        timeout: Timeout for API calls in seconds
        auth_dependency: Authentication dependency function
        openapi_spec_file: Path to OpenAPI spec file for framework-agnostic tool generation
        api_base_url: Base URL for API calls (e.g., http://localhost:8080)
                     RECOMMENDED: Explicitly set this for production deployments
                     instead of relying on auto-detection from environment variables
        **kwargs: Additional configuration parameters

    Returns:
        AutoLangChatPlugin instance

    Raises:
        ConfigurationError: If configuration is invalid
        AutoLangChatError: If plugin initialization fails

    Note:
        For production deployments, it's strongly recommended to explicitly
        configure api_base_url rather than relying on environment variable
        auto-detection, which may not work reliably in all deployment scenarios.
    """

    try:
        # Prepare configuration overrides
        config_overrides = {}

        if model_id is not None:
            config_overrides["model_id"] = model_id
        if system_prompt is not None:
            config_overrides["system_prompt"] = system_prompt
        if temperature is not None:
            config_overrides["temperature"] = temperature
        if enable_ui is not None:
            config_overrides["enable_ui"] = enable_ui
        if chat_endpoint is not None:
            config_overrides["chat_endpoint"] = chat_endpoint
        if websocket_endpoint is not None:
            config_overrides["websocket_endpoint"] = websocket_endpoint
        if ui_endpoint is not None:
            config_overrides["ui_endpoint"] = ui_endpoint
        if allowed_paths is not None:
            config_overrides["allowed_paths"] = allowed_paths
        if excluded_paths is not None:
            config_overrides["excluded_paths"] = excluded_paths
        if max_tool_calls is not None:
            config_overrides["max_tool_calls"] = max_tool_calls
        if feedback_max_history_context is not None:
            config_overrides["feedback_max_history_context"] = feedback_max_history_context
        if timeout is not None:
            config_overrides["timeout"] = timeout
        if auth_dependency is not None:
            config_overrides["auth_dependency"] = auth_dependency
        if openapi_spec_file is not None:
            config_overrides["openapi_spec_file"] = openapi_spec_file
        if api_base_url is not None:
            config_overrides["api_base_url"] = api_base_url
        if preset_prompts is not None:
            config_overrides["preset_prompts"] = preset_prompts
        if preset_prompts_file is not None:
            config_overrides["preset_prompts_file"] = preset_prompts_file

        # Add any additional kwargs
        config_overrides.update(kwargs)

        # Create and return plugin
        plugin = AutoLangChatPlugin(app, **config_overrides)

        return plugin

    except Exception as e:
        logger.error(f"Failed to add autolangchat to FastAPI app: {str(e)}")
        raise AutoLangChatError(f"Plugin initialization failed: {str(e)}")


def create_fastapi_with_autolangchat(**kwargs) -> tuple[FastAPI, AutoLangChatPlugin]:
    """
    Create a new FastAPI app with Bedrock chat plugin using modern lifespan handlers.

    This is the recommended way to create a new FastAPI app with autolangchat support.
    It properly handles startup and shutdown using the modern lifespan approach.

    Args:
        **kwargs: Configuration overrides for the ChatConfig

    Returns:
        Tuple of (FastAPI app, AutoLangChatPlugin instance)

    Example:
        ```python
        from autolangchat import create_fastapi_with_autolangchat

        app, plugin = create_fastapi_with_autolangchat(
            model_id="us.anthropic.claude-sonnet-4-5-20250929-v1:0",
            enable_ui=True
        )

        # Add your own routes
        @app.get("/")
        async def root():
            return {"message": "Hello World"}

        if __name__ == "__main__":
            import uvicorn
            uvicorn.run(app, host="0.0.0.0", port=8000)
        ```
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        """Lifespan context manager with autolangchat startup/cleanup"""
        # Startup
        if hasattr(app.state, "autolangchat_plugin"):
            await app.state.autolangchat_plugin.startup()
        yield
        # Shutdown - cleanup autolangchat resources
        if hasattr(app.state, "autolangchat_plugin"):
            await app.state.autolangchat_plugin.shutdown()

    # Create FastAPI app with lifespan
    app = FastAPI(lifespan=lifespan)

    # Add autolangchat plugin
    plugin = add_autolangchat(app, **kwargs)

    # Store plugin reference for cleanup
    app.state.autolangchat_plugin = plugin

    return app, plugin

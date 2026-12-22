"""A scriptable fake OpenAI-compatible server for tests (XMGPLAT-12421).

Runs a FastAPI app under uvicorn on an ephemeral port in a thread, so the adapter, the OpenAI SDK and httpx talk to
it over real HTTP. A test scripts what the next request(s) get with :meth:`FakeOpenAIServer.script`; every request
is recorded in :attr:`FakeOpenAIServer.requests`.
"""

from __future__ import annotations

import datetime
import ipaddress
import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

OVERFLOW_MESSAGE = (
    "This model's maximum context length is 8192 tokens. However, your messages resulted in 9000 tokens. "
    "Please reduce the length of the messages."
)


@dataclass
class Reply:
    """A successful chat completion."""

    content: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)  # [{"name": ..., "arguments": {...}}]
    finish_reason: str | None = None  # default: "tool_calls" when there are tool calls, else "stop"
    usage: dict[str, int] | None = field(default_factory=lambda: {"prompt_tokens": 10, "completion_tokens": 5})
    # Some backends never report usage on a stream, even when asked for it.
    usage_on_stream: bool = True
    model: str | None = None  # model name in the response; default: the requested one


@dataclass
class Failure:
    """An HTTP error response."""

    status: int = 400
    message: str = "bad request"
    code: str | None = None
    type: str = "invalid_request_error"


def overflow() -> Failure:
    return Failure(400, OVERFLOW_MESSAGE, code="context_length_exceeded")


@dataclass
class _Rule:
    step: Reply | Failure
    model: str | None
    remaining: int | None  # None: forever


class FakeOpenAIServer:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.models: list[str] = ["llama"]
        self.models_failure: Failure | None = None
        self.require_key: str | None = None
        # /v1/embeddings: vector width when the request names none, and an optional failure for every request.
        self.embedding_width = 4
        self.embeddings_failure: Failure | None = None
        self._rules: list[_Rule] = []
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self.port = 0
        self.scheme = "http"
        self.app = self._build_app()

    # -- scripting ----------------------------------------------------------------------------------------------

    def script(self, *steps: Reply | Failure, model: str | None = None, times: int | None = 1) -> None:
        """Answer the next requests (for ``model``, or any) with ``steps`` in order; each is used ``times`` times."""
        for step in steps:
            self._rules.append(_Rule(step, model, times))

    def always(self, step: Reply | Failure, *, model: str | None = None) -> None:
        self._rules.append(_Rule(step, model, None))

    def chat_requests(self) -> list[dict[str, Any]]:
        return [request for request in self.requests if request["path"].endswith("/chat/completions")]

    def responses_requests(self) -> list[dict[str, Any]]:
        return [request for request in self.requests if request["path"].endswith("/responses")]

    def embedding_requests(self) -> list[dict[str, Any]]:
        return [request for request in self.requests if request["path"].endswith("/embeddings")]

    def _next(self, model: str) -> Reply | Failure:
        for rule in self._rules:
            if rule.model not in (None, model) or rule.remaining == 0:
                continue
            if rule.remaining is not None:
                rule.remaining -= 1
            return rule.step
        return Reply(content="default reply")

    # -- lifecycle ----------------------------------------------------------------------------------------------

    @property
    def base_url(self) -> str:
        return f"{self.scheme}://127.0.0.1:{self.port}/v1"

    def start(self, *, certfile: str | None = None, keyfile: str | None = None) -> "FakeOpenAIServer":
        """Serve over HTTP, or over TLS with ``certfile`` / ``keyfile``."""
        if certfile:
            self.scheme = "https"
        config = uvicorn.Config(
            self.app,
            host="127.0.0.1",
            port=0,
            log_level="error",
            lifespan="off",
            ssl_certfile=certfile,
            ssl_keyfile=keyfile,
        )
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)
        self._thread.start()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if self._server.started and self._server.servers:
                self.port = self._server.servers[0].sockets[0].getsockname()[1]
                return self
            time.sleep(0.01)
        raise RuntimeError("fake OpenAI server did not start")

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=10)

    # -- the app ------------------------------------------------------------------------------------------------

    def _record(self, request: Request, body: Any) -> None:
        self.requests.append({"path": request.url.path, "headers": dict(request.headers), "body": body})

    def _unauthorized(self, request: Request) -> JSONResponse | None:
        if self.require_key and request.headers.get("authorization") != f"Bearer {self.require_key}":
            return _error(Failure(401, "Incorrect API key provided: %s." % request.headers.get("authorization", "")))
        return None

    def _build_app(self) -> FastAPI:
        app = FastAPI()

        @app.get("/v1/models")
        async def list_models(request: Request):
            self._record(request, None)
            if self.models_failure is not None:
                return _error(self.models_failure)
            return {"object": "list", "data": [{"id": name, "object": "model"} for name in self.models]}

        @app.post("/v1/chat/completions")
        async def chat(request: Request):
            body = await request.json()
            self._record(request, body)
            denied = self._unauthorized(request)
            if denied is not None:
                return denied
            step = self._next(body.get("model", ""))
            if isinstance(step, Failure):
                return _error(step)
            if body.get("stream"):
                include_usage = bool((body.get("stream_options") or {}).get("include_usage"))
                return StreamingResponse(_stream(body, step, include_usage), media_type="text/event-stream")
            return _completion(body, step)

        @app.post("/v1/responses")
        async def responses(request: Request):
            """The Responses API, which langchain-openai uses for some models (e.g. gpt-6 with tools)."""
            body = await request.json()
            self._record(request, body)
            denied = self._unauthorized(request)
            if denied is not None:
                return denied
            step = self._next(body.get("model", ""))
            if isinstance(step, Failure):
                return _error(step)
            if body.get("stream"):
                return StreamingResponse(_response_stream(body, step), media_type="text/event-stream")
            return _response(body, step)

        @app.post("/v1/embeddings")
        async def embeddings(request: Request):
            """Vector ``i`` of a request is ``[i + 1, 0, 0, ...]``, ``dimensions`` (or ``embedding_width``) wide."""
            body = await request.json()
            self._record(request, body)
            denied = self._unauthorized(request)
            if denied is not None:
                return denied
            if self.embeddings_failure is not None:
                return _error(self.embeddings_failure)
            texts = body["input"] if isinstance(body["input"], list) else [body["input"]]
            width = body.get("dimensions") or self.embedding_width
            data = [
                {"object": "embedding", "index": i, "embedding": [float(i + 1)] + [0.0] * (width - 1)}
                for i in range(len(texts))
            ]
            usage = {"prompt_tokens": len(texts), "total_tokens": len(texts)}
            return {"object": "list", "data": data, "model": body["model"], "usage": usage}

        return app


def _error(failure: Failure) -> JSONResponse:
    error = {"message": failure.message, "type": failure.type, "param": None, "code": failure.code}
    return JSONResponse({"error": error}, status_code=failure.status)


def _usage(reply: Reply) -> dict[str, int] | None:
    if reply.usage is None:
        return None
    return {**reply.usage, "total_tokens": reply.usage["prompt_tokens"] + reply.usage["completion_tokens"]}


def _finish_reason(reply: Reply) -> str:
    return reply.finish_reason or ("tool_calls" if reply.tool_calls else "stop")


def _tool_call(index: int, call: dict[str, Any]) -> dict[str, Any]:
    return {
        "index": index,
        "id": call.get("id", f"call_{index}"),
        "type": "function",
        "function": {"name": call["name"], "arguments": json.dumps(call.get("arguments", {}))},
    }


def _completion(body: dict[str, Any], reply: Reply) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": reply.content or None}
    if reply.tool_calls:
        message["tool_calls"] = [_tool_call(i, call) for i, call in enumerate(reply.tool_calls)]
    payload: dict[str, Any] = {
        "id": "chatcmpl-fake",
        "object": "chat.completion",
        "created": 0,
        "model": reply.model or body.get("model", ""),
        "choices": [{"index": 0, "message": message, "finish_reason": _finish_reason(reply)}],
    }
    usage = _usage(reply)
    if usage is not None:
        payload["usage"] = usage
    return payload


def _stream(body: dict[str, Any], reply: Reply, include_usage: bool) -> Iterator[str]:
    model = reply.model or body.get("model", "")

    def chunk(delta: dict[str, Any], finish_reason: str | None = None, usage: dict | None = None) -> str:
        payload: dict[str, Any] = {
            "id": "chatcmpl-fake",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": model,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}] if usage is None else [],
        }
        if usage is not None:
            payload["usage"] = usage
        return f"data: {json.dumps(payload)}\n\n"

    yield chunk({"role": "assistant", "content": ""})
    words = reply.content.split(" ") if reply.content else []
    for position, word in enumerate(words):
        yield chunk({"content": word if position == 0 else f" {word}"})
    for index, call in enumerate(reply.tool_calls):
        wire = _tool_call(index, call)
        arguments = wire["function"]["arguments"]
        middle = len(arguments) // 2
        yield chunk(
            {"tool_calls": [{**wire, "function": {"name": wire["function"]["name"], "arguments": arguments[:middle]}}]}
        )
        yield chunk({"tool_calls": [{"index": index, "function": {"arguments": arguments[middle:]}}]})
    yield chunk({}, finish_reason=_finish_reason(reply))
    usage = _usage(reply)
    if include_usage and reply.usage_on_stream and usage is not None:
        yield chunk({}, usage=usage)
    yield "data: [DONE]\n\n"


def _response_usage(reply: Reply) -> dict[str, Any] | None:
    if reply.usage is None:
        return None
    return {
        "input_tokens": reply.usage["prompt_tokens"],
        "output_tokens": reply.usage["completion_tokens"],
        "total_tokens": reply.usage["prompt_tokens"] + reply.usage["completion_tokens"],
        "input_tokens_details": {"cached_tokens": 0},
        "output_tokens_details": {"reasoning_tokens": 0},
    }


def _response_items(reply: Reply, *, done: bool = True) -> list[dict[str, Any]]:
    status = "completed" if done else "in_progress"
    items: list[dict[str, Any]] = []
    if reply.content or not reply.tool_calls:
        text = {"type": "output_text", "text": reply.content, "annotations": []}
        items.append(
            {
                "type": "message",
                "id": "msg_fake",
                "role": "assistant",
                "status": status,
                "content": [text] if done else [],
            }
        )
    for index, call in enumerate(reply.tool_calls):
        items.append(
            {
                "type": "function_call",
                "id": f"fc_{index}",
                "call_id": call.get("id", f"call_{index}"),
                "name": call["name"],
                "arguments": json.dumps(call.get("arguments", {})) if done else "",
                "status": status,
            }
        )
    return items


def _response_object(body: dict[str, Any], reply: Reply, *, done: bool = True) -> dict[str, Any]:
    """A Responses API ``response``; a ``length`` finish reason is an incomplete response, as OpenAI reports it."""
    truncated = done and reply.finish_reason == "length"
    payload: dict[str, Any] = {
        "id": "resp_fake",
        "object": "response",
        "created_at": 0,
        "model": reply.model or body.get("model", ""),
        "status": ("incomplete" if truncated else "completed") if done else "in_progress",
        "incomplete_details": {"reason": "max_output_tokens"} if truncated else None,
        "error": None,
        "output": _response_items(reply, done=done) if done else [],
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
    }
    usage = _response_usage(reply)
    if done and usage is not None:
        payload["usage"] = usage
    return payload


def _response(body: dict[str, Any], reply: Reply) -> dict[str, Any]:
    return _response_object(body, reply)


def _response_stream(body: dict[str, Any], reply: Reply) -> Iterator[str]:
    sequence = [0]

    def event(kind: str, **fields: Any) -> str:
        payload = {"type": kind, "sequence_number": sequence[0], **fields}
        sequence[0] += 1
        return f"event: {kind}\ndata: {json.dumps(payload)}\n\n"

    yield event("response.created", response=_response_object(body, reply, done=False))
    for index, (running, finished) in enumerate(zip(_response_items(reply, done=False), _response_items(reply))):
        yield event("response.output_item.added", output_index=index, item=running)
        if finished["type"] == "message":
            part = {"type": "output_text", "text": "", "annotations": []}
            yield event(
                "response.content_part.added", item_id="msg_fake", output_index=index, content_index=0, part=part
            )
            for position, word in enumerate(reply.content.split(" ") if reply.content else []):
                yield event(
                    "response.output_text.delta",
                    item_id="msg_fake",
                    output_index=index,
                    content_index=0,
                    delta=word if position == 0 else f" {word}",
                    logprobs=[],
                )
            yield event(
                "response.output_text.done",
                item_id="msg_fake",
                output_index=index,
                content_index=0,
                text=reply.content,
                logprobs=[],
            )
            yield event(
                "response.content_part.done",
                item_id="msg_fake",
                output_index=index,
                content_index=0,
                part=finished["content"][0],
            )
        else:
            yield event(
                "response.function_call_arguments.delta",
                item_id=finished["id"],
                output_index=index,
                delta=finished["arguments"],
            )
            yield event(
                "response.function_call_arguments.done",
                item_id=finished["id"],
                output_index=index,
                name=finished["name"],
                arguments=finished["arguments"],
            )
        yield event("response.output_item.done", output_index=index, item=finished)
    final = _response_object(body, reply)
    yield event("response.incomplete" if final["status"] == "incomplete" else "response.completed", response=final)


def make_tls_files(directory: Path) -> tuple[str, str, str]:
    """A private CA and a ``127.0.0.1`` server certificate signed by it: ``(ca_file, cert_file, key_file)``."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    def name(common_name: str) -> x509.Name:
        return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])

    now = datetime.datetime.now(datetime.timezone.utc)
    ca_key, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(name("Test CA"))
        .issuer_name(name("Test CA"))
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_cert_sign=True,
                crl_sign=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    cert = (
        x509.CertificateBuilder()
        .subject_name(name("127.0.0.1"))
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
        # Strict verification (the default since Python 3.13 / newer OpenSSL) requires the key identifiers.
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    files = {
        "ca.pem": ca_cert.public_bytes(pem),
        "server.pem": cert.public_bytes(pem),
        "server.key": key.private_bytes(
            pem, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()
        ),
    }
    for filename, data in files.items():
        (directory / filename).write_bytes(data)
    return tuple(str(directory / filename) for filename in files)  # type: ignore[return-value]

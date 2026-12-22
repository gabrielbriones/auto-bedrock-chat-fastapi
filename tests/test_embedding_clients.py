"""XMGPLAT-12428 -- the embeddings client contract and its Bedrock and OpenAI implementations."""

from __future__ import annotations

import asyncio
import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import SecretStr

from autolangchat.embeddings import EmbeddingClient, EmbeddingPurpose
from autolangchat.exceptions import (
    BedrockClientError,
    ConfigurationError,
    EmbeddingAuthenticationError,
    EmbeddingDimensionError,
    EmbeddingError,
)
from autolangchat.providers import EmbeddingModelProfile, ModelRef, ProviderConfig
from autolangchat.providers.bedrock import BedrockEmbeddings
from autolangchat.providers.openai import OpenAIEmbeddings, OpenAIProvider
from autolangchat.rag.bedrock_embeddings import BedrockEmbeddingClient

KEY = "sk-test-0123456789"
REF = ModelRef("local", "e5")


class _Recording(EmbeddingClient):
    """Returns ``[len(text)] * width`` per text (plus ``extra`` stray vectors) and records every request."""

    def __init__(self, profile: EmbeddingModelProfile, width: int | None = None, extra: int = 0):
        super().__init__(profile)
        self.requests: list[tuple[list[str], EmbeddingPurpose]] = []
        self._width = width or profile.dimensions
        self._extra = extra

    async def _embed(self, texts, purpose):
        self.requests.append((texts, purpose))
        return [[float(len(text))] * self._width for text in texts] + [[0.0] * self._width] * self._extra


class _Failing(EmbeddingClient):
    async def _embed(self, texts, purpose):
        raise RuntimeError(f"401 for key {KEY}")

    def _describe_error(self, exc):
        return str(exc).replace(KEY, "***")


def _profile(**overrides) -> EmbeddingModelProfile:
    return EmbeddingModelProfile(**({"ref": REF, "dimensions": 3} | overrides))


class TestEmbeddingClient:
    async def test_documents_are_prefixed_and_batched(self):
        client = _Recording(_profile(batch_size=2, document_prefix="passage: "))
        vectors = await client.embed_documents(["a", "bb", "ccc"])
        assert [texts for texts, _ in client.requests] == [["passage: a", "passage: bb"], ["passage: ccc"]]
        assert {purpose for _, purpose in client.requests} == {EmbeddingPurpose.DOCUMENT}
        assert [vector[0] for vector in vectors] == [10.0, 11.0, 12.0]

    async def test_a_query_is_prefixed_as_a_query(self):
        client = _Recording(_profile(query_prefix="query: "))
        assert await client.embed_query("hi") == [9.0] * 3
        assert client.requests == [(["query: hi"], EmbeddingPurpose.QUERY)]

    async def test_a_wrong_width_is_rejected(self):
        with pytest.raises(EmbeddingDimensionError, match="4-dimensional.*says 3"):
            await _Recording(_profile(), width=4).embed_query("hi")

    async def test_a_wrong_vector_count_is_rejected(self):
        with pytest.raises(EmbeddingError, match="returned 2 vector"):
            await _Recording(_profile(), extra=1).embed_documents(["a"])

    async def test_failures_are_wrapped_redacted_and_unchained(self):
        with pytest.raises(EmbeddingError, match=r"'local:e5' failed: 401 for key \*\*\*") as info:
            await _Failing(_profile()).embed_documents(["a"])
        assert KEY not in str(info.value) and info.value.__cause__ is None

    async def test_legacy_calls_map_to_query_and_documents(self):
        client = _Recording(_profile(query_prefix="q:", document_prefix="d:"))
        await client.generate_embedding("x", model_id="local:e5")
        await client.generate_embeddings_batch(["y"], model_id=REF, batch_size=100)
        assert client.requests == [(["q:x"], EmbeddingPurpose.QUERY), (["d:y"], EmbeddingPurpose.DOCUMENT)]

    async def test_legacy_calls_reject_another_model(self):
        with pytest.raises(ConfigurationError, match="cannot embed with 'local:other'"):
            await _Recording(_profile()).generate_embeddings_batch(["y"], model_id="other")

    def test_repr_names_the_model(self):
        assert repr(_Recording(_profile())) == "_Recording(ref='local:e5', dimensions=3)"


class TestBedrockEmbeddings:
    async def test_titan_v2_requests_its_width(self):
        raw = MagicMock()
        raw.generate_embedding = AsyncMock(return_value=[0.5] * 512)
        profile = _profile(
            ref=ModelRef("bedrock", "amazon.titan-embed-text-v2:0"), dimensions=512, request_dimensions=True
        )
        client = BedrockEmbeddings(raw, profile)
        assert await client.embed_documents(["a", "b"]) == [[0.5] * 512] * 2
        raw.generate_embedding.assert_awaited_with(
            "b", "amazon.titan-embed-text-v2:0", dimensions=512, input_type="search_document"
        )

    @staticmethod
    def _raw_client(response: dict) -> BedrockEmbeddingClient:
        client = object.__new__(BedrockEmbeddingClient)
        client._last_request_time = 0
        client._client = MagicMock()
        client._client.invoke_model.return_value = {"body": io.BytesIO(json.dumps(response).encode())}
        return client

    async def test_titan_v2_body_carries_the_dimensions(self):
        client = self._raw_client({"embedding": [0.1] * 256})
        await client.generate_embedding("text", "amazon.titan-embed-text-v2:0", dimensions=256)
        body = json.loads(client._client.invoke_model.call_args.kwargs["body"])
        assert body == {"inputText": "text", "dimensions": 256}

    async def test_titan_v1_body_never_carries_dimensions(self):
        client = self._raw_client({"embedding": [0.1] * 1536})
        await client.generate_embedding("text", "amazon.titan-embed-text-v1", dimensions=1536)
        assert json.loads(client._client.invoke_model.call_args.kwargs["body"]) == {"inputText": "text"}

    async def test_cohere_body_carries_the_input_type(self):
        client = self._raw_client({"embeddings": [[0.1] * 1024]})
        await client.generate_embedding("text", "cohere.embed-english-v3", input_type="search_query")
        body = json.loads(client._client.invoke_model.call_args.kwargs["body"])
        assert body == {"texts": ["text"], "input_type": "search_query"}

    @staticmethod
    def _failing(error: Exception, cause: BaseException | None = None) -> BedrockEmbeddings:
        """A Titan v1 client whose every request raises ``error`` (chained to ``cause``, as boto3 errors are)."""
        error.__cause__ = cause
        raw = MagicMock()
        raw.generate_embedding = AsyncMock(side_effect=error)
        return BedrockEmbeddings(raw, _profile(ref=ModelRef("bedrock", "amazon.titan-embed-text-v1")))

    @staticmethod
    def _client_error(code: str) -> Exception:
        from botocore.exceptions import ClientError

        return ClientError({"Error": {"Code": code, "Message": "m"}}, "InvokeModel")

    async def test_a_bedrock_error_becomes_an_embedding_error(self):
        with pytest.raises(EmbeddingError, match="throttled"):
            await self._failing(BedrockClientError("throttled")).embed_query("x")

    @pytest.mark.parametrize(
        "code, retryable", [("ThrottlingException", True), ("AccessDeniedException", False), (None, True)]
    )
    async def test_only_transient_bedrock_errors_are_retryable(self, code, retryable):
        cause = self._client_error(code) if code else OSError("reset")
        with pytest.raises(EmbeddingError) as info:
            await self._failing(BedrockClientError("Embedding generation failed"), cause).embed_query("x")
        assert info.value.retryable is retryable

    @pytest.mark.parametrize("code", ["AccessDeniedException", "UnrecognizedClientException", "NoCredentials"])
    async def test_rejected_credentials_are_an_authentication_error(self, code):
        from botocore.exceptions import NoCredentialsError

        cause = NoCredentialsError() if code == "NoCredentials" else self._client_error(code)
        with pytest.raises(EmbeddingAuthenticationError):
            await self._failing(BedrockClientError("Embedding generation failed"), cause).embed_query("x")

    def test_the_boto3_client_is_created_at_the_first_request_only(self, monkeypatch):
        boto3 = MagicMock()
        monkeypatch.setitem(BedrockEmbeddingClient._initialize_client.__globals__, "boto3", boto3)
        client = BedrockEmbeddingClient(SimpleNamespace(timeout=30), "us-east-1")
        boto3.Session.assert_not_called()  # credential discovery may block: never where the client is built
        assert client._runtime_client() is client._runtime_client()
        boto3.Session.assert_called_once()

    async def test_a_failed_round_waits_for_its_other_requests(self):
        finished = []

        async def generate(text, *args, **kwargs):
            if text == "bad":
                raise BedrockClientError("throttled")
            await asyncio.sleep(0.01)
            finished.append(text)
            return [0.1] * 3

        raw = MagicMock()
        raw.generate_embedding = generate
        client = BedrockEmbeddings(raw, _profile(ref=ModelRef("bedrock", "amazon.titan-embed-text-v1")))
        with pytest.raises(EmbeddingError, match="throttled"):
            await client.embed_documents(["bad", "good"])
        assert finished == ["good"]

    async def test_concurrent_requests_are_spaced_out(self, monkeypatch):
        sleeps = []

        async def sleep(seconds):
            sleeps.append(seconds)

        # The method's own globals: other tests may leave a different module object under the dotted name.
        module_globals = BedrockEmbeddingClient._handle_rate_limiting.__globals__
        monkeypatch.setitem(module_globals, "time", SimpleNamespace(time=lambda: 1000.0))
        monkeypatch.setitem(module_globals, "asyncio", SimpleNamespace(sleep=sleep))
        client = self._raw_client({})
        await asyncio.gather(*(client._handle_rate_limiting() for _ in range(3)))
        assert sleeps == pytest.approx([0.1, 0.2])

    def test_only_implemented_model_families_get_a_client(self):
        from autolangchat.providers.bedrock import BedrockProvider

        provider = BedrockProvider(
            ProviderConfig(
                "bedrock",
                "bedrock",
                embedding_models=(_profile(ref=ModelRef("bedrock", "mistral.embed-v1"), dimensions=8),),
            )
        )
        with pytest.raises(ConfigurationError, match="'mistral.embed-v1' is not supported"):
            provider.build_embeddings(ModelRef("bedrock", "mistral.embed-v1"))


def _openai_provider(**overrides) -> OpenAIProvider:
    values = {
        "id": "local",
        "type": "openai_compatible",
        "base_url": "http://gateway.internal/v1",
        "credential": SecretStr(KEY),
        "default_model": "llama",
        "embedding_models": (_profile(dimensions=4),),
    }
    return OpenAIProvider(ProviderConfig(**(values | overrides)))


class _FakeEmbeddingsApi:
    def __init__(self, width: int):
        self.calls: list[dict] = []
        self._width = width

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        data = [SimpleNamespace(index=i, embedding=[float(i)] * self._width) for i in range(len(kwargs["input"]))]
        return SimpleNamespace(data=list(reversed(data)))


class TestOpenAIEmbeddings:
    async def test_vectors_come_back_in_input_order(self):
        api = _FakeEmbeddingsApi(4)
        client = OpenAIEmbeddings(SimpleNamespace(embeddings=api), _profile(dimensions=4), str)
        assert await client.embed_documents(["a", "b"]) == [[0.0] * 4, [1.0] * 4]
        assert api.calls == [{"model": "e5", "input": ["a", "b"]}]

    async def test_the_width_is_requested_when_the_profile_says_so(self):
        api = _FakeEmbeddingsApi(256)
        profile = _profile(ref=ModelRef("oai", "text-embedding-3-small"), dimensions=256, request_dimensions=True)
        await OpenAIEmbeddings(SimpleNamespace(embeddings=api), profile, str).embed_query("q")
        assert api.calls[0]["dimensions"] == 256

    def test_the_provider_builds_an_sdk_client_for_its_gateway(self):
        provider = _openai_provider(headers={"x-team": "wa"}, timeout=12.0)
        client = provider.build_embeddings(REF)
        sdk = client._client
        assert isinstance(client, OpenAIEmbeddings) and client.dimensions == 4
        assert str(sdk.base_url).rstrip("/") == "http://gateway.internal/v1"
        assert sdk.api_key == KEY and sdk.timeout == 12.0
        assert sdk._custom_headers == {"x-team": "wa"}

    def test_the_openai_type_has_packaged_models(self):
        provider = _openai_provider(type="openai", base_url=None, embedding_models=())
        assert provider.build_embeddings(ModelRef("local", "text-embedding-3-large")).dimensions == 3072

    async def test_errors_are_redacted_by_the_provider(self):
        provider = _openai_provider()
        client = provider.build_embeddings(REF)
        client._client = SimpleNamespace(embeddings=SimpleNamespace(create=AsyncMock(side_effect=RuntimeError(KEY))))
        with pytest.raises(EmbeddingError) as info:
            await client.embed_query("q")
        assert KEY not in str(info.value)

    @pytest.mark.parametrize("status, retryable", [(401, False), (400, False), (429, True), (503, True), (None, True)])
    async def test_only_transient_http_errors_are_retryable(self, status, retryable):
        failure = RuntimeError("failed")
        failure.status_code = status
        api = SimpleNamespace(create=AsyncMock(side_effect=failure))
        client = OpenAIEmbeddings(SimpleNamespace(embeddings=api), _profile(), str)
        with pytest.raises(EmbeddingError) as info:
            await client.embed_query("q")
        assert info.value.retryable is retryable
        assert isinstance(info.value, EmbeddingAuthenticationError) is (status == 401)

"""XMGPLAT-12428 -- per-model embedding configuration: profiles, packaged catalogs, ``embedding_models`` entries."""

from __future__ import annotations

import pytest

from autolangchat.embeddings.configuration import ConfiguredEmbeddingModels
from autolangchat.exceptions import ConfigurationError
from autolangchat.providers import EmbeddingModelProfile, ModelRef, ProviderRegistry, parse_provider_configs
from autolangchat.providers.base import EMBEDDING_CHARS_PER_TOKEN
from autolangchat.providers.embedding_profiles import packaged_embedding_profile

BEDROCK = {
    "id": "bedrock",
    "type": "bedrock",
    "region": "us-east-1",
    "default": True,
    "default_model": "us.anthropic.claude-sonnet-5",
}
COMPAT = {
    "id": "local",
    "type": "openai_compatible",
    "base_url": "http://gateway.internal/v1",
    "default_model": "llama",
    "models": [{"id": "llama"}],
}
E5 = {"id": "e5-large", "dimensions": 1024, "query_prefix": "query: ", "document_prefix": "passage: "}


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # keeps the repo's .env.test out of credential lookups


def _registry(*entries) -> ProviderRegistry:
    return ProviderRegistry.from_configs(parse_provider_configs(list(entries)))


class TestProfile:
    def test_prefixes_and_clipping(self):
        profile = EmbeddingModelProfile(
            ModelRef("local", "e5"), 8, max_input_tokens=2, query_prefix="query: ", document_prefix="passage: "
        )
        limit = 2 * EMBEDDING_CHARS_PER_TOKEN
        assert profile.prepare_query("hi") == "query: hi"[:limit]
        assert profile.prepare_document("x") == "passage: x"[:limit]
        assert EmbeddingModelProfile(ModelRef("p", "m"), 8).prepare_document("a" * 10_000) == "a" * 10_000

    def test_batches_keep_order(self):
        profile = EmbeddingModelProfile(ModelRef("p", "m"), 8, batch_size=2)
        assert list(profile.batches(["a", "b", "c"])) == [["a", "b"], ["c"]]

    @pytest.mark.parametrize("field", ["dimensions", "batch_size", "max_input_tokens"])
    def test_limits_must_be_positive(self, field):
        values = {"dimensions": 8, field: 0}
        with pytest.raises(ValueError, match=field):
            EmbeddingModelProfile(ModelRef("p", "m"), **values)

    def test_name_defaults_to_the_model_id(self):
        assert EmbeddingModelProfile(ModelRef("p", "m"), 8).name == "m"


class TestPackagedCatalog:
    def test_bedrock_models(self):
        titan_v2 = packaged_embedding_profile("bedrock", "aws", "amazon.titan-embed-text-v2:0")
        assert (titan_v2.ref, titan_v2.dimensions, titan_v2.request_dimensions) == (
            ModelRef("aws", "amazon.titan-embed-text-v2:0"),
            1024,
            True,
        )
        assert packaged_embedding_profile("bedrock", "aws", "amazon.titan-embed-text-v1").dimensions == 1536
        assert packaged_embedding_profile("bedrock", "aws", "cohere.embed-english-v3").batch_size == 25

    def test_openai_models(self):
        large = packaged_embedding_profile("openai", "oai", "text-embedding-3-large")
        assert (large.dimensions, large.batch_size, large.request_dimensions) == (3072, 256, True)

    def test_openai_compatible_has_none(self):
        assert packaged_embedding_profile("openai_compatible", "local", "text-embedding-3-small") is None


class TestEmbeddingModelsEntry:
    def test_declared_models_join_the_packaged_catalog(self):
        provider = _registry(BEDROCK | {"embedding_models": [{"id": "custom.embed", "dimensions": 256}]}).get("bedrock")
        ids = [profile.ref.model_id for profile in provider.list_embedding_models()]
        assert "custom.embed" in ids and "amazon.titan-embed-text-v1" in ids
        assert provider.embedding_profile(ModelRef("bedrock", "custom.embed")).dimensions == 256

    def test_an_override_keeps_the_packaged_fields_it_does_not_set(self):
        entry = BEDROCK | {"embedding_models": [{"id": "amazon.titan-embed-text-v2:0", "dimensions": 512}]}
        profile = _registry(entry).embedding_profile("bedrock:amazon.titan-embed-text-v2:0")
        assert (profile.dimensions, profile.request_dimensions, profile.max_input_tokens) == (512, True, 8192)

    def test_openai_compatible_declares_its_whole_catalog(self):
        registry = _registry(BEDROCK, COMPAT | {"embedding_models": [E5]})
        profile = registry.embedding_profile("local:e5-large")
        assert (profile.dimensions, profile.query_prefix, profile.document_prefix) == (1024, "query: ", "passage: ")
        assert [p.ref.model_id for p in registry.get("local").list_embedding_models()] == ["e5-large"]

    def test_dimensions_are_required_without_a_packaged_profile(self):
        with pytest.raises(ConfigurationError, match=r"embedding_models\.0\.dimensions is required for 'e5'"):
            parse_provider_configs([BEDROCK, COMPAT | {"embedding_models": [{"id": "e5"}]}])

    @pytest.mark.parametrize(
        "model, problem",
        [
            ({"id": "e5", "dimensions": 0}, "dimensions"),
            ({"id": "e5", "dimensions": 8, "batch_size": -1}, "batch_size"),
            ({"id": "e5", "dimensions": 8, "unknown": 1}, "unknown"),
            ({"id": " ", "dimensions": 8}, "id"),
        ],
    )
    def test_invalid_entries_fail(self, model, problem):
        with pytest.raises(ConfigurationError, match=problem):
            parse_provider_configs([BEDROCK, COMPAT | {"embedding_models": [model]}])

    def test_ids_are_unique(self):
        with pytest.raises(ConfigurationError, match="embedding model ids must be unique"):
            parse_provider_configs([BEDROCK, COMPAT | {"embedding_models": [E5, E5]}])


class TestRegistry:
    def test_require_embedding_profile(self):
        registry = _registry(BEDROCK, COMPAT | {"embedding_models": [E5]})
        assert registry.require_embedding_profile("amazon.titan-embed-text-v1").dimensions == 1536
        assert registry.require_embeddings("local:e5-large") == ModelRef("local", "e5-large")
        with pytest.raises(ConfigurationError, match="no embedding profile on provider 'local'"):
            registry.require_embedding_profile("local:llama")

    def test_an_unavailable_provider_has_no_embeddings(self, monkeypatch):
        from autolangchat.providers.registry import _PROVIDER_TYPES

        monkeypatch.delitem(_PROVIDER_TYPES, "openai_compatible")
        # No warning: it is logged once per process, and other tests assert on it.
        configs = parse_provider_configs([BEDROCK, COMPAT | {"embedding_models": [E5]}])
        registry = ProviderRegistry.from_configs(configs, warn_unavailable=False)
        assert registry.embedding_profile("local:e5-large") is None
        with pytest.raises(ConfigurationError, match="no embeddings support"):
            registry.require_embedding_profile("local:e5-large")

    def test_list_embedding_models_spans_providers(self):
        refs = {str(p.ref) for p in _registry(BEDROCK, COMPAT | {"embedding_models": [E5]}).list_embedding_models()}
        assert {"bedrock:amazon.titan-embed-text-v1", "local:e5-large"} <= refs


class TestConfiguredEmbeddingModels:
    def test_primary_first_then_declared_models_once(self):
        configs = parse_provider_configs(
            [
                BEDROCK | {"embedding_models": [{"id": "amazon.titan-embed-text-v1"}]},
                COMPAT | {"embedding_models": [E5]},
            ]
        )
        configured = ConfiguredEmbeddingModels(
            ProviderRegistry.from_configs(configs), configs, "amazon.titan-embed-text-v1"
        )
        assert [str(p.ref) for p in configured.profiles()] == ["bedrock:amazon.titan-embed-text-v1", "local:e5-large"]

    def test_an_unusable_primary_fails(self):
        configs = parse_provider_configs([BEDROCK])
        configured = ConfiguredEmbeddingModels(ProviderRegistry.from_configs(configs), configs, "custom.embed")
        with pytest.raises(ConfigurationError, match="custom.embed"):
            configured.profiles()

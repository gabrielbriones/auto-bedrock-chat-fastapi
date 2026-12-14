"""The upstream OpenAI catalog: langchain-openai's profile table mapped to ``ModelProfile``."""

from __future__ import annotations

import pytest

pytest.importorskip("langchain_openai")

from autolangchat.providers import ModelProfile  # noqa: E402
from autolangchat.providers.openai_profiles import _raw_profiles, openai_catalog  # noqa: E402


@pytest.fixture(scope="module")
def catalog() -> dict[str, ModelProfile]:
    return {profile.ref.model_id: profile for profile in openai_catalog("openai")}


def test_catalog_lists_only_chat_models(catalog):
    assert "gpt-4o" in catalog and "o3" in catalog
    excluded = {"text-embedding-3-small", "gpt-image-2", "chatgpt-image-latest", "gpt-realtime-2.1"}
    assert not excluded & set(catalog)
    # Entries that only carry an augmentation have no name, output modalities or output limit.
    stubs = {model_id for model_id, data in _raw_profiles().items() if not data.get("name")}
    assert stubs and not stubs & set(catalog)


def test_every_catalog_entry_is_a_valid_profile(catalog):
    for model_id, profile in catalog.items():
        assert profile.ref.provider_id == "openai" and profile.ref.model_id == model_id
        assert profile.family == "openai" and profile.name
        assert profile.max_input_tokens and profile.max_input_tokens > 0
        assert not profile.prompt_caching and not profile.is_default


def test_standard_model_maps_limits_and_sampling(catalog):
    profile = catalog["gpt-4o"]
    assert (profile.max_input_tokens, profile.max_output_tokens) == (128000, 16384)
    assert profile.supports_temperature and profile.supports_top_p
    assert profile.tool_calling and not profile.reasoning


def test_reasoning_models_reject_sampling_parameters(catalog):
    reasoning = [profile for profile in catalog.values() if profile.reasoning]
    assert any(profile.ref.model_id == "o3" for profile in reasoning)
    assert all(not profile.supports_temperature and not profile.supports_top_p for profile in reasoning)
    # The table flags temperature as supported for gpt-5.1, but only with reasoning effort "none".
    assert _raw_profiles()["gpt-5.1"]["temperature"] is True
    assert not catalog["gpt-5.1"].supports_temperature


def test_catalog_is_bound_to_the_given_provider():
    assert {profile.ref.provider_id for profile in openai_catalog("my-openai")} == {"my-openai"}


def test_every_packaged_openai_price_names_a_catalog_model(catalog):
    """Fails after a langchain-openai bump drops a model, so its stale price is removed with it."""
    from autolangchat.usage.pricing import _packaged_pricing_table

    priced = {
        key.removeprefix("openai:")
        for key in _packaged_pricing_table()["models"]
        if key.startswith("openai:") and not key.startswith("openai:openai.")  # the latter are Bedrock ids
    }
    assert priced and priced <= set(catalog)

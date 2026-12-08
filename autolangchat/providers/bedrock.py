"""Amazon Bedrock adapter (``ChatBedrockConverse`` + ``bedrock-runtime`` embeddings).

Wraps the existing Bedrock logic unchanged: request kwargs come from
:func:`~autolangchat.model_capabilities.build_bedrock_kwargs`, capabilities
from the langchain-aws profile table plus local overrides, and discovery from
``ListFoundationModels``/``ListInferenceProfiles``.

Inference-profile retry: some models can only be invoked through a
cross-region inference profile id (e.g. a "us."-prefixed id), not the bare
foundation-model id. Bedrock's ValidationException says so explicitly, so
rather than hardcoding which model ids are affected (Bedrock's supported set
changes over time), :meth:`BedrockProvider.retry_ref_for_error` detects that
error and returns a region-prefixed id derived from the settings.
"""

from __future__ import annotations

import logging
from typing import Any

from ..config import MODEL_ID_REGION_PREFIXES, resolve_model_region, split_model_id
from ..exceptions import ConfigurationError
from ..model_capabilities import (
    _PROFILES,
    build_bedrock_kwargs,
    get_max_output_tokens,
    get_model_profile,
    supports_prompt_caching,
    supports_temperature,
    supports_tool_calling,
)
from .base import (
    BaseModelProvider,
    ChatModelParams,
    ModelCapabilities,
    ModelProfile,
    ModelRef,
    ProviderConfig,
    bind_tools,
)
from .credentials import resolve_credential

logger = logging.getLogger(__name__)

# Substring seen in Bedrock's ValidationException message when a model can
# only be invoked through a cross-region inference profile ID -- e.g.
# "Invocation of model ID meta.llama3-3-70b-instruct-v1:0 with on-demand
# throughput isn't supported. Retry your request with the ID or ARN of an
# inference profile that contains this model."
INFERENCE_PROFILE_REQUIRED_PHRASE = "on-demand throughput isn't supported"

# AWS region prefix (e.g. "us-east-1") -> Bedrock cross-region
# inference-profile prefix. Falls back to "us" (the broadest-coverage,
# most commonly available profile) for regions not covered here.
_REGION_TO_PROFILE_PREFIX = {
    "us": "us",
    "eu": "eu",
    "ap-northeast": "jp",
    "ap-southeast-2": "au",
}

# Bedrock's real error text uses a typographic apostrophe (U+2019,
# "isn\u2019t") rather than ASCII; normalize both sides before comparing or
# the phrase never matches a real exception.
_APOSTROPHE_VARIANTS = ("\u2019", "\u2018", "`")


def normalize_apostrophes(text: str) -> str:
    """Replace typographic apostrophe variants with a plain ASCII ``'``."""
    for variant in _APOSTROPHE_VARIANTS:
        text = text.replace(variant, "'")
    return text


def requires_inference_profile(exc: BaseException) -> bool:
    """Whether Bedrock rejected the request because the model needs a cross-region inference profile id."""
    return INFERENCE_PROFILE_REQUIRED_PHRASE in normalize_apostrophes(str(exc).lower())


def infer_profile_prefix_for_region(aws_region: str | None) -> str:
    """Best-guess inference-profile prefix ("us", "eu", "jp", "au") for an AWS region; "us" when unknown."""
    region = (aws_region or "").lower()
    for region_prefix, profile_prefix in _REGION_TO_PROFILE_PREFIX.items():
        if region.startswith(region_prefix):
            return profile_prefix
    return "us"


def retry_model_id_with_inference_profile(model_id: str, settings: Any) -> str | None:
    """Region-prefixed retry id for ``model_id``, or ``None`` if it already carries a region prefix.

    Prefers the configured ``default_region`` when that profile exists, else
    infers one from ``aws_region``.
    """
    region_prefix, _family_key = split_model_id(model_id)
    if region_prefix in MODEL_ID_REGION_PREFIXES:
        return None
    resolved = resolve_model_region(model_id, getattr(settings, "default_region", None))
    if resolved != model_id:
        return resolved
    prefix = infer_profile_prefix_for_region(getattr(settings, "aws_region", None))
    return f"{prefix}.{model_id}"


class BedrockProvider(BaseModelProvider):
    """Bedrock adapter. ``settings`` is the ``ChatConfig`` supplying region and credentials (``None`` = defaults).

    Only ``credential_ref: ambient`` is supported: boto3's credential chain
    applies, plus the explicit ``AWS_ACCESS_KEY_ID``/``AWS_SECRET_ACCESS_KEY``
    settings when both are set (unchanged until XMGPLAT-12423 removes them).
    """

    type = "bedrock"

    def __init__(self, config: ProviderConfig, settings: Any = None):
        super().__init__(config)
        if resolve_credential(config.credential_ref) is not None:
            raise ConfigurationError(f"Bedrock provider '{config.id}' supports only credential_ref 'ambient'")
        self._settings = settings

    def chat_model_kwargs(self, ref: ModelRef, params: ChatModelParams) -> dict:
        """The ``ChatBedrockConverse(**kwargs)`` payload for ``ref``."""
        return build_bedrock_kwargs(
            ref.model_id,
            self._settings,
            max_tokens=params.max_tokens,
            temperature=params.temperature,
            top_p=params.top_p,
            read_timeout=params.read_timeout,
        )

    def build_chat_model(self, ref: ModelRef, params: ChatModelParams, tools: list[Any] | None = None) -> Any:
        try:
            from langchain_aws import ChatBedrockConverse
        except ImportError as exc:  # pragma: no cover - langchain-aws is a required dependency
            raise ImportError("langchain-aws is required. Install with: pip install langchain-aws") from exc

        kwargs = self.chat_model_kwargs(ref, params)
        # Never log the full kwargs: explicit AWS credentials may be present here.
        logger.debug(
            "Building ChatBedrockConverse: model=%s region=%s max_tokens=%s",
            kwargs.get("model"),
            kwargs.get("region_name"),
            kwargs.get("max_tokens"),
        )
        llm = ChatBedrockConverse(**kwargs)
        return bind_tools(llm, ref.model_id, tools, self.capabilities(ref).tool_calling, logger)

    def build_embeddings(self, ref: ModelRef) -> Any:
        from ..rag.bedrock_embeddings import BedrockEmbeddingClient

        return BedrockEmbeddingClient(self._settings)

    def list_models(self) -> list[ModelProfile]:
        return [
            ModelProfile(
                ref=ModelRef(self.id, model_id),
                name=profile.get("name", model_id),
                capabilities=self.capabilities(ModelRef(self.id, model_id)),
            )
            for model_id, profile in sorted(_PROFILES.items())
        ]

    async def discover_models(self) -> set[str] | None:
        from ..model_capabilities import discover_invocable_model_ids

        return await discover_invocable_model_ids(self._settings)

    def capabilities(self, ref: ModelRef) -> ModelCapabilities:
        model_id = ref.model_id
        max_input = get_model_profile(model_id).get("max_input_tokens")
        return ModelCapabilities(
            tool_calling=supports_tool_calling(model_id),
            temperature=supports_temperature(model_id),
            max_input_tokens=max_input if isinstance(max_input, int) and max_input > 0 else None,
            max_output_tokens=get_max_output_tokens(model_id),
            prompt_caching=supports_prompt_caching(model_id),
        )

    async def health(self, ref: ModelRef) -> None:
        from langchain_core.messages import HumanMessage

        # The probe only needs to prove the model answers.
        llm = self.build_chat_model(ref, ChatModelParams(max_tokens=10))
        await llm.ainvoke([HumanMessage(content="Hello")])

    def retry_ref_for_error(self, ref: ModelRef, exc: BaseException) -> ModelRef | None:
        if not requires_inference_profile(exc):
            return None
        retry_id = retry_model_id_with_inference_profile(ref.model_id, self._settings)
        return ModelRef(self.id, retry_id) if retry_id else None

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

import asyncio
import dataclasses
import logging
from typing import Any

from .. import model_capabilities
from ..config import DEFAULT_MODEL_REGION, MODEL_ID_REGION_PREFIXES, resolve_model_region, split_model_id
from ..embeddings.client import EmbeddingClient, EmbeddingPurpose
from ..exceptions import ConfigurationError
from ..model_capabilities import (
    build_bedrock_kwargs,
    get_max_output_tokens,
    get_model_profile,
    has_model_profile,
    supports_prompt_caching,
    supports_temperature,
    supports_tool_calling,
)
from .base import (
    BaseModelProvider,
    ChatModelParams,
    EmbeddingModelProfile,
    ModelCapabilities,
    ModelProfile,
    ModelRef,
    ProviderConfig,
    bind_tools,
    require_embedding_profile,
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


def retry_model_id_with_inference_profile(
    model_id: str, default_region: str | None, aws_region: str | None
) -> str | None:
    """Region-prefixed retry id for ``model_id``, or ``None`` if it already carries a region prefix.

    Prefers the provider's ``default_region`` when that profile exists, else
    infers one from ``aws_region``.
    """
    region_prefix, _family_key = split_model_id(model_id)
    if region_prefix in MODEL_ID_REGION_PREFIXES:
        return None
    resolved = resolve_model_region(model_id, default_region)
    if resolved != model_id:
        return resolved
    prefix = infer_profile_prefix_for_region(aws_region)
    return f"{prefix}.{model_id}"


class BedrockEmbeddings(EmbeddingClient):
    """Bedrock embeddings through :class:`~autolangchat.rag.bedrock_embeddings.BedrockEmbeddingClient`.

    Bedrock embeds one text per ``InvokeModel`` request, so a batch is one concurrent round of requests.
    """

    _COHERE_INPUT_TYPES = {EmbeddingPurpose.QUERY: "search_query", EmbeddingPurpose.DOCUMENT: "search_document"}
    # Bedrock error codes worth retrying; any other ``ClientError`` (access denied, validation) is final.
    _TRANSIENT_ERROR_CODES = frozenset(
        {
            "ThrottlingException",
            "ServiceUnavailableException",
            "InternalServerException",
            "ModelNotReadyException",
            "ModelTimeoutException",
        }
    )

    # Codes and botocore errors that reject the credentials or model access rather than one input.
    _AUTHENTICATION_ERROR_CODES = frozenset(
        {"AccessDeniedException", "UnrecognizedClientException", "ExpiredTokenException", "InvalidSignatureException"}
    )

    def __init__(self, client: Any, profile: EmbeddingModelProfile):
        super().__init__(profile)
        self._client = client

    @staticmethod
    def _error_code(exc: BaseException) -> str | None:
        response = getattr(exc.__cause__ or exc, "response", None)
        return response.get("Error", {}).get("Code") if isinstance(response, dict) else None

    def _is_retryable(self, exc: BaseException) -> bool:
        code = self._error_code(exc)
        return code is None or code in self._TRANSIENT_ERROR_CODES

    def _is_authentication_error(self, exc: BaseException) -> bool:
        from botocore.exceptions import NoCredentialsError

        return isinstance(exc.__cause__ or exc, NoCredentialsError) or (
            self._error_code(exc) in self._AUTHENTICATION_ERROR_CODES
        )

    async def _embed(self, texts: list[str], purpose: EmbeddingPurpose) -> list[list[float]]:
        dimensions = self.dimensions if self.profile.request_dimensions else None
        # Let every request of the round settle first, so a retry never overlaps requests still in flight.
        results = await asyncio.gather(
            *(
                self._client.generate_embedding(
                    text, self.model_id, dimensions=dimensions, input_type=self._COHERE_INPUT_TYPES[purpose]
                )
                for text in texts
            ),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, BaseException):
                raise result
        return list(results)


class BedrockProvider(BaseModelProvider):
    """Bedrock adapter. ``settings`` is the ``ChatConfig`` supplying region and credentials (``None`` = defaults).

    Only ``credential_ref: ambient`` is supported: boto3's credential chain
    applies (env vars, shared config, instance/task IAM role). Region comes
    from the entry's ``region``.
    """

    type = "bedrock"
    supports_embeddings = True

    def __init__(self, config: ProviderConfig, settings: Any = None):
        super().__init__(config)
        if resolve_credential(config.credential_ref) is not None:
            raise ConfigurationError(f"Bedrock provider '{config.id}' supports only credential_ref 'ambient'")
        self._settings = settings
        self._aws = config.aws_credentials
        self._region = config.region
        self._default_region = config.default_region or DEFAULT_MODEL_REGION

    @property
    def region(self) -> str | None:
        return self._region

    def chat_model_kwargs(self, ref: ModelRef, params: ChatModelParams) -> dict:
        """The ``ChatBedrockConverse(**kwargs)`` payload for ``ref``."""
        return build_bedrock_kwargs(
            ref.model_id,
            self._settings,
            region_name=self._region,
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

        # A bare id belongs to this entry's default_region inference profile. ChatConfig only resolves
        # the default provider's ids, so a model on another entry (e.g. a title model) is resolved here.
        ref = ModelRef(ref.provider_id, resolve_model_region(ref.model_id, self._default_region))
        kwargs = self.chat_model_kwargs(ref, params)
        if self._aws is not None:
            kwargs.update(self._aws.langchain_kwargs())
        # Never log the full kwargs: explicit AWS credentials may be present here.
        logger.debug(
            "Building ChatBedrockConverse: model=%s region=%s max_tokens=%s",
            kwargs.get("model"),
            kwargs.get("region_name"),
            kwargs.get("max_tokens"),
        )
        llm = ChatBedrockConverse(**kwargs)
        return bind_tools(llm, ref.model_id, tools, self.capabilities(ref).tool_calling, logger)

    def build_embeddings(self, ref: ModelRef) -> EmbeddingClient:
        from ..rag.bedrock_embeddings import SUPPORTED_MODEL_PREFIXES, BedrockEmbeddingClient

        profile = require_embedding_profile(self, ref)
        if not ref.model_id.startswith(SUPPORTED_MODEL_PREFIXES):
            raise ConfigurationError(
                f"Bedrock embedding model '{ref.model_id}' is not supported: only the "
                f"{' and '.join(SUPPORTED_MODEL_PREFIXES)} families are"
            )
        extra = (self._aws,) if self._aws is not None else ()
        return BedrockEmbeddings(BedrockEmbeddingClient(self._settings, self._region, *extra), profile)

    def list_models(self) -> list[ModelProfile]:
        return [self._profile(ModelRef(self.id, model_id)) for model_id in sorted(model_capabilities._PROFILES)]

    @property
    def catalog_label(self) -> str:
        return "Bedrock model profile"

    def get_profile(self, ref: ModelRef) -> ModelProfile | None:
        return self._profile(ref) if has_model_profile(ref.model_id) else None

    def default_profile(self, ref: ModelRef) -> ModelProfile:
        return dataclasses.replace(super().default_profile(ref), family=split_model_id(ref.model_id)[1])

    def accepts_model(self, ref: ModelRef) -> bool:
        """Exact ids of the langchain-aws table (every id when the table is empty)."""
        profiles = model_capabilities._PROFILES
        return not profiles or ref.model_id in profiles

    def _profile(self, ref: ModelRef) -> ModelProfile:
        """The langchain-aws entry of ``ref`` merged with the cachePoint limits and ``CAPABILITY_OVERRIDES``."""
        caps = self.capabilities(ref)
        data = get_model_profile(ref.model_id)
        return ModelProfile(
            ref=ref,
            # Exact id only: the other region spelling's name carries a different region suffix.
            name=model_capabilities._PROFILES.get(ref.model_id, {}).get("name") or ref.model_id,
            family=split_model_id(ref.model_id)[1],
            max_input_tokens=caps.max_input_tokens,
            max_output_tokens=caps.max_output_tokens,
            supports_temperature=caps.temperature,
            # The table has no top_p flag; models that reject temperature reject top_p as well.
            supports_top_p=caps.temperature,
            tool_calling=caps.tool_calling,
            reasoning=bool(data.get("reasoning_output", False)),
            prompt_caching=caps.prompt_caching,
        )

    async def discover_models(self) -> set[str] | None:
        from ..model_capabilities import discover_invocable_model_ids

        if self._aws is None:
            return await discover_invocable_model_ids(self._region)
        return await discover_invocable_model_ids(self._region, credentials=self._aws)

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
        retry_id = retry_model_id_with_inference_profile(ref.model_id, self._default_region, self._region)
        return ModelRef(self.id, retry_id) if retry_id else None

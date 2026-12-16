"""Thread-safe per-turn usage event collection."""

from __future__ import annotations

import threading
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional

from ..context_budget import family_for_model
from ..exceptions import ConfigurationError
from ..providers import find_profile_for
from ..providers.base import ModelRef
from ..providers.registry import default_provider_id, resolve_model_ref

UsagePurpose = Literal["chat", "summarization", "retry", "title", "embedding"]


def model_ref_for(model_id: Any) -> ModelRef:
    """``model_id`` as a ref; an empty or non-string id counts as a bare id on the default provider."""
    try:
        return resolve_model_ref(model_id)
    except ValueError:
        return ModelRef(default_provider_id(), str(model_id or ""))


def _token_count(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def cache_token_counts(usage_metadata: Any) -> Dict[str, int]:
    """Prompt-cache token counts from ``usage_metadata["input_token_details"]``.

    langchain-aws already folds Bedrock's ``cacheReadInputTokens`` and
    ``cacheWriteInputTokens`` into ``input_tokens``, so these are subsets of
    it, not additions. Cache writes are reported either as ``cache_creation``
    or, when Bedrock breaks them down by TTL, as ``ephemeral_5m/1h_input_tokens``
    (with ``cache_creation`` then zeroed), so all three are summed;
    ``cache_write_1h_tokens`` keeps the one-hour subset, which is priced
    differently. Returns ``{}`` when the provider reported no input-token
    details.
    """
    details = usage_metadata.get("input_token_details") if isinstance(usage_metadata, dict) else None
    if not isinstance(details, dict) or not details:
        return {}
    return {
        "cache_read_tokens": _token_count(details.get("cache_read")),
        "cache_write_tokens": _token_count(details.get("cache_creation"))
        + _token_count(details.get("ephemeral_5m_input_tokens"))
        + _token_count(details.get("ephemeral_1h_input_tokens")),
        "cache_write_1h_tokens": _token_count(details.get("ephemeral_1h_input_tokens")),
    }


@dataclass(frozen=True)
class UsageEvent:
    """Usage attributed to one provider invocation."""

    turn_id: str
    purpose: UsagePurpose
    model_family: str
    model_id: str
    # Provider that served the call; derived from ``model_id`` when left empty.
    provider_id: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    # Subset of cache_write_tokens written with the one-hour TTL.
    cache_write_1h_tokens: int = 0
    ts: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    event_id: str = field(default_factory=lambda: str(uuid.uuid4()))

    def __post_init__(self) -> None:
        if not self.turn_id:
            raise ValueError("turn_id must not be empty")
        if not self.provider_id:
            object.__setattr__(self, "provider_id", model_ref_for(self.model_id).provider_id)
        if self.purpose not in {"chat", "summarization", "retry", "title", "embedding"}:
            raise ValueError(f"unsupported usage purpose: {self.purpose}")
        for field_name in (
            "input_tokens",
            "output_tokens",
            "cache_read_tokens",
            "cache_write_tokens",
            "cache_write_1h_tokens",
        ):
            value = getattr(self, field_name)
            if not isinstance(value, int) or value < 0:
                raise ValueError(f"{field_name} must be a non-negative integer")
        if self.cache_write_1h_tokens > self.cache_write_tokens:
            raise ValueError("cache_write_1h_tokens must not exceed cache_write_tokens")

    def to_dict(self) -> Dict[str, object]:
        result = asdict(self)
        result["ts"] = self.ts.isoformat()
        return result


class UsageLedger:
    """Mutable collection of events belonging to one chat turn."""

    def __init__(self, turn_id: Optional[str] = None) -> None:
        self.turn_id = turn_id or str(uuid.uuid4())
        self._events: List[UsageEvent] = []
        self._unreported = 0
        self._lock = threading.Lock()

    def record(
        self,
        *,
        purpose: UsagePurpose,
        model_family: str,
        model_id: str,
        provider_id: str = "",
        input_tokens: int = 0,
        output_tokens: int = 0,
        cache_read_tokens: int = 0,
        cache_write_tokens: int = 0,
        cache_write_1h_tokens: int = 0,
    ) -> UsageEvent:
        event = UsageEvent(
            turn_id=self.turn_id,
            purpose=purpose,
            model_family=model_family,
            model_id=model_id,
            provider_id=provider_id,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_write_tokens=cache_write_tokens,
            cache_write_1h_tokens=cache_write_1h_tokens,
        )
        with self._lock:
            self._events.append(event)
        return event

    def record_usage_metadata(
        self,
        *,
        purpose: UsagePurpose,
        model_id: str,
        usage_metadata: Any,
        normalized_usage: Optional[Dict[str, Any]] = None,
        provider_id: str = "",
    ) -> Optional[UsageEvent]:
        """Record LangChain ``AIMessage.usage_metadata`` and/or provider-normalized counts; ``None`` if both empty.

        ``provider_id`` defaults to the provider ``model_id`` (a bare id or ``provider_id:model_id``) belongs to.
        A call that reports no usage, or only one of the input and output counts, makes the ledger
        :attr:`incomplete`: the call happened, so a cost computed from the other events would be too low.
        """
        raw = usage_metadata if isinstance(usage_metadata, dict) and usage_metadata else None
        normalized = normalized_usage if isinstance(normalized_usage, dict) and normalized_usage else None
        if raw is None and normalized is None:
            self.mark_incomplete()
            return None

        def _reported(key: str) -> bool:
            return any(isinstance(source, dict) and source.get(key) is not None for source in (normalized, raw))

        if not (_reported("input_tokens") and _reported("output_tokens")):
            self.mark_incomplete()
        cache = cache_token_counts(raw) if raw is not None else {}

        def _pick(key: str, raw_value: Any) -> int:
            if normalized is not None and key in normalized and normalized[key] is not None:
                return _token_count(normalized[key])
            return _token_count(raw_value)

        cache_write_tokens = _pick("cache_write_tokens", cache.get("cache_write_tokens", 0))
        cache_write_1h_tokens = min(
            _pick("cache_write_1h_tokens", cache.get("cache_write_1h_tokens", 0)),
            cache_write_tokens,
        )
        return self.record(
            purpose=purpose,
            # family_for_model resolves the model's own provider from the (possibly qualified) id.
            model_family=family_for_model(model_id),
            model_id=model_id,
            provider_id=provider_id or model_ref_for(model_id).provider_id,
            input_tokens=_pick("input_tokens", raw.get("input_tokens") if raw else None),
            output_tokens=_pick("output_tokens", raw.get("output_tokens") if raw else None),
            cache_read_tokens=_pick("cache_read_tokens", cache.get("cache_read_tokens", 0)),
            cache_write_tokens=cache_write_tokens,
            cache_write_1h_tokens=cache_write_1h_tokens,
        )

    def mark_incomplete(self) -> None:
        """Note a successful call whose usage is unknown or partial."""
        with self._lock:
            self._unreported += 1

    @property
    def incomplete(self) -> bool:
        """Whether some call of the turn is missing from (or only partly in) the events, so no cost can be derived."""
        with self._lock:
            return self._unreported > 0

    @property
    def events(self) -> List[UsageEvent]:
        with self._lock:
            return list(self._events)

    def summary(self) -> Dict[str, object]:
        events = self.events
        return {
            "input_tokens": sum(event.input_tokens for event in events),
            "output_tokens": sum(event.output_tokens for event in events),
            "cache_read": sum(event.cache_read_tokens for event in events),
            "cache_write": sum(event.cache_write_tokens for event in events),
        }

    def purpose_summary(self) -> Dict[str, Dict[str, int]]:
        """Input/output totals per purpose, for the purposes that made a call."""
        totals: Dict[str, Dict[str, int]] = {}
        for event in self.events:
            purpose = totals.setdefault(event.purpose, {"input_tokens": 0, "output_tokens": 0})
            purpose["input_tokens"] += event.input_tokens
            purpose["output_tokens"] += event.output_tokens
        return totals

    def context_fill(self) -> Optional[Dict[str, int]]:
        """How full the conversation leaves its model's input window, or ``None`` when unknown.

        The latest ``chat``/``retry`` call's prompt plus its answer is what the next turn starts from;
        ``None`` without such a call or when the model's ``max_input_tokens`` is not known.
        """
        calls = [event for event in self.events if event.purpose in ("chat", "retry")]
        if not calls:
            return None
        latest = calls[-1]
        try:
            profile = find_profile_for(latest.model_id)
        except (ValueError, ConfigurationError):
            profile = None
        window = profile.max_input_tokens if profile else None
        if window is None:
            return None
        return {"used_tokens": latest.input_tokens + latest.output_tokens, "max_tokens": window}

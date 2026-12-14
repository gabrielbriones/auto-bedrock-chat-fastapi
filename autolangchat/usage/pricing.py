"""Versioned per-model token pricing and cost estimation."""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from importlib import resources
from typing import Any, Dict, Iterable, Mapping, Optional, Tuple

from ..config import split_model_id
from ..providers.base import ProviderConfig
from ..providers.registry import active_provider_configs
from .ledger import UsageEvent, UsageLedger

_PRICING_RESOURCE = ("autolangchat.usage", "pricing.json")
# Rates are per million tokens, so tokens * rate is already in micros.
_MICROS_PER_MILLION_TOKENS = Decimal(1)


@dataclass(frozen=True)
class CostEstimate:
    """Estimated cost in micros of the configured currency unit."""

    estimated_cost_micros: int
    currency: str
    pricing_revision: str

    @property
    def estimated_cost(self) -> float:
        return self.estimated_cost_micros / 1_000_000

    def to_dict(self) -> Dict[str, Any]:
        return {
            "estimated_cost": self.estimated_cost,
            "estimated_cost_micros": self.estimated_cost_micros,
            "currency": self.currency,
            "pricing_revision": self.pricing_revision,
        }


def load_pricing_table(pricing_table: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """Packaged prices, or the runtime-provided table, plus the prices declared in the provider list.

    Prices declared on an ``openai`` provider's models are added under ``providers.<provider_id>.models``. A runtime-provided
    table wins on conflict (an entry for the same model, provider-scoped or not); the packaged table does not,
    since a declaration is more specific than a packaged default.
    """
    explicit = pricing_table is not None
    table = dict(pricing_table) if explicit else dict(_packaged_pricing_table())
    return _with_declared_prices(table, declared_pricing_table(active_provider_configs()), explicit=explicit)


def declared_pricing_table(configs: Iterable[ProviderConfig]) -> Dict[str, Dict[str, Any]]:
    """``{provider_id: {"models": {"family:model_id": rates}}}`` for the prices declared in ``configs``.

    Only ``openai`` entries can declare prices (``openai_compatible`` providers are never priced), and only the
    models whose entry sets ``pricing``: another declared model keeps the packaged price, if any. The family is the
    one the model's profile reports, ``openai`` unless the entry sets ``family``.

    Cached tokens are priced at the input rate unless the model declares cache rates, because a table entry
    without them leaves the whole turn's cost unknown.
    """
    declared: Dict[str, Dict[str, Any]] = {}
    for config in configs:
        if config.type != "openai":
            continue
        for profile in config.models:
            pricing = profile.pricing
            if pricing is None:
                continue
            model_id = profile.ref.model_id
            family = profile.family if "family" in config.model_fields.get(model_id, ()) else "openai"
            declared.setdefault(config.id, {"models": {}})["models"][f"{family}:{model_id}"] = {
                "input_per_million": pricing.input_per_million,
                "output_per_million": pricing.output_per_million,
                "cache_read_per_million": (
                    pricing.input_per_million
                    if pricing.cache_read_per_million is None
                    else pricing.cache_read_per_million
                ),
                "cache_write_per_million": (
                    pricing.input_per_million
                    if pricing.cache_write_per_million is None
                    else pricing.cache_write_per_million
                ),
                "currency": pricing.currency,
            }
    return declared


def _with_declared_prices(
    table: Dict[str, Any], declared: Mapping[str, Mapping[str, Any]], *, explicit: bool
) -> Dict[str, Any]:
    if not declared:
        return table
    model_level = table.get("models") if explicit else None
    model_level = model_level if isinstance(model_level, Mapping) else {}

    def priced_by(models: Mapping[str, Any], key: str) -> bool:
        """Whether ``models`` prices ``key`` the way the lookup would, region prefix included."""
        family, _, model_id = key.partition(":")
        return _lookup_in(models, family, model_id) is not None

    existing = table.get("providers")
    providers = dict(existing) if isinstance(existing, Mapping) else {}
    for provider_id, scope in declared.items():
        current = providers.get(provider_id)
        current = dict(current) if isinstance(current, Mapping) else {}
        models = current.get("models")
        scoped = models if isinstance(models, Mapping) else {}
        own = {
            key: rates
            for key, rates in scope["models"].items()
            if not priced_by(model_level, key) and not priced_by(scoped, key)
        }
        merged = {**own, **scoped}
        providers[provider_id] = {**current, "models": merged}
    return {**table, "providers": providers}


@lru_cache(maxsize=1)
def _packaged_pricing_table() -> Dict[str, Any]:
    return json.loads(resources.files(_PRICING_RESOURCE[0]).joinpath(_PRICING_RESOURCE[1]).read_text("utf-8"))


def estimate_cost(
    events: Iterable[UsageEvent],
    pricing_table: Optional[Mapping[str, Any]] = None,
) -> Optional[CostEstimate]:
    """Estimate event cost; return ``None`` if any provider/model family/model is unpriced.

    Cached token counts are subsets of input tokens, so they are priced at
    their cache rates and removed from the uncached input quantity. One-hour
    cache writes use ``cache_write_1h_per_million``; without it they are
    unpriced. Entries under ``providers.<provider_id>.models`` take precedence
    over the model-only ``models`` entries (see :func:`_lookup_model`).
    """
    table = load_pricing_table(pricing_table)
    revision = str(table.get("pricing_revision", "custom"))
    total_micros = Decimal(0)
    currencies = set()

    for event in events:
        model = _lookup_model(table, event)
        if model is None:
            return None
        model = _tier_for(model, event.input_tokens)
        currency = str(model.get("currency", table.get("currency", "USD")))
        currencies.add(currency)
        if len(currencies) != 1:
            return None

        input_rate = _rate(model, "input")
        output_rate = _rate(model, "output")
        cache_read_rate = _rate(model, "cache_read")
        cache_write_rate = _rate(model, "cache_write")
        if None in (input_rate, output_rate, cache_read_rate, cache_write_rate):
            return None
        cache_write_1h_rate = _rate(model, "cache_write_1h")
        if event.cache_write_1h_tokens and cache_write_1h_rate is None:
            return None
        uncached_input = event.input_tokens - event.cache_read_tokens - event.cache_write_tokens
        if uncached_input < 0:
            return None
        total_micros += (
            Decimal(uncached_input) * input_rate
            + Decimal(event.output_tokens) * output_rate
            + Decimal(event.cache_read_tokens) * cache_read_rate
            + Decimal(event.cache_write_tokens - event.cache_write_1h_tokens) * cache_write_rate
            + Decimal(event.cache_write_1h_tokens) * (cache_write_1h_rate or Decimal(0))
        ) * _MICROS_PER_MILLION_TOKENS

    return CostEstimate(
        estimated_cost_micros=int(total_micros.quantize(Decimal("1"), rounding=ROUND_HALF_UP)),
        currency=next(iter(currencies), str(table.get("currency", "USD"))),
        pricing_revision=revision,
    )


def summarize_usage(
    ledger: UsageLedger,
    *,
    final: bool,
    pricing_table: Optional[Mapping[str, Any]] = None,
) -> Tuple[Dict[str, Any], Optional[CostEstimate]]:
    """Client-facing ``usage`` summary for a turn plus its cost estimate."""
    estimate = None if ledger.incomplete else estimate_cost(ledger.events, pricing_table)
    summary: Dict[str, Any] = {
        **ledger.summary(),
        "by_purpose": ledger.purpose_summary(),
        "estimated_cost": estimate.estimated_cost if estimate else None,
        "currency": estimate.currency if estimate else None,
        "final": final,
    }
    context = ledger.context_fill()
    if context is not None:
        summary["context"] = context
    return summary, estimate


def _is_openai_compatible(provider_id: str) -> bool:
    return any(config.id == provider_id and config.type == "openai_compatible" for config in active_provider_configs())


def _lookup_model(table: Mapping[str, Any], event: UsageEvent) -> Optional[Mapping[str, Any]]:
    """The provider-scoped entry (``providers.<id>.models``), else the model-only entry; keys are ``family:model_id``.

    ``openai_compatible`` providers are never priced: a gateway's model id says nothing about what it costs, even
    when it matches a packaged one.
    """
    if _is_openai_compatible(event.provider_id):
        return None
    model_id = event.model_id.removeprefix(f"{event.provider_id}:")
    providers = table.get("providers")
    provider_table = providers.get(event.provider_id) if isinstance(providers, Mapping) else None
    provider_models = provider_table.get("models") if isinstance(provider_table, Mapping) else None
    for models in (provider_models, table.get("models")):
        if isinstance(models, Mapping):
            model = _lookup_in(models, event.model_family, model_id)
            if model is not None:
                return model
    return None


def _lookup_in(models: Mapping[str, Any], model_family: str, model_id: str) -> Optional[Mapping[str, Any]]:
    """Exact ``family:model_id`` entry, else the entry for the id without its region prefix."""
    model = models.get(f"{model_family}:{model_id}")
    if model is None:
        region_prefix, _ = split_model_id(model_id)
        if region_prefix is not None:
            model = models.get(f"{model_family}:{model_id[len(region_prefix) + 1:]}")
    return model if isinstance(model, Mapping) else None


def _tier_for(model: Mapping[str, Any], input_tokens: int) -> Mapping[str, Any]:
    """The model's ``long_context`` rates when the call's whole prompt (cached tokens included) exceeds
    its ``above_input_tokens``; each call is tiered on its own."""
    tier = model.get("long_context")
    threshold = tier.get("above_input_tokens") if isinstance(tier, Mapping) else None
    if not isinstance(threshold, int) or input_tokens <= threshold:
        return model
    return {**model, **tier}


def _rate(model: Mapping[str, Any], category: str) -> Optional[Decimal]:
    value = model.get(f"{category}_per_million")
    if value is None:
        return None
    try:
        result = Decimal(str(value))
    except Exception:
        return None
    return result if result >= 0 else None

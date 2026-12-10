"""The Bedrock model profile table shipped with langchain-aws.

Part of the Bedrock adapter and the only module that imports
``langchain_aws.data._profiles``. Everything else reads model metadata through
the provider's catalog (:meth:`~autolangchat.providers.base.ModelProvider.get_profile`).
"""

from __future__ import annotations

from typing import Any

from ..exceptions import ConfigurationError

try:
    from langchain_aws.data._profiles import _PROFILES
except ImportError as exc:  # pragma: no cover - langchain-aws is a required dependency
    # Without profiles Bedrock model ids can't be validated and silently accepting any id would let a typo through
    # to the first chat turn, so fail at import time instead.
    raise ConfigurationError(
        "langchain-aws is required to validate Bedrock model profiles. Install with: pip install langchain-aws"
    ) from exc

BEDROCK_PROFILES: dict[str, dict[str, Any]] = _PROFILES

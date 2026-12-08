"""Resolve a provider's ``credential_ref`` to a secret.

Supported schemes:

* ``ambient`` -- no static secret; the SDK's own credential chain applies
  (for Bedrock: env vars, shared config, instance/task IAM role).
* ``env:<VAR>`` -- the value of environment variable ``VAR``.

``secret_ref`` (a secrets-manager reference) is planned. Secrets are returned
as :class:`~pydantic.SecretStr` and never appear in error messages.
"""

from __future__ import annotations

import os

from pydantic import SecretStr

from ..exceptions import ConfigurationError

AMBIENT = "ambient"
ENV_PREFIX = "env:"


def resolve_credential(credential_ref: str) -> SecretStr | None:
    """The secret named by ``credential_ref``, or ``None`` for ``ambient``.

    Raises :class:`ConfigurationError` for an unknown scheme or an unset
    variable.
    """
    ref = (credential_ref or "").strip()
    if ref == AMBIENT:
        return None
    if ref.startswith(ENV_PREFIX):
        variable = ref[len(ENV_PREFIX) :].strip()
        if not variable:
            raise ConfigurationError("credential_ref 'env:' needs a variable name, e.g. 'env:OPENAI_API_KEY'")
        value = os.environ.get(variable)
        if not value:
            raise ConfigurationError(f"credential_ref 'env:{variable}' refers to an unset or empty variable")
        return SecretStr(value)
    # The raw value is not echoed: a misconfigured ref may be a pasted secret.
    raise ConfigurationError("Unsupported credential_ref; expected 'ambient' or 'env:<VAR>'")

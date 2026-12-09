"""Resolve a provider's ``credential_ref`` to a secret.

Supported schemes:

* ``ambient`` -- no static secret; the SDK's own credential chain applies
  (for Bedrock: env vars, shared config, instance/task IAM role).
* ``env:<VAR>`` -- the value of environment variable ``VAR``, else its value in
  the ``.env`` file in the working directory (the default file ``ChatConfig``
  reads), so a key kept only in ``.env`` works. The process environment wins.

``secret_ref`` (a secrets-manager reference) is planned. Secrets are returned
as :class:`~pydantic.SecretStr` and never appear in error messages.
"""

from __future__ import annotations

import os

from pydantic import SecretStr

from ..exceptions import ConfigurationError

AMBIENT = "ambient"
ENV_PREFIX = "env:"


def _lookup(variable: str) -> str | None:
    """``variable`` from the process environment, else from the default ``.env`` file."""
    value = os.environ.get(variable)
    if value:
        return value
    from dotenv import dotenv_values

    from ..config import _get_env_file  # deferred: config imports this package

    return dotenv_values(_get_env_file()).get(variable)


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
        value = _lookup(variable)
        if not value:
            raise ConfigurationError(
                f"credential_ref 'env:{variable}' refers to a variable that is unset or empty (checked the environment and the .env file)"
            )
        return SecretStr(value)
    # The raw value is not echoed: a misconfigured ref may be a pasted secret.
    raise ConfigurationError("Unsupported credential_ref; expected 'ambient' or 'env:<VAR>'")

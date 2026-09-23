"""Application settings, read from the process environment through ``pydantic-settings``.

Secrets arrive only as environment variables set by the host companion (AD-14). No ``.env``
file is read here, and nothing in this module ever generates a key.
"""

import re
from typing import Final

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DB_KEY_PATTERN: Final = re.compile(r"[0-9a-fA-F]{64}")


class Settings(BaseSettings):
    """Settings under the ``PROPULSE_`` prefix.

    Attributes:
        db_key: The database key (``PROPULSE_DB_KEY``): 64 hexadecimal characters.
    """

    model_config = SettingsConfigDict(env_prefix="PROPULSE_", frozen=True, extra="ignore")

    db_key: SecretStr

    @field_validator("db_key")
    @classmethod
    def _db_key_is_64_hex(cls, value: SecretStr) -> SecretStr:
        if DB_KEY_PATTERN.fullmatch(value.get_secret_value()) is None:
            raise ValueError("must be 64 hexadecimal characters")
        return value

"""Application settings, read from the process environment through ``pydantic-settings``.

Secrets arrive only as environment variables set by the host companion (AD-14). No ``.env``
file is read here, and nothing in this module ever generates a key. The key is optional: the
app still starts without one, in error mode, to serve the page that explains why. An empty
variable counts as unset, so a copied ``.env.example`` changes nothing.
"""

import re
from pathlib import Path
from typing import Final

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from propulse.config.employers import DEFAULT_EMPLOYERS_PATH
from propulse.domain.scoring import DEFAULT_THRESHOLD, MAX_SCORE

DB_KEY_PATTERN: Final = re.compile(r"[0-9a-fA-F]{64}")
DB_FILE_NAME: Final = "propulse.db"
# The keychain item the companion keeps the key in; companion.keys SERVICE/DB_KEY_ACCOUNT.
DB_KEY_ITEM: Final = "propulse/db-key"
DEFAULT_DATA_DIR: Final = Path("/data")
DEFAULT_CV_SOURCE: Final = DEFAULT_DATA_DIR / "inbox" / "cv.docx"
DEFAULT_OLLAMA_BASE_URL: Final = "http://host.docker.internal:11434"
OLLAMA_BASE_URL_VAR: Final = "OLLAMA_BASE_URL"
DEFAULT_LMSTUDIO_BASE_URL: Final = "http://host.docker.internal:1234"
LMSTUDIO_BASE_URL_VAR: Final = "LMSTUDIO_BASE_URL"


class Settings(BaseSettings):
    """Settings under the ``PROPULSE_`` prefix, plus ``OLLAMA_BASE_URL`` and ``LMSTUDIO_BASE_URL``.

    Attributes:
        db_key: The database key (``PROPULSE_DB_KEY``): 64 hexadecimal characters, or ``None``
            when the companion could not provide one.
        data_dir: The data directory (``PROPULSE_DATA_DIR``), where the host data directory is
            mounted; ``/data`` by default. The database file inside it is ``DB_FILE_NAME``.
        cv_source: Where the master CV is expected (``PROPULSE_CV_SOURCE``), inside the
            container; ``/data/inbox/cv.docx`` by default.
        ollama_base_url: Ollama on the host (``OLLAMA_BASE_URL``, no prefix), for rows whose
            provider is ``ollama``.
        lmstudio_base_url: LM Studio on the host (``LMSTUDIO_BASE_URL``, no prefix), for rows
            whose provider is ``lmstudio``. Only its scheme, host and port are used.
        keychain_status: Why the companion could not provide the key
            (``PROPULSE_KEYCHAIN_STATUS``): ``unavailable``, ``unsafe_backend`` or
            ``key_missing_for_existing_db``; ``None`` when it did not say.
        host_data_dir: The host path mounted at ``data_dir`` (``PROPULSE_HOST_DATA_DIR``),
            used only to show Bruno host paths.
        anthropic_api_key: The optional cloud key (``PROPULSE_ANTHROPIC_API_KEY``), which the
            companion reads from the ``propulse/anthropic-api-key`` keychain item; ``None``
            disables the cloud provider.
        score_threshold: The Score below which an Offer leaves the default list
            (``PROPULSE_SCORE_THRESHOLD``), 0 to 100; 50 by default, until Settings (Epic 5).
        imap_user: The job-alert mailbox's address (``PROPULSE_IMAP_USER``), from the
            ``propulse/imap-user`` keychain item; ``None`` leaves the Watcher unconfigured.
        imap_password: Its Google app password (``PROPULSE_IMAP_PASSWORD``), from the
            ``propulse/imap-password`` keychain item; ``None`` leaves the Watcher unconfigured.
        employers_path: The employer registry (``PROPULSE_EMPLOYERS_PATH``);
            ``config/employers.toml`` at the project root by default, mounted read-only at
            ``/app/config`` in the container. An absent file is an empty registry.
    """

    model_config = SettingsConfigDict(
        env_prefix="PROPULSE_", frozen=True, extra="ignore", env_ignore_empty=True
    )

    db_key: SecretStr | None = None
    data_dir: Path = DEFAULT_DATA_DIR
    cv_source: Path = DEFAULT_CV_SOURCE
    ollama_base_url: str = Field(
        default=DEFAULT_OLLAMA_BASE_URL, validation_alias=AliasChoices(OLLAMA_BASE_URL_VAR)
    )
    lmstudio_base_url: str = Field(
        default=DEFAULT_LMSTUDIO_BASE_URL, validation_alias=AliasChoices(LMSTUDIO_BASE_URL_VAR)
    )
    keychain_status: str | None = None
    host_data_dir: str | None = None
    anthropic_api_key: SecretStr | None = None
    score_threshold: int = Field(default=DEFAULT_THRESHOLD, ge=0, le=MAX_SCORE)
    imap_user: str | None = None
    imap_password: SecretStr | None = None
    employers_path: Path = DEFAULT_EMPLOYERS_PATH

    @field_validator("db_key")
    @classmethod
    def _db_key_is_64_hex(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and DB_KEY_PATTERN.fullmatch(value.get_secret_value()) is None:
            raise ValueError("must be 64 hexadecimal characters")
        return value

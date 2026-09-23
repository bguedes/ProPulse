"""Key custody: get or create the database key in the OS keychain (AD-14, FR-13).

This is the only module in the repository that talks to ``keyring``. It never branches per
operating system: it takes whatever ``keyring.get_keyring()`` resolved and accepts it only when it
is one of the OS keychains on the allowlist (matched by module and class name, so no platform
module is imported). It then reads the key, creating it exactly once when it is absent. There is
no fallback of any kind.

It also reads the optional Anthropic API key, ``propulse/anthropic-api-key``, which Bruno adds
himself: it is never created, and its absence is never an error.
"""

import re
import secrets
from typing import Final

from keyring.backend import KeyringBackend
from keyring.backends import chainer

SERVICE: Final = "propulse"
DB_KEY_ACCOUNT: Final = "db-key"
ANTHROPIC_KEY_ACCOUNT: Final = "anthropic-api-key"
ANTHROPIC_KEY_PREFIX: Final = "sk-ant-"
DB_KEY_BYTES: Final = 32
DB_KEY_PATTERN: Final = re.compile(r"[0-9a-fA-F]{64}")

# The OS keychains allowed to hold the key, as "module.QualifiedName". Tests extend it for their
# in-memory double; nothing else should.
SAFE_BACKENDS: frozenset[str] = frozenset(
    {
        "keyring.backends.Windows.WinVaultKeyring",
        "keyring.backends.macOS.Keyring",
    }
)

_KEYCHAIN_FIX: Final = (
    "make sure the OS keychain is available and unlocked (Windows Credential Manager, or the "
    "macOS login keychain), and remove any PYTHON_KEYRING_BACKEND or keyringrc.cfg override "
    "that selects another backend"
)


class CustodyError(Exception):
    """The key cannot be held safely; the companion must stop before starting Compose.

    Attributes:
        problem: What went wrong, safe to display (never contains a secret).
        remedy: The action that resolves it.
    """

    def __init__(self, problem: str, remedy: str) -> None:
        """Build the error from a displayable problem and its remedy."""
        super().__init__(f"{problem}. Remedy: {remedy}")
        self.problem = problem
        self.remedy = remedy


class UnsafeBackendError(CustodyError):
    """The resolved keyring backend would fail, discard, or write the key to a file."""


class KeychainUnavailableError(CustodyError):
    """The keychain raised an error, or holds a value that is not a database key."""


class KeyMissingForExistingDbError(KeychainUnavailableError):
    """The keychain has no key, but a database exists that only the original key opens."""


def _backend_name(backend: KeyringBackend) -> str:
    kind = type(backend)
    return f"{kind.__module__}.{kind.__qualname__}"


def _is_allowed(backend: KeyringBackend) -> bool:
    return _backend_name(backend) in SAFE_BACKENDS


def ensure_safe_backend(backend: KeyringBackend) -> None:
    """Accept only an allowlisted OS keychain, directly or as every member of a chainer.

    A chainer is refused when it chains nothing, or when any chained backend is not on the
    allowlist, because a chainer may write to whichever backend accepts.

    Args:
        backend: The backend ``keyring.get_keyring()`` resolved.

    Raises:
        UnsafeBackendError: The backend, or one it chains, is not an allowlisted OS keychain.
    """
    if isinstance(backend, chainer.ChainerBackend):
        chained: list[KeyringBackend] = list(backend.backends)
        refused = [item for item in chained if not _is_allowed(item)]
        if not chained or refused:
            names = ", ".join(_backend_name(item) for item in refused) or "no backend"
            raise UnsafeBackendError(
                f"the keyring chains a backend that is not an OS keychain ({names})",
                _KEYCHAIN_FIX,
            )
        return
    if not _is_allowed(backend):
        raise UnsafeBackendError(
            f"the keyring backend {_backend_name(backend)} is not an OS keychain that can hold "
            "the database key safely",
            _KEYCHAIN_FIX,
        )


def _read(backend: KeyringBackend) -> str | None:
    try:
        return backend.get_password(SERVICE, DB_KEY_ACCOUNT)
    except Exception as error:  # any backend failure, e.g. pywintypes.error from CredRead
        raise KeychainUnavailableError(
            f"the keychain could not be read ({type(error).__name__})", _KEYCHAIN_FIX
        ) from error


def _create(backend: KeyringBackend) -> str:
    key = secrets.token_hex(DB_KEY_BYTES)
    try:
        backend.set_password(SERVICE, DB_KEY_ACCOUNT, key)
    except Exception as error:  # any backend failure, e.g. pywintypes.error from CredWrite
        raise KeychainUnavailableError(
            f"the database key could not be stored in the keychain ({type(error).__name__})",
            _KEYCHAIN_FIX,
        ) from error
    if _read(backend) != key:
        raise KeychainUnavailableError(
            "the keychain did not return the database key it was just given", _KEYCHAIN_FIX
        )
    return key


def get_or_create_db_key(backend: KeyringBackend, *, may_create: bool = True) -> str:
    """Return the database key, creating it exactly once when the keychain has none.

    Args:
        backend: The backend ``keyring.get_keyring()`` resolved.
        may_create: ``False`` when a database already exists, so a missing item is an error:
            a new key could never open that database.

    Returns:
        The key: 32 random bytes, hex-encoded (64 characters).

    Raises:
        UnsafeBackendError: The backend is not an allowlisted OS keychain.
        KeychainUnavailableError: The keychain raised an error, or the stored item is not a
            well-formed key. A malformed item is never overwritten, because that would lock
            the existing database for good.
        KeyMissingForExistingDbError: The item is missing and ``may_create`` is ``False``.
    """
    ensure_safe_backend(backend)
    existing = _read(backend)
    if existing is None:
        if not may_create:
            raise KeyMissingForExistingDbError(
                f"the keychain has no {SERVICE}/{DB_KEY_ACCOUNT} item, but a database exists",
                f"restore the original {SERVICE}/{DB_KEY_ACCOUNT} keychain item; ProPulse will "
                "not create a new key over an existing database",
            )
        return _create(backend)
    if DB_KEY_PATTERN.fullmatch(existing) is None:
        raise KeychainUnavailableError(
            f"the keychain item {SERVICE}/{DB_KEY_ACCOUNT} is not a 64-character hex key",
            "restore the original key into that item; ProPulse will not overwrite it, because "
            "the existing database can only be opened with the original key",
        )
    return existing


def read_anthropic_api_key(backend: KeyringBackend) -> str | None:
    """Read the optional cloud key; never create it, and never fail when it is absent.

    Call it only with a backend :func:`ensure_safe_backend` accepted.

    Args:
        backend: The backend ``keyring.get_keyring()`` resolved.

    Returns:
        The key, stripped; ``None`` when the item is absent or blank.

    Raises:
        KeychainUnavailableError: The keychain raised an error while reading the item, or the
            stripped value is not an Anthropic key (no ``sk-ant-`` prefix, or inner
            whitespace); the message never contains the value.
    """
    try:
        value = backend.get_password(SERVICE, ANTHROPIC_KEY_ACCOUNT)
    except Exception as error:  # any backend failure; the key is optional, the caller decides
        raise KeychainUnavailableError(
            f"the keychain item {SERVICE}/{ANTHROPIC_KEY_ACCOUNT} could not be read "
            f"({type(error).__name__})",
            _KEYCHAIN_FIX,
        ) from error
    key = (value or "").strip()
    if not key:
        return None
    if not key.startswith(ANTHROPIC_KEY_PREFIX) or any(char.isspace() for char in key):
        raise KeychainUnavailableError(
            f"the keychain item {SERVICE}/{ANTHROPIC_KEY_ACCOUNT} does not hold an Anthropic API "
            f"key (expected one starting with {ANTHROPIC_KEY_PREFIX}, with no spaces)",
            f"store the key from the Anthropic console in {SERVICE}/{ANTHROPIC_KEY_ACCOUNT}",
        )
    return key

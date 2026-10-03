"""Key custody: get or create the database key in the OS keychain (AD-14, FR-13).

This is the only module in the repository that talks to ``keyring``. It never branches per
operating system: it takes whatever ``keyring.get_keyring()`` resolved and accepts it only when it
is one of the OS keychains on the allowlist (matched by module and class name, so no platform
module is imported). It then reads the key, creating it exactly once when it is absent. There is
no fallback of any kind.

It also reads the optional Anthropic API key, ``propulse/anthropic-api-key``, and the key of each
declared hosted endpoint, ``propulse/llm-key-<endpoint>`` (story 2.12). Bruno stores them himself
with ``companion key set``: they are never created, and their absence is never an error here.
The job-alert mailbox's address and Google app password (story 2.3) are kept the same way, as
``propulse/imap-user`` and ``propulse/imap-password``, stored with ``companion key set imap``.
The Langfuse public and secret keys (story 4.8, ADR-0011), for the opt-in tracing, are kept as
``propulse/langfuse-public-key`` and ``propulse/langfuse-secret-key``, stored with
``companion key set langfuse``.
"""

import contextlib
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


LLM_KEY_ACCOUNT_PREFIX: Final = "llm-key-"
ANTHROPIC_KEY_NAME: Final = "anthropic"
_LLM_KEY_RULE: Final = "an API key is one word: it cannot be blank or contain whitespace"


class LlmKeyRejectedError(Exception):
    """The key typed for ``key set`` breaks a rule; the message names the rule, never the value."""


def llm_key_account(name: str) -> str:
    """The keychain account of a provider key: ``llm-key-<endpoint>``, or Anthropic's own.

    Args:
        name: A ``providers.toml`` endpoint's name, or ``anthropic``.

    Returns:
        ``anthropic-api-key`` for ``anthropic``, which keeps its existing item; otherwise
        ``llm-key-<name>``.
    """
    return ANTHROPIC_KEY_ACCOUNT if name == ANTHROPIC_KEY_NAME else LLM_KEY_ACCOUNT_PREFIX + name


def llm_key_problem(name: str, key: str) -> str | None:
    """Why ``key``, already stripped, cannot be stored for ``name``; ``None`` when it can.

    The answer names the rule only, never the value.
    """
    if not key or any(char.isspace() for char in key):
        return _LLM_KEY_RULE
    if name == ANTHROPIC_KEY_NAME and not key.startswith(ANTHROPIC_KEY_PREFIX):
        return f"an Anthropic API key starts with {ANTHROPIC_KEY_PREFIX}"
    return None


def store_llm_key(backend: KeyringBackend, name: str, key: str) -> None:
    """Store a provider key in the OS keychain, under ``propulse/<llm_key_account(name)>``.

    Args:
        backend: The backend ``keyring.get_keyring()`` resolved.
        name: A declared endpoint's name, or ``anthropic``; the caller checks it is one.
        key: The key as typed; it is stripped before it is checked and stored.

    Raises:
        UnsafeBackendError: The backend is not an allowlisted OS keychain; nothing was written.
        LlmKeyRejectedError: The stripped key is blank, holds whitespace, or is not an
            Anthropic key for ``anthropic``; nothing was written.
        KeychainUnavailableError: The keychain raised an error while writing.
    """
    ensure_safe_backend(backend)
    value = key.strip()
    problem = llm_key_problem(name, value)
    if problem is not None:
        raise LlmKeyRejectedError(problem)
    account = llm_key_account(name)
    try:
        backend.set_password(SERVICE, account, value)
    except Exception as error:  # any backend failure, e.g. pywintypes.error from CredWrite
        raise KeychainUnavailableError(
            f"the key could not be stored in {SERVICE}/{account} ({type(error).__name__})",
            _KEYCHAIN_FIX,
        ) from error


def read_llm_key(backend: KeyringBackend, name: str) -> str | None:
    """Read an endpoint's key for the container; never create it, and never fail when absent.

    Call it only with a backend :func:`ensure_safe_backend` accepted. Anthropic's key is read
    by :func:`read_anthropic_api_key`.

    Args:
        backend: The backend ``keyring.get_keyring()`` resolved.
        name: A declared endpoint's name.

    Returns:
        The key, stripped; ``None`` when the item is absent or blank.

    Raises:
        KeychainUnavailableError: The keychain raised an error while reading the item, or the
            stripped value holds whitespace; the message never contains the value.
    """
    account = llm_key_account(name)
    try:
        value = backend.get_password(SERVICE, account)
    except Exception as error:  # any backend failure; the caller decides
        raise KeychainUnavailableError(
            f"the keychain item {SERVICE}/{account} could not be read ({type(error).__name__})",
            _KEYCHAIN_FIX,
        ) from error
    key = (value or "").strip()
    if not key:
        return None
    if llm_key_problem(name, key) is not None:
        raise KeychainUnavailableError(
            f"the keychain item {SERVICE}/{account} does not hold an API key ({_LLM_KEY_RULE})",
            f"store it again with `uv run python -m companion key set {name}`",
        )
    return key


LLM_KEY_SET: Final = "set"
LLM_KEY_MISSING: Final = "missing"
LLM_KEY_INVALID: Final = "invalid"


def llm_key_state(backend: KeyringBackend, name: str) -> str:
    """Whether the keychain item for ``name`` is ``set``, ``missing`` or ``invalid``.

    ``invalid`` is a stored value the start would refuse (:func:`llm_key_problem`). The value
    never leaves here. Call it only with a backend :func:`ensure_safe_backend` accepted.

    Raises:
        KeychainUnavailableError: The keychain raised an error while reading the item.
    """
    account = llm_key_account(name)
    try:
        value = backend.get_password(SERVICE, account)
    except Exception as error:  # any backend failure; the caller decides
        raise KeychainUnavailableError(
            f"the keychain item {SERVICE}/{account} could not be read ({type(error).__name__})",
            _KEYCHAIN_FIX,
        ) from error
    key = (value or "").strip()
    if not key:
        return LLM_KEY_MISSING
    return LLM_KEY_INVALID if llm_key_problem(name, key) is not None else LLM_KEY_SET


IMAP_KEY_NAME: Final = "imap"
IMAP_USER_ACCOUNT: Final = "imap-user"
IMAP_PASSWORD_ACCOUNT: Final = "imap-password"
_IMAP_ADDRESS: Final = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
_IMAP_ADDRESS_RULE: Final = "the mailbox address must be one e-mail address, such as you@gmail.com"
_IMAP_PASSWORD_RULE: Final = "the app password cannot be blank"
_IMAP_FIX: Final = "store them again with `uv run python -m companion key set imap`"


class ImapCredentialsRejectedError(LlmKeyRejectedError):
    """The address or app password typed for ``key set imap`` breaks a rule; no value is named."""


def normalise_app_password(password: str) -> str:
    """The app password without whitespace: Google shows it in groups of four letters."""
    return "".join(password.split())


def imap_problem(user: str, password: str) -> str | None:
    """Why the stripped ``user`` and normalised ``password`` cannot be stored; ``None`` if they can.

    The answer names the rule only, never a value.
    """
    if _IMAP_ADDRESS.fullmatch(user) is None:
        return _IMAP_ADDRESS_RULE
    if not password:
        return _IMAP_PASSWORD_RULE
    return None


def store_imap_credentials(backend: KeyringBackend, user: str, password: str) -> None:
    """Store the mailbox address and app password under ``propulse/imap-user`` and ``-password``.

    Args:
        backend: The backend ``keyring.get_keyring()`` resolved.
        user: The Gmail address as typed; it is stripped.
        password: The Google app password as typed; its whitespace is removed.

    Raises:
        UnsafeBackendError: The backend is not an allowlisted OS keychain; nothing was written.
        ImapCredentialsRejectedError: A value breaks a rule; nothing was written.
        KeychainUnavailableError: The keychain raised an error while writing.
    """
    ensure_safe_backend(backend)
    address = user.strip()
    secret = normalise_app_password(password)
    problem = imap_problem(address, secret)
    if problem is not None:
        raise ImapCredentialsRejectedError(problem)
    previous = _raw_imap_items(backend)
    written: list[str] = []
    for account, value in ((IMAP_USER_ACCOUNT, address), (IMAP_PASSWORD_ACCOUNT, secret)):
        try:
            backend.set_password(SERVICE, account, value)
        except Exception as error:  # any backend failure, e.g. pywintypes.error from CredWrite
            _restore(backend, written, previous)
            raise KeychainUnavailableError(
                f"the value could not be stored in {SERVICE}/{account} ({type(error).__name__})",
                _KEYCHAIN_FIX,
            ) from error
        written.append(account)


def _raw_imap_items(backend: KeyringBackend) -> dict[str, str | None]:
    """The stored address and app password as they are, by account.

    Raises:
        KeychainUnavailableError: The keychain raised an error while reading an item.
    """
    return _raw_items(backend, (IMAP_USER_ACCOUNT, IMAP_PASSWORD_ACCOUNT))


def _raw_items(backend: KeyringBackend, accounts: tuple[str, ...]) -> dict[str, str | None]:
    """The stored values of ``accounts`` as they are, by account.

    Raises:
        KeychainUnavailableError: The keychain raised an error while reading an item.
    """
    values: dict[str, str | None] = {}
    for account in accounts:
        try:
            values[account] = backend.get_password(SERVICE, account)
        except Exception as error:  # any backend failure; nothing was written yet
            raise KeychainUnavailableError(
                f"the keychain item {SERVICE}/{account} could not be read ({type(error).__name__})",
                _KEYCHAIN_FIX,
            ) from error
    return values


def _restore(backend: KeyringBackend, accounts: list[str], previous: dict[str, str | None]) -> None:
    """Put back what ``accounts`` held before, so the pair is never half new; best effort."""
    for account in accounts:
        before = previous.get(account)
        with contextlib.suppress(Exception):  # the write that failed is the one reported
            if before is None:
                backend.delete_password(SERVICE, account)
            else:
                backend.set_password(SERVICE, account, before)


def _read_imap_items(backend: KeyringBackend) -> tuple[str, str]:
    """The stored address and app password, normalised; empty strings when absent."""
    values = _raw_imap_items(backend)
    user = values[IMAP_USER_ACCOUNT] or ""
    return user.strip(), normalise_app_password(values[IMAP_PASSWORD_ACCOUNT] or "")


def read_imap_credentials(backend: KeyringBackend) -> tuple[str, str] | None:
    """Read the mailbox address and app password; never fail when they are absent.

    Call it only with a backend :func:`ensure_safe_backend` accepted.

    Returns:
        ``(address, app password)``; ``None`` when either item is absent or blank.

    Raises:
        KeychainUnavailableError: The keychain raised an error, or a stored value breaks a
            rule; the message never contains a value.
    """
    user, password = _read_imap_items(backend)
    if not user or not password:
        return None
    if imap_problem(user, password) is not None:
        raise KeychainUnavailableError(
            f"the keychain items {SERVICE}/{IMAP_USER_ACCOUNT} and {IMAP_PASSWORD_ACCOUNT} do not "
            "hold a mailbox address and app password",
            _IMAP_FIX,
        )
    return user, password


def imap_state(backend: KeyringBackend) -> str:
    """Whether the mailbox credentials are ``set``, ``missing`` or ``invalid``; no value leaves.

    Raises:
        KeychainUnavailableError: The keychain raised an error while reading an item.
    """
    user, password = _read_imap_items(backend)
    if not user or not password:
        return LLM_KEY_MISSING
    return LLM_KEY_INVALID if imap_problem(user, password) is not None else LLM_KEY_SET


LANGFUSE_KEY_NAME: Final = "langfuse"
LANGFUSE_PUBLIC_ACCOUNT: Final = "langfuse-public-key"
LANGFUSE_SECRET_ACCOUNT: Final = "langfuse-secret-key"
LANGFUSE_PUBLIC_PREFIX: Final = "pk-lf-"
LANGFUSE_SECRET_PREFIX: Final = "sk-lf-"
_LANGFUSE_ACCOUNTS: Final = (LANGFUSE_PUBLIC_ACCOUNT, LANGFUSE_SECRET_ACCOUNT)
_LANGFUSE_RULE: Final = (
    f"a Langfuse key is one word: the public key starts with {LANGFUSE_PUBLIC_PREFIX} and the "
    f"secret key with {LANGFUSE_SECRET_PREFIX}"
)
_LANGFUSE_FIX: Final = "store them again with `uv run python -m companion key set langfuse`"


class LangfuseKeysRejectedError(LlmKeyRejectedError):
    """The keys typed for ``key set langfuse`` break a rule; no value is named."""


def langfuse_problem(public_key: str, secret_key: str) -> str | None:
    """Why the stripped keys cannot be stored; ``None`` when they can. Names the rule only."""
    for key, prefix in (
        (public_key, LANGFUSE_PUBLIC_PREFIX),
        (secret_key, LANGFUSE_SECRET_PREFIX),
    ):
        if not key.startswith(prefix) or len(key) == len(prefix):
            return _LANGFUSE_RULE
        if any(char.isspace() for char in key):
            return _LANGFUSE_RULE
    return None


def store_langfuse_keys(backend: KeyringBackend, public_key: str, secret_key: str) -> None:
    """Store the Langfuse keys under ``propulse/langfuse-public-key`` and ``-secret-key``.

    The pair is written whole or not at all: a failed second write puts the first item back.

    Args:
        backend: The backend ``keyring.get_keyring()`` resolved.
        public_key: The public key as typed; it is stripped.
        secret_key: The secret key as typed; it is stripped.

    Raises:
        UnsafeBackendError: The backend is not an allowlisted OS keychain; nothing was written.
        LangfuseKeysRejectedError: A key breaks a rule; nothing was written.
        KeychainUnavailableError: The keychain raised an error while reading or writing.
    """
    ensure_safe_backend(backend)
    values = (public_key.strip(), secret_key.strip())
    problem = langfuse_problem(*values)
    if problem is not None:
        raise LangfuseKeysRejectedError(problem)
    previous = _raw_items(backend, _LANGFUSE_ACCOUNTS)
    written: list[str] = []
    for account, value in zip(_LANGFUSE_ACCOUNTS, values, strict=True):
        try:
            backend.set_password(SERVICE, account, value)
        except Exception as error:  # any backend failure, e.g. pywintypes.error from CredWrite
            _restore(backend, written, previous)
            raise KeychainUnavailableError(
                f"the key could not be stored in {SERVICE}/{account} ({type(error).__name__})",
                _KEYCHAIN_FIX,
            ) from error
        written.append(account)


def _read_langfuse_items(backend: KeyringBackend) -> tuple[str, str]:
    """The stored public and secret keys, stripped; empty strings when absent."""
    values = _raw_items(backend, _LANGFUSE_ACCOUNTS)
    public, secret = ((values[account] or "").strip() for account in _LANGFUSE_ACCOUNTS)
    return public, secret


def read_langfuse_keys(backend: KeyringBackend) -> tuple[str, str] | None:
    """Read the Langfuse public and secret keys; never fail when they are absent.

    Call it only with a backend :func:`ensure_safe_backend` accepted.

    Returns:
        ``(public key, secret key)``; ``None`` when either item is absent or blank.

    Raises:
        KeychainUnavailableError: The keychain raised an error, or a stored value breaks a
            rule; the message never contains a value.
    """
    public, secret = _read_langfuse_items(backend)
    if not public or not secret:
        return None
    if langfuse_problem(public, secret) is not None:
        raise KeychainUnavailableError(
            f"the keychain items {SERVICE}/{LANGFUSE_PUBLIC_ACCOUNT} and "
            f"{LANGFUSE_SECRET_ACCOUNT} do not hold Langfuse keys",
            _LANGFUSE_FIX,
        )
    return public, secret


def langfuse_state(backend: KeyringBackend) -> str:
    """Whether the Langfuse keys are ``set``, ``missing`` or ``invalid``; no value leaves.

    Raises:
        KeychainUnavailableError: The keychain raised an error while reading an item.
    """
    public, secret = _read_langfuse_items(backend)
    if not public or not secret:
        return LLM_KEY_MISSING
    return LLM_KEY_INVALID if langfuse_problem(public, secret) is not None else LLM_KEY_SET

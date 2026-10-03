"""``key set <endpoint>`` and ``key list``: provider keys in the OS keychain (story 2.12, AD-14).

Handled by the companion itself, on the host; nothing is passed to the container. A name is a
``providers.toml`` endpoint (read with :func:`propulse.config.providers.load_endpoints`) or
``anthropic``. ``key set`` reads the key with :func:`getpass.getpass`, so it is never echoed
and never an argument; it is stored under ``propulse/llm-key-<endpoint>`` (Anthropic keeps
``propulse/anthropic-api-key``). ``key list`` says, for each name, whether a key is
``set``, ``missing`` or ``invalid`` (stored, but refused at start); it never shows a value.
No message carries a key.

``key set imap`` (story 2.3) asks for the job-alert mailbox's Gmail address, echoed, then for
its Google app password with :func:`getpass.getpass`; they are stored under
``propulse/imap-user`` and ``propulse/imap-password``. ``key list`` shows ``imap`` too.

``key set langfuse`` (story 4.8, ADR-0011) asks for the Langfuse public key, then the secret
key, both with :func:`getpass.getpass`; they are stored under ``propulse/langfuse-public-key``
and ``propulse/langfuse-secret-key``, for the opt-in tracing. ``key list`` shows ``langfuse``.
"""

import argparse
import getpass
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Final

import keyring
from keyring.backend import KeyringBackend

from companion import console
from companion.keys import (
    ANTHROPIC_KEY_NAME,
    IMAP_KEY_NAME,
    LANGFUSE_KEY_NAME,
    CustodyError,
    LlmKeyRejectedError,
    ensure_safe_backend,
    imap_state,
    langfuse_state,
    llm_key_state,
    store_imap_credentials,
    store_langfuse_keys,
    store_llm_key,
)
from propulse.api.cli_help import FORMATTER, HOST_COMMAND, examples
from propulse.config.providers import (
    DEFAULT_PROVIDERS_PATH,
    ModelConfigError,
    load_endpoints,
)

KEY_COMMAND: Final = "key"
SET: Final = "set"
LIST: Final = "list"
EXIT_OK: Final = 0
EXIT_FAILURE: Final = 1
EXIT_USAGE: Final = 2
PROMPT: Final = "API key for {name} (input hidden): "
STORED: Final = "key stored for {name}"
IMAP_USER_PROMPT: Final = "Gmail address of the job-alert mailbox: "
IMAP_PASSWORD_PROMPT: Final = "Google app password for it (input hidden): "
IMAP_STORED: Final = "mailbox address and app password stored for imap"
LANGFUSE_PUBLIC_PROMPT: Final = "Langfuse public key, pk-lf-... (input hidden): "
LANGFUSE_SECRET_PROMPT: Final = "Langfuse secret key, sk-lf-... (input hidden): "
LANGFUSE_STORED: Final = "public and secret keys stored for langfuse"

type BackendFactory = Callable[[], KeyringBackend]
type ReadSecret = Callable[[str], str]
type ReadLine = Callable[[str], str]

_LOAD_FIX: Final = (
    "make sure Windows Credential Manager or the macOS login keychain is available, and remove "
    "any PYTHON_KEYRING_BACKEND or keyringrc.cfg override"
)


def parser() -> argparse.ArgumentParser:
    """The ``key`` command line; ``help key`` prints its help too."""
    command = argparse.ArgumentParser(
        prog=f"{HOST_COMMAND} {KEY_COMMAND}",
        description=(
            "Store a hosted provider's API key, the job-alert mailbox's credentials, or the "
            "Langfuse keys for tracing, in the OS keychain, or list which are set. It runs on "
            "the host; the app need not run."
        ),
        epilog=examples("key list", "key set anthropic", "key set imap", "key set langfuse"),
        formatter_class=FORMATTER,
    )
    actions = command.add_subparsers(dest="action", required=True, metavar="ACTION")
    store = actions.add_parser(
        SET,
        help="store a key; it is read without echo, never as an argument",
        description=(
            "Store the key of one endpoint: a providers.toml endpoint, anthropic, imap (the "
            "mailbox's Gmail address, then its Google app password), or langfuse (the public "
            "key, then the secret key, for tracing). A secret is typed at a hidden prompt, "
            "never passed as an argument."
        ),
        epilog=examples("key set anthropic", "key set imap", "key set langfuse"),
        formatter_class=FORMATTER,
    )
    store.add_argument("endpoint", help="a providers.toml endpoint, anthropic, imap or langfuse")
    actions.add_parser(
        LIST,
        help="say, for each endpoint, anthropic, imap and langfuse, whether a key is set",
        description="Say, for each endpoint, whether its key is set, missing or invalid.",
        epilog=examples("key list"),
        formatter_class=FORMATTER,
    )
    return command


def _names(providers_path: Path) -> tuple[str, ...] | None:
    """The declared endpoints, ``anthropic``, ``imap``, ``langfuse``; ``None`` after a failure."""
    try:
        declared = load_endpoints(providers_path).endpoints
    except ModelConfigError as error:  # it names the entry and the fix, never a key
        console.say(f"propulse companion: {error}")
        return None
    fixed = (ANTHROPIC_KEY_NAME, IMAP_KEY_NAME, LANGFUSE_KEY_NAME)
    return tuple(dict.fromkeys((*declared, *fixed)))  # each once


def _safe_backend(backend_factory: BackendFactory) -> KeyringBackend | None:
    """Resolve the backend and prove it is an OS keychain; ``None`` after its remedy."""
    try:
        backend = backend_factory()
    except Exception as error:  # a bad PYTHON_KEYRING_BACKEND raises almost anything
        console.remedy(f"the OS keychain could not be loaded ({type(error).__name__})", _LOAD_FIX)
        return None
    try:
        ensure_safe_backend(backend)
    except CustodyError as error:
        console.remedy(error.problem, error.remedy)
        return None
    return backend


def _set_imap(backend: KeyringBackend, read_secret: ReadSecret, read_line: ReadLine) -> int:
    """Ask for the mailbox address (echoed) and app password (hidden), then store both."""
    try:
        user = read_line(IMAP_USER_PROMPT)
        password = read_secret(IMAP_PASSWORD_PROMPT)
    except (EOFError, KeyboardInterrupt):
        console.say("propulse companion: nothing was read; nothing was stored")
        return EXIT_FAILURE
    try:
        store_imap_credentials(backend, user, password)
    except LlmKeyRejectedError as error:  # ImapCredentialsRejectedError: names the rule only
        console.say(f"propulse companion: nothing was stored: {error}")
        return EXIT_USAGE
    except CustodyError as error:
        console.remedy(error.problem, error.remedy)
        return EXIT_FAILURE
    console.say(IMAP_STORED)
    return EXIT_OK


def _set_langfuse(backend: KeyringBackend, read_secret: ReadSecret) -> int:
    """Ask for the Langfuse public key, then the secret key, both hidden; then store both."""
    try:
        public_key = read_secret(LANGFUSE_PUBLIC_PROMPT)
        secret_key = read_secret(LANGFUSE_SECRET_PROMPT)
    except (EOFError, KeyboardInterrupt):
        console.say("propulse companion: nothing was read; nothing was stored")
        return EXIT_FAILURE
    try:
        store_langfuse_keys(backend, public_key, secret_key)
    except LlmKeyRejectedError as error:  # LangfuseKeysRejectedError: names the rule only
        console.say(f"propulse companion: nothing was stored: {error}")
        return EXIT_USAGE
    except CustodyError as error:
        console.remedy(error.problem, error.remedy)
        return EXIT_FAILURE
    console.say(LANGFUSE_STORED)
    return EXIT_OK


def key_set(
    name: str,
    *,
    backend_factory: BackendFactory = keyring.get_keyring,
    read_secret: ReadSecret = getpass.getpass,
    read_line: ReadLine = input,
    providers_path: Path = DEFAULT_PROVIDERS_PATH,
) -> int:
    """Store the key for ``name``, read without echo; for ``imap``, the address then the password.

    Args:
        name: A declared endpoint's name, ``anthropic``, ``imap`` or ``langfuse``.
        backend_factory: Resolves the keyring backend; ``keyring.get_keyring`` by default.
        read_secret: Reads the key after a prompt, without echo; ``getpass.getpass`` by default.
        read_line: Reads the mailbox address after a prompt, echoed; ``input`` by default.
        providers_path: The endpoints file; the shipped ``providers.toml`` by default.

    Returns:
        0 once stored; 2 when ``name`` is not declared or the key breaks a rule; 1 when the
        endpoints file is invalid, the keychain is unsafe or unusable, or input ended.
    """
    names = _names(providers_path)
    if names is None:
        return EXIT_FAILURE
    if name not in names:
        console.say(
            f"propulse companion: {name!r} is not a declared endpoint; declared: {', '.join(names)}"
        )
        return EXIT_USAGE
    backend = _safe_backend(backend_factory)
    if backend is None:
        return EXIT_FAILURE
    if name == IMAP_KEY_NAME:
        return _set_imap(backend, read_secret, read_line)
    if name == LANGFUSE_KEY_NAME:
        return _set_langfuse(backend, read_secret)
    try:
        key = read_secret(PROMPT.format(name=name))
    except (EOFError, KeyboardInterrupt):
        console.say("propulse companion: no key was read; nothing was stored")
        return EXIT_FAILURE
    try:
        store_llm_key(backend, name, key)
    except LlmKeyRejectedError as error:
        console.say(f"propulse companion: nothing was stored: {error}")
        return EXIT_USAGE
    except CustodyError as error:
        console.remedy(error.problem, error.remedy)
        return EXIT_FAILURE
    console.say(STORED.format(name=name))
    return EXIT_OK


def key_list(
    *,
    backend_factory: BackendFactory = keyring.get_keyring,
    providers_path: Path = DEFAULT_PROVIDERS_PATH,
) -> int:
    """Say, for each endpoint, ``anthropic`` and ``imap``, whether its key is set, missing, invalid.

    Returns:
        0 once listed; 1 when the endpoints file is invalid or the keychain is unsafe or
        cannot be read.
    """
    names = _names(providers_path)
    if names is None:
        return EXIT_FAILURE
    backend = _safe_backend(backend_factory)
    if backend is None:
        return EXIT_FAILURE
    width = max(len(name) for name in names)
    for name in names:
        try:
            state = _state(backend, name)
        except CustodyError as error:
            console.remedy(error.problem, error.remedy)
            return EXIT_FAILURE
        console.say(f"{name.ljust(width)}  {state}")
    return EXIT_OK


def _state(backend: KeyringBackend, name: str) -> str:
    """The state of ``name``'s keychain items: ``set``, ``missing`` or ``invalid``."""
    if name == IMAP_KEY_NAME:
        return imap_state(backend)
    if name == LANGFUSE_KEY_NAME:
        return langfuse_state(backend)
    return llm_key_state(backend, name)


def key(
    args: Sequence[str],
    *,
    backend_factory: BackendFactory = keyring.get_keyring,
    read_secret: ReadSecret = getpass.getpass,
    read_line: ReadLine = input,
    providers_path: Path = DEFAULT_PROVIDERS_PATH,
) -> int:
    """Run ``key set <endpoint>`` (``key set imap`` included) or ``key list``.

    Args:
        args: The arguments after ``key``.
        backend_factory: Resolves the keyring backend.
        read_secret: Reads the key without echo, for ``set``.
        read_line: Reads the mailbox address, echoed, for ``set imap``.
        providers_path: The endpoints file.

    Returns:
        As :func:`key_set` or :func:`key_list`.

    Raises:
        SystemExit: The arguments are invalid (code 2), or ``--help`` was asked (code 0).
    """
    parsed = parser().parse_args(list(args))
    if parsed.action == SET:
        return key_set(
            parsed.endpoint,
            backend_factory=backend_factory,
            read_secret=read_secret,
            read_line=read_line,
            providers_path=providers_path,
        )
    return key_list(backend_factory=backend_factory, providers_path=providers_path)

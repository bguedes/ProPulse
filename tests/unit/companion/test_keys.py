"""Key custody: create once, reuse, and refuse every unsafe or failing keychain."""

import re
from collections.abc import Callable

import pytest
from keyring.backend import KeyringBackend
from keyring.backends import Windows, chainer, fail, macOS, null
from keyring.errors import KeyringError, PasswordSetError
from keyring_double import MemoryKeyring

from companion import keys
from companion.keys import (
    DB_KEY_ACCOUNT,
    SERVICE,
    KeychainUnavailableError,
    UnsafeBackendError,
    ensure_safe_backend,
    get_or_create_db_key,
)
from propulse.config import settings

HEX_64 = re.compile(r"[0-9a-f]{64}")


class PlaintextKeyring(KeyringBackend):
    """Stands in for ``keyrings.alt.file.PlaintextKeyring`` without installing it."""

    priority = 1  # type: ignore[assignment]

    def get_password(self, service: str, username: str) -> str | None:
        return None

    def set_password(self, service: str, username: str, password: str) -> None:
        raise AssertionError("a plaintext backend must never receive the key")

    def delete_password(self, service: str, username: str) -> None:
        return None


class AltFileKeyring(PlaintextKeyring):
    """Any backend living in ``keyrings.alt.file`` is file-borne, whatever its name."""


AltFileKeyring.__module__ = "keyrings.alt.file"
AltFileKeyring.__qualname__ = "EncryptedKeyring"


class RegistryKeyring(PlaintextKeyring):
    """Stands in for ``keyrings.alt.Windows.RegistryKeyring``: neither fail, null nor file."""


RegistryKeyring.__module__ = "keyrings.alt.Windows"


class PyWinTypesError(Exception):
    """Stands in for ``pywintypes.error``, which is not a ``KeyringError``."""


class ReadErrorKeyring(KeyringBackend):
    priority = 1  # type: ignore[assignment]

    def get_password(self, service: str, username: str) -> str | None:
        raise KeyringError("locked")

    def set_password(self, service: str, username: str, password: str) -> None:
        raise AssertionError("must not write after a read error")

    def delete_password(self, service: str, username: str) -> None:
        return None


class WriteErrorKeyring(KeyringBackend):
    priority = 1  # type: ignore[assignment]

    def get_password(self, service: str, username: str) -> str | None:
        return None

    def set_password(self, service: str, username: str, password: str) -> None:
        raise PasswordSetError("denied")

    def delete_password(self, service: str, username: str) -> None:
        return None


class DroppingKeyring(WriteErrorKeyring):
    """Accepts a write and silently loses it."""

    def set_password(self, service: str, username: str, password: str) -> None:
        return None


class WinReadErrorKeyring(WriteErrorKeyring):
    def get_password(self, service: str, username: str) -> str | None:
        raise PyWinTypesError(1312, "CredRead", "secret-detail")


class WinWriteErrorKeyring(WriteErrorKeyring):
    def set_password(self, service: str, username: str, password: str) -> None:
        raise PyWinTypesError(5, "CredWrite", password)


ERROR_DOUBLES = (
    ReadErrorKeyring,
    WriteErrorKeyring,
    DroppingKeyring,
    WinReadErrorKeyring,
    WinWriteErrorKeyring,
)


@pytest.fixture(autouse=True)
def allow_error_doubles(allow_backend: Callable[[type[KeyringBackend]], None]) -> None:
    for kind in ERROR_DOUBLES:
        allow_backend(kind)


def test_first_start_creates_exactly_one_hex_key(memory_keyring: MemoryKeyring) -> None:
    key = get_or_create_db_key(memory_keyring)

    assert HEX_64.fullmatch(key)
    assert memory_keyring.items == {(SERVICE, DB_KEY_ACCOUNT): key}
    assert memory_keyring.writes == 1


def test_later_start_reuses_the_existing_key(memory_keyring: MemoryKeyring) -> None:
    first = get_or_create_db_key(memory_keyring)
    second = get_or_create_db_key(memory_keyring)

    assert second == first
    assert len(memory_keyring.items) == 1
    assert memory_keyring.writes == 1


def test_uppercase_hex_key_is_reused(memory_keyring: MemoryKeyring) -> None:
    memory_keyring.items[(SERVICE, DB_KEY_ACCOUNT)] = "AB" * 32

    assert get_or_create_db_key(memory_keyring) == "AB" * 32


@pytest.mark.parametrize(
    "backend",
    [fail.Keyring(), null.Keyring(), PlaintextKeyring(), AltFileKeyring(), RegistryKeyring()],
    ids=["fail", "null", "plaintext", "keyrings-alt-file", "not-allowlisted"],
)
def test_unsafe_backend_is_refused_with_a_remedy(backend: KeyringBackend) -> None:
    with pytest.raises(UnsafeBackendError) as raised:
        get_or_create_db_key(backend)

    assert raised.value.remedy
    assert "PYTHON_KEYRING_BACKEND" in raised.value.remedy


def test_chainer_with_an_unsafe_member_is_refused(
    monkeypatch: pytest.MonkeyPatch, memory_keyring: MemoryKeyring
) -> None:
    monkeypatch.setattr(
        chainer.ChainerBackend, "backends", [memory_keyring, PlaintextKeyring()], raising=False
    )

    with pytest.raises(UnsafeBackendError, match="PlaintextKeyring"):
        ensure_safe_backend(chainer.ChainerBackend())


def test_empty_chainer_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chainer.ChainerBackend, "backends", [], raising=False)

    with pytest.raises(UnsafeBackendError, match="no backend"):
        ensure_safe_backend(chainer.ChainerBackend())


def test_chainer_of_safe_backends_is_accepted(
    monkeypatch: pytest.MonkeyPatch, memory_keyring: MemoryKeyring
) -> None:
    monkeypatch.setattr(chainer.ChainerBackend, "backends", [memory_keyring], raising=False)

    ensure_safe_backend(chainer.ChainerBackend())


def test_non_allowlisted_backend_is_refused_by_name() -> None:
    with pytest.raises(UnsafeBackendError, match=r"keyrings\.alt\.Windows\.RegistryKeyring"):
        ensure_safe_backend(RegistryKeyring())


@pytest.mark.parametrize(
    ("module", "qualname"),
    [("keyring.backends.Windows", "WinVaultKeyring"), ("keyring.backends.macOS", "Keyring")],
)
def test_os_keychains_are_allowlisted_by_module_and_name(module: str, qualname: str) -> None:
    kind = type(qualname, (PlaintextKeyring,), {"__module__": module, "__qualname__": qualname})

    ensure_safe_backend(kind())
    assert f"{module}.{qualname}" in keys.SAFE_BACKENDS


def test_the_real_os_keychain_classes_are_allowlisted() -> None:
    for kind in (Windows.WinVaultKeyring, macOS.Keyring):
        assert f"{kind.__module__}.{kind.__qualname__}" in keys.SAFE_BACKENDS


@pytest.mark.parametrize("kind", ERROR_DOUBLES, ids=lambda kind: kind.__name__)
def test_keyring_error_is_refused_with_a_remedy(kind: type[KeyringBackend]) -> None:
    with pytest.raises(KeychainUnavailableError) as raised:
        get_or_create_db_key(kind())

    assert raised.value.remedy
    assert "secret-detail" not in str(raised.value)
    assert "PyWinTypesError" in str(raised.value) or not kind.__name__.startswith("Win")


def test_db_key_item_matches_the_container_side() -> None:
    assert f"{SERVICE}/{DB_KEY_ACCOUNT}" == settings.DB_KEY_ITEM


def test_db_key_pattern_matches_the_container_side() -> None:
    assert keys.DB_KEY_PATTERN.pattern == settings.DB_KEY_PATTERN.pattern
    assert keys.DB_KEY_PATTERN.flags == settings.DB_KEY_PATTERN.flags


def test_malformed_existing_item_is_never_overwritten(memory_keyring: MemoryKeyring) -> None:
    memory_keyring.items[(SERVICE, DB_KEY_ACCOUNT)] = "not-a-key"

    with pytest.raises(KeychainUnavailableError, match="not a 64-character hex key"):
        get_or_create_db_key(memory_keyring)

    assert memory_keyring.items[(SERVICE, DB_KEY_ACCOUNT)] == "not-a-key"
    assert memory_keyring.writes == 0


def test_error_text_never_carries_the_stored_value(memory_keyring: MemoryKeyring) -> None:
    memory_keyring.items[(SERVICE, DB_KEY_ACCOUNT)] = "secret-value-that-is-malformed"

    with pytest.raises(KeychainUnavailableError) as raised:
        get_or_create_db_key(memory_keyring)

    assert "secret-value-that-is-malformed" not in str(raised.value)


# --------------------------------------------------------------------------- optional cloud key


def test_the_cloud_key_is_read_stripped_and_never_created(memory_keyring: MemoryKeyring) -> None:
    assert keys.read_anthropic_api_key(memory_keyring) is None
    assert memory_keyring.writes == 0

    memory_keyring.items[(SERVICE, keys.ANTHROPIC_KEY_ACCOUNT)] = "  sk-ant-x \n"

    assert keys.read_anthropic_api_key(memory_keyring) == "sk-ant-x"
    assert memory_keyring.writes == 0


def test_a_blank_cloud_key_counts_as_absent(memory_keyring: MemoryKeyring) -> None:
    memory_keyring.items[(SERVICE, keys.ANTHROPIC_KEY_ACCOUNT)] = "   "

    assert keys.read_anthropic_api_key(memory_keyring) is None


def test_a_cloud_key_read_error_is_typed_and_names_the_item(
    memory_keyring: MemoryKeyring, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(service: str, username: str) -> str | None:
        raise KeyringError("locked")

    monkeypatch.setattr(memory_keyring, "get_password", broken)

    with pytest.raises(KeychainUnavailableError, match="propulse/anthropic-api-key"):
        keys.read_anthropic_api_key(memory_keyring)


@pytest.mark.parametrize("stored", ["not-a-key", "sk-ant-two words", "sk_ant_x"])
def test_a_cloud_key_that_is_not_an_anthropic_key_is_refused_without_echoing_it(
    memory_keyring: MemoryKeyring, stored: str
) -> None:
    memory_keyring.items[(SERVICE, keys.ANTHROPIC_KEY_ACCOUNT)] = stored

    with pytest.raises(KeychainUnavailableError) as caught:
        keys.read_anthropic_api_key(memory_keyring)

    assert stored not in str(caught.value)
    assert "sk-ant-" in caught.value.problem

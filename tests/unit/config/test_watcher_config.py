"""``watcher.toml``: the shipped file is valid, and every invalid one names the key (exit 5)."""

from pathlib import Path

import pytest

from propulse.config.providers import ModelConfigError
from propulse.config.watcher import (
    DEFAULT_WATCHER_PATH,
    WatcherConfigError,
    load_watcher_config,
)

VALID = """\
host = "imap.gmail.com"
port = 993
folder = "INBOX"
senders = ["jobalerts-noreply@linkedin.com", "jobs-noreply@linkedin.com"]
schedule = ["06:00", "18:00"]
timezone = "Europe/Paris"
first_run_days = 14
"""


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "watcher.toml"
    path.write_text(text, encoding="utf-8")
    return path


def _replace(key: str, value: str) -> str:
    lines = [
        f"{key} = {value}" if line.startswith(f"{key} =") else line for line in VALID.splitlines()
    ]
    return "\n".join(lines) + "\n"


def test_the_shipped_file_holds_the_decided_settings() -> None:
    config = load_watcher_config(DEFAULT_WATCHER_PATH)

    assert config.host == "imap.gmail.com"
    assert config.port == 993
    assert config.folder == "INBOX"
    assert config.senders == ("jobalerts-noreply@linkedin.com", "jobs-noreply@linkedin.com")
    assert config.schedule == ("06:00", "18:00")
    assert config.timezone == "Europe/Paris"
    assert config.first_run_days == 14


def test_the_shipped_file_holds_no_personal_value() -> None:
    text = DEFAULT_WATCHER_PATH.read_text(encoding="utf-8").lower()

    assert 'gmail.com"' not in text.replace("imap.gmail.com", "")
    assert "password =" not in text
    assert "user =" not in text


def test_a_watcher_config_error_exits_like_a_model_config_error() -> None:
    assert issubclass(WatcherConfigError, ModelConfigError)


@pytest.mark.parametrize(
    ("key", "value", "fragment"),
    [
        ("port", "143", "'port' is not valid: must be 993"),
        ("port", '"993"', "'port' is not valid"),
        ("host", '"imap gmail"', "'host' is not valid"),
        ("folder", '"Boîte"', "'folder' is not valid"),
        ("folder", '"IN\tBOX"', "'folder' is not valid"),
        ("senders", "[]", "'senders' is not valid"),
        ("senders", '["Jobs@LinkedIn.com"]', "lowercase e-mail address"),
        ("senders", '["a@linkedin.com", "a@linkedin.com"]', "listed once"),
        ("senders", '["alerts@indeed.com"]', "alerts@indeed.com is not at linkedin.com"),
        ("senders", '["jobs@e.linkedin.com"]', "is not at linkedin.com"),
        ("schedule", '["6:00"]', "HH:MM"),
        ("schedule", '["24:00"]', "HH:MM"),
        ("schedule", '["06:00", "06:00"]', "listed once"),
        ("timezone", '"Mars/Olympus"', "IANA time zone"),
        ("timezone", '"Europe"', "IANA time zone"),  # a zoneinfo directory, not a zone
        ("first_run_days", "0", "'first_run_days' is not valid"),
        ("first_run_days", "31", "'first_run_days' is not valid"),
        ("first_run_days", "true", "'first_run_days' is not valid"),
    ],
)
def test_an_invalid_value_names_its_key(
    tmp_path: Path, key: str, value: str, fragment: str
) -> None:
    with pytest.raises(WatcherConfigError) as raised:
        load_watcher_config(_write(tmp_path, _replace(key, value)))

    assert str(raised.value).startswith("watcher.toml: ")
    assert fragment in str(raised.value)


def test_a_missing_key_is_required(tmp_path: Path) -> None:
    text = "\n".join(line for line in VALID.splitlines() if not line.startswith("folder"))

    with pytest.raises(WatcherConfigError, match="'folder' is required"):
        load_watcher_config(_write(tmp_path, text))


def test_an_unknown_key_is_refused(tmp_path: Path) -> None:
    with pytest.raises(WatcherConfigError, match="unknown key 'user': remove it"):
        load_watcher_config(_write(tmp_path, VALID + 'user = "someone@gmail.com"\n'))


@pytest.mark.parametrize(
    ("content", "fragment"),
    [(b"host = ", "is not valid TOML"), (b'host = "\xff"', "is not UTF-8")],
)
def test_an_unreadable_file_names_the_fix(tmp_path: Path, content: bytes, fragment: str) -> None:
    path = tmp_path / "watcher.toml"
    path.write_bytes(content)

    with pytest.raises(WatcherConfigError, match=fragment):
        load_watcher_config(path)


def test_a_missing_file_names_the_fix(tmp_path: Path) -> None:
    with pytest.raises(WatcherConfigError, match="could not be read"):
        load_watcher_config(tmp_path / "absent.toml")


def test_a_gmail_folder_with_brackets_spaces_and_quotes_is_accepted(tmp_path: Path) -> None:
    for folder in ('"[Gmail]/All Mail"', "'IN\"BOX'"):
        config = load_watcher_config(_write(tmp_path, _replace("folder", folder)))
        assert config.folder in ("[Gmail]/All Mail", 'IN"BOX')

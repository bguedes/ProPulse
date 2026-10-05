"""``careers.toml``: the shipped file holds the decided tunables; an invalid one names the key."""

from fractions import Fraction
from pathlib import Path

import pytest

from propulse.config.careers import (
    DEFAULT_CAREERS_PATH,
    DEFAULT_DENYLIST,
    CareersConfigError,
    load_careers_config,
)
from propulse.config.providers import ModelConfigError
from propulse.domain.clear_match import ClearMatchRule

VALID = """\
max_requests_per_host = 60
min_interval_seconds = 1.0
timeout_seconds = 20
max_body_bytes = 20_000_000
sitemap_ttl_hours = 24
"""


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "careers.toml"
    path.write_text(text, encoding="utf-8")
    return path


def _replace(key: str, value: str) -> str:
    lines = [
        f"{key} = {value}" if line.startswith(f"{key} =") else line for line in VALID.splitlines()
    ]
    return "\n".join(lines) + "\n"


def test_the_shipped_file_holds_the_decided_settings() -> None:
    config = load_careers_config(DEFAULT_CAREERS_PATH)

    assert config.max_requests_per_host == 60
    assert config.min_interval_seconds == 1.0
    assert config.timeout_seconds == 20
    assert config.max_body_bytes == 20_000_000
    assert config.sitemap_ttl_hours == 24
    assert config.max_probe_companies_per_run == 15
    assert config.max_slugs_per_company == 3
    assert config.max_probe_requests_per_host == 40
    assert config.probe_requests_per_host == 40
    assert config.probe_offer_window_days == 60
    assert config.probe_interval_hours == 12
    assert config.max_probe_seconds == 300
    assert config.probe_denylist == DEFAULT_DENYLIST
    assert config.probe_denylist_exact == ("spring", "turing", "talent", "malt")


def test_a_probe_cap_below_two_is_refused_with_its_reason(tmp_path: Path) -> None:
    with pytest.raises(CareersConfigError) as raised:
        load_careers_config(_write(tmp_path, VALID + "max_probe_requests_per_host = 1\n"))

    assert "'max_probe_requests_per_host' is not valid" in str(raised.value)
    assert "robots.txt and the list" in str(raised.value)


def test_a_cross_key_error_names_its_real_key(tmp_path: Path) -> None:
    with pytest.raises(CareersConfigError) as raised:
        load_careers_config(_write(tmp_path, VALID + "max_probe_requests_per_host = 61\n"))

    message = str(raised.value)
    assert message.startswith("careers.toml: key 'max_probe_requests_per_host' is not valid: ")
    assert "must not exceed max_requests_per_host" in message


@pytest.mark.parametrize(
    ("line", "key"),
    [
        ("probe_offer_window_days = 0", "probe_offer_window_days"),
        ("probe_offer_window_days = 366", "probe_offer_window_days"),
        ("probe_interval_hours = 0", "probe_interval_hours"),
        ("max_probe_seconds = 5", "max_probe_seconds"),
        ("max_probe_seconds = 3601", "max_probe_seconds"),
        ('probe_denylist = [""]', "probe_denylist"),
        ("probe_denylist_exact = [1]", "probe_denylist_exact"),
    ],
)
def test_an_invalid_probe_setting_names_its_key(line: str, key: str, tmp_path: Path) -> None:
    with pytest.raises(CareersConfigError, match=f"'{key}' is not valid"):
        load_careers_config(_write(tmp_path, VALID + line + "\n"))


def test_the_probe_caps_default_when_absent_and_the_default_fits_the_host_cap(
    tmp_path: Path,
) -> None:
    config = load_careers_config(_write(tmp_path, _replace("max_requests_per_host", "10")))

    assert config.max_probe_companies_per_run == 15
    assert config.max_slugs_per_company == 3
    assert config.probe_requests_per_host == 10  # never above the per-host cap


def test_a_probe_cap_written_above_the_host_cap_is_refused(tmp_path: Path) -> None:
    text = VALID + "max_probe_requests_per_host = 61\n"

    with pytest.raises(CareersConfigError, match="'max_probe_requests_per_host' is not valid"):
        load_careers_config(_write(tmp_path, text))


@pytest.mark.parametrize(
    ("line", "key"),
    [
        ("max_probe_companies_per_run = -1", "max_probe_companies_per_run"),
        ("max_probe_companies_per_run = 101", "max_probe_companies_per_run"),
        ("max_slugs_per_company = 0", "max_slugs_per_company"),
        ("max_slugs_per_company = 4", "max_slugs_per_company"),
        ("max_probe_requests_per_host = 0", "max_probe_requests_per_host"),
        ('max_probe_requests_per_host = "40"', "max_probe_requests_per_host"),
    ],
)
def test_an_invalid_probe_cap_names_its_key(line: str, key: str, tmp_path: Path) -> None:
    with pytest.raises(CareersConfigError, match=f"'{key}' is not valid"):
        load_careers_config(_write(tmp_path, VALID + line + "\n"))


def test_zero_companies_turns_the_probe_off(tmp_path: Path) -> None:
    config = load_careers_config(_write(tmp_path, VALID + "max_probe_companies_per_run = 0\n"))

    assert config.max_probe_companies_per_run == 0


def test_the_shipped_file_confirms_clear_matches_with_the_decided_thresholds() -> None:
    config = load_careers_config(DEFAULT_CAREERS_PATH)

    assert (config.auto_confirm, config.auto_confirm_similarity, config.auto_confirm_margin) == (
        True,
        0.85,
        0.20,
    )
    assert config.clear_match_rule == ClearMatchRule(Fraction(17, 20), Fraction(1, 5))


def test_a_missing_auto_confirm_key_means_off(tmp_path: Path) -> None:
    config = load_careers_config(_write(tmp_path, VALID))

    assert config.auto_confirm is False
    assert config.clear_match_rule is None


def test_the_thresholds_default_when_absent(tmp_path: Path) -> None:
    config = load_careers_config(_write(tmp_path, VALID + "auto_confirm = true\n"))

    assert config.clear_match_rule == ClearMatchRule(Fraction(85, 100), Fraction(20, 100))


def test_auto_confirm_false_turns_it_off(tmp_path: Path) -> None:
    config = load_careers_config(_write(tmp_path, VALID + "auto_confirm = false\n"))

    assert config.clear_match_rule is None


def test_the_thresholds_are_read_as_written(tmp_path: Path) -> None:
    text = VALID + "auto_confirm = true\nauto_confirm_similarity = 0.7\nauto_confirm_margin = 1\n"

    config = load_careers_config(_write(tmp_path, text))

    assert config.clear_match_rule == ClearMatchRule(Fraction(7, 10), Fraction(1))


@pytest.mark.parametrize(
    ("line", "key"),
    [
        ("auto_confirm_similarity = 0.69", "auto_confirm_similarity"),
        ("auto_confirm_similarity = 1.01", "auto_confirm_similarity"),
        ('auto_confirm_similarity = "0.85"', "auto_confirm_similarity"),
        ("auto_confirm_margin = 0", "auto_confirm_margin"),
        ("auto_confirm_margin = -0.2", "auto_confirm_margin"),
        ("auto_confirm_margin = 1.5", "auto_confirm_margin"),
        ('auto_confirm = "yes"', "auto_confirm"),
        ("auto_confirm = 1", "auto_confirm"),
    ],
)
def test_an_invalid_auto_confirm_setting_names_its_key(line: str, key: str, tmp_path: Path) -> None:
    with pytest.raises(CareersConfigError, match=f"'{key}' is not valid"):
        load_careers_config(_write(tmp_path, VALID + line + "\n"))


def test_the_shipped_file_names_no_host() -> None:
    text = DEFAULT_CAREERS_PATH.read_text(encoding="utf-8")
    keys = {line.split("=")[0].strip() for line in text.splitlines() if "=" in line[:40]}

    assert "https://" not in text
    assert keys == {
        "max_requests_per_host",
        "min_interval_seconds",
        "timeout_seconds",
        "max_body_bytes",
        "sitemap_ttl_hours",
        "max_probe_companies_per_run",
        "max_slugs_per_company",
        "max_probe_requests_per_host",
        "probe_offer_window_days",
        "probe_interval_hours",
        "max_probe_seconds",
        "probe_denylist",
        "probe_denylist_exact",
        "auto_confirm",
        "auto_confirm_similarity",
        "auto_confirm_margin",
    }


def test_a_careers_config_error_exits_like_a_model_config_error() -> None:
    assert issubclass(CareersConfigError, ModelConfigError)


@pytest.mark.parametrize(
    ("key", "value", "fragment"),
    [
        ("max_requests_per_host", "0", "'max_requests_per_host' is not valid"),
        ("max_requests_per_host", '"60"', "'max_requests_per_host' is not valid"),
        ("max_requests_per_host", "60.0", "'max_requests_per_host' is not valid"),
        ("max_requests_per_host", "10001", "'max_requests_per_host' is not valid"),
        ("min_interval_seconds", "0.5", "'min_interval_seconds' is not valid"),
        ("min_interval_seconds", '"1"', "'min_interval_seconds' is not valid"),
        ("min_interval_seconds", "61", "'min_interval_seconds' is not valid"),
        ("timeout_seconds", "0", "'timeout_seconds' is not valid"),
        ("timeout_seconds", "121", "'timeout_seconds' is not valid"),
        ("max_body_bytes", "0", "'max_body_bytes' is not valid"),
        ("max_body_bytes", "100_000_001", "'max_body_bytes' is not valid"),
        ("sitemap_ttl_hours", "0", "'sitemap_ttl_hours' is not valid"),
        ("sitemap_ttl_hours", "169", "'sitemap_ttl_hours' is not valid"),
        ("sitemap_ttl_hours", "true", "'sitemap_ttl_hours' is not valid"),
    ],
)
def test_an_invalid_value_names_its_key(
    key: str, value: str, fragment: str, tmp_path: Path
) -> None:
    with pytest.raises(CareersConfigError) as raised:
        load_careers_config(_write(tmp_path, _replace(key, value)))

    assert fragment in str(raised.value)
    assert str(raised.value).startswith("careers.toml: ")


def test_a_whole_number_interval_is_accepted(tmp_path: Path) -> None:
    config = load_careers_config(_write(tmp_path, _replace("min_interval_seconds", "2")))

    assert config.min_interval_seconds == 2.0


def test_a_missing_key_is_named(tmp_path: Path) -> None:
    text = "\n".join(line for line in VALID.splitlines() if not line.startswith("timeout"))

    with pytest.raises(CareersConfigError, match="'timeout_seconds' is required"):
        load_careers_config(_write(tmp_path, text))


def test_an_unknown_key_is_named(tmp_path: Path) -> None:
    with pytest.raises(CareersConfigError, match="unknown key 'hosts': remove it"):
        load_careers_config(_write(tmp_path, VALID + 'hosts = ["www.linkedin.com"]\n'))


@pytest.mark.parametrize(
    ("content", "fragment"),
    [
        (b"max_requests_per_host = ", "is not valid TOML"),
        (b"max_requests_per_host = 60 # \xff\n", "is not UTF-8"),
    ],
)
def test_an_unreadable_file_is_named(content: bytes, fragment: str, tmp_path: Path) -> None:
    path = tmp_path / "careers.toml"
    path.write_bytes(content)

    with pytest.raises(CareersConfigError, match=fragment):
        load_careers_config(path)


def test_a_missing_file_is_named(tmp_path: Path) -> None:
    with pytest.raises(CareersConfigError, match="could not be read"):
        load_careers_config(tmp_path / "careers.toml")

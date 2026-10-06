"""Story 9.4: overnight generation's settings, validated at load, and the hosted-role pause."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from propulse.composition import auto_hosted_role, auto_settings
from propulse.config.hosted import first_hosted_role
from propulse.config.models import load_model_config
from propulse.config.settings import Settings
from propulse.domain.llm import LlmRole
from tests.unit.config.test_hosted import ACME, CLOUD, _config, _keys


def test_the_defaults_are_on_local_only_70_and_10(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "PROPULSE_AUTO_GENERATE",
        "PROPULSE_AUTO_GENERATE_THRESHOLD",
        "PROPULSE_AUTO_GENERATE_MAX_PER_RUN",
        "PROPULSE_AUTO_GENERATE_HOSTED",
    ):
        monkeypatch.delenv(name, raising=False)

    settings = Settings()

    assert settings.auto_generate is True
    assert settings.auto_generate_threshold == 70
    assert settings.auto_generate_max_per_run == 10
    assert settings.auto_generate_hosted is False


def test_the_variables_are_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PROPULSE_AUTO_GENERATE", "0")
    monkeypatch.setenv("PROPULSE_AUTO_GENERATE_THRESHOLD", "85")
    monkeypatch.setenv("PROPULSE_AUTO_GENERATE_MAX_PER_RUN", "3")
    monkeypatch.setenv("PROPULSE_AUTO_GENERATE_HOSTED", "1")

    settings = Settings()

    assert (
        settings.auto_generate,
        settings.auto_generate_threshold,
        settings.auto_generate_max_per_run,
        settings.auto_generate_hosted,
    ) == (False, 85, 3, True)


def test_an_empty_variable_keeps_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PROPULSE_AUTO_GENERATE_THRESHOLD", "")

    assert Settings().auto_generate_threshold == 70


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("PROPULSE_AUTO_GENERATE_THRESHOLD", "101"),
        ("PROPULSE_AUTO_GENERATE_THRESHOLD", "-1"),
        ("PROPULSE_AUTO_GENERATE_MAX_PER_RUN", "0"),
        ("PROPULSE_AUTO_GENERATE_MAX_PER_RUN", "101"),
        ("PROPULSE_AUTO_GENERATE", "perhaps"),
    ],
)
def test_an_invalid_value_is_refused_at_load(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ValidationError):
        Settings()


def test_the_shipped_routing_is_local_for_every_generation_role() -> None:
    config = load_model_config()

    assert first_hosted_role(config, _keys(config), ensemble=False) is None
    # the Judge's Anthropic fallback is reachable only with its key, and only with the Ensemble
    assert first_hosted_role(config, _keys(config, anthropic="sk-ant-x"), ensemble=False) is None
    assert first_hosted_role(config, _keys(config, anthropic="sk-ant-x"), ensemble=True) is (
        LlmRole.JUDGE
    )


def test_the_first_hosted_generation_role_is_named(tmp_path: Path) -> None:
    rows = {
        "ANSWER_DRAFTER": ACME.format(name="ANSWER_DRAFTER", fallback=""),
        "SCORER": CLOUD.format(name="SCORER"),  # the Scorer is not a generation role
    }
    config = _config(tmp_path, rows)

    assert first_hosted_role(config, _keys(config), ensemble=False) is LlmRole.ANSWER_DRAFTER


def test_the_hosted_role_is_read_per_call_and_the_opt_in_is_a_setting(tmp_path: Path) -> None:
    rows = {"CV_ADAPTER": ACME.format(name="CV_ADAPTER", fallback="")}
    config = _config(tmp_path, rows)

    role = auto_hosted_role(Settings(), config, ensemble=False)
    settings = auto_settings(Settings(auto_generate_hosted=True))

    assert role() == "CV_ADAPTER"
    assert auto_hosted_role(Settings(), load_model_config(), ensemble=False)() is None
    assert settings.hosted_allowed is True
    assert (settings.enabled, settings.threshold, settings.max_per_run) == (True, 70, 10)

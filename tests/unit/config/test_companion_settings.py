"""The container reads the companion's protocol URL and token, and never shows the token."""

import pytest

from propulse.composition import wire_form_driving
from propulse.config.settings import Settings
from propulse.domain.driver import DriverStatus, FormRequest

TOKEN = "per-start-token-6d0b"


def test_the_companion_url_and_token_are_read_from_the_variables_compose_passes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PROPULSE_COMPANION_URL", "http://host.docker.internal:50123")
    monkeypatch.setenv("PROPULSE_COMPANION_TOKEN", TOKEN)

    settings = Settings()

    assert settings.companion_url == "http://host.docker.internal:50123"
    assert settings.companion_token is not None
    assert settings.companion_token.get_secret_value() == TOKEN
    assert TOKEN not in repr(settings)
    assert TOKEN not in str(settings.model_dump())


def test_without_them_the_form_driver_is_unavailable() -> None:
    settings = Settings()

    assert settings.companion_url is None
    assert settings.companion_token is None
    form = wire_form_driving(settings).read_form(FormRequest(url="https://a.example/apply"))
    assert form.status is DriverStatus.DRIVER_UNAVAILABLE

"""``PUT /api/cv/claims/{fingerprint}/required``: the body is read after the header check."""

import re

import pytest
from fastapi.testclient import TestClient

from propulse.api.app import create_app
from propulse.api.cv import FINGERPRINT
from propulse.domain.claims import ClaimKind, ClaimStatus
from propulse.domain.hashing import SHORT_HASH_LENGTH
from propulse.domain.preconditions import CheckOutcome, CheckResult, GateReport, Precondition

GREEN = GateReport(
    results=tuple(
        CheckResult(precondition=item, outcome=CheckOutcome.PASS, resolved="ok")
        for item in Precondition
    )
)
PRINT = "0123456789abcdef"
PATH = f"/api/cv/claims/{PRINT}/required"
CLI = {"X-ProPulse-Client": "cli"}


class Flags:
    """A service that only sets flags, recording each call."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, bool]] = []

    def set_required(self, fingerprint: str, required: bool) -> ClaimStatus:
        self.calls.append((fingerprint, required))
        return ClaimStatus(
            fingerprint=fingerprint, kind=ClaimKind.TECHNOLOGY, text="Python", required=required
        )


def _client(flags: Flags) -> TestClient:
    return TestClient(create_app(lambda: GREEN, cv=flags))  # type: ignore[arg-type]


@pytest.mark.parametrize("body", [b"{", b"[]", b'{"required": "yes"}', b'{"other": 1}', b""])
def test_a_malformed_body_without_the_header_is_403_in_the_envelope(body: bytes) -> None:
    flags = Flags()

    response = _client(flags).put(PATH, content=body)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"
    assert flags.calls == []


@pytest.mark.parametrize("body", [b"{", b"[]", b'{"required": "yes"}', b'{"other": 1}', b""])
def test_a_malformed_body_with_the_header_is_invalid_input_in_the_envelope(body: bytes) -> None:
    flags = Flags()

    response = _client(flags).put(PATH, content=body, headers=CLI)

    assert response.status_code == 422
    assert response.json()["ok"] is False
    assert response.json()["error"]["code"] == "invalid_input"
    assert flags.calls == []


def test_a_well_formed_body_sets_the_flag() -> None:
    flags = Flags()

    response = _client(flags).put(PATH, json={"required": True}, headers=CLI)

    assert response.status_code == 200
    assert response.json()["data"]["required"] is True
    assert flags.calls == [(PRINT, True)]


def test_the_fingerprint_pattern_follows_the_short_hash_length() -> None:
    assert FINGERPRINT.pattern == f"[0-9a-f]{{{SHORT_HASH_LENGTH}}}"
    assert FINGERPRINT.fullmatch("a" * SHORT_HASH_LENGTH)
    assert not FINGERPRINT.fullmatch("a" * (SHORT_HASH_LENGTH + 1))
    assert re.escape(PRINT) == PRINT and len(PRINT) == SHORT_HASH_LENGTH

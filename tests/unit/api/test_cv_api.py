"""The CV router's error mapping, the CLI's HTTP client, and the ``cv`` projection."""

import io
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient

from propulse import observability
from propulse.api.app import create_app
from propulse.api.cv_client import BAD_RESPONSE, TIMED_OUT, CvApiError, CvClient
from propulse.domain.claims import ClaimKind, ClaimStatus
from propulse.domain.inputs import ConfirmResult, DraftStarted, KeptFile
from propulse.domain.preconditions import CheckOutcome, CheckResult, GateReport, Precondition
from propulse.ports.errors import (
    AmbiguousSource,
    CostCapExceeded,
    DraftNotFound,
    ImportInProgress,
    LlmUnavailable,
    StoreUnavailable,
)

GREEN = GateReport(
    results=tuple(
        CheckResult(precondition=item, outcome=CheckOutcome.PASS, resolved="ok")
        for item in Precondition
    )
)


class Failing:
    """A service whose every call raises ``error``."""

    def __init__(self, error: Exception) -> None:
        self.error = error

    def start_import(self) -> DraftStarted:
        raise self.error

    def confirm(self, draft_id: UUID) -> ConfirmResult:
        raise self.error

    def discard_draft(self, draft_id: UUID) -> None:
        raise self.error

    def claims(self) -> list[ClaimStatus]:
        raise self.error

    def set_required(self, fingerprint: str, required: bool) -> ClaimStatus:
        raise self.error


CLI = {"X-ProPulse-Client": "cli"}


def _client(error: Exception) -> TestClient:
    app = create_app(lambda: GREEN, cv=Failing(error))
    return TestClient(app, raise_server_exceptions=False, headers=CLI)


def test_a_store_failure_is_an_envelope_without_its_message() -> None:
    response = _client(StoreUnavailable("SELECT secret FROM input_versions")).get("/api/cv/claims")

    assert response.status_code == 500
    error = response.json()["error"]
    assert error["code"] == "store_unavailable"
    assert "secret" not in error["message"]


@pytest.mark.parametrize(
    "error", [RuntimeError("boom /data/inbox/cv.pdf"), PermissionError("denied: /data/inbox")]
)
def test_an_unexpected_error_is_source_unavailable_without_its_message(error: Exception) -> None:
    response = _client(error).post("/api/cv/import")

    assert response.status_code == 500
    body = response.json()["error"]
    assert body["code"] == "source_unavailable"
    assert "/data" not in body["message"] and "boom" not in body["message"]


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (ImportInProgress("busy"), "import_in_progress"),
        (AmbiguousSource("both"), "ambiguous_source"),
    ],
)
def test_conflicts_are_409(error: Exception, code: str) -> None:
    response = _client(error).post("/api/cv/import")

    assert (response.status_code, response.json()["error"]["code"]) == (409, code)


def test_a_cap_refusal_has_its_own_code_and_the_eur_message() -> None:
    refusal = CostCapExceeded(month_to_date=9_800_000, projection=410_000, cap=10_000_000)

    response = _client(refusal).post("/api/cv/import")

    assert response.status_code == 503
    error = response.json()["error"]
    assert error["code"] == "cost_cap_exceeded"
    assert error["message"] == str(refusal)
    assert "€9.80" in error["message"] and "€10.00" in error["message"]


def test_other_model_failures_stay_llm_unavailable() -> None:
    response = _client(LlmUnavailable("down")).post("/api/cv/import")

    assert (response.status_code, response.json()["error"]["code"]) == (503, "llm_unavailable")


def test_a_malformed_fingerprint_never_reaches_the_service() -> None:
    client = _client(AssertionError("the service must not be called"))

    response = client.put("/api/cv/claims/NOT-A-FINGERPRINT/required", json={"required": True})

    assert (response.status_code, response.json()["error"]["code"]) == (404, "claim_not_found")


def test_discard_maps_an_unknown_draft() -> None:
    response = _client(DraftNotFound("gone")).delete(
        "/api/cv/import/0190a0cf-41d9-7c3e-b854-acebc96fc3d0"
    )
    malformed = _client(DraftNotFound("gone")).delete("/api/cv/import/nope")

    assert response.json()["error"]["code"] == "draft_not_found"
    assert malformed.json()["error"]["code"] == "draft_not_found"


def test_a_cross_site_request_without_the_header_is_forbidden() -> None:
    app = create_app(lambda: GREEN, cv=Failing(AssertionError("must not run")))
    client = TestClient(app, headers={"Origin": "https://evil.example"})

    response = client.post("/api/cv/import", headers={"Content-Type": "text/plain"})

    assert (response.status_code, response.json()["error"]["code"]) == (403, "forbidden")


def test_without_a_service_there_are_no_cv_routes() -> None:
    client = TestClient(create_app(lambda: GREEN))

    assert client.get("/api/cv/claims").status_code == 404


# --------------------------------------------------------------------------- the client


def _answering(status: int, content: bytes) -> CvClient:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, content=content)

    return CvClient(httpx.Client(base_url="http://app", transport=httpx.MockTransport(handler)))


@pytest.mark.parametrize(
    "content",
    [b"not json", b"[]", b'{"ok": "yes"}', b'{"ok": false, "error": "text"}', b'{"ok": true}'],
)
def test_a_malformed_answer_is_a_bad_response(content: bytes) -> None:
    client = _answering(200, content)

    with pytest.raises(CvApiError) as raised:
        client.claims()

    assert raised.value.code == BAD_RESPONSE
    client.close()


def test_an_error_envelope_becomes_a_typed_error_with_its_detail() -> None:
    body = b'{"ok": false, "error": {"code": "cv_not_faithful", "message": "m", "detail": ["x"]}}'

    with pytest.raises(CvApiError) as raised:
        _answering(422, body).start_import(1860.0)

    assert (raised.value.code, raised.value.message, raised.value.detail) == (
        "cv_not_faithful",
        "m",
        ("x",),
    )


def test_the_default_client_targets_the_app_url() -> None:
    client = CvClient()
    try:
        assert str(client._client.base_url).startswith("http://127.0.0.1:8000")
    finally:
        client.close()


# --------------------------------------------------------------------------- the projection


def test_a_confirm_result_names_every_file_and_the_changes() -> None:
    lines = observability.render_confirm_result(
        ConfirmResult(
            status="created",
            version=3,
            previous_version=2,
            claim_count=5,
            claims_added=1,
            claims_removed=2,
            orphaned_required=("0123456789abcdef",),
            removed=("cv.pdf", "voice/a.txt"),
            kept=(KeptFile(name="voice/b.txt", reason="changed"),),
            source_deleted=False,
        )
    )

    assert lines == [
        "saved: CV version 3, 5 claims",
        "previous version: 2; claims added: 1, removed: 2",
        "required flags matching no claim any more: 0123456789abcdef",
        "deleted from the inbox: cv.pdf",
        "deleted from the inbox: voice/a.txt",
        "kept: voice/b.txt (it changed after the import read it): delete it yourself",
    ]


def test_an_unchanged_confirm_says_so() -> None:
    lines = observability.render_confirm_result(
        ConfirmResult(
            status="unchanged", version=3, previous_version=3, claim_count=5, source_deleted=True
        )
    )

    assert lines[0] == "unchanged: CV version 3 already holds this CV, 5 claims"


def test_a_claim_line_escapes_control_characters_but_keeps_accents() -> None:
    claim = ClaimStatus(
        fingerprint="0123456789abcdef", kind=ClaimKind.BULLET, text="München\nline", required=True
    )

    assert observability.render_claim(claim) == "0123456789abcdef bullet required München\\nline"


@pytest.mark.parametrize(
    ("answer", "expected"), [("yes\n", True), (" Y \n", True), ("no\n", False)]
)
def test_the_question_reads_one_answer(answer: str, expected: bool) -> None:
    out = io.StringIO()

    assert observability.ask_yes_no("Save?", stream=out, answers=io.StringIO(answer)) is expected
    assert out.getvalue() == "Save? "


def test_a_broken_stream_answers_no() -> None:
    out = io.StringIO()
    out.close()

    assert observability.ask_yes_no("Save?", stream=out, answers=io.StringIO("y\n")) is False


def test_the_error_lines_go_to_stderr(capsys: pytest.CaptureFixture[str]) -> None:
    observability.write_cv_error(["code: message", "  not in the source: a\tb"])

    assert capsys.readouterr().err == "code: message\n  not in the source: a\\tb\n"


def _recording() -> tuple[CvClient, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        body = {
            "ok": True,
            "data": {
                "fingerprint": "0123456789abcdef",
                "kind": "bullet",
                "text": "t",
                "required": True,
            },
            "error": None,
            "meta": {},
        }
        return httpx.Response(200, json=body)

    client = httpx.Client(base_url="http://app", transport=httpx.MockTransport(handler))
    return CvClient(client), seen


def test_the_client_sends_the_cli_header_and_encodes_the_fingerprint() -> None:
    client, seen = _recording()

    client.set_required("a/b?c", True)
    client.discard(UUID(int=7))

    assert all(request.headers["X-ProPulse-Client"] == "cli" for request in seen)
    assert seen[0].url.raw_path == b"/api/cv/claims/a%2Fb%3Fc/required"
    assert (seen[1].method, seen[1].url.path) == (
        "DELETE",
        "/api/cv/import/00000000-0000-0000-0000-000000000007",
    )


def test_a_timeout_is_reported_as_still_running() -> None:
    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    client = CvClient(httpx.Client(base_url="http://app", transport=httpx.MockTransport(slow)))

    with pytest.raises(CvApiError) as raised:
        client.start_import(1860.0)

    assert raised.value.code == TIMED_OUT
    assert "still running" in raised.value.message

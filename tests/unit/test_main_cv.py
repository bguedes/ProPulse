"""Story 1.8 end to end: the served app imports, confirms and lists the CV; the ``cv`` CLI.

The app is booted by ``main`` on a real keyed store in ``tmp_path``, with the gateway replaced
by a scripted fake. Each scenario runs inside ``serve``, while the audit sink is wired.
"""

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from propulse import main as entry
from propulse.adapters.render.inbox import AMBIGUOUS
from propulse.api.cv_cli import NOT_SAVED
from propulse.api.cv_client import (
    MAX_IMPORT_READ_TIMEOUT_SECONDS,
    READ_TIMEOUT_SECONDS,
    CvClient,
    import_read_timeout,
)
from propulse.api.envelope import ErrorEnvelope
from propulse.domain.cv import CvDocument, ExperienceEntry
from propulse.domain.llm import LlmRole
from propulse.ports.errors import LlmBudgetSpent, LlmUnavailable
from tests.fixtures.boot import BodyServe, Probe, green_gate_env
from tests.fixtures.cv.fakes import DOCX_FIXTURE, PDF_FIXTURE, FakeGateway
from tests.fixtures.cv.persona import faithful_document

INVENTED = "Led a team of 200 engineers at a Fortune 500 company."

type Scenario = Callable[[TestClient], None]


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> FakeGateway:
    fake = FakeGateway()
    monkeypatch.setattr(entry, "build_gateway", lambda settings, config, **wiring: fake)
    return fake


@pytest.fixture
def data_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    return green_gate_env(monkeypatch, tmp_path)


def _drop(data_dir: Path, fixture: Path = DOCX_FIXTURE, name: str = "cv.docx") -> Path:
    target = data_dir / "inbox" / name
    shutil.copy(fixture, target)
    return target


def _run(scenario: Scenario) -> None:
    assert entry.main(BodyServe(client=scenario), probe=Probe()) == entry.EXIT_OK


def _edited() -> CvDocument:
    doc = faithful_document()
    first = doc.experience[0]
    edited = ExperienceEntry(**{**first.model_dump(), "bullets": (*first.bullets, INVENTED)})
    return doc.model_copy(update={"experience": (edited, *doc.experience[1:])})


def _events(out: str) -> list[dict[str, Any]]:
    """The audit lines; in-process, one may follow an unanswered prompt on the same line."""
    marker = '{"id":'
    return [json.loads(line[line.index(marker) :]) for line in out.splitlines() if marker in line]


def _cv_check(client: TestClient) -> dict[str, Any]:
    check: dict[str, Any] = client.get("/api/gate").json()["data"]["checks"][2]
    return check


# --------------------------------------------------------------------------- the served API


@pytest.mark.parametrize(
    ("fixture", "name"), [(DOCX_FIXTURE, "cv.docx"), (PDF_FIXTURE, "cv.pdf")], ids=["docx", "pdf"]
)
def test_happy_path_imports_confirms_and_deletes_the_source(
    data_dir: Path,
    gateway: FakeGateway,
    capsys: pytest.CaptureFixture[str],
    fixture: Path,
    name: str,
) -> None:
    source = _drop(data_dir, fixture, name)
    gateway.script(faithful_document())

    def scenario(client: TestClient) -> None:
        started = client.post("/api/cv/import")
        assert started.status_code == 200
        data = started.json()["data"]
        assert data["summary"]["claim_count"] == 15
        assert data["summary"]["experience"][0] == {
            "employer": "Example Corp",
            "role": "Lead Data Architect",
            "period_text": "01/2021 - today",
        }
        assert source.is_file()

        confirmed = client.post(f"/api/cv/import/{data['draft_id']}/confirm")

        assert confirmed.json()["data"] == {
            "status": "created",
            "version": 1,
            "previous_version": None,
            "claim_count": 15,
            "claims_added": 15,
            "claims_removed": 0,
            "orphaned_required": [],
            "removed": [name],
            "kept": [],
            "source_deleted": True,
        }
        assert not source.exists()
        assert list((data_dir / "inbox").iterdir()) == []
        check = _cv_check(client)
        assert (check["outcome"], check["resolved"]) == ("pass", "CV version 1 imported")
        assert client.get("/api/health").status_code == 200

    _run(scenario)

    out = capsys.readouterr().out
    names = [event["event"] for event in _events(out)]
    assert "cv.import_drafted" in names
    assert "cv.import_confirmed" in names
    assert "Example Corp" not in out
    assert "Alex" not in out
    assert not any(path.suffix in {".pdf", ".docx"} for path in data_dir.rglob("*"))


def test_both_cv_files_in_the_inbox_are_refused_as_ambiguous(
    data_dir: Path, gateway: FakeGateway
) -> None:
    docx_file = _drop(data_dir)
    pdf_file = _drop(data_dir, PDF_FIXTURE, "cv.pdf")

    def scenario(client: TestClient) -> None:
        check = _cv_check(client)
        assert check["resolved"] == docx_file.as_posix()
        assert (check["outcome"], check["remedy"]) == ("fail", AMBIGUOUS)  # as the import says
        refused = client.post("/api/cv/import")
        assert refused.status_code == 409
        assert refused.json()["error"]["code"] == "ambiguous_source"
        assert "keep one" in refused.json()["error"]["message"]

    _run(scenario)

    assert gateway.calls == []
    assert docx_file.exists() and pdf_file.exists()


def test_state_changing_routes_need_the_cli_header(data_dir: Path, gateway: FakeGateway) -> None:
    _drop(data_dir)

    def scenario(client: TestClient) -> None:
        bare = TestClient(client.app)  # type: ignore[arg-type]
        for method, path in (
            ("POST", "/api/cv/import"),
            ("POST", "/api/cv/import/0190a0cf-41d9-7c3e-b854-acebc96fc3d0/confirm"),
            ("DELETE", "/api/cv/import/0190a0cf-41d9-7c3e-b854-acebc96fc3d0"),
        ):
            response = bare.request(method, path)
            assert (response.status_code, response.json()["error"]["code"]) == (403, "forbidden")
        flag = bare.put("/api/cv/claims/0123456789abcdef/required", json={"required": True})
        assert flag.status_code == 403
        assert bare.get("/api/cv/claims").json()["error"]["code"] == "no_cv_imported"

    _run(scenario)
    assert gateway.calls == []


def test_a_fabrication_is_refused_and_nothing_is_stored(
    data_dir: Path, gateway: FakeGateway, capsys: pytest.CaptureFixture[str]
) -> None:
    source = _drop(data_dir)
    gateway.script(_edited(), _edited())

    def scenario(client: TestClient) -> None:
        refused = client.post("/api/cv/import")
        assert refused.status_code == 422
        error = refused.json()["error"]
        assert error["code"] == "cv_not_faithful"
        assert error["detail"] == [INVENTED]
        typed = ErrorEnvelope.model_validate(refused.json())  # the schema carries it too
        assert typed.error.detail == [INVENTED]
        assert client.get("/api/cv/claims").json()["error"]["code"] == "no_cv_imported"

    _run(scenario)

    assert source.is_file()
    out = capsys.readouterr().out
    [rejected] = [event for event in _events(out) if event["event"] == "cv.import_rejected"]
    assert rejected["payload"]["unsupported_count"] == 1
    assert len(rejected["payload"]["prompt_version"]) == 16
    assert "cv.import_failed" not in out
    assert INVENTED not in out


def test_an_unreadable_cv_names_the_file_only(
    data_dir: Path,
    gateway: FakeGateway,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    text_cv = data_dir / "inbox" / "cv.txt"
    text_cv.write_text("Alex Example", encoding="utf-8")
    monkeypatch.setenv("PROPULSE_CV_SOURCE", "inbox/cv.txt")

    def scenario(client: TestClient) -> None:
        body = client.post("/api/cv/import").json()
        assert body["error"]["code"] == "document_unreadable"
        assert body["error"]["message"] == "cv.txt is not a PDF or DOCX file"

    _run(scenario)
    assert gateway.calls == []
    [failed] = [e for e in _events(capsys.readouterr().out) if e["event"] == "cv.import_failed"]
    assert failed["payload"] == {"error_type": "DocumentUnreadable"}


def test_a_model_that_is_down_passes_its_remedy_through(
    data_dir: Path, gateway: FakeGateway
) -> None:
    _drop(data_dir)
    gateway.script(LlmUnavailable("start Ollama or LM Studio on the host"))

    def scenario(client: TestClient) -> None:
        response = client.post("/api/cv/import")
        assert response.status_code == 503
        assert response.json()["error"] == {
            "code": "llm_unavailable",
            "message": "start Ollama or LM Studio on the host",
        }

    _run(scenario)


def test_a_new_version_keeps_the_required_flags(data_dir: Path, gateway: FakeGateway) -> None:
    gateway.script(faithful_document())
    first = faithful_document()
    kept = first.experience[0].bullets[:1]  # version 2 drops a bullet
    shorter = ExperienceEntry(**{**first.experience[0].model_dump(), "bullets": kept})
    second = first.model_copy(update={"experience": (shorter, *first.experience[1:])})

    def scenario(client: TestClient) -> None:
        _drop(data_dir)
        draft_id = client.post("/api/cv/import").json()["data"]["draft_id"]
        client.post(f"/api/cv/import/{draft_id}/confirm")
        python = next(
            claim
            for claim in client.get("/api/cv/claims").json()["data"]
            if claim["text"] == "Python"
        )
        flagged = client.put(
            f"/api/cv/claims/{python['fingerprint']}/required", json={"required": True}
        )
        assert flagged.json()["data"]["required"] is True

        _drop(data_dir)
        gateway.script(second)
        # The same CV text with a voice sample is a different source: a new version.
        voice = data_dir / "inbox" / "voice"
        voice.mkdir()
        (voice / "tone.txt").write_text("Short. Direct.", encoding="utf-8")
        draft_id = client.post("/api/cv/import").json()["data"]["draft_id"]
        confirmed = client.post(f"/api/cv/import/{draft_id}/confirm").json()["data"]
        assert (confirmed["status"], confirmed["version"]) == ("created", 2)
        assert not (voice / "tone.txt").exists()

        claims = client.get("/api/cv/claims").json()["data"]
        by_text = {claim["text"]: claim for claim in claims}
        assert by_text["Python"]["required"] is True
        assert by_text[kept[0]]["required"] is False
        assert len(claims) == 14
        assert _cv_check(client)["resolved"] == "CV version 2 imported"

    _run(scenario)


def test_the_same_file_again_is_unchanged(data_dir: Path, gateway: FakeGateway) -> None:
    gateway.script(faithful_document(), faithful_document())

    def scenario(client: TestClient) -> None:
        for expected in ("created", "unchanged"):
            _drop(data_dir)
            draft_id = client.post("/api/cv/import").json()["data"]["draft_id"]
            result = client.post(f"/api/cv/import/{draft_id}/confirm").json()["data"]
            assert (result["status"], result["version"]) == (expected, 1)

    _run(scenario)


def test_a_draft_is_single_use_and_ids_are_checked(data_dir: Path, gateway: FakeGateway) -> None:
    _drop(data_dir)
    gateway.script(faithful_document())

    def scenario(client: TestClient) -> None:
        draft_id = client.post("/api/cv/import").json()["data"]["draft_id"]
        assert client.post(f"/api/cv/import/{draft_id}/confirm").status_code == 200
        again = client.post(f"/api/cv/import/{draft_id}/confirm")
        assert (again.status_code, again.json()["error"]["code"]) == (404, "draft_not_found")
        bad = client.post("/api/cv/import/not-a-uuid/confirm")
        assert bad.json()["error"]["code"] == "draft_not_found"

    _run(scenario)


def test_claim_errors_use_their_codes(data_dir: Path, gateway: FakeGateway) -> None:
    _drop(data_dir)
    gateway.script(faithful_document())

    def scenario(client: TestClient) -> None:
        missing = client.put("/api/cv/claims/0123456789abcdef/required", json={"required": True})
        assert missing.json()["error"]["code"] == "no_cv_imported"
        draft_id = client.post("/api/cv/import").json()["data"]["draft_id"]
        client.post(f"/api/cv/import/{draft_id}/confirm")
        unknown = client.put("/api/cv/claims/ffffffffffffffff/required", json={"required": True})
        assert (unknown.status_code, unknown.json()["error"]["code"]) == (404, "claim_not_found")
        malformed = client.put("/api/cv/claims/ffffffffffffffff/required", json={"required": "yes"})
        assert (malformed.status_code, malformed.json()["error"]["code"]) == (422, "invalid_input")

    _run(scenario)


def test_a_red_gate_in_normal_mode_refuses_only_the_model_routes(
    data_dir: Path, gateway: FakeGateway
) -> None:
    def scenario(client: TestClient) -> None:  # no CV file, no version: the gate is red
        assert client.get("/api/gate").json()["data"]["green"] is False
        imported = client.post("/api/cv/import")  # reached: the first-run panel imports
        assert imported.json()["error"]["code"] != "preconditions_failed"
        claims = client.get("/api/cv/claims")
        assert claims.json()["error"]["code"] == "no_cv_imported"  # reached, not guarded
        adapt = client.post("/api/offers/0190a0cf41d97c3e/adapt")
        assert (adapt.status_code, adapt.json()["error"]["code"]) == (
            503,
            "preconditions_failed",
        )

    _run(scenario)


# --------------------------------------------------------------------------- the gate


def test_the_gate_command_passes_on_an_imported_version(
    data_dir: Path, gateway: FakeGateway, capsys: pytest.CaptureFixture[str]
) -> None:
    _drop(data_dir)
    gateway.script(faithful_document())

    def scenario(client: TestClient) -> None:
        draft_id = client.post("/api/cv/import").json()["data"]["draft_id"]
        client.post(f"/api/cv/import/{draft_id}/confirm")

    _run(scenario)
    capsys.readouterr()

    assert entry.main(BodyServe(), argv=["gate"], probe=Probe()) == entry.EXIT_OK
    assert "cv_location: pass - CV version 1 imported" in _out(capsys).splitlines()


def test_the_default_remedy_names_both_file_types(data_dir: Path, gateway: FakeGateway) -> None:
    def scenario(client: TestClient) -> None:
        remedy = _cv_check(client)["remedy"]
        assert f"{(data_dir / 'inbox' / 'cv.docx').as_posix()} (or cv.pdf beside it)" in remedy

    _run(scenario)


# --------------------------------------------------------------------------- the CLI


def _out(capsys: pytest.CaptureFixture[str]) -> str:
    """Stdout without the serving side's audit lines, which share this test process."""
    lines = capsys.readouterr().out.splitlines(keepends=True)
    return "".join(line for line in lines if not line.startswith("{"))


def _cli(app: FastAPI, argv: list[str], monkeypatch: pytest.MonkeyPatch, answer: str = "") -> int:
    monkeypatch.setattr("sys.stdin", _Lines(answer))
    return entry.main(argv=["cv", *argv], cv_client=lambda: CvClient(TestClient(app)))


class _Lines:
    def __init__(self, text: str) -> None:
        self.text = text

    def readline(self) -> str:
        return self.text


def _serving(
    data_dir: Path,
    gateway: FakeGateway,
    body: Callable[[FastAPI], None],
    *replies: CvDocument,
) -> None:
    _drop(data_dir)
    gateway.script(*(replies or (faithful_document(),)))
    serve = BodyServe(body)
    assert entry.main(serve, probe=Probe()) == entry.EXIT_OK


@pytest.mark.parametrize("answer", ["n\n", "\n", ""], ids=["no", "enter", "eof"])
def test_a_declined_import_keeps_the_file_and_exits_0(
    data_dir: Path,
    gateway: FakeGateway,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    answer: str,
) -> None:
    def body(app: FastAPI) -> None:
        capsys.readouterr()
        assert _cli(app, ["import"], monkeypatch, answer) == 0
        raw = capsys.readouterr().out
        out = "".join(line for line in raw.splitlines(keepends=True) if not line.startswith("{"))
        assert "  Example Corp | Lead Data Architect | 01/2021 - today" in out
        assert "claims: 15" in out
        assert "source coverage: " in out
        assert "Save this CV? [y/N] " in out
        assert NOT_SAVED in out
        [declined] = [event for event in _events(raw) if event["event"] == "cv.import_declined"]
        assert declined["payload"] == {"claim_count": 15}
        client = TestClient(app)
        assert client.get("/api/cv/claims").json()["error"]["code"] == "no_cv_imported"

    _serving(data_dir, gateway, body)
    assert (data_dir / "inbox" / "cv.docx").is_file()


@pytest.mark.parametrize(("argv", "answer"), [(["import"], "Y\n"), (["import", "--yes"], "")])
def test_an_accepted_import_is_saved(
    data_dir: Path,
    gateway: FakeGateway,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    answer: str,
) -> None:
    def body(app: FastAPI) -> None:
        capsys.readouterr()
        assert _cli(app, argv, monkeypatch, answer) == 0
        out = _out(capsys)
        assert "saved: CV version 1, 15 claims" in out
        assert "previous version: none; claims added: 15, removed: 0" in out
        assert "deleted from the inbox: cv.docx" in out
        assert ("Save this CV?" in out) is (answer != "")

    _serving(data_dir, gateway, body)
    assert not (data_dir / "inbox" / "cv.docx").exists()


def test_claims_and_flags_through_the_cli(
    data_dir: Path,
    gateway: FakeGateway,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def body(app: FastAPI) -> None:
        assert _cli(app, ["import", "--yes"], monkeypatch) == 0
        capsys.readouterr()
        assert _cli(app, ["claims"], monkeypatch) == 0
        lines = _out(capsys).splitlines()
        assert lines[-1] == "15 claims"
        fingerprint, kind, flag, *text = lines[0].split(" ")
        assert (kind, flag) == ("bullet", "-")
        assert " ".join(text) == "Designed a retrieval platform serving 40 teams."

        assert _cli(app, ["require", fingerprint], monkeypatch) == 0
        assert _out(capsys).split(" ")[:3] == [fingerprint, "bullet", "required"]
        assert _cli(app, ["unrequire", fingerprint], monkeypatch) == 0
        assert _out(capsys).split(" ")[2] == "-"

        assert _cli(app, ["require", "ffffffffffffffff"], monkeypatch) == 1
        assert capsys.readouterr().err.startswith("claim_not_found: ")

    _serving(data_dir, gateway, body)


def test_a_refused_import_names_the_offending_strings_on_stderr(
    data_dir: Path,
    gateway: FakeGateway,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def body(app: FastAPI) -> None:
        capsys.readouterr()
        assert _cli(app, ["import"], monkeypatch, "y\n") == 1
        captured = capsys.readouterr()
        assert captured.err.splitlines() == [
            "cv_not_faithful: 1 strings are not in the source CV",
            f"  not in the source: {INVENTED}",
        ]
        assert "Save this CV?" not in captured.out

    _serving(data_dir, gateway, body, _edited(), _edited())


def test_an_unreachable_app_names_the_remedy(capsys: pytest.CaptureFixture[str]) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    client = httpx.Client(base_url="http://127.0.0.1:8000", transport=httpx.MockTransport(refuse))

    code = entry.main(argv=["cv", "claims"], cv_client=lambda: CvClient(client))

    assert code == 1
    assert capsys.readouterr().err.startswith("app_unreachable: ProPulse did not answer on ")


def test_cv_needs_an_action() -> None:
    with pytest.raises(SystemExit) as raised:
        entry.main(argv=["cv"])

    assert raised.value.code == 2


@pytest.mark.parametrize("value", ["FFFFFFFFFFFFFFFF", "0123", "../../etc/passwd", "g" * 16])
def test_a_malformed_fingerprint_is_a_usage_error(
    value: str, capsys: pytest.CaptureFixture[str]
) -> None:
    def never() -> CvClient:
        raise AssertionError("no request for a malformed fingerprint")

    with pytest.raises(SystemExit) as raised:
        entry.main(argv=["cv", "require", value], cv_client=never)

    assert raised.value.code == 2
    assert "16 lowercase hexadecimal" in capsys.readouterr().err


# --------------------------------------------------------------------------- the import budget

_ROW = (
    '[roles.{name}]\nprovider = "ollama"\nmodel = "qwen3:14b"\n'
    "timeout_s = {timeout_s}\nmax_retries = {max_retries}\ntemperature = 0.0\nseed = 42\n"
)


def _routing(directory: Path, *, timeout_s: float = 300, max_retries: int = 2) -> Path:
    """A routing file whose ``CV_IMPORTER`` row is the one given; not the shipped file."""
    rows = [
        _ROW.format(name=role.value, timeout_s=60, max_retries=1)
        if role is not LlmRole.CV_IMPORTER
        else _ROW.format(name=role.value, timeout_s=timeout_s, max_retries=max_retries)
        for role in LlmRole
    ]
    path = directory / "models.toml"
    path.write_text("\n".join(rows), encoding="utf-8")
    return path


def test_the_served_stage_gets_the_budget_of_the_configured_row(
    data_dir: Path, gateway: FakeGateway, tmp_path_factory: pytest.TempPathFactory
) -> None:
    routing = _routing(tmp_path_factory.mktemp("routing"), timeout_s=300, max_retries=2)
    _drop(data_dir)
    gateway.script(faithful_document())

    def scenario(client: TestClient) -> None:
        assert client.post("/api/cv/import").json()["ok"] is True

    assert (
        entry.main(BodyServe(client=scenario), probe=Probe(), models_path=routing) == entry.EXIT_OK
    )
    [(role, _, _, timeout)] = gateway.calls
    assert (role, timeout) == (LlmRole.CV_IMPORTER, 900.0)


def test_a_spent_budget_is_llm_unavailable_with_the_remedy(
    data_dir: Path, gateway: FakeGateway, tmp_path_factory: pytest.TempPathFactory
) -> None:
    routing = _routing(tmp_path_factory.mktemp("routing"), timeout_s=300, max_retries=2)
    _drop(data_dir)
    gateway.script(LlmBudgetSpent("the 900s budget for CV_IMPORTER was spent", budget_s=900.0))

    def scenario(client: TestClient) -> None:
        response = client.post("/api/cv/import")
        assert response.status_code == 503
        assert response.json()["error"] == {
            "code": "llm_unavailable",
            "message": (
                "the 900s budget for CV_IMPORTER was spent: raise timeout_s for CV_IMPORTER "
                "in models.toml, or use a faster model / disable its reasoning mode, then "
                "restart ProPulse with `uv run python -m companion start`"
            ),
        }

    assert (
        entry.main(BodyServe(client=scenario), probe=Probe(), models_path=routing) == entry.EXIT_OK
    )
    assert (data_dir / "inbox" / "cv.docx").is_file()


def test_an_overflowing_importer_budget_refuses_to_serve(
    data_dir: Path, capsys: pytest.CaptureFixture[str], tmp_path_factory: pytest.TempPathFactory
) -> None:
    routing = _routing(tmp_path_factory.mktemp("routing"), timeout_s=1e308, max_retries=10)
    serve = BodyServe()

    assert entry.main(serve, probe=Probe(), models_path=routing) == 5

    assert serve.apps == []
    assert "CV_IMPORTER" in capsys.readouterr().err


class _Recorder:
    """Answers every request with an envelope error, and keeps each request."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        error = {"code": "llm_unavailable", "message": "m"}
        return httpx.Response(503, json={"ok": False, "data": None, "error": error, "meta": {}})

    def client(self) -> CvClient:
        timeout = httpx.Timeout(30.0, read=READ_TIMEOUT_SECONDS)  # as the default client
        transport = httpx.MockTransport(self)
        return CvClient(httpx.Client(base_url="http://app", transport=transport, timeout=timeout))


def test_the_cli_import_waits_for_both_calls_and_a_margin(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    recorder = _Recorder()
    routing = _routing(tmp_path, timeout_s=300, max_retries=2)

    code = entry.main(
        argv=["cv", "import", "--yes"], models_path=routing, cv_client=recorder.client
    )

    assert code == 1
    [request] = recorder.requests
    assert request.url.path == "/api/cv/import"
    assert request.extensions["timeout"]["read"] == 1860.0
    assert capsys.readouterr().err.startswith("llm_unavailable: m")


def test_the_cli_import_timeout_follows_the_row(tmp_path: Path) -> None:
    recorder = _Recorder()
    routing = _routing(tmp_path, timeout_s=45, max_retries=0)

    entry.main(argv=["cv", "import", "--yes"], models_path=routing, cv_client=recorder.client)

    assert recorder.requests[0].extensions["timeout"]["read"] == 2 * 45 + 60


def test_the_cli_import_timeout_stops_at_the_six_hour_ceiling(tmp_path: Path) -> None:
    recorder = _Recorder()
    routing = _routing(tmp_path, timeout_s=10_000, max_retries=2)  # 2 × 30 000 s + 60 > 6 h

    entry.main(argv=["cv", "import", "--yes"], models_path=routing, cv_client=recorder.client)

    read = recorder.requests[0].extensions["timeout"]["read"]
    assert read == MAX_IMPORT_READ_TIMEOUT_SECONDS == 6 * 60 * 60.0
    assert import_read_timeout(MAX_IMPORT_READ_TIMEOUT_SECONDS) == MAX_IMPORT_READ_TIMEOUT_SECONDS


def test_other_cv_calls_keep_their_timeout_and_need_no_routing(tmp_path: Path) -> None:
    recorder = _Recorder()

    code = entry.main(
        argv=["cv", "claims"], models_path=tmp_path / "missing.toml", cv_client=recorder.client
    )

    assert code == 1
    assert recorder.requests[0].extensions["timeout"]["read"] == READ_TIMEOUT_SECONDS
    default = CvClient()
    try:
        assert default._client.timeout.read == READ_TIMEOUT_SECONDS == 900.0
    finally:
        default.close()


def test_an_invalid_routing_stops_the_cli_import_before_any_request(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    recorder = _Recorder()

    code = entry.main(
        argv=["cv", "import"], models_path=tmp_path / "missing.toml", cv_client=recorder.client
    )

    assert code == 1
    assert recorder.requests == []
    assert capsys.readouterr().err.startswith("missing.toml: could not be read")

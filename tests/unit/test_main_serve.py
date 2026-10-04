"""Boot serves the gate: keychain, CV location, then local inference; and the ``gate`` command."""

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi import FastAPI
from sqlalchemy import Engine

from propulse import main as entry
from propulse import observability
from propulse.adapters.llm.gateway import Gateway
from propulse.adapters.llm.probe import ProbeResult
from propulse.api import app as app_module
from propulse.api.server import ServerStartError
from propulse.config.pricing import load_pricing
from propulse.config.settings import (
    DB_FILE_NAME,
    DEFAULT_LMSTUDIO_BASE_URL,
    DEFAULT_OLLAMA_BASE_URL,
    Settings,
)
from propulse.domain.cost import month_of
from propulse.domain.llm import LlmRole
from propulse.domain.preconditions import CheckOutcome, CheckResult, Precondition
from propulse.ports.errors import CostCapExceeded, StoreUnavailable
from tests.fixtures.boot import (
    INFERENCE,
    VALID_KEY,
    CaptureServe,
    Probe,
    drop_cv,
    inference_env,
)

OTHER_KEY = "fedcba9876543210" * 4
INFERENCE_REMEDY = (
    "start LM Studio's local server on the host, or set LMSTUDIO_BASE_URL, or set "
    f'provider = "ollama" in models.toml to use Ollama instead; ProPulse tried {INFERENCE}'
)


@pytest.fixture
def data_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A data directory with the key set, the CV expected in its inbox, and a test URL."""
    return inference_env(monkeypatch, tmp_path)


NONE_LEAVES = "Roles that leave the machine: none - everything runs locally"


def _gate_events(out: str) -> list[dict[str, object]]:
    lines = out.splitlines()
    assert NONE_LEAVES in lines  # every start lists what leaves the machine (story 2.12)
    events = [json.loads(line) for line in lines if line.startswith("{")]
    return [event for event in events if event["event"] == entry.GATE_EVENT]


# --------------------------------------------------------------------------- serving


def test_all_green_serves_the_built_shell_and_stores_the_colour_mode(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    build = tmp_path / "dist"
    (build / "assets").mkdir(parents=True)
    (build / "index.html").write_text("<!DOCTYPE html><div id=root></div>", encoding="utf-8")
    (build / "assets" / "index.js").write_text("export {};", encoding="utf-8")
    monkeypatch.setattr(app_module, "FRONTEND_DIST", build)
    drop_cv(data_dir)
    serve = CaptureServe()

    assert entry.main(serve, probe=Probe(answers=True)) == entry.EXIT_OK

    client = serve.client()
    page = client.get("/")
    assert page.text == "<!DOCTYPE html><div id=root></div>"
    assert page.headers["content-security-policy"] == app_module.SPA_CONTENT_SECURITY_POLICY
    assert client.get("/assets/index.js").status_code == 200
    assert client.get("/api/settings/ui").json()["data"] == {"theme": None}
    put = client.put(
        "/api/settings/ui", json={"theme": "lamplight"}, headers={"X-ProPulse-Client": "app"}
    )
    assert put.status_code == 200
    assert client.get("/api/settings/ui").json()["data"] == {"theme": "lamplight"}


def _build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    build = tmp_path / "dist"
    (build / "assets").mkdir(parents=True)
    index = "<!DOCTYPE html><div id=root></div>"
    (build / "index.html").write_text(index, encoding="utf-8")
    (build / "assets" / "index.js").write_text("export {};", encoding="utf-8")
    monkeypatch.setattr(app_module, "FRONTEND_DIST", build)
    return index


def test_a_red_gate_in_normal_mode_serves_the_shell_and_the_first_run(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    index = _build(tmp_path, monkeypatch)  # no CV dropped: the gate is red
    serve = CaptureServe()

    assert entry.main(serve, probe=Probe(answers=True)) == entry.EXIT_OK

    client = serve.client()
    assert client.get("/").text == index
    assert client.get("/assets/index.js").status_code == 200
    data = client.get("/api/gate").json()["data"]
    assert data["green"] is False
    assert data["first_run"] == {"cv_version": None, "welcomed": False}
    assert client.get("/api/offers").status_code == 200  # only the model routes are refused
    assert client.get("/api/health").status_code == 503


def test_all_green_records_the_welcome_in_the_ui_document(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drop_cv(data_dir)
    serve = CaptureServe()
    entry.main(serve, probe=Probe(answers=True))
    client = serve.client()
    app = {"X-ProPulse-Client": "app"}
    client.put("/api/settings/ui", json={"theme": "lamplight"}, headers=app)

    assert client.put("/api/settings/ui/welcomed", headers=app).status_code == 200

    assert client.get("/api/gate").json()["data"]["first_run"]["welcomed"] is True
    assert client.get("/api/settings/ui").json()["data"] == {"theme": "lamplight"}


def test_error_mode_keeps_the_gate_page_and_serves_no_first_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _build(tmp_path, monkeypatch)
    monkeypatch.delenv("PROPULSE_DB_KEY", raising=False)
    monkeypatch.setenv("PROPULSE_DATA_DIR", str(tmp_path / "data"))
    serve = CaptureServe()
    entry.main(serve, probe=Probe())

    client = serve.client()
    page = client.get("/")
    assert page.status_code == 503
    assert "ProPulse cannot start yet" in page.text
    assert client.get("/assets/index.js").status_code == 503
    assert client.get("/api/gate").json()["data"]["first_run"] is None


def test_all_green_serves_the_cost_meter_from_the_ledger_and_the_pricing(
    data_dir: Path,
) -> None:
    drop_cv(data_dir)
    serve = CaptureServe()

    assert entry.main(serve, probe=Probe(answers=True)) == entry.EXIT_OK

    before = month_of(datetime.now(UTC))
    response = serve.client().get("/api/cost")
    after = month_of(datetime.now(UTC))
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["spent_micro_eur"] == 0
    assert data["cap_micro_eur"] == load_pricing().cap_micro_eur
    assert data["state"] == "ok"
    assert data["month"] in {before, after}


def test_a_refusal_by_the_gateways_meter_reads_blocked_on_the_served_meter(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drop_cv(data_dir)
    built: list[Gateway] = []
    real_build = entry.build_gateway

    def capturing_build(settings: Settings, config: object, **wiring: object) -> object:
        gateway = real_build(settings, config, **wiring)  # type: ignore[arg-type]
        built.append(gateway)
        return gateway

    monkeypatch.setattr(entry, "build_gateway", capturing_build)
    serve = CaptureServe()
    assert entry.main(serve, probe=Probe(answers=True)) == entry.EXIT_OK

    meter = built[0].meter
    with pytest.raises(CostCapExceeded), meter.reserve(load_pricing().cap_micro_eur + 1):
        pass

    assert serve.client().get("/api/cost").json()["data"]["state"] == "blocked"


def test_all_green_serves_the_ready_page_and_a_healthy_api(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    drop_cv(data_dir)
    serve, probe = CaptureServe(), Probe(answers=True)

    assert entry.main(serve, probe=probe) == entry.EXIT_OK

    client = serve.client()
    page = client.get("/")
    assert page.status_code == 200
    assert "ProPulse is ready" in page.text
    assert client.get("/api/health").status_code == 200
    assert probe.urls[0] == INFERENCE
    [event] = _gate_events(capsys.readouterr().out)
    assert event["component"] == "api"
    assert event["payload"] == {
        "keychain": "pass",
        "cv_location": "pass",
        "local_inference": "pass",
    }


def test_a_missing_cv_fails_after_inference_and_names_the_host_path(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PROPULSE_HOST_DATA_DIR", "C:\\Users\\bruno\\AppData\\Local\\ProPulse")
    serve, probe = CaptureServe(), Probe()

    assert entry.main(serve, probe=probe) == entry.EXIT_OK

    body = serve.client().get("/api/gate").json()["data"]
    outcomes = [check["outcome"] for check in body["checks"]]
    assert outcomes == ["pass", "pass", "fail"]
    cv = body["checks"][2]
    host_cv = "C:\\Users\\bruno\\AppData\\Local\\ProPulse\\inbox\\cv.docx"
    assert cv["resolved"] == host_cv
    assert host_cv in cv["remedy"]
    assert set(probe.urls) == {INFERENCE}  # the model is checked before the CV
    [event] = _gate_events(capsys.readouterr().out)
    assert event["level"] == "warning"
    assert str(data_dir) not in json.dumps(event)
    assert "ProPulse" not in json.dumps(event["payload"])


def test_inference_down_fails_with_the_url_tried_and_guards_the_api(data_dir: Path) -> None:
    drop_cv(data_dir)
    serve = CaptureServe()

    entry.main(serve, probe=Probe(answers=False))

    client = serve.client()
    checks = client.get("/api/gate").json()["data"]["checks"]
    check = checks[1]
    assert check["outcome"] == "fail"
    assert check["resolved"] == INFERENCE
    assert check["remedy"] == INFERENCE_REMEDY
    assert checks[2]["outcome"] == "blocked"
    assert client.get("/api/offers").status_code == 200  # the dashboard stays browsable
    score = client.post("/api/offers/0190a0cf41d97c3e/score", headers={"X-ProPulse-Client": "app"})
    assert (score.status_code, score.json()["error"]["code"]) == (503, "preconditions_failed")
    assert client.get("/api/health").status_code == 503


def test_every_dashboard_read_answers_while_the_model_is_down(data_dir: Path) -> None:
    drop_cv(data_dir)
    serve = CaptureServe()
    entry.main(serve, probe=Probe(answers=False))
    client = serve.client()
    app = {"X-ProPulse-Client": "app"}

    assert client.get("/api/gate").json()["data"]["green"] is False
    for path in ("/api/offers", "/api/watcher", "/api/cost", "/api/settings/ui"):
        assert client.get(path).status_code == 200, path
    assert client.put("/api/settings/ui/welcomed", headers=app).status_code == 200
    detail = client.get("/api/offers/1")
    assert (detail.status_code, detail.json()["error"]["code"]) == (404, "offer_not_found")
    dream = client.put("/api/offers/1/dream", json={"is_dream": True}, headers=app)
    assert (dream.status_code, dream.json()["error"]["code"]) == (404, "offer_not_found")
    adapt = client.post("/api/offers/0190a0cf41d97c3e/adapt", headers=app)
    assert (adapt.status_code, adapt.json()["error"]["code"]) == (503, "preconditions_failed")


def test_dropping_the_cv_in_after_boot_turns_the_page_green_on_reload(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_module, "GATE_TTL_SECONDS", 0.0)  # a reload after the TTL
    serve = CaptureServe()
    entry.main(serve, probe=Probe(answers=True))
    client = serve.client()
    assert client.get("/").status_code == 503

    drop_cv(data_dir)

    assert client.get("/").status_code == 200
    assert client.get("/api/health").status_code == 200


@pytest.mark.parametrize(
    ("status", "fragment"),
    [
        ("unavailable", "could not read the database key from the OS keychain"),
        ("unsafe_backend", "remove any PYTHON_KEYRING_BACKEND"),
        ("key_missing_for_existing_db", "will not create a new key over an existing database"),
        (None, "not `docker compose up`"),
        ("something-new", "not `docker compose up`"),
    ],
)
def test_error_mode_shows_the_companion_status_remedy_and_opens_no_store(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    status: str | None,
    fragment: str,
) -> None:
    monkeypatch.delenv("PROPULSE_DB_KEY", raising=False)
    monkeypatch.setenv("PROPULSE_DATA_DIR", str(tmp_path))
    if status is not None:
        monkeypatch.setenv("PROPULSE_KEYCHAIN_STATUS", status)
    serve, probe = CaptureServe(), Probe()

    assert entry.main(serve, probe=probe) == entry.EXIT_OK

    err = capsys.readouterr().err
    assert err.count("\n") == 1
    assert fragment in err
    client = serve.client()
    page = client.get("/")
    assert page.status_code == 503
    assert fragment.replace("`", "") in page.text.replace("`", "")
    checks = client.get("/api/gate").json()["data"]["checks"]
    assert [check["outcome"] for check in checks] == ["fail", "blocked", "blocked"]
    assert client.get("/api/anything").status_code == 503
    assert probe.urls == []
    assert list(tmp_path.iterdir()) == []


def test_the_page_escapes_a_hostile_resolved_value(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PROPULSE_HOST_DATA_DIR", "/home/<script>alert(1)</script>")
    serve = CaptureServe()

    entry.main(serve, probe=Probe())

    page = serve.client().get("/").text
    assert "<script>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;/inbox/cv.docx" in page


def test_a_store_error_during_boot_still_exits_3(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.setenv("PROPULSE_DB_KEY", VALID_KEY)
    monkeypatch.setenv("PROPULSE_DATA_DIR", str(tmp_path / "missing"))
    serve = CaptureServe()

    assert entry.main(serve) == entry.EXIT_STORE_UNUSABLE

    assert serve.apps == []
    assert capsys.readouterr().err == f"{entry.DATA_DIR_REMEDY} (SQLITE_CANTOPEN)\n"


def test_invalid_settings_exit_1_with_a_remedy(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def invalid(**kwargs: object) -> Settings:
        return Settings(data_dir=object())  # type: ignore[arg-type]

    monkeypatch.setattr(entry, "Settings", invalid)
    serve = CaptureServe()

    assert entry.main(serve) == entry.EXIT_SETTINGS_INVALID

    assert serve.apps == []
    assert capsys.readouterr().err == f"{entry.SETTINGS_REMEDY}\n"


# --------------------------------------------------------------------------- model routing

_ROLE_ROW = (
    '[roles.{name}]\nprovider = "ollama"\nmodel = "qwen3:14b"\n'
    "timeout_s = 60\nmax_retries = 1\ntemperature = 0.0\nseed = 42\n"
)


def _routing(tmp_path: Path, *, drop: str = "", extra: str = "") -> Path:
    rows = [_ROLE_ROW.format(name=role.value) for role in LlmRole if role.value != drop]
    path = tmp_path / "models.toml"
    path.write_text("\n".join(rows) + extra, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("drop", "extra", "named"),
    [
        ("CV_ADAPTER", "", ("CV_ADAPTER",)),
        ("", '\n[roles.JUDGE_CLOUD]\nprovider = "anthropic"\n', ("JUDGE_CLOUD",)),
    ],
)
def test_an_invalid_model_routing_exits_5_before_any_store(
    data_dir: Path,
    capsys: pytest.CaptureFixture[str],
    tmp_path_factory: pytest.TempPathFactory,
    drop: str,
    extra: str,
    named: tuple[str, ...],
) -> None:
    serve = CaptureServe()
    routing = _routing(tmp_path_factory.mktemp("routing"), drop=drop, extra=extra)

    assert entry.main(serve, probe=Probe(), models_path=routing) == entry.EXIT_MODEL_CONFIG_INVALID

    assert serve.apps == []
    assert not (data_dir / DB_FILE_NAME).exists()
    err = capsys.readouterr().err
    assert err.count("\n") == 1
    for name in named:
        assert name in err


def test_sampling_on_a_cloud_row_exits_5_naming_the_role_and_key(
    data_dir: Path, capsys: pytest.CaptureFixture[str], tmp_path_factory: pytest.TempPathFactory
) -> None:
    cloud = (
        '\n[roles.JUDGE_CLOUD]\nprovider = "anthropic"\nmodel = "claude-opus-5"\n'
        'effort = "medium"\ntimeout_s = 60\nmax_retries = 1\ntemperature = 0.2\n'
    )
    routing = _routing(tmp_path_factory.mktemp("routing"), extra=cloud)
    text = routing.read_text(encoding="utf-8").replace(
        "[roles.JUDGE]\n", '[roles.JUDGE]\nfallback = "JUDGE_CLOUD"\n'
    )
    routing.write_text(text, encoding="utf-8")

    assert entry.main(CaptureServe(), probe=Probe(), models_path=routing) == 5

    err = capsys.readouterr().err
    assert "JUDGE_CLOUD" in err
    assert "temperature" in err


def test_a_fallback_cycle_exits_5_naming_the_cycle(
    data_dir: Path, capsys: pytest.CaptureFixture[str], tmp_path_factory: pytest.TempPathFactory
) -> None:
    routing = _routing(tmp_path_factory.mktemp("routing"))
    text = routing.read_text(encoding="utf-8")
    text = text.replace("[roles.SCORER]\n", '[roles.SCORER]\nfallback = "JUDGE"\n')
    text = text.replace("[roles.JUDGE]\n", '[roles.JUDGE]\nfallback = "SCORER"\n')
    routing.write_text(text, encoding="utf-8")

    assert entry.main(CaptureServe(), probe=Probe(), models_path=routing) == 5

    assert "cycle" in capsys.readouterr().err


def test_boot_builds_the_gateway_and_closes_it_on_the_way_out(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built: list[object] = []
    real_build = entry.build_gateway

    def tracking_build(settings: Settings, config: object, **wiring: object) -> object:
        gateway = real_build(settings, config, **wiring)  # type: ignore[arg-type]
        closes: list[bool] = []
        real_close = gateway.close

        def close() -> None:
            closes.append(True)
            real_close()

        monkeypatch.setattr(gateway, "close", close)
        built.append(closes)
        return gateway

    monkeypatch.setattr(entry, "build_gateway", tracking_build)
    serve = CaptureServe()

    assert entry.main(serve, probe=Probe()) == entry.EXIT_OK

    assert len(serve.apps) == 1
    assert built == [[True]]


# --------------------------------------------------------------------------- settings and paths


def test_settings_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PROPULSE_CV_SOURCE", raising=False)
    monkeypatch.delenv("PROPULSE_DB_KEY", raising=False)

    settings = Settings()

    assert settings.cv_source == Path("/data/inbox/cv.docx")
    assert (
        settings.ollama_base_url == DEFAULT_OLLAMA_BASE_URL == "http://host.docker.internal:11434"
    )
    assert (
        settings.lmstudio_base_url
        == DEFAULT_LMSTUDIO_BASE_URL
        == "http://host.docker.internal:1234"
    )
    assert settings.keychain_status is None
    assert settings.host_data_dir is None
    assert settings.db_key is None


def test_empty_values_count_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OLLAMA_BASE_URL", "")
    monkeypatch.setenv("LMSTUDIO_BASE_URL", "")
    monkeypatch.setenv("PROPULSE_CV_SOURCE", "")
    monkeypatch.setenv("PROPULSE_DB_KEY", "")

    settings = Settings()

    assert settings.ollama_base_url == DEFAULT_OLLAMA_BASE_URL
    assert settings.lmstudio_base_url == DEFAULT_LMSTUDIO_BASE_URL
    assert settings.cv_source == Path("/data/inbox/cv.docx")
    assert settings.db_key is None


# --------------------------------------------------------------------------- the gate command


@pytest.fixture
def booted(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> Path:
    """A migrated store after one boot whose output is discarded."""
    assert entry.main(CaptureServe(), probe=Probe()) == entry.EXIT_OK
    capsys.readouterr()
    return data_dir


def _gate(probe: Probe | None = None) -> int:
    return entry.main(CaptureServe(), argv=["gate"], probe=probe or Probe())


def test_gate_prints_three_passes_with_their_values_and_exits_0(
    booted: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    drop_cv(booted)

    assert _gate() == entry.EXIT_OK

    captured = capsys.readouterr()
    assert captured.out.splitlines() == [
        f"keychain: pass - {entry.KEYCHAIN_RESOLVED}",
        f"local_inference: pass - {INFERENCE}",
        f"cv_location: pass - {(booted / 'inbox' / 'cv.docx').as_posix()}",
        NONE_LEAVES,
    ]
    assert captured.err == ""


def test_gate_prints_the_remedy_of_a_failure_and_exits_1(
    booted: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    probe = Probe()

    assert _gate(probe) == entry.EXIT_NOT_GREEN

    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("keychain: pass")
    assert lines[1] == f"local_inference: pass - {INFERENCE}"
    assert lines[2].startswith("cv_location: fail - ")
    assert "; remedy: put your master CV at " in lines[2]
    assert set(probe.urls) == {INFERENCE}


def test_gate_with_inference_down_exits_1(booted: Path, capsys: pytest.CaptureFixture[str]) -> None:
    drop_cv(booted)

    assert _gate(Probe(answers=False)) == entry.EXIT_NOT_GREEN

    _, inference, cv, leaves = capsys.readouterr().out.splitlines()
    assert inference == (f"local_inference: fail - {INFERENCE}; remedy: {INFERENCE_REMEDY}")
    assert cv.startswith("cv_location: blocked - not checked until local_inference passes")
    assert "remedy" not in cv
    assert leaves == NONE_LEAVES


def test_gate_without_a_key_reports_the_keychain_and_opens_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.delenv("PROPULSE_DB_KEY", raising=False)
    monkeypatch.setenv("PROPULSE_DATA_DIR", str(tmp_path))

    assert _gate() == entry.EXIT_NOT_GREEN

    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == f"keychain: fail - {entry.KEYCHAIN_RESOLVED}; remedy: {entry.REMEDY}"
    assert [line.split(" ")[1] for line in lines[:3]] == ["fail", "blocked", "blocked"]
    assert lines[3:] == [NONE_LEAVES]
    assert list(tmp_path.iterdir()) == []


def test_gate_with_the_wrong_key_reports_the_key_rejected_remedy(
    booted: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    before = (booted / DB_FILE_NAME).read_bytes()
    monkeypatch.setenv("PROPULSE_DB_KEY", OTHER_KEY)

    assert _gate() == entry.EXIT_NOT_GREEN

    first = capsys.readouterr().out.splitlines()[0]
    assert first.endswith(f"; remedy: {entry.KEY_REJECTED_REMEDY}")
    assert (booted / DB_FILE_NAME).read_bytes() == before


def test_gate_without_a_database_prints_three_lines_and_creates_nothing(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _gate() == entry.EXIT_NOT_GREEN

    captured = capsys.readouterr()
    lines = captured.out.splitlines()
    assert (
        lines[0] == f"keychain: fail - {entry.KEYCHAIN_RESOLVED}; remedy: {entry.NO_STORE_REMEDY}"
    )
    assert [line.split(" ")[1] for line in lines[:3]] == ["fail", "blocked", "blocked"]
    assert lines[3:] == [NONE_LEAVES]
    assert captured.err == ""
    assert list(data_dir.iterdir()) == []


@pytest.mark.parametrize(
    ("state", "remedy"),
    [
        ("behind", entry.NOT_MIGRATED_REMEDY),
        ("ahead", entry.STORE_NEWER_REMEDY),
    ],
)
def test_gate_reports_the_schema_state_on_the_keychain_line(
    booted: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    state: str,
    remedy: str,
) -> None:
    monkeypatch.setattr(entry, "schema_state", lambda engine: state)

    assert _gate() == entry.EXIT_NOT_GREEN

    assert capsys.readouterr().out.splitlines()[0].endswith(f"; remedy: {remedy}")


def test_gate_on_an_unreadable_store_still_prints_three_lines(
    booted: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def unreadable(engine: object) -> str:
        raise StoreUnavailable("the database file could not be read")

    monkeypatch.setattr(entry, "schema_state", unreadable)

    assert _gate() == entry.EXIT_NOT_GREEN

    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 4
    assert lines[0].endswith(f"; remedy: {entry.DATA_DIR_REMEDY}")
    assert lines[3] == NONE_LEAVES


def test_gate_on_an_unmigrated_store_fails_the_keychain(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    engine = entry.build_engine(data_dir / DB_FILE_NAME, VALID_KEY)
    engine.connect().close()  # an empty keyed file
    engine.dispose()

    assert _gate() == entry.EXIT_NOT_GREEN

    first = capsys.readouterr().out.splitlines()[0]
    assert first.endswith(f"; remedy: {entry.NOT_MIGRATED_REMEDY}")


def test_gate_is_read_only_and_emits_nothing(
    booted: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    built: list[bool] = []
    real_build = entry.build_engine

    def tracking_build(db_path: Path, key: str, *, read_only: bool = False) -> Engine:
        built.append(read_only)
        return real_build(db_path, key, read_only=read_only)

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("the gate command must not do this")

    monkeypatch.setattr(entry, "build_engine", tracking_build)
    monkeypatch.setattr(entry, "run_migrations", forbidden)
    monkeypatch.setattr(entry, "compact_audit_log", forbidden)
    monkeypatch.setattr(observability, "configure", forbidden)
    monkeypatch.setattr(observability, "emit", forbidden)
    before = (booted / DB_FILE_NAME).read_bytes()

    _gate()

    assert built == [True]  # one read-only engine for both the keychain and the CV version
    assert all(not line.startswith("{") for line in capsys.readouterr().out.splitlines())
    assert (booted / DB_FILE_NAME).read_bytes() == before


class _ClosedStdout:
    def write(self, text: str) -> int:
        raise ValueError("I/O operation on closed file")

    def flush(self) -> None:
        return None


def test_gate_with_a_failing_stdout_exits_1(
    booted: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    drop_cv(booted)
    monkeypatch.setattr("sys.stdout", _ClosedStdout())

    assert _gate() == entry.EXIT_OUTPUT_FAILED

    assert "gate report could not be written" in capsys.readouterr().err


def test_gate_outcomes_match_the_domain_names() -> None:
    assert [item.value for item in Precondition] == ["keychain", "local_inference", "cv_location"]
    assert [item.value for item in CheckOutcome] == ["pass", "fail", "blocked"]


# --------------------------------------------------------------------------- review fixes


def test_a_raising_check_fails_with_only_the_exception_type(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    drop_cv(data_dir)

    def exploding(url: str, paths: Sequence[str], models: Sequence[str] = ()) -> ProbeResult:
        raise RuntimeError(f"secret detail {data_dir}")

    serve = CaptureServe()
    assert entry.main(serve, probe=exploding) == entry.EXIT_OK

    response = serve.client().get("/api/gate")
    assert response.status_code == 200
    check = response.json()["data"]["checks"][1]
    assert check["outcome"] == "fail"
    assert check["resolved"] == INFERENCE
    assert "RuntimeError" in check["remedy"]
    assert "secret detail" not in response.text


def test_a_server_that_cannot_start_exits_4_with_the_port_remedy(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def taken(app: FastAPI) -> None:
        raise ServerStartError("uvicorn exited with 3")

    assert entry.main(taken, probe=Probe()) == entry.EXIT_SERVER_FAILED == 4

    err = capsys.readouterr().err
    assert err == f"{entry.PORT_REMEDY}\n"
    assert "port 8000 is not available inside the container" in err


def test_the_server_turns_a_uvicorn_startup_exit_into_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import uvicorn

    from propulse.api import server

    def failing_run(self: uvicorn.Server, sockets: object = None) -> None:
        raise SystemExit(3)

    monkeypatch.setattr(uvicorn.Server, "run", failing_run)

    with pytest.raises(ServerStartError):
        server.serve(FastAPI())


def test_the_server_reports_a_run_that_never_started(monkeypatch: pytest.MonkeyPatch) -> None:
    import uvicorn

    from propulse.api import server

    monkeypatch.setattr(uvicorn.Server, "run", lambda self, sockets=None: None)

    with pytest.raises(ServerStartError):
        server.serve(FastAPI())


def test_a_malformed_key_gets_its_own_remedy_without_echoing_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.setenv("PROPULSE_DB_KEY", "zz-not-a-key-zz")
    monkeypatch.setenv("PROPULSE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PROPULSE_KEYCHAIN_STATUS", "unavailable")
    serve = CaptureServe()

    assert entry.main(serve, probe=Probe()) == entry.EXIT_OK

    captured = capsys.readouterr()
    assert captured.err == f"{entry.MALFORMED_KEY_REMEDY}\n"
    page = serve.client().get("/").text
    assert "64-character hexadecimal key" in page
    assert "zz-not-a-key-zz" not in page + captured.out + captured.err


def test_the_settings_remedy_names_the_environment_not_a_dotenv_file() -> None:
    assert ".env" not in entry.SETTINGS_REMEDY
    assert "environment" in entry.SETTINGS_REMEDY


def test_the_page_in_error_mode_asks_for_a_restart(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("PROPULSE_DB_KEY", raising=False)
    monkeypatch.setenv("PROPULSE_DATA_DIR", str(tmp_path))
    serve = CaptureServe()
    entry.main(serve, probe=Probe())

    page = serve.client().get("/").text

    assert "restart ProPulse with `uv run python -m companion start`" in page
    assert "Reloading this page runs the checks again." not in page


def test_a_relative_cv_source_is_taken_inside_the_data_dir(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PROPULSE_CV_SOURCE", "inbox/cv.docx")
    drop_cv(data_dir)
    serve = CaptureServe()

    entry.main(serve, probe=Probe())

    check = serve.client().get("/api/gate").json()["data"]["checks"][2]
    assert check["outcome"] == "pass"
    assert check["resolved"] == (data_dir / "inbox" / "cv.docx").as_posix()


def test_a_cv_source_outside_the_data_dir_is_labelled_a_container_path(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    elsewhere = tmp_path_factory.mktemp("elsewhere") / "cv.docx"
    monkeypatch.setenv("PROPULSE_CV_SOURCE", str(elsewhere))
    monkeypatch.setenv("PROPULSE_HOST_DATA_DIR", "/Users/bruno/ProPulse")
    serve = CaptureServe()

    entry.main(serve, probe=Probe())

    check = serve.client().get("/api/gate").json()["data"]["checks"][2]
    assert check["resolved"] == elsewhere.as_posix()
    assert f"{elsewhere.as_posix()} (a path inside the container)" in check["remedy"]


def test_a_host_path_is_not_labelled_a_container_path(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PROPULSE_HOST_DATA_DIR", "/Users/bruno/ProPulse")
    serve = CaptureServe()

    entry.main(serve, probe=Probe())

    remedy = serve.client().get("/api/gate").json()["data"]["checks"][2]["remedy"]
    assert "/Users/bruno/ProPulse/inbox/cv.docx," in remedy
    assert "inside the container" not in remedy


def test_the_gate_line_is_ascii_and_escapes_control_and_non_ascii() -> None:
    result = CheckResult(
        precondition=Precondition.CV_LOCATION,
        outcome=CheckOutcome.FAIL,
        resolved="C:\\Users\\Zo\u00eb\ncv.docx",
        remedy="put it\there \u2014 now",
    )

    line = observability.render_gate_line(result)

    assert line.isascii()
    assert "\n" not in line and "\t" not in line
    assert line == (
        "cv_location: fail - C:\\\\Users\\\\Zo\\xeb\\ncv.docx; remedy: put it\\there \\u2014 now"
    )

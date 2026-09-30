"""The local inference check probes every local server ``models.toml`` routes to."""

from collections.abc import Sequence
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from propulse import main as entry
from propulse.adapters.llm.probe import LMSTUDIO_PROBE_PATHS, OLLAMA_PROBE_PATHS, ProbeResult
from propulse.config.models import load_model_config
from propulse.domain.llm import LlmRole, Provider
from tests.fixtures.boot import base_env

OLLAMA = "http://ollama.test:11434"
LMSTUDIO = "http://lmstudio.test:1234"

_LOCAL_ROW = (
    '[roles.{name}]\nprovider = "{provider}"\nmodel = "{model}"\n'
    "timeout_s = 60\nmax_retries = 1\ntemperature = 0.0\nseed = 42\n"
)
_CLOUD_ROW = (
    '[roles.{name}]\nprovider = "anthropic"\nmodel = "claude-opus-5"\neffort = "medium"\n'
    "timeout_s = 60\nmax_retries = 1\n"
)
_MODELS = {"ollama": "qwen3:14b", "lmstudio": "qwen/qwen3-14b"}
OLLAMA_ADVICE = "start Ollama on the host, or set OLLAMA_BASE_URL"
LMSTUDIO_ADVICE = (
    "start LM Studio's local server on the host, or set LMSTUDIO_BASE_URL, or set "
    'provider = "ollama" in models.toml to use Ollama instead'
)


class Serve:
    def __init__(self) -> None:
        self.apps: list[FastAPI] = []

    def __call__(self, app: FastAPI) -> None:
        self.apps.append(app)

    def inference(self) -> dict[str, str]:
        [app] = self.apps
        checks = TestClient(app).get("/api/gate").json()["data"]["checks"]
        check: dict[str, str] = checks[1]
        assert check["precondition"] == "local_inference"
        return check


class Probe:
    """Answers per URL; records every URL and the paths it was asked to try.

    ``absent`` lists the models an answering server does not list; ``unreadable`` the URLs
    whose listing cannot be read.
    """

    def __init__(
        self,
        down: frozenset[str] = frozenset(),
        *,
        absent: frozenset[str] = frozenset(),
        unreadable: frozenset[str] = frozenset(),
    ) -> None:
        self.down = down
        self.absent = absent
        self.unreadable = unreadable
        self.calls: list[tuple[str, tuple[str, ...]]] = []
        self.models: list[tuple[str, ...]] = []

    def __call__(self, url: str, paths: Sequence[str], models: Sequence[str] = ()) -> ProbeResult:
        self.calls.append((url, tuple(paths)))
        self.models.append(tuple(models))
        if url in self.down:
            return ProbeResult(answered=False)
        if url in self.unreadable:
            return ProbeResult(answered=True, unreadable=True)
        missing = tuple(model for model in models if model in self.absent)
        return ProbeResult(answered=True, missing=missing)


@pytest.fixture
def data_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A keyed data directory with the CV in place and both local URLs set."""
    base_env(monkeypatch, tmp_path)
    monkeypatch.setenv("PROPULSE_CV_SOURCE", str(tmp_path / "inbox" / "cv.docx"))
    monkeypatch.setenv("OLLAMA_BASE_URL", OLLAMA)
    monkeypatch.setenv("LMSTUDIO_BASE_URL", LMSTUDIO)
    cv = tmp_path / "inbox" / "cv.docx"
    cv.parent.mkdir()
    cv.write_bytes(b"docx")
    return tmp_path


def _routing(directory: Path, providers: dict[str, str], default: str = "lmstudio") -> Path:
    """One row per role; ``providers`` overrides the provider of the named roles."""
    rows = []
    for role in LlmRole:
        provider = providers.get(role.value, default)
        if provider == "anthropic":
            rows.append(_CLOUD_ROW.format(name=role.value))
        else:
            rows.append(
                _LOCAL_ROW.format(name=role.value, provider=provider, model=_MODELS[provider])
            )
    path = directory / "models.toml"
    path.write_text("\n".join(rows), encoding="utf-8")
    return path


def test_the_shipped_routing_probes_lm_studio_only_on_its_listing_path(data_dir: Path) -> None:
    serve, probe = Serve(), Probe()

    assert entry.main(serve, probe=probe) == entry.EXIT_OK
    assert probe.calls == [(LMSTUDIO, ("/v1/models",))]

    check = serve.inference()
    assert check["outcome"] == "pass"
    assert check["resolved"] == LMSTUDIO


def test_lm_studio_down_names_its_variable_and_the_url_tried(data_dir: Path) -> None:
    serve = Serve()

    entry.main(serve, probe=Probe(down=frozenset({LMSTUDIO})))

    check = serve.inference()
    assert check["outcome"] == "fail"
    assert check["resolved"] == LMSTUDIO
    assert check["remedy"] == f"{LMSTUDIO_ADVICE}; ProPulse tried {LMSTUDIO}"
    assert 'provider = "ollama" in models.toml' in check["remedy"]


def test_mixed_routing_with_ollama_down_fails_naming_ollama(
    data_dir: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    routing = _routing(tmp_path_factory.mktemp("routing"), {"SCORER": "ollama"})
    serve, probe = Serve(), Probe(down=frozenset({OLLAMA}))

    assert entry.main(serve, probe=probe, models_path=routing) == entry.EXIT_OK
    assert probe.calls == [(OLLAMA, OLLAMA_PROBE_PATHS), (LMSTUDIO, LMSTUDIO_PROBE_PATHS)]

    check = serve.inference()
    assert check["outcome"] == "fail"
    assert check["resolved"] == f"{OLLAMA}, {LMSTUDIO}"
    assert check["remedy"] == f"{OLLAMA_ADVICE}; ProPulse tried {OLLAMA}"


def test_mixed_routing_passes_only_when_both_answer(
    data_dir: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    routing = _routing(tmp_path_factory.mktemp("routing"), {"JUDGE": "ollama"})
    serve, probe = Serve(), Probe()

    entry.main(serve, probe=probe, models_path=routing)
    assert probe.calls == [(OLLAMA, OLLAMA_PROBE_PATHS), (LMSTUDIO, LMSTUDIO_PROBE_PATHS)]

    check = serve.inference()
    assert check["outcome"] == "pass"
    assert check["resolved"] == f"{OLLAMA}, {LMSTUDIO}"


def test_mixed_routing_with_lm_studio_down_lists_both_urls_tried(
    data_dir: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    routing = _routing(tmp_path_factory.mktemp("routing"), {"JUDGE": "ollama"})
    serve = Serve()

    entry.main(serve, probe=Probe(down=frozenset({LMSTUDIO})), models_path=routing)

    check = serve.inference()
    assert check["outcome"] == "fail"
    assert check["resolved"] == f"{OLLAMA}, {LMSTUDIO}"
    assert check["remedy"] == f"{LMSTUDIO_ADVICE}; ProPulse tried {LMSTUDIO}"


def test_mixed_routing_with_both_down_names_both_in_one_remedy(
    data_dir: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    routing = _routing(tmp_path_factory.mktemp("routing"), {"JUDGE": "ollama"})
    serve, probe = Serve(), Probe(down=frozenset({OLLAMA, LMSTUDIO}))

    entry.main(serve, probe=probe, models_path=routing)
    assert probe.calls == [(OLLAMA, OLLAMA_PROBE_PATHS), (LMSTUDIO, LMSTUDIO_PROBE_PATHS)]

    check = serve.inference()
    assert check["outcome"] == "fail"
    assert check["resolved"] == f"{OLLAMA}, {LMSTUDIO}"
    assert check["remedy"] == (
        f"{OLLAMA_ADVICE}; ProPulse tried {OLLAMA}; also "
        f"{LMSTUDIO_ADVICE}; ProPulse tried {LMSTUDIO}"
    )


def test_an_ollama_only_routing_never_probes_lm_studio(
    data_dir: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    routing = _routing(tmp_path_factory.mktemp("routing"), {}, default="ollama")
    serve, probe = Serve(), Probe(down=frozenset({LMSTUDIO}))

    entry.main(serve, probe=probe, models_path=routing)
    assert probe.calls == [(OLLAMA, OLLAMA_PROBE_PATHS)]

    assert serve.inference()["outcome"] == "pass"


def test_a_cloud_only_routing_probes_nothing_and_passes(
    data_dir: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    routing = _routing(tmp_path_factory.mktemp("routing"), {}, default="anthropic")
    monkeypatch.setenv("PROPULSE_ANTHROPIC_API_KEY", "sk-ant-test")  # a hosted role needs its key
    serve, probe = Serve(), Probe()

    entry.main(serve, probe=probe, models_path=routing)

    check = serve.inference()
    assert check["outcome"] == "pass"
    assert check["resolved"] == entry.NO_LOCAL_PROVIDER
    assert probe.calls == []


def test_a_raising_probe_resolves_to_every_local_url(
    data_dir: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    routing = _routing(tmp_path_factory.mktemp("routing"), {"JUDGE": "ollama"})

    def exploding(url: str, paths: Sequence[str], models: Sequence[str] = ()) -> ProbeResult:
        raise RuntimeError("boom")

    serve = Serve()
    entry.main(serve, probe=exploding, models_path=routing)

    check = serve.inference()
    assert check["outcome"] == "fail"
    assert check["resolved"] == f"{OLLAMA}, {LMSTUDIO}"
    assert "RuntimeError" in check["remedy"]


def test_an_lmstudio_row_without_a_seed_fails_at_boot_naming_the_role(
    data_dir: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]
) -> None:
    routing = _routing(tmp_path_factory.mktemp("routing"), {})
    text = routing.read_text(encoding="utf-8")
    scorer = text.index("[roles.SCORER]")
    seed = text.index("seed = 42\n", scorer)
    routing.write_text(text[:seed] + text[seed + len("seed = 42\n") :], encoding="utf-8")
    serve = Serve()

    assert entry.main(serve, probe=Probe(), models_path=routing) == 5

    assert serve.apps == []
    err = capsys.readouterr().err
    assert "SCORER" in err
    assert "seed" in err
    assert "lmstudio" in err


def test_the_gate_command_probes_the_routed_servers(
    data_dir: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]
) -> None:
    assert entry.main(Serve(), probe=Probe()) == entry.EXIT_OK  # creates the store
    capsys.readouterr()
    routing = _routing(tmp_path_factory.mktemp("routing"), {"SCORER": "ollama"})

    code = entry.main(
        Serve(), argv=["gate"], probe=Probe(down=frozenset({OLLAMA})), models_path=routing
    )

    assert code == entry.EXIT_NOT_GREEN
    lines = capsys.readouterr().out.splitlines()
    assert lines[2].startswith("cv_location: blocked")  # the hosted roles' line follows it
    assert lines[1] == (
        f"local_inference: fail - {OLLAMA}, {LMSTUDIO}; remedy: {OLLAMA_ADVICE}; "
        f"ProPulse tried {OLLAMA}"
    )


def test_the_gate_asks_each_server_for_every_model_its_rows_name(data_dir: Path) -> None:
    serve, probe = Serve(), Probe()

    entry.main(serve, probe=probe)

    shipped = load_model_config()
    expected = tuple(
        dict.fromkeys(r.model for r in shipped.rows.values() if r.provider is Provider.LMSTUDIO)
    )
    assert probe.models == [expected]


def _two_lmstudio_models(directory: Path) -> Path:
    """The Ollama JUDGE routing, with SCORER on a second LM Studio model."""
    routing = _routing(directory, {"JUDGE": "ollama"})
    text = routing.read_text(encoding="utf-8")
    scorer = text.index("[roles.SCORER]")
    at = text.index(_MODELS["lmstudio"], scorer)
    routing.write_text(
        text[:at] + "other/model" + text[at + len(_MODELS["lmstudio"]) :], encoding="utf-8"
    )
    return routing


def test_every_model_missing_from_a_listing_is_named(
    data_dir: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    routing = _two_lmstudio_models(tmp_path_factory.mktemp("routing"))
    serve = Serve()
    probe = Probe(absent=frozenset({"other/model", _MODELS["lmstudio"], _MODELS["ollama"]}))

    entry.main(serve, probe=probe, models_path=routing)

    check = serve.inference()
    assert check["outcome"] == "fail"
    assert check["resolved"] == f"{OLLAMA}, {LMSTUDIO}"
    assert check["remedy"] == (
        f"Ollama does not list {_MODELS['ollama']}: pull each with `ollama pull <model>`, or "
        f"edit models.toml to a model `ollama list` shows; ProPulse tried {OLLAMA}; also "
        f"LM Studio does not list other/model, {_MODELS['lmstudio']}: download each in LM "
        "Studio, or edit models.toml to an identifier LM Studio lists; ProPulse tried "
        f"{LMSTUDIO}"
    )


def test_a_listed_model_passes_while_a_missing_one_fails(data_dir: Path) -> None:
    serve = Serve()

    entry.main(serve, probe=Probe(absent=frozenset({"not/routed"})))

    assert serve.inference()["outcome"] == "pass"


def test_an_unreadable_listing_fails_naming_the_variable(data_dir: Path) -> None:
    serve = Serve()

    entry.main(serve, probe=Probe(unreadable=frozenset({LMSTUDIO})))

    check = serve.inference()
    assert check["outcome"] == "fail"
    assert check["remedy"] == (
        "LM Studio's model listing could not be read: check that LMSTUDIO_BASE_URL points at "
        f"LM Studio's local server; ProPulse tried {LMSTUDIO}"
    )


def test_the_gate_command_refuses_an_invalid_routing(
    data_dir: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]
) -> None:
    routing = tmp_path_factory.mktemp("routing") / "models.toml"
    routing.write_text("not toml [", encoding="utf-8")
    probe = Probe()

    code = entry.main(Serve(), argv=["gate"], probe=probe, models_path=routing)

    assert code == entry.EXIT_MODEL_CONFIG_INVALID
    assert "models.toml" in capsys.readouterr().err
    assert probe.calls == []


def test_every_local_provider_has_a_server_entry() -> None:
    local = {provider for provider in Provider if provider.is_local}

    assert set(entry.LOCAL_SERVERS) == local
    entry.check_local_servers(entry.LOCAL_SERVERS)


def test_a_missing_server_entry_is_refused_naming_the_provider() -> None:
    partial = {Provider.OLLAMA: entry.LOCAL_SERVERS[Provider.OLLAMA]}

    with pytest.raises(RuntimeError, match="lmstudio"):
        entry.check_local_servers(partial)


def test_the_url_shown_is_the_origin_never_a_path_or_credentials(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = "http://bruno:secret@lmstudio.test:1234/v1"
    monkeypatch.setenv("LMSTUDIO_BASE_URL", raw)
    serve, probe = Serve(), Probe(down=frozenset({raw}))

    entry.main(serve, probe=probe)

    check = serve.inference()
    assert probe.calls == [(raw, LMSTUDIO_PROBE_PATHS)]
    assert check["resolved"] == LMSTUDIO
    assert check["remedy"] == f"{LMSTUDIO_ADVICE}; ProPulse tried {LMSTUDIO}"
    assert "secret" not in str(check) and "/v1" not in str(check)


def test_a_url_without_a_scheme_is_named_not_a_url(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LMSTUDIO_BASE_URL", "lmstudio.test:1234")
    serve = Serve()

    entry.main(serve, probe=Probe(down=frozenset({"lmstudio.test:1234"})))

    check = serve.inference()
    assert check["outcome"] == "fail"
    assert check["resolved"] == "LMSTUDIO_BASE_URL (not an http(s) URL)"
    assert check["remedy"].startswith("LMSTUDIO_BASE_URL is not an http(s) URL: ")
    assert "start LM Studio" not in check["remedy"]


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "[::1]"])
def test_a_loopback_url_that_does_not_answer_points_at_the_host(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    url = f"http://{host}:1234"
    monkeypatch.setenv("LMSTUDIO_BASE_URL", url)
    serve = Serve()

    entry.main(serve, probe=Probe(down=frozenset({url})))

    remedy = serve.inference()["remedy"]
    assert remedy.startswith("inside the container localhost is the container: ")
    assert "host.docker.internal" in remedy and remedy.endswith(f"ProPulse tried {url}")


def test_a_loopback_url_that_answers_passes(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LMSTUDIO_BASE_URL", "http://localhost:1234")
    serve = Serve()

    entry.main(serve, probe=Probe())

    assert serve.inference()["outcome"] == "pass"

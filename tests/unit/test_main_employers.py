"""Stories 8.1 and 8.2 at boot: an invalid registry or careers.toml exits 5; valid ones boot."""

import shutil
from pathlib import Path

import pytest

from propulse import main as entry
from propulse.config.settings import DB_FILE_NAME, Settings
from tests.fixtures.boot import CaptureServe, Probe, base_env

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = REPO_ROOT / "config" / "employers.example.toml"
LINKEDIN_ENTRY = (
    '[[employer]]\nname = "X"\naliases = ["X"]\nkind = "generic"\n'
    'sitemaps = ["https://www.linkedin.com/sitemap.xml"]\n'
)
LINKEDIN_REMEDY = (
    "config/employers.toml: entry 'X' points at linkedin.com, a job board ProPulse never "
    "reads: remove it\n"
)


@pytest.fixture
def data_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    return base_env(monkeypatch, tmp_path / "data")


def _registry(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, text: str | None) -> Path:
    path = tmp_path / "config" / "employers.toml"
    path.parent.mkdir()
    if text is None:
        shutil.copyfile(EXAMPLE, path)
    else:
        path.write_text(text, encoding="utf-8")
    monkeypatch.setenv("PROPULSE_EMPLOYERS_PATH", str(path))
    return path


def test_the_settings_read_the_registry_path_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = _registry(monkeypatch, tmp_path, "")

    assert Settings().employers_path == path


def test_serving_with_an_invalid_registry_exits_5_before_any_store(
    data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _registry(monkeypatch, tmp_path, LINKEDIN_ENTRY)
    serve = CaptureServe()

    assert entry.main(serve, probe=Probe()) == entry.EXIT_MODEL_CONFIG_INVALID

    assert serve.apps == []
    assert not (data_dir / DB_FILE_NAME).exists()
    assert capsys.readouterr().err == LINKEDIN_REMEDY


def test_an_invalid_registry_exits_5_even_without_a_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("PROPULSE_DB_KEY", raising=False)
    _registry(monkeypatch, tmp_path, "[[employer]\n")
    serve = CaptureServe()

    assert entry.main(serve, probe=Probe()) == entry.EXIT_MODEL_CONFIG_INVALID

    assert serve.apps == []
    assert capsys.readouterr().err.startswith("config/employers.toml: is not valid TOML")


def test_the_gate_command_refuses_an_invalid_registry(
    data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _registry(monkeypatch, tmp_path, LINKEDIN_ENTRY)
    probe = Probe()

    assert entry.main(argv=["gate"], probe=probe) == entry.EXIT_MODEL_CONFIG_INVALID

    assert probe.urls == []
    out, err = capsys.readouterr()
    assert out == ""
    assert err == LINKEDIN_REMEDY


def test_the_gate_command_loads_the_shipped_example(
    data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _registry(monkeypatch, tmp_path, None)

    code = entry.main(argv=["gate"], probe=Probe())

    assert code == entry.EXIT_NOT_GREEN  # no store yet: the registry itself loaded
    _, err = capsys.readouterr()
    assert "employers.toml" not in err


def test_the_gate_command_runs_without_a_registry(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert not Settings().employers_path.exists()  # the unit conftest points it nowhere

    assert entry.main(argv=["gate"], probe=Probe()) == entry.EXIT_NOT_GREEN

    assert "employers.toml" not in capsys.readouterr().err


def test_serving_with_an_invalid_careers_toml_exits_5_before_any_store(
    data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "careers.toml"
    bad.write_text("min_interval_seconds = 0.1\n", encoding="utf-8")
    serve = CaptureServe()

    code = entry._serve(  # noqa: SLF001 - the one seam that takes the settings path
        Settings(), serve, Probe(), careers_path=bad
    )

    assert code == entry.EXIT_MODEL_CONFIG_INVALID
    assert serve.apps == []
    assert not (data_dir / DB_FILE_NAME).exists()
    assert capsys.readouterr().err.startswith("careers.toml: ")

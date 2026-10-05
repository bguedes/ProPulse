"""Story 8.6b: the hosts accepted in the app since the last ToS-drift run, read from a temporary
encrypted store. Nothing of the user's is read and no request is sent."""

import importlib.util
import secrets
import socket
import sys
from pathlib import Path
from types import ModuleType
from uuid import UUID

import pytest

from propulse.adapters.store import (
    StoreEmployerRegistry,
    StoreSessions,
    build_engine,
    run_migrations,
)
from propulse.domain.employers import AtsKind, Employer
from propulse.domain.registry_proposals import (
    DeclarationAction,
    MatchedPosting,
    NewDeclaration,
    Provenance,
)

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
EVIDENCE = (MatchedPosting(UUID(int=1), "AI Architect", "Paris", "https://x.example/1", 1000),)
CHECKLIST = """# ToS-drift checklist

## Hosts

| Date | Host |
| --- | --- |
| 2999-12-31 | not a run: another table |

## Log

| Date | Who | Hosts checked | Finding | Action |
| --- | --- | --- | --- | --- |
| 2026-10-03 | Story 8.5 | all | ok | created |
| 2026-10-04 | Reviewer | all | ok | none |
"""


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


script = _load("accepted_hosts")


def _accept(store: StoreEmployerRegistry, entry: Employer) -> UUID:
    return store.add_declaration(
        NewDeclaration(
            action=DeclarationAction.ACCEPTED,
            provenance=Provenance.URL,
            company=entry.name,
            entry=entry,
            evidence=EVIDENCE,
        )
    ).id


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    key = secrets.token_hex(32)
    folder = tmp_path / "data"
    folder.mkdir()
    engine = build_engine(folder / "propulse.db", key)
    try:
        run_migrations(engine)
        store = StoreEmployerRegistry(StoreSessions(engine))
        _accept(
            store,
            Employer(
                name="Fabrikam",
                aliases=("Fabrikam",),
                kind=AtsKind.WORKDAY,
                host="fabrikam.wd3.myworkdayjobs.com",
                tenant="fabrikam",
                sites=("Fabrikam_Careers",),
            ),
        )
        _accept(store, Employer(name="Acme", aliases=("Acme",), kind=AtsKind.LEVER, board="acme"))
        gone = _accept(
            store,
            Employer(
                name="Gone", aliases=("Gone",), kind=AtsKind.GENERIC, host="careers.gone.example"
            ),
        )
        store.add_declaration(
            NewDeclaration(
                action=DeclarationAction.REVOKED,
                provenance=Provenance.URL,
                company="Gone",
                entry=Employer(
                    name="Gone",
                    aliases=("Gone",),
                    kind=AtsKind.GENERIC,
                    host="careers.gone.example",
                ),
                entry_id=gone,
            )
        )
    finally:
        engine.dispose()
    monkeypatch.setenv("PROPULSE_DB_KEY", key)
    monkeypatch.setenv("PROPULSE_HOST_DATA_DIR", str(folder))
    return folder


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("the script sent a request")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)


def test_the_last_logged_run_is_the_latest_dated_row() -> None:
    assert script.last_logged_run(CHECKLIST) == "2026-10-04"
    assert script.last_logged_run("# no log yet\n") is None


def test_every_active_accepted_host_is_listed_and_nothing_is_sent(
    data_dir: Path, no_network: None, capsys: pytest.CaptureFixture[str]
) -> None:
    assert script.main(["--all"]) == 0

    out = capsys.readouterr().out.splitlines()
    assert len(out) == 3
    assert out[0].startswith("fabrikam.wd3.myworkdayjobs.com  workday  Fabrikam  accepted ")
    assert out[0].endswith("https://fabrikam.wd3.myworkdayjobs.com/robots.txt")
    assert "revoked" not in out[0]
    assert out[1].startswith("careers.gone.example  generic  Gone  accepted ")
    assert " revoked " in out[1]  # accepted and revoked within the window: still listed
    assert out[2] == "2 host(s) accepted in the app ever"
    assert "acme" not in "\n".join(out)  # a board adds no host


def test_the_default_window_starts_at_the_checklists_last_run(
    data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    checklist = tmp_path / "checklist.md"
    checklist.write_text(CHECKLIST.replace("2026-10-04", "2999-01-01"), encoding="utf-8")

    assert script.main([], checklist=checklist) == 0

    assert capsys.readouterr().out.splitlines() == [
        "0 host(s) accepted in the app since 2999-01-01"
    ]


def test_since_lists_the_hosts_accepted_from_that_day(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert script.main(["--since", "2000-01-01"]) == 0

    assert capsys.readouterr().out.splitlines()[-1] == (
        "2 host(s) accepted in the app since 2000-01-01"
    )


def test_a_malformed_day_is_a_usage_error() -> None:
    with pytest.raises(SystemExit) as raised:
        script.main(["--since", "yesterday"])

    assert raised.value.code == 2


def test_no_store_is_a_usage_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PROPULSE_HOST_DATA_DIR", str(tmp_path / "nowhere"))

    assert script.main(["--all"]) == 2

    assert "no store at" in capsys.readouterr().err


def test_a_data_directory_that_cannot_be_resolved_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import companion.launcher as launcher

    def broken(env: object) -> Path:
        raise RuntimeError("no home directory")

    monkeypatch.setattr(launcher, "resolve_host_data_dir", broken)

    assert script.main(["--all"]) == 2

    assert "data directory could not be resolved" in capsys.readouterr().err


def test_only_the_run_log_section_is_searched_for_the_last_run() -> None:
    assert script.last_logged_run(CHECKLIST) == "2026-10-04"
    assert script.last_logged_run("| 2026-10-04 | x |\n") is None  # no Log section

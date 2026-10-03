"""Story 8.5: the capture script's trimming keeps each answer's shape, and reads nothing itself."""

import importlib.util
import json
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType

import pytest

from propulse.domain.employers import AtsKind, Employer, EmployerRegistry
from tests.unit.adapters.careers.readers import FakeRun

ROOT = Path(__file__).resolve().parents[3]
SCRIPT_PATH = ROOT / "scripts" / "capture_careers_fixtures.py"


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("capture_careers_fixtures", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


SCRIPT = _script()


def _urlset(*locs: str) -> bytes:
    entries = "".join(f"<url><loc>{loc}</loc></url>" for loc in locs)
    return f'<?xml version="1.0"?><urlset xmlns="x">{entries}</urlset>'.encode()


def test_a_urlset_keeps_its_first_postings_and_a_few_others() -> None:
    postings = [f"https://a/job/{n}" for n in range(SCRIPT.MAX_POSTINGS + 5)]
    others = [f"https://a/page/{n}" for n in range(SCRIPT.MAX_OTHERS + 2)]

    trimmed = SCRIPT.trim_sitemap(_urlset(*others, *postings), lambda u: "/job/" in u)

    assert trimmed.startswith(b'<?xml version="1.0"?><urlset xmlns="x">')
    assert trimmed.endswith(b"</urlset>")
    assert trimmed.count(b"/job/") == SCRIPT.MAX_POSTINGS
    assert trimmed.count(b"/page/") == SCRIPT.MAX_OTHERS


def test_a_sitemap_index_is_kept_whole() -> None:
    index = b"<sitemapindex><sitemap><loc>https://a/1.xml</loc></sitemap></sitemapindex>"

    assert SCRIPT.trim_sitemap(index, lambda u: False) == index


def test_jobs_are_cut_where_the_answer_lists_them() -> None:
    listed = json.dumps({"total": 9, "jobs": list(range(9))}).encode()
    top = json.dumps(list(range(9))).encode()

    assert json.loads(SCRIPT.trim_jobs(listed, "jobs", 2)) == {"total": 9, "jobs": [0, 1]}
    assert json.loads(SCRIPT.trim_jobs(top, None, 3)) == [0, 1, 2]


def test_line_endings_become_lf_and_a_page_token_is_redacted() -> None:
    page = b'<p>a</p>\r\n<script>{"csrfToken":"42abc"}</script>\r\n'

    assert SCRIPT.lf(page) == b'<p>a</p>\n<script>{"csrfToken":"redacted"}</script>\n'


def test_an_unreadable_board_has_no_job() -> None:
    assert SCRIPT._jobs(b"<html>") == []  # noqa: SLF001
    assert SCRIPT._jobs(b'{"jobs": [{"title": "A"}, 3]}') == [{"title": "A"}]  # noqa: SLF001


def test_a_body_that_is_not_json_is_kept_as_it_came() -> None:
    assert SCRIPT.trim_jobs(b"<html>down</html>", "jobs") == b"<html>down</html>"


def test_a_source_that_raises_is_recorded_and_the_run_goes_on(tmp_path: Path) -> None:
    capture = SCRIPT.Capture(FakeRun(), tmp_path)

    def broken() -> bool:
        raise KeyError("x")

    capture.attempt("Thales", broken)
    capture.attempt("BCG", lambda: True)

    assert capture.failed == ["Thales"]


def test_an_entry_without_its_identifiers_is_not_refreshed(tmp_path: Path) -> None:
    capture = SCRIPT.Capture(FakeRun(), tmp_path)
    workday = Employer(
        name="W", aliases=("W",), kind=AtsKind.WORKDAY, host="w.wd1.myworkdayjobs.com"
    )
    phenom = Employer(name="P", aliases=("P",), kind=AtsKind.PHENOM)

    assert capture.employer(workday) is False
    assert capture.employer(phenom) is False


def test_a_board_answering_odd_shapes_is_not_refreshed(tmp_path: Path) -> None:
    run = FakeRun(
        pages={
            "https://api.lever.co/v0/postings/mistral?mode=json": b"<html>",
            "https://api.lever.co/v0/postings/spotify?mode=json": b'{"jobs": "none"}',
            "https://api.lever.co/v0/postings/palantir?mode=json": b"[]",
        }
    )

    assert SCRIPT.Capture(run, tmp_path).board(AtsKind.LEVER) is False


class _Fetcher:
    def __init__(self, *args: object, **kwargs: object) -> None:
        self.script = FakeRun()

    @contextmanager
    def run(self, run_key: str) -> Iterator[FakeRun]:
        yield self.script


def test_a_run_with_failures_exits_1_and_keeps_their_manifest_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    previous = {"thales_child.xml": {"url": "https://careers.thalesgroup.com/fr/fr/sitemap1.xml"}}
    (tmp_path / SCRIPT.MANIFEST).write_text(
        json.dumps({"captured_at": "2026-10-03", "files": previous}), encoding="utf-8"
    )
    thales = Employer(
        name="Thales",
        aliases=("Thales",),
        kind=AtsKind.PHENOM,
        sitemaps=("https://careers.thalesgroup.com/fr/fr/sitemap_index.xml",),
    )
    monkeypatch.setattr(SCRIPT, "OUT_DIR", tmp_path)
    monkeypatch.setattr(SCRIPT, "HttpCareersFetcher", _Fetcher)
    monkeypatch.setattr(SCRIPT, "_registry", lambda: EmployerRegistry((thales,)))

    assert SCRIPT.main(["thales", "bcg"]) == 1  # every read is a 404; BCG is not declared

    out = capsys.readouterr().out
    assert "not refreshed: BCG, Thales" in out
    kept = json.loads((tmp_path / SCRIPT.MANIFEST).read_text(encoding="utf-8"))["files"]
    assert kept == previous

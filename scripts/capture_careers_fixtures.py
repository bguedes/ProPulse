"""Capture the careers readers' contract fixtures from the live sources (story 8.5).

Every request goes through :class:`HttpCareersFetcher`, with its whole discipline (GET only but
the Workday search, the declared hosts only, ``robots.txt`` obeyed, a second between two
requests to one host, the per-host cap) and its ``careers.fetch.run`` audit entry, printed on
stdout. No new request kind is sent. About twenty polite reads:

- for Capgemini, Accenture, BCG and Thales (``config/employers.toml``, else the example): one
  index page (a sitemap index is followed to the first child listing a posting) and one
  posting; for Accenture also one ``/wday/cxs`` search page and the posting's detail JSON;
- for Greenhouse, Lever and Ashby, which no registry employer uses: the public board of a
  registry-free company (the first of :data:`BOARDS` that answers), and one posting.

Bodies are written to ``tests/fixtures/careers/captured/`` with a ``manifest.json`` naming each
file's URL. A page's anonymous ``csrfToken`` is redacted. Lists are trimmed to keep the files
small (:data:`MAX_POSTINGS` posting entries, :data:`MAX_OTHERS` others, :data:`MAX_JOBS` jobs);
their shape is kept as captured. Line endings become LF. Run it again when a reader changes,
then update the contract tests.

What it writes is real employers' postings and stays private: never commit it as captured.
Anonymise it first, by the procedure in ``tests/fixtures/careers/captured/ANONYMISED.md``
(fictitious names, ``.example`` hosts, renumbered ids, fictitious posting bodies), and run
``tests/unit/adapters/careers/test_captured_anonymised.py`` before committing (story 7.4). Which
real employer each fictitious name stands for is kept only locally, in
``tests/fixtures/careers/captured/MAPPING.local.md`` (git-ignored, ``*.local.md``); never
commit that key.

An empty board answer is skipped for the next candidate. Usage, everything or only some::

    uv run python scripts/capture_careers_fixtures.py
    uv run python scripts/capture_careers_fixtures.py lever
"""

import json
import re
import sys
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Final

ROOT: Final = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from propulse.adapters.careers.boards import BOARDS as BOARD_READERS  # noqa: E402
from propulse.adapters.careers.fetcher import JSON_TYPE, HttpCareersFetcher  # noqa: E402
from propulse.adapters.careers.postings import (  # noqa: E402
    greenhouse_job_id,
    lever_posting_id,
    workday_posting_url,
)
from propulse.adapters.careers.sitemaps import (  # noqa: E402
    RULES,
    SITEMAP_INDEX,
    parse_sitemap,
    workday_sitemap_url,
)
from propulse.config.careers import load_careers_config  # noqa: E402
from propulse.config.employers import DEFAULT_EMPLOYERS_PATH, load_employers  # noqa: E402
from propulse.domain.careers import FetchResult  # noqa: E402
from propulse.domain.employers import AtsKind, Employer, EmployerRegistry  # noqa: E402
from propulse.domain.hashing import short_hash  # noqa: E402
from propulse.ports.careers import CareersRun  # noqa: E402

OUT_DIR: Final = ROOT / "tests" / "fixtures" / "careers" / "captured"
EXAMPLE_PATH: Final = ROOT / "config" / "employers.example.toml"
CAPTURED_EMPLOYERS: Final = ("Capgemini", "Accenture", "BCG", "Thales")
BOARDS: Final = {
    AtsKind.GREENHOUSE: ("gitlab", "datadog"),
    AtsKind.LEVER: ("mistral", "spotify", "palantir"),
    AtsKind.ASHBY: ("openai", "ramp"),
}
"""Public boards of registry-free companies, tried in order: no registry employer uses them."""
MAX_POSTINGS: Final = 25
MAX_OTHERS: Final = 3
MAX_JOBS: Final = 10
MAX_ASHBY_JOBS: Final = 3
MAX_CHILDREN: Final = 3
SEARCH_TEXT: Final = "Architect"
MANIFEST: Final = "manifest.json"
_ENTRY: Final = re.compile(rb"<(url|sitemap)\b[^>]*>.*?</\1>", re.DOTALL)
_TOKEN: Final = re.compile(rb'("csrfToken"\s*:\s*")[^"]*(")')

type Manifest = dict[str, dict[str, str]]


def lf(body: bytes) -> bytes:
    """``body`` with LF line endings and any anonymous page ``csrfToken`` redacted."""
    return _TOKEN.sub(rb"\1redacted\2", body.replace(b"\r\n", b"\n"))


def trim_sitemap(body: bytes, is_posting: Callable[[str], bool]) -> bytes:
    """A ``urlset`` with its first posting entries and a few others; an index is kept whole."""
    entries = list(_ENTRY.finditer(body))
    if not entries or entries[0].group(1) == b"sitemap":
        return body
    kept: list[bytes] = []
    postings = others = 0
    for entry in entries:
        loc = re.search(rb"<loc>\s*(.*?)\s*</loc>", entry.group(0), re.DOTALL)
        url = loc.group(1).decode("utf-8", "replace") if loc else ""
        if is_posting(url) and postings < MAX_POSTINGS:
            postings += 1
            kept.append(entry.group(0))
        elif not is_posting(url) and others < MAX_OTHERS:
            others += 1
            kept.append(entry.group(0))
    head, tail = body[: entries[0].start()], body[entries[-1].end() :]
    return head + b"\n".join(kept) + tail


def trim_jobs(body: bytes, key: str | None, limit: int = MAX_JOBS) -> bytes:
    """A JSON list of jobs (at ``key``, or the top-level list) cut to its first ``limit``.

    A body that is not JSON is kept as it came.
    """
    try:
        document = json.loads(body)
    except ValueError:
        return body
    if key is None and isinstance(document, list):
        document = document[:limit]
    elif key is not None and isinstance(document, dict) and isinstance(document.get(key), list):
        document = {**document, key: document[key][:limit]}
    return json.dumps(document, ensure_ascii=False, indent=1).encode("utf-8") + b"\n"


class Capture:
    """Writes each body read, and the manifest naming its URL."""

    def __init__(self, run: CareersRun, out: Path) -> None:
        """Bind the capture to a run and the output directory."""
        self.run = run
        self.out = out
        self.manifest: Manifest = {}
        self.failed: list[str] = []

    def attempt(self, source: str, capture: Callable[[], bool]) -> None:
        """Run one source's capture; a failure or an error is recorded, never raised."""
        try:
            refreshed = capture()
        except Exception as err:  # noqa: BLE001 - one source must never end the run
            print(f"{'error':>18}  {source}: {type(err).__name__}")  # noqa: T201 - a CLI
            refreshed = False
        if not refreshed:
            self.failed.append(source)

    def save(self, name: str, fetched: FetchResult, body: bytes | None = None) -> bytes | None:
        """Write ``body`` (the fetched body by default) as ``name``; ``None`` when not ``ok``."""
        print(f"{fetched.status.value:>18}  {fetched.url}")  # noqa: T201 - a CLI
        if not fetched.ok or fetched.body is None:
            return None
        data = lf(fetched.body if body is None else body)
        (self.out / name).write_bytes(data)
        self.manifest[name] = {"url": fetched.url}
        return fetched.body

    def sitemap(self, prefix: str, url: str, kind: AtsKind) -> str | None:
        """Save the sitemap at ``url`` (and a child listing a posting); its first posting URL."""
        rule = RULES[kind]

        def is_posting(candidate: str) -> bool:
            return rule(candidate) is not None

        fetched = self.run.get_sitemap(url)
        parsed = parse_sitemap(fetched.body) if fetched.ok and fetched.body else None
        if not isinstance(parsed, tuple):
            self.save(f"{prefix}_sitemap.xml", fetched)
            return None
        root, urls = parsed
        if root != SITEMAP_INDEX:
            self.save(
                f"{prefix}_sitemap.xml", fetched, trim_sitemap(fetched.body or b"", is_posting)
            )
            return next((u for u in urls if is_posting(u)), None)
        self.save(f"{prefix}_sitemap.xml", fetched)
        for child in urls[:MAX_CHILDREN]:
            read = self.run.get_sitemap(child)
            listed = parse_sitemap(read.body) if read.ok and read.body else None
            if isinstance(listed, tuple) and any(is_posting(u) for u in listed[1]):
                self.save(f"{prefix}_child.xml", read, trim_sitemap(read.body or b"", is_posting))
                return next(u for u in listed[1] if is_posting(u))
            print(f"{'no posting':>18}  {child}")  # noqa: T201 - a CLI
        return None

    def employer(self, employer: Employer) -> bool:
        """Capture one registry employer's index and one posting; whether all were read."""
        prefix = employer.name.casefold()
        if employer.kind is AtsKind.WORKDAY:
            return self._workday(prefix, employer)
        if employer.kind not in RULES or not employer.sitemaps:
            return False
        posting = self.sitemap(prefix, employer.sitemaps[0], employer.kind)
        if posting is None:
            return False
        return self.save(f"{prefix}_posting.html", self.run.get(posting)) is not None

    def _workday(self, prefix: str, employer: Employer) -> bool:
        if not employer.host or not employer.tenant or not employer.sites:
            return False
        site = employer.sites[0]
        posting = self.sitemap(prefix, workday_sitemap_url(employer.host, site), AtsKind.WORKDAY)
        search = self.run.post_workday_search(employer.host, employer.tenant, site, SEARCH_TEXT, 0)
        body = search.body if search.ok and search.body else None
        searched = self.save(f"{prefix}_cxs.json", search, None if body is None else _cxs(body))
        detail = None if posting is None else workday_posting_url(employer, posting)
        if detail is None:
            return False
        read = self.save(f"{prefix}_detail.json", self.run.get(detail, accept=JSON_TYPE))
        return searched is not None and read is not None

    def board(self, kind: AtsKind) -> bool:
        """Capture the first answering public board of ``kind``, and one of its postings."""
        list_url, _, _ = BOARD_READERS[kind]
        for slug in BOARDS[kind]:
            fetched = self.run.get(list_url(slug))
            if not fetched.ok or fetched.body is None:
                self.save(f"{kind.value}_board.json", fetched)
                continue
            if not _jobs(fetched.body):
                print(f"{'empty board':>18}  {fetched.url}")  # noqa: T201 - a CLI
                continue
            limit = MAX_ASHBY_JOBS if kind is AtsKind.ASHBY else MAX_JOBS
            key = None if kind is AtsKind.LEVER else "jobs"
            self.save(f"{kind.value}_board.json", fetched, trim_jobs(fetched.body, key, limit))
            self.manifest[f"{kind.value}_board.json"]["board"] = slug
            return self._board_posting(kind, slug, fetched.body)
        return False

    def _board_posting(self, kind: AtsKind, slug: str, body: bytes) -> bool:
        """Read one posting of the board; Ashby's is read from the board list itself."""
        if kind is AtsKind.ASHBY:
            return True
        first = _jobs(body)[0]
        if kind is AtsKind.GREENHOUSE:
            job_id = greenhouse_job_id(str(first.get("absolute_url", "")))
            if job_id is None:
                return False
            url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{job_id}"
            return self.save("greenhouse_posting.json", self.run.get(url)) is not None
        board = Employer(name=slug, aliases=(slug,), kind=kind, board=slug)
        posting_id = lever_posting_id(board, str(first.get("hostedUrl", "")))
        if posting_id is None:
            return False
        url = f"https://api.lever.co/v0/postings/{slug}/{posting_id}"
        return self.save("lever_posting.json", self.run.get(url)) is not None


def _jobs(body: bytes) -> list[dict[str, object]]:
    """The jobs of a board answer: its top-level list, or its ``jobs``; none when unreadable."""
    try:
        document: object = json.loads(body)
    except ValueError:
        return []
    jobs = document.get("jobs", []) if isinstance(document, dict) else document
    return [job for job in jobs if isinstance(job, dict)] if isinstance(jobs, list) else []


def _cxs(body: bytes) -> bytes:
    """A search page with its first jobs only; ``total`` kept as announced."""
    return trim_jobs(body, "jobPostings", 5)


def _version() -> str:
    try:
        return version("propulse")
    except PackageNotFoundError:
        return "unknown"


def _registry() -> EmployerRegistry:
    path = DEFAULT_EMPLOYERS_PATH if DEFAULT_EMPLOYERS_PATH.exists() else EXAMPLE_PATH
    return load_employers(path)


def main(argv: list[str] | None = None) -> int:
    """Capture every fixture, or only those named in ``argv``.

    One source that fails, or raises, never stops the others: it is named at the end, and its
    previous manifest entries are kept.

    Args:
        argv: Employer names or board kinds (``lever``) to capture again; all when empty.

    Returns:
        0 when every expected source was refreshed; 1 otherwise.
    """
    only = {name.casefold() for name in (sys.argv[1:] if argv is None else argv)}
    registry = _registry()
    expected = [n for n in CAPTURED_EMPLOYERS if not only or n.casefold() in only]
    wanted = [e for e in registry.employers if e.name in expected]
    missing = [n for n in expected if n not in {e.name for e in wanted}]
    kinds = [kind for kind in BOARDS if not only or kind.value in only]
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    key = short_hash(f"capture|{datetime.now(UTC).isoformat()}")
    with tempfile.TemporaryDirectory() as cache:
        fetcher = HttpCareersFetcher(
            registry, load_careers_config(), Path(cache), version=_version()
        )
        with fetcher.run(key) as run:
            capture = Capture(run, OUT_DIR)
            for employer in wanted:
                capture.attempt(employer.name, partial(capture.employer, employer))
            for kind in kinds:
                capture.attempt(kind.value, partial(capture.board, kind))
    write_manifest(OUT_DIR / MANIFEST, capture.manifest)
    failed = [*missing, *capture.failed]
    if failed:
        print(f"not refreshed: {', '.join(failed)}")  # noqa: T201 - a CLI
        return 1
    return 0


def write_manifest(path: Path, refreshed: Manifest) -> None:
    """Write the manifest: the previous entries, then those of the files just refreshed."""
    try:
        previous = json.loads(path.read_bytes())["files"] if path.exists() else {}
    except (ValueError, KeyError, TypeError):
        previous = {}
    files = {**previous, **refreshed}
    captured = {"captured_at": datetime.now(UTC).strftime("%Y-%m-%d"), "files": files}
    path.write_bytes((json.dumps(captured, indent=2, sort_keys=True) + "\n").encode("utf-8"))


if __name__ == "__main__":
    raise SystemExit(main())

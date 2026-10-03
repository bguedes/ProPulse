"""Story 8.5: every careers reader, contract-tested against what its source answered live.

Each reader reads its captured fixture (``scripts/capture_careers_fixtures.py``) into postings
or a posting with text; and each reads a changed shape derived from that fixture into a
``degraded`` health with its named cause, never into an empty ``ok``. No network is used.
"""

from collections.abc import Callable
from pathlib import Path

import pytest

from propulse.adapters.careers.boards import read_board
from propulse.adapters.careers.fetcher import JSON_TYPE
from propulse.adapters.careers.postings import read_posting
from propulse.adapters.careers.sitemaps import RULES, SITEMAP_INDEX, parse_sitemap, read_sitemap
from propulse.adapters.careers.workday_search import search
from propulse.config.employers import load_employers
from propulse.domain.careers import (
    NO_PARSED_POSTINGS,
    NO_POSTING_URLS,
    POSTING_UNPARSEABLE,
    WRONG_SHAPE,
    HealthStatus,
    IndexStatus,
    detail_health,
    health_of,
)
from propulse.domain.employers import AtsKind, Employer
from propulse.domain.postings import ReadStatus
from tests.unit.adapters.careers.captured import (
    EMPTY_URLSET,
    board,
    body,
    candidate,
    changed_page_ld,
    changed_page_shell,
    changed_sitemap,
    ok,
    renamed,
    url,
    without,
)
from tests.unit.adapters.careers.readers import FakeRun

EXAMPLE = Path(__file__).resolve().parents[4] / "config" / "employers.example.toml"
REGISTRY = {entry.name: entry for entry in load_employers(EXAMPLE).employers}
ACCENTURE = REGISTRY["Accenture"]
MIN_TEXT = 200
"""A real posting reads into more text than this."""
DEGRADED_POSTING = (HealthStatus.DEGRADED, POSTING_UNPARSEABLE)


def _employer(name: str) -> Employer:
    return REGISTRY[name]


# ----------------------------------------------------------------------- sitemaps (index)

SITEMAPS = [
    ("thales_child.xml", AtsKind.PHENOM),
    ("bcg_child.xml", AtsKind.PHENOM),
    ("capgemini_sitemap.xml", AtsKind.SUCCESSFACTORS),
    ("accenture_sitemap.xml", AtsKind.WORKDAY),
]


@pytest.mark.parametrize(("name", "kind"), SITEMAPS)
def test_a_captured_sitemap_reads_into_postings(name: str, kind: AtsKind) -> None:
    run = FakeRun(pages={url(name): body(name)})

    result = read_sitemap(run, "employer", url(name), RULES[kind])

    assert result.status is IndexStatus.OK
    assert len(result.postings) >= 10
    assert all(posting.title and posting.url.startswith("https://") for posting in result.postings)
    assert health_of(result) == (HealthStatus.OK, None)


def test_the_workday_sitemap_reads_each_posting_location() -> None:
    name = "accenture_sitemap.xml"

    result = read_sitemap(
        FakeRun(pages={url(name): body(name)}), "A", url(name), RULES[AtsKind.WORKDAY]
    )

    assert all(posting.location for posting in result.postings)


@pytest.mark.parametrize("prefix", ["thales", "bcg"])
def test_a_captured_phenom_index_lists_its_child_and_reads_through_it(prefix: str) -> None:
    index, child = f"{prefix}_sitemap.xml", f"{prefix}_child.xml"
    parsed = parse_sitemap(body(index))
    assert isinstance(parsed, tuple)
    kind, children = parsed
    assert kind == SITEMAP_INDEX
    assert url(child) in children
    pages: dict[str, bytes] = dict.fromkeys(children, EMPTY_URLSET)
    run = FakeRun(pages={**pages, url(index): body(index), url(child): body(child)})

    result = read_sitemap(run, prefix, url(index), RULES[AtsKind.PHENOM])

    assert result.status is IndexStatus.OK
    assert len(result.postings) >= 10


@pytest.mark.parametrize(("name", "kind"), SITEMAPS)
def test_a_changed_sitemap_is_degraded_no_posting_urls(name: str, kind: AtsKind) -> None:
    run = FakeRun(pages={url(name): changed_sitemap(name)})

    result = read_sitemap(run, "employer", url(name), RULES[kind])

    assert (result.status, result.cause) == (IndexStatus.EMPTY, NO_POSTING_URLS)
    assert health_of(result) == (HealthStatus.DEGRADED, NO_POSTING_URLS)


# ----------------------------------------------------------------------- pages (detail)

PAGES = [
    ("thales_posting.html", "Thales"),
    ("bcg_posting.html", "BCG"),
    ("capgemini_posting.html", "Capgemini"),
]


@pytest.mark.parametrize(("name", "employer"), PAGES)
def test_a_captured_posting_page_reads_into_text(name: str, employer: str) -> None:
    run = FakeRun(pages={url(name): ok(url(name), body(name))})

    read = read_posting(run, _employer(employer), candidate(url(name)))

    assert read.status is ReadStatus.OK
    assert read.description_length > MIN_TEXT
    assert read.apply_url is not None and read.apply_url.startswith("https://")
    assert detail_health(read.status, read.cause) == (HealthStatus.OK, None)


@pytest.mark.parametrize(("name", "employer"), PAGES[:2])
def test_a_phenom_page_without_its_job_posting_is_degraded(name: str, employer: str) -> None:
    run = FakeRun(pages={url(name): ok(url(name), changed_page_ld(name))})

    read = read_posting(run, _employer(employer), candidate(url(name)))

    assert read.status is ReadStatus.UNPARSEABLE
    assert detail_health(read.status, read.cause) == DEGRADED_POSTING


def test_a_successfactors_page_rendered_client_side_is_degraded() -> None:
    name = "capgemini_posting.html"
    run = FakeRun(pages={url(name): ok(url(name), changed_page_shell(name))})

    read = read_posting(run, _employer("Capgemini"), candidate(url(name)))

    assert read.status is ReadStatus.UNPARSEABLE
    assert detail_health(read.status, read.cause) == DEGRADED_POSTING


# ----------------------------------------------------------------------- Workday detail and search


def _workday_posting() -> str:
    """The public URL whose ``/wday/cxs`` JSON was captured."""
    detail = url("accenture_detail.json")
    return detail.replace("/wday/cxs/accenture/", "/")


def _workday_run(answer: bytes) -> FakeRun:
    return FakeRun(pages={url("accenture_detail.json"): ok(url("accenture_detail.json"), answer)})


def test_a_captured_workday_detail_reads_into_text() -> None:
    run = _workday_run(body("accenture_detail.json"))

    read = read_posting(run, ACCENTURE, candidate(_workday_posting()))

    assert read.status is ReadStatus.OK
    assert read.description_length > MIN_TEXT
    assert run.accepts == [JSON_TYPE]


def test_a_changed_workday_detail_is_degraded() -> None:
    changed = renamed("accenture_detail.json", "jobPostingInfo", "postingInfo")

    read = read_posting(_workday_run(changed), ACCENTURE, candidate(_workday_posting()))

    assert (read.status, read.cause) == (ReadStatus.UNPARSEABLE, WRONG_SHAPE)
    assert detail_health(read.status, read.cause) == DEGRADED_POSTING


def _cxs(answer: bytes) -> FakeRun:
    return FakeRun(
        search_answer=lambda call: ok(url("accenture_cxs.json"), answer, "application/json")
    )


def test_a_captured_workday_search_reads_into_postings() -> None:
    result = search(_cxs(body("accenture_cxs.json")), ACCENTURE, ACCENTURE.sites[0], "Architect")

    assert result.status is IndexStatus.OK
    assert len(result.postings) == 5
    assert all(p.url.startswith(f"https://{ACCENTURE.host}/") for p in result.postings)
    assert health_of(result) == (HealthStatus.OK, None)


def test_a_changed_workday_search_is_degraded_no_parsed_postings() -> None:
    changed = without("accenture_cxs.json", "externalPath", inside="jobPostings")

    result = search(_cxs(changed), ACCENTURE, ACCENTURE.sites[0], "Architect")

    assert (result.status, result.cause) == (IndexStatus.UNPARSEABLE, NO_PARSED_POSTINGS)
    assert health_of(result) == (HealthStatus.DEGRADED, NO_PARSED_POSTINGS)


# ----------------------------------------------------------------------- public ATS boards

BOARD_FIELDS = [
    (AtsKind.GREENHOUSE, "absolute_url", "jobs"),
    (AtsKind.LEVER, "hostedUrl", None),
    (AtsKind.ASHBY, "jobUrl", "jobs"),
]


@pytest.mark.parametrize("kind", [AtsKind.GREENHOUSE, AtsKind.LEVER, AtsKind.ASHBY])
def test_a_captured_board_reads_into_postings(kind: AtsKind) -> None:
    name = f"{kind.value}_board.json"

    result = read_board(FakeRun(pages={url(name): body(name)}), board(kind))

    assert result.status is IndexStatus.OK
    assert len(result.postings) >= 3
    assert health_of(result) == (HealthStatus.OK, None)


@pytest.mark.parametrize(("kind", "field", "inside"), BOARD_FIELDS)
def test_a_changed_board_is_degraded_wrong_shape(
    kind: AtsKind, field: str, inside: str | None
) -> None:
    name = f"{kind.value}_board.json"
    changed = renamed(name, field, "link", inside=inside)

    result = read_board(FakeRun(pages={url(name): changed}), board(kind))

    assert (result.status, result.cause) == (IndexStatus.UNPARSEABLE, WRONG_SHAPE)
    assert health_of(result) == (HealthStatus.DEGRADED, WRONG_SHAPE)


def _board_posting(kind: AtsKind) -> tuple[str, str]:
    """The captured posting's public URL, and the API URL its detail was read from."""
    name = f"{kind.value}_board.json"
    first = read_board(FakeRun(pages={url(name): body(name)}), board(kind))
    public = first.postings[0].url
    if kind is AtsKind.ASHBY:
        return public, url("ashby_board.json")
    return public, url(f"{kind.value}_posting.json")


DETAILS = [
    (AtsKind.GREENHOUSE, "greenhouse_posting.json"),
    (AtsKind.LEVER, "lever_posting.json"),
    (AtsKind.ASHBY, "ashby_board.json"),
]


@pytest.mark.parametrize(("kind", "name"), DETAILS)
def test_a_captured_board_posting_reads_into_text(kind: AtsKind, name: str) -> None:
    public, api = _board_posting(kind)

    read = read_posting(FakeRun(pages={api: body(name)}), board(kind), candidate(public))

    assert read.status is ReadStatus.OK
    assert read.description_length > MIN_TEXT
    assert detail_health(read.status, read.cause) == (HealthStatus.OK, None)


CHANGED_DETAILS: list[tuple[AtsKind, Callable[[], bytes]]] = [
    (AtsKind.GREENHOUSE, lambda: without("greenhouse_posting.json", "content")),
    (AtsKind.LEVER, lambda: without("lever_posting.json", "descriptionPlain", "lists")),
    (
        AtsKind.ASHBY,
        lambda: renamed("ashby_board.json", "jobs", "postings"),
    ),
]


@pytest.mark.parametrize(("kind", "changed"), CHANGED_DETAILS)
def test_a_changed_board_posting_is_degraded(kind: AtsKind, changed: Callable[[], bytes]) -> None:
    public, api = _board_posting(kind)

    read = read_posting(FakeRun(pages={api: changed()}), board(kind), candidate(public))

    assert read.status is ReadStatus.UNPARSEABLE
    assert detail_health(read.status, read.cause) == DEGRADED_POSTING

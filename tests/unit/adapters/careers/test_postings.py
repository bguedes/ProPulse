"""The posting readers (story 8.4a), one per ATS kind, on hand-written fixtures."""

import json

import pytest

from propulse.adapters.careers.postings import (
    ashby_job_key,
    find_job_posting,
    greenhouse_job_id,
    lever_posting_id,
    read_posting,
    workday_posting_url,
)
from propulse.domain.careers import FetchResult, FetchStatus
from propulse.domain.employers import AtsKind, Employer
from propulse.domain.postings import (
    MAX_DESCRIPTION_LENGTH,
    NO_JOB_POSTING,
    PostingRead,
    ReadStatus,
)
from propulse.domain.resolution import Candidate
from tests.unit.adapters.careers.readers import (
    ACCENTURE,
    ASHBY,
    BCG,
    CAPGEMINI,
    FIXTURES,
    GREENHOUSE,
    LEVER,
    FakeRun,
    failed,
)

POSTINGS = FIXTURES / "postings"
THALES = Employer(
    name="Thales",
    aliases=("Thales",),
    kind=AtsKind.PHENOM,
    sitemaps=("https://careers.thalesgroup.com/fr/fr/sitemap_index.xml",),
)
THALES_URL = "https://careers.thalesgroup.com/fr/fr/job/R0281234/Architecte-IA"
BCG_URL = "https://careers.bcg.com/global/en/job/123/AI-Engineer"
CAPGEMINI_URL = "https://careers.capgemini.com/job/Paris-Data-Architect/1234/"
WORKDAY_URL = "https://accenture.wd103.myworkdayjobs.com/AccentureCareers/job/Paris/AI-Architect_R1"
WORKDAY_API = (
    "https://accenture.wd103.myworkdayjobs.com/wday/cxs/accenture/AccentureCareers"
    "/job/Paris/AI-Architect_R1"
)
GREENHOUSE_URL = "https://boards.greenhouse.io/acme/jobs/4012345"
GREENHOUSE_API = "https://boards-api.greenhouse.io/v1/boards/acme/jobs/4012345"
LEVER_URL = "https://jobs.lever.co/acme/5b1f0e2a-0000-4000-8000-000000000001"
LEVER_API = "https://api.lever.co/v0/postings/acme/5b1f0e2a-0000-4000-8000-000000000001"
ASHBY_URL = "https://jobs.ashbyhq.com/acme/0d2c6c1e-0000-4000-8000-000000000001"
ASHBY_API = "https://api.ashbyhq.com/posting-api/job-board/acme"


def page(name: str) -> bytes:
    return (POSTINGS / name).read_bytes()


def candidate(url: str) -> Candidate:
    return Candidate(rank=1, title="Architecte IA", location=None, url=url, similarity=1000)


def read(employer: Employer, url: str, pages: dict[str, FetchResult | bytes]) -> PostingRead:
    return read_posting(FakeRun(pages=pages), employer, candidate(url))


# ------------------------------------------------------------------------- phenom / JSON-LD


def test_phenom_json_ld() -> None:
    result = read(THALES, THALES_URL, {THALES_URL: page("phenom_job.html")})

    assert result.status is ReadStatus.OK
    assert result.description == (
        "Rejoignez l'équipe IA générative de Thales.\n\n"
        "Concevoir des architectures RAG\nAccompagner l'avant-vente"
    )
    assert (
        result.apply_url == "https://careers.thalesgroup.com/fr/fr/job/R0281234/Architecte-IA/apply"
    )
    assert "Rendered text" not in (result.description or "")


def test_json_ld_in_a_graph_with_an_escaped_description() -> None:
    result = read(BCG, BCG_URL, {BCG_URL: page("graph_job.html")})

    assert (result.status, result.description, result.apply_url) == (
        ReadStatus.OK,
        "Build & ship GenAI products.",
        BCG_URL,
    )


def test_a_generic_employer_reads_like_phenom() -> None:
    generic = Employer(name="X", aliases=("X",), kind=AtsKind.GENERIC, sitemaps=("https://x/",))

    assert read(generic, THALES_URL, {THALES_URL: page("phenom_job.html")}).status is ReadStatus.OK


def test_broken_json_ld_is_unparseable_invalid_json() -> None:
    result = read(THALES, THALES_URL, {THALES_URL: page("broken_ld.html")})

    assert (result.status, result.cause, result.description) == (
        ReadStatus.UNPARSEABLE,
        "invalid_json",
        None,
    )


def test_json_ld_without_a_job_posting_is_unparseable() -> None:
    result = read(THALES, THALES_URL, {THALES_URL: page("no_job_posting.html")})

    assert (result.status, result.cause) == (ReadStatus.UNPARSEABLE, "no_job_posting")


def test_a_page_without_json_ld_is_unparseable() -> None:
    result = read(THALES, THALES_URL, {THALES_URL: b"<html><body>Hi</body></html>"})

    assert (result.status, result.cause) == (ReadStatus.UNPARSEABLE, "no_job_posting")


def test_a_job_posting_without_a_description_is_empty() -> None:
    body = b'<script type="application/ld+json">{"@type": "JobPosting", "url": "x"}</script>'

    result = read(THALES, THALES_URL, {THALES_URL: body})

    assert (result.status, result.description, result.apply_url) == (
        ReadStatus.EMPTY_DESCRIPTION,
        None,
        None,
    )


def test_a_plain_http_apply_url_falls_back_to_the_candidate() -> None:
    posting = {"@type": "JobPosting", "description": "Text", "url": "http://insecure/apply"}
    body = f'<script type="application/ld+json">{json.dumps(posting)}</script>'.encode()

    result = read(THALES, THALES_URL, {THALES_URL: body})

    assert result.apply_url == THALES_URL


def test_the_page_charset_is_honoured() -> None:
    posting = {"@type": "JobPosting", "description": "Ingénieur"}
    body = f'<script type="application/ld+json">{json.dumps(posting, ensure_ascii=False)}</script>'
    fetched = FetchResult(
        THALES_URL,
        FetchStatus.OK,
        body=body.encode("latin-1"),
        content_type="text/html; charset=ISO-8859-1",
    )

    assert read(THALES, THALES_URL, {THALES_URL: fetched}).description == "Ingénieur"


def test_an_unknown_charset_falls_back_to_utf8() -> None:
    posting = {"@type": "JobPosting", "description": "Ingénieur"}
    body = f'<script type="application/ld+json">{json.dumps(posting, ensure_ascii=False)}</script>'
    fetched = FetchResult(
        THALES_URL, FetchStatus.OK, body=body.encode(), content_type="text/html; charset=nope"
    )

    assert read(THALES, THALES_URL, {THALES_URL: fetched}).description == "Ingénieur"


def test_a_fetch_failure_is_unreachable_with_the_fetch_status() -> None:
    pages: dict[str, FetchResult | bytes] = {
        THALES_URL: failed(THALES_URL, FetchStatus.ROBOTS_DISALLOWED)
    }

    result = read(THALES, THALES_URL, pages)

    assert (result.status, result.cause) == (ReadStatus.UNREACHABLE, "robots_disallowed")


def test_the_description_is_capped_like_a_paste() -> None:
    posting = {"@type": "JobPosting", "description": "x" * (MAX_DESCRIPTION_LENGTH + 50)}
    body = f'<script type="application/ld+json">{json.dumps(posting)}</script>'.encode()

    result = read(THALES, THALES_URL, {THALES_URL: body})

    assert result.description_length == MAX_DESCRIPTION_LENGTH


@pytest.mark.parametrize(
    ("document", "found"),
    [
        ({"@type": "JobPosting"}, True),
        ({"@type": "http://schema.org/JobPosting"}, True),
        ([{"@type": "Thing"}, {"@type": ["Thing", "JobPosting"]}], True),
        ({"@graph": {"@type": "JobPosting"}}, True),
        ({"@graph": [[[[[[[[[[{"@type": "JobPosting"}]]]]]]]]]]}, False),  # past the depth
        ({"@type": "Organization"}, False),
        ("JobPosting", False),
    ],
)
def test_find_job_posting(document: object, found: bool) -> None:
    assert (find_job_posting(document) is not None) is found


# ------------------------------------------------------------------------- successfactors


def test_successfactors_without_json_ld_reads_the_main_text() -> None:
    result = read(CAPGEMINI, CAPGEMINI_URL, {CAPGEMINI_URL: page("successfactors_job.html")})

    assert result.status is ReadStatus.OK
    assert result.description == (
        "Data Architect\n\nVous concevrez des plateformes de données sur le cloud.\n\n"
        "Azure, OCI\nGouvernance"
    )
    assert result.apply_url == CAPGEMINI_URL


def test_successfactors_without_main_reads_the_body_minus_its_chrome() -> None:
    result = read(CAPGEMINI, CAPGEMINI_URL, {CAPGEMINI_URL: page("successfactors_body.html")})

    assert (result.status, result.description) == (ReadStatus.OK, "Architecte cloud & data")


def test_successfactors_with_no_job_posting_and_no_text_is_unparseable() -> None:
    result = read(CAPGEMINI, CAPGEMINI_URL, {CAPGEMINI_URL: page("successfactors_empty.html")})

    assert (result.status, result.cause) == (ReadStatus.UNPARSEABLE, NO_JOB_POSTING)


def test_successfactors_prefers_json_ld() -> None:
    result = read(CAPGEMINI, CAPGEMINI_URL, {CAPGEMINI_URL: page("phenom_job.html")})

    assert result.description is not None
    assert result.description.startswith("Rejoignez")


def test_successfactors_unreachable() -> None:
    result = read(CAPGEMINI, CAPGEMINI_URL, {})

    assert (result.status, result.cause) == (ReadStatus.UNREACHABLE, "http_error")


# ------------------------------------------------------------------------- workday


def test_workday_reads_the_cxs_json_with_accept_json() -> None:
    run = FakeRun(pages={WORKDAY_API: page("workday_job.json")})

    result = read_posting(run, ACCENTURE, candidate(WORKDAY_URL))

    assert run.reads == [WORKDAY_API]
    assert run.accepts == ["application/json"]
    assert result.status is ReadStatus.OK
    assert result.description == (
        "About the role\n\nDesign GenAI solutions for clients.\n\nRAG\nAgents"
    )
    assert result.apply_url == WORKDAY_URL


def test_workday_without_an_external_url_applies_at_the_candidate() -> None:
    body = json.dumps({"jobPostingInfo": {"jobDescription": "<p>Text</p>"}}).encode()

    result = read(ACCENTURE, WORKDAY_URL, {WORKDAY_API: body})

    assert (result.description, result.apply_url) == ("Text", WORKDAY_URL)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (WORKDAY_URL, WORKDAY_API),
        (
            "https://accenture.wd103.myworkdayjobs.com/en-US/AccentureLeadershipCareers/job/Lyon/Lead_R2?q=1",
            "https://accenture.wd103.myworkdayjobs.com/wday/cxs/accenture/AccentureLeadershipCareers/job/Lyon/Lead_R2",
        ),
        ("https://accenture.wd103.myworkdayjobs.com/NotDeclared/job/Paris/X_R1", None),
        ("https://other.wd3.myworkdayjobs.com/AccentureCareers/job/Paris/X_R1", None),
        ("http://accenture.wd103.myworkdayjobs.com/AccentureCareers/job/Paris/X_R1", None),
        ("https://accenture.wd103.myworkdayjobs.com/AccentureCareers", None),
        ("https://accenture.wd103.myworkdayjobs.com/job/Paris/X_R1", None),
        ("https://accenture.wd103.myworkdayjobs.com/AccentureCareers/job", None),
        ("https://[::1/AccentureCareers/job/x", None),
    ],
)
def test_workday_posting_url(url: str, expected: str | None) -> None:
    assert workday_posting_url(ACCENTURE, url) == expected


def test_workday_posting_url_needs_a_host_and_tenant() -> None:
    bare = Employer(name="W", aliases=("W",), kind=AtsKind.WORKDAY, sites=("AccentureCareers",))

    assert workday_posting_url(bare, WORKDAY_URL) is None


def test_workday_with_no_derivable_path_is_unparseable() -> None:
    run = FakeRun()

    result = read_posting(run, ACCENTURE, candidate("https://elsewhere.example/job/1"))

    assert (result.status, result.cause) == (ReadStatus.UNPARSEABLE, "no_posting_id")
    assert run.reads == []


@pytest.mark.parametrize(
    ("body", "cause"),
    [
        (b"not json", "invalid_json"),
        (b'{"jobPostingInfo": {}}', "wrong_shape"),
        (b"[]", "wrong_shape"),
    ],
)
def test_workday_wrong_answers_are_unparseable(body: bytes, cause: str) -> None:
    result = read(ACCENTURE, WORKDAY_URL, {WORKDAY_API: body})

    assert (result.status, result.cause) == (ReadStatus.UNPARSEABLE, cause)


def test_workday_unreachable() -> None:
    result = read(ACCENTURE, WORKDAY_URL, {})

    assert (result.status, result.cause) == (ReadStatus.UNREACHABLE, "http_error")


# ------------------------------------------------------------------------- greenhouse


def test_greenhouse_reads_the_escaped_content() -> None:
    run = FakeRun(pages={GREENHOUSE_API: page("greenhouse_job.json")})

    result = read_posting(run, GREENHOUSE, candidate(GREENHOUSE_URL))

    assert run.reads == [GREENHOUSE_API]
    assert run.accepts == [None]  # only the Workday read names an Accept
    assert (result.status, result.description, result.apply_url) == (
        ReadStatus.OK,
        "Acme builds GenAI platforms.\n\nPython & Docker",
        GREENHOUSE_URL,
    )


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (GREENHOUSE_URL, "4012345"),
        ("https://job-boards.greenhouse.io/acme/jobs/77", "77"),
        ("https://acme.com/careers/open?gh_jid=4012345", "4012345"),
        ("https://acme.com/careers/open?gh_jid=abc", None),
        ("https://boards.greenhouse.io/acme/jobs/", None),
        ("https://boards.greenhouse.io/acme", None),
        ("http://boards.greenhouse.io/acme/jobs/1", None),
    ],
)
def test_greenhouse_job_id(url: str, expected: str | None) -> None:
    assert greenhouse_job_id(url) == expected


def test_greenhouse_without_an_id_is_unparseable_and_sends_nothing() -> None:
    run = FakeRun()

    result = read_posting(run, GREENHOUSE, candidate("https://boards.greenhouse.io/acme"))

    assert (result.status, result.cause) == (ReadStatus.UNPARSEABLE, "no_posting_id")
    assert run.reads == []


def test_greenhouse_without_content_is_unparseable() -> None:
    result = read(GREENHOUSE, GREENHOUSE_URL, {GREENHOUSE_API: b'{"title": "x"}'})

    assert (result.status, result.cause) == (ReadStatus.UNPARSEABLE, "wrong_shape")


# ------------------------------------------------------------------------- lever


def test_lever_reads_the_plain_description_and_its_lists() -> None:
    result = read(LEVER, LEVER_URL, {LEVER_API: page("lever_posting.json")})

    assert result.status is ReadStatus.OK
    assert result.description == (
        "Acme helps teams ship AI.\n\nYou will lead pre-sales architecture.\n\n"
        "What you will do\nDesign RAG systems\nRun workshops\n\n"
        "About you\nCloud architecture"
    )
    assert result.apply_url == f"{LEVER_URL}/apply"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (LEVER_URL, "5b1f0e2a-0000-4000-8000-000000000001"),
        (f"{LEVER_URL}/apply", "5b1f0e2a-0000-4000-8000-000000000001"),
        ("https://jobs.lever.co/other/5b1f0e2a", None),
        ("https://jobs.lever.co/acme", None),
        ("https://jobs.lever.co/acme/%2e%2e", None),
    ],
)
def test_lever_posting_id(url: str, expected: str | None) -> None:
    assert lever_posting_id(LEVER, url) == expected


def test_lever_without_an_id_is_unparseable() -> None:
    result = read(LEVER, "https://jobs.lever.co/acme", {})

    assert (result.status, result.cause) == (ReadStatus.UNPARSEABLE, "no_posting_id")


@pytest.mark.parametrize("body", [b"[]", b'{"text": "x"}'])
def test_lever_wrong_shape(body: bytes) -> None:
    result = read(LEVER, LEVER_URL, {LEVER_API: body})

    assert (result.status, result.cause) == (ReadStatus.UNPARSEABLE, "wrong_shape")


def test_lever_lists_alone_are_enough() -> None:
    body = json.dumps({"lists": [{"text": "Role", "content": "<li>Do it</li>"}, "junk"]}).encode()

    result = read(LEVER, LEVER_URL, {LEVER_API: body})

    assert (result.description, result.apply_url) == ("Role\nDo it", LEVER_URL)


def test_lever_lists_that_are_not_a_list_are_ignored() -> None:
    body = json.dumps({"descriptionPlain": "Plain", "lists": "nope"}).encode()

    assert read(LEVER, LEVER_URL, {LEVER_API: body}).description == "Plain"


# ------------------------------------------------------------------------- ashby


def test_ashby_finds_the_candidate_in_the_board_list() -> None:
    result = read(ASHBY, ASHBY_URL, {ASHBY_API: page("ashby_board.json")})

    assert (result.status, result.description, result.apply_url) == (
        ReadStatus.OK,
        "Deploy GenAI with customers.\n\nOn site in Paris.",
        f"{ASHBY_URL}/application",
    )


@pytest.mark.parametrize(
    "pasted",
    [
        f"{ASHBY_URL}?utm_source=linkedin",
        f"{ASHBY_URL}#apply",
        f"{ASHBY_URL}/",
        f"{ASHBY_URL}/application",
        f"{ASHBY_URL}/application/?utm=x",
        ASHBY_URL.replace("jobs.ashbyhq.com", "JOBS.ashbyhq.com"),
    ],
)
def test_ashby_matches_a_pasted_url_once_normalised(pasted: str) -> None:
    result = read(ASHBY, pasted, {ASHBY_API: page("ashby_board.json")})

    assert (result.status, result.url) == (ReadStatus.OK, pasted)
    assert result.description == "Deploy GenAI with customers.\n\nOn site in Paris."


def test_ashby_job_key_refuses_what_is_no_url() -> None:
    assert ashby_job_key("not a url") is None
    assert ashby_job_key("https://[::1") is None


def test_ashby_falls_back_to_the_plain_description() -> None:
    url = "https://jobs.ashbyhq.com/acme/0d2c6c1e-0000-4000-8000-000000000002"

    result = read(ASHBY, url, {ASHBY_API: page("ashby_board.json")})

    assert (result.description, result.apply_url) == ("Run the office.", url)


def test_ashby_posting_no_longer_listed() -> None:
    result = read(
        ASHBY, "https://jobs.ashbyhq.com/acme/gone", {ASHBY_API: page("ashby_board.json")}
    )

    assert (result.status, result.cause) == (ReadStatus.UNPARSEABLE, "posting_not_listed")


def test_ashby_wrong_shape() -> None:
    result = read(ASHBY, ASHBY_URL, {ASHBY_API: b'{"jobs": {}}'})

    assert (result.status, result.cause) == (ReadStatus.UNPARSEABLE, "wrong_shape")


@pytest.mark.parametrize("kind", [AtsKind.GREENHOUSE, AtsKind.LEVER, AtsKind.ASHBY])
def test_a_board_kind_without_a_board_is_unparseable(kind: AtsKind) -> None:
    run = FakeRun()
    employer = Employer(name="Acme", aliases=("Acme",), kind=kind)

    result = read_posting(run, employer, candidate(GREENHOUSE_URL))

    assert (result.status, result.cause) == (ReadStatus.UNPARSEABLE, "no_posting_id")
    assert run.reads == []


# ------------------------------------------------------------------------- review fixes


@pytest.mark.parametrize(
    "url",
    [
        "https://acme.com/careers/open?gh_jid=١٢٣",  # Arabic-Indic digits
        "https://boards.greenhouse.io/acme/jobs/²³",  # superscripts pass isdigit()
    ],
)
def test_greenhouse_job_id_refuses_non_ascii_digits(url: str) -> None:
    assert greenhouse_job_id(url) is None


def _ld(*documents: object) -> bytes:
    return "".join(
        f'<script type="application/ld+json">{json.dumps(document)}</script>'
        for document in documents
    ).encode()


def test_a_job_posting_without_text_does_not_hide_a_later_full_one() -> None:
    bare = {"@type": "JobPosting", "title": "Architecte IA"}
    full = {"@type": "JobPosting", "description": "<p>Full text</p>", "url": f"{THALES_URL}/a"}

    in_two_blocks = read(THALES, THALES_URL, {THALES_URL: _ld(bare, full)})
    in_one_list = read(THALES, THALES_URL, {THALES_URL: _ld([bare, full])})

    for result in (in_two_blocks, in_one_list):
        assert (result.status, result.description, result.apply_url) == (
            ReadStatus.OK,
            "Full text",
            f"{THALES_URL}/a",
        )


def test_job_postings_none_of_which_has_text_are_empty() -> None:
    bare = {"@type": "JobPosting", "description": "<p> </p>"}

    result = read(THALES, THALES_URL, {THALES_URL: _ld(bare, {"@type": "JobPosting"})})

    assert result.status is ReadStatus.EMPTY_DESCRIPTION


def test_a_job_posting_nested_under_a_property_is_found() -> None:
    page_ = {
        "@type": "WebPage",
        "mainEntity": {"@type": "JobPosting", "description": "Nested text"},
    }

    result = read(THALES, THALES_URL, {THALES_URL: _ld(page_)})

    assert (result.status, result.description) == (ReadStatus.OK, "Nested text")


def test_a_nested_job_posting_past_the_depth_limit_is_not_found() -> None:
    document: object = {"@type": "JobPosting"}
    for _ in range(10):
        document = {"mainEntity": document}

    assert find_job_posting(document) is None


# ------------------------------------------------------------- the publication day (9.3)


def test_json_ld_gives_its_date_posted() -> None:
    result = read(THALES, THALES_URL, {THALES_URL: page("phenom_job.html")})

    assert result.published == "2026-09-28"


def _with(name: str, **fields: object) -> bytes:
    document = json.loads(page(name))
    return json.dumps({**document, **fields}).encode()


def test_greenhouse_gives_its_first_publication() -> None:
    pages = {
        GREENHOUSE_API: _with("greenhouse_job.json", first_published="2026-09-21T10:00:00-04:00")
    }

    assert read(GREENHOUSE, GREENHOUSE_URL, pages).published == "2026-09-21"
    assert (
        read(GREENHOUSE, GREENHOUSE_URL, {GREENHOUSE_API: page("greenhouse_job.json")}).published
        is None
    )


def test_lever_gives_its_creation_in_milliseconds() -> None:
    pages = {LEVER_API: _with("lever_posting.json", createdAt=1758326400000)}

    assert read(LEVER, LEVER_URL, pages).published == "2025-09-20"


def test_workday_gives_its_start_date() -> None:
    document = json.loads(page("workday_job.json"))
    document["jobPostingInfo"]["startDate"] = "2026-09-15"
    pages = {WORKDAY_API: json.dumps(document).encode()}

    assert read(ACCENTURE, WORKDAY_URL, pages).published == "2026-09-15"

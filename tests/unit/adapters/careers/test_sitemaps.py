"""Story 8.3a: a sitemap (or an index, one level down) becomes the postings it lists.

Hand-written fixtures under ``tests/fixtures/careers``, read through a scripted run; one test per
sitemap row of the spec's matrix at least. No network is used.
"""

import pytest

from propulse.adapters.careers.sitemaps import (
    RULES,
    SITEMAP_INDEX,
    URLSET,
    deslug,
    generic_posting,
    parse_sitemap,
    phenom_posting,
    read_sitemap,
    successfactors_posting,
    workday_posting,
    workday_sitemap_url,
)
from propulse.domain.careers import (
    INVALID_XML,
    NESTED_INDEX_SKIPPED,
    NO_POSTING_URLS,
    NOT_A_SITEMAP,
    SOURCE_EMPTY,
    FetchStatus,
    IndexStatus,
    PostingRef,
)
from propulse.domain.employers import AtsKind
from tests.unit.adapters.careers.readers import (
    ACCENTURE_SITEMAP,
    BCG_CHILD_1,
    BCG_CHILD_2,
    BCG_INDEX,
    CAPGEMINI_SITEMAP,
    WORKDAY_HOST,
    FakeRun,
    failed,
    fixture,
)

PLATINION = PostingRef(
    "BCG Platinion Senior AI Tech Architect",
    None,
    "https://careers.bcg.com/global/en/job/56542/BCG-Platinion-Senior-AI-Tech-Architect",
)


def _bcg_run() -> FakeRun:
    return FakeRun(
        pages={
            BCG_INDEX: fixture("phenom_index.xml"),
            BCG_CHILD_1: fixture("phenom_urlset_1.xml"),
            BCG_CHILD_2: fixture("phenom_urlset_2.xml"),
        }
    )


# --------------------------------------------------------------------------- matrix rows


def test_a_phenom_index_is_followed_to_its_urlsets_and_only_job_urls_are_postings() -> None:
    run = _bcg_run()

    result = read_sitemap(run, "BCG", BCG_INDEX, RULES[AtsKind.PHENOM])

    assert result.status is IndexStatus.OK
    assert result.cause is None
    assert result.employer == "BCG"
    assert result.postings == (
        PLATINION,
        PostingRef(
            "Data & AI Lead, BCG X",
            None,
            "https://careers.bcg.com/global/en/job/57001/Data-%26-AI-Lead%2C-BCG-X",
        ),
    )  # the repeated posting is listed once; the non-job pages are ignored
    assert run.reads == [BCG_INDEX, BCG_CHILD_1, BCG_CHILD_2]


def test_a_workday_sitemap_gives_title_and_location_without_the_requisition() -> None:
    run = FakeRun(pages={ACCENTURE_SITEMAP: fixture("workday_sitemap.xml")})

    result = read_sitemap(run, "Accenture", ACCENTURE_SITEMAP, RULES[AtsKind.WORKDAY])

    assert result.status is IndexStatus.OK
    assert [(p.title, p.location) for p in result.postings] == [
        ("AI Architect", "Paris"),
        ("Data Platform Lead", "Lyon"),
    ]
    assert result.postings[0].url == (
        f"https://{WORKDAY_HOST}/AccentureCareers/job/Paris/AI-Architect_R00333731"
    )


def test_a_successfactors_sitemap_gives_the_title_from_the_slug_and_no_location() -> None:
    run = FakeRun(pages={CAPGEMINI_SITEMAP: fixture("successfactors_sitemap.xml")})

    result = read_sitemap(run, "Capgemini", CAPGEMINI_SITEMAP, RULES[AtsKind.SUCCESSFACTORS])

    assert result.status is IndexStatus.OK
    assert result.postings == (
        PostingRef(
            "Paris Architecte Data",
            None,
            "https://careers.capgemini.com/job/Paris-Architecte-Data/123/",
        ),
        PostingRef(
            "Architecte Solution IA Générative",
            None,
            "https://careers.capgemini.com/job/Architecte-Solution-IA-G%C3%A9n%C3%A9rative/456/",
        ),
    )


@pytest.mark.parametrize("status", [FetchStatus.ROBOTS_DISALLOWED, FetchStatus.CAP_REACHED])
def test_a_sitemap_that_cannot_be_read_is_unreachable_with_the_fetch_status(
    status: FetchStatus,
) -> None:
    run = FakeRun(pages={BCG_INDEX: failed(BCG_INDEX, status)})

    result = read_sitemap(run, "BCG", BCG_INDEX, RULES[AtsKind.PHENOM])

    assert result.status is IndexStatus.UNREACHABLE
    assert result.cause == status.value
    assert result.postings == ()
    assert run.reads == [BCG_INDEX]


def test_a_child_that_cannot_be_read_ends_the_source_and_nothing_more_is_sent() -> None:
    run = _bcg_run()
    run.pages[BCG_CHILD_1] = failed(BCG_CHILD_1, FetchStatus.HOST_REFUSED)

    result = read_sitemap(run, "BCG", BCG_INDEX, RULES[AtsKind.PHENOM])

    assert result.status is IndexStatus.UNREACHABLE
    assert result.cause == "host_refused"
    assert run.reads == [BCG_INDEX, BCG_CHILD_1]  # the second child is never asked


def test_postings_found_before_a_failing_child_are_kept() -> None:
    run = _bcg_run()
    run.pages[BCG_CHILD_2] = failed(BCG_CHILD_2, FetchStatus.NETWORK_ERROR)

    result = read_sitemap(run, "BCG", BCG_INDEX, RULES[AtsKind.PHENOM])

    assert result.status is IndexStatus.UNREACHABLE
    assert result.cause == "network_error"
    assert result.postings == (PLATINION,)


def test_urls_without_a_posting_are_empty_with_a_named_cause() -> None:
    run = FakeRun(pages={BCG_INDEX: fixture("no_postings_sitemap.xml")})

    result = read_sitemap(run, "BCG", BCG_INDEX, RULES[AtsKind.PHENOM])

    assert result.status is IndexStatus.EMPTY
    assert result.cause == NO_POSTING_URLS
    assert result.degraded


def test_a_sitemap_listing_nothing_is_a_quiet_empty() -> None:
    run = FakeRun(pages={BCG_INDEX: fixture("empty_urlset.xml")})

    result = read_sitemap(run, "BCG", BCG_INDEX, RULES[AtsKind.PHENOM])

    assert result.status is IndexStatus.EMPTY
    assert result.cause == SOURCE_EMPTY
    assert not result.degraded


def test_an_empty_index_is_a_quiet_empty() -> None:
    body = b'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"/>'
    run = FakeRun(pages={BCG_INDEX: body})

    result = read_sitemap(run, "BCG", BCG_INDEX, RULES[AtsKind.PHENOM])

    assert (result.status, result.cause) == (IndexStatus.EMPTY, SOURCE_EMPTY)


def test_an_entity_expansion_is_refused_and_unparseable() -> None:
    run = FakeRun(pages={BCG_INDEX: fixture("entity_expansion.xml")})

    result = read_sitemap(run, "BCG", BCG_INDEX, RULES[AtsKind.PHENOM])

    assert result.status is IndexStatus.UNPARSEABLE
    assert result.cause == INVALID_XML
    assert result.degraded


def test_an_external_entity_is_refused() -> None:
    body = (
        b'<?xml version="1.0"?><!DOCTYPE u [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
        b"<urlset><url><loc>&x;</loc></url></urlset>"
    )

    assert parse_sitemap(body) == INVALID_XML


@pytest.mark.parametrize("body", [b"not xml", b"\x1f\x8b\x08gzip", b"<urlset>", b""])
def test_a_body_that_is_not_xml_is_unparseable(body: bytes) -> None:
    run = FakeRun(pages={BCG_INDEX: body})

    result = read_sitemap(run, "BCG", BCG_INDEX, RULES[AtsKind.PHENOM])

    assert (result.status, result.cause) == (IndexStatus.UNPARSEABLE, INVALID_XML)


def test_xml_that_is_not_a_sitemap_is_unparseable() -> None:
    run = FakeRun(pages={BCG_INDEX: b"<html><body>Welcome</body></html>"})

    result = read_sitemap(run, "BCG", BCG_INDEX, RULES[AtsKind.PHENOM])

    assert (result.status, result.cause) == (IndexStatus.UNPARSEABLE, NOT_A_SITEMAP)


def test_a_child_that_is_unparseable_ends_the_source() -> None:
    run = _bcg_run()
    run.pages[BCG_CHILD_1] = b"<oops"

    result = read_sitemap(run, "BCG", BCG_INDEX, RULES[AtsKind.PHENOM])

    assert (result.status, result.cause) == (IndexStatus.UNPARSEABLE, INVALID_XML)
    assert run.reads == [BCG_INDEX, BCG_CHILD_1]


def test_an_index_inside_an_index_is_not_followed() -> None:
    nested = "https://careers.bcg.com/global/en/nested.xml"
    run = FakeRun(
        pages={
            BCG_INDEX: (
                b"<sitemapindex><sitemap><loc>" + BCG_CHILD_1.encode() + b"</loc></sitemap>"
                b"</sitemapindex>"
            ),
            BCG_CHILD_1: (
                b"<sitemapindex><sitemap><loc>" + nested.encode() + b"</loc></sitemap>"
                b"</sitemapindex>"
            ),
        }
    )

    result = read_sitemap(run, "BCG", BCG_INDEX, RULES[AtsKind.PHENOM])

    assert run.reads == [BCG_INDEX, BCG_CHILD_1]
    assert (result.status, result.cause) == (IndexStatus.EMPTY, NESTED_INDEX_SKIPPED)


def test_a_nested_index_skipped_beside_postings_is_named() -> None:
    nested = "https://careers.bcg.com/global/en/nested.xml"
    run = _bcg_run()
    run.pages[BCG_CHILD_2] = (
        b"<sitemapindex><sitemap><loc>" + nested.encode() + b"</loc></sitemap></sitemapindex>"
    )

    result = read_sitemap(run, "BCG", BCG_INDEX, RULES[AtsKind.PHENOM])

    assert (result.status, result.cause) == (IndexStatus.OK, NESTED_INDEX_SKIPPED)
    assert result.postings == (PLATINION,)
    assert nested not in run.reads


def test_an_index_whose_children_list_nothing_is_a_quiet_empty() -> None:
    run = _bcg_run()
    run.pages[BCG_CHILD_1] = fixture("empty_urlset.xml")
    run.pages[BCG_CHILD_2] = fixture("empty_urlset.xml")

    result = read_sitemap(run, "BCG", BCG_INDEX, RULES[AtsKind.PHENOM])

    assert (result.status, result.cause) == (IndexStatus.EMPTY, SOURCE_EMPTY)
    assert not result.degraded


def test_an_index_whose_children_list_no_posting_is_degraded() -> None:
    run = _bcg_run()
    run.pages[BCG_CHILD_1] = fixture("no_postings_sitemap.xml")
    run.pages[BCG_CHILD_2] = fixture("empty_urlset.xml")

    result = read_sitemap(run, "BCG", BCG_INDEX, RULES[AtsKind.PHENOM])

    assert (result.status, result.cause) == (IndexStatus.EMPTY, NO_POSTING_URLS)


def test_a_doctype_without_entities_is_refused() -> None:
    body = b'<?xml version="1.0"?><!DOCTYPE urlset><urlset><url><loc>https://h/job/1/A</loc>'
    body += b"</url></urlset>"

    assert parse_sitemap(body) == INVALID_XML


# --------------------------------------------------------------------------- parsing


def test_parsing_ignores_namespaces_comments_and_blank_locs() -> None:
    body = (
        b"<urlset><!-- a comment --><url><loc>  https://h/job/1/A  </loc></url>"
        b"<url><loc>   </loc></url><url><lastmod>x</lastmod></url><other/></urlset>"
    )

    assert parse_sitemap(body) == (URLSET, ("https://h/job/1/A",))


def test_parsing_an_index_lists_its_children() -> None:
    assert parse_sitemap(fixture("phenom_index.xml")) == (
        SITEMAP_INDEX,
        (BCG_CHILD_1, BCG_CHILD_2),
    )


# --------------------------------------------------------------------------- per-kind rules


@pytest.mark.parametrize(
    ("segment", "words"),
    [
        ("BCG-Platinion-Senior-AI-Tech-Architect", "BCG Platinion Senior AI Tech Architect"),
        ("Data_Engineer", "Data Engineer"),
        ("Ing%C3%A9nieur--Data", "Ingénieur Data"),
        ("%20Lead%20", "Lead"),
    ],
)
def test_a_slug_reads_as_words(segment: str, words: str) -> None:
    assert deslug(segment) == words


@pytest.mark.parametrize(
    "url",
    [
        "https://careers.bcg.com/global/en/job/56542",  # no slug
        "https://careers.bcg.com/global/en/jobs/56542/Title",  # not /job/
        "http://careers.bcg.com/global/en/job/1/Title",  # not https
        "https://careers.bcg.com/global/en/job/1/---",  # a slug with no word
    ],
)
def test_phenom_ignores_what_is_not_a_posting(url: str) -> None:
    assert phenom_posting(url) is None


def test_a_workday_url_without_a_location_segment_has_no_location() -> None:
    posting = workday_posting(f"https://{WORKDAY_HOST}/AccentureCareers/job/AI-Architect_R1")

    assert posting == PostingRef(
        "AI Architect", None, f"https://{WORKDAY_HOST}/AccentureCareers/job/AI-Architect_R1"
    )


@pytest.mark.parametrize(
    ("url", "title"),
    [
        (f"https://{WORKDAY_HOST}/S/job/Paris/Lead_Architect", "Lead Architect"),  # no digit
        (f"https://{WORKDAY_HOST}/S/job/Paris/_R123", "R123"),  # nothing before the requisition
    ],
)
def test_a_workday_suffix_without_a_requisition_is_kept(url: str, title: str) -> None:
    posting = workday_posting(url)

    assert posting is not None
    assert posting.title == title


@pytest.mark.parametrize(
    "url",
    [f"https://{WORKDAY_HOST}/S/job", f"https://{WORKDAY_HOST}/S", "http://h/S/job/Paris/A_R1"],
)
def test_workday_ignores_what_is_not_a_posting(url: str) -> None:
    assert workday_posting(url) is None


@pytest.mark.parametrize("url", ["https://careers.capgemini.com/job/", "https://h/jobs/A/1/"])
def test_successfactors_ignores_what_is_not_a_posting(url: str) -> None:
    assert successfactors_posting(url) is None


def test_generic_takes_the_last_segment_under_job_or_jobs() -> None:
    assert generic_posting("https://h.example/fr/jobs/1234/architecte-data") == PostingRef(
        "architecte data", None, "https://h.example/fr/jobs/1234/architecte-data"
    )
    assert generic_posting("https://h.example/JOB/Lead") is not None
    assert generic_posting("https://h.example/jobs") is None
    assert generic_posting("https://h.example/careers/lead") is None
    assert generic_posting("https://[::1/jobs/x") is None  # an unparseable URL


def test_the_workday_sitemap_of_a_site() -> None:
    assert workday_sitemap_url(WORKDAY_HOST, "AccentureCareers") == ACCENTURE_SITEMAP

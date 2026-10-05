"""Story 8.4c: which pasted apply URL ProPulse may read, and with which registry entry."""

from uuid import UUID

import pytest

from propulse.domain.careers_urls import (
    ascii_url,
    board_employer,
    employer_for_host,
    readable_target,
    url_host,
    url_read_run_key,
)
from propulse.domain.employers import AtsKind, Employer, EmployerRegistry

THALES = Employer(
    name="Thales",
    aliases=("Thales",),
    kind=AtsKind.PHENOM,
    sitemaps=("https://careers.thalesgroup.com/fr/fr/sitemap_index.xml",),
)
ACCENTURE = Employer(
    name="Accenture",
    aliases=("Accenture",),
    kind=AtsKind.WORKDAY,
    host="accenture.wd103.myworkdayjobs.com",
    tenant="accenture",
    sites=("AccentureCareers",),
)
DECLARED_BOARD = Employer(name="Acme", aliases=("Acme",), kind=AtsKind.LEVER, board="acme")
REGISTRY = EmployerRegistry((THALES, ACCENTURE, DECLARED_BOARD))
THALES_URL = "https://careers.thalesgroup.com/fr/fr/job/R0281234/Architecte-IA"
WORKDAY_URL = "https://accenture.wd103.myworkdayjobs.com/AccentureCareers/job/Paris/AI_R1"


@pytest.mark.parametrize(
    ("url", "name", "kind", "board"),
    [
        (THALES_URL, "Thales", AtsKind.PHENOM, None),
        (WORKDAY_URL, "Accenture", AtsKind.WORKDAY, None),
        (
            "https://ACCENTURE.wd103.myworkdayjobs.com:443/x/job/y",
            "Accenture",
            AtsKind.WORKDAY,
            None,
        ),
        (
            "https://job-boards.greenhouse.io/acme/jobs/123",
            "greenhouse:acme",
            AtsKind.GREENHOUSE,
            "acme",
        ),
        (
            "https://boards.greenhouse.io/acme/jobs/123",
            "greenhouse:acme",
            AtsKind.GREENHOUSE,
            "acme",
        ),
        ("https://jobs.lever.co/acme/5b1f-1", "Acme", AtsKind.LEVER, "acme"),
        ("https://jobs.lever.co/other/5b1f-1/apply", "lever:other", AtsKind.LEVER, "other"),
        ("https://jobs.ashbyhq.com/acme/0d2c?utm=x", "ashby:acme", AtsKind.ASHBY, "acme"),
        ("https://jobs.ashbyhq.com/acme/0d2c/application", "ashby:acme", AtsKind.ASHBY, "acme"),
    ],
)
def test_a_readable_url_names_its_entry_and_is_its_own_candidate(
    url: str, name: str, kind: AtsKind, board: str | None
) -> None:
    target = readable_target(f"  {url} ", REGISTRY)

    assert target is not None
    employer, candidate = target
    assert (employer.name, employer.kind, employer.board) == (name, kind, board)
    assert (candidate.rank, candidate.url) == (1, ascii_url(url))  # the host in IDNA ASCII


@pytest.mark.parametrize(
    "url",
    [
        "https://careers.unknown.com/job/1",
        "https://www.linkedin.com/jobs/view/4012345678",
        "https://fr.indeed.com/viewjob?jk=1",
        "http://careers.thalesgroup.com/fr/fr/job/R1",
        "https://careers.thalesgroup.com:8443/fr/fr/job/R1",
        "https://user@careers.thalesgroup.com/fr/fr/job/R1",
        "https://[::1]/job",
        "https://boards.greenhouse.io/acme",
        "https://boards.greenhouse.io/embed/job_app?for=acme&token=1",
        "https://jobs.lever.co/acme",
        "https://jobs.lever.co/a%20b/1",
        "https://boards-api.greenhouse.io/v1/boards/acme/jobs/1",
        "https://api.ashbyhq.com/posting-api/job-board/acme",
        "https:///job",
        "https://careers.thalesgroup.com/job /1",
        "ftp://careers.thalesgroup.com/x",
        "https://careers.thalesgroup.com\\@evil.com/x",
        "https://careers.thalesgroup.com\\job\\1",
        "https://careers.thalesgroup.com/fr\\job",
        "https://careers%2ethalesgroup.com/fr/fr/job/R1",
        "https://evil.com%2f@careers.thalesgroup.com/x",
    ],
)
def test_an_unreadable_url_is_refused(url: str) -> None:
    assert readable_target(url, REGISTRY) is None


def test_a_job_board_is_refused_even_when_declared() -> None:
    registry = EmployerRegistry(
        (
            Employer(
                name="Bad",
                aliases=("Bad",),
                kind=AtsKind.GENERIC,
                sitemaps=("https://www.linkedin.com/sitemap.xml",),
            ),
        )
    )

    assert readable_target("https://www.linkedin.com/jobs/view/1", registry) is None


def test_hosts_are_parsed_by_hand() -> None:
    assert url_host("HTTPS://Careers.Example.com./x") == "careers.example.com"
    assert url_host("https://example.com:443?x") == "example.com"
    assert url_host("https://example.com:80/") is None
    assert employer_for_host(REGISTRY, "Careers.ThalesGroup.com.") is THALES
    assert employer_for_host(REGISTRY, "jobs.lever.co") is None
    assert board_employer("https://careers.example.com/acme/1", REGISTRY) is None


def test_the_run_key_is_16_hex_and_fresh_per_nonce() -> None:
    offer = UUID(int=7)
    first = url_read_run_key(offer, THALES_URL, UUID(int=1))

    assert len(first) == 16
    assert int(first, 16) >= 0
    assert first == url_read_run_key(offer, THALES_URL, UUID(int=1))
    assert first != url_read_run_key(offer, THALES_URL, UUID(int=2))
    assert first != url_read_run_key(UUID(int=8), THALES_URL, UUID(int=1))


def test_a_unicode_host_is_compared_and_read_in_idna_ascii() -> None:
    url = "https://Société-Générale.fr:443/offres/42?x=1"

    assert url_host(url) == "xn--socit-gnrale-eebbcb.fr"
    assert ascii_url(url) == "https://xn--socit-gnrale-eebbcb.fr/offres/42?x=1"
    assert url_host("https://faß.de/") == "xn--fa-hia.de"  # IDNA 2008: no ss mapping
    assert url_host("https://société-.fr/") is None
    assert ascii_url("http://x.com/") is None

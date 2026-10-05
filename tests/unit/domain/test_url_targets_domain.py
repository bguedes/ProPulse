"""Story 8.6b: what a pasted URL would declare, from the URL alone, or why it declares nothing."""

import pytest

from propulse.domain.employers import AtsKind
from propulse.domain.url_targets import (
    MAX_URL_LENGTH,
    UrlRefusal,
    UrlRefused,
    UrlTarget,
    classify_url,
    public_host,
    workday_site,
    workday_site_path,
)

ACCENTURE_URL = (
    "https://accenture.wd103.myworkdayjobs.com/en-US/AccentureCareers/job/Paris/"
    "Solution-Architect_R00261234"
)
TOTAL_URL = "https://jobs.totalenergies.com/fr_FR/careers/JobDetail/Architecte-Solution/71234"
CREDENTIALS_URL = "https://user:pw@careers.example.com/job"  # pragma: allowlist secret


def _target(url: str) -> UrlTarget:
    found = classify_url(url)
    assert isinstance(found, UrlTarget), found
    return found


def _refused(url: str) -> UrlRefused:
    found = classify_url(url)
    assert isinstance(found, UrlRefused), found
    return found


# --------------------------------------------------------------------------------- Workday


@pytest.mark.parametrize(
    ("url", "tenant", "site"),
    [
        (ACCENTURE_URL, "accenture", "AccentureCareers"),
        (
            "https://avanade.wd1.myworkdayjobs.com/Avanade_Careers/job/Paris-France/AI_JR1",
            "avanade",
            "Avanade_Careers",
        ),
        (
            "https://totalenergies.wd3.myworkdayjobs.com/fr-FR/TotalEnergies_careers/details/X_1",
            "totalenergies",
            "TotalEnergies_careers",
        ),
        ("https://acme.wd12345.myworkdayjobs.com/External/job/X_1", "acme", "External"),
        ("https://acme.wd5.myworkdayjobs.com/es-419/External/job/Lima/X_1", "acme", "External"),
        ("https://acme.wd5.myworkdayjobs.com/fil-PH/External/job/Manila/X_1", "acme", "External"),
        ("https://acme.wd5.myworkdayjobs.com/en-US/ex/job/Paris/X_1", "acme", "ex"),
        ("https://acme.wd5.myworkdayjobs.com/fr/job/Paris/X_1", "acme", "fr"),
        (
            "https://Accenture.WD103.myworkdayjobs.com/AccentureCareers",
            "accenture",
            "AccentureCareers",
        ),
    ],
)
def test_a_myworkdayjobs_url_gives_its_host_tenant_and_site(
    url: str, tenant: str, site: str
) -> None:
    target = _target(url)

    assert (target.kind, target.tenant, target.site) == (AtsKind.WORKDAY, tenant, site)
    assert target.host == url.split("/")[2].lower()


@pytest.mark.parametrize(
    ("url", "tenant", "site"),
    [
        (
            "https://wd3.myworkdaysite.com/recruiting/hermes/Hermes_Careers/job/Paris/X_1",
            "hermes",
            "Hermes_Careers",
        ),
        (
            "https://wd5.myworkdaysite.com/en-US/recruiting/acme/External/details/X_1",
            "acme",
            "External",
        ),
    ],
)
def test_a_myworkdaysite_url_gives_its_tenant_and_site_from_the_path(
    url: str, tenant: str, site: str
) -> None:
    target = _target(url)

    assert (target.kind, target.tenant, target.site) == (AtsKind.WORKDAY, tenant, site)
    assert target.host == url.split("/")[2]


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("https://acme.wd5.myworkdayjobs.com/job/Paris/X_1", UrlRefusal.WORKDAY_NO_SITE),
        ("https://acme.wd5.myworkdayjobs.com/en-US/job/Paris/X_1", UrlRefusal.WORKDAY_NO_SITE),
        ("https://acme.wd5.myworkdayjobs.com/es-419", UrlRefusal.WORKDAY_NO_SITE),
        ("https://acme.wd5.myworkdayjobs.com/", UrlRefusal.WORKDAY_NO_SITE),
        ("https://wd3.myworkdayjobs.com/en-US/Site/job/1", UrlRefusal.WORKDAY_UNPARSED),
        ("https://wd3.myworkdaysite.com/recruiting/acme", UrlRefusal.WORKDAY_NO_SITE),
        ("https://wd3.myworkdaysite.com/en-US/Site/job/1", UrlRefusal.WORKDAY_NO_SITE),
        ("https://acme.wd5.myworkdayjobs-impl.com/External/job/X_1", UrlRefusal.WORKDAY_IMPL),
    ],
)
def test_a_workday_url_without_a_site_or_tenant_is_refused_with_its_reason(
    url: str, reason: UrlRefusal
) -> None:
    assert _refused(url).reason is reason


@pytest.mark.parametrize(
    ("segments", "site"),
    [
        (("en-US", "AccentureCareers", "job", "Paris", "x"), "AccentureCareers"),
        (("AccentureCareers", "job", "x"), "AccentureCareers"),
        (("fr-FR", "External", "details", "x"), "External"),
        (("ab", "job", "x"), "ab"),
        (("job", "x"), None),
        (("en-US", "job", "x"), None),
        (("en-US",), None),
        ((), None),
    ],
)
def test_the_workday_site_is_read_from_the_path(
    segments: tuple[str, ...], site: str | None
) -> None:
    assert workday_site(segments) == site


def test_the_myworkdaysite_path_names_tenant_and_site() -> None:
    assert workday_site_path(("recruiting", "acme", "External", "job")) == ("acme", "External")
    assert workday_site_path(("recruiting", "acme", "job")) is None


# ---------------------------------------------------------------- boards and the ATS APIs


@pytest.mark.parametrize(
    ("url", "kind", "host", "board"),
    [
        ("https://jobs.lever.co/mistral/1b2c3d4e", AtsKind.LEVER, "jobs.lever.co", "mistral"),
        ("https://jobs.eu.lever.co/mistral/1b2c3d4e", AtsKind.LEVER, "jobs.eu.lever.co", "mistral"),
        (
            "https://job-boards.eu.greenhouse.io/acme/jobs/4012345",
            AtsKind.GREENHOUSE,
            "job-boards.eu.greenhouse.io",
            "acme",
        ),
        (
            "https://boards.greenhouse.io/embed/job_app?for=acme&token=4012345",
            AtsKind.GREENHOUSE,
            "boards.greenhouse.io",
            "acme",
        ),
        ("https://jobs.ashbyhq.com/acme/0d2c6c1e", AtsKind.ASHBY, "jobs.ashbyhq.com", "acme"),
        (
            "https://boards-api.greenhouse.io/v1/boards/acme/jobs/4012345",
            AtsKind.GREENHOUSE,
            "boards-api.greenhouse.io",
            "acme",
        ),
        (
            "https://api.lever.co/v0/postings/acme/5b1f?mode=json",
            AtsKind.LEVER,
            "api.lever.co",
            "acme",
        ),
        (
            "https://api.ashbyhq.com/posting-api/job-board/acme",
            AtsKind.ASHBY,
            "api.ashbyhq.com",
            "acme",
        ),
    ],
)
def test_a_board_or_api_url_gives_its_board_never_a_generic_entry(
    url: str, kind: AtsKind, host: str, board: str
) -> None:
    target = _target(url)

    assert (target.kind, target.host, target.board) == (kind, host, board)
    assert target.is_board


@pytest.mark.parametrize(
    ("url", "reason", "named"),
    [
        ("https://jobs.lever.co/mistral", UrlRefusal.BOARD_NO_JOB, None),
        ("https://boards.greenhouse.io/embed/job_app?token=1", UrlRefusal.BOARD_NO_JOB, None),
        ("https://api.lever.co/v1/other", UrlRefusal.ATS_API_NO_BOARD, None),
        ("https://boards-api.greenhouse.io/", UrlRefusal.ATS_API_NO_BOARD, None),
        ("https://api.ashbyhq.com/posting-api/job-board/", UrlRefusal.ATS_API_NO_BOARD, None),
        ("https://jobs.smartrecruiters.com/Acme/7434", UrlRefusal.NO_READER, "SmartRecruiters"),
        ("https://apply.workable.com/acme/j/ABC123/", UrlRefusal.NO_READER, "Workable"),
        ("https://join.com/companies/acme/123", UrlRefusal.NO_READER, "JOIN"),
        ("https://acme.jobs.personio.de/job/1", UrlRefusal.NO_READER, "Personio"),
        ("https://app.greenhouse.io/jobs/1", UrlRefusal.NO_READER, "Greenhouse"),
        ("https://hire.lever.co/x", UrlRefusal.NO_READER, "Lever"),
    ],
)
def test_a_shared_ats_host_is_refused_with_its_own_reason(
    url: str, reason: UrlRefusal, named: str | None
) -> None:
    refused = _refused(url)

    assert (refused.reason, refused.named) == (reason, named)


# ------------------------------------------------------------------- the floor, and the rest


@pytest.mark.parametrize(
    ("url", "host"),
    [
        (TOTAL_URL, "jobs.totalenergies.com"),
        ("https://careers.example.com:443/job/1", "careers.example.com"),
        ("https://CAREERS.Example.com./job", "careers.example.com"),
        ("https://société-générale.fr/offres/42", "xn--socit-gnrale-eebbcb.fr"),
        ("https://faß.de/jobs/1", "xn--fa-hia.de"),
    ],
)
def test_any_other_public_host_gives_a_generic_target_with_an_ascii_url(
    url: str, host: str
) -> None:
    target = _target(url)

    assert (target.kind, target.host) == (AtsKind.GENERIC, host)
    assert target.url.startswith(f"https://{host}/")
    assert target.url.isascii()


@pytest.mark.parametrize(
    ("url", "reason", "named"),
    [
        ("http://careers.example.com/job/1", UrlRefusal.NOT_HTTPS, None),
        ("https://careers.example.com:8443/job/1", UrlRefusal.NOT_HTTPS, None),
        (CREDENTIALS_URL, UrlRefusal.NOT_HTTPS, None),
        ("ftp://careers.example.com/job", UrlRefusal.NOT_HTTPS, None),
        ("https://" + "a" * MAX_URL_LENGTH + ".com/", UrlRefusal.TOO_LONG, None),
        ("https://www.linkedin.com/jobs/view/4012345678", UrlRefusal.JOB_BOARD, "linkedin.com"),
        ("https://lnkd.in/abc", UrlRefusal.JOB_BOARD, "lnkd.in"),
        ("https://fr.indeed.com/viewjob?jk=1", UrlRefusal.JOB_BOARD, "indeed.com"),
        ("https://www.stepstone.de/job/1", UrlRefusal.JOB_BOARD, "stepstone.de"),
        ("https://wellfound.com/jobs/1", UrlRefusal.JOB_BOARD, "wellfound.com"),
        ("https://192.168.1.10/job/1", UrlRefusal.HOST_NOT_PUBLIC, None),
        ("https://127.0.0.1/job/1", UrlRefusal.HOST_NOT_PUBLIC, None),
        ("https://[::1]/job/1", UrlRefusal.NOT_HTTPS, None),
        ("https://localhost/job/1", UrlRefusal.HOST_NOT_PUBLIC, None),
        ("https://intranet/job/1", UrlRefusal.HOST_NOT_PUBLIC, None),
        ("https://host.docker.internal/job", UrlRefusal.HOST_NOT_PUBLIC, None),
        ("https://printer.local/job", UrlRefusal.HOST_NOT_PUBLIC, None),
        ("https://0x7f.0x1/job", UrlRefusal.HOST_NOT_PUBLIC, None),
        ("https://careers.example.123/job", UrlRefusal.HOST_NOT_PUBLIC, None),
        ("https://-careers.example.com/job", UrlRefusal.HOST_NOT_PUBLIC, None),
        ("https://careers-.example.com/job", UrlRefusal.HOST_NOT_PUBLIC, None),
        ("https://jobs.corp/job", UrlRefusal.HOST_NOT_PUBLIC, None),
        ("https://hr.acme.lan/job", UrlRefusal.HOST_NOT_PUBLIC, None),
        ("https://nas.box/job", UrlRefusal.HOST_NOT_PUBLIC, None),
        ("https://careers.example/job", UrlRefusal.HOST_NOT_PUBLIC, None),
        ("https://a.test/job", UrlRefusal.HOST_NOT_PUBLIC, None),
        ("https://x.invalid/job", UrlRefusal.HOST_NOT_PUBLIC, None),
        ("https://abc.onion/job", UrlRefusal.HOST_NOT_PUBLIC, None),
        ("https://société-.fr/job", UrlRefusal.NOT_HTTPS, None),
    ],
)
def test_a_url_that_declares_nothing_is_refused_with_its_reason(
    url: str, reason: UrlRefusal, named: str | None
) -> None:
    refused = _refused(url)

    assert (refused.reason, refused.named) == (reason, named)
    if reason in {UrlRefusal.NOT_HTTPS, UrlRefusal.HOST_NOT_PUBLIC, UrlRefusal.TOO_LONG}:
        assert refused.host is None  # an arbitrary pasted token is never echoed


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("careers.example.com", "careers.example.com"),
        ("xn--bcher-kva.example.com", "xn--bcher-kva.example.com"),
        ("example", None),
        ("a..b.com", None),
        ("10.0.0.1", None),
        ("foo.localhost", None),
        ("nas.home.arpa", None),
        ("nas.home", None),
        ("bad_host.example.com", None),
        ("bücher.example.com", None),  # ASCII only: url_host encodes first
    ],
)
def test_the_host_floor_admits_public_dns_names_only(host: str, expected: str | None) -> None:
    assert public_host(host) == expected

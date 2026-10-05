"""The job-board denylist refuses LinkedIn and the job boards by name, and nothing else."""

import pytest

from propulse.domain.export import LINKEDIN_HOST
from propulse.domain.job_boards import JOB_BOARD_BRANDS, JOB_BOARD_DOMAINS, job_board_of


@pytest.mark.parametrize(
    ("host", "board"),
    [
        ("linkedin.com", "linkedin.com"),
        ("www.linkedin.com", "linkedin.com"),
        ("fr.linkedin.com.", "linkedin.com"),
        ("WWW.LinkedIn.COM", "linkedin.com"),
        ("fr.indeed.com", "indeed.com"),
        ("www.indeed.fr", "indeed.fr"),
        ("www.welcometothejungle.com", "welcometothejungle.com"),
        ("www.glassdoor.fr", "glassdoor.fr"),
        ("www.apec.fr", "apec.fr"),
        ("app.otta.com", "otta.com"),
        ("www.stepstone.fr", "stepstone.fr"),
        ("www.monster.com", "monster.com"),
        ("lnkd.in", "lnkd.in"),
        ("de.indeed.de", "indeed.de"),
        ("uk.indeed.co.uk", "indeed.co.uk"),
        ("www.glassdoor.co.uk", "glassdoor.co.uk"),
        ("app.welcometothejungle.co", "welcometothejungle.co"),
        ("www.welcomekit.co", "welcomekit.co"),
        ("wellfound.com", "wellfound.com"),
        ("angel.co", "angel.co"),
        ("www.cadremploi.fr", "cadremploi.fr"),
        ("candidat.francetravail.fr", "francetravail.fr"),
        ("candidat.pole-emploi.fr", "pole-emploi.fr"),
        ("www.meteojob.com", "meteojob.com"),
        ("www.jobijoba.com", "jobijoba.com"),
        ("www.hellowork.com", "hellowork.com"),
        ("fr.talent.com", "talent.com"),
        ("fr.jooble.org", "jooble.org"),
        ("www.ziprecruiter.com", "ziprecruiter.com"),
        ("www.xing.com", "xing.com"),
        ("www.stepstone.de", "stepstone.de"),
        ("www.stepstone.be", "stepstone.be"),
        ("www.glassdoor.de", "glassdoor.de"),
        ("au.indeed.com.au", "indeed.com.au"),
        ("www.indeed.nl", "indeed.nl"),
        ("ch.indeed.ch", "indeed.ch"),
    ],
)
def test_a_job_board_host_is_named(host: str, board: str) -> None:
    assert job_board_of(host) == board


@pytest.mark.parametrize(
    "host",
    [
        "careers.thalesgroup.com",
        "accenture.wd103.myworkdayjobs.com",
        "notlinkedin.com",
        "linkedin.com.example.org",
        "boards-api.greenhouse.io",
        "indeed.example.org",
        "careers.indeedcorp.com",
        "glassdoorsolutions.example.com",
        "",
    ],
)
def test_any_other_host_is_not_a_job_board(host: str) -> None:
    assert job_board_of(host) is None


def test_the_denylist_reuses_the_linkedin_constant_and_names_every_board_once() -> None:
    assert JOB_BOARD_DOMAINS[0] == LINKEDIN_HOST
    assert len(set(JOB_BOARD_DOMAINS)) == len(JOB_BOARD_DOMAINS) == 30
    assert all(domain == domain.casefold() for domain in JOB_BOARD_DOMAINS)


def test_the_policy_is_pinned() -> None:
    """Story 8.6b: the boards every pasted URL, registry entry and driver host is refused on."""
    assert set(JOB_BOARD_DOMAINS) >= {
        "welcomekit.co",
        "wellfound.com",
        "angel.co",
        "cadremploi.fr",
        "francetravail.fr",
        "pole-emploi.fr",
        "meteojob.com",
        "jobijoba.com",
        "hellowork.com",
        "apec.fr",
        "talent.com",
        "jooble.org",
        "ziprecruiter.com",
        "xing.com",
    }
    assert JOB_BOARD_BRANDS == ("indeed", "glassdoor", "stepstone")

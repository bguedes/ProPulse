"""Digest chrome, the rule the parser, discover and the boot step share (quick fix QF-1)."""

import email
import email.policy
import unicodedata
from email.message import EmailMessage

import pytest

from propulse.domain.digest_chrome import ChromeMatch, chrome_match, is_chrome_line, normalise
from tests.unit.adapters.mailbox.fake_imap import FIXTURES
from tests.unit.adapters.mailbox.test_linkedin_digest import CONTRACT

BROADEN = "Élargissez votre recherche"
RECOMMENDED = "Recommandations basées sur votre activité"


def _plain_lines(name: str) -> list[str]:
    message = email.message_from_bytes(
        (FIXTURES / name).read_bytes(), _class=EmailMessage, policy=email.policy.default
    )
    body = message.get_body(preferencelist=("plain",))
    assert body is not None
    content = body.get_content()
    assert isinstance(content, str)
    return [line.strip() for line in content.splitlines()]


def test_the_two_stored_strings_are_chrome_as_title_and_company() -> None:
    assert chrome_match(BROADEN, RECOMMENDED) is ChromeMatch.FULL
    assert chrome_match(BROADEN, f"{RECOMMENDED}.") is ChromeMatch.FULL
    assert chrome_match(BROADEN, "Societe A") is ChromeMatch.PARTIAL
    assert chrome_match("Architecte A", RECOMMENDED) is ChromeMatch.PARTIAL
    assert chrome_match("Architecte A", "Societe A") is ChromeMatch.NONE


@pytest.mark.parametrize(
    "line",
    [
        BROADEN.upper(),
        BROADEN.casefold(),
        "Elargissez votre recherche",
        unicodedata.normalize("NFD", BROADEN),
        f"  {BROADEN}  ",
        "RECOMMANDATIONS BASEES SUR VOTRE ACTIVITE",
        unicodedata.normalize("NFD", RECOMMENDED),
        "Offres dʼemploi Nuage",
        "Offres d‘emploi Nuage",
        "Plus de 30 nouvelles offres d’emploi correspondent à vos préférences.",
        "30 new jobs match your preferences.",
        "1 nouvelle offre d’emploi correspond à vos préférences.",
        "Your job alert for Solutions Architect (Europe)",
    ],
)
def test_chrome_matches_whatever_its_case_accents_or_apostrophe(line: str) -> None:
    assert is_chrome_line(line)


@pytest.mark.parametrize(
    "line",
    [
        "",
        "   ",
        "Architecte Solutions Senior",
        "Plus de responsabilites, Architecte Donnees",
        "Plus de 10 ans d'experience - Architecte",
        "Recommandation Systems Engineer",
        "Senior Data Architect",
        "Jobs.com",
        # company names and titles that only start like a layout line
        "Jobs for Youth",
        "Jobs For You SAS",
        "Recommended For You Ltd",
        "See All Jobs Consulting",
        "Offres d'emploi chez Acme",
        "Offres d'emploi Acme Conseil",
        "Votre Alerte Securite",
        "Elargissez Conseil",
        "Your Job Alert",
        "30 Nouvelles Offres SARL",
        "New Jobs Matching Inc",
        "Recommandations Basees Sur Votre Activite Consulting",
        "Jobs similar to",
    ],
)
def test_a_real_title_or_company_is_not_chrome(line: str) -> None:
    assert not is_chrome_line(line)


@pytest.mark.parametrize("name", sorted(CONTRACT))
def test_no_card_of_any_digest_fixture_is_chrome(name: str) -> None:
    for _, title, company, location in CONTRACT[name]:
        assert chrome_match(title, company) is ChromeMatch.NONE
        assert not is_chrome_line(location)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("recommendation_fr_a.eml", [BROADEN, f"{RECOMMENDED}.", "Offres d’emploi Nuage"]),
        ("recommendation_fr_b.eml", [BROADEN, f"{RECOMMENDED}.", "Offres d’emploi Hybride"]),
        ("alert_en.eml", ["New jobs match your preferences."]),
        ("saved_jobs_reminder_fr.eml", ["Vos autres offres d’emploi enregistrées"]),
    ],
)
def test_the_fixtures_layout_lines_are_chrome(name: str, expected: list[str]) -> None:
    chrome = [line for line in _plain_lines(name) if is_chrome_line(line)]

    for line in expected:
        assert line in chrome


def test_normalise_folds_case_accents_apostrophes_and_space() -> None:
    assert normalise("  Offres d’Emploi  ÉLARGIES ") == "offres d'emploi elargies"

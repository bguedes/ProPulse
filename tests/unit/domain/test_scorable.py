"""The scorable floor (quick fix QF-2): what is left to judge once title, company and place go."""

import json
from pathlib import Path

import pytest

from propulse.adapters.careers.html_text import escaped_html_to_text
from propulse.adapters.mailbox.linkedin_digest import SNIPPET_SEPARATOR, parse_digest
from propulse.domain.offers import SNIPPET_LENGTH, Offer, RawOffer, snippet
from propulse.domain.scorable import (
    INSUFFICIENT_TEXT,
    MIN_SCORABLE_CHARS,
    has_insufficient_text,
    scorable_length,
    scorable_text,
    score_matches_text,
    text_hash,
    text_is_insufficient,
)
from tests.fixtures.scoring import offer
from tests.unit.adapters.mailbox.fake_imap import FIXTURES, fixture

SENDERS = frozenset({"jobalerts-noreply@linkedin.com", "jobs-noreply@linkedin.com"})
POSTING = (
    Path(__file__).parents[2] / "fixtures" / "careers" / "captured" / "greenhouse_posting.json"
)
TITLE, COMPANY, LOCATION = "Solution Architect GenAI", "Example Corp", "Paris, France"


def _thin(snippet_text: str, description: str | None = None) -> Offer:
    return offer().model_copy(
        update={
            "title": TITLE,
            "company": COMPANY,
            "location": LOCATION,
            "snippet": snippet_text,
            "description": description,
            "hydration": "snippet_only",
        }
    )


def _digest_cards() -> list[RawOffer]:
    cards: list[RawOffer] = []
    for path in sorted(FIXTURES.glob("*.eml")):
        digest = parse_digest(fixture(path.name), SENDERS)
        cards.extend(() if digest is None else digest.cards)
    return cards


def _posting_text() -> str:
    document = json.loads(POSTING.read_text(encoding="utf-8"))
    return escaped_html_to_text(document["content"])


def test_the_floor_is_about_two_hundred_characters_and_the_reason_is_named() -> None:
    assert MIN_SCORABLE_CHARS == 200
    assert INSUFFICIENT_TEXT == "insufficient_text"
    assert MIN_SCORABLE_CHARS < SNIPPET_LENGTH


def test_a_digest_snippet_leaves_nothing_once_its_own_fields_are_removed() -> None:
    joined = SNIPPET_SEPARATOR.join((TITLE, COMPANY, LOCATION))

    assert (
        scorable_text(
            title=TITLE, company=COMPANY, location=LOCATION, snippet=joined, description=None
        )
        == ""
    )
    assert has_insufficient_text(_thin(joined))


def _fields(card: RawOffer) -> dict[str, str | None]:
    return {"title": card.title, "company": card.company, "location": card.location}


def test_every_captured_digest_card_is_below_the_floor() -> None:
    cards = _digest_cards()
    lengths = [
        len(
            scorable_text(
                title=c.title,
                company=c.company,
                location=c.location,
                snippet=c.snippet,
                description=None,
            )
        )
        for c in cards
    ]

    assert len(cards) >= 40  # the captured digests: alerts, recommendations, reminders
    assert max(lengths) == 0  # nothing but the title, the company and the location
    assert all(
        text_is_insufficient(
            title=c.title,
            company=c.company,
            location=c.location,
            snippet=c.snippet,
            description=None,
        )
        for c in cards
    )


def test_a_full_posting_is_far_above_the_floor_even_cut_to_a_snippet() -> None:
    text = _posting_text()

    full = scorable_text(
        title=TITLE, company=COMPANY, location=LOCATION, snippet="", description=text
    )
    cut = scorable_text(
        title=TITLE, company=COMPANY, location=LOCATION, snippet=snippet(text), description=None
    )

    assert len(full) > 4 * MIN_SCORABLE_CHARS  # 853 characters in this anonymised capture
    assert len(cut) >= MIN_SCORABLE_CHARS  # 280 characters of real text clear the floor
    assert not has_insufficient_text(_thin(snippet(text)))


@pytest.mark.parametrize(
    ("extra", "thin"),
    [(MIN_SCORABLE_CHARS - 1, True), (MIN_SCORABLE_CHARS, False), (MIN_SCORABLE_CHARS + 1, False)],
)
def test_the_boundary_sits_at_the_floor(extra: int, thin: bool) -> None:
    words = "x" * extra
    joined = SNIPPET_SEPARATOR.join((TITLE, COMPANY, LOCATION, words))

    assert scorable_length(_thin(joined)) == extra
    assert has_insufficient_text(_thin(joined)) is thin


def test_fields_are_removed_whatever_their_case_and_spacing() -> None:
    joined = "Responsable Technique IA F/H · cobalt ET fils · PARIS"

    assert (
        scorable_text(
            title="Responsable Technique IA  F/H",
            company="Cobalt et Fils",
            location="Paris",
            snippet=joined,
            description=None,
        )
        == ""
    )


def test_an_absent_location_removes_only_the_title_and_the_company() -> None:
    assert (
        scorable_text(
            title=TITLE,
            company=COMPANY,
            location=None,
            snippet=f"{TITLE} · {COMPANY} · Lyon",
            description=None,
        )
        == "Lyon"
    )


@pytest.mark.parametrize("description", [None, "", "   \n "])
def test_an_absent_or_blank_description_falls_back_to_the_snippet(description: str | None) -> None:
    assert has_insufficient_text(_thin(f"{TITLE} · {COMPANY}", description))


@pytest.mark.parametrize("description", ["We build RAG platforms.", "x" * 5000])
def test_a_description_present_is_always_scorable(description: str) -> None:
    item = _thin(f"{TITLE} · {COMPANY}", description)

    assert not has_insufficient_text(item)
    assert scorable_length(item) == len(description)


@pytest.mark.parametrize(
    ("company", "snippet_text", "left"),
    [
        ("EY", "EY · they need a key person", "they need a key person"),
        ("SAP", "SAP · sapphire and asap", "sapphire and asap"),
        ("IA", "Ingénieur IA · IA · Paris · liaison, média", "liaison, média"),
        ("Été", "Été · étéphane", "étéphane"),
    ],
)
def test_a_short_field_is_removed_only_as_a_whole_word(
    company: str, snippet_text: str, left: str
) -> None:
    assert (
        scorable_text(
            title="Ingénieur IA",
            company=company,
            location="Paris",
            snippet=snippet_text,
            description=None,
        )
        == left
    )


def test_a_text_hash_follows_the_text_and_ignores_a_blank_description() -> None:
    thin = _thin(f"{TITLE} · {COMPANY}")
    blank = _thin(f"{TITLE} · {COMPANY}", "  ")
    hydrated = _thin(f"{TITLE} · {COMPANY}", "We build RAG platforms.")

    assert text_hash(thin) == text_hash(blank)
    assert text_hash(thin) != text_hash(hydrated)
    assert score_matches_text(hydrated, text_hash(hydrated))
    assert not score_matches_text(hydrated, text_hash(thin))  # a guess before the hydration


def test_a_score_stored_before_the_fix_is_current_only_without_a_description() -> None:
    assert score_matches_text(_thin(f"{TITLE} · {COMPANY}"), None)
    assert not score_matches_text(_thin(f"{TITLE} · {COMPANY}", "We build RAG platforms."), None)

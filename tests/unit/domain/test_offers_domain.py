"""The Offer entity: the fingerprint, the snippet and the DTO's omitted server fields."""

from uuid import UUID

import pytest
from pydantic import ValidationError

from propulse.domain.hashing import short_hash
from propulse.domain.ids import uuid7
from propulse.domain.offers import (
    MANUAL_SOURCE,
    SNIPPET_LENGTH,
    Offer,
    OfferDTO,
    RawOffer,
    fingerprint,
    snippet,
)


def _offer(**changes: object) -> Offer:
    fields: dict[str, object] = {
        "id": uuid7(),
        "display_no": 1,
        "source": MANUAL_SOURCE,
        "native_id": "https://jobs.example.com/1",
        "title": "Solution Architect",
        "company": "Example Corp",
        "location": None,
        "listing_url": "https://jobs.example.com/1",
        "snippet": "We are hiring.",
        "fingerprint": "0123456789abcdef",
        "hydration": "pasted",
        "description": "We are hiring.",
        "first_seen_at": "2026-09-24T08:00:00.000Z",
    }
    return Offer.model_validate({**fields, **changes})


def test_the_fingerprint_hashes_the_three_normalised_parts() -> None:
    assert fingerprint("Example Corp", "Data Architect", "Paris") == short_hash(
        "example corp|data architect|paris"
    )


@pytest.mark.parametrize(
    ("company", "title", "location"),
    [
        ("EXAMPLE CORP.", "Data   Architect", "Paris"),
        ("Example Corp", "Data Architect!", " paris "),
        ("Ｅｘａｍｐｌｅ Corp", "Data\tArchitect", "PARIS"),
        ("Example, Corp", "Data Architect", "Paris."),
    ],
)
def test_case_punctuation_width_and_spacing_do_not_matter(
    company: str, title: str, location: str
) -> None:
    assert fingerprint(company, title, location) == fingerprint(
        "Example Corp", "Data Architect", "Paris"
    )


def test_the_casefold_is_unicode_aware() -> None:
    assert fingerprint("Straße GmbH", "Architect", None) == fingerprint(
        "STRASSE GMBH", "Architect", ""
    )


def test_different_jobs_have_different_fingerprints() -> None:
    base = fingerprint("Example Corp", "Data Architect", "Paris")

    assert fingerprint("Example Corp", "Data Architect", "Lyon") != base
    assert fingerprint("Example Corp", "Cloud Architect", "Paris") != base
    assert fingerprint("Other Corp", "Data Architect", "Paris") != base


def test_the_separator_keeps_the_parts_apart() -> None:
    assert fingerprint("a b", "c", None) != fingerprint("a", "b c", None)


def test_the_snippet_collapses_whitespace_then_cuts_at_280() -> None:
    text = "  Lead\n\n the   platform.\t" + "x" * 400

    result = snippet(text)

    assert result.startswith("Lead the platform. x")
    assert len(result) == SNIPPET_LENGTH == 280


def test_a_short_text_is_its_own_snippet() -> None:
    assert snippet("Short offer.\n") == "Short offer."


def test_a_raw_offer_rejects_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        RawOffer.model_validate(
            {
                "source": MANUAL_SOURCE,
                "native_id": "x",
                "title": "t",
                "company": "c",
                "listing_url": "x",
                "snippet": "",
                "score": 90,
            }
        )


def test_the_dto_omits_unset_server_fields_but_keeps_null_offer_fields() -> None:
    offer = _offer()

    data = OfferDTO.of(offer, is_aging=False, age_label="3h").to_json()

    assert not {"score", "score_band", "target_language"} & data.keys()
    assert data["location"] is None
    assert data["posted_date"] is None
    assert UUID(data["id"]) == offer.id
    assert data["hydration"] == "pasted"


def test_the_dto_sends_set_server_fields() -> None:
    dto = OfferDTO.model_validate(
        {
            **_offer().model_dump(),
            "score": 91,
            "score_band": "high",
            "target_language": "en",
            "is_aging": False,
            "age_label": "5m",
        }
    )

    data = dto.to_json()

    assert (data["score"], data["score_band"], data["target_language"]) == (91, "high", "en")


def test_the_hydration_is_a_closed_set() -> None:
    with pytest.raises(ValidationError):
        _offer(hydration="scraped")

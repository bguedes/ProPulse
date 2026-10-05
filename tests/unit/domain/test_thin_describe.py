"""How an Offer is described under quick fix QF-2: the thin flag, stale guesses and pauses."""

from datetime import date

import pytest
from pydantic import ValidationError

from propulse import observability
from propulse.domain.offers import Offer, OfferDTO, Paused
from propulse.domain.scorable import text_hash
from propulse.domain.scoring import OfferScore, describe
from tests.fixtures.scoring import NOW, MemoryScores, new_score, offer

CARD = "Solution Architect · Example Corp · Paris"
POSTING = "We build RAG platforms for the Paris office, hybrid, senior."
PAUSED = Paused(reason="cost_cap", retry_on=date(2026, 10, 1))


def _card(**changes: object) -> Offer:
    update = {"snippet": CARD, "description": None, "hydration": "snippet_only", **changes}
    return offer().model_copy(update=update)


def _score(item: Offer, value: int, *, hashed: Offer | None = None) -> OfferScore:
    stamp = None if hashed is None else text_hash(hashed)
    return MemoryScores().add(
        new_score(item.id, score=value).model_copy(update={"text_hash": stamp})
    )


def test_a_thin_offer_shows_no_score_and_no_pause() -> None:
    card = _card()

    dto = describe(card, now=NOW, score=_score(card, 25), paused=PAUSED)

    assert dto.insufficient_text is True
    assert dto.score is None and dto.paused is None
    assert "paused" not in dto.to_json() and "score" not in dto.to_json()


def test_the_cli_line_of_a_thin_parked_offer_names_the_text_not_the_pause() -> None:
    dto = describe(_card(), now=NOW, paused=PAUSED)

    [line, _] = observability.render_offers([dto])

    assert line.endswith("| texte insuffisant")
    assert "paused" not in line


def test_a_guess_made_before_a_hydration_is_hidden() -> None:
    card = _card()
    hydrated = card.model_copy(update={"description": POSTING, "hydration": "pasted"})

    legacy = describe(hydrated, now=NOW, score=_score(hydrated, 25))  # no hash: pre-QF-2
    guessed = describe(hydrated, now=NOW, score=_score(hydrated, 25, hashed=card))
    real = describe(hydrated, now=NOW, score=_score(hydrated, 84, hashed=hydrated))

    assert (legacy.score, guessed.score, real.score) == (None, None, 84)
    assert legacy.insufficient_text is False


def test_a_hidden_stale_score_keeps_the_offer_unscored_and_paused() -> None:
    card = _card()
    hydrated = card.model_copy(update={"description": POSTING, "hydration": "pasted"})

    dto = describe(hydrated, now=NOW, score=_score(hydrated, 25, hashed=card), paused=PAUSED)

    assert dto.score is None and dto.paused == PAUSED


def test_the_flag_is_computed_once_and_a_contradicting_value_is_refused() -> None:
    card = _card()
    fields = {**card.model_dump(), "is_aging": False, "age_label": "1d"}

    assert OfferDTO.model_validate(fields).insufficient_text is True
    assert OfferDTO.model_validate({**fields, "insufficient_text": True}).insufficient_text
    with pytest.raises(ValidationError, match="contradicts"):
        OfferDTO.model_validate({**fields, "insufficient_text": False})
    with pytest.raises(ValidationError, match="contradicts"):
        OfferDTO.of(offer(), is_aging=False, age_label="1d", insufficient_text=True)

"""The scoring rules: the language cap, the target language, bands, aging, run keys, the queue."""

import json
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from pydantic import ValidationError

from propulse.domain.hashing import short_hash
from propulse.domain.offers import OfferDTO
from propulse.domain.scoring import (
    LANGUAGE_CAP,
    Criteria,
    OfferScore,
    ScoreInputs,
    ScorerOutput,
    apply_rules,
    blocked_languages,
    config_version,
    default_queue,
    describe,
    forced_run_key,
    is_aging,
    language_name,
    rank,
    run_key,
    score_band,
    target_language,
)
from tests.fixtures.scoring import CRITERIA, NOW, new_score, offer, output


def test_a_german_requirement_caps_a_high_score_and_names_german() -> None:
    verdict = apply_rules(
        output(score=88, required_languages=["de"], rationale="Strong RAG fit."), CRITERIA
    )

    assert verdict.score == LANGUAGE_CAP == 69
    assert score_band(verdict.score) == "low"
    assert verdict.rationale == "Requires German. Strong RAG fit."


def test_a_rationale_already_naming_the_language_is_left_alone() -> None:
    verdict = apply_rules(
        output(score=90, required_languages=["DE"], rationale="Fluent german is mandatory."),
        CRITERIA,
    )

    assert verdict.score == 69
    assert verdict.rationale == "Fluent german is mandatory."


def test_a_low_score_is_not_raised_by_the_cap() -> None:
    assert apply_rules(output(score=20, required_languages=["de"]), CRITERIA).score == 20


def test_each_blocked_language_is_named_once() -> None:
    verdict = apply_rules(
        output(required_languages=["de", "nl", "de", "xx"], rationale="Fit."), CRITERIA
    )

    assert verdict.rationale == "Requires German. Requires Dutch. Requires XX. Fit."
    assert blocked_languages(["en", "fr", "de"], ["en", "fr"]) == ("de",)
    assert language_name("pt") == "Portuguese"


def test_working_languages_do_not_cap() -> None:
    verdict = apply_rules(output(score=91, required_languages=["en", "fr"]), CRITERIA)

    assert verdict.score == 91


@pytest.mark.parametrize(("language", "target"), [("fr", "fr"), ("en", "en"), ("de", "en")])
def test_the_target_language_is_french_only_for_a_french_offer(language: str, target: str) -> None:
    assert target_language(language) == target
    assert apply_rules(output(offer_language=language), CRITERIA).target_language == target


@pytest.mark.parametrize(
    ("score", "band"),
    [(100, "high"), (85, "high"), (84, "mid"), (70, "mid"), (69, "low"), (0, "low")],
)
def test_bands(score: int, band: str) -> None:
    assert score_band(score) == band


def test_aging_is_strictly_more_than_seven_days() -> None:
    seen = "2026-09-01T00:00:00.000Z"
    start = datetime(2026, 9, 1, tzinfo=UTC)

    assert not is_aging(seen, start + timedelta(days=7))
    assert is_aging(seen, start + timedelta(days=7, milliseconds=1))
    with pytest.raises(ValueError, match="time zone"):
        is_aging("2026-09-01T00:00:00", start)


def test_the_output_schema_bounds_the_model() -> None:
    with pytest.raises(ValidationError):
        output(score=101)
    with pytest.raises(ValidationError):
        output(rationale="x" * 401)
    with pytest.raises(ValidationError):
        output(matched=[str(index) for index in range(9)])
    with pytest.raises(ValidationError):
        output(offer_language="german")
    assert output(offer_language=" FR ").offer_language == "fr"
    assert ScorerOutput.model_json_schema()["properties"]["rationale"]["maxLength"] == 400


def test_criteria_are_validated() -> None:
    assert CRITERIA.working_languages == ("en", "fr")
    assert Criteria(working_languages=["EN"], seniority="senior").working_languages == ("en",)
    with pytest.raises(ValidationError, match="working_languages"):
        Criteria(working_languages=[], seniority="senior")
    with pytest.raises(ValidationError, match="must not repeat"):
        Criteria(working_languages=["en", "en"], seniority="senior")
    with pytest.raises(ValidationError):
        Criteria(working_languages=["en"], seniority="senior", work_arrangements=["office"])
    with pytest.raises(ValidationError):
        Criteria.model_validate({"working_languages": ["en"], "seniority": "s", "salary": 1})


def test_the_run_key_follows_every_input() -> None:
    item = offer()
    inputs = ScoreInputs.of(item, criteria_version=1, cv_version=1)
    config = config_version("a" * 16, "b" * 16)
    key = run_key(item.id, inputs.input_hash(), config)

    assert len(key) == 16
    assert key == run_key(
        item.id, ScoreInputs.of(item, criteria_version=1, cv_version=1).input_hash(), config
    )
    assert key != run_key(
        item.id, ScoreInputs.of(item, criteria_version=2, cv_version=1).input_hash(), config
    )
    assert key != run_key(
        item.id, ScoreInputs.of(item, criteria_version=1, cv_version=2).input_hash(), config
    )
    assert key != run_key(item.id, inputs.input_hash(), config_version("c" * 16, "b" * 16))
    assert key != run_key(item.id, inputs.input_hash(), config_version("a" * 16, "d" * 16))
    changed = offer(description="Another text.")
    assert (
        inputs.input_hash()
        != ScoreInputs.of(
            changed.model_copy(update={"id": item.id}), criteria_version=1, cv_version=1
        ).input_hash()
    )
    assert forced_run_key(key, "n1") != forced_run_key(key, "n2") != key


def _dto(display_no: int, score: int | None) -> OfferDTO:
    scored = None if score is None else {"score": score, "score_band": score_band(score)}
    return OfferDTO.of(offer(display_no), is_aging=False, age_label="1d", scored=scored)


def test_the_default_queue_drops_offers_below_the_threshold_and_ranks_the_rest() -> None:
    dtos = [_dto(1, 40), _dto(2, None), _dto(3, 90), _dto(4, 50), _dto(5, None), _dto(6, 49)]

    queued = default_queue([(dto, None) for dto in dtos], 50, ("en", "fr"))

    assert [dto.display_no for dto in queued] == [3, 4, 5, 2]
    assert [dto.display_no for dto in rank(dtos)] == [3, 4, 6, 1, 5, 2]


def test_describe_computes_every_server_field() -> None:
    item = offer(first_seen_at="2026-09-10T00:00:00.000Z")
    stored = OfferScore(**new_score(item.id, score=72, text=item).model_dump(), created_at="x")
    dto = describe(item, now=NOW, score=stored)
    bare = describe(offer(), now=NOW)

    assert (dto.score, dto.score_band, dto.target_language, dto.is_aging) == (72, "mid", "en", True)
    assert dto.matched == ("RAG",)
    data = bare.to_json()
    assert data["is_aging"] is False
    assert not {"score", "score_band", "rationale", "matched", "missed", "target_language"} & set(
        data
    )
    assert UUID(data["id"]) == bare.id


def _stored(item_score: int, languages: tuple[str, ...]) -> tuple[OfferDTO, OfferScore]:
    item = offer(7)
    stored = OfferScore(
        **new_score(item.id, score=item_score, text=item).model_dump(
            exclude={"required_languages"}
        ),
        required_languages=languages,
        created_at="x",
    )
    return describe(item, now=NOW, score=stored), stored


def test_a_blocked_language_leaves_the_default_queue_whatever_the_score() -> None:
    blocked = _stored(95, ("en", "de"))
    fine = _stored(95, ("en",))

    assert default_queue([blocked, fine], 50, ("en", "fr")) == [fine[0]]
    assert default_queue([blocked], 50, ("en", "fr", "de")) == [blocked[0]]  # current criteria
    assert default_queue([blocked], 50, None) == [blocked[0]]  # no criteria: nothing blocked


def _dream(dto: OfferDTO, is_dream: bool = True) -> OfferDTO:
    return dto.model_copy(update={"is_dream": is_dream})


def test_a_dream_below_the_threshold_stays_listed_where_its_score_ranks_it() -> None:
    dream = _dream(_dto(1, 40))
    others = [_dto(2, 90), _dto(3, 30), _dto(4, None)]

    queued = default_queue([(dto, None) for dto in [dream, *others]], 50, ("en", "fr"))

    assert [dto.display_no for dto in queued] == [2, 1, 4]


def test_a_dream_in_a_blocked_language_stays_listed_with_its_capped_score() -> None:
    dto, stored = _stored(LANGUAGE_CAP, ("en", "de"))
    dream = _dream(dto)

    queued = default_queue([(dream, stored)], 70, ("en", "fr"))

    assert queued == [dream]
    assert queued[0].score == LANGUAGE_CAP


def test_an_offer_below_the_threshold_that_is_not_a_dream_is_left_out() -> None:
    assert default_queue([(_dream(_dto(1, 40), False), None)], 50, ("en", "fr")) == []


def test_an_unflagged_dream_falls_back_to_the_normal_rules() -> None:
    dream = _dream(_dto(1, 40))
    blocked, stored = _stored(95, ("en", "de"))

    assert default_queue([(_dream(dream, False), None), (blocked, stored)], 50, ("en",)) == []


def test_an_unscored_dream_is_listed_as_before() -> None:
    dream, plain = _dream(_dto(1, None)), _dto(2, None)

    queued = default_queue([(dream, None), (plain, None)], 50, ("en", "fr"))

    assert queued == [plain, dream]
    assert default_queue([(_dream(dream, False), None)], 50, ("en", "fr")) == [_dream(dream, False)]


def test_the_offer_language_counts_as_required() -> None:
    verdict = apply_rules(
        output(score=80, required_languages=[], offer_language="de", rationale="Fit."), CRITERIA
    )

    assert (verdict.score, verdict.rationale) == (69, "Requires German. Fit.")
    assert verdict.required_languages == ("de",)
    assert verdict.target_language == "en"
    assert apply_rules(output(offer_language="fr"), CRITERIA).required_languages == ("en", "fr")


def test_germany_does_not_name_german() -> None:
    verdict = apply_rules(
        output(required_languages=["de"], rationale="Based in Germany, strong fit."), CRITERIA
    )

    assert verdict.rationale == "Requires German. Based in Germany, strong fit."
    named = apply_rules(
        output(required_languages=["de"], rationale="GERMAN (C1) needed."), CRITERIA
    )
    assert named.rationale == "GERMAN (C1) needed."


def test_the_prefixed_rationale_stays_within_400_characters() -> None:
    verdict = apply_rules(output(required_languages=["de", "nl"], rationale="x" * 400), CRITERIA)

    assert len(verdict.rationale) == 400
    assert verdict.rationale.startswith("Requires German. Requires Dutch. xxx")


def test_the_input_hash_is_canonical_json_with_sorted_keys() -> None:
    inputs = ScoreInputs.of(offer(), criteria_version=1, cv_version=2)
    canonical = json.dumps(inputs.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))

    assert inputs.input_hash() == short_hash(canonical)

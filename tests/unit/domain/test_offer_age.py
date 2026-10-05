"""The server-computed age of an Offer (story 2.6): ``Nm``, ``Nh`` or ``Nd``, and the list form."""

from datetime import UTC, datetime, timedelta

import pytest

from propulse.domain.offers import LIST_OMITTED, OfferSummary
from propulse.domain.scoring import age_label, describe, is_aging
from tests.fixtures.scoring import offer

SEEN = "2026-09-24T08:00:00.000Z"
SEEN_AT = datetime(2026, 9, 24, 8, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("elapsed", "label"),
    [
        (timedelta(0), "0m"),
        (timedelta(seconds=59), "0m"),
        (timedelta(minutes=59, seconds=59), "59m"),
        (timedelta(hours=1), "1h"),
        (timedelta(hours=23, minutes=59), "23h"),
        (timedelta(hours=24), "1d"),
        (timedelta(days=7, hours=23), "7d"),
        (timedelta(days=400), "400d"),
        (timedelta(minutes=-5), "0m"),  # clock skew never reads negative
    ],
)
def test_the_age_label_rounds_down_in_its_unit(elapsed: timedelta, label: str) -> None:
    assert age_label(SEEN, SEEN_AT + elapsed) == label


def test_the_age_label_needs_zoned_times() -> None:
    with pytest.raises(ValueError, match="time zone"):
        age_label(SEEN, datetime(2026, 9, 25))  # noqa: DTZ001 - the naive time is the point


def test_aging_starts_after_seven_days() -> None:
    assert not is_aging(SEEN, SEEN_AT + timedelta(days=7))
    assert is_aging(SEEN, SEEN_AT + timedelta(days=7, seconds=1))


def test_describe_carries_the_age_the_aging_and_the_dream_flag() -> None:
    dreamed = offer(1, first_seen_at=SEEN).model_copy(update={"is_dream": True})

    dto = describe(dreamed, now=SEEN_AT + timedelta(hours=2))

    assert (dto.age_label, dto.is_aging, dto.is_dream) == ("2h", False, True)


def test_the_summary_is_the_detail_without_its_text() -> None:
    dto = describe(offer(1, first_seen_at=SEEN), now=SEEN_AT)

    summary = dto.to_summary_json()

    assert {
        "description",
        "apply_url",
        "field_list",
        "form_readability",
        "job",
        "answers",
        "posting_match",
        "auto_match",
        "prefill_readiness",
        "latest_prefill",
        "generation_readiness",
    } == LIST_OMITTED  # to 9.3
    assert not {"description", "field_list"} & summary.keys()
    assert summary == {k: v for k, v in dto.to_json().items() if k not in LIST_OMITTED}
    assert set(OfferSummary.model_fields) == set(type(dto).model_fields) - LIST_OMITTED
    validated = OfferSummary.model_validate(summary)
    assert validated.model_dump(mode="json", exclude_unset=True) == summary

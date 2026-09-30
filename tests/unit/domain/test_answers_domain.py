"""The answers domain (story 3.8): the open questions, the merge rule and the summary counts."""

from uuid import UUID

import pytest

from propulse.domain.answers import (
    MAX_EDIT_LENGTH,
    AnswerDraft,
    AnswerEdit,
    AnswerField,
    ClaimCheck,
    DraftedAnswer,
    is_over_budget,
    is_stale,
    merge,
    open_questions,
)
from propulse.domain.ats import anticipate
from propulse.domain.claim_diff import InventedClaim
from propulse.domain.jobs import JobSummary
from propulse.domain.tone import ToneRule, ToneViolation

APPLICATION = UUID(int=7)
OFFER = UUID(int=8)
COVER = AnswerField(label="Cover letter", char_budget=100)
WHY = AnswerField(label="Why do you want to work here?", char_budget=5)
FLAG = ToneViolation(rule=ToneRule.BANNED_PHRASE, phrase="passionate")
DRAFTED = "Je suis passionate et je travaille dans les équipes de la société pour le projet."
CLEAN_EN = "I have worked with the teams of this company for the work that they do in the field."


def _draft(created_at: str = "2026-09-30T08:00:00.002Z") -> AnswerDraft:
    return AnswerDraft(
        run_key="a" * 16,
        cache_key="a" * 16,
        offer_id=OFFER,
        target_language="en",
        prompt_version="p",
        answers=(
            DraftedAnswer(
                field=COVER.label,
                text=DRAFTED,
                char_budget=100,
                tone_violations=(FLAG,),
                language_mismatch="fr",
            ),
        ),
        created_at=created_at,
    )


def _edit(field: str, text: str, at: str = "2026-09-30T08:00:00.001Z") -> AnswerEdit:
    return AnswerEdit(application_id=APPLICATION, field=field, text=text, updated_at=at)


def test_the_open_questions_follow_the_field_list() -> None:
    greenhouse = anticipate("https://boards.greenhouse.io/x/jobs/1")
    workday = anticipate("https://x.wd3.myworkdayjobs.com/jobs/1")

    assert [field.label for field in open_questions(greenhouse)] == [
        "Cover letter",
        "Why do you want to work here?",
    ]
    assert [field.char_budget for field in open_questions(greenhouse)] == [2000, 500]
    assert open_questions(workday) == ()


def test_the_budget_is_counted_in_code_points() -> None:
    assert not is_over_budget("é" * 5, 5)
    assert is_over_budget("é" * 6, 5)


def test_nothing_to_merge_is_null_and_no_question_is_empty() -> None:
    assert merge((COVER, WHY), None, ()) is None
    assert merge((), _draft(), ()) == ()


def test_the_draft_is_shown_with_the_flags_of_its_text() -> None:
    views = merge((COVER, WHY), _draft(), ())

    assert views is not None
    cover, why = views
    assert (cover.draft, cover.text, cover.edited) == (DRAFTED, DRAFTED, False)
    assert [item.phrase for item in cover.tone_violations] == ["passionate"]
    assert cover.language_mismatch == "fr"  # the draft targets en
    assert (why.draft, why.text, why.over_budget, why.tone_violations) == (None, "", False, ())


def test_the_flags_follow_the_edit_shown() -> None:
    views = merge((COVER,), _draft(), (_edit(COVER.label, CLEAN_EN),))

    assert views is not None
    assert (views[0].tone_violations, views[0].language_mismatch) == ((), None)


def test_without_a_draft_the_edit_is_checked_against_the_current_language() -> None:
    views = merge((COVER,), None, (_edit(COVER.label, CLEAN_EN),), language="fr")
    unscored = merge((COVER,), None, (_edit(COVER.label, CLEAN_EN),))

    assert views is not None and unscored is not None
    assert (views[0].language_mismatch, unscored[0].language_mismatch) == ("en", None)


def test_an_edit_wins_and_its_own_length_counts() -> None:
    views = merge((COVER, WHY), None, (_edit(WHY.label, "too long"),))

    assert views is not None
    assert (views[1].text, views[1].edited, views[1].over_budget) == ("too long", True, True)
    assert not views[1].draft_changed  # no draft to have changed


@pytest.mark.parametrize(
    ("edited_at", "changed"),
    [("2026-09-30T08:00:00.001Z", True), ("2026-09-30T08:00:00.003Z", False)],
)
def test_draft_changed_says_a_draft_came_after_the_edit(edited_at: str, changed: bool) -> None:
    views = merge((COVER,), _draft(), (_edit(COVER.label, "mine", edited_at),))

    assert views is not None
    assert (views[0].text, views[0].draft, views[0].draft_changed) == ("mine", DRAFTED, changed)


def test_an_edit_of_a_field_no_longer_asked_follows_the_asked_ones() -> None:
    edits = (_edit(COVER.label, "mine"), _edit("Zeta", "z"), _edit("Alpha", "a"))

    views = merge((WHY,), _draft(), edits)
    alone = merge((), None, (_edit("Alpha", "a"),))

    assert views is not None and alone is not None
    assert [(view.field, view.asked) for view in views] == [
        (WHY.label, True),
        ("Alpha", False),
        (COVER.label, False),
        ("Zeta", False),
    ]
    cover = views[2]
    assert (cover.text, cover.draft, cover.char_budget) == ("mine", DRAFTED, 100)
    assert views[1].char_budget == MAX_EDIT_LENGTH
    assert [(view.field, view.asked) for view in alone] == [("Alpha", False)]


@pytest.mark.parametrize(
    ("fields", "language", "stale"),
    [
        ((COVER,), "en", False),
        ((COVER,), None, False),
        ((COVER,), "fr", True),
        ((COVER, WHY), "en", True),
        ((WHY,), "en", True),
    ],
)
def test_a_draft_for_another_language_or_other_questions_is_stale(
    fields: tuple[AnswerField, ...], language: str | None, stale: bool
) -> None:
    views = merge(fields, _draft(), (), language=language)  # type: ignore[arg-type]

    assert views is not None
    assert {view.stale for view in views} == {stale}
    assert is_stale(_draft(), fields, language) is stale  # type: ignore[arg-type]


def test_without_a_draft_nothing_is_stale() -> None:
    views = merge((COVER,), None, (_edit(COVER.label, "x"),), language="fr")

    assert views is not None and not views[0].stale


def test_a_summary_takes_the_counts_a_later_stage_sets() -> None:
    adapted = JobSummary(cache_hit=True, tone_flags=2)

    merged = adapted.merged(
        JobSummary(answers=3, answer_flags=1, answers_result="failed", answers_reason="why")
    )

    assert merged == JobSummary(
        cache_hit=True,
        tone_flags=2,
        answers=3,
        answer_flags=1,
        answers_result="failed",
        answers_reason="why",
    )
    assert adapted.merged(JobSummary()) == adapted


INVENTED = InventedClaim(text="I ran AWS platforms.", reason="no_source")


def _checked_draft(check: ClaimCheck | None, claims: tuple[InventedClaim, ...] = ()) -> AnswerDraft:
    answer = DraftedAnswer(
        field=COVER.label,
        text=CLEAN_EN,
        char_budget=100,
        invented_claims=claims,
        claim_check=check,
    )
    return _draft().model_copy(update={"answers": (answer,)})


def test_a_flagged_claim_check_is_a_flag_and_counts_each_claim() -> None:
    draft = _checked_draft("flagged", (INVENTED, INVENTED))
    [answer] = draft.answers

    assert answer.flagged and answer.flag_count == 2
    assert draft.flagged_count == 1
    assert not _checked_draft("passed").answers[0].flagged
    assert not _checked_draft(None).answers[0].flagged  # unchecked is not a flag


def test_the_view_carries_the_draft_s_claim_flags() -> None:
    views = merge((COVER,), _checked_draft("flagged", (INVENTED,)), ())

    assert views is not None
    [view] = views
    assert (view.claim_check, view.invented_claims) == ("flagged", (INVENTED,))


def test_an_edit_shows_no_claim_flag() -> None:
    views = merge((COVER,), _checked_draft("flagged", (INVENTED,)), (_edit(COVER.label, CLEAN_EN),))

    assert views is not None
    [view] = views
    assert view.edited
    assert (view.claim_check, view.invented_claims) == (None, ())


def test_a_legacy_draft_reads_as_unchecked() -> None:
    legacy = {"field": COVER.label, "text": CLEAN_EN, "char_budget": 100}

    answer = DraftedAnswer.model_validate(legacy)

    assert (answer.claim_check, answer.invented_claims) == (None, ())
    views = merge((COVER,), _draft().model_copy(update={"answers": (answer,)}), ())
    assert views is not None and views[0].claim_check is None

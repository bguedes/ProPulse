"""Story 9.2: the pure plan of an answers-only run, what it keeps and what it drafts."""

from propulse.domain.answer_plan import plan_answers
from propulse.domain.answers import AnswerDraft, AnswerField, DraftedAnswer

KEY = "a" * 16
WHY = "Why this team?"
SYSTEM = "Describe a system you shipped"


def _draft(*answers: tuple[str, int], language: str = "en") -> AnswerDraft:
    return AnswerDraft(
        run_key=KEY,
        cache_key=KEY,
        offer_id="01920000-0000-7000-8000-0000000000aa",  # type: ignore[arg-type]
        target_language=language,  # type: ignore[arg-type]
        prompt_version="p",
        answers=tuple(
            DraftedAnswer(
                field=label, text=f"text of {label}", char_budget=budget, claim_check="passed"
            )
            for label, budget in answers
        ),
        created_at="2026-10-05T08:00:00Z",
    )


def _fields(*questions: tuple[str, int]) -> tuple[AnswerField, ...]:
    return tuple(AnswerField(label=label, char_budget=budget) for label, budget in questions)


def test_same_label_budget_and_language_is_kept_the_rest_drafted() -> None:
    plan = plan_answers(
        _fields((WHY, 300), (SYSTEM, 300)),
        _draft((WHY, 300), (SYSTEM, 900)),
        target_language="en",
        aliases={},
        reusable=True,
    )

    assert list(plan.kept) == [WHY]
    assert [field.label for field in plan.to_draft] == [SYSTEM]
    assert plan.changed == frozenset({SYSTEM})


def test_another_language_or_context_keeps_nothing_but_names_the_changed() -> None:
    previous = _draft((WHY, 300), (SYSTEM, 900))
    fields = _fields((WHY, 300), (SYSTEM, 300))

    for language, reusable in (("fr", True), ("en", False)):
        plan = plan_answers(
            fields,
            previous,
            target_language=language,  # type: ignore[arg-type]
            aliases={},
            reusable=reusable,
        )
        assert plan.kept == {}
        assert [field.label for field in plan.to_draft] == [WHY, SYSTEM]
        assert plan.changed == frozenset({SYSTEM})


def test_without_a_previous_draft_every_question_is_new() -> None:
    plan = plan_answers(_fields((WHY, 300)), None, target_language="en", aliases={}, reusable=False)

    assert [field.label for field in plan.to_draft] == [WHY]
    assert plan.changed == frozenset()


def test_merged_puts_every_answer_in_the_fields_order() -> None:
    previous = _draft((SYSTEM, 900))
    renamed = "Describe one system you shipped"
    plan = plan_answers(
        _fields((WHY, 300), (renamed, 900)),
        previous,
        target_language="en",
        aliases={SYSTEM: renamed},
        reusable=True,
    )
    new = (
        DraftedAnswer(field=WHY, text="new why", char_budget=300),
        DraftedAnswer(field=renamed, text="new system", char_budget=900),
    )

    merged = plan.merged(new)

    assert [(a.field, a.text) for a in merged] == [(WHY, "new why"), (renamed, "new system")]
    assert plan.changed == frozenset({renamed})

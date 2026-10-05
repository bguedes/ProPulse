"""Story 9.2: regenerating the answers redoes only the answers (the answers-only run)."""

from collections.abc import Iterator

import pytest

from propulse import observability
from propulse.domain.adaptation import NewAdaptation
from propulse.domain.answers import AnswerField, merge
from propulse.domain.ats import AtsTarget
from propulse.domain.llm import LlmRole
from propulse.pipeline.stages.answers import DRAFTED_EVENT, LIST_UNREAD, STATUS_CACHE_HIT
from tests.fixtures.adaptation import MemoryAdaptations, RoleGateway
from tests.fixtures.answer_lists import SettableLists, questions
from tests.fixtures.answers import (
    EN_TEXT,
    TONE_DIRTY,
    MemoryAnswerDrafts,
    MemoryAnswerEdits,
    application_of,
    build_answers_stage,
    drafter,
    faithful_answer_reader,
    fields_of,
)
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.cv.persona import faithful_document
from tests.fixtures.scoring import MemoryLedger, offer

KEY = "a" * 16
OTHER_KEY = "b" * 16
WHY = "Why this team?"
SYSTEM = "Describe a system you shipped"
SALARY = "Salary expectation"
NEW_QUESTION = "What would you change first?"
LONG = 900
SHORT = 300


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


class Rig:
    """An answers stage over an Offer already adapted, its field list settable."""

    def __init__(self, target: AtsTarget) -> None:
        self.gateway = RoleGateway(
            {
                LlmRole.ANSWER_DRAFTER: [drafter()],
                LlmRole.CLAIM_EXTRACTOR: [faithful_answer_reader],
            }
        )
        self.adaptations = MemoryAdaptations()
        self.offer = offer()
        self.adapt_key = KEY
        self.adapt(KEY)
        self.drafts = MemoryAnswerDrafts()
        self.lists = SettableLists(target)
        self.stage = build_answers_stage(
            self.gateway,
            self.adaptations,
            lambda _: self.adapt_key,
            self.drafts,
            ledger=MemoryLedger(),
            field_lists=self.lists,
        )

    def adapt(self, key: str, summary: str | None = None) -> None:
        document = faithful_document()
        if summary is not None:
            document = document.model_copy(update={"summary": (summary,)})
        self.adaptations.add(
            NewAdaptation(
                run_key=key,
                cache_key=key,
                offer_id=self.offer.id,
                cv_document=document,
                target_language="en",
                cv_version=1,
                prompt_version="p" * 16,
            )
        )
        self.adapt_key = key

    def drafted_fields(self) -> list[list[str]]:
        """The labels each drafter call carried, in order."""
        return [
            fields_of(messages)
            for role, messages, *_ in self.gateway.calls
            if role is LlmRole.ANSWER_DRAFTER
        ]

    def roles(self) -> list[LlmRole]:
        return [call[0] for call in self.gateway.calls]


def _first(rig: Rig) -> None:
    """A full answers run on the rig's current list, then its calls forgotten."""
    assert rig.stage.run(rig.offer).status == "ok"
    rig.gateway.calls.clear()


def test_only_the_new_question_is_drafted_and_the_others_are_kept(sink: RecordingSink) -> None:
    rig = Rig(questions((WHY, SHORT, "q1"), (SYSTEM, LONG, "q2")))
    _first(rig)
    before = rig.drafts.rows[-1]
    rig.lists.set(questions((WHY, SHORT, "q1"), (SYSTEM, LONG, "q2"), (NEW_QUESTION, SHORT, "q3")))

    result = rig.stage.run_answers(rig.offer)

    assert result.status == "ok" and not result.cache_hit
    assert rig.drafted_fields() == [[NEW_QUESTION]]  # one call, the new question only
    assert LlmRole.CV_ADAPTER not in rig.roles()
    stored = rig.drafts.rows[-1]
    assert [answer.field for answer in stored.answers] == [WHY, SYSTEM, NEW_QUESTION]
    assert stored.answers[:2] == before.answers[:2]  # kept as they were
    assert stored.cache_key == rig.stage.cache_key(rig.offer)  # Copy Package reads it current
    assert stored.run_key != stored.cache_key
    assert stored.drafted == (NEW_QUESTION,)
    [entry] = [e for e in sink.by_event(DRAFTED_EVENT) if e.payload.get("scope") == "answers"]
    assert (entry.payload["kept"], entry.payload["drafted"]) == (2, 1)


def test_a_changed_budget_redrafts_that_question_counted_changed(sink: RecordingSink) -> None:
    rig = Rig(questions((WHY, SHORT, "q1"), (SYSTEM, LONG, "q2")))
    _first(rig)
    rig.lists.set(questions((WHY, SHORT, "q1"), (SYSTEM, SHORT, "q2")))

    assert rig.stage.run_answers(rig.offer).status == "ok"

    assert rig.drafted_fields() == [[SYSTEM]]
    stored = rig.drafts.rows[-1]
    assert [(a.field, a.char_budget) for a in stored.answers] == [(WHY, SHORT), (SYSTEM, SHORT)]
    assert stored.drafted == (SYSTEM,)
    [entry] = [e for e in sink.by_event(DRAFTED_EVENT) if e.payload.get("scope") == "answers"]
    assert entry.payload["changed"] == 1


def test_a_label_moved_by_reference_is_redrafted_as_changed(sink: RecordingSink) -> None:
    rig = Rig(questions((WHY, SHORT, "q1"), (SYSTEM, LONG, "q2")))
    _first(rig)
    renamed = "Describe one system you shipped"
    rig.lists.set(questions((WHY, SHORT, "q1"), (renamed, LONG, "q2")), {SYSTEM: renamed})

    assert rig.stage.run_answers(rig.offer).status == "ok"

    assert rig.drafted_fields() == [[renamed]]
    assert [a.field for a in rig.drafts.rows[-1].answers] == [WHY, renamed]


def test_a_label_differing_only_by_whitespace_is_kept(sink: RecordingSink) -> None:
    rig = Rig(questions((WHY, SHORT, "q1")))
    _first(rig)
    rig.lists.set(questions((f"  {WHY} ", SHORT, "q1")))

    assert rig.stage.run_answers(rig.offer).status == "ok"

    assert rig.drafted_fields() == []
    [answer] = rig.drafts.rows[-1].answers
    assert answer.field == f"  {WHY} " and answer.text == EN_TEXT


def test_an_unforced_rerun_returns_the_stored_drafts_without_a_call(sink: RecordingSink) -> None:
    rig = Rig(questions((WHY, SHORT, "q1")))
    _first(rig)
    rig.lists.set(questions((WHY, SHORT, "q1"), (NEW_QUESTION, SHORT, "q2")))
    first = rig.stage.run_answers(rig.offer)
    rig.gateway.calls.clear()
    rows = len(rig.drafts.rows)

    again = rig.stage.run_answers(rig.offer)

    assert again.cache_hit and again.status == "ok"
    assert rig.gateway.calls == []
    assert len(rig.drafts.rows) == rows
    assert again.artifact == first.artifact
    assert sink.by_event(DRAFTED_EVENT)[-1].status == STATUS_CACHE_HIT


def test_two_runs_drafting_other_questions_get_other_run_keys(sink: RecordingSink) -> None:
    rig = Rig(questions((WHY, SHORT, "q1")))
    _first(rig)
    rig.lists.set(questions((WHY, SHORT, "q1"), (NEW_QUESTION, SHORT, "q2")))
    one = rig.stage.run_answers(rig.offer)
    rig.lists.set(questions((WHY, SHORT, "q1"), (NEW_QUESTION, SHORT, "q2"), (SALARY, SHORT, "q3")))
    two = rig.stage.run_answers(rig.offer)

    assert rig.drafted_fields() == [[NEW_QUESTION], [SALARY]]
    assert one.run_key is not None and two.run_key is not None
    assert len({one.run_key, two.run_key, rig.drafts.rows[0].run_key}) == 3


def test_a_removed_question_is_restored_without_a_call(sink: RecordingSink) -> None:
    rig = Rig(questions((WHY, SHORT, "q1"), (SYSTEM, LONG, "q2")))
    _first(rig)
    rig.lists.set(questions((WHY, SHORT, "q1")))

    result = rig.stage.run_answers(rig.offer)

    assert result.status == "ok" and not result.cache_hit
    assert rig.gateway.calls == []
    stored = rig.drafts.rows[-1]
    assert [a.field for a in stored.answers] == [WHY]
    assert stored.cache_key == rig.stage.cache_key(rig.offer)


def test_another_adaptation_redrafts_every_question_never_the_cv(sink: RecordingSink) -> None:
    rig = Rig(questions((WHY, SHORT, "q1"), (SYSTEM, LONG, "q2")))
    _first(rig)
    rig.adapt(OTHER_KEY, summary="Architect of retrieval platforms, adapted again.")
    adaptations = len(rig.adaptations.rows)

    assert rig.stage.run_answers(rig.offer).status == "ok"

    assert rig.drafted_fields() == [[WHY, SYSTEM]]
    assert LlmRole.CV_ADAPTER not in rig.roles()
    assert len(rig.adaptations.rows) == adaptations  # no adaptation row written


def test_without_an_adaptation_it_fails_without_a_call(sink: RecordingSink) -> None:
    rig = Rig(questions((WHY, SHORT, "q1")))
    rig.adapt_key = OTHER_KEY  # nothing stored under the current key

    result = rig.stage.run_answers(rig.offer)

    assert result.status == "failed"
    assert rig.gateway.calls == [] and rig.drafts.rows == []


def test_edits_survive_and_a_changed_question_flags_the_edit(sink: RecordingSink) -> None:
    rig = Rig(questions((WHY, SHORT, "q1"), (SYSTEM, LONG, "q2")))
    _first(rig)
    application = application_of(rig.offer)
    edits = MemoryAnswerEdits()
    mine = "My own words about the system. " * 12  # longer than the new budget
    edits.put(application.id, SYSTEM, mine, char_budget=LONG)
    edits.put(application.id, WHY, "My own reason.", char_budget=SHORT)
    rig.lists.set(questions((WHY, SHORT, "q1"), (SYSTEM, SHORT, "q2")))
    fields = (
        AnswerField(label=WHY, char_budget=SHORT),
        AnswerField(label=SYSTEM, char_budget=SHORT),
    )

    before = merge(fields, rig.drafts.rows[-1], edits.for_application(application.id))
    assert rig.stage.run_answers(rig.offer).status == "ok"
    after = merge(fields, rig.drafts.rows[-1], edits.for_application(application.id))

    assert before is not None and after is not None
    for views in (before, after):
        why, system = views
        assert (why.text, why.question_changed) == ("My own reason.", False)
        assert system.text == mine  # kept verbatim, never cut
        assert system.over_budget and system.question_changed
    edits.put(application.id, SYSTEM, "Shorter, re-read.", char_budget=SHORT)
    [_, reread] = merge(fields, rig.drafts.rows[-1], edits.for_application(application.id)) or ()
    assert not reread.question_changed
    rig.lists.set(questions((WHY, SHORT, "q1"), (SYSTEM, SHORT, "q2"), (SALARY, SHORT, "q3")))
    assert rig.stage.run_answers(rig.offer).status == "ok"  # a second run after the re-edit
    [_, still] = merge(fields, rig.drafts.rows[-1], edits.for_application(application.id)) or ()
    assert not still.question_changed


def test_an_edit_rewritten_before_regenerating_is_never_flagged(sink: RecordingSink) -> None:
    rig = Rig(questions((WHY, SHORT, "q1"), (SYSTEM, LONG, "q2")))
    _first(rig)
    application = application_of(rig.offer)
    edits = MemoryAnswerEdits()
    edits.put(application.id, SYSTEM, "Written for the long question.", char_budget=LONG)
    rig.lists.set(questions((WHY, SHORT, "q1"), (SYSTEM, SHORT, "q2")))
    edits.put(application.id, SYSTEM, "Rewritten for the short one.", char_budget=SHORT)
    fields = tuple(AnswerField(label=label, char_budget=SHORT) for label in (WHY, SYSTEM))

    for _ in range(2):
        assert rig.stage.run_answers(rig.offer).status == "ok"
        views = merge(fields, rig.drafts.rows[-1], edits.for_application(application.id)) or ()
        assert not any(view.question_changed for view in views)


def test_an_edit_under_a_moved_label_is_flagged(sink: RecordingSink) -> None:
    rig = Rig(questions((SYSTEM, LONG, "q2")))
    _first(rig)
    application = application_of(rig.offer)
    edits = MemoryAnswerEdits()
    edits.put(application.id, SYSTEM, "Mine.", char_budget=LONG)
    renamed = "Describe one system you shipped"
    rig.lists.set(questions((renamed, LONG, "q2")), {SYSTEM: renamed})
    assert rig.stage.run_answers(rig.offer).status == "ok"

    [view] = (
        merge(
            (AnswerField(label=renamed, char_budget=LONG),),
            rig.drafts.rows[-1],
            edits.for_application(application.id),
            aliases={SYSTEM: renamed},
        )
        or ()
    )

    assert (view.text, view.question_changed) == ("Mine.", True)


def test_an_unchecked_draft_is_redrafted_never_kept(sink: RecordingSink) -> None:
    rig = Rig(questions((WHY, SHORT, "q1"), (SYSTEM, LONG, "q2")))
    _first(rig)
    stored = rig.drafts.rows[-1]
    unchecked = stored.model_copy(
        update={
            "run_key": "c" * 16,
            "answers": (
                stored.answers[0].model_copy(update={"claim_check": None}),
                stored.answers[1],
            ),
        }
    )
    rig.drafts.rows = [*rig.drafts.rows, unchecked]

    result = rig.stage.run_answers(rig.offer)

    assert not result.cache_hit  # never a cache hit while an answer is unchecked
    assert rig.drafted_fields() == [[WHY]]
    assert all(answer.claim_check is not None for answer in rig.drafts.rows[-1].answers)


def test_kept_answers_keep_their_flags(sink: RecordingSink) -> None:
    rig = Rig(questions((WHY, SHORT, "q1")))
    rig.gateway.replies = {
        **rig.gateway.replies,
        LlmRole.ANSWER_DRAFTER: [drafter(lambda field, language: TONE_DIRTY)],
    }
    _first(rig)
    flagged = rig.drafts.rows[-1].answers[0]
    assert flagged.tone_violations
    rig.gateway.replies = {**rig.gateway.replies, LlmRole.ANSWER_DRAFTER: [drafter()]}
    rig.lists.set(questions((WHY, SHORT, "q1"), (NEW_QUESTION, SHORT, "q2")))

    assert rig.stage.run_answers(rig.offer).status == "ok"

    kept, new = rig.drafts.rows[-1].answers
    assert kept == flagged and not new.tone_violations


def test_the_drafter_reads_the_kept_answers_as_context(sink: RecordingSink) -> None:
    rig = Rig(questions((WHY, SHORT, "q1")))
    _first(rig)
    rig.lists.set(questions((WHY, SHORT, "q1"), (NEW_QUESTION, SHORT, "q2")))

    rig.stage.run_answers(rig.offer)

    [call] = [m for role, m, *_ in rig.gateway.calls if role is LlmRole.ANSWER_DRAFTER]
    content = call[-1].content
    kept = content.split("<kept_answers>\n")[1]
    assert WHY in kept and NEW_QUESTION not in kept
    assert fields_of(call) == [NEW_QUESTION]


def test_a_fallback_list_is_refused_without_storing(sink: RecordingSink) -> None:
    rig = Rig(questions((WHY, SHORT, "q1")))
    _first(rig)
    rows = len(rig.drafts.rows)
    rig.lists.set(questions((WHY, SHORT, "q1")).model_copy(update={"fallback": True}))

    result = rig.stage.run_answers(rig.offer)

    assert result.status == "degraded" and result.reason == LIST_UNREAD
    assert rig.gateway.calls == [] and len(rig.drafts.rows) == rows


def test_colliding_cleaned_labels_are_drafted_once(sink: RecordingSink) -> None:
    rig = Rig(questions((WHY, SHORT, "q1")))
    rig.lists.set(questions((NEW_QUESTION, SHORT, "q1"), (f" {NEW_QUESTION}  ", 900, "q2")))
    rig.drafts.rows = []

    assert rig.stage.run_answers(rig.offer).status == "ok"

    assert rig.drafted_fields() == [[NEW_QUESTION]]
    first, twin = rig.drafts.rows[-1].answers
    assert (twin.field, twin.char_budget, twin.text) == (f" {NEW_QUESTION}  ", 900, first.text)
    assert rig.drafts.rows[-1].drafted == (NEW_QUESTION, f" {NEW_QUESTION}  ")

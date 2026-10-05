"""Story 6.4: one resolver (observed wins, never merged), the read on request, and drafting
against the real questions."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from propulse import observability
from propulse.domain.adaptation import NewAdaptation
from propulse.domain.ats import AtsType, Confidence, FieldKind, anticipate
from propulse.domain.driver import ControlKind, DriverStatus, ObservedControl
from propulse.domain.form_keys import form_key
from propulse.domain.llm import LlmRole
from propulse.domain.offers import Offer
from propulse.pipeline.answer_book import offer_questions
from propulse.pipeline.field_lists import ANTICIPATED, FAILED_EVENT, FieldLists
from propulse.pipeline.field_reading import OBSERVED_EVENT, FieldReading, ReadNote
from propulse.pipeline.form_driving import READ_EVENT, FormDriving
from propulse.ports.errors import FormNotReadable
from tests.fixtures.adaptation import MemoryAdaptations, RoleGateway
from tests.fixtures.answers import (
    FIELDS_BLOCK,
    MemoryAnswerDrafts,
    build_answers_stage,
    drafter,
    faithful_answer_reader,
)
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.cv.persona import faithful_document
from tests.fixtures.observed import (
    LEVER_APPLY,
    LEVER_SAME_FORM,
    REAL_QUESTION,
    REAL_SHORT_QUESTION,
    SALARY,
    MemoryObservedForms,
    RecordingDriver,
    observed_form,
)
from tests.fixtures.scoring import offer

REPO: Path = Path(__file__).resolve().parents[3]
KEY = "a" * 16


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


def _offer(apply_url: str | None = LEVER_APPLY, display_no: int = 1) -> Offer:
    return offer(display_no).model_copy(update={"apply_url": apply_url})


class Reading:
    """The read on request over a recording driver and in-memory observed lists."""

    def __init__(self, driver: RecordingDriver | None = None) -> None:
        self.driver = driver or RecordingDriver()
        self.observed = MemoryObservedForms()
        self.lists = FieldLists(self.observed)
        self.reading = FieldReading(FormDriving(self.driver), self.observed, self.lists)


# ------------------------------------------------------------------- the resolver


def test_without_a_stored_read_the_list_is_anticipated() -> None:
    reading = Reading()
    first = _offer()
    assert reading.lists.current(first) == anticipate(LEVER_APPLY)
    assert ANTICIPATED.current(first) == anticipate(LEVER_APPLY)
    no_url = _offer(None)
    assert reading.lists.current(no_url) == anticipate(no_url.listing_url)


def test_an_observed_list_wins_and_is_never_merged(sink: RecordingSink) -> None:
    reading = Reading()
    first = _offer()

    outcome = reading.reading.read(first)

    assert outcome.status is DriverStatus.OK and outcome.stored
    shown = reading.lists.current(first)
    assert shown.source is Confidence.OBSERVED
    assert {field.confidence for field in shown.fields} == {Confidence.OBSERVED}
    labels = [field.label for field in shown.fields]
    assert labels == ["Full name", "Email", REAL_QUESTION, REAL_SHORT_QUESTION, SALARY, "Country"]
    anticipated_only = {f.label for f in anticipate(LEVER_APPLY).fields} - set(labels)
    assert anticipated_only, "the registry list has fields the form does not ask"
    assert outcome.field_list == shown


def test_a_second_offer_on_the_same_form_reuses_the_list_without_a_browser() -> None:
    reading = Reading()
    reading.reading.read(_offer())
    assert len(reading.driver.reads) == 1

    second = _offer(LEVER_SAME_FORM, display_no=2)
    shown = reading.lists.current(second)

    assert shown.source is Confidence.OBSERVED
    assert len(reading.driver.reads) == 1  # no call for the second Offer
    row = reading.observed.rows[0]
    assert (row.key.ats, row.key.employer) == (AtsType.LEVER, "example")
    assert row.key == form_key(LEVER_SAME_FORM)


def test_another_posting_of_the_employer_does_not_inherit_it() -> None:
    reading = Reading()
    reading.reading.read(_offer())
    other = _offer("https://jobs.lever.co/example/another-posting", display_no=2)
    assert reading.lists.current(other).source is Confidence.ANTICIPATED


def test_a_store_failure_falls_back_to_the_anticipated_list(sink: RecordingSink) -> None:
    reading = Reading()
    reading.observed.fail = True
    first = _offer()

    shown = reading.lists.current(first)
    assert shown.fallback is True
    assert shown.model_copy(update={"fallback": False}) == anticipate(LEVER_APPLY)

    entry = next(e for e in sink.entries if e.event == FAILED_EVENT)
    assert entry.component.value == "field_anticipator"
    assert entry.payload == {"error_type": "StoreError"}


# ------------------------------------------------------------------- the read on request


@pytest.mark.parametrize(
    ("url", "reason", "board"),
    [
        (None, "no_apply_url", None),
        ("https://www.linkedin.com/jobs/view/1", "job_board", "linkedin.com"),
        ("https://careers.example.com/jobs/1", "not_allowlisted", None),
        ("https://boards.greenhouse.io.evil.example/x/jobs/1", "not_allowlisted", None),
    ],
)
def test_an_unreadable_offer_is_refused_and_nothing_is_called(
    url: str | None, reason: str, board: str | None, sink: RecordingSink
) -> None:
    reading = Reading()

    with pytest.raises(FormNotReadable) as refused:
        reading.reading.read(_offer(url))

    assert (refused.value.reason, refused.value.board) == (reason, board)
    assert reading.driver.reads == []
    assert sink.entries == []


@pytest.mark.parametrize(
    "form",
    [
        observed_form(status=DriverStatus.LOGIN_REQUIRED),
        observed_form(status=DriverStatus.CAPTCHA),
        observed_form(status=DriverStatus.ACCOUNT_REQUIRED),
        observed_form(status=DriverStatus.HOST_REFUSED),
        observed_form(status=DriverStatus.JOB_BOARD_REFUSED),
        observed_form(status=DriverStatus.NO_FORM),
        observed_form(status=DriverStatus.FORM_IN_FRAME),
        observed_form(status=DriverStatus.DRIVER_BUSY),
        observed_form(truncated=True),
        observed_form(
            controls=(
                ObservedControl(
                    reference="input|id|p", label="Password", kind=ControlKind.PASSWORD
                ),
            )
        ),
    ],
)
def test_a_read_that_cannot_be_stored_leaves_the_anticipated_list(
    form: object, sink: RecordingSink
) -> None:
    reading = Reading(RecordingDriver(form=form))  # type: ignore[arg-type]
    first = _offer()

    outcome = reading.reading.read(first)

    assert not outcome.stored
    assert reading.observed.rows == []
    assert outcome.field_list == anticipate(LEVER_APPLY)
    assert sink.events() == [READ_EVENT]


def test_a_stored_read_is_audited_by_counts_and_hashes_only(
    sink: RecordingSink, capsys: pytest.CaptureFixture[str]
) -> None:
    reading = Reading()
    first = _offer()

    reading.reading.read(first)

    assert sink.events() == [READ_EVENT, OBSERVED_EVENT]
    entry = sink.entries[1]
    key = form_key(LEVER_APPLY)
    assert key is not None
    assert entry.component.value == "field_anticipator"
    assert entry.offer_id == first.id
    assert entry.payload == {
        "ats": "lever",
        "employer": "example",
        "form_key_hash": key.hash,
        "fields": 6,
        "open_questions": 2,
        "facts": 1,
    }
    out = capsys.readouterr().out
    for label in (REAL_QUESTION, REAL_SHORT_QUESTION, SALARY, "Full name"):
        assert label not in sink.dumps()
        assert label not in out


# ------------------------------------------------------------------- every caller


def test_the_answer_book_asks_the_observed_open_questions() -> None:
    reading = Reading()
    first = _offer()
    before = [question.label for question in offer_questions(first, reading.lists)]
    reading.reading.read(first)

    questions = offer_questions(first, reading.lists)

    assert before != [question.label for question in questions]
    assert [(q.label, q.char_budget) for q in questions] == [
        (REAL_QUESTION, 1000),
        (REAL_SHORT_QUESTION, 500),
    ]


class Drafting:
    """An answers stage over an adapted Offer, its field lists resolved by ``lists``."""

    def __init__(self, lists: FieldLists, first: Offer) -> None:
        self.gateway = RoleGateway(
            {
                LlmRole.ANSWER_DRAFTER: [drafter(), drafter()],
                LlmRole.CLAIM_EXTRACTOR: [faithful_answer_reader, faithful_answer_reader],
            }
        )
        adaptations = MemoryAdaptations()
        adaptations.add(
            NewAdaptation(
                run_key=KEY,
                cache_key=KEY,
                offer_id=first.id,
                cv_document=faithful_document(),
                target_language="en",
                cv_version=1,
                prompt_version="p" * 16,
            )
        )
        self.drafts = MemoryAnswerDrafts()
        self.stage = build_answers_stage(
            self.gateway, adaptations, lambda _: KEY, self.drafts, field_lists=lists
        )

    def fields_sent(self) -> list[list[dict[str, object]]]:
        import json

        sent = []
        for role, messages, *_ in self.gateway.calls:
            if role is not LlmRole.ANSWER_DRAFTER:
                continue
            for message in messages:
                found = FIELDS_BLOCK.search(message.content)
                if found is not None:
                    sent.append(json.loads(found.group(1)))
        return sent


def test_drafting_runs_against_the_real_questions_and_marks_the_old_draft_stale() -> None:
    reading = Reading()
    first = _offer()
    drafting = Drafting(reading.lists, first)
    before_key = drafting.stage.cache_key(first)
    earlier = drafting.stage.run(first)
    assert earlier.status == "ok"

    reading.reading.read(first)
    after_key = drafting.stage.cache_key(first)
    drafted = drafting.stage.run(first)

    assert before_key != after_key
    assert earlier.artifact is not None and earlier.artifact.cache_key == before_key
    assert drafted.status == "ok" and drafted.artifact is not None
    assert drafted.artifact.cache_key == after_key
    sent = drafting.fields_sent()
    assert sent[-1] == [
        {"char_budget": 1000, "field": REAL_QUESTION},
        {"char_budget": 500, "field": REAL_SHORT_QUESTION},
    ]
    template = [item["field"] for item in sent[0]]
    assert REAL_QUESTION not in template
    drafted_fields = [answer.field for answer in drafted.artifact.answers]
    assert SALARY not in drafted_fields and "Country" not in drafted_fields


def test_fact_choice_and_unlabelled_fields_are_never_drafted() -> None:
    reading = Reading(
        RecordingDriver(
            form=observed_form(
                controls=(
                    ObservedControl(reference="input|id|s", label=SALARY, kind=ControlKind.TEXT),
                    ObservedControl(
                        reference="select|id|c", label="Country", kind=ControlKind.SELECT
                    ),
                    ObservedControl(
                        reference="textarea|nth|0", label="", kind=ControlKind.TEXTAREA
                    ),
                    ObservedControl(reference="input|id|w", label="Why us?", kind=ControlKind.TEXT),
                )
            )
        )
    )
    first = _offer()
    reading.reading.read(first)

    kinds = [field.kind for field in reading.lists.current(first).fields]
    assert kinds == [FieldKind.FACT, FieldKind.CHOICE, FieldKind.FACT, FieldKind.OPEN_QUESTION]
    assert [q.label for q in offer_questions(first, reading.lists)] == ["Why us?"]


def test_anticipate_is_called_only_by_the_resolver() -> None:
    callers = [
        path.relative_to(REPO).as_posix()
        for ring in ("propulse/pipeline", "propulse/api")
        for path in sorted((REPO / ring).rglob("*.py"))
        if "anticipate(" in path.read_text(encoding="utf-8")
    ]
    assert callers == ["propulse/pipeline/field_lists.py"]


# ------------------------------------------------------------------ review folds (6.4)


def test_an_ok_read_that_keeps_nothing_says_so() -> None:
    reading = Reading(RecordingDriver(form=observed_form(truncated=True)))
    outcome = reading.reading.read(_offer())
    assert (outcome.stored, outcome.note) == (False, ReadNote.NOT_KEPT)


@pytest.mark.parametrize(
    "landed",
    [
        "https://jobs.lever.co/example/another-posting",
        "https://jobs.lever.co/example/5a1b-22c3/login",
        "https://accounts.google.com/signin",
    ],
)
def test_a_read_that_ended_on_another_form_stores_nothing(landed: str) -> None:
    form = observed_form().model_copy(update={"page_url": landed})
    reading = Reading(RecordingDriver(form=form))

    outcome = reading.reading.read(_offer())

    assert (outcome.stored, outcome.note) == (False, ReadNote.REDIRECTED)
    assert reading.observed.rows == []
    assert outcome.field_list == anticipate(LEVER_APPLY)


def test_the_same_form_reached_with_another_query_is_stored() -> None:
    form = observed_form().model_copy(update={"page_url": LEVER_SAME_FORM})
    outcome = Reading(RecordingDriver(form=form)).reading.read(_offer())
    assert outcome.stored


def test_a_write_failure_after_a_good_read_is_named(sink: RecordingSink) -> None:
    reading = Reading()
    reading.observed.fail_add = True

    outcome = reading.reading.read(_offer())

    assert (outcome.status, outcome.stored, outcome.note) == (
        DriverStatus.OK,
        False,
        ReadNote.STORE_FAILED,
    )
    assert outcome.field_list == anticipate(LEVER_APPLY)
    assert sink.events() == [READ_EVENT]


def test_new_questions_are_named_and_a_reread_keeps_its_answers_attached() -> None:
    reading = Reading()
    first = _offer()
    assert reading.reading.read(first).note is ReadNote.QUESTIONS_CHANGED
    assert reading.reading.read(first).note is None  # the same form again: nothing moved

    moved = observed_form(
        controls=(
            ObservedControl(
                reference="textarea|id|q1",
                label="Describe an AI system you shipped",
                kind=ControlKind.TEXTAREA,
                maxlength=1000,
            ),
            ObservedControl(
                reference="input|id|q2", label=REAL_SHORT_QUESTION, kind=ControlKind.TEXT
            ),
        )
    )
    reading.driver.form = moved
    outcome = reading.reading.read(first)

    assert outcome.note is ReadNote.QUESTIONS_CHANGED
    resolved = reading.lists.resolve(first)
    assert resolved.aliases == {REAL_QUESTION: "Describe an AI system you shipped"}


def test_a_prefilled_value_reaches_neither_the_store_nor_the_audit(
    sink: RecordingSink, capsys: pytest.CaptureFixture[str]
) -> None:
    secret = "PREFILLED-must-not-leak"  # pragma: allowlist secret
    form = observed_form().model_copy(
        update={"page_url": f"{LEVER_APPLY}?email={secret}", "remedy": secret}
    )
    reading = Reading(RecordingDriver(form=form))

    reading.reading.read(_offer())

    stored = reading.observed.rows[0]
    assert secret not in stored.form.model_dump_json() + stored.target.model_dump_json()
    assert secret not in sink.dumps()
    assert secret not in capsys.readouterr().out

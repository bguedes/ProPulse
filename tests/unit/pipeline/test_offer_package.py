"""The package service (stories 3.1, 3.4, 3.10A): adapt, then freeze the package in one call.

A rejection is shown by the preview and never exported. Copy Package freezes one version per
distinct content, with its own files, and never changes the Application's status.
"""

from collections.abc import Iterator
from uuid import UUID

import pytest

from propulse import observability
from propulse.domain.answers import DraftedAnswer, NewAnswerDraft
from propulse.domain.claim_diff import ClaimExtraction
from propulse.domain.components import Component
from propulse.domain.driver import CLIPBOARD_FALLBACK, DriverStatus, FormRequest
from propulse.domain.export import ExportResult
from propulse.domain.jobs import Job, JobStatus
from propulse.domain.llm import LlmRole
from propulse.domain.offers import Offer
from propulse.pipeline.answer_book import AnswerBook
from propulse.pipeline.form_driving import FormDriving
from propulse.pipeline.offer_package import (
    EXPORT_FAILED_EVENT,
    FROZEN_EVENT,
    VIEWED_EVENT,
    OfferPackage,
    Package,
    RejectedPackage,
)
from propulse.pipeline.stages.adapt import ADAPTED_EVENT, AdaptStage, cv_hash, load_prompt
from propulse.ports.errors import (
    AdaptationRejected,
    AdaptationStale,
    AnswersStale,
    ExportFailed,
    GenerationRunning,
    NoCvImported,
    NotAdapted,
    OfferNotFound,
    OfferNotHydrated,
    OfferNotScored,
    StoreError,
)
from tests.fixtures.adaptation import (
    ADAPTED_MARKER,
    HOST_PATH,
    FakeExporter,
    MemoryAdaptations,
    MemoryRejections,
    RoleGateway,
    adapted_document,
    faithful_extractor,
    score_in,
)
from tests.fixtures.answers import (
    MemoryAnswerDrafts,
    MemoryAnswerEdits,
    MemoryApplications,
    application_of,
    build_answers_stage,
)
from tests.fixtures.cv.fakes import MemoryInputs, RecordingSink
from tests.fixtures.cv.persona import faithful_document
from tests.fixtures.jobs import MemoryJobs
from tests.fixtures.packages import MemoryPackageSnapshots
from tests.fixtures.scoring import MemoryLedger, MemoryScores, cv_version, offer


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


class Rig:
    """The service on a real stage and in-memory stores, around one scored Offer."""

    def __init__(self, *, fail_export: bool = False) -> None:
        self.offer = offer(description="We build RAG platforms.")
        self.gateway = RoleGateway(
            {
                LlmRole.CV_ADAPTER: [adapted_document() for _ in range(3)],
                LlmRole.CLAIM_EXTRACTOR: [faithful_extractor],
            }
        )
        self.adaptations = MemoryAdaptations()
        self.rejections = MemoryRejections()
        self.exporter = FakeExporter(fail=fail_export)
        self.scores = MemoryScores()
        self.scores.add(score_in(self.offer))
        self.inputs = MemoryInputs()
        self.inputs.versions = [cv_version()]
        self.application = application_of(self.offer)
        self.applications = MemoryApplications({self.offer.id: self.application})
        self.drafts = MemoryAnswerDrafts()
        self.edits = MemoryAnswerEdits()
        self.book = AnswerBook(self.find, self.applications, self.drafts, self.edits, self.scores)
        self.snapshots = MemoryPackageSnapshots()
        self.jobs = MemoryJobs()
        self.service = self.build()

    def build(self, prompt: str | None = None, chain: str = "e" * 16) -> OfferPackage:
        """The service on a stage with ``prompt`` and the CV_ADAPTER chain version ``chain``."""
        stage = AdaptStage(
            self.gateway,
            inputs=self.inputs,
            scores=self.scores,
            adaptations=self.adaptations,
            rejections=self.rejections,
            ledger=MemoryLedger(),
            call_budget_s=900.0,
            chain_version=chain,
            extractor_budget_s=300.0,
            extractor_chain_version="f" * 16,
            prompt=prompt,
        )
        self.stage = stage
        self.drafter = build_answers_stage(
            self.gateway, self.adaptations, stage.cache_key, self.drafts, inputs=self.inputs
        )
        return OfferPackage(
            self.find,
            stage.run,
            self.adaptations,
            self.exporter,
            cache_key=stage.cache_key,
            rejections=self.rejections,
            applications=self.applications,
            answers=self.book.read,
            snapshots=self.snapshots,
            latest_job=self.jobs.latest_for_offer,
            answers_cache_key=self.drafter.cache_key,
        )

    def adapter_calls(self) -> int:
        return self.gateway.roles().count(LlmRole.CV_ADAPTER)

    def find(self, ref: UUID | int) -> Offer:
        if ref in (self.offer.id, self.offer.display_no):
            return self.offer
        raise OfferNotFound("no Offer has this id or number")


def test_adapt_finds_the_offer_and_runs_the_stage(sink: RecordingSink) -> None:
    rig = Rig()

    found, result = rig.service.adapt(rig.offer.display_no)

    assert found == rig.offer
    assert result.status == "ok" and result.artifact is not None
    forced = rig.service.adapt(rig.offer.id, force=True)[1]
    assert forced.run_key != result.run_key


def test_the_package_freezes_the_current_adaptation_as_version_one(
    sink: RecordingSink, capsys: pytest.CaptureFixture[str]
) -> None:
    rig = Rig()
    rig.service.adapt(1)

    package = rig.service.package(1)

    current = rig.adaptations.rows[-1]
    assert rig.exporter.exported == [(rig.offer.id, current.cv_document, "en")]
    host = HOST_PATH.format(offer_id=rig.offer.id, version=1, name="Alex Example")
    assert (package.host_path, package.adaptation) == (host, current)
    assert (package.version, package.created) == (1, True)
    assert package.block.startswith(
        "--- First name ---\nAlex\n--- Last name ---\nExample\n--- Email ---\nalex@example.com\n"
    )
    assert "--- LinkedIn ---\n\n" in package.block  # the persona has no link: an empty line
    assert f"--- CV ---\n{host}\n" in package.block
    assert package.block.endswith(f"--- CV file ---\n{host}")
    [snapshot] = rig.snapshots.rows
    assert snapshot.block == package.block
    assert (snapshot.package_version, snapshot.application_id) == (1, rig.application.id)
    assert (snapshot.adaptation_run_key, snapshot.answers_run_key) == (current.run_key, None)
    assert snapshot.docx_host_path == host and snapshot.docx_hash == package.file_hash
    pdf = host.removesuffix(".docx") + ".pdf"
    assert package.pdf_host_path == snapshot.pdf_host_path == pdf
    [entry] = sink.by_event(FROZEN_EVENT)
    assert entry.component is Component.PACKAGE_ASSEMBLER
    assert entry.payload == {
        "version": 1,
        "docx_hash": package.file_hash,
        "pdf_hash": package.pdf_file_hash,
        "field_count": 8,
        "answer_count": 2,
        "answered_count": 0,
        "answers_dropped": 0,
        "created": True,
    }
    assert package.pdf_file_hash
    assert entry.run_key == current.run_key
    out = capsys.readouterr().out
    assert "alex@example.com" not in out
    assert ADAPTED_MARKER not in out


def test_the_preview_writes_nothing_and_names_the_file(sink: RecordingSink) -> None:
    rig = Rig()
    rig.service.adapt(1)

    preview = rig.service.preview(1)

    assert rig.exporter.exported == []
    assert sink.by_event(FROZEN_EVENT) == []
    assert preview.file_hash is None and preview.pdf_file_hash is None
    assert rig.snapshots.rows == []
    host = HOST_PATH.format(offer_id=rig.offer.id, version=1, name="Alex Example")
    assert preview.host_path == host
    assert preview.pdf_host_path == host.removesuffix(".docx") + ".pdf"
    assert (preview.version, preview.created) == (1, True)
    assert preview.block == rig.service.package(1).block
    [viewed] = sink.by_event(VIEWED_EVENT)
    assert (viewed.actor, viewed.component) == ("bruno", Component.API)
    assert viewed.payload["structure_passed"] == viewed.payload["structure_checks"] == 7
    assert viewed.payload["structure_failed"] == ()


def test_no_adaptation_yet_renders_nothing(sink: RecordingSink) -> None:
    rig = Rig()

    with pytest.raises(NotAdapted, match="offer adapt 1"):
        rig.service.package(1)
    with pytest.raises(NotAdapted):
        rig.service.preview(1)

    assert rig.exporter.exported == []
    assert sink.by_event(FROZEN_EVENT) == []


def test_an_adaptation_of_an_older_cv_is_stale(sink: RecordingSink) -> None:
    rig = Rig()
    rig.service.adapt(1)
    rig.inputs.versions = [*rig.inputs.versions, cv_version(2)]  # the CV was imported again

    with pytest.raises(AdaptationStale, match="offer adapt 1"):
        rig.service.package(1)

    assert rig.exporter.exported == []
    rig.service.adapt(1)
    assert rig.service.package(1).adaptation.cv_version == 2


def test_an_adaptation_in_another_language_is_stale(sink: RecordingSink) -> None:
    rig = Rig()
    rig.service.adapt(1)
    rig.scores.add(score_in(rig.offer, "fr"))  # rescored: now a French Offer

    with pytest.raises(AdaptationStale):
        rig.service.preview(1)

    rig.service.adapt(1)
    package = rig.service.package(1)
    assert package.adaptation.target_language == "fr"
    assert rig.exporter.exported[-1][2] == "fr"


def test_an_adaptation_of_text_pasted_since_is_stale(sink: RecordingSink) -> None:
    rig = Rig()
    rig.service.adapt(1)
    rig.offer = rig.offer.model_copy(update={"description": "We now build agent platforms."})
    rig.scores.add(score_in(rig.offer))  # re-scored for the new text (story 9.1)

    with pytest.raises(AdaptationStale, match="offer adapt 1"):
        rig.service.package(1)
    with pytest.raises(AdaptationStale):
        rig.service.preview(1)

    assert rig.exporter.exported == []
    rig.service.adapt(1)
    assert rig.service.package(1).adaptation == rig.adaptations.rows[-1]


@pytest.mark.parametrize(
    "changed",
    [{"prompt": load_prompt() + "\nOne more rule."}, {"chain": "f" * 16}],
    ids=["prompt", "chain"],
)
def test_an_adaptation_by_another_prompt_or_chain_is_stale(
    sink: RecordingSink, changed: dict[str, str]
) -> None:
    rig = Rig()
    rig.service.adapt(1)
    rig.service = rig.build(**changed)

    with pytest.raises(AdaptationStale):
        rig.service.package(1)

    rig.service.adapt(1)
    assert rig.adapter_calls() == 2
    assert rig.service.package(1).adaptation == rig.adaptations.rows[-1]


def test_an_adaptation_found_again_under_the_current_key_is_current(sink: RecordingSink) -> None:
    rig = Rig()
    first = rig.service.adapt(1)[1]
    original = rig.offer
    rig.offer = original.model_copy(update={"description": "Another text."})
    rig.scores.add(score_in(rig.offer))  # each text is re-scored (story 9.1)
    rig.service.adapt(1)
    rig.offer = original  # the first text is pasted back: its adaptation is current again
    rig.scores.add(score_in(rig.offer))

    package = rig.service.package(1)

    assert package.adaptation == first.artifact
    assert rig.adapter_calls() == 2


def test_a_score_of_another_text_is_no_score(sink: RecordingSink) -> None:
    rig = Rig()
    rig.offer = rig.offer.model_copy(update={"description": "Pasted since the Score."})

    with pytest.raises(OfferNotScored):  # story 9.1: the Score judged the text before
        rig.service.adapt(1)
    rig.scores.add(score_in(rig.offer))
    assert rig.service.adapt(1)[1].status == "ok"


def test_the_package_needs_a_score_and_a_cv(sink: RecordingSink) -> None:
    rig = Rig()
    rig.service.adapt(1)
    rig.inputs.versions = []

    with pytest.raises(NoCvImported):
        rig.service.package(1)

    rig.scores.rows = []
    with pytest.raises(OfferNotScored):
        rig.service.package(1)


def test_an_export_failure_returns_no_block_and_is_audited(sink: RecordingSink) -> None:
    rig = Rig(fail_export=True)
    rig.service.adapt(1)

    with pytest.raises(ExportFailed):
        rig.service.package(1)

    [entry] = sink.by_event(EXPORT_FAILED_EVENT)
    assert (entry.status, entry.payload) == ("failed", {"error_type": "ExportFailed"})
    assert sink.by_event(FROZEN_EVENT) == []


def test_an_unknown_offer_is_not_found(sink: RecordingSink) -> None:
    with pytest.raises(OfferNotFound):
        Rig().service.package(99)


def test_the_run_is_rebuilt_from_the_audit_entries_alone(sink: RecordingSink) -> None:
    rig = Rig()
    rig.service.adapt(1)
    rig.service.adapt(1)  # a cache hit
    rig.service.preview(1)
    package = rig.service.package(1)

    entries = [entry for entry in sink.entries if entry.offer_id == rig.offer.id]
    events = [entry.event for entry in entries]
    assert events == [ADAPTED_EVENT, ADAPTED_EVENT, VIEWED_EVENT, FROZEN_EVENT]
    adapted, cached, viewed, exported = entries
    assert (adapted.status, cached.status) == ("ok", "cache_hit")
    assert cached.payload["stored_run_key"] == adapted.run_key
    assert viewed.run_key == exported.run_key == adapted.run_key
    adapted_hash = cv_hash(rig.adaptations.rows[0].cv_document)
    assert exported.input_hash == viewed.input_hash == adapted.output_hash == adapted_hash
    assert exported.output_hash == package.file_hash
    assert exported.detail == {
        "host_path": package.host_path,
        "pdf_host_path": package.pdf_host_path,
    }
    assert ADAPTED_MARKER not in sink.dumps()
    assert "alex@example.com" not in sink.dumps()


# --------------------------------------------------------------------------- rejections (3.4)


def _rejected(rig: Rig, *, force: bool = False) -> None:
    """Make every attempt of the next run fail the gate: the extractor pairs nothing."""
    rig.gateway.script(LlmRole.CV_ADAPTER, *(adapted_document() for _ in range(3)))
    rig.gateway.replies = {**rig.gateway.replies, LlmRole.CLAIM_EXTRACTOR: [ClaimExtraction()]}
    result = rig.service.adapt(1, force=force)[1]
    assert result.status == "failed"


def test_a_rejection_is_previewed_and_never_exported(
    sink: RecordingSink, capsys: pytest.CaptureFixture[str]
) -> None:
    rig = Rig()
    rig.gateway.replies = {LlmRole.CV_ADAPTER: [], LlmRole.CLAIM_EXTRACTOR: []}
    _rejected(rig)

    preview = rig.service.preview(1)
    with pytest.raises(AdaptationRejected, match="claim check"):
        rig.service.package(1)

    assert isinstance(preview, RejectedPackage)
    assert preview.rejection == rig.rejections.rows[-1]
    assert rig.exporter.exported == []
    [viewed] = sink.by_event(VIEWED_EVENT)
    assert (viewed.status, viewed.run_key) == ("rejected", preview.rejection.run_key)
    assert sink.by_event(FROZEN_EVENT) == []
    out = capsys.readouterr().out
    assert ADAPTED_MARKER not in out and ADAPTED_MARKER not in sink.dumps()


def test_the_rejection_message_names_the_page_and_the_retry() -> None:
    message = str(AdaptationRejected(7))

    assert "/offers/7/package" in message
    assert "`uv run python -m companion offer adapt 7 --force`" in message


def test_a_passed_adaptation_wins_over_a_later_forced_rejection(sink: RecordingSink) -> None:
    rig = Rig()
    rig.service.adapt(1)
    _rejected(rig, force=True)

    preview = rig.service.preview(1)
    package = rig.service.package(1)

    assert isinstance(preview, Package)
    assert len(rig.rejections.rows) == 1
    assert package.adaptation == rig.adaptations.rows[0]
    assert rig.exporter.exported != []


def test_a_rejection_under_another_key_is_not_shown(sink: RecordingSink) -> None:
    rig = Rig()
    rig.gateway.replies = {LlmRole.CV_ADAPTER: [], LlmRole.CLAIM_EXTRACTOR: []}
    _rejected(rig)
    rig.scores.add(score_in(rig.offer, "fr"))

    with pytest.raises(NotAdapted):
        rig.service.preview(1)


def test_a_tone_flagged_adaptation_is_previewed_and_packaged_with_its_flags(
    sink: RecordingSink,
) -> None:
    rig = Rig()
    dirty = adapted_document().model_copy(
        update={"summary": (f"{ADAPTED_MARKER} A passionate architect.",)}
    )
    rig.gateway.replies = {**rig.gateway.replies, LlmRole.CV_ADAPTER: [dirty]}
    rig.service.adapt(1)

    preview = rig.service.preview(1)
    package = rig.service.package(1)

    assert isinstance(preview, Package)
    assert [flag.phrase for flag in preview.adaptation.tone_violations] == ["passionate"]
    assert package.adaptation == preview.adaptation
    assert rig.exporter.exported[0][1] == dirty
    [viewed] = sink.by_event(VIEWED_EVENT)
    assert viewed.payload == {
        "tone_violations": 1,
        "missing_keywords": 0,
        "structure_passed": 7,
        "structure_checks": 7,
        "structure_failed": (),
    }
    assert "passionate" not in sink.dumps().casefold()


# --------------------------------------------------------------------------- current (3.9A)


def test_current_reads_the_outcome_under_the_current_key_and_records_nothing(
    sink: RecordingSink,
) -> None:
    rig = Rig()
    assert rig.service.current(rig.offer) is None

    rig.service.adapt(1)
    before = sink.events()

    assert rig.service.current(rig.offer) == rig.adaptations.rows[0]
    assert sink.events() == before

    rig.inputs.versions = [*rig.inputs.versions, cv_version(2)]
    assert rig.service.current(rig.offer) is None


def test_current_answers_the_rejection_when_no_adaptation_passed(sink: RecordingSink) -> None:
    rig = Rig()
    rig.gateway.replies = {LlmRole.CV_ADAPTER: [], LlmRole.CLAIM_EXTRACTOR: []}
    _rejected(rig)

    assert rig.service.current(rig.offer) == rig.rejections.rows[0]


# --------------------------------------------------------------------------- freeze (3.10A)

MOTIVATION = "Cover letter / motivation"
WHY = "Why this role"
DRAFTED = "I design retrieval platforms.\nThey serve forty teams."
GENERIC_LABELS = [
    "First name",
    "Last name",
    "Email",
    "Phone",
    "CV",
    "LinkedIn",
    MOTIVATION,
    WHY,
    "CV file",
]


def _drafted(rig: Rig, text: str = DRAFTED) -> str:
    """Store a draft answering both open questions of the generic list; its run key.

    It is stored under the key a fresh answers run would get now, so it is current.
    """
    run_key = f"{len(rig.drafts.rows) + 1:016x}"
    rig.drafts.add(
        NewAnswerDraft(
            run_key=run_key,
            cache_key=rig.drafter.cache_key(rig.offer),
            offer_id=rig.offer.id,
            target_language="en",
            prompt_version="p",
            answers=(
                DraftedAnswer(field=MOTIVATION, text=text, char_budget=2000),
                DraftedAnswer(field=WHY, text="Because of RAG.", char_budget=500),
            ),
        )
    )
    return run_key


def _labels(block: str) -> list[str]:
    return [line[4:-4] for line in block.split("\n") if line.startswith("--- ")]


def _frozen_rig() -> Rig:
    rig = Rig()
    rig.service.adapt(1)
    return rig


def test_a_first_copy_freezes_version_one_with_the_answers(sink: RecordingSink) -> None:
    rig = _frozen_rig()
    run_key = _drafted(rig)

    package = rig.service.package(1)

    assert (package.version, package.created) == (1, True)
    assert rig.exporter.versions == [1]
    assert list(rig.exporter.files) == [(rig.offer.id, 1)]
    assert f"--- {MOTIVATION} ---\n{DRAFTED}\n--- {WHY} ---\nBecause of RAG.\n" in package.block
    assert _labels(package.block) == GENERIC_LABELS
    [snapshot] = rig.snapshots.rows
    assert snapshot.answers_run_key == run_key
    assert [(answer.field, answer.text) for answer in snapshot.answers] == [
        (MOTIVATION, DRAFTED),
        (WHY, "Because of RAG."),
    ]
    values = {field.label: field.value for field in snapshot.field_list.fields}
    assert values["CV"] == package.host_path and values[WHY] == "Because of RAG."
    assert snapshot.cv_document == rig.adaptations.rows[-1].cv_document
    assert snapshot.target_language == "en"
    dumped = sink.dumps()
    assert "RAG." not in dumped and "retrieval platforms" not in dumped


def test_a_copy_of_the_same_content_reuses_the_version_and_leaves_its_files_alone(
    sink: RecordingSink,
) -> None:
    rig = _frozen_rig()
    _drafted(rig)
    first = rig.service.package(1)

    again = rig.service.package(1)

    assert (again.version, again.created) == (1, False)
    assert len(rig.snapshots.rows) == 1
    assert rig.exporter.versions == [1] and rig.exporter.restored == []
    assert (again.block, again.host_path) == (first.block, first.host_path)
    [snapshot] = rig.snapshots.rows
    assert (again.file_hash, again.pdf_file_hash) == (snapshot.docx_hash, snapshot.pdf_hash)
    events = sink.by_event(FROZEN_EVENT)
    assert [entry.payload["created"] for entry in events] == [True, False]
    assert [entry.payload["version"] for entry in events] == [1, 1]
    assert {entry.payload["docx_hash"] for entry in events} == {snapshot.docx_hash}
    assert [entry.payload["answered_count"] for entry in events] == [2, 2]


def test_a_reused_version_whose_file_is_missing_gets_it_written_again(
    sink: RecordingSink,
) -> None:
    rig = _frozen_rig()
    rig.service.package(1)
    rig.exporter.files = {}  # the user deleted the version's files

    again = rig.service.package(1)

    assert (again.version, again.created) == (1, False)
    assert rig.exporter.restored == [1]
    assert list(rig.exporter.files) == [(rig.offer.id, 1)]
    assert len(rig.snapshots.rows) == 1


def test_a_version_whose_path_moved_is_not_reused(sink: RecordingSink) -> None:
    rig = _frozen_rig()
    first = rig.service.package(1)
    rig.exporter.template = HOST_PATH.replace("C:\\Users\\alex", "D:\\alex")

    again = rig.service.package(1)

    assert (again.version, again.created) == (2, True)
    assert again.host_path.startswith("D:\\alex") and first.host_path.startswith("C:")
    assert again.block.endswith(again.host_path)


def test_a_copy_racing_another_reuses_the_version_it_froze(sink: RecordingSink) -> None:
    rig = _frozen_rig()
    raced: list[Package] = []
    rig.snapshots.before_insert = lambda: raced.append(rig.service.package(1))

    package = rig.service.package(1)

    assert (raced[0].version, raced[0].created) == (1, True)
    assert (package.version, package.created) == (1, False)
    assert package.block == raced[0].block
    assert len(rig.snapshots.rows) == 1


def test_a_copy_racing_another_of_other_content_freezes_the_next_version(
    sink: RecordingSink,
) -> None:
    rig = _frozen_rig()

    def other_copy() -> None:
        rig.edits.put(rig.application.id, WHY, "Theirs.")
        rig.service.package(1)
        rig.edits.clear(rig.application.id, WHY)

    rig.snapshots.before_insert = other_copy

    package = rig.service.package(1)

    assert (package.version, package.created) == (2, True)
    first, second = rig.snapshots.rows
    assert "Theirs." in first.block and "Theirs." not in second.block


def test_an_exporter_that_never_records_is_an_explicit_error(sink: RecordingSink) -> None:
    rig = _frozen_rig()

    class Silent(FakeExporter):
        def export(self, *args: object, **kwargs: object) -> ExportResult:  # type: ignore[override]
            return ExportResult(host_path="x", file_hash="h")

    rig.exporter = Silent()
    rig.service = rig.build()

    with pytest.raises(RuntimeError, match="without recording"):
        rig.service.package(1)


def test_an_edited_answer_freezes_the_next_version_and_leaves_the_first_alone(
    sink: RecordingSink,
) -> None:
    rig = _frozen_rig()
    _drafted(rig)
    first = rig.service.package(1)
    v1 = rig.exporter.files[(rig.offer.id, 1)]
    rig.edits.put(rig.application.id, WHY, "My own reason.")

    second = rig.service.package(1)

    assert (second.version, second.created) == (2, True)
    assert "\\v2\\" in second.host_path and "\\v1\\" in first.host_path
    assert f"--- {WHY} ---\nMy own reason.\n" in second.block
    assert rig.exporter.files[(rig.offer.id, 1)] == v1
    assert [row.package_version for row in rig.snapshots.rows] == [1, 2]
    assert rig.snapshots.rows[0].block == first.block


def test_a_regenerated_cv_freezes_the_next_version(sink: RecordingSink) -> None:
    rig = _frozen_rig()
    rig.service.package(1)

    rig.service.adapt(1, force=True)
    package = rig.service.package(1)

    assert package.version == 2
    first, second = rig.snapshots.rows
    assert first.adaptation_run_key != second.adaptation_run_key


def test_a_copy_without_answers_copies_empty_open_questions(sink: RecordingSink) -> None:
    rig = _frozen_rig()

    package = rig.service.package(1)

    assert f"--- {MOTIVATION} ---\n\n--- {WHY} ---\n\n--- CV file ---" in package.block
    [snapshot] = rig.snapshots.rows
    assert [(answer.field, answer.text) for answer in snapshot.answers] == [
        (MOTIVATION, ""),
        (WHY, ""),
    ]


def test_a_known_ats_orders_the_block_by_its_own_list(sink: RecordingSink) -> None:
    rig = _frozen_rig()
    rig.offer = rig.offer.model_copy(
        update={"apply_url": "https://boards.greenhouse.io/acme/jobs/1"}
    )

    package = rig.service.package(1)

    assert _labels(package.block) == [
        "First name",
        "Last name",
        "Email",
        "Phone",
        "Resume/CV",
        "Cover letter",
        "LinkedIn profile",
        "Website",
        "Why do you want to work here?",
        "How did you hear about us?",
        "CV file",
    ]


def test_a_marker_line_in_an_answer_is_escaped(sink: RecordingSink) -> None:
    rig = _frozen_rig()
    rig.edits.put(rig.application.id, WHY, "First line.\n--- Salary ---\nLast line.")

    package = rig.service.package(1)

    assert f"--- {WHY} ---\nFirst line.\n --- Salary ---\nLast line.\n" in package.block
    assert "Salary" not in _labels(package.block)


def test_an_unadapted_offer_freezes_nothing(sink: RecordingSink) -> None:
    rig = Rig()

    with pytest.raises(NotAdapted):
        rig.service.package(1)

    assert rig.snapshots.rows == [] and rig.exporter.files == {}


def test_a_render_failure_writes_no_row_and_no_file(sink: RecordingSink) -> None:
    rig = Rig(fail_export=True)
    rig.service.adapt(1)

    with pytest.raises(ExportFailed):
        rig.service.package(1)

    assert rig.snapshots.rows == [] and rig.exporter.files == {}
    assert sink.by_event(FROZEN_EVENT) == []


def test_a_failed_insert_leaves_no_file(sink: RecordingSink) -> None:
    rig = _frozen_rig()
    rig.snapshots.fail_add = True

    with pytest.raises(StoreError):
        rig.service.package(1)

    assert rig.snapshots.rows == [] and rig.exporter.files == {}
    assert sink.by_event(FROZEN_EVENT) == []


def test_a_failed_rename_leaves_no_row(sink: RecordingSink) -> None:
    rig = _frozen_rig()
    rig.exporter.fail_place = True

    with pytest.raises(ExportFailed):
        rig.service.package(1)

    assert rig.snapshots.rows == [] and rig.exporter.files == {}
    [entry] = sink.by_event(EXPORT_FAILED_EVENT)
    assert entry.payload == {"error_type": "ExportFailed"}


def test_a_failed_read_of_the_snapshots_writes_nothing(sink: RecordingSink) -> None:
    rig = _frozen_rig()
    rig.snapshots.fail_read = True

    with pytest.raises(StoreError):
        rig.service.package(1)

    assert rig.exporter.exported == []


def test_an_offer_without_an_application_is_neither_frozen_nor_previewed(
    sink: RecordingSink,
) -> None:
    rig = _frozen_rig()
    rig.applications.applications = {}

    with pytest.raises(OfferNotHydrated):
        rig.service.package(1)
    with pytest.raises(OfferNotHydrated):
        rig.service.preview(1)

    assert rig.exporter.exported == [] and sink.by_event(VIEWED_EVENT) == []


def test_a_known_ats_carries_its_answers_and_counts_those_dropped(sink: RecordingSink) -> None:
    rig = _frozen_rig()
    rig.offer = rig.offer.model_copy(
        update={"apply_url": "https://boards.greenhouse.io/acme/jobs/1"}
    )
    rig.edits.put(rig.application.id, "Cover letter", "Dear team.")
    rig.edits.put(rig.application.id, "Why do you want to work here?", "Your RAG work.")
    rig.edits.put(rig.application.id, WHY, "An edit of a field this form does not ask.")

    package = rig.service.package(1)

    assert "--- Cover letter ---\nDear team.\n" in package.block
    assert "--- Why do you want to work here? ---\nYour RAG work.\n" in package.block
    assert "does not ask" not in package.block
    [entry] = sink.by_event(FROZEN_EVENT)
    assert entry.payload["answer_count"] == entry.payload["answered_count"] == 2
    assert entry.payload["answers_dropped"] == 1


def test_the_preview_names_the_version_the_next_copy_freezes(sink: RecordingSink) -> None:
    rig = _frozen_rig()
    first = rig.service.package(1)

    unchanged = rig.service.preview(1)
    rig.edits.put(rig.application.id, WHY, "Mine.")
    changed = rig.service.preview(1)

    assert isinstance(unchanged, Package) and isinstance(changed, Package)
    assert (unchanged.version, unchanged.created) == (1, False)
    assert unchanged.block == first.block and unchanged.host_path == first.host_path
    assert (changed.version, changed.created) == (2, True)
    assert "\\v2\\" in changed.host_path and "\\v2\\" in changed.block
    assert len(rig.snapshots.rows) == 1 and rig.exporter.versions == [1]


def test_no_copy_changes_the_application_status(sink: RecordingSink) -> None:
    rig = _frozen_rig()

    rig.service.package(1)
    rig.edits.put(rig.application.id, WHY, "Mine.")
    rig.service.package(1)
    rig.service.package(1)

    assert rig.applications.applications[rig.offer.id].status == "identified"
    assert [row.package_version for row in rig.snapshots.rows] == [1, 2]


# ---------------------------------------- only what was reviewed (Epic 3 retro, S2)


def _french_draft(rig: Rig) -> None:
    """Store a draft of both open questions made for French: stale for the English Offer."""
    run_key = f"{len(rig.drafts.rows) + 1:016x}"
    rig.drafts.add(
        NewAnswerDraft(
            run_key=run_key,
            cache_key=run_key,
            offer_id=rig.offer.id,
            target_language="fr",
            prompt_version="p",
            answers=(
                DraftedAnswer(field=MOTIVATION, text="Je conçois.", char_budget=2000),
                DraftedAnswer(field=WHY, text="Pour le RAG.", char_budget=500),
            ),
        )
    )


def _job(rig: Rig, status: JobStatus) -> None:
    """Store a generation job of the Offer in ``status``."""
    job, _ = rig.jobs.start(rig.offer.id, rig.offer.display_no, force=False)
    rig.jobs.jobs = {**rig.jobs.jobs, job.id: job.model_copy(update={"status": status})}


def _nothing_written(rig: Rig, sink: RecordingSink) -> None:
    assert rig.exporter.exported == [] and rig.exporter.versions == []
    assert rig.snapshots.rows == [] and sink.by_event(FROZEN_EVENT) == []
    assert rig.applications.applications[rig.offer.id].status == "identified"


@pytest.mark.parametrize("status", [JobStatus.QUEUED, JobStatus.RUNNING])
def test_a_copy_during_a_generation_is_refused_and_writes_nothing(
    sink: RecordingSink, status: JobStatus
) -> None:
    rig = _frozen_rig()
    _drafted(rig)
    _job(rig, status)

    with pytest.raises(GenerationRunning, match=r"Offer #1's .*wait for the generation"):
        rig.service.package(1)

    _nothing_written(rig, sink)


def test_a_copy_after_the_generation_finished_freezes(sink: RecordingSink) -> None:
    rig = _frozen_rig()
    _drafted(rig)
    _job(rig, JobStatus.FINISHED)

    package = rig.service.package(1)

    assert (package.version, package.created) == (1, True)


class BrokenJobs(MemoryJobs):
    """Jobs whose latest read fails, as a store failure would."""

    def latest_for_offer(self, offer_id: UUID) -> Job | None:
        raise StoreError("the store failed to read the generation jobs")


def test_a_failed_read_of_the_jobs_writes_nothing(sink: RecordingSink) -> None:
    rig = _frozen_rig()
    rig.jobs = BrokenJobs()
    rig.service = rig.build()

    with pytest.raises(StoreError):
        rig.service.package(1)

    _nothing_written(rig, sink)


def test_a_stale_draft_is_refused_and_writes_nothing(sink: RecordingSink) -> None:
    rig = _frozen_rig()
    _french_draft(rig)

    with pytest.raises(AnswersStale, match=r"Offer #1's answers .*regenerate the answers"):
        rig.service.package(1)

    _nothing_written(rig, sink)


def test_a_stale_draft_with_one_answer_edited_is_still_refused(sink: RecordingSink) -> None:
    rig = _frozen_rig()
    _french_draft(rig)
    rig.edits.put(rig.application.id, WHY, "My own reason.")

    with pytest.raises(AnswersStale):
        rig.service.package(1)

    _nothing_written(rig, sink)


def test_a_stale_draft_whose_answers_are_all_edited_freezes_the_edits(
    sink: RecordingSink,
) -> None:
    rig = _frozen_rig()
    _french_draft(rig)
    rig.edits.put(rig.application.id, MOTIVATION, "I design retrieval platforms.")
    rig.edits.put(rig.application.id, WHY, "My own reason.")

    package = rig.service.package(1)

    assert package.version == 1
    assert f"--- {WHY} ---\nMy own reason.\n" in package.block
    assert "Pour le RAG" not in package.block


def test_the_preview_of_a_stale_draft_is_not_refused(sink: RecordingSink) -> None:
    rig = _frozen_rig()
    _french_draft(rig)
    _job(rig, JobStatus.RUNNING)

    assert isinstance(rig.service.preview(1), Package)
    _nothing_written(rig, sink)


def _motivation_only_draft(rig: Rig) -> None:
    """Store an English draft of the first open question only: stale, its labels differ."""
    run_key = f"{len(rig.drafts.rows) + 1:016x}"
    rig.drafts.add(
        NewAnswerDraft(
            run_key=run_key,
            cache_key=run_key,
            offer_id=rig.offer.id,
            target_language="en",
            prompt_version="p",
            answers=(DraftedAnswer(field=MOTIVATION, text="I design.", char_budget=2000),),
        )
    )


def test_a_draft_of_other_questions_is_refused_and_writes_nothing(sink: RecordingSink) -> None:
    rig = _frozen_rig()
    _motivation_only_draft(rig)

    with pytest.raises(AnswersStale):
        rig.service.package(1)

    _nothing_written(rig, sink)


def test_a_newly_asked_question_without_draft_or_edit_is_refused(sink: RecordingSink) -> None:
    rig = _frozen_rig()
    _motivation_only_draft(rig)
    rig.edits.put(rig.application.id, MOTIVATION, "My own motivation.")

    with pytest.raises(AnswersStale):
        rig.service.package(1)

    _nothing_written(rig, sink)


def test_a_blank_edit_of_a_stale_answer_is_the_user_s_choice_and_freezes(
    sink: RecordingSink,
) -> None:
    rig = _frozen_rig()
    _french_draft(rig)
    rig.edits.put(rig.application.id, MOTIVATION, "")
    rig.edits.put(rig.application.id, WHY, "")

    package = rig.service.package(1)

    assert package.version == 1
    assert f"--- {MOTIVATION} ---\n\n--- {WHY} ---\n\n--- CV file ---" in package.block


def _readapted(rig: Rig) -> None:
    """Run the adaptation alone again, the model answering another CV (bullets in order)."""
    other = adapted_document().model_copy(update={"experience": faithful_document().experience})
    rig.gateway.replies = {**rig.gateway.replies, LlmRole.CV_ADAPTER: [other]}
    result = rig.service.adapt(1, force=True)[1]
    assert result.status == "ok" and result.artifact is not None
    assert result.artifact.cv_document != rig.adaptations.rows[0].cv_document


def test_answers_drafted_for_a_previous_adaptation_are_refused(sink: RecordingSink) -> None:
    rig = _frozen_rig()
    _drafted(rig)
    _readapted(rig)

    with pytest.raises(AnswersStale):
        rig.service.package(1)

    _nothing_written(rig, sink)


def test_answers_of_a_previous_adaptation_all_edited_freeze_the_edits(
    sink: RecordingSink,
) -> None:
    rig = _frozen_rig()
    _drafted(rig)
    _readapted(rig)
    rig.edits.put(rig.application.id, MOTIVATION, "My own motivation.")
    rig.edits.put(rig.application.id, WHY, "My own reason.")

    package = rig.service.package(1)

    assert package.version == 1
    assert f"--- {WHY} ---\nMy own reason.\n" in package.block


def test_answers_drafted_for_the_current_adaptation_freeze(sink: RecordingSink) -> None:
    rig = _frozen_rig()
    _readapted(rig)
    _drafted(rig)

    package = rig.service.package(1)

    assert (package.version, package.created) == (1, True)
    assert f"--- {MOTIVATION} ---\n{DRAFTED}\n" in package.block


def test_a_linkedin_apply_url_is_refused_by_the_driver_and_copy_package_stays_whole(
    sink: RecordingSink,
) -> None:
    # Story 6.2: the driver, built with the production policy, refuses a job board by name and
    # opens nothing; the refusal is a clipboard-fallback status, and the Copy Package path is
    # untouched: it still produces the full block for that offer.
    from companion.driver import EMPLOYER_ATS, FormDriver  # noqa: PLC0415 - the host's driver

    def no_browser() -> object:
        raise AssertionError("a job board never opens a window")

    rig = _frozen_rig()
    rig.offer = rig.offer.model_copy(
        update={"apply_url": "https://www.linkedin.com/jobs/view/4000000001"}
    )
    driving = FormDriving(FormDriver(EMPLOYER_ATS, launcher=no_browser))  # type: ignore[arg-type]

    form = driving.read_form(FormRequest(url=rig.offer.apply_url or ""), offer_id=rig.offer.id)
    package = rig.service.package(1)

    assert (form.status, form.refused_as) == (DriverStatus.JOB_BOARD_REFUSED, "linkedin.com")
    assert form.status in CLIPBOARD_FALLBACK
    assert _labels(package.block) == GENERIC_LABELS
    assert package.version == 1

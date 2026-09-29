"""The package service (stories 3.1, 3.4): adapt, then export and assemble in one call.

A rejection is shown by the preview and never exported.
"""

from collections.abc import Iterator
from uuid import UUID

import pytest

from propulse import observability
from propulse.domain.claim_diff import ClaimExtraction
from propulse.domain.components import Component
from propulse.domain.llm import LlmRole
from propulse.domain.offers import Offer
from propulse.pipeline.offer_package import (
    EXPORT_FAILED_EVENT,
    EXPORTED_EVENT,
    VIEWED_EVENT,
    OfferPackage,
    Package,
    RejectedPackage,
    _shown,
)
from propulse.pipeline.stages.adapt import ADAPTED_EVENT, AdaptStage, cv_hash, load_prompt
from propulse.ports.errors import (
    AdaptationRejected,
    AdaptationStale,
    ExportFailed,
    NoCvImported,
    NotAdapted,
    OfferNotFound,
    OfferNotScored,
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
from tests.fixtures.cv.fakes import MemoryInputs, RecordingSink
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
        self.scores.add(score_in(self.offer.id))
        self.inputs = MemoryInputs()
        self.inputs.versions = [cv_version()]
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
        return OfferPackage(
            self.find,
            stage.run,
            self.adaptations,
            self.exporter,
            cache_key=stage.cache_key,
            rejections=self.rejections,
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


def test_the_package_exports_the_current_adaptation_and_names_its_host_path(
    sink: RecordingSink, capsys: pytest.CaptureFixture[str]
) -> None:
    rig = Rig()
    rig.service.adapt(1)

    package = rig.service.package(1)

    current = rig.adaptations.rows[-1]
    assert rig.exporter.exported == [(rig.offer.id, current.cv_document, "en")]
    host = HOST_PATH.format(offer_id=rig.offer.id, name="Alex Example")
    assert (package.host_path, package.adaptation) == (host, current)
    text = package.block.text()
    assert text.startswith("--- Name ---\nAlex Example\n--- Email ---\nalex@example.com\n")
    assert "--- LinkedIn URL ---\n\n" in text  # the persona has no link: an empty line
    assert text.endswith(f"--- Adapted CV filepath ---\n{host}")
    [entry] = sink.by_event(EXPORTED_EVENT)
    assert entry.component is Component.PACKAGE_ASSEMBLER
    pdf = host.removesuffix(".docx") + ".pdf"
    assert package.pdf_host_path == pdf
    assert entry.payload == {
        "file_hash": package.file_hash,
        "host_path": host,
        "pdf_host_path": pdf,
        "pdf_file_hash": package.pdf_file_hash,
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
    assert sink.by_event(EXPORTED_EVENT) == []
    assert preview.file_hash is None and preview.pdf_file_hash is None
    host = HOST_PATH.format(offer_id=rig.offer.id, name="Alex Example")
    assert preview.host_path == host
    assert preview.pdf_host_path == host.removesuffix(".docx") + ".pdf"
    assert preview.block.text() == rig.service.package(1).block.text()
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
    assert sink.by_event(EXPORTED_EVENT) == []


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
    rig.scores.add(score_in(rig.offer.id, "fr"))  # rescored: now a French Offer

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
    rig.service.adapt(1)
    rig.offer = original  # the first text is pasted back: its adaptation is current again

    package = rig.service.package(1)

    assert package.adaptation == first.artifact
    assert rig.adapter_calls() == 2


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
    assert sink.by_event(EXPORTED_EVENT) == []


def test_an_unknown_offer_is_not_found(sink: RecordingSink) -> None:
    with pytest.raises(OfferNotFound):
        Rig().service.package(99)


def test_a_long_host_path_is_shortened_in_the_payload_only() -> None:
    long = "C:\\" + "x" * 300

    shown = _shown(long)

    assert len(shown) == 200 and shown.startswith("…") and shown.endswith("x")
    assert _shown("short") == "short"


def test_the_run_is_rebuilt_from_the_audit_entries_alone(sink: RecordingSink) -> None:
    rig = Rig()
    rig.service.adapt(1)
    rig.service.adapt(1)  # a cache hit
    rig.service.preview(1)
    package = rig.service.package(1)

    entries = [entry for entry in sink.entries if entry.offer_id == rig.offer.id]
    events = [entry.event for entry in entries]
    assert events == [ADAPTED_EVENT, ADAPTED_EVENT, VIEWED_EVENT, EXPORTED_EVENT]
    adapted, cached, viewed, exported = entries
    assert (adapted.status, cached.status) == ("ok", "cache_hit")
    assert cached.payload["stored_run_key"] == adapted.run_key
    assert viewed.run_key == exported.run_key == adapted.run_key
    adapted_hash = cv_hash(rig.adaptations.rows[0].cv_document)
    assert exported.input_hash == viewed.input_hash == adapted.output_hash == adapted_hash
    assert exported.output_hash == package.file_hash
    assert exported.payload["host_path"] == package.host_path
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
    assert sink.by_event(EXPORTED_EVENT) == []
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
    rig.scores.add(score_in(rig.offer.id, "fr"))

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

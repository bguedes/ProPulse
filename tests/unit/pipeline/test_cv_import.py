"""The CV import stage: fidelity gate, one re-ask, typed failures, and content-free audit."""

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from propulse import observability
from propulse.adapters.render.extract import extract_text
from propulse.domain.cv import CvDocument, ExperienceEntry
from propulse.domain.llm import LlmRole
from propulse.pipeline import cv_import
from propulse.pipeline.cv_import import (
    DRAFTED_EVENT,
    REJECTED_EVENT,
    TIMEOUT_S,
    CvImportStage,
    load_prompt,
    source_hash,
)
from propulse.ports.errors import CvNotFaithful, DocumentUnreadable, LlmUnavailable
from tests.fixtures.cv.fakes import DOCX_FIXTURE, PDF_FIXTURE, Clock, FakeGateway, RecordingSink
from tests.fixtures.cv.persona import faithful_document

INVENTED = "Led a team of 200 engineers at a Fortune 500 company."
REPHRASED = "Designed a retrieval platform that serves 40 teams."


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


def _with_bullet(bullet: str) -> CvDocument:
    doc = faithful_document()
    first = doc.experience[0]
    changed = ExperienceEntry(**{**first.model_dump(), "bullets": (*first.bullets[1:], bullet)})
    return doc.model_copy(update={"experience": (changed, *doc.experience[1:])})


def _stage(gateway: FakeGateway, clock: Clock | None = None) -> CvImportStage:
    return CvImportStage(gateway, extract_text, clock or Clock())


@pytest.mark.parametrize("fixture", [DOCX_FIXTURE, PDF_FIXTURE], ids=["docx", "pdf"])
def test_a_faithful_document_becomes_a_draft(
    fixture: Path, sink: RecordingSink, capsys: pytest.CaptureFixture[str]
) -> None:
    gateway = FakeGateway(faithful_document())

    draft = _stage(gateway).run(fixture)

    assert draft.document == faithful_document()
    assert len(draft.claims.claims) == 8
    assert draft.profile.skills[0] == "Python"
    assert draft.source_hash == source_hash(cv_import.short_hash(extract_text(fixture)), ())
    assert draft.summary().source_coverage_percent == draft.coverage.percent >= 80
    [(role, messages, schema, timeout)] = gateway.calls
    assert (role, schema, timeout) == (LlmRole.CV_IMPORTER, CvDocument, TIMEOUT_S)
    assert messages[0].role == "system"
    assert messages[0].content == load_prompt()
    assert messages[1].content == extract_text(fixture)
    [drafted] = sink.by_event(DRAFTED_EVENT)
    assert drafted.component.value == "cv_adapter"
    assert drafted.input_hash == draft.source_hash
    assert drafted.payload["claim_count"] == 8
    out = capsys.readouterr().out
    assert "Example Corp" not in out and "Alex" not in out
    assert "Example Corp" not in sink.dumps()


def test_the_call_uses_the_importer_role_and_a_120_second_budget() -> None:
    gateway = FakeGateway(faithful_document())

    _stage(gateway).run(DOCX_FIXTURE)

    [(role, _, schema, timeout)] = gateway.calls
    assert role is LlmRole.CV_IMPORTER
    assert schema is CvDocument
    assert timeout == 120.0


def test_the_prompt_instructs_verbatim_copying_and_is_versioned() -> None:
    prompt = load_prompt()

    assert "verbatim" in prompt
    assert "version 1" in prompt
    assert _stage(FakeGateway()).prompt_version == cv_import.short_hash(prompt)


def test_a_fabrication_twice_is_refused_with_the_offending_strings(
    sink: RecordingSink, capsys: pytest.CaptureFixture[str]
) -> None:
    gateway = FakeGateway(_with_bullet(INVENTED), _with_bullet(INVENTED))

    with pytest.raises(CvNotFaithful) as raised:
        _stage(gateway).run(DOCX_FIXTURE)

    assert raised.value.unsupported == (INVENTED,)
    assert INVENTED not in str(raised.value)
    assert len(gateway.calls) == 2
    [rejected] = sink.by_event(REJECTED_EVENT)
    assert rejected.payload == {"unsupported_count": 1}
    assert rejected.level == "warning"
    assert sink.by_event(DRAFTED_EVENT) == []
    assert INVENTED not in capsys.readouterr().out
    assert INVENTED not in sink.dumps()


def test_a_rephrasing_fixed_on_the_re_ask_is_accepted(sink: RecordingSink) -> None:
    gateway = FakeGateway(_with_bullet(REPHRASED), faithful_document())

    draft = _stage(gateway).run(DOCX_FIXTURE)

    assert draft.document == faithful_document()
    assert len(gateway.calls) == 2
    first, second = gateway.calls[0][1], gateway.calls[1][1]
    assert second[: len(first)] == first
    assert second[-2].role == "assistant"
    assert second[-1].role == "user"
    assert json.dumps([REPHRASED]) in second[-1].content
    assert sink.by_event(REJECTED_EVENT) == []


def test_a_model_that_is_down_raises_its_error_with_the_remedy() -> None:
    down = LlmUnavailable("start Ollama or LM Studio on the host", transient=True)

    with pytest.raises(LlmUnavailable, match="start Ollama"):
        _stage(FakeGateway(down)).run(DOCX_FIXTURE)


def test_an_unreadable_cv_never_reaches_the_model(tmp_path: Path) -> None:
    gateway = FakeGateway(faithful_document())
    path = tmp_path / "cv.txt"
    path.write_text("Alex Example", encoding="utf-8")

    with pytest.raises(DocumentUnreadable, match=r"^cv\.txt "):
        _stage(gateway).run(path)

    assert gateway.calls == []


def test_a_cv_without_text_is_unreadable(tmp_path: Path) -> None:
    def blank(path: Path, *, plain_text: bool = False) -> str:
        return "  \n"

    with pytest.raises(DocumentUnreadable, match=r"^scan\.pdf holds no extractable text$"):
        CvImportStage(FakeGateway(), blank, Clock()).run(tmp_path / "scan.pdf")


def test_voice_samples_are_kept_verbatim_and_change_the_source_hash(tmp_path: Path) -> None:
    voice = tmp_path / "voice.txt"
    voice.write_text("Short. Direct.\n", encoding="utf-8")
    gateway = FakeGateway(faithful_document(), faithful_document())

    without = _stage(gateway).run(DOCX_FIXTURE)
    with_voice = _stage(gateway).run(DOCX_FIXTURE, [voice])

    assert with_voice.voice_samples == ("Short. Direct.\n",)
    assert with_voice.source_hash != without.source_hash
    assert with_voice.summary().voice_samples == 1
    assert with_voice.as_version().voice_samples == ("Short. Direct.\n",)


def test_the_duration_is_measured_on_the_clock(sink: RecordingSink) -> None:
    clock = Clock()

    class SlowGateway(FakeGateway):
        def complete(self, *args: object, **kwargs: object) -> object:  # type: ignore[override]
            clock.now += 2.5
            return super().complete(*args, **kwargs)  # type: ignore[arg-type]

    _stage(SlowGateway(faithful_document()), clock).run(DOCX_FIXTURE)

    [drafted] = sink.by_event(DRAFTED_EVENT)
    assert drafted.duration_ms == 2500


def test_the_source_hash_uses_the_file_digest_so_a_new_extractor_changes_nothing() -> None:
    first = FakeGateway(faithful_document(), faithful_document())

    def reworded(path: Path, *, plain_text: bool = False) -> str:
        return extract_text(path, plain_text=plain_text) + "\n"  # a newer extractor's output

    old = _stage(first).run(DOCX_FIXTURE, source_digest="aaaaaaaaaaaaaaaa")
    new = CvImportStage(first, reworded, Clock()).run(
        DOCX_FIXTURE, source_digest="aaaaaaaaaaaaaaaa"
    )

    assert old.source_hash == new.source_hash == source_hash("aaaaaaaaaaaaaaaa", ())


def test_carried_voice_samples_are_kept_only_when_no_file_is_given(tmp_path: Path) -> None:
    voice = tmp_path / "voice.txt"
    voice.write_text("Fresh.", encoding="utf-8")
    gateway = FakeGateway(faithful_document(), faithful_document())

    carried = _stage(gateway).run(DOCX_FIXTURE, carried_voice=("Old.",))
    fresh = _stage(gateway).run(DOCX_FIXTURE, [voice], carried_voice=("Old.",))

    assert carried.voice_samples == ("Old.",)
    assert fresh.voice_samples == ("Fresh.",)


def test_an_omission_lowers_the_source_coverage() -> None:
    doc = faithful_document()
    first = doc.experience[0]
    shorter = first.model_copy(update={"bullets": first.bullets[:1]})
    omitted = doc.model_copy(update={"experience": (shorter, *doc.experience[1:])})

    full = _stage(FakeGateway(doc)).run(DOCX_FIXTURE)
    partial = _stage(FakeGateway(omitted)).run(DOCX_FIXTURE)

    assert partial.coverage.unmatched_lines == full.coverage.unmatched_lines + 1
    assert partial.summary().unmatched_source_lines == partial.coverage.unmatched_lines
    assert partial.coverage.percent < full.coverage.percent

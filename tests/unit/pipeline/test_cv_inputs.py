"""The CV inputs service: drafts in memory, single-use confirmation, claims and their flags."""

from collections.abc import Callable, Iterator
from pathlib import Path
from uuid import UUID

import pytest

from propulse import observability
from propulse.adapters.render.extract import extract_text
from propulse.domain.hashing import short_hash
from propulse.domain.inputs import AddOutcome, NewInputVersion
from propulse.pipeline.cv_import import CvImportStage
from propulse.pipeline.cv_inputs import (
    CONFIRMED_EVENT,
    DECLINED_EVENT,
    DRAFT_TTL_SECONDS,
    EXPIRED_EVENT,
    HAND_OVER_FAILED_EVENT,
    IMPORT_FAILED_EVENT,
    REQUIREMENT_EVENT,
    CvInputsService,
    CvSource,
)
from propulse.ports.errors import (
    ClaimNotFound,
    CvNotFaithful,
    DocumentUnreadable,
    DraftNotFound,
    ImportInProgress,
    LlmUnavailable,
    NoCvImported,
    StoreError,
)
from tests.fixtures.cv.fakes import (
    CALL_BUDGET_S,
    DOCX_FIXTURE,
    Clock,
    FakeGateway,
    MemoryInputs,
    RecordingSink,
)
from tests.fixtures.cv.persona import faithful_document


def digest(path: Path) -> str:
    return short_hash(path.read_bytes())


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


class Harness:
    """A service over a copy of the DOCX fixture in ``tmp_path``, with every double exposed."""

    def __init__(
        self, tmp_path: Path, *, voice: bool = False, on_confirmed: Callable[[], None] | None = None
    ) -> None:
        self.cv = tmp_path / "inbox" / "cv.docx"
        self.cv.parent.mkdir(parents=True)
        self.cv.write_bytes(DOCX_FIXTURE.read_bytes())
        self.voice: tuple[Path, ...] = ()
        if voice:
            sample = tmp_path / "inbox" / "voice" / "a.txt"
            sample.parent.mkdir()
            sample.write_text("Short. Direct.", encoding="utf-8")
            self.voice = (sample,)
        self.voice_folder = voice
        self.gateway = FakeGateway()
        self.repository = MemoryInputs()
        self.clock = Clock()
        self.undeletable: set[Path] = set()
        self.outside: set[Path] = set()
        self.service = CvInputsService(
            CvImportStage(self.gateway, extract_text, self.clock, call_budget_s=CALL_BUDGET_S),
            self.repository,
            lambda: CvSource(cv=self.cv, voice=self.voice, voice_folder=self.voice_folder),
            self.discard,
            digest,
            clock=self.clock,
            **({} if on_confirmed is None else {"on_confirmed": on_confirmed}),
        )

    def discard(self, path: Path) -> bool:
        if path in self.outside:
            return False
        if path in self.undeletable:
            raise PermissionError("locked")
        path.unlink(missing_ok=True)
        return True

    def start(self) -> UUID:
        self.gateway.script(faithful_document())
        return self.service.start_import().draft_id


def test_an_import_holds_a_draft_and_persists_nothing(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    harness.gateway.script(faithful_document())

    started = harness.service.start_import()

    assert started.draft_id.version == 7
    assert started.summary.claim_count == 15
    assert [line.employer for line in started.summary.experience] == ["Example Corp", "Sample GmbH"]
    assert harness.repository.versions == []
    assert harness.cv.is_file()


def test_confirm_persists_then_deletes_the_source_and_voice_files(
    tmp_path: Path, sink: RecordingSink
) -> None:
    harness = Harness(tmp_path, voice=True)
    draft_id = harness.start()

    result = harness.service.confirm(draft_id)

    assert (result.status, result.version, result.claim_count) == ("created", 1, 15)
    assert result.source_deleted
    assert result.removed == ("cv.docx", "voice/a.txt")
    assert (result.previous_version, result.claims_added, result.claims_removed) == (None, 15, 0)
    assert not harness.cv.exists()
    assert not harness.voice[0].exists()
    [stored] = harness.repository.versions
    assert stored.voice_samples == ("Short. Direct.",)
    [confirmed] = sink.by_event(CONFIRMED_EVENT)
    assert confirmed.actor == "bruno"
    assert confirmed.component.value == "cv_adapter"
    assert confirmed.payload == {
        "version": 1,
        "claim_count": 15,
        "claims_added": 15,
        "claims_removed": 0,
        "orphaned_required_count": 0,
        "removed_count": 2,
        "kept_count": 0,
    }
    assert "Example Corp" not in sink.dumps()


def test_a_draft_id_is_single_use(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    draft_id = harness.start()
    harness.service.confirm(draft_id)

    with pytest.raises(DraftNotFound):
        harness.service.confirm(draft_id)

    assert len(harness.repository.versions) == 1


def test_a_draft_expires_after_fifteen_minutes(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    draft_id = harness.start()
    harness.clock.now += DRAFT_TTL_SECONDS

    with pytest.raises(DraftNotFound):
        harness.service.confirm(draft_id)

    assert harness.repository.versions == []
    assert harness.cv.is_file()


def test_a_draft_is_still_valid_just_before_expiry(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    draft_id = harness.start()
    harness.clock.now += DRAFT_TTL_SECONDS - 1

    assert harness.service.confirm(draft_id).version == 1


def test_an_unknown_draft_id_is_not_found(tmp_path: Path) -> None:
    with pytest.raises(DraftNotFound):
        Harness(tmp_path).service.confirm(UUID(int=7))


def test_the_same_source_again_is_unchanged_and_still_deleted(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    harness.service.confirm(harness.start())
    harness.cv.write_bytes(DOCX_FIXTURE.read_bytes())

    result = harness.service.confirm(harness.start())

    assert (result.status, result.version) == ("unchanged", 1)
    assert len(harness.repository.versions) == 1
    assert not harness.cv.exists()


def test_an_undeletable_source_is_reported(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    harness.undeletable.add(harness.cv)

    result = harness.service.confirm(harness.start())

    assert result.version == 1
    assert not result.source_deleted
    assert [(item.name, item.reason) for item in result.kept] == [("cv.docx", "delete_failed")]


def test_a_store_failure_keeps_the_draft_and_the_file(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    draft_id = harness.start()

    def failing(new: NewInputVersion) -> AddOutcome:
        raise StoreError("the store failed to write the imported CV")

    harness.repository.add_version = failing  # type: ignore[method-assign]

    with pytest.raises(StoreError):
        harness.service.confirm(draft_id)

    assert harness.cv.is_file()


def test_claims_need_an_imported_cv(tmp_path: Path) -> None:
    harness = Harness(tmp_path)

    with pytest.raises(NoCvImported):
        harness.service.claims()
    with pytest.raises(NoCvImported):
        harness.service.set_required("0123456789abcdef", True)


def test_a_flag_is_set_by_fingerprint_and_audited(
    tmp_path: Path, sink: RecordingSink, capsys: pytest.CaptureFixture[str]
) -> None:
    harness = Harness(tmp_path)
    harness.service.confirm(harness.start())
    target = harness.service.claims()[0]
    capsys.readouterr()

    changed = harness.service.set_required(target.fingerprint, True)

    assert changed.required
    assert [claim.required for claim in harness.service.claims()][:2] == [True, False]
    [event] = sink.by_event(REQUIREMENT_EVENT)
    assert event.actor == "bruno"
    assert event.payload == {"required": True, "version": 1, "orphan": False}
    assert event.detail == {"fingerprint": target.fingerprint}
    assert target.fingerprint not in capsys.readouterr().out  # the stdout line omits detail
    assert target.text not in sink.dumps()


def test_positions_education_and_languages_are_required_until_unmarked(
    tmp_path: Path, sink: RecordingSink
) -> None:
    harness = Harness(tmp_path)
    harness.service.confirm(harness.start())
    by_kind = {(claim.kind, claim.required) for claim in harness.service.claims()}
    position = next(claim for claim in harness.service.claims() if claim.kind == "position")

    harness.service.set_required(position.fingerprint, False)

    assert by_kind == {
        ("bullet", False),
        ("technology", False),
        ("certification", False),
        ("summary", False),
        ("position", True),
        ("education", True),
        ("language", True),
    }
    flags = {claim.fingerprint: claim.required for claim in harness.service.claims()}
    assert flags[position.fingerprint] is False


def test_an_unknown_fingerprint_is_not_found(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    harness.service.confirm(harness.start())

    with pytest.raises(ClaimNotFound):
        harness.service.set_required("ffffffffffffffff", True)

    assert harness.repository.flags == {}


# --------------------------------------------------------------------------- review follow-ups


def test_a_file_replaced_after_the_import_is_kept_and_reported(tmp_path: Path) -> None:
    harness = Harness(tmp_path, voice=True)
    draft_id = harness.start()
    harness.voice[0].write_text("Someone else's words.", encoding="utf-8")

    result = harness.service.confirm(draft_id)

    assert harness.voice[0].read_text(encoding="utf-8") == "Someone else's words."
    assert result.removed == ("cv.docx",)
    assert [(item.name, item.reason) for item in result.kept] == [("voice/a.txt", "changed")]
    assert not result.source_deleted


def test_a_file_outside_the_inbox_is_kept_and_reported(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    harness.outside.add(harness.cv)

    result = harness.service.confirm(harness.start())

    assert harness.cv.is_file()
    assert result.removed == ()
    assert [(item.name, item.reason) for item in result.kept] == [("cv.docx", "outside_inbox")]


def test_a_file_already_gone_is_neither_removed_nor_kept(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    draft_id = harness.start()
    harness.cv.unlink()

    result = harness.service.confirm(draft_id)

    assert (result.removed, result.kept, result.source_deleted) == ((), (), True)


def test_an_unreadable_source_is_unreadable_before_the_model(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    harness.cv.unlink()

    with pytest.raises(DocumentUnreadable, match=r"^cv\.docx was not found"):
        harness.service.start_import()

    assert harness.gateway.calls == []


def test_a_declined_draft_is_discarded_and_audited(tmp_path: Path, sink: RecordingSink) -> None:
    harness = Harness(tmp_path)
    draft_id = harness.start()

    harness.service.discard_draft(draft_id)

    with pytest.raises(DraftNotFound):
        harness.service.confirm(draft_id)
    with pytest.raises(DraftNotFound):
        harness.service.discard_draft(draft_id)
    [declined] = sink.by_event(DECLINED_EVENT)
    assert (declined.actor, declined.payload) == ("bruno", {"claim_count": 15})
    assert harness.cv.is_file()
    assert harness.repository.versions == []


def test_expiry_runs_on_every_call_and_is_audited(tmp_path: Path, sink: RecordingSink) -> None:
    harness = Harness(tmp_path)
    harness.start()
    harness.start()
    harness.clock.now += DRAFT_TTL_SECONDS

    with pytest.raises(NoCvImported):
        harness.service.claims()

    [expired] = sink.by_event(EXPIRED_EVENT)
    assert expired.payload == {"expired_count": 2}
    assert harness.service._drafts == {}


def test_imports_run_one_at_a_time(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    harness.service._importing.acquire()
    try:
        with pytest.raises(ImportInProgress):
            harness.service.start_import()
    finally:
        harness.service._importing.release()

    assert harness.start().version == 7


def test_the_current_voice_samples_carry_forward_so_the_same_cv_is_unchanged(
    tmp_path: Path,
) -> None:
    harness = Harness(tmp_path, voice=True)
    harness.service.confirm(harness.start())
    harness.cv.write_bytes(DOCX_FIXTURE.read_bytes())
    harness.voice = ()
    harness.voice_folder = False  # the folder itself was removed

    result = harness.service.confirm(harness.start())

    assert (result.status, result.version, result.previous_version) == ("unchanged", 1, 1)
    assert harness.repository.versions[0].voice_samples == ("Short. Direct.",)


def test_a_new_version_reports_its_claim_changes_and_orphaned_flags(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    harness.service.confirm(harness.start())
    dropped = harness.service.claims()[1]
    harness.service.set_required(dropped.fingerprint, True)
    first = faithful_document().experience[0]
    shorter = first.model_copy(update={"bullets": first.bullets[:1]})
    second = faithful_document().model_copy(
        update={"experience": (shorter, *faithful_document().experience[1:])}
    )
    harness.cv.write_bytes(DOCX_FIXTURE.read_bytes())
    voice = tmp_path / "inbox" / "voice" / "b.txt"
    voice.parent.mkdir()
    voice.write_text("New sample.", encoding="utf-8")  # a different source: a new version
    harness.voice = (voice,)
    harness.gateway.script(second)

    result = harness.service.confirm(harness.service.start_import().draft_id)

    assert (result.version, result.previous_version) == (2, 1)
    assert (result.claims_added, result.claims_removed) == (0, 1)
    assert result.orphaned_required == (dropped.fingerprint,)


def test_a_created_version_is_handed_over_and_a_failing_hook_is_only_emitted(
    tmp_path: Path, sink: RecordingSink
) -> None:
    calls: list[str] = []

    def refuse() -> None:
        calls.append("called")
        raise RuntimeError("queue gone")

    harness = Harness(tmp_path, on_confirmed=refuse)

    result = harness.service.confirm(harness.start())

    assert result.status == "created"
    assert calls == ["called"]
    [failed] = sink.by_event(HAND_OVER_FAILED_EVENT)
    assert failed.payload == {"error_type": "RuntimeError"}


# --------------------------------------------------------------------------- final review, lot 3


def test_a_confirm_retried_after_a_store_failure_succeeds(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    draft_id = harness.start()
    working = harness.repository.add_version

    def failing(new: NewInputVersion) -> AddOutcome:
        raise StoreError("the store failed to write the imported CV")

    harness.repository.add_version = failing  # type: ignore[method-assign]
    with pytest.raises(StoreError):
        harness.service.confirm(draft_id)
    harness.repository.add_version = working  # type: ignore[method-assign]

    result = harness.service.confirm(draft_id)

    assert (result.status, result.version) == ("created", 1)
    assert not harness.cv.exists()


def test_the_flags_are_read_before_the_version_is_written(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    draft_id = harness.start()
    working = harness.repository.requirements

    def failing() -> dict[str, bool]:
        raise StoreError("the store could not read the flags")

    harness.repository.requirements = failing  # type: ignore[method-assign]
    with pytest.raises(StoreError):
        harness.service.confirm(draft_id)

    assert harness.repository.versions == []
    assert harness.cv.is_file()
    harness.repository.requirements = working  # type: ignore[method-assign]
    assert harness.service.confirm(draft_id).version == 1


def test_a_source_grown_past_the_size_limit_is_kept_as_changed(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    draft_id = harness.start()

    def too_large(path: Path) -> str:
        raise DocumentUnreadable(f"{path.name} is larger than 10 MB")

    harness.service._digest = too_large

    result = harness.service.confirm(draft_id)

    assert result.version == 1
    assert [(item.name, item.reason) for item in result.kept] == [("cv.docx", "changed")]
    assert harness.cv.is_file()


def test_an_empty_voice_folder_drops_the_current_samples(tmp_path: Path) -> None:
    harness = Harness(tmp_path, voice=True)
    harness.service.confirm(harness.start())
    harness.cv.write_bytes(DOCX_FIXTURE.read_bytes())
    harness.voice = ()  # the folder is still there, empty

    result = harness.service.confirm(harness.start())

    assert (result.status, result.version) == ("created", 2)
    assert harness.repository.versions[-1].voice_samples == ()


@pytest.mark.parametrize("cause", ["unreadable", "busy", "model", "store"])
def test_a_failed_import_is_audited_with_the_error_type_only(
    tmp_path: Path, sink: RecordingSink, cause: str
) -> None:
    harness = Harness(tmp_path)
    expected = {
        "unreadable": "DocumentUnreadable",
        "busy": "ImportInProgress",
        "model": "LlmUnavailable",
        "store": "StoreError",
    }[cause]
    if cause == "unreadable":
        harness.cv.unlink()
    elif cause == "busy":
        harness.service._importing.acquire()
    elif cause == "model":
        harness.gateway.script(LlmUnavailable("the local model did not answer"))
    else:

        def failing() -> None:
            raise StoreError("the store could not read the current version")

        harness.repository.current = failing  # type: ignore[method-assign,assignment]

    with pytest.raises(Exception, match=".") as raised:
        harness.service.start_import()

    assert type(raised.value).__name__ == expected
    [failed] = sink.by_event(IMPORT_FAILED_EVENT)
    assert (failed.level, failed.status) == ("warning", "failed")
    assert failed.payload == {"error_type": expected}
    assert str(raised.value) not in sink.dumps()


def test_an_unfaithful_import_is_not_also_recorded_as_failed(
    tmp_path: Path, sink: RecordingSink
) -> None:
    harness = Harness(tmp_path)
    invented = faithful_document().model_copy(update={"summary": ("Invented sentence.",)})
    harness.gateway.script(invented, invented)

    with pytest.raises(CvNotFaithful):
        harness.service.start_import()

    assert sink.by_event(IMPORT_FAILED_EVENT) == []


def test_an_orphaned_required_flag_can_be_cleared_but_never_set(
    tmp_path: Path, sink: RecordingSink
) -> None:
    harness = Harness(tmp_path)
    harness.service.confirm(harness.start())
    orphan = "0123456789abcdef"
    harness.repository.flags = {orphan: True}

    with pytest.raises(ClaimNotFound):
        harness.service.set_required(orphan, True)
    cleared = harness.service.set_required(orphan, False)

    assert (cleared.fingerprint, cleared.kind, cleared.text, cleared.required) == (
        orphan,
        None,
        "",
        False,
    )
    assert harness.repository.flags == {orphan: False}
    [event] = sink.by_event(REQUIREMENT_EVENT)
    assert event.payload == {"required": False, "version": 1, "orphan": True}

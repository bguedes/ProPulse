"""The inbox: where the CV is found, which voice files count, and what may be deleted."""

from pathlib import Path

import pytest

from propulse.adapters.render import inbox as inbox_module
from propulse.adapters.render.inbox import (
    AMBIGUOUS,
    MAX_VOICE_SAMPLES,
    NO_CV,
    TOO_MANY_VOICE,
    Inbox,
)
from propulse.config.settings import Settings
from propulse.domain.hashing import short_hash
from propulse.ports.errors import AmbiguousSource, DocumentUnreadable


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("PROPULSE_CV_SOURCE", raising=False)
    (tmp_path / "inbox" / "voice").mkdir(parents=True)
    return tmp_path


def _write(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_both_cv_files_in_the_inbox_are_refused(data_dir: Path) -> None:
    _write(data_dir / "inbox" / "cv.docx")
    _write(data_dir / "inbox" / "cv.pdf")

    with pytest.raises(AmbiguousSource) as raised:
        Inbox(Settings(data_dir=data_dir)).locate()

    assert str(raised.value) == AMBIGUOUS
    assert "keep one" in AMBIGUOUS


@pytest.mark.parametrize("name", ["cv.docx", "cv.pdf"])
def test_a_single_cv_file_is_found(data_dir: Path, name: str) -> None:
    cv = _write(data_dir / "inbox" / name)

    assert Inbox(Settings(data_dir=data_dir)).locate().cv == cv


def test_a_set_source_is_never_ambiguous(data_dir: Path) -> None:
    _write(data_dir / "inbox" / "cv.docx")
    pdf = _write(data_dir / "inbox" / "cv.pdf")

    located = Inbox(Settings(data_dir=data_dir, cv_source=pdf)).locate()

    assert located.cv == pdf


def test_voice_files_skip_hidden_lock_and_other_files(data_dir: Path) -> None:
    _write(data_dir / "inbox" / "cv.docx")
    for name in ("b.docx", "a.txt", "c.pdf", "notes.md", ".hidden.txt", "~$b.docx"):
        _write(data_dir / "inbox" / "voice" / name)

    located = Inbox(Settings(data_dir=data_dir)).locate()

    assert located.cv == data_dir / "inbox" / "cv.docx"
    assert [path.name for path in located.voice] == ["a.txt", "b.docx", "c.pdf"]
    assert located.voice_folder


def test_neither_inbox_cv_names_both_files(data_dir: Path) -> None:
    with pytest.raises(DocumentUnreadable) as raised:
        Inbox(Settings(data_dir=data_dir)).locate()

    assert str(raised.value) == NO_CV
    assert "cv.docx" in NO_CV and "cv.pdf" in NO_CV


def test_an_empty_voice_folder_is_told_apart_from_an_absent_one(data_dir: Path) -> None:
    _write(data_dir / "inbox" / "cv.pdf")
    inbox = Inbox(Settings(data_dir=data_dir))

    empty = inbox.locate()
    (data_dir / "inbox" / "voice").rmdir()
    absent = inbox.locate()

    assert (empty.voice, empty.voice_folder) == ((), True)
    assert (absent.voice, absent.voice_folder) == ((), False)


def test_too_many_voice_samples_are_refused(data_dir: Path) -> None:
    _write(data_dir / "inbox" / "cv.docx")
    for index in range(MAX_VOICE_SAMPLES + 1):
        _write(data_dir / "inbox" / "voice" / f"{index:02}.txt")

    with pytest.raises(DocumentUnreadable) as raised:
        Inbox(Settings(data_dir=data_dir)).locate()

    assert str(raised.value) == TOO_MANY_VOICE


def test_a_symbolic_link_into_the_inbox_is_kept(data_dir: Path) -> None:
    target = _write(data_dir / "inbox" / "cv.docx")
    link = data_dir / "link.docx"
    try:
        link.symlink_to(target)
    except OSError:  # Windows without the symlink privilege
        pytest.skip("symbolic links are not available")

    assert Inbox(Settings(data_dir=data_dir)).discard(link) is False
    assert link.is_symlink() and target.is_file()


def test_only_files_inside_the_inbox_are_deleted(data_dir: Path) -> None:
    elsewhere = _write(data_dir / "documents" / "cv.pdf")
    sibling_voice = _write(data_dir / "documents" / "voice" / "a.txt")
    inside = _write(data_dir / "inbox" / "voice" / "a.txt")
    inbox = Inbox(Settings(data_dir=data_dir, cv_source=elsewhere))

    assert [path.name for path in inbox.locate().voice] == ["a.txt"]
    assert inbox.discard(elsewhere) is False
    assert inbox.discard(sibling_voice) is False
    assert inbox.discard(inside) is True
    assert elsewhere.is_file() and sibling_voice.is_file()
    assert not inside.exists()


def test_a_path_escaping_the_inbox_is_kept(data_dir: Path) -> None:
    outside = _write(data_dir / "secret.txt")

    assert (
        Inbox(Settings(data_dir=data_dir)).discard(data_dir / "inbox" / ".." / "secret.txt")
        is False
    )
    assert outside.is_file()


def test_discard_tolerates_a_file_already_gone(data_dir: Path) -> None:
    assert Inbox(Settings(data_dir=data_dir)).discard(data_dir / "inbox" / "gone.pdf") is True


def test_the_digest_is_the_short_hash_of_the_bytes(data_dir: Path) -> None:
    path = _write(data_dir / "inbox" / "cv.docx", "some bytes")

    assert Inbox(Settings(data_dir=data_dir)).digest(path) == short_hash(b"some bytes")


def test_the_digest_refuses_an_oversized_file(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(inbox_module, "MAX_BYTES", 3)
    path = _write(data_dir / "inbox" / "cv.docx", "four")

    with pytest.raises(DocumentUnreadable, match=r"^cv\.docx is larger than 10 MB$"):
        Inbox(Settings(data_dir=data_dir)).digest(path)


def test_the_digest_of_a_missing_file_is_an_os_error(data_dir: Path) -> None:
    with pytest.raises(OSError):
        Inbox(Settings(data_dir=data_dir)).digest(data_dir / "inbox" / "cv.docx")


def test_a_path_that_is_a_symbolic_link_is_never_unlinked(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inside = _write(data_dir / "inbox" / "cv.docx")
    monkeypatch.setattr(Path, "is_symlink", lambda self: self == inside)

    assert Inbox(Settings(data_dir=data_dir)).discard(inside) is False
    assert inside.is_file()

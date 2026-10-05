"""The evaluation corpus export (quick spec, 2026-10-04) on a temporary encrypted store.

The store is built the way the store tests build one (a fresh key, ``run_migrations`` on
``tmp_path``), filled with fake Offers, then read by the script through ``PROPULSE_DB_KEY`` (or
an in-memory keyring) and ``PROPULSE_HOST_DATA_DIR``. Nothing of the user's is read and no
model is called.
"""

import importlib.util
import json
import secrets
import shutil
import sys
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any
from uuid import UUID

import keyring
import pytest
from _pytest.capture import CaptureResult
from pydantic import BaseModel, ValidationError
from sqlalchemy import select

from companion import keys
from propulse.adapters.store import (
    ApplicationRow,
    StoreCriteria,
    StoreOffers,
    StorePostingMatches,
    StorePostingReads,
    StoreResolutions,
    StoreScores,
    StoreSessions,
    build_engine,
    run_migrations,
)
from propulse.domain.applications import ApplicationStatus
from propulse.domain.hashing import short_hash
from propulse.domain.ids import uuid7
from propulse.domain.offers import Hydration, Offer, RawOffer
from propulse.domain.posting_match import Decision, NewMatchDecision
from propulse.domain.postings import read_ok
from propulse.domain.resolution import (
    Candidate,
    NewResolutionAttempt,
    ResolutionStatus,
    resolution_input_hash,
    resolution_run_key,
)
from propulse.domain.scorable import text_hash
from propulse.domain.scoring import Criteria, NewOfferScore
from tests.unit.companion.keyring_double import MemoryKeyring

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
REPO = SCRIPTS.parent
DESCRIPTION_MARKER = "EXPORT-FIXTURE-DESCRIPTION"
POSTING_MARKER = "EXPORT-FIXTURE-POSTING-TEXT"
KEYWORD_MARKER = "EXPORT-FIXTURE-KEYWORD"
LONG = " ".join([f"{DESCRIPTION_MARKER} données Île-de-France"] * 15)  # over 400 characters
POSTING_TEXT = " ".join([POSTING_MARKER] * 20)
SHORT = f"{DESCRIPTION_MARKER} short"
ELIGIBLE_COUNT = 12
FRENCH_TITLE = "Architecte données — Île-de-France"
URL = "https://careers.example.com/job/1"
BEFORE = datetime(2026, 10, 1, tzinfo=UTC)
CONFIRMED = datetime(2026, 10, 2, tzinfo=UTC)
AFTER = datetime(2026, 10, 3, tzinfo=UTC)
CURRENT_CRITERIA = 2


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve their module by name
    spec.loader.exec_module(module)
    return module


export = _load("export_eval_corpus")
harness = sys.modules["eval_ensemble"]


@dataclass(frozen=True)
class Store:
    """The temporary store and the ids of its notable Offers."""

    data_dir: Path
    eligible: tuple[UUID, ...]
    german: UUID
    spanish: UUID
    rejected: UUID
    short: UUID
    unscored: UUID
    found: UUID
    driven: UUID
    driven_old: UUID
    stale: UUID

    @property
    def corpus(self) -> Path:
        return self.data_dir / "eval" / "corpus"

    @property
    def all_ids(self) -> list[UUID]:
        return [
            *self.eligible,
            self.german,
            self.spanish,
            self.rejected,
            self.short,
            self.unscored,
            self.found,
            self.driven,
            self.driven_old,
            self.stale,
        ]


def _offer(
    offers: StoreOffers,
    number: int,
    *,
    hydration: Hydration = "pasted",
    description: str | None = LONG,
    snippet: str = "short snippet",
    title: str | None = None,
) -> Offer:
    raw = RawOffer(
        source="linkedin",
        native_id=f"native-{number}",
        title=title or f"Fixture Architect {number}",
        company=f"Fixture Co {number}",
        location="Paris",
        listing_url=f"https://www.linkedin.com/jobs/view/{number}",
        snippet=snippet,
    )
    return offers.add(raw, hydration=hydration, description=description).offer


def _score(
    sessions: StoreSessions,
    offer: Offer,
    value: int,
    *,
    language: str = "en",
    required: tuple[str, ...] = ("en",),
    criteria_version: int = CURRENT_CRITERIA,
    at: datetime | None = None,
    scored_text: Offer | None = None,
) -> None:
    """Store a Score of ``offer``, stamped with the text it judged: ``scored_text`` or its own."""
    run = short_hash(str(uuid7()))
    scores = StoreScores(sessions) if at is None else StoreScores(sessions, clock=lambda: at)
    scores.add(
        NewOfferScore(
            run_key=run,
            cache_key=run,
            offer_id=offer.id,
            score=value,
            rationale="fixture rationale",
            matched=(KEYWORD_MARKER, "RAG"),
            missed=(),
            required_languages=required,
            target_language=language,
            prompt_version="0" * 16,
            criteria_version=criteria_version,
            cv_version=1,
            text_hash=text_hash(scored_text or offer),  # as the Scorer stamps it (QF-2)
        )
    )


def _criteria(sessions: StoreSessions, *languages: str) -> None:
    StoreCriteria(sessions).add(Criteria(working_languages=languages, seniority="senior"))


def _reject(sessions: StoreSessions, offer: Offer) -> None:
    with sessions.unit_of_work(immediate=True) as uow:
        row = uow.session.scalars(
            select(ApplicationRow).where(ApplicationRow.offer_id == str(offer.id))
        ).one()
        row.status = ApplicationStatus.REJECTED.value
        uow.commit()


def _found_posting(sessions: StoreSessions, offer: Offer) -> None:
    attempt = NewResolutionAttempt(
        offer_id=offer.id,
        run_key=resolution_run_key(offer),
        input_hash=resolution_input_hash(offer),
        employer="Fixture",
        status=ResolutionStatus.CANDIDATES_FOUND,
        cause=None,
        postings_seen=1,
    )
    candidates = (Candidate(1, offer.title, None, URL, 1000),)
    key = StoreResolutions(sessions).add_attempt(attempt, candidates).run_key
    StorePostingReads(sessions).add(offer.id, key, 1, read_ok(URL, POSTING_TEXT, None))


def _confirmed(sessions: StoreSessions, offers: StoreOffers, number: int) -> Offer:
    """An Offer whose found posting was confirmed at ``CONFIRMED``."""
    offer = _offer(offers, number, hydration="snippet_only", description=None)
    offers.hydrate(offer.id, description=POSTING_TEXT, apply_url=None, hydration="driven")
    decision = NewMatchDecision(offer.id, URL, 1, "a" * 16, Decision.CONFIRMED, "bruno")
    StorePostingMatches(sessions, clock=lambda: CONFIRMED).add(decision)
    hydrated = offers.get(offer.id)
    assert hydrated is not None
    return hydrated


def _build(data_dir: Path, key: str) -> Store:
    data_dir.mkdir(parents=True)
    engine = build_engine(data_dir / "propulse.db", key)
    try:
        run_migrations(engine)
        sessions = StoreSessions(engine)
        _criteria(sessions, "en", "fr")
        _criteria(sessions, "en", "fr")  # version 2: the current one
        offers = StoreOffers(sessions)
        eligible = []
        for number in range(1, ELIGIBLE_COUNT + 1):
            title = FRENCH_TITLE if number == 1 else None
            offer = _offer(offers, number, title=title)
            language = "fr" if number % 2 else "en"
            _score(sessions, offer, 60 + number, language=language, required=(language,))
            eligible.append(offer.id)
        german = _offer(offers, 101)
        _score(sessions, german, 99, required=("de", "en"))
        spanish = _offer(offers, 102)
        _score(sessions, spanish, 94, language="en", required=("es",))
        rejected = _offer(offers, 103)
        _score(sessions, rejected, 98)
        _reject(sessions, rejected)
        short = _offer(offers, 104, description=SHORT)
        _score(sessions, short, 97)
        unscored = _offer(offers, 105)
        found = _offer(offers, 106, hydration="snippet_only", description=None, snippet=SHORT)
        _score(sessions, found, 50)
        _found_posting(sessions, found)
        driven = _confirmed(sessions, offers, 107)
        _score(sessions, driven, 40, at=AFTER)
        driven_old = _confirmed(sessions, offers, 108)
        snippet_only = driven_old.model_copy(update={"description": None})  # before the read
        _score(sessions, driven_old, 95, at=BEFORE, scored_text=snippet_only)
        stale = _offer(offers, 109)
        _score(sessions, stale, 96, criteria_version=1)
    finally:
        engine.dispose()
    return Store(
        data_dir=data_dir,
        eligible=tuple(eligible),
        german=german.id,
        spanish=spanish.id,
        rejected=rejected.id,
        short=short.id,
        unscored=unscored.id,
        found=found.id,
        driven=driven.id,
        driven_old=driven_old.id,
        stale=stale.id,
    )


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> tuple[Store, str]:
    key = secrets.token_hex(32)
    return _build(tmp_path_factory.mktemp("export") / "data", key), key


@pytest.fixture
def store(built: tuple[Store, str], monkeypatch: pytest.MonkeyPatch) -> Iterator[Store]:
    """The built store, with an empty corpus directory (the store itself is only read)."""
    source, key = built
    monkeypatch.setenv("PROPULSE_DB_KEY", key)
    monkeypatch.setenv("PROPULSE_HOST_DATA_DIR", str(source.data_dir))
    if source.corpus.exists():
        shutil.rmtree(source.corpus)
    yield source


def _sid(offer_id: UUID) -> str:
    sid: str = export.short_id(offer_id)
    return sid


def _no_text(captured: CaptureResult[str]) -> None:
    for marker in (DESCRIPTION_MARKER, POSTING_MARKER, KEYWORD_MARKER):
        assert marker not in captured.out
        assert marker not in captured.err


def _lines_by_id(out: str) -> dict[str, str]:
    return {line.split()[0]: line for line in out.splitlines() if line[:1].isalnum()}


def _written(store: Store) -> dict[str, dict[str, object]]:
    return {
        path.stem: json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(store.corpus.glob("*.json"))
    }


def _item(offer_id: UUID | None = None, **changes: object) -> Any:  # noqa: ANN401 - the script's Candidate
    item = export.Candidate(
        offer_id=offer_id or uuid7(),
        short_id="abcd1234",
        display_no=1,
        title="T",
        company="C",
        score=80,
        target_language="en",
        source="digest",
        description=LONG,
        keywords=("RAG",),
        excluded=None,
    )
    return replace(item, **changes)


# --------------------------------------------------------------------------- list


def test_the_list_is_the_default_and_names_why(
    store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    assert export.main([]) == 0

    captured = capsys.readouterr()
    lines = _lines_by_id(captured.out)
    best = lines[_sid(store.eligible[-1])]
    assert "72" in best and "#12" in best and "Fixture Architect 12 @ Fixture Co 12" in best
    assert "not eligible" not in best and "not for --top" not in best
    assert "requires German" in lines[_sid(store.german)]
    assert "requires Spanish" in lines[_sid(store.spanish)]  # its target language is en
    assert "rejected" in lines[_sid(store.rejected)]
    assert "description under 400 characters" in lines[_sid(store.short)]
    assert "unscored" in lines[_sid(store.unscored)]
    assert " digest " in lines[_sid(store.found)]  # the proposal is not used by default
    assert " posting " in lines[_sid(store.driven)]
    assert "not for --top: unscored-text" in lines[_sid(store.driven_old)]
    assert "not for --top: stale" in lines[_sid(store.stale)]
    assert captured.out.splitlines()[-1] == "21 offer(s): 13 for --top, 15 for --pick"
    assert not store.corpus.exists()
    _no_text(captured)


def test_proposals_are_labelled_and_never_for_top(
    store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    assert export.main(["--list", "--include-proposals"]) == 0

    line = _lines_by_id(capsys.readouterr().out)[_sid(store.found)]
    assert " proposal " in line and "not for --top: unscored-text" in line
    assert "not eligible" not in line


def test_the_list_ranks_the_best_score_first(
    store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    assert export.main(["--list"]) == 0

    ids = [line.split()[0] for line in capsys.readouterr().out.splitlines()[:-1]]
    assert ids[0] == _sid(store.german)  # 99, listed although not eligible
    assert ids[-1] == _sid(store.unscored)


def test_the_list_collapses_whitespace_and_control_characters() -> None:
    line = export.list_line(_item(title="Lead\nArchitect\t\x1b[31m  AI", company="Co\r\nX"))

    assert "Lead Architect [31m AI @ Co X" in line
    assert "\n" not in line and "\x1b" not in line


# --------------------------------------------------------------------------- top


def test_top_writes_the_best_eligible_offers_the_harness_reads(
    store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    assert export.main(["--top", "12"]) == 0

    captured = capsys.readouterr()
    files = _written(store)
    assert sorted(files) == sorted(_sid(offer_id) for offer_id in store.eligible)
    assert files[_sid(store.eligible[0])] == {
        "title": FRENCH_TITLE,
        "company": "Fixture Co 1",
        "description": LONG,
        "target_language": "fr",
        "keywords": [KEYWORD_MARKER, "RAG"],
    }
    assert len(harness.load_corpus(store.corpus)) == ELIGIBLE_COUNT
    assert captured.out.splitlines()[-1] == (
        f"wrote 12 file(s) to {store.corpus}; the corpus now holds 12 offer(s)"
    )
    _no_text(captured)


def test_top_above_the_eligible_count_writes_what_it_can(
    store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    assert export.main(["--top", "20"]) == 0

    out = capsys.readouterr().out
    assert sorted(_written(store)) == sorted(_sid(i) for i in (*store.eligible, store.driven))
    assert "only 13 eligible offer(s) to add (asked for 20)" in out
    assert "now holds 13 offer(s)" in out


def test_top_tops_up_past_the_offers_the_corpus_holds(
    store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    best = [_sid(offer_id) for offer_id in reversed(store.eligible)]
    assert export.main(["--top", "3"]) == 0
    (store.corpus / f"{best[0]}.json").rename(store.corpus / "renamed.json")
    capsys.readouterr()

    assert export.main(["--top", "2"]) == 0

    out = capsys.readouterr().out
    assert sorted(_written(store)) == sorted(["renamed", *best[1:5]])
    assert "wrote 2 file(s)" in out and "now holds 5 offer(s)" in out
    assert "only" not in out


def test_flagged_offers_never_reach_top(store: Store) -> None:
    assert export.main(["--top", "20"]) == 0

    names = set(_written(store))
    assert not names & {_sid(store.stale), _sid(store.driven_old), _sid(store.found)}


def test_nothing_eligible_is_a_usage_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    key = secrets.token_hex(32)
    data_dir = tmp_path / "empty"
    data_dir.mkdir()
    engine = build_engine(data_dir / "propulse.db", key)
    try:
        run_migrations(engine)
        _offer(StoreOffers(StoreSessions(engine)), 1)
    finally:
        engine.dispose()
    monkeypatch.setenv("PROPULSE_DB_KEY", key)
    monkeypatch.setenv("PROPULSE_HOST_DATA_DIR", str(data_dir))

    assert export.main(["--top", "5"]) == 2

    assert "nothing eligible" in capsys.readouterr().err


def test_the_working_languages_come_from_the_stored_criteria(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    key = secrets.token_hex(32)
    data_dir = tmp_path / "english-only"
    data_dir.mkdir()
    engine = build_engine(data_dir / "propulse.db", key)
    try:
        run_migrations(engine)
        sessions = StoreSessions(engine)
        _criteria(sessions, "en")
        offers = StoreOffers(sessions)
        french, english = _offer(offers, 1), _offer(offers, 2)
        _score(sessions, french, 90, language="fr", required=("fr",), criteria_version=1)
        _score(sessions, english, 80, criteria_version=1)
    finally:
        engine.dispose()
    monkeypatch.setenv("PROPULSE_DB_KEY", key)
    monkeypatch.setenv("PROPULSE_HOST_DATA_DIR", str(data_dir))

    assert export.main([]) == 0

    lines = _lines_by_id(capsys.readouterr().out)
    assert "requires French" in lines[_sid(french.id)]
    assert "not eligible" not in lines[_sid(english.id)]


# --------------------------------------------------------------------------- pick


def test_pick_by_short_id_by_prefix_and_by_full_id(
    store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    first, second, third = store.eligible[:3]
    sid = _sid(second)
    others = [export.long_id(item) for item in store.all_ids if item != second]
    prefix = next(sid[:n] for n in range(1, 9) if not any(o.startswith(sid[:n]) for o in others))

    assert export.main(["--pick", _sid(first), prefix, str(third), _sid(first)]) == 0

    captured = capsys.readouterr()
    assert sorted(_written(store)) == sorted(_sid(item) for item in (first, second, third))
    assert "wrote 3 file(s)" in captured.out
    assert "The harness needs at least 10 offers" in captured.out
    _no_text(captured)


def test_an_exact_id_wins_and_a_full_id_prefix_needs_nine_characters() -> None:
    other = uuid7()
    exact = _item(UUID(int=1), short_id=str(other)[:8])  # the other's full-id prefix
    target = _item(offer_id=other, short_id="ffffffff")
    candidates = [exact, target]

    assert export.pick([str(other)[:8]], candidates) == [exact]
    assert export.pick([str(other)[:9]], candidates) == [target]
    assert export.pick([str(other)], candidates) == [target]


def test_an_ambiguous_prefix_is_refused(store: Store, capsys: pytest.CaptureFixture[str]) -> None:
    ids = [_sid(item) for item in store.all_ids]
    shared = next(
        (a[:n] for n in range(1, 9) for a in ids if sum(b.startswith(a[:n]) for b in ids) > 1),
        None,
    )
    assert shared is not None  # 21 hex ids always share a first character or more

    assert export.main(["--pick", shared]) == 2

    captured = capsys.readouterr()
    assert "Offers: type more of it" in captured.err
    assert len(captured.err.strip().splitlines()) == 1
    assert not store.corpus.exists()


def test_an_unknown_id_is_refused(store: Store, capsys: pytest.CaptureFixture[str]) -> None:
    assert export.main(["--pick", "zzzz"]) == 2

    assert "no Offer has the id 'zzzz'" in capsys.readouterr().err


@pytest.mark.parametrize("which", ["german", "spanish", "rejected", "short", "unscored", "found"])
def test_an_ineligible_pick_is_refused(
    store: Store, which: str, capsys: pytest.CaptureFixture[str]
) -> None:
    offer_id = getattr(store, which)

    assert export.main(["--pick", _sid(offer_id)]) == 2

    captured = capsys.readouterr()
    assert f"offer {_sid(offer_id)} is not eligible" in captured.err
    assert not store.corpus.exists()
    _no_text(captured)


def test_pick_takes_stale_and_unscored_text_offers_without_keywords(
    store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    picked = [_sid(store.stale), _sid(store.driven_old)]

    assert export.main(["--pick", *picked]) == 0

    files = _written(store)
    assert "keywords" not in files[_sid(store.stale)]
    assert "keywords" not in files[_sid(store.driven_old)]
    assert files[_sid(store.driven_old)]["description"] == POSTING_TEXT
    out = capsys.readouterr().out
    assert f"wrote {_sid(store.stale)}.json without keywords (stale)" in out
    # its Score predates the posting read: stale too, since QF-2 compares the text it judged
    assert f"wrote {_sid(store.driven_old)}.json without keywords (stale, unscored-text)" in out


def test_the_confirmed_posting_is_written_and_a_proposal_only_on_request(
    store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    assert export.main(["--pick", _sid(store.driven)]) == 0
    assert export.main(["--pick", _sid(store.found), "--include-proposals"]) == 0

    files = _written(store)
    assert files[_sid(store.driven)]["description"] == POSTING_TEXT
    assert files[_sid(store.driven)]["keywords"] == [KEYWORD_MARKER, "RAG"]
    assert files[_sid(store.found)]["description"] == POSTING_TEXT
    assert "keywords" not in files[_sid(store.found)]
    _no_text(capsys.readouterr())


def test_two_offers_sharing_a_short_id_get_long_names(tmp_path: Path) -> None:
    first = _item(title="First")
    second = _item(title="Second")

    written, notes = export.write_corpus([first, second], tmp_path)

    assert (written, notes) == (2, [])
    names = sorted(path.stem for path in tmp_path.glob("*.json"))
    assert names == sorted(export.long_id(item.offer_id) for item in (first, second))


# --------------------------------------------------------------------------- files


def test_the_files_are_lf_utf8_json_with_non_ascii_kept(store: Store) -> None:
    assert export.main(["--pick", _sid(store.eligible[0])]) == 0

    raw = (store.corpus / f"{_sid(store.eligible[0])}.json").read_bytes()
    assert b"\r\n" not in raw and raw.endswith(b"}\n")
    assert raw.startswith(b'{\n  "title"')
    assert FRENCH_TITLE.encode("utf-8") in raw
    assert "données".encode() in raw and b"\\u" not in raw


def test_an_existing_file_is_never_overwritten(
    store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    store.corpus.mkdir(parents=True, exist_ok=True)
    path = store.corpus / f"{_sid(store.eligible[0])}.json"
    path.write_text("edited by hand\n", encoding="utf-8", newline="\n")

    assert export.main(["--pick", _sid(store.eligible[0]), _sid(store.eligible[1])]) == 0

    out = capsys.readouterr().out
    assert path.read_text(encoding="utf-8") == "edited by hand\n"
    assert f"skipped {_sid(store.eligible[0])}: {path.name} exists" in out
    assert f"skipped in the count: {path.name} is not a valid corpus offer" in out
    assert "wrote 1 file(s)" in out and "now holds 1 offer(s)" in out


def test_an_invalid_entry_is_skipped_in_the_count(
    store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    store.corpus.mkdir(parents=True)
    (store.corpus / "broken.json").write_text('{"title": ""}\n', encoding="utf-8")

    assert export.main(["--top", "2"]) == 0

    out = capsys.readouterr().out
    assert "skipped in the count: broken.json is not a valid corpus offer" in out
    assert out.splitlines()[-1].endswith(
        "the corpus now holds 2 offer(s). The harness needs at least 10 offers"
    )


def test_a_same_content_file_under_another_name_is_not_written_twice(
    store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    assert export.main(["--pick", _sid(store.eligible[0])]) == 0
    original = store.corpus / f"{_sid(store.eligible[0])}.json"
    original.rename(store.corpus / "renamed.json")
    capsys.readouterr()

    assert export.main(["--pick", _sid(store.eligible[0])]) == 0

    assert "renamed.json already holds the same content" in capsys.readouterr().out
    assert not original.exists()


def test_a_write_never_replaces_a_file_and_leaves_no_temp_file(tmp_path: Path) -> None:
    target = tmp_path / "a.json"
    target.write_bytes(b"first\n")

    assert export._write_new(target, b"second\n") is False
    assert export._write_new(tmp_path / "b.json", b"new\n") is True

    assert target.read_bytes() == b"first\n"
    assert (tmp_path / "b.json").read_bytes() == b"new\n"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["a.json", "b.json"]


def test_a_failed_write_is_one_note(
    store: Store, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(path: Path, raw: bytes) -> bool:
        raise PermissionError(13, "denied")

    monkeypatch.setattr(export, "_write_new", refuse)

    assert export.main(["--pick", _sid(store.eligible[0])]) == 0

    out = capsys.readouterr().out
    assert "could not be written (PermissionError)" in out
    assert "wrote 0 file(s)" in out


def test_an_out_directory_that_cannot_be_created_is_refused(
    store: Store, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    blocker = tmp_path / "a-file"
    blocker.write_text("x", encoding="utf-8")

    assert export.main(["--top", "1", "--out", str(blocker / "corpus")]) == 2

    err = capsys.readouterr().err
    assert "could not be created" in err and len(err.strip().splitlines()) == 1


def test_an_out_directory_inside_the_repository_is_refused(
    store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    target = REPO / "eval" / "corpus-export-test"

    assert export.main(["--top", "3", "--out", str(target)]) == 2

    assert "inside a git working tree" in capsys.readouterr().err
    assert not target.exists()


def test_an_out_directory_inside_any_git_tree_is_refused(
    store: Store, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "other-repo" / ".git").mkdir(parents=True)
    target = tmp_path / "other-repo" / "deep" / "corpus"

    assert export.main(["--pick", _sid(store.eligible[0]), "--out", str(target)]) == 2

    assert "inside a git working tree" in capsys.readouterr().err
    assert not target.exists()


def test_out_writes_elsewhere(store: Store, tmp_path: Path) -> None:
    assert export.main(["--top", "2", "--out", str(tmp_path / "corpus")]) == 0

    assert len(list((tmp_path / "corpus").glob("*.json"))) == 2
    assert not store.corpus.exists()


# --------------------------------------------------------------------------- store and key


def test_a_missing_store_is_a_usage_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PROPULSE_HOST_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PROPULSE_DB_KEY", secrets.token_hex(32))

    assert export.main([]) == 2

    assert "no store at" in capsys.readouterr().err


def test_a_wrong_key_is_a_usage_error(
    store: Store, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PROPULSE_DB_KEY", secrets.token_hex(32))

    assert export.main([]) == 2

    err = capsys.readouterr().err
    assert err.startswith("export: the store could not be read (")
    assert len(err.strip().splitlines()) == 1


def test_a_malformed_key_is_named_without_its_value(
    store: Store, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PROPULSE_DB_KEY", "not-a-key")

    assert export.main([]) == 2

    err = capsys.readouterr().err
    assert "PROPULSE_DB_KEY is not 64 hexadecimal characters" in err
    assert "not-a-key" not in err


def test_another_invalid_setting_is_named_by_field_only() -> None:
    class Probe(BaseModel):
        ollama_base_url: int

    with pytest.raises(ValidationError) as caught:
        Probe.model_validate({"ollama_base_url": "secret-value"})

    message = export.settings_problem(caught.value)
    assert message == "invalid setting(s): PROPULSE_OLLAMA_BASE_URL"
    assert "DB_KEY" not in message and "secret-value" not in message


@pytest.fixture
def memory_keyring(monkeypatch: pytest.MonkeyPatch) -> MemoryKeyring:
    backend = MemoryKeyring()
    name = f"{type(backend).__module__}.{type(backend).__qualname__}"
    monkeypatch.setattr(keys, "SAFE_BACKENDS", keys.SAFE_BACKENDS | {name})
    monkeypatch.setattr(keyring, "get_keyring", lambda: backend)
    return backend


def test_the_key_comes_from_the_keychain_without_the_variable(
    built: tuple[Store, str],
    memory_keyring: MemoryKeyring,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source, key = built
    memory_keyring.items[(keys.SERVICE, keys.DB_KEY_ACCOUNT)] = key
    monkeypatch.delenv("PROPULSE_DB_KEY", raising=False)
    monkeypatch.setenv("PROPULSE_HOST_DATA_DIR", str(source.data_dir))

    assert export.main([]) == 0

    assert "21 offer(s)" in capsys.readouterr().out
    assert memory_keyring.writes == 0


def test_an_empty_keychain_is_a_usage_error(
    built: tuple[Store, str],
    memory_keyring: MemoryKeyring,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("PROPULSE_DB_KEY", raising=False)
    monkeypatch.setenv("PROPULSE_HOST_DATA_DIR", str(built[0].data_dir))

    assert export.main([]) == 2

    err = capsys.readouterr().err
    assert err.startswith("export: no database key: the keychain has no propulse/db-key item")
    assert len(err.strip().splitlines()) == 1
    assert memory_keyring.writes == 0


def _side_files(db: Path) -> dict[str, bytes | None]:
    return {
        suffix: (path.read_bytes() if path.exists() else None)
        for suffix in ("", "-wal", "-shm")
        if (path := db.with_name(db.name + suffix)) is not None
    }


def test_the_store_is_never_written(store: Store) -> None:
    db = store.data_dir / "propulse.db"
    before = _side_files(db)

    assert export.main(["--top", "4"]) == 0

    assert _side_files(db) == before


# --------------------------------------------------------------------------- units


def test_the_end_line_reminds_the_minimum() -> None:
    assert export.end_line(1, 9, Path("c")).endswith("The harness needs at least 10 offers")
    assert "needs" not in export.end_line(1, 10, Path("c"))


def test_keywords_are_left_out_without_a_score() -> None:
    item = _item(score=None, keywords=None)

    assert "keywords" not in export.corpus_payload(item)
    assert DESCRIPTION_MARKER not in repr(item)

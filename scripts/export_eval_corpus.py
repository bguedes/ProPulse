"""Export Offers from my own store as evaluation corpus files (quick spec, 2026-10-04).

The evaluation (story 4.7, ``scripts/eval_ensemble.py``) reads at least 10 real Offers from
``<host data dir>/eval/corpus/*.json``. This script writes them from the store instead of
pasting them by hand. It opens the store read-only, with the key the harness uses
(``PROPULSE_DB_KEY``, else the keychain). It never migrates and never writes to the store, and it
calls no model and fetches nothing. Stop ProPulse first, so the read is consistent.

- ``--list`` (the default): one line per Offer, best Score first. Each line shows the short id,
  the latest Score, the target language, the description source, the description length, the
  number, the title and the company. It also says why an Offer cannot be written, or why
  ``--top`` leaves it out.
- ``--pick <id> [<id> ...]``: writes those Offers. An id is the full Offer id, the short id (8
  characters), the long id (12 characters, used as a file name when two short ids collide), a
  prefix of the long id, or a prefix of the full id of at least 9 characters. An exact id wins
  over a prefix.
- ``--top N``: writes the N highest-scored Offers ``--top`` may take, skipping those the corpus
  already holds.
- ``--include-proposals``: use the text of a posting found on the employer's site that Bruno has
  not yet confirmed (story 8.4b). It is labelled ``proposal``.

Description sources: ``posting`` (the confirmed posting from the employer's site), ``digest``
(the Offer's own stored text), ``proposal`` (only with ``--include-proposals``), ``none``.

An Offer can be written when it is scored, its Application is not ``rejected``, every language
its Score requires (the language it is written in included) is a working language and English or
French, and its description holds at least 400 characters. ``--pick`` refuses any other Offer.
``--top`` also leaves out two kinds of Offer, which ``--pick`` still takes, without keywords:

- ``stale``: the Score used an older criteria or CV version;
- ``unscored-text``: the text written is not the text the Score read (a proposal, or a
  confirmed posting scored before it was confirmed).

The store records no "dismissed" state, so none is checked.

Each file holds the ``title``, ``company``, ``description``, ``target_language`` and
``keywords`` (the latest Score's ``matched``), validated against the harness's own corpus model,
and is written atomically. An existing file is never overwritten, a file whose content another
corpus file already holds is not written, and no file is written inside a git working tree.

The console shows ids, numbers, titles and companies only: never a description or a keyword.

Usage::

    uv run python scripts/export_eval_corpus.py
    uv run python scripts/export_eval_corpus.py --top 12
    uv run python scripts/export_eval_corpus.py --pick 3fa2 9c01e7d2 --out D:/eval/corpus

Exit codes: 0 done, 2 a usage error (an unknown or ambiguous id, an ineligible pick, nothing
eligible, ``--out`` inside a git working tree or not writable, no store or a store that cannot
be read).
"""

import argparse
import contextlib
import json
import os
import sys
import tempfile
import unicodedata
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal
from uuid import UUID

from pydantic import ValidationError

ROOT: Final = Path(__file__).resolve().parents[1]
SCRIPTS: Final = ROOT / "scripts"
sys.path.insert(0, str(ROOT))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from eval_ensemble import (  # noqa: E402
    CORPUS_GLOB,
    CORPUS_SUBDIR,
    CorpusOffer,
    host_db_key,
)

from propulse.domain.applications import ApplicationStatus  # noqa: E402
from propulse.domain.evaluation import MIN_CORPUS_SIZE  # noqa: E402
from propulse.domain.hashing import short_hash  # noqa: E402
from propulse.domain.offers import Offer, TargetLanguage  # noqa: E402
from propulse.domain.posting_match import (  # noqa: E402
    SNIPPET_ONLY,
    Decision,
    MatchDecision,
    current_proposal,
)
from propulse.domain.postings import ReadStatus, StoredPostingRead  # noqa: E402
from propulse.domain.resolution import ResolutionAttempt  # noqa: E402
from propulse.domain.scoring import OfferScore, blocked_languages, language_name  # noqa: E402

if TYPE_CHECKING:
    from propulse.adapters.store import StoreSessions

type DescriptionSource = Literal["posting", "digest", "proposal", "none"]

POSTING: Final[DescriptionSource] = "posting"
DIGEST: Final[DescriptionSource] = "digest"
PROPOSAL: Final[DescriptionSource] = "proposal"
NO_TEXT: Final[DescriptionSource] = "none"
DRIVEN: Final = "driven"
"""The hydration of an Offer whose found posting Bruno confirmed: its text is that posting's."""
STALE: Final = "stale"
UNSCORED_TEXT: Final = "unscored-text"
MIN_DESCRIPTION: Final = 400
DOCUMENT_LANGUAGES: Final = frozenset({"en", "fr"})
DEFAULT_WORKING_LANGUAGES: Final = ("en", "fr")
"""Bruno's languages, used only when the store holds no criteria yet."""
SHORT_ID_LENGTH: Final = 8
LONG_ID_LENGTH: Final = 12
MIN_FULL_PREFIX: Final = 9
EXIT_OK: Final = 0
EXIT_USAGE: Final = 2
TITLE_WIDTH: Final = 60
TEMP_SUFFIX: Final = ".partial"
ENV_PREFIX: Final = "PROPULSE_"


class UsageError(Exception):
    """A usage error: one plain line, exit 2. It names ids and numbers, never Offer text."""


@dataclass(frozen=True, slots=True)
class Candidate:
    """One stored Offer as the export sees it.

    Attributes:
        offer_id: The Offer's id.
        short_id: The first 8 characters of the hash of its id.
        display_no: The Offer's number.
        title: Its title.
        company: Its company.
        score: Its latest Score; ``None`` when unscored.
        target_language: The latest Score's target language; ``None`` when unscored.
        source: Where the description comes from.
        description: The description written to the corpus file; never printed.
        keywords: The latest Score's ``matched``; ``None`` when unscored or flagged. Never
            printed.
        excluded: Why the Offer cannot be written at all; ``None`` when it can.
        flags: Why ``--top`` leaves it out (``stale``, ``unscored-text``); ``--pick`` takes it.
    """

    offer_id: UUID
    short_id: str
    display_no: int
    title: str
    company: str
    score: int | None
    target_language: TargetLanguage | None
    source: DescriptionSource
    description: str = field(repr=False)
    keywords: tuple[str, ...] | None = field(repr=False)
    excluded: str | None
    flags: tuple[str, ...] = ()

    @property
    def pickable(self) -> bool:
        """Whether ``--pick`` may write the Offer."""
        return self.excluded is None

    @property
    def for_top(self) -> bool:
        """Whether ``--top`` may write the Offer."""
        return self.excluded is None and not self.flags


def short_id(offer_id: UUID) -> str:
    """The short id of ``offer_id``: stable, and unlike a UUIDv7 prefix, not time-ordered."""
    return short_hash(str(offer_id))[:SHORT_ID_LENGTH]


def long_id(offer_id: UUID) -> str:
    """The long id of ``offer_id``: the short id, continued to 12 characters."""
    return short_hash(str(offer_id))[:LONG_ID_LENGTH]


def describe(
    offer: Offer, proposal: str | None, *, include_proposals: bool
) -> tuple[DescriptionSource, str]:
    """The description written for ``offer`` and where it comes from.

    Args:
        offer: The stored Offer.
        proposal: The text of the posting found on the employer's site and not yet confirmed.
        include_proposals: Whether that text may be used.
    """
    own = offer.description or ""
    if offer.hydration == DRIVEN and own.strip():  # the confirmed posting's text
        return POSTING, own
    if include_proposals and proposal is not None and proposal.strip():
        return PROPOSAL, proposal
    for text in (own, offer.snippet):
        if text.strip():
            return DIGEST, text
    return NO_TEXT, ""


def exclusion(
    source: DescriptionSource,
    description: str,
    score: OfferScore | None,
    working_languages: Collection[str],
    status: ApplicationStatus | None,
) -> str | None:
    """Why an Offer cannot be written, or ``None``; the reason names no Offer text.

    The Score's required languages include the language the Offer is written in, so an Offer
    written in a language other than English or French is refused too.
    """
    if status is ApplicationStatus.REJECTED:
        return "rejected"
    if score is None:
        return "unscored"
    allowed = DOCUMENT_LANGUAGES.intersection(working_languages)
    blocked = blocked_languages(score.required_languages, allowed)
    if blocked:
        return "requires " + ", ".join(language_name(code) for code in blocked)
    if source == NO_TEXT:
        return "no description"
    if len(description.strip()) < MIN_DESCRIPTION:
        return f"description under {MIN_DESCRIPTION} characters"
    return None


def text_was_scored(source: DescriptionSource, score: OfferScore, confirmed_at: str | None) -> bool:
    """Whether the Score read the text written.

    A proposal was never scored (the Score read the snippet). A confirmed posting was scored
    only if the Score is newer than the confirmation. The Offer's own text is what it was scored
    on.
    """
    if source == PROPOSAL:
        return False
    if source == POSTING and confirmed_at is not None:
        return score.created_at > confirmed_at
    return True


@dataclass(frozen=True, slots=True)
class Facts:
    """What the store says about one Offer besides the Offer itself."""

    score: OfferScore | None
    proposal: str | None
    confirmed_at: str | None
    stale: bool
    status: ApplicationStatus | None


def candidate(
    offer: Offer,
    facts: Facts,
    *,
    working_languages: Collection[str],
    include_proposals: bool,
) -> Candidate:
    """The export's view of ``offer``."""
    score = facts.score
    source, text = describe(offer, facts.proposal, include_proposals=include_proposals)
    flags: list[str] = []
    if score is not None:
        if facts.stale:
            flags.append(STALE)
        if not text_was_scored(source, score, facts.confirmed_at):
            flags.append(UNSCORED_TEXT)
    return Candidate(
        offer_id=offer.id,
        short_id=short_id(offer.id),
        display_no=offer.display_no,
        title=offer.title,
        company=offer.company,
        score=None if score is None else score.score,
        target_language=None if score is None else score.target_language,
        source=source,
        description=text,
        keywords=None if score is None or flags else score.matched,
        excluded=exclusion(source, text, score, working_languages, facts.status),
        flags=tuple(flags),
    )


def ranked(candidates: Iterable[Candidate]) -> list[Candidate]:
    """Best Score first, unscored last; ties keep the newest number first."""
    return sorted(
        candidates,
        key=lambda item: (item.score is None, -(item.score or 0), -item.display_no),
    )


# --------------------------------------------------------------------------- reading


def _ok_by_rank(
    reads: Iterable[StoredPostingRead], attempt: ResolutionAttempt
) -> dict[int, StoredPostingRead]:
    """The latest ``ok`` read of each candidate of ``attempt``, by rank (reads oldest first)."""
    return {
        read.rank: read
        for read in reads
        if read.run_key == attempt.run_key and read.read.status is ReadStatus.OK
    }


def proposals(sessions: "StoreSessions", offers: Sequence[Offer]) -> Mapping[UUID, str]:
    """The text of each found and not yet confirmed posting, by Offer id (story 8.4b).

    Raises:
        StoreError: The store could not be read.
    """
    from propulse.adapters.store import StorePostingMatches, StorePostingReads, StoreResolutions

    thin = {offer.id: offer for offer in offers if offer.hydration == SNIPPET_ONLY}
    if not thin:
        return {}
    attempts = StoreResolutions(sessions).latest_for_offers(tuple(thin))
    if not attempts:
        return {}
    decided = StorePostingMatches(sessions).for_offers(tuple(attempts))
    reads: dict[UUID, list[StoredPostingRead]] = {}
    for read in StorePostingReads(sessions).ok_for_offers(tuple(attempts)):
        reads.setdefault(read.offer_id, []).append(read)
    found: dict[UUID, str] = {}
    for offer_id, attempt in attempts.items():
        proposal = current_proposal(
            thin[offer_id],
            attempt,
            decided.get(offer_id, ()),
            _ok_by_rank(reads.get(offer_id, ()), attempt),
        )
        if proposal is not None and proposal.read.read.description:
            found[offer_id] = proposal.read.read.description
    return found


def confirmations(sessions: "StoreSessions", offers: Sequence[Offer]) -> Mapping[UUID, str]:
    """When each confirmed Offer's posting was last confirmed, by Offer id.

    Raises:
        StoreError: The store could not be read.
    """
    from propulse.adapters.store import StorePostingMatches

    driven = tuple(offer.id for offer in offers if offer.hydration == DRIVEN)
    if not driven:
        return {}
    decided: Mapping[UUID, tuple[MatchDecision, ...]]
    decided = StorePostingMatches(sessions).for_offers(driven)
    return {
        offer_id: max(item.decided_at for item in confirmed)
        for offer_id, items in decided.items()
        if (confirmed := [item for item in items if item.decision is Decision.CONFIRMED])
    }


def read_candidates(sessions: "StoreSessions", *, include_proposals: bool) -> list[Candidate]:
    """Every stored Offer as a candidate, ranked; reads only.

    Raises:
        StoreError: The store could not be read.
    """
    from propulse.adapters.store import (
        StoreApplications,
        StoreCriteria,
        StoreOffers,
        StoreScores,
    )

    offers = StoreOffers(sessions).list()
    store_scores = StoreScores(sessions)
    scores = store_scores.current(offer.id for offer in offers)
    stale = frozenset(store_scores.stale_or_unscored())
    criteria = StoreCriteria(sessions).current()
    working = DEFAULT_WORKING_LANGUAGES if criteria is None else criteria.criteria.working_languages
    found = proposals(sessions, offers)
    confirmed = confirmations(sessions, offers)
    applications = StoreApplications(sessions)
    items: list[Candidate] = []
    for offer in offers:
        application = applications.for_offer(offer.id)
        facts = Facts(
            score=scores.get(offer.id),
            proposal=found.get(offer.id),
            confirmed_at=confirmed.get(offer.id),
            stale=offer.id in stale,
            status=None if application is None else application.status,
        )
        items.append(
            candidate(offer, facts, working_languages=working, include_proposals=include_proposals)
        )
    return ranked(items)


# --------------------------------------------------------------------------- choosing


def _matches(token: str, candidates: Sequence[Candidate]) -> dict[UUID, Candidate]:
    """The Offers ``token`` names: exact ids first, else prefixes."""
    wanted = token.strip().lower()
    if not wanted:
        return {}
    exact = {
        item.offer_id: item
        for item in candidates
        if wanted in (item.short_id, long_id(item.offer_id), str(item.offer_id))
    }
    if exact:
        return exact
    return {
        item.offer_id: item
        for item in candidates
        if long_id(item.offer_id).startswith(wanted)
        or (len(wanted) >= MIN_FULL_PREFIX and str(item.offer_id).startswith(wanted))
    }


def pick(tokens: Sequence[str], candidates: Sequence[Candidate]) -> list[Candidate]:
    """The Offers ``tokens`` name, in order, each once.

    Raises:
        UsageError: A token names no Offer or several, or an Offer that cannot be written.
    """
    chosen: dict[UUID, Candidate] = {}
    for token in tokens:
        matches = _matches(token, candidates)
        if not matches:
            raise UsageError(f"no Offer has the id {token!r}: see the list (--list)")
        if len(matches) > 1:
            raise UsageError(f"the id {token!r} matches {len(matches)} Offers: type more of it")
        (item,) = matches.values()
        if not item.pickable:
            raise UsageError(f"offer {item.short_id} is not eligible: {item.excluded}")
        chosen.setdefault(item.offer_id, item)
    return list(chosen.values())


def top(count: int, candidates: Sequence[Candidate], directory: Path) -> list[Candidate]:
    """The ``count`` highest-scored Offers ``--top`` may take that the corpus does not hold.

    An Offer is held when a file carries its short or long id, or the same content.

    Raises:
        UsageError: No Offer is eligible for ``--top``.
    """
    eligible = [item for item in ranked(candidates) if item.for_top]
    if not eligible:
        raise UsageError("nothing eligible: see the list (--list) for the reasons")
    names = {path.stem for path in _corpus_files(directory)} if directory.is_dir() else set()
    held = _held_contents(directory) if directory.is_dir() else {}
    chosen: list[Candidate] = []
    for item in eligible:
        if len(chosen) == count:
            break
        if names & {item.short_id, long_id(item.offer_id)}:
            continue
        try:
            raw = corpus_bytes(corpus_payload(item))
        except ValidationError:
            continue
        if _content_id(raw) not in held:
            chosen.append(item)
    return chosen


# --------------------------------------------------------------------------- writing


def corpus_payload(item: Candidate) -> dict[str, object]:
    """The corpus file's content, validated against the harness's corpus model.

    Raises:
        ValidationError: The content is not a valid corpus Offer.
    """
    payload: dict[str, object] = {
        "title": item.title,
        "company": item.company,
        "description": item.description,
        "target_language": item.target_language,
    }
    if item.keywords is not None:
        payload["keywords"] = list(item.keywords)
    CorpusOffer.model_validate(payload)
    return payload


def corpus_bytes(payload: Mapping[str, object]) -> bytes:
    """Indented UTF-8 JSON, non-ASCII kept, LF line endings."""
    return (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _content_id(raw: bytes) -> str:
    """The id the harness gives a corpus file: the short hash of its LF content."""
    return short_hash(raw.replace(b"\r\n", b"\n"))


def _corpus_files(directory: Path) -> list[Path]:
    return sorted(path for path in directory.glob(CORPUS_GLOB) if path.is_file())


def _held_contents(directory: Path) -> dict[str, str]:
    """Each readable corpus file's content id, to its name."""
    held: dict[str, str] = {}
    for path in _corpus_files(directory):
        try:
            held.setdefault(_content_id(path.read_bytes()), path.name)
        except OSError:  # named by corpus_status, which reads every file again
            continue
    return held


def inside_git_tree(path: Path) -> bool:
    """Whether ``path`` lies in a git working tree (this repository or any other)."""
    resolved = path.resolve()
    return any((folder / ".git").exists() for folder in (resolved, *resolved.parents))


def file_names(items: Sequence[Candidate]) -> dict[UUID, str]:
    """Each item's file stem: its short id, or its long id when another item shares it."""
    counts: dict[str, int] = {}
    for item in items:
        counts[item.short_id] = counts.get(item.short_id, 0) + 1
    return {
        item.offer_id: item.short_id if counts[item.short_id] == 1 else long_id(item.offer_id)
        for item in items
    }


def _write_new(path: Path, raw: bytes) -> bool:
    """Write ``raw`` to ``path`` atomically, only if ``path`` is absent.

    Returns:
        Whether it was written; ``False`` when ``path`` already exists.

    Raises:
        OSError: The file could not be written.
    """
    handle, temp_name = tempfile.mkstemp(dir=path.parent, prefix=".", suffix=TEMP_SUFFIX)
    temp = Path(temp_name)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(raw)
        try:
            os.link(temp, path)  # fails if path exists: never overwrites
        except FileExistsError:
            return False
        except OSError:  # no hard links on this volume
            if path.exists():
                return False
            os.replace(temp, path)
        return True
    finally:
        with contextlib.suppress(FileNotFoundError):
            temp.unlink()


def write_corpus(items: Sequence[Candidate], directory: Path) -> tuple[int, list[str]]:
    """Write each item as ``<file id>.json`` in ``directory``; never overwrite.

    Returns:
        How many files were written, and one line per file skipped or noted (ids only).

    Raises:
        UsageError: ``directory`` cannot be created.
    """
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as err:
        raise UsageError(f"{directory} could not be created ({type(err).__name__})") from None
    held = _held_contents(directory)
    names = file_names(items)
    written, notes = 0, []
    for item in items:
        path = directory / f"{names[item.offer_id]}.json"
        try:
            raw = corpus_bytes(corpus_payload(item))
        except ValidationError as err:  # named by field only: the values are Offer text
            fields = sorted({".".join(str(p) for p in error["loc"]) for error in err.errors()})
            notes.append(f"skipped {item.short_id}: not a valid corpus offer ({', '.join(fields)})")
            continue
        twin = held.get(_content_id(raw))
        if twin is not None and twin != path.name:
            notes.append(f"skipped {item.short_id}: {twin} already holds the same content")
            continue
        try:
            done = not path.exists() and _write_new(path, raw)
        except OSError as err:
            notes.append(
                f"skipped {item.short_id}: {path.name} could not be written ({type(err).__name__})"
            )
            continue
        if not done:
            notes.append(
                f"skipped {item.short_id}: {path.name} exists (an edited corpus file is a "
                "different Offer, so it is never overwritten)"
            )
            continue
        held[_content_id(raw)] = path.name
        written += 1
        if item.flags:
            notes.append(f"wrote {path.name} without keywords ({', '.join(item.flags)})")
    return written, notes


def corpus_status(directory: Path) -> tuple[int, list[str]]:
    """How many corpus files the harness's corpus model accepts, and one line per other file."""
    valid, notes = 0, []
    for path in _corpus_files(directory):
        try:
            CorpusOffer.model_validate_json(path.read_bytes())
        except OSError as err:
            notes.append(f"skipped in the count: {path.name} cannot be read ({type(err).__name__})")
            continue
        except ValidationError:
            notes.append(
                f"skipped in the count: {path.name} is not a valid corpus offer; the harness "
                "refuses the corpus until it is fixed or removed"
            )
            continue
        valid += 1
    return valid, notes


# --------------------------------------------------------------------------- console


def plain(text: str) -> str:
    """``text`` on one line: control characters and runs of whitespace become one space."""
    visible = "".join(" " if unicodedata.category(ch).startswith("C") else ch for ch in text)
    return " ".join(visible.split())


def list_line(item: Candidate) -> str:
    """One Offer: ids, numbers, title and company only."""
    score = "  -" if item.score is None else f"{item.score:>3}"
    language = item.target_language or "--"
    title = plain(item.title)
    title = title if len(title) <= TITLE_WIDTH else title[: TITLE_WIDTH - 3] + "..."
    notes = [] if item.excluded is None else [f"not eligible: {item.excluded}"]
    notes += [f"not for --top: {flag}" for flag in item.flags]
    reason = "".join(f"  [{note}]" for note in notes)
    return (
        f"{item.short_id}  {score}  {language}  {item.source:<8} {len(item.description):>6}  "
        f"#{item.display_no} {title} @ {plain(item.company)}{reason}"
    )


def end_line(written: int, total: int, directory: Path) -> str:
    """How many files were written and how many valid offers the corpus holds now."""
    line = f"wrote {written} file(s) to {directory}; the corpus now holds {total} offer(s)"
    if total < MIN_CORPUS_SIZE:
        line += f". The harness needs at least {MIN_CORPUS_SIZE} offers"
    return line


def _say(line: str) -> None:
    print(line)  # noqa: T201 - a CLI's output


def _refuse(message: str) -> int:
    print(f"export: {message}", file=sys.stderr)  # noqa: T201 - a CLI's output
    return EXIT_USAGE


def _positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return number


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--list", action="store_true", help="list the Offers (the default)")
    mode.add_argument("--pick", nargs="+", metavar="ID", help="write these Offers")
    mode.add_argument("--top", type=_positive, metavar="N", help="write the N best eligible")
    parser.add_argument("--out", type=Path, help="the corpus directory (default: the harness's)")
    parser.add_argument(
        "--include-proposals",
        action="store_true",
        help="use found postings not yet confirmed (labelled 'proposal')",
    )
    return parser


def settings_problem(err: ValidationError) -> str:
    """The failing settings, by environment variable name; never their values."""
    fields = sorted({str(item["loc"][0]) for item in err.errors() if item["loc"]})
    if fields == ["db_key"]:
        return "PROPULSE_DB_KEY is not 64 hexadecimal characters"
    names = ", ".join(f"{ENV_PREFIX}{name.upper()}" for name in fields) or "the settings"
    return f"invalid setting(s): {names}"


def _key() -> str:
    """The database key, from the environment or the keychain.

    Raises:
        UsageError: A setting is invalid, or the keychain refuses.
    """
    from propulse.config.settings import Settings

    try:
        return host_db_key(Settings())
    except ValidationError as err:  # never echo the values
        raise UsageError(settings_problem(err)) from None
    except SystemExit as err:  # the keychain's refusal, as the harness words it
        raise UsageError(f"no database key: {err.code}") from None


def _load(data_dir: Path, *, include_proposals: bool) -> list[Candidate]:
    """The candidates of the store in ``data_dir``, opened read-only.

    Raises:
        UsageError: No store, no key, or a store that cannot be read.
    """
    from propulse.adapters.store import StoreSessions, build_engine
    from propulse.config.settings import DB_FILE_NAME
    from propulse.ports.errors import StoreError

    db_path = data_dir / DB_FILE_NAME
    if not db_path.is_file():  # checked before the keychain is read
        raise UsageError(f"no store at {db_path}: start ProPulse once first")
    key = _key()
    try:
        engine = build_engine(db_path, key, read_only=True)
    except StoreError as err:
        raise UsageError(f"the store could not be opened ({type(err).__name__})") from None
    try:
        return read_candidates(StoreSessions(engine), include_proposals=include_proposals)
    except StoreError as err:
        raise UsageError(f"the store could not be read ({type(err).__name__})") from None
    finally:
        engine.dispose()


def _write(args: argparse.Namespace, candidates: Sequence[Candidate], out: Path) -> None:
    """Choose, write and report.

    Raises:
        UsageError: A pick is refused, nothing is eligible, or ``out`` cannot be created.
    """
    if args.pick is not None:
        chosen = pick(args.pick, candidates)
    else:
        chosen = top(args.top, candidates, out)
    written, notes = write_corpus(chosen, out)
    if args.top is not None and len(chosen) < args.top:
        notes.append(f"only {len(chosen)} eligible offer(s) to add (asked for {args.top})")
    valid, invalid = corpus_status(out)
    for note in [*notes, *invalid]:
        _say(note)
    _say(end_line(written, valid, out))


def main(argv: Sequence[str] | None = None) -> int:
    """List the store's Offers, or write the chosen ones as corpus files."""
    from companion.launcher import resolve_host_data_dir

    args = _parser().parse_args(argv)
    data_dir = resolve_host_data_dir(os.environ)
    out: Path = args.out or data_dir / CORPUS_SUBDIR
    writing = args.pick is not None or args.top is not None
    try:
        if writing and inside_git_tree(out):
            raise UsageError(f"{out} is inside a git working tree: the corpus never goes there")
        candidates = _load(data_dir, include_proposals=args.include_proposals)
        if writing:
            _write(args, candidates, out)
            return EXIT_OK
    except UsageError as err:
        return _refuse(str(err))
    for item in candidates:
        _say(list_line(item))
    top_count = sum(item.for_top for item in candidates)
    pick_count = sum(item.pickable for item in candidates)
    _say(f"{len(candidates)} offer(s): {top_count} for --top, {pick_count} for --pick")
    return EXIT_OK


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):  # a title the console cannot encode stays printable
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    raise SystemExit(main())

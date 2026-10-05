"""Scoring (FR-2, AD-8, AD-17, AD-31): Bruno's criteria, the Scorer's schema and its fixed rules.

The Scorer model reads an Offer, Bruno's stated :class:`Criteria` and his CV profile, and
answers a :class:`ScorerOutput`. The rules here are then applied to it, deterministically:

- an Offer requiring a language outside Bruno's working languages is capped at
  :data:`LANGUAGE_CAP`, and its rationale names the language;
- ``target_language`` is ``fr`` for an Offer written in French, ``en`` otherwise;
- the band is ``high`` from 85, ``mid`` from 70, ``low`` below;
- an Offer is aging more than 7 days after it was first seen.

Criteria are stated by Bruno, never inferred from the CV or the network. The run key follows
AD-8: ``short_hash("score" | offer_id | input_hash | config_version)``.
"""

import json
import re
from collections.abc import Collection, Iterable, Sequence
from datetime import datetime, timedelta
from typing import Annotated, Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from propulse.domain.hashing import short_hash
from propulse.domain.offers import Offer, OfferDTO, Paused, ScoreBand, TargetLanguage
from propulse.domain.run_keys import config_version as config_version
from propulse.domain.run_keys import forced_run_key as forced_run_key
from propulse.domain.run_keys import stage_run_key
from propulse.domain.scorable import has_insufficient_text, score_matches_text

STAGE: Final = "score"
LANGUAGE_CAP: Final = 69
HIGH_FROM: Final = 85
MID_FROM: Final = 70
AGING_AFTER: Final = timedelta(days=7)
MINUTE: Final = timedelta(minutes=1)
HOUR: Final = timedelta(hours=1)
DAY: Final = timedelta(days=1)
MAX_RATIONALE: Final = 400
MAX_KEYWORDS: Final = 8
MAX_LIST: Final = 50
MAX_TEXT: Final = 200
DEFAULT_THRESHOLD: Final = 50
MAX_SCORE: Final = 100
LANGUAGE_PATTERN: Final = r"^[a-z]{2}$"
LANGUAGE_NAMES: Final = {
    "ar": "Arabic",
    "cs": "Czech",
    "da": "Danish",
    "de": "German",
    "el": "Greek",
    "en": "English",
    "es": "Spanish",
    "fi": "Finnish",
    "fr": "French",
    "he": "Hebrew",
    "hi": "Hindi",
    "hu": "Hungarian",
    "it": "Italian",
    "ja": "Japanese",
    "ko": "Korean",
    "nl": "Dutch",
    "no": "Norwegian",
    "pl": "Polish",
    "pt": "Portuguese",
    "ro": "Romanian",
    "ru": "Russian",
    "sv": "Swedish",
    "tr": "Turkish",
    "uk": "Ukrainian",
    "zh": "Chinese",
}
"""English names of ISO 639-1 codes, for the rationale; another code is shown upper-cased."""

type LanguageCode = Annotated[str, StringConstraints(pattern=LANGUAGE_PATTERN)]
type Text = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_TEXT)
]
type WorkArrangement = Literal["onsite", "hybrid", "remote"]


def _lowered(value: object) -> object:
    """Lower-case a language code, or each code of a list, before the pattern check."""
    if isinstance(value, str):
        return value.strip().lower()
    if isinstance(value, list | tuple):
        return [item.strip().lower() if isinstance(item, str) else item for item in value]
    return value


def _unique[T](values: Sequence[T]) -> Sequence[T]:
    if len(set(values)) != len(values):
        raise ValueError("must not repeat a value")
    return values


class Criteria(BaseModel):
    """What Bruno is looking for, as he stated it.

    Attributes:
        locations: The places he would work in, for example ``Paris region``.
        work_arrangements: A subset of ``onsite``, ``hybrid`` and ``remote``.
        remote_regions: Where a remote role may be based, for example ``Europe``.
        working_languages: ISO 639-1 codes of the languages he works in, for example
            ``["en", "fr"]``; at least one.
        seniority: The level he targets, for example ``senior``.
        sectors_preferred: Sectors he prefers.
        sectors_avoided: Sectors he avoids.
        must_haves: Skill keywords an Offer should ask for.
        nice_to_haves: Skill keywords that are a plus.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    locations: tuple[Text, ...] = Field(default=(), max_length=MAX_LIST)
    work_arrangements: tuple[WorkArrangement, ...] = Field(default=(), max_length=3)
    remote_regions: tuple[Text, ...] = Field(default=(), max_length=MAX_LIST)
    working_languages: tuple[LanguageCode, ...] = Field(min_length=1, max_length=MAX_LIST)
    seniority: Text
    sectors_preferred: tuple[Text, ...] = Field(default=(), max_length=MAX_LIST)
    sectors_avoided: tuple[Text, ...] = Field(default=(), max_length=MAX_LIST)
    must_haves: tuple[Text, ...] = Field(default=(), max_length=MAX_LIST)
    nice_to_haves: tuple[Text, ...] = Field(default=(), max_length=MAX_LIST)

    @field_validator("working_languages", mode="before")
    @classmethod
    def _lower_languages(cls, value: object) -> object:
        return _lowered(value)

    @field_validator("work_arrangements", "working_languages")
    @classmethod
    def _no_repeats(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(_unique(value))


class CriteriaVersion(BaseModel):
    """One stored version of the criteria.

    Attributes:
        version: 1 for the first, then monotonic.
        created_at: UTC ISO-8601 with a trailing ``Z``.
        criteria: The criteria.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = Field(gt=0)
    created_at: str
    criteria: Criteria


class ScorerOutput(BaseModel):
    """What the Scorer model answers; the rules of this module are applied afterwards."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    score: int = Field(ge=0, le=100, description="Overall fit, 0 to 100.")
    rationale: str = Field(
        max_length=MAX_RATIONALE,
        description="At most 400 characters, in English, naming the main matches and misses.",
    )
    matched: tuple[str, ...] = Field(
        max_length=MAX_KEYWORDS, description="Up to 8 criteria or skills the Offer matches."
    )
    missed: tuple[str, ...] = Field(
        max_length=MAX_KEYWORDS, description="Up to 8 criteria or skills the Offer misses."
    )
    required_languages: tuple[LanguageCode, ...] = Field(
        description="ISO 639-1 codes of the languages the Offer states as mandatory."
    )
    offer_language: LanguageCode = Field(
        description="ISO 639-1 code of the language the Offer is written in."
    )

    @field_validator("required_languages", "offer_language", mode="before")
    @classmethod
    def _lower(cls, value: object) -> object:
        return _lowered(value)


class ScoreInputs(BaseModel):
    """Everything a Score depends on, hashed into the run key (AD-8).

    Attributes:
        offer_id: The Offer.
        title: Its title.
        company: Its company.
        location: Its location, when stated.
        snippet: Its snippet.
        description: Its full text, when known.
        criteria_version: The criteria version scored against.
        cv_version: The CV input version scored against.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    offer_id: UUID
    title: str
    company: str
    location: str | None
    snippet: str
    description: str | None
    criteria_version: int
    cv_version: int

    @classmethod
    def of(cls, offer: Offer, *, criteria_version: int, cv_version: int) -> "ScoreInputs":
        """The inputs of scoring ``offer`` against those versions."""
        return cls(
            offer_id=offer.id,
            title=offer.title,
            company=offer.company,
            location=offer.location,
            snippet=offer.snippet,
            description=offer.description,
            criteria_version=criteria_version,
            cv_version=cv_version,
        )

    def input_hash(self) -> str:
        """The short hash of the canonical JSON (sorted keys, no whitespace)."""
        canonical = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return short_hash(canonical)


class NewOfferScore(BaseModel):
    """One scoring run's result, before the store dates it.

    Attributes:
        run_key: This run's key; unique.
        cache_key: The key of its inputs and configuration: equal to ``run_key`` except for a
            forced re-run of inputs already scored.
        offer_id: The Offer.
        score: The Score, after the rules.
        rationale: The rationale, after the rules.
        matched: What the Offer matches.
        missed: What it misses.
        required_languages: The languages it states as mandatory.
        target_language: ``en`` or ``fr``.
        prompt_version: The short hash of the prompt text.
        criteria_version: The criteria version scored against.
        cv_version: The CV input version scored against.
        text_hash: :func:`propulse.domain.scorable.text_hash` of the Offer's text as scored
            (quick fix QF-2); ``None`` on a row stored before it.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_key: str = Field(pattern=r"^[0-9a-f]{16}$")
    cache_key: str = Field(pattern=r"^[0-9a-f]{16}$")
    offer_id: UUID
    score: int = Field(ge=0, le=100)
    rationale: str
    matched: tuple[str, ...]
    missed: tuple[str, ...]
    required_languages: tuple[str, ...]
    target_language: TargetLanguage
    prompt_version: str
    criteria_version: int
    cv_version: int
    text_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{16}$")


class OfferScore(NewOfferScore):
    """A stored scoring run.

    Attributes:
        created_at: UTC ISO-8601 with a trailing ``Z``.
    """

    created_at: str

    @property
    def band(self) -> ScoreBand:
        """The Score's band."""
        return score_band(self.score)


class Verdict(BaseModel):
    """The model's answer once the rules were applied.

    Attributes:
        score: The Score, capped when a required language is not Bruno's.
        rationale: The rationale, naming each such language.
        target_language: ``fr`` or ``en``.
        required_languages: The languages the Offer requires: those the model named, then the
            language it is written in, which counts as required.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    score: int
    rationale: str
    target_language: TargetLanguage
    required_languages: tuple[str, ...]


def language_name(code: str) -> str:
    """The English name of ``code``, or the code upper-cased when unknown."""
    return LANGUAGE_NAMES.get(code, code.upper())


def blocked_languages(required: Iterable[str], working: Iterable[str]) -> tuple[str, ...]:
    """The required languages Bruno does not work in, in order, without repeats."""
    spoken = set(working)
    seen: list[str] = []
    for code in required:
        if code not in spoken and code not in seen:
            seen.append(code)
    return tuple(seen)


def target_language(offer_language: str) -> TargetLanguage:
    """``fr`` when the Offer is written in French, ``en`` otherwise (AD-31)."""
    return "fr" if offer_language == "fr" else "en"


def score_band(score: int) -> ScoreBand:
    """``high`` at 85 and above, ``mid`` from 70 to 84, ``low`` below 70."""
    if score >= HIGH_FROM:
        return "high"
    if score >= MID_FROM:
        return "mid"
    return "low"


def _elapsed(first_seen_at: str, now: datetime) -> timedelta:
    """The time from ``first_seen_at`` (UTC ISO-8601) to ``now``.

    Raises:
        ValueError: ``first_seen_at`` is not an ISO-8601 time with a zone, or ``now`` is naive.
    """
    seen = datetime.fromisoformat(first_seen_at)
    if seen.tzinfo is None or now.tzinfo is None:
        raise ValueError("both times must carry a time zone")
    return now - seen


def is_aging(first_seen_at: str, now: datetime) -> bool:
    """Whether more than 7 days passed since ``first_seen_at`` (UTC ISO-8601).

    No Application entity exists yet: when Applications land (Epic 4), an Offer with an
    Application is no longer aging, and that clause joins this rule.

    Raises:
        ValueError: ``first_seen_at`` is not an ISO-8601 time with a zone, or ``now`` is naive.
    """
    return _elapsed(first_seen_at, now) > AGING_AFTER


def age_label(first_seen_at: str, now: datetime) -> str:
    """How long ago ``first_seen_at`` was: ``Nm`` under an hour, ``Nh`` under a day, else ``Nd``.

    Each unit is rounded down; a time in the future (clock skew) reads ``0m``.

    Raises:
        ValueError: ``first_seen_at`` is not an ISO-8601 time with a zone, or ``now`` is naive.
    """
    elapsed = max(_elapsed(first_seen_at, now), timedelta(0))
    if elapsed < HOUR:
        return f"{elapsed // MINUTE}m"
    if elapsed < DAY:
        return f"{elapsed // HOUR}h"
    return f"{elapsed // DAY}d"


def _names(rationale: str, name: str) -> bool:
    """Whether ``rationale`` names ``name`` as a whole word (``Germany`` does not name German)."""
    return re.search(rf"\b{re.escape(name)}\b", rationale, re.IGNORECASE) is not None


def requirements(output: ScorerOutput) -> tuple[str, ...]:
    """The required languages, then the Offer's own language, without repeats."""
    return tuple(dict.fromkeys((*output.required_languages, output.offer_language)))


def apply_rules(output: ScorerOutput, criteria: Criteria) -> Verdict:
    """Apply the language cap and choose the target language.

    The language an Offer is written in counts as required. A required language outside
    ``criteria.working_languages`` caps the Score at 69; each such language the rationale does
    not already name as a word is prepended as ``Requires <Language>.``, and the model's part
    is shortened so the whole stays within :data:`MAX_RATIONALE` characters.

    Args:
        output: The model's answer.
        criteria: Bruno's criteria.

    Returns:
        The verdict.
    """
    required = requirements(output)
    blocked = blocked_languages(required, criteria.working_languages)
    score = min(output.score, LANGUAGE_CAP) if blocked else output.score
    prefix = " ".join(
        f"Requires {language_name(code)}."
        for code in blocked
        if not _names(output.rationale, language_name(code))
    )
    if prefix:
        room = MAX_RATIONALE - len(prefix) - 1
        rest = output.rationale.strip()[: max(room, 0)].rstrip()
        rationale = f"{prefix} {rest}".strip()[:MAX_RATIONALE]
    else:
        rationale = output.rationale.strip()
    return Verdict(
        score=score,
        rationale=rationale,
        target_language=target_language(output.offer_language),
        required_languages=required,
    )


def run_key(offer_id: UUID, input_hash: str, config: str) -> str:
    """``short_hash("score" | offer_id | input_hash | config_version)`` (AD-8)."""
    return stage_run_key(STAGE, offer_id, input_hash, config)


def current_score(offer: Offer, score: OfferScore | None) -> OfferScore | None:
    """``score`` when it is current for ``offer``'s text, else ``None``: the one rule (story 9.1).

    An Offer with too little text to score has no current Score, whatever is stored (quick fix
    QF-2), and a Score that judged another text (a guess on the snippet, before a hydration:
    :func:`propulse.domain.scorable.score_matches_text`) is not current either. :func:`describe`
    shows only this Score, the generation readiness reads it from there, and the adapt stage's
    preconditions refuse an Offer without it (``OfferNotScored``), so the button and the server
    never disagree.
    """
    if score is None or has_insufficient_text(offer):
        return None
    return score if score_matches_text(offer, score.text_hash) else None


def describe(
    offer: Offer,
    *,
    now: datetime,
    score: OfferScore | None = None,
    paused: Paused | None = None,
) -> OfferDTO:
    """The DTO of ``offer``, with its current Score when it has one.

    ``paused`` is carried only while the Offer is unscored: a scored Offer is never paused.
    Quick fix QF-2: ``insufficient_text`` is computed here, once. An Offer with too little text
    to score (:func:`propulse.domain.scorable.has_insufficient_text`) is described unscored and
    unpaused whatever is stored: the rule takes precedence over a numeral guessed from a title.
    A Score that judged another text than the Offer's current one (a guess on its snippet,
    before a hydration: :func:`propulse.domain.scorable.score_matches_text`) is not shown
    either. Stored rows are left as they are.
    """
    thin = has_insufficient_text(offer)
    shown = current_score(offer, score)
    scored: dict[str, object] | None
    if shown is None:
        scored = None if paused is None or thin else {"paused": paused}
    else:
        scored = {
            "score": shown.score,
            "score_band": shown.band,
            "rationale": shown.rationale,
            "matched": shown.matched,
            "missed": shown.missed,
            "target_language": shown.target_language,
        }
    return OfferDTO.of(
        offer,
        is_aging=is_aging(offer.first_seen_at, now),
        age_label=age_label(offer.first_seen_at, now),
        scored=scored,
        insufficient_text=thin,
    )


def is_blocked(score: OfferScore | None, working_languages: Collection[str] | None) -> bool:
    """Whether a stored Score requires a language outside the current working languages."""
    if score is None or working_languages is None:
        return False
    return bool(blocked_languages(score.required_languages, working_languages))


def default_queue(
    offers: Sequence[tuple[OfferDTO, OfferScore | None]],
    threshold: int,
    working_languages: Collection[str] | None,
) -> list[OfferDTO]:
    """The default list: unscored Offers, those at or above ``threshold``, and every dream.

    An Offer whose Score requires a language outside the current ``working_languages`` is left
    out whatever its Score. A dream Offer is kept whatever its Score or language, and ranked
    where its Score puts it. An Offer with too little text to score is kept whatever its stored
    Score says (quick fix QF-2): it carries no Score, so it ranks with the unscored. Sorted by
    Score, highest first, unscored last; ties keep the newest number first.

    Args:
        offers: Each Offer's DTO with its current Score, if any.
        threshold: The Score below which an Offer is left out.
        working_languages: The current criteria's languages; ``None`` without criteria.
    """
    kept = [
        dto
        for dto, score in offers
        if dto.is_dream
        or dto.insufficient_text
        or (
            dto.score is None
            or (dto.score >= threshold and not is_blocked(score, working_languages))
        )
    ]
    return rank(kept)


def rank(offers: Sequence[OfferDTO]) -> list[OfferDTO]:
    """Sort by Score, highest first, unscored last, then newest number first."""
    return sorted(
        offers,
        key=lambda offer: (offer.score is None, -(offer.score or 0), -offer.display_no),
    )

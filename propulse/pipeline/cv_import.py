"""The CV import stage: source file to a faithful, structured :class:`CvDraft`.

The local model, through the gateway under role ``CV_IMPORTER``, copies the CV text into a
:class:`CvDocument`. :func:`find_unsupported` then checks every string against the source text;
anything not copied verbatim is fed back once, and a second failure raises
:class:`CvNotFaithful` with the offending strings. The model never rewrites text.

Nothing is persisted here: a draft waits for Bruno's explicit confirmation. The audit entries
carry hashes and counts only, never CV content.
"""

import json
import math
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Final

from pydantic import BaseModel, ConfigDict

from propulse import observability
from propulse.domain.claims import ClaimSet, derive_claims
from propulse.domain.components import Component
from propulse.domain.cv import CvDocument, CvSummary, summarize
from propulse.domain.cv_fidelity import SourceCoverage, find_unsupported, source_coverage
from propulse.domain.hashing import short_hash
from propulse.domain.inputs import NewInputVersion
from propulse.domain.llm import ChatMessage, LlmRole
from propulse.domain.profile import Profile, derive_profile
from propulse.ports.errors import CvNotFaithful, DocumentUnreadable, LlmBudgetSpent
from propulse.ports.inputs import TextExtractor
from propulse.ports.llm import LLMGateway

PROMPT_PATH: Final = Path(__file__).resolve().parent / "prompts" / "cv_import.md"
DRAFTED_EVENT: Final = "cv.import_drafted"
REJECTED_EVENT: Final = "cv.import_rejected"
SOURCE_SEPARATOR: Final = "\x1e"  # ASCII record separator: never inside extracted text
REASK: Final = (
    "These strings are not copied verbatim from the CV text, or a bullet or technology is not "
    "in the part of the CV of the position it is listed under:\n{offending}\n"
    "Answer again with the whole document. Replace each of them with the exact text from the "
    "CV, move it to its own position, or leave it out. Change nothing else."
)
BUDGET_SPENT: Final = (
    "the {budget:g}s budget for {role} was spent: raise timeout_s for {role} in models.toml, "
    "or use a faster model / disable its reasoning mode, then restart ProPulse with "
    "`uv run python -m companion start`"
)
IMPORT_CALLS: Final = 2
"""The most gateway calls one import makes: the first one and the fidelity re-ask."""
_MS_PER_S: Final = 1000


class CvDraft(BaseModel):
    """A faithful import, waiting for confirmation.

    Attributes:
        document: The CV.
        claims: Its claims.
        profile: Its profile.
        source_hash: See :func:`source_hash`.
        voice_samples: The voice sample texts, verbatim.
        coverage: How much of the source text the document accounts for.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    document: CvDocument
    claims: ClaimSet
    profile: Profile
    source_hash: str
    voice_samples: tuple[str, ...] = ()
    coverage: SourceCoverage = SourceCoverage(total_lines=0, unmatched_lines=0, percent=100)

    def summary(self) -> CvSummary:
        """What the import found, for the confirmation step."""
        return summarize(
            self.document,
            claim_count=len(self.claims.claims),
            voice_samples=len(self.voice_samples),
            coverage_percent=self.coverage.percent,
            unmatched_lines=self.coverage.unmatched_lines,
        )

    def as_version(self) -> NewInputVersion:
        """The version to persist once confirmed."""
        return NewInputVersion(
            source_hash=self.source_hash,
            cv_document=self.document,
            claim_set=self.claims,
            profile=self.profile,
            voice_samples=self.voice_samples,
        )


def load_prompt(path: Path = PROMPT_PATH) -> str:
    """Read the versioned prompt file."""
    return path.read_text(encoding="utf-8")


def source_hash(cv_digest: str, voice_samples: Sequence[str]) -> str:
    """The short hash identifying a source: the CV file's byte hash, then each voice text.

    The CV side hashes the file's bytes, so a newer extractor reading the same file never
    creates a new version. The voice side hashes the texts, which are what the version stores,
    so samples carried forward from the current version hash the same as when first read.

    Args:
        cv_digest: The short hash of the CV file's bytes.
        voice_samples: The voice sample texts, in order.

    Returns:
        16 lowercase hexadecimal characters.
    """
    return short_hash(SOURCE_SEPARATOR.join((cv_digest, *voice_samples)))


class CvImportStage:
    """Extracts, converts through the gateway, checks fidelity, and derives claims and profile."""

    def __init__(
        self,
        gateway: LLMGateway,
        extractor: TextExtractor,
        clock: Callable[[], float] = time.monotonic,
        *,
        call_budget_s: float,
        prompt: str | None = None,
    ) -> None:
        """Wire the stage.

        Args:
            gateway: The one door to the models.
            extractor: Reads a document's text.
            clock: A monotonic clock in seconds, for the duration.
            call_budget_s: The budget of each gateway call, in seconds; the composition root
                derives it from the ``CV_IMPORTER`` row.
            prompt: The system prompt; ``pipeline/prompts/cv_import.md`` by default.

        Raises:
            ValueError: ``call_budget_s`` is not a positive finite number.
        """
        if not (math.isfinite(call_budget_s) and call_budget_s > 0):
            raise ValueError("call_budget_s must be a positive finite number of seconds")
        self._call_budget_s = call_budget_s
        self._gateway = gateway
        self._extractor = extractor
        self._clock = clock
        self._prompt = load_prompt() if prompt is None else prompt

    @property
    def call_budget_s(self) -> float:
        """The budget of each gateway call, in seconds."""
        return self._call_budget_s

    @property
    def prompt_version(self) -> str:
        """The short hash of the prompt text."""
        return short_hash(self._prompt)

    def run(
        self,
        source: Path,
        voice: Sequence[Path] = (),
        *,
        source_digest: str | None = None,
        carried_voice: Sequence[str] = (),
    ) -> CvDraft:
        """Import the CV at ``source``, with the voice samples at ``voice``.

        Args:
            source: The CV, a ``.pdf`` or ``.docx`` file.
            voice: Voice sample files, ``.txt``, ``.docx`` or ``.pdf``.
            source_digest: The short hash of the CV file's bytes; the hash of its extracted
                text when not given.
            carried_voice: The current version's voice samples, kept when ``voice`` is empty.

        Returns:
            The faithful draft.

        Raises:
            DocumentUnreadable: A file could not be read, or the CV holds no text.
            CvNotFaithful: Strings are still not in the source after the re-ask.
            LlmError: The gateway could not produce a document.
        """
        started = self._clock()
        text = self._extractor(source)
        if not text.strip():
            raise DocumentUnreadable(f"{source.name} holds no extractable text")
        read = tuple(self._extractor(path, plain_text=True) for path in voice)
        samples = read if voice else tuple(carried_voice)
        digest = source_hash(short_hash(text) if source_digest is None else source_digest, samples)
        document = self._convert(text, digest, started)
        claims = derive_claims(document)
        draft = CvDraft(
            document=document,
            claims=claims,
            profile=derive_profile(document),
            source_hash=digest,
            voice_samples=samples,
            coverage=source_coverage(document, text),
        )
        observability.emit(
            DRAFTED_EVENT,
            component=Component.CV_ADAPTER,
            input_hash=digest,
            output_hash=short_hash(document.model_dump_json()),
            status="drafted",
            duration_ms=self._elapsed_ms(started),
            payload={
                "prompt_version": self.prompt_version,
                "experience_count": len(document.experience),
                "claim_count": len(claims.claims),
                "voice_sample_count": len(samples),
            },
        )
        return draft

    def _convert(self, text: str, digest: str, started: float) -> CvDocument:
        """Ask for the document, re-ask once with the unsupported strings, then give up."""
        messages = [
            ChatMessage(role="system", content=self._prompt),
            ChatMessage(role="user", content=text),
        ]
        document = self._complete(messages)
        unsupported = find_unsupported(document, text)
        if not unsupported:
            return document
        retry = [
            *messages,
            ChatMessage(role="assistant", content=document.model_dump_json()),
            ChatMessage(
                role="user",
                content=REASK.format(offending=json.dumps(unsupported, ensure_ascii=False)),
            ),
        ]
        document = self._complete(retry)
        unsupported = find_unsupported(document, text)
        if not unsupported:
            return document
        observability.emit(
            REJECTED_EVENT,
            component=Component.CV_ADAPTER,
            level="warning",
            input_hash=digest,
            status="not_faithful",
            duration_ms=self._elapsed_ms(started),
            payload={
                "prompt_version": self.prompt_version,
                "unsupported_count": len(unsupported),
            },
        )
        raise CvNotFaithful(unsupported)

    def _complete(self, messages: Sequence[ChatMessage]) -> CvDocument:
        """One gateway call; a spent budget names the row to change."""
        role = LlmRole.CV_IMPORTER
        try:
            return self._gateway.complete(role, messages, CvDocument, self._call_budget_s)
        except LlmBudgetSpent as err:
            budget = self._call_budget_s
            spent = LlmBudgetSpent(
                BUDGET_SPENT.format(budget=budget, role=role.value), budget_s=budget
            )
            spent.add_note(f"the gateway said: {err}")
            for note in getattr(err, "__notes__", ()):
                spent.add_note(note)
            raise spent from err

    def _elapsed_ms(self, started: float) -> int:
        return max(0, round((self._clock() - started) * _MS_PER_S))

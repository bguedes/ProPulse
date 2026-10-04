"""Test doubles for the Ensemble (stories 4.1, 4.2): a scripted candidate source and its inputs.

The source's ``gate`` is the real AD-11 gate (:func:`gate_candidate`: comparator, tone,
language and keyword checks) over a scripted extractor, so a candidate is discarded exactly as
the adaptation stage would reject it.
"""

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final

from pydantic import BaseModel

from propulse.domain.adaptation import AdaptInputs, GatedAttempt
from propulse.domain.claim_diff import ClaimExtraction
from propulse.domain.cv import CvDocument
from propulse.domain.ensemble import ADAPTER_ROLES, EnsembleAdapter, ensemble_gate_run_key
from propulse.domain.llm import ChatMessage, LlmRole
from propulse.domain.offers import Offer
from propulse.ensemble.prompt_files import config_version, load_prompts
from propulse.pipeline.stages.adapt_gate import gate_candidate
from propulse.pipeline.stages.adapt_prompts import EXTRACT_PROMPT_PATH, load_prompt
from tests.fixtures.adaptation import ADAPTED_MARKER, adapted_document, items_of, pairing
from tests.fixtures.cv.persona import faithful_document

ENSEMBLE_ROLES: Final = tuple(ADAPTER_ROLES.values())
CHAINS: Final = {role: "c" * 16 for role in ENSEMBLE_ROLES}
KEYWORD: Final = "RAG"
EXTRACT_PROMPT: Final = load_prompt(EXTRACT_PROMPT_PATH)
INVENTED: Final = "PROPULSE-INVENTED-CLAIM: led a team of twelve engineers."
"""A bullet no fact of the CV supports: the scripted extractor pairs it with no claim."""
BANNED: Final = "Passionate"
EM_DASH: Final = "\N{EM DASH}"
FRENCH_SUMMARY: Final = (
    f"{ADAPTED_MARKER} Architecte des plateformes de données pour les équipes du groupe.",
    "Conçoit les systèmes de recherche sur le cloud avec les équipes qui les exploitent.",
)

type Behaviour = Callable[[], CvDocument]
type GateBehaviour = Callable[[], None]


@dataclass(frozen=True)
class Call:
    """One ``generate_candidate`` call, as received."""

    role: LlmRole
    run_key: str
    budget_s: float | None
    messages: tuple[ChatMessage, ...]
    started: float
    finished: float


@dataclass(frozen=True)
class GateCall:
    """One ``gate`` call, as received: the role whose candidate it gated."""

    role: LlmRole | None
    run_key: str
    budget_s: float | None
    started: float
    finished: float


def inputs_for(offer: Offer) -> AdaptInputs:
    """Inputs of ``offer`` with the persona's imported CV, in English, with one keyword."""
    assert offer.description is not None
    return AdaptInputs(
        offer_id=offer.id,
        title=offer.title,
        company=offer.company,
        description=offer.description,
        target_language="en",
        cv_version=1,
        cv_document=faithful_document(),
        keywords=(KEYWORD,),
    )


def budgets(
    seconds: float = 5.0, *, extractor: float = 5.0, **overrides: float
) -> dict[LlmRole, float]:
    """Each adapter role's budget (``seconds``, or an override keyed by the role's name), and
    the ``CLAIM_EXTRACTOR`` budget, ``extractor``."""
    found = {role: overrides.get(role.value, seconds) for role in ENSEMBLE_ROLES}
    return {**found, LlmRole.CLAIM_EXTRACTOR: extractor}


def unsupported(messages: Sequence[ChatMessage]) -> ClaimExtraction:
    """A faithful extraction, except that the :data:`INVENTED` bullet gets no source."""
    items = items_of(messages)
    invented = {item.id for item in items if item.text == INVENTED}
    claims = tuple(
        claim.model_copy(update={"sources": ()}) if claim.id in invented else claim
        for claim in pairing(items).claims
    )
    return ClaimExtraction(claims=claims)


def invented_document() -> CvDocument:
    """The adapted CV with one bullet no fact of the CV supports: a fabrication."""
    doc = adapted_document()
    first, *rest = doc.experience
    changed = first.model_copy(update={"bullets": (*first.bullets, INVENTED)})
    return doc.model_copy(update={"experience": (changed, *rest)})


def banned_document() -> CvDocument:
    """The adapted CV, claim-clean, with a banned phrase in its summary: a tone failure."""
    summary = (f"{ADAPTED_MARKER} {BANNED} architect of retrieval platforms.",)
    return adapted_document().model_copy(update={"summary": summary})


def dashed_document() -> CvDocument:
    """The adapted CV, claim-clean, with an em-dash inside its first bullet: a tone failure."""
    doc = adapted_document()
    first, *rest = doc.experience
    dashed = f"{first.bullets[0]} {EM_DASH} at scale"
    changed = first.model_copy(update={"bullets": (dashed, *first.bullets[1:])})
    return doc.model_copy(update={"experience": (changed, *rest)})


def french_document() -> CvDocument:
    """The adapted CV with a French summary, for an English Offer: a language failure."""
    return adapted_document().model_copy(update={"summary": FRENCH_SUMMARY})


class _Extractor:
    """A gateway that only extracts, by a function of the call's messages."""

    def __init__(self, extract: Callable[[Sequence[ChatMessage]], ClaimExtraction]) -> None:
        self._extract = extract

    def complete[T: BaseModel](
        self,
        role: LlmRole,
        messages: Sequence[ChatMessage],
        schema: type[T],
        timeout_s: float,
        *,
        run_key: str | None = None,
    ) -> T:
        assert role is LlmRole.CLAIM_EXTRACTOR
        return schema.model_validate(self._extract(messages).model_dump())

    def close(self) -> None:
        return None


class ScriptedSource:
    """A :class:`CandidateSource` answering each role by a behaviour, recording each call.

    By default every role returns the adapted persona CV, and every candidate is gated by the
    real gate over a faithful extractor, except that :data:`INVENTED` is paired with nothing.
    ``behaviours`` replaces a role's answer with a callable, which may raise or block;
    ``gate_behaviours`` runs a callable before the gate of a role's candidate, which may raise
    or block.
    """

    def __init__(
        self,
        behaviours: dict[LlmRole, Behaviour] | None = None,
        *,
        gate_behaviours: dict[LlmRole, GateBehaviour] | None = None,
        inputs_error: Exception | None = None,
    ) -> None:
        self.behaviours = behaviours or {}
        self.gate_behaviours = gate_behaviours or {}
        self.inputs_error = inputs_error
        self.calls: list[Call] = []
        self.gate_calls: list[GateCall] = []
        self._lock = threading.Lock()
        self._extractor = _Extractor(unsupported)

    def inputs_of(self, offer: Offer) -> AdaptInputs:
        if self.inputs_error is not None:
            raise self.inputs_error
        return inputs_for(offer)

    def generate_candidate(
        self,
        inputs: AdaptInputs,
        messages: list[ChatMessage],
        this_run: str,
        *,
        role: LlmRole,
        budget_s: float | None,
    ) -> CvDocument:
        started = time.monotonic()
        try:
            return self.behaviours.get(role, adapted_document)()
        finally:
            call = Call(role, this_run, budget_s, tuple(messages), started, time.monotonic())
            with self._lock:
                self.calls.append(call)

    def _gate_role(self, inputs: AdaptInputs, this_run: str) -> LlmRole | None:
        """The role whose gate key ``this_run`` is, for an Ensemble on the default prompts and
        :data:`CHAINS`."""
        config = config_version(load_prompts(), CHAINS)
        digest = inputs.input_hash()
        for adapter in EnsembleAdapter:
            if ensemble_gate_run_key(adapter, inputs.offer_id, digest, config) == this_run:
                return adapter.role
        return None

    def gate(
        self,
        inputs: AdaptInputs,
        candidate: CvDocument,
        this_run: str,
        *,
        budget_s: float | None = None,
    ) -> GatedAttempt:
        started = time.monotonic()
        role = self._gate_role(inputs, this_run)
        try:
            behaviour = None if role is None else self.gate_behaviours.get(role)
            if behaviour is not None:
                behaviour()
            return gate_candidate(
                self._extractor,
                EXTRACT_PROMPT,
                inputs,
                candidate,
                this_run,
                budget_s=5.0 if budget_s is None else budget_s,
            )
        finally:
            with self._lock:
                call = GateCall(role, this_run, budget_s, started, time.monotonic())
                self.gate_calls.append(call)

    def by_role(self, role: LlmRole) -> list[Call]:
        with self._lock:
            return [call for call in self.calls if call.role is role]

    def as_gate(
        self, inputs: AdaptInputs, candidate: CvDocument, this_run: str, budget_s: float
    ) -> GatedAttempt:
        """:meth:`gate` as a graph's ``RunScope.gate``: the budget passed by position."""
        return self.gate(inputs, candidate, this_run, budget_s=budget_s)

    def gated_roles(self) -> list[LlmRole | None]:
        with self._lock:
            return [call.role for call in self.gate_calls]

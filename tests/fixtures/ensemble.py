"""Test doubles for the Ensemble (story 4.1): a scripted candidate source and its inputs."""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from propulse.domain.adaptation import AdaptInputs
from propulse.domain.cv import CvDocument
from propulse.domain.ensemble import ADAPTER_ROLES
from propulse.domain.llm import ChatMessage, LlmRole
from propulse.domain.offers import Offer
from tests.fixtures.adaptation import adapted_document

ENSEMBLE_ROLES: Final = tuple(ADAPTER_ROLES.values())
CHAINS: Final = {role: "c" * 16 for role in ENSEMBLE_ROLES}
KEYWORD: Final = "RAG"

type Behaviour = Callable[[], CvDocument]


@dataclass(frozen=True)
class Call:
    """One ``generate_candidate`` call, as received."""

    role: LlmRole
    run_key: str
    budget_s: float | None
    messages: tuple[ChatMessage, ...]
    started: float
    finished: float


def inputs_for(offer: Offer) -> AdaptInputs:
    """Inputs of ``offer`` with the persona's CV, in English, with one keyword."""
    assert offer.description is not None
    return AdaptInputs(
        offer_id=offer.id,
        title=offer.title,
        company=offer.company,
        description=offer.description,
        target_language="en",
        cv_version=1,
        cv_document=adapted_document(),
        keywords=(KEYWORD,),
    )


def budgets(seconds: float = 5.0, **overrides: float) -> dict[LlmRole, float]:
    """Each adapter role's budget: ``seconds``, or an override keyed by the role's name."""
    return {role: overrides.get(role.value, seconds) for role in ENSEMBLE_ROLES}


class ScriptedSource:
    """A :class:`CandidateSource` answering each role by a behaviour, recording each call.

    By default every role returns the adapted persona CV. ``behaviours`` replaces a role's
    answer with a callable, which may raise or block.
    """

    def __init__(
        self,
        behaviours: dict[LlmRole, Behaviour] | None = None,
        *,
        inputs_error: Exception | None = None,
    ) -> None:
        self.behaviours = behaviours or {}
        self.inputs_error = inputs_error
        self.calls: list[Call] = []
        self._lock = threading.Lock()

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

    def by_role(self, role: LlmRole) -> list[Call]:
        with self._lock:
            return [call for call in self.calls if call.role is role]

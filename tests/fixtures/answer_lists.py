"""Story 9.2's doubles: an observed list of open questions, and a resolver a test can move."""

from propulse.domain.ats import AtsTarget, AtsType, Confidence, ExpectedField, FieldKind
from propulse.domain.offers import Offer
from propulse.pipeline.field_lists import FieldLists, ResolvedList


def questions(*questions: tuple[str, int, str]) -> AtsTarget:
    """An observed list of open questions, each ``(label, budget, reference)``."""
    return AtsTarget(
        ats=AtsType.LEVER,
        recognised=True,
        source=Confidence.OBSERVED,
        fields=tuple(
            ExpectedField(
                label=label,
                kind=FieldKind.OPEN_QUESTION,
                char_budget=budget,
                confidence=Confidence.OBSERVED,
                reference=reference,
            )
            for label, budget, reference in questions
        ),
        observed_host="jobs.lever.co",
        observed_at="2026-10-05T08:00:00Z",
    )


class SettableLists(FieldLists):
    """A resolver answering whatever list the test set last."""

    def __init__(self, target: AtsTarget) -> None:
        super().__init__()
        self.resolved = ResolvedList(target)

    def set(self, target: AtsTarget, aliases: dict[str, str] | None = None) -> None:
        self.resolved = ResolvedList(target, aliases or {})

    def resolve(self, offer: Offer) -> ResolvedList:
        return self.resolved

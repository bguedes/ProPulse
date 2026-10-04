"""A CV adaptation stage on in-memory stores, shared by the adaptation stage tests.

The rig also holds the answers stage (story 3.8) over the same adaptations, its drafter
answering every field cleanly unless a test scripts it otherwise.
"""

from pydantic import BaseModel

from propulse.domain.llm import ChatMessage, LlmRole
from propulse.domain.offers import TargetLanguage
from propulse.pipeline.stages.adapt import AdaptStage
from propulse.pipeline.stages.answers import AnswersStage
from tests.fixtures.adaptation import (
    MemoryAdaptations,
    MemoryRejections,
    RoleGateway,
    RoleReply,
    faithful_extractor,
    score_in,
)
from tests.fixtures.answers import MemoryAnswerDrafts, build_answers_stage, drafter
from tests.fixtures.cv.fakes import MemoryInputs
from tests.fixtures.scoring import MemoryLedger, MemoryScores, cv_version, offer

CHAIN = "d" * 16
BUDGET = 900.0
EXTRACTOR_BUDGET = 300.0
EXTRACTOR_CHAIN = "e" * 16
OFFER_TEXT = "We build RAG platforms."


class Rig:
    """A stage on in-memory stores, with a scored, pasted Offer and an imported CV."""

    def __init__(
        self,
        *replies: BaseModel | Exception,
        language: TargetLanguage = "en",
        extractor: tuple[RoleReply, ...] = (faithful_extractor,),
        matched: tuple[str, ...] | None = None,
        reuse_adopted: bool = False,
    ) -> None:
        self.gateway = RoleGateway(
            {
                LlmRole.CV_ADAPTER: list(replies),
                LlmRole.CLAIM_EXTRACTOR: list(extractor),
                LlmRole.ANSWER_DRAFTER: [drafter()],
            }
        )
        self.inputs = MemoryInputs()
        self.inputs.versions = [cv_version()]
        self.scores = MemoryScores()
        self.adaptations = MemoryAdaptations()
        self.rejections = MemoryRejections()
        self.ledger = MemoryLedger()
        self.offer = offer(description=OFFER_TEXT)
        score = score_in(self.offer.id, language)
        if matched is not None:
            score = score.model_copy(update={"matched": matched})
        self.scores.add(score)
        self.reuse_adopted = reuse_adopted
        self.stage = self.build()
        self.drafts = MemoryAnswerDrafts()
        self.answers: AnswersStage = build_answers_stage(
            self.gateway, self.adaptations, self.stage.cache_key, self.drafts, inputs=self.inputs
        )

    def build(
        self,
        prompt: str | None = None,
        chain: str = CHAIN,
        extract_prompt: str | None = None,
        extractor_chain: str = EXTRACTOR_CHAIN,
    ) -> AdaptStage:
        return AdaptStage(
            self.gateway,
            inputs=self.inputs,
            scores=self.scores,
            adaptations=self.adaptations,
            rejections=self.rejections,
            ledger=self.ledger,
            call_budget_s=BUDGET,
            chain_version=chain,
            extractor_budget_s=EXTRACTOR_BUDGET,
            extractor_chain_version=extractor_chain,
            prompt=prompt,
            extract_prompt=extract_prompt,
            reuse_adopted=self.reuse_adopted,
        )

    def adapter_calls(self) -> list[list[ChatMessage]]:
        return [call[1] for call in self.gateway.calls if call[0] is LlmRole.CV_ADAPTER]

    def drafter_calls(self) -> list[list[ChatMessage]]:
        return [call[1] for call in self.gateway.calls if call[0] is LlmRole.ANSWER_DRAFTER]

    def script_drafter(self, *replies: RoleReply) -> None:
        """Replace the drafter's replies; its last one keeps answering."""
        self.gateway.replies = {**self.gateway.replies, LlmRole.ANSWER_DRAFTER: list(replies)}

"""``offer ensemble N``: run the Ensemble on one Offer, and say what each adapter and the Judge did.

It calls ``POST /api/offers/{ref}/ensemble`` (stories 4.1 to 4.3), waiting as long as the
slowest adapter→gate chain's timeouts and the Judge's allow, then prints one line for the run,
one per adapter, the winner and the run's status, all read from the stored run. An adapter is
``kept`` (its durations, section headings, any missing keywords, then its four scores and its
factual preservation, then the Judge's verdict), ``discarded`` (the gates that rejected it,
with their rule codes) or ``dropped`` (its reason). It never prints CV text. ``ok`` and
``degraded`` exit 0; ``no_survivor`` exits 1 with a remedy on stderr naming the gates, or the
drop reasons; ``judge_unavailable`` exits 1 with a remedy following the Judge's reason.

``offer ensemble N --force`` (story 4.6) re-runs the Ensemble alone, after the app's pre-run
cap check (a projection over the monthly cap is refused ``cost_cap_exceeded`` and nothing runs),
and adopts the new winner when generation's Ensemble is on, as the overlay's re-run does.

``offer ensemble N --latest`` runs nothing: it prints the Offer's latest stored run, read from
``GET /api/offers/{ref}/ensemble/latest``, exactly as stored.
"""

import argparse
from pathlib import Path
from typing import Final

from propulse import observability
from propulse.api.common import COST_CAP_EXCEEDED
from propulse.api.ensemble import CandidateView, DiscardedView, DroppedView, EnsembleRunView
from propulse.api.offer_client import OfferClient, ensemble_read_timeout
from propulse.config.models import (
    DEFAULT_MODELS_PATH,
    ImportBudgetError,
    ModelConfigError,
    call_budget,
    load_model_config,
)
from propulse.config.providers import DEFAULT_PROVIDERS_PATH, load_endpoints
from propulse.domain.ensemble import (
    ADAPTER_ROLES,
    NODE_TIMEOUT_MARGIN_S,
    TIMEOUT_REASON,
    DiscardGate,
    GateFailure,
    RunStatus,
)
from propulse.domain.llm import LlmRole

ENSEMBLE_FAILED: Final = "ensemble_failed"
NO_SURVIVOR: Final = "ensemble_no_survivor"
JUDGE_UNAVAILABLE: Final = "ensemble_judge_unavailable"
COST_CAP_REASON: Final = "CostCapExceeded"
EXIT_OK: Final = 0
EXIT_FAILED: Final = 1
_MS_PER_S: Final = 1000
_ADAPTER_WIDTH: Final = 10
_INDENT: Final = " " * (2 + _ADAPTER_WIDTH + 1)
_UNSCORED: Final = "-"


def ensemble_timeout(
    models_path: Path = DEFAULT_MODELS_PATH, providers_path: Path = DEFAULT_PROVIDERS_PATH
) -> float:
    """The read timeout of ``offer ensemble``: the slowest chain's and the Judge's timeouts.

    Each node's timeout is its role's call budget plus ``NODE_TIMEOUT_MARGIN_S``; a chain is
    its adapter node, then its gate node, whose role is ``CLAIM_EXTRACTOR``; the ``judge``
    node, whose role is ``JUDGE``, runs once every chain has ended.

    Raises:
        ModelConfigError: The routing file is not valid.
        ImportBudgetError: A budget or the timeout is not a positive finite number.
    """
    routing = load_model_config(models_path, load_endpoints(providers_path))
    gate = call_budget(routing, LlmRole.CLAIM_EXTRACTOR) + NODE_TIMEOUT_MARGIN_S
    judge = call_budget(routing, LlmRole.JUDGE) + NODE_TIMEOUT_MARGIN_S
    return ensemble_read_timeout(
        call_budget(routing, role) + NODE_TIMEOUT_MARGIN_S + gate + judge
        for role in ADAPTER_ROLES.values()
    )


def _seconds(duration_ms: int) -> str:
    return f"{duration_ms / _MS_PER_S:.1f} s"


def _score(value: int | None) -> str:
    return _UNSCORED if value is None else str(value)


def _candidate_lines(candidate: CandidateView) -> list[str]:
    """Its outcome line, its scores line, then its verdict line, as stored."""
    sections = ", ".join(candidate.sections)
    name = candidate.adapter.value.ljust(_ADAPTER_WIDTH)
    timing = f"{_seconds(candidate.duration_ms)}, gate {_seconds(candidate.gate_duration_ms)}"
    missing = (
        f"; missing keywords: {', '.join(candidate.missing_keywords)}"
        if candidate.missing_keywords
        else ""
    )
    scores = (
        f"{_INDENT}scores: keyword recall {_score(candidate.keyword_recall)}, narrative "
        f"coherence {_score(candidate.narrative_coherence)}, tone alignment "
        f"{_score(candidate.tone_alignment)}, section headers "
        f"{candidate.section_header_regularity}; factual preservation "
        f"{candidate.factual_preservation}"
    )
    verdict = f"{_INDENT}verdict: {candidate.verdict or 'none: the Judge gave no decision'}"
    return [f"  {name} kept       {timing}  sections: {sections}{missing}", scores, verdict]


def _failure(failure: GateFailure) -> str:
    """The gate with its rule codes; a gate error or timeout spelled as the run's reason does."""
    if failure.gate in (DiscardGate.ERROR, DiscardGate.TIMEOUT) or not failure.codes:
        return failure.label
    return f"{failure.gate.value} ({', '.join(failure.codes)})"


def _discarded_line(discarded: DiscardedView) -> str:
    name = discarded.adapter.value.ljust(_ADAPTER_WIDTH)
    gates = "; ".join(_failure(failure) for failure in discarded.failures)
    timing = f"{_seconds(discarded.duration_ms)}, gate {_seconds(discarded.gate_duration_ms)}"
    return f"  {name} discarded  {timing}  by {gates}"


def _dropped_line(dropped: DroppedView) -> str:
    name = dropped.adapter.value.ljust(_ADAPTER_WIDTH)
    return f"  {name} dropped    {_seconds(dropped.duration_ms)}  reason: {dropped.reason}"


def _winner_line(run: EnsembleRunView) -> str:
    if run.winner is None:
        return "Winner: none"
    return f"Winner: {run.winner.value}: {run.rationale}"


def render_ensemble(run: EnsembleRunView) -> list[str]:
    """The run's lines: a heading, each adapter in adapter order, the winner, the status."""
    by_adapter = {
        **{candidate.adapter: _candidate_lines(candidate) for candidate in run.survivors},
        **{discarded.adapter: [_discarded_line(discarded)] for discarded in run.discarded},
        **{dropped.adapter: [_dropped_line(dropped)] for dropped in run.dropped},
    }
    order = list(ADAPTER_ROLES)
    heading = (
        f"Offer #{run.display_no}: Ensemble ran {len(by_adapter)} adapters at once: "
        f"{len(run.survivors)} kept, {len(run.discarded)} discarded, {len(run.dropped)} "
        "dropped (stored)"
    )
    status = f"Status: {run.status.value}" + ("" if run.reason is None else f": {run.reason}")
    lines = [line for adapter in order if adapter in by_adapter for line in by_adapter[adapter]]
    return [heading, *lines, _winner_line(run), status]


def _capped(run: EnsembleRunView) -> bool:
    """Whether the cost cap refused every gate call that discarded, and every dropped call."""
    gates = [f for d in run.discarded for f in d.failures]
    refused = all(f.gate is DiscardGate.ERROR and f.codes == (COST_CAP_REASON,) for f in gates)
    return refused and all(dropped.reason == COST_CAP_REASON for dropped in run.dropped)


def no_survivor_remedy(run: EnsembleRunView) -> str:
    """The stderr line of a run without a survivor, chosen by why, as ``offer adapt`` does.

    Every adapter dropped: :func:`no_candidate_remedy`. Every gate and adapter call refused by
    the cost cap: the cap, since running again would be refused again. A gate that timed out:
    the ``timeout_s`` of the ``CLAIM_EXTRACTOR`` row. Otherwise the gates that discarded, and
    that a discarded candidate is never repaired.
    """
    if not run.discarded:
        return no_candidate_remedy(run)
    no = run.display_no
    reason = run.reason or "no candidate survived"
    again = f"then run `uv run python -m companion offer ensemble {no}` again"
    failures = [f for d in run.discarded for f in d.failures]
    if _capped(run):
        return (
            f"{COST_CAP_EXCEEDED}: no candidate was gated: the cost cap refused the calls "
            f"({reason}); running it again is refused again until monthly_cap_eur in "
            "config/pricing.toml is raised or the month turns"
        )
    if any(f.gate is DiscardGate.TIMEOUT for f in failures):
        return (
            f"{NO_SURVIVOR}: no candidate passed the gates, at least one gate on its timeout "
            f"({reason}): raise timeout_s of the CLAIM_EXTRACTOR row in config/models.toml, "
            f"or use a faster model, {again}"
        )
    gates = ", ".join(dict.fromkeys(f.gate.value for f in failures))
    return (
        f"{NO_SURVIVOR}: no candidate passed the gates ({gates}): {reason}. A discarded "
        f"candidate is never repaired: run `uv run python -m companion offer ensemble {no}` "
        f"again for new candidates, or `uv run python -m companion offer adapt {no}`, which "
        "retries with each gate's findings"
    )


def judge_unavailable_remedy(run: EnsembleRunView) -> str:
    """The stderr line of a run whose Judge gave no decision, chosen by why.

    Chosen from the Judge's own failure only, never from the adapters' reasons: the cost cap
    names the cap, as ``offer adapt`` does; a timeout names the ``timeout_s`` of the ``JUDGE``
    row; an invalid pick or any other failure, the model server. The survivors are kept either
    way.
    """
    no = run.display_no
    failure = run.judge_failure
    reason = run.reason or "the Judge gave no decision"
    again = f"then run `uv run python -m companion offer ensemble {no}` again"
    if failure == COST_CAP_REASON:
        return (
            f"{COST_CAP_EXCEEDED}: the Judge was not called: the cost cap refused its call "
            f"({reason}); running it again is refused again until monthly_cap_eur in "
            "config/pricing.toml is raised or the month turns"
        )
    if failure == TIMEOUT_REASON:
        return (
            f"{JUDGE_UNAVAILABLE}: the Judge did not answer in time ({reason}); the survivors "
            "were kept: raise timeout_s of the JUDGE row in config/models.toml, or use a "
            f"faster model, {again}"
        )
    return (
        f"{JUDGE_UNAVAILABLE}: the Judge gave no decision ({reason}); the survivors were kept: "
        f"check that the JUDGE model answers and the app's output, {again}"
    )


def no_candidate_remedy(run: EnsembleRunView) -> str:
    """The stderr line of a run whose every adapter was dropped, chosen by why.

    Every adapter refused by the cost cap names the cap, as ``offer adapt`` does; any timeout
    names the ``timeout_s`` of the ``ENSEMBLE_*`` rows; anything else, the model server. A run
    that reported no adapter at all says so.
    """
    again = f"then run `uv run python -m companion offer ensemble {run.display_no}` again"
    reasons = {dropped.reason for dropped in run.dropped}
    if not reasons:
        return f"{ENSEMBLE_FAILED}: no adapter reported: check the app's output, {again}"
    if reasons == {COST_CAP_REASON}:
        return (
            f"{COST_CAP_EXCEEDED}: the Ensemble was not run: the cost cap refused every "
            f"adapter's call; check the app's output, {again}"
        )
    if TIMEOUT_REASON in reasons:
        return (
            f"{ENSEMBLE_FAILED}: every adapter was dropped, at least one on its timeout: raise "
            "timeout_s of the ENSEMBLE_ATS, ENSEMBLE_RECRUITER and ENSEMBLE_BALANCED rows in "
            f"config/models.toml, or use a faster model, {again}"
        )
    return (
        f"{ENSEMBLE_FAILED}: every adapter was dropped: check that the model server answers and "
        f"the app's output, {again}"
    )


def run_ensemble(
    client: OfferClient,
    args: argparse.Namespace,
    models_path: Path = DEFAULT_MODELS_PATH,
    providers_path: Path = DEFAULT_PROVIDERS_PATH,
) -> int:
    """Run the Ensemble on ``args.ref`` and print what each adapter did.

    With ``args.latest``, nothing runs: the Offer's latest stored run is printed as stored.

    Returns:
        0 when the run is ``ok`` or ``degraded``; 1 when it has no survivor (the remedy names
        the gates, or follows the drop reasons), its Judge gave no decision (the remedy follows
        its reason), the routing is not valid, or stdout failed. The app's own refusals raise
        ``OfferApiError``. With ``args.latest``, 0 once the stored run is printed; an Offer the
        Ensemble never ran on raises ``OfferApiError`` (``ensemble_not_run``).
    """
    if getattr(args, "latest", False):
        stored = client.ensemble_latest(args.ref)
        return EXIT_OK if observability.write_offer_lines(render_ensemble(stored)) else EXIT_FAILED
    try:
        timeout = ensemble_timeout(models_path, providers_path)
    except (ModelConfigError, ImportBudgetError) as err:  # each names a file, role or key
        observability.write_cv_error([str(err)])
        return EXIT_FAILED
    force = bool(getattr(args, "force", False))
    run = client.ensemble(args.ref, force=force, read_timeout_s=timeout)
    if not observability.write_offer_lines(render_ensemble(run)):
        return EXIT_FAILED
    if run.status is RunStatus.NO_SURVIVOR:
        observability.write_cv_error([no_survivor_remedy(run)])
        return EXIT_FAILED
    if run.status is RunStatus.JUDGE_UNAVAILABLE:
        observability.write_cv_error([judge_unavailable_remedy(run)])
        return EXIT_FAILED
    return EXIT_OK

"""``offer ensemble N``: run the Ensemble's three adapters on one Offer, and say what each did.

It calls ``POST /api/offers/{ref}/ensemble`` (story 4.1), waiting as long as the slowest
adapter's timeout allows, then prints one line for the run and one per adapter: its status,
its duration, and the candidate's section headings or the reason it was dropped. It never
prints CV text, and nothing is stored. A run where every adapter was dropped exits 1 with a
remedy on stderr.
"""

import argparse
from pathlib import Path
from typing import Final

from propulse import observability
from propulse.api.common import COST_CAP_EXCEEDED
from propulse.api.ensemble import CandidateView, DroppedView, EnsembleRunView
from propulse.api.offer_client import OfferClient, ensemble_read_timeout
from propulse.config.models import (
    DEFAULT_MODELS_PATH,
    ImportBudgetError,
    ModelConfigError,
    call_budget,
    load_model_config,
)
from propulse.config.providers import DEFAULT_PROVIDERS_PATH, load_endpoints
from propulse.domain.ensemble import ADAPTER_ROLES, NODE_TIMEOUT_MARGIN_S, TIMEOUT_REASON

ENSEMBLE_FAILED: Final = "ensemble_failed"
COST_CAP_REASON: Final = "CostCapExceeded"
EXIT_OK: Final = 0
EXIT_FAILED: Final = 1
_MS_PER_S: Final = 1000
_ADAPTER_WIDTH: Final = 10


def ensemble_timeout(
    models_path: Path = DEFAULT_MODELS_PATH, providers_path: Path = DEFAULT_PROVIDERS_PATH
) -> float:
    """The read timeout of ``offer ensemble``: the slowest node's timeout, plus a margin.

    Each node's timeout is its role's call budget plus ``NODE_TIMEOUT_MARGIN_S``.

    Raises:
        ModelConfigError: The routing file is not valid.
        ImportBudgetError: A budget or the timeout is not a positive finite number.
    """
    routing = load_model_config(models_path, load_endpoints(providers_path))
    return ensemble_read_timeout(
        call_budget(routing, role) + NODE_TIMEOUT_MARGIN_S for role in ADAPTER_ROLES.values()
    )


def _seconds(duration_ms: int) -> str:
    return f"{duration_ms / _MS_PER_S:.1f} s"


def _candidate_line(candidate: CandidateView) -> str:
    sections = ", ".join(candidate.sections)
    name = candidate.adapter.value.ljust(_ADAPTER_WIDTH)
    return f"  {name} ok       {_seconds(candidate.duration_ms)}  sections: {sections}"


def _dropped_line(dropped: DroppedView) -> str:
    name = dropped.adapter.value.ljust(_ADAPTER_WIDTH)
    return f"  {name} dropped  {_seconds(dropped.duration_ms)}  reason: {dropped.reason}"


def render_ensemble(run: EnsembleRunView) -> list[str]:
    """The run's lines: a heading, then one per adapter in adapter order; never CV text."""
    by_adapter = {
        **{candidate.adapter: _candidate_line(candidate) for candidate in run.candidates},
        **{dropped.adapter: _dropped_line(dropped) for dropped in run.dropped},
    }
    order = list(ADAPTER_ROLES)
    heading = (
        f"Offer #{run.display_no}: Ensemble ran {len(by_adapter)} adapters at once, "
        f"{len(run.candidates)} candidates, {len(run.dropped)} dropped (nothing stored)"
    )
    return [heading, *(by_adapter[adapter] for adapter in order if adapter in by_adapter)]


def no_candidate_remedy(run: EnsembleRunView) -> str:
    """The stderr line of a run without a candidate, chosen by why the adapters were dropped.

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

    Returns:
        0 with at least one candidate; 1 when there is none (the remedy follows the drop
        reasons), the routing is not valid, or stdout failed. The app's own refusals raise
        ``OfferApiError``.
    """
    try:
        timeout = ensemble_timeout(models_path, providers_path)
    except (ModelConfigError, ImportBudgetError) as err:  # each names a file, role or key
        observability.write_cv_error([str(err)])
        return EXIT_FAILED
    run = client.ensemble(args.ref, read_timeout_s=timeout)
    if not observability.write_offer_lines(render_ensemble(run)):
        return EXIT_FAILED
    if not run.candidates:
        observability.write_cv_error([no_candidate_remedy(run)])
        return EXIT_FAILED
    return EXIT_OK

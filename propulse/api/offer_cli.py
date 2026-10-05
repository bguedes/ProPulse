"""The ``offer`` command: ``add``, ``hydrate``, ``show``, ``list``, ``score``, ``adapt`` and more.

``offer add --url U --title T --company C [--location L]`` adds a manual Offer; when it
duplicates an Offer that holds only a snippet, that Offer takes the text instead (story 3.2).
``offer hydrate N|UUID [--apply-url U]`` stores the pasted full text of an existing Offer, and
its apply URL when given (story 3.2); it calls no model and fetches nothing.

``offer add`` and ``offer hydrate`` read the Offer's full text from stdin until end of input.
Each is a client of the serving app's Offer endpoints over ``http://127.0.0.1:8000`` (AD-13): it
never opens the store and never fetches a URL. Every line it prints goes through the
observability projection; the Offer's text never reaches stdout. A refusal is named on stderr:
exit 2 for invalid input, 1 for anything else. ``list`` shows the default queue (``--all``:
every Offer; ``--hidden``: the Offers hidden as digest chrome, quick fix QF-1) with each Score,
its band and the aging flag, all computed by the server; the rationale is not printed.
``unhide N|UUID`` shows a hidden Offer again.
``score``'s read timeout follows the ``SCORER`` row of ``models.toml``.

``adapt`` adapts the current CV to the Offer (story 3.1) as a generation job (story 3.7): it
starts the job (or joins the one in flight, saying so, and saying when ``--force`` could not
apply to it), prints ``job <id> started`` or ``joined``, then each progress line the job records
as it is read (the snapshot is read every second, each request with the normal read timeout),
then the status and the URL of the package page, where the browser copies the block: the
command never touches the clipboard and never prints the CV or the block. It follows the job
for as long as the ``CV_ADAPTER`` and ``CLAIM_EXTRACTOR`` rows allow an adaptation to take; on
Ctrl+C, past that deadline, or when the app stops answering, it says that the job keeps running
in the app and that ``offer adapt N`` follows it again. A job that ends ``degraded`` or
``failed`` is named on stderr, as ``cost_cap_exceeded`` or ``adapt_failed`` with its reason.
``adapt --answers-only`` (story 9.2) redoes only the answers, the adapted CV kept: only the new
or changed questions of the form are drafted, and it ends with how many answers were drafted and
kept; one that does not end ``ok`` is named as ``answers_degraded`` or ``answers_failed``. When
the job joined is of the other scope, a line says whether the CV will be redone.

``ensemble`` runs the Ensemble's three adapters at once on the Offer and gates each candidate
(stories 4.1 and 4.2), then prints whether each was kept, discarded by which gates or dropped,
and the run's status, never CV text; see :mod:`propulse.api.ensemble_cli`.
"""

import argparse
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Final
from uuid import UUID

from propulse import observability
from propulse.api.cli_help import FORMATTER, examples, powershell_note
from propulse.api.common import COST_CAP_EXCEEDED, INVALID_INPUT
from propulse.api.ensemble_cli import run_ensemble
from propulse.api.jobs import JobView
from propulse.api.offer_client import (
    OfferApiError,
    OfferClient,
    adapt_read_timeout,
    score_read_timeout,
)
from propulse.api.offers import parse_ref
from propulse.api.package import ADAPT_DEGRADED_MESSAGE, ADAPT_FAILED, ADAPT_FAILED_MESSAGE
from propulse.config.models import (
    DEFAULT_MODELS_PATH,
    ImportBudgetError,
    ModelConfigError,
    call_budget,
    load_model_config,
)
from propulse.config.providers import DEFAULT_PROVIDERS_PATH, load_endpoints
from propulse.domain.jobs import JobEvent
from propulse.domain.llm import LlmRole
from propulse.pipeline.manual_offer import MAX_TEXT_LENGTH

OFFER_COMMAND: Final = "offer"
OFFER_ADD: Final = "add"
OFFER_HYDRATE: Final = "hydrate"
TEXT_COMMANDS: Final = frozenset({OFFER_ADD, OFFER_HYDRATE})
"""The actions that read the Offer's text from stdin."""
OFFER_SHOW: Final = "show"
OFFER_LIST: Final = "list"
OFFER_SCORE: Final = "score"
OFFER_ADAPT: Final = "adapt"
OFFER_ENSEMBLE: Final = "ensemble"
OFFER_UNHIDE: Final = "unhide"
UTF8_BOM_BYTES: Final = 3
MAX_STDIN_BYTES: Final = 4 * MAX_TEXT_LENGTH + UTF8_BOM_BYTES
"""The most UTF-8 bytes a valid text can take, plus 3 for a leading BOM (which is dropped);
one byte more is already too long."""
EXIT_OK: Final = 0
EXIT_FAILED: Final = 1
EXIT_INVALID: Final = 2
_TOO_LONG: Final = f"{INVALID_INPUT}: text: must be 1 to {MAX_TEXT_LENGTH} characters"
_NOT_UTF8: Final = f"{INVALID_INPUT}: text: stdin is not UTF-8 text"
_UNREADABLE: Final = f"{INVALID_INPUT}: text: stdin could not be read"

type OfferClientFactory = Callable[[], OfferClient]
type TextReader = Callable[[int], bytes]


def offer_ref(value: str) -> UUID | int:
    """Parse an Offer's number or UUID; argparse turns the failure into a usage error."""
    parsed = parse_ref(value)
    if parsed is None:
        raise argparse.ArgumentTypeError("expected an Offer number or a UUID")
    return parsed


def read_stdin(limit: int) -> bytes:
    """Read at most ``limit`` bytes of stdin, until end of input."""
    return sys.stdin.buffer.read(limit)


def stdin_is_terminal() -> bool:
    """Whether stdin is an interactive terminal; ``False`` when closed or missing."""
    try:
        return sys.stdin.isatty()
    except (AttributeError, ValueError, OSError):  # closed or missing stdin
        return False


def add_offer_parser(commands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """Add ``offer add``, ``hydrate``, ``show``, ``list``, ``unhide`` and the others."""
    offer = commands.add_parser(
        OFFER_COMMAND,
        help=(
            "add, hydrate, list, show, score, adapt, ensemble or unhide Offers, through the "
            "running app"
        ),
        description=(
            "Add, hydrate, list, show, score and adapt Offers, or run the Ensemble on one. The "
            "usual path: `offer list`, then `offer hydrate N` if the Offer only has a snippet, "
            "then `offer adapt N`. It needs the app running."
        ),
        epilog=examples(
            "offer list",
            "offer show 3",
            "offer hydrate 3 < offer.txt",
            "offer adapt 3",
            "help offer add",
        ),
        formatter_class=FORMATTER,
    )
    actions = offer.add_subparsers(dest="offer_command", required=True, metavar="ACTION")
    adder = actions.add_parser(
        OFFER_ADD,
        help="add an Offer; its full text is read from stdin until end of input",
        description=(
            "Add an Offer by hand. Its full text is read from stdin until end of input (a file "
            "redirected with <, or Ctrl+D / Ctrl+Z then Enter after typing). The URL is stored "
            "and never fetched. The Offer is then scored in the background. "
            + powershell_note("offer add --url URL --title TITLE --company COMPANY < offer.txt")
        ),
        epilog=examples(
            'offer add --url https://jobs.lever.co/acme/1 --title "GenAI Architect" '
            "--company Acme < offer.txt",
        ),
        formatter_class=FORMATTER,
    )
    adder.add_argument("--url", required=True, help="the apply URL; it is never fetched")
    adder.add_argument("--title", required=True, help="the job title")
    adder.add_argument("--company", required=True, help="the hiring company")
    adder.add_argument("--location", default=None, help="where the job is")
    hydrater = actions.add_parser(
        OFFER_HYDRATE,
        help="paste an Offer's full text; it is read from stdin until end of input",
        description=(
            "Give an Offer that only has its digest snippet its full text, read from stdin "
            "until end of input. Adapting needs the full text. The Offer is re-scored. With "
            "--apply-url and nothing redirected (or empty stdin), the URL alone is enough when "
            "it links to a careers site ProPulse reads (a registry employer, or a Greenhouse, "
            "Lever or Ashby board): the posting is read from it. You can also paste the text in "
            "the Offer's pane of the app. " + powershell_note("offer hydrate 3 < offer.txt")
        ),
        epilog=examples(
            "offer hydrate 3 < offer.txt",
            "offer hydrate 3 --apply-url https://boards.greenhouse.io/acme/jobs/1 < offer.txt",
            "offer hydrate 3 --apply-url https://jobs.lever.co/acme/1",
        ),
        formatter_class=FORMATTER,
    )
    hydrater.add_argument("ref", type=offer_ref, help="its number, from `offer list`, or its UUID")
    hydrater.add_argument(
        "--apply-url",
        default=None,
        help="the apply URL, stored as given; read only when stdin is empty",
    )
    shower = actions.add_parser(
        OFFER_SHOW,
        help="show one Offer, by number or UUID",
        description="Print one Offer: its fields, its hydration and its Score.",
        epilog=examples("offer show 3"),
        formatter_class=FORMATTER,
    )
    shower.add_argument("ref", type=offer_ref, help="its number, from `offer list`, or its UUID")
    lister = actions.add_parser(
        OFFER_LIST,
        help="list the default queue: unscored Offers and those at the threshold",
        description=(
            "List the Offers not yet scored and those scored at or above the threshold, with "
            "the number the other actions take."
        ),
        epilog=examples("offer list", "offer list --all", "offer list --hidden"),
        formatter_class=FORMATTER,
    )
    shown = lister.add_mutually_exclusive_group()
    shown.add_argument("--all", action="store_true", help="list every Offer, below it too")
    shown.add_argument(
        "--hidden",
        action="store_true",
        help="list only the Offers hidden as lines of a digest's layout",
    )
    unhider = actions.add_parser(
        OFFER_UNHIDE,
        help="show again an Offer hidden as a line of a digest's layout",
        description=(
            "Show again an Offer ProPulse hid because its title and company read like lines of "
            "a job-alert digest's layout. It is back in every list, and can be hydrated and "
            "adapted again. `offer list --hidden` lists the hidden ones."
        ),
        epilog=examples("offer list --hidden", "offer unhide 9"),
        formatter_class=FORMATTER,
    )
    unhider.add_argument(
        "ref", type=offer_ref, help="its number, from `offer list --hidden`, or its UUID"
    )
    scorer = actions.add_parser(
        OFFER_SCORE,
        help="score one Offer now, by number or UUID",
        description=(
            "Score one Offer against your CV and criteria now, instead of waiting for the "
            "background queue. Stored inputs are not scored again unless --force."
        ),
        epilog=examples("offer score 3", "offer score 3 --force"),
        formatter_class=FORMATTER,
    )
    scorer.add_argument("ref", type=offer_ref, help="its number, from `offer list`, or its UUID")
    scorer.add_argument(
        "--force", action="store_true", help="call the model even if these inputs were scored"
    )
    adapter = actions.add_parser(
        OFFER_ADAPT,
        help="adapt the current CV to one Offer, then print the page that copies the package",
        description=(
            "Adapt your current CV to one hydrated, scored Offer, in the Offer's language, then "
            "print the address of the page that copies the package. It can take several "
            "minutes with a local model. Nothing is ever submitted."
        ),
        epilog=examples("offer adapt 3", "offer adapt 3 --force", "offer adapt 3 --answers-only"),
        formatter_class=FORMATTER,
    )
    adapter.add_argument("ref", type=offer_ref, help="its number, from `offer list`, or its UUID")
    scope = adapter.add_mutually_exclusive_group()
    scope.add_argument(
        "--force", action="store_true", help="call the model even if these inputs were adapted"
    )
    scope.add_argument(
        "--answers-only",
        action="store_true",
        help=(
            "redo only the answers to the form's questions, keeping the adapted CV: only the "
            "new or changed questions are drafted (after the form was read again)"
        ),
    )
    ensembler = actions.add_parser(
        OFFER_ENSEMBLE,
        help="run the Ensemble's three adapters at once on one Offer, and show what each did",
        description=(
            "Run the Ensemble on one hydrated, scored Offer: three adapters (ATS, recruiter, "
            "balanced) each write a candidate CV at the same time, each candidate passes the "
            "claim, language and tone gates or is discarded, and the Judge scores the "
            "survivors and picks the winner. Print each one as kept (with any missing "
            "keywords, its four scores and the Judge's verdict), discarded by which gates, or "
            "dropped, then the winner and the run's status: ok, degraded, no_survivor (exit 1) "
            "or judge_unavailable (exit 1). The run is stored; nothing is submitted. It waits "
            "at most the slowest ENSEMBLE_* row's call budget in models.toml (timeout_s x (1 + "
            "max_retries)) plus the CLAIM_EXTRACTOR row's and the JUDGE row's, plus 150 "
            "seconds. With --force, the Ensemble alone is re-run after the cost cap check (no "
            "baseline is recomputed) and its winner adopted when PROPULSE_ENSEMBLE is on. "
            "With --latest, nothing runs: the latest stored run is printed."
        ),
        epilog=examples(
            "offer ensemble 3", "offer ensemble 3 --force", "offer ensemble 3 --latest"
        ),
        formatter_class=FORMATTER,
    )
    ensembler.add_argument("ref", type=offer_ref, help="its number, from `offer list`, or its UUID")
    ensembler.add_argument(
        "--latest",
        action="store_true",
        help="print the latest stored run instead of running the Ensemble",
    )
    ensembler.add_argument(
        "--force",
        action="store_true",
        help=(
            "re-run the Ensemble alone after the cost cap check, and adopt its winner when "
            "PROPULSE_ENSEMBLE is on"
        ),
    )


def _refused(line: str, code: int) -> int:
    observability.write_cv_error([line])
    return code


def _read_text(read: TextReader) -> str | int:
    """The text on stdin, or the exit code of a refusal already named on stderr."""
    try:
        raw = read(MAX_STDIN_BYTES + 1)
    except (OSError, ValueError, AttributeError):  # closed or missing stdin
        return _refused(_UNREADABLE, EXIT_INVALID)
    if len(raw) > MAX_STDIN_BYTES:
        return _refused(_TOO_LONG, EXIT_INVALID)
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return _refused(_NOT_UTF8, EXIT_INVALID)


def _written(lines: list[str]) -> int:
    return EXIT_OK if observability.write_offer_lines(lines) else EXIT_FAILED


def _add(client: OfferClient, args: argparse.Namespace, text: str) -> int:
    added = client.add(
        url=args.url, title=args.title, company=args.company, location=args.location, text=text
    )
    line = observability.render_offer_added(
        added.offer, created=added.created, hydrated=added.hydrated
    )
    return _written([line])


def _hydrate(client: OfferClient, args: argparse.Namespace, text: str) -> int:
    hydrated = client.hydrate(args.ref, text=text, apply_url=args.apply_url)
    line = observability.render_offer_hydrated(hydrated.offer, previous=hydrated.previous_hydration)
    return _written([line])


def score_timeout(
    models_path: Path = DEFAULT_MODELS_PATH, providers_path: Path = DEFAULT_PROVIDERS_PATH
) -> float:
    """The read timeout of ``offer score``, from the ``SCORER`` chain the app also reads.

    Raises:
        ModelConfigError: The routing file is not valid.
        ImportBudgetError: The budget or the timeout is not a positive finite number.
    """
    routing = load_model_config(models_path, load_endpoints(providers_path))
    return score_read_timeout(call_budget(routing, LlmRole.SCORER))


def adapt_timeout(
    models_path: Path = DEFAULT_MODELS_PATH, providers_path: Path = DEFAULT_PROVIDERS_PATH
) -> float:
    """The read timeout of ``offer adapt``, from the adapter and the claim extractor chains.

    Raises:
        ModelConfigError: The routing file is not valid.
        ImportBudgetError: The budget or the timeout is not a positive finite number.
    """
    routing = load_model_config(models_path, load_endpoints(providers_path))
    return adapt_read_timeout(
        call_budget(routing, LlmRole.CV_ADAPTER), call_budget(routing, LlmRole.CLAIM_EXTRACTOR)
    )


def _score(
    client: OfferClient, args: argparse.Namespace, models_path: Path, providers_path: Path
) -> int:
    try:
        timeout = score_timeout(models_path, providers_path)
    except (ModelConfigError, ImportBudgetError) as err:  # each names a file, role or key
        return _refused(str(err), EXIT_FAILED)
    offer, cache_hit = client.score(args.ref, force=args.force, read_timeout_s=timeout)
    return _written([observability.render_scored(offer, cache_hit=cache_hit)])


def _still_running(job_id: UUID, display_no: int) -> str:
    """The hint for a job no longer followed: it runs on, and the command follows it again."""
    return (
        f"job {job_id} keeps running in the app: run "
        f"`uv run python -m companion offer adapt {display_no}` to follow it again"
    )


JOINED_OTHER: Final = {
    "full": "a full generation is already running for Offer #{n}: the CV will be redone too",
    "answers": "an answers-only job is already running for Offer #{n}: the CV will not be redone",
}
"""The line for a start that joined a job of the other scope, by that job's scope."""


def _adapt(
    client: OfferClient, args: argparse.Namespace, models_path: Path, providers_path: Path
) -> int:
    """Start the Offer's generation job, print each event's line, then the result line."""
    try:
        deadline = adapt_timeout(models_path, providers_path)
    except (ModelConfigError, ImportBudgetError) as err:  # each names a file, role or key
        return _refused(str(err), EXIT_FAILED)
    answers_only = bool(getattr(args, "answers_only", False))
    started = client.generate(args.ref, force=args.force, answers_only=answers_only)
    opening = [f"job {started.job_id} {'started' if started.created else 'joined'}"]
    asked = "answers" if answers_only else "full"
    if started.scope != asked:
        opening.append(JOINED_OTHER[started.scope].format(n=started.display_no))
    if started.force_ignored:
        opening.append(
            f"the job running for Offer #{started.display_no} is not forced: run "
            f"`uv run python -m companion offer adapt {started.display_no} --force` once it "
            "finishes"
        )
    printed = [observability.write_offer_lines(opening)]

    def show(event: JobEvent) -> None:
        line = observability.render_job_annotation(event.annotation)
        printed[0] = observability.write_offer_lines([line]) and printed[0]

    try:
        job = client.follow(started.job_id, show, deadline_s=deadline)
    except KeyboardInterrupt:
        return _refused(_still_running(started.job_id, started.display_no), EXIT_FAILED)
    except OfferApiError as err:
        hint = _still_running(started.job_id, started.display_no)
        return _refused(f"{err.code}: {err.message}; {hint}", EXIT_FAILED)
    if job.scope == "answers":
        return _answers_only_end(job, printed[0])
    if job.result == "degraded":
        return _refused(f"{COST_CAP_EXCEEDED}: {job.reason or ADAPT_DEGRADED_MESSAGE}", EXIT_FAILED)
    if job.result != "ok":
        return _refused(f"{ADAPT_FAILED}: {job.reason or ADAPT_FAILED_MESSAGE}", EXIT_FAILED)
    lines = observability.render_adapted(
        job.display_no,
        job.result,
        job.url,
        cache_hit=job.summary.cache_hit,
        tone_flags=job.summary.tone_flags,
        keyword_flags=job.summary.keyword_flags,
    )
    return _written([*lines, *_answers_lines(job)]) if printed[0] else EXIT_FAILED


def _answers_only_end(job: JobView, printed: bool) -> int:
    """An answers-only job's last lines: drafted and kept, then the page; or its refusal."""
    if job.result != "ok":
        reason = job.reason or ADAPT_FAILED_MESSAGE
        return _refused(f"answers_{job.result}: {reason}", EXIT_FAILED)
    summary = job.summary
    line = (
        f"Offer #{job.display_no} answers regenerated: {summary.answers_drafted} drafted, "
        f"{summary.answers_kept} kept"
    )
    page = observability.render_adapted(job.display_no, "ok", job.url, cache_hit=False)[1]
    return _written([line, page]) if printed else EXIT_FAILED


def _answers_lines(job: JobView) -> list[str]:
    """The drafting's own line when it did not end ``ok``; nothing when it did or did not run."""
    summary = job.summary
    if summary.answers_result is None or summary.answers_result == "ok":
        return []
    return [
        observability.render_answers_failed(
            job.display_no, summary.answers_result, summary.answers_reason
        )
    ]


def run_offer(
    args: argparse.Namespace,
    client_factory: OfferClientFactory,
    *,
    read: TextReader = read_stdin,
    is_terminal: Callable[[], bool] = stdin_is_terminal,
    models_path: Path = DEFAULT_MODELS_PATH,
    providers_path: Path = DEFAULT_PROVIDERS_PATH,
) -> int:
    """Run one ``offer`` action against the running app.

    Args:
        args: The parsed arguments: ``offer_command``, then its own.
        client_factory: Builds the client of the running app.
        read: Reads at most N bytes of stdin; for ``offer add`` and ``offer hydrate`` only.
        is_terminal: Whether stdin is interactive; ``offer hydrate`` with ``--apply-url`` then
            reads nothing and sends blank text, so the app reads the URL (story 8.4c).
        models_path: The model routing file the read timeout of ``offer score`` and the
            deadline of ``offer adapt`` are derived from.
        providers_path: The hosted endpoints file that routing may name.

    Returns:
        0 once done; 2 when the input is invalid; 1 when the app refused otherwise or could
        not be reached, or stdout failed.
    """
    text = ""
    # An interactive `offer hydrate N --apply-url URL` must not wait on the keyboard (8.4c).
    url_alone = bool(args.offer_command == OFFER_HYDRATE and args.apply_url and is_terminal())
    if args.offer_command in TEXT_COMMANDS and not url_alone:
        read_or_code = _read_text(read)
        if isinstance(read_or_code, int):
            return read_or_code
        text = read_or_code
    client = client_factory()
    try:
        if args.offer_command == OFFER_ADD:
            return _add(client, args, text)
        if args.offer_command == OFFER_HYDRATE:
            return _hydrate(client, args, text)
        if args.offer_command == OFFER_SHOW:
            return _written(observability.render_offer(client.get(args.ref)))
        if args.offer_command == OFFER_SCORE:
            return _score(client, args, models_path, providers_path)
        if args.offer_command == OFFER_ADAPT:
            return _adapt(client, args, models_path, providers_path)
        if args.offer_command == OFFER_ENSEMBLE:
            return run_ensemble(client, args, models_path, providers_path)
        if args.offer_command == OFFER_UNHIDE:
            return _written(observability.render_offer(client.unhide(args.ref)))
        listed = client.listing(include_all=args.all, hidden=args.hidden)
        return _written(
            observability.render_offers(
                listed.offers, hidden=listed.hidden, chrome_hidden=listed.chrome_hidden
            )
        )
    except OfferApiError as err:
        code = EXIT_INVALID if err.code == INVALID_INPUT else EXIT_FAILED
        return _refused(f"{err.code}: {err.message}", code)
    finally:
        client.close()

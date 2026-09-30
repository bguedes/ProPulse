"""The ``cv`` command: ``import [--yes]``, ``claims`` and ``require|unrequire FINGERPRINT``.

A client of the serving app's CV endpoints over ``http://127.0.0.1:8000`` (AD-13): it never
opens the store. Every line it prints goes through the observability projection; a refusal is
named on stderr, with the offending strings of ``cv_not_faithful``.
"""

import argparse
from collections.abc import Callable
from pathlib import Path
from typing import Final
from uuid import UUID

from propulse import observability
from propulse.api.cli_help import FORMATTER, examples
from propulse.api.cv import FINGERPRINT
from propulse.api.cv_client import CvApiError, CvClient, import_read_timeout
from propulse.config.models import (
    DEFAULT_MODELS_PATH,
    ImportBudgetError,
    ModelConfigError,
    cv_import_budget,
    load_model_config,
)
from propulse.config.providers import DEFAULT_PROVIDERS_PATH, load_endpoints

CV_COMMAND: Final = "cv"
CV_IMPORT: Final = "import"
CV_CLAIMS: Final = "claims"
CV_REQUIRE: Final = "require"
CV_UNREQUIRE: Final = "unrequire"
SAVE_QUESTION: Final = "Save this CV? [y/N]"
NOT_SAVED: Final = "not saved: the draft was discarded, the CV stays in the inbox"
NOT_SAVED_DRAFT_KEPT: Final = (
    "not saved: the CV stays in the inbox; the draft expires within 15 minutes"
)
DISCARD_FAILED_NOTE: Final = "  the draft could not be discarded: "
NOT_FAITHFUL_PREFIX: Final = "  not in the source: "
EXIT_OK: Final = 0
EXIT_FAILED: Final = 1

type CvClientFactory = Callable[[], CvClient]


def fingerprint(value: str) -> str:
    """Parse a claim fingerprint; argparse turns the failure into a usage error."""
    if FINGERPRINT.fullmatch(value) is None:
        raise argparse.ArgumentTypeError("expected 16 lowercase hexadecimal characters")
    return value


def add_cv_parser(commands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """Add ``cv import [--yes]``, ``cv claims`` and ``cv require|unrequire FINGERPRINT``."""
    cv = commands.add_parser(
        CV_COMMAND,
        help="import the master CV and manage its claims, through the running app",
        description=(
            "Import your master CV and manage its claims: the facts every generated CV is "
            "checked against. It needs the app running."
        ),
        epilog=examples("cv import", "cv claims", "cv require 3f9a1c2b7d4e5f60"),
        formatter_class=FORMATTER,
    )
    actions = cv.add_subparsers(dest="cv_command", required=True, metavar="ACTION")
    importer = actions.add_parser(
        CV_IMPORT,
        help="import the CV in the inbox, then confirm",
        description=(
            "Read cv.pdf or cv.docx from the inbox of the data directory, have the local model "
            "structure it, check that every field was copied from the file, show a summary, "
            "then ask before saving it as a new CV version."
        ),
        epilog=examples("cv import", "cv import --yes"),
        formatter_class=FORMATTER,
    )
    importer.add_argument("--yes", action="store_true", help="save without asking")
    actions.add_parser(
        CV_CLAIMS,
        help="list the current CV's claims and their required flags",
        description=(
            "List the claims of the current CV, each with its fingerprint and whether a "
            "generated CV may drop it."
        ),
        epilog=examples("cv claims"),
        formatter_class=FORMATTER,
    )
    for name, meaning in ((CV_REQUIRE, "required"), (CV_UNREQUIRE, "not required")):
        action = actions.add_parser(
            name,
            help=f"mark a claim {meaning}",
            description=(
                f"Mark one claim {meaning}; a generated CV may never drop a required claim. "
                "Take the fingerprint from `cv claims`."
            ),
            epilog=examples(f"{CV_COMMAND} {name} 3f9a1c2b7d4e5f60"),
            formatter_class=FORMATTER,
        )
        action.add_argument(
            "fingerprint", type=fingerprint, help="the claim's fingerprint, from `cv claims`"
        )


def _failed(err: CvApiError) -> int:
    """Name the app's refusal on stderr, with the offending strings of ``cv_not_faithful``."""
    lines = [f"{err.code}: {err.message}", *(f"{NOT_FAITHFUL_PREFIX}{item}" for item in err.detail)]
    observability.write_cv_error(lines)
    return EXIT_FAILED


def import_timeout(
    models_path: Path = DEFAULT_MODELS_PATH, providers_path: Path = DEFAULT_PROVIDERS_PATH
) -> float:
    """The import's read timeout, from the ``CV_IMPORTER`` chain the serving app also reads.

    Args:
        models_path: The model routing file; the shipped ``models.toml`` by default.
        providers_path: The hosted endpoints file the routing may name.

    Returns:
        ``2 × cv_import_budget(config) + 60``, in seconds, capped.

    Raises:
        ModelConfigError: The routing file is not valid.
        ImportBudgetError: The budget or the timeout is not a positive finite number.
    """
    routing = load_model_config(models_path, load_endpoints(providers_path))
    return import_read_timeout(cv_import_budget(routing))


def _written(lines: list[str]) -> int:
    return EXIT_OK if observability.write_cv_lines(lines) else EXIT_FAILED


def _import(client: CvClient, *, yes: bool, read_timeout_s: float) -> int:
    """Import, show the summary, ask, then confirm; a declined draft is discarded.

    A summary that could not be written, or Ctrl-C at the question, discards the draft too.
    """
    started = client.start_import(read_timeout_s)
    if not observability.write_cv_lines(observability.render_cv_summary(started)):
        _discard(client, started.draft_id)
        return EXIT_FAILED
    try:
        save = yes or observability.ask_yes_no(SAVE_QUESTION)
    except KeyboardInterrupt:  # Ctrl-C at the question is a no
        save = False
    if not save:
        failure = _discard(client, started.draft_id)
        if failure is None:
            return _written([NOT_SAVED])
        note = f"{DISCARD_FAILED_NOTE}{failure.code}: {failure.message}"
        return _written([NOT_SAVED_DRAFT_KEPT, note])
    return _written(observability.render_confirm_result(client.confirm(started.draft_id)))


def _discard(client: CvClient, draft_id: UUID) -> CvApiError | None:
    """Discard the draft; return the refusal instead of raising it."""
    try:
        client.discard(draft_id)
    except CvApiError as err:
        return err
    return None


def run_cv(
    args: argparse.Namespace,
    client_factory: CvClientFactory,
    *,
    models_path: Path = DEFAULT_MODELS_PATH,
    providers_path: Path = DEFAULT_PROVIDERS_PATH,
) -> int:
    """Run one ``cv`` action against the running app.

    Args:
        args: The parsed arguments: ``cv_command``, and ``yes`` or ``fingerprint``.
        client_factory: Builds the client of the running app.
        models_path: The model routing file the import's read timeout is derived from.
        providers_path: The hosted endpoints file that routing may name.

    Returns:
        0 once done or declined (even when the declined draft could not be discarded); 1 when
        the app refused or could not be reached, the model routing is not valid (import
        only), or stdout failed.
    """
    read_timeout_s = 0.0
    if args.cv_command == CV_IMPORT:
        try:
            read_timeout_s = import_timeout(models_path, providers_path)
        except (ModelConfigError, ImportBudgetError) as err:  # each names a file, role or key
            observability.write_cv_error([str(err)])
            return EXIT_FAILED
    client = client_factory()
    try:
        if args.cv_command == CV_IMPORT:
            return _import(client, yes=args.yes, read_timeout_s=read_timeout_s)
        if args.cv_command == CV_CLAIMS:
            return _written(observability.render_claims(client.claims()))
        claim = client.set_required(args.fingerprint, args.cv_command == CV_REQUIRE)
        return _written([observability.render_claim(claim)])
    except CvApiError as err:
        return _failed(err)
    finally:
        client.close()

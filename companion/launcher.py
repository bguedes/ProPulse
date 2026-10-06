"""``start`` and the ``exec`` passthroughs: the companion's commands around Compose.

``start`` fetches the key, mints the token, serves the protocol and runs Docker Compose. The
optional Anthropic API key is read from the keychain too, when present, and passed as
``PROPULSE_ANTHROPIC_API_KEY``; without it the app runs local-only. The secrets travel only
in the ``env`` of the Compose child process, which is started from an argv list with no shell.
Nothing is written to a file, and no message carries a secret. The one filesystem write is
creating the empty host data directory that Compose mounts at ``/data``; the companion never
writes anything inside it. When the keychain step fails, the
remedy is printed and Compose still runs, without a key and with ``PROPULSE_KEYCHAIN_STATUS``
naming the failure, so the app can serve the page that explains it.

Each hosted endpoint declared in ``providers.toml`` whose key is in the keychain
(``propulse/llm-key-<endpoint>``, stored with ``companion key set``) is passed the same way, as
``PROPULSE_LLM_KEY_<ENDPOINT>`` (story 2.12). Compose learns those names from a second compose
file piped on its stdin (``-f -``) that lists the names only, never a value; nothing is written
to disk. A key that cannot be read is named on stderr and left out: the app then refuses to
start if a role needs it, naming the ``key set`` command. Every inherited
``PROPULSE_LLM_KEY_*`` variable is dropped first.

The job-alert mailbox's address and app password (``propulse/imap-user`` and
``propulse/imap-password``, stored with ``companion key set imap``) are passed the same way, as
``PROPULSE_IMAP_USER`` and ``PROPULSE_IMAP_PASSWORD`` (story 2.3), both listed by name in
``docker-compose.yml``. Without them the Watcher stays unconfigured; the start is never refused.

When ``PROPULSE_TRACES_URL`` is set in the companion's environment (story 4.8, ADR-0011), the
Langfuse keys (``propulse/langfuse-public-key`` and ``propulse/langfuse-secret-key``, stored
with ``companion key set langfuse``) are passed as ``PROPULSE_LANGFUSE_PUBLIC_KEY`` and
``PROPULSE_LANGFUSE_SECRET_KEY``, by name only, in the same stdin override as the endpoint keys.
Without the URL (in the companion's environment, or in the project's ``.env``, which Compose
reads too) they are never read. ``PROPULSE_TRACES_URL`` and ``PROPULSE_TRACES_CONTENT``
are not secret: ``docker-compose.yml`` passes them through by name.

The protocol serves the visible form driver's ``read_form`` and ``fill_form`` (story 6.1,
ADR-0008). ``start`` builds the driver with the production host policy ``EMPLOYER_ATS`` (story
6.2): the form hosts of ADR-0008's five ATS families, declared in code and never read from the
registry, after the job-board denylist and the production floor; and with the installed
browser named by ``PROPULSE_BROWSER_CHANNEL`` in the companion's own environment (``msedge`` on
Windows, ``chrome`` on macOS and Linux, by default). That setting is not secret and never
reaches the container. The driver uploads files only from the host data directory's ``offers``
folder. When the companion stops, it closes a window handed over after a fill, says so on
stderr, and waits for the driver to finish before it returns.

Once the app answers on its loopback URL, ``start`` opens that URL in the user's default
browser, once (story 9.1, :mod:`companion.app_opener`); ``--no-browser`` or
``PROPULSE_NO_BROWSER=1`` skips it. Nothing else is opened, and the protocol gains no operation.

``audit``, ``gate``, ``cost``, ``cv``, ``offer``, ``criteria`` and ``watch`` run their
``propulse.main`` commands inside the running
container with ``docker compose exec``, so the key never leaves the container's own
environment: their child environment carries the host data directory, which Compose
interpolation needs, and never the key or the token. The child inherits the companion's stdin
(``-T`` disables only the TTY, not stdin), so ``cv import`` can ask before saving (AD-14,
AD-29).
"""

import os
import secrets
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import IO, Final, Protocol

import keyring
import platformdirs
from keyring.backend import KeyringBackend

from companion import console
from companion.app_opener import (
    NO_BROWSER_VAR,
    AppOpening,
    Opener,
    Probe,
    app_answers,
    browser_skipped,
    default_opener,
)
from companion.driver import (
    CHANNELS,
    EMPLOYER_ATS,
    BrowserLauncher,
    DriverStop,
    FormDriver,
    HostPolicy,
    visible_launcher,
)
from companion.keys import (
    ANTHROPIC_KEY_ACCOUNT,
    SERVICE,
    CustodyError,
    KeyMissingForExistingDbError,
    UnsafeBackendError,
    get_or_create_db_key,
    read_anthropic_api_key,
    read_imap_credentials,
    read_langfuse_keys,
    read_llm_key,
)
from companion.protocol import CompanionServer, operations
from propulse.config.providers import (
    DEFAULT_PROVIDERS_PATH,
    KEY_VARIABLE_PREFIX,
    ModelConfigError,
    key_variable,
    load_endpoints,
)
from propulse.domain.driver import CHANNEL_REMEDY

DB_KEY_VAR: Final = "PROPULSE_DB_KEY"
TOKEN_VAR: Final = "PROPULSE_COMPANION_TOKEN"
URL_VAR: Final = "PROPULSE_COMPANION_URL"
HOST_DATA_DIR_VAR: Final = "PROPULSE_HOST_DATA_DIR"
KEYCHAIN_STATUS_VAR: Final = "PROPULSE_KEYCHAIN_STATUS"
ANTHROPIC_KEY_VAR: Final = "PROPULSE_ANTHROPIC_API_KEY"
IMAP_USER_VAR: Final = "PROPULSE_IMAP_USER"
IMAP_PASSWORD_VAR: Final = "PROPULSE_IMAP_PASSWORD"
# Must equal the names in propulse.config.settings; a test keeps them in sync.
LANGFUSE_PUBLIC_KEY_VAR: Final = "PROPULSE_LANGFUSE_PUBLIC_KEY"
LANGFUSE_SECRET_KEY_VAR: Final = "PROPULSE_LANGFUSE_SECRET_KEY"
LANGFUSE_KEY_VARS: Final = frozenset({LANGFUSE_PUBLIC_KEY_VAR, LANGFUSE_SECRET_KEY_VAR})
TRACES_URL_VAR: Final = "PROPULSE_TRACES_URL"
BROWSER_CHANNEL_VAR: Final = "PROPULSE_BROWSER_CHANNEL"
WINDOWS_CHANNEL: Final = "msedge"
OTHER_CHANNEL: Final = "chrome"
UPLOAD_DIR_NAME: Final = "offers"
"""The exported packages' folder in the host data directory (the export adapter's ``offers``)."""
# The codes the app maps to a remedy; propulse.main.KEYCHAIN_STATUS_REMEDIES is kept in sync.
STATUS_UNAVAILABLE: Final = "unavailable"
STATUS_UNSAFE_BACKEND: Final = "unsafe_backend"
STATUS_KEY_MISSING_FOR_EXISTING_DB: Final = "key_missing_for_existing_db"
KEYCHAIN_STATUSES: Final = frozenset(
    {STATUS_UNAVAILABLE, STATUS_UNSAFE_BACKEND, STATUS_KEY_MISSING_FOR_EXISTING_DB}
)
APP_NAME: Final = "ProPulse"
# Must equal propulse.config.settings.DB_FILE_NAME; a test keeps the two in sync.
DB_FILE_NAME: Final = "propulse.db"
TOKEN_BYTES: Final = 32
CONTAINER_HOST: Final = "host.docker.internal"
# --exit-code-from makes Compose exit with the app's own code (3 when the store is not usable,
# 4 when the server could not start).
COMPOSE_ARGV: Final = ("docker", "compose", "up", "--build", "--exit-code-from", "propulse")
COMPOSE_FILE: Final = "docker-compose.yml"
# With provider keys: the project file, then the names-only override Compose reads on stdin.
COMPOSE_OVERRIDE_ARGV: Final = (
    *("docker", "compose", "-f", COMPOSE_FILE, "-f", "-"),
    *COMPOSE_ARGV[2:],
)
# Run once Compose exits: a stopped container keeps the key in its Config.Env until removed.
DOWN_ARGV: Final = ("docker", "compose", "down")
RUNNING_ARGV: Final = ("docker", "compose", "ps", "--status", "running", "-q", "propulse")
# -T: no TTY, so the report pipes cleanly and the command's own exit code comes back. stdin
# stays attached: Compose's exec keeps it open by default, and run_compose never redirects it.
EXEC_ARGV: Final = (
    *("docker", "compose", "exec", "-T", "propulse"),
    *("python", "-m", "propulse.main"),
)
AUDIT_COMMAND: Final = "audit"
GATE_COMMAND: Final = "gate"
COST_COMMAND: Final = "cost"
CV_COMMAND: Final = "cv"
OFFER_COMMAND: Final = "offer"
CRITERIA_COMMAND: Final = "criteria"
WATCH_COMMAND: Final = "watch"
OFFER_ADD: Final = "add"
OFFER_HYDRATE: Final = "hydrate"
OFFER_TEXT_ACTIONS: Final = frozenset({OFFER_ADD, OFFER_HYDRATE})
APPLY_URL_FLAG: Final = "--apply-url"
"""The ``offer`` actions that read the Offer's text from stdin."""
OFFER_PASTE_HINT: Final = (
    "paste the Offer text, then end input with Ctrl-Z then Enter on Windows, or Ctrl-D elsewhere"
)
CRITERIA_SET: Final = "set"
CRITERIA_PASTE_HINT: Final = (
    "pipe the criteria file in (`companion criteria set < criteria.toml`), or paste it, then end "
    "input with Ctrl-Z then Enter on Windows, or Ctrl-D elsewhere"
)
# Must equal propulse.api.server.APP_URL; a test keeps the two in sync.
APP_URL: Final = "http://127.0.0.1:8000"
SECRET_VARS: Final = frozenset(
    {
        DB_KEY_VAR,
        TOKEN_VAR,
        URL_VAR,
        ANTHROPIC_KEY_VAR,
        IMAP_USER_VAR,
        IMAP_PASSWORD_VAR,
        *LANGFUSE_KEY_VARS,
    }
)
_KEY_VARS: Final = frozenset(
    {
        DB_KEY_VAR,
        KEYCHAIN_STATUS_VAR,
        ANTHROPIC_KEY_VAR,
        IMAP_USER_VAR,
        IMAP_PASSWORD_VAR,
        *LANGFUSE_KEY_VARS,
    }
)
NOT_RUNNING: Final = "ProPulse is not running: start it with `uv run python -m companion start`"
PROBE_TIMEOUT_SECONDS: Final = 30
PROJECT_ROOT: Final = Path(__file__).resolve().parents[1]
ENV_FILE: Final = PROJECT_ROOT / ".env"
EXPORT_PREFIX: Final = "export "

EXIT_FAILURE: Final = 1
EXIT_INTERRUPTED: Final = 130

_LOAD_FIX: Final = (
    "make sure Windows Credential Manager or the macOS login keychain is available, and remove "
    "any PYTHON_KEYRING_BACKEND or keyringrc.cfg override"
)

_DATA_DIR_FIX: Final = (
    f"set {HOST_DATA_DIR_VAR} to a directory you may write to, or make the default ProPulse "
    "data directory writable, then start again"
)

_DOCKER_FIX: Final = "start Docker Desktop and make sure you may run docker, then try again"

_DOWN_FIX: Final = (
    "delete the stopped propulse container in Docker Desktop, or start and stop ProPulse again"
)

type ComposeRunner = Callable[[list[str], dict[str, str]], int]


class StartRunner(Protocol):
    """Runs ``docker compose up``; ``stdin`` is the names-only override, when there is one."""

    def __call__(self, argv: list[str], env: dict[str, str], /, *, stdin: str | None = None) -> int:
        """Run ``argv`` with ``env``, feeding ``stdin`` to the child when given."""
        ...


type ComposeProbe = Callable[[list[str], dict[str, str]], tuple[int, str]]
type BackendFactory = Callable[[], KeyringBackend]
type LauncherFactory = Callable[[str], BrowserLauncher]


def default_host_data_dir() -> Path:
    """Return the per-user data directory: ``ProPulse`` in ``%LOCALAPPDATA%`` on Windows."""
    return Path(platformdirs.user_data_dir(APP_NAME, appauthor=False))


def resolve_host_data_dir(env: Mapping[str, str]) -> Path:
    """Return the host data directory: ``PROPULSE_HOST_DATA_DIR`` if set, else the default.

    The override is stripped, then ``~`` is expanded and the path made absolute, so the
    companion and Compose see the same directory whatever their working directories.

    Args:
        env: The companion's environment.

    Returns:
        The absolute directory Compose mounts at ``/data``, not yet created.
    """
    override = env.get(HOST_DATA_DIR_VAR, "").strip()
    if not override:
        return default_host_data_dir()
    return Path(override).expanduser().resolve()


def _database_exists(path: Path) -> bool:
    """Whether the database file exists; only ``FileNotFoundError`` means it does not.

    ``Path.exists`` answers ``False`` on any error, so a database that cannot be seen (a drive
    not ready, a synced folder not mounted) would look absent and get a new key minted over it.

    Raises:
        OSError: The file's presence could not be established.
        ValueError: The path holds a NUL byte.
    """
    try:
        os.stat(path)
    except FileNotFoundError:
        return False
    return True


def prepare_host_data_dir(env: Mapping[str, str]) -> tuple[Path, bool] | None:
    """Resolve and create the host data directory, then tell whether a database is in it.

    Nothing is written inside the directory. Any failure (the directory cannot be created or
    read, a NUL byte in the override, a home directory that cannot be resolved) is named with
    the data-directory remedy.

    Args:
        env: The companion's environment.

    Returns:
        The directory and whether ``propulse.db`` exists in it; ``None`` after writing a remedy.
    """
    try:
        path = resolve_host_data_dir(env)
        path.mkdir(parents=True, exist_ok=True)
        return path, _database_exists(path / DB_FILE_NAME)
    except (OSError, ValueError, RuntimeError) as error:
        console.remedy(
            f"the ProPulse data directory is not usable ({type(error).__name__})", _DATA_DIR_FIX
        )
        return None


def compose_down(stopper: ComposeRunner, env: dict[str, str]) -> None:
    """Remove the stopped container, whose ``Config.Env`` still holds the database key.

    A failure is named on stderr and never changes the start's exit code.

    Args:
        stopper: Runs ``docker compose down`` with an argv list and a child environment.
        env: The environment Compose ran with, so its interpolation succeeds again.
    """
    try:
        code = stopper(list(DOWN_ARGV), env)
    except (OSError, KeyboardInterrupt) as error:
        problem = f"Docker Compose could not remove the stopped container ({type(error).__name__})"
    else:
        if code == 0:
            return
        problem = f"Docker Compose could not remove the stopped container (exit code {code})"
    console.remedy(f"{problem}; it still holds the database key in its settings", _DOWN_FIX)


def run_compose(argv: list[str], env: dict[str, str], *, stdin: str | None = None) -> int:
    """Run Compose in the project root as a child process, without a shell.

    On Ctrl+C the child receives the same interrupt and stops its containers, so every interrupt
    keeps waiting for it to finish rather than abandoning it mid-shutdown.

    Args:
        argv: The command, as an argv list.
        env: The child's complete environment, secrets included.
        stdin: Text written to the child's stdin, which is then closed: the names-only compose
            override. ``None`` leaves stdin inherited.

    Returns:
        The child's exit code; when the override could not be written (the child closed its
        stdin), a Docker remedy is named and the exit code is 1 unless the child's own is not 0.
    """
    child = (
        subprocess.Popen(argv, env=env, cwd=PROJECT_ROOT)  # stdin inherited
        if stdin is None
        else subprocess.Popen(argv, env=env, cwd=PROJECT_ROOT, stdin=subprocess.PIPE)
    )
    with child:
        fed = stdin is None or child.stdin is None or _feed(child.stdin, stdin)
        while True:
            try:
                code = child.wait()
                break
            except KeyboardInterrupt:
                continue
    if fed:
        return code
    console.remedy("Docker Compose did not read the provider key names on its stdin", _DOCKER_FIX)
    return code or EXIT_FAILURE


def _feed(pipe: IO[bytes], text: str) -> bool:
    """Write ``text`` to the child's stdin, then close it; ``False`` when the pipe broke."""
    fed = True
    try:
        pipe.write(text.encode("utf-8"))
    except OSError:  # BrokenPipeError included: the child is gone or closed its stdin
        fed = False
    try:
        pipe.close()
    except OSError:  # the flush on close can meet the same broken pipe
        fed = False
    return fed


def capture_compose(argv: list[str], env: dict[str, str]) -> tuple[int, str]:
    """Run a short Compose query in the project root, without a shell, and capture stdout.

    Docker's own stderr is passed through, so its reason for a failure reaches the terminal.

    Args:
        argv: The command, as an argv list.
        env: The child's complete environment.

    Returns:
        The child's exit code and its standard output.

    Raises:
        subprocess.TimeoutExpired: The query ran longer than ``PROBE_TIMEOUT_SECONDS``.
    """
    completed = subprocess.run(
        argv,
        env=env,
        cwd=PROJECT_ROOT,
        stdout=subprocess.PIPE,
        text=True,
        check=False,
        timeout=PROBE_TIMEOUT_SECONDS,
    )
    return completed.returncode, completed.stdout


def is_llm_key_var(name: str) -> bool:
    """Whether ``name`` is a provider key variable, ``PROPULSE_LLM_KEY_*``."""
    return name.startswith(KEY_VARIABLE_PREFIX)


def exec_env(base: Mapping[str, str]) -> dict[str, str]:
    """Build the ``exec`` children's environment: the parent's, minus secrets.

    Args:
        base: The environment to start from (normally ``os.environ``), which is not modified.

    Returns:
        A new mapping with ``PROPULSE_HOST_DATA_DIR`` set, which Compose interpolation needs,
        and without the key, the token, the protocol URL, the mailbox credentials or any
        ``PROPULSE_LLM_KEY_*`` variable, even when ``base`` had them.

    Raises:
        RuntimeError: The home directory could not be resolved.
        OSError: The host data directory could not be resolved.
    """
    kept = {
        name: value
        for name, value in base.items()
        if name not in SECRET_VARS and not is_llm_key_var(name)
    }
    return {**kept, HOST_DATA_DIR_VAR: str(resolve_host_data_dir(base))}


def exec_in_app(
    command: str,
    args: Sequence[str],
    *,
    runner: ComposeRunner = run_compose,
    probe: ComposeProbe = capture_compose,
    base_env: Mapping[str, str] | None = None,
) -> int:
    """Run a ``propulse.main`` command inside the running app container.

    Args:
        command: ``audit``, ``gate``, ``cost``, ``cv``, ``offer``, ``criteria`` or ``watch``.
        args: The command's arguments, passed through verbatim.
        runner: Runs ``docker compose exec`` with an argv list and a child environment.
        probe: Runs ``docker compose ps`` and returns its exit code and output.
        base_env: The environment the children inherit; ``os.environ`` by default.

    Returns:
        The command's own exit code; 1 when the data directory cannot be resolved, Docker
        Compose fails or does not answer, or ProPulse is not running; 130 when interrupted.
    """
    try:
        try:
            env = exec_env(os.environ if base_env is None else base_env)
        except (RuntimeError, OSError) as error:
            problem = f"the ProPulse data directory could not be resolved ({type(error).__name__})"
            console.remedy(problem, _DATA_DIR_FIX)
            return EXIT_FAILURE
        try:
            code, running = probe(list(RUNNING_ARGV), env)
        except subprocess.TimeoutExpired:
            console.remedy(
                f"Docker Compose did not answer within {PROBE_TIMEOUT_SECONDS} seconds",
                _DOCKER_FIX,
            )
            return EXIT_FAILURE
        if code != 0:
            console.remedy(f"Docker Compose could not run (exit code {code})", _DOCKER_FIX)
            return EXIT_FAILURE
        if not running.strip():
            console.say(NOT_RUNNING)
            return EXIT_FAILURE
        return runner([*EXEC_ARGV, command, *args], env)
    except FileNotFoundError:
        console.remedy(
            "the docker command was not found", "install Docker Desktop and make sure it is on PATH"
        )
        return EXIT_FAILURE
    except OSError as error:
        console.remedy(f"Docker Compose could not run ({type(error).__name__})", _DOCKER_FIX)
        return EXIT_FAILURE
    except KeyboardInterrupt:
        return EXIT_INTERRUPTED


def audit(
    args: Sequence[str],
    *,
    runner: ComposeRunner = run_compose,
    probe: ComposeProbe = capture_compose,
    base_env: Mapping[str, str] | None = None,
) -> int:
    """Run the read-only ``audit`` query inside the running app container.

    Args:
        args: The arguments for ``propulse.main audit``, passed through verbatim.
        runner: Runs ``docker compose exec`` with an argv list and a child environment.
        probe: Runs ``docker compose ps`` and returns its exit code and output.
        base_env: The environment the children inherit; ``os.environ`` by default.

    Returns:
        As :func:`exec_in_app`.
    """
    return exec_in_app(AUDIT_COMMAND, args, runner=runner, probe=probe, base_env=base_env)


def gate(
    args: Sequence[str],
    *,
    runner: ComposeRunner = run_compose,
    probe: ComposeProbe = capture_compose,
    base_env: Mapping[str, str] | None = None,
) -> int:
    """Print the running app's first-run checks: ``propulse.main gate`` in the container.

    Args:
        args: The arguments for ``propulse.main gate``, passed through verbatim.
        runner: Runs ``docker compose exec`` with an argv list and a child environment.
        probe: Runs ``docker compose ps`` and returns its exit code and output.
        base_env: The environment the children inherit; ``os.environ`` by default.

    Returns:
        As :func:`exec_in_app`: 0 when every check is green, 1 otherwise.
    """
    return exec_in_app(GATE_COMMAND, args, runner=runner, probe=probe, base_env=base_env)


def cost(
    args: Sequence[str],
    *,
    runner: ComposeRunner = run_compose,
    probe: ComposeProbe = capture_compose,
    base_env: Mapping[str, str] | None = None,
) -> int:
    """Print the month's model spend and the cap: ``propulse.main cost`` in the container.

    Args:
        args: The arguments for ``propulse.main cost``, passed through verbatim.
        runner: Runs ``docker compose exec`` with an argv list and a child environment.
        probe: Runs ``docker compose ps`` and returns its exit code and output.
        base_env: The environment the children inherit; ``os.environ`` by default.

    Returns:
        As :func:`exec_in_app`.
    """
    return exec_in_app(COST_COMMAND, args, runner=runner, probe=probe, base_env=base_env)


def cv(
    args: Sequence[str],
    *,
    runner: ComposeRunner = run_compose,
    probe: ComposeProbe = capture_compose,
    base_env: Mapping[str, str] | None = None,
) -> int:
    """Import the CV or manage its claims: ``propulse.main cv`` in the running container.

    The child inherits this process's stdin, so ``cv import`` can ask before saving.

    Args:
        args: The arguments for ``propulse.main cv``, passed through verbatim.
        runner: Runs ``docker compose exec`` with an argv list and a child environment.
        probe: Runs ``docker compose ps`` and returns its exit code and output.
        base_env: The environment the children inherit; ``os.environ`` by default.

    Returns:
        As :func:`exec_in_app`.
    """
    return exec_in_app(CV_COMMAND, args, runner=runner, probe=probe, base_env=base_env)


def _stdin_is_tty() -> bool:
    try:
        return sys.stdin is not None and sys.stdin.isatty()
    except (OSError, ValueError):  # a closed stdin
        return False


def run_compose_without_stdin(argv: list[str], env: dict[str, str]) -> int:
    """:func:`run_compose` with an empty stdin, closed at once: the child never waits on it."""
    return run_compose(argv, env, stdin="")


def _url_alone(args: Sequence[str]) -> bool:
    """Whether ``args`` are ``hydrate ... --apply-url URL``: the URL may stand for the text."""
    return list(args[:1]) == [OFFER_HYDRATE] and any(
        arg == APPLY_URL_FLAG or arg.startswith(f"{APPLY_URL_FLAG}=") for arg in args[1:]
    )


def offer(  # noqa: PLR0913 - the launcher's injectable seams
    args: Sequence[str],
    *,
    runner: ComposeRunner = run_compose,
    probe: ComposeProbe = capture_compose,
    base_env: Mapping[str, str] | None = None,
    is_tty: Callable[[], bool] = _stdin_is_tty,
    blank_runner: ComposeRunner = run_compose_without_stdin,
) -> int:
    """Add, hydrate, show, list, score or adapt Offers: ``propulse.main offer`` in the container.

    The child inherits this process's stdin, so ``offer add`` and ``offer hydrate`` read the
    Offer's text from it. Inside ``exec -T`` the container never sees a terminal, so when either
    runs on an interactive one, a hint on stderr says how to end the input. ``offer hydrate``
    with ``--apply-url`` on an interactive terminal reads no text instead: the child gets an
    empty stdin and the app reads the posting at the URL (story 8.4c).

    Args:
        args: The arguments for ``propulse.main offer``, passed through verbatim.
        runner: Runs ``docker compose exec`` with an argv list and a child environment.
        probe: Runs ``docker compose ps`` and returns its exit code and output.
        base_env: The environment the children inherit; ``os.environ`` by default.
        is_tty: Whether this process's stdin is a terminal; ``sys.stdin.isatty`` by default.
        blank_runner: As ``runner``, with an empty stdin: for a URL alone on a terminal.

    Returns:
        As :func:`exec_in_app`.
    """
    if _url_alone(args) and is_tty():
        return exec_in_app(OFFER_COMMAND, args, runner=blank_runner, probe=probe, base_env=base_env)
    if list(args[:1]) in ([action] for action in OFFER_TEXT_ACTIONS) and is_tty():
        console.say(OFFER_PASTE_HINT)
    return exec_in_app(OFFER_COMMAND, args, runner=runner, probe=probe, base_env=base_env)


def criteria(
    args: Sequence[str],
    *,
    runner: ComposeRunner = run_compose,
    probe: ComposeProbe = capture_compose,
    base_env: Mapping[str, str] | None = None,
    is_tty: Callable[[], bool] = _stdin_is_tty,
) -> int:
    """Show or set the scoring criteria: ``propulse.main criteria`` in the running container.

    The child inherits this process's stdin, so ``criteria set`` reads the TOML file piped in.
    When ``criteria set`` runs on an interactive terminal instead, a hint on stderr says how to
    give the file, as ``offer add`` does.

    Args:
        args: The arguments for ``propulse.main criteria``, passed through verbatim.
        runner: Runs ``docker compose exec`` with an argv list and a child environment.
        probe: Runs ``docker compose ps`` and returns its exit code and output.
        base_env: The environment the children inherit; ``os.environ`` by default.
        is_tty: Whether this process's stdin is a terminal; ``sys.stdin.isatty`` by default.

    Returns:
        As :func:`exec_in_app`.
    """
    if list(args[:1]) == [CRITERIA_SET] and is_tty():
        console.say(CRITERIA_PASTE_HINT)
    return exec_in_app(CRITERIA_COMMAND, args, runner=runner, probe=probe, base_env=base_env)


def watch(
    args: Sequence[str],
    *,
    runner: ComposeRunner = run_compose,
    probe: ComposeProbe = capture_compose,
    base_env: Mapping[str, str] | None = None,
) -> int:
    """Run the mailbox Watcher now, or show its state: ``propulse.main watch`` in the container.

    Args:
        args: The arguments for ``propulse.main watch``, passed through verbatim.
        runner: Runs ``docker compose exec`` with an argv list and a child environment.
        probe: Runs ``docker compose ps`` and returns its exit code and output.
        base_env: The environment the children inherit; ``os.environ`` by default.

    Returns:
        As :func:`exec_in_app`.
    """
    return exec_in_app(WATCH_COMMAND, args, runner=runner, probe=probe, base_env=base_env)


def keychain_status(error: BaseException) -> str:
    """Name a keychain failure with the code the app turns into a remedy.

    Args:
        error: What stopped the keychain step.

    Returns:
        ``unsafe_backend``, ``key_missing_for_existing_db`` or, for anything else,
        ``unavailable``.
    """
    if isinstance(error, UnsafeBackendError):
        return STATUS_UNSAFE_BACKEND
    if isinstance(error, KeyMissingForExistingDbError):
        return STATUS_KEY_MISSING_FOR_EXISTING_DB
    return STATUS_UNAVAILABLE


def compose_env(
    base: Mapping[str, str],
    *,
    db_key: str | None,
    token: str | None,
    port: int | None,
    host_data_dir: Path,
    status: str | None = None,
    anthropic_api_key: str | None = None,
    llm_keys: Mapping[str, str] | None = None,
    imap: tuple[str, str] | None = None,
    langfuse: tuple[str, str] | None = None,
) -> dict[str, str]:
    """Build the Compose child's environment: the parent's, plus the companion variables.

    Args:
        base: The environment to extend (normally ``os.environ``), which is not modified.
        db_key: The database key from the keychain; ``None`` when the keychain step failed.
        token: The per-start protocol token; ``None`` in error mode, where no protocol runs.
        port: The protocol server's ephemeral port; ``None`` with no token.
        host_data_dir: The host directory Compose bind-mounts at ``/data``.
        status: Why there is no key; given exactly when ``db_key`` is ``None``.
        anthropic_api_key: The optional cloud key from the keychain, or ``None``.
        llm_keys: The endpoint keys from the keychain, by ``PROPULSE_LLM_KEY_<ENDPOINT>``.
        imap: The mailbox address and app password from the keychain, or ``None``.
        langfuse: The Langfuse public and secret keys from the keychain, or ``None``.

    Returns:
        A new mapping for the child process only. With a key it carries ``PROPULSE_DB_KEY``
        and no keychain status; without one, ``PROPULSE_KEYCHAIN_STATUS`` and no
        ``PROPULSE_DB_KEY``, even when ``base`` had one. ``PROPULSE_ANTHROPIC_API_KEY`` is
        present exactly when ``anthropic_api_key`` is given, never inherited from ``base``;
        likewise, the ``PROPULSE_LLM_KEY_*`` variables are exactly ``llm_keys``, and
        ``PROPULSE_IMAP_USER`` and ``PROPULSE_IMAP_PASSWORD`` are present exactly with ``imap``,
        and the protocol's token and URL exactly with ``token`` and ``port``; the two Langfuse
        variables are present exactly with ``langfuse``.

    Raises:
        ValueError: ``status`` is missing without a key, given with one, or not a known code.
    """
    if (db_key is None) != (status is not None):
        raise ValueError("a keychain status goes with a missing key, and only then")
    kept = {
        name: value
        for name, value in base.items()
        if name not in _KEY_VARS | {TOKEN_VAR, URL_VAR} and not is_llm_key_var(name)
    }
    cloud = {} if anthropic_api_key is None else {ANTHROPIC_KEY_VAR: anthropic_api_key}
    mailbox = {} if imap is None else {IMAP_USER_VAR: imap[0], IMAP_PASSWORD_VAR: imap[1]}
    tracing = (
        {}
        if langfuse is None
        else {LANGFUSE_PUBLIC_KEY_VAR: langfuse[0], LANGFUSE_SECRET_KEY_VAR: langfuse[1]}
    )
    endpoints = dict(llm_keys or {})
    if any(not is_llm_key_var(name) for name in endpoints):
        raise ValueError(f"an endpoint key must be passed as {KEY_VARIABLE_PREFIX}<ENDPOINT>")
    protocol = (
        {}
        if token is None or port is None
        else {TOKEN_VAR: token, URL_VAR: f"http://{CONTAINER_HOST}:{port}"}
    )
    companion = {
        **protocol,
        HOST_DATA_DIR_VAR: str(host_data_dir),
        **cloud,
        **mailbox,
        **tracing,
        **endpoints,
    }
    if db_key is not None:
        return {**kept, **companion, DB_KEY_VAR: db_key}
    if status not in KEYCHAIN_STATUSES:
        raise ValueError(f"unknown keychain status: {status}")
    return {**kept, **companion, KEYCHAIN_STATUS_VAR: str(status)}


type Custody = tuple[str | None, str | None, KeyringBackend | None]


def _custody(backend_factory: BackendFactory, *, may_create: bool) -> Custody:
    """Fetch the key or, after printing the remedy, name why not.

    Args:
        backend_factory: Resolves the keyring backend.
        may_create: ``False`` when a database exists, which a new key could never open.

    Returns:
        ``(key, None, backend)`` on success, the backend being proven safe; ``(None, status,
        None)`` when the keychain step failed.
    """
    try:
        backend = backend_factory()
    except Exception as error:  # a bad PYTHON_KEYRING_BACKEND raises almost anything
        problem = f"the OS keychain could not be loaded ({type(error).__name__})"
        console.remedy(problem, _LOAD_FIX)
        return None, STATUS_UNAVAILABLE, None
    try:
        return get_or_create_db_key(backend, may_create=may_create), None, backend
    except CustodyError as error:
        console.remedy(error.problem, error.remedy)
        return None, keychain_status(error), None


def _cloud_key(backend: KeyringBackend | None) -> str | None:
    """Read the optional Anthropic key from a proven-safe backend; never fails the start.

    Args:
        backend: The backend the database key came from, or ``None`` when that step failed.

    Returns:
        The key, or ``None`` when there is no safe backend, no item, or it could not be read;
        a read error is named on stderr, and the app then runs with local models only.
    """
    if backend is None:
        return None
    try:
        return read_anthropic_api_key(backend)
    except CustodyError as error:
        console.remedy(
            f"{error.problem}; continuing without cloud models",
            f"{error.remedy}, or remove the {SERVICE}/{ANTHROPIC_KEY_ACCOUNT} item",
        )
        return None


def _imap_credentials(backend: KeyringBackend | None) -> tuple[str, str] | None:
    """Read the mailbox address and app password from a proven-safe backend; never fails.

    Returns:
        The pair, or ``None`` when there is no safe backend, no items, or they could not be
        read; a read error is named on stderr, and the Watcher then stays unconfigured.
    """
    if backend is None:
        return None
    try:
        return read_imap_credentials(backend)
    except CustodyError as error:
        console.remedy(f"{error.problem}; continuing without the mailbox", error.remedy)
        return None


def _llm_keys(backend: KeyringBackend | None, providers_path: Path) -> dict[str, str]:
    """Read each declared endpoint's key from a proven-safe backend; never fails the start.

    Args:
        backend: The backend the database key came from, or ``None`` when that step failed.
        providers_path: The endpoints file.

    Returns:
        ``PROPULSE_LLM_KEY_<ENDPOINT>`` to key, for each endpoint whose key could be read. An
        invalid endpoints file, or a key that cannot be read, is named on stderr and left out;
        the app refuses to start if a role needs it.
    """
    if backend is None:
        return {}
    try:
        declared = load_endpoints(providers_path).endpoints
    except ModelConfigError as error:  # the app names it again, and exits 5
        console.say(f"propulse companion: {error}; continuing without provider keys")
        return {}
    keys: dict[str, str] = {}
    for name in declared:
        try:
            key = read_llm_key(backend, name)
        except CustodyError as error:
            console.remedy(f"{error.problem}; continuing without it", error.remedy)
            continue
        if key is not None:
            keys[key_variable(name)] = key
    return keys


def env_setting(name: str, base: Mapping[str, str], env_file: Path = ENV_FILE) -> str | None:
    """A non-secret setting as Compose resolves it: from ``base``, else the project's ``.env``.

    A variable in ``base`` wins, even empty, as it does for Compose; otherwise the last
    definition in ``.env`` decides. The file holds non-secret settings only (AD-14); an
    unreadable one counts as absent.

    Returns:
        The value, or ``None`` when neither defines it.
    """
    if name in base:
        return base[name]
    try:
        text = env_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    value: str | None = None
    for line in text.splitlines():
        entry = line.strip()
        if entry.startswith(EXPORT_PREFIX):
            entry = entry.removeprefix(EXPORT_PREFIX).lstrip()
        key, sep, raw = entry.partition("=")
        if sep and key.strip() == name:
            value = _env_file_value(raw)  # the last definition wins
    return value


def tracing_requested(base: Mapping[str, str], env_file: Path = ENV_FILE) -> bool:
    """Whether ``PROPULSE_TRACES_URL`` reaches the container non-blank, as Compose resolves it."""
    return bool((env_setting(TRACES_URL_VAR, base, env_file) or "").strip())


def _env_file_value(raw: str) -> str:
    """A ``.env`` value as Compose reads it: unquoted, without an inline `` #`` comment."""
    text = raw.strip()
    if text[:1] in ("'", '"'):
        closing = text.find(text[0], 1)
        return text[1:closing] if closing > 0 else text[1:]
    if text.startswith("#"):  # `NAME= # note`: an empty value, then a comment
        return ""
    comment = text.find(" #")
    return (text if comment < 0 else text[:comment]).strip()


def _langfuse_keys(
    backend: KeyringBackend | None, base: Mapping[str, str], env_file: Path
) -> tuple[str, str] | None:
    """Read the Langfuse keys when tracing is asked for; never fails the start.

    Args:
        backend: The backend the database key came from, or ``None`` when that step failed.
        base: The companion's environment; the keys are read only when it, or ``env_file``,
            sets ``PROPULSE_TRACES_URL``.
        env_file: The project's ``.env``.

    Returns:
        The pair, or ``None`` when tracing is not asked for, there is no safe backend, no
        items, or they could not be read; a read error is named on stderr, and the app then
        runs without tracing, saying so once.
    """
    if backend is None or not tracing_requested(base, env_file):
        return None
    try:
        return read_langfuse_keys(backend)
    except CustodyError as error:
        console.remedy(f"{error.problem}; continuing without tracing", error.remedy)
        return None


def _may_override(name: str) -> bool:
    """Whether ``name`` may go in the stdin override: an endpoint key or a Langfuse key."""
    return is_llm_key_var(name) or name in LANGFUSE_KEY_VARS


def compose_override(names: Sequence[str]) -> str:
    """The second compose file, piped on stdin: ``services.propulse.environment``, names only.

    Args:
        names: The ``PROPULSE_LLM_KEY_<ENDPOINT>`` and ``PROPULSE_LANGFUSE_*_KEY`` variables
            to pass through by name.

    Returns:
        YAML text that holds each name and never a value.

    Raises:
        ValueError: A name is neither a ``PROPULSE_LLM_KEY_*`` nor a Langfuse key variable.
    """
    if any(not _may_override(name) for name in names):
        raise ValueError(
            f"only {KEY_VARIABLE_PREFIX}* and the Langfuse key names go in the override"
        )
    lines = ["services:", "  propulse:", "    environment:"]
    entries = [f"      - {name}" for name in sorted(names)]
    return "".join(f"{line}\n" for line in [*lines, *entries])


def browser_channel(env: Mapping[str, str], platform: str = sys.platform) -> str | None:
    """The browser channel the form driver uses: ``PROPULSE_BROWSER_CHANNEL``, or the default.

    Args:
        env: The companion's own environment.
        platform: ``sys.platform``; Windows defaults to ``msedge``, anything else to ``chrome``.

    Returns:
        ``msedge`` or ``chrome``; ``None`` when the variable names another channel.
    """
    default = WINDOWS_CHANNEL if platform == "win32" else OTHER_CHANNEL
    channel = (env.get(BROWSER_CHANNEL_VAR) or "").strip() or default
    return channel if channel in CHANNELS else None


def upload_root(host_data_dir: Path) -> Path:
    """The only directory the form driver uploads from: the exported packages' folder."""
    return host_data_dir / UPLOAD_DIR_NAME


def _form_driver(
    base: Mapping[str, str],
    policy: HostPolicy,
    launcher_factory: LauncherFactory,
    stop: DriverStop,
    host_data_dir: Path,
) -> FormDriver:
    """The driver the protocol serves; a refused channel leaves every operation unavailable."""
    channel = browser_channel(base)
    if channel is None:
        console.remedy(f"{BROWSER_CHANNEL_VAR} names no supported browser", CHANNEL_REMEDY)
    raw = channel or (base.get(BROWSER_CHANNEL_VAR) or "").strip()
    return FormDriver(
        policy,
        launcher=launcher_factory(raw),
        stop=stop,
        upload_root=upload_root(host_data_dir),
    )


def start(
    *,
    backend_factory: BackendFactory = keyring.get_keyring,
    runner: StartRunner = run_compose,
    stopper: ComposeRunner = run_compose,
    base_env: Mapping[str, str] | None = None,
    providers_path: Path = DEFAULT_PROVIDERS_PATH,
    env_file: Path = ENV_FILE,
    host_policy: HostPolicy = EMPLOYER_ATS,
    launcher_factory: LauncherFactory = visible_launcher,
    open_browser: bool = True,
    probe: Probe = app_answers,
    opener: Opener = default_opener,
) -> int:
    """Start ProPulse: data directory, key, token, protocol server, then Compose.

    When the keychain step fails, its remedy is printed and Compose still runs, in error mode:
    no key, and ``PROPULSE_KEYCHAIN_STATUS`` naming the failure for the app's gate page; no
    token is minted and no protocol server starts, since the app serves only that page. Once
    Compose exits, ``docker compose down`` removes the stopped container, so the key does not
    stay in its settings. While Compose runs, the app's loopback URL is opened in the default
    browser once it answers, once (story 9.1), unless ``open_browser`` is false or
    ``PROPULSE_NO_BROWSER`` is set true in ``base_env`` or ``.env``; a browser that cannot open
    prints the URL instead.

    Args:
        backend_factory: Resolves the keyring backend; ``keyring.get_keyring`` by default.
        runner: Runs Compose with an argv list, a child environment and, when provider keys
            are passed, the names-only override on stdin.
        stopper: Runs ``docker compose down`` once Compose exits, with the same environment.
        base_env: The environment the child inherits; ``os.environ`` by default.
        providers_path: The endpoints file whose keys are passed; the shipped one by default.
        env_file: The project's ``.env``, read only for ``PROPULSE_TRACES_URL``.
        host_policy: The hosts the form driver may open; ``EMPLOYER_ATS``, the employer-ATS
            form hosts, by default. Job boards are refused by name before it is asked.
        launcher_factory: Builds the driver's visible-browser launcher for a channel.
        open_browser: False for ``--no-browser``: the app is not opened.
        probe: Says who answers a URL; a proxy-free GET on loopback by default.
        opener: Opens the app's URL in the default graphical browser, never a console one.

    Returns:
        The process exit code: Compose's own, 1 when the companion refuses to start or when
        Compose ran in error mode and exited 0, or 130 when interrupted. A failing
        ``docker compose down`` is named on stderr and leaves the code unchanged.
    """
    server: CompanionServer | None = None
    exited_env: dict[str, str] | None = None
    stop_driver = DriverStop()
    opening: AppOpening | None = None
    try:
        base = os.environ if base_env is None else base_env
        # The directory is confirmed before key custody: a new key could never open an existing
        # database, so one is minted only when the database is known to be absent.
        prepared = prepare_host_data_dir(base)
        if prepared is None:
            return EXIT_FAILURE
        host_data_dir, database_exists = prepared
        db_key, status, backend = _custody(backend_factory, may_create=not database_exists)
        anthropic_api_key = _cloud_key(backend)
        llm_keys = _llm_keys(backend, providers_path)
        imap = _imap_credentials(backend)
        langfuse = _langfuse_keys(backend, base, env_file)
        token = None if status is not None else secrets.token_urlsafe(TOKEN_BYTES)
        if token is not None:
            driver = _form_driver(base, host_policy, launcher_factory, stop_driver, host_data_dir)
            server = CompanionServer(token, operations(driver, stop_driver.handovers.report))
            server.start()
        env = compose_env(
            base,
            db_key=db_key,
            token=token,
            port=None if server is None else server.port,
            host_data_dir=host_data_dir,
            status=status,
            anthropic_api_key=anthropic_api_key,
            llm_keys=llm_keys,
            imap=imap,
            langfuse=langfuse,
        )
        mode = "" if status is None else f", without a key ({status}): see {APP_URL}"
        protocol = "no protocol" if server is None else f"protocol on 127.0.0.1:{server.port}"
        console.say(f"propulse companion: {protocol}; starting Compose{mode}")
        by_name = [*llm_keys, *(sorted(LANGFUSE_KEY_VARS) if langfuse is not None else [])]
        no_browser = env_setting(NO_BROWSER_VAR, base, env_file)
        if not browser_skipped(no_browser, no_browser=not open_browser):
            opening = AppOpening(APP_URL, probe=probe, opener=opener)
            opening.start()  # a server already on the address is named, and nothing opens
        if by_name:
            override = compose_override(by_name)
            code = runner(list(COMPOSE_OVERRIDE_ARGV), env, stdin=override)
        else:
            code = runner(list(COMPOSE_ARGV), env)
        exited_env = env
        # An error-mode run never counts as a success, even after a clean stop.
        return code if status is None or code != 0 else EXIT_FAILURE
    except FileNotFoundError:
        console.remedy(
            "the docker command was not found", "install Docker Desktop and make sure it is on PATH"
        )
        return EXIT_FAILURE
    except OSError as error:
        console.remedy(
            f"the companion protocol or Docker Compose could not start ({type(error).__name__})",
            "make sure Docker Desktop is running and you may run docker, then start again",
        )
        return EXIT_FAILURE
    except KeyboardInterrupt:
        return EXIT_INTERRUPTED
    finally:
        if opening is not None:
            opening.stop()
        if exited_env is not None:
            compose_down(stopper, exited_env)
        stop_driver.close()  # a handed-over window is closed and named on stderr, then joined
        if server is not None:
            server.stop()
            console.say("propulse companion: stopped")

"""``start``: fetch the key, mint the token, serve the protocol, run Docker Compose (AD-14, AD-29).

The three secrets travel only in the ``env`` of the Compose child process, which is started
from an argv list with no shell. Nothing is written to a file, and no message carries a secret.
The one filesystem write is creating the empty host data directory that Compose mounts at
``/data``; the companion never writes anything inside it.
"""

import os
import secrets
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Final

import keyring
import platformdirs
from keyring.backend import KeyringBackend

from companion import console
from companion.keys import CustodyError, get_or_create_db_key
from companion.protocol import CompanionServer

DB_KEY_VAR: Final = "PROPULSE_DB_KEY"
TOKEN_VAR: Final = "PROPULSE_COMPANION_TOKEN"
URL_VAR: Final = "PROPULSE_COMPANION_URL"
HOST_DATA_DIR_VAR: Final = "PROPULSE_HOST_DATA_DIR"
APP_NAME: Final = "ProPulse"
# Must equal propulse.config.settings.DB_FILE_NAME; a test keeps the two in sync.
DB_FILE_NAME: Final = "propulse.db"
TOKEN_BYTES: Final = 32
CONTAINER_HOST: Final = "host.docker.internal"
# --exit-code-from makes Compose exit with the app's own code (2 or 3 on a boot failure).
COMPOSE_ARGV: Final = ("docker", "compose", "up", "--build", "--exit-code-from", "propulse")
PROJECT_ROOT: Final = Path(__file__).resolve().parents[1]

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

type ComposeRunner = Callable[[list[str], dict[str, str]], int]
type BackendFactory = Callable[[], KeyringBackend]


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


def prepare_host_data_dir(path: Path) -> bool:
    """Create the host data directory if needed; nothing is written inside it.

    Args:
        path: The resolved host data directory.

    Returns:
        ``True`` when it exists, ``False`` after writing a remedy when it could not be created.
    """
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        console.remedy(
            f"the ProPulse data directory could not be created ({type(error).__name__})",
            _DATA_DIR_FIX,
        )
        return False
    return True


def run_compose(argv: list[str], env: dict[str, str]) -> int:
    """Run Compose in the project root as a child process, without a shell.

    On Ctrl+C the child receives the same interrupt and stops its containers, so every interrupt
    keeps waiting for it to finish rather than abandoning it mid-shutdown.

    Args:
        argv: The command, as an argv list.
        env: The child's complete environment, secrets included.

    Returns:
        The child's exit code.
    """
    with subprocess.Popen(argv, env=env, cwd=PROJECT_ROOT) as child:
        while True:
            try:
                return child.wait()
            except KeyboardInterrupt:
                continue


def compose_env(
    base: Mapping[str, str], *, db_key: str, token: str, port: int, host_data_dir: Path
) -> dict[str, str]:
    """Build the Compose child's environment: the parent's, plus the four companion variables.

    Args:
        base: The environment to extend (normally ``os.environ``), which is not modified.
        db_key: The database key from the keychain.
        token: The per-start protocol token.
        port: The protocol server's ephemeral port.
        host_data_dir: The host directory Compose bind-mounts at ``/data``.

    Returns:
        A new mapping for the child process only.
    """
    return {
        **base,
        DB_KEY_VAR: db_key,
        TOKEN_VAR: token,
        URL_VAR: f"http://{CONTAINER_HOST}:{port}",
        HOST_DATA_DIR_VAR: str(host_data_dir),
    }


def start(
    *,
    backend_factory: BackendFactory = keyring.get_keyring,
    runner: ComposeRunner = run_compose,
    base_env: Mapping[str, str] | None = None,
) -> int:
    """Start ProPulse: data directory, key, token, protocol server, then Compose.

    Args:
        backend_factory: Resolves the keyring backend; ``keyring.get_keyring`` by default.
        runner: Runs Compose with an argv list and a child environment.
        base_env: The environment the child inherits; ``os.environ`` by default.

    Returns:
        The process exit code: Compose's own, 1 when the companion refuses to start, or 130
        when interrupted.
    """
    server: CompanionServer | None = None
    try:
        try:
            backend = backend_factory()
        except Exception as error:  # a bad PYTHON_KEYRING_BACKEND raises almost anything
            problem = f"the OS keychain could not be loaded ({type(error).__name__})"
            console.remedy(problem, _LOAD_FIX)
            return EXIT_FAILURE
        base = os.environ if base_env is None else base_env
        host_data_dir = resolve_host_data_dir(base)
        # A new key could never open an existing database, so one is minted only when none exists.
        database_exists = (host_data_dir / DB_FILE_NAME).exists()
        db_key = get_or_create_db_key(backend, may_create=not database_exists)
        if not prepare_host_data_dir(host_data_dir):
            return EXIT_FAILURE
        token = secrets.token_urlsafe(TOKEN_BYTES)
        server = CompanionServer(token)
        server.start()
        env = compose_env(
            base, db_key=db_key, token=token, port=server.port, host_data_dir=host_data_dir
        )
        console.say(f"propulse companion: protocol on 127.0.0.1:{server.port}; starting Compose")
        return runner(list(COMPOSE_ARGV), env)
    except CustodyError as error:
        console.remedy(error.problem, error.remedy)
        return EXIT_FAILURE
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
        if server is not None:
            server.stop()
            console.say("propulse companion: stopped")

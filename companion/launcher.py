"""``start``: fetch the key, mint the token, serve the protocol, run Docker Compose (AD-14, AD-29).

The three secrets travel only in the ``env`` of the Compose child process, which is started
from an argv list with no shell. Nothing is written to a file, and no message carries a secret.
"""

import os
import secrets
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Final

import keyring
from keyring.backend import KeyringBackend

from companion import console
from companion.keys import CustodyError, get_or_create_db_key
from companion.protocol import CompanionServer

DB_KEY_VAR: Final = "PROPULSE_DB_KEY"
TOKEN_VAR: Final = "PROPULSE_COMPANION_TOKEN"
URL_VAR: Final = "PROPULSE_COMPANION_URL"
TOKEN_BYTES: Final = 32
CONTAINER_HOST: Final = "host.docker.internal"
COMPOSE_ARGV: Final = ("docker", "compose", "up", "--build")
PROJECT_ROOT: Final = Path(__file__).resolve().parents[1]

EXIT_FAILURE: Final = 1
EXIT_INTERRUPTED: Final = 130

_LOAD_FIX: Final = (
    "make sure Windows Credential Manager or the macOS login keychain is available, and remove "
    "any PYTHON_KEYRING_BACKEND or keyringrc.cfg override"
)

type ComposeRunner = Callable[[list[str], dict[str, str]], int]
type BackendFactory = Callable[[], KeyringBackend]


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


def compose_env(base: Mapping[str, str], *, db_key: str, token: str, port: int) -> dict[str, str]:
    """Build the Compose child's environment: the parent's, plus the three companion variables.

    Args:
        base: The environment to extend (normally ``os.environ``), which is not modified.
        db_key: The database key from the keychain.
        token: The per-start protocol token.
        port: The protocol server's ephemeral port.

    Returns:
        A new mapping for the child process only.
    """
    return {
        **base,
        DB_KEY_VAR: db_key,
        TOKEN_VAR: token,
        URL_VAR: f"http://{CONTAINER_HOST}:{port}",
    }


def start(
    *,
    backend_factory: BackendFactory = keyring.get_keyring,
    runner: ComposeRunner = run_compose,
    base_env: Mapping[str, str] | None = None,
) -> int:
    """Start ProPulse: key, token, protocol server, then ``docker compose up --build``.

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
        db_key = get_or_create_db_key(backend)
        token = secrets.token_urlsafe(TOKEN_BYTES)
        server = CompanionServer(token)
        server.start()
        env = compose_env(
            os.environ if base_env is None else base_env,
            db_key=db_key,
            token=token,
            port=server.port,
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

"""The container files carry no secret, bind loopback only, and reach the host by name."""

import re
import tomllib
from pathlib import Path

from companion import launcher
from propulse.api import server
from propulse.api.app import PRECONDITIONS_MESSAGE
from propulse.config.employers import DEFAULT_EMPLOYERS_PATH
from propulse.config.settings import DEFAULT_DATA_DIR, Settings
from propulse.main import PORT_REMEDY

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE = REPO_ROOT / "docker-compose.yml"
DOCKERFILE = REPO_ROOT / "Dockerfile"
ENV_EXAMPLE = REPO_ROOT / ".env.example"
DOCKERIGNORE = REPO_ROOT / ".dockerignore"
PASSED_THROUGH = ("PROPULSE_DB_KEY", "PROPULSE_COMPANION_TOKEN", "PROPULSE_COMPANION_URL")


def _lines(path: Path) -> list[str]:
    return [line.strip() for line in path.read_text(encoding="utf-8").splitlines()]


def _content(path: Path) -> list[str]:
    return [line for line in _lines(path) if line and not line.startswith("#")]


def test_compose_passes_the_three_variables_by_name_only() -> None:
    lines = _content(COMPOSE)

    for name in PASSED_THROUGH:
        assert f"- {name}" in lines
        assert not any(re.search(rf"\b{name}\s*[=:]", line) for line in lines)


def test_compose_binds_loopback_and_maps_the_host_gateway() -> None:
    lines = _content(COMPOSE)
    ports = [line for line in lines if re.fullmatch(r'- "?[\d.]*:?\d+:\d+"?', line)]

    assert ports == ['- "127.0.0.1:8000:8000"']
    assert '- "host.docker.internal:host-gateway"' in lines
    assert "extra_hosts:" in lines


def test_compose_defines_a_single_service_and_no_env_file() -> None:
    text = COMPOSE.read_text(encoding="utf-8")
    services = re.findall(r"^  (\w[\w-]*):$", text, flags=re.MULTILINE)

    assert services == ["propulse"]
    assert "env_file" not in text
    assert "--env-file" not in text


def test_dockerfile_runs_non_root_with_runtime_deps_only() -> None:
    lines = _content(DOCKERFILE)
    stages = [line for line in lines if line.startswith("FROM ")]

    assert stages == ["FROM node:22-slim AS frontend", "FROM python:3.13-slim-trixie"]
    assert "RUN uv sync --locked --no-default-groups --no-install-project" in lines
    assert any(line.startswith("USER ") and "root" not in line for line in lines)
    assert lines[-1] == 'ENTRYPOINT ["python", "-m", "propulse.main"]'
    assert not any("PROPULSE_" in line for line in lines)
    assert not any("companion" in line for line in lines)


def test_env_example_holds_no_values() -> None:
    for line in _content(ENV_EXAMPLE):
        name, _, value = line.partition("=")
        assert value == "", line
        assert name not in PASSED_THROUGH


def test_dockerignore_keeps_secrets_and_the_companion_out() -> None:
    lines = _content(DOCKERIGNORE)

    assert lines[0] == "*"
    assert set(line for line in lines if line.startswith("!")) == {
        "!pyproject.toml",
        "!uv.lock",
        "!propulse/",
        "!frontend/",
    }


def test_dockerignore_keeps_node_modules_and_a_local_build_out() -> None:
    lines = _content(DOCKERIGNORE)

    assert "**/node_modules" in lines
    assert "frontend/dist" in lines


def test_dockerfile_builds_the_frontend_and_ships_only_its_dist() -> None:
    lines = _content(DOCKERFILE)
    final = lines.index("FROM python:3.13-slim-trixie")
    build, runtime = lines[:final], lines[final:]

    assert "RUN npm ci --no-audit --no-fund" in build
    assert "RUN npm run build" in build
    assert "COPY --from=frontend /frontend/dist ./frontend/dist" in runtime
    assert not any("node_modules" in line or line.startswith("RUN npm") for line in runtime)


def test_git_ignores_node_modules_and_builds() -> None:
    lines = _content(REPO_ROOT / ".gitignore")

    assert "node_modules/" in lines
    assert "dist/" in lines


def test_compose_drops_capabilities_and_privilege_escalation() -> None:
    lines = _content(COMPOSE)

    assert lines[lines.index("cap_drop:") + 1] == "- ALL"
    assert lines[lines.index("security_opt:") + 1] == '- "no-new-privileges:true"'


HOST_DATA_MOUNT = (
    '- "${PROPULSE_HOST_DATA_DIR:?start ProPulse with uv run python -m companion start}:/data"'
)
CONFIG_MOUNT = '- "./config:/app/config:ro"'


def test_compose_bind_mounts_the_host_data_dir_at_data() -> None:
    lines = _content(COMPOSE)
    volumes = lines[lines.index("volumes:") + 1 :]
    mounts = [line for line in volumes if line.startswith("- ") and ":/" in line]

    assert lines.count("volumes:") == 1
    assert mounts == [HOST_DATA_MOUNT, CONFIG_MOUNT]


def test_the_employer_registry_is_mounted_read_only_where_the_settings_look() -> None:
    lines = _content(DOCKERFILE)

    # /app is the image's WORKDIR and the package is copied to /app/propulse, so the default
    # path, config/ at the project root, is /app/config/employers.toml in the container.
    assert "WORKDIR /app" in lines
    assert "COPY propulse ./propulse" in lines
    assert DEFAULT_EMPLOYERS_PATH == REPO_ROOT / "config" / "employers.toml"
    assert Settings.model_fields["employers_path"].default == DEFAULT_EMPLOYERS_PATH
    assert CONFIG_MOUNT in _content(COMPOSE)
    assert not any("config" in line for line in _content(DOCKERIGNORE))  # never in the image


def test_git_ignores_the_real_registry_and_keeps_the_example() -> None:
    lines = _content(REPO_ROOT / ".gitignore")

    assert "config/employers.toml" in lines
    assert (REPO_ROOT / "config" / "employers.example.toml").is_file()


MOUNT_PATTERN = re.compile(r'- "\$\{(?P<name>\w+):\?[^}]+\}:(?P<target>/[^"]*)"')


def test_compose_mount_matches_the_launcher_and_the_settings() -> None:
    matches = [m for line in _content(COMPOSE) if (m := MOUNT_PATTERN.fullmatch(line))]
    assert len(matches) == 1
    [match] = matches
    assert match.group("name") == launcher.HOST_DATA_DIR_VAR
    assert match.group("target") == DEFAULT_DATA_DIR.as_posix()
    assert Settings.model_fields["data_dir"].default == DEFAULT_DATA_DIR


def test_compose_defines_no_named_volume() -> None:
    text = COMPOSE.read_text(encoding="utf-8")

    assert re.search(r"^volumes:", text, flags=re.MULTILINE) is None


def test_compose_passes_the_host_data_dir_by_name() -> None:
    lines = _content(COMPOSE)

    assert "- PROPULSE_HOST_DATA_DIR" in lines
    assert not any(re.search(r"PROPULSE_HOST_DATA_DIR\s*=", line) for line in lines)


def test_no_container_file_runs_alembic() -> None:
    for path in (COMPOSE, DOCKERFILE):
        assert "alembic" not in path.read_text(encoding="utf-8").lower()


GATE_PASSED_THROUGH = (
    "PROPULSE_KEYCHAIN_STATUS",
    "OLLAMA_BASE_URL",
    "LMSTUDIO_BASE_URL",
    "PROPULSE_CV_SOURCE",
)


def test_compose_passes_the_gate_variables_by_name_only() -> None:
    lines = _content(COMPOSE)

    for name in GATE_PASSED_THROUGH:
        assert f"- {name}" in lines
        assert not any(re.search(rf"\b{name}\s*[=:]", line) for line in lines)
    assert launcher.KEYCHAIN_STATUS_VAR == "PROPULSE_KEYCHAIN_STATUS"


def test_the_default_inference_address_is_the_mapped_host_gateway() -> None:
    lines = _content(COMPOSE)
    default = Settings.model_fields["ollama_base_url"].default

    assert '- "host.docker.internal:host-gateway"' in lines
    assert default == "http://host.docker.internal:11434"
    lmstudio = Settings.model_fields["lmstudio_base_url"].default
    assert lmstudio == "http://host.docker.internal:1234"
    assert launcher.CONTAINER_HOST == "host.docker.internal"


def test_env_example_documents_the_gate_settings_without_values() -> None:
    names = [line.partition("=")[0] for line in _content(ENV_EXAMPLE)]

    assert "OLLAMA_BASE_URL" in names
    assert "LMSTUDIO_BASE_URL" in names
    assert "PROPULSE_CV_SOURCE" in names


CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"


def test_the_server_port_matches_compose_ci_and_every_message() -> None:
    port = server.PORT
    lines = _content(COMPOSE)

    assert f'- "127.0.0.1:{port}:{port}"' in lines
    assert f"-p 127.0.0.1:{port}:{port}" in CI_WORKFLOW.read_text(encoding="utf-8")
    assert f"http://127.0.0.1:{port}/" in CI_WORKFLOW.read_text(encoding="utf-8")
    assert server.APP_URL == launcher.APP_URL == f"http://127.0.0.1:{port}"
    assert server.APP_URL in PRECONDITIONS_MESSAGE
    assert f"port {port} " in PORT_REMEDY


def test_the_image_user_has_a_pinned_uid_that_ci_makes_the_mount_writable_for() -> None:
    text = DOCKERFILE.read_text(encoding="utf-8")
    uid = re.search(r"useradd [^\n]*--uid (\d+)", text)
    gid = re.search(r"groupadd [^\n]*--gid (\d+)", text)

    assert uid is not None
    assert gid is not None
    assert int(uid.group(1)) >= 10000  # clear of the host's own users
    assert f"chown {uid.group(1)}:{gid.group(1)} " in CI_WORKFLOW.read_text(encoding="utf-8")


def test_ci_boots_the_image_with_a_key_on_a_bind_mount_and_stops_it_cleanly() -> None:
    text = CI_WORKFLOW.read_text(encoding="utf-8")

    assert '-e PROPULSE_DB_KEY -v "$data:/data"' in text
    assert 'PROPULSE_DB_KEY="$(openssl rand -hex 32)"' in text
    assert "docker stop --time 30 propulse-keyed" in text
    assert """{{.State.ExitCode}}' propulse-keyed)" = "0\"""" in text
    assert 'echo "$PROPULSE_DB_KEY' not in text


def test_every_ci_curl_has_a_deadline() -> None:
    lines = [line for line in _lines(CI_WORKFLOW) if "curl " in line]

    assert lines
    assert all("--max-time " in line for line in lines)


def test_ruff_excludes_the_tool_folders_without_relying_on_git() -> None:
    ruff = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["ruff"]

    assert {".claude", "_bmad", "_bmad-output"} <= set(ruff["extend-exclude"])


def test_env_example_says_the_data_directories_do_not_belong_in_it() -> None:
    comments = " ".join(line for line in _lines(ENV_EXAMPLE) if line.startswith("#"))
    names = [line.partition("=")[0] for line in _content(ENV_EXAMPLE)]

    assert "PROPULSE_DATA_DIR and PROPULSE_HOST_DATA_DIR do not belong here" in comments
    assert "PROPULSE_DATA_DIR" not in names
    assert "PROPULSE_HOST_DATA_DIR" not in names


def test_compose_passes_the_tracing_settings_by_name_and_never_the_langfuse_keys() -> None:
    lines = _content(COMPOSE)

    for name in ("PROPULSE_TRACES_URL", "PROPULSE_TRACES_CONTENT"):
        assert f"- {name}" in lines
        assert not any(re.search(rf"\b{name}\s*[=:]", line) for line in lines)
    for secret in launcher.LANGFUSE_KEY_VARS:  # the companion's stdin override names them
        assert not any(secret in line for line in lines)
    names = [line.partition("=")[0] for line in _content(ENV_EXAMPLE)]
    assert {"PROPULSE_TRACES_URL", "PROPULSE_TRACES_CONTENT"} <= set(names)
    assert not launcher.LANGFUSE_KEY_VARS & set(names)


def test_playwright_is_a_companion_dependency_and_never_reaches_the_image() -> None:
    project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    runtime = project["project"]["dependencies"]
    groups = project["dependency-groups"]

    assert not any(spec.lower().startswith("playwright") for spec in runtime)
    assert [spec for spec in groups["companion"] if spec.startswith("playwright")] == [
        "playwright==1.63.0"
    ]
    assert not any(spec.startswith("playwright") for spec in groups["dev"])
    # The image installs the runtime dependencies only: no companion group, so no Playwright.
    assert "RUN uv sync --locked --no-default-groups --no-install-project" in _content(DOCKERFILE)
    lock = (REPO_ROOT / "uv.lock").read_text(encoding="utf-8")
    assert 'name = "playwright"\nversion = "1.63.0"' in lock


def test_no_step_downloads_a_browser() -> None:
    for path in (CI_WORKFLOW, DOCKERFILE):
        assert not any("playwright install" in line for line in _content(path)), path


def test_ci_runs_the_browser_tests_headed_on_the_installed_chrome() -> None:
    text = CI_WORKFLOW.read_text(encoding="utf-8")

    assert "xvfb-run --auto-servernum uv run --locked pytest -m browser --no-cov" in text
    assert "PROPULSE_BROWSER_CHANNEL: chrome" in text
    assert "propulse/adapters/driver" in text  # mypy --strict covers the client


def test_the_browser_channel_is_documented_but_never_passed_to_the_container() -> None:
    comments = " ".join(line for line in _lines(ENV_EXAMPLE) if line.startswith("#"))

    assert launcher.BROWSER_CHANNEL_VAR in comments
    assert launcher.BROWSER_CHANNEL_VAR not in [
        line.partition("=")[0] for line in _content(ENV_EXAMPLE)
    ]
    assert launcher.BROWSER_CHANNEL_VAR not in COMPOSE.read_text(encoding="utf-8")

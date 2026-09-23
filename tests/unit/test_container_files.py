"""The container files carry no secret, bind loopback only, and reach the host by name."""

import re
from pathlib import Path

from companion import launcher
from propulse.config.settings import DEFAULT_DATA_DIR, Settings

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

    assert lines[0] == "FROM python:3.13-slim-trixie"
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
    }


def test_compose_drops_capabilities_and_privilege_escalation() -> None:
    lines = _content(COMPOSE)

    assert lines[lines.index("cap_drop:") + 1] == "- ALL"
    assert lines[lines.index("security_opt:") + 1] == '- "no-new-privileges:true"'


HOST_DATA_MOUNT = (
    '- "${PROPULSE_HOST_DATA_DIR:?start ProPulse with uv run python -m companion start}:/data"'
)


def test_compose_bind_mounts_the_host_data_dir_at_data() -> None:
    lines = _content(COMPOSE)
    volumes = lines[lines.index("volumes:") + 1 :]
    mounts = [line for line in volumes if line.startswith("- ") and ":/" in line]

    assert lines.count("volumes:") == 1
    assert mounts == [HOST_DATA_MOUNT]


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

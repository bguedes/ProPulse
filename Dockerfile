# syntax=docker/dockerfile:1
# ProPulse application container. Runtime dependencies only: no dev group, no companion group,
# so keyring never reaches the image. Secrets arrive at run time through the process
# environment set by the host companion; none is ever baked into a layer (AD-14).
FROM python:3.13-slim-trixie

COPY --from=ghcr.io/astral-sh/uv:0.12.10 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN groupadd --system propulse \
    && useradd --system --gid propulse --no-create-home --home-dir /app propulse

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-default-groups --no-install-project

COPY propulse ./propulse

ENV PATH="/app/.venv/bin:${PATH}"
USER propulse
EXPOSE 8000

ENTRYPOINT ["python", "-m", "propulse.main"]

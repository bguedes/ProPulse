# syntax=docker/dockerfile:1
# ProPulse application container. Runtime dependencies only: no dev group, no companion group,
# so keyring never reaches the image. Secrets arrive at run time through the process
# environment set by the host companion; none is ever baked into a layer (AD-14).

# The frontend (story 2.5) is built in its own stage; only its dist/ reaches the image, where
# FastAPI serves it from the app's origin. Neither Node nor node_modules is in the final image.
FROM node:22-slim AS frontend

WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.13-slim-trixie

COPY --from=ghcr.io/astral-sh/uv:0.12.10 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# A pinned uid and gid, so a bind-mounted data directory can be made writable for this user.
RUN groupadd --system --gid 10001 propulse \
    && useradd --system --uid 10001 --gid propulse --no-create-home --home-dir /app propulse

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-default-groups --no-install-project

COPY propulse ./propulse
COPY --from=frontend /frontend/dist ./frontend/dist

ENV PATH="/app/.venv/bin:${PATH}"
USER propulse
EXPOSE 8000

ENTRYPOINT ["python", "-m", "propulse.main"]

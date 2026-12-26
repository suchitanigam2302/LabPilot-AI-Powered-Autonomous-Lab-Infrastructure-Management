# One recipe for every Python service. PACKAGE is the workspace package to install.
FROM ghcr.io/astral-sh/uv:0.11.26 AS uv

FROM python:3.12-slim
COPY --from=uv /uv /usr/local/bin/uv
RUN useradd --create-home --uid 10001 app && mkdir /app && chown app /app
USER app
WORKDIR /app
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1 PATH=/app/.venv/bin:$PATH
ARG PACKAGE

# Dependencies are a separate layer, so code changes rebuild quickly.
COPY --chown=app pyproject.toml uv.lock ./
COPY --chown=app packages/contracts/pyproject.toml packages/contracts/
COPY --chown=app packages/process-catalog/pyproject.toml packages/process-catalog/
COPY --chown=app packages/action-catalog/pyproject.toml packages/action-catalog/
COPY --chown=app tools/agent-simulator/pyproject.toml tools/agent-simulator/
COPY --chown=app apps/server/pyproject.toml apps/server/
COPY --chown=app apps/mcp-server/pyproject.toml apps/mcp-server/
COPY --chown=app apps/agent/pyproject.toml apps/agent/
COPY --chown=app apps/executor/pyproject.toml apps/executor/
RUN uv sync --frozen --no-dev --no-install-workspace --package "$PACKAGE" --no-cache

COPY --chown=app packages packages
COPY --chown=app apps/server apps/server
COPY --chown=app apps/mcp-server apps/mcp-server
RUN uv sync --frozen --no-dev --package "$PACKAGE" --no-cache

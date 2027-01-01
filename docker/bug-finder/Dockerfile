FROM ghcr.io/astral-sh/uv:0.13.15 AS uv

FROM python:3.12-slim AS build
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never uv sync --frozen --no-dev --no-cache

FROM python:3.12-slim
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY --from=build /app/pyproject.toml /app/uv.lock /app/
COPY src /app/src
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOME=/tmp
USER 1000:1000
# Last, so a new commit rebuilds only this layer. A saved record names the code that made it.
ARG BF_COMMIT=unknown
ENV BF_COMMIT=${BF_COMMIT}
ENTRYPOINT ["python", "-m", "src.orchestrator.cli"]

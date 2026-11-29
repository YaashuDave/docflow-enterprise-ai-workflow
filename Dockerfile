# One image, two roles (API or MCP tool server), selected by the container command.
FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY --from=ghcr.io/astral-sh/uv:0.8.22 /uv /usr/local/bin/uv
WORKDIR /app

# dependency layer (cached unless the lockfile changes)
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
COPY datasets ./datasets
RUN uv sync --frozen --no-dev && useradd --create-home --uid 10001 app && mkdir -p /app/runs /app/var && chown -R app /app/runs /app/var
USER app
ENV PATH="/app/.venv/bin:$PATH"
EXPOSE 8000 8765
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8000/healthz')" || exit 1
CMD ["uvicorn", "docflow.api.app:app", "--host", "0.0.0.0", "--port", "8000"]

FROM python:3.12-slim-bookworm

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.11.21 /uv /usr/local/bin/uv

WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE THIRD_PARTY_NOTICES.md ./
COPY LICENSES ./LICENSES
COPY src ./src

RUN uv sync --frozen --no-dev \
    && useradd --create-home --uid 10001 --user-group --shell /usr/sbin/nologin patchloop \
    && mkdir -p /data/demo \
    && chown -R patchloop:patchloop /data /app

ENV PATH="/app/.venv/bin:$PATH" \
    PATCHLOOP_DEMO_MODE=1 \
    PATCHLOOP_DB_PATH=/data/tasks.sqlite3 \
    PATCHLOOP_DEMO_ROOT=/data/demo \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

USER patchloop
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"
CMD ["uvicorn", "patchloop.api.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]

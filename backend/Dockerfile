# Backend image for Railway (and docker compose). Build context is this directory.
#
# Stage 1 resolves dependencies with uv into /app/.venv. Stage 2 copies only that venv and the
# application, then warms the retrieval engine: the embedding model is downloaded and the
# Qdrant index is built at build time, so a cold start only opens files on disk.

ARG PYTHON_VERSION=3.12

FROM python:${PYTHON_VERSION}-slim AS builder
COPY --from=ghcr.io/astral-sh/uv:0.8 /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /app

# Dependencies first, so this layer is reused until the lockfile changes.
COPY pyproject.toml uv.lock* ./
RUN --mount=type=cache,target=/root/.cache/uv \
    if [ -f uv.lock ]; then \
        uv sync --frozen --no-dev --no-install-project; \
    else \
        echo "uv.lock not found, resolving without a lockfile" >&2; \
        uv sync --no-dev --no-install-project; \
    fi

FROM python:${PYTHON_VERSION}-slim AS runtime
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/app/.venv/bin:$PATH" \
    RAG_EMBEDDING_CACHE_DIR=/app/.cache/fastembed \
    HF_HOME=/app/.cache/huggingface
WORKDIR /app

RUN useradd --system --create-home --uid 10001 nimbus
COPY --from=builder --chown=nimbus:nimbus /app/.venv /app/.venv
COPY --chown=nimbus:nimbus app ./app
COPY --chown=nimbus:nimbus scripts ./scripts
COPY --chown=nimbus:nimbus data ./data
RUN mkdir -p /app/.cache && chown -R nimbus:nimbus /app/.cache /app/data

USER nimbus

# Warm the embedding model and the on-disk index. This step fails soft: with no network at
# build time the image still builds, and the API downloads the model and builds the index
# on first start instead (slower cold start, same behavior).
RUN python -m scripts.ingest \
    || echo "WARNING: index warm-up failed at build time; the API will build the index at startup" >&2

EXPOSE 8000

# Railway injects PORT. Proxy headers make request scheme and client address correct behind
# its edge proxy.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]

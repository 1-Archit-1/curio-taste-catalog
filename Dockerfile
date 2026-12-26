# Multi-stage image for the api, worker, and migrate services.
# Stage 1 builds the React + Vite control-plane SPA; Node is not present in the runtime image.
FROM node:22-slim AS frontend-builder

WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# Stage 2: Python-only runtime image.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.12.19 /uv /bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1 \
    FRONTEND_DIST_DIR=/app/frontend/dist

WORKDIR /app

# Dependencies first, for layer caching.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

COPY src ./src
RUN uv sync --locked --no-dev

COPY --from=frontend-builder /frontend/dist /app/frontend/dist

RUN useradd --system --uid 10001 curio
# Embedding model files are downloaded here on first use, not baked into the image (ADR 0011).
# Compose mounts a volume at this path; a new named volume copies this directory's ownership.
ENV EMBEDDING_CACHE_DIR=/var/cache/curio/models
RUN mkdir -p "$EMBEDDING_CACHE_DIR" && chown curio "$EMBEDDING_CACHE_DIR"
USER curio

ENV PATH="/app/.venv/bin:$PATH"
EXPOSE 8000
CMD ["uvicorn", "--factory", "curio.api.app:create_app", "--host", "0.0.0.0", "--port", "8000"]

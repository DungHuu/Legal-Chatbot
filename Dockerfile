# ── Stage 1: Frontend build ──────────────────────────────
FROM node:20-alpine AS frontend

WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --ignore-scripts
COPY frontend/ .
RUN npm run build


# ── Stage 2: Python builder ──────────────────────────────
FROM python:3.11-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY --from=ghcr.io/astral-sh/uv:latest /uv /bin/uv

WORKDIR /app

# Install dependencies first (layer caching)
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# Install project with all extras including voice (edge-tts, websockets)
COPY src/ src/
RUN uv sync --frozen --no-dev \
        --extra prod \
        --extra anthropic \
        --extra redis \
        --extra rerank \
        --extra voice


# ── Stage 3: ONNX model export (cached as Docker layer) ──
FROM builder AS model-builder

ENV PATH="/app/.venv/bin:$PATH"

COPY scripts/ scripts/

# Export ONNX INT8 model at build time (cached in Docker layer)
# Skip if SKIP_MODEL_EXPORT=1 (e.g. when model is mounted via volume)
ARG SKIP_MODEL_EXPORT=0
ARG RERANK_SOURCE_MODEL=nreimers/mmarco-mMiniLMv2-L6-H384-v1
RUN if [ "$SKIP_MODEL_EXPORT" = "0" ]; then \
        python scripts/export_reranker_onnx.py \
            --model "$RERANK_SOURCE_MODEL" \
            --output models/reranker-onnx; \
    else \
        mkdir -p models/reranker-onnx/int8; \
    fi


# ── Stage 4: Runtime ─────────────────────────────────────
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"

RUN groupadd --gid 1000 appuser && \
    useradd --uid 1000 --gid appuser --no-create-home appuser

WORKDIR /app

# Copy virtual environment from builder
COPY --from=builder /app/.venv .venv/

# Copy application files (least → most frequently changed)
COPY sql/ sql/
COPY static/ static/
COPY --from=frontend /static/ static/
COPY scripts/ scripts/
COPY src/ src/

# Copy pre-built ONNX model from model-builder stage
COPY --from=model-builder /app/models/ models/

RUN chown -R appuser:appuser /app

USER appuser

EXPOSE 5000

HEALTHCHECK --interval=30s --timeout=10s --start-period=120s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:5000/api/health')" || exit 1

ENTRYPOINT ["scripts/entrypoint.sh"]
CMD ["uvicorn", \
     "chatbot_viva.api.main:app", \
     "--host", "0.0.0.0", \
     "--port", "5000", \
     "--workers", "1", \
     "--timeout-keep-alive", "120", \
     "--access-log", \
     "--log-level", "info"]

#!/bin/bash
set -e

MODEL_DIR="${RERANK_CROSS_ENCODER_MODEL:-models/reranker-onnx/int8}"

# ── Auto-export ONNX model if not present ────────────────────
if [ "$RERANK_BACKEND" = "cross-encoder" ] && [ ! -d "$MODEL_DIR" ] || [ -z "$(ls -A "$MODEL_DIR" 2>/dev/null)" ]; then
    echo "══════════════════════════════════════════════════════"
    echo "  Reranker ONNX model not found at: $MODEL_DIR"
    echo "  Exporting now (one-time, ~2-5 min)..."
    echo "══════════════════════════════════════════════════════"
    python scripts/export_reranker_onnx.py \
        --model "${RERANK_SOURCE_MODEL:-nreimers/mmarco-mMiniLMv2-L6-H384-v1}" \
        --output "$(dirname "$MODEL_DIR")"
    echo "══════════════════════════════════════════════════════"
    echo "  Export complete. Model saved to: $MODEL_DIR"
    echo "══════════════════════════════════════════════════════"
fi

# ── Auto-migrate DB schema ───────────────────────────────────
if [ -n "$DATABASE_URL" ] && [ -f sql/init.sql ]; then
    echo "  Applying DB schema (idempotent)..."
    python -c "
import psycopg
with psycopg.connect('$DATABASE_URL') as conn:
    conn.execute(open('sql/init.sql').read())
    conn.commit()
    print('  DB schema applied successfully.')
" 2>&1 || echo "  WARNING: DB schema migration failed (non-fatal)"
fi

# ── Start the application ────────────────────────────────────
exec "$@"

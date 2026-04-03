"""
File context helpers for chat pipeline.

Two responsibilities:
  1. get_file_context()      — fetch relevant file content to inject into LLM context.
                               Dùng Qdrant semantic search nếu có chunks, fallback về
                               parsed_text từ PostgreSQL nếu không có.
  2. mark_files_attached()   — mark pending files as permanent (clear expires_at) and
                               return their metadata to embed in the message JSONB.
"""
from __future__ import annotations

import logging
from typing import Optional

from chatbot_viva.core.db import get_db_pool

logger = logging.getLogger(__name__)


def get_file_context(
    conv_id: Optional[str],
    user_id: Optional[str],
    query: str = "",
) -> str:
    """
    Return a single string containing relevant file content for this conversation.

    Ưu tiên Qdrant semantic search (nếu có query + chunks tồn tại).
    Fallback về toàn bộ parsed_text từ PostgreSQL nếu:
      - Không có query
      - Qdrant không trả kết quả (crash recovery, file mới upload chưa kịp embed)

    Returns empty string if conv_id / user_id are missing or no files exist.
    """
    if not conv_id or not user_id:
        return ""

    # ── Qdrant semantic search (nếu có query) ──
    if query:
        chunks = _search_qdrant(conv_id, query)
        if chunks:
            context = _format_chunks(chunks)
            logger.debug(
                "File context (Qdrant): %d chunks for conv=%s  total_chars=%d",
                len(chunks), conv_id, len(context),
            )
            return context

    # ── Fallback: toàn bộ parsed_text từ PostgreSQL ──
    return _fetch_full_context(conv_id, user_id)


def _search_qdrant(conv_id: str, query: str) -> list[str]:
    """Tìm chunks liên quan trong Qdrant. Trả [] nếu lỗi hoặc không có kết quả."""
    try:
        from chatbot_viva.upfile.upload_vectorstore import search_chunks
        return search_chunks(conv_id=conv_id, query=query)
    except Exception as e:
        logger.warning("Qdrant search failed, will fallback to PG: %s", e)
        return []


def _fetch_full_context(conv_id: str, user_id: str) -> str:
    """Lấy toàn bộ parsed_text từ PostgreSQL (hành vi cũ)."""
    pool = get_db_pool()
    with pool.connection() as conn:
        rows = conn.execute(
            """
            SELECT filename, parsed_text
            FROM conversation_uploads
            WHERE conv_id = %s
              AND user_id = %s::uuid
              AND (expires_at IS NULL OR expires_at > NOW())
            ORDER BY created_at
            """,
            [conv_id, user_id],
        ).fetchall()

    if not rows:
        return ""

    parts = [f"--- Nội dung file: {filename} ---\n{parsed_text}"
             for filename, parsed_text in rows]
    context = "\n\n".join(parts)
    logger.debug(
        "File context (PG fallback): %d file(s) for conv=%s  total_chars=%d",
        len(rows), conv_id, len(context),
    )
    return context


def _format_chunks(chunks: list[str]) -> str:
    """Ghép các chunks thành chuỗi context để inject vào prompt."""
    return "\n\n---\n\n".join(chunks)


def has_uploaded_files(conv_id: Optional[str], user_id: Optional[str]) -> bool:
    """Kiểm tra nhanh xem conversation có file nào đang hợp lệ không."""
    if not conv_id or not user_id:
        return False
    pool = get_db_pool()
    with pool.connection() as conn:
        row = conn.execute(
            """
            SELECT 1 FROM conversation_uploads
            WHERE conv_id = %s
              AND user_id = %s::uuid
              AND (expires_at IS NULL OR expires_at > NOW())
            LIMIT 1
            """,
            [conv_id, user_id],
        ).fetchone()
    return row is not None


def mark_files_attached(conv_id: Optional[str], user_id: Optional[str]) -> list[dict]:
    """
    Mark all pending files in this conversation as permanent (expires_at = NULL).

    Returns a list of attachment metadata dicts to embed in the message JSONB:
        [{ "file_id": str, "filename": str, "mime_type": str, "file_size": int }, ...]

    Only pending files (expires_at IS NOT NULL AND expires_at > NOW()) are affected —
    already-permanent files are untouched.
    """
    if not conv_id or not user_id:
        return []

    pool = get_db_pool()
    with pool.connection() as conn:
        rows = conn.execute(
            """
            UPDATE conversation_uploads
            SET expires_at = NULL
            WHERE conv_id = %s
              AND user_id = %s::uuid
              AND expires_at IS NOT NULL
              AND expires_at > NOW()
            RETURNING file_id, filename, mime_type, file_size
            """,
            [conv_id, user_id],
        ).fetchall()
        conn.commit()

    attachments = [
        {
            "file_id": str(row[0]),
            "filename": row[1],
            "mime_type": row[2],
            "file_size": row[3],
        }
        for row in rows
    ]

    if attachments:
        logger.info(
            "Marked %d file(s) as attached: conv=%s  files=%s",
            len(attachments), conv_id, [a["filename"] for a in attachments],
        )

    return attachments

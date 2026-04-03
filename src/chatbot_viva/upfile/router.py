"""
FastAPI router for file upload.

Endpoints:
  POST /api/upload               — upload a file, returns file_id
  GET  /api/files/{file_id}/raw  — serve raw bytes of an uploaded file
  GET  /api/files/{file_id}/text — serve parsed text of an uploaded file
"""
from __future__ import annotations

import datetime
import logging

from fastapi import APIRouter, Depends, Form, HTTPException, UploadFile, File
from fastapi.responses import JSONResponse, Response

from chatbot_viva.core.db import get_db_pool
from chatbot_viva.core.dependencies import get_current_user, AuthUser  # AuthUser used by upload endpoint
from chatbot_viva.upfile.file_parser import parse_file, MAX_FILE_SIZE, ALLOWED_EXTENSIONS
from chatbot_viva.upfile.image_processor import ALLOWED_IMAGE_EXTENSIONS

router = APIRouter()
log = logging.getLogger(__name__)

# TTL for pending files (not yet attached to a message)
_PENDING_TTL_HOURS = 1

_MIME_MAP: dict[str, str] = {
    "pdf":  "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "txt":  "text/plain",
    "csv":  "text/csv",
    "md":   "text/markdown",
    "png":  "image/png",
    "jpg":  "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
}


def _lazy_delete_expired(conn) -> list[str]:
    """Delete pending files whose TTL has expired. Returns list of deleted file_ids."""
    rows = conn.execute(
        """
        DELETE FROM conversation_uploads
        WHERE expires_at IS NOT NULL AND expires_at < NOW()
        RETURNING file_id::text
        """
    ).fetchall()
    return [r[0] for r in rows]


def _ensure_conversation_exists(conn, conv_id: str, user_id: str) -> None:
    """Create a bare conversation row if it doesn't exist yet (client-generated conv_id)."""
    conn.execute(
        """
        INSERT INTO conversations (id, title, created_at, updated_at, message_count, messages, user_id)
        VALUES (%s, '', NOW(), NOW(), 0, '[]'::jsonb, %s::uuid)
        ON CONFLICT (id) DO NOTHING
        """,
        [conv_id, user_id],
    )


@router.post("/api/upload")
async def upload_file(
    file: UploadFile = File(...),
    conv_id: str = Form(...),
    user: AuthUser = Depends(get_current_user),
):
    """
    Upload a file to use as context in a conversation.

    - Validates extension and file size.
    - Parses content to plain text (PDF, DOCX, TXT, CSV, MD) or
      sends image to Vision LLM for text extraction (PNG, JPG, WEBP).
    - Stores result in conversation_uploads with a 1-hour TTL (pending state).
    - TTL is cleared when the file is attached to a message.
    """
    filename = file.filename or "file"
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""

    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Định dạng '.{ext}' không hỗ trợ. "
                f"Cho phép: {', '.join(sorted(ALLOWED_EXTENSIONS))}"
            ),
        )

    content = await file.read()

    if len(content) > MAX_FILE_SIZE:
        raise HTTPException(
            status_code=400,
            detail=f"File quá lớn. Tối đa {MAX_FILE_SIZE // (1024 * 1024)}MB.",
        )

    try:
        parsed_text = parse_file(content, filename)
    except RuntimeError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        log.error("Unexpected parse error (%s): %s", filename, e, exc_info=True)
        raise HTTPException(status_code=422, detail="Không thể đọc nội dung file.")

    if not parsed_text.strip():
        raise HTTPException(
            status_code=422,
            detail="File không có nội dung văn bản có thể đọc được.",
        )

    mime_type = _MIME_MAP.get(ext, "application/octet-stream")
    is_image = ext in ALLOWED_IMAGE_EXTENSIONS
    raw_data = content
    expires_at = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=_PENDING_TTL_HOURS)

    pool = get_db_pool()
    with pool.connection() as conn:
        expired_ids = _lazy_delete_expired(conn)
        _ensure_conversation_exists(conn, conv_id, user.id)
        row = conn.execute(
            """
            INSERT INTO conversation_uploads
                (conv_id, user_id, filename, mime_type, file_size, parsed_text, raw_data, expires_at)
            VALUES (%s, %s::uuid, %s, %s, %s, %s, %s, %s)
            RETURNING file_id
            """,
            [conv_id, user.id, filename, mime_type, len(content), parsed_text, raw_data, expires_at],
        ).fetchone()
        conn.commit()

    # Xóa Qdrant chunks của các file TTL vừa hết hạn
    if expired_ids:
        from chatbot_viva.upfile.upload_vectorstore import delete_chunks
        delete_chunks(expired_ids)

    file_id = str(row[0])
    log.info(
        "File uploaded: '%s' → file_id=%s  conv=%s  user=%s  chars=%d  bytes=%d",
        filename, file_id, conv_id, user.id, len(parsed_text), len(content),
    )

    # Chunk + embed + upsert Qdrant (chỉ với file text, bỏ qua ảnh)
    if not is_image:
        from chatbot_viva.upfile.chunker import chunk_text
        from chatbot_viva.upfile.upload_vectorstore import upsert_chunks
        chunks = chunk_text(parsed_text)
        if chunks:
            upsert_chunks(file_id=file_id, conv_id=conv_id, filename=filename, chunks=chunks)

    return JSONResponse({
        "file_id": file_id,
        "filename": filename,
        "mime_type": mime_type,
        "file_size": len(content),
    })


@router.get("/api/files/{file_id}/text")
async def get_file_text(file_id: str):
    """Return parsed text content of an uploaded file (documents only)."""
    pool = get_db_pool()
    with pool.connection() as conn:
        row = conn.execute(
            "SELECT parsed_text, filename FROM conversation_uploads WHERE file_id = %s::uuid",
            [file_id],
        ).fetchone()

    if row is None:
        raise HTTPException(status_code=404, detail="File không tồn tại.")

    parsed_text, filename = row
    return Response(
        content=parsed_text.encode("utf-8"),
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'inline; filename="{filename}.txt"'},
    )


@router.get("/api/files/{file_id}/raw")
async def get_file_raw(file_id: str):
    """
    Serve raw image bytes for a previously uploaded image file.
    Access is controlled by the unguessable UUID file_id.
    Documents (non-image) do not have raw_data and return 404.
    """
    pool = get_db_pool()
    with pool.connection() as conn:
        row = conn.execute(
            "SELECT raw_data, mime_type, filename FROM conversation_uploads WHERE file_id = %s::uuid",
            [file_id],
        ).fetchone()

    if row is None:
        raise HTTPException(status_code=404, detail="File không tồn tại.")

    raw_data, mime_type, filename = row
    if raw_data is None:
        raise HTTPException(status_code=404, detail="File không có dữ liệu gốc.")

    safe_filename = filename.replace('"', '\\"')
    return Response(
        content=bytes(raw_data),
        media_type=mime_type,
        headers={"Content-Disposition": f'inline; filename="{safe_filename}"'},
    )


@router.get("/api/files/{file_id}/{filename}")
async def get_file_by_name(file_id: str, filename: str):
    """Serve raw file bytes via a URL containing the original filename.
    Browsers use the URL's last segment as the display name in PDF viewers and download dialogs.
    """
    pool = get_db_pool()
    with pool.connection() as conn:
        row = conn.execute(
            "SELECT raw_data, mime_type, filename FROM conversation_uploads WHERE file_id = %s::uuid",
            [file_id],
        ).fetchone()

    if row is None:
        raise HTTPException(status_code=404, detail="File không tồn tại.")

    raw_data, mime_type, db_filename = row
    if raw_data is None:
        raise HTTPException(status_code=404, detail="File không có dữ liệu gốc.")

    safe_filename = db_filename.replace('"', '\\"')
    return Response(
        content=bytes(raw_data),
        media_type=mime_type,
        headers={"Content-Disposition": f'inline; filename="{safe_filename}"'},
    )

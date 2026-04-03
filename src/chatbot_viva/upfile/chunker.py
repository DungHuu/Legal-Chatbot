"""
Smart chunker for uploaded text documents.

Strategy (theo thứ tự ưu tiên):
  1. Nếu phát hiện cấu trúc pháp lý (Điều X) → chunk theo Điều
  2. Fallback: gom đoạn văn đến ~CHUNK_SIZE_CHARS ký tự rồi tách
"""
from __future__ import annotations

import re
import logging
from typing import List

logger = logging.getLogger(__name__)

# ~500 token ≈ 2000 ký tự (ước tính tiếng Việt ~4 ký tự/token)
CHUNK_SIZE_CHARS = 2000
CHUNK_OVERLAP_CHARS = 200
MIN_CHUNK_CHARS = 80

# Nhận diện đầu Điều: "Điều 1.", "Điều 1:", "Điều 10 .", v.v.
_DIEU_RE = re.compile(
    r'(?:^|\n)(Đi[eề]u\s+\d+[a-zđ]?[\s.:)]+)',
    re.IGNORECASE | re.UNICODE,
)


def chunk_text(text: str) -> List[str]:
    """
    Chia văn bản thành các chunk phù hợp để embed.

    Args:
        text: Nội dung plain text đã parse từ file.

    Returns:
        Danh sách các chunk string, mỗi chunk >= MIN_CHUNK_CHARS ký tự.
    """
    text = text.strip()
    if not text:
        return []

    # Nếu văn bản ngắn hơn 1 chunk → trả thẳng
    if len(text) <= CHUNK_SIZE_CHARS:
        return [text]

    # Thử chunk theo cấu trúc pháp lý trước
    chunks = _chunk_by_legal_structure(text)
    if chunks:
        logger.debug("Chunked by legal structure: %d chunks", len(chunks))
        return chunks

    # Fallback: chunk theo đoạn văn
    chunks = _chunk_by_paragraphs(text)
    logger.debug("Chunked by paragraphs: %d chunks", len(chunks))
    return chunks


def _chunk_by_legal_structure(text: str) -> List[str]:
    """
    Tách theo Điều luật nếu có >= 2 Điều trong văn bản.
    Mỗi Điều là 1 chunk; Điều dài (> CHUNK_SIZE_CHARS) được chia tiếp
    bằng paragraph chunker.
    """
    matches = list(_DIEU_RE.finditer(text))
    if len(matches) < 2:
        return []

    chunks: List[str] = []
    for i, match in enumerate(matches):
        start = match.start()
        # Bỏ qua ký tự newline đầu tiên nếu có
        if text[start] == '\n':
            start += 1
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        section = text[start:end].strip()

        if len(section) < MIN_CHUNK_CHARS:
            continue

        # Điều quá dài → chia tiếp theo đoạn văn
        if len(section) > CHUNK_SIZE_CHARS * 2:
            sub = _chunk_by_paragraphs(section)
            chunks.extend(sub)
        else:
            chunks.append(section)

    return chunks if chunks else []


def _chunk_by_paragraphs(text: str) -> List[str]:
    """
    Gom các đoạn văn (tách bởi dòng trống) thành các chunk
    không vượt quá CHUNK_SIZE_CHARS. Giữ overlap để tránh mất ngữ cảnh.
    """
    paragraphs = [p.strip() for p in re.split(r'\n{2,}', text) if p.strip()]

    if not paragraphs:
        return [text] if len(text) >= MIN_CHUNK_CHARS else []

    chunks: List[str] = []
    current_parts: List[str] = []
    current_len = 0
    overlap_tail = ""

    for para in paragraphs:
        # Đoạn đơn lẻ đã vượt chunk size → tách theo câu
        if len(para) > CHUNK_SIZE_CHARS:
            # Flush current
            if current_parts:
                chunk = "\n\n".join(current_parts)
                if len(chunk) >= MIN_CHUNK_CHARS:
                    chunks.append(chunk)
                overlap_tail = current_parts[-1] if current_parts else ""
                current_parts = []
                current_len = 0

            sub_chunks = _split_long_paragraph(para)
            chunks.extend(sub_chunks)
            overlap_tail = sub_chunks[-1][-CHUNK_OVERLAP_CHARS:] if sub_chunks else ""
            continue

        if current_len + len(para) > CHUNK_SIZE_CHARS and current_parts:
            chunk = "\n\n".join(current_parts)
            if len(chunk) >= MIN_CHUNK_CHARS:
                chunks.append(chunk)
            # Giữ overlap: đoạn cuối của chunk cũ làm đầu chunk mới
            overlap_tail = current_parts[-1]
            current_parts = [overlap_tail, para] if overlap_tail else [para]
            current_len = len(overlap_tail) + len(para)
        else:
            current_parts.append(para)
            current_len += len(para)

    # Flush phần còn lại
    if current_parts:
        chunk = "\n\n".join(current_parts)
        if len(chunk) >= MIN_CHUNK_CHARS:
            chunks.append(chunk)

    return chunks if chunks else [text[:CHUNK_SIZE_CHARS]]


def _split_long_paragraph(text: str) -> List[str]:
    """Chia đoạn văn dài theo dấu chấm câu."""
    sentences = re.split(r'(?<=[.!?])\s+', text)
    chunks: List[str] = []
    current: List[str] = []
    current_len = 0

    for sent in sentences:
        if current_len + len(sent) > CHUNK_SIZE_CHARS and current:
            chunk = " ".join(current)
            if len(chunk) >= MIN_CHUNK_CHARS:
                chunks.append(chunk)
            current = [sent]
            current_len = len(sent)
        else:
            current.append(sent)
            current_len += len(sent)

    if current:
        chunk = " ".join(current)
        if len(chunk) >= MIN_CHUNK_CHARS:
            chunks.append(chunk)

    return chunks if chunks else [text[:CHUNK_SIZE_CHARS]]

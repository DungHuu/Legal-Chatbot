"""Parse uploaded files (PDF, DOCX, TXT, CSV, MD, images) into plain text."""

import io

from chatbot_viva.upfile.image_processor import ALLOWED_IMAGE_EXTENSIONS

MAX_FILE_SIZE = 10 * 1024 * 1024  # 10MB

# Text-based formats parsed locally (no LLM)
_TEXT_EXTENSIONS: set[str] = {"pdf", "docx", "txt", "csv", "md"}

# All accepted extensions = text + image
ALLOWED_EXTENSIONS: set[str] = _TEXT_EXTENSIONS | ALLOWED_IMAGE_EXTENSIONS


def parse_file(content: bytes, filename: str) -> str:
    """
    Parse file bytes into plain text based on file extension.

    - Text formats (pdf, docx, txt, csv, md): parsed locally.
    - Image formats (png, jpg, jpeg, webp): sent to Vision LLM.

    Args:
        content: Raw file bytes.
        filename: Original filename (used to detect format).

    Returns:
        Extracted plain text.

    Raises:
        RuntimeError: If a required library is not installed or LLM call fails.
        ValueError: If the file extension is not supported.
    """
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else "txt"

    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError(
            f"Định dạng '.{ext}' không hỗ trợ. "
            f"Cho phép: {', '.join(sorted(ALLOWED_EXTENSIONS))}"
        )

    # ── Images → Vision LLM ──
    if ext in ALLOWED_IMAGE_EXTENSIONS:
        from chatbot_viva.upfile.image_processor import process_image
        return process_image(content, filename)

    # ── Text-based formats ──
    if ext == "pdf":
        return _parse_pdf(content)
    if ext == "docx":
        return _parse_docx(content)
    # txt, csv, md
    return content.decode("utf-8", errors="replace")


def _parse_pdf(content: bytes) -> str:
    """Extract text and tables from PDF using pdfplumber."""
    try:
        import pdfplumber
    except ImportError:
        raise RuntimeError(
            "Thư viện 'pdfplumber' chưa được cài. Chạy: uv add pdfplumber"
        )

    parts = []
    with pdfplumber.open(io.BytesIO(content)) as pdf:
        for page in pdf.pages:
            text = page.extract_text()
            if text and text.strip():
                parts.append(text.strip())

            for table in page.extract_tables():
                rows = []
                for row in table:
                    row_text = " | ".join(str(cell).strip() if cell else "" for cell in row)
                    if row_text.strip(" |"):
                        rows.append(row_text)
                if rows:
                    parts.append("\n".join(rows))

    return "\n\n".join(parts)


def _parse_docx(content: bytes) -> str:
    """Extract text and tables from DOCX using python-docx."""
    try:
        from docx import Document
        from docx.oxml.ns import qn
    except ImportError:
        raise RuntimeError(
            "Thư viện 'python-docx' chưa được cài. Chạy: uv add python-docx"
        )

    doc = Document(io.BytesIO(content))
    parts = []

    for block in doc.element.body:
        tag = block.tag.split("}")[-1] if "}" in block.tag else block.tag

        if tag == "p":
            text = block.text_content().strip() if hasattr(block, "text_content") else ""
            if not text:
                # fallback for lxml elements
                text = "".join(node.text or "" for node in block.iter()).strip()
            if text:
                parts.append(text)

        elif tag == "tbl":
            rows = []
            for tr in block.findall(".//" + qn("w:tr")):
                cells = []
                for tc in tr.findall(".//" + qn("w:tc")):
                    cell_text = "".join(
                        node.text or ""
                        for node in tc.iter()
                        if node.tag == qn("w:t")
                    ).strip()
                    cells.append(cell_text)
                row_text = " | ".join(cells)
                if row_text.strip(" |"):
                    rows.append(row_text)
            if rows:
                parts.append("\n".join(rows))

    return "\n".join(parts)

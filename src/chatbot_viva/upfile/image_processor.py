"""
Process uploaded images using a Vision LLM.

Converts an image (PNG, JPG, JPEG, WEBP) into a plain-text description
that can be injected into the chat context just like parsed file text.

Uses the project's existing LLMFactory — whichever provider is configured
(Gemini, GPT-4o, Claude 3) will be used as long as it supports Vision.
"""

from __future__ import annotations

import base64
import logging
from typing import Literal

logger = logging.getLogger(__name__)

# MIME types we accept
ALLOWED_IMAGE_EXTENSIONS: set[str] = {"png", "jpg", "jpeg", "webp"}

_MIME_MAP: dict[str, str] = {
    "png":  "image/png",
    "jpg":  "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
}

# Prompt sent to Vision LLM alongside the image
_VISION_PROMPT = """Bạn là trợ lý phân tích hình ảnh cho một chatbot tư vấn luật Việt Nam.

Hãy phân tích hình ảnh này và trích xuất toàn bộ thông tin hữu ích:
- Nếu là tài liệu/hợp đồng/giấy tờ: sao chép lại toàn bộ văn bản có trong ảnh.
- Nếu là sơ đồ/bản đồ/quy hoạch: mô tả chi tiết các thành phần, vị trí, chú thích.
- Nếu là bảng giá/biểu đồ: liệt kê tất cả các số liệu và nhãn.
- Nếu là ảnh bất động sản: mô tả tình trạng, đặc điểm nổi bật.

Trả lời bằng tiếng Việt. Chỉ trả về nội dung trích xuất, không thêm lời giải thích."""


def process_image(content: bytes, filename: str) -> str:
    """
    Send an image to the Vision LLM and return a text description/extraction.

    Args:
        content: Raw image bytes.
        filename: Original filename (used to determine MIME type).

    Returns:
        Plain text extracted/described from the image.

    Raises:
        ValueError: If the file extension is not a supported image format.
        RuntimeError: If no Vision-capable LLM is available or the call fails.
    """
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""

    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        raise ValueError(
            f"'{ext}' không phải định dạng ảnh hỗ trợ. "
            f"Cho phép: {', '.join(sorted(ALLOWED_IMAGE_EXTENSIONS))}"
        )

    mime_type = _MIME_MAP[ext]
    b64_data = base64.standard_b64encode(content).decode("utf-8")
    data_url = f"data:{mime_type};base64,{b64_data}"

    from chatbot_viva.llm.factory import get_llm_factory
    from langchain_core.messages import HumanMessage

    factory = get_llm_factory()
    llm = factory.create(task="answer")

    message = HumanMessage(content=[
        {"type": "text", "text": _VISION_PROMPT},
        {"type": "image_url", "image_url": {"url": data_url}},
    ])

    logger.info(
        "Sending image to Vision LLM: file=%s  mime=%s  size=%d bytes  provider=%s",
        filename, mime_type, len(content), factory.primary_provider.name,
    )

    try:
        response = llm.invoke([message])
        result = response.content if hasattr(response, "content") else str(response)
        logger.info("Vision LLM returned %d chars for '%s'", len(result), filename)
        return result
    except Exception as e:
        logger.error("Vision LLM failed for '%s': %s", filename, e, exc_info=True)
        raise RuntimeError(
            f"Không thể xử lý ảnh bằng LLM: {e}. "
            "Đảm bảo model đang dùng hỗ trợ Vision (GPT-4o, Gemini, Claude 3+)."
        )

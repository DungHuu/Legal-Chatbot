"""
Topic Filter — Phân loại nhanh greeting vs câu hỏi thực sự.

Voice pipeline chấp nhận MỌI câu hỏi (không chỉ BĐS).
Chỉ lọc:
  - greeting: chào hỏi, cảm ơn, tạm biệt → response cố định
  - Còn lại: chuyển cho QueryAnalyzer + RAG + LLM xử lý
"""
import re

# ── Greeting patterns ──

_GREETING_RE = re.compile(
    r'^(xin chào|chào bạn|hello|hi|hey|chào|cảm ơn|cám ơn|thank|bye|tạm biệt'
    r'|ok|ừ|vâng|dạ|được|rồi|oke|okay)\s*[.!?]?$',
    re.IGNORECASE,
)

# ── Responses cố định ──

GREETING_RESPONSE = (
    "Xin chào! Tôi là trợ lý AI tư vấn bất động sản, pháp luật đất đai "
    "và nhiều lĩnh vực khác. Bạn cần hỏi gì ạ?"
)


def classify_topic(text: str) -> str:
    """
    Phân loại nhanh: greeting vs câu hỏi cần xử lý.

    Returns:
        "greeting"  — chào hỏi ngắn → trả greeting cố định
        "on_topic"  — mọi thứ khác → chạy pipeline đầy đủ
    """
    text_lower = text.lower().strip()

    if _GREETING_RE.match(text_lower) and len(text_lower) < 30:
        return "greeting"

    return "on_topic"

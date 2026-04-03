import logging
import re

from langchain_core.tools import Tool

from chatbot_viva.core import config
from chatbot_viva.tools.tavily_utils import safe_tavily_search
from chatbot_viva.quality.snippet_ranking import get_ranking_engine
from chatbot_viva.quality.source_reliability import get_reliability_scorer, is_source_blocked

logger = logging.getLogger(__name__)

_NOISE_PATTERNS = [
    re.compile(pattern, re.IGNORECASE)
    for pattern in [
        r'Xem thêm:.*?(?=\.|$)',
        r'Đọc tiếp:.*?(?=\.|$)',
        r'Tags?:.*?(?=\.|$)',
        r'\d+ lượt xem',
        r'Chia sẻ.*?(?=\.|$)',
        r'Facebook|Twitter|Zalo',
        r'Quảng cáo',
    ]
]


def create_web_search_tool() -> Tool:
    """
    Create a web search tool using Tavily API.
    Integrates SnippetRankingEngine for content optimization and
    SourceReliabilityScorer for filtering unreliable sources.

    Returns:
        Tool instance for web searching.
    """

    # Initialize engines
    ranking_engine = get_ranking_engine()
    reliability_scorer = get_reliability_scorer()

    def search_web(query: str) -> str:
        """
        Search the web for recent information.
        - Filters out unreliable sources (social media, forums, blogs)
        - Extracts and ranks best snippets from content
        - Removes ads, headers, footers, and noise
        """
        try:
            logger.info("[WEB SEARCH] Query: \"%s\"", query[:80])
            results = safe_tavily_search(
                query,
                max_results=config.MAX_WEB_SEARCH_RESULTS + 3,
                include_raw_content=True,
                search_depth="basic",
            )

            if not results:
                logger.warning("[WEB SEARCH] No results returned from Tavily")
                return "Không tìm thấy thông tin từ web."

            logger.info("[WEB SEARCH] Tavily returned %d raw results", len(results))

            # Step 1: Filter out blocked/unreliable sources
            filtered_results = []
            blocked_count = 0

            for result in results:
                if not isinstance(result, dict):
                    continue
                url = result.get("url", "")
                is_blocked, reason = is_source_blocked(url)

                if is_blocked:
                    logger.debug("[WEB SEARCH] BLOCKED [%s]: %s", reason, url)
                    blocked_count += 1
                    continue

                # Get reliability score
                reliability = reliability_scorer.get_reliability_score(url)

                # Skip very low reliability sources (< 0.4)
                if reliability < 0.4:
                    logger.debug("[WEB SEARCH] LOW RELIABILITY (%.2f): %s", reliability, url)
                    blocked_count += 1
                    continue

                # Add reliability info to result
                result["reliability_score"] = reliability
                filtered_results.append(result)
                label = _get_reliability_label(reliability)
                logger.debug("[WEB SEARCH] %s (%.2f): %s", label, reliability, url)

            logger.info("[WEB SEARCH] Filtered: %d passed / %d blocked", len(filtered_results), blocked_count)

            if not filtered_results:
                logger.warning("[WEB SEARCH] All sources blocked — no reliable results")
                return "Không tìm thấy nguồn tin đáng tin cậy. Các nguồn tìm được đều từ mạng xã hội hoặc diễn đàn."

            # Step 2: Use SnippetRankingEngine to extract and rank best
            # snippets — prefer raw_content (full page) over content (summary)
            ranked_snippets = ranking_engine.process_search_results(
                results=[
                    {"url": r.get("url", ""), "content": r.get("raw_content") or r.get("content", "")}
                    for r in filtered_results
                ],
                query=query,
                max_snippets=config.MAX_WEB_SEARCH_RESULTS,
                max_total_chars=6000  # Increased to preserve legal articles
            )

            # Step 3: Format results with reliability indicators
            if not ranked_snippets.snippets:
                logger.warning("[WEB SEARCH] Snippet ranking failed — using basic format")
                # Fallback to original formatting if snippet ranking fails
                return _format_results_basic(filtered_results, query)

            logger.info("[WEB SEARCH] Top %d snippets selected (duplicates removed: %d)",
                        len(ranked_snippets.snippets), ranked_snippets.duplicates_removed)
            formatted_results = []
            for i, snippet in enumerate(ranked_snippets.snippets, 1):
                # Get reliability category for display
                source_info = reliability_scorer.get_source_info(
                    snippet.source_url)
                reliability_label = _get_reliability_label(
                    source_info.reliability_score)

                # Format with source reference tag for citation
                merged_note = ""
                if snippet.merged_from and len(snippet.merged_from) > 1:
                    merged_note = f" (+{len(snippet.merged_from)-1} nguồn xác nhận)"

                logger.debug("[WEB SEARCH] [%d] %s%s | relevance=%.0f%% | %s",
                             i, reliability_label, merged_note,
                             snippet.relevance_score * 100, snippet.source_url)

                formatted_results.append(
                    f"[Nguồn {i}] {reliability_label}{merged_note}\n"
                    f"URL: {snippet.source_url}\n"
                    f"Độ liên quan: {snippet.relevance_score:.0%}\n"
                    f"Nội dung: {snippet.content}\n"
                )

            # Add summary stats
            stats = (
                f"\n[Thống kê tìm kiếm]\n"
                f"- Nguồn đáng tin cậy: {ranked_snippets.sources_count}\n"
                f"- Nguồn bị loại (MXH/forum): {blocked_count}\n"
                f"- Thông tin trùng lặp đã gộp: {ranked_snippets.duplicates_removed}")

            return "\n---\n".join(formatted_results) + "\n" + stats

        except Exception as e:
            logger.error("[WEB SEARCH] Exception: %s", e)
            return f"Lỗi khi tìm kiếm web: {str(e)}"

    def _format_results_basic(results: list, query: str) -> str:
        """Fallback formatting without snippet ranking."""
        formatted = []
        for i, result in enumerate(results[:config.MAX_WEB_SEARCH_RESULTS], 1):
            url = result.get("url", "")
            content = result.get("content", "")
            reliability = result.get("reliability_score", 0.5)
            reliability_label = _get_reliability_label(reliability)

            # Basic content cleaning
            content = _basic_clean(content)

            formatted.append(
                f"[Nguồn {i}] {reliability_label}\n"
                f"URL: {url}\n"
                f"Nội dung: {content}\n"
            )
        return "\n---\n".join(formatted)

    def _get_reliability_label(score: float) -> str:
        """Convert reliability score to label."""
        if score >= 0.9:
            return "Nguon chinh thong"
        elif score >= 0.8:
            return "Nguon uy tin"
        elif score >= 0.7:
            return "Bao chi"
        elif score >= 0.6:
            return "Chuyen nganh"
        else:
            return "Tham khao"

    def _basic_clean(content: str) -> str:
        """Basic content cleaning for fallback."""
        # Remove common noise patterns using pre-compiled regexes
        for pattern in _NOISE_PATTERNS:
            content = pattern.sub('', content)

        # Normalize whitespace
        content = re.sub(r'\s+', ' ', content).strip()

        # Truncate if too long
        if len(content) > 800:
            content = content[:800].rsplit(' ', 1)[0] + '...'

        return content

    return Tool(
        name="search_web",
        description=(
            "Công cụ tìm kiếm thông tin trên web. Sử dụng công cụ này khi cần "
            "tìm thông tin mới nhất, cập nhật gần đây về luật bất động sản, "
            "hoặc khi thông tin không có trong cơ sở dữ liệu nội bộ. "
            "Tự động lọc nguồn không tin cậy (MXH, forum) và trích xuất nội dung chính."),
        func=search_web,
    )


from chatbot_viva.core.singleton import singleton


@singleton
def get_web_search_tool() -> Tool:
    """Get or create the cached web search tool singleton."""
    return create_web_search_tool()

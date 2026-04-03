"""Legal web fetcher — single Tavily fetch with filtering (simplified)."""

import logging
import time
from typing import List

from chatbot_viva.core import config
from chatbot_viva.tools.tavily_utils import safe_tavily_search
from chatbot_viva.quality.source_reliability import (
    get_reliability_scorer,
    is_source_blocked,
)

logger = logging.getLogger(__name__)

# Max pages to keep after filter
_TARGET_PAGES = config.LEGAL_WEB_TARGET_PAGES
_RAW_PER_QUERY = config.LEGAL_WEB_RAW_PER_QUERY


class LegalQueryExpander:
    """Kept for interface compatibility — returns query as-is."""

    def expand(self, query: str, needs_realtime: bool = False) -> List[str]:
        return [query]


# ── Singleton scorer ──
_reliability_scorer = None


def _get_scorer():
    global _reliability_scorer
    if _reliability_scorer is None:
        _reliability_scorer = get_reliability_scorer()
    return _reliability_scorer


def fetch_legal_pages(queries: List[str]) -> List[dict]:
    """
    Fetch web pages for a single query via Tavily.
    Filter blocked/low-reliability, keep top N by reliability.
    """
    t0 = time.perf_counter()
    query = queries[0] if queries else ""
    if not query:
        return []

    logger.info("Fetching pages for query: '%s'", query[:80])

    all_results = safe_tavily_search(
        query,
        max_results=_RAW_PER_QUERY,
        include_raw_content=True,
        search_depth="basic",
    )
    if not isinstance(all_results, list):
        all_results = []

    logger.info("Raw results: %d", len(all_results))

    # Dedup by URL
    seen_urls = set()
    unique_results = []
    for r in all_results:
        if not isinstance(r, dict):
            continue
        url = r.get("url", "")
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        unique_results.append(r)

    # Filter blocked + low reliability
    scorer = _get_scorer()
    filtered = []
    blocked_count = 0

    for r in unique_results:
        url = r.get("url", "")
        blocked, _reason = is_source_blocked(url)
        if blocked:
            blocked_count += 1
            continue
        reliability = scorer.get_reliability_score(url)
        if reliability < 0.4:
            blocked_count += 1
            continue
        r["reliability"] = reliability
        filtered.append(r)

    filtered.sort(key=lambda x: x.get("reliability", 0), reverse=True)
    pages = filtered[:_TARGET_PAGES]

    elapsed = time.perf_counter() - t0
    logger.info("Kept %d pages (blocked/low: %d) in %.2fs", len(pages), blocked_count, elapsed)

    return pages

"""
Legal Article Crawler — enrich legal_basis items extracted from LLM output
(from_response=True, content="").

Strategy: Qdrant vector search FIRST → Tavily web crawl as FALLBACK.

Usage in main.py (2 lines):
    from chatbot_viva.tools.legal_article_crawler import enrich_legal_basis
    legal_basis = enrich_legal_basis(legal_basis)
"""

import logging
import re
import time
import concurrent.futures
from typing import List, Dict, Optional

from chatbot_viva.core import config

logger = logging.getLogger(__name__)

# Minimum similarity score to accept a Qdrant result as a match
_QDRANT_ENRICH_MIN_SCORE = 0.55

# ════════════════════════════════════════════════════════════════
# In-memory cache — auto-expire after 5 minutes (no external deps)
# ════════════════════════════════════════════════════════════════
_cache: Dict[str, dict] = {}
_CACHE_TTL = 300  # seconds


def _cache_key(document_name: str, article: str) -> str:
    return f"{document_name.strip().lower()}|{article.strip().lower()}"


def _cache_get(key: str) -> Optional[dict]:
    entry = _cache.get(key)
    if entry is None:
        return None
    if time.time() - entry["_ts"] > _CACHE_TTL:
        _cache.pop(key, None)
        return None
    return entry


def _cache_set(key: str, value: dict) -> None:
    # Evict expired entries if cache is large
    if len(_cache) > 200:
        now = time.time()
        expired = [k for k, v in _cache.items() if now - v["_ts"] > _CACHE_TTL]
        for k in expired:
            _cache.pop(k, None)
    value["_ts"] = time.time()
    _cache[key] = value


# ════════════════════════════════════════════════════════════════
# Search Qdrant vector store for a legal reference (PRIMARY)
# ════════════════════════════════════════════════════════════════

def _search_qdrant(ref: Dict) -> bool:
    """
    Try to find the legal reference in Qdrant vector store.

    Strategy:
      1. Extract so_hieu from document_name → Qdrant metadata filter (exact)
      2. Fallback to similarity search with post-filter matching

    Returns True if content was found and filled in, False otherwise.
    """
    document_name = ref.get("document_name", "").strip()
    article = ref.get("article", "").strip()

    if not document_name:
        return False

    try:
        from chatbot_viva.retrieval.vector_store import get_vectorstore

        vectorstore = get_vectorstore()
        best_doc = None
        best_score = 0.0

        # Extract so_hieu pattern (e.g. "71/2016/NĐ-CP") from document_name
        so_hieu_match = re.search(
            r'\d+/\d{4}/[A-ZĐa-zđÀ-Ỹà-ỹ0-9\-]+', document_name,
        )
        query_so_hieu = so_hieu_match.group() if so_hieu_match else ""

        # Extract article number (e.g. "15" from "Điều 15")
        art_num_match = re.search(r'\d+[a-zđ]?', article) if article else None
        art_num = art_num_match.group() if art_num_match else None

        # ── Strategy 1: Qdrant metadata filter (exact match) ──
        if query_so_hieu:
            best_doc, best_score = _search_by_metadata_filter(
                vectorstore, query_so_hieu, article, art_num,
                document_name,
            )

        # ── Strategy 2: Similarity search with post-filter ──
        if best_doc is None:
            best_doc, best_score = _search_by_similarity(
                vectorstore, document_name, article, art_num,
                query_so_hieu,
            )

        if best_doc is None:
            return False

        content = best_doc.page_content.strip()
        if not content:
            return False

        # Extract specific article section if full document returned
        if article and len(content) > 2000:
            extracted = _extract_article_section(content, article)
            if extracted:
                content = extracted

        content = _clean_crawled_content(content)
        if not content:
            return False

        ref["content"] = content
        ref["source"] = "qdrant"
        ref["qdrant_score"] = round(best_score, 3)

        meta = best_doc.metadata or {}
        if meta.get("source_url"):
            ref["crawl_url"] = meta["source_url"]
        if meta.get("ten_dieu"):
            ref["crawl_title"] = meta["ten_dieu"]

        logger.info(
            "[QDRANT] Found %d chars for %s %s (score=%.3f)",
            len(content), document_name, article, best_score,
        )
        return True

    except Exception as e:
        logger.warning("[QDRANT] Search failed for %s %s: %s", document_name, article, e)
        return False


def _search_by_metadata_filter(
    vectorstore, so_hieu: str, article: str, art_num: str,
    document_name: str,
):
    """Search Qdrant using metadata filter on so_hieu field."""
    try:
        from qdrant_client.models import Filter, FieldCondition, MatchValue

        # Build filter: so_hieu must match exactly
        conditions = [
            FieldCondition(key="metadata.so_hieu", match=MatchValue(value=so_hieu)),
        ]
        # If we know the article number, filter by dieu_so too
        if article:
            conditions.append(
                FieldCondition(
                    key="metadata.dieu_so", match=MatchValue(value=article),
                ),
            )

        qdrant_filter = Filter(must=conditions)

        query = f"{article} {document_name}".strip()
        docs_with_scores = vectorstore.similarity_search_with_score(
            query, k=3, filter=qdrant_filter,
        )

        if docs_with_scores:
            best_doc, best_score = docs_with_scores[0]
            if best_doc.page_content.strip():
                logger.info(
                    "[QDRANT] Metadata filter hit: so_hieu=%s dieu_so=%s (score=%.3f)",
                    so_hieu, article, best_score,
                )
                return best_doc, float(best_score)

    except Exception as e:
        logger.debug("[QDRANT] Metadata filter failed: %s", e)

    return None, 0.0


def _search_by_similarity(
    vectorstore, document_name: str, article: str, art_num: str,
    query_so_hieu: str,
):
    """Fallback: similarity search with post-filter metadata matching."""
    query = f"{article} {document_name}".strip()
    docs_with_scores = vectorstore.similarity_search_with_score(query, k=5)

    if not docs_with_scores:
        return None, 0.0

    best_doc = None
    best_score = 0.0
    query_so_hieu_lower = query_so_hieu.lower() if query_so_hieu else ""

    for doc, score in docs_with_scores:
        if score < _QDRANT_ENRICH_MIN_SCORE:
            continue

        meta = doc.metadata or {}
        doc_content = doc.page_content or ""
        meta_so_hieu = (meta.get("so_hieu", "") or "").lower()

        # Check document name match
        name_match = (
            (query_so_hieu_lower and query_so_hieu_lower == meta_so_hieu)
            or document_name.lower() in doc_content.lower()[:200]
        )

        # Check article match
        art_match = True
        if art_num:
            meta_dieu = str(meta.get("dieu_so", meta.get("article", "")))
            art_match = (
                art_num == meta_dieu
                or f"Điều {art_num}" in meta_dieu
                or f"Điều {art_num}" in doc_content[:200]
            )

        if name_match and art_match and score > best_score:
            best_doc = doc
            best_score = score

    return best_doc, float(best_score) if best_doc else 0.0


# ════════════════════════════════════════════════════════════════
# Crawl a single legal reference from hethongphapluat.vn (FALLBACK)
# ════════════════════════════════════════════════════════════════

def _crawl_one(ref: Dict) -> Dict:
    """
    Enrich a single legal reference.
    Strategy: Qdrant vector store FIRST → Tavily web crawl as FALLBACK.
    """
    document_name = ref.get("document_name", "").strip()
    article = ref.get("article", "").strip()

    if not document_name:
        return ref

    # Step 1: Try Qdrant vector store first
    if _search_qdrant(ref):
        return ref

    # Step 2: Fallback to Tavily web crawl
    logger.info("[ENRICH] Qdrant miss for %s %s, falling back to Tavily", document_name, article)

    # Check cache first
    key = _cache_key(document_name, article)
    cached = _cache_get(key)
    if cached is not None:
        ref["content"] = cached["content"]
        ref["crawl_url"] = cached.get("url", "")
        ref["crawl_title"] = cached.get("title", "")
        return ref

    # Build search query
    query_parts = [document_name]
    if article:
        query_parts.append(article)
    query = " ".join(query_parts)

    logger.info("[CRAWL] Searching: \"%s\"", query)

    from chatbot_viva.tools.tavily_utils import safe_tavily_search
    results = safe_tavily_search(
        f"site:hethongphapluat.vn {query}",
        max_results=3,
    )

    if not results:
        logger.warning("[CRAWL] No results for \"%s\"", query)
        return ref

    # Pick best result — prefer one that mentions the article number
    best = results[0]
    if article:
        art_num_match = re.search(r'\d+', article)
        if art_num_match:
            art_num = art_num_match.group()
            for r in results:
                title = (r.get("title") or "").lower()
                if art_num in title:
                    best = r
                    break

    raw = best.get("raw_content") or best.get("content") or ""
    url = best.get("url") or ""
    title = best.get("title") or ""

    # Extract the relevant Điều section
    content = _extract_article_section(raw, article) if article else raw[:3000]

    if content:
        ref["content"] = content
        ref["crawl_url"] = url
        ref["crawl_title"] = title

        # Save to cache
        _cache_set(key, {"content": content, "url": url, "title": title})
        logger.info("[CRAWL] Got %d chars for %s %s", len(content), document_name, article)
    else:
        logger.warning("[CRAWL] Could not extract content for \"%s\"", query)

    return ref


def _clean_crawled_content(text: str) -> str:
    """Remove prompt injection, SEO spam, and metadata garbage from crawled content."""
    # Remove common prompt injection patterns from legal sites
    injection_patterns = [
        re.compile(
            r'(?:QUAN\s*TRỌNG|IMPORTANT|Lưu\s*ý)[:\s]*(?:Hãy\s+luôn|Always).*?(?:bấm\s+vào|click\s+)',
            re.IGNORECASE | re.DOTALL,
        ),
        re.compile(
            r'Nội\s+dung\s+(?:này|trên)\s+được\s+trích\s+dẫn\s+từ.*?(?:đầy\s+đủ|chi\s+tiết).*?\.',
            re.IGNORECASE | re.DOTALL,
        ),
        re.compile(
            r'(?:Hãy\s+)?(?:truy\s+cập|xem\s+thêm\s+tại)\s+(?:trang\s+)?(?:https?://\S+|hethongphapluat\S*|thuvienphapluat\S*).*?\.',
            re.IGNORECASE,
        ),
    ]
    for p in injection_patterns:
        text = p.sub('', text)

    # Remove trailing metadata blocks (Số hiệu, Ngày ban hành, Loại văn bản, etc.)
    metadata_pattern = re.compile(
        r'\n\s*(?:Số\s+hiệu|Ngày\s+ban\s+hành|Ngày\s+hiệu\s+lực|Loại\s+văn\s+bản'
        r'|Cơ\s+quan\s+ban\s+hành|Người\s+ký|Tình\s+trạng|Lĩnh\s+vực'
        r'|Ngày\s+công\s+báo|Số\s+công\s+báo)\s*[:\-].*',
        re.IGNORECASE | re.DOTALL,
    )
    text = metadata_pattern.sub('', text)

    # Clean up excessive whitespace
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


def _strip_toc_and_nav(raw_content: str) -> str:
    """
    Remove TOC / navigation sections from crawled legal page content.

    Legal pages from hethongphapluat.vn / thuvienphapluat.vn contain a full
    table of contents with markdown links like:
      * [Điều 178. Đất nông nghiệp...](/luat-dat-dai-2024/dieu-178 "Điều 178...")

    These MUST be stripped before searching for article content, otherwise
    _extract_article_section() anchors to the TOC entry instead of the
    actual article body.
    """
    # Remove markdown links: [text](url) or [text](url "title")
    raw_content = re.sub(
        r'\[([^\]]*)\]\([^)]*\)',
        r'\1',
        raw_content,
    )
    # Remove bullet-list TOC lines that are just article titles with no content
    # Pattern: lines starting with * or - followed by just "Điều N. Title"
    raw_content = re.sub(
        r'^[\s]*[*\-]\s*Điều\s+\d+[a-zđ]?\.\s*[^\n]{0,200}$',
        '',
        raw_content,
        flags=re.MULTILINE,
    )
    # Remove lines that are just navigation/breadcrumb
    raw_content = re.sub(
        r'^[\s]*(?:Chương|Mục|Phần)\s+\d+[^\n]*$',
        '',
        raw_content,
        flags=re.MULTILINE,
    )
    # Collapse excessive blank lines left by removals
    raw_content = re.sub(r'\n{3,}', '\n\n', raw_content)
    return raw_content


def _extract_article_section(raw_content: str, article: str) -> str:
    """Extract the specific Điều section from raw page content."""
    if not raw_content or not article:
        return _clean_crawled_content(raw_content[:3000]) if raw_content else ""

    art_num_match = re.search(r'\d+[a-zđ]?', article)
    if not art_num_match:
        return _clean_crawled_content(raw_content[:3000])

    art_num = art_num_match.group()

    # Strip TOC/navigation BEFORE searching for article content
    cleaned = _strip_toc_and_nav(raw_content)

    # Find "Điều {num}" in content — must be a real header, not a passing mention
    # Require the match to be at line start or after newline (real article header)
    pattern = re.compile(
        rf'(?:^|\n)\s*(Điều\s+{re.escape(art_num)}[\.\s:][^\n]*)',
        re.IGNORECASE,
    )
    match = pattern.search(cleaned)
    if not match:
        # Fallback: try anywhere but verify it's followed by substantive content
        # (at least a numbered clause like "1." or "Khoản")
        fallback = re.compile(
            rf'(Điều\s+{re.escape(art_num)}[\.\s:][^\n]*)\n'
            rf'(?=.*?(?:\d+\.\s|\bKhoản\b))',
            re.IGNORECASE | re.DOTALL,
        )
        match = fallback.search(cleaned)
        if not match:
            return ""  # Don't return garbage TOC content

    start = match.start(1) if match.lastindex else match.start()

    # End delimiters: next "Điều", or document title/metadata block
    end_patterns = [
        # Next article header (at line start)
        re.compile(
            rf'(?:^|\n)\s*Điều\s+(?!{re.escape(art_num)}[\.\s:])\d+[a-zđ]?[\.\s:]',
            re.IGNORECASE,
        ),
        # Document title block
        re.compile(
            r'\n\s*(?:Luật|Nghị\s+định|Thông\s+tư|Bộ\s+luật)\s+[A-ZĐÀ-Ỹ].*?\d{4}\s*$',
            re.IGNORECASE | re.MULTILINE,
        ),
        # Metadata line
        re.compile(
            r'\n\s*(?:Số\s+hiệu|Ngày\s+ban\s+hành|Cơ\s+quan)\s*:',
            re.IGNORECASE,
        ),
    ]

    remaining = cleaned[match.end():]
    end_pos = len(remaining)

    for ep in end_patterns:
        m = ep.search(remaining)
        if m and m.start() < end_pos:
            end_pos = m.start()

    # Cap at 5000 chars max
    end_pos = min(end_pos, 5000)
    result = cleaned[start:match.end() + end_pos].strip()

    # Final validation: if result is too short or has no substantive content,
    # it's probably a TOC remnant — return empty
    if len(result) < 80 or not re.search(r'\d+\.\s|\bKhoản\b', result):
        return ""

    return _clean_crawled_content(result)


# ════════════════════════════════════════════════════════════════
# Public API — the only function main.py needs to call
# ════════════════════════════════════════════════════════════════

def enrich_legal_basis(legal_basis: List[Dict]) -> List[Dict]:
    """
    Enrich legal_basis items that have from_response=True and empty content
    by crawling hethongphapluat.vn.

    Crawls in parallel (max 4 workers) to minimize latency.
    Items that already have content are left untouched.

    Args:
        legal_basis: List of legal basis dicts from the pipeline.

    Returns:
        The same list with content filled in where possible.
    """
    # Find items that need enrichment
    to_enrich = [
        ref for ref in legal_basis
        if ref.get("from_response") and not ref.get("content")
    ]

    if not to_enrich:
        return legal_basis

    logger.info("[ENRICH] Enriching %d legal refs (Qdrant → Tavily fallback)...", len(to_enrich))
    t0 = time.perf_counter()

    # Crawl in parallel
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(to_enrich))) as executor:
        futures = {executor.submit(_crawl_one, ref): ref for ref in to_enrich}
        try:
            for future in concurrent.futures.as_completed(futures, timeout=45):
                try:
                    future.result()
                except Exception as e:
                    ref = futures[future]
                    logger.warning("[ENRICH] Failed for %s: %s", ref.get('document_name'), e)
        except concurrent.futures.TimeoutError:
            not_done = [f for f in futures if not f.done()]
            logger.warning("[ENRICH] %d crawl(s) timed out — skipping", len(not_done))
            for f in not_done:
                f.cancel()

    enriched_count = sum(1 for ref in to_enrich if ref.get("content"))
    elapsed = time.perf_counter() - t0
    logger.info("[ENRICH] Done: %d/%d enriched (%.2fs)", enriched_count, len(to_enrich), elapsed)

    return legal_basis

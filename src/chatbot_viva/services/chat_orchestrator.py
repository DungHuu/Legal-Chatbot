"""Chat orchestrator — coordinates the full chat pipeline.

Pipeline overview:
  1. Query Analysis      (LLM cheap)
  2. Greeting / Clarify  (early return)
  3. Parallel: RAG + Web search
  4. → SSE: sources_preview (frontend can render immediately)
  5. Parallel: LLM streaming + Suggestions generation
  6. Post-process citations, build legal basis
  7. Save conversation
  8. → SSE: done
"""

import json
import logging
import time
import concurrent.futures
from typing import Dict, Generator, List, Optional

from chatbot_viva.core import config
from chatbot_viva.core.cache import get_response_cache
from chatbot_viva.core.constants import SUGGESTED_QUESTIONS
from chatbot_viva.core.logging_config import get_request_id, set_request_id
from chatbot_viva.conversation.query_analyzer import get_query_analyzer
from chatbot_viva.conversation.suggestions import generate_suggested_questions
from chatbot_viva.llm.factory import get_llm_factory
from chatbot_viva.retrieval.vector_store import get_retriever
from chatbot_viva.services.chat_service import stream_llm_response_plain
from chatbot_viva.services.conversation_service import save_conversation
from chatbot_viva.services.rag_service import (
    rag_search,
    build_rag_context,
    extract_refs_from_response,
)
from chatbot_viva.tools.legal_article_crawler import enrich_legal_basis
from chatbot_viva.tools.legal_web_search import legal_web_search, postprocess_citations
from chatbot_viva.tools.stock_price import get_stock_context

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────
# Public API
# ──────────────────────────────────────────────


def run_chat_pipeline(
    question: str,
    messages: List[Dict],
    conv_id: Optional[str],
    user_id: Optional[str] = None,
) -> Generator[str, None, None]:
    """Full chat pipeline. Yields SSE data strings."""
    timer = _PipelineTimer()

    warnings: List[str] = []

    try:
        # ── Step 1: Query Analysis ───────────────────────────
        timer.mark("query_analysis")
        factory = get_llm_factory()
        llm_rw = factory.create(task="rewrite", request_timeout=30)
        analyzer = get_query_analyzer()
        analysis = analyzer.analyze(
            question,
            messages[:-1] if len(messages) > 1 else [],
            llm_rw,
        )
        timer.log("query_analysis", action=analysis.action)

        # ── Step 2: Greeting / Clarify → early return ────────
        # Nếu analyzer muốn "clarify" nhưng user đang có file upload → chuyển sang "search"
        # để pipeline đọc được nội dung file thay vì hỏi lại user.
        if analysis.action == "clarify" and conv_id and user_id:
            from chatbot_viva.upfile.context import has_uploaded_files
            if has_uploaded_files(conv_id, user_id):
                analysis.action = "search"
                if not analysis.search_query:
                    analysis.search_query = question

        if analysis.action in ("greeting", "clarify"):
            yield from _handle_non_search(analysis, question, messages, conv_id, user_id, warnings)
            return

        # ── Step 3: Prepare search parameters ────────────────
        search_query = analysis.search_query
        is_legal_admin = analysis.category == "legal"
        needs_realtime = analysis.needs_realtime

        # ── Step 4: Check cache ──────────────────────────────
        cache = get_response_cache()
        conv_fp = _conversation_fingerprint(messages)
        cached = cache.get_response(query=search_query, context_fp=conv_fp)

        if cached:
            logger.info("Cache HIT for search query")
            yield from _handle_cached_response(
                cached,
                question,
                messages,
                conv_id,
                user_id,
                is_legal_admin,
                warnings,
            )
            return

        # ── Step 5: Parallel RAG + Web search ────────────────
        timer.mark("search")
        legal_articles, citation_ctx, search_warnings = _parallel_search(
            search_query,
            needs_realtime,
        )
        warnings.extend(search_warnings)
        timer.log("search", rag_articles=len(legal_articles))

        # Build context
        web_context = citation_ctx.context_str if citation_ctx else ""
        web_sources = citation_ctx.sources if citation_ctx else []
        rag_response = build_rag_context(legal_articles, web_context, web_sources)
        context = rag_response.rag_context

        stock_ctx = get_stock_context(question)
        if stock_ctx:
            context = stock_ctx + "\n\n" + context

        # Inject uploaded file context (chỉ khi user có đính kèm file)
        has_file_context = False
        if conv_id and user_id:
            from chatbot_viva.upfile.context import get_file_context, mark_files_attached
            file_ctx = get_file_context(conv_id, user_id, search_query)
            if file_ctx:
                has_file_context = True
                mark_files_attached(conv_id, user_id)
                labeled_file_ctx = (
                    "=== TÀI LIỆU DO NGƯỜI DÙNG ĐÍNH KÈM ===\n"
                    "(Đây là nội dung file user đã upload. Hãy phân tích/trả lời dựa trên tài liệu này.)\n\n"
                    + file_ctx
                    + "\n=== HẾT TÀI LIỆU ĐÍNH KÈM ==="
                )
                context = labeled_file_ctx + ("\n\n" + context if context else "")

        sources = _build_sources_list(legal_articles)
        web_results_for_frontend = _build_web_results(citation_ctx)

        # ── Step 6: SSE sources_preview (frontend renders immediately) ─
        yield _sse("sources_preview", sources=sources, web_results=web_results_for_frontend)

        # ── Step 7: LLM streaming ───────────────────────────
        timer.mark("llm_stream")
        parent_request_id = get_request_id()

        # Stream LLM response (yields chunks to client)
        full_response = ""
        chunk_count = 0
        for chunk in stream_llm_response_plain(
            question,
            context,
            sources,
            messages,
            is_legal_admin=is_legal_admin,
            response_style=analysis.response_style,
            conv_id=conv_id or "",
            user_id=user_id,
        ):
            full_response += chunk
            chunk_count += 1
            yield _sse("chunk", content=chunk)

        timer.log("llm_stream", chunks=chunk_count, chars=len(full_response))

        # Post-process citations
        if citation_ctx and citation_ctx.sources:
            full_response = postprocess_citations(full_response, citation_ctx.sources)

        # Cache response
        cache.set_response(
            query=search_query,
            response=full_response,
            sources=sources,
            context_fp=conv_fp,
        )

        # ── Step 8: Build immediate legal basis (RAG sources only) ─
        min_score = config.MIN_LEGAL_SCORE
        # Không hiển thị căn cứ pháp lý khi câu hỏi là về file đính kèm
        if has_file_context:
            immediate_legal_basis = []
        else:
            immediate_legal_basis = [s for s in sources if s.get("type") == "legal" and s.get("score", 0) >= min_score]

        # ── Step 9: Send done event IMMEDIATELY ──────────────
        import queue

        sse_queue: queue.Queue = queue.Queue()
        _SENTINEL = None  # signals all background work done

        t_done = time.perf_counter()
        logger.info("Sending done event at %.2fs | response: %d chars", t_done - timer._start, len(full_response))

        done_event = {
            "type": "done",
            "conv_id": conv_id,
            "final_response": full_response,
            "legal_basis": immediate_legal_basis,
            "web_results": web_results_for_frontend,
            "sources": sources,
            "suggestions": [],
            "warnings": warnings,
        }
        yield f"data: {json.dumps(done_event, ensure_ascii=False)}\n\n"

        # Build message for save
        assistant_msg = {
            "role": "assistant",
            "content": full_response,
            "sources": sources,
            "legal_basis": immediate_legal_basis,
            "web_results": web_results_for_frontend,
            "suggestions": [],
        }
        updated_messages = messages + [
            {"role": "user", "content": question},
            assistant_msg,
        ]

        # ── Step 10: Run suggestions + enrichment + save in parallel threads
        import threading

        def _bg_suggestions():
            """Generate suggestions → push SSE update."""
            try:
                set_request_id(parent_request_id)
                suggs = generate_suggested_questions(question, full_response)
                if suggs:
                    sse_queue.put(
                        f"data: {json.dumps({'type': 'suggestions_update', 'suggestions': suggs}, ensure_ascii=False)}\n\n"
                    )
            except Exception as e:
                logger.warning("Failed to generate suggestions: %s", e)
            finally:
                sse_queue.put(_SENTINEL)

        def _bg_enrich():
            """Enrich legal basis → push SSE update."""
            try:
                set_request_id(parent_request_id)
                enriched = _build_legal_basis(sources, full_response, True)
                if enriched and len(enriched) != len(immediate_legal_basis):
                    sse_queue.put(
                        f"data: {json.dumps({'type': 'legal_basis_update', 'legal_basis': enriched}, ensure_ascii=False)}\n\n"
                    )
                    logger.info(
                        "Legal basis enriched: %d → %d items in %.2fs",
                        len(immediate_legal_basis),
                        len(enriched),
                        time.perf_counter() - t_done,
                    )
                    # Update saved conversation
                    try:
                        assistant_msg["legal_basis"] = enriched
                        save_conversation(conv_id, updated_messages, user_id=user_id)
                    except Exception:
                        pass
            except Exception as e:
                logger.warning("Legal basis enrichment failed: %s", e)
            finally:
                sse_queue.put(_SENTINEL)

        def _bg_save():
            """Save conversation (non-blocking)."""
            try:
                save_conversation(conv_id, updated_messages, user_id=user_id)
                logger.info("Conversation saved: %s", conv_id)
            except Exception as e:
                logger.error("Failed to save conversation: %s", e)
            finally:
                sse_queue.put(_SENTINEL)

        run_enrich = bool(immediate_legal_basis) or is_legal_admin
        bg_workers = 3 if run_enrich else 2
        threading.Thread(target=_bg_suggestions, daemon=True).start()
        threading.Thread(target=_bg_save, daemon=True).start()
        if run_enrich:
            threading.Thread(target=_bg_enrich, daemon=True).start()
        else:
            sse_queue.put(_SENTINEL)  # no enrich needed

        # ── Step 11: Yield SSE events from background threads as they arrive
        sentinels_received = 0
        while sentinels_received < bg_workers:
            try:
                item = sse_queue.get(timeout=60)
                if item is _SENTINEL:
                    sentinels_received += 1
                else:
                    yield item
            except queue.Empty:
                logger.warning("Background workers timed out after 60s")
                break

        timer.log_total(len(full_response))

    except Exception as e:
        logger.error("Chat pipeline error after %s: %s", timer.elapsed(), e, exc_info=True)
        yield _sse("error", content=str(e))


# ──────────────────────────────────────────────
# Pipeline sub-steps
# ──────────────────────────────────────────────


def _handle_non_search(analysis, question, messages, conv_id, user_id, warnings):
    """Handle greeting / clarify actions with an early return."""
    response_text = analysis.greeting_response if analysis.action == "greeting" else analysis.clarify_question
    yield _sse("chunk", content=response_text)
    try:
        conv_id = save_conversation(
            conv_id,
            messages
            + [
                {"role": "user", "content": question},
                {"role": "assistant", "content": response_text, "sources": []},
            ],
            user_id=user_id,
        )
    except Exception as e:
        logger.error("Failed to save conversation: %s", e)
        warnings.append("Không thể lưu lịch sử hội thoại")

    yield _sse("done", conv_id=conv_id, sources=[], suggestions=SUGGESTED_QUESTIONS[:3], warnings=warnings)


def _handle_cached_response(cached, question, messages, conv_id, user_id, is_legal_admin, warnings):
    """Serve a cached response through the SSE pipeline."""
    full_response = cached["response"]
    sources = cached.get("sources", [])

    yield _sse("chunk", content=full_response)

    suggestions = _generate_suggestions_safe(question, full_response, get_request_id())
    legal_basis = _build_legal_basis(sources, full_response, is_legal_admin)
    conv_id = _save_conversation_safe(
        conv_id,
        messages,
        question,
        full_response,
        sources,
        legal_basis,
        [],
        suggestions,
        user_id,
        warnings,
    )

    yield _sse(
        "done",
        conv_id=conv_id,
        final_response=full_response,
        legal_basis=legal_basis,
        web_results=[],
        sources=sources,
        suggestions=suggestions,
        warnings=warnings,
    )


def _parallel_search(search_query: str, needs_realtime: bool):
    """Run RAG + web search in parallel. Returns (legal_articles, citation_ctx, warnings)."""
    citation_ctx = None
    legal_articles = []
    warnings = []
    parent_request_id = get_request_id()

    def _run_rag():
        set_request_id(parent_request_id)
        return rag_search(get_retriever(), search_query)

    def _run_web():
        set_request_id(parent_request_id)
        return legal_web_search(search_query, needs_realtime=needs_realtime)

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        rag_future = executor.submit(_run_rag)
        web_future = executor.submit(_run_web)

        try:
            legal_articles = rag_future.result(timeout=config.RAG_TIMEOUT)
        except Exception as e:
            logger.error("RAG search failed: %s", e)
            warnings.append("Tìm kiếm cơ sở dữ liệu nội bộ thất bại — chỉ có kết quả web")

        try:
            citation_ctx, _ = web_future.result(timeout=config.WEB_TIMEOUT)
        except Exception as e:
            logger.error("Web search failed: %s", e)
            warnings.append("Tìm kiếm web thất bại — chỉ có kết quả từ cơ sở dữ liệu")

    return legal_articles, citation_ctx, warnings


def _generate_suggestions_safe(question: str, context: str, request_id: str) -> List[str]:
    """Generate suggestions in a thread-safe manner, never raising."""
    try:
        set_request_id(request_id)
        return generate_suggested_questions(question, context)
    except Exception as e:
        logger.warning("Failed to generate suggestions: %s", e)
        return SUGGESTED_QUESTIONS[:3]



def _save_conversation_safe(
    conv_id,
    messages,
    question,
    full_response,
    sources,
    legal_basis,
    web_results,
    suggestions,
    user_id,
    warnings,
) -> Optional[str]:
    """Save conversation, appending a warning on failure."""
    assistant_msg = {
        "role": "assistant",
        "content": full_response,
        "sources": sources,
        "legal_basis": legal_basis,
        "web_results": web_results,
        "suggestions": suggestions,
    }
    updated_messages = messages + [
        {"role": "user", "content": question},
        assistant_msg,
    ]
    try:
        conv_id = save_conversation(conv_id, updated_messages, user_id=user_id)
        logger.info("Conversation saved: %s", conv_id)
    except Exception as e:
        logger.error("Failed to save conversation: %s", e)
        warnings.append("Không thể lưu lịch sử hội thoại")
    return conv_id


# ──────────────────────────────────────────────
# Data builders
# ──────────────────────────────────────────────


def _build_sources_list(legal_articles) -> List[Dict]:
    """Build deduplicated sources list for frontend."""
    sources = []
    seen = set()
    for art in legal_articles:
        key = (art.document_name, art.article)
        if key in seen:
            continue
        seen.add(key)
        sources.append(
            {
                "type": "legal",
                "document_name": art.document_name,
                "article": art.article,
                "clause": art.clause,
                "snippet": art.snippet,
                "content": art.content,
                "score": art.score,
                "loai_van_ban": art.loai_van_ban,
                "so_hieu": art.so_hieu,
                "trang_thai": art.trang_thai,
                "co_quan_ban_hanh": art.co_quan_ban_hanh,
                "ten_dieu": art.ten_dieu,
                "source_url": art.source_url,
            }
        )
    return sources


def _build_web_results(citation_ctx) -> List[Dict]:
    """Build web results list for frontend."""
    if not citation_ctx or not citation_ctx.sources:
        return []
    return [
        {
            "type": "web",
            "url": s["url"],
            "title": s["title"],
            "domain": s.get("domain", ""),
            "reliability": s.get("reliability", 0.5),
            "publish_date": s.get("publish_date"),
        }
        for s in citation_ctx.sources
    ]


def _build_legal_basis(sources: List[Dict], full_response: str, is_legal_admin: bool) -> List[Dict]:
    """Build legal basis section for frontend with score filtering."""
    if not is_legal_admin:
        return []

    min_score = config.MIN_LEGAL_SCORE
    legal_basis = [s for s in sources if s.get("type") == "legal" and s.get("score", 0) >= min_score]

    extra_refs = extract_refs_from_response(full_response, legal_basis)
    if extra_refs:
        legal_basis = legal_basis + extra_refs

    legal_basis = enrich_legal_basis(legal_basis)
    legal_basis = [ref for ref in legal_basis if not ref.get("from_response") or ref.get("content")]
    return legal_basis


# ──────────────────────────────────────────────
# SSE helpers
# ──────────────────────────────────────────────


def _sse(event_type: str, content=None, **extra) -> str:
    """Format a single SSE data line."""
    payload = {"type": event_type}
    if content is not None:
        payload["content"] = content
    payload.update(extra)
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _conversation_fingerprint(messages: List[Dict]) -> str:
    """Create a short fingerprint of conversation context for cache key."""
    if not messages:
        return ""
    import hashlib

    user_msgs = [m.get("content", "")[:100] for m in messages if m.get("role") == "user"][-3:]
    return hashlib.md5("|".join(user_msgs).encode()).hexdigest()[:12]


# ──────────────────────────────────────────────
# Pipeline timer
# ──────────────────────────────────────────────


class _PipelineTimer:
    """Lightweight timer for structured pipeline logging."""

    def __init__(self):
        self._start = time.perf_counter()
        self._marks: Dict[str, float] = {}

    def mark(self, step: str):
        self._marks[step] = time.perf_counter()

    def log(self, step: str, **extra):
        t0 = self._marks.get(step, self._start)
        elapsed = time.perf_counter() - t0
        parts = " ".join(f"{k}={v}" for k, v in extra.items())
        logger.info("[TIMING] %s: %.2fs %s", step, elapsed, parts)

    def log_total(self, response_chars: int):
        total = time.perf_counter() - self._start
        logger.info("[TIMING] TOTAL: %.2fs | response: %d chars", total, response_chars)

    def elapsed(self) -> str:
        return f"{time.perf_counter() - self._start:.2f}s"

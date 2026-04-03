"""
Re-Ranking Engine — fast cross-encoder with LLM fallback.

Strategies (selected via RERANK_BACKEND env var):
  1. "cross-encoder" (default) — ONNX INT8 or PyTorch cross-encoder, ~30-170ms
  2. "llm"                     — remote LLM scoring, ~1-3s
  3. "none"                    — skip reranking entirely

The cross-encoder backend auto-detects ONNX models (looks for *.onnx files
in the model directory) and falls back to sentence-transformers PyTorch.
"""

import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

from langchain_core.documents import Document
from langchain_core.messages import HumanMessage

from chatbot_viva.core import config
from chatbot_viva.core.singleton import singleton

logger = logging.getLogger(__name__)


@dataclass
class RerankResult:
    """A single reranked document with its relevance score."""
    document: Document
    relevance_score: float
    reasoning: str
    original_rank: int


# ════════════════════════════════════════════════════════════════
# Cross-Encoder Reranker (fast, local — ONNX or PyTorch)
# ════════════════════════════════════════════════════════════════

class CrossEncoderReranker:
    """
    Re-ranks documents using a local cross-encoder model.

    Supports two inference backends (auto-detected):
      - ONNX INT8: ~30-50ms for 10 docs (if model dir contains *.onnx)
      - PyTorch:   ~100-170ms for 10 docs (sentence-transformers)
    """

    def __init__(self, model_name: Optional[str] = None):
        self._model_path = model_name or config.RERANK_CROSS_ENCODER_MODEL
        self._predict_fn = None  # set by _load_model()
        self._backend = None     # "onnx" or "pytorch"

    def _load_model(self):
        if self._predict_fn is not None:
            return

        # Try ONNX first (if local path with .onnx files)
        model_dir = Path(self._model_path)
        if model_dir.is_dir() and list(model_dir.glob("*.onnx")):
            self._load_onnx(model_dir)
        else:
            self._load_pytorch()

    def _load_onnx(self, model_dir: Path):
        """Load ONNX INT8 model via optimum."""
        try:
            from optimum.onnxruntime import ORTModelForSequenceClassification
            from transformers import AutoTokenizer
            import torch

            logger.info("Loading ONNX reranker from: %s", model_dir)
            tokenizer = AutoTokenizer.from_pretrained(str(model_dir))

            # Auto-detect ONNX file name (model.onnx or model_quantized.onnx)
            onnx_files = list(model_dir.glob("*.onnx"))
            file_name = onnx_files[0].name if onnx_files else "model.onnx"
            ort_model = ORTModelForSequenceClassification.from_pretrained(
                str(model_dir), file_name=file_name,
            )

            def predict(pairs: list) -> list:
                scores = []
                for query, doc in pairs:
                    inputs = tokenizer(
                        query, doc, return_tensors="pt",
                        truncation=True, max_length=512, padding=True,
                    )
                    with torch.no_grad():
                        output = ort_model(**inputs)
                    scores.append(output.logits.squeeze().item())
                return scores

            self._predict_fn = predict
            self._backend = "onnx"
            logger.info("Reranker loaded: ONNX INT8 (%s)", model_dir.name)

        except (ImportError, Exception) as e:
            logger.warning("ONNX load failed (%s), falling back to PyTorch", e)
            self._load_pytorch()

    def _load_pytorch(self):
        """Load PyTorch model via sentence-transformers."""
        try:
            from sentence_transformers import CrossEncoder

            logger.info("Loading PyTorch cross-encoder: %s", self._model_path)
            model = CrossEncoder(self._model_path)

            def predict(pairs: list) -> list:
                return model.predict(pairs).tolist()

            self._predict_fn = predict
            self._backend = "pytorch"
            logger.info("Reranker loaded: PyTorch (%s)", self._model_path)

        except ImportError:
            raise ImportError(
                "sentence-transformers is required for cross-encoder reranking. "
                "Install: uv pip install sentence-transformers"
            )

    def rerank(
        self,
        query: str,
        documents: List[Tuple[Document, float]],
        top_k: int = 4,
        min_score: float = 0.3,
    ) -> List[RerankResult]:
        if not documents:
            return []

        self._load_model()

        t0 = time.perf_counter()
        pairs = [(query, doc.page_content[:512]) for doc, _ in documents]
        scores = self._predict_fn(pairs)
        elapsed_ms = (time.perf_counter() - t0) * 1000

        results = [
            RerankResult(
                document=doc,
                relevance_score=float(score),
                reasoning=f"{self._backend}",
                original_rank=i,
            )
            for i, ((doc, _), score) in enumerate(zip(documents, scores))
            if float(score) >= min_score
        ]
        results.sort(key=lambda r: r.relevance_score, reverse=True)

        if results:
            logger.info(
                "Reranked %d→%d docs in %.0fms (%s), top=%.3f",
                len(documents), min(top_k, len(results)),
                elapsed_ms, self._backend, results[0].relevance_score,
            )
        return results[:top_k]


# ════════════════════════════════════════════════════════════════
# LLM Reranker (remote, slower but no local model needed)
# ════════════════════════════════════════════════════════════════

_RERANK_PROMPT_TEMPLATE = (
    "Bạn là chuyên gia đánh giá độ liên quan tài liệu.\n"
    "Nhiệm vụ: Cho điểm từ 0.0 đến 1.0 cho mỗi tài liệu dựa trên mức độ liên quan với câu hỏi.\n\n"
    "Tiêu chí chấm điểm:\n"
    "- 0.9-1.0: Trả lời trực tiếp, đầy đủ câu hỏi\n"
    "- 0.7-0.8: Liên quan chặt chẽ, chứa thông tin hữu ích\n"
    "- 0.4-0.6: Liên quan một phần, có context phụ trợ\n"
    "- 0.1-0.3: Liên quan rất ít\n"
    "- 0.0: Hoàn toàn không liên quan\n\n"
    "CÂU HỎI: {query}\n\n"
    "CÁC TÀI LIỆU:\n{docs_text}\n\n"
    "Trả lời đúng JSON array, KHÔNG text khác:\n"
    "[\n"
    '  {{"doc_id": "DOC_1", "score": 0.85, "reason": "lý do ngắn"}}\n'
    "]"
)


def _build_rerank_prompt(query: str, documents: List[Tuple[Document, float]], batch_size: int = 10) -> str:
    blocks = []
    for i, (doc, _) in enumerate(documents[:batch_size]):
        content = doc.page_content.strip()[:600]
        source = doc.metadata.get("source_file") or doc.metadata.get("source", "unknown")
        blocks.append(f"[DOC_{i + 1}] (source: {source})\n{content}")
    docs_text = "\n\n---\n\n".join(blocks)
    return _RERANK_PROMPT_TEMPLATE.format(query=query, docs_text=docs_text)


class LLMReranker:
    """Re-ranks documents using remote LLM scoring (~1-3s)."""

    def __init__(self, llm=None):
        self._llm = llm

    def _get_llm(self):
        if self._llm is None:
            from chatbot_viva.llm.factory import get_llm_factory
            self._llm = get_llm_factory().create(task="grade", temperature=0)
        return self._llm

    def rerank(
        self,
        query: str,
        documents: List[Tuple[Document, float]],
        top_k: int = 4,
        min_score: float = 0.3,
    ) -> List[RerankResult]:
        if not documents:
            return []

        if len(documents) <= 2:
            return [
                RerankResult(document=doc, relevance_score=score,
                             reasoning="few docs, skip rerank", original_rank=i)
                for i, (doc, score) in enumerate(documents)
            ]

        llm = self._get_llm()
        all_results: List[RerankResult] = []
        batch_size = 10

        for offset in range(0, len(documents), batch_size):
            batch = documents[offset:offset + batch_size]
            all_results.extend(self._rerank_batch(query, batch, llm, offset))

        filtered = [r for r in all_results if r.relevance_score >= min_score]
        filtered.sort(key=lambda r: r.relevance_score, reverse=True)
        return filtered[:top_k]

    def _rerank_batch(self, query, batch, llm, offset):
        prompt = _build_rerank_prompt(query, batch)
        try:
            response = llm.invoke([HumanMessage(content=prompt)])
            raw = response.content.strip()
            if raw.startswith("```"):
                raw = raw.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
            scores = json.loads(raw)

            results = []
            for i, (doc, orig_score) in enumerate(batch):
                entry = next((s for s in scores if s.get("doc_id") == f"DOC_{i + 1}"), None)
                llm_score = float(entry["score"]) if entry else orig_score
                reason = entry.get("reason", "") if entry else "LLM did not score"
                results.append(RerankResult(
                    document=doc, relevance_score=llm_score,
                    reasoning=reason, original_rank=offset + i,
                ))
            return results
        except Exception as e:
            logger.warning("LLM reranking failed: %s — using original scores", e)
            return [
                RerankResult(document=doc, relevance_score=score,
                             reasoning=f"fallback: {e}", original_rank=offset + i)
                for i, (doc, score) in enumerate(batch)
            ]


# ════════════════════════════════════════════════════════════════
# Factory — select backend via config
# ════════════════════════════════════════════════════════════════

def _create_reranker():
    """Create the appropriate reranker based on RERANK_BACKEND config."""
    backend = config.RERANK_BACKEND

    if backend == "cross-encoder":
        try:
            reranker = CrossEncoderReranker()
            reranker._load_model()  # eagerly validate the model loads
            return reranker
        except (ImportError, Exception) as e:
            logger.warning("Cross-encoder unavailable (%s), falling back to LLM reranker", e)
            return LLMReranker()

    if backend == "llm":
        logger.info("Reranker: LLM-based")
        return LLMReranker()

    logger.info("Reranker: disabled (backend=%s)", backend)
    return None


@singleton
def get_reranker():
    """Get or create the global reranker singleton (thread-safe)."""
    return _create_reranker()

"""Legal page analyzer — simplified: clean content + score by trust & relevance."""

import logging
import re
from typing import List, Optional
from urllib.parse import urlparse

from chatbot_viva.tools.legal_web_search import (
    LegalExtract, ArticleBlock, ScoredPage,
)

logger = logging.getLogger(__name__)

# ── Minimal regex patterns ──
_ARTICLE_RE = re.compile(
    r'(Điều\s+\d+[a-zđ]?)\s*[\.:]\s*([^\n]+)',
    re.IGNORECASE,
)

_NOISE_RES = [
    re.compile(p, re.IGNORECASE) for p in [
        r'<[^>]+>',
        r'Xem thêm:.*?(?=\n|$)',
        r'Đọc tiếp:.*?(?=\n|$)',
        r'Bài viết liên quan.*?(?=\n|$)',
        r'Tags?:.*?(?=\n|$)',
        r'\d+ lượt xem',
        r'\d+ bình luận',
        r'Chia sẻ.*?(?=\n|$)',
        r'Facebook|Twitter|Zalo|TikTok',
        r'Quảng cáo|Advertisement',
        r'https?://\S+',
    ]
]

_PUBLISH_DATE_RE = re.compile(r'(\d{1,2}[/\-\.]\d{1,2}[/\-\.]\d{4})')
_URL_DATE_RE = re.compile(r'/(\d{4})/(\d{1,2})/')


class LegalPageParser:
    """Parse raw web page content — simplified: clean noise + extract key content."""

    MAX_KEY_CONTENT = 3000

    def parse(self, raw_content: str, url: str, query: str,
              title: str = "", reliability: float = 0.5) -> LegalExtract:
        if not raw_content:
            raw_content = ""
        cleaned = self._clean(raw_content)
        domain = urlparse(url).netloc if url else ""

        # Lightweight article detection (for relevance boost only)
        articles = self._extract_articles_light(cleaned)
        publish_date = self._extract_publish_date(cleaned, url)
        key_content = self._build_key_content(cleaned, query)

        return LegalExtract(
            url=url,
            title=title,
            domain=domain,
            reliability=reliability,
            articles=articles,
            amendments=[],
            effective_date=None,
            publish_date=publish_date,
            referenced_docs=[],
            key_content=key_content,
            raw_length=len(raw_content),
        )

    def _clean(self, text: str) -> str:
        for pattern in _NOISE_RES:
            text = pattern.sub('', text)
        text = re.sub(r'\n{3,}', '\n\n', text)
        text = re.sub(r' {2,}', ' ', text)
        return text.strip()

    def _extract_articles_light(self, text: str) -> List[ArticleBlock]:
        """Fast: just detect article IDs present, no content extraction."""
        articles = []
        for m in _ARTICLE_RE.finditer(text):
            articles.append(ArticleBlock(
                article_id=m.group(1).strip(),
                clause_id="",
                content="",
                has_amendment=False,
            ))
            if len(articles) >= 20:
                break
        return articles

    def _extract_publish_date(self, text: str, url: str) -> Optional[str]:
        m = _PUBLISH_DATE_RE.search(text[:500])
        if m:
            return m.group(1)
        um = _URL_DATE_RE.search(url)
        if um:
            return f"{um.group(2)}/{um.group(1)}"
        return None

    def _build_key_content(self, cleaned: str, query: str) -> str:
        """Extract the most relevant chunk of cleaned text."""
        if len(cleaned) <= self.MAX_KEY_CONTENT:
            return cleaned

        # Find the best window: search for query terms in the text
        query_terms = re.findall(r'\w+', query.lower())
        if not query_terms:
            return cleaned[:self.MAX_KEY_CONTENT]

        text_lower = cleaned.lower()
        best_pos = 0
        best_hits = 0

        # Slide a window and find the position with most query term hits
        window = self.MAX_KEY_CONTENT
        step = 500
        for pos in range(0, len(cleaned) - window, step):
            chunk = text_lower[pos:pos + window]
            hits = sum(1 for t in query_terms if t in chunk)
            if hits > best_hits:
                best_hits = hits
                best_pos = pos

        return cleaned[best_pos:best_pos + self.MAX_KEY_CONTENT]


class LegalPageScorer:
    """Simplified scoring: trust (0.4) + relevance (0.6)."""

    W_TRUST = 0.4
    W_RELEVANCE = 0.6

    def score_pages(self, extracts: List[LegalExtract],
                    query: str) -> List[ScoredPage]:
        logger.info("Scoring %d pages", len(extracts))

        scored = []
        for ext in extracts:
            trust = ext.reliability
            relevance = self._score_relevance(ext, query)

            composite = self.W_TRUST * trust + self.W_RELEVANCE * relevance

            scored.append(ScoredPage(
                extract=ext,
                score=round(composite, 4),
                trust_score=round(trust, 3),
                relevance_score=round(relevance, 3),
                freshness_score=0.0,
                recency_score=0.0,
                rank=0,
            ))

        scored.sort(key=lambda x: x.score, reverse=True)
        for i, sp in enumerate(scored):
            sp.rank = i + 1

        if scored:
            logger.info(
                "Scored %d pages: top=%s (%.4f), bottom=%s (%.4f)",
                len(scored),
                scored[0].extract.domain, scored[0].score,
                scored[-1].extract.domain, scored[-1].score,
            )

        return scored

    def _score_relevance(self, ext: LegalExtract, query: str) -> float:
        query_terms = set(re.findall(r'\w+', query.lower()))
        if not query_terms:
            return 0.5
        content_lower = ext.key_content.lower()
        matched = sum(1 for t in query_terms if t in content_lower)
        base = matched / len(query_terms)
        # Boost if page contains legal article references
        if ext.articles:
            base += 0.1
        query_articles = set(re.findall(r'điều\s*\d+', query.lower()))
        if query_articles:
            page_articles = {a.article_id.lower() for a in ext.articles}
            if query_articles & page_articles:
                base += 0.2
        return min(base, 1.0)

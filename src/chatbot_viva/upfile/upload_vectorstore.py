"""
Qdrant vector store cho upload chunks của người dùng.

Collection riêng biệt 'upload_chunks', tách hoàn toàn khỏi legal_documents.

Public API:
  ensure_collection()              — tạo collection nếu chưa có (gọi lúc startup)
  upsert_chunks(...)               — embed + lưu chunks vào Qdrant
  search_chunks(conv_id, query, k) — tìm chunks liên quan theo conv_id
  delete_chunks(file_ids)          — xóa tất cả chunks của các file_id
"""
from __future__ import annotations

import logging
import uuid
from typing import List

from chatbot_viva.core import config

logger = logging.getLogger(__name__)

UPLOAD_COLLECTION = "upload_chunks"
EMBEDDING_DIM = 1536  # text-embedding-3-small
TOP_K_DEFAULT = 5


def _get_qdrant_client():
    from qdrant_client import QdrantClient
    if config.QDRANT_URL:
        return QdrantClient(url=config.QDRANT_URL, api_key=config.QDRANT_API_KEY)
    return QdrantClient(path=str(config.VECTORSTORE_PATH))


def _get_embeddings():
    from langchain_openai import OpenAIEmbeddings
    return OpenAIEmbeddings(
        model="text-embedding-3-small",
        openai_api_key=config.OPENAI_API_KEY,
    )


def ensure_collection() -> None:
    """
    Tạo Qdrant collection 'upload_chunks' nếu chưa tồn tại,
    và đảm bảo payload index cho conv_id + file_id đã được tạo.
    Gọi một lần lúc startup (api/main.py).
    """
    try:
        from qdrant_client.models import Distance, VectorParams, PayloadSchemaType
        client = _get_qdrant_client()
        existing = {c.name for c in client.get_collections().collections}
        if UPLOAD_COLLECTION not in existing:
            client.create_collection(
                collection_name=UPLOAD_COLLECTION,
                vectors_config=VectorParams(size=EMBEDDING_DIM, distance=Distance.COSINE),
            )
            logger.info("Created Qdrant collection '%s'", UPLOAD_COLLECTION)

        # Tạo payload index cho các field dùng làm filter
        # (bắt buộc trên Qdrant cloud, idempotent nếu đã tồn tại)
        for field in ("conv_id", "file_id"):
            client.create_payload_index(
                collection_name=UPLOAD_COLLECTION,
                field_name=field,
                field_schema=PayloadSchemaType.KEYWORD,
            )
        logger.debug("Payload indexes ensured for '%s'", UPLOAD_COLLECTION)
    except Exception as e:
        logger.warning("Could not ensure Qdrant upload collection: %s", e)


def upsert_chunks(
    file_id: str,
    conv_id: str,
    filename: str,
    chunks: List[str],
) -> None:
    """
    Embed danh sách chunks và upsert vào Qdrant.

    Args:
        file_id:  UUID của file trong PostgreSQL.
        conv_id:  ID conversation, dùng để filter khi search.
        filename: Tên file gốc, lưu vào payload để hiển thị.
        chunks:   Danh sách string từ chunker.
    """
    if not chunks:
        return

    try:
        from qdrant_client.models import PointStruct

        embeddings = _get_embeddings()
        vectors = embeddings.embed_documents(chunks)

        points = [
            PointStruct(
                id=str(uuid.uuid4()),
                vector=vector,
                payload={
                    "file_id": file_id,
                    "conv_id": conv_id,
                    "filename": filename,
                    "chunk_index": i,
                    "text": chunk,
                },
            )
            for i, (chunk, vector) in enumerate(zip(chunks, vectors))
        ]

        client = _get_qdrant_client()
        client.upsert(collection_name=UPLOAD_COLLECTION, points=points)
        logger.info(
            "Upserted %d chunks for file_id=%s conv=%s",
            len(points), file_id, conv_id,
        )
    except Exception as e:
        logger.error("Failed to upsert chunks for file_id=%s: %s", file_id, e)


def search_chunks(conv_id: str, query: str, k: int = TOP_K_DEFAULT) -> List[str]:
    """
    Tìm top-k chunks liên quan đến query trong conversation.

    Args:
        conv_id: Chỉ tìm trong chunks thuộc conversation này.
        query:   Câu hỏi của người dùng.
        k:       Số chunks trả về.

    Returns:
        Danh sách nội dung chunk theo thứ tự liên quan giảm dần.
        Trả về [] nếu không có kết quả hoặc lỗi.
    """
    if not query or not conv_id:
        return []

    try:
        from qdrant_client.models import Filter, FieldCondition, MatchValue

        embeddings = _get_embeddings()
        query_vector = embeddings.embed_query(query)

        client = _get_qdrant_client()
        response = client.query_points(
            collection_name=UPLOAD_COLLECTION,
            query=query_vector,
            query_filter=Filter(
                must=[FieldCondition(key="conv_id", match=MatchValue(value=conv_id))]
            ),
            limit=k,
            with_payload=True,
        )

        chunks = [r.payload["text"] for r in response.points if r.payload.get("text")]
        logger.debug("search_chunks: %d results for conv=%s", len(chunks), conv_id)
        return chunks

    except Exception as e:
        logger.warning("search_chunks failed for conv=%s: %s", conv_id, e)
        return []


def delete_chunks_by_conv(conv_id: str) -> None:
    """
    Xóa tất cả chunks thuộc một conversation khỏi Qdrant.
    Gọi khi người dùng xóa conversation.
    """
    if not conv_id:
        return
    try:
        from qdrant_client.models import Filter, FieldCondition, MatchValue
        client = _get_qdrant_client()
        client.delete(
            collection_name=UPLOAD_COLLECTION,
            points_selector=Filter(
                must=[FieldCondition(key="conv_id", match=MatchValue(value=conv_id))]
            ),
        )
        logger.info("Deleted Qdrant chunks for conv_id=%s", conv_id)
    except Exception as e:
        logger.warning("Failed to delete Qdrant chunks for conv_id=%s: %s", conv_id, e)


def delete_chunks(file_ids: List[str]) -> None:
    """
    Xóa tất cả chunks thuộc danh sách file_ids khỏi Qdrant.
    Gọi sau khi xóa file khỏi PostgreSQL (TTL hoặc cascade).

    Args:
        file_ids: Danh sách UUID string của các file cần xóa.
    """
    if not file_ids:
        return

    try:
        from qdrant_client.models import Filter, FieldCondition, MatchAny

        client = _get_qdrant_client()
        client.delete(
            collection_name=UPLOAD_COLLECTION,
            points_selector=Filter(
                must=[
                    FieldCondition(
                        key="file_id",
                        match=MatchAny(any=file_ids),
                    )
                ]
            ),
        )
        logger.info("Deleted Qdrant chunks for %d file(s): %s", len(file_ids), file_ids)
    except Exception as e:
        logger.warning("Failed to delete Qdrant chunks for file_ids=%s: %s", file_ids, e)

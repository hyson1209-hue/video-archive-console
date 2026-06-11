"""ChromaDB 영속 클라이언트 (지연 초기화). 임베딩은 ai.embed_texts로 직접 계산해 전달."""
from app import config

_client = None
_collection = None


def get_collection():
    global _client, _collection
    if _collection is None:
        import chromadb
        from chromadb.config import Settings
        config.ensure_dirs()
        _client = chromadb.PersistentClient(
            path=str(config.CHROMA_DIR),
            settings=Settings(anonymized_telemetry=False),
        )
        _collection = _client.get_or_create_collection(
            "segments", metadata={"hnsw:space": "cosine"}
        )
    return _collection


def add_segments(segment_ids: list[int], texts: list[str], embeddings: list[list[float]],
                 metadatas: list[dict]) -> None:
    get_collection().add(
        ids=[str(i) for i in segment_ids],
        documents=texts,
        embeddings=embeddings,
        metadatas=metadatas,
    )


def delete_video(video_id: int) -> None:
    get_collection().delete(where={"video_id": {"$eq": int(video_id)}})


def query(embedding: list[float], n_results: int, where: dict | None = None) -> list[tuple[int, float]]:
    """→ [(segment_id, cosine_distance)] 거리 오름차순"""
    res = get_collection().query(
        query_embeddings=[embedding],
        n_results=n_results,
        where=where or None,
    )
    ids = res["ids"][0]
    dists = res["distances"][0]
    return [(int(i), float(d)) for i, d in zip(ids, dists)]

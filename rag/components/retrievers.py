from rag.components.store import SqliteStore
from rag.types import Embedder, Hit, Retriever


class KeywordRetriever:
    """Exact words: names, tickers, numbers."""

    def __init__(self, store: SqliteStore):
        self.store = store

    def search(self, query: str, limit: int) -> list[Hit]:
        return self.store.keyword_search(query, limit)


class VectorRetriever:
    """Same meaning in other words."""

    def __init__(self, store: SqliteStore, embedder: Embedder):
        # Vectors of two models cannot be compared, and the result would look plausible.
        if store.embedder_name != embedder.name:
            raise ValueError(f"The index was built with {store.embedder_name}, not {embedder.name}. Index again.")
        self.store = store
        self.embedder = embedder

    def search(self, query: str, limit: int) -> list[Hit]:
        return self.store.vector_search(self.embedder.query(query), limit)


class HybridRetriever:
    """Merges retrievers by rank (reciprocal rank fusion), because their scores have different scales."""

    def __init__(self, retrievers: list[Retriever], k: int = 60, pool: int = 50):
        self.retrievers = retrievers
        self.k = k
        self.pool = pool

    def search(self, query: str, limit: int) -> list[Hit]:
        scores: dict = {}
        for retriever in self.retrievers:
            for rank, hit in enumerate(retriever.search(query, max(self.pool, limit))):
                scores[hit.chunk] = scores.get(hit.chunk, 0.0) + 1 / (self.k + rank + 1)
        best = sorted(scores.items(), key=lambda item: -item[1])[:limit]
        return [Hit(chunk, score) for chunk, score in best]

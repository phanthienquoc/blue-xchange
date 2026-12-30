"""Connects the components. To swap one, change it here; the others do not notice."""
from dataclasses import dataclass
from pathlib import Path

from rag.components.chunker import PostChunker
from rag.components.context import NeighbourContext
from rag.components.retrievers import HybridRetriever, KeywordRetriever, VectorRetriever
from rag.components.store import SqliteStore
from rag.types import Answer, Chunker, ContextBuilder, Embedder, Generator, Loader, Retriever


SEARCH_LIMIT = 20


@dataclass
class IndexPipeline:
    loader: Loader
    chunker: Chunker
    embedder: Embedder
    store: SqliteStore

    def run(self) -> dict:
        posts = self.loader.load()
        if not posts:
            raise ValueError("The export has no text posts, so the index was not changed.")
        chunks = self.chunker.split(posts)
        embedded = self.store.rebuild(posts, chunks, self.embedder)
        return {"posts": len(posts), "chunks": len(chunks), "embedded": embedded}


@dataclass
class RagPipeline:
    retriever: Retriever
    context: ContextBuilder
    generator: Generator
    limit: int = SEARCH_LIMIT

    def ask(self, question: str) -> Answer:
        hits = self.retriever.search(question, self.limit)
        return self.generator.answer(question, self.context.build(hits))


def index_pipeline(loader: Loader, store: SqliteStore, embedder: Embedder) -> IndexPipeline:
    return IndexPipeline(loader, PostChunker(), embedder, store)


def default_retriever(store: SqliteStore, embedder: Embedder) -> Retriever:
    return HybridRetriever([KeywordRetriever(store), VectorRetriever(store, embedder)])


def rag_pipeline(store: SqliteStore, embedder: Embedder, generator: Generator) -> RagPipeline:
    return RagPipeline(default_retriever(store, embedder), NeighbourContext(store), generator)


def open_store(path: Path) -> SqliteStore:
    path.parent.mkdir(parents=True, exist_ok=True)
    return SqliteStore(path)

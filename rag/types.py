"""What the components pass to each other, and the interface each one implements."""
from dataclasses import dataclass, field
from typing import Iterator, Protocol

import numpy as np


@dataclass(frozen=True)
class Post:
    id: int
    date: str
    text: str
    link: str | None = None


@dataclass(frozen=True)
class Chunk:
    """The unit that is searched. It covers the posts first_id..last_id."""

    first_id: int
    last_id: int
    text: str


@dataclass(frozen=True)
class Hit:
    chunk: Chunk
    score: float


@dataclass(frozen=True)
class Passage:
    """What the model reads: a hit with the posts around it. It cites single posts in it."""

    posts: tuple[Post, ...]


@dataclass
class Answer:
    text: str
    sources: list[Post] = field(default_factory=list)
    usage: dict = field(default_factory=dict)


class Loader(Protocol):
    def load(self) -> list[Post]: ...


class Chunker(Protocol):
    def split(self, posts: list[Post]) -> list[Chunk]: ...


class Embedder(Protocol):
    name: str

    def documents(self, texts: list[str]) -> Iterator[np.ndarray]: ...

    def query(self, text: str) -> np.ndarray: ...


class Retriever(Protocol):
    def search(self, query: str, limit: int) -> list[Hit]: ...


class ContextBuilder(Protocol):
    def build(self, hits: list[Hit]) -> list[Passage]: ...


class Generator(Protocol):
    def answer(self, question: str, passages: list[Passage]) -> Answer: ...

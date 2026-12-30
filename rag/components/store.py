"""One SQLite file with the posts, the chunks, a full-text index and the vectors."""
import hashlib
import re
import sqlite3
import unicodedata
from pathlib import Path

import numpy as np

from rag.types import Chunk, Embedder, Hit, Post

SCHEMA = """
create table if not exists meta (key text primary key, value text not null);
create table if not exists posts (id integer primary key, date text not null, text text not null, link text);
create table if not exists chunks (
  id integer primary key, first_id integer not null, last_id integer not null, text text not null
);
create virtual table if not exists chunk_words using fts5(words, content='', tokenize='unicode61');
-- Kept across runs, so indexing a newer export only embeds what is new.
create table if not exists vectors (hash text primary key, vector blob not null);
create table if not exists chunk_vectors (chunk_id integer primary key, hash text not null);
"""

ABBREVIATIONS = {
    "bđs": "bất động sản", "ck": "chứng khoán", "cp": "cổ phiếu", "dn": "doanh nghiệp",
    "ls": "lãi suất", "nhnn": "ngân hàng nhà nước", "nhtw": "ngân hàng trung ương",
    "tq": "trung quốc", "vn": "việt nam", "k": "không",
}


def words(text: str) -> list[str]:
    """Lower case, abbreviations written out, no diacritics: "BĐS" and "bat dong san" match."""
    tokens = re.findall(r"\w+", unicodedata.normalize("NFC", text).lower())
    text = " ".join(ABBREVIATIONS.get(token, token) for token in tokens)
    text = unicodedata.normalize("NFD", text.replace("đ", "d"))
    return "".join(char for char in text if not unicodedata.combining(char)).split()


def terms(text: str) -> list[str]:
    """Syllables and pairs of them: most Vietnamese words are two syllables written apart."""
    single = words(text)
    return single + [f"{a}_{b}" for a, b in zip(single, single[1:])]


class SqliteStore:
    def __init__(self, path: Path | str):
        self.db = sqlite3.connect(path)
        self.db.executescript(SCHEMA)
        self._matrix: np.ndarray | None = None

    def close(self) -> None:
        self.db.close()

    @property
    def embedder_name(self) -> str | None:
        row = self.db.execute("select value from meta where key = 'embedder'").fetchone()
        return row[0] if row else None

    def rebuild(self, posts: list[Post], chunks: list[Chunk], embedder: Embedder) -> int:
        """Replaces the index in one transaction. Returns how many chunks had to be embedded."""
        hashes = [hashlib.sha256(f"{embedder.name}\0{chunk.text}".encode()).hexdigest() for chunk in chunks]
        known = {row[0] for row in self.db.execute("select hash from vectors")}
        new = {key: chunk.text for key, chunk in zip(hashes, chunks) if key not in known}
        with self.db:
            self.db.executemany(
                "insert into vectors values (?, ?)",
                ((key, vector.tobytes()) for key, vector in zip(new, embedder.documents(list(new.values())))),
            )
            for table in ("posts", "chunks", "chunk_vectors"):
                self.db.execute(f"delete from {table}")
            self.db.execute("insert into chunk_words(chunk_words) values ('delete-all')")
            self.db.executemany("insert into posts values (?, ?, ?, ?)", ((p.id, p.date, p.text, p.link) for p in posts))
            for number, (chunk, key) in enumerate(zip(chunks, hashes)):
                self.db.execute("insert into chunks values (?, ?, ?, ?)", (number, chunk.first_id, chunk.last_id, chunk.text))
                self.db.execute("insert into chunk_words(rowid, words) values (?, ?)", (number, " ".join(terms(chunk.text))))
                self.db.execute("insert into chunk_vectors values (?, ?)", (number, key))
            self.db.execute("delete from vectors where hash not in (select hash from chunk_vectors)")
            self.db.execute("insert or replace into meta values ('embedder', ?)", (embedder.name,))
        self._matrix = None
        return len(new)

    def keyword_search(self, query: str, limit: int) -> list[Hit]:
        wanted = list(dict.fromkeys(terms(query)))
        if not wanted:
            return []
        rows = self.db.execute(
            "select c.first_id, c.last_id, c.text, -bm25(chunk_words) from chunk_words"
            " join chunks c on c.id = chunk_words.rowid where chunk_words match ? order by bm25(chunk_words) limit ?",
            # Quoted, so a question can never be read as FTS query syntax.
            (" OR ".join(f'"{term}"' for term in wanted), limit),
        )
        return [Hit(Chunk(*row[:3]), row[3]) for row in rows]

    def vector_search(self, vector: np.ndarray, limit: int) -> list[Hit]:
        # A plain scan of a few thousand vectors takes milliseconds; an ANN index would only lose recall.
        if self._matrix is None:
            blobs = [row[0] for row in self.db.execute(
                "select vector from chunk_vectors join vectors using (hash) order by chunk_id"
            )]
            self._matrix = np.frombuffer(b"".join(blobs), np.float32).reshape(len(blobs), -1)
        scores = self._matrix @ vector
        hits = []
        for number in np.argsort(-scores)[:limit]:
            row = self.db.execute("select first_id, last_id, text from chunks where id = ?", (int(number),)).fetchone()
            hits.append(Hit(Chunk(*row), float(scores[number])))
        return hits

    def posts_around(self, first_id: int, last_id: int, before: int, after: int) -> list[Post]:
        query = """
        select * from (select id, date, text, link from posts where id < ? order by id desc limit ?)
        union select id, date, text, link from posts where id between ? and ?
        union select * from (select id, date, text, link from posts where id > ? order by id limit ?)
        order by id"""
        return [Post(*row) for row in self.db.execute(query, (first_id, before, first_id, last_id, last_id, after))]

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import openai

from rag.components.chunker import PostChunker
from rag.components.context import NeighbourContext
from rag.components.generator import NO_CONTEXT, ChatGenerator, GenerationError, Reply
from rag.components.loader import TelegramExportLoader
from rag.components.retrievers import HybridRetriever, KeywordRetriever, VectorRetriever
from rag.components.store import SqliteStore, words
from rag.evaluate import evaluate, load_questions
from rag.pipeline import index_pipeline, rag_pipeline
from rag.types import Chunk, Hit, Passage, Post

POSTS = [
    Post(1, "2026-12-23", "Giá vàng không tăng theo lạm phát, vì vàng gắn với đồng usd và lãi suất.", "https://t.me/x/1"),
    Post(2, "2026-12-23", "Hiểu chưa?"),
    Post(3, "2026-12-23", "Bđs tồn kho nhiều vì đảo nợ, định giá cao mà không bán được cho ai cả."),
    Post(4, "2026-12-23", "Suy nghĩ nhiều làm khí kết lại, gây đầy tức ở vùng thượng vị, người suy nhược."),
]


class FakeEmbedder:
    """Counts a few topic words, enough to tell the test posts apart."""

    name = "fake"
    topics = ("vàng", "tồn kho", "suy nhược")

    def __init__(self):
        self.embedded = []

    def documents(self, texts):
        for text in texts:
            self.embedded.append(text)
            yield self.query(text)

    def query(self, text):
        vector = np.array([topic in text.lower() for topic in self.topics] + [0.1], np.float32)
        return vector / np.linalg.norm(vector)


class ListLoader:
    def __init__(self, posts):
        self.posts = posts

    def load(self):
        return self.posts


def indexed(posts=POSTS):
    store, embedder = SqliteStore(":memory:"), FakeEmbedder()
    index_pipeline(ListLoader(posts), store, embedder).run()
    return store, embedder


class ComponentTest(unittest.TestCase):
    def test_loader_skips_posts_without_text(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "x.json"
            path.write_text(json.dumps({"messages": [
                {"id": 2, "date": "d", "text": "b", "link": None}, {"id": 1, "date": "d", "text": " ", "link": None},
            ]}), encoding="utf-8")
            self.assertEqual([post.id for post in TelegramExportLoader(path).load()], [2])

    def test_chunker_joins_short_posts_and_splits_long_ones_without_losing_text(self):
        self.assertEqual([(c.first_id, c.last_id) for c in PostChunker().split(POSTS)], [(1, 2), (3, 3), (4, 4)])
        long = " ".join(f"w{i}" for i in range(500)) + "\n" + "dòng " * 100
        chunks = PostChunker(max_chars=300).split([Post(9, "d", long)])
        self.assertTrue(all(len(chunk.text) <= 300 for chunk in chunks))
        self.assertEqual(" ".join(chunk.text for chunk in chunks).split(), long.split())

    def test_words_ignore_diacritics_and_expand_abbreviations(self):
        self.assertEqual(words("BĐS"), words("bat dong san"))

    def test_keyword_search_survives_query_syntax(self):
        store, _ = indexed()
        self.assertEqual(KeywordRetriever(store).search('lam phat" OR (vàng* NEAR', 3)[0].chunk.first_id, 1)
        self.assertEqual(KeywordRetriever(store).search("?!", 3), [])

    def test_reindex_embeds_only_new_text_and_drops_removed_posts(self):
        store, embedder = indexed()
        embedder.embedded.clear()
        result = index_pipeline(ListLoader([*POSTS[:3], Post(5, "d", "Bài mới về thị trường trái phiếu chính phủ và nợ công của Mỹ.")]), store, embedder).run()
        self.assertEqual(result["embedded"], 1)
        found = VectorRetriever(store, embedder).search("suy nhược", 10)
        self.assertNotIn(4, [hit.chunk.first_id for hit in found])
        self.assertNotIn(4, [hit.chunk.first_id for hit in KeywordRetriever(store).search("thượng vị", 10)])

    def test_empty_export_keeps_the_index(self):
        store, embedder = indexed()
        with self.assertRaises(ValueError):
            index_pipeline(ListLoader([]), store, embedder).run()
        self.assertTrue(KeywordRetriever(store).search("vàng", 1))

    def test_vectors_of_another_model_are_refused(self):
        store, embedder = indexed()
        embedder.name = "other"
        with self.assertRaises(ValueError):
            VectorRetriever(store, embedder)

    def test_hybrid_prefers_what_both_retrievers_found(self):
        a, b, c = (Hit(Chunk(i, i, str(i)), 1.0) for i in (1, 2, 3))
        fixed = lambda *hits: SimpleNamespace(search=lambda query, limit: list(hits))
        merged = HybridRetriever([fixed(a, b), fixed(c, b)]).search("q", 3)
        self.assertEqual(merged[0].chunk.first_id, 2)

    def test_context_merges_overlapping_neighbours_and_keeps_rank_order(self):
        posts = [Post(i, "d", f"post {i}") for i in range(1, 21)]
        store = SqliteStore(":memory:")
        store.rebuild(posts, [Chunk(p.id, p.id, p.text) for p in posts], FakeEmbedder())
        hits = [Hit(Chunk(i, i, ""), 0) for i in (15, 3, 4)]
        passages = NeighbourContext(store).build(hits)
        self.assertEqual([(p.posts[0].id, p.posts[-1].id) for p in passages], [(14, 17), (2, 6)])


class FakeChat:
    def __init__(self, statements=None, finish_reason="stop", error=None):
        self.requests = []
        self.error = error
        parsed = None if statements is None else Reply(statements=statements)
        choice = SimpleNamespace(finish_reason=finish_reason, message=SimpleNamespace(parsed=parsed))
        self.reply = SimpleNamespace(choices=[choice], usage=None)
        self.chat = SimpleNamespace(completions=SimpleNamespace(parse=self.parse))

    def parse(self, **request):
        self.requests.append(request)
        if self.error:
            raise self.error
        return self.reply


class GeneratorTest(unittest.TestCase):
    passages = [Passage((Post(1, "d", "a"),)), Passage((Post(5, "d", "b"), Post(6, "d", "c")))]

    def test_sources_are_numbered_and_unknown_ids_dropped(self):
        client = FakeChat([{"text": "Một.", "sources": [6, 6, 999]}, {"text": "Hai.", "sources": [1, 6]}, {"text": "Ba.", "sources": []}])
        answer = ChatGenerator(client).answer("q", self.passages)
        self.assertEqual(answer.text, "Một.[1] Hai.[2][1] Ba.")
        self.assertEqual([source.id for source in answer.sources], [6, 1])

    def test_no_passages_means_no_model_call(self):
        client = FakeChat()
        self.assertEqual(ChatGenerator(client).answer("q", []).text, NO_CONTEXT)
        self.assertEqual(client.requests, [])

    def test_cut_off_empty_or_failed_reply_is_an_error(self):
        for client in (FakeChat([], finish_reason="length"), FakeChat(None), FakeChat(error=openai.OpenAIError("x"))):
            with self.assertRaises(GenerationError):
                ChatGenerator(client).answer("q", self.passages)

    def test_whole_pipeline_sends_the_right_post(self):
        store, embedder = indexed()
        client = FakeChat([])
        rag_pipeline(store, embedder, ChatGenerator(client)).ask("tồn kho nhà đất")
        self.assertIn(f"[3] {POSTS[2].text}", client.requests[0]["messages"][1]["content"])


class EvaluateTest(unittest.TestCase):
    def test_metrics(self):
        hit = lambda i: Hit(Chunk(i, i + 1, ""), 0)
        retriever = SimpleNamespace(search=lambda query, limit: [hit(1), hit(10)])
        result = evaluate(retriever, [{"question": "a", "posts": [2]}, {"question": "b", "posts": [10]}, {"question": "c", "posts": [99]}])
        self.assertAlmostEqual(result["hit@1"], 1 / 3)
        self.assertAlmostEqual(result["mrr"], 0.5)
        self.assertEqual(result["missed"], ["c"])

    def test_question_file_is_valid(self):
        self.assertTrue(all(item["question"] and item["posts"] for item in load_questions()))

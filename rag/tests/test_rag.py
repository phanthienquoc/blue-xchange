import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from rag.components.chunker import PostChunker
from rag.components.context import NeighbourContext
from rag.components.generator import NO_CONTEXT, ClaudeGenerator, GenerationError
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


class FakeClaude:
    def __init__(self, stop_reason="end_turn"):
        self.requests = []
        text = lambda text, *documents: SimpleNamespace(
            type="text", text=text, citations=[SimpleNamespace(document_index=i, start_block_index=0, end_block_index=1) for i in documents] or None
        )
        self.message = SimpleNamespace(
            stop_reason=stop_reason, model="m", usage=SimpleNamespace(input_tokens=1, output_tokens=2),
            content=[SimpleNamespace(type="thinking"), text("Một", 1, 1), text(". "), text("Hai", 0, 1)],
        )
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self.stream))

    @contextmanager
    def stream(self, **request):
        self.requests.append(request)
        yield SimpleNamespace(get_final_message=lambda: self.message)


class GeneratorTest(unittest.TestCase):
    passages = [Passage((Post(1, "d", "a"),)), Passage((Post(5, "d", "b"), Post(6, "d", "c")))]

    def test_citations_become_numbered_sources(self):
        answer = ClaudeGenerator(client=FakeClaude()).answer("q", self.passages)
        self.assertEqual(answer.text, "Một[1]. Hai[2][1]")
        self.assertEqual([source.id for source in answer.sources], [5, 1])

    def test_no_passages_means_no_model_call(self):
        client = FakeClaude()
        self.assertEqual(ClaudeGenerator(client=client).answer("q", []).text, NO_CONTEXT)
        self.assertEqual(client.requests, [])

    def test_refusal_or_cut_off_is_an_error(self):
        for reason in ("refusal", "max_tokens"):
            with self.assertRaises(GenerationError):
                ClaudeGenerator(client=FakeClaude(reason)).answer("q", self.passages)

    def test_whole_pipeline_sends_the_right_post(self):
        store, embedder = indexed()
        client = FakeClaude()
        client.message.content = []
        pipeline = rag_pipeline(store, embedder, ClaudeGenerator(client=client))
        pipeline.ask("tồn kho nhà đất")
        content = client.requests[0]["messages"][0]["content"]
        self.assertIn(POSTS[2].text, [block["text"] for block in content[0]["source"]["content"]])
        self.assertEqual(content[-1]["text"], "tồn kho nhà đất")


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

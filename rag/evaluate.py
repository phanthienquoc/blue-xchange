"""Measures search on its own: does the post that answers a question get found?"""
import json
from pathlib import Path

from rag.types import Retriever

QUESTIONS = Path(__file__).parent / "eval" / "retrieval.jsonl"


def load_questions(path: Path = QUESTIONS) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def evaluate(retriever: Retriever, questions: list[dict], limit: int = 20) -> dict:
    """hit@k: share of questions with an expected post in the first k results. mrr: mean of 1/rank."""
    ranks = []
    for item in questions:
        hits = retriever.search(item["question"], limit)
        ranks.append(next(
            (rank for rank, hit in enumerate(hits, 1)
             if any(hit.chunk.first_id <= post <= hit.chunk.last_id for post in item["posts"])), None,
        ))
    total = len(questions)
    return {
        "hit@1": sum(rank == 1 for rank in ranks) / total,
        "hit@5": sum(rank is not None and rank <= 5 for rank in ranks) / total,
        f"hit@{limit}": sum(rank is not None for rank in ranks) / total,
        "mrr": sum(1 / rank for rank in ranks if rank) / total,
        "missed": [item["question"] for item, rank in zip(questions, ranks) if rank is None],
    }

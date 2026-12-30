import argparse
import json
import os
import sys
from pathlib import Path

import openai

from rag import evaluate
from rag.components.embedder import FastEmbedder
from rag.components.generator import DEFAULT_MODEL, GEMINI_URL, ChatGenerator, GenerationError
from rag.components.loader import TelegramExportLoader
from rag.pipeline import SEARCH_LIMIT, default_retriever, index_pipeline, open_store, rag_pipeline
from rag.types import Answer


def show(answer: Answer) -> None:
    print(answer.text)
    if answer.sources:
        print("\nNguồn:")
        for number, source in enumerate(answer.sources, 1):
            print(f"  [{number}] {source.link or f'#{source.id}'}  {source.text[:80]!r}")


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m rag", description="Ask questions about an exported Telegram channel.")
    parser.add_argument("--index", type=Path, default=Path("data/rag/index.sqlite3"))
    commands = parser.add_subparsers(dest="command", required=True)
    index = commands.add_parser("index", help="build or update the index from an /export JSON file")
    index.add_argument("file", type=Path)
    search = commands.add_parser("search", help="show what search finds, without a language model")
    search.add_argument("question")
    ask = commands.add_parser("ask", help="answer with sources; without a question, ask repeatedly")
    ask.add_argument("question", nargs="?")
    ask.add_argument("--json", action="store_true", help="print the answer as JSON")
    ask.add_argument("--model", default=DEFAULT_MODEL)
    commands.add_parser("eval", help="measure search on rag/eval/retrieval.jsonl")
    args = parser.parse_args()

    if args.command == "index":
        store = open_store(args.index)
        result = index_pipeline(TelegramExportLoader(args.file), store, FastEmbedder()).run()
        print(f"{result['posts']} posts, {result['chunks']} chunks, {result['embedded']} newly embedded")
        return 0

    if not args.index.is_file():
        print(f"No index at {args.index}. Run: python -m rag index <export.json>", file=sys.stderr)
        return 1
    store = open_store(args.index)
    embedder = FastEmbedder()

    if args.command == "search":
        for hit in default_retriever(store, embedder).search(args.question, SEARCH_LIMIT):
            print(f"#{hit.chunk.first_id}  {hit.chunk.text[:200]!r}")
    elif args.command == "eval":
        for name, value in evaluate.evaluate(default_retriever(store, embedder), evaluate.load_questions()).items():
            print(f"{name}: {value:.2f}" if isinstance(value, float) else f"{name}: {value}")
    else:
        key = os.getenv("GEMINI_API_KEY")
        if not key:
            print("Set GEMINI_API_KEY to ask questions. search and eval work without it.", file=sys.stderr)
            return 1
        client = openai.OpenAI(api_key=key, base_url=GEMINI_URL, timeout=120, max_retries=4)
        pipeline = rag_pipeline(store, embedder, ChatGenerator(client, args.model))
        try:
            if args.question:
                answer = pipeline.ask(args.question)
                if args.json:
                    print(json.dumps({
                        "text": answer.text,
                        "sources": [{"id": source.id, "link": source.link} for source in answer.sources],
                    }, ensure_ascii=False))
                else:
                    show(answer)
            else:
                while question := input("\nHỏi (Enter để thoát): ").strip():
                    show(pipeline.ask(question))
        except (EOFError, KeyboardInterrupt):
            print()
        except GenerationError as exc:
            print(exc, file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

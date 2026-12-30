import argparse
import sys
from pathlib import Path

import anthropic

from rag import evaluate
from rag.components.embedder import FastEmbedder
from rag.components.generator import ClaudeGenerator, GenerationError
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
    ask.add_argument("--model", default="claude-opus-5-6")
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
        pipeline = rag_pipeline(store, embedder, ClaudeGenerator(args.model))
        try:
            if args.question:
                show(pipeline.ask(args.question))
            else:
                while question := input("\nHỏi (Enter để thoát): ").strip():
                    show(pipeline.ask(question))
        except (EOFError, KeyboardInterrupt):
            print()
        except GenerationError as exc:
            print(exc, file=sys.stderr)
            return 1
        except TypeError as exc:
            # How the SDK reports that no credentials are set at all.
            if "authentication" not in str(exc):
                raise
            print("No Claude credentials. Set ANTHROPIC_API_KEY.", file=sys.stderr)
            return 1
        except anthropic.AuthenticationError:
            print("Claude rejected the credentials. Check ANTHROPIC_API_KEY.", file=sys.stderr)
            return 1
        except anthropic.RateLimitError:
            print("Claude's rate limit was reached. Try again later.", file=sys.stderr)
            return 1
        except anthropic.APIStatusError as exc:
            print(f"Claude returned an error ({exc.status_code}): {exc.message}", file=sys.stderr)
            return 1
        except anthropic.APIConnectionError:
            print("Could not reach Claude. Check the network connection.", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

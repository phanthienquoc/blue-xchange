"""Runs the RAG in rag/ for the worker.

It is a separate, low-priority process with its own packages: loading a model must not slow down
or crash the process that copies signals. Its memory is free again after each question.
"""
import asyncio
import json
import os
from pathlib import Path

RAG_PYTHON = os.getenv("RAG_PYTHON", "/opt/rag/bin/python")
RAG_DATA = Path(os.getenv("RAG_DATA", "/data/rag"))
ASK_TIMEOUT = 180
# The first run also downloads the embedding model, about 130 MB.
INDEX_TIMEOUT = 1800
TELEGRAM_LIMIT = 4096


class AssistantError(Exception):
    """A failure whose text can be shown to the user."""


async def run_rag(*args: str, timeout: float) -> str:
    # Only what it needs: not the Telegram credentials.
    env = {key: os.environ[key] for key in ("PATH", "HOME", "GEMINI_API_KEY") if key in os.environ}
    env["FASTEMBED_CACHE_PATH"] = str(RAG_DATA / "models")
    RAG_DATA.mkdir(parents=True, exist_ok=True)
    process = await asyncio.create_subprocess_exec(
        "nice", "-n", "10", RAG_PYTHON, "-m", "rag", "--index", str(RAG_DATA / "index.sqlite3"), *args,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env,
    )
    try:
        out, err = await asyncio.wait_for(process.communicate(), timeout)
    except asyncio.TimeoutError as exc:
        raise AssistantError("Chạy quá lâu nên đã dừng. Thử lại sau nhé.") from exc
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    if process.returncode != 0:
        lines = err.decode(errors="replace").strip().splitlines()
        raise AssistantError(lines[-1] if lines else f"RAG dừng với mã {process.returncode}")
    return out.decode()


async def build_index(export: Path) -> str:
    return (await run_rag("index", str(export), timeout=INDEX_TIMEOUT)).strip()


async def ask(question: str) -> str:
    if not (RAG_DATA / "index.sqlite3").is_file():
        raise AssistantError("Chưa có dữ liệu. Gửi /index @tên_channel trước nhé.")
    # After "--" a question that starts with a dash is not read as an option.
    return format_answer(json.loads(await run_rag("ask", "--json", "--", question, timeout=ASK_TIMEOUT)))


def format_answer(answer: dict) -> str:
    text = answer["text"][:TELEGRAM_LIMIT]
    for number, source in enumerate(answer["sources"], 1):
        line = f"[{number}] {source['link'] or '#' + str(source['id'])}"
        separator = "\n\nNguồn:\n" if number == 1 else "\n"
        if len(text) + len(separator) + len(line) > TELEGRAM_LIMIT:
            break
        text += separator + line
    return text

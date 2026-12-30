import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import assistant

SCRIPT = """#!/bin/sh
{body}
"""


class AssistantTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        for name, value in (("RAG_DATA", self.root), ("RAG_PYTHON", str(self.root / "python"))):
            patcher = patch.object(assistant, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def program(self, body):
        path = self.root / "python"
        path.write_text(SCRIPT.format(body=body))
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        (self.root / "index.sqlite3").touch()

    async def test_answer_lists_its_sources(self):
        answer = json.dumps({"text": "Có.[1]", "sources": [{"id": 7, "link": "https://t.me/x/7"}]})
        self.program(f"echo '{answer}'")
        self.assertEqual(await assistant.ask("q"), "Có.[1]\n\nNguồn:\n[1] https://t.me/x/7")

    async def test_telegram_credentials_are_not_passed_on(self):
        self.program("env")
        with patch.dict(os.environ, {"TG_API_HASH": "secret", "GEMINI_API_KEY": "key"}):
            output = await assistant.run_rag("x", timeout=5)
        self.assertNotIn("secret", output)
        self.assertIn("GEMINI_API_KEY=key", output)

    async def test_failure_shows_the_last_error_line(self):
        self.program("echo noise >&2; echo limit reached >&2; exit 1")
        with self.assertRaisesRegex(assistant.AssistantError, "^limit reached$"):
            await assistant.ask("q")

    async def test_slow_run_is_stopped(self):
        self.program("exec sleep 30")
        with self.assertRaises(assistant.AssistantError):
            await assistant.run_rag("x", timeout=0.2)

    async def test_asking_before_indexing_explains_what_to_do(self):
        with self.assertRaisesRegex(assistant.AssistantError, "/index"):
            await assistant.ask("q")

    def test_long_answer_fits_one_message(self):
        sources = [{"id": i, "link": "https://t.me/x/" + "9" * 90} for i in range(80)]
        text = assistant.format_answer({"text": "a" * 1000, "sources": sources})
        self.assertLessEqual(len(text), assistant.TELEGRAM_LIMIT)

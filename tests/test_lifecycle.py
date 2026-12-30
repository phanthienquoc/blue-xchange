import asyncio
import os
import re
import signal
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

_tmp = tempfile.TemporaryDirectory()
os.environ.update(
    TG_SESSION=f"{_tmp.name}/test.session",
    TG_API_ID="1",
    TG_API_HASH="test",
    READY_FILE=f"{_tmp.name}/ready",
    FORWARD_SOURCE_IDS="-1001",
)

from app import main as worker  # noqa: E402

worker_client = worker.client



class LifecycleTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        worker.inflight.clear()
        self.client = AsyncMock()
        patcher = patch.object(worker, "client", self.client)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_sigterm_waits_for_running_copy_before_disconnect(self):
        events = []
        self.client.disconnect.side_effect = lambda: events.append("disconnect")

        async def copy_message():
            worker.track_inflight()
            events.append("start")
            os.kill(os.getpid(), signal.SIGTERM)
            await asyncio.sleep(0.1)
            events.append("copied")

        async def service():
            asyncio.create_task(copy_message())
            await asyncio.Event().wait()

        await worker.supervise(service())
        self.assertEqual(events, ["start", "copied", "disconnect"])

    async def test_drain_is_bounded(self):
        async def stuck():
            worker.track_inflight()
            await asyncio.Event().wait()

        task = asyncio.create_task(stuck())
        await asyncio.sleep(0)
        await asyncio.wait_for(worker.drain_inflight(timeout=0.05), 1)
        task.cancel()

    async def test_service_ending_is_a_failure(self):
        with self.assertRaises(RuntimeError):
            await worker.supervise(asyncio.sleep(0), asyncio.Event().wait())
        self.client.disconnect.assert_awaited_once()

    async def test_unauthorized_session_never_prompts_or_becomes_ready(self):
        self.client.is_user_authorized.return_value = False
        with self.assertRaises(RuntimeError):
            await worker.run_telethon()
        self.client.start.assert_not_called()
        self.assertFalse(Path(os.environ["READY_FILE"]).exists())

    async def test_config_changes_apply_live_and_bad_ones_are_ignored(self):
        answers = [{"FORWARD_SOURCE_IDS": [-7]}, OSError("down"), {"FORWARD_SOURCE_IDS": "bad"}, {}]
        seen = []

        async def fetch(_url):
            seen.append(worker.settings.FORWARD_SOURCE_IDS)
            if not answers:
                raise asyncio.CancelledError
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        with (
            patch.object(worker, "settings", worker.env_settings),
            patch.object(worker, "fetch_config", fetch),
            patch.object(worker, "CONFIG_REFRESH_SECONDS", 0),
            self.assertRaises(asyncio.CancelledError),
        ):
            await worker.watch_db_config()
        self.assertEqual(seen, [[-1001], [-7], [-7], [-7], [-1001]])


if __name__ == "__main__":
    unittest.main()


class ExportCommandTest(unittest.IsolatedAsyncioTestCase):
    async def test_export_sends_both_files_to_saved_messages(self):
        event = AsyncMock()
        event.pattern_match = re.match(r"^/export(?:\s+(\S+))?", "/export @x")
        chat = SimpleNamespace(id=5, title="T", username="x")
        rows = [{"id": 1, "date": "2026-12-23T00:00:00+00:00", "text": "a", "html": "a",
                 "media": None, "reply_to": None, "link": None}]
        sent = []

        async def send_file(target, files, caption):
            sent.append((target, [file.name for file in files], all(file.exists() for file in files)))

        with patch.object(worker, "client", AsyncMock(send_file=send_file)), \
                patch.object(worker, "find_chat", AsyncMock(return_value=chat)), \
                patch.object(worker, "read_history", AsyncMock(return_value=rows)):
            await worker.export_history(event)
        self.assertEqual(sent, [("me", ["x.html", "x.json"], True)])

    async def test_index_then_ask(self):
        event = AsyncMock()
        status = event.reply.return_value
        event.pattern_match = re.match(r"^/index(?:\s+(\S+))?", "/index @x")
        chat = SimpleNamespace(id=5, title="T", username="x")
        seen = []

        async def build_index(path):
            seen.append(path.read_text(encoding="utf-8"))
            return "ok"

        with patch.object(worker, "find_chat", AsyncMock(return_value=chat)), \
                patch.object(worker, "read_history", AsyncMock(return_value=[])), \
                patch.object(worker, "build_index", build_index):
            await worker.index_history(event)
        self.assertIn('"messages"', seen[0])
        self.assertIn("/ask", status.edit.await_args.args[0])

        event.pattern_match = re.match(r"^/ask(?:\s+([\s\S]+))?$", "/ask dòng 1\ndòng 2")
        with patch.object(worker, "ask", AsyncMock(return_value="*trả lời*")) as ask:
            await worker.answer_question(event)
        ask.assert_awaited_once_with("dòng 1\ndòng 2")
        status.edit.assert_awaited_with("*trả lời*", parse_mode=None, link_preview=False)

    async def test_commands_do_not_run_at_the_same_time(self):
        event = AsyncMock()
        event.pattern_match = re.match(r"^/ask(?:\s+([\s\S]+))?$", "/ask a")
        async with worker.command_lock:
            with patch.object(worker, "ask", AsyncMock()) as ask:
                await worker.answer_question(event)
        ask.assert_not_awaited()
        event.reply.assert_awaited_once_with(worker.BUSY)

    def test_commands_listen_only_to_own_saved_messages(self):
        for command in (worker.export_history, worker.index_history, worker.answer_question):
            builders = [event for callback, event in worker_client.list_event_handlers() if callback is command]
            self.assertEqual(len(builders), 1)
            self.assertTrue(builders[0].outgoing)
            self.assertEqual(builders[0].chats, "me")

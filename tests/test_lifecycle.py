import asyncio
import os
import signal
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

_tmp = tempfile.TemporaryDirectory()
os.environ.update(
    TG_SESSION=f"{_tmp.name}/test.session",
    TG_API_ID="1",
    TG_API_HASH="test",
    READY_FILE=f"{_tmp.name}/ready",
    SIGNAL_SOURCE_IDS="-1001",
    FORWARD_SOURCE_IDS="-2002",
    FORWARD_ROUTE_MAP='{"-2002": "-1001"}',
    TCE_SIGNAL_TARGET="@tce_bot",
)

from telethon.tl.types import MessageMediaWebPage  # noqa: E402

from app import main as worker  # noqa: E402

SIGNAL = "GOLD BUY 4300-4297\nTP1 4305\nTP2 4310\nSL 4290"
TO_TCE = "XAUUSD BUY\nENTRY 4297\nTP 4310\nSL 4290"


class LifecycleTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        worker.inflight.clear()
        worker.relayed.clear()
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

    def post(self, chat_id=-1001, age=0, is_reply=False, media=None, text=SIGNAL):
        date = datetime.now(timezone.utc) - timedelta(seconds=age)
        return SimpleNamespace(chat_id=chat_id, raw_text=text, message=SimpleNamespace(
            id=1, is_reply=is_reply, date=date, media=media, message=text,
            entities=None, photo=media, document=None,
        ))

    async def test_a_signal_from_the_channel_goes_to_tce_once(self):
        for _ in range(2):
            await worker.on_signal_post(self.post())
        self.client.send_message.assert_awaited_once_with("@tce_bot", TO_TCE)

    async def test_a_link_preview_is_still_text(self):
        await worker.on_signal_post(self.post(media=MessageMediaWebPage(webpage=None)))
        self.client.send_message.assert_awaited_once()

    async def test_everything_else_is_skipped(self):
        for case in (
            {"chat_id": -1002}, {"age": 600}, {"is_reply": True}, {"text": "good morning"},
            {"media": "photo"}, {"text": ""},
        ):
            with self.subTest(case=case):
                worker.relayed.clear()
                await worker.on_signal_post(self.post(**case))
                self.client.send_message.assert_not_called()

    async def test_a_signal_this_service_copies_into_the_channel_is_sent_too(self):
        await worker.forward_all_messages(self.post(chat_id=-2002))
        calls = [call.args for call in self.client.send_message.await_args_list]
        self.assertEqual(calls, [(-1001, SIGNAL), ("@tce_bot", TO_TCE)])

    async def test_a_copied_photo_is_not_a_signal(self):
        await worker.forward_all_messages(self.post(chat_id=-2002, media="photo"))
        self.client.send_file.assert_awaited_once()
        self.client.send_message.assert_not_called()

    async def test_backfilled_posts_are_never_sent(self):
        with patch.object(worker, "history_clone", SimpleNamespace(should_buffer=lambda source: source == -2002)):
            await worker.on_signal_post(self.post())
        self.client.send_message.assert_not_called()

    async def test_a_failed_send_is_not_repeated(self):
        self.client.send_message.side_effect = RuntimeError("network")
        for _ in range(2):
            await worker.on_signal_post(self.post())
        self.client.send_message.assert_awaited_once()

    async def test_config_changes_apply_live_and_bad_ones_are_ignored(self):
        answers = [{"SIGNAL_SOURCE_IDS": [-7]}, OSError("down"), {"SIGNAL_SOURCE_IDS": "bad"}, {}]
        seen = []

        async def fetch(_url):
            seen.append(worker.settings.SIGNAL_SOURCE_IDS)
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

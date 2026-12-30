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
    TCE_SIGNAL_TARGET="@tce_bot",
)

from app import main as worker  # noqa: E402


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

    async def relay(self, chat_id=-1001, age=0, is_reply=False, text="GOLD BUY 4300-4297\nTP1 4305\nTP2 4310\nSL 4290"):
        await worker.relay_signal(SimpleNamespace(
            chat_id=chat_id,
            raw_text=text,
            message=SimpleNamespace(
                id=1, is_reply=is_reply, date=datetime.now(timezone.utc) - timedelta(seconds=age)
            ),
        ))
        return self.client.send_message

    async def test_signal_from_a_chosen_channel_goes_to_tce(self):
        (await self.relay()).assert_awaited_once_with("@tce_bot", "XAUUSD BUY\nENTRY 4297\nTP 4310\nSL 4290")

    async def test_other_channels_old_posts_and_replies_are_not_sent(self):
        for case in ({"chat_id": -1002}, {"age": 600}, {"is_reply": True}, {"text": "good morning"}):
            (await self.relay(**case)).assert_not_called()

    async def test_a_failed_send_is_not_repeated(self):
        self.client.send_message.side_effect = RuntimeError("network")
        (await self.relay()).assert_awaited_once()


if __name__ == "__main__":
    unittest.main()

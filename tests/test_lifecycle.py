import asyncio
import os
import signal
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

_tmp = tempfile.TemporaryDirectory()
os.environ.update(
    TG_SESSION=f"{_tmp.name}/test.session",
    TG_API_ID="1",
    TG_API_HASH="test",
    READY_FILE=f"{_tmp.name}/ready",
)

from app import main as worker  # noqa: E402


class LifecycleTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        worker.shutting_down = False
        worker.inflight.clear()
        self.client = AsyncMock()
        patcher = patch.object(worker, "client", self.client)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_sigterm_waits_for_inflight_order_before_disconnect(self):
        events = []
        self.client.disconnect.side_effect = lambda: events.append("disconnect")

        async def place_order():
            worker.track_inflight()
            events.append("entry")
            os.kill(os.getpid(), signal.SIGTERM)
            await asyncio.sleep(0.1)
            events.append("stop-loss")

        async def service():
            asyncio.create_task(place_order())
            await asyncio.Event().wait()

        await worker.supervise(service())
        self.assertEqual(events, ["entry", "stop-loss", "disconnect"])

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


if __name__ == "__main__":
    unittest.main()

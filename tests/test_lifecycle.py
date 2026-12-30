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
    FORWARD_SOURCE_IDS="-1001",
    FORWARD_SOURCE_IDS="-2002",
    FORWARD_ROUTE_MAP='{"-2002": "-1001"}',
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

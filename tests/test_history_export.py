import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telethon.errors import FloodWaitError

from app import history_export as export


def message(id, text="", action=None, photo=None):
    return SimpleNamespace(
        id=id, date=datetime(2026, 12, 23, 18, 0, tzinfo=timezone.utc), raw_text=text, entities=None,
        action=action, media=photo, photo=photo, file=None, reply_to_msg_id=None,
    )


class FakeClient:
    """Stops once with a flood wait, as Telegram does on long histories."""

    def __init__(self, messages, flood_after=None):
        self.messages, self.flood_after = messages, flood_after

    async def iter_messages(self, chat, reverse, min_id):
        assert reverse
        for item in self.messages:
            if item.id <= min_id:
                continue
            yield item
            if item.id == self.flood_after:
                self.flood_after = None
                raise FloodWaitError(request=None, capture=5)


class HistoryExportTest(unittest.IsolatedAsyncioTestCase):
    async def test_flood_wait_continues_without_gap_or_duplicate(self):
        client = FakeClient([message(i, f"m{i}") for i in range(1, 6)], flood_after=3)
        with patch.object(export.asyncio, "sleep", AsyncMock()) as sleep:
            rows = await export.read_history(client, SimpleNamespace(username="x"))
        self.assertEqual([row["id"] for row in rows], [1, 2, 3, 4, 5])
        sleep.assert_awaited_once_with(6)

    async def test_files_escape_text_and_skip_service_messages(self):
        client = FakeClient([message(1, action=object()), message(2, "<script>a</script> tiếng Việt"), message(3, photo=True)])
        rows = await export.read_history(client, SimpleNamespace(username="x"))
        with tempfile.TemporaryDirectory() as directory:
            page, data = export.write_files(Path(directory), "../a b", "<T>", rows)
            self.assertEqual(page.parent, Path(directory))
            body = page.read_text(encoding="utf-8")
            saved = json.loads(data.read_text(encoding="utf-8"))
        self.assertNotIn("<script>a", body)
        self.assertIn("&lt;T&gt;", body)
        # 18:00 UTC is already the next day in Vietnam.
        self.assertIn("24/12/2026", body)
        self.assertIn("[photo]", body)
        self.assertEqual(saved["count"], 2)
        self.assertEqual(saved["messages"][0]["text"], "<script>a</script> tiếng Việt")

    async def test_protected_chat_is_refused_unless_owned(self):
        client = AsyncMock()
        client.get_entity.return_value = SimpleNamespace(noforwards=True, creator=False, admin_rights=None)
        with self.assertRaises(export.ExportError):
            await export.find_chat(client, "@x")
        client.get_entity.return_value.creator = True
        await export.find_chat(client, "https://t.me/s/x")
        client.get_entity.assert_awaited_with("x")

    async def test_numeric_id_unknown_to_the_session_is_looked_up(self):
        client = AsyncMock()
        chat = SimpleNamespace(noforwards=False)
        client.get_entity.side_effect = [ValueError(), chat]
        self.assertIs(await export.find_chat(client, "-1006039624931"), chat)
        client.get_dialogs.assert_awaited_once()

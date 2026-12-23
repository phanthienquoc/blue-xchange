"""One-time resumable Telegram history copier.

This copies accessible source messages as new messages authored by the connected
user account. It does not use Telegram's native forward operation and does not
attempt to bypass protected-content restrictions.
"""
import asyncio
import random
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from telethon.errors import FloodWaitError


class HistoryClone:
    def __init__(self, client, settings, logger):
        self.client = client
        self.settings = settings
        self.log = logger
        self.db_path = Path(settings.HISTORY_CLONE_DB_PATH)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.db_path))
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute(
            """CREATE TABLE IF NOT EXISTS clone_progress (
                source_chat_id INTEGER PRIMARY KEY,
                last_message_id INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            )"""
        )
        self.db.execute(
            """CREATE TABLE IF NOT EXISTS clone_items (
                source_chat_id INTEGER NOT NULL,
                source_message_id INTEGER NOT NULL,
                destination_chat_id INTEGER NOT NULL,
                destination_message_id INTEGER,
                status TEXT NOT NULL,
                error TEXT,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (source_chat_id, source_message_id)
            )"""
        )
        self.db.commit()

    def _last_id(self, source_id: int) -> int:
        row = self.db.execute(
            "SELECT last_message_id FROM clone_progress WHERE source_chat_id=?",
            (source_id,),
        ).fetchone()
        return int(row[0]) if row else 0

    def _record(self, source_id: int, message_id: int, destination_id: int,
                status: str, destination_message_id=None, error=None):
        now = datetime.now(timezone.utc).isoformat()
        self.db.execute(
            """INSERT OR REPLACE INTO clone_items
               (source_chat_id, source_message_id, destination_chat_id,
                destination_message_id, status, error, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (source_id, message_id, destination_id, destination_message_id,
             status, error, now),
        )
        self.db.execute(
            """INSERT INTO clone_progress(source_chat_id, last_message_id, updated_at)
               VALUES (?, ?, ?)
               ON CONFLICT(source_chat_id) DO UPDATE SET
                 last_message_id=excluded.last_message_id,
                 updated_at=excluded.updated_at""",
            (source_id, message_id, now),
        )
        self.db.commit()

    async def _send_with_flood_wait(self, send_coro_factory):
        while True:
            try:
                return await send_coro_factory()
            except FloodWaitError as exc:
                wait_seconds = max(1, int(exc.seconds)) + 1
                self.log.warning("Telegram FloodWait: pausing clone for %s seconds", wait_seconds)
                await asyncio.sleep(wait_seconds)

    async def _copy_message(self, message, destination_id: int):
        text = message.message or ""
        entities = message.entities or None

        if message.photo or message.document:
            try:
                sent = await self._send_with_flood_wait(
                    lambda: self.client.send_file(
                        destination_id,
                        message.media,
                        caption=text or None,
                        formatting_entities=entities if text else None,
                    )
                )
                return "copied_media", sent
            except Exception as exc:
                # Respect protected content and inaccessible media; never attempt
                # alternate extraction or other protection-bypass techniques.
                self.log.warning(
                    "History media copy failed source_message_id=%s: %s",
                    message.id, type(exc).__name__,
                )
                if text:
                    sent = await self._send_with_flood_wait(
                        lambda: self.client.send_message(
                            destination_id, text, formatting_entities=entities
                        )
                    )
                    return "fallback_text", sent
                return "media_unavailable", None

        if text:
            sent = await self._send_with_flood_wait(
                lambda: self.client.send_message(
                    destination_id, text, formatting_entities=entities
                )
            )
            return "copied_text", sent

        return "skipped_empty_or_service", None

    async def run(self):
        route_map = self.settings.FORWARD_ROUTE_MAP or {}
        source_ids = self.settings.HISTORY_CLONE_SOURCE_IDS or []
        min_delay = max(0.0, float(self.settings.HISTORY_CLONE_MIN_DELAY_SECONDS))
        max_delay = max(min_delay, float(self.settings.HISTORY_CLONE_MAX_DELAY_SECONDS))
        dry_run = bool(self.settings.HISTORY_CLONE_DRY_RUN)

        if not source_ids:
            self.log.warning("History clone enabled but HISTORY_CLONE_SOURCE_IDS is empty")
            return

        try:
            for source_id in source_ids:
                destination_raw = route_map.get(str(source_id))
                if not destination_raw:
                    self.log.warning("History clone source=%s has no explicit destination; skipping", source_id)
                    continue
                destination_id = int(destination_raw)
                last_id = self._last_id(source_id)
                latest = await self.client.get_messages(source_id, limit=1)
                snapshot_max_id = latest[0].id if latest else 0
                if snapshot_max_id <= last_id:
                    self.log.info("History already up to date source=%s last_id=%s", source_id, last_id)
                    continue

                self.log.info(
                    "History clone started source=%s destination=%s after_id=%s through_id=%s dry_run=%s",
                    source_id, destination_id, last_id, snapshot_max_id, dry_run,
                )
                copied = 0
                async for message in self.client.iter_messages(
                    source_id,
                    reverse=True,
                    min_id=last_id,
                    max_id=snapshot_max_id + 1,
                ):
                    if message.id <= last_id:
                        continue
                    if dry_run:
                        copied += 1
                        continue

                    try:
                        status, sent = await self._copy_message(message, destination_id)
                    except FloodWaitError:
                        raise
                    except Exception as exc:
                        self.log.exception(
                            "History clone stopped at source=%s message=%s; will resume from checkpoint",
                            source_id, message.id,
                        )
                        break

                    sent_id = None
                    if sent is not None:
                        sent_id = sent.id if isinstance(sent, list) else getattr(sent, "id", None)
                    self._record(
                        source_id, message.id, destination_id, status,
                        destination_message_id=sent_id,
                    )
                    copied += 1
                    self.log.info(
                        "History item source=%s message=%s status=%s destination=%s",
                        source_id, message.id, status, destination_id,
                    )
                    if max_delay > 0:
                        await asyncio.sleep(random.uniform(min_delay, max_delay))

                self.log.info(
                    "History clone source complete source=%s processed=%s snapshot_max_id=%s",
                    source_id, copied, snapshot_max_id,
                )
        finally:
            self.db.close()

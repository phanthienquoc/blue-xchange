"""Resumable Telegram history copier with an ordered live-message handoff.

While historical backfill is running, live events from backfilled sources are
persisted in SQLite instead of being sent immediately. Once all history is
copied, queued live events are drained in source chronology before live
forwarding is released.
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
        self.db.execute(
            """CREATE TABLE IF NOT EXISTS pending_live_messages (
                source_chat_id INTEGER NOT NULL,
                source_message_id INTEGER NOT NULL,
                message_date REAL NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'pending',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (source_chat_id, source_message_id)
            )"""
        )
        self.db.execute(
            """CREATE TABLE IF NOT EXISTS clone_source_state (
                source_chat_id INTEGER PRIMARY KEY,
                status TEXT NOT NULL DEFAULT 'RUNNING',
                retry_count INTEGER NOT NULL DEFAULT 0,
                next_retry_at REAL NOT NULL DEFAULT 0,
                last_error TEXT,
                updated_at TEXT NOT NULL
            )"""
        )
        # COMPLETED describes the previous process's history snapshot, not a
        # permanent terminal state. Re-scan from the durable checkpoint after
        # restart so messages posted while the worker was offline are backfilled.
        self.db.execute(
            """UPDATE clone_source_state
               SET status='RUNNING', retry_count=0, next_retry_at=0,
                   last_error=NULL, updated_at=?
               WHERE status='COMPLETED'""",
            (datetime.now(timezone.utc).isoformat(),),
        )
        self.db.commit()

        self.route_map = settings.FORWARD_ROUTE_MAP or {}
        self.source_ids = settings.HISTORY_CLONE_SOURCE_IDS or []
        self.min_delay = max(0.0, float(settings.HISTORY_CLONE_MIN_DELAY_SECONDS))
        self.max_delay = max(self.min_delay, float(settings.HISTORY_CLONE_MAX_DELAY_SECONDS))
        self.dry_run = bool(settings.HISTORY_CLONE_DRY_RUN)
        self.buffered_source_ids = {
            int(source_id)
            for source_id in self.source_ids
            if str(source_id) in self.route_map
        }
        # Dry runs must not hold up real-time forwarding.
        self.buffer_live = bool(self.buffered_source_ids) and not self.dry_run
        # Each source is released independently after its own history and live
        # queue are complete. Other sources may continue retrying meanwhile.
        self.released_source_ids: set[int] = set()

    def should_buffer(self, source_id: int) -> bool:
        return (
            self.buffer_live
            and source_id in self.buffered_source_ids
            and source_id not in self.released_source_ids
        )

    def enqueue_live_event(self, event) -> None:
        """Persist a live message ID; media is fetched later from its source."""
        source_id = int(event.chat_id)
        message_id = int(event.message.id)
        message_date = event.message.date.timestamp() if event.message.date else 0
        now = datetime.now(timezone.utc).isoformat()
        self.db.execute(
            """INSERT OR IGNORE INTO pending_live_messages
               (source_chat_id, source_message_id, message_date, status, updated_at)
               VALUES (?, ?, ?, 'pending', ?)""",
            (source_id, message_id, message_date, now),
        )
        self.db.commit()
        self.log.info(
            "LIVE_MESSAGE_QUEUED source_id=%s message_id=%s",
            source_id, message_id,
        )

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
                 last_message_id=MAX(clone_progress.last_message_id, excluded.last_message_id),
                 updated_at=excluded.updated_at""",
            (source_id, message_id, now),
        )
        self.db.commit()

    def _mark_live_done(self, source_id: int, message_id: int, status: str):
        self.db.execute(
            """UPDATE pending_live_messages
               SET status=?, updated_at=?
               WHERE source_chat_id=? AND source_message_id=?""",
            (status, datetime.now(timezone.utc).isoformat(), source_id, message_id),
        )
        self.db.commit()

    async def _send_with_flood_wait(self, send_coro_factory):
        while True:
            try:
                return await send_coro_factory()
            except FloodWaitError as exc:
                wait_seconds = max(1, int(exc.seconds)) + 1
                self.log.warning(
                    "Telegram FloodWait: pausing copy for %s seconds", wait_seconds
                )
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
                # Never bypass Telegram content protection or inaccessible media.
                self.log.warning(
                    "Media copy failed source_message_id=%s: %s",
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

    def _source_state(self, source_id: int):
        return self.db.execute(
            """SELECT status, retry_count, next_retry_at
               FROM clone_source_state WHERE source_chat_id=?""",
            (source_id,),
        ).fetchone()

    def _set_source_state(
        self, source_id: int, status: str, *, retry_count: int = 0,
        next_retry_at: float = 0, error: str | None = None,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        self.db.execute(
            """INSERT INTO clone_source_state
               (source_chat_id, status, retry_count, next_retry_at, last_error, updated_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(source_chat_id) DO UPDATE SET
                 status=excluded.status,
                 retry_count=excluded.retry_count,
                 next_retry_at=excluded.next_retry_at,
                 last_error=excluded.last_error,
                 updated_at=excluded.updated_at""",
            (source_id, status, retry_count, next_retry_at, error, now),
        )
        self.db.commit()
        self.log.info(
            "HISTORY_SOURCE_STATUS source=%s status=%s retry_count=%s next_retry_at=%.3f error=%s",
            source_id, status, retry_count, next_retry_at, error or "-",
        )

    @staticmethod
    def _history_retry_delay(retry_count: int) -> float:
        # Capped exponential backoff with +/-20% jitter. This bounds retry
        # pressure without permanently abandoning a source after transient RPC errors.
        base = min(300.0, 5.0 * (2 ** min(max(retry_count - 1, 0), 6)))
        return max(1.0, base * random.uniform(0.8, 1.2))

    async def _run_source_history(self, source_id: int, destination_id: int) -> bool:
        state = self._source_state(source_id)
        if state and state[0] == "COMPLETED":
            return True

        now_ts = datetime.now(timezone.utc).timestamp()
        retry_count = int(state[1]) if state else 0
        next_retry_at = float(state[2]) if state else 0.0
        if state and state[0] == "RETRYING" and next_retry_at > now_ts:
            return False

        self._set_source_state(source_id, "RUNNING", retry_count=retry_count)
        last_id = self._last_id(source_id)
        try:
            # GetHistoryRequest failures can occur both here and while the
            # iter_messages async generator is being consumed. Both are caught
            # below and retried from the durable checkpoint.
            latest = await self.client.get_messages(source_id, limit=1)
            snapshot_max_id = latest[0].id if latest else 0
            if snapshot_max_id <= last_id:
                self._set_source_state(source_id, "COMPLETED")
                self.log.info(
                    "History already up to date source=%s last_id=%s",
                    source_id, last_id,
                )
                return True

            self.log.info(
                "History clone started source=%s destination=%s after_id=%s through_id=%s dry_run=%s",
                source_id, destination_id, last_id, snapshot_max_id, self.dry_run,
            )
            processed = 0
            async for message in self.client.iter_messages(
                source_id,
                reverse=True,
                min_id=last_id,
                max_id=snapshot_max_id + 1,
            ):
                if message.id <= last_id:
                    continue

                if self.dry_run:
                    processed += 1
                    continue

                status, sent = await self._copy_message(message, destination_id)
                sent_id = None
                if sent is not None:
                    sent_id = (
                        sent[0].id if isinstance(sent, list) and sent
                        else getattr(sent, "id", None)
                    )
                self._record(
                    source_id, message.id, destination_id, status,
                    destination_message_id=sent_id,
                )
                last_id = message.id
                processed += 1
                self.log.info(
                    "History item source=%s message=%s status=%s destination=%s",
                    source_id, message.id, status, destination_id,
                )
                if self.max_delay > 0:
                    await asyncio.sleep(random.uniform(self.min_delay, self.max_delay))

            if self.dry_run:
                self._set_source_state(source_id, "COMPLETED")
                self.log.info(
                    "History dry run complete source=%s messages_seen=%s; nothing was sent",
                    source_id, processed,
                )
            else:
                self._set_source_state(source_id, "COMPLETED")
                self.log.info(
                    "History clone source snapshot complete source=%s processed=%s checkpoint=%s snapshot_max_id=%s",
                    source_id, processed, self._last_id(source_id), snapshot_max_id,
                )
            return True
        except FloodWaitError as exc:
            retry_count += 1
            wait_seconds = max(1.0, float(exc.seconds) + 1.0)
            retry_at = datetime.now(timezone.utc).timestamp() + wait_seconds
            self._set_source_state(
                source_id, "RETRYING", retry_count=retry_count,
                next_retry_at=retry_at, error=f"FloodWait:{exc.seconds}",
            )
            self.log.warning(
                "Telegram FloodWait source=%s; retry scheduled in %.1fs; checkpoint=%s",
                source_id, wait_seconds, self._last_id(source_id),
            )
            return False
        except Exception as exc:
            retry_count += 1
            wait_seconds = self._history_retry_delay(retry_count)
            retry_at = datetime.now(timezone.utc).timestamp() + wait_seconds
            self._set_source_state(
                source_id, "RETRYING", retry_count=retry_count,
                next_retry_at=retry_at,
                error=f"{type(exc).__name__}: {str(exc)[:300]}",
            )
            self.log.exception(
                "History read failed source=%s; retry_in=%.1fs checkpoint=%s; other sources continue",
                source_id, wait_seconds, self._last_id(source_id),
            )
            return False

    async def _run_history_pass(self) -> bool:
        """Advance each source independently; one RPC failure never aborts others."""
        all_complete = True
        for source_id in self.source_ids:
            destination_raw = self.route_map.get(str(source_id))
            if not destination_raw:
                self._set_source_state(source_id, "PAUSED", error="No explicit destination route")
                continue
            if not await self._run_source_history(source_id, int(destination_raw)):
                all_complete = False

        # A source without a route is not part of the ordered forwarding barrier;
        # only mapped sources must complete before queued live delivery is released.
        return all(
            (self._source_state(source_id) or ("",))[0] == "COMPLETED"
            for source_id in self.buffered_source_ids
        )

    async def _drain_live_queue(self, source_id: int) -> bool:
        """Drain one source's live queue in message order before releasing it."""
        while True:
            row = self.db.execute(
                """SELECT source_chat_id, source_message_id
                   FROM pending_live_messages
                   WHERE status='pending' AND source_chat_id=?
                   ORDER BY message_date ASC, source_message_id ASC
                   LIMIT 1""",
                (source_id,),
            ).fetchone()
            if row is None:
                # Allow already-dispatched Telegram update callbacks to persist
                # their IDs before the final handoff to direct live forwarding.
                await asyncio.sleep(2)
                row = self.db.execute(
                    """SELECT source_chat_id, source_message_id
                       FROM pending_live_messages
                       WHERE status='pending' AND source_chat_id=?
                       ORDER BY message_date ASC, source_message_id ASC
                       LIMIT 1""",
                    (source_id,),
                ).fetchone()
                if row is None:
                    return True

            source_id, message_id = int(row[0]), int(row[1])
            destination_raw = self.route_map.get(str(source_id))
            if not destination_raw:
                self._mark_live_done(source_id, message_id, "skipped_no_route")
                continue
            destination_id = int(destination_raw)

            # The next history snapshot may already have included this queued event.
            if message_id <= self._last_id(source_id):
                self._mark_live_done(source_id, message_id, "covered_by_history")
                continue

            try:
                fetched = await self._send_with_flood_wait(
                    lambda: self.client.get_messages(source_id, ids=message_id)
                )
                message = fetched[0] if isinstance(fetched, list) and fetched else fetched
                if message is None:
                    self._record(
                        source_id, message_id, destination_id, "live_message_unavailable"
                    )
                    self._mark_live_done(source_id, message_id, "unavailable")
                    continue

                status, sent = await self._copy_message(message, destination_id)
                sent_id = None
                if sent is not None:
                    sent_id = (
                        sent[0].id if isinstance(sent, list) and sent
                        else getattr(sent, "id", None)
                    )
                self._record(
                    source_id, message_id, destination_id,
                    f"live_{status}", destination_message_id=sent_id,
                )
                self._mark_live_done(source_id, message_id, "copied")
                self.log.info(
                    "LIVE_MESSAGE_DRAINED source_id=%s message_id=%s destination_id=%s status=%s",
                    source_id, message_id, destination_id, status,
                )
            except Exception as exc:
                # Keep the item pending and do not release this source. Retry
                # through the same persisted per-source backoff state machine.
                state = self._source_state(source_id)
                retry_count = int(state[1]) + 1 if state else 1
                wait_seconds = self._history_retry_delay(retry_count)
                retry_at = datetime.now(timezone.utc).timestamp() + wait_seconds
                self._set_source_state(
                    source_id, "RETRYING", retry_count=retry_count,
                    next_retry_at=retry_at,
                    error=f"LiveQueue:{type(exc).__name__}: {str(exc)[:250]}",
                )
                self.log.exception(
                    "Live queue paused source_id=%s message_id=%s; retry_in=%.1fs; this source remains buffered",
                    source_id, message_id, wait_seconds,
                )
                return False

    async def run(self):
        if not self.source_ids or not self.buffered_source_ids:
            self.log.warning(
                "History clone has no mapped sources; live forwarding will not be buffered"
            )
            self.buffer_live = False
            self.db.close()
            return

        try:
            while self.released_source_ids != self.buffered_source_ids:
                # Every source owns its own checkpoint and retry schedule. A
                # transient GetHistory failure must not stop another source.
                await self._run_history_pass()

                for source_id in sorted(self.buffered_source_ids - self.released_source_ids):
                    state = self._source_state(source_id)
                    if not state or state[0] != "COMPLETED":
                        continue

                    if await self._drain_live_queue(source_id):
                        # No await occurs between the queue's final empty check
                        # and this release, so new events are either persisted
                        # in SQLite or forwarded directly, never lost in between.
                        self.released_source_ids.add(source_id)
                        self.log.info(
                            "SOURCE_ORDERED_BACKFILL_COMPLETE source=%s; realtime forwarding released for this source",
                            source_id,
                        )

                if self.released_source_ids == self.buffered_source_ids:
                    self.buffer_live = False
                    self.log.info(
                        "ORDERED_BACKFILL_COMPLETE: all source histories and per-source live queues are drained"
                    )
                    return

                # Short polling interval only checks due retry times; actual
                # RPC retry cadence is controlled by persisted next_retry_at.
                await asyncio.sleep(2)
        finally:
            # Do not release unfinished sources on shutdown/error. A fresh
            # process recreates the clone and resumes from SQLite checkpoints.
            self.db.close()

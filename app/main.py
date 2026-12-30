import asyncio
import os
import signal
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from telethon import TelegramClient, events
from telethon.tl.types import MessageMediaWebPage

from app.config import load_settings
from app.db_config import CONFIG_KEYS, fetch_config, merge
from app.logger import setup_logger
from app.parser import parse_signal
from app.history_clone import HistoryClone
from app.signal_relay import NotASignal, to_tce_signal

env_settings = load_settings()
# Replaced as a whole when blue.config changes.
settings = env_settings
log = setup_logger(settings.LOG_LEVEL)

client = TelegramClient(settings.TG_SESSION, settings.TG_API_ID, settings.TG_API_HASH)

# Set during startup when ordered history backfill is enabled.
history_clone = None

CONFIG_REFRESH_SECONDS = 30

# Created once Telegram is authorized; the Kubernetes readiness probe checks it.
READY_FILE = Path(os.getenv("READY_FILE", "/tmp/blue-ready"))
# Must stay below terminationGracePeriodSeconds / stop_grace_period (60s).
SHUTDOWN_DRAIN_SECONDS = 45

# TCE refuses signals older than 10 minutes, but it sees the time of our message.
MAX_SIGNAL_AGE_SECONDS = 300
# Posts already looked at, so none is sent twice.
relayed: deque[tuple[int, int]] = deque(maxlen=500)

# Copies that must finish before the process exits, so a deploy drops none.
inflight: set[asyncio.Task] = set()


def track_inflight() -> None:
    task = asyncio.current_task()
    if task is not None and task not in inflight:
        inflight.add(task)
        task.add_done_callback(inflight.discard)


@client.on(events.NewMessage(incoming=True))
async def forward_all_messages(event):
    """Copy messages only from explicitly allowlisted source chats."""
    allowed_source_ids = set(settings.FORWARD_SOURCE_IDS or [])
    if not allowed_source_ids or event.chat_id not in allowed_source_ids:
        return
    track_inflight()

    # During historical backfill, persist live message IDs and replay them only
    # after the older history has been copied. This prevents new posts overtaking
    # the backfill in the destination.
    if history_clone and history_clone.should_buffer(event.chat_id):
        try:
            history_clone.enqueue_live_event(event)
        except Exception:
            log.exception(
                "LIVE_MESSAGE_QUEUE_FAILED source_id=%s message_id=%s; message was not sent out of order",
                event.chat_id,
                getattr(event.message, "id", None),
            )
        return

    try:
        text = event.raw_text or ""
        sig = parse_signal(text)

        # Explicit source-to-destination routes take precedence over legacy classification.
        route_map = settings.FORWARD_ROUTE_MAP or {}
        mapped_target = route_map.get(str(event.chat_id))
        if mapped_target:
            target_id = mapped_target
            route = "explicit-map"
        else:
            target_id = None
            route = ""

        knowledge_ids = set(settings.KNOWLEDGE_SOURCE_IDS or [])
        knowledge_keywords = settings.KNOWLEDGE_KEYWORDS or []
        lower_text = text.lower()
        is_knowledge_keyword = any(kw in lower_text for kw in knowledge_keywords)

        is_trading_source = False
        if settings.TRADING_SOURCE_ID:
            try:
                is_trading_source = event.chat_id == int(str(settings.TRADING_SOURCE_ID).strip())
            except (TypeError, ValueError):
                log.warning("Ignoring invalid TRADING_SOURCE_ID configuration")

        if not target_id:
            if is_trading_source or sig:
                target_id = settings.TRADING_TARGET_ID
                route = "trading"
            elif event.chat_id in knowledge_ids or is_knowledge_keyword:
                target_id = settings.KNOWLEDGE_TARGET_ID
                route = "knowledge"
            else:
                target_id = settings.GENERAL_FORWARD_ID
                route = "general"

        if not target_id:
            log.warning(
                "Forward skipped: no destination configured for route=%s source_id=%s",
                route,
                event.chat_id,
            )
            return

        to_id = int(str(target_id).strip())
        entities = event.message.entities or None

        # Copy the original text/media as a new message.
        if event.message.photo or event.message.document:
            try:
                await client.send_file(
                    to_id,
                    event.message.media,
                    caption=text or None,
                    formatting_entities=entities if text else None,
                )
            except Exception:
                # Do not attempt to bypass Telegram content protection. Preserve the
                # permitted text/caption as a separate new message when media copy fails.
                log.exception(
                    "MEDIA_COPY_FAILED source_id=%s message_id=%s destination_id=%s",
                    event.chat_id,
                    event.message.id,
                    to_id,
                )
                if text:
                    await client.send_message(
                        to_id,
                        text,
                        formatting_entities=entities,
                    )
                    log.warning(
                        "MEDIA_COPY_FALLBACK_TEXT_SENT source_id=%s message_id=%s destination_id=%s",
                        event.chat_id,
                        event.message.id,
                        to_id,
                    )
                else:
                    log.warning(
                        "MEDIA_COPY_BLOCKED_OR_FAILED_NO_TEXT source_id=%s message_id=%s destination_id=%s",
                        event.chat_id,
                        event.message.id,
                        to_id,
                    )
                    return
        elif text:
            copy = await client.send_message(to_id, text, formatting_entities=entities)
            # Telethon raises no event for our own copies, so a signal channel that is
            # also a copy destination is read here.
            await relay_signal(to_id, copy.id, event.message)
        else:
            log.info(
                "Forward skipped: unsupported/empty message source_id=%s message_id=%s",
                event.chat_id,
                event.message.id,
            )
            return

        log.info(
            "Copied Telegram message source_id=%s message_id=%s destination_id=%s route=%s",
            event.chat_id,
            event.message.id,
            to_id,
            route,
        )
    except Exception:
        log.exception(
            "Telegram copy failed source_id=%s message_id=%s",
            event.chat_id,
            getattr(event.message, "id", None),
        )

def is_backfill_destination(chat_id: int) -> bool:
    return bool(history_clone) and any(
        int(destination) == chat_id and history_clone.should_buffer(int(source_id))
        for source_id, destination in settings.FORWARD_ROUTE_MAP.items()
    )


# Without a direction filter: posts from another device of this account count too.
@client.on(events.NewMessage())
async def on_signal_post(event):
    # A running backfill posts old signals as new messages.
    if event.chat_id in settings.SIGNAL_SOURCE_IDS and is_backfill_destination(event.chat_id):
        log.info("SIGNAL_SKIPPED source_id=%s message_id=%s reason=backfill", event.chat_id, event.message.id)
        return
    await relay_signal(event.chat_id, event.message.id, event.message)

async def relay_signal(chat_id: int, message_id: int, message):
    """Send a new gold signal from a chosen channel to TCE, which trades it."""
    target = settings.TCE_SIGNAL_TARGET
    if not target or chat_id not in settings.SIGNAL_SOURCE_IDS:
        return
    if (chat_id, message_id) in relayed:
        return
    relayed.append((chat_id, message_id))
    track_inflight()
    try:
        # Text only. A link preview is still a text message.
        if message.media and not isinstance(message.media, MessageMediaWebPage):
            raise NotASignal("not a text message")
        if message.is_reply:
            raise NotASignal("reply to an earlier post")
        age = (datetime.now(timezone.utc) - message.date).total_seconds()
        if age > MAX_SIGNAL_AGE_SECONDS:
            raise NotASignal(f"{age:.0f}s old")
        signal_text = to_tce_signal(message.message or "")
    except NotASignal as reason:
        log.info("SIGNAL_SKIPPED source_id=%s message_id=%s reason=%s", chat_id, message_id, reason)
        return
    try:
        # Not retried: a second copy could become a second order.
        await client.send_message(int(target) if target.lstrip("-").isdigit() else target, signal_text)
        log.info("SIGNAL_SENT_TO_TCE source_id=%s message_id=%s signal=%r", chat_id, message_id, signal_text)
    except Exception:
        log.exception("SIGNAL_SEND_FAILED source_id=%s message_id=%s", chat_id, message_id)

async def notify_startup_targets():
    """Notify all routing target chats that the app has started."""
    raw_targets = [
        getattr(settings, "KNOWLEDGE_TARGET_ID", None),
        getattr(settings, "TRADING_TARGET_ID", None),
        getattr(settings, "GENERAL_FORWARD_ID", None),
    ]
    startup_message = (
        "✅ App started\n"
        f"• Time: `{datetime.now().strftime('%H:%M:%S %d/%m/%Y')}`"
    )

    seen_targets = set()
    for target in raw_targets:
        if not target:
            continue
        target_str = str(target).strip()
        if not target_str or target_str in seen_targets:
            continue
        seen_targets.add(target_str)
        try:
            target_id = int(target_str) if target_str.replace("-", "").isdigit() else target_str
            await client.send_message(target_id, startup_message)
            log.info(f"Startup notification sent to {target_str}")
        except Exception as e:
            log.error(f"Failed to send startup notification to {target_str}: {e}")

async def run_telethon():
    global history_clone
    # Open the durable queue before connecting: event handlers are already
    # registered and must never forward a new message ahead of the backfill.
    if settings.ENABLE_HISTORY_CLONE:
        history_clone = HistoryClone(client, settings, log)
    # Never fall back to client.start()'s interactive login: a container has no
    # stdin, and a missing or revoked session needs an operator.
    await client.connect()
    if not await client.is_user_authorized():
        raise RuntimeError(
            "Telegram session is not authorized; see docs/deployment.md"
        )
    me = await client.get_me()
    log.info(f"Telethon signed in as: {me.first_name} (@{me.username})")
    READY_FILE.touch()
    if settings.ENABLE_HISTORY_CLONE:
        log.info("Starting ordered history backfill; live messages will be queued...")
        await history_clone.run()
    # Keep startup notices out of the destination until the historical and
    # queued source messages have been copied in order.
    await notify_startup_targets()
    log.info("Listening for allowlisted Telegram sources...")
        
    await client.run_until_disconnected()

async def drain_inflight(timeout: float = SHUTDOWN_DRAIN_SECONDS):
    """Let running copies finish before disconnecting."""
    deadline = asyncio.get_running_loop().time() + timeout
    while inflight:
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            log.error("Shutdown drain timed out with %s handler(s) running", len(inflight))
            return
        await asyncio.wait(set(inflight), timeout=remaining)

async def supervise(*coros):
    """Run until SIGTERM/SIGINT or until any service ends, then stop cleanly.

    A service ending on its own is a failure: exit non-zero so the container is
    restarted instead of lingering without a Telegram connection.
    """
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    stop_task = asyncio.create_task(stop.wait())
    services = [asyncio.create_task(coro) for coro in coros]
    done, _ = await asyncio.wait([stop_task, *services], return_when=asyncio.FIRST_COMPLETED)

    READY_FILE.unlink(missing_ok=True)
    log.info("Shutting down; waiting for %s in-flight handler(s)", len(inflight))
    await drain_inflight()
    for task in (stop_task, *services):
        task.cancel()
    await asyncio.gather(stop_task, *services, return_exceptions=True)
    # Flushes and closes the Telethon SQLite session.
    await client.disconnect()

    for task in services:
        if task in done:
            task.result()
            raise RuntimeError("A worker service stopped unexpectedly")

async def load_db_config():
    global settings
    latest = merge(env_settings, await fetch_config(env_settings.CONFIG_DATABASE_URL))
    changed = sorted(key for key in CONFIG_KEYS if getattr(latest, key) != getattr(settings, key))
    if changed:
        settings = latest
        log.info("CONFIG_LOADED %s", {key: getattr(latest, key) for key in changed})

async def watch_db_config():
    """Follow blue.config. The last good settings stay in use while it is unreachable or invalid."""
    last_problem = None
    while True:
        await asyncio.sleep(CONFIG_REFRESH_SECONDS)
        try:
            await load_db_config()
            last_problem = None
        except Exception as exc:
            problem = f"{type(exc).__name__}: {exc}"
            if problem != last_problem:
                log.error("CONFIG_REFRESH_FAILED keeping the current settings: %s", problem)
            last_problem = problem

async def main():
    log.info("Starting Telethon...")
    READY_FILE.unlink(missing_ok=True)
    services = [run_telethon()]
    if env_settings.CONFIG_DATABASE_URL:
        # At start there are no good settings to fall back on, so a failure stops the worker.
        await load_db_config()
        services.append(watch_db_config())
    await supervise(*services)

if __name__ == "__main__":
    asyncio.run(main())

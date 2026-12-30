import asyncio
import os
import signal
import tempfile
from datetime import datetime
from pathlib import Path
from telethon import TelegramClient, events

from app.assistant import AssistantError, ask, build_index
from app.config import load_settings
from app.db_config import CONFIG_KEYS, fetch_config, merge
from app.logger import setup_logger
from app.history_export import ExportError, find_chat, read_history, write_files
from app.parser import parse_signal
from app.history_clone import HistoryClone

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

# Copies that must finish before the process exits, so a deploy drops none.
inflight: set[asyncio.Task] = set()

# One command at a time: they share the Telegram request limit and the server with the copies.
command_lock = asyncio.Lock()
BUSY = "Đang làm việc khác. Đợi xong rồi gửi lại nhé."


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
            await client.send_message(to_id, text, formatting_entities=entities)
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

# Only the account owner can write in Saved Messages. Doing the export here, and not in a second
# process, keeps the session in one place.
@client.on(events.NewMessage(outgoing=True, chats="me", pattern=r"^/export(?:\s+(\S+))?\s*$"))
async def export_history(event):
    name = event.pattern_match.group(1)
    if not name:
        await event.reply("Cách dùng: /export @tên_channel, hoặc link t.me, hoặc ID")
        return
    if command_lock.locked():
        await event.reply(BUSY)
        return
    async with command_lock:
        status = await event.reply("Đang đọc lịch sử…")
        try:
            chat = await find_chat(client, name)
            rows = await read_history(
                client, chat, lambda count: status.edit(f"Đang đọc lịch sử… {count} tin")
            )
            if not rows:
                raise ExportError("Channel này chưa có tin nào.")
            title = getattr(chat, "title", None) or name
            with tempfile.TemporaryDirectory() as directory:
                files = write_files(
                    Path(directory), getattr(chat, "username", None) or str(chat.id), title, rows
                )
                await client.send_file("me", files, caption=f"{title}: {len(rows)} tin")
            await status.edit("Xuất xong.")
            log.info("HISTORY_EXPORTED chat_id=%s messages=%s", chat.id, len(rows))
        except ExportError as exc:
            await status.edit(str(exc))
        except Exception:
            log.exception("HISTORY_EXPORT_FAILED chat=%s", name)
            await status.edit("Xuất bị lỗi. Xem log HISTORY_EXPORT_FAILED.")

@client.on(events.NewMessage(outgoing=True, chats="me", pattern=r"^/index(?:\s+(\S+))?\s*$"))
async def index_history(event):
    """Makes one channel searchable for /ask. Another channel replaces it."""
    name = event.pattern_match.group(1)
    if not name:
        await event.reply("Cách dùng: /index @tên_channel, hoặc link t.me, hoặc ID")
        return
    if command_lock.locked():
        await event.reply(BUSY)
        return
    async with command_lock:
        status = await event.reply("Đang đọc lịch sử…")
        try:
            chat = await find_chat(client, name)
            rows = await read_history(
                client, chat, lambda count: status.edit(f"Đang đọc lịch sử… {count} tin")
            )
            title = getattr(chat, "title", None) or name
            await status.edit(f"Đang lập chỉ mục {len(rows)} tin. Lần đầu có thể mất vài phút…")
            with tempfile.TemporaryDirectory() as directory:
                _, data = write_files(Path(directory), str(chat.id), title, rows)
                result = await build_index(data)
            await status.edit(f"Xong. Giờ bạn hỏi được về {title}: /ask câu hỏi")
            log.info("RAG_INDEXED chat_id=%s %s", chat.id, result)
        except (ExportError, AssistantError) as exc:
            log.warning("RAG_INDEX_FAILED chat=%s: %s", name, exc)
            await status.edit(f"Chưa lập được chỉ mục: {exc}"[:1000])
        except Exception:
            log.exception("RAG_INDEX_FAILED chat=%s", name)
            await status.edit("Lập chỉ mục bị lỗi. Xem log RAG_INDEX_FAILED.")

@client.on(events.NewMessage(outgoing=True, chats="me", pattern=r"^/ask(?:\s+([\s\S]+))?$"))
async def answer_question(event):
    question = (event.pattern_match.group(1) or "").strip()
    if not question:
        await event.reply("Cách dùng: /ask câu hỏi")
        return
    if command_lock.locked():
        await event.reply(BUSY)
        return
    async with command_lock:
        status = await event.reply("Đang tìm…")
        try:
            # Plain text: the answer must not be read as Markdown.
            await status.edit(await ask(question), parse_mode=None, link_preview=False)
        except AssistantError as exc:
            log.warning("RAG_ASK_FAILED: %s", exc)
            await status.edit(f"Chưa trả lời được: {exc}"[:1000], parse_mode=None)
        except Exception:
            log.exception("RAG_ASK_FAILED")
            await status.edit("Bị lỗi. Xem log RAG_ASK_FAILED.")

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

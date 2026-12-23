import asyncio
from datetime import datetime
from telethon import TelegramClient, events

from app.config import load_settings
from app.logger import setup_logger
from app.parser import parse_signal
from app.binance_client import BinanceFutures
from app.bot_server import build_bot_app
from app.history_clone import HistoryClone

settings = load_settings()
log = setup_logger(settings.LOG_LEVEL)

client = TelegramClient(settings.TG_SESSION, settings.TG_API_ID, settings.TG_API_HASH)

# Set during startup when ordered history backfill is enabled.
history_clone = None

binance = BinanceFutures(
    api_key=settings.BINANCE_API_KEY,
    api_secret=settings.BINANCE_API_SECRET,
    base_url=settings.BINANCE_BASE_URL,
)


def map_symbol(tg_symbol: str) -> str:
    return settings.SYMBOL_MAP.get(tg_symbol, tg_symbol)


def calc_qty(usdt: float, leverage: int, entry_price: float) -> float:
    notional = usdt * leverage
    return notional / entry_price

@client.on(events.NewMessage(incoming=True))
async def forward_all_messages(event):
    """Copy messages only from explicitly allowlisted source chats."""
    allowed_source_ids = set(settings.FORWARD_SOURCE_IDS or [])
    if not allowed_source_ids or event.chat_id not in allowed_source_ids:
        return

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

        # Copy the original text/media as a new message. This path never calls Binance.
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

async def notify_chats(message: str):
    """Send message to TG_ADMIN_CHAT_ID and TG_ORDER_CHAT_ID"""
    chats_to_notify = []
    if settings.TG_ADMIN_CHAT_ID:
        chats_to_notify.append(settings.TG_ADMIN_CHAT_ID)
    if settings.TG_ORDER_CHAT_ID:
        chats_to_notify.append(settings.TG_ORDER_CHAT_ID)

    for chat_id in chats_to_notify:
        try:
            target_id = chat_id
            if str(target_id).replace('-', '').isdigit():
                target_id = int(target_id)
            await client.send_message(target_id, message)
        except Exception as e:
            log.error(f"Failed to send notification to {chat_id}: {e}")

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

@client.on(events.NewMessage(incoming=True))
async def on_new_message(event):
    """Execute trading signals only when explicitly enabled and source-allowlisted."""
    if not settings.ENABLE_TRADE_EXECUTION:
        return

    allowed_trade_source_ids = set(settings.TRADE_EXECUTION_SOURCE_IDS or [])
    if not allowed_trade_source_ids or event.chat_id not in allowed_trade_source_ids:
        return


    text = event.raw_text.strip()
    if not text:
        return

    # Try to parse as signal first
    sig = parse_signal(text)
    if not sig:
        return

    # If it is a signal, always prepare info
    symbol = 'XAUUSDT'# map_symbol(sig.symbol)
    side = sig.side.upper()
    close_side = "BUY" if side == "SELL" else "SELL"
    
    qty = calc_qty(settings.DEFAULT_USDT_PER_TRADE, settings.DEFAULT_LEVERAGE, sig.entry)
    qty = await binance.round_quantity(symbol, qty)
    qty = float(f"{qty:.3f}")

    # Determine SL price
    sl_price = sig.sl
    if sl_price is None and settings.PLACE_SL_ORDER:
        if side == "BUY":
            sl_price = sig.entry - 10
        else:
            sl_price = sig.entry + 10

    # Determine TP price
    tp_price = None
    if settings.PLACE_TP_ORDERS and sig.tps:
        idx = settings.TP_INDEX - 1
        if 0 <= idx < len(sig.tps):
            tp_price = sig.tps[idx]

    chat = await event.get_chat()
    chat_info = f"{chat.title if hasattr(chat, 'title') else chat.first_name} (ID: {event.chat_id})"
    
    order_info = (
        f"🌟 *Signal Detected*\n"
        f"• From: `{chat_info}`\n"
        f"• Symbol: `{symbol}` ({sig.symbol})\n"
        f"• Side: `{side}`\n"
        f"• Entry: `{sig.entry}`\n"
        f"• SL: `{sl_price if sl_price else 'N/A'}`\n"
        f"• TP: `{tp_price if tp_price else 'N/A'}`"
    )
    
    # Always notify TG_ORDER_CHAT_ID if it's a signal
    # if settings.TG_ORDER_CHAT_ID:
    #     try:
    #         target_id = settings.TG_ORDER_CHAT_ID
    #         if str(target_id).replace('-', '').isdigit():
    #             target_id = int(target_id)
    #         await client.send_message(target_id, order_info)
    #         log.info(f"📢 Signal info sent to {settings.TG_ORDER_CHAT_ID}")
    #     except Exception as e:
    #         log.error(f"Failed to send order info to order chat: {e}")

    log.info(f"🚀 Executing trade for signal from {chat_info}...")
    
    # Notify Admin that execution is starting
    notify_msg = f"⚡ *Executing Trade*\n" + order_info
    await notify_chats(notify_msg)

    if qty <= 0:
        log.error("Invalid qty")
        return

    # entry order
    try:
        r_entry = await binance.market_order(symbol, side, qty)
        await notify_chats(f"✅ *ENTRY OK*\n`{symbol}` {side} qty `{qty}` price `{r_entry.get('avgPrice', sig.entry)}`")
    except Exception as e:
        err_msg = f"❌ *ENTRY FAILED*\n`{symbol}` {side} qty `{qty}` price `\nError: `{e}`"
        log.error(f"Entry order failed: {e}")
        await notify_chats(err_msg)
        return

    # TP
    if tp_price:
        try:
            r_tp = await binance.limit_reduce_only(symbol, close_side, qty, tp_price)
            log.info(f"TP{settings.TP_INDEX} placed @ {tp_price}: {r_tp}")
            await notify_chats(f"🎯 *TP{settings.TP_INDEX} Placed*\nPrice: `{tp_price}`")
        except Exception as e:
            log.error(f"TP{settings.TP_INDEX} failed @ {tp_price}: {e}")
            await notify_chats(f"⚠️ *TP{settings.TP_INDEX} Failed*\nError: `{e}`")

    # SL
    if settings.PLACE_SL_ORDER and sl_price:
        try:
            r_sl = await binance.stop_market_reduce_only(symbol, close_side, qty, sl_price)
            log.info(f"SL placed @ {sl_price}: {r_sl}")
            await notify_chats(f"🛑 *SL Placed*\nPrice: `{sl_price}`")
        except Exception as e:
            log.error(f"SL failed: {e}")
            await notify_chats(f"⚠️ *SL Failed*\nError: `{e}`")

async def run_telethon():
    global history_clone
    # Open the durable queue before connecting: event handlers are already
    # registered and must never forward a new message ahead of the backfill.
    if settings.ENABLE_HISTORY_CLONE:
        history_clone = HistoryClone(client, settings, log)
    await client.start()
    me = await client.get_me()
    log.info(f"Telethon signed in as: {me.first_name} (@{me.username})")
    if settings.ENABLE_HISTORY_CLONE:
        log.info("Starting ordered history backfill; live messages will be queued...")
        await history_clone.run()
    # Keep startup notices out of the destination until the historical and
    # queued source messages have been copied in order.
    await notify_startup_targets()
    log.info("Listening for allowlisted Telegram sources...")
        
    await client.run_until_disconnected()

async def run_bot():
    bot_app = build_bot_app()
    await bot_app.initialize()
    await bot_app.start()
    await bot_app.updater.start_polling()
    await asyncio.Event().wait()

async def main():
    log.info("Starting Telethon + Telegram Bot...")
    
    # Verify Binance connection
    try:
        balance = await binance.futures_account_balance()
        log.info("✅ Binance connection verified.")
        # Attempt to log USDT balance if available
        usdt_balance = next((b for b in balance if b['asset'] == 'USDT'), None)
        if usdt_balance:
            log.info(f"💰 USDT Balance: {usdt_balance['balance']}")
    except Exception as e:
        log.error(f"❌ Binance connection failed: {e}")

    await asyncio.gather(run_telethon(), run_bot())

if __name__ == "__main__":
    asyncio.run(main())

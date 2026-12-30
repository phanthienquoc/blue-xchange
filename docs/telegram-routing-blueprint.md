# Telegram Routing Blueprint

## 1. Overview
Telethon copies incoming messages from explicitly allowlisted source chats into configured destinations. This is a copy operation: the destination receives a new message authored by the connected account, not a native Telegram forward with source attribution.

## 2. Safety boundaries
- FORWARD_SOURCE_IDS is the mandatory forwarding allowlist. An empty list disables forwarding.
- Messages from chats outside that list are ignored, even if they contain a trading signal or a knowledge keyword.
- This service only copies Telegram content. It has no Binance access and places no orders.
- Orders are placed only by TCE-dashboard, which receives signals from this service. See section 6.
- Never put secrets in source control. Configure environment variables in the deployment secret store or .env.

## 3. Configuration
These can be set in the database instead of the environment; see [configuration.md](configuration.md).

- FORWARD_SOURCE_IDS: allowed source chat/channel IDs (JSON list or comma-separated); required for forwarding. Current source channels: Hội Quán Đốc Tờ Hoè (`-1001404005753`) and TheBlueForexBoss (`-1001685845137`). DoctorHoe and XAU Trading Signal are destinations in the explicit map below, not sources.
- DoctorHoe (`@mrqdoctorlearning`, `-1006039624931`)
- XAU Trading Signal (`@mrQTradingHub`, `-1006047570088`). Both values are supplied in Telegram's channel ID format; verify against Telethon's `event.chat_id` in the running account before production enablement.
- FORWARD_ROUTE_MAP: optional JSON object mapping source chat ID strings to destination chat IDs. Explicit mappings take precedence over legacy route classification.
- TRADING_TARGET_ID: legacy destination for messages from TRADING_SOURCE_ID or messages parsed as trading signals.
- KNOWLEDGE_TARGET_ID: destination for configured knowledge sources/keywords.
- GENERAL_FORWARD_ID: destination for other allowlisted sources.
- TRADING_SOURCE_ID: optional source routed to the trading destination.
- KNOWLEDGE_SOURCE_IDS: optional source IDs routed to knowledge.
- KNOWLEDGE_KEYWORDS: optional keywords used only to classify already-allowlisted messages.
- ENABLE_HISTORY_CLONE: opt-in one-time initial history backfill at Telethon startup; defaults to false.
- HISTORY_CLONE_SOURCE_IDS: sources to backfill; defaults to FORWARD_SOURCE_IDS when unset.
- HISTORY_CLONE_MIN_DELAY_SECONDS / HISTORY_CLONE_MAX_DELAY_SECONDS: sequential outbound pacing window (defaults 2–4 seconds). This is conservative pacing, not a way to evade Telegram limits.
- HISTORY_CLONE_DB_PATH: persistent SQLite checkpoint database (default `/data/history_clone.sqlite3`).
- HISTORY_CLONE_DRY_RUN: inspect history without sending or advancing checkpoints.
- During a real backfill, live NewMessage events from mapped backfill sources are persisted in SQLite and held until every configured history snapshot is complete. The queue is then drained chronologically before realtime forwarding is released. A failed history/queue send keeps the source buffered and retries from durable checkpoints.

Deployment value for the two supplied sources (set in the VPS `.env`, not committed as a live secret/config file):

```dotenv
FORWARD_SOURCE_IDS=-1001404005753,-1001685845137
```

History clone deployment example (enable only after checking that the connected account may republish the source content):
```dotenv
FORWARD_SOURCE_IDS=-1001404005753,-1001685845137
FORWARD_ROUTE_MAP={"-1001404005753":"-1006039624931","-1001685845137":"-1006047570088"}
ENABLE_HISTORY_CLONE=true
HISTORY_CLONE_SOURCE_IDS=-1001404005753,-1001685845137
HISTORY_CLONE_MIN_DELAY_SECONDS=2
HISTORY_CLONE_MAX_DELAY_SECONDS=4
HISTORY_CLONE_DB_PATH=/data/history_clone.sqlite3
HISTORY_CLONE_DRY_RUN=true
```

Run once with `HISTORY_CLONE_DRY_RUN=true` to inspect the workload. Then set it to false and restart the service to start the backfill. The worker captures a latest-message boundary per source, copies oldest-to-newest, stores a SQLite checkpoint after each processed message, and resumes after restart. While backfill is active, realtime messages are queued in the same SQLite database; after all source histories complete, queued messages are drained by Telegram message date before direct realtime forwarding resumes. Keep the existing `./data:/data` volume so both checkpoints and the live queue survive container replacement. After the backfill completes, set `ENABLE_HISTORY_CLONE=false`; realtime allowlisted copying remains separate.

## 4. Copy behavior
- Text messages are copied with their Telegram formatting entities.
- Photos and documents are copied as new uploads with their caption and formatting entities when Telegram permits media retrieval.
- If media upload fails (including possible Telegram content-protection restrictions), the handler does not attempt to bypass protection. If the original message has text/caption, it sends that text as a separate new message and logs `MEDIA_COPY_FAILED` plus `MEDIA_COPY_FALLBACK_TEXT_SENT`.
- If media upload fails and there is no text/caption, it logs `MEDIA_COPY_BLOCKED_OR_FAILED_NO_TEXT` and skips the message.
- These logs indicate a media-copy failure, not definitive proof that content protection caused it.
- Unsupported or empty service messages are skipped and logged.
- Album messages are currently processed as individual messages; grouped-album preservation is not implemented.
- History clone uses the connected user account to create new posts in the mapped destination. It does not preserve original author attribution or timestamps.
- Telegram FloodWait responses are honored by waiting for the requested interval. Persistent send failures stop that source at the last successful checkpoint.
- Content-protected or otherwise inaccessible media is not bypassed. If media copying fails, an available text/caption is posted instead; otherwise the media item is recorded as unavailable.

## 5. Routing
1. Reject any incoming event whose chat ID is not in FORWARD_SOURCE_IDS.
2. Route TRADING_SOURCE_ID or parsed trading signals to TRADING_TARGET_ID.
3. Route configured knowledge source IDs or keyword matches to KNOWLEDGE_TARGET_ID.
4. Route remaining allowlisted messages to GENERAL_FORWARD_ID.
5. If the selected destination is unset, skip and log; never fall through to another destination.

## 6. Sending signals to TCE-dashboard
Blue reads new posts in the chosen channels, keeps only complete gold signals and sends them to TCE as:

```text
XAUUSD BUY
ENTRY 4297
TP 4310
SL 4290
```

Orders, quantity, SL/TP placement and the emergency stop belong to TCE.

- SIGNAL_SOURCE_IDS: channels to read signals from. Empty turns this off. In production this is only XAU Trading
  Signal (`-1006047570088`). Do not add the channel it is copied from: each signal would be sent twice.
- TCE_SIGNAL_TARGET: the TCE bot (`@name`, recommended) or the ID of the channel it reads.

Rules:
- Entry zone: the lowest price for BUY, the highest for SELL. `4872_75` means 4872-4875.
- With several TPs the second one is used.
- Only text messages count. Photos, files and their captions are skipped.
- Skipped with a `SIGNAL_SKIPPED` log line: other symbols, replies, updates such as "TP1 hit", missing or
  inconsistent prices, posts older than 5 minutes.
- Copying (`FORWARD_ROUTE_MAP`) is independent of this. A history backfill never sends signals to TCE.

Setup:
1. From the Telegram account Blue uses, open the TCE bot and send any message. It answers with a chat ID.
2. Set that chat ID as the bot's allowed chat in TCE, on the environment that has the Binance key.
3. Set the two variables and restart Blue:

   ```dotenv
   SIGNAL_SOURCE_IDS=-1006047570088
   TCE_SIGNAL_TARGET=@your_tce_bot
   ```

When a channel is used instead, the TCE bot must be its administrator. Do not use XAU
Trading Signal itself: TCE would then read every post there, including backfilled ones.

## 7. Validation checklist
- [ ] History clone is disabled by default.
- [ ] Dry run performs no sends and does not advance checkpoints.
- [ ] Backfill reads oldest-to-newest up to a captured latest-message boundary.
- [ ] Realtime messages from mapped backfill sources are persisted while backfill is active.
- [ ] Queued realtime messages are drained chronologically before direct forwarding is released.
- [ ] A failed queue item remains pending and blocks newer realtime sends until retry succeeds or the message is resolved.
- [ ] Restart resumes from the persistent per-source checkpoint.
- [ ] Telegram FloodWait is respected; no rapid retry loop.
- [ ] Empty forwarding allowlist disables forwarding.
- [ ] Non-allowlisted chat messages are ignored.
- [ ] Allowlisted text is copied with formatting.
- [ ] Allowlisted photo/document media and captions are copied.
- [ ] Missing destination causes a safe skip.

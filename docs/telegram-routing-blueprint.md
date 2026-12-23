# Telegram Routing Blueprint

## 1. Overview
Telethon copies incoming messages from explicitly allowlisted source chats into configured destinations. This is a copy operation: the destination receives a new message authored by the connected account, not a native Telegram forward with source attribution.

## 2. Safety boundaries
- FORWARD_SOURCE_IDS is the mandatory forwarding allowlist. An empty list disables forwarding.
- Messages from chats outside that list are ignored, even if they contain a trading signal or a knowledge keyword.
- The forwarding handler only copies Telegram content. It does not call the signal execution handler or Binance.
- Binance execution is separately gated by ENABLE_TRADE_EXECUTION=true and a non-empty TRADE_EXECUTION_SOURCE_IDS allowlist. Both are required; execution defaults to disabled.
- Never put secrets in source control. Configure environment variables in the deployment secret store or .env.

## 3. Configuration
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
- ENABLE_TRADE_EXECUTION: explicit opt-in; defaults to false.
- TRADE_EXECUTION_SOURCE_IDS: separate allowlist for Binance signal execution. No fallback to admin IDs or hard-coded chat IDs.

Deployment value for the two supplied sources (set in the VPS `.env`, not committed as a live secret/config file):

```dotenv
FORWARD_SOURCE_IDS=-1001404005753,-1001685845137
ENABLE_TRADE_EXECUTION=false
TRADE_EXECUTION_SOURCE_IDS=
```

## 4. Copy behavior
- Text messages are copied with their Telegram formatting entities.
- Photos and documents are copied as new uploads with their caption and formatting entities when Telegram permits media retrieval.
- If media upload fails (including possible Telegram content-protection restrictions), the handler does not attempt to bypass protection. If the original message has text/caption, it sends that text as a separate new message and logs `MEDIA_COPY_FAILED` plus `MEDIA_COPY_FALLBACK_TEXT_SENT`.
- If media upload fails and there is no text/caption, it logs `MEDIA_COPY_BLOCKED_OR_FAILED_NO_TEXT` and skips the message.
- These logs indicate a media-copy failure, not definitive proof that content protection caused it.
- Unsupported or empty service messages are skipped and logged.
- Album messages are currently processed as individual messages; grouped-album preservation is not implemented.

## 5. Routing
1. Reject any incoming event whose chat ID is not in FORWARD_SOURCE_IDS.
2. Route TRADING_SOURCE_ID or parsed trading signals to TRADING_TARGET_ID.
3. Route configured knowledge source IDs or keyword matches to KNOWLEDGE_TARGET_ID.
4. Route remaining allowlisted messages to GENERAL_FORWARD_ID.
5. If the selected destination is unset, skip and log; never fall through to another destination.

## 6. Validation checklist
- [ ] Empty forwarding allowlist disables forwarding.
- [ ] Non-allowlisted chat messages are ignored.
- [ ] Allowlisted text is copied with formatting.
- [ ] Allowlisted photo/document media and captions are copied.
- [ ] Missing destination causes a safe skip.
- [ ] Forwarding path contains no Binance execution calls.
- [ ] Binance execution remains disabled unless explicitly enabled and separately allowlisted.

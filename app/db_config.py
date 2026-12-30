"""Reads non-secret settings from the blue.config table.

A key in the table overrides the environment variable of the same name. Without
CONFIG_DATABASE_URL the environment alone is used.
"""
import json

import asyncpg

from app.config import Settings

# Secrets and paths stay in the environment, so a table edit can never replace them.
CONFIG_KEYS = frozenset({
    "TRADING_SOURCE_ID", "TRADING_TARGET_ID", "KNOWLEDGE_TARGET_ID", "GENERAL_FORWARD_ID",
    "KNOWLEDGE_SOURCE_IDS", "KNOWLEDGE_KEYWORDS",
    "FORWARD_SOURCE_IDS", "FORWARD_ROUTE_MAP",
    "SIGNAL_SOURCE_IDS", "TCE_SIGNAL_TARGET",
    "ENABLE_HISTORY_CLONE", "HISTORY_CLONE_SOURCE_IDS", "HISTORY_CLONE_DRY_RUN",
    "HISTORY_CLONE_MIN_DELAY_SECONDS", "HISTORY_CLONE_MAX_DELAY_SECONDS",
})
CHAT_ID_KEYS = ("TRADING_SOURCE_ID", "TRADING_TARGET_ID", "KNOWLEDGE_TARGET_ID", "GENERAL_FORWARD_ID")
TIMEOUT_SECONDS = 10


async def fetch_config(url: str) -> dict:
    # Statement caching breaks behind a transaction-mode pooler.
    connection = await asyncpg.connect(url, timeout=TIMEOUT_SECONDS, statement_cache_size=0)
    try:
        rows = await connection.fetch("SELECT key, value FROM blue.config", timeout=TIMEOUT_SECONDS)
    finally:
        await connection.close(timeout=TIMEOUT_SECONDS)
    return {row["key"]: json.loads(row["value"]) for row in rows}


def merge(base: Settings, values: dict) -> Settings:
    """Raises ValueError for an unknown key or a value of the wrong type."""
    unknown = sorted(set(values) - CONFIG_KEYS)
    if unknown:
        raise ValueError(f"keys not allowed in blue.config: {', '.join(unknown)}")
    values = dict(values)
    # Chat IDs are text in Settings, but numbers are the natural way to write them in JSON.
    for key in (*CHAT_ID_KEYS, "TCE_SIGNAL_TARGET"):
        if isinstance(values.get(key), int):
            values[key] = str(values[key])
    if isinstance(values.get("FORWARD_ROUTE_MAP"), dict):
        values["FORWARD_ROUTE_MAP"] = {k: str(v) for k, v in values["FORWARD_ROUTE_MAP"].items()}
    merged = {**base.model_dump(), **values}
    if "HISTORY_CLONE_SOURCE_IDS" not in values and "FORWARD_SOURCE_IDS" in values:
        merged["HISTORY_CLONE_SOURCE_IDS"] = values["FORWARD_SOURCE_IDS"]
    merged["KNOWLEDGE_KEYWORDS"] = [str(word).strip().lower() for word in merged["KNOWLEDGE_KEYWORDS"]]
    settings = Settings.model_validate(merged)
    for key in CHAT_ID_KEYS:
        if getattr(settings, key):
            int(getattr(settings, key))
    for source, destination in settings.FORWARD_ROUTE_MAP.items():
        int(source), int(destination)
    return settings

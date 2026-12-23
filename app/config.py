import os
import json
from typing import Optional
from pydantic import BaseModel

class Settings(BaseModel):
    TG_API_ID: int
    TG_API_HASH: str
    TG_SESSION: str
    TG_LISTEN_CHAT_ID: str
    TRADING_SOURCE_ID: Optional[str] = None

    TG_BOT_TOKEN: str
    TG_ADMIN_CHAT_ID: str
    TG_ORDER_CHAT_ID: Optional[str] = None
    TG_FORWARD_CHAT_ID: Optional[str] = None
    KNOWLEDGE_TARGET_ID: Optional[str] = None
    TRADING_TARGET_ID: Optional[str] = None
    GENERAL_FORWARD_ID: Optional[str] = None
    KNOWLEDGE_SOURCE_IDS: list[int] = []
    KNOWLEDGE_KEYWORDS: list[str] = []
    FORWARD_SOURCE_IDS: list[int] = []
    FORWARD_ROUTE_MAP: dict[str, str] = {}
    TRADE_EXECUTION_SOURCE_IDS: list[int] = []
    ENABLE_TRADE_EXECUTION: bool = False
    HISTORY_CLONE_SOURCE_IDS: list[int] = []
    ENABLE_HISTORY_CLONE: bool = False
    HISTORY_CLONE_MIN_DELAY_SECONDS: float = 2.0
    HISTORY_CLONE_MAX_DELAY_SECONDS: float = 4.0
    HISTORY_CLONE_DB_PATH: str = "/data/history_clone.sqlite3"
    HISTORY_CLONE_DRY_RUN: bool = False

    BINANCE_API_KEY: str
    BINANCE_API_SECRET: str
    BINANCE_BASE_URL: str = "https://fapi.binance.com"

    DEFAULT_USDT_PER_TRADE: float = 10.0
    DEFAULT_LEVERAGE: int = 10

    SYMBOL_MAP: dict[str, str] = {}

    PLACE_TP_ORDERS: bool = True
    PLACE_SL_ORDER: bool = True

    TP_INDEX: int = 2

    LOG_LEVEL: str = "INFO"

def load_settings() -> Settings:
    symbol_map_raw = os.getenv("SYMBOL_MAP", "{}")
    knowledge_sources_raw = os.getenv("KNOWLEDGE_SOURCE_IDS", "[]")
    forward_sources_raw = os.getenv("FORWARD_SOURCE_IDS", "[]")
    forward_route_map_raw = os.getenv("FORWARD_ROUTE_MAP", "{}")
    trade_execution_sources_raw = os.getenv("TRADE_EXECUTION_SOURCE_IDS", "[]")
    history_clone_sources_raw = os.getenv("HISTORY_CLONE_SOURCE_IDS", "")
    knowledge_keywords_raw = os.getenv("KNOWLEDGE_KEYWORDS", "")

    knowledge_source_ids: list[int] = []
    try:
        if knowledge_sources_raw.strip().startswith("["):
            parsed_ids = json.loads(knowledge_sources_raw)
            knowledge_source_ids = [int(str(i).strip()) for i in parsed_ids]
        else:
            knowledge_source_ids = [
                int(i.strip())
                for i in knowledge_sources_raw.split(",")
                if i.strip()
            ]
    except Exception:
        knowledge_source_ids = []

    def parse_chat_ids(raw: str) -> list[int]:
        try:
            values = json.loads(raw) if raw.strip().startswith("[") else raw.split(",")
            return list(dict.fromkeys(int(str(value).strip()) for value in values if str(value).strip()))
        except (TypeError, ValueError, json.JSONDecodeError):
            return []

    forward_source_ids = parse_chat_ids(forward_sources_raw)
    try:
        raw_route_map = json.loads(forward_route_map_raw)
        forward_route_map = {
            str(int(str(source_id).strip())): str(destination).strip()
            for source_id, destination in raw_route_map.items()
            if str(source_id).strip() and str(destination).strip()
        }
    except (TypeError, ValueError, json.JSONDecodeError, AttributeError):
        forward_route_map = {}

    trade_execution_source_ids = parse_chat_ids(trade_execution_sources_raw)
    history_clone_source_ids = (
        parse_chat_ids(history_clone_sources_raw)
        if history_clone_sources_raw.strip()
        else forward_source_ids
    )

    knowledge_keywords = [
        kw.strip().lower()
        for kw in knowledge_keywords_raw.split(",")
        if kw.strip()
    ]

    return Settings(
        TG_API_ID=int(os.getenv("TG_API_ID", "0")),
        TG_API_HASH=os.getenv("TG_API_HASH", ""),
        TG_SESSION=os.getenv("TG_SESSION", "/data/tg.session"),
        TG_LISTEN_CHAT_ID=os.getenv("TG_LISTEN_CHAT_ID", ""),
        TRADING_SOURCE_ID=os.getenv("TRADING_SOURCE_ID") or None,

        TG_BOT_TOKEN=os.getenv("TG_BOT_TOKEN", ""),
        TG_ADMIN_CHAT_ID=str(os.getenv("TG_ADMIN_CHAT_ID", "")),
        TG_ORDER_CHAT_ID=os.getenv("TG_ORDER_CHAT_ID") or None,
        TG_FORWARD_CHAT_ID=os.getenv("TG_FORWARD_CHAT_ID") or None,
        KNOWLEDGE_TARGET_ID=os.getenv("KNOWLEDGE_TARGET_ID") or None,
        TRADING_TARGET_ID=os.getenv("TRADING_TARGET_ID") or None,
        GENERAL_FORWARD_ID=os.getenv("GENERAL_FORWARD_ID") or None,
        KNOWLEDGE_SOURCE_IDS=knowledge_source_ids,
        KNOWLEDGE_KEYWORDS=knowledge_keywords,
        FORWARD_SOURCE_IDS=forward_source_ids,
        FORWARD_ROUTE_MAP=forward_route_map,
        TRADE_EXECUTION_SOURCE_IDS=trade_execution_source_ids,
        ENABLE_TRADE_EXECUTION=os.getenv("ENABLE_TRADE_EXECUTION", "false").strip().lower() == "true",
        HISTORY_CLONE_SOURCE_IDS=history_clone_source_ids,
        ENABLE_HISTORY_CLONE=os.getenv("ENABLE_HISTORY_CLONE", "false").strip().lower() == "true",
        HISTORY_CLONE_MIN_DELAY_SECONDS=float(os.getenv("HISTORY_CLONE_MIN_DELAY_SECONDS", "2")),
        HISTORY_CLONE_MAX_DELAY_SECONDS=float(os.getenv("HISTORY_CLONE_MAX_DELAY_SECONDS", "4")),
        HISTORY_CLONE_DB_PATH=os.getenv("HISTORY_CLONE_DB_PATH", "/data/history_clone.sqlite3"),
        HISTORY_CLONE_DRY_RUN=os.getenv("HISTORY_CLONE_DRY_RUN", "false").strip().lower() == "true",

        BINANCE_API_KEY=os.getenv("BINANCE_API_KEY", ""),
        BINANCE_API_SECRET=os.getenv("BINANCE_API_SECRET", ""),
        BINANCE_BASE_URL=os.getenv("BINANCE_BASE_URL", "https://fapi.binance.com"),

        DEFAULT_USDT_PER_TRADE=float(os.getenv("DEFAULT_USDT_PER_TRADE", "10")),
        DEFAULT_LEVERAGE=int(os.getenv("DEFAULT_LEVERAGE", "10")),

        SYMBOL_MAP=json.loads(symbol_map_raw),

        PLACE_TP_ORDERS=os.getenv("PLACE_TP_ORDERS", "true").lower() == "true",
        PLACE_SL_ORDER=os.getenv("PLACE_SL_ORDER", "true").lower() == "true",

        TP_INDEX=int(os.getenv("TP_INDEX", "2")),

        LOG_LEVEL=os.getenv("LOG_LEVEL", "INFO"),
    )

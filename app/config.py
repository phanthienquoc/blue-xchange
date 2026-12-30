import os
import json
from typing import Optional
from pydantic import BaseModel

class Settings(BaseModel):
    TG_API_ID: int
    TG_API_HASH: str
    TG_SESSION: str
    TG_LISTEN_CHAT_ID: str
    CONFIG_DATABASE_URL: Optional[str] = None
    TRADING_SOURCE_ID: Optional[str] = None
    TG_FORWARD_CHAT_ID: Optional[str] = None
    KNOWLEDGE_TARGET_ID: Optional[str] = None
    TRADING_TARGET_ID: Optional[str] = None
    GENERAL_FORWARD_ID: Optional[str] = None
    KNOWLEDGE_SOURCE_IDS: list[int] = []
    KNOWLEDGE_KEYWORDS: list[str] = []
    FORWARD_SOURCE_IDS: list[int] = []
    FORWARD_ROUTE_MAP: dict[str, str] = {}
    SIGNAL_SOURCE_IDS: list[int] = []
    TCE_SIGNAL_TARGET: Optional[str] = None
    HISTORY_CLONE_SOURCE_IDS: list[int] = []
    ENABLE_HISTORY_CLONE: bool = False
    HISTORY_CLONE_MIN_DELAY_SECONDS: float = 2.0
    HISTORY_CLONE_MAX_DELAY_SECONDS: float = 4.0
    HISTORY_CLONE_DB_PATH: str = "/data/history_clone.sqlite3"
    HISTORY_CLONE_DRY_RUN: bool = False

    LOG_LEVEL: str = "INFO"

def load_settings() -> Settings:
    knowledge_sources_raw = os.getenv("KNOWLEDGE_SOURCE_IDS", "[]")
    forward_sources_raw = os.getenv("FORWARD_SOURCE_IDS", "[]")
    forward_route_map_raw = os.getenv("FORWARD_ROUTE_MAP", "{}")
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
        CONFIG_DATABASE_URL=os.getenv("CONFIG_DATABASE_URL", "").strip() or None,
        TG_LISTEN_CHAT_ID=os.getenv("TG_LISTEN_CHAT_ID", ""),
        TRADING_SOURCE_ID=os.getenv("TRADING_SOURCE_ID") or None,
        TG_FORWARD_CHAT_ID=os.getenv("TG_FORWARD_CHAT_ID") or None,
        KNOWLEDGE_TARGET_ID=os.getenv("KNOWLEDGE_TARGET_ID") or None,
        TRADING_TARGET_ID=os.getenv("TRADING_TARGET_ID") or None,
        GENERAL_FORWARD_ID=os.getenv("GENERAL_FORWARD_ID") or None,
        KNOWLEDGE_SOURCE_IDS=knowledge_source_ids,
        KNOWLEDGE_KEYWORDS=knowledge_keywords,
        FORWARD_SOURCE_IDS=forward_source_ids,
        FORWARD_ROUTE_MAP=forward_route_map,
        SIGNAL_SOURCE_IDS=parse_chat_ids(os.getenv("SIGNAL_SOURCE_IDS", "")),
        TCE_SIGNAL_TARGET=os.getenv("TCE_SIGNAL_TARGET", "").strip() or None,
        HISTORY_CLONE_SOURCE_IDS=history_clone_source_ids,
        ENABLE_HISTORY_CLONE=os.getenv("ENABLE_HISTORY_CLONE", "false").strip().lower() == "true",
        HISTORY_CLONE_MIN_DELAY_SECONDS=float(os.getenv("HISTORY_CLONE_MIN_DELAY_SECONDS", "2")),
        HISTORY_CLONE_MAX_DELAY_SECONDS=float(os.getenv("HISTORY_CLONE_MAX_DELAY_SECONDS", "4")),
        HISTORY_CLONE_DB_PATH=os.getenv("HISTORY_CLONE_DB_PATH", "/data/history_clone.sqlite3"),
        HISTORY_CLONE_DRY_RUN=os.getenv("HISTORY_CLONE_DRY_RUN", "false").strip().lower() == "true",

        LOG_LEVEL=os.getenv("LOG_LEVEL", "INFO"),
    )

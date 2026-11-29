"""
Shared MongoDB persistence helper (config-only, zero message-log bloat) for
ai_group_manager_bot.py (Telethon userbot).

Reads MONGO_URI (or MONGODB_URI) and optional MONGO_DB_NAME (default: yuno_bot).
Falls back gracefully to local JSON if MONGO_URI is not configured.
"""

import logging
import os
from typing import Any

from dotenv import load_dotenv
from pymongo import MongoClient

load_dotenv()
logger = logging.getLogger("yuno_db")

MONGO_URI = (os.getenv("MONGO_URI") or os.getenv("MONGODB_URI") or "").strip()
MONGO_DB_NAME = os.getenv("MONGO_DB_NAME", "yuno_bot").strip() or "yuno_bot"

_client: MongoClient | None = None
_db = None


def get_db():
    """Returns the MongoDB database instance, or None if not configured/unreachable."""
    global _client, _db
    if _db is not None:
        return _db
    if not MONGO_URI:
        return None
    try:
        _client = MongoClient(
            MONGO_URI,
            maxPoolSize=5,
            serverSelectionTimeoutMS=5000,
        )
        _client.admin.command("ping")
        _db = _client[MONGO_DB_NAME]
        logger.info(f"Connected to MongoDB database '{MONGO_DB_NAME}' (config-only)")
        return _db
    except Exception as e:
        logger.warning(f"MongoDB connection failed (falling back to local storage): {e}")
        _client = None
        _db = None
        return None


# ─── Userbot Config (per-account, no chat messages stored in MongoDB) ──────────
def load_userbot_config(default: dict[str, Any], account_id: str = "config") -> dict[str, Any]:
    db = get_db()
    if db is None:
        return dict(default)
    doc_id = account_id if account_id == "config" else f"config_{account_id}"
    try:
        doc = db["userbot_state"].find_one({"_id": doc_id})
        if not doc:
            return dict(default)
        merged = dict(default)
        for k in default:
            if k in doc:
                merged[k] = doc[k]
        return merged
    except Exception as e:
        logger.warning(f"MongoDB load_userbot_config error: {e}")
        return dict(default)


def save_userbot_config(config: dict[str, Any], account_id: str = "config") -> None:
    db = get_db()
    if db is None:
        return
    doc_id = account_id if account_id == "config" else f"config_{account_id}"
    try:
        payload = {
            "global_paused": bool(config.get("global_paused", False)),
            "paused_chats": list(config.get("paused_chats", [])),
            "whitelisted_chats": list(config.get("whitelisted_chats", [])),
            "sticker_pack": config.get("sticker_pack"),
            "custom_persona": config.get("custom_persona"),
            "warn_enabled": bool(config.get("warn_enabled", True)),
            "warn_message": config.get("warn_message"),
            "max_ai_replies": int(config.get("max_ai_replies", 5)),
            "afk_reason": config.get("afk_reason"),
        }
        db["userbot_state"].update_one(
            {"_id": doc_id},
            {"$set": payload},
            upsert=True,
        )
    except Exception as e:
        logger.warning(f"MongoDB save_userbot_config error: {e}")

"""
Shared MongoDB persistence helper for both:
- ai_group_manager_bot.py (Telethon userbot)
- telegram_bot.py (Gasai Yuno Bot API bot)

Reads MONGO_URI (or MONGODB_URI) and optional MONGO_DB_NAME (default: yuno_bot).
Falls back gracefully to local JSON / in-memory if MONGO_URI is not configured.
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
        _client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)
        _client.admin.command("ping")
        _db = _client[MONGO_DB_NAME]
        logger.info(f"Connected to MongoDB database '{MONGO_DB_NAME}'")
        return _db
    except Exception as e:
        logger.warning(f"MongoDB connection failed (falling back to local storage): {e}")
        _client = None
        _db = None
        return None


# ─── Userbot State & History ──────────────────────────────────────────────────
def load_userbot_config(default: dict[str, Any]) -> dict[str, Any]:
    db = get_db()
    if db is None:
        return dict(default)
    try:
        doc = db["userbot_state"].find_one({"_id": "config"})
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


def save_userbot_config(config: dict[str, Any]) -> None:
    db = get_db()
    if db is None:
        return
    try:
        payload = {
            "global_paused": bool(config.get("global_paused", False)),
            "paused_chats": list(config.get("paused_chats", [])),
            "sticker_pack": config.get("sticker_pack"),
            "custom_persona": config.get("custom_persona"),
        }
        db["userbot_state"].update_one(
            {"_id": "config"},
            {"$set": payload},
            upsert=True,
        )
    except Exception as e:
        logger.warning(f"MongoDB save_userbot_config error: {e}")


def load_userbot_histories() -> dict[str, list[dict]]:
    db = get_db()
    if db is None:
        return {}
    try:
        histories: dict[str, list[dict]] = {}
        for doc in db["userbot_histories"].find({}):
            histories[str(doc["_id"])] = doc.get("messages", [])
        return histories
    except Exception as e:
        logger.warning(f"MongoDB load_userbot_histories error: {e}")
        return {}


def save_userbot_chat_history(chat_id: int | str, messages: list[dict]) -> None:
    db = get_db()
    if db is None:
        return
    try:
        db["userbot_histories"].update_one(
            {"_id": str(chat_id)},
            {"$set": {"messages": messages}},
            upsert=True,
        )
    except Exception as e:
        logger.warning(f"MongoDB save_userbot_chat_history error: {e}")


def delete_userbot_chat_history(chat_id: int | str) -> None:
    db = get_db()
    if db is None:
        return
    try:
        db["userbot_histories"].delete_one({"_id": str(chat_id)})
    except Exception as e:
        logger.warning(f"MongoDB delete_userbot_chat_history error: {e}")


# ─── Bot API (telegram_bot.py) Config & History ───────────────────────────────
def load_bot_settings() -> dict[str, Any]:
    db = get_db()
    if db is None:
        return {}
    try:
        doc = db["bot_config"].find_one({"_id": "settings"})
        return doc if doc else {}
    except Exception as e:
        logger.warning(f"MongoDB load_bot_settings error: {e}")
        return {}


def save_bot_setting(key: str, value: Any) -> None:
    db = get_db()
    if db is None:
        return
    try:
        db["bot_config"].update_one(
            {"_id": "settings"},
            {"$set": {key: value}},
            upsert=True,
        )
    except Exception as e:
        logger.warning(f"MongoDB save_bot_setting error: {e}")


def load_bot_histories() -> dict[int, list[tuple[str, str]]]:
    db = get_db()
    if db is None:
        return {}
    try:
        histories: dict[int, list[tuple[str, str]]] = {}
        for doc in db["bot_histories"].find({}):
            try:
                cid = int(doc["_id"])
                histories[cid] = [(m[0], m[1]) for m in doc.get("messages", []) if len(m) == 2]
            except Exception:
                continue
        return histories
    except Exception as e:
        logger.warning(f"MongoDB load_bot_histories error: {e}")
        return {}


def save_bot_chat_history(chat_id: int, messages: list[tuple[str, str]]) -> None:
    db = get_db()
    if db is None:
        return
    try:
        db["bot_histories"].update_one(
            {"_id": str(chat_id)},
            {"$set": {"messages": [list(m) for m in messages]}},
            upsert=True,
        )
    except Exception as e:
        logger.warning(f"MongoDB save_bot_chat_history error: {e}")


def delete_bot_chat_history(chat_id: int) -> None:
    db = get_db()
    if db is None:
        return
    try:
        db["bot_histories"].delete_one({"_id": str(chat_id)})
    except Exception as e:
        logger.warning(f"MongoDB delete_bot_chat_history error: {e}")


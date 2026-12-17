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

import characters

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
            "studio": config.get("studio") or {},
            "global_paused": bool(config.get("global_paused", False)),
            "paused_chats": list(config.get("paused_chats", [])),
            "whitelisted_chats": list(config.get("whitelisted_chats", [])),
            "fav_users": list(config.get("fav_users", [])),
            "user_types": dict(config.get("user_types") or {}),
            "user_limits": dict(config.get("user_limits") or {}),
            "user_languages": dict(config.get("user_languages") or {}),
            "default_language": config.get("default_language") or "auto",
            "reply_delay_min": float(config.get("reply_delay_min", 1.5)),
            "reply_delay_max": float(config.get("reply_delay_max", 3.5)),
            "sticker_pack": config.get("sticker_pack"),
            "custom_persona": config.get("custom_persona"),
            "warn_enabled": bool(config.get("warn_enabled", True)),
            "warn_message": config.get("warn_message"),
            "warn_image_url": config.get("warn_image_url"),
            "max_ai_replies": int(config.get("max_ai_replies", 5)),
            "afk_reason": config.get("afk_reason"),
            "active_character_id": config.get("active_character_id") or "yue_ling",
            "characters": characters.merge_builtin_characters(config.get("characters")),
        }
        db["userbot_state"].update_one(
            {"_id": doc_id},
            {"$set": payload},
            upsert=True,
        )
    except Exception as e:
        logger.warning(f"MongoDB save_userbot_config error: {e}")


# ─── Bot Users & Promoted Userbot Sessions ────────────────────────────────────
def record_bot_user(user_id: int, username: str | None, first_name: str | None) -> bool:
    """Records a user who started the Bot API bot. Returns True if newly seen."""
    db = get_db()
    if db is None:
        return False
    try:
        existing = db["bot_users"].find_one({"_id": str(user_id)})
        db["bot_users"].update_one(
            {"_id": str(user_id)},
            {
                "$set": {
                    "user_id": user_id,
                    "username": username or "",
                    "first_name": first_name or "",
                },
                "$setOnInsert": {
                    "promoted": False,
                    "string_session": None,
                },
            },
            upsert=True,
        )
        return existing is None
    except Exception as e:
        logger.warning(f"MongoDB record_bot_user error: {e}")
        return False


def get_bot_user(user_id: int) -> dict[str, Any] | None:
    db = get_db()
    if db is None:
        return None
    try:
        return db["bot_users"].find_one({"_id": str(user_id)})
    except Exception as e:
        logger.warning(f"MongoDB get_bot_user error: {e}")
        return None


def set_user_promoted(
    user_id: int,
    promoted: bool,
    plan: str = "premium",
    expires_at: str | None = None,
    note: str = "",
) -> None:
    db = get_db()
    if db is None:
        return
    try:
        fields: dict[str, Any] = {
            "user_id": user_id,
            "promoted": promoted,
            "plan": plan or "premium",
            "expires_at": expires_at,
            "note": note or "",
        }
        if not promoted:
            fields["string_session"] = None
        db["bot_users"].update_one({"_id": str(user_id)}, {"$set": fields}, upsert=True)
    except Exception as e:
        logger.warning(f"MongoDB set_user_promoted error: {e}")


def save_user_session(user_id: int, string_session: str | None) -> None:
    db = get_db()
    if db is None:
        return
    try:
        db["bot_users"].update_one(
            {"_id": str(user_id)},
            {"$set": {"string_session": string_session}},
            upsert=True,
        )
    except Exception as e:
        logger.warning(f"MongoDB save_user_session error: {e}")


def list_bot_users() -> list[dict[str, Any]]:
    db = get_db()
    if db is None:
        return []
    try:
        return list(db["bot_users"].find({}))
    except Exception as e:
        logger.warning(f"MongoDB list_bot_users error: {e}")
        return []


def get_promoted_sessions() -> list[tuple[int, str]]:
    """Returns [(user_id, string_session), ...] for all promoted users with active sessions."""
    db = get_db()
    if db is None:
        return []
    try:
        rows = db["bot_users"].find({"promoted": True, "string_session": {"$nin": [None, ""]}})
        return [(int(r["user_id"]), str(r["string_session"])) for r in rows]
    except Exception as e:
        logger.warning(f"MongoDB get_promoted_sessions error: {e}")
        return []

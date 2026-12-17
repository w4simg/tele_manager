"""REST API & CORS middleware for Yuno Telegram Userbot (Cloudflare Dashboard backend)."""

import asyncio
import json
import logging
import os
import sys
import time
from typing import Any

import aiohttp
from aiohttp import web
from telethon import TelegramClient
from telethon.errors import (
    PhoneCodeExpiredError,
    PhoneCodeInvalidError,
    SessionPasswordNeededError,
)
from telethon.sessions import StringSession

import auth_utils
import characters
import studio
import db

logger = logging.getLogger("yuno_web_api")

# Temporary web-triggered Telegram OTP clients (auto-expired after 3 mins to protect RAM)
_web_otp_flows: dict[str, dict[str, Any]] = {}
OTP_FLOW_TTL_SEC = 180


def _get_cors_origin(req_origin: str | None) -> str:
    raw = (os.getenv("CORS_ORIGIN") or "*").strip()
    if not raw or raw == "*":
        return "*"
    allowed = [s.strip() for s in raw.split(",") if s.strip()]
    if req_origin and req_origin in allowed:
        return req_origin
    return allowed[0] if allowed else "*"


def _cors_headers(req: web.Request) -> dict[str, str]:
    return {
        "Access-Control-Allow-Origin": _get_cors_origin(req.headers.get("Origin")),
        "Access-Control-Allow-Methods": "GET, POST, PUT, PATCH, DELETE, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type, Authorization",
        "Vary": "Origin",
    }


def _json_response(req: web.Request, data: Any, status: int = 200) -> web.Response:
    return web.Response(
        text=json.dumps(data, default=str),
        status=status,
        content_type="application/json",
        headers=_cors_headers(req),
    )


def _get_rss_mb() -> int:
    try:
        if sys.platform.startswith("linux"):
            with open("/proc/self/status", "r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("VmRSS:"):
                        kb = int(line.split()[1])
                        return round(kb / 1024)
        import resource

        usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return round(usage / (1024 * 1024) if sys.platform == "darwin" else usage / 1024)
    except Exception:
        return 0


def _require_auth(req: web.Request) -> dict | web.Response:
    if not auth_utils.is_auth_configured():
        return _json_response(
            req,
            {"error": "ADMIN_PASS is not configured on the server. Set ADMIN_PASS in Render Environment."},
            status=503,
        )
    auth_header = req.headers.get("Authorization", "")
    token = auth_header[7:].strip() if auth_header.startswith("Bearer ") else ""
    claims = auth_utils.verify_jwt(token)
    if not claims:
        return _json_response(req, {"error": "Unauthorized — invalid or expired token"}, status=401)
    return claims


async def _cleanup_expired_otp_flows() -> None:
    now = time.monotonic()
    expired = [k for k, v in _web_otp_flows.items() if now - v.get("created_at", 0) > OTP_FLOW_TTL_SEC]
    for k in expired:
        flow = _web_otp_flows.pop(k, None)
        if flow and flow.get("client"):
            try:
                await flow["client"].disconnect()
            except Exception:
                pass


def _normalize_contact_key(raw: Any) -> str:
    val = str(raw or "").strip()
    if not val:
        return ""
    if val.startswith("@"):
        return val[1:].lower()
    if val.lstrip("-").isdigit():
        return val
    return val.lower()


def _serialize_state(state: dict) -> dict:
    return {
        "studio": studio.studio_config(state.get("studio")),
        "global_paused": bool(state.get("global_paused", False)),
        "paused_chats": list(state.get("paused_chats", [])),
        "whitelisted_chats": list(state.get("whitelisted_chats", [])),
        "fav_users": list(state.get("fav_users", [])),
        "user_types": dict(state.get("user_types") or {}),
        "user_limits": dict(state.get("user_limits") or {}),
        "user_languages": dict(state.get("user_languages") or {}),
        "default_language": state.get("default_language") or "auto",
        "reply_delay_min": float(state.get("reply_delay_min", 1.5)),
        "reply_delay_max": float(state.get("reply_delay_max", 3.5)),
        "sticker_pack": state.get("sticker_pack"),
        "custom_persona": state.get("custom_persona"),
        "warn_enabled": bool(state.get("warn_enabled", True)),
        "warn_message": state.get("warn_message"),
        "warn_image_url": state.get("warn_image_url"),
        "max_ai_replies": int(state.get("max_ai_replies", 5)),
        "afk_reason": state.get("afk_reason"),
        "active_character_id": state.get("active_character_id") or "yue_ling",
        "characters": characters.merge_builtin_characters(state.get("characters")),
    }


def _default_state_dict() -> dict:
    return {
        "studio": {},
        "global_paused": False,
        "paused_chats": [],
        "whitelisted_chats": [],
        "fav_users": [],
        "user_types": {},
        "user_limits": {},
        "user_languages": {},
        "default_language": "auto",
        "reply_delay_min": 1.5,
        "reply_delay_max": 3.5,
        "sticker_pack": None,
        "custom_persona": None,
        "warn_enabled": True,
        "warn_message": None,
        "warn_image_url": None,
        "max_ai_replies": 5,
        "afk_reason": None,
        "active_character_id": "yue_ling",
        "characters": characters.merge_builtin_characters(None),
    }


def _apply_state_patch(state: dict, patch: dict, allowed_langs: dict[str, str]) -> None:
    if "studio" in patch:
        state["studio"] = studio.studio_config(patch["studio"])
    if "global_paused" in patch:
        state["global_paused"] = bool(patch["global_paused"])
    if "warn_enabled" in patch:
        state["warn_enabled"] = bool(patch["warn_enabled"])
    if "custom_persona" in patch:
        val = patch["custom_persona"]
        state["custom_persona"] = str(val).strip() if val else None
    if "warn_message" in patch:
        val = patch["warn_message"]
        state["warn_message"] = str(val).strip() if val else None
    if "warn_image_url" in patch:
        val = patch["warn_image_url"]
        state["warn_image_url"] = str(val).strip() if val else None
    if "afk_reason" in patch:
        val = patch["afk_reason"]
        state["afk_reason"] = str(val).strip() if val else None
    if "max_ai_replies" in patch:
        try:
            state["max_ai_replies"] = min(50, max(1, int(patch["max_ai_replies"])))
        except (TypeError, ValueError):
            pass
    if "reply_delay_min" in patch:
        try:
            state["reply_delay_min"] = min(60.0, max(0.0, float(patch["reply_delay_min"])))
        except (TypeError, ValueError):
            pass
    if "reply_delay_max" in patch:
        try:
            min_v = float(state.get("reply_delay_min", 1.5))
            state["reply_delay_max"] = min(60.0, max(min_v, float(patch["reply_delay_max"])))
        except (TypeError, ValueError):
            pass
    if "default_language" in patch:
        raw_l = str(patch["default_language"] or "auto").strip().lower()
        if raw_l == "auto":
            state["default_language"] = "auto"
        elif raw_l in allowed_langs:
            state["default_language"] = allowed_langs[raw_l]
    if isinstance(patch.get("fav_users"), list):
        state["fav_users"] = list(dict.fromkeys(_normalize_contact_key(x) for x in patch["fav_users"] if _normalize_contact_key(x)))
    if isinstance(patch.get("paused_chats"), list):
        state["paused_chats"] = list(dict.fromkeys(patch["paused_chats"]))
    if isinstance(patch.get("whitelisted_chats"), list):
        state["whitelisted_chats"] = list(dict.fromkeys(patch["whitelisted_chats"]))
    if isinstance(patch.get("user_types"), dict):
        state["user_types"] = {str(k): str(v) for k, v in patch["user_types"].items() if str(v).strip()}
    if isinstance(patch.get("user_limits"), dict):
        cleaned_limits = {}
        for k, v in patch["user_limits"].items():
            try:
                num = int(v)
                cleaned_limits[str(k)] = -1 if num == -1 else min(50, max(1, num))
            except (TypeError, ValueError):
                pass
        state["user_limits"] = cleaned_limits
    if isinstance(patch.get("user_languages"), dict):
        state["user_languages"] = {
            str(k): allowed_langs.get(str(v).lower(), str(v).lower())
            for k, v in patch["user_languages"].items()
            if str(v).strip()
        }
    if "active_character_id" in patch:
        state["active_character_id"] = str(patch["active_character_id"]).strip() if patch["active_character_id"] else None
    if isinstance(patch.get("characters"), list):
        state["characters"] = characters.merge_builtin_characters(patch["characters"])


async def _send_bot_notice(bot_token: str, chat_id: int, text: str) -> None:
    if not bot_token:
        return
    try:
        async with aiohttp.ClientSession() as http:
            await http.post(
                f"https://api.telegram.org/bot{bot_token}/sendMessage",
                json={"chat_id": chat_id, "text": text, "parse_mode": "Markdown"},
                timeout=10,
            )
    except Exception as e:
        logger.warning(f"Bot notice failed: {e}")


def register_api_routes(web_app: web.Application, bridge: dict[str, Any]) -> None:
    active_contexts: dict = bridge["active_contexts"]
    active_promoted_tasks: dict = bridge["active_promoted_tasks"]
    start_promoted_userbot = bridge["start_promoted_userbot"]
    stop_promoted_userbot = bridge["stop_promoted_userbot"]
    recent_logs = bridge["recent_logs"]
    allowed_langs: dict[str, str] = bridge["allowed_languages"]
    started_at: float = bridge["started_at"]

    @web.middleware
    async def cors_middleware(request: web.Request, handler):
        if request.method == "OPTIONS" and request.path.startswith("/api/"):
            return web.Response(status=204, headers=_cors_headers(request))
        try:
            resp = await handler(request)
            if request.path.startswith("/api/"):
                for k, v in _cors_headers(request).items():
                    resp.headers[k] = v
            return resp
        except web.HTTPException:
            raise
        except Exception as e:
            logger.exception(f"API error on {request.path}: {e}")
            return _json_response(request, {"error": str(e)}, status=500)

    web_app.middlewares.append(cors_middleware)

    async def health_json(request: web.Request) -> web.Response:
        return _json_response(
            request,
            {
                "status": "ok",
                "service": "telegram",
                "bot": "Yuno",
                "uptimeSec": round(time.time() - started_at),
                "activeContexts": list(active_contexts.keys()),
            },
        )

    async def api_login(request: web.Request) -> web.Response:
        if not auth_utils.is_auth_configured():
            return _json_response(
                request,
                {"error": "ADMIN_PASS is not set in Render Environment variables."},
                status=503,
            )
        body = await request.json()
        username = body.get("username", "")
        password = body.get("password", "")
        if not auth_utils.verify_admin_credentials(username, password):
            return _json_response(request, {"error": "Invalid Admin ID or Password"}, status=401)
        token, expires_in = auth_utils.sign_jwt({"service": "telegram"})
        return _json_response(
            request,
            {
                "ok": True,
                "token": token,
                "expiresIn": expires_in,
                "user": username,
                "service": "telegram",
                "bot": "Yuno",
            },
        )

    async def api_verify(request: web.Request) -> web.Response:
        auth = _require_auth(request)
        if isinstance(auth, web.Response):
            return auth
        return _json_response(request, {"ok": True, "user": auth.get("sub"), "service": "telegram", "bot": "Yuno"})

    async def api_status(request: web.Request) -> web.Response:
        auth = _require_auth(request)
        if isinstance(auth, web.Response):
            return auth
        max_promoted = max(1, int(os.getenv("MAX_PROMOTED_ACCOUNTS", "8") or "8"))
        bot_users = db.list_bot_users()
        promoted_cnt = sum(1 for u in bot_users if u.get("promoted"))
        accounts = []
        for acc_id, ctx in active_contexts.items():
            accounts.append(
                {
                    "accountId": acc_id,
                    "ownerName": ctx.owner_display_name,
                    "status": "connected",
                    "globalPaused": bool(ctx.state.get("global_paused", False)),
                    "afkReason": ctx.state.get("afk_reason"),
                    "cachedChats": len(ctx.chat_histories),
                }
            )
        return _json_response(
            request,
            {
                "ok": True,
                "service": "telegram",
                "bot": "Yuno",
                "uptimeSec": round(time.time() - started_at),
                "mongoConnected": db.get_db() is not None,
                "maxPromotedAccounts": max_promoted,
                "promotedCount": promoted_cnt,
                "onlinePromotedCount": len(active_promoted_tasks),
                "memory": {"rssMb": _get_rss_mb(), "limitMb": 512},
                "accounts": accounts,
            },
        )

    async def api_logs(request: web.Request) -> web.Response:
        auth = _require_auth(request)
        if isinstance(auth, web.Response):
            return auth
        return _json_response(request, {"ok": True, "logs": list(recent_logs)[-100:]})

    async def api_get_state(request: web.Request) -> web.Response:
        auth = _require_auth(request)
        if isinstance(auth, web.Response):
            return auth
        account_id = request.match_info["account_id"]
        ctx = active_contexts.get(account_id)
        if ctx:
            return _json_response(
                request,
                {
                    "ok": True,
                    "accountId": account_id,
                    "insights": studio.report(account_id),
                    "isLive": True,
                    "ownerName": ctx.owner_display_name,
                    "state": _serialize_state(ctx.state),
                },
            )
        state = db.load_userbot_config(_default_state_dict(), account_id=account_id)
        return _json_response(
            request,
            {
                "ok": True,
                "accountId": account_id,
                "insights": studio.report(account_id),
                "isLive": False,
                "ownerName": None,
                "state": _serialize_state(state),
            },
        )

    async def api_patch_state(request: web.Request) -> web.Response:
        auth = _require_auth(request)
        if isinstance(auth, web.Response):
            return auth
        account_id = request.match_info["account_id"]
        body = await request.json()
        ctx = active_contexts.get(account_id)
        state = ctx.state if ctx else db.load_userbot_config(_default_state_dict(), account_id=account_id)
        _apply_state_patch(state, body, allowed_langs)
        if ctx:
            ctx.save_state()
        else:
            db.save_userbot_config(state, account_id=account_id)
        return _json_response(request, {"ok": True, "accountId": account_id, "state": _serialize_state(state)})

    async def api_upsert_contact(request: web.Request) -> web.Response:
        auth = _require_auth(request)
        if isinstance(auth, web.Response):
            return auth
        account_id = request.match_info["account_id"]
        body = await request.json()
        key = _normalize_contact_key(body.get("contact"))
        if not key:
            return _json_response(request, {"error": "contact (Telegram user ID or @username) is required"}, status=400)

        ctx = active_contexts.get(account_id)
        state = ctx.state if ctx else db.load_userbot_config(_default_state_dict(), account_id=account_id)

        state.setdefault("fav_users", [])
        state.setdefault("paused_chats", [])
        state.setdefault("whitelisted_chats", [])
        state.setdefault("user_types", {})
        state.setdefault("user_limits", {})
        state.setdefault("user_languages", {})

        chat_val: int | str = int(key) if key.lstrip("-").isdigit() else key

        if body.get("remove") is True:
            state["fav_users"] = [x for x in state["fav_users"] if _normalize_contact_key(x) != key]
            state["paused_chats"] = [x for x in state["paused_chats"] if _normalize_contact_key(x) != key]
            state["whitelisted_chats"] = [x for x in state["whitelisted_chats"] if _normalize_contact_key(x) != key]
            state["user_types"].pop(key, None)
            state["user_limits"].pop(key, None)
            state["user_languages"].pop(key, None)
        else:
            if "is_fav" in body:
                state["fav_users"] = [x for x in state["fav_users"] if _normalize_contact_key(x) != key]
                if body["is_fav"]:
                    state["fav_users"].append(key)
            if "is_paused" in body:
                state["paused_chats"] = [x for x in state["paused_chats"] if _normalize_contact_key(x) != key]
                if body["is_paused"]:
                    state["paused_chats"].append(chat_val)
            if "is_whitelisted" in body:
                state["whitelisted_chats"] = [x for x in state["whitelisted_chats"] if _normalize_contact_key(x) != key]
                if body["is_whitelisted"]:
                    state["whitelisted_chats"].append(chat_val)
            if "user_type" in body:
                val = str(body["user_type"] or "").strip()
                if not val or val.lower() in ("yandere", "default", "reset"):
                    state["user_types"].pop(key, None)
                else:
                    state["user_types"][key] = val
            if "user_limit" in body:
                lim = body["user_limit"]
                if lim is None or lim == "" or lim == "reset":
                    state["user_limits"].pop(key, None)
                else:
                    num = int(lim)
                    state["user_limits"][key] = -1 if num == -1 else min(50, max(1, num))
            if "user_language" in body:
                raw_l = str(body["user_language"] or "").strip().lower()
                if not raw_l or raw_l in ("auto", "default", "reset"):
                    state["user_languages"].pop(key, None)
                elif raw_l in allowed_langs:
                    state["user_languages"][key] = allowed_langs[raw_l]

        if ctx:
            ctx.save_state()
        else:
            db.save_userbot_config(state, account_id=account_id)
        return _json_response(request, {"ok": True, "accountId": account_id, "key": key, "state": _serialize_state(state)})

    async def api_upsert_character(request: web.Request) -> web.Response:
        auth = _require_auth(request)
        if isinstance(auth, web.Response):
            return auth
        account_id = request.match_info["account_id"]
        body = await request.json()
        name = str(body.get("name") or "").strip()
        personality = str(body.get("personality") or "").strip()
        if not name or not personality:
            return _json_response(request, {"error": "Character name and personality are required"}, status=400)

        ctx = active_contexts.get(account_id)
        state = ctx.state if ctx else db.load_userbot_config(_default_state_dict(), account_id=account_id)
        chars = characters.merge_builtin_characters(state.get("characters"))
        safe_slug = "".join(ch if ch.isalnum() else "_" for ch in name.lower()).strip("_") or "custom"
        char_id = str(body.get("id") or "").strip() or f"char_{safe_slug}_{int(time.time())}"
        idx = next((i for i, c in enumerate(chars) if c.get("id") == char_id), -1)
        record = {
            "id": char_id,
            "name": name,
            "title": str(body.get("title") or "Custom Character").strip(),
            "tagline": str(body.get("tagline") or "").strip(),
            "personality": personality,
            "warn_message": str(body.get("warn_message") or "").strip(),
            "warn_image_url": str(body.get("warn_image_url") or "").strip(),
            "is_builtin": bool(chars[idx].get("is_builtin")) if idx >= 0 else False,
            "user_edited": True,
            "preset_version": 2,
        }
        if idx >= 0:
            chars[idx] = record
        else:
            chars.append(record)
        state["characters"] = chars
        if state.get("active_character_id") == char_id:
            state["custom_persona"] = record["personality"]
            state["warn_message"] = record["warn_message"] or None
            if record["warn_image_url"]:
                state["warn_image_url"] = record["warn_image_url"]
        if ctx:
            ctx.save_state()
        else:
            db.save_userbot_config(state, account_id=account_id)
        return _json_response(request, {"ok": True, "character": record, "state": _serialize_state(state)})

    async def api_activate_character(request: web.Request) -> web.Response:
        auth = _require_auth(request)
        if isinstance(auth, web.Response):
            return auth
        account_id = request.match_info["account_id"]
        body = await request.json()
        char_id = str(body.get("id") or "").strip()
        ctx = active_contexts.get(account_id)
        state = ctx.state if ctx else db.load_userbot_config(_default_state_dict(), account_id=account_id)
        chars = characters.merge_builtin_characters(state.get("characters"))
        found = next((c for c in chars if c.get("id") == char_id), None)
        if not found:
            return _json_response(request, {"error": "Character not found"}, status=404)
        state["characters"] = chars
        state["active_character_id"] = found["id"]
        state["custom_persona"] = found.get("personality") or None
        state["warn_message"] = found.get("warn_message") or None
        state["warn_image_url"] = found.get("warn_image_url") or None
        if ctx:
            ctx.save_state()
        else:
            db.save_userbot_config(state, account_id=account_id)
        return _json_response(request, {"ok": True, "active_character_id": found["id"], "state": _serialize_state(state)})

    async def api_delete_character(request: web.Request) -> web.Response:
        auth = _require_auth(request)
        if isinstance(auth, web.Response):
            return auth
        account_id = request.match_info["account_id"]
        body = await request.json()
        char_id = str(body.get("id") or "").strip()
        ctx = active_contexts.get(account_id)
        state = ctx.state if ctx else db.load_userbot_config(_default_state_dict(), account_id=account_id)
        chars = characters.merge_builtin_characters(state.get("characters"))
        target = next((c for c in chars if c.get("id") == char_id), None)
        if not target:
            return _json_response(request, {"error": "Character not found"}, status=404)
        if target.get("is_builtin"):
            return _json_response(request, {"error": "Built-in characters cannot be deleted"}, status=400)
        state["characters"] = [c for c in chars if c.get("id") != char_id]
        config = studio.studio_config(state.get("studio"))
        config["profiles"] = [p for p in config["profiles"] if p["id"] != char_id]
        state["studio"] = config
        if state.get("active_character_id") == char_id:
            state["active_character_id"] = "yuna"
        if ctx:
            ctx.save_state()
        else:
            db.save_userbot_config(state, account_id=account_id)
        return _json_response(request, {"ok": True, "state": _serialize_state(state)})

    async def api_list_users(request: web.Request) -> web.Response:
        auth = _require_auth(request)
        if isinstance(auth, web.Response):
            return auth
        max_promoted = max(1, int(os.getenv("MAX_PROMOTED_ACCOUNTS", "8") or "8"))
        rows = db.list_bot_users()
        users = []
        for u in rows:
            uid = int(u.get("user_id", 0))
            users.append(
                {
                    "user_id": uid,
                    "username": u.get("username") or "",
                    "first_name": u.get("first_name") or "",
                    "promoted": bool(u.get("promoted")),
                    "plan": u.get("plan") or "premium",
                    "expires_at": u.get("expires_at"),
                    "note": u.get("note") or "",
                    "has_session": bool(u.get("string_session")),
                    "online": uid in active_promoted_tasks or str(uid) in active_contexts,
                }
            )
        return _json_response(request, {"ok": True, "maxPromotedAccounts": max_promoted, "users": users})

    async def api_promote_user(request: web.Request) -> web.Response:
        auth = _require_auth(request)
        if isinstance(auth, web.Response):
            return auth
        body = await request.json()
        raw_id = str(body.get("user_id") or "").strip()
        if not raw_id.isdigit():
            return _json_response(request, {"error": "Numeric Telegram user_id is required"}, status=400)
        target_id = int(raw_id)
        max_promoted = max(1, int(os.getenv("MAX_PROMOTED_ACCOUNTS", "8") or "8"))
        existing = db.list_bot_users()
        promoted_ids = {int(u["user_id"]) for u in existing if u.get("promoted") and u.get("user_id")}
        if target_id not in promoted_ids and len(promoted_ids) >= max_promoted:
            return _json_response(
                request,
                {"error": f"Promoted limit ({max_promoted}) reached to protect RAM. Demote an account first."},
                status=400,
            )
        db.set_user_promoted(
            target_id,
            True,
            plan=str(body.get("plan") or "premium"),
            expires_at=body.get("expires_at") or None,
            note=str(body.get("note") or ""),
        )
        bot_token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
        await _send_bot_notice(
            bot_token,
            target_id,
            "🎉 *You have been promoted by Admin!*\nSend `/start` here to connect your Telegram account.",
        )
        return _json_response(request, {"ok": True, "user_id": target_id})

    async def api_demote_user(request: web.Request) -> web.Response:
        auth = _require_auth(request)
        if isinstance(auth, web.Response):
            return auth
        body = await request.json()
        raw_id = str(body.get("user_id") or "").strip()
        if not raw_id.isdigit():
            return _json_response(request, {"error": "Numeric user_id is required"}, status=400)
        target_id = int(raw_id)
        stop_promoted_userbot(target_id)
        db.set_user_promoted(target_id, False)
        bot_token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
        await _send_bot_notice(bot_token, target_id, "🚫 Your userbot access has been revoked by the admin.")
        return _json_response(request, {"ok": True, "user_id": target_id})

    async def api_force_logout(request: web.Request) -> web.Response:
        auth = _require_auth(request)
        if isinstance(auth, web.Response):
            return auth
        body = await request.json()
        raw_id = str(body.get("user_id") or "").strip()
        if not raw_id.isdigit():
            return _json_response(request, {"error": "Numeric user_id is required"}, status=400)
        target_id = int(raw_id)
        stop_promoted_userbot(target_id)
        db.save_user_session(target_id, None)
        return _json_response(request, {"ok": True, "user_id": target_id})

    async def api_connect_session(request: web.Request) -> web.Response:
        auth = _require_auth(request)
        if isinstance(auth, web.Response):
            return auth
        body = await request.json()
        sess_str = str(body.get("string_session") or "").strip()
        if len(sess_str) < 50:
            return _json_response(request, {"error": "Valid Telethon StringSession is required"}, status=400)
        api_id = (os.getenv("TELEGRAM_API_ID") or "").strip()
        api_hash = (os.getenv("TELEGRAM_API_HASH") or "").strip()
        if not api_id.isdigit() or not api_hash:
            return _json_response(request, {"error": "TELEGRAM_API_ID / TELEGRAM_API_HASH not configured"}, status=503)

        test_client = TelegramClient(StringSession(sess_str), int(api_id), api_hash)
        try:
            await test_client.connect()
            if not await test_client.is_user_authorized():
                return _json_response(request, {"error": "StringSession is not authorized"}, status=400)
            me = await test_client.get_me()
            uid = int(str(body.get("user_id") or me.id))
            db.record_bot_user(uid, me.username, me.first_name)
            db.set_user_promoted(uid, True, plan=str(body.get("plan") or "premium"), note=str(body.get("note") or ""))
            db.save_user_session(uid, sess_str)
            start_promoted_userbot(uid, sess_str)
            return _json_response(request, {"ok": True, "user_id": uid, "name": me.first_name})
        finally:
            await test_client.disconnect()

    async def api_otp_send(request: web.Request) -> web.Response:
        auth = _require_auth(request)
        if isinstance(auth, web.Response):
            return auth
        await _cleanup_expired_otp_flows()
        body = await request.json()
        phone = str(body.get("phone") or "").strip().replace(" ", "")
        if not phone.startswith("+") or len(phone) < 8:
            return _json_response(request, {"error": "Phone number with +countrycode is required"}, status=400)
        api_id = (os.getenv("TELEGRAM_API_ID") or "").strip()
        api_hash = (os.getenv("TELEGRAM_API_HASH") or "").strip()
        if not api_id.isdigit() or not api_hash:
            return _json_response(request, {"error": "TELEGRAM_API_ID / TELEGRAM_API_HASH not configured"}, status=503)

        old = _web_otp_flows.pop(phone, None)
        if old and old.get("client"):
            await old["client"].disconnect()

        login_client = TelegramClient(StringSession(), int(api_id), api_hash)
        try:
            await login_client.connect()
            sent = await login_client.send_code_request(phone)
            _web_otp_flows[phone] = {
                "client": login_client,
                "phone": phone,
                "phone_code_hash": sent.phone_code_hash,
                "created_at": time.monotonic(),
                "needs_2fa": False,
            }
            return _json_response(request, {"ok": True, "phone": phone, "step": "otp_sent"})
        except Exception as e:
            await login_client.disconnect()
            return _json_response(request, {"error": str(e)}, status=400)

    async def api_otp_verify(request: web.Request) -> web.Response:
        auth = _require_auth(request)
        if isinstance(auth, web.Response):
            return auth
        await _cleanup_expired_otp_flows()
        body = await request.json()
        phone = str(body.get("phone") or "").strip().replace(" ", "")
        code = str(body.get("code") or "").strip().replace(" ", "")
        password_2fa = str(body.get("password") or "")
        flow = _web_otp_flows.get(phone)
        if not flow:
            return _json_response(request, {"error": "OTP session expired or not found. Send OTP again."}, status=400)

        login_client: TelegramClient = flow["client"]
        try:
            if flow.get("needs_2fa") or password_2fa:
                if not password_2fa:
                    return _json_response(request, {"error": "2FA password required", "needs_2fa": True}, status=400)
                await login_client.sign_in(password=password_2fa)
            else:
                await login_client.sign_in(
                    phone=phone,
                    code=code,
                    phone_code_hash=flow["phone_code_hash"],
                )
            sess_str = login_client.session.save()
            me = await login_client.get_me()
            uid = int(str(body.get("user_id") or me.id))
            await login_client.disconnect()
            _web_otp_flows.pop(phone, None)

            db.record_bot_user(uid, me.username, me.first_name)
            db.set_user_promoted(uid, True, plan=str(body.get("plan") or "premium"), note=str(body.get("note") or ""))
            db.save_user_session(uid, sess_str)
            start_promoted_userbot(uid, sess_str)
            return _json_response(request, {"ok": True, "user_id": uid, "name": me.first_name})
        except SessionPasswordNeededError:
            flow["needs_2fa"] = True
            return _json_response(request, {"ok": False, "needs_2fa": True, "error": "2FA password required"}, status=200)
        except (PhoneCodeInvalidError, PhoneCodeExpiredError) as e:
            await login_client.disconnect()
            _web_otp_flows.pop(phone, None)
            return _json_response(request, {"error": f"Invalid or expired OTP: {e}"}, status=400)
        except Exception as e:
            await login_client.disconnect()
            _web_otp_flows.pop(phone, None)
            return _json_response(request, {"error": str(e)}, status=400)

    async def api_broadcast(request: web.Request) -> web.Response:
        auth = _require_auth(request)
        if isinstance(auth, web.Response):
            return auth
        bot_token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
        if not bot_token:
            return _json_response(request, {"error": "TELEGRAM_BOT_TOKEN is not configured"}, status=400)
        body = await request.json()
        message = str(body.get("message") or "").strip()
        if not message:
            return _json_response(request, {"error": "message is required"}, status=400)
        owner_id = (os.getenv("OWNER_ID") or "").strip()
        users = [
            u
            for u in db.list_bot_users()
            if u.get("user_id") and (not owner_id.isdigit() or int(u["user_id"]) != int(owner_id))
        ]
        sent = 0
        failed = 0
        async with aiohttp.ClientSession() as http:
            for u in users:
                try:
                    async with http.post(
                        f"https://api.telegram.org/bot{bot_token}/sendMessage",
                        json={"chat_id": int(u["user_id"]), "text": f"📢 *Announcement*\n\n{message}", "parse_mode": "Markdown"},
                        timeout=10,
                    ) as resp:
                        if resp.status == 200:
                            sent += 1
                        else:
                            failed += 1
                except Exception:
                    failed += 1
                await asyncio.sleep(0.05)
        return _json_response(request, {"ok": True, "sent": sent, "failed": failed})

    web_app.router.add_get("/health", health_json)
    web_app.router.add_post("/api/auth/login", api_login)
    web_app.router.add_get("/api/auth/verify", api_verify)
    web_app.router.add_get("/api/status", api_status)
    web_app.router.add_get("/api/logs", api_logs)
    web_app.router.add_get("/api/accounts/{account_id}/state", api_get_state)
    web_app.router.add_patch("/api/accounts/{account_id}/state", api_patch_state)
    web_app.router.add_put("/api/accounts/{account_id}/state", api_patch_state)
    web_app.router.add_post("/api/accounts/{account_id}/contacts", api_upsert_contact)
    web_app.router.add_post("/api/accounts/{account_id}/characters", api_upsert_character)
    web_app.router.add_post("/api/accounts/{account_id}/characters/activate", api_activate_character)
    web_app.router.add_delete("/api/accounts/{account_id}/characters", api_delete_character)
    web_app.router.add_get("/api/users", api_list_users)
    web_app.router.add_post("/api/users/promote", api_promote_user)
    web_app.router.add_post("/api/users/demote", api_demote_user)
    web_app.router.add_post("/api/users/forcelogout", api_force_logout)
    web_app.router.add_post("/api/users/connect-session", api_connect_session)
    web_app.router.add_post("/api/users/otp/send", api_otp_send)
    web_app.router.add_post("/api/users/otp/verify", api_otp_verify)
    web_app.router.add_post("/api/broadcast", api_broadcast)

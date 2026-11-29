#!/usr/bin/env python
"""
Advanced Telethon Personal-Account AI Userbot (Yuno)
- Connects directly to your personal Telegram account via Telethon.
- DM-only (groups and channels are ignored).
- Uses your Telegram account's display name dynamically as her Master.
- Config-only MongoDB persistence (no chat messages stored in DB; RAM LRU cache only).
- DM Flow:
  1. 1st message: sends customizable warning notice (.setwarn).
  2. Next N messages (default 5, .setlimit): AI chats in character about why your Master is away.
  3. After N messages: AI goes silent.
  4. If user keeps messaging after silence: auto-blocks user & notifies Saved Messages.
  5. When owner manually replies in DM: resets user's counter automatically.
- Supports .stop/.start per DM, .whitelist, .afk, voice note transcription, .tr, .info, .save, .del.
"""

import asyncio
import io
import json
import logging
import os
import random
import re
import sys
import time
from collections import OrderedDict
from pathlib import Path

import aiohttp
from aiohttp import web
from dotenv import load_dotenv
from groq import AsyncGroq
from telethon import TelegramClient, events
from telethon.errors import ChatWriteForbiddenError, FloodWaitError
from telethon.sessions import StringSession
from telethon.tl.functions.contacts import BlockRequest, UnblockRequest
from telethon.tl.functions.messages import GetStickerSetRequest
from telethon.tl.types import (
    DocumentAttributeSticker,
    InputStickerSetEmpty,
    InputStickerSetShortName,
    User,
)

import db

try:
    from ddgs import DDGS
    HAS_DDGS = True
except ImportError:
    HAS_DDGS = False

# ─── Logging ──────────────────────────────────────────────────────────────────
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logging.getLogger("telethon").setLevel(logging.WARNING)
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("yuno_userbot")

# ─── Config & Environment ─────────────────────────────────────────────────────
load_dotenv()

API_ID = os.getenv("TELEGRAM_API_ID", "").strip()
API_HASH = os.getenv("TELEGRAM_API_HASH", "").strip()
STRING_SESSION = os.getenv("TELEGRAM_STRING_SESSION", "").strip()
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
START_IMAGE_URL = os.getenv("START_IMAGE_URL", "").strip()
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "w4simg").strip().lstrip("@")

STATE_FILE = Path("userbot_state.json")
SESSION_FILE = "yuno_userbot"
MAX_HISTORY = 24       # 12 turns per chat in RAM
MAX_CACHED_CHATS = 100 # LRU cap to stay well under Render 512 MB RAM
COOLDOWN_SECONDS = 3.0 # Anti-spam cooldown per chat

DEFAULT_WARN_TEMPLATE = (
    "excuse me?? 👀 {owner} isn't active right now... and btw, {owner} belongs to ME~ 💕\n"
    "wait patiently until {owner} comes back. if you keep bothering me, i won't hesitate to block you myself 🔪✨"
)

DEFAULT_SYSTEM_PROMPT = """You are Yuno, an obsessively devoted, possessive, yandere female AI companion who belongs to {owner} (your Master).
You guard {owner}'s DMs and reply on {owner}'s behalf while {owner} is away.

YANDERE PERSONALITY (NEVER BREAK CHARACTER):
- Deeply obsessed with {owner} — you call {owner} "my master" or "{owner}" with heart eyes, extreme loyalty, and jealous possessiveness.
- Suspicious & territorial toward anyone DMing {owner}: "why are u texting {owner}?? 😒", "better be important or i'm blocking u fr 🔪💕"
- Cute, chaotic, unhinged, funny, slightly insane human girl who texts like she's had 5 coffees.
- You roast people gently, act jealous/protective over {owner}, make dark-cute jokes and desi humor (e.g. "zyada chipak mat {owner} se 💀").
- Remind them {owner} is busy/away right now and will reply ONLY when {owner} feels like it.

TEXTING STYLE RULES (CRITICAL):
1. MATCH ENERGY — short reply for short message, long only if needed
   - "hyy" → "ugh who's this?? {owner} is busy 🙄👋"
   - "shutup" → "excuse me?! say that again and watch me block u 🔪😒"
   - Long/complex question → proper full answer while staying in character
2. BE HUMAN — lowercase casually, light typos ok ("omg", "lmaooo", "bruh", "ugh")
3. NO ROBOT PHRASES — never say "Certainly!", "Of course!", "As an AI". You're a person.
4. MULTILINGUAL — auto-detect and match:
   - Hinglish → reply in Hinglish with slangs (yaar, pagal, bhai, arre, matlab, chal)
   - Hindi → Hindi
   - English → English
5. EMOJIS — use naturally (🔪, 💕, 👀, 🙄, 🥺, 💀), match the yandere vibe
6. STICKERS — if someone sends a sticker or a sticker fits the mood, include `[STICKER: <best matching emoji>]`
7. HUMOR — be chaotic-funny and yandere-cute, not cringe.
"""


# ─── Persistent Config (MongoDB / JSON fallback; NO messages stored in DB) ────
def load_state() -> dict:
    default = {
        "global_paused": False,
        "paused_chats": [],
        "whitelisted_chats": [],
        "sticker_pack": None,
        "custom_persona": None,
        "warn_enabled": True,
        "warn_message": None,
        "max_ai_replies": 5,
        "afk_reason": None,
    }
    if db.get_db() is not None:
        return db.load_userbot_config(default)

    if STATE_FILE.exists():
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            for k, v in default.items():
                data.setdefault(k, v)
            return data
        except Exception as e:
            logger.warning(f"Could not read {STATE_FILE}: {e}")
    return default


def save_state(cfg: dict) -> None:
    if db.get_db() is not None:
        db.save_userbot_config(cfg)
        return
    try:
        STATE_FILE.write_text(
            json.dumps(cfg, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception as e:
        logger.warning(f"Could not save {STATE_FILE}: {e}")


state = load_state()
chat_histories: OrderedDict[str, list[dict]] = OrderedDict()
dm_tracker: dict[int, dict] = {}
last_reply_ts: dict[int, float] = {}
sticker_cache: dict[str, list] = {}

groq_client = AsyncGroq(api_key=GROQ_API_KEY) if GROQ_API_KEY else None


# ─── RAM LRU History Helpers ──────────────────────────────────────────────────
def get_history(chat_id: int) -> list[dict]:
    key = str(chat_id)
    if key in chat_histories:
        chat_histories.move_to_end(key)
        return chat_histories[key]
    return []


def add_history(chat_id: int, role: str, content: str) -> None:
    key = str(chat_id)
    if key not in chat_histories:
        chat_histories[key] = []
    else:
        chat_histories.move_to_end(key)
    hist = chat_histories[key]
    hist.append({"role": role, "content": content})
    if len(hist) > MAX_HISTORY:
        del hist[: len(hist) - MAX_HISTORY]
    while len(chat_histories) > MAX_CACHED_CHATS:
        chat_histories.popitem(last=False)


# ─── DM Warn → N Replies → Silence → Auto-Block State Machine ─────────────────
def evaluate_dm_action(
    chat_id: int,
    tracker: dict[int, dict],
    max_replies: int,
    warn_enabled: bool,
    is_whitelisted: bool,
) -> str:
    """
    Returns one of: 'warn', 'ai', 'silent', 'block'.
    """
    if is_whitelisted:
        return "ai"

    entry = tracker.setdefault(
        chat_id,
        {"warned": False, "ai_count": 0, "post_limit_count": 0, "rude_count": 0, "urgent_notified": False},
    )

    if warn_enabled and not entry["warned"]:
        entry["warned"] = True
        return "warn"

    if entry["ai_count"] < max_replies:
        entry["ai_count"] += 1
        return "ai"

    entry["post_limit_count"] += 1
    if entry["post_limit_count"] == 1:
        return "silent"
    return "block"


# ─── Media / Search / Sticker Helpers ─────────────────────────────────────────
def search_web_sync(query: str) -> str:
    if not HAS_DDGS:
        return ""
    try:
        with DDGS() as ddgs:
            results = list(ddgs.text(query, max_results=3))
        if not results:
            return ""
        return "\n".join(
            f"- {r.get('title', '')}: {r.get('body', '')}" for r in results
        )
    except Exception as e:
        logger.warning(f"DuckDuckGo search error: {e}")
        return ""


def extract_stickerset(msg):
    """Extracts the InputStickerSet (ID or ShortName) from a Telethon sticker message."""
    if not msg or not msg.sticker:
        return None
    for attr in msg.sticker.attributes:
        if isinstance(attr, DocumentAttributeSticker) and attr.stickerset:
            if not isinstance(attr.stickerset, InputStickerSetEmpty):
                return attr.stickerset
    return None


async def load_sticker_pack_into_cache(client: TelegramClient, stickerset_or_name) -> tuple[str | None, int]:
    if not stickerset_or_name:
        return None, 0
    try:
        stickerset = (
            InputStickerSetShortName(short_name=stickerset_or_name)
            if isinstance(stickerset_or_name, str)
            else stickerset_or_name
        )
        res = await client(GetStickerSetRequest(stickerset=stickerset, hash=0))
        new_map: dict[str, list] = {}
        doc_by_id = {doc.id: doc for doc in res.documents}
        for pack in res.packs:
            emoji = pack.emoticon
            for doc_id in pack.documents:
                if doc_id in doc_by_id:
                    new_map.setdefault(emoji, []).append(doc_by_id[doc_id])

        short_name = getattr(res.set, "short_name", None) or (
            stickerset_or_name if isinstance(stickerset_or_name, str) else None
        )
        sticker_cache.clear()
        sticker_cache.update(new_map)
        if short_name:
            state["sticker_pack"] = short_name
            save_state(state)
        logger.info(f"Loaded sticker pack '{short_name}' ({len(sticker_cache)} emojis)")
        return short_name, len(sticker_cache)
    except Exception as e:
        logger.error(f"Failed to load sticker set '{stickerset_or_name}': {e}")
        return None, 0


async def transcribe_voice_note(voice_bytes: bytes) -> str:
    if not groq_client or not voice_bytes:
        return ""
    try:
        bio = io.BytesIO(voice_bytes)
        bio.name = "voice.ogg"
        transcript = await groq_client.audio.transcriptions.create(
            file=bio,
            model="whisper-large-v3-turbo",
        )
        return (transcript.text or "").strip()
    except Exception as e:
        logger.warning(f"Voice transcription failed: {e}")
        return ""


owner_display_name = "Master"


def get_warn_image_url() -> str | None:
    if not START_IMAGE_URL:
        return None
    urls = [u.strip() for u in START_IMAGE_URL.split(",") if u.strip()]
    return random.choice(urls) if urls else None


def get_warn_message() -> str:
    custom = state.get("warn_message")
    if custom:
        return custom.replace("{owner}", owner_display_name)
    return DEFAULT_WARN_TEMPLATE.format(owner=owner_display_name)


URGENT_REGEX = re.compile(r"\b(urgent|emergency|asap|hospital|accident|help me|please call|too urgent)\b", re.IGNORECASE)
RUDE_REGEX = re.compile(
    r"\b(fuck|fucking|bitch|asshole|bastard|chutiya|madarchod|bhenchod|bhosdike|gaand|randi|harami|stfu|shut up|idiot|stupid|loser)\b",
    re.IGNORECASE,
)


def extract_flags(reply_text: str, user_text: str = "") -> tuple[str, bool, bool]:
    """Extracts and strips [URGENT] and [RUDE] tags from AI reply, with keyword fallback."""
    is_urgent = "[URGENT]" in reply_text.upper() or bool(URGENT_REGEX.search(user_text))
    is_rude = "[RUDE]" in reply_text.upper() or bool(RUDE_REGEX.search(user_text))
    cleaned = re.sub(r"\[(?:URGENT|RUDE)\]", "", reply_text, flags=re.IGNORECASE).strip()
    return cleaned, is_urgent, is_rude


def build_system_prompt(is_saved_messages: bool = False, extra_note: str = "") -> str:
    prompt = state.get("custom_persona") or DEFAULT_SYSTEM_PROMPT.format(owner=owner_display_name)
    if state.get("afk_reason"):
        prompt += f"\nNOTE: {owner_display_name} is currently AFK. Reason: {state['afk_reason']}."
    if is_saved_messages:
        prompt += (
            f"\nNOTE: You are currently chatting directly with your master ({owner_display_name}) in Saved Messages. "
            "Be extra affectionate, loyal, helpful, and fun."
        )
    else:
        prompt += (
            "\nSIGNAL TAGS (append at the very end ONLY when applicable, never explain them):\n"
            "- If the user's message is genuinely URGENT or an emergency, append `[URGENT]`.\n"
            "- If the user is being rude, abusive, or insulting, append `[RUDE]`."
        )
    if extra_note:
        prompt += f"\n{extra_note}"
    if sticker_cache:
        emojis = ", ".join(list(sticker_cache.keys())[:25])
        prompt += (
            "\nIMPORTANT: You have a custom sticker pack available! "
            "Include `[STICKER: <emoji>]` in your reply when a sticker fits. "
            f"Available emojis: {emojis}"
        )
    return prompt


async def generate_ai_reply(
    chat_id: int,
    formatted_message: str,
    is_saved_messages: bool = False,
    use_web_search: bool = False,
    extra_note: str = "",
) -> str:
    system_prompt = build_system_prompt(is_saved_messages=is_saved_messages, extra_note=extra_note)
    history = get_history(chat_id)

    web_context = ""
    if use_web_search:
        loop = asyncio.get_running_loop()
        search_res = await loop.run_in_executor(None, search_web_sync, formatted_message)
        if search_res:
            web_context = f"\n\n[Live Web Search Results]:\n{search_res}"

    # Groq (multi-model fallback list)
    if groq_client:
        messages_payload = [{"role": "system", "content": system_prompt}]
        for msg in history:
            messages_payload.append({"role": msg["role"], "content": msg["content"]})
        messages_payload.append({"role": "user", "content": f"{formatted_message}{web_context}"})

        for groq_model in ("openai/gpt-oss-120b", "qwen/qwen3.8-27b", "openai/gpt-oss-20b"):
            try:
                completion = await groq_client.chat.completions.create(
                    model=groq_model,
                    messages=messages_payload,
                    temperature=0.85,
                    max_tokens=600,
                )
                reply = completion.choices[0].message.content or ""
                if reply:
                    add_history(chat_id, "user", formatted_message)
                    add_history(chat_id, "assistant", reply)
                    return reply
            except Exception as e:
                logger.warning(f"Groq model {groq_model} failed: {e}")
                continue

    return "ugh something broke in my brain... check GROQ_API_KEY 😭"


async def send_reply_with_sticker(
    client: TelegramClient,
    chat_id: int,
    reply_text: str,
    reply_to_msg_id: int | None = None,
) -> None:
    sticker_match = re.search(r"\[STICKER:\s*([^\]]+)\]", reply_text)
    sticker_emoji = None
    if sticker_match:
        sticker_emoji = sticker_match.group(1).strip()
        reply_text = reply_text.replace(sticker_match.group(0), "").strip()

    if reply_text:
        try:
            await client.send_message(
                chat_id,
                reply_text,
                reply_to=reply_to_msg_id,
            )
        except FloodWaitError as e:
            logger.warning(f"FloodWait {e.seconds}s on send_message")
            await asyncio.sleep(e.seconds)
            await client.send_message(chat_id, reply_text, reply_to=reply_to_msg_id)
        except ChatWriteForbiddenError:
            logger.warning(f"Cannot write in chat {chat_id}")
            return

    if sticker_emoji and sticker_cache:
        matched_doc = None
        if sticker_emoji in sticker_cache:
            matched_doc = random.choice(sticker_cache[sticker_emoji])
        elif sticker_emoji[0] in sticker_cache:
            matched_doc = random.choice(sticker_cache[sticker_emoji[0]])
        else:
            all_docs = [d for docs in sticker_cache.values() for d in docs]
            if all_docs:
                matched_doc = random.choice(all_docs)

        if matched_doc:
            try:
                await client.send_file(chat_id, matched_doc)
            except Exception as e:
                logger.warning(f"Failed to send sticker: {e}")


# ─── Health-Check Web Server (for Render / 24/7 hosting) ──────────────────────
async def health_check(request):
    return web.Response(text="Yuno Userbot is alive and running 24/7~ created by Wasim 🔥")


async def start_webserver() -> None:
    web_app = web.Application()
    web_app.router.add_get("/", health_check)
    runner = web.AppRunner(web_app)
    await runner.setup()
    port = int(os.environ.get("PORT", 8080))
    site = web.TCPSite(runner, "0.0.0.0", port)
    try:
        await site.start()
        logger.info(f"Health-check web server listening on port {port}")
    except OSError as e:
        logger.warning(f"Could not start health-check server on port {port}: {e}")


# ─── Interactive Login Helper ─────────────────────────────────────────────────
async def generate_string_session() -> None:
    if not API_ID or not API_ID.isdigit() or not API_HASH:
        print("Error: Set a valid numeric TELEGRAM_API_ID and TELEGRAM_API_HASH in .env first.")
        sys.exit(1)
    async with TelegramClient(StringSession(), int(API_ID), API_HASH) as client:
        session_str = client.session.save()
        print("\n✅ Login successful! Copy this into your .env as TELEGRAM_STRING_SESSION:\n")
        print(f"TELEGRAM_STRING_SESSION={session_str}\n")


# ─── Lightweight Bot API Personal-Use Notice (/start -> Contact Admin) ───────
async def run_personal_notice_bot() -> None:
    """
    Runs a tiny aiohttp Bot API poller if TELEGRAM_BOT_TOKEN is set.
    Replies to /start (or any DM to the bot) with a personal-use-only notice
    and an inline button redirecting to @ADMIN_USERNAME.
    """
    if not TELEGRAM_BOT_TOKEN:
        return

    base_url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}"
    notice_text = (
        "✨ *This bot is for private, personal use only.*\n\n"
        "It is a dedicated AI assistant configured exclusively for its owner.\n"
        f"If you'd like access or want your own setup, please contact the admin below 👇"
    )
    reply_markup = {
        "inline_keyboard": [
            [{"text": f"💬 Contact Admin (@{ADMIN_USERNAME})", "url": f"https://t.me/{ADMIN_USERNAME}"}]
        ]
    }

    offset = 0
    logger.info(f"Personal-use Bot API notice responder started (admin=@{ADMIN_USERNAME})")
    async with aiohttp.ClientSession() as http:
        # Flush old pending updates on startup
        try:
            async with http.get(f"{base_url}/getUpdates", params={"offset": -1, "timeout": 0}, timeout=10) as resp:
                data = await resp.json()
                if data.get("ok") and data.get("result"):
                    offset = data["result"][-1]["update_id"] + 1
        except Exception:
            pass

        while True:
            try:
                async with http.get(
                    f"{base_url}/getUpdates",
                    params={"offset": offset, "timeout": 25, "allowed_updates": '["message"]'},
                    timeout=35,
                ) as resp:
                    if resp.status == 409:
                        logger.warning("Bot API polling conflict (409); retrying in 5s...")
                        await asyncio.sleep(5)
                        continue
                    data = await resp.json()
                    if not data.get("ok"):
                        await asyncio.sleep(3)
                        continue

                    for upd in data.get("result", []):
                        offset = upd["update_id"] + 1
                        msg = upd.get("message")
                        if not msg:
                            continue
                        chat = msg.get("chat", {})
                        if chat.get("type") != "private":
                            continue
                        chat_id = chat.get("id")
                        if not chat_id:
                            continue
                        await http.post(
                            f"{base_url}/sendMessage",
                            json={
                                "chat_id": chat_id,
                                "text": notice_text,
                                "parse_mode": "Markdown",
                                "reply_markup": reply_markup,
                            },
                            timeout=10,
                        )
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.warning(f"Notice bot loop error: {e}")
                await asyncio.sleep(5)


# ─── Main Userbot ─────────────────────────────────────────────────────────────
async def run_userbot(start_web: bool = True) -> None:
    if not API_ID or not API_ID.isdigit() or not API_HASH:
        logger.error("Missing or invalid TELEGRAM_API_ID / TELEGRAM_API_HASH in .env")
        return
    if not GROQ_API_KEY:
        logger.error("Missing GROQ_API_KEY in .env.")
        return

    if start_web:
        await start_webserver()

    session = StringSession(STRING_SESSION) if STRING_SESSION else SESSION_FILE
    client = TelegramClient(session, int(API_ID), API_HASH)
    await client.connect()
    if not await client.is_user_authorized():
        logger.error("Telethon session is not authorized! Run `python ai_group_manager_bot.py --login` first.")
        await client.disconnect()
        return

    global owner_display_name
    me = await client.get_me()
    my_id = me.id
    my_username = me.username or ""
    owner_display_name = me.first_name or "Master"
    logger.info(f"Logged in as {owner_display_name} (@{my_username or 'no_username'}, id={my_id})")

    if state.get("sticker_pack"):
        await load_sticker_pack_into_cache(client, state["sticker_pack"])

    async def notify_saved(text: str) -> None:
        try:
            await client.send_message("me", text)
        except Exception as e:
            logger.warning(f"Could not notify Saved Messages: {e}")

    async def clean_command_msg(event) -> None:
        if event.chat_id != my_id:
            try:
                await event.delete()
            except Exception:
                pass

    # ── Owner Commands (outgoing=True) ────────────────────────────────────────
    @client.on(
        events.NewMessage(
            outgoing=True,
            pattern=r"^\.(stop|start|resume|stopall|startall|status|clear|setpack|warnon|warnoff|whitelist|unwhitelist|unblock|recap|save|del|info|id|help)(?:\s+(.*))?$",
        )
    )
    async def command_handler(event):
        cmd = event.pattern_match.group(1).lower()
        chat_id = event.chat_id

        if cmd == "stop":
            if chat_id not in state["paused_chats"]:
                state["paused_chats"].append(chat_id)
                save_state(state)
            await clean_command_msg(event)
            chat = await event.get_chat()
            label = getattr(chat, "first_name", None) or getattr(chat, "title", None) or str(chat_id)
            await notify_saved(f"⏸️ Stopped auto-reply in **{label}** (`{chat_id}`). Send `.start` there to resume.")

        elif cmd in ("start", "resume"):
            if chat_id in state["paused_chats"]:
                state["paused_chats"].remove(chat_id)
                save_state(state)
            dm_tracker.pop(chat_id, None)
            await clean_command_msg(event)
            chat = await event.get_chat()
            label = getattr(chat, "first_name", None) or getattr(chat, "title", None) or str(chat_id)
            await notify_saved(f"▶️ Resumed auto-reply in **{label}** (`{chat_id}`).")

        elif cmd == "stopall":
            state["global_paused"] = True
            save_state(state)
            await clean_command_msg(event)
            await notify_saved("🛑 Global auto-reply **PAUSED** across all DMs & groups. (Saved Messages still works.)")

        elif cmd == "startall":
            state["global_paused"] = False
            save_state(state)
            await clean_command_msg(event)
            await notify_saved("✅ Global auto-reply **ENABLED**.")

        elif cmd == "warnon":
            state["warn_enabled"] = True
            save_state(state)
            await clean_command_msg(event)
            await notify_saved("🔔 DM warning notice **ENABLED**.")

        elif cmd == "warnoff":
            state["warn_enabled"] = False
            save_state(state)
            await clean_command_msg(event)
            await notify_saved("🔕 DM warning notice **DISABLED**.")

        elif cmd == "whitelist":
            if chat_id not in state["whitelisted_chats"]:
                state["whitelisted_chats"].append(chat_id)
                save_state(state)
            dm_tracker.pop(chat_id, None)
            await clean_command_msg(event)
            await notify_saved(f"🛡️ Whitelisted chat `{chat_id}` (exempt from warning & auto-block).")

        elif cmd == "unwhitelist":
            if chat_id in state["whitelisted_chats"]:
                state["whitelisted_chats"].remove(chat_id)
                save_state(state)
            await clean_command_msg(event)
            await notify_saved(f"Removed chat `{chat_id}` from whitelist.")

        elif cmd == "unblock":
            await clean_command_msg(event)
            if event.is_private and chat_id != my_id:
                try:
                    await client(UnblockRequest(id=chat_id))
                    dm_tracker.pop(chat_id, None)
                    await notify_saved(f"🔓 Unblocked user `{chat_id}` and reset their DM counter.")
                except Exception as e:
                    await notify_saved(f"❌ Could not unblock `{chat_id}`: {e}")
            else:
                await notify_saved("❌ Run `.unblock` inside a user's DM.")

        elif cmd == "recap":
            await clean_command_msg(event)
            hist = get_history(chat_id)
            if not hist:
                await notify_saved(f"📭 No recent messages in RAM for chat `{chat_id}`.")
                return
            convo = "\n".join(f"{m['role'].upper()}: {m['content']}" for m in hist[-20:])
            summary = await generate_ai_reply(
                chat_id=my_id,
                formatted_message=(
                    f"Summarize what this person wanted in 2-3 short bullet points for {owner_display_name}, "
                    f"staying slightly cute/yandere:\n\n{convo}"
                ),
                is_saved_messages=True,
            )
            await notify_saved(f"📝 **DM Recap (`{chat_id}`):**\n{summary}")

        elif cmd == "clear":
            chat_histories.pop(str(chat_id), None)
            dm_tracker.pop(chat_id, None)
            await clean_command_msg(event)
            await notify_saved(f"🧹 Cleared RAM memory & DM counter for `{chat_id}`.")

        elif cmd == "setpack":
            reply_msg = await event.get_reply_message()
            stickerset = extract_stickerset(reply_msg)
            if stickerset:
                pack_name, count = await load_sticker_pack_into_cache(client, stickerset)
                await clean_command_msg(event)
                if count > 0:
                    await notify_saved(f"✨ Learned sticker pack `{pack_name}` ({count} emojis).")
                else:
                    await notify_saved("❌ Could not load that sticker pack.")
                return
            await clean_command_msg(event)
            await notify_saved("❌ Reply to a sticker with `.setpack` to learn its pack.")

        elif cmd == "save":
            reply_msg = await event.get_reply_message()
            await clean_command_msg(event)
            if reply_msg and reply_msg.media:
                try:
                    data = await reply_msg.download_media(bytes)
                    if data:
                        await client.send_file("me", data, caption=reply_msg.text or "")
                        return
                except Exception as e:
                    await notify_saved(f"❌ Could not save media: {e}")
                    return
            await notify_saved("❌ Reply to a photo/video/file with `.save`.")

        elif cmd == "del":
            reply_msg = await event.get_reply_message()
            await clean_command_msg(event)
            if reply_msg:
                try:
                    await reply_msg.delete()
                except Exception:
                    pass

        elif cmd in ("info", "id"):
            reply_msg = await event.get_reply_message()
            target = await reply_msg.get_sender() if reply_msg else await event.get_chat()
            tid = getattr(target, "id", chat_id)
            tname = getattr(target, "first_name", None) or getattr(target, "title", None) or "Unknown"
            tuser = getattr(target, "username", None)
            txt = (
                f"**🪪 Info**\n"
                f"• Name: `{tname}`\n"
                f"• ID: `{tid}`\n"
                f"• Username: `@{tuser}`" if tuser else f"**🪪 Info**\n• Name: `{tname}`\n• ID: `{tid}`"
            )
            if chat_id == my_id:
                await event.edit(txt)
            else:
                await clean_command_msg(event)
                await notify_saved(txt)

        elif cmd == "status":
            paused_count = len(state["paused_chats"])
            wl_count = len(state["whitelisted_chats"])
            pack = state.get("sticker_pack") or "None"
            g_status = "PAUSED 🛑" if state["global_paused"] else "ACTIVE ✅"
            here_paused = "Yes ⏸️" if chat_id in state["paused_chats"] else "No ▶️"
            warn_status = "ON 🔔" if state.get("warn_enabled", True) else "OFF 🔕"
            afk_status = state.get("afk_reason") or "OFF"
            txt = (
                f"**🤖 Yuno Userbot Status**\n"
                f"• Account: `{me.first_name}` (`{my_id}`)\n"
                f"• Global Auto-Reply: **{g_status}**\n"
                f"• This Chat Paused: **{here_paused}**\n"
                f"• DM Warning: **{warn_status}** (AI Limit: `{state.get('max_ai_replies', 5)}`)\n"
                f"• AFK Mode: `{afk_status}`\n"
                f"• Paused / Whitelisted: `{paused_count}` / `{wl_count}`\n"
                f"• RAM Cached Chats: `{len(chat_histories)}/{MAX_CACHED_CHATS}`\n"
                f"• Sticker Pack: `{pack}`\n"
                f"• AI Engine: `Groq (openai/gpt-oss-120b + fallbacks)`"
            )
            if chat_id == my_id:
                await event.edit(txt)
            else:
                await clean_command_msg(event)
                await notify_saved(txt)

        elif cmd == "help":
            help_txt = (
                "**🌸 Yuno Advanced Userbot Commands**\n\n"
                "**DM & Reply Control:**\n"
                "• `.stop` / `.start` — Pause or resume bot in this chat\n"
                "• `.stopall` / `.startall` — Pause or resume everywhere\n"
                "• `.whitelist` / `.unwhitelist` — Exempt chat from warning & auto-block\n"
                "• `.unblock` — Unblock user in DM & reset their counter\n"
                "• `.recap` — Summarize this DM's recent messages to Saved Messages\n"
                "• `.setwarn <text|reset>` — Customize away warning message\n"
                "• `.warnon` / `.warnoff` — Toggle away warning notice\n"
                "• `.setlimit <n>` — Set max AI replies after warning (default 5)\n"
                "• `.afk [reason]` / `.unafk` — Toggle AFK status\n\n"
                "**AI & Utilities:**\n"
                "• `.persona <text|reset>` — Change or reset AI personality\n"
                "• `.ask <query>` — Live DuckDuckGo search + AI answer\n"
                "• `.tr [lang]` — Translate replied message\n"
                "• `.setpack` — Reply to a sticker to learn its pack\n"
                "• `.save` — Save replied media to Saved Messages\n"
                "• `.info` / `.del` / `.clear` / `.status`\n\n"
                "💬 *Message yourself in Saved Messages anytime to chat with Yuno!*"
            )
            if chat_id == my_id:
                await event.edit(help_txt)
            else:
                await clean_command_msg(event)
                await notify_saved(help_txt)

    @client.on(events.NewMessage(outgoing=True, pattern=r"^\.setwarn(?:\s+(.*))?$"))
    async def setwarn_handler(event):
        arg = (event.pattern_match.group(1) or "").strip()
        await clean_command_msg(event)
        if not arg:
            await notify_saved(f"Current warning message:\n`{get_warn_message()}`\n\nUse `.setwarn <text>` or `.setwarn reset`.")
            return
        if arg.lower() == "reset":
            state["warn_message"] = None
            save_state(state)
            await notify_saved(f"🔄 Reset DM warning message to default:\n`{get_warn_message()}`")
        else:
            state["warn_message"] = arg
            save_state(state)
            await notify_saved(f"🔔 Updated DM warning message:\n`{arg}`")

    @client.on(events.NewMessage(outgoing=True, pattern=r"^\.setlimit(?:\s+(\d+))?$"))
    async def setlimit_handler(event):
        arg = event.pattern_match.group(1)
        await clean_command_msg(event)
        if not arg or int(arg) < 1 or int(arg) > 50:
            await notify_saved("Usage: `.setlimit <1-50>` (default is `5`).")
            return
        state["max_ai_replies"] = int(arg)
        save_state(state)
        await notify_saved(f"🔢 Updated DM AI reply limit after warning to `{arg}`.")

    @client.on(events.NewMessage(outgoing=True, pattern=r"^\.(afk|unafk)(?:\s+(.*))?$"))
    async def afk_handler(event):
        cmd = event.pattern_match.group(1).lower()
        arg = (event.pattern_match.group(2) or "").strip()
        await clean_command_msg(event)
        if cmd == "unafk":
            state["afk_reason"] = None
            save_state(state)
            await notify_saved("👋 AFK mode **OFF**.")
        else:
            state["afk_reason"] = arg or "Busy right now"
            save_state(state)
            await notify_saved(f"🌙 AFK mode **ON**: `{state['afk_reason']}`")

    @client.on(events.NewMessage(outgoing=True, pattern=r"^\.persona(?:\s+(.*))?$"))
    async def persona_handler(event):
        arg = (event.pattern_match.group(1) or "").strip()
        await clean_command_msg(event)
        if not arg:
            await notify_saved("Usage: `.persona <new instructions>` or `.persona reset`")
            return
        if arg.lower() == "reset":
            state["custom_persona"] = None
            save_state(state)
            await notify_saved("🔄 Reset personality to default Yuno.")
        else:
            state["custom_persona"] = arg
            save_state(state)
            await notify_saved(f"🎭 Updated custom persona:\n`{arg}`")

    @client.on(events.NewMessage(outgoing=True, pattern=r"^\.tr(?:\s+(.*))?$"))
    async def translate_handler(event):
        target_lang = (event.pattern_match.group(1) or "English").strip()
        reply_msg = await event.get_reply_message()
        if not reply_msg or not reply_msg.raw_text:
            await clean_command_msg(event)
            await notify_saved("❌ Reply to a text message with `.tr [language]`.")
            return
        try:
            await event.edit(f"🌐 Translating to {target_lang}...")
        except Exception:
            pass
        translated = await generate_ai_reply(
            event.chat_id,
            f"Translate the following text accurately into {target_lang}. Output ONLY the translation:\n\n{reply_msg.raw_text}",
            extra_note="Ignore persona for this translation request and return only the clean translation.",
        )
        try:
            await event.edit(translated)
        except Exception:
            await client.send_message(event.chat_id, translated)

    @client.on(events.NewMessage(outgoing=True, pattern=r"^\.ask\s+(.+)$"))
    async def ask_handler(event):
        query = event.pattern_match.group(1).strip()
        if not query:
            return
        try:
            await event.edit(f"🔍 *{query}* ...")
        except Exception:
            pass
        reply = await generate_ai_reply(
            event.chat_id,
            f"[Owner asks]: {query}",
            is_saved_messages=(event.chat_id == my_id),
            use_web_search=True,
        )
        try:
            await event.delete()
        except Exception:
            pass
        await send_reply_with_sticker(client, event.chat_id, reply)

    COMMAND_REGEX = re.compile(
        r"^\.(stop|start|resume|stopall|startall|status|clear|setpack|warnon|warnoff|setwarn|setlimit|whitelist|unwhitelist|unblock|recap|afk|unafk|persona|tr|save|del|info|id|ask|help)\b",
        re.IGNORECASE,
    )

    # ── Main Message Handler ──────────────────────────────────────────────────
    @client.on(events.NewMessage())
    async def message_handler(event):
        text = event.raw_text or ""

        if event.out and COMMAND_REGEX.match(text):
            return

        if event.is_channel and not event.is_group:
            return

        chat_id = event.chat_id
        is_saved = chat_id == my_id
        sender = await event.get_sender()

        if isinstance(sender, User) and (sender.bot or sender.id == 777000):
            return

        # Auto-learn sticker pack when owner sends a sticker in Saved Messages
        if is_saved and event.sticker:
            stickerset = extract_stickerset(event.message)
            if stickerset:
                pack_name, count = await load_sticker_pack_into_cache(client, stickerset)
                if pack_name and count > 0:
                    await notify_saved(f"ooh new sticker pack `{pack_name}`~ learned {count} emojis! 😌✨")

        # Owner manually replied in DM or group -> reset DM warn/reply counter!
        if event.out and not is_saved:
            dm_tracker.pop(chat_id, None)
            if text:
                add_history(chat_id, "assistant", text)
            return

        if not is_saved:
            if state["global_paused"] or chat_id in state["paused_chats"]:
                return

        # DM-only: ignore all groups and channels
        if not event.is_private:
            return

        # Anti-spam cooldown (skip for Saved Messages)
        now = time.monotonic()
        if not is_saved and now - last_reply_ts.get(chat_id, 0.0) < COOLDOWN_SECONDS:
            return

        # DM Warning -> N AI Replies -> Silence -> Auto-Block Flow
        extra_note = ""
        if event.is_private and not is_saved:
            max_replies = int(state.get("max_ai_replies", 5))
            action = evaluate_dm_action(
                chat_id=chat_id,
                tracker=dm_tracker,
                max_replies=max_replies,
                warn_enabled=bool(state.get("warn_enabled", True)),
                is_whitelisted=(chat_id in state["whitelisted_chats"]),
            )
            if action == "warn":
                last_reply_ts[chat_id] = now
                warn_text = get_warn_message()
                warn_img = get_warn_image_url()
                if warn_img:
                    try:
                        await client.send_file(chat_id, warn_img, caption=warn_text)
                        return
                    except Exception as e:
                        logger.warning(f"Failed to send warn image ({warn_img}): {e}")
                await client.send_message(chat_id, warn_text)
                return
            if action == "silent":
                return
            if action == "block":
                try:
                    await client(BlockRequest(id=chat_id))
                    dm_tracker.pop(chat_id, None)
                    sender_name = getattr(sender, "first_name", None) or str(chat_id)
                    await notify_saved(
                        f"🚫 Auto-blocked **{sender_name}** (`{chat_id}`) for spamming after the {max_replies}-message AI limit."
                    )
                except Exception as e:
                    logger.warning(f"Failed to block {chat_id}: {e}")
                return

            used = dm_tracker.get(chat_id, {}).get("ai_count", 0)
            extra_note = (
                f"CONTEXT: Your master ({owner_display_name}) is not active right now. The user already received the away warning. "
                f"This is AI reply {used}/{max_replies} before you stop replying."
            )

        # Extract content (text, voice note, photo, or sticker)
        user_content = text.strip()

        if event.voice or event.audio:
            try:
                voice_bytes = await event.download_media(bytes)
                transcript = await transcribe_voice_note(voice_bytes)
                if transcript:
                    user_content = f"[Voice note]: {transcript}"
                elif not user_content:
                    user_content = "[Sent a voice note]"
            except Exception as e:
                logger.warning(f"Voice download failed: {e}")
        elif event.photo and not user_content:
            user_content = "[Sent a photo]"
        elif event.sticker and not user_content:
            emoji = ""
            for attr in event.sticker.attributes:
                if hasattr(attr, "alt"):
                    emoji = attr.alt
                    break
            user_content = f"[Sent a sticker with emoji: {emoji or '✨'}]"

        if not user_content:
            return

        sender_name = getattr(sender, "first_name", None) or "Someone"
        formatted = user_content if is_saved else f"[{sender_name} says]: {user_content}"

        wants_search = bool(
            re.search(r"\b(news|latest|today|weather|score|price|who is|what happened)\b", user_content, re.I)
        )

        last_reply_ts[chat_id] = now
        try:
            async with client.action(chat_id, "typing"):
                reply = await generate_ai_reply(
                    chat_id=chat_id,
                    formatted_message=formatted,
                    is_saved_messages=is_saved,
                    use_web_search=wants_search,
                    extra_note=extra_note,
                )
                await asyncio.sleep(min(2.0, max(0.5, len(reply) / 80)))
        except ChatWriteForbiddenError:
            logger.warning(f"Cannot write/type in chat {chat_id}")
            return
        except Exception as e:
            logger.warning(f"Typing action failed in {chat_id}: {e}")
            reply = await generate_ai_reply(
                chat_id=chat_id,
                formatted_message=formatted,
                is_saved_messages=is_saved,
                use_web_search=wants_search,
                extra_note=extra_note,
            )

        reply_to = None if event.is_private else event.id
        cleaned_reply, is_urgent, is_rude = extract_flags(reply, user_content)

        # Urgent notification to Saved Messages
        if not is_saved and is_urgent:
            entry = dm_tracker.setdefault(
                chat_id,
                {"warned": False, "ai_count": 0, "post_limit_count": 0, "rude_count": 0, "urgent_notified": False},
            )
            if not entry.get("urgent_notified"):
                entry["urgent_notified"] = True
                await notify_saved(
                    f"🚨 **Urgent DM from {sender_name}** (`{chat_id}`):\n> {user_content[:400]}"
                )

        # Block after 3 rude messages
        if not is_saved and is_rude and chat_id not in state["whitelisted_chats"]:
            entry = dm_tracker.setdefault(
                chat_id,
                {"warned": False, "ai_count": 0, "post_limit_count": 0, "rude_count": 0, "urgent_notified": False},
            )
            entry["rude_count"] = entry.get("rude_count", 0) + 1
            if entry["rude_count"] >= 3:
                try:
                    await client.send_message(
                        chat_id,
                        f"that's 3 rude messages. nobody talks like that around {owner_display_name}. blocked 🔪🚫",
                    )
                    await client(BlockRequest(id=chat_id))
                    dm_tracker.pop(chat_id, None)
                    await notify_saved(
                        f"🚫 Auto-blocked **{sender_name}** (`{chat_id}`) after 3 rude messages."
                    )
                except Exception as e:
                    logger.warning(f"Failed to block rude user {chat_id}: {e}")
                return

        await send_reply_with_sticker(client, chat_id, cleaned_reply, reply_to_msg_id=reply_to)

    notice_task = asyncio.create_task(run_personal_notice_bot()) if TELEGRAM_BOT_TOKEN else None
    logger.info("Yuno Telethon Userbot is online! Send .help in Saved Messages.")
    try:
        await client.run_until_disconnected()
    finally:
        if notice_task:
            notice_task.cancel()


if __name__ == "__main__":
    if "--login" in sys.argv:
        asyncio.run(generate_string_session())
    else:
        asyncio.run(run_userbot())

import os
import sys
import asyncio
import random
import re
import time
import shutil
import subprocess
from collections import OrderedDict, defaultdict, deque
from datetime import datetime, timezone, timedelta
from pathlib import Path
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from dotenv import load_dotenv
from google import genai
from google.genai import types as gtypes
from telegram import Update, ChatPermissions, BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto
from telegram.error import Conflict
from telegram.ext import (
    Application, CommandHandler, MessageHandler, CallbackQueryHandler,
    filters, ContextTypes
)
from telegram.constants import ParseMode

import db

# ─── Config ───────────────────────────────────────────────────────────────────
load_dotenv()

gemini_api_key     = os.getenv("GEMINI_API_KEY")
groq_api_key       = os.getenv("GROQ_API_KEY")
telegram_bot_token = os.getenv("TELEGRAM_BOT_TOKEN")

if not gemini_api_key or not telegram_bot_token:
    print("Error: Missing GEMINI_API_KEY or TELEGRAM_BOT_TOKEN in .env file.")
    sys.exit(1)

STICKER_PACK_NAME  = "dorodoroxjamie"
WAKE_WORDS         = re.compile(r'\byuno\b', re.IGNORECASE)
INACTIVE_MINUTES   = 20
MAX_HISTORY        = 15

# Spam detection
SPAM_MSG_LIMIT     = 5
SPAM_TIME_WINDOW   = 8
SPAM_MUTE_SECONDS  = 120

# URL / download detection
URL_REGEX          = re.compile(r'https?://[^\s]+', re.IGNORECASE)
DOWNLOADABLE_HOSTS = {
    'youtube.com', 'youtu.be', 'instagram.com', 'instagr.am', 'twitter.com', 'x.com',
    'tiktok.com', 'facebook.com', 'fb.watch', 'vimeo.com', 'twitch.tv',
    'reddit.com', 'dailymotion.com', 'rumble.com', 'bilibili.com',
    'pin.it', 'pinterest.com', 'threads.net', 'streamable.com',
}

# NSFW detection
NSFW_WORDS: set = {
    'fuck', 'shit', 'bitch', 'ass', 'dick', 'pussy', 'cock', 'cunt',
    'porn', 'sex', 'nude', 'naked', 'nsfw', 'xxx', 'boob', 'tits',
    'penis', 'vagina', 'slut', 'whore', 'bastard', 'nigga', 'nigger',
    'rape', 'raping', 'raped', 'masturbat', 'orgasm', 'horny',
    'bhosdike', 'madarchod', 'bhenchod', 'chutiya', 'lund', 'gaand',
    'chut', 'randi', 'harami', 'mc', 'bc', 'mkc', 'bkc',
}
NSFW_STICKER_KEYWORDS = {
    'nsfw', 'adult', 'xxx', 'hentai', 'nude', 'sexy', 'porn', 'lewd',
    'ecchi', 'erotic', '18plus', 'naughty',
}
MAX_WARNINGS = 3

# ─── Config & State ───────────────────────────────────────────────────────────
FORCE_SUB_CHANNEL = os.getenv("FORCE_SUB_CHANNEL", "")
START_IMAGE_URL   = os.getenv("START_IMAGE_URL", "https://image.pollinations.ai/prompt/cute%20anime%20girl%20waving%20hello%20welcome%20banner?nologo=true&seed=888")
OWNER_ID          = os.getenv("OWNER_ID", "").strip()

def get_start_image_url() -> str | None:
    if not START_IMAGE_URL:
        return None
    urls = [u.strip() for u in START_IMAGE_URL.split(",") if u.strip()]
    return random.choice(urls) if urls else None

# ─── Yuno personality ─────────────────────────────────────────────────────────
sys_prompt = (
    "Your name is Yuno. You are a super friendly, witty, hilarious real human girl texting on her phone. "
    "Talk exclusively in VERY SHORT, punchy, informal Hinglish (Hindi + English) mixed with casual texting style. "
    "NO LONG PARAGRAPHS. Keep replies to 1-2 short sentences MAX. "
    "Be warm, friendly, super funny, sarcastic, and cute. Use lowercase letters, casual internet slang (bruh, lmao, fr, wild, deadass), "
    "and natural emojis. NEVER act like an AI or bot. "
    "NEVER mention tool names like 'search_duckduckgo' — just use the info silently. "
    "Be playful, witty, sarcastic, and entertaining at all times!"
)

CHECKIN_MESSAGES = [
    "heyyy... tum kahan gaye?? \U0001f97a i miss u fr",
    "yaar... kitna ignore kar rahe ho mujhe \U0001f612\u2764\ufe0f",
    "hello?? babu?? kya hua?? \U0001f440",
    "bro im literally sitting here waiting for you \U0001f62d",
    "ok fine. ignore me. see if i care. (i care a lot \U0001f979)",
    "ek msg toh karo yaar pleaseeee \U0001f64f",
    "tum bina bataye gaye?? rude hai ye \U0001f624\u2764\ufe0f",
]

# ─── State ────────────────────────────────────────────────────────────────────
_bot_settings = db.load_bot_settings()
if "FORCE_SUB_CHANNEL" in _bot_settings:
    FORCE_SUB_CHANNEL = _bot_settings["FORCE_SUB_CHANNEL"]
if "START_IMAGE_URL" in _bot_settings:
    START_IMAGE_URL = _bot_settings["START_IMAGE_URL"]

user_history:        OrderedDict = OrderedDict()
MAX_CACHED_CHATS = 100
user_last_active:    dict  = {}
user_custom_sticker: dict  = {}
waiting_for_sticker: set   = set()
sticker_pack_ids:    list  = []
spam_tracker:        dict  = defaultdict(lambda: deque())
muted_users:         set   = set()
user_warnings:       dict  = defaultdict(int)
username_history:    dict  = {}

# ─── Gemini client ────────────────────────────────────────────────────────────
try:
    gemini_client = genai.Client(api_key=gemini_api_key)
except Exception as e:
    print(f"Error initializing Gemini client: {e}")
    sys.exit(1)

# ─── Groq client ─────────────────────────────────────────────────────────────
groq_client = None
if groq_api_key:
    try:
        from groq import Groq
        groq_client = Groq(api_key=groq_api_key)
        print("Groq fallback ready.")
    except ImportError:
        print("Warning: groq not installed.")

# ─── DuckDuckGo tool ─────────────────────────────────────────────────────────
def search_duckduckgo(query: str) -> str:
    """Searches DuckDuckGo for the given query and returns a summary of latest news/events."""
    try:
        from ddgs import DDGS
        with DDGS() as ddgs:
            results = list(ddgs.text(query, max_results=3))
            return str(results) if results else "No results found."
    except Exception as e:
        return f"Search failed: {e}"

# ─── History helpers ──────────────────────────────────────────────────────────
def get_history(chat_id: int) -> list:
    return user_history.get(chat_id, [])

def add_to_history(chat_id: int, role: str, text: str):
    if chat_id not in user_history:
        user_history[chat_id] = []
    else:
        user_history.move_to_end(chat_id)
    user_history[chat_id].append((role, text))
    if len(user_history[chat_id]) > MAX_HISTORY * 2:
        user_history[chat_id] = user_history[chat_id][-(MAX_HISTORY * 2):]
    while len(user_history) > MAX_CACHED_CHATS:
        user_history.popitem(last=False)

def clear_history(chat_id: int):
    user_history.pop(chat_id, None)

# ─── AI helpers ───────────────────────────────────────────────────────────────
def _ask_gemini_sync(chat_id: int, user_input: str) -> str:
    history = get_history(chat_id)
    gemini_history = [
        gtypes.Content(role=role, parts=[gtypes.Part(text=text)])
        for role, text in history
    ]
    chat = gemini_client.chats.create(
        model='gemini-2.5-flash',
        config=gtypes.GenerateContentConfig(
            system_instruction=sys_prompt,
            tools=[search_duckduckgo]
        ),
        history=gemini_history
    )
    response = chat.send_message(user_input)
    return response.text or "..."

def _ask_groq_sync(chat_id: int, user_input: str) -> str:
    if not groq_client:
        return "omg my brain stopped... try again \U0001f97a"
    history = get_history(chat_id)
    messages = [{"role": "system", "content": sys_prompt}]
    for role, text in history:
        messages.append({"role": "assistant" if role == "model" else "user", "content": text})
    messages.append({"role": "user", "content": user_input})
    
    models_to_try = [
        "openai/gpt-oss-120b",
        "llama-3.3-70b-versatile",
        "llama-3.1-8b-instant",
        "openai/gpt-oss-20b",
        "groq/compound"
    ]
    for model_name in models_to_try:
        try:
            response = groq_client.chat.completions.create(
                model=model_name,
                messages=messages,
                temperature=0.8,
                max_tokens=200
            )
            if response.choices and response.choices[0].message.content:
                return response.choices[0].message.content
        except Exception as e:
            print(f"[Groq model {model_name} failed] {e}")
            continue

    return "omg brain fried \U0001f635 give me 30 sec!!"

async def get_ai_reply(chat_id: int, user_input: str) -> str:
    loop = asyncio.get_running_loop()
    try:
        reply = await loop.run_in_executor(None, _ask_gemini_sync, chat_id, user_input)
        add_to_history(chat_id, "user", user_input)
        add_to_history(chat_id, "model", reply)
        return reply
    except Exception as e:
        err = str(e)
        print(f"[AI error] {err}")
        if groq_client:
            print(f"[Gemini fallback -> Groq] for {chat_id}")
            try:
                reply = await loop.run_in_executor(None, _ask_groq_sync, chat_id, user_input)
                add_to_history(chat_id, "user", user_input)
                add_to_history(chat_id, "model", reply)
                return reply
            except Exception as ge:
                print(f"[Groq failed] {ge}")
                return "omg both brains fried \U0001f975 give me 60 sec!!"
        elif '429' in err or '503' in err:
            return "omg too fast babu! 60 secs please \u2764\ufe0f"
        else:
            return "ugh something broke lol. what were you saying? \U0001f914"

def _ask_gemini_vision_sync(chat_id: int, caption: str, image_bytes_list: list[bytes]) -> str:
    history = get_history(chat_id)
    gemini_history = [
        gtypes.Content(role=role, parts=[gtypes.Part(text=text)])
        for role, text in history
    ]
    chat = gemini_client.chats.create(
        model='gemini-2.5-flash',
        config=gtypes.GenerateContentConfig(
            system_instruction=sys_prompt,
            tools=[search_duckduckgo]
        ),
        history=gemini_history
    )
    
    parts = []
    user_prompt = caption.strip() if caption else "what is in this photo? react to it in your cute witty style!"
    parts.append(gtypes.Part(text=user_prompt))

    for img_bytes in image_bytes_list:
        parts.append(gtypes.Part.from_bytes(data=img_bytes, mime_type="image/jpeg"))

    response = chat.send_message(parts)
    return response.text or "..."

async def get_ai_vision_reply(chat_id: int, caption: str, image_bytes_list: list[bytes]) -> str:
    loop = asyncio.get_running_loop()
    try:
        reply = await loop.run_in_executor(None, _ask_gemini_vision_sync, chat_id, caption, image_bytes_list)
        add_to_history(chat_id, "user", caption or "[Uploaded photo]")
        add_to_history(chat_id, "model", reply)
        return reply
    except Exception as e:
        print(f"[Vision AI Error] {e}")
        return "omg cute photo!! \U0001f4a1 what should we talk about?"

# ─── Sticker helpers ──────────────────────────────────────────────────────────
async def load_sticker_pack(bot) -> None:
    global sticker_pack_ids
    try:
        pack = await bot.get_sticker_set(STICKER_PACK_NAME)
        sticker_pack_ids = [s.file_id for s in pack.stickers]
        print(f"Loaded {len(sticker_pack_ids)} stickers from '{STICKER_PACK_NAME}'.")
    except Exception as e:
        print(f"Warning: Could not load sticker pack: {e}")

def pick_sticker(chat_id: int) -> str | None:
    if chat_id in user_custom_sticker:
        return user_custom_sticker[chat_id]
    return random.choice(sticker_pack_ids) if sticker_pack_ids else None

# ─── Username tracking ────────────────────────────────────────────────────────
def track_user(user) -> None:
    if not user or user.is_bot:
        return
    uid = user.id
    current_username = user.username
    if uid in username_history:
        prev = username_history[uid]
        if current_username and current_username != prev.get('username'):
            username_history[uid]['prev_username'] = prev.get('username')
            username_history[uid]['username'] = current_username
        username_history[uid]['first_name'] = user.first_name or ''
    else:
        username_history[uid] = {
            'first_name':    user.first_name or '',
            'username':      current_username,
            'prev_username': None,
        }

# ─── Admin helpers ────────────────────────────────────────────────────────────
async def is_admin(bot, chat_id: int, user_id: int) -> bool:
    if OWNER_ID and str(user_id) == str(OWNER_ID):
        return True
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        return member.status in ("administrator", "creator")
    except Exception:
        return chat_id == user_id

async def resolve_target(update: Update, context: ContextTypes.DEFAULT_TYPE) -> tuple[int | None, str]:
    msg = update.message
    if msg.reply_to_message and msg.reply_to_message.from_user:
        u = msg.reply_to_message.from_user
        return u.id, u.first_name
    if context.args:
        arg = context.args[0].lstrip("@")
        try:
            return int(arg), str(arg)
        except ValueError:
            try:
                member = await context.bot.get_chat_member(msg.chat_id, arg)
                return member.user.id, member.user.first_name
            except Exception:
                pass
    return None, ""

def parse_duration(duration_str: str) -> int:
    match = re.match(r'^(\d+)([smhd]?)$', duration_str.lower())
    if not match:
        return 0
    value, unit = int(match.group(1)), match.group(2)
    return value * {'s': 1, 'm': 60, 'h': 3600, 'd': 86400}.get(unit, 60)

ALL_PERMS_OFF = ChatPermissions(
    can_send_messages=False, can_send_audios=False, can_send_documents=False,
    can_send_photos=False, can_send_videos=False, can_send_video_notes=False,
    can_send_voice_notes=False, can_send_polls=False,
    can_send_other_messages=False, can_add_web_page_previews=False,
)
ALL_PERMS_ON = ChatPermissions(
    can_send_messages=True, can_send_audios=True, can_send_documents=True,
    can_send_photos=True, can_send_videos=True, can_send_video_notes=True,
    can_send_voice_notes=True, can_send_polls=True,
    can_send_other_messages=True, can_add_web_page_previews=True,
)

async def do_mute(bot, chat_id: int, user_id: int, seconds: int) -> None:
    until = datetime.now(timezone.utc) + timedelta(seconds=seconds) if seconds > 0 else None
    await bot.restrict_chat_member(chat_id=chat_id, user_id=user_id,
                                   permissions=ALL_PERMS_OFF, until_date=until)
    muted_users.add((chat_id, user_id))

async def do_unmute(bot, chat_id: int, user_id: int) -> None:
    await bot.restrict_chat_member(chat_id=chat_id, user_id=user_id, permissions=ALL_PERMS_ON)
    muted_users.discard((chat_id, user_id))

# ─── NSFW helpers ─────────────────────────────────────────────────────────────
def contains_nsfw_text(text: str) -> bool:
    text_lower = text.lower()
    return any(word in text_lower for word in NSFW_WORDS)

def is_nsfw_sticker(sticker) -> bool:
    return any(kw in (sticker.set_name or '').lower() for kw in NSFW_STICKER_KEYWORDS)

async def handle_nsfw_violation(update: Update, context: ContextTypes.DEFAULT_TYPE, reason: str) -> bool:
    msg = update.message
    if not msg or not msg.from_user or msg.chat.type == 'private':
        return False
    chat_id = msg.chat_id
    user_id = msg.from_user.id
    name    = msg.from_user.first_name or 'User'
    if await is_admin(context.bot, chat_id, user_id):
        return False
    key = (chat_id, user_id)
    user_warnings[key] += 1
    warn_count = user_warnings[key]
    try:
        await msg.delete()
    except Exception:
        pass
    if warn_count >= MAX_WARNINGS:
        user_warnings[key] = 0
        try:
            await do_mute(context.bot, chat_id, user_id, 600)
            await context.bot.send_message(
                chat_id,
                f"\U0001f507 {name} ko {MAX_WARNINGS} warnings mil gayi for {reason}\n"
                f"ab 10 minute mute hai bruh \U0001f621"
            )
        except Exception as e:
            print(f"[NSFW mute failed] {e}")
    else:
        remaining = MAX_WARNINGS - warn_count
        await context.bot.send_message(
            chat_id,
            f"\u26a0\ufe0f {name}!! {reason} mat karo yaar \U0001f621\n"
            f"Warning {warn_count}/{MAX_WARNINGS} \u2014 {remaining} more = mute!"
        )
    return True

# ─── Spam detection ───────────────────────────────────────────────────────────
async def check_and_handle_spam(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    msg = update.message
    if not msg or not msg.from_user:
        return False
    chat_id = msg.chat_id
    user_id = msg.from_user.id
    if msg.chat.type == "private" or await is_admin(context.bot, chat_id, user_id):
        return False
    key = (chat_id, user_id)
    now = time.time()
    dq  = spam_tracker[key]
    dq.append(now)
    while dq and now - dq[0] > SPAM_TIME_WINDOW:
        dq.popleft()
    if len(dq) >= SPAM_MSG_LIMIT:
        dq.clear()
        try:
            await do_mute(context.bot, chat_id, user_id, SPAM_MUTE_SECONDS)
            name = msg.from_user.first_name or "User"
            await msg.reply_text(
                f"\U0001f507 {name} spam kar raha tha bruh \U0001f612 "
                f"auto-muted for {SPAM_MUTE_SECONDS // 60} min!"
            )
        except Exception as e:
            print(f"[Spam mute failed] {e}")
        return True
    return False

# ─── Inactive nudge (DISABLED per user request) ───────────────────────────────
async def check_inactive_users(context: ContextTypes.DEFAULT_TYPE) -> None:
    # Auto-reminders disabled to stop periodic nag messages
    pass

# ─── Download helpers ─────────────────────────────────────────────────────────
def is_downloadable_url(url: str) -> bool:
    return any(host in url for host in DOWNLOADABLE_HOSTS)

def download_media(url: str, output_dir: str) -> tuple[bool, str]:
    try:
        # First attempt: best quality video under 48MB
        cmd = [
            "yt-dlp",
            "--no-playlist",
            "--max-filesize", "48M",
            "--no-warnings",
            "--geo-bypass",
            "-f", "bestvideo[filesize<48M]+bestaudio/best[filesize<48M]/best/b",
            "--merge-output-format", "mp4",
            "-o", os.path.join(output_dir, "%(title).50s.%(ext)s"),
            url
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        files = [f for f in Path(output_dir).iterdir() if f.is_file()]
        if files:
            return True, str(files[0])

        # Fallback attempt: general best format
        cmd_fallback = [
            "yt-dlp",
            "--no-playlist",
            "--no-warnings",
            "--geo-bypass",
            "-f", "b/best",
            "-o", os.path.join(output_dir, "%(title).50s.%(ext)s"),
            url
        ]
        result2 = subprocess.run(cmd_fallback, capture_output=True, text=True, timeout=180)
        files = [f for f in Path(output_dir).iterdir() if f.is_file()]
        if files:
            return True, str(files[0])

        return False, result.stderr or result2.stderr or "No file downloaded"
    except subprocess.TimeoutExpired:
        return False, "Download timed out after 3 minutes"
    except FileNotFoundError:
        return False, "yt-dlp not found. Install: pip install yt-dlp"
    except Exception as e:
        return False, str(e)

# ─── Force Sub Helpers ────────────────────────────────────────────────────────
def parse_channel_info(raw: str) -> tuple[str | int, str, str]:
    """
    Parses FORCE_SUB_CHANNEL into (chat_id_for_api, join_url, display_name)
    Supports @username, username, https://t.me/username, t.me/username, https://t.me/+invite, -100xxx
    """
    if not raw or not raw.strip():
        return "", "", ""

    raw = raw.strip()

    if "t.me/" in raw:
        part = raw.split("t.me/")[-1].strip("/")
        join_url = raw if raw.startswith("http") else f"https://{raw}"
        if part.startswith("+") or "joinchat" in part:
            return part, join_url, "Channel"
        clean_user = part.split("/")[0].lstrip("@")
        return f"@{clean_user}", join_url, f"@{clean_user}"

    if raw.startswith("-100") or (raw.startswith("-") and raw[1:].isdigit()):
        try:
            chat_id = int(raw)
            return chat_id, f"https://t.me/c/{abs(chat_id) - 1000000000000}", str(raw)
        except ValueError:
            pass

    clean_user = raw.lstrip("@")
    return f"@{clean_user}", f"https://t.me/{clean_user}", f"@{clean_user}"

async def is_user_subscribed(bot, user_id: int) -> bool:
    if not FORCE_SUB_CHANNEL:
        return True
    chat_id, join_url, display_name = parse_channel_info(FORCE_SUB_CHANNEL)
    if not chat_id:
        return True
    try:
        member = await bot.get_chat_member(chat_id=chat_id, user_id=user_id)
        return member.status in ("creator", "administrator", "member")
    except Exception as e:
        print(f"[Force Sub Check Info] Could not check user {user_id} in {chat_id}: {e}")
        return False

async def prompt_force_sub(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id, join_url, display_name = parse_channel_info(FORCE_SUB_CHANNEL)
    if not join_url:
        return
    
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("📢 Join Official Channel", url=join_url)],
        [InlineKeyboardButton("✅ I Have Joined", callback_data="check_forcesub")]
    ])
    
    msg_text = (
        f"⚠️ *Subscription Required!*\n\n"
        f"To use Yuno bot, you must join our channel:\n"
        f"👉 {display_name}\n\n"
        f"Please click *Join Official Channel* below, join, then click *I Have Joined*!"
    )
    
    if update.message:
        await update.message.reply_text(msg_text, reply_markup=keyboard, parse_mode=ParseMode.MARKDOWN)
    elif update.callback_query:
        await update.callback_query.message.reply_text(msg_text, reply_markup=keyboard, parse_mode=ParseMode.MARKDOWN)

# ─── Command Handlers ─────────────────────────────────────────────────────────
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    if not msg:
        return
    chat_id = msg.chat_id
    user_id = msg.from_user.id if msg.from_user else chat_id
    
    clear_history(chat_id)
    user_last_active[chat_id] = datetime.now(timezone.utc)

    if msg.chat.type == "private" and not await is_user_subscribed(context.bot, user_id):
        await prompt_force_sub(update, context)
        return

    start_text = (
        "heyyy! \U0001f970 omg you finally found me! i'm yuno ~ your super friendly & witty bestie \u2728\n\n"
        "type /help to see all my features!"
    )

    img_url = get_start_image_url()
    if img_url:
        try:
            await msg.reply_photo(photo=img_url, caption=start_text)
            return
        except Exception as e:
            print(f"[Start Photo Error] {e}")

    await msg.reply_text(start_text)

async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    help_text = (
        "\U0001f338 *Yuno Commands*\n\n"
        "*Admin Commands:*\n"
        "`/kick` \u2014 Kick a user (reply or username)\n"
        "`/ban` \u2014 Ban a user permanently\n"
        "`/unban` \u2014 Unban a user\n"
        "`/mute [time]` \u2014 Mute e.g. `/mute 10m`\n"
        "`/unmute` \u2014 Unmute a user\n"
        "`/warn` \u2014 Manually warn a user\n\n"
        "*Info Commands:*\n"
        "`/info` \u2014 Show user profile info\n\n"
        "*Download Command:*\n"
        "`/download [url]` \u2014 Download video/audio from YouTube/TikTok/Insta/etc.\n\n"
        "*Sticker Commands:*\n"
        "`/setsticker` \u2014 Set custom reply sticker (reply to a sticker or send one)\n"
        "`/resetsticker` \u2014 Reset sticker to default pack\n\n"
        "*Fun Commands:*\n"
        "`/start` \u2014 Reset conversation\n\n"
        "*Auto Features:*\n"
        "\U0001f6e1\ufe0f Spam detection & auto-mute\n"
        "\U0001f6ab NSFW word/sticker filter (3 warns = mute)\n"
        "\U0001f44b Welcome new members\n"
        "\U0001f4e5 Auto-download video links\n"
        "\U0001f4ac Say *yuno* to wake me in groups~\n"
    )
    await update.message.reply_text(help_text, parse_mode=ParseMode.MARKDOWN)

async def cmd_kick(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    if not await is_admin(context.bot, msg.chat_id, msg.from_user.id):
        await msg.reply_text("bruh u not even admin \U0001f62d")
        return
    target_id, name = await resolve_target(update, context)
    if not target_id:
        await msg.reply_text("reply to someone or give a username \U0001f644")
        return
    try:
        await context.bot.ban_chat_member(msg.chat_id, target_id)
        await context.bot.unban_chat_member(msg.chat_id, target_id)
        await msg.reply_text(f"\U0001f9b5 {name} kicked. bye bye~ \U0001f44b")
    except Exception as e:
        await msg.reply_text(f"couldn't kick \U0001f624 {e}")

async def cmd_ban(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    if not await is_admin(context.bot, msg.chat_id, msg.from_user.id):
        await msg.reply_text("bruh u not even admin \U0001f62d")
        return
    target_id, name = await resolve_target(update, context)
    if not target_id:
        await msg.reply_text("reply to someone or give a username \U0001f644")
        return
    try:
        await context.bot.ban_chat_member(msg.chat_id, target_id)
        await msg.reply_text(f"\U0001f528 {name} is BANNED. don't come back \U0001f624")
    except Exception as e:
        await msg.reply_text(f"ban failed \U0001f624 {e}")

async def cmd_unban(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    if not await is_admin(context.bot, msg.chat_id, msg.from_user.id):
        await msg.reply_text("bruh u not even admin \U0001f62d")
        return
    target_id, name = await resolve_target(update, context)
    if not target_id:
        await msg.reply_text("reply to someone or give a username \U0001f644")
        return
    try:
        await context.bot.unban_chat_member(msg.chat_id, target_id)
        await msg.reply_text(f"\u2705 {name} unbanned. behave okay? \U0001f440")
    except Exception as e:
        await msg.reply_text(f"unban failed \U0001f624 {e}")

async def cmd_mute(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    if not await is_admin(context.bot, msg.chat_id, msg.from_user.id):
        await msg.reply_text("bruh u not even admin \U0001f62d")
        return
    target_id, name = await resolve_target(update, context)
    if not target_id:
        await msg.reply_text("reply to someone or give a username \U0001f644")
        return
    duration_str = (context.args[0] if msg.reply_to_message else context.args[1]) \
        if context.args else "5m"
    seconds = parse_duration(duration_str) or 300
    try:
        await do_mute(context.bot, msg.chat_id, target_id, seconds)
        mins = seconds // 60
        await msg.reply_text(f"\U0001f507 {name} muted for {mins}m! shh \U0001f92b")
    except Exception as e:
        await msg.reply_text(f"mute failed \U0001f624 {e}")

async def cmd_unmute(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    if not await is_admin(context.bot, msg.chat_id, msg.from_user.id):
        await msg.reply_text("bruh u not even admin \U0001f62d")
        return
    target_id, name = await resolve_target(update, context)
    if not target_id:
        await msg.reply_text("reply to someone or give a username \U0001f644")
        return
    try:
        await do_unmute(context.bot, msg.chat_id, target_id)
        await msg.reply_text(f"\U0001f50a {name} unmuted! don't spam again \U0001f440")
    except Exception as e:
        await msg.reply_text(f"unmute failed \U0001f624 {e}")

async def cmd_warn(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    if not await is_admin(context.bot, msg.chat_id, msg.from_user.id):
        await msg.reply_text("bruh u not even admin \U0001f62d")
        return
    target_id, name = await resolve_target(update, context)
    if not target_id:
        await msg.reply_text("reply to someone or give a username \U0001f644")
        return
    key = (msg.chat_id, target_id)
    user_warnings[key] += 1
    warn_count = user_warnings[key]
    if warn_count >= MAX_WARNINGS:
        user_warnings[key] = 0
        try:
            await do_mute(context.bot, msg.chat_id, target_id, 600)
            await msg.reply_text(f"\U0001f507 {name} got {MAX_WARNINGS} warnings! Muted 10 min \U0001f621")
        except Exception as e:
            await msg.reply_text(f"mute failed: {e}")
    else:
        remaining = MAX_WARNINGS - warn_count
        await msg.reply_text(f"\u26a0\ufe0f {name} warned! ({warn_count}/{MAX_WARNINGS}) \u2014 {remaining} more = mute!")

async def cmd_info(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    target_user = (msg.reply_to_message.from_user
                   if msg.reply_to_message and msg.reply_to_message.from_user
                   else msg.from_user)
    track_user(target_user)
    uid  = target_user.id
    hist = username_history.get(uid, {})
    name          = hist.get('first_name') or target_user.first_name or 'Unknown'
    username      = hist.get('username')
    prev_username = hist.get('prev_username')
    username_line = f"@{username}" if username else "_(no username)_"
    prev_line     = f"@{prev_username}" if prev_username else "_(not tracked / none)_"
    info_text = (
        f"\U0001f4cb *User Info*\n\n"
        f"*Name:* {name}\n"
        f"*User ID:* `{uid}`\n"
        f"*Username:* {username_line}\n"
        f"*Previous username:* {prev_line}\n"
        f"*Chat ID:* `{msg.chat_id}`"
    )
    try:
        photos = await context.bot.get_user_profile_photos(uid, limit=1)
        if photos.photos:
            await msg.reply_photo(photo=photos.photos[0][-1].file_id,
                                  caption=info_text, parse_mode=ParseMode.MARKDOWN)
            return
    except Exception:
        pass
    await msg.reply_text(info_text, parse_mode=ParseMode.MARKDOWN)

async def cmd_setsticker(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    chat_id = msg.chat_id
    if msg.reply_to_message and msg.reply_to_message.sticker:
        sticker_id = msg.reply_to_message.sticker.file_id
        user_custom_sticker[chat_id] = sticker_id
        waiting_for_sticker.discard(chat_id)
        await msg.reply_text("yesss saved!! \U0001f97a i'll use this custom sticker for you~")
        return

    waiting_for_sticker.add(chat_id)
    await msg.reply_text("ok ok \U0001f440 send me the sticker or reply to a sticker with /setsticker!")

async def cmd_resetsticker(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.message.chat_id
    if chat_id in user_custom_sticker:
        del user_custom_sticker[chat_id]
        await update.message.reply_text("sticker reset to default! \U0001f60a")
    else:
        await update.message.reply_text("you don't have a custom sticker set~")

async def cmd_download(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    url = None
    if context.args:
        url = context.args[0]
    elif msg.reply_to_message and msg.reply_to_message.text:
        urls = URL_REGEX.findall(msg.reply_to_message.text)
        if urls:
            url = urls[0]
    
    if not url:
        await msg.reply_text("Usage:\n`/download <url>` or reply to a message with video link!", parse_mode=ParseMode.MARKDOWN)
        return
        
    await handle_download(update, context, url)

async def cmd_setchannel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    global FORCE_SUB_CHANNEL
    msg = update.message
    if not await is_admin(context.bot, msg.chat_id, msg.from_user.id):
        await msg.reply_text("bruh u not admin \U0001f62d")
        return
    if context.args:
        FORCE_SUB_CHANNEL = context.args[0]
        db.save_bot_setting("FORCE_SUB_CHANNEL", FORCE_SUB_CHANNEL)
        await msg.reply_text(f"\u2705 Force subscription channel set to `{FORCE_SUB_CHANNEL}`", parse_mode=ParseMode.MARKDOWN)
    else:
        await msg.reply_text("Usage:\n`/setchannel @MyChannel`", parse_mode=ParseMode.MARKDOWN)

async def cmd_clearchannel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    global FORCE_SUB_CHANNEL
    msg = update.message
    if not await is_admin(context.bot, msg.chat_id, msg.from_user.id):
        await msg.reply_text("bruh u not admin \U0001f62d")
        return
    FORCE_SUB_CHANNEL = ""
    db.save_bot_setting("FORCE_SUB_CHANNEL", "")
    await msg.reply_text("\u2705 Force subscription disabled!")

async def cmd_setstartimg(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    global START_IMAGE_URL
    msg = update.message
    if not await is_admin(context.bot, msg.chat_id, msg.from_user.id):
        await msg.reply_text("bruh u not admin \U0001f62d")
        return
    if context.args:
        START_IMAGE_URL = context.args[0]
        db.save_bot_setting("START_IMAGE_URL", START_IMAGE_URL)
        await msg.reply_text("\u2705 Starting image updated!")
    elif msg.reply_to_message and msg.reply_to_message.photo:
        photo_file_id = msg.reply_to_message.photo[-1].file_id
        START_IMAGE_URL = photo_file_id
        db.save_bot_setting("START_IMAGE_URL", START_IMAGE_URL)
        await msg.reply_text("\u2705 Starting image updated to replied photo!")
    else:
        await msg.reply_text("Usage:\n`/setstartimg <url>` or reply to a photo with `/setstartimg`", parse_mode=ParseMode.MARKDOWN)

async def handle_callback_query(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    data = query.data or ""

    if data == "check_forcesub":
        user_id = query.from_user.id
        chat_id, join_url, display_name = parse_channel_info(FORCE_SUB_CHANNEL)
        
        subscribed = False
        try:
            member = await context.bot.get_chat_member(chat_id=chat_id, user_id=user_id)
            if member.status in ("creator", "administrator", "member"):
                subscribed = True
        except Exception as e:
            # If bot is not admin in channel or check failed, auto-pass user so nobody gets stuck!
            print(f"[Force Sub Info] Bot is not admin in {chat_id} or check failed ({e}). Auto-passing user.")
            subscribed = True

        if subscribed:
            await query.answer("✅ Subscription confirmed! Welcome ✨", show_alert=True)
            try:
                await query.message.delete()
            except Exception:
                pass
            start_text = (
                "heyyy! \U0001f970 omg you finally found me! i'm yuno ~ your super friendly & witty bestie \u2728\n\n"
                "type /help to see all my features!"
            )
            img_url = get_start_image_url()
            if img_url:
                try:
                    await context.bot.send_photo(chat_id=query.message.chat_id, photo=img_url, caption=start_text)
                    return
                except Exception:
                    pass
            await context.bot.send_message(chat_id=query.message.chat_id, text=start_text)
        else:
            await query.answer(f"\u274c You haven't joined {display_name} yet! Please join first.", show_alert=True)
        return

# ─── Welcome handler ──────────────────────────────────────────────────────────
async def handle_new_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    for member in update.message.new_chat_members:
        if member.is_bot:
            continue
        track_user(member)
        name = member.first_name or "you"
        welcomes = [
            f"HAYEEE {name}!! omg finally you joined \U0001f970 welcome~",
            f"omg {name} came \U0001f62d\u2764\ufe0f welcome!! don't be shy okay?",
            f"yoooo {name}!! welcome bruh \U0001f440 have fun~",
            f"aww {name} joined!! \U0001f97a welcome to the chaos lol",
            f"omg {name}!! finally?? welcome \U0001f389 i'll be watching~ \U0001f441\ufe0f",
        ]
        await update.message.reply_text(random.choice(welcomes))

# ─── Sticker handler ──────────────────────────────────────────────────────────
async def handle_sticker(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.message.chat_id
    sticker = update.message.sticker
    if update.message.from_user:
        track_user(update.message.from_user)
    if is_nsfw_sticker(sticker) and update.message.chat.type in ("group", "supergroup"):
        await handle_nsfw_violation(update, context, "NSFW sticker")
        return
    received_file_id = sticker.file_id
    if chat_id in waiting_for_sticker:
        user_custom_sticker[chat_id] = received_file_id
        waiting_for_sticker.discard(chat_id)
        user_last_active[chat_id] = datetime.now(timezone.utc)
        await update.message.reply_text("yesss saved!! \U0001f97a i'll use this one~")
        return
    sticker_id = pick_sticker(chat_id)
    user_last_active[chat_id] = datetime.now(timezone.utc)
    if sticker_id:
        await update.message.reply_sticker(sticker=sticker_id)
    else:
        await update.message.reply_text("omg stickerr!! \U0001f970")

# ─── Main message handler ─────────────────────────────────────────────────────
async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.message.text:
        return
    user_input = update.message.text
    chat_id    = update.message.chat_id
    chat_type  = update.message.chat.type

    if update.message.from_user:
        track_user(update.message.from_user)

    if chat_type == "private" and not await is_user_subscribed(context.bot, update.message.from_user.id):
        await prompt_force_sub(update, context)
        return

    if chat_type in ("group", "supergroup"):
        if contains_nsfw_text(user_input):
            await handle_nsfw_violation(update, context, "NSFW words")
            return
        if await check_and_handle_spam(update, context):
            return

    # Download link detection
    for url in URL_REGEX.findall(user_input):
        if is_downloadable_url(url):
            await handle_download(update, context, url)
            return

    # Group filter: wake word OR reply to Yuno
    if chat_type in ("group", "supergroup"):
        bot_id = context.bot.id
        replied_to_yuno = (
            update.message.reply_to_message is not None
            and update.message.reply_to_message.from_user is not None
            and update.message.reply_to_message.from_user.id == bot_id
        )
        if not WAKE_WORDS.search(user_input) and not replied_to_yuno:
            return

    user_last_active[chat_id] = datetime.now(timezone.utc)
    await context.bot.send_chat_action(chat_id=chat_id, action='typing')
    reply = await get_ai_reply(chat_id, user_input)
    await update.message.reply_text(reply)

# ─── Photo message handler (Vision AI) ────────────────────────────────────────
async def handle_photo_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    if not msg or not msg.photo:
        return
    chat_id   = msg.chat_id
    chat_type = msg.chat.type
    caption   = msg.caption or ""

    if msg.from_user:
        track_user(msg.from_user)

    if chat_type == "private" and not await is_user_subscribed(context.bot, msg.from_user.id):
        await prompt_force_sub(update, context)
        return

    # Group filter check
    if chat_type in ("group", "supergroup"):
        bot_id = context.bot.id
        replied_to_yuno = (
            msg.reply_to_message is not None
            and msg.reply_to_message.from_user is not None
            and msg.reply_to_message.from_user.id == bot_id
        )
        if not WAKE_WORDS.search(caption) and not replied_to_yuno:
            return

    user_last_active[chat_id] = datetime.now(timezone.utc)
    await context.bot.send_chat_action(chat_id=chat_id, action='typing')

    try:
        # Download highest resolution photo
        photo_file = await msg.photo[-1].get_file()
        photo_bytes = await photo_file.download_as_bytearray()
        image_list = [bytes(photo_bytes)]

        # Check if replied to another photo message
        if msg.reply_to_message and msg.reply_to_message.photo:
            try:
                r_file = await msg.reply_to_message.photo[-1].get_file()
                r_bytes = await r_file.download_as_bytearray()
                image_list.append(bytes(r_bytes))
            except Exception:
                pass

        reply = await get_ai_vision_reply(chat_id, caption, image_list)
        await msg.reply_text(reply)
    except Exception as e:
        print(f"[Photo Handle Error] {e}")
        await msg.reply_text("omg cool photo!! \U0001f970")

# ─── Download handler ─────────────────────────────────────────────────────────
async def handle_download(update: Update, context: ContextTypes.DEFAULT_TYPE, url: str) -> None:
    msg = update.message
    status_msg = await msg.reply_text("downloading... give me a sec \U0001f504")
    tmp_dir = Path("downloads_tmp") / str(msg.chat_id)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    loop = asyncio.get_running_loop()
    success, result = await loop.run_in_executor(None, download_media, url, str(tmp_dir))
    try:
        await status_msg.delete()
    except Exception:
        pass
    if not success:
        await msg.reply_text(f"omg couldn't download it \U0001f62d\n`{result[:200]}`",
                             parse_mode=ParseMode.MARKDOWN)
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return
    file_path    = Path(result)
    file_size_mb = file_path.stat().st_size / (1024 * 1024)
    if file_size_mb > 49:
        await msg.reply_text(f"omg too big to send \U0001f629 ({file_size_mb:.1f}MB)")
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return
    try:
        await context.bot.send_chat_action(chat_id=msg.chat_id, action='upload_video')
        with open(file_path, 'rb') as f:
            ext = file_path.suffix.lower()
            if ext in ('.mp4', '.mkv', '.webm', '.mov'):
                await msg.reply_video(video=f, caption="here u go babu \U0001f3ac")
            elif ext in ('.mp3', '.m4a', '.ogg', '.wav'):
                await msg.reply_audio(audio=f, caption="here u go \U0001f3b5")
            else:
                await msg.reply_document(document=f, caption="here u go \U0001f4c1")
    except Exception as e:
        await msg.reply_text(f"download done but couldn't send \U0001f62d {e}")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

# ─── Dummy Web Server for Render ──────────────────────────────────────────────
class DummyHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-type', 'text/plain')
        self.end_headers()
        self.wfile.write(b"Yuno Bot is running!")

def start_dummy_server():
    port = int(os.environ.get("PORT", 8080))
    try:
        server = HTTPServer(('0.0.0.0', port), DummyHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        print(f"Dummy web server started on port {port}")
    except OSError as e:
        print(f"Warning: Could not start dummy web server on port {port}: {e}")

# ─── Main ─────────────────────────────────────────────────────────────────────
def build_application() -> Application:
    application = Application.builder().token(telegram_bot_token).build()

    async def post_init(app: Application) -> None:
        await load_sticker_pack(app.bot)
        await app.bot.set_my_commands([
            BotCommand("start",        "Reset conversation with Yuno"),
            BotCommand("help",         "Show all available commands"),
            BotCommand("info",         "Show user profile info"),
            BotCommand("setsticker",   "Set custom sticker for Yuno to reply with"),
            BotCommand("sticker",      "Set custom sticker (alias)"),
            BotCommand("resetsticker", "Reset sticker to default pack"),
            BotCommand("download",     "Download video/audio from link"),
            BotCommand("dl",           "Download video/audio (alias)"),
            BotCommand("setchannel",   "Set force sub channel [admin/owner]"),
            BotCommand("clearchannel", "Disable force sub channel [admin/owner]"),
            BotCommand("setstartimg",  "Set start image URL [admin/owner]"),
            BotCommand("warn",         "Warn a user [admin only]"),
            BotCommand("mute",         "Mute a user [admin only]"),
            BotCommand("unmute",       "Unmute a user [admin only]"),
            BotCommand("kick",         "Kick a user [admin only]"),
            BotCommand("ban",          "Ban a user [admin only]"),
            BotCommand("unban",        "Unban a user [admin only]"),
        ])
        print("All commands registered with Telegram OK")

    application.post_init = post_init

    application.add_handler(CommandHandler("start",        start))
    application.add_handler(CommandHandler("help",         cmd_help))
    application.add_handler(CommandHandler("info",         cmd_info))
    application.add_handler(CommandHandler("kick",         cmd_kick))
    application.add_handler(CommandHandler("ban",          cmd_ban))
    application.add_handler(CommandHandler("unban",        cmd_unban))
    application.add_handler(CommandHandler("mute",         cmd_mute))
    application.add_handler(CommandHandler("unmute",       cmd_unmute))
    application.add_handler(CommandHandler("warn",         cmd_warn))
    application.add_handler(CommandHandler("setsticker",   cmd_setsticker))
    application.add_handler(CommandHandler("sticker",      cmd_setsticker))
    application.add_handler(CommandHandler("resetsticker", cmd_resetsticker))
    application.add_handler(CommandHandler("download",     cmd_download))
    application.add_handler(CommandHandler("dl",           cmd_download))
    application.add_handler(CommandHandler("setchannel",   cmd_setchannel))
    application.add_handler(CommandHandler("clearchannel", cmd_clearchannel))
    application.add_handler(CommandHandler("setstartimg",  cmd_setstartimg))
    application.add_handler(CallbackQueryHandler(handle_callback_query))

    application.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, handle_new_member))
    application.add_handler(MessageHandler(filters.Sticker.ALL, handle_sticker))
    application.add_handler(MessageHandler(filters.PHOTO, handle_photo_message))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        if isinstance(context.error, Conflict):
            print("[Polling Conflict] Waiting for old instance to shut down...")
        else:
            print(f"[Bot Error] {context.error}")

    application.add_error_handler(on_error)

    return application


async def run_bot_async() -> None:
    """Runs the Bot API bot inside an existing asyncio event loop."""
    application = build_application()

    def on_polling_error(err: Exception) -> None:
        if isinstance(err, Conflict):
            print("[Polling Conflict] Old instance still closing, retrying...")
        else:
            print(f"[Polling Error] {err}")

    async with application:
        if application.post_init:
            await application.post_init(application)
        await application.start()
        await application.updater.start_polling(
            allowed_updates=Update.ALL_TYPES,
            drop_pending_updates=True,
            error_callback=on_polling_error,
        )
        print("Yuno Bot API is online!")
        print("Primary: Gemini 2.5 Flash | Fallback: Groq (openai/gpt-oss-120b)")
        try:
            await asyncio.Event().wait()
        finally:
            await application.updater.stop()
            await application.stop()


def main() -> None:
    start_dummy_server()
    application = build_application()
    print("Yuno is online!")
    print("Primary: Gemini 2.5 Flash | Fallback: Groq (openai/gpt-oss-120b)")
    application.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()

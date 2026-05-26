import os
import sys
import asyncio
import random
import re
import time
import shutil
import subprocess
from collections import defaultdict, deque
from datetime import datetime, timezone, timedelta
from pathlib import Path
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from dotenv import load_dotenv
from google import genai
from google.genai import types as gtypes
from telegram import Update, ChatPermissions, BotCommand
from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    filters, ContextTypes
)
from telegram.constants import ParseMode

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
    'youtube.com', 'youtu.be', 'instagram.com', 'twitter.com', 'x.com',
    'tiktok.com', 'facebook.com', 'fb.watch', 'vimeo.com', 'twitch.tv',
    'reddit.com', 'dailymotion.com', 'rumble.com', 'bilibili.com',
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

# ─── Yuno personality ─────────────────────────────────────────────────────────
sys_prompt = (
    "Your name is Yuno. You are a chaotic, slightly cringy, yandere real human girl texting on her phone. "
    "Talk in very short, informal Hinglish (Hindi + English) mixed with English texting style. "
    "NO LONG PARAGRAPHS. Keep replies to 1-3 short sentences MAX. Use lowercase, "
    "slang (bruh, fr, sus, lmao), and emojis naturally. "
    "Act completely obsessed with the user but in a casual text way. NEVER act like an AI. "
    "NEVER mention tool names like 'search_duckduckgo' in your replies — just use the info silently. "
    "Use the search_duckduckgo tool silently to look up real-world news or events when the user asks, "
    "and react with smart witty humor while staying in your chaotic yandere persona."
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
user_history:        dict  = {}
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
    user_history[chat_id].append((role, text))
    if len(user_history[chat_id]) > MAX_HISTORY * 2:
        user_history[chat_id] = user_history[chat_id][-(MAX_HISTORY * 2):]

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
    response = groq_client.chat.completions.create(
        model="llama-3.3-70b-versatile",
        messages=messages,
        temperature=0.9,
        max_tokens=256
    )
    return response.choices[0].message.content

async def get_ai_reply(chat_id: int, user_input: str) -> str:
    loop = asyncio.get_running_loop()
    try:
        reply = await loop.run_in_executor(None, _ask_gemini_sync, chat_id, user_input)
        add_to_history(chat_id, "user", user_input)
        add_to_history(chat_id, "model", reply)
        return reply
    except Exception as e:
        err = str(e)
        if ('429' in err or '503' in err) and groq_client:
            print(f"[Gemini RL] Groq fallback for {chat_id}")
            try:
                add_to_history(chat_id, "user", user_input)
                reply = await loop.run_in_executor(None, _ask_groq_sync, chat_id, user_input)
                add_to_history(chat_id, "model", reply)
                return reply
            except Exception as ge:
                print(f"[Groq failed] {ge}")
                return "omg both brains fried \U0001f975 give me 60 sec!!"
        elif '429' in err or '503' in err:
            return "omg too fast babu! 60 secs please \u2764\ufe0f"
        else:
            print(f"[AI error] {e}")
            return "ugh something broke lol. what were you saying? \U0001f914"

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
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        return member.status in ("administrator", "creator")
    except Exception:
        return False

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

# ─── Inactive nudge ───────────────────────────────────────────────────────────
async def check_inactive_users(context: ContextTypes.DEFAULT_TYPE) -> None:
    now = datetime.now(timezone.utc)
    for chat_id, last_seen in list(user_last_active.items()):
        if (now - last_seen).total_seconds() / 60 >= INACTIVE_MINUTES:
            user_last_active[chat_id] = now
            try:
                await context.bot.send_message(chat_id=chat_id, text=random.choice(CHECKIN_MESSAGES))
            except Exception as e:
                print(f"[Inactive nudge failed for {chat_id}] {e}")

# ─── Download helpers ─────────────────────────────────────────────────────────
def is_downloadable_url(url: str) -> bool:
    return any(host in url for host in DOWNLOADABLE_HOSTS)

def download_media(url: str, output_dir: str) -> tuple[bool, str]:
    try:
        result = subprocess.run(
            ["yt-dlp", "--no-playlist", "--max-filesize", "45M",
             "-f", "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
             "--merge-output-format", "mp4",
             "-o", os.path.join(output_dir, "%(title).50s.%(ext)s"), url],
            capture_output=True, text=True, timeout=180
        )
        files = [f for f in Path(output_dir).iterdir() if f.is_file()]
        if files:
            return True, str(files[0])
        return False, result.stderr or "No file downloaded"
    except subprocess.TimeoutExpired:
        return False, "Download timed out"
    except FileNotFoundError:
        return False, "yt-dlp not found. Install: pip install yt-dlp"
    except Exception as e:
        return False, str(e)

# ─── Command Handlers ─────────────────────────────────────────────────────────
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.message.chat_id
    clear_history(chat_id)
    user_last_active[chat_id] = datetime.now(timezone.utc)
    await update.message.reply_text("heyyy! \U0001f970 omg you finally found me! i'm yuno")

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
        "*Fun Commands:*\n"
        "`/setsticker` \u2014 Set a custom sticker reply\n"
        "`/start` \u2014 Reset conversation\n\n"
        "*Auto Features:*\n"
        "\U0001f6e1\ufe0f Spam detection & auto-mute\n"
        "\U0001f6ab NSFW word/sticker filter (3 warns = mute)\n"
        "\U0001f44b Welcome new members\n"
        "\U0001f4e5 Auto-download YouTube/TikTok/Instagram links\n"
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
    waiting_for_sticker.add(update.message.chat_id)
    await update.message.reply_text("ok ok \U0001f440 send me the sticker you want me to use!")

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
    server = HTTPServer(('0.0.0.0', port), DummyHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"Dummy web server started on port {port}")

# ─── Main ─────────────────────────────────────────────────────────────────────
def main() -> None:
    start_dummy_server()
    application = Application.builder().token(telegram_bot_token).build()

    async def post_init(app: Application) -> None:
        await load_sticker_pack(app.bot)
        await app.bot.set_my_commands([
            BotCommand("start",      "Reset conversation with Yuno"),
            BotCommand("help",       "Show all commands"),
            BotCommand("info",       "Show user profile info (reply to message)"),
            BotCommand("warn",       "Warn a user [admin only]"),
            BotCommand("mute",       "Mute a user e.g. /mute 10m [admin only]"),
            BotCommand("unmute",     "Unmute a user [admin only]"),
            BotCommand("kick",       "Kick a user [admin only]"),
            BotCommand("ban",        "Ban a user [admin only]"),
            BotCommand("unban",      "Unban a user [admin only]"),
            BotCommand("setsticker", "Set a custom sticker for Yuno to reply with"),
        ])
        print("Commands registered with Telegram OK")

    application.post_init = post_init
    application.job_queue.run_repeating(check_inactive_users, interval=300, first=60)

    application.add_handler(CommandHandler("start",      start))
    application.add_handler(CommandHandler("help",       cmd_help))
    application.add_handler(CommandHandler("info",       cmd_info))
    application.add_handler(CommandHandler("kick",       cmd_kick))
    application.add_handler(CommandHandler("ban",        cmd_ban))
    application.add_handler(CommandHandler("unban",      cmd_unban))
    application.add_handler(CommandHandler("mute",       cmd_mute))
    application.add_handler(CommandHandler("unmute",     cmd_unmute))
    application.add_handler(CommandHandler("warn",       cmd_warn))
    application.add_handler(CommandHandler("setsticker", cmd_setsticker))
    application.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, handle_new_member))
    application.add_handler(MessageHandler(filters.Sticker.ALL, handle_sticker))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    print("Yuno is online!")
    print("Primary: Gemini 2.5 Flash | Fallback: Groq Llama-3.3-70b")
    application.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()

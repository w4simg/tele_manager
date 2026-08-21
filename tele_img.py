import os
import json
import asyncio
import random
import io
import requests
from urllib.parse import quote
from concurrent.futures import ThreadPoolExecutor
try:
    from rembg import remove
    HAS_REMBG = True
except Exception as e:
    print(f"[Warning] rembg import failed: {e}")
    HAS_REMBG = False
    remove = None
from PIL import Image

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto
)
from telegram.ext import (
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    filters,
    ContextTypes
)

# =========================
# USER HISTORY
# =========================

HISTORY_FILE = "history.json"

def ensure_history_file():
    if not os.path.exists(HISTORY_FILE):
        with open(HISTORY_FILE, "w") as f:
            json.dump({}, f)

def save_history(user_id, prompt):
    ensure_history_file()
    try:
        with open(HISTORY_FILE, "r") as f:
            data = json.load(f)
    except Exception:
        data = {}

    user_id = str(user_id)
    if user_id not in data:
        data[user_id] = []

    data[user_id].append(prompt)

    try:
        with open(HISTORY_FILE, "w") as f:
            json.dump(data, f, indent=4)
    except Exception as e:
        print(f"[History Save Error] {e}")

# =========================
# FETCH IMAGE BYTES
# =========================

def fetch_single_image(final_prompt: str, seed: int) -> io.BytesIO | None:
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    }
    url = f"https://image.pollinations.ai/prompt/{quote(final_prompt)}?nologo=true&seed={seed}"
    try:
        resp = requests.get(url, headers=headers, timeout=25)
        if resp.status_code == 200 and len(resp.content) > 1000:
            bio = io.BytesIO(resp.content)
            bio.name = f"image_{seed}.jpg"
            return bio
    except Exception as e:
        print(f"[Pollinations fetch error] {e}")

    # Fallback to turbo model
    try:
        url = f"https://image.pollinations.ai/prompt/{quote(final_prompt)}?model=turbo&nologo=true&seed={seed}"
        resp = requests.get(url, headers=headers, timeout=25)
        if resp.status_code == 200 and len(resp.content) > 1000:
            bio = io.BytesIO(resp.content)
            bio.name = f"image_{seed}.jpg"
            return bio
    except Exception as e:
        print(f"[Pollinations turbo fetch error] {e}")

    return None

def fetch_multiple_images_sync(prompt: str, style: str = "", count: int = 2) -> list[io.BytesIO]:
    """Fetches multiple image byte streams in parallel using ThreadPoolExecutor."""
    final_prompt = f"{style} {prompt}".strip()
    seeds = [random.randint(1, 1000000) for _ in range(count)]
    
    results = []
    with ThreadPoolExecutor(max_workers=count) as executor:
        futures = [executor.submit(fetch_single_image, final_prompt, seed) for seed in seeds]
        for f in futures:
            img = f.result()
            if img:
                results.append(img)
    return results

# =========================
# MULTI-IMAGE GENERATOR
# =========================

def parse_prompt_and_count(args: list[str]) -> tuple[str, int]:
    """Extracts optional count (e.g. '/imagine 4 cute cats' -> prompt='cute cats', count=4)"""
    if not args:
        return "", 2
    
    first = args[0]
    if first.isdigit() and 1 <= int(first) <= 4 and len(args) > 1:
        return " ".join(args[1:]), int(first)
    
    return " ".join(args), 2

async def generate_images(update: Update, prompt: str, style: str = "", count: int = 2, status_message = None):
    loop = asyncio.get_running_loop()
    images = await loop.run_in_executor(None, fetch_multiple_images_sync, prompt, style, count)

    if status_message:
        try:
            await status_message.delete()
        except Exception:
            pass

    if not images:
        await update.message.reply_text("❌ Failed to generate images. Please try again in a moment!")
        return

    keyboard = [
        [
            InlineKeyboardButton("🔄 Variation", callback_data=f"variate|{prompt[:50]}"),
            InlineKeyboardButton("✨ HD", callback_data=f"hd|{prompt[:50]}")
        ]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)

    try:
        if len(images) > 1:
            media_group = [
                InputMediaPhoto(
                    media=images[i],
                    caption=f"✨ *Prompt:* {prompt} (Image {i+1}/{len(images)})" if i == 0 else "",
                    parse_mode="Markdown"
                )
                for i in range(len(images))
            ]
            await update.message.reply_media_group(media=media_group)
            await update.message.reply_text(f"✨ Generated {len(images)} images for: *{prompt}*", parse_mode="Markdown", reply_markup=reply_markup)
        else:
            await update.message.reply_photo(
                photo=images[0],
                caption=f"✨ *Prompt:* {prompt}",
                parse_mode="Markdown",
                reply_markup=reply_markup
            )
    except Exception as e:
        print(f"[Reply Photo / Media Group Error] {e}")
        await update.message.reply_text("❌ Failed to send generated images.")

# =========================
# COMMANDS
# =========================

async def imagine(update: Update, context: ContextTypes.DEFAULT_TYPE):
    prompt, count = parse_prompt_and_count(context.args)
    if not prompt:
        await update.message.reply_text("Usage:\n`/imagine a cyberpunk cat` or `/imagine 4 cyberpunk cat` (1-4 images)", parse_mode="Markdown")
        return
    msg = await update.message.reply_text(f"🎨 Generating {count} images... please wait ⏳")
    save_history(update.effective_user.id, prompt)
    await generate_images(update, prompt, style="", count=count, status_message=msg)

async def anime(update: Update, context: ContextTypes.DEFAULT_TYPE):
    prompt, count = parse_prompt_and_count(context.args)
    if not prompt:
        await update.message.reply_text("Usage:\n`/anime cute anime girl in rain` or `/anime 3 cute girl`", parse_mode="Markdown")
        return
    msg = await update.message.reply_text(f"🎨 Starting anime generation ({count} images)... ⏳")
    save_history(update.effective_user.id, prompt)
    style = "anime style, masterpiece, best quality, ultra detailed, "
    await generate_images(update, prompt, style=style, count=count, status_message=msg)

async def realistic(update: Update, context: ContextTypes.DEFAULT_TYPE):
    prompt, count = parse_prompt_and_count(context.args)
    if not prompt:
        await update.message.reply_text("Usage:\n`/realistic portrait of a warrior`", parse_mode="Markdown")
        return
    msg = await update.message.reply_text(f"📸 Starting realistic generation ({count} images)... ⏳")
    save_history(update.effective_user.id, prompt)
    style = "ultra realistic photorealistic 8k, cinematic lighting, detailed, "
    await generate_images(update, prompt, style=style, count=count, status_message=msg)

async def logo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    prompt, count = parse_prompt_and_count(context.args)
    if not prompt:
        await update.message.reply_text("Usage:\n`/logo futuristic tech startup`", parse_mode="Markdown")
        return
    msg = await update.message.reply_text(f"🧠 Designing logo ({count} options)... ⏳")
    save_history(update.effective_user.id, prompt)
    style = "minimal logo design, vector logo, clean background, icon format, "
    await generate_images(update, prompt, style=style, count=count, status_message=msg)

async def hd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    prompt, count = parse_prompt_and_count(context.args)
    if not prompt:
        await update.message.reply_text("Usage:\n`/hd beautiful mountain landscape`", parse_mode="Markdown")
        return
    msg = await update.message.reply_text(f"✨ Starting HD generation ({count} images)... ⏳")
    save_history(update.effective_user.id, prompt)
    style = "8k ultra HD, masterpiece, ultra detailed, sharp focus, high contrast, "
    await generate_images(update, prompt, style=style, count=count, status_message=msg)

async def variate(update: Update, context: ContextTypes.DEFAULT_TYPE):
    prompt, count = parse_prompt_and_count(context.args)
    if not prompt:
        await update.message.reply_text("Usage:\n`/variate golden dragon flying`", parse_mode="Markdown")
        return
    msg = await update.message.reply_text(f"🔄 Preparing variations ({count} images)... ⏳")
    save_history(update.effective_user.id, prompt)
    style = "different angle, variation, alternate version, "
    await generate_images(update, prompt, style=style, count=count, status_message=msg)

# =========================
# INLINE BUTTONS
# =========================

async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    parts = query.data.split("|", 1)
    if len(parts) < 2:
        return
    action, prompt = parts[0], parts[1]

    loop = asyncio.get_running_loop()

    if action == "hd":
        status_msg = await query.message.reply_text("✨ Generating 2 HD images... please wait ⏳")
        style = "8k ultra HD, masterpiece, ultra detailed, sharp focus, "
        images = await loop.run_in_executor(None, fetch_multiple_images_sync, prompt, style, 2)
        try:
            await status_msg.delete()
        except Exception:
            pass
        if images:
            media_group = [InputMediaPhoto(media=img) for img in images]
            await query.message.reply_media_group(media=media_group)
        else:
            await query.message.reply_text("❌ Failed to generate HD images.")

    elif action == "variate":
        status_msg = await query.message.reply_text("🔄 Creating 2 variations... please wait ⏳")
        style = "alternate style, different view, variation, "
        images = await loop.run_in_executor(None, fetch_multiple_images_sync, prompt, style, 2)
        try:
            await status_msg.delete()
        except Exception:
            pass
        if images:
            media_group = [InputMediaPhoto(media=img) for img in images]
            await query.message.reply_media_group(media=media_group)
        else:
            await query.message.reply_text("❌ Failed to generate variations.")

# =========================
# REMOVE BACKGROUND
# =========================

async def removebg(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    photo = msg.photo if msg else None
    
    if not photo and msg and msg.reply_to_message and msg.reply_to_message.photo:
        photo = msg.reply_to_message.photo

    if not photo:
        await msg.reply_text("Send an image with caption `/removebg` or reply to an image with `/removebg`!", parse_mode="Markdown")
        return

    if not HAS_REMBG or remove is None:
        await msg.reply_text("❌ Background removal is currently disabled on this server setup.")
        return

    file = await photo[-1].get_file()

    input_path = f"tmp_in_{msg.chat_id}.png"
    output_path = f"tmp_out_{msg.chat_id}.png"

    try:
        await file.download_to_drive(input_path)
        status_msg = await msg.reply_text("⏳ Removing background...")

        with open(input_path, 'rb') as i:
            input_data = i.read()

        loop = asyncio.get_running_loop()
        output_data = await loop.run_in_executor(None, remove, input_data)

        with open(output_path, 'wb') as o:
            o.write(output_data)

        try:
            await status_msg.delete()
        except Exception:
            pass

        with open(output_path, 'rb') as doc:
            await msg.reply_document(document=doc, filename="no_bg.png", caption="✨ Background removed!")
    except Exception as e:
        print(f"[RemoveBG Error] {e}")
        await msg.reply_text(f"❌ Could not remove background: {e}")
    finally:
        if os.path.exists(input_path):
            os.remove(input_path)
        if os.path.exists(output_path):
            os.remove(output_path)

# =========================
# HISTORY
# =========================

async def history(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = str(update.effective_user.id)
    ensure_history_file()

    try:
        with open(HISTORY_FILE, "r") as f:
            data = json.load(f)
    except Exception:
        data = {}

    if user_id not in data or not data[user_id]:
        await update.message.reply_text("No image prompt history found!")
        return

    prompts = data[user_id][-10:]
    text = "🕘 *Your Recent Prompts:*\n\n"
    for p in prompts:
        text += f"• `{p}`\n"

    await update.message.reply_text(text, parse_mode="Markdown")

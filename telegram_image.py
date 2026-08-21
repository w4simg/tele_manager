from telegram import Update
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    ContextTypes
)

from urllib.parse import quote

BOT_TOKEN = "7108860710:AAFvspx1jB3umAzcS0eYDRi9DNnJhhccnKM"


# Start command
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):

    text = """
🎨 Free AI Image Bot

Commands:

/imagine your prompt

Example:
/imagine cyberpunk cat
"""

    await update.message.reply_text(text)


# Image generation
async def imagine(update: Update, context: ContextTypes.DEFAULT_TYPE):

    prompt = " ".join(context.args)

    if not prompt:
        await update.message.reply_text(
            "❌ Give a prompt.\n\nExample:\n/imagine anime girl"
        )
        return

    await update.message.reply_text(
        "🎨 Generating image..."
    )

    image_url = (
        f"https://image.pollinations.ai/prompt/{quote(prompt)}"
    )

    await update.message.reply_photo(
        photo=image_url,
        caption=f"✨ Prompt: {prompt}"
    )


# Create app
app = ApplicationBuilder().token(BOT_TOKEN).build()

# Commands
app.add_handler(CommandHandler("start", start))
app.add_handler(CommandHandler("imagine", imagine))

print("✅ Bot Running...")

# Run bot
app.run_polling()
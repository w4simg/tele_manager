<div align="center">

![Yuno AI Userbot Banner](assets/banner.jpg)

# 🌸 Yuno — Multi-Account AI DM Userbot

**An obsessively loyal, yandere-styled Telethon userbot that guards your Telegram DMs while you're away.**  
Powered by **Groq AI**, **Telethon**, and **config-only MongoDB persistence** — built to run multiple Telegram accounts concurrently inside a single Render Free Tier Docker container.

</div>

---

## ✨ Features

* **Multi-Account in One Container:** Run one or multiple Telegram accounts simultaneously via `TELEGRAM_STRING_SESSION` / `TELEGRAM_STRING_SESSIONS`, each with isolated settings, RAM history, and sticker packs.
* **Dynamic Master Persona:** Automatically uses each account's Telegram display name (`first_name`) as her Master.
* **DM-Only Guard:** Ignores all groups and broadcast channels—only handles Private DMs and Saved Messages.
* **Smart DM Flow (Warn → AI Chat → Silence → Auto-Block):**
  1. **1st DM:** Sends your customizable yandere warning message with `START_IMAGE_URL` as the banner.
  2. **Next `N` DMs (default `5`):** Chats in character about why Master is away.
  3. **After `N` replies:** Goes silent; if the user keeps spamming, automatically blocks them and notifies your **Saved Messages**.
  4. **Manual Reply Reset:** Whenever you reply manually in that DM, the user's counter resets automatically.
* **Urgent & Rude Detection:**
  * **Urgent DMs:** Sends an instant `🚨 Urgent DM` alert to your **Saved Messages**.
  * **Rude Users:** Automatically blocks non-whitelisted users after **3 rude/abusive messages** and notifies **Saved Messages**.
* **Groq AI + Voice + Search:**
  * Multi-model Groq fallback (`openai/gpt-oss-120b` → `qwen/qwen3.8-27b` → `openai/gpt-oss-20b`).
  * Voice note transcription via `whisper-large-v3-turbo`.
  * Live DuckDuckGo web search for current queries and `.ask`.
* **Config-Only MongoDB + RAM LRU Cache:**
  * Zero chat messages are stored in MongoDB (histories stay in a capped RAM LRU cache of `60` chats per account).
  * MongoDB stores only lightweight per-account config (`config_<user_id>`).
* **Personal-Use Bot API Notice (Optional):**
  * If `TELEGRAM_BOT_TOKEN` is set, anyone messaging your Bot API bot receives a *"private, personal use only"* notice with an inline **Contact Admin** button (`https://t.me/<ADMIN_USERNAME>`).

---

## 🛠️ Commands

Send any command in a DM or **Saved Messages** (outgoing commands in DMs are auto-deleted and confirmations are sent to Saved Messages):

| Command | Description |
| :--- | :--- |
| `.stop` / `.start` | Pause or resume auto-reply in the current DM |
| `.stopall` / `.startall` | Pause or resume auto-reply across all DMs |
| `.whitelist` / `.unwhitelist` | Exempt a DM from warnings, limits, and auto-block |
| `.unblock` | Unblock the user in the current DM and reset their counter |
| `.recap` | Summarize the current DM's recent messages to Saved Messages |
| `.setwarn <text \| reset>` | Customize or reset the away warning message (supports `{owner}`) |
| `.warnon` / `.warnoff` | Enable or disable the away warning notice |
| `.setlimit <1-50>` | Set max AI replies after the warning (default `5`) |
| `.afk [reason]` / `.unafk` | Toggle AFK mode with an optional reason |
| `.persona <text \| reset>` | Customize or reset the AI personality |
| `.ask <query>` | Search the web via DuckDuckGo and reply with AI |
| `.tr [lang]` | Translate the replied message |
| `.setpack` | Reply to a sticker (or send one in Saved Messages) to learn its pack |
| `.save` | Save replied media to Saved Messages |
| `.info` / `.id` | Show user/chat ID and details |
| `.del` / `.clear` / `.status` / `.help` | Delete replied message, clear RAM history, view status, or list commands |

---

## ⚙️ Environment Variables

Create a `.env` file locally (or set these in **Render → Environment**):

| Variable | Required | Description |
| :--- | :---: | :--- |
| `TELEGRAM_API_ID` | Yes | From [my.telegram.org](https://my.telegram.org) |
| `TELEGRAM_API_HASH` | Yes | From [my.telegram.org](https://my.telegram.org) |
| `TELEGRAM_STRING_SESSION` | Yes | Telethon `StringSession` (supports comma-separated multiple sessions) |
| `TELEGRAM_STRING_SESSIONS` | No | Optional extra comma-separated `StringSession` list |
| `GROQ_API_KEY` | Yes | Groq API key from [console.groq.com](https://console.groq.com) |
| `MONGO_URI` | No | MongoDB Atlas URI (falls back to local JSON if omitted) |
| `MONGO_DB_NAME` | No | Database name (default: `yuno_bot`) |
| `START_IMAGE_URL` | No | Image URL(s) attached to the first DM warning |
| `TELEGRAM_BOT_TOKEN` | No | Optional Bot API token for the personal-use `/start` notice |
| `ADMIN_USERNAME` | No | Telegram username for the Contact Admin button (default: `w4simg`) |
| `PORT` | No | Health-check web server port (default: `8080`) |

---

## 🚀 Quick Start

### 1. Local Setup
```powershell
pip install -r requirements.txt

# Generate a StringSession for each Telegram account you want to connect
python ai_group_manager_bot.py --login

# Start the userbot
python ai_group_manager_bot.py
```

### 2. Deploy on Render (Docker)
1. Push this repository to GitHub.
2. Create a **New Web Service** on [Render](https://render.com) using the included `Dockerfile` (`CMD ["python", "ai_group_manager_bot.py"]`).
3. Add your environment variables in **Render → Environment**.
4. *(Free Tier tip)* Set up a free HTTP monitor (e.g., UptimeRobot) to ping `/` every 5–10 minutes so Render doesn't sleep after 15 minutes of inactivity.

---

<div align="center">

**Developed by Wasim and Tsukiziro**

### Contact Here

[![Instagram](https://img.shields.io/badge/Instagram-E4405F?style=for-the-badge&logo=instagram&logoColor=white)](https://instagram.com/w4simg)
[![Telegram](https://img.shields.io/badge/Telegram-26A5E4?style=for-the-badge&logo=telegram&logoColor=white)](https://t.me/w4simg)
[![GitHub](https://img.shields.io/badge/GitHub-181717?style=for-the-badge&logo=github&logoColor=white)](https://github.com/w4simg)

</div>


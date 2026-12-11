<div align="center">

![Yuno AI Userbot Banner](assets/banner.jpg)

# 🌸 Yuno — Multi-Account AI DM Userbot

**An obsessively loyal, yandere-styled Telethon userbot that guards your Telegram DMs while you're away.**  
Powered by **Groq AI**, **Telethon**, and **config-only MongoDB persistence** — with an interactive **Owner Admin Panel**, **Inline OTP Keypad**, and **human-like anti-ban delays** inside a single Render Free Tier Docker container.

</div>

---

## ✨ Features

* **Multi-Account in One Container:** Run multiple Telegram accounts concurrently via `TELEGRAM_STRING_SESSION` / `TELEGRAM_STRING_SESSIONS` or promoted users via the Bot API Admin Panel—each with isolated settings, RAM history, and sticker packs.
* **Owner Admin Panel (`OWNER_ID`):**
  * Automatically captures Telegram IDs of users who `/start` the bot and alerts the owner with 1-tap **Promote** buttons.
  * Interactive dashboard (`/start`, `/admin`, `/users`) with paginated user management, user detail cards (`Promote`, `Demote`, `Force Logout`), **Broadcast**, and **User Lookup**.
* **Smooth User Onboarding & Dashboard:**
  * Non-promoted users see a private-use notice with their ID, **Contact Admin**, and **Check Access Status** buttons.
  * Promoted users log in via an **Inline 0–9 OTP Keypad** (prevents Telegram's code-sharing block) + 2FA support, or by pasting a `StringSession`.
  * Active users get a dashboard with **Commands Guide**, **Set Warning Image**, and **Logout**.
* **Yandere-for-Master Guard & Auto-Block:**
  * Uses each account's Telegram display name as her Master.
  * **1st DM:** Sends a yandere DM Guard warning with your custom image (`.setimg` or `START_IMAGE_URL`).
  * **Next `N` DMs (default `5`):** Chats in character; **Urgent DMs** trigger a `🚨 Urgent DM Alert` in Saved Messages.
  * **Dirty/NSFW Talk:** **Instant block** on the spot + Saved Messages alert.
  * **Rude Users:** Auto-blocks after **3 rude messages** + Saved Messages alert.
  * **Spam Limit:** Goes silent after `N` replies, then auto-blocks if they keep messaging.
  * **Manual Reply Reset:** Replying manually in a DM resets that user's counter automatically.
* **Human-Like Anti-Suspension Delays:**
  * Natural `1.5–3.5s` read delay + read receipt, length-scaled `typing...` indicator, `5s` per-chat cooldown, and `15/min` global rate cap per account.
* **Groq AI + Voice + Search + Profile Cloner:**
  * Multi-model Groq fallback (`openai/gpt-oss-120b` → `qwen/qwen3.8-27b` → `openai/gpt-oss-20b`), voice transcription (`whisper-large-v3-turbo`), DuckDuckGo search (`.ask`), and Telethon profile cloning (`.clone` / `.unclone`).
* **Config-Only MongoDB + RAM LRU Cache:**
  * Zero chat messages stored in MongoDB; histories stay in a capped RAM LRU cache (`60` chats per account).

---

## 🛠️ Commands

### Userbot Commands (DMs / Saved Messages)
| Command | Description |
| :--- | :--- |
| `.stop` / `.start` | Pause or resume auto-reply in the current DM |
| `.stopall` / `.startall` | Pause or resume auto-reply across all DMs |
| `.whitelist` / `.unwhitelist` | Exempt a DM from warnings, limits, and auto-block |
| `.unblock` | Unblock the user in the current DM and reset their counter |
| `.recap` | Summarize the current DM's recent messages to Saved Messages |
| `.setwarn <text \| reset>` | Customize or reset the away warning message (supports `{owner}`) |
| `.setimg <url \| reset>` | Set a custom warning/start image URL for your account |
| `.warnon` / `.warnoff` | Enable or disable the away warning notice |
| `.setlimit <1-50>` | Set max AI replies after the warning (default `5`) |
| `.afk [reason]` / `.unafk` | Toggle AFK mode with an optional reason |
| `.persona <text \| reset>` | Customize or reset the AI personality |
| `.ask <query>` | Search the web via DuckDuckGo and reply with AI |
| `.tr [lang]` | Translate the replied message |
| `.setpack` | Reply to a sticker (or send one in Saved Messages) to learn its pack |
| `.clone [@user\|id\|link]` | Clone a user's name, bio, and profile photo (or reply to user) |
| `.unclone` | Delete cloned photo and restore your original profile |
| `.save` | Save replied media to Saved Messages |
| `.info` / `.id` / `.del` / `.clear` / `.status` / `.help` | Inspect user/chat, delete message, clear RAM, status, or help |

### Bot API Commands
| Command | Who | Description |
| :--- | :---: | :--- |
| `/start` | All | Opens Owner Admin Dashboard (for owner), User Dashboard/Login (for promoted), or Contact Admin notice |
| `/admin` / `/users` | Owner | Opens the interactive Owner Admin Dashboard |
| `/promote <user_id>` / `/demote <user_id>` | Owner | Promote or demote a user |
| `/logout` / `/cancel` | User | Disconnect your userbot session or cancel login |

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
| `START_IMAGE_URL` | No | Default image URL(s) attached to the first DM warning |
| `TELEGRAM_BOT_TOKEN` | No | Bot API token for Owner Admin Panel & user onboarding |
| `OWNER_ID` | No | Your numeric Telegram user ID (unlocks Owner Admin Panel) |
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

#!/usr/bin/env python
"""
Unified launcher to run both:
1. telegram_bot.py (Gasai Yuno Bot API bot)
2. ai_group_manager_bot.py (Telethon personal-account userbot)
together in a single Docker container / Render service with one shared health-check server.
"""

import asyncio
import logging
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("run_all")

import ai_group_manager_bot
import telegram_bot


async def _run_resilient(name: str, coro_factory) -> None:
    """Runs a bot coroutine and restarts it on unexpected errors after a short delay."""
    while True:
        try:
            await coro_factory()
            logger.warning(f"[{name}] exited normally; stopping task.")
            return
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"[{name}] crashed with error: {e}. Restarting in 5s...")
            await asyncio.sleep(5)


async def main() -> None:
    # Start one shared aiohttp health-check web server on $PORT (handles GET & HEAD)
    await ai_group_manager_bot.start_webserver()

    tasks = [
        asyncio.create_task(_run_resilient("TelegramBot", telegram_bot.run_bot_async))
    ]

    api_id = os.getenv("TELEGRAM_API_ID", "").strip()
    api_hash = os.getenv("TELEGRAM_API_HASH", "").strip()
    string_session = os.getenv("TELEGRAM_STRING_SESSION", "").strip()
    has_local_session = Path(f"{ai_group_manager_bot.SESSION_FILE}.session").exists()

    if api_id.isdigit() and api_hash and (string_session or has_local_session):
        tasks.append(
            asyncio.create_task(
                _run_resilient(
                    "TelethonUserbot",
                    lambda: ai_group_manager_bot.run_userbot(start_web=False),
                )
            )
        )
        logger.info("Starting BOTH TelegramBot and TelethonUserbot in one service...")
    else:
        logger.warning(
            "TelethonUserbot skipped: set TELEGRAM_API_ID, TELEGRAM_API_HASH, and "
            "TELEGRAM_STRING_SESSION in environment to enable personal-account userbot."
        )

    await asyncio.gather(*tasks)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Shutting down...")


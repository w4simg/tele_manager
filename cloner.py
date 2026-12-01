"""
Telethon Profile Cloner module connected to ai_group_manager_bot.py.
Supports:
- clone_profile(client, target_ref): clones first_name, last_name, bio (about), and profile photo.
- unclone_profile(client, backup=None): deletes cloned profile photo and restores backup (or resets).
"""

import asyncio
import io
import logging
import re

from telethon import TelegramClient
from telethon.errors import FloodWaitError
from telethon.tl.functions.account import UpdateProfileRequest
from telethon.tl.functions.photos import DeletePhotosRequest, UploadProfilePhotoRequest
from telethon.tl.functions.users import GetFullUserRequest

logger = logging.getLogger("yuno_cloner")


def _normalize_target(target_ref: str | int) -> str | int:
    if isinstance(target_ref, int):
        return target_ref
    raw = str(target_ref).strip()
    if raw.lstrip("-").isdigit():
        return int(raw)
    m = re.match(r"https?://t\.me/([A-Za-z0-9_]+)", raw)
    if m:
        return m.group(1)
    return raw.lstrip("@")


async def backup_own_profile(client: TelegramClient) -> dict:
    """Saves current account's first_name, last_name, and bio before cloning."""
    me = await client.get_me()
    bio = ""
    try:
        full = await client(GetFullUserRequest(me))
        bio = getattr(full.full_user, "about", "") or ""
    except Exception:
        pass
    return {
        "first_name": me.first_name or "",
        "last_name": me.last_name or "",
        "bio": bio,
    }


async def clone_profile(client: TelegramClient, target_ref: str | int) -> str:
    """Clones name, bio, and profile photo from a target user/username/link."""
    target_key = _normalize_target(target_ref)
    entity = await client.get_entity(target_key)

    first_name = (getattr(entity, "first_name", None) or getattr(entity, "title", None) or "").strip() or "."
    last_name = (getattr(entity, "last_name", None) or "").strip()

    bio = ""
    try:
        full = await client(GetFullUserRequest(entity))
        bio = getattr(full.full_user, "about", "") or ""
    except Exception:
        pass

    try:
        await client(UpdateProfileRequest(first_name=first_name[:64], last_name=last_name[:64], about=bio[:70]))
    except FloodWaitError as e:
        await asyncio.sleep(e.seconds)
        await client(UpdateProfileRequest(first_name=first_name[:64], last_name=last_name[:64], about=bio[:70]))

    await asyncio.sleep(1.5)

    photo_bytes = None
    try:
        photo_bytes = await client.download_profile_photo(entity, file=bytes)
    except Exception as e:
        logger.warning(f"Could not download target profile photo: {e}")

    if photo_bytes:
        bio_io = io.BytesIO(photo_bytes)
        bio_io.name = "cloned_pfp.jpg"
        try:
            uploaded = await client.upload_file(bio_io, file_name="cloned_pfp.jpg")
            await client(UploadProfilePhotoRequest(file=uploaded))
        except FloodWaitError as e:
            await asyncio.sleep(e.seconds)
            uploaded = await client.upload_file(bio_io, file_name="cloned_pfp.jpg")
            await client(UploadProfilePhotoRequest(file=uploaded))

    return first_name


async def unclone_profile(client: TelegramClient, backup: dict | None = None) -> str:
    """Removes cloned profile photo(s) and restores backup profile (or resets to default)."""
    try:
        photos = await client.get_profile_photos("me")
        if photos:
            # Delete only the most recent cloned photo if backup exists, or all if no backup
            to_delete = [photos[0]] if backup else list(photos)
            await client(DeletePhotosRequest(id=to_delete))
    except Exception as e:
        logger.warning(f"Could not delete profile photo(s): {e}")

    first_name = (backup.get("first_name") if backup else None) or "."
    last_name = (backup.get("last_name") if backup else None) or ""
    bio = (backup.get("bio") if backup else None) or ""

    try:
        await client(UpdateProfileRequest(first_name=first_name[:64], last_name=last_name[:64], about=bio[:70]))
    except FloodWaitError as e:
        await asyncio.sleep(e.seconds)
        await client(UpdateProfileRequest(first_name=first_name[:64], last_name=last_name[:64], about=bio[:70]))

    return first_name

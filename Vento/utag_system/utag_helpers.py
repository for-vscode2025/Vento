from __future__ import annotations

import asyncio
import logging
import time
from typing import Optional

from pyrogram import Client
from pyrogram.errors import FloodWait

logger = logging.getLogger(__name__)

UTAG_SPEED_MIN = 0.01
UTAG_SPEED_MAX = 5.0
UTAG_SPEED_DEFAULT = 0.8

SPEED_WARNING = "⚠️ Ehtiyot bo'ling! Yuqori tezlik!"

LEGACY_SPEED_MAP = {"slow": 5.0, "normal": 2.5, "fast": 1.0}


def get_utag_speed_seconds(settings: dict) -> float:
    if "utag_speed_seconds" in settings:
        val = float(settings["utag_speed_seconds"])
    else:
        legacy = settings.get("utag_speed", UTAG_SPEED_DEFAULT)
        if isinstance(legacy, (int, float)):
            val = float(legacy)
        else:
            val = LEGACY_SPEED_MAP.get(str(legacy), UTAG_SPEED_DEFAULT)
    return max(UTAG_SPEED_MIN, min(UTAG_SPEED_MAX, round(val, 2)))


def format_speed_label(seconds: float) -> str:
    if abs(seconds * 10 - round(seconds * 10)) < 1e-9:
        return f"⏱️ {seconds:.1f}s"
    return f"⏱️ {seconds:.2f}s"


def is_high_speed_risk(seconds: float) -> bool:
    return seconds <= 0.5


async def auto_delete_message(client: Client, chat_id: int, message_id: int, delete_timer: int) -> None:
    if delete_timer <= 0 or not message_id:
        return
    await asyncio.sleep(delete_timer)
    try:
        await client.delete_messages(chat_id, message_id)
    except Exception:
        pass


async def edit_and_auto_delete(
    client: Client,
    chat_id: int,
    message_id: int,
    text: str,
    delete_timer: int,
) -> None:
    try:
        await client.edit_message_text(chat_id, message_id, text)
        if delete_timer > 0:
            asyncio.create_task(auto_delete_message(client, chat_id, message_id, delete_timer))
    except Exception:
        try:
            msg = await client.send_message(chat_id, text)
            if delete_timer > 0:
                asyncio.create_task(auto_delete_message(client, chat_id, msg.id, delete_timer))
        except Exception as exc:
            logger.debug("[UTAG] edit_and_auto_delete fallback failed: %s", exc)


async def send_completion_notification(
    client: Client,
    chat_id: int,
    tagged_count: int,
    delete_timer: int,
    show_completion: bool,
    elapsed_time: float = 0.0,
    settings: dict = None,
    promo_line: str = "",
) -> None:
    if not show_completion:
        return

    # Determine branding based on speed mode
    brand_prefix = "⚡️ VSuperTag" if (settings and is_supertag_mode(settings)) else "⏳ VentoTag"

    if elapsed_time > 0:
        minutes = int(elapsed_time // 60)
        seconds = int(elapsed_time % 60)
        if minutes > 0:
            time_str = f"{minutes} daqiqa {seconds} soniya"
        else:
            time_str = f"{seconds} soniya"
        text = f"{brand_prefix} yakunlandi! Jami: {tagged_count} ta user tag qilindi. Ketgan vaqt: {time_str}"
    else:
        text = f"{brand_prefix} yakunlandi! Jami: {tagged_count} ta user tag qilindi"
    if promo_line:
        text += f"\n\n{promo_line}"
    try:
        msg = await client.send_message(chat_id, text)
        if delete_timer > 0:
            asyncio.create_task(auto_delete_message(client, chat_id, msg.id, delete_timer))
    except FloodWait as e:
        await asyncio.sleep(e.value + 1)
        try:
            msg = await client.send_message(chat_id, text)
            if delete_timer > 0:
                asyncio.create_task(auto_delete_message(client, chat_id, msg.id, delete_timer))
        except Exception as exc:
            logger.error("[UTAG] Completion notification retry failed: %s", exc)
    except Exception as exc:
        err_str = str(exc).upper()
        if "USER_BANNED_IN_CHANNEL" in err_str or "CHAT_WRITE_FORBIDDEN" in err_str:
            logger.warning("[UTAG] Completion notification skipped (userbot restricted in chat): %s", exc)
        else:
            logger.error("[UTAG] Completion notification failed: %s", exc)


class ProgressThrottler:

    def __init__(self, speed_seconds: float):
        self.high_speed = speed_seconds < 1.0
        self.last_update = 0.0
        self.tags_since_update = 0

    def should_update(self) -> bool:
        if not self.high_speed:
            return True
        now = time.time()
        self.tags_since_update += 1
        if self.tags_since_update >= 5 or (now - self.last_update) >= 3.0:
            self.last_update = now
            self.tags_since_update = 0
            return True
        return False


def get_action_status_label(settings: dict, key: str) -> str:
    return "✅ Yoqilgan" if settings.get(key, False) else "❌ O'chirilgan"


def is_supertag_mode(settings: dict) -> bool:
    """
    Check if the current speed setting indicates SuperTag mode.
    SuperTag mode is active when global_delay < 0.5 seconds.
    """
    speed = get_utag_speed_seconds(settings)
    return speed < 0.5


def get_supertag_config_details(settings: dict) -> str:
    """
    Format SuperTag configuration details for display.
    Returns a string with batch size, base cooldown, and random delay status.
    """
    speed = get_utag_speed_seconds(settings)
    
    # Calculate users per second from delay
    users_per_second = 1.0 / speed if speed > 0 else 0
    
    details = f"""
📊 **SuperTag Konfiguratsiyasi:**
⚡ Tezlik: {format_speed_label(speed)}
👥 Batch o'lchami: ~{int(users_per_second)} user/sekund
🎯 Base Cooldown: {speed:.2f}s
🎲 Random Delay: ✅ Yoqilgan (±20% o'zgarish)"""
    
    return details


def get_utag_start_message(settings: dict) -> str:
    """
    Generate the appropriate start message based on the operational mode.
    - SuperTag mode (speed < 0.5s): "⚡️ VSuperTag boshlandi!" with config details
    - Standard mode (speed >= 0.5s): "⏳ VentoTag boshlandi!"
    """
    if is_supertag_mode(settings):
        base_msg = "⚡️ **VSuperTag boshlandi!**"
        config_details = get_supertag_config_details(settings)
        return f"{base_msg}\n{config_details}\n\nTo'xtatish: `.stop` | Pauza: `.pause` | Davom: `.resume`"
    else:
        return "⏳ **VentoTag boshlandi!**\nTo'xtatish: `.stop` | Pauza: `.pause` | Davom: `.resume`"

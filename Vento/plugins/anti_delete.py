"""
Anti-Delete & Anti-Edit plugin for userbot sessions.

Features:
- Bounded in-memory LRU message cache per user (max 3000 messages)
- View-once / TTL media auto-saver (downloads before expiry, sends to "me")
- on_deleted_messages handler — restores deleted messages to Saved Messages
- on_edited_message handler — detects edits and reports old/new text
- User settings menu (toggle, target, stats)
"""

import os
import time
import asyncio
import logging
from collections import OrderedDict
from datetime import datetime

from pyrogram import Client, filters
from pyrogram.types import (
    Message, InlineKeyboardMarkup, InlineKeyboardButton,
    CallbackQuery
)
from pyrogram.errors import FloodWait

logger = logging.getLogger(__name__)

# ===================== Configuration =====================

MAX_CACHE_SIZE = 3000          # max messages per user in LRU cache
MAX_MEDIA_SIZE = 15 * 1024 * 1024  # 15 MB limit for media caching
CACHE_TTL = 86400 * 7          # 7 days TTL for cached messages

# ===================== In-Memory LRU Cache =====================
# Structure: {user_id: OrderedDict[(chat_id, message_id) -> msg_data]}
_user_caches = {}

# ===================== Settings Storage =====================
# Lightweight JSON file per user (no DB dependency for speed)
_SETTINGS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "anti_delete")
os.makedirs(_SETTINGS_DIR, exist_ok=True)


def _settings_path(user_id: int) -> str:
    return os.path.join(_SETTINGS_DIR, f"user_{user_id}.json")


def _load_settings(user_id: int) -> dict:
    """Load user settings from JSON file."""
    try:
        import json
        path = _settings_path(user_id)
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception as e:
        logger.debug(f"anti_delete settings load failed for {user_id}: {e}")
    return {
        "enabled": True,  # Anti-Delete ON by default for connected accounts
        "target": "saved",  # "saved" or "bot"
        "stats": {
            "deleted_captured": 0,
            "ttl_captured": 0,
            "edited_captured": 0,
        }
    }


def _save_settings(user_id: int, settings: dict) -> bool:
    """Save user settings to JSON file."""
    try:
        import json
        path = _settings_path(user_id)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(settings, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        return True
    except Exception as e:
        logger.warning(f"anti_delete settings save failed for {user_id}: {e}")
        return False


async def is_anti_delete_enabled(user_id: int) -> bool:
    """Check if anti-delete is enabled for user."""
    settings = _load_settings(user_id)
    return settings.get("enabled", True)


async def get_anti_delete_settings(user_id: int) -> dict:
    """Get full settings for user."""
    return _load_settings(user_id)


async def set_anti_delete_enabled(user_id: int, enabled: bool) -> bool:
    """Enable/disable anti-delete for user."""
    settings = _load_settings(user_id)
    settings["enabled"] = enabled
    return _save_settings(user_id, settings)


async def set_anti_delete_target(user_id: int, target: str) -> bool:
    """Set target: 'saved' (Saved Messages) or 'bot' (bot DM)."""
    settings = _load_settings(user_id)
    settings["target"] = target
    return _save_settings(user_id, settings)


async def increment_stat(user_id: int, stat_key: str) -> None:
    """Increment a stat counter."""
    settings = _load_settings(user_id)
    stats = settings.get("stats", {})
    stats[stat_key] = stats.get(stat_key, 0) + 1
    settings["stats"] = stats
    _save_settings(user_id, settings)


# ===================== LRU Cache Management =====================

def _get_user_cache(user_id: int) -> OrderedDict:
    """Get or create LRU cache for user."""
    if user_id not in _user_caches:
        _user_caches[user_id] = OrderedDict()
    return _user_caches[user_id]


def _cache_message(user_id: int, chat_id: int, message_id: int, msg_data: dict) -> None:
    """Cache a message with LRU eviction."""
    cache = _get_user_cache(user_id)
    key = (chat_id, message_id)

    # Remove if exists (to update position)
    if key in cache:
        cache.pop(key)

    # Add to end (most recent)
    cache[key] = msg_data

    # Evict oldest if over limit
    while len(cache) > MAX_CACHE_SIZE:
        cache.popitem(last=False)


def _get_cached_message(user_id: int, chat_id: int, message_id: int) -> dict | None:
    """Get cached message data."""
    cache = _get_user_cache(user_id)
    key = (chat_id, message_id)
    if key in cache:
        # Move to end (most recently used)
        cache.move_to_end(key)
        return cache[key]
    return None


def _remove_cached_message(user_id: int, chat_id: int, message_id: int) -> None:
    """Remove message from cache."""
    cache = _get_user_cache(user_id)
    key = (chat_id, message_id)
    cache.pop(key, None)


def clear_user_cache(user_id: int) -> None:
    """Clear all cached messages for user."""
    _user_caches.pop(user_id, None)


# ===================== Message Processing =====================

def _extract_message_data(message: Message) -> dict:
    """Extract relevant data from a message for caching."""
    sender = message.from_user
    chat = message.chat

    # Determine media type
    media_type = None
    file_id = None
    if message.photo:
        media_type = "photo"
        file_id = message.photo.file_id
    elif message.video:
        media_type = "video"
        file_id = message.video.file_id
    elif message.voice:
        media_type = "voice"
        file_id = message.voice.file_id
    elif message.video_note:
        media_type = "video_note"
        file_id = message.video_note.file_id
    elif message.document:
        media_type = "document"
        file_id = message.document.file_id
    elif message.audio:
        media_type = "audio"
        file_id = message.audio.file_id
    elif message.sticker:
        media_type = "sticker"
        file_id = message.sticker.file_id

    return {
        "sender_name": sender.first_name if sender else "Unknown",
        "sender_username": sender.username if sender else None,
        "sender_id": sender.id if sender else None,
        "chat_title": chat.title if chat and chat.type != "private" else "Private",
        "chat_type": chat.type if chat else "private",
        "text": message.text or "",
        "caption": message.caption or "",
        "media_type": media_type,
        "file_id": file_id,
        "sent_at": message.date.timestamp() if message.date else time.time(),
        "has_media": media_type is not None,
    }


async def _is_ttl_media(message: Message) -> bool:
    """Check if message has TTL (view-once) media."""
    if not message:
        return False
    # Check for ttl_seconds attribute (Pyrogram exposes this for view-once media)
    ttl = getattr(message, "ttl_seconds", None)
    if ttl and ttl > 0:
        return True
    # Also check photo/video/voice/video_note with ttl
    for attr in ("photo", "video", "voice", "video_note"):
        media = getattr(message, attr, None)
        if media and hasattr(media, "ttl_seconds") and media.ttl_seconds:
            return True
    return False


async def _download_and_save_ttl(client: Client, user_id: int, message: Message) -> bool:
    """Download TTL media and send to 'me' (Saved Messages)."""
    try:
        settings = _load_settings(user_id)
        target = settings.get("target", "saved")

        # Download media in memory
        media_bytes = await client.download_media(message, in_memory=True)
        if not media_bytes:
            return False

        # Build caption
        sender = message.from_user
        sender_name = sender.first_name if sender else "Unknown"
        sender_username = f"@{sender.username}" if sender and sender.username else ""
        sender_id = sender.id if sender else 0
        timestamp = datetime.fromtimestamp(message.date.timestamp()).strftime("%H:%M:%S") if message.date else "N/A"

        caption = (
            f"👻 **Anti-Delete: 1-martalik media saqlandi!**\n\n"
            f"👤 Kimdan: {sender_name} {sender_username}\n"
            f"🆔 ID: `{sender_id}`\n"
            f"🕒 Vaqt: {timestamp}\n\n"
            f"📝 {message.caption or message.text or '(media)'}"
        )

        # Send to target
        if target == "bot":
            # Send to bot DM (need bot client - handled by caller)
            return False  # Caller should handle bot target
        else:
            # Send to "me" (Saved Messages)
            await client.send_document(
                "me",
                document=media_bytes,
                caption=caption,
                parse_mode="md"
            )

        await increment_stat(user_id, "ttl_captured")
        return True

    except FloodWait as e:
        await asyncio.sleep(e.value + 1)
        return await _download_and_save_ttl(client, user_id, message)
    except Exception as e:
        logger.warning(f"TTL media save failed for user {user_id}: {e}")
        return False


# ===================== Pyrogram Handlers =====================

def register_anti_delete_handlers(client: Client, user_id: int):
    """
    Register anti-delete handlers for a userbot client.
    Called from session_manager when client is created.
    """

    @client.on_message(filters.private | filters.group, group=-100)
    async def cache_incoming_message(client: Client, message: Message):
        """Cache incoming messages and handle TTL media."""
        try:
            # Check if anti-delete is enabled
            if not await is_anti_delete_enabled(user_id):
                return

            # Skip own messages
            if message.from_user and message.from_user.is_self:
                return

            # Skip service messages
            if message.service:
                return

            # Cache the message
            msg_data = _extract_message_data(message)
            _cache_message(user_id, message.chat.id, message.id, msg_data)

            # Handle TTL/view-once media
            if await _is_ttl_media(message):
                await _download_and_save_ttl(client, user_id, message)

        except Exception as e:
            logger.debug(f"cache_incoming_message error for user {user_id}: {e}")

    @client.on_deleted_messages()
    async def on_deleted_messages(client: Client, messages):
        """Handle deleted messages - restore from cache."""
        try:
            if not await is_anti_delete_enabled(user_id):
                return

            # messages can be a single Message or list
            if not isinstance(messages, list):
                messages = [messages]

            for msg in messages:
                if not msg:
                    continue

                # Look up in cache
                cached = _get_cached_message(user_id, msg.chat.id, msg.id)
                if not cached:
                    continue

                # Build report
                deleted_time = datetime.now().strftime("%H:%M:%S")
                sent_time = datetime.fromtimestamp(cached["sent_at"]).strftime("%H:%M:%S")

                sender_name = cached["sender_name"]
                sender_username = f"@{cached['sender_username']}" if cached.get("sender_username") else ""
                sender_id = cached.get("sender_id", 0)
                chat_title = cached.get("chat_title", "Private")
                chat_type = cached.get("chat_type", "private")

                text_content = cached.get("text") or cached.get("caption") or ""
                media_type = cached.get("media_type")
                file_id = cached.get("file_id")

                # Build message text
                report = (
                    f"🗑 **O'chirilgan xabar ushlandi!**\n\n"
                    f"👤 Kimdan: {sender_name} {sender_username}\n"
                    f"🆔 ID: `{sender_id}`\n"
                    f"💬 Chat: {chat_title} ({chat_type})\n"
                    f"🕒 Yuborilgan: {sent_time}\n"
                    f"🗑 O'chirilgan: {deleted_time}\n\n"
                )

                if text_content:
                    report += f"📝 Matn:\n{text_content}\n\n"

                if media_type and file_id:
                    report += f"📎 Media: {media_type}\n"

                # Send to target
                settings = _load_settings(user_id)
                target = settings.get("target", "saved")

                if target == "bot":
                    # Send to bot DM - need bot client reference
                    # This is handled by the caller via config.bot_client
                    try:
                        from config import bot_client
                        if bot_client:
                            await bot_client.send_message(user_id, report, parse_mode="md")
                    except Exception:
                        pass
                else:
                    # Send to "me" (Saved Messages)
                    await client.send_message("me", report, parse_mode="md")

                # Try to re-send media if cached
                if media_type and file_id:
                    try:
                        if media_type == "photo":
                            await client.send_photo("me", file_id, caption=report[:1000])
                        elif media_type == "video":
                            await client.send_video("me", file_id, caption=report[:1000])
                        elif media_type == "voice":
                            await client.send_voice("me", file_id, caption=report[:1000])
                        elif media_type == "video_note":
                            await client.send_video_note("me", file_id)
                        elif media_type == "document":
                            await client.send_document("me", file_id, caption=report[:1000])
                        elif media_type == "audio":
                            await client.send_audio("me", file_id, caption=report[:1000])
                        elif media_type == "sticker":
                            await client.send_sticker("me", file_id)
                    except Exception as e:
                        logger.debug(f"Media resend failed: {e}")

                # Remove from cache
                _remove_cached_message(user_id, msg.chat.id, msg.id)
                await increment_stat(user_id, "deleted_captured")

        except Exception as e:
            logger.error(f"on_deleted_messages error for user {user_id}: {e}")

    @client.on_edited_message(filters.private | filters.group)
    async def on_edited_message(client: Client, message: Message):
        """Handle edited messages - detect changes and report."""
        try:
            if not await is_anti_delete_enabled(user_id):
                return

            # Skip own messages
            if message.from_user and message.from_user.is_self:
                return

            # Look up in cache
            cached = _get_cached_message(user_id, message.chat.id, message.id)
            if not cached:
                return

            # Compare text/caption
            old_text = cached.get("text") or cached.get("caption") or ""
            new_text = message.text or message.caption or ""

            if old_text == new_text:
                return  # No text change

            # Build edit report
            sender_name = cached["sender_name"]
            sender_username = f"@{cached['sender_username']}" if cached.get("sender_username") else ""
            sender_id = cached.get("sender_id", 0)
            edit_time = datetime.now().strftime("%H:%M:%S")

            report = (
                f"✏️ **Xabar tahrirlandi!**\n\n"
                f"👤 Kimdan: {sender_name} {sender_username}\n"
                f"🆔 ID: `{sender_id}`\n"
                f"🕒 Tahrirlangan: {edit_time}\n\n"
                f"📜 **Eski matn:**\n{old_text}\n\n"
                f"🆕 **Yangi matn:**\n{new_text}"
            )

            # Send to target
            settings = _load_settings(user_id)
            target = settings.get("target", "saved")

            if target == "bot":
                try:
                    from config import bot_client
                    if bot_client:
                        await bot_client.send_message(user_id, report, parse_mode="md")
                except Exception:
                    pass
            else:
                await client.send_message("me", report, parse_mode="md")

            # Update cache with new text
            cached["text"] = message.text or ""
            cached["caption"] = message.caption or ""
            _cache_message(user_id, message.chat.id, message.id, cached)
            await increment_stat(user_id, "edited_captured")

        except Exception as e:
            logger.error(f"on_edited_message error for user {user_id}: {e}")

    logger.info(f"Anti-delete handlers registered for user {user_id}")


# ===================== User Settings Menu =====================

async def show_anti_delete_menu(client: Client, message: Message, user_id: int):
    """Show anti-delete settings menu."""
    settings = _load_settings(user_id)
    enabled = settings.get("enabled", True)
    target = settings.get("target", "saved")
    stats = settings.get("stats", {})

    status = "🟢 Yoniq" if enabled else "🔴 O'chiq"
    target_label = "📥 Saved Messages (Saqlangan xabarlar)" if target == "saved" else "🤖 Bot lichkasi"

    text = (
        f"👻 **Anti-Delete**\n\n"
        f"📊 **Holat:** {status}\n"
        f"🎯 **Nishon:** {target_label}\n\n"
        f"📈 **Statistika:**\n"
        f"  • Ushlangan o'chirilgan xabarlar: {stats.get('deleted_captured', 0)}\n"
        f"  • 1-martalik medialar: {stats.get('ttl_captured', 0)}\n"
        f"  • Tahrirlangan xabarlar: {stats.get('edited_captured', 0)}\n\n"
        f"💡 **Qanday ishlaydi:**\n"
        f"• O'chirilgan xabarlarni saqlaydi\n"
        f"• 1-martalik (view-once) medialarni avtomatik saqlaydi\n"
        f"• Tahrirlangan xabarlarni kuzatadi"
    )

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton(
            "🔴 O'chirish" if enabled else "🟢 Yoqish",
            callback_data=f"antidel_toggle_{user_id}"
        )],
        [InlineKeyboardButton(
            "📥 Saved Messages" if target == "bot" else "🤖 Bot lichkasi",
            callback_data=f"antidel_target_{user_id}"
        )],
        [InlineKeyboardButton("🔄 Statistirani tozalash", callback_data=f"antidel_reset_{user_id}")],
        [InlineKeyboardButton("🔙 Bosh menyu", callback_data="menu_main")],
    ])

    await message.reply_text(text, reply_markup=keyboard)


@Client.on_callback_query(filters.regex(r"^antidel_toggle_(\d+)$"))
async def antidel_toggle_callback(client: Client, cq: CallbackQuery):
    """Toggle anti-delete on/off."""
    user_id = int(cq.matches[0].group(1))
    if cq.from_user.id != user_id:
        await cq.answer("❌ Bu sizning sozlamangiz emas!", show_alert=True)
        return

    settings = _load_settings(user_id)
    new_state = not settings.get("enabled", True)
    await set_anti_delete_enabled(user_id, new_state)

    status = "🟢 Yoqildi" if new_state else "🔴 O'chirildi"
    await cq.answer(f"{status}", show_alert=True)

    # Refresh menu
    await show_anti_delete_menu(client, cq.message, user_id)


@Client.on_callback_query(filters.regex(r"^antidel_target_(\d+)$"))
async def antidel_target_callback(client: Client, cq: CallbackQuery):
    """Toggle target between saved messages and bot DM."""
    user_id = int(cq.matches[0].group(1))
    if cq.from_user.id != user_id:
        await cq.answer("❌ Bu sizning sozlamangiz emas!", show_alert=True)
        return

    settings = _load_settings(user_id)
    current = settings.get("target", "saved")
    new_target = "bot" if current == "saved" else "saved"
    await set_anti_delete_target(user_id, new_target)

    target_label = "Bot lichkasi" if new_target == "bot" else "Saved Messages"
    await cq.answer(f"🎯 Nishon: {target_label}", show_alert=True)

    # Refresh menu
    await show_anti_delete_menu(client, cq.message, user_id)


@Client.on_callback_query(filters.regex(r"^antidel_reset_(\d+)$"))
async def antidel_reset_callback(client: Client, cq: CallbackQuery):
    """Reset statistics."""
    user_id = int(cq.matches[0].group(1))
    if cq.from_user.id != user_id:
        await cq.answer("❌ Bu sizning sozlamangiz emas!", show_alert=True)
        return

    settings = _load_settings(user_id)
    settings["stats"] = {
        "deleted_captured": 0,
        "ttl_captured": 0,
        "edited_captured": 0,
    }
    _save_settings(user_id, settings)

    await cq.answer("✅ Statistika tozalandi", show_alert=True)

    # Refresh menu
    await show_anti_delete_menu(client, cq.message, user_id)

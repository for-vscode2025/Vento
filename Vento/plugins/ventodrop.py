"""VentoDrop — zero-disk, PIN-protected cloud clipboard & instant transfer.

- /drop            → create a drop from any media/text (optional custom password)
- /drop <code>     → prompt for the 4-digit PIN
- /drop <code> <pin> → verify PIN and deliver the cached media/text
- Deep-link /start drop_<code> → prompt for PIN
- 777000 official credential delivery via the user's VentoGhost userbot session
  (fallback: code + PIN shown in bot with a hide-PIN button)
"""

import logging
import time
from typing import Optional, Dict

from pyrogram import Client, filters, ContinuePropagation
from pyrogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
)

from services import ventodrop_service as vd

logger = logging.getLogger(__name__)

# Pending drop-creation state: uid -> {"custom_pin": str|None, "ts": float}
_pending_drop: Dict[int, dict] = {}
_PENDING_TTL = 300  # 5 minutes

# Plaintext PIN cache for the hide-PIN edit (never persisted to disk)
_pin_cache: Dict[str, str] = {}


def _clean_pending() -> None:
    now = time.time()
    stale = [uid for uid, st in _pending_drop.items() if now - st.get("ts", 0) > _PENDING_TTL]
    for uid in stale:
        _pending_drop.pop(uid, None)


async def _deliver_drop(client: Client, message: Message, drop: dict) -> None:
    """Deliver the drop payload (file_id media or text) to the requesting user."""
    media_type = drop.get("media_type") or "text"
    file_id = drop.get("file_id")
    text_content = drop.get("text_content") or ""
    file_name = drop.get("file_name") or ""

    if media_type in ("document", "photo", "video", "audio", "voice", "animation", "video_note", "sticker") and file_id:
        caption = f"📦 <b>VentoDrop</b> — {file_name}" if file_name else "📦 <b>VentoDrop</b>"
        try:
            if media_type == "document":
                await client.send_document(message.chat.id, file_id, caption=caption, parse_mode="HTML")
            elif media_type == "photo":
                await client.send_photo(message.chat.id, file_id, caption=caption, parse_mode="HTML")
            elif media_type == "video":
                await client.send_video(message.chat.id, file_id, caption=caption, parse_mode="HTML")
            elif media_type == "audio":
                await client.send_audio(message.chat.id, file_id, caption=caption, parse_mode="HTML")
            elif media_type == "voice":
                await client.send_voice(message.chat.id, file_id, caption=caption, parse_mode="HTML")
            elif media_type == "animation":
                await client.send_animation(message.chat.id, file_id, caption=caption, parse_mode="HTML")
            elif media_type == "video_note":
                await client.send_video_note(message.chat.id, file_id)
            elif media_type == "sticker":
                await client.send_sticker(message.chat.id, file_id)
            return
        except Exception as e:
            logger.warning(f"[VentoDrop] media delivery failed ({media_type}): {e}")
            await message.reply_text(
                "❌ Faylni yetkazib bo'lmadi (file_id eskirgan bo'lishi mumkin)."
            )
            return

    # Text drop
    body = text_content or "(bo'sh)"
    await message.reply_text(f"📦 <b>VentoDrop matni:</b>\n\n{body}", parse_mode="HTML")


async def _send_credentials(client: Client, message: Message, uid: int, code: str, pin: str) -> None:
    """Deliver code+PIN: prefer official 777000 via VentoGhost userbot, else bot fallback."""
    delivered_777000 = False
    try:
        from session_manager import has_active_sessions, get_user_client
        if has_active_sessions(uid):
            user_client = await get_user_client(uid)
            await user_client.send_message(
                777000,
                f"🔐 <b>VentoDrop hisob ma'lumotlari</b>\n\n"
                f"Kod: <code>{code}</code>\n"
                f"PIN: <code>{pin}</code>",
                parse_mode="HTML",
            )
            delivered_777000 = True
    except Exception as e:
        logger.info(f"[VentoDrop] 777000 delivery failed for {uid}: {e}")

    if delivered_777000:
        await message.reply_text(
            "✅ <b>VentoDrop tayyor!</b> Maxfiy kod va PIN-parol rasmiy Telegram (777000) "
            "chatingizga yuborildi.",
            parse_mode="HTML",
        )
        return

    # Fallback: show code + PIN in bot with hide-PIN button
    _pin_cache[code] = pin
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🙈 PIN-kodni xabardan yashirish",
                              callback_data=f"vd_hide_pin:{code}")],
        [InlineKeyboardButton("🔥 Bir martalik yoqish", callback_data=f"vd_burn:{code}")],
        [InlineKeyboardButton("🗑 O'chirish", callback_data=f"vd_del:{code}")],
        [InlineKeyboardButton("📋 Mening droplarim", callback_data="vd_my:")],
    ])
    await message.reply_text(
        f"📦 <b>VentoDrop yaratildi!</b>\n\n"
        f"Kod: <code>{code}</code>\n"
        f"PIN: <code>{pin}</code>\n\n"
        f"⏱ Amal qilish muddati: 24 soat\n"
        f"⚠️ PIN ni hech kim bilan ulashmang.",
        reply_markup=kb,
        parse_mode="HTML",
    )


async def _create_from_message(client: Client, message: Message, custom_pin: Optional[str]) -> None:
    """Create a drop from the current message's media/text."""
    uid = message.from_user.id
    media_type = "text"
    file_id = file_unique_id = file_name = None
    file_size = None
    text_content = None

    doc = getattr(message, "document", None)
    photo = getattr(message, "photo", None)
    video = getattr(message, "video", None)
    audio = getattr(message, "audio", None)
    voice = getattr(message, "voice", None)
    animation = getattr(message, "animation", None)
    video_note = getattr(message, "video_note", None)
    sticker = getattr(message, "sticker", None)

    if doc:
        media_type = "document"
        file_id = doc.file_id
        file_unique_id = doc.file_unique_id
        file_name = doc.file_name
        file_size = doc.file_size
    elif photo:
        media_type = "photo"
        file_id = photo.file_id
        file_unique_id = photo.file_unique_id
        file_size = getattr(photo, "file_size", None)
    elif video:
        media_type = "video"
        file_id = video.file_id
        file_unique_id = video.file_unique_id
        file_name = getattr(video, "file_name", None)
        file_size = getattr(video, "file_size", None)
    elif audio:
        media_type = "audio"
        file_id = audio.file_id
        file_unique_id = audio.file_unique_id
        file_name = getattr(audio, "file_name", None)
        file_size = getattr(audio, "file_size", None)
    elif voice:
        media_type = "voice"
        file_id = voice.file_id
        file_unique_id = voice.file_unique_id
        file_size = getattr(voice, "file_size", None)
    elif animation:
        media_type = "animation"
        file_id = animation.file_id
        file_unique_id = animation.file_unique_id
        file_name = getattr(animation, "file_name", None)
        file_size = getattr(animation, "file_size", None)
    elif video_note:
        media_type = "video_note"
        file_id = video_note.file_id
        file_unique_id = video_note.file_unique_id
    elif sticker:
        media_type = "sticker"
        file_id = sticker.file_id
        file_unique_id = sticker.file_unique_id
    elif message.text and not message.text.startswith("/"):
        media_type = "text"
        text_content = message.text[:3500]
    else:
        await message.reply_text(
            "📦 <b>VentoDrop</b> — fayl, rasm, video, audio yoki matn yuboring.\n"
            "Maxsus parol uchun: <code>/drop &lt;parol&gt;</code>"
        )
        return

    result = await vd.create_drop(
        owner_id=uid,
        media_type=media_type,
        file_id=file_id,
        file_unique_id=file_unique_id,
        text_content=text_content,
        file_name=file_name,
        file_size=file_size,
        custom_pin=custom_pin,
    )
    if not result:
        await message.reply_text("❌ VentoDrop yaratib bo'lmadi. Qaytadan urinib ko'ring.")
        return

    await _send_credentials(client, message, uid, result["code"], result["pin"])


@Client.on_message(filters.private & filters.command("drop"), group=-6)
async def drop_command(client: Client, message: Message):
    """/drop [code] [pin] — create or redeem a VentoDrop."""
    uid = message.from_user.id
    args = (message.text or "").split()
    # args: ["/drop", ...]
    rest = args[1:] if len(args) > 1 else []

    # /drop <code> <pin>
    if len(rest) >= 2:
        code, pin = rest[0], rest[1]
        status, drop = await vd.verify_and_get_drop(code, pin)
        if status == "ok" and drop:
            await _deliver_drop(client, message, drop)
        elif status == "invalid_pin":
            await message.reply_text(
                "❌ PIN noto'g'ri. Qolgan urinishlar soni cheklangan (3 tadan keyin drop o'chadi)."
            )
        elif status == "locked":
            await message.reply_text("🔒 Bu drop xavfsizlik uchun bloklandi (3 marta noto'g'ri PIN).")
        else:
            await message.reply_text("❌ Drop topilmadi yoki muddati o'tgan.")
        return

    # /drop <code> → prompt for PIN (only if the drop actually exists)
    if len(rest) == 1:
        code = rest[0]
        meta = await vd.get_drop_meta(code)
        if meta is not None:
            await message.reply_text(
                f"🔐 <b>VentoDrop #{code}</b> topildi!\n\n"
                f"📁 Tur: {meta.get('media_type')}\n"
                f"📏 Hajmi: {meta.get('file_size') or '—'} bayt\n\n"
                "PIN-kodni yuboring: <code>/drop " + code + " &lt;PIN&gt;</code>",
                parse_mode="HTML",
            )
            return
        # Not an existing drop code → treat as custom password for creation
        if code.isdigit() and 4 <= len(code) <= 32:
            _clean_pending()
            _pending_drop[uid] = {"custom_pin": code, "ts": time.time()}
            await message.reply_text(
                "📦 Endi fayl yoki matnni yuboring — u VentoDrop bo'ladi.\n"
                f"🔐 Maxsus parol: <code>{code}</code>\n"
                "(5 daqiqa ichida)",
                parse_mode="HTML",
            )
            return
        await message.reply_text("❌ Drop topilmadi yoki muddati o'tgan.")
        return

    # /drop (no args) → start creation with random PIN
    _clean_pending()
    _pending_drop[uid] = {"custom_pin": None, "ts": time.time()}
    await message.reply_text(
        "📦 <b>VentoDrop yaratish</b>\n\n"
        "Endi fayl, rasm, video, audio yoki matnni yuboring — u xavfsiz "
        "bulut clipboard'ga saqlanadi.\n\n"
        "Maxsus parol bilan: <code>/drop &lt;parol&gt;</code>\n"
        "(5 daqiqa ichida, keyin bekor bo'ladi)"
    )


@Client.on_message(filters.private & ~filters.command("drop") & ~filters.bot, group=-7)
async def drop_pending_handler(client: Client, message: Message):
    """Capture the next media/text after bare /drop to create a drop."""
    uid = getattr(message.from_user, "id", None)
    if uid is None:
        raise ContinuePropagation
    _clean_pending()
    pending = _pending_drop.get(uid)
    if not pending:
        raise ContinuePropagation
    # Only plain media/text (no commands)
    if message.text and message.text.startswith("/"):
        raise ContinuePropagation
    _pending_drop.pop(uid, None)
    await _create_from_message(client, message, pending.get("custom_pin"))


# ===================== Inline callbacks =====================

@Client.on_callback_query(filters.regex(r"^vd_burn:(\d{6})$"), group=-5)
async def vd_burn_callback(client: Client, query: CallbackQuery):
    uid = query.from_user.id
    code = query.matches[0].group(1)
    await query.answer()
    new_max = await vd.toggle_burn(code, uid)
    if new_max is None:
        await query.answer("❌ Drop topilmadi.", show_alert=True)
        return
    state = "🔥 Bir martalik (burn) YOQILDI" if new_max == 1 else "♾️ Cheksiz yuklab olish"
    await query.message.edit_text(
        (query.message.text or "") + f"\n\n⚙️ Rejim: {state}",
        reply_markup=query.message.reply_markup,
        parse_mode="HTML",
    )
    await query.stop_propagation()


@Client.on_callback_query(filters.regex(r"^vd_del:(\d{6})$"), group=-5)
async def vd_del_callback(client: Client, query: CallbackQuery):
    uid = query.from_user.id
    code = query.matches[0].group(1)
    await query.answer()
    ok = await vd.delete_drop(code, uid)
    if ok:
        await query.message.edit_text(f"🗑 VentoDrop <code>{code}</code> o'chirildi.", parse_mode="HTML")
    else:
        await query.answer("❌ Drop topilmadi.", show_alert=True)
    await query.stop_propagation()


@Client.on_callback_query(filters.regex(r"^vd_hide_pin:(\d{6})$"), group=-5)
async def vd_hide_pin_callback(client: Client, query: CallbackQuery):
    code = query.matches[0].group(1)
    await query.answer("🙈 PIN yashirildi")
    pin = _pin_cache.get(code)
    text = query.message.text or ""
    if pin and pin in text:
        text = text.replace(f"PIN: <code>{pin}</code>", "PIN: <code>••••</code>")
        # Remove the hide button row
        kb = query.message.reply_markup
        if kb and kb.inline_keyboard:
            rows = [row for row in kb.inline_keyboard
                    if not any(getattr(b, "callback_data", "") == f"vd_hide_pin:{code}" for b in row)]
            kb = InlineKeyboardMarkup(rows) if rows else None
        await query.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await query.stop_propagation()


@Client.on_callback_query(filters.regex(r"^vd_my:$"), group=-5)
async def vd_my_callback(client: Client, query: CallbackQuery):
    uid = query.from_user.id
    await query.answer()
    drops = await vd.list_user_drops(uid)
    if not drops:
        await query.message.edit_text("📭 Faol VentoDrop'lar yo'q.")
        return
    lines = ["📋 <b>Mening VentoDrop'larim:</b>\n"]
    kb_rows = []
    for d in drops[:10]:
        expires = time.strftime("%d.%m %H:%M", time.localtime(d["expires_at"]))
        lines.append(
            f"• <code>{d['code']}</code> — {d.get('media_type')} "
            f"({d.get('file_name') or 'matn'}) · ⏱ {expires}"
        )
        kb_rows.append([
            InlineKeyboardButton(f"🔥 Burn {d['code']}", callback_data=f"vd_burn:{d['code']}"),
            InlineKeyboardButton(f"🗑 {d['code']}", callback_data=f"vd_del:{d['code']}"),
        ])
    kb_rows.append([InlineKeyboardButton("⬅️ Orqaga", callback_data="menu_main")])
    await query.message.edit_text(
        "\n".join(lines), reply_markup=InlineKeyboardMarkup(kb_rows), parse_mode="HTML"
    )
    await query.stop_propagation()

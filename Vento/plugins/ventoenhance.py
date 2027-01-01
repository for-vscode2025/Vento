"""VentoEnhance — zero-disk photo enhancement bot commands.

- /enhance            → prompt for a photo (5-min pending state)
- /enhance <mode>     → reply to a photo with mode: pro | hdr | ai_hd
- Reply /enhance to a photo → mode selection buttons
- ve_mode:<mode>      → process pending photo with chosen mode
- ve_send_doc:<mode>  → re-send the uncompressed HD document

All processing is in-memory (io.BytesIO) via services.ventoenhance_service.
"""

import io
import logging
import time
from typing import Optional, Dict

from pyrogram import Client, filters
from pyrogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
)

from services import ventoenhance_service as ve

logger = logging.getLogger(__name__)

PENDING_TTL = 300  # 5 minutes

# uid -> {"data": bytes, "ts": float}  (awaiting mode selection)
_pending_photo: Dict[int, dict] = {}
# uid -> {"data": bytes, "meta": dict, "ts": float}  (last enhanced result)
_last_enhance: Dict[int, dict] = {}
# uid -> ts  (awaiting photo after bare /enhance)
_awaiting_photo: Dict[int, float] = {}

_MODE_BUTTONS = [
    [InlineKeyboardButton("⚡ Fokus va Rang", callback_data="ve_mode:pro")],
    [InlineKeyboardButton("🎬 Cinema HDR", callback_data="ve_mode:hdr")],
    [InlineKeyboardButton("🧠 AI Ultra-HD (2x)", callback_data="ve_mode:ai_hd")],
]

_MODE_LABELS = {"pro": "⚡ Fokus va Rang", "hdr": "🎬 Cinema HDR", "ai_hd": "🧠 AI Ultra-HD"}


def _clean_states() -> None:
    now = time.time()
    for d in (_pending_photo, _last_enhance):
        for uid in [u for u, st in d.items() if now - st.get("ts", 0) > PENDING_TTL]:
            d.pop(uid, None)
    for uid in [u for u, ts in _awaiting_photo.items() if now - ts > PENDING_TTL]:
        _awaiting_photo.pop(uid, None)


def _mode_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(_MODE_BUTTONS)


async def _download_image_bytes(client: Client, message: Message) -> Optional[bytes]:
    """Download photo/document-image bytes into memory (never disk)."""
    file_id = None
    if getattr(message, "photo", None):
        file_id = message.photo.file_id
    elif getattr(message, "document", None):
        doc = message.document
        mime = getattr(doc, "mime_type", "") or ""
        if mime.startswith("image/"):
            file_id = doc.file_id
    if not file_id:
        return None
    try:
        buf = await client.download_media(file_id, in_memory=True)
        if buf is None:
            return None
        data = buf.getvalue() if hasattr(buf, "getvalue") else bytes(buf)
        buf.close() if hasattr(buf, "close") else None
        return data
    except Exception as e:
        logger.warning(f"[VentoEnhance] download failed: {e}")
        return None


async def _process_and_send(client: Client, chat_id: int, uid: int, data: bytes, mode: str) -> None:
    status = await client.send_message(chat_id, f"✨ <b>VentoEnhance</b> — {_MODE_LABELS.get(mode, mode)} rejimi ishlamoqda...", parse_mode="HTML")
    try:
        out_bytes, meta = await ve.enhance_image(data, mode)
    except ve.EnhanceError as e:
        await status.edit_text(f"❌ VentoEnhance xatosi: {e}")
        return
    except Exception as e:
        logger.error(f"[VentoEnhance] processing error: {e}")
        await status.edit_text("❌ VentoEnhance xatosi yuz berdi.")
        return

    _last_enhance[uid] = {"data": out_bytes, "meta": meta, "ts": time.time()}

    mode_tag = meta.get("mode_used", mode)
    caption = (
        f"✨ <b>VentoEnhance</b> — {_MODE_LABELS.get(mode, mode)}\n"
        f"📐 {meta.get('width')}×{meta.get('height')} · "
        f"{meta.get('new_size', 0)//1024} KB"
    )
    # 1) Compressed photo preview
    try:
        await client.send_photo(chat_id, out_bytes, caption=caption, parse_mode="HTML")
    except Exception as e:
        logger.warning(f"[VentoEnhance] preview send failed: {e}")
    # 2) Uncompressed HD document
    doc_name = f"VentoEnhance_{uid}_{int(time.time())}.jpg"
    try:
        await client.send_document(
            chat_id, out_bytes,
            file_name=doc_name,
            caption=f"🖼 <b>HD original</b> (siqilmagan) — {doc_name}",
            parse_mode="HTML",
        )
    except Exception as e:
        logger.warning(f"[VentoEnhance] document send failed: {e}")

    try:
        await status.delete()
    except Exception:
        pass


@Client.on_message(filters.private & filters.command("enhance"), group=-6)
async def enhance_command(client: Client, message: Message):
    uid = message.from_user.id
    args = (message.text or "").split()
    mode = args[1].lower() if len(args) > 1 else None

    # /enhance <mode> with reply to photo → immediate process
    if mode in ve.MODES and message.reply_to_message:
        data = await _download_image_bytes(client, message.reply_to_message)
        if data is None:
            await message.reply_text("❌ Reply qilingan xabar rasm emas.")
            return
        await _process_and_send(client, message.chat.id, uid, data, mode)
        return

    # /enhance (reply to photo) → mode selection
    if message.reply_to_message:
        data = await _download_image_bytes(client, message.reply_to_message)
        if data is None:
            await message.reply_text("❌ Reply qilingan xabar rasm emas. Foto yoki rasm-document yuboring.")
            return
        _clean_states()
        _pending_photo[uid] = {"data": data, "ts": time.time()}
        await message.reply_text(
            "✨ <b>VentoEnhance</b> — rasm qabul qilindi!\nRejimni tanlang:",
            reply_markup=_mode_keyboard(), parse_mode="HTML",
        )
        return

    # Bare /enhance → await photo
    _clean_states()
    _awaiting_photo[uid] = time.time()
    await message.reply_text(
        "✨ <b>VentoEnhance</b>\n\n"
        "Xo'blangan yoki past yorug'likdagi rasmingizni yuboring — "
        "fokus, rang va AI upscale bilan yaxshilayman.\n\n"
        "Rejimlar:\n"
        "⚡ Fokus va Rang — umumiy yaxshilash\n"
        "🎬 Cinema HDR — kinomatografik kontrast\n"
        "🧠 AI Ultra-HD — 2x upscale\n\n"
        "(5 daqiqa ichida)",
        parse_mode="HTML",
    )


@Client.on_message(filters.private & ~filters.command("enhance") & ~filters.bot, group=-7)
async def enhance_pending_handler(client: Client, message: Message):
    """Capture photo sent after bare /enhance."""
    uid = getattr(message.from_user, "id", None)
    if uid is None:
        return
    _clean_states()
    if uid not in _awaiting_photo:
        return
    if message.text and message.text.startswith("/"):
        return
    data = await _download_image_bytes(client, message)
    if data is None:
        return  # not an image — ignore silently
    _awaiting_photo.pop(uid, None)
    _pending_photo[uid] = {"data": data, "ts": time.time()}
    await message.reply_text(
        "✨ <b>VentoEnhance</b> — rasm qabul qilindi!\nRejimni tanlang:",
        reply_markup=_mode_keyboard(), parse_mode="HTML",
    )


# ===================== Callbacks =====================

@Client.on_callback_query(filters.regex(r"^ve_mode:(pro|hdr|ai_hd)$"), group=-5)
async def ve_mode_callback(client: Client, query: CallbackQuery):
    uid = query.from_user.id
    mode = query.matches[0].group(1)
    await query.answer()
    _clean_states()
    pending = _pending_photo.pop(uid, None)
    if not pending:
        await query.message.edit_text("⏱ Vaqt o'tdi. Qaytadan /enhance bosing.")
        return
    await query.message.edit_text(f"✨ <b>VentoEnhance</b> — {_MODE_LABELS.get(mode, mode)} rejimi tanlandi.")
    await _process_and_send(client, query.message.chat.id, uid, pending["data"], mode)
    await query.stop_propagation()


@Client.on_callback_query(filters.regex(r"^ve_send_doc:(pro|hdr|ai_hd)$"), group=-5)
async def ve_send_doc_callback(client: Client, query: CallbackQuery):
    uid = query.from_user.id
    await query.answer("🖼 HD fayl yuborilmoqda...")
    _clean_states()
    last = _last_enhance.get(uid)
    if not last:
        await query.message.reply_text("❌ Saqlangan natija yo'q. Qaytadan /enhance bosing.")
        return
    doc_name = f"VentoEnhance_{uid}_{int(time.time())}.jpg"
    await client.send_document(
        query.message.chat.id, last["data"],
        file_name=doc_name,
        caption=f"🖼 <b>HD original</b> (siqilmagan) — {doc_name}",
        parse_mode="HTML",
    )
    await query.stop_propagation()

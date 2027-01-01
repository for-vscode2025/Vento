"""VentoCast — Telegram bot integration for Live Watch Party rooms.

- /cast            → list active rooms + "🎬 VentoCast Ochish" WebApp button
- vc_share:<code>  → share a room link (t.me/<bot>?startapp=cast_<code>)
- vc_join:<code>   → open the room in the Mini App
- vc_close:<code>  → info (host closes the room from inside the Mini App)
"""

import logging
import os

import httpx
from pyrogram import Client, filters
from pyrogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo,
)

logger = logging.getLogger(__name__)


def _mini_app_url() -> str:
    return os.getenv("MINI_APP_URL", "").strip().rstrip("/")


async def _fetch_rooms() -> list:
    base = _mini_app_url()
    if not base:
        return []
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.get(f"{base}/api/cast/rooms")
            if r.status_code == 200:
                return r.json().get("rooms", [])
    except Exception as e:
        logger.info(f"[VentoCast] rooms fetch failed: {e}")
    return []


def _cast_keyboard(rooms: list) -> InlineKeyboardMarkup:
    base = _mini_app_url()
    rows = []
    for r in rooms[:10]:
        code = r.get("room_code", "")
        title = (r.get("title") or "VentoCast")[:30]
        viewers = r.get("viewers", 0)
        rows.append([InlineKeyboardButton(
            f"🎬 {title} · 👁 {viewers} · {code}",
            callback_data=f"vc_join:{code}",
        )])
        rows.append([InlineKeyboardButton(
            f"📤 {code} ni ulashish",
            callback_data=f"vc_share:{code}",
        )])
    if base:
        rows.append([InlineKeyboardButton(
            "🎬 VentoCast Ochish",
            web_app=WebAppInfo(url=f"{base}/cast"),
        )])
    rows.append([InlineKeyboardButton("🔙 Bosh menyu", callback_data="menu_main")])
    return InlineKeyboardMarkup(rows)


@Client.on_message(filters.private & filters.command("cast"), group=-6)
async def cast_command(client: Client, message: Message):
    rooms = await _fetch_rooms()
    if not rooms:
        text = (
            "🎬 <b>VentoCast</b> — sinxron Watch Party\n\n"
            "Hozirda faol xonalar yo'q.\n"
            "VentoTV'dan kanal tanlab <b>🎬 Watch Party</b> tugmasini bosing "
            "yoki Mini App'da yangi xona yarating."
        )
    else:
        lines = ["🎬 <b>VentoCast — faol xonalar:</b>\n"]
        for r in rooms[:10]:
            lines.append(
                f"• <code>{r.get('room_code')}</code> — {r.get('title')} "
                f"({r.get('channel_name')}) · 👁 {r.get('viewers', 0)}"
            )
        text = "\n".join(lines)
    await message.reply_text(text, reply_markup=_cast_keyboard(rooms), parse_mode="HTML")


@Client.on_callback_query(filters.regex(r"^vc_join:(\d{6})$"), group=-5)
async def vc_join_callback(client: Client, query: CallbackQuery):
    code = query.matches[0].group(1)
    base = _mini_app_url()
    await query.answer()
    if base:
        await query.message.reply_text(
            f"🎬 <b>VentoCast #{code}</b>\n\nXonaga kirish uchun tugmani bosing:",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(
                "🎬 Xonaga kirish",
                web_app=WebAppInfo(url=f"{base}/cast/{code}"),
            )]]),
            parse_mode="HTML",
        )
    else:
        await query.message.reply_text(f"🎬 VentoCast #{code} — Mini App URL sozlanmagan.")
    await query.stop_propagation()


@Client.on_callback_query(filters.regex(r"^vc_share:(\d{6})$"), group=-5)
async def vc_share_callback(client: Client, query: CallbackQuery):
    code = query.matches[0].group(1)
    await query.answer("📤 Ulashish havolasi yuborildi")
    try:
        me = await client.get_me()
        username = getattr(me, "username", None)
    except Exception:
        username = None
    if username:
        link = f"https://t.me/{username}?startapp=cast_{code}"
    else:
        link = f"{_mini_app_url()}/cast/{code}"
    await query.message.reply_text(
        f"📤 <b>VentoCast #{code}</b> — Watch Party'ga taklif!\n\n"
        f"🔗 {link}\n\n"
        "Havola orqali kirib, sinxron chatda tomosha qiling.",
        parse_mode="HTML",
    )
    await query.stop_propagation()


@Client.on_callback_query(filters.regex(r"^vc_close:(\d{6})$"), group=-5)
async def vc_close_callback(client: Client, query: CallbackQuery):
    code = query.matches[0].group(1)
    await query.answer()
    await query.message.reply_text(
        f"ℹ️ VentoCast <code>{code}</code> xonasini faqat host Mini App ichidan yopishi mumkin "
        "(⏹ Yopish tugmasi).",
        parse_mode="HTML",
    )
    await query.stop_propagation()

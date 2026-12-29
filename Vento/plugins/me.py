"""🔒 /me and /id — rich private user-info card.

Private chat: full card inline. Group chat: card goes to the user's DM,
group gets only a privacy notice + bot link (never leaks personal data).
"""
import html
import logging
import time

from pyrogram import Client, filters
from pyrogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton
from pyrogram.enums import ParseMode
from pyrogram.errors import UserIsBlocked, PeerIdInvalid, InputUserDeactivated

import database as db
from config import is_admin

logger = logging.getLogger(__name__)

DC_LABELS = {
    1: "Miami", 2: "Amsterdam", 3: "Miami", 4: "Amsterdam", 5: "Singapore",
}


async def _get_stored_phone(user_id: int) -> str:
    """Phone from login_sessions / pending_approvals if available."""
    try:
        async with db.get_db_connection() as conn:
            for table in ("login_sessions", "pending_approvals"):
                try:
                    async with conn.execute(
                        f"SELECT phone FROM {table} WHERE user_id = ? AND phone IS NOT NULL AND phone != '' LIMIT 1",
                        (user_id,)
                    ) as cur:
                        row = await cur.fetchone()
                        if row and row[0]:
                            return str(row[0])
                except Exception:
                    continue
    except Exception:
        pass
    return ""


async def _build_me_card(client: Client, user_id: int, fallback_user=None) -> str:
    tg_user = None
    try:
        users = await client.get_users(user_id)
        tg_user = users[0] if isinstance(users, list) else users
    except Exception:
        tg_user = fallback_user

    uid = getattr(tg_user, "id", user_id) or user_id
    first = html.escape(getattr(tg_user, "first_name", "") or "")
    last = html.escape(getattr(tg_user, "last_name", "") or "")
    full_name = f"{first} {last}".strip() or "Noma'lum"
    username = getattr(tg_user, "username", None)
    username_txt = f"@{username}" if username else "Yo'q"
    phone = await _get_stored_phone(uid)
    phone_txt = phone if phone else "Yashirin / Ulanmagan"
    dc_id = getattr(tg_user, "dc_id", None)
    dc_label = DC_LABELS.get(dc_id, "Noma'lum")
    dc_txt = f"DC{dc_id}: {dc_label}" if dc_id else "Noma'lum"
    premium = "✅ Ha" if getattr(tg_user, "is_premium", False) else "❌ Yo'q"
    lang = getattr(tg_user, "language_code", None) or "uz"

    # Penalty stats
    try:
        pst = await db.get_user_penalty_stats(uid)
    except Exception:
        pst = {"total_count": 0, "has_active": False, "active_penalty": None}

    # Trust score + badge
    try:
        trust = await db.get_trust_score(uid)
        fcount = await db.get_feedback_count(uid)
        badge = db.get_user_trust_badge(trust, fcount)
    except Exception:
        trust, badge = 50, "🔹 Oddiy"

    # Vento status
    try:
        from database import fmt_vc
        prof = await db.get_vencoin_profile(uid)
        vc = fmt_vc(prof.get("vencoin", 0))
    except Exception:
        vc = "0"
    try:
        expiry = await db.get_user_subscription(uid)
    except Exception:
        expiry = 0
    if is_admin(uid):
        status = "👑 VIP"
    elif expiry and int(expiry) > int(time.time()):
        exp_dt = time.strftime("%d.%m.%Y", time.localtime(int(expiry)))
        status = f"⭐️ Obuna (gacha {exp_dt})"
    else:
        status = "Oddiy"

    return (
        "👤 **Sizning profilingiz**\n\n"
        f"📝 **Ism:** {full_name}\n"
        f"🆔 **Telegram ID:** <code>{uid}</code>\n"
        f"🔗 **Username:** {html.escape(username_txt)}\n"
        f"📞 **Telefon raqam:** {html.escape(phone_txt)}\n"
        f"🌐 **Data Center:** {dc_txt}\n"
        f"💎 **Telegram Premium:** {premium}\n"
        f"🗣 **Til kodi:** <code>{html.escape(str(lang))}</code>\n\n"
        f"⚡ **Vento Status:** {status}\n"
        f"🛡 **Ishonchlilik reytingi:** {trust}/100\n"
        f"🏅 **Status:** {badge}\n"
        f"🪙 **VenCoin:** <b>{vc}</b>\n\n"
        f"⚖️ **Jami jarimalar soni:** {pst['total_count']} marta\n"
        f"⚖️ **Hozirgi jarima holati:** "
        + (f"⚠️ Faol jarima mavjud ({pst['active_penalty']['amount_stars']} ⭐)"
           if pst["has_active"] else "✅ Faol jarima yo'q")
    )


async def _bot_link(client: Client, start_param: str = "") -> str:
    try:
        me = await client.get_me()
        uname = getattr(me, "username", None)
        if uname:
            return f"https://t.me/{uname}" + (f"?start={start_param}" if start_param else "")
    except Exception:
        pass
    return "https://t.me/"


async def send_me_card(client: Client, message: Message):
    """Public entry — used by /me, /id and /start me payload."""
    uid = message.from_user.id
    card = await _build_me_card(client, uid, fallback_user=message.from_user)
    await message.reply_text(card, parse_mode=ParseMode.HTML)


@Client.on_message(filters.command(["me", "id"]) & filters.private, group=-6)
async def me_private_handler(client: Client, message: Message):
    await send_me_card(client, message)


@Client.on_message(filters.command(["me", "id"]) & filters.group, group=-6)
async def me_group_handler(client: Client, message: Message):
    uid = message.from_user.id
    card = await _build_me_card(client, uid, fallback_user=message.from_user)
    url = await _bot_link(client)
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("🤖 Botga o'tish", url=url),
    ]])
    try:
        await client.send_message(uid, card, parse_mode=ParseMode.HTML)
        await message.reply_text(
            "🔒 Xavfsizlik yuzasidan shaxsiy ma'lumotlaringiz bot lichkasiga yuborildi!",
            reply_markup=kb,
        )
    except (UserIsBlocked, PeerIdInvalid, InputUserDeactivated):
        kb2 = InlineKeyboardMarkup([[
            InlineKeyboardButton("🤖 Botga o'tish", url=await _bot_link(client, "me")),
        ]])
        await message.reply_text(
            "⚠️ Ma'lumotlarni olish uchun avval botga kirib Start bosing!",
            reply_markup=kb2,
        )
    except Exception as e:
        logger.info(f"/me group DM failed for {uid}: {type(e).__name__}")
        await message.reply_text(
            "⚠️ Ma'lumotlarni olish uchun avval botga kirib Start bosing!",
            reply_markup=kb,
        )

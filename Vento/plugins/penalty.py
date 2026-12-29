"""⚖️ Instant-Lock & Multi-Method Fine/Penalty System (Jarima tizimi).

- Any unpaid penalty = instant lockout of ALL bot commands/menus.
- Payment paths: Telegram Stars (XTR invoice, payload fine_<id>) or
  manual confirmation by Moderator/Admin.
- Admins get violation alerts with one-tap fine application.
"""
import logging
import time

from pyrogram import Client, filters, ContinuePropagation, StopPropagation
from pyrogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
    LabeledPrice,
)
from pyrogram.enums import ParseMode

import database as db
from config import user_states, can_manage_penalty

logger = logging.getLogger(__name__)

_pen_pending = {}   # admin_uid -> {"target": uid, "amount": stars}
_notice_sent = {}   # uid -> last notice ts (throttle)
NOTICE_THROTTLE = 60


def _issuer_name(user) -> str:
    fn = getattr(user, "first_name", "") or "Admin"
    un = getattr(user, "username", None)
    return f"{fn} (@{un})" if un else fn


def _notice_text(pen: dict) -> str:
    issuer = pen.get("issued_by_name") or "Moderator"
    issuer_id = pen.get("issued_by_id") or 0
    return (
        "⚖️ **Jarima qo'llandi — Bot vaqtincha bloklandi**\n\n"
        f"💰 Jarima: **{pen['amount_stars']} ⭐ Stars**\n"
        f"📝 Sabab: {pen.get('reason') or '—'}\n"
        f"🕒 Vaqt: `{pen.get('issued_at')}`\n"
        f"👮 Beruvchi: <a href=\"tg://user?id={issuer_id}\">{issuer}</a>\n\n"
        "Jarimani to'laguningizcha barcha buyruqlar va menyular bloklangan.\n"
        "Pastdagi tugma orqali Stars bilan to'lang yoki moderator bilan bog'laning."
    )


def _notice_kb(pen: dict) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(
            f"⭐ Jarimani to'lash ({pen['amount_stars']} Stars)",
            callback_data=f"pen_pay_{pen['id']}"
        )
    ]])


async def get_penalty_notice(client: Client, uid: int):
    """Returns (text, kb) if user has an unpaid penalty, else None."""
    pen = await db.get_active_unpaid_penalty(uid)
    if not pen:
        return None
    return _notice_text(pen), _notice_kb(pen)


# ===================== Violation alerts =====================

async def notify_admins_violation(client: Client, user_id: int, user_name: str, violation_summary: str):
    """Send violation alert to support_group_id with fine actions."""
    try:
        gid = await db.get_system_stat("support_group_id")
        if not gid:
            return
        text = (
            "🚨 **Qoidabuzarlik ogohlantirishi**\n\n"
            f"👤 Foydalanuvchi: {user_name}\n"
            f"🆔 ID: `<code>{user_id}</code>`\n"
            f"⚠️ Qoidabuzarlik: {violation_summary}\n"
            f"🕒 Vaqt: `{time.strftime('%d.%m.%Y %H:%M')}`"
        )
        kb = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("⚖️ Jarima qo'llash", callback_data=f"pen_apply_{user_id}"),
                InlineKeyboardButton("✅ E'tiborsiz qoldirish", callback_data=f"pen_ignore_{user_id}"),
            ],
            [InlineKeyboardButton("💬 Foydalanuvchi bilan bog'lanish", url=f"tg://user?id={user_id}")],
        ])
        await client.send_message(int(gid), text, reply_markup=kb, parse_mode=ParseMode.HTML)
    except Exception as e:
        logger.warning(f"notify_admins_violation failed: {e}")


# ===================== Fine issuance flow =====================

def _amount_kb_for(target_uid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("2 ⭐", callback_data=f"pen_amt_{target_uid}_2"),
            InlineKeyboardButton("3 ⭐", callback_data=f"pen_amt_{target_uid}_3"),
            InlineKeyboardButton("5 ⭐", callback_data=f"pen_amt_{target_uid}_5"),
        ],
        [
            InlineKeyboardButton("10 ⭐", callback_data=f"pen_amt_{target_uid}_10"),
            InlineKeyboardButton("✏️ Boshqa summa", callback_data=f"pen_amt_{target_uid}_custom"),
        ],
        [InlineKeyboardButton("❌ Bekor", callback_data="ignore_click")],
    ])


@Client.on_callback_query(filters.regex(r"^pen_apply_(\d+)$"))
async def pen_apply_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_penalty(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    target = int(cq.matches[0].group(1))
    _pen_pending[cq.from_user.id] = {"target": target, "amount": None}
    await cq.message.reply_text(
        f"⚖️ User `<code>{target}</code>` uchun jarima summasini tanlang (⭐ Stars):",
        reply_markup=_amount_kb_for(target), parse_mode=ParseMode.HTML,
    )
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^pen_amt_(\d+)_(\d+|custom)$"))
async def pen_amount_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_penalty(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    target = int(cq.matches[0].group(1))
    amt_raw = cq.matches[0].group(2)
    if amt_raw == "custom":
        user_states[cq.from_user.id] = f"pen_custom_amt|{target}"
        await cq.message.reply_text("✏️ Jarima summasini yuboring (musbat butun son, ⭐):")
        await cq.answer()
        return
    await _ask_reason(client, cq, target, int(amt_raw))


@Client.on_callback_query(filters.regex(r"^pen_amt_(\d+)$"))
async def pen_amount_legacy_callback(client: Client, cq: CallbackQuery):
    """pen_amt_<n> without target — uses pending target."""
    if not await can_manage_penalty(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    amt = int(cq.matches[0].group(1))
    pend = _pen_pending.get(cq.from_user.id)
    if not pend or not pend.get("target"):
        await cq.answer("❌ Avval foydalanuvchi tanlang.", show_alert=True)
        return
    await _ask_reason(client, cq, pend["target"], amt)


async def _ask_reason(client: Client, cq: CallbackQuery, target: int, amount: int):
    user_states[cq.from_user.id] = f"pen_reason|{target}|{amount}"
    await cq.message.reply_text(
        f"⚖️ Jarima: **{amount} ⭐** → user `<code>{target}</code>`\n\n"
        "Endi **sababi**ni yozing (masalan `Spam / reklama`):",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor", callback_data="ignore_click")]]),
        parse_mode=ParseMode.HTML,
    )
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^pen_ignore_(\d+)$"))
async def pen_ignore_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_penalty(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    await cq.answer("✅ E'tiborsiz qoldirildi.", show_alert=True)
    try:
        await cq.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass


@Client.on_message(filters.private & filters.text, group=-4)
async def penalty_input_handler(client: Client, message: Message):
    uid = message.from_user.id
    text = (message.text or "").strip()
    if text.startswith("/"):
        raise ContinuePropagation
    state = user_states.get(uid, "")
    if not isinstance(state, str):
        raise ContinuePropagation
    if not await can_manage_penalty(uid):
        raise ContinuePropagation

    if state.startswith("pen_reason|"):
        parts = state.split("|")
        if len(parts) != 3:
            user_states.pop(uid, None)
            raise ContinuePropagation
        try:
            target, amount = int(parts[1]), int(parts[2])
        except ValueError:
            user_states.pop(uid, None)
            return
        user_states.pop(uid, None)
        reason = text[:500]
        await _issue_penalty(client, message, uid, target, amount, reason)
        return

    if state.startswith("pen_custom_amt|"):
        try:
            target = int(state.split("|", 1)[1])
        except ValueError:
            user_states.pop(uid, None)
            return
        if not text.isdigit() or int(text) <= 0 or int(text) > 10000:
            await message.reply_text("❌ 1–10000 orasida butun son yuboring:")
            return
        await _ask_reason_text(client, message, target, int(text))
        return

    if state == "pen_admin_uid":
        user_states.pop(uid, None)
        if not text.isdigit():
            await message.reply_text("❌ User ID (raqam) yuboring:")
            user_states[uid] = "pen_admin_uid"
            return
        target = int(text)
        _pen_pending[uid] = {"target": target, "amount": None}
        await message.reply_text(
            f"⚖️ User `<code>{target}</code>` uchun jarima summasini tanlang:",
            reply_markup=_amount_kb_for(target), parse_mode=ParseMode.HTML,
        )
        return

    raise ContinuePropagation


async def _ask_reason_text(client: Client, message: Message, target: int, amount: int):
    user_states[message.from_user.id] = f"pen_reason|{target}|{amount}"
    await message.reply_text(
        f"⚖️ Jarima: **{amount} ⭐** → user `<code>{target}</code>`\n\nEndi **sababi**ni yozing:",
        parse_mode=ParseMode.HTML,
    )


async def _issue_penalty(client: Client, source, admin_uid: int, target: int,
                         amount: int, reason: str):
    """Create penalty, lock user, notify user + issuer + support group."""
    issuer = getattr(source.from_user if hasattr(source, "from_user") else source, "from_user", None)
    admin_user = source.from_user if isinstance(source, Message) else getattr(source, "from_user", None)
    uname = _issuer_name(admin_user) if admin_user else f"Admin {admin_uid}"
    pid = await db.issue_penalty(target, amount, reason, admin_uid, uname)
    _pen_pending.pop(admin_uid, None)

    pen = await db.get_penalty(pid)
    # Lock notice to user DM
    try:
        await client.send_message(target, _notice_text(pen), reply_markup=_notice_kb(pen), parse_mode=ParseMode.HTML)
    except Exception as e:
        logger.info(f"penalty DM to {target} failed: {type(e).__name__}")

    # Confirmation card to issuer + support group
    card = (
        "⚖️ **Jarima berildi**\n\n"
        f"👤 Foydalanuvchi: `<code>{target}</code>\n"
        f"💰 Summa: **{amount} ⭐**\n"
        f"📝 Sabab: {reason}\n"
        f"🕒 Vaqt: `{pen.get('issued_at')}`\n"
        f"👮 Beruvchi: <a href=\"tg://user?id={admin_uid}\">{uname}</a>\n\n"
        "Foydalanuvchi to'lovni Stars orqali amalga oshirishi yoki siz tasdiqlashingiz mumkin."
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Jarima to'landi!", callback_data=f"pen_manual_paid_{pid}")],
        [InlineKeyboardButton("🕊 Bekor qilish", callback_data=f"pen_pardon_{pid}")],
    ])
    try:
        await client.send_message(admin_uid, card, reply_markup=kb, parse_mode=ParseMode.HTML)
    except Exception:
        pass
    try:
        gid = await db.get_system_stat("support_group_id")
        if gid:
            await client.send_message(int(gid), card, reply_markup=kb, parse_mode=ParseMode.HTML)
    except Exception:
        pass
    try:
        from utils.log_group import send_admin_log
        await send_admin_log(client, "security",
            f"⚖️ Admin `{admin_uid}` user `{target}` ga **{amount}⭐** jarima berdi (#{pid}): {reason}")
    except Exception:
        pass


# ===================== Payment & moderator actions =====================

@Client.on_callback_query(filters.regex(r"^pen_pay_(\d+)$"))
async def pen_pay_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    pid = int(cq.matches[0].group(1))
    pen = await db.get_penalty(pid)
    if not pen or int(pen["user_id"]) != uid or pen["status"] != "unpaid":
        await cq.answer("❌ Jarima topilmadi yoki allaqachon to'langan.", show_alert=True)
        return
    try:
        await client.get_users(uid)
        await client.send_invoice(
            chat_id=uid,
            title="⚖️ Jarima to'lovi",
            description=f"Jarima: {pen['reason'] or '—'} ({pen['issued_at']})",
            payload=f"fine_{pid}",
            currency="XTR",
            prices=[LabeledPrice("⚖️ Jarima", int(pen["amount_stars"]))],
        )
        await cq.answer("⭐ To'lov fakturasi yuborildi!")
    except Exception as e:
        logger.error(f"penalty invoice failed for {uid}: {e}")
        await cq.answer(f"❌ Xatolik: {e}", show_alert=True)


async def _penalty_admin_card_update(client: Client, pid: int, text: str):
    pen = await db.get_penalty(pid)
    if not pen:
        return
    kb = None
    if pen["status"] == "unpaid":
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Jarima to'landi!", callback_data=f"pen_manual_paid_{pid}")],
            [InlineKeyboardButton("🕊 Bekor qilish", callback_data=f"pen_pardon_{pid}")],
        ])
    try:
        gid = await db.get_system_stat("support_group_id")
        if gid:
            await client.send_message(int(gid), text, reply_markup=kb, parse_mode=ParseMode.HTML)
    except Exception:
        pass
    try:
        await client.send_message(int(pen["issued_by_id"]), text, reply_markup=kb, parse_mode=ParseMode.HTML)
    except Exception:
        pass


@Client.on_callback_query(filters.regex(r"^pen_manual_paid_(\d+)$"))
async def pen_manual_paid_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_penalty(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    pid = int(cq.matches[0].group(1))
    pen = await db.mark_penalty_paid(pid, method="manual")
    if not pen:
        await cq.answer("❌ Jarima topilmadi.", show_alert=True)
        return
    uid = int(pen["user_id"])
    await cq.answer("✅ Tasdiqlandi — foydalanuvchi blokdan chiqarildi.", show_alert=True)
    try:
        await client.send_message(
            uid,
            "✅ Jarimangiz to'langanligi moderator tomonidan tasdiqlandi!\nBotdan qayta foydalanishingiz mumkin.",
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        pass
    await _penalty_admin_card_update(
        client, pid,
        f"⚖️ **Jarima to'landi (moderator tasdiqladi)**\n\n"
        f"👤 `<code>{uid}</code>` — {pen['amount_stars']} ⭐ · #{pid}\n"
        f"✅ Tasdiqlovchi: <a href=\"tg://user?id={cq.from_user.id}\">{_issuer_name(cq.from_user)}</a>\n"
        f"🕒 `{time.strftime('%d.%m.%Y %H:%M')}`"
    )


@Client.on_callback_query(filters.regex(r"^pen_pardon_(\d+)$"))
async def pen_pardon_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_penalty(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    pid = int(cq.matches[0].group(1))
    pen = await db.get_penalty(pid)
    if not pen or pen["status"] != "unpaid":
        await cq.answer("❌ Jarima topilmadi yoki yopiq.", show_alert=True)
        return
    await db.pardon_user_penalties(int(pen["user_id"]))
    await cq.answer("🕊 Jarima bekor qilindi.", show_alert=True)
    try:
        await client.send_message(
            int(pen["user_id"]),
            "🕊 Jarimangiz bekor qilindi! Botdan qayta foydalanishingiz mumkin.",
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        pass
    await _penalty_admin_card_update(
        client, pid,
        f"🕊 **Jarima bekor qilindi**\n\n"
        f"👤 `<code>{pen['user_id']}</code>` — {pen['amount_stars']} ⭐ · #{pid}\n"
        f"👮 Bekor qiluvchi: <a href=\"tg://user?id={cq.from_user.id}\">{_issuer_name(cq.from_user)}</a>\n"
        f"🕒 `{time.strftime('%d.%m.%Y %H:%M')}`"
    )


# ===================== Admin Panel entry =====================

@Client.on_callback_query(filters.regex(r"^pen_admin$"))
async def pen_admin_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_penalty(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    user_states[cq.from_user.id] = "pen_admin_uid"
    await cq.message.edit_text(
        "⚖️ **Jarima berish**\n\nFoydalanuvchi **user ID** sini yuboring (raqam):",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor", callback_data="menu_admin")]])
    )
    await cq.answer()

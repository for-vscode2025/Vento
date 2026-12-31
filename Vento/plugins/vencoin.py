import asyncio
import html
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from pyrogram import Client, filters, ContinuePropagation
from pyrogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from pyrogram.errors import FloodWait, UserIsBlocked, InputUserDeactivated, PeerIdInvalid, UserPrivacyRestricted

from config import user_states, is_admin, can_manage_promo, can_manage_vencoin
import database as db
from database import fmt_vc, _vc_round

logger = logging.getLogger(__name__)

TZ = timezone(timedelta(hours=5))
FREEZE_PRICE = 15
FREEZE_MAX = 3
UTAG_REWARD_COUNT = 1000
UTAG_REWARD_COINS = 2
BIRTHDAY_SETUP_REWARD = 5

_pending_gifts = {}


def _now_ts() -> int:
    return int(time.time())


def _streak_reward(day: int) -> int:
    if day >= 7:
        return 3
    if day >= 5:
        return 2
    return 1


def _fmt_remaining(seconds: int) -> str:
    h = seconds // 3600
    m = (seconds % 3600) // 60
    return f"{h} soat {m} daqiqa"


async def _gate(client_or_cq, uid: int, feature: str = "vencoin") -> bool:
    try:
        from feature_flags import is_feature_enabled
        return await is_feature_enabled(uid, feature)
    except Exception:
        return True


def _menu_kb(profile: dict) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton("🎁 Kunlik VenCoin olish", callback_data="vc_checkin")],
        [
            InlineKeyboardButton("❄️ Streak Muzlatgich (15 🪙)", callback_data="vc_buy_freeze"),
            InlineKeyboardButton("🎁 Sovg'a yuborish", callback_data="vc_gift_start"),
        ],
        [InlineKeyboardButton("🪙 VenCoin yuborish", callback_data="vc_vc_start")],
        [
            InlineKeyboardButton("🎟 Promokod", callback_data="vc_promo"),
            InlineKeyboardButton("🎯 Vazifalar", callback_data="vc_quests"),
        ],
        [InlineKeyboardButton("� VenCoin sotib olish", callback_data="vc_shop")],
        [
            InlineKeyboardButton("🎁 Sovg'alarim", callback_data="vc_my_gifts"),
            InlineKeyboardButton("📜 Sovg'alar tarixi", callback_data="vc_history"),
        ],
        [InlineKeyboardButton("🔙 Bosh menyu", callback_data="menu_main")],
    ]
    return InlineKeyboardMarkup(rows)


async def _menu_text(uid: int) -> str:
    p = await db.get_vencoin_profile(uid)
    streak_day = ((p["streak_days"] - 1) % 7) + 1 if p["streak_days"] > 0 else 0
    next_reward = _streak_reward(streak_day + 1) if streak_day else _streak_reward(1)
    elapsed = _now_ts() - int(p["last_checkin_ts"])
    if elapsed < 86400:
        checkin_line = f"⏳ Keyingi bonusgacha: **{_fmt_remaining(86400 - elapsed)}**"
    else:
        checkin_line = "✅ **Kunlik bonus olishingiz mumkin!**"

    return (
        "🪙 **VenCoin &amp; Sovg'alar**\n\n"
        f"💰 Balans: **{fmt_vc(p['vencoin'])}** VenCoin\n"
        f"🔥 Streak: **{streak_day}**-kun (keyingi: +{next_reward} 🪙)\n"
        f"❄️ Muzlatgich: **{p['streak_freezes']}**/{FREEZE_MAX}\n"
        f"{checkin_line}\n\n"
        "Streak 7 kunga yetganda +3 VenCoin! ❄️ Muzlatgich 1 kunlik tanaffusni qoplaydi."
    )


async def show_vencoin(client: Client, message: Message):
    uid = message.from_user.id
    if not await _gate(message, uid):
        await message.reply_text("🚫 Bu funksiya vaqtincha cheklangan.")
        return
    await message.reply_text(await _menu_text(uid), reply_markup=_menu_kb(await db.get_vencoin_profile(uid)))


async def _refresh_menu(cq: CallbackQuery):
    try:
        await cq.message.edit_text(await _menu_text(cq.from_user.id), reply_markup=_menu_kb(await db.get_vencoin_profile(cq.from_user.id)))
    except Exception:
        pass


@Client.on_callback_query(filters.regex("^vc_show$"))
async def vc_show_callback(client: Client, cq: CallbackQuery):
    if not await _gate(cq, cq.from_user.id):
        await cq.answer("🚫 Cheklangan.", show_alert=True)
        return
    await _refresh_menu(cq)
    await cq.answer()


@Client.on_callback_query(filters.regex("^vc_checkin$"))
async def vc_checkin_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    if not await _gate(cq, uid):
        await cq.answer("🚫 Cheklangan.", show_alert=True)
        return

    p = await db.get_vencoin_profile(uid)
    now = _now_ts()
    elapsed = now - int(p["last_checkin_ts"])

    if elapsed < 86400:
        await cq.answer(f"⏳ Keyingi bonusgacha: {_fmt_remaining(86400 - elapsed)} qoldi!", show_alert=True)
        return

    freezes_used = 0
    if elapsed < 172800:
        new_day = (int(p["streak_days"]) % 7) + 1
        freeze_note = ""
    elif elapsed < 259200 and int(p["streak_freezes"]) >= 1:
        new_day = (int(p["streak_days"]) % 7) + 1
        freezes_used = -1
        freeze_note = "❄️ Muzlatgich streakingizni saqlab qoldi!\n"
    else:
        new_day = 1
        freeze_note = ""

    try:
        mult = await db.get_plan_multiplier(uid)
    except Exception:
        mult = 1
    reward = _streak_reward(new_day) * mult
    await db.set_streak_state(uid, new_day, now, freezes_used)
    new_balance = await db.add_vencoin(uid, reward)

    mult_note = f" 🔥{mult}x" if mult > 1 else ""
    alert = (
        f"🎉 +{reward} VenCoin{mult_note}!\n"
        f"💰 Balans: {fmt_vc(new_balance)} 🪙\n"
        f"🔥 Streak: {new_day}-kun\n"
        f"{freeze_note}"
    )[:190]
    await cq.answer(alert, show_alert=True)
    await _refresh_menu(cq)


@Client.on_callback_query(filters.regex("^vc_buy_freeze$"))
async def vc_buy_freeze_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    if not await _gate(cq, uid):
        await cq.answer("🚫 Cheklangan.", show_alert=True)
        return
    p = await db.get_vencoin_profile(uid)
    is_vip = is_admin(uid)
    if not is_vip and int(p["streak_freezes"]) >= FREEZE_MAX:
        await cq.answer(f"❄️ Maksimum {FREEZE_MAX} ta muzlatgich!", show_alert=True)
        return
    if is_vip:
        # 👑 VIP/Admin: unlimited freezes, free of charge
        await db.set_streak_freezes(uid, int(p["streak_freezes"]) + 1)
        await cq.answer("👑 VIP: Cheksiz bepul muzlatgich olindi!", show_alert=True)
    else:
        new_balance = await db.spend_vencoin(uid, FREEZE_PRICE)
        if new_balance is None:
            await cq.answer(f"❌ Yetarli VenCoin yo'q! (−{FREEZE_PRICE} 🪙)", show_alert=True)
            return
        await db.set_streak_freezes(uid, int(p["streak_freezes"]) + 1)
        await cq.answer(f"❄️ Muzlatgich sotib olindi! Balans: {fmt_vc(new_balance)} 🪙", show_alert=True)
    await _refresh_menu(cq)


# ===================== Gifts =====================

async def _gift_menu_text(uid: int) -> str:
    p = await db.get_vencoin_profile(uid)
    return f"🎁 **Sovg'a yuborish**\n\n💰 Balansiz: **{fmt_vc(p['vencoin'])}** VenCoin\nQabul qiluvchini tanlang:"


@Client.on_callback_query(filters.regex("^vc_gift_start$"))
async def vc_gift_start_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    if not await _gate(cq, uid):
        await cq.answer("🚫 Cheklangan.", show_alert=True)
        return

    buttons = []
    today = datetime.now(TZ).date()
    try:
        bdays = await db.get_birthdays_for_mmdd(today.strftime("%d.%m"), today.year)
        for b in bdays[:8]:
            buttons.append([InlineKeyboardButton(
                f"🎂 {b.get('first_name') or b['user_id']}",
                callback_data=f"vc_gift_to_{b['user_id']}"
            )])
    except Exception as e:
        logger.warning(f"Birthday gift list failed: {e}")

    buttons.append([InlineKeyboardButton("✏️ Qo'lda kiritish", callback_data="vc_gift_manual")])
    buttons.append([InlineKeyboardButton("🔙 Orqaga", callback_data="vc_show")])

    await cq.message.edit_text(await _gift_menu_text(uid), reply_markup=InlineKeyboardMarkup(buttons))
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^vc_gift_to_(\d+)$"))
async def vc_gift_to_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    receiver = int(cq.matches[0].group(1))
    if receiver == uid:
        await cq.answer("❌ O'zingizga sovg'a yubora olmaysiz!", show_alert=True)
        return
    await _gift_pick(client, uid, receiver, cq.message)
    await cq.answer()


@Client.on_callback_query(filters.regex("^vc_gift_manual$"))
async def vc_gift_manual_callback(client: Client, cq: CallbackQuery):
    user_states[cq.from_user.id] = "vc_gift_target"
    await cq.message.edit_text(
        "🎁 **Qabul qiluvchini kiriting**\n\n`@username` yoki `user_id` yuboring:",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor qilish", callback_data="vc_gift_start")]])
    )
    await cq.answer()


async def _gift_pick(client: Client, uid: int, receiver: int, target_msg: Message, as_reply: bool = False):
    reach_err = await _check_reachable(client, receiver)
    if reach_err:
        if as_reply:
            await target_msg.reply_text(reach_err)
        else:
            await target_msg.edit_text(reach_err)
        return False
    try:
        priv = await db.get_privacy_settings(receiver)
        if not priv.get("allow_gifts", 1):
            if as_reply:
                await target_msg.reply_text("🚫 Bu foydalanuvchi sovg'a qabul qilmaydi.")
            else:
                await target_msg.edit_text("🚫 Bu foydalanuvchi sovg'a qabul qilmaydi.")
            return False
    except Exception:
        pass
    catalog = await db.get_gift_catalog()
    if not catalog:
        if as_reply:
            await target_msg.reply_text("❌ Sovg'alar katalogi bo'sh!")
        return False
    _pending_gifts[uid] = {"receiver": receiver, "ts": time.time()}
    buttons = [[InlineKeyboardButton(f"{g['emoji']} {g['name']} — {fmt_vc(g['price'])} 🪙", callback_data=f"vc_giftpick_{g['id']}")] for g in catalog]
    buttons.append([InlineKeyboardButton("🔙 Orqaga", callback_data="vc_gift_start")])
    text = f"🎁 Sovg'a tanlang:\n\nQabul qiluvchi: `{receiver}`"
    if as_reply:
        await target_msg.reply_text(text, reply_markup=InlineKeyboardMarkup(buttons))
    else:
        await target_msg.edit_text(text, reply_markup=InlineKeyboardMarkup(buttons))
    return True


@Client.on_callback_query(filters.regex(r"^vc_giftpick_(\d+)$"))
async def vc_giftpick_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    gift_id = int(cq.matches[0].group(1))
    pending = _pending_gifts.get(uid)
    if not pending or time.time() - pending.get("ts", 0) > 600:
        await cq.answer("❌ Sessiya eskirgan, qaytadan boshlang.", show_alert=True)
        return
    gift = await db.get_gift(gift_id)
    if not gift:
        await cq.answer("❌ Sovg'a topilmadi.", show_alert=True)
        return
    p = await db.get_vencoin_profile(uid)
    if _vc_round(p["vencoin"]) < _vc_round(gift["price"]):
        await cq.answer(f"❌ Balans yetarli emas! Kerak: {fmt_vc(gift['price'])} 🪙", show_alert=True)
        return
    pending["gift"] = gift
    user_states[uid] = f"vc_gift_msg|{gift['id']}"
    await cq.message.edit_text(
        f"✍️ <b>Sovg'a uchun izoh yozing</b> (ixtiyoriy — izohsiz yuborish uchun <code>-</code> yoki <code>.</code> yuboring)\n\n"
        f"{gift['emoji']} {gift['name']} — {fmt_vc(gift['price'])} 🪙\n"
        f"Qabul qiluvchi: <code>{pending['receiver']}</code>",
        parse_mode="html",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor qilish", callback_data="vc_gift_start")]])
    )
    await cq.answer()


async def _resolve_receiver(client: Client, raw: str):
    raw = (raw or "").strip()
    if raw.isdigit():
        return int(raw)
    uname = raw.lstrip("@")
    try:
        chat = await client.get_chat(uname)
        return chat.id
    except Exception:
        return None


async def _check_reachable(client: Client, receiver_id: int) -> Optional[str]:
    """Pre-check if receiver exists in known_users and bot can reach them.
    Returns error message if not reachable, None if OK."""
    known = await db.get_known_user(receiver_id)
    if not known:
        return "❌ Bu foydalanuvchi botga /start bosmagan yoki botni bloklagan. Unga sovg'a yuborib bo'lmaydi."
    try:
        await client.get_chat(receiver_id)
    except (UserIsBlocked, InputUserDeactivated, PeerIdInvalid, UserPrivacyRestricted):
        return "❌ Bu foydalanuvchi botga /start bosmagan yoki botni bloklagan. Unga sovg'a yuborib bo'lmaydi."
    except Exception:
        return "❌ Bu foydalanuvchi botga /start bosmagan yoki botni bloklagan. Unga sovg'a yuborib bo'lmaydi."
    return None


@Client.on_callback_query(filters.regex("^vc_history$"))
async def vc_history_callback(client: Client, cq: CallbackQuery):
    gifts = await db.get_user_gifts_received(cq.from_user.id, 10)
    if not gifts:
        text = "📜 Hozircha sovg'alar yo'q."
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="vc_show")]])
    else:
        lines = ["📜 **Sizga yuborilgan sovg'alar:**\n"]
        rows = []
        for g in gifts:
            emoji = g.get("gift_emoji") or "🎁"
            name = g.get("gift_name") or "Sovg'a"
            msg = (g.get("message") or "")[:80]
            status = g.get("status", "active")
            if status == "active":
                pct = await db.get_gift_convert_percent()
                preview = _vc_round(g.get("price_vc", 0) * pct / 100.0)
                lines.append(f"{emoji} **{name}** — `{g['sender_id']}`\n   _{msg}_\n   💰 {fmt_vc(g.get('price_vc', 0))} 🪙 → +{fmt_vc(preview)} 🪙")
                rows.append([InlineKeyboardButton(
                    f"🪙 Aylantirish (+{fmt_vc(preview)} 🪙)",
                    callback_data=f"vc_gift_convert_{g['id']}"
                )])
            else:
                lines.append(f"{emoji} **{name}** — `{g['sender_id']}` ✅ aylantirilgan (+{fmt_vc(g.get('converted_vc', 0))} 🪙)\n   _{msg}_")
        text = "\n".join(lines)
        rows.append([InlineKeyboardButton("🔙 Orqaga", callback_data="vc_show")])
        kb = InlineKeyboardMarkup(rows)
    await cq.message.edit_text(text, reply_markup=kb)
    await cq.answer()


@Client.on_callback_query(filters.regex("^vc_my_gifts$"))
async def vc_my_gifts_callback(client: Client, cq: CallbackQuery):
    """Show active gifts that can be converted to VenCoin."""
    uid = cq.from_user.id
    if not await _gate(cq, uid):
        await cq.answer("🚫 Cheklangan.", show_alert=True)
        return
    gifts = await db.get_active_gifts_for_user(uid, 20)
    if not gifts:
        await cq.message.edit_text(
            "🎁 **Sovg'alarim**\n\nHozircha aylantiriladigan sovg'alar yo'q.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="vc_show")]])
        )
        await cq.answer()
        return
    pct = await db.get_gift_convert_percent()
    lines = [f"🎁 **Sovg'alarim** (konvertatsiya: {pct}%)\n"]
    rows = []
    for g in gifts:
        emoji = g.get("gift_emoji") or "🎁"
        name = g.get("gift_name") or "Sovg'a"
        preview = g.get("converted_preview", 0)
        lines.append(f"{emoji} **{name}** — {fmt_vc(g.get('price_vc', 0))} 🪙 → +{fmt_vc(preview)} 🪙")
        rows.append([InlineKeyboardButton(
            f"🪙 Aylantirish (+{fmt_vc(preview)} 🪙)",
            callback_data=f"vc_gift_convert_{g['id']}"
        )])
    rows.append([InlineKeyboardButton("🔙 Orqaga", callback_data="vc_show")])
    await cq.message.edit_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(rows))
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^vc_gift_convert_(\d+)$"))
async def vc_gift_convert_callback(client: Client, cq: CallbackQuery):
    """Step 1: show conversion confirmation."""
    uid = cq.from_user.id
    if not await _gate(cq, uid):
        await cq.answer("🚫 Cheklangan.", show_alert=True)
        return
    gift_id = int(cq.matches[0].group(1))
    gifts = await db.get_user_gifts_received(uid, 50)
    gift = next((g for g in gifts if g["id"] == gift_id), None)
    if not gift:
        await cq.answer("❌ Sovg'a topilmadi.", show_alert=True)
        return
    if gift.get("status") != "active":
        await cq.answer("❌ Bu sovg'a allaqachon aylantirilgan.", show_alert=True)
        return
    pct = await db.get_gift_convert_percent()
    preview = _vc_round(gift.get("price_vc", 0) * pct / 100.0)
    emoji = gift.get("gift_emoji") or "🎁"
    name = gift.get("gift_name") or "Sovg'a"
    text = (
        f"🪙 **VenCoin'ga aylantirish**\n\n"
        f"{emoji} **{name}**\n"
        f"Sovg'a qiymati: {fmt_vc(gift.get('price_vc', 0))} 🪙\n"
        f"Konvertatsiya ({pct}%): **+{fmt_vc(preview)} 🪙**\n\n"
        f"Haqiqatan ham aylantirmoqchimisiz?"
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Ha, aylantirish", callback_data=f"vc_gift_convert_ok_{gift_id}")],
        [InlineKeyboardButton("❌ Bekor qilish", callback_data="vc_my_gifts")],
    ])
    await cq.message.edit_text(text, reply_markup=kb)
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^vc_gift_convert_ok_(\d+)$"))
async def vc_gift_convert_ok_callback(client: Client, cq: CallbackQuery):
    """Step 2: execute conversion."""
    uid = cq.from_user.id
    if not await _gate(cq, uid):
        await cq.answer("🚫 Cheklangan.", show_alert=True)
        return
    gift_id = int(cq.matches[0].group(1))
    ok, converted, err = await db.convert_gift_to_vencoin(gift_id, uid)
    if not ok:
        await cq.answer(f"❌ {err}", show_alert=True)
        return
    p = await db.get_vencoin_profile(uid)
    await cq.message.edit_text(
        f"✅ **Sovg'a muvaffaqiyatli aylantirildi!**\n\n"
        f"+{fmt_vc(converted)} 🪙 VenCoin\n"
        f"💰 Yangi balans: {fmt_vc(p['vencoin'])} 🪙",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Bosh menyu", callback_data="vc_show")]])
    )
    await cq.answer(f"✅ +{fmt_vc(converted)} 🪙", show_alert=True)
    try:
        from utils.log_group import send_admin_log
        await send_admin_log(client, "system", f"🪙 User `{uid}` sovg'a aylantirdi: +{fmt_vc(converted)} 🪙")
    except Exception:
        pass


@Client.on_message(filters.private & filters.text, group=-4)
async def vc_input_handler(client: Client, message: Message):
    uid = message.from_user.id
    text_raw = message.text or ""
    if text_raw.startswith("/"):
        raise ContinuePropagation
    state = user_states.get(uid, "")
    if not isinstance(state, str):
        raise ContinuePropagation

    if state == "vc_promo_code":
        user_states.pop(uid, None)
        code = text_raw.strip().upper()
        ok, res = await db.redeem_vc_promo(code, uid)
        if not ok:
            msgs = {
                "already": "🎟 Bu promokodni allaqachon ishlatgansiz!",
                "invalid": "❌ Promokod yaroqsiz, muddati o'tgan yoki limit tugagan.",
            }
            await message.reply_text(msgs.get(res, "❌ Xatolik."))
            return
        bal = await db.get_vencoin_profile(uid)
        await message.reply_text(f"🎉 Promokod qabul qilindi! **+{res}** 🪙\n💰 Balans: **{fmt_vc(bal['vencoin'])}** 🪙")
        try:
            from utils.log_group import send_admin_log
            await send_admin_log(client, "system", f"🎟 User `{uid}` promokod ishlatdi: `{code}` (+{res} 🪙)")
        except Exception:
            pass
        return

    if state == "vc_gift_target":
        receiver = await _resolve_receiver(client, text_raw)
        if not receiver:
            await message.reply_text("❌ Foydalanuvchi topilmadi. `@username` yoki `user_id` kiriting:")
            return
        if receiver == uid:
            await message.reply_text("❌ O'zingizga sovg'a yubora olmaysiz!")
            user_states.pop(uid, None)
            return
        user_states.pop(uid, None)
        await _gift_pick(client, uid, receiver, message, as_reply=True)
        return

    if state.startswith("vc_gift_hol_target|"):
        try:
            hid = int(state.split("|", 1)[1])
        except (ValueError, IndexError):
            user_states.pop(uid, None)
            return
        receiver = await _resolve_receiver(client, text_raw)
        if not receiver:
            await message.reply_text("❌ Foydalanuvchi topilmadi. `@username` yoki `user_id` kiriting:")
            return
        if receiver == uid:
            await message.reply_text("❌ O'zingizga sovg'a yubora olmaysiz!")
            user_states.pop(uid, None)
            return
        user_states.pop(uid, None)
        pend = _pending_gifts.get(uid) or {"ts": time.time()}
        pend["receiver"] = receiver
        pend["holiday_id"] = hid
        _pending_gifts[uid] = pend
        await _gift_pick(client, uid, receiver, message, as_reply=True)
        return

    if state == "vc_vc_target":
        receiver = await _resolve_receiver(client, text_raw)
        if not receiver:
            await message.reply_text("❌ Foydalanuvchi topilmadi. `@username` yoki `user_id` kiriting:")
            return
        if receiver == uid:
            await message.reply_text("❌ O'zingizga VenCoin yubora olmaysiz!")
            user_states.pop(uid, None)
            return
        reach_err = await _check_reachable(client, receiver)
        if reach_err:
            await message.reply_text(reach_err)
            user_states.pop(uid, None)
            return
        try:
            priv = await db.get_privacy_settings(receiver)
            if not priv.get("allow_gifts", 1):
                await message.reply_text("🚫 Bu foydalanuvchi sovg'a/transfer qabul qilmaydi.")
                user_states.pop(uid, None)
                return
        except Exception:
            pass
        user_states[uid] = f"vc_vc_amt|{receiver}"
        settings = await db.get_vc_transfer_settings()
        fee_pct = settings["fee_percent"]
        min_amt = settings["min_amount"]
        await message.reply_text(
            f"🪙 **VenCoin yuborish** → `{receiver}`\n\n"
            f"Qancha VenCoin yuborishni kiriting (min: **{fmt_vc(min_amt)}** 🪙):\n"
            f"_Komissiya: {fmt_vc(fee_pct)}% | Kasr sonlar ham mumkin (masalan 12.5)_"
        )
        return

    if state.startswith("vc_vc_amt|"):
        try:
            receiver = int(state.split("|", 1)[1])
        except (ValueError, IndexError):
            user_states.pop(uid, None)
            return
        # Parse fractional amount (support both . and , as decimal separator)
        raw_amt = text_raw.strip().replace(",", ".")
        try:
            amount = _vc_round(float(raw_amt))
        except (ValueError, TypeError):
            await message.reply_text("❌ Noto'g'ri format. Butun yoki kasr son yuboring (masalan `12` yoki `12.5`):")
            return
        settings = await db.get_vc_transfer_settings()
        min_amt = settings["min_amount"]
        fee_pct = settings["fee_percent"]
        if amount < min_amt or amount > 1000000:
            await message.reply_text(f"❌ Miqdor **{fmt_vc(min_amt)}** dan **1 000 000** gacha bo'lishi kerak! (siz kiritdingiz: {fmt_vc(amount)})")
            return
        user_states.pop(uid, None)
        p = await db.get_vencoin_profile(uid)
        is_vip = is_admin(uid)
        effective_fee_pct = 0.0 if is_vip else fee_pct
        fee_vc = _vc_round(amount * effective_fee_pct / 100.0)
        net_vc = _vc_round(amount - fee_vc)
        if net_vc < 0.01:
            net_vc = 0.01
            fee_vc = _vc_round(amount - net_vc)
        total_cost = amount
        commission_line = "👑 VIP (0 komissiya)" if is_vip else f"Komissiya ({fmt_vc(fee_pct)}%): **{fmt_vc(fee_vc)}** 🪙"
        # Encode amount as string in callback_data (supports fractional)
        amt_str = f"{amount:.2f}".rstrip("0").rstrip(".")
        kb = InlineKeyboardMarkup([
            [
                InlineKeyboardButton(f"✅ Yuborish ({fmt_vc(total_cost)} 🪙)", callback_data=f"vc_vcok|{receiver}|{amt_str}"),
                InlineKeyboardButton("❌ Bekor", callback_data="vc_show"),
            ]
        ])
        await message.reply_text(
            f"🪙 **Transfer tasdiqlash**\n\n"
            f"Qabul qiluvchi: `{receiver}`\n"
            f"Yuboriladi: **{fmt_vc(amount)}** 🪙\n"
            f"{commission_line}\n"
            f"Qabul qiluvchi oladi: **{fmt_vc(net_vc)}** 🪙\n"
            f"Jami yechiladi: **{fmt_vc(total_cost)}** 🪙\n"
            f"Qoladi: **{fmt_vc(_vc_round(p['vencoin']) - total_cost)}** 🪙\n\n"
            f"_ℹ️ Joriy o'tkazma komissiyasi: {fmt_vc(fee_pct)}% | Minimal o'tkazma: {fmt_vc(min_amt)} 🪙_",
            reply_markup=kb
        )
        return

    if state.startswith("vc_gift_msg|"):
        try:
            gift_id = int(state.split("|", 1)[1])
        except (ValueError, IndexError):
            user_states.pop(uid, None)
            return
        pending = _pending_gifts.get(uid)
        if not pending or "gift" not in pending or pending["gift"]["id"] != gift_id:
            user_states.pop(uid, None)
            await message.reply_text("❌ Sessiya eskirgan, qaytadan boshlang.")
            return
        receiver = pending["receiver"]
        gift = pending["gift"]
        _raw_note = text_raw.strip()
        if _raw_note in {"-", "."}:
            greet = ""
        else:
            greet = _raw_note[:500] or f"{gift['emoji']} {gift['name']}!"

        sender = message.from_user
        sender_name = sender.first_name or str(uid)

        holiday_name = None
        if pending.get("holiday_id"):
            try:
                h = await db.get_holiday(pending["holiday_id"])
                holiday_name = h["name"] if h else None
            except Exception:
                pass

        price_vc = _vc_round(gift["price"])
        convert_pct = await db.get_gift_convert_percent()
        converted_preview = _vc_round(price_vc * convert_pct / 100.0)

        # Stash everything needed for final delivery, then ask sender: public or anonymous
        pending["greet"] = greet
        pending["holiday_name"] = holiday_name
        pending["price_vc"] = price_vc
        pending["convert_pct"] = convert_pct
        pending["converted_preview"] = converted_preview
        user_states[uid] = f"vc_gift_mode|{gift_id}"

        mode_kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("👤 Ochiq yuborish", callback_data=f"vc_giftpub_{gift_id}")],
            [InlineKeyboardButton("🎭 Anonim yuborish", callback_data=f"vc_giftanon_{gift_id}")],
            [InlineKeyboardButton("❌ Bekor qilish", callback_data="vc_gift_start")],
        ])
        await message.reply_text(
            f"🎁 **{gift['emoji']} {gift['name']}** → `{receiver}`\n\n"
            f"Qanday yuborishni tanlang:",
            reply_markup=mode_kb
        )
        return

    raise ContinuePropagation


@Client.on_callback_query(filters.regex(r"^vc_gift(pub|anon)_(\d+)$"))
async def vc_gift_mode_callback(client: Client, cq: CallbackQuery):
    """Final gift delivery after sender picks public or anonymous mode."""
    uid = cq.from_user.id
    mode = cq.matches[0].group(1)
    gift_id = int(cq.matches[0].group(2))
    pending = _pending_gifts.get(uid)
    if not pending or "gift" not in pending or pending["gift"]["id"] != gift_id:
        await cq.answer("❌ Sessiya eskirgan, qaytadan boshlang.", show_alert=True)
        return
    receiver = pending.get("receiver")
    gift = pending["gift"]
    greet = pending.get("greet") or ""
    holiday_name = pending.get("holiday_name")
    price_vc = pending.get("price_vc") or _vc_round(gift["price"])
    converted_preview = pending.get("converted_preview")
    if converted_preview is None:
        try:
            converted_preview = _vc_round(price_vc * (await db.get_gift_convert_percent()) / 100.0)
        except Exception:
            converted_preview = price_vc
    sender = cq.from_user
    sender_name = sender.first_name or str(uid)
    is_anon = mode == "anon"

    gift_line = f"{gift['emoji']} <b>{html.escape(gift['name'])}</b>"
    note_line = f"✉️ {html.escape(greet)}" if greet else ""
    if holiday_name:
        hol = html.escape(holiday_name)
        if is_anon:
            sender_line = f"Sizga anonim tarzda <b>{hol}</b> bayrami uchun sovg'a yuborildi!"
        else:
            sender_line = (
                f'<a href="tg://user?id={uid}">{html.escape(sender_name)}</a> '
                f"sizga <b>{hol}</b> bayrami uchun sovg'a yubordi!"
            )
        saved_msg = f"{holiday_name} bayrami uchun sovg'a: {gift['name']}" + (f" — {greet}" if greet else "")
    else:
        if is_anon:
            sender_line = "Sizga anonim tarzda yuborildi!"
        else:
            sender_line = (
                f'<a href="tg://user?id={uid}">{html.escape(sender_name)}</a> sizga yubordi!'
            )
        saved_msg = greet or f"{gift['emoji']} {gift['name']}"

    receiver_text = f"🎁 <b>Sizga sovg'a!</b>\n\n{gift_line} — {sender_line}"
    if note_line:
        receiver_text += f"\n\n{note_line}"

    try:
        await client.send_message(receiver, receiver_text, parse_mode="html")
    except (UserIsBlocked, InputUserDeactivated, PeerIdInvalid, UserPrivacyRestricted):
        await cq.answer("❌ Xabar yuborib bo'lmadi (foydalanuvchi botni bloklagan). Mablag'ingiz to'liq qaytarildi.", show_alert=True)
        return
    except Exception as e:
        logger.warning(f"Gift delivery error ({receiver}): {e}")
        await cq.answer("❌ Xabar yuborib bo'lmadi (foydalanuvchi botni bloklagan). Mablag'ingiz to'liq qaytarildi.", show_alert=True)
        return

    new_balance = await db.spend_vencoin(uid, price_vc)
    if new_balance is None:
        await cq.answer(f"❌ Balans yetarli emas! Kerak: {fmt_vc(price_vc)} VenCoin", show_alert=True)
        return

    _pending_gifts.pop(uid, None)
    user_states.pop(uid, None)

    gift_record_id = None
    try:
        gift_record_id = await db.save_user_gift(
            uid, receiver, gift_id, saved_msg,
            gift_key=str(gift_id), gift_name=gift["name"], gift_emoji=gift["emoji"],
            price_vc=price_vc, is_anonymous=1 if is_anon else 0
        )
    except Exception as e:
        logger.warning(f"save_user_gift failed: {e}")

    if gift_record_id:
        convert_kb = InlineKeyboardMarkup([
            [InlineKeyboardButton(
                f"🪙 VenCoin'ga aylantirish (+{fmt_vc(converted_preview)} 🪙)",
                callback_data=f"vc_gift_convert_{gift_record_id}"
            )],
            [InlineKeyboardButton("🎁 Sovg'alarim", callback_data="vc_my_gifts")],
        ])
        try:
            await client.send_message(
                receiver,
                f"💡 Bu sovg'ani **{fmt_vc(converted_preview)} 🪙 VenCoin**'ga aylantirishingiz mumkin!",
                reply_markup=convert_kb
            )
        except Exception as e:
            logger.debug(f"Gift convert notify failed ({receiver}): {e}")

    mode_label = "🎭 Anonim" if is_anon else "👤 Ochiq"
    try:
        await cq.message.edit_text(
            f"✅ Sovg'a yuborildi! ({mode_label})\n\n"
            f"{gift['emoji']} **{gift['name']}** → `{receiver}`\n"
            f"💰 Balans: {fmt_vc(new_balance)} 🪙"
        )
    except Exception:
        await cq.message.reply_text(
            f"✅ Sovg'a yuborildi! ({mode_label})\n\n"
            f"{gift['emoji']} **{gift['name']}** → `{receiver}`\n"
            f"💰 Balans: {fmt_vc(new_balance)} 🪙"
        )
    await cq.answer("✅ Sovg'a yuborildi!")
    try:
        from utils.log_group import send_admin_log
        await send_admin_log(
            client, "transfer",
            f"🎁 {sender_name} (`{uid}`) → `{receiver}` [{'anonim' if is_anon else 'ochiq'}]\n"
            f"Sovg'a: {gift['emoji']} {gift['name']} ({fmt_vc(price_vc)} 🪙)\n"
            f"Xabar: {greet[:200]}"
        )
    except Exception:
        pass


@Client.on_callback_query(filters.regex(r"^gift_hol:(\d+)$"))
async def gift_hol_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    hid = int(cq.matches[0].group(1))
    h = await db.get_holiday(hid)
    if not h:
        await cq.answer("❌ Bayram topilmadi.", show_alert=True)
        return
    user_states[uid] = f"vc_gift_hol_target|{hid}"
    _pending_gifts[uid] = {"holiday_id": hid, "ts": time.time()}
    await cq.message.reply_text(
        f"🎉 **{h['name']}** bayrami uchun sovg'a yuborish\n\n"
        "Qabul qiluvchini kiriting (`@username` yoki `user_id`):",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor", callback_data="vc_show")]])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^vc_vc_start$"))
async def vc_vc_start_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    if not await _gate(cq, uid):
        await cq.answer("🚫 Cheklangan.", show_alert=True)
        return
    settings = await db.get_vc_transfer_settings()
    fee_pct = settings["fee_percent"]
    min_amt = settings["min_amount"]
    user_states[uid] = "vc_vc_target"
    await cq.message.edit_text(
        f"🪙 **VenCoin yuborish**\n\n"
        f"Qabul qiluvchini kiriting (`@username` yoki `user_id`):\n\n"
        f"_Komissiya: {fmt_vc(fee_pct)}% | Minimal o'tkazma: {fmt_vc(min_amt)} 🪙_",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor", callback_data="vc_show")]])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^vc_vcok\|(\d+)\|([0-9]+(?:\.[0-9]+)?)$"))
async def vc_vcok_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    receiver = int(cq.matches[0].group(1))
    amount = _vc_round(float(cq.matches[0].group(2)))
    settings = await db.get_vc_transfer_settings()
    fee_pct = settings["fee_percent"]
    min_amt = settings["min_amount"]
    is_vip = is_admin(uid)
    effective_fee_pct = 0.0 if is_vip else fee_pct
    fee_vc = _vc_round(amount * effective_fee_pct / 100.0)
    net_vc = _vc_round(amount - fee_vc)
    if net_vc < 0.01:
        net_vc = 0.01
        fee_vc = _vc_round(amount - net_vc)

    # Try delivery FIRST
    try:
        await client.send_message(
            receiver,
            f"🪙 **Sizga VenCoin keldi!**\n\n"
            f"+{fmt_vc(net_vc)} 🪙\n\n"
            f"_Yuborildi: {fmt_vc(amount)} 🪙 | Komissiya ({fmt_vc(fee_pct)}%): {fmt_vc(fee_vc)} 🪙_"
        )
    except (UserIsBlocked, InputUserDeactivated, PeerIdInvalid, UserPrivacyRestricted):
        await cq.answer("❌ Xabar yuborib bo'lmadi (foydalanuvchi botni bloklagan). Mablag'ingiz qaytarilmadi.", show_alert=True)
        return
    except Exception as e:
        logger.warning(f"Transfer delivery error ({receiver}): {e}")
        await cq.answer("❌ Xabar yuborib bo'lmadi (foydalanuvchi botni bloklagan). Mablag'ingiz qaytarilmadi.", show_alert=True)
        return

    # Delivery succeeded: do atomic transfer
    ok, sender_bal, recv_bal, fee_vc_db, net_vc_db = await db.transfer_vencoin(uid, receiver, amount, effective_fee_pct)
    if not ok:
        await cq.answer(f"❌ Balans yetarli emas! Kerak: {fmt_vc(amount)} 🪙", show_alert=True)
        return

    commission_line = "👑 VIP (0 komissiya)" if is_vip else f"Komissiya ({fmt_vc(fee_pct)}%): {fmt_vc(fee_vc)} 🪙 (🏦 g'azna)"
    await cq.message.edit_text(
        f"✅ **Transfer muvaffaqiyatli!**\n\n"
        f"Yuborildi: {fmt_vc(amount)} 🪙 → `{receiver}`\n"
        f"{commission_line}\n"
        f"Qabul qiluvchi oldi: {fmt_vc(net_vc)} 🪙\n"
        f"💰 Qolgan balans: {fmt_vc(sender_bal)} 🪙\n\n"
        f"_ℹ️ Joriy o'tkazma komissiyasi: {fmt_vc(fee_pct)}% | Minimal o'tkazma: {fmt_vc(min_amt)} 🪙_"
    )
    await cq.answer("✅ Yuborildi!", show_alert=False)

    try:
        from utils.log_group import send_admin_log
        await send_admin_log(
            client, "transfer",
            f"🪙 `{uid}` → `{receiver}`: **{fmt_vc(amount)}** VenCoin (komissiya {fmt_vc(fee_vc)} 🪙 🏦)"
        )
    except Exception:
        pass


# ===================== Promo Codes & Quests =====================

def _tashkent_today() -> str:
    return datetime.now(TZ).strftime("%Y-%m-%d")


async def _quest_verify(client: Client, uid: int, quest: dict) -> bool:
    """Verify quest completion condition for user."""
    qtype = quest.get("quest_type")
    tv = str(quest.get("target_value") or "").strip()
    try:
        if qtype == "channel":
            if not tv:
                return False
            member = await client.get_chat_member(tv, uid)
            status = getattr(member.status, "value", member.status)
            return str(status) in ("member", "administrator", "creator")
        if qtype == "gift":
            day_start = int(datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
            need = int(tv) if tv.isdigit() and int(tv) > 0 else 1
            return await db.count_user_gifts_today(uid, day_start) >= need
        if qtype == "utag":
            need = int(tv) if tv.isdigit() and int(tv) > 0 else 1
            p = await db.get_vencoin_profile(uid)
            return int(p.get("daily_utag_count", 0)) >= need
    except Exception as e:
        logger.warning(f"quest verify failed ({qtype}): {e}")
    return False


@Client.on_callback_query(filters.regex("^vc_promo$"))
async def vc_promo_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    if not await _gate(cq, uid):
        await cq.answer("🚫 Cheklangan.", show_alert=True)
        return
    user_states[uid] = "vc_promo_code"
    await cq.message.edit_text(
        "🎟 **Promokod kiritish**\n\nPromokod kodiotingizni yuboring (masalan `NEWYEAR25`):",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor", callback_data="vc_show")]])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^vc_quests$"))
async def vc_quests_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    if not await _gate(cq, uid):
        await cq.answer("🚫 Cheklangan.", show_alert=True)
        return
    quests = await db.list_quests(active_only=True)
    if not quests:
        await cq.message.edit_text(
            "🎯 **Vazifalar**\n\nHozircha faol vazifalar yo'q.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="vc_show")]])
        )
        await cq.answer()
        return
    today = _tashkent_today()
    lines = ["🎯 **Vazifalar**\n"]
    rows = []
    for q in quests:
        cdate = "once" if q["quest_type"] == "channel" else today
        done = await db.is_quest_done(q["id"], uid, cdate)
        mark = "✅" if done else "▫️"
        target = q.get("target_value") or ""
        tline = {"channel": f"Kanal: {target}", "gift": f"{target or 1} ta sovg'a yuborish", "utag": f"{target or 1} ta utag"}.get(q["quest_type"], q["quest_type"])
        lines.append(f"{mark} **{q['title']}** — +{q['reward']} 🪙\n   _{tline}_")
        if not done:
            rows.append([InlineKeyboardButton(f"🎁 Olish: {q['title'][:20]} (+{q['reward']}🪙)", callback_data=f"vc_qclaim_{q['id']}")])
    rows.append([InlineKeyboardButton("🔙 Orqaga", callback_data="vc_show")])
    await cq.message.edit_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(rows))
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^vc_qclaim_(\d+)$"))
async def vc_qclaim_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    if not await _gate(cq, uid):
        await cq.answer("🚫 Cheklangan.", show_alert=True)
        return
    try:
        qid = int(cq.matches[0].group(1))
    except Exception:
        await cq.answer("❌ Xatolik.", show_alert=True)
        return
    quests = await db.list_quests(active_only=True)
    quest = next((q for q in quests if q["id"] == qid), None)
    if not quest:
        await cq.answer("❌ Vazifa topilmadi.", show_alert=True)
        return
    cdate = "once" if quest["quest_type"] == "channel" else _tashkent_today()
    if await db.is_quest_done(qid, uid, cdate):
        await cq.answer("✅ Bu vazifa allaqachon bajarilgan!", show_alert=True)
        return
    if not await _quest_verify(client, uid, quest):
        await cq.answer("❌ Shart hali bajarilmagan. Avval vazifani bajaring!", show_alert=True)
        return
    done = await db.complete_quest(qid, uid, cdate)
    if not done:
        await cq.answer("✅ Bu vazifa allaqachon bajarilgan!", show_alert=True)
        return
    reward = int(quest["reward"])
    bal = await db.add_vencoin(uid, reward)
    await cq.answer(f"🎉 +{reward} VenCoin! Balans: {fmt_vc(bal)} 🪙", show_alert=True)
    try:
        await vc_quests_callback(client, cq)
    except Exception:
        pass
    try:
        from utils.log_group import send_admin_log
        await send_admin_log(client, "system", f"🎯 User `{uid}` vazifani bajardi: **{quest['title']}** (+{reward} 🪙)")
    except Exception:
        pass


# ---- Admin: promo & quest management ----

@Client.on_callback_query(filters.regex("^vc_adm_promo$"))
async def vc_adm_promo_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_promo(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    promos = await db.list_vc_promo_codes()
    lines = ["🎟 **VenCoin Promokodlari**\n"]
    rows = []
    for p in promos[:15]:
        status = "✅" if p["is_active"] else "⛔"
        lines.append(f"{status} `{p['code']}` — +{p['reward']} 🪙 ({p['used_count']}/{p['max_uses']})")
        rows.append([
            InlineKeyboardButton(("⛔" if p["is_active"] else "✅") + f" {p['code'][:10]}", callback_data=f"vc_adm_ptog_{p['id']}"),
            InlineKeyboardButton("🗑", callback_data=f"vc_adm_pdel_{p['id']}"),
        ])
    if len(promos) > 15:
        lines.append(f"... va yana {len(promos) - 15} ta")
    rows.append([InlineKeyboardButton("➕ Yangi promokod", callback_data="vc_adm_pnew")])
    rows.append([InlineKeyboardButton("🔙 VenCoin boshqaruv", callback_data="adm_vencoin")])
    await cq.message.edit_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(rows))
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^vc_adm_ptog_(\d+)$"))
async def vc_adm_ptog_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_promo(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    pid = int(cq.matches[0].group(1))
    promos = await db.list_vc_promo_codes()
    p = next((x for x in promos if x["id"] == pid), None)
    if p:
        await db.set_vc_promo_active(pid, not p["is_active"])
    await vc_adm_promo_callback(client, cq)


@Client.on_callback_query(filters.regex(r"^vc_adm_pdel_(\d+)$"))
async def vc_adm_pdel_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_promo(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    await db.delete_vc_promo_code(int(cq.matches[0].group(1)))
    await vc_adm_promo_callback(client, cq)


@Client.on_callback_query(filters.regex("^vc_adm_pnew$"))
async def vc_adm_pnew_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_promo(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    user_states[cq.from_user.id] = "vc_adm_pcode"
    await cq.message.edit_text(
        "🎟 Yangi promokod: **kod**ni yuboring (katta harf, masalan `NEWYEAR`):",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor", callback_data="vc_adm_promo")]])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^vc_adm_quests$"))
async def vc_adm_quests_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_promo(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    quests = await db.list_quests(active_only=False)
    lines = ["🎯 **Vazifalar boshqaruvi**\n"]
    rows = []
    for q in quests[:15]:
        status = "✅" if q["is_active"] else "⛔"
        lines.append(f"{status} `{q['id']}` {q['title'][:30]} — +{q['reward']} 🪙 ({q['quest_type']}: {q.get('target_value') or '-'})")
        rows.append([InlineKeyboardButton(f"🗑 {q['title'][:18]}", callback_data=f"vc_adm_qdel_{q['id']}")])
    if not quests:
        lines.append("Hozircha vazifalar yo'q.")
    rows.append([InlineKeyboardButton("➕ Yangi vazifa", callback_data="vc_adm_qnew")])
    rows.append([InlineKeyboardButton("🔙 VenCoin boshqaruv", callback_data="adm_vencoin")])
    await cq.message.edit_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(rows))
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^vc_adm_qdel_(\d+)$"))
async def vc_adm_qdel_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_promo(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    await db.delete_quest(int(cq.matches[0].group(1)))
    await vc_adm_quests_callback(client, cq)


@Client.on_callback_query(filters.regex("^vc_adm_qnew$"))
async def vc_adm_qnew_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_promo(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    user_states[cq.from_user.id] = "vc_adm_qtitle"
    await cq.message.edit_text(
        "🎯 Yangi vazifa: **nomini** yuboring (masalan `Kanalga a'zo bo'lish`):",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor", callback_data="vc_adm_quests")]])
    )
    await cq.answer()


# ===================== Admin =====================

@Client.on_callback_query(filters.regex("^adm_vencoin$"))
async def adm_vencoin_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_vencoin(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    gifts = await db.get_gift_catalog()
    gift_pct = await db.get_gift_convert_percent()
    transfer_settings = await db.get_vc_transfer_settings()
    lines = [
        "🪙 **VenCoin & Sovg'alar boshqaruvi**\n",
        "⚙️ **Iqtisodiyot sozlamalari:**",
        f"• 🎁 Sovg'a konvertatsiya: **{gift_pct}%**",
        f"• 💸 O'tkazma komissiyasi: **{fmt_vc(transfer_settings['fee_percent'])}%**",
        f"• 📉 Minimal o'tkazma: **{fmt_vc(transfer_settings['min_amount'])}** 🪙",
        "",
        "🎁 **Katalog:**",
    ]
    for g in gifts:
        lines.append(f"• `{g['id']}` {g['emoji']} {g['name']} — {fmt_vc(g['price'])} 🪙")
    kb_rows = [
        [InlineKeyboardButton("➕ Sovg'a qo'shish", callback_data="vc_adm_gift_add"),
         InlineKeyboardButton("✏️ Balans o'zgartirish", callback_data="vc_adm_bal")],
        [InlineKeyboardButton("👑 VIP VenCoin olish (+10,000)", callback_data="vc_adm_vip")],
        [
            InlineKeyboardButton("🎁 Sovg'a konvertatsiya foizi (%)", callback_data="vc_adm_set_gift_pct"),
            InlineKeyboardButton("💸 O'tkazma komissiyasi (%)", callback_data="vc_adm_set_fee_pct"),
        ],
        [
            InlineKeyboardButton("📉 Minimal o'tkazma miqdori (🪙)", callback_data="vc_adm_set_min_amt"),
        ],
        [
            InlineKeyboardButton("🎟 Promokodlar", callback_data="vc_adm_promo"),
            InlineKeyboardButton("🎯 Vazifalar", callback_data="vc_adm_quests"),
        ],
        *[[InlineKeyboardButton(f"🗑 {g['name'][:15]}", callback_data=f"vc_adm_gdel_{g['id']}")] for g in gifts],
        [InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")],
    ]
    await cq.message.edit_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(kb_rows))
    await cq.answer()


@Client.on_callback_query(filters.regex("^vc_adm_vip$"))
async def vc_adm_vip_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_vencoin(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    uid = cq.from_user.id
    await db.add_vencoin(uid, 10000)
    p = await db.get_vencoin_profile(uid)
    await cq.answer(f"👑 VIP VenCoin +10,000! Balans: {fmt_vc(p['vencoin'])} 🪙", show_alert=True)
    await adm_vencoin_callback(client, cq)
    try:
        from utils.log_group import send_admin_log
        await send_admin_log(
            client, "system",
            f"👑 Admin `{uid}` VIP VenCoin oldi (+10,000 🪙)"
        )
    except Exception:
        pass


@Client.on_callback_query(filters.regex(r"^vc_adm_gdel_(\d+)$"))
async def vc_adm_gdel_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_vencoin(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    gid = int(cq.matches[0].group(1))
    await db.delete_gift(gid)
    await adm_vencoin_callback(client, cq)


@Client.on_callback_query(filters.regex("^vc_adm_gift_add$"))
async def vc_adm_gift_add_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_vencoin(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    _pending_gifts[cq.from_user.id] = {"admin_gift": True, "ts": time.time()}
    user_states[cq.from_user.id] = "vc_adm_gname"
    await cq.message.edit_text("➕ Yangi sovg'a: **nom**ini yuboring (masalan `🌹 Atirgul`):",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor", callback_data="adm_vencoin")]]))
    await cq.answer()


@Client.on_callback_query(filters.regex("^vc_adm_bal$"))
async def vc_adm_bal_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_vencoin(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    user_states[cq.from_user.id] = "vc_adm_bal_uid"
    await cq.message.edit_text("💰 Balans o'zgartirish: **user_id** yuboring:",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor", callback_data="adm_vencoin")]]))
    await cq.answer()


@Client.on_callback_query(filters.regex("^vc_adm_set_gift_pct$"))
async def vc_adm_set_gift_pct_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_vencoin(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    current = await db.get_gift_convert_percent()
    user_states[cq.from_user.id] = "vc_adm_gift_pct"
    await cq.message.edit_text(
        f"🎁 **Sovg'a konvertatsiya foizi**\n\nJoriy: **{current}%**\n\nYangi foizni yuboring (1-99):",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor", callback_data="adm_vencoin")]])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^vc_adm_set_fee_pct$"))
async def vc_adm_set_fee_pct_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_vencoin(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    settings = await db.get_vc_transfer_settings()
    current = settings["fee_percent"]
    user_states[cq.from_user.id] = "vc_adm_fee_pct"
    await cq.message.edit_text(
        f"💸 **O'tkazma komissiyasi (%)**\n\nJoriy: **{fmt_vc(current)}%**\n\nYangi foizni yuboring (0-50):",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor", callback_data="adm_vencoin")]])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^vc_adm_set_min_amt$"))
async def vc_adm_set_min_amt_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_vencoin(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    settings = await db.get_vc_transfer_settings()
    current = settings["min_amount"]
    user_states[cq.from_user.id] = "vc_adm_min_amt"
    await cq.message.edit_text(
        f"📉 **Minimal o'tkazma miqdori (🪙)**\n\nJoriy: **{fmt_vc(current)}** 🪙\n\nYangi miqdorni yuboring (masalan `1`, `0.5`, `5`):",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor", callback_data="adm_vencoin")]])
    )
    await cq.answer()


def _vc_admin_msg_filter(_, __, message: Message):
    return message.from_user and is_admin(message.from_user.id)


_vc_admin_msg = filters.create(_vc_admin_msg_filter)


@Client.on_message(filters.private & filters.text & _vc_admin_msg, group=-3)
async def vc_admin_input_handler(client: Client, message: Message):
    uid = message.from_user.id
    text = (message.text or "").strip()
    if text.startswith("/"):
        raise ContinuePropagation
    state = user_states.get(uid, "")
    if not isinstance(state, str) or not is_admin(uid):
        raise ContinuePropagation

    # granular permission gate for admin input states
    if state.startswith(("vc_adm_p", "vc_adm_q")):
        if not await can_manage_promo(uid):
            user_states.pop(uid, None)
            await message.reply_text("⛔ Sizda bu bo'lim uchun ruxsat yo'q!")
            return
    elif state.startswith("vc_adm_"):
        if not await can_manage_vencoin(uid):
            user_states.pop(uid, None)
            await message.reply_text("⛔ Sizda bu bo'lim uchun ruxsat yo'q!")
            return

    if state == "vc_adm_bal_uid":
        if not text.isdigit():
            await message.reply_text("❌ Raqam (user_id) yuboring:")
            return
        user_states[uid] = f"vc_adm_bal_amt|{text}"
        await message.reply_text(f"User `{text}` uchun miqdorni yuboring (`+50` qo'shish, `-20` ayirish):")
        return

    if state == "vc_adm_gift_pct":
        try:
            pct = int(float(text.replace(",", ".")))
        except (ValueError, TypeError):
            await message.reply_text("❌ Butun son yuboring (1-99):")
            return
        if pct < 1 or pct > 99:
            await message.reply_text("❌ 1 dan 99 gacha bo'lishi kerak!")
            return
        await db.set_gift_convert_percent(pct)
        user_states.pop(uid, None)
        await message.reply_text(f"✅ Sovg'a konvertatsiya foizi yangilandi: **{pct}%**")
        try:
            from utils.log_group import send_admin_log
            await send_admin_log(client, "system", f"⚙️ Admin `{uid}` sovg'a konvertatsiya foizini o'zgartirdi: {pct}%")
        except Exception:
            pass
        return

    if state == "vc_adm_fee_pct":
        try:
            pct = float(text.replace(",", "."))
        except (ValueError, TypeError):
            await message.reply_text("❌ Raqam yuboring (0-50):")
            return
        if pct < 0 or pct > 50:
            await message.reply_text("❌ 0 dan 50 gacha bo'lishi kerak!")
            return
        await db.set_vc_transfer_fee_percent(pct)
        user_states.pop(uid, None)
        await message.reply_text(f"✅ O'tkazma komissiyasi yangilandi: **{fmt_vc(pct)}%**")
        try:
            from utils.log_group import send_admin_log
            await send_admin_log(client, "system", f"⚙️ Admin `{uid}` o'tkazma komissiyasini o'zgartirdi: {fmt_vc(pct)}%")
        except Exception:
            pass
        return

    if state == "vc_adm_min_amt":
        try:
            amt = _vc_round(float(text.replace(",", ".")))
        except (ValueError, TypeError):
            await message.reply_text("❌ Raqam yuboring (masalan `1`, `0.5`, `5`):")
            return
        if amt < 0.01:
            await message.reply_text("❌ Minimal miqdor 0.01 dan katta bo'lishi kerak!")
            return
        await db.set_vc_transfer_min_amount(amt)
        user_states.pop(uid, None)
        await message.reply_text(f"✅ Minimal o'tkazma miqdori yangilandi: **{fmt_vc(amt)}** 🪙")
        try:
            from utils.log_group import send_admin_log
            await send_admin_log(client, "system", f"⚙️ Admin `{uid}` minimal o'tkazma miqdorini o'zgartirdi: {fmt_vc(amt)} 🪙")
        except Exception:
            pass
        return

    if state.startswith("vc_adm_bal_amt|"):
        try:
            target = int(state.split("|", 1)[1])
        except ValueError:
            user_states.pop(uid, None)
            return
        raw_amt = text.replace(",", ".")
        try:
            amount = _vc_round(float(raw_amt))
        except (ValueError, TypeError):
            await message.reply_text("❌ `+50.5` yoki `-20` ko'rinishida yuboring:")
            return
        if amount >= 0:
            await db.add_vencoin(target, amount)
        else:
            res = await db.spend_vencoin(target, -amount)
            if res is None:
                user_states.pop(uid, None)
                await message.reply_text("❌ Balans yetarli emas!")
                return
        user_states.pop(uid, None)
        bal = await db.get_vencoin_profile(target)
        await message.reply_text(f"✅ Balans yangilandi. User `{target}`: **{fmt_vc(bal['vencoin'])}** 🪙")
        try:
            from utils.log_group import send_admin_log
            await send_admin_log(client, "system", f"⚖️ Admin `{uid}` User `{target}` VenCoin balansini o'zgartirdi: {amount:+.2f}")
        except Exception:
            pass
        return

    if state == "vc_adm_gname":
        _pending_gifts[uid] = _pending_gifts.get(uid) or {"ts": time.time()}
        _pending_gifts[uid]["gname"] = text[:50]
        user_states[uid] = "vc_adm_gemoji"
        await message.reply_text("Endi **emojini** yuboring (masalan `🌹`):")
        return

    if state == "vc_adm_gemoji":
        pend = _pending_gifts.get(uid)
        if not pend or "gname" not in pend:
            user_states.pop(uid, None)
            return
        pend["gemoji"] = text[:8] or "🎁"
        user_states[uid] = "vc_adm_gprice"
        await message.reply_text("Endi **narxni** yuboring (butun son, masalan `15`):")
        return

    if state == "vc_adm_gprice":
        pend = _pending_gifts.get(uid)
        if not pend or "gname" not in pend:
            user_states.pop(uid, None)
            return
        try:
            price = _vc_round(float(text.replace(",", ".")))
        except (ValueError, TypeError):
            await message.reply_text("❌ Musbat son yuboring (masalan `15` yoki `12.5`):")
            return
        if price <= 0:
            await message.reply_text("❌ Musbat son yuboring:")
            return
        name = pend["gname"]
        emoji = pend.get("gemoji", "🎁")
        # name may already contain emoji prefix; keep as typed
        await db.add_gift(name, emoji, price)
        _pending_gifts.pop(uid, None)
        user_states.pop(uid, None)
        await message.reply_text(f"✅ Sovg'a qo'shildi: {emoji} {name} — {fmt_vc(price)} 🪙")
        return

    # ---- Promo code creation flow ----
    if state == "vc_adm_pcode":
        code = text_raw.strip().upper()[:32]
        if not re.fullmatch(r"[A-Z0-9_\-]{3,32}", code):
            await message.reply_text("❌ Kod 3-32 belgi, faqat harf/rakam/`_`/`-`. Qayta yuboring:")
            return
        user_states[uid] = f"vc_adm_preward|{code}"
        await message.reply_text(f"🎟 `{code}` uchun **mukofot miqdorini** yuboring (masalan `50`):")
        return

    if state.startswith("vc_adm_preward|"):
        try:
            code = state.split("|", 1)[1]
        except IndexError:
            user_states.pop(uid, None)
            return
        if not text_raw.isdigit() or int(text_raw) <= 0:
            await message.reply_text("❌ Musbat butun son yuboring:")
            return
        user_states[uid] = f"vc_adm_pmax|{code}|{int(text_raw)}"
        await message.reply_text("Endi **maksimal ishlatish sonini** yuboring (masalan `100`):")
        return

    if state.startswith("vc_adm_pmax|"):
        parts = state.split("|")
        if len(parts) != 3:
            user_states.pop(uid, None)
            return
        _, code, reward = parts
        if not text_raw.isdigit() or int(text_raw) <= 0:
            await message.reply_text("❌ Musbat butun son yuboring:")
            return
        ok = await db.create_vc_promo_code(code, int(reward), int(text_raw))
        user_states.pop(uid, None)
        if ok:
            await message.reply_text(f"✅ Promokod yaratildi: `{code}` — +{reward} 🪙 (max {text_raw})")
            try:
                from utils.log_group import send_admin_log
                await send_admin_log(client, "system", f"🎟 Admin `{uid}` promokod yaratdi: `{code}` +{reward}🪙 x{text_raw}")
            except Exception:
                pass
        else:
            await message.reply_text("❌ Kod allaqachon mavjud yoki noto'g'ri format.")
        return

    # ---- Quest creation flow ----
    if state == "vc_adm_qtitle":
        title = text_raw.strip()[:200]
        if len(title) < 3:
            await message.reply_text("❌ Kamida 3 belgi. Qayta yuboring:")
            return
        user_states[uid] = f"vc_adm_qtype|{title}"
        await message.reply_text(
            "Vazifa turini tanlang:\n"
            "• `channel` — kanalga a'zo bo'lish\n"
            "• `gift` — sovg'a yuborish\n"
            "• `utag` — utag bajarish"
        )
        return

    if state.startswith("vc_adm_qtype|"):
        parts = state.split("|", 1)
        title = parts[1] if len(parts) > 1 else ""
        qtype = text_raw.strip().lower()
        if qtype not in ("channel", "gift", "utag"):
            await message.reply_text("❌ `channel`, `gift` yoki `utag` yozing:")
            return
        user_states[uid] = f"vc_adm_qtarget|{title}|{qtype}"
        hint = "Kanal `@username` yoki `chat_id`:" if qtype == "channel" else "Maqsad soni (masalan `1` yoki `5`):"
        await message.reply_text(hint)
        return

    if state.startswith("vc_adm_qtarget|"):
        parts = state.split("|")
        if len(parts) != 3:
            user_states.pop(uid, None)
            return
        _, title, qtype = parts
        target = text_raw.strip()
        if qtype == "channel":
            if not target:
                await message.reply_text("❌ Kanal username/id kiriting:")
                return
        elif not target.isdigit() or int(target) <= 0:
            await message.reply_text("❌ Musbat butun son yuboring:")
            return
        user_states[uid] = f"vc_adm_qreward|{title}|{qtype}|{target}"
        await message.reply_text("Endi **mukofot miqdorini** yuboring (🪙):")
        return

    if state.startswith("vc_adm_qreward|"):
        parts = state.split("|")
        if len(parts) != 4 or not text_raw.isdigit() or int(text_raw) <= 0:
            user_states.pop(uid, None)
            await message.reply_text("❌ Noto'g'ri ma'lumot, qaytadan boshlang.")
            return
        _, title, qtype, target = parts
        qid = await db.create_quest(title, qtype, target, int(text_raw))
        user_states.pop(uid, None)
        if qid:
            await message.reply_text(f"✅ Vazifa yaratildi (`#{qid}`): {title} — +{text_raw} 🪙")
            try:
                from utils.log_group import send_admin_log
                await send_admin_log(client, "system", f"🎯 Admin `{uid}` vazifa yaratdi: {title} (+{text_raw}🪙, {qtype})")
            except Exception:
                pass
        else:
            await message.reply_text("❌ Vazifa yaratilmadi.")
        return

    raise ContinuePropagation

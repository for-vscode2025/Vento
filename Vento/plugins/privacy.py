import logging
import re
import time

from pyrogram import Client, filters, ContinuePropagation
from pyrogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton

from config import user_states, is_admin
import database as db
from utils.log_group import send_admin_log, get_support_group_id

logger = logging.getLogger(__name__)

_touch_cache = {}
TOUCH_THROTTLE = 60

_PRIVACY_FLAGS = [
    ("allow_gifts", "🎁 Sovg'alar qabul qilish", "priv_gifts"),
    ("notify_holidays", "🎉 Bayram bildirishnomalari", "priv_holidays"),
    ("public_birthday", "🎂 Tug'ilgan kun (ochiq)", "priv_bday"),
]


async def _touch_user(uid: int):
    now = time.time()
    last = _touch_cache.get(uid, 0)
    if now - last < TOUCH_THROTTLE:
        return
    _touch_cache[uid] = now
    if len(_touch_cache) > 20000:
        for k in list(_touch_cache)[:5000]:
            _touch_cache.pop(k, None)
    try:
        await db.touch_user_active(uid)
    except Exception:
        pass


@Client.on_message(filters.private, group=-25)
async def activity_touch_message(client: Client, message: Message):
    try:
        if message.from_user:
            await _touch_user(message.from_user.id)
    except Exception:
        pass
    raise ContinuePropagation


@Client.on_callback_query(group=-25)
async def activity_touch_callback(client: Client, cq: CallbackQuery):
    try:
        if cq.from_user:
            await _touch_user(cq.from_user.id)
    except Exception:
        pass
    raise ContinuePropagation


# ===================== Privacy menu =====================

async def _privacy_text(uid: int) -> str:
    p = await db.get_privacy_settings(uid)
    return (
        "🔒 **Maxfiylik va Sozlamalar**\n\n"
        f"🎁 Sovg'alar: {'✅ Qabul qilaman' if p['allow_gifts'] else '❌ Yopiq'}\n"
        f"🎉 Bayramlar: {'✅ Xabar olaman' if p['notify_holidays'] else '❌ O‘chirilgan'}\n"
        f"🎂 Tug'ilgan kun: {'✅ Ochiq' if p['public_birthday'] else '❌ Yopiq'}"
    )


def _privacy_kb(p: dict) -> InlineKeyboardMarkup:
    def _mark(v):
        return "✅" if v else "❌"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"{_mark(p['allow_gifts'])} 🎁 Sovg'alar", callback_data="priv_toggle_allow_gifts")],
        [InlineKeyboardButton(f"{_mark(p['notify_holidays'])} 🎉 Bayram xabarlari", callback_data="priv_toggle_notify_holidays")],
        [InlineKeyboardButton(f"{_mark(p['public_birthday'])} 🎂 Tug'ilgan kun", callback_data="priv_toggle_public_birthday")],
        [InlineKeyboardButton("🔙 Bosh menyu", callback_data="menu_main")],
    ])


async def show_privacy(client: Client, message: Message):
    uid = message.from_user.id
    p = await db.get_privacy_settings(uid)
    await message.reply_text(await _privacy_text(uid), reply_markup=_privacy_kb(p))


@Client.on_callback_query(filters.regex("^priv_show$"))
async def priv_show_callback(client: Client, cq: CallbackQuery):
    p = await db.get_privacy_settings(cq.from_user.id)
    await cq.message.edit_text(await _privacy_text(cq.from_user.id), reply_markup=_privacy_kb(p))
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^priv_toggle_(allow_gifts|notify_holidays|public_birthday)$"))
async def priv_toggle_callback(client: Client, cq: CallbackQuery):
    flag = cq.matches[0].group(1)
    p = await db.get_privacy_settings(cq.from_user.id)
    new_val = 0 if p.get(flag) else 1
    await db.set_privacy_flag(cq.from_user.id, flag, new_val)
    p2 = await db.get_privacy_settings(cq.from_user.id)
    await cq.message.edit_text(await _privacy_text(cq.from_user.id), reply_markup=_privacy_kb(p2))
    await cq.answer("✅ Yangilandi" if new_val else "❌ O‘chirildi")


# ===================== Admin: Support / Log Group =====================

@Client.on_callback_query(filters.regex("^adm_loggroup$"))
async def adm_loggroup_callback(client: Client, cq: CallbackQuery):
    if not is_admin(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    gid = await get_support_group_id()
    text = (
        "📢 **Support / Log Guruh**\n\n"
        f"📍 Joriy guruh: `{gid}`\n\n"
        "O'rnatish uchun:\n"
        "1. Kerakli guruhga botni qo'shing (admin huquqi bilan)\n"
        "2. Guruh ichida `/setlog` yozing\n"
        "yoki pastdagi tugma orqali ID kiriting:"
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✏️ Guruh ID'sini kiritish", callback_data="adm_loggid_set")],
        [InlineKeyboardButton("🧪 Ulanishni tekshirish", callback_data="adm_loggid_test")],
        [InlineKeyboardButton("🔌 Uzish", callback_data="adm_loggid_unlink")],
        [InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")],
    ])
    await cq.message.edit_text(text, reply_markup=kb)
    await cq.answer()


@Client.on_callback_query(filters.regex("^adm_loggid_set$"))
async def adm_loggid_set_callback(client: Client, cq: CallbackQuery):
    if not is_admin(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    user_states[cq.from_user.id] = "adm_loggid_input"
    await cq.message.edit_text(
        "📢 Log guruhi ID'sini yuboring (`-100...` format):",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor", callback_data="adm_loggroup")]])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^adm_loggid_test$"))
async def adm_loggid_test_callback(client: Client, cq: CallbackQuery):
    if not is_admin(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    await send_admin_log(client, "system", "🧪 **Test:** Log guruhi ulanishi ishlayapti! ✅")
    await cq.answer("Test xabari yuborildi (agar guruh sozlangan bo'lsa).", show_alert=True)


@Client.on_callback_query(filters.regex("^adm_loggid_unlink$"))
async def adm_loggid_unlink_callback(client: Client, cq: CallbackQuery):
    if not is_admin(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    await db.set_system_stat("support_group_id", "")
    await cq.answer("❌ Log guruhi uzildi.", show_alert=True)
    await adm_loggroup_callback(client, cq)


@Client.on_message(filters.group & filters.command("setlog"))
async def setlog_command(client: Client, message: Message):
    uid = message.from_user.id if message.from_user else 0
    if not is_admin(uid):
        await message.reply_text("❌ Ruxsat yo'q.")
        return
    chat_id = message.chat.id
    await db.set_system_stat("support_group_id", str(chat_id))
    await message.reply_text(f"✅ Log guruhi o'rnatildi: `{chat_id}`")
    await send_admin_log(client, "system", "📢 **Log guruhi o'rnatildi!** Admin bildirishnomalari shu yerga keladi.")


@Client.on_message(filters.private & filters.text, group=-3)
async def privacy_admin_input(client: Client, message: Message):
    uid = message.from_user.id
    text = (message.text or "").strip()
    if text.startswith("/"):
        raise ContinuePropagation
    state = user_states.get(uid, "")
    if state != "adm_loggid_input" or not is_admin(uid):
        raise ContinuePropagation
    if not re.fullmatch(r"-?\d{5,}", text):
        await message.reply_text("❌ To'g'ri guruh ID kiriting (`-100...`):")
        return
    await db.set_system_stat("support_group_id", text)
    user_states.pop(uid, None)
    await message.reply_text(f"✅ Log guruhi saqlandi: `{text}`")
    await send_admin_log(client, "system", "📢 **Log guruhi yangilandi!**")

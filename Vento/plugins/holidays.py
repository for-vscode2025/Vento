import asyncio
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from pyrogram import Client, filters, ContinuePropagation
from pyrogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from pyrogram.errors import FloodWait

from config import user_states, can_manage_vencoin
import database as db

logger = logging.getLogger(__name__)

TZ = timezone(timedelta(hours=5))  # Asia/Tashkent (UTC+5, no DST)
BROADCAST_CONCURRENCY = 20
BROADCAST_BATCH = 40
DRAFT_TTL = 900

_user_drafts = {}
_last_scheduler_date = None
_scheduler_wake = asyncio.Event()  # set by admin add/edit/delete to wake scheduler immediately


def _now() -> datetime:
    return datetime.now(TZ)


def _purge_drafts() -> None:
    now = time.time()
    for uid in [u for u, d in _user_drafts.items() if now - d.get("ts", 0) > DRAFT_TTL]:
        _user_drafts.pop(uid, None)


def _parse_birthday(text: str):
    text = (text or "").strip()
    m = re.fullmatch(r"(\d{1,2})\.(\d{1,2})(?:\.(\d{4}))?", text)
    if not m:
        return None
    d, mo, y = int(m.group(1)), int(m.group(2)), m.group(3)
    if not (1 <= mo <= 12 and 1 <= d <= 31):
        return None
    if y:
        return f"{d:02d}.{mo:02d}.{int(y)}"
    return f"{d:02d}.{mo:02d}"


def _next_occurrence(date_str: str, today):
    """Next occurrence date for 'DD.MM' or 'DD.MM.YYYY'. Returns (date, days_left) or None."""
    parts = (date_str or "").split(".")
    if len(parts) < 2:
        return None
    try:
        d, mo = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if len(parts) == 3:
        try:
            y = int(parts[2])
        except ValueError:
            return None
        try:
            dt = datetime(y, mo, d).date()
        except ValueError:
            return None
        if dt < today:
            return None
        return dt, (dt - today).days
    for year in (today.year, today.year + 1):
        try:
            dt = datetime(year, mo, d).date()
        except ValueError:
            return None
        if dt >= today:
            return dt, (dt - today).days
    return None


def _fmt_days(days: int) -> str:
    if days == 0:
        return "Bugun! 🎉"
    if days == 1:
        return "Ertaga! ⏳"
    return f"{days} kundan so'ng"


async def broadcast_text(client: Client, text: str, user_ids=None, markup=None) -> tuple:
    """Rate-limited batched broadcast. Never blocks the event loop."""
    if user_ids is None:
        users = await db.get_all_users()
        user_ids = [u["user_id"] for u in users]
    user_ids = [int(u) for u in user_ids]
    if not user_ids:
        return 0, 0

    sem = asyncio.Semaphore(BROADCAST_CONCURRENCY)
    sent = 0
    failed = 0

    async def _send(uid: int):
        nonlocal sent, failed
        async with sem:
            try:
                await client.send_message(uid, text, reply_markup=markup)
                sent += 1
            except FloodWait as e:
                await asyncio.sleep(min(int(e.value), 120))
                try:
                    await client.send_message(uid, text, reply_markup=markup)
                    sent += 1
                except Exception:
                    failed += 1
            except Exception:
                failed += 1

    for i in range(0, len(user_ids), BROADCAST_BATCH):
        await asyncio.gather(*(_send(u) for u in user_ids[i:i + BROADCAST_BATCH]))
    return sent, failed


async def _build_menu_text(uid: int) -> str:
    today = _now().date()

    bday_info = await db.get_user_birthday(uid)
    bday_block = ""
    if bday_info and bday_info.get("birthday"):
        nxt = _next_occurrence(bday_info["birthday"], today)
        if nxt:
            dt, days = nxt
            bday_block = (
                f"🎂 **Sizning tug'ilgan kuningiz:** `{bday_info['birthday']}`\n"
                f"📅 Keyingi: **{dt.strftime('%d.%m.%Y')}** — {_fmt_days(days)}\n"
            )
        else:
            bday_block = f"🎂 **Sizning tug'ilgan kuningiz:** `{bday_info['birthday']}`\n"
        if bday_info.get("locked"):
            bday_block += "🔒 **Doimiy saqlangan** — o'zgartirib bo'lmaydi.\n"
        if bday_info.get("first_name"):
            _ln = f" {bday_info['last_name']}" if bday_info.get("last_name") else ""
            bday_block += f"👤 Ism: **{bday_info['first_name']}{_ln}**\n"
        bday_block += "\n"
    else:
        bday_block = "🎂 Tug'ilgan kun belgilanmagan.\n\n"

    holidays = await db.get_all_holidays()
    upcoming = []
    for h in holidays:
        nxt = _next_occurrence(h["date_str"], today)
        if nxt:
            dt, days = nxt
            upcoming.append((days, dt, h))
    upcoming.sort(key=lambda x: (x[0], x[1]))

    lines = ["🎉 **Bayramlar va Tug'ilgan kunlar**\n", bday_block, "📅 **Yaqinlashayotgan bayramlar:**\n"]
    if not upcoming:
        lines.append("Hozircha bayramlar yo'q.")
    else:
        for days, dt, h in upcoming[:15]:
            lines.append(f"• **{h['name']}** — {dt.strftime('%d.%m')} ({_fmt_days(days)})")
        if len(upcoming) > 15:
            lines.append(f"...va yana {len(upcoming) - 15} ta")
    return "\n".join(lines)


def _menu_keyboard(locked: bool) -> InlineKeyboardMarkup:
    rows = []
    if not locked:
        rows.append([InlineKeyboardButton("📅 Tug'ilgan kunni kiritish / o'zgartirish", callback_data="hol_bday_set")])
    rows.append([InlineKeyboardButton("🔄 Yangilash", callback_data="hol_show")])
    rows.append([InlineKeyboardButton("🔙 Bosh menyu", callback_data="menu_main")])
    return InlineKeyboardMarkup(rows)


async def show_holidays(client: Client, message: Message):
    uid = message.from_user.id
    try:
        from feature_flags import is_feature_enabled
        if not await is_feature_enabled(uid, "holidays"):
            await message.reply_text("🚫 Bu funksiya vaqtincha cheklangan.")
            return
    except Exception:
        pass

    text = await _build_menu_text(uid)
    bday_info = await db.get_user_birthday(uid)
    await message.reply_text(text, reply_markup=_menu_keyboard(bool(bday_info and bday_info.get("locked"))))


@Client.on_callback_query(filters.regex("^hol_show$"))
async def hol_show_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    try:
        from feature_flags import is_feature_enabled
        if not await is_feature_enabled(uid, "holidays"):
            await cq.answer("🚫 Bu funksiya vaqtincha cheklangan.", show_alert=True)
            return
    except Exception:
        pass
    text = await _build_menu_text(uid)
    bday_info = await db.get_user_birthday(uid)
    await cq.message.edit_text(text, reply_markup=_menu_keyboard(bool(bday_info and bday_info.get("locked"))))
    await cq.answer()


@Client.on_callback_query(filters.regex("^hol_bday_set$"))
async def hol_bday_set_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    bday_info = await db.get_user_birthday(uid)
    if bday_info and bday_info.get("locked"):
        await cq.answer("🔒 Tug'ilgan kuningiz allaqachon doimiy saqlangan!", show_alert=True)
        return
    _purge_drafts()
    _user_drafts[uid] = {"step": "bday_date", "data": {}, "ts": time.time()}
    user_states[uid] = "hol_bday_wiz"
    await cq.message.edit_text(
        "🎂 **Tug'ilgan kun profilingiz** (1/4)\n\n"
        "Tug'ilgan kuningizni kiriting: `DD.MM.YYYY`\n"
        "Masalan: `15.06.2000`\n\n"
        "⚠️ Tasdiqlagach **o'zgartirib bo'lmaydi**!",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("❌ Bekor qilish", callback_data="hol_show")]
        ])
    )
    await cq.answer()


@Client.on_message(filters.private & filters.text, group=-4)
async def hol_input_handler(client: Client, message: Message):
    uid = message.from_user.id
    text_raw = message.text or ""
    if text_raw.startswith("/"):
        raise ContinuePropagation
    state = user_states.get(uid, "")
    if not isinstance(state, str):
        raise ContinuePropagation

    # ---- Birthday profile wizard (locked one-time setup) ----
    if state == "hol_bday_wiz":
        draft = _user_drafts.get(uid)
        if not draft or draft.get("step", "").startswith("adm_"):
            user_states.pop(uid, None)
            await message.reply_text("❌ Vaqt o'tdi, qaytadan boshlang.")
            return
        step = draft["step"]
        text = (message.text or "").strip()

        if step == "bday_date":
            m = re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", text)
            if not m:
                await message.reply_text("❌ Format `DD.MM.YYYY` bo'lishi kerak (masalan `15.06.2000`):")
                return
            d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if not (1 <= mo <= 12 and 1 <= d <= 31 and 1900 <= y <= _now().year):
                await message.reply_text("❌ Sana noto'g'ri. To'g'ri yili kiriting:")
                return
            draft["data"]["birthday"] = f"{d:02d}.{mo:02d}.{y}"
            draft["step"] = "fname"
            tg_name = message.from_user.first_name or ""
            await message.reply_text(
                "🎂 **Ismingizni kiriting** (2/4)\n\n"
                f"Telegram ismingiz: **{tg_name or '—'}**\n\n"
                "O'zingizni yozing yoki quyidagi tugmani bosing:",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("👤 Telegram ismini ishlatish", callback_data="hol_wiz_tgfn")],
                    [InlineKeyboardButton("❌ Bekor qilish", callback_data="hol_show")],
                ])
            )
            return

        if step == "fname":
            if len(text) < 2 or len(text) > 64:
                await message.reply_text("❌ Ism 2-64 belgi orasida bo'lsin:")
                return
            draft["data"]["fname"] = text
            draft["step"] = "lname"
            await message.reply_text(
                "🎂 **Familiyangizni kiriting** (3/4, ixtiyoriy)\n\n"
                "Yozing, Telegram familiyangizni ishlating yoki o'tkazib yuboring:",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("👤 Telegram familiyasini ishlatish", callback_data="hol_wiz_tgln")],
                    [InlineKeyboardButton("⏭ O'tkazib yuborish", callback_data="hol_wiz_skipln")],
                    [InlineKeyboardButton("❌ Bekor qilish", callback_data="hol_show")],
                ])
            )
            return

        if step == "lname":
            if len(text) > 64:
                await message.reply_text("❌ Familiya 64 belgidan oshmasin:")
                return
            draft["data"]["lname"] = text or None
            await _wizard_confirm(message, uid, draft)
            return

        await message.reply_text("❌ Noma'lum qadam. Qaytadan boshlang.")
        return

    # ---- Admin holiday management states ----
    if state.startswith("adm_hol_") and await can_manage_vencoin(uid):
        await _handle_admin_state_input(client, message, uid, state)
        return

    raise ContinuePropagation


async def _wizard_confirm(message: Message, uid: int, draft: dict):
    d = draft["data"]
    draft["step"] = "confirm"
    lname = d.get("lname") or "—"
    await message.reply_text(
        "🎂 **Tasdiqlash** (4/4)\n\n"
        f"📅 Tug'ilgan kun: `{d['birthday']}`\n"
        f"👤 Ism: **{d['fname']}**\n"
        f"👪 Familiya: **{lname}**\n\n"
        "⚠️ Tasdiqlagach **o'zgartirib bo'lmaydi**!\n"
        "🎁 +5 VenCoin bonus!",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Tasdiqlash (o'zgartirib bo'lmaydi)", callback_data="hol_wiz_confirm")],
            [InlineKeyboardButton("🔄 Qayta kiritish", callback_data="hol_wiz_restart")],
            [InlineKeyboardButton("❌ Bekor qilish", callback_data="hol_show")],
        ])
    )


@Client.on_callback_query(filters.regex("^hol_wiz_tgfn$"))
async def hol_wiz_tgfn_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    draft = _user_drafts.get(uid)
    if not draft or draft.get("step") != "fname":
        await cq.answer("❌ Sessiya eskirgan.", show_alert=True)
        return
    name = (cq.from_user.first_name or "").strip()
    if len(name) < 2:
        await cq.answer("❌ Telegram ismingiz topilmadi, qo'lda yozing.", show_alert=True)
        return
    draft["data"]["fname"] = name
    draft["step"] = "lname"
    await cq.message.edit_text(
        "🎂 **Familiyangizni kiriting** (3/4, ixtiyoriy)\n\n"
        "Yozing, Telegram familiyangizni ishlating yoki o'tkazib yuboring:",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("👤 Telegram familiyasini ishlatish", callback_data="hol_wiz_tgln")],
            [InlineKeyboardButton("⏭ O'tkazib yuborish", callback_data="hol_wiz_skipln")],
            [InlineKeyboardButton("❌ Bekor qilish", callback_data="hol_show")],
        ])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^hol_wiz_tgln$"))
async def hol_wiz_tgln_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    draft = _user_drafts.get(uid)
    if not draft or draft.get("step") != "lname":
        await cq.answer("❌ Sessiya eskirgan.", show_alert=True)
        return
    draft["data"]["lname"] = (cq.from_user.last_name or "").strip() or None
    await _wizard_confirm(cq.message, uid, draft)
    await cq.answer()


@Client.on_callback_query(filters.regex("^hol_wiz_skipln$"))
async def hol_wiz_skipln_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    draft = _user_drafts.get(uid)
    if not draft or draft.get("step") != "lname":
        await cq.answer("❌ Sessiya eskirgan.", show_alert=True)
        return
    draft["data"]["lname"] = None
    await _wizard_confirm(cq.message, uid, draft)
    await cq.answer()


@Client.on_callback_query(filters.regex("^hol_wiz_confirm$"))
async def hol_wiz_confirm_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    draft = _user_drafts.get(uid)
    if not draft or draft.get("step") != "confirm" or "fname" not in draft.get("data", {}):
        await cq.answer("❌ Sessiya eskirgan, qaytadan boshlang.", show_alert=True)
        return
    d = draft["data"]
    await db.save_birthday_profile(uid, d["birthday"], d["fname"], d.get("lname"))
    try:
        await db.add_vencoin(uid, 5)
    except Exception as e:
        logger.warning(f"Birthday VenCoin reward failed ({uid}): {e}")
    _user_drafts.pop(uid, None)
    user_states.pop(uid, None)
    await cq.message.edit_text(
        f"✅ **Tug'ilgan kun profilingiz saqlandi!**\n\n"
        f"📅 `{d['birthday']}`\n👤 {d['fname']}{' ' + d['lname'] if d.get('lname') else ''}\n"
        f"🔒 Doimiy saqlangan — o'zgartirib bo'lmaydi.\n🎁 +5 VenCoin!"
    )
    await cq.answer("🎉 Profil tasdiqlandi!", show_alert=True)


@Client.on_callback_query(filters.regex("^hol_wiz_restart$"))
async def hol_wiz_restart_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    _user_drafts[uid] = {"step": "bday_date", "data": {}, "ts": time.time()}
    user_states[uid] = "hol_bday_wiz"
    await cq.message.edit_text(
        "🎂 **Tug'ilgan kun profilingiz** (1/4)\n\n"
        "Tug'ilgan kuningizni kiriting: `DD.MM.YYYY`\n"
        "Masalan: `15.06.2000`",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("❌ Bekor qilish", callback_data="hol_show")]
        ])
    )
    await cq.answer()


# ===================== Admin Panel =====================

async def _admin_list_view(client: Client, cq: Optional[CallbackQuery] = None, message: Optional[Message] = None):
    target = cq.message if cq else message
    holidays = await db.get_all_holidays()
    lines = ["🎉 **Bayramlar boshqaruvi**\n"]
    buttons = []
    if not holidays:
        lines.append("Hozircha bayramlar yo'q.")
    else:
        today = _now().date()
        year = today.year
        for h in holidays:
            try:
                m, d = h["date_str"].split(".")[:2]  # date_str is DD.MM -> day, month
                dt = datetime(year, int(d), int(m)).date()
                if dt < today:
                    dt = datetime(year + 1, int(d), int(m)).date()
                lines.append(f"• `{h['id']}` **{h['name']}** — {h['date_str']} 🕒{h.get('send_time') or '09:00'} ({(dt - today).days} kun) · oldin {h['days_before']}k")
            except Exception:
                lines.append(f"• `{h['id']}` **{h['name']}** — {h['date_str']}")
            buttons.append(InlineKeyboardButton(f"🎉 {h['name'][:20]}", callback_data=f"hol_adm_{h['id']}"))

    buttons.append(InlineKeyboardButton("➕ Yangi bayram qo'shish", callback_data="hol_adm_add"))
    buttons.append(InlineKeyboardButton("🎁 Bayram sovg'asi (airdrop)", callback_data="hol_adm_drop"))
    buttons.append(InlineKeyboardButton("⚡ Hozir tezkor tabrik yuborish", callback_data="hol_adm_bc"))
    buttons.append(InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin"))
    kb = InlineKeyboardMarkup([[b] for b in buttons])
    if cq:
        await target.edit_text("\n".join(lines), reply_markup=kb)
        await cq.answer()
    else:
        await target.reply_text("\n".join(lines), reply_markup=kb)


@Client.on_callback_query(filters.regex("^adm_holidays$"))
async def adm_holidays_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_vencoin(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    await _admin_list_view(client, cq=cq)


@Client.on_callback_query(filters.regex(r"^hol_adm_(\d+)$"))
async def hol_adm_view_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_vencoin(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    hid = int(cq.matches[0].group(1))
    h = await db.get_holiday(hid)
    if not h:
        await cq.answer("Bayram topilmadi.", show_alert=True)
        return

    greet = (h["greeting_text"] or "")[:300]
    text = (
        f"🎉 **{h['name']}**\n\n"
        f"📅 Sana: `{h['date_str']}`\n"
        f"🕒 Yuborish vaqti: **{h.get('send_time') or '09:00'}** (Toshkent)\n"
        f"⏰ Nechta kun oldin: **{h['days_before']}**\n"
        f"📝 Tabriknoma:\n{greet}\n\n"
        f"Oxirgi yuborilgan yil: `{h['last_sent_year'] or '—'}`"
    )
    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✏️ Nom", callback_data=f"hol_adm_e_name_{hid}"),
            InlineKeyboardButton("📅 Sana", callback_data=f"hol_adm_e_date_{hid}"),
        ],
        [
            InlineKeyboardButton("⏰ Kun oldin", callback_data=f"hol_adm_e_days_{hid}"),
            InlineKeyboardButton("🕒 Vaqt", callback_data=f"hol_adm_e_time_{hid}"),
            InlineKeyboardButton("📝 Tabriknoma", callback_data=f"hol_adm_e_greet_{hid}"),
        ],
        [InlineKeyboardButton("🗑 O'chirish", callback_data=f"hol_adm_del_{hid}")],
        [InlineKeyboardButton("🔙 Ro'yxat", callback_data="adm_holidays")],
    ])
    await cq.message.edit_text(text, reply_markup=kb)
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^hol_adm_e_(name|date|days|time|greet)_(\d+)$"))
async def hol_adm_edit_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_vencoin(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    field, hid = cq.matches[0].group(1), int(cq.matches[0].group(2))
    prompts = {
        "name": "✏️ Yangi **nom**ni yuboring:",
        "date": "📅 Yangi **sana**ni yuboring (`DD.MM`):",
        "days": "⏰ Nechta **kun oldin** yuborilsin? (`0` =, `1` = 1 kun oldin):",
        "time": "🕒 Yangi **yuborish vaqti**ni yuboring (`HH:MM`, masalan `07:00` yoki `00:00`):",
        "greet": "📝 Yangi **tabriknoma** matnini yuboring:",
    }
    user_states[cq.from_user.id] = f"adm_hol_edit|{field}|{hid}"
    await cq.message.edit_text(
        prompts[field],
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor qilish", callback_data=f"hol_adm_{hid}")]])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^hol_adm_del_(\d+)$"))
async def hol_adm_del_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_vencoin(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    hid = int(cq.matches[0].group(1))
    h = await db.get_holiday(hid)
    if not h:
        await cq.answer("Topilmadi.", show_alert=True)
        return
    await cq.message.edit_text(
        f"⚠️ **{h['name']}** bayramini o'chirishni tasdiqlaysizmi?",
        reply_markup=InlineKeyboardMarkup([
            [
                InlineKeyboardButton("✅ Ha, o'chirish", callback_data=f"hol_adm_delok_{hid}"),
                InlineKeyboardButton("❌ Yo'q", callback_data=f"hol_adm_{hid}"),
            ]
        ])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^hol_adm_delok_(\d+)$"))
async def hol_adm_delok_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_vencoin(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    hid = int(cq.matches[0].group(1))
    await db.delete_holiday(hid)
    _scheduler_wake.set()
    await _admin_list_view(client, cq=cq)


@Client.on_callback_query(filters.regex("^hol_adm_add$"))
async def hol_adm_add_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_vencoin(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    _purge_drafts()
    _user_drafts[cq.from_user.id] = {"step": "name", "data": {}, "ts": time.time()}
    user_states[cq.from_user.id] = "adm_hol_add"
    await cq.message.edit_text(
        "➕ **Yangi bayram qo'shish**\n\n1/5 — Bayram **nomini** yuboring:",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor qilish", callback_data="adm_holidays")]])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^hol_adm_drop$"))
async def hol_adm_drop_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_vencoin(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    _purge_drafts()
    _user_drafts[cq.from_user.id] = {"step": "amount", "data": {}, "ts": time.time()}
    user_states[cq.from_user.id] = "adm_hol_drop"
    await cq.message.edit_text(
        "🎁 **Bayram sovg'asi (airdrop)**\n\n"
        "1/2 — Har bir foydalanuvchiga beriladigan **VenCoin miqdorini** yuboring:\n"
        "(musbat son, masalan `10` yoki `7.5` — amal qilish muddati **3 kun**)",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor qilish", callback_data="adm_holidays")]])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^hol_adm_bc$"))
async def hol_adm_bc_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_vencoin(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    user_states[cq.from_user.id] = "adm_hol_broadcast"
    await cq.message.edit_text(
        "⚡ **Tezkor tabrik yuborish**\n\n"
        "Barcha foydalanuvchilarga hoziroq yuboriladigan xabar matnini yozing:\n\n"
        "(Yuborish barcha `users` jadvalidagi foydalanuvchilarga ketadi, batching + rate-limit bilan)",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor qilish", callback_data="adm_holidays")]])
    )
    await cq.answer()


async def _handle_admin_state_input(client: Client, message: Message, uid: int, state: str):
    _purge_drafts()

    # 3-day VenCoin airdrop: amount -> optional note -> create + broadcast
    if state == "adm_hol_drop":
        draft = _user_drafts.get(uid)
        if not draft:
            user_states.pop(uid, None)
            await message.reply_text("❌ Vaqt o'tdi, qaytadan boshlang.")
            return
        step = draft["step"]
        text = (message.text or "").strip()

        if step == "amount":
            try:
                amount = float(text.replace(",", "."))
            except ValueError:
                await message.reply_text("❌ Raqam yuboring (masalan `10` yoki `7.5`):")
                return
            if amount <= 0 or amount > 100000:
                await message.reply_text("❌ Miqdor 0 dan katta va 100000 dan kichik bo'lsin:")
                return
            draft["data"]["amount"] = amount
            draft["step"] = "note"
            await message.reply_text(
                "2/2 — Qo'shimcha **tabrik xabari**ni yuboring (ixtiyoriy, `-` bosib o'tkazib yuborish mumkin):"
            )
            return
        if step == "note":
            note = None if text in ("-", "—", "") else text[:500]
            amount = draft["data"]["amount"]
            drop_id = await db.create_holiday_drop(amount, title="Bayram sovg'asi", note=note, ttl_hours=72, created_by=uid)
            _user_drafts.pop(uid, None)
            user_states.pop(uid, None)
            if not drop_id:
                print(f"[HOLIDAY_DROP] handler: create_holiday_drop returned None for uid={uid} amount={amount}", flush=True)
                await message.reply_text("❌ Sovg'a yaratilmadi, qaytadan urinib ko'ring.")
                return
            try:
                ids = await db.get_all_known_user_ids()
            except Exception:
                users = await db.get_all_users()
                ids = [u["user_id"] for u in users]
            from pyrogram.types import InlineKeyboardMarkup as _IKM, InlineKeyboardButton as _IKB
            markup = _IKM([[_IKB(f"🎁 Sovg'ani olish (+{db.fmt_vc(amount)} 🪙)", callback_data=f"claim_drop:{drop_id}")]])
            greet = f"\n\n💌 {note}" if note else ""
            body = (
                f"🎉 **Bayram sovg'asi!**\n\n"
                f"Har bir foydalanuvchiga **+{db.fmt_vc(amount)} 🪙 VenCoin** taqdim etiladi!{greet}\n\n"
                f"⏳ Amal qilish muddati: **3 kun** (keyin o'chadi)."
            )
            status = await message.reply_text(f"⏳ {len(ids)} ta foydalanuvchiga sovg'a yuborilmoqda...")
            sent, failed = await broadcast_text(client, body, ids, markup=markup)
            await status.edit_text(
                f"✅ **Sovg'a yuborildi!** (ID: `{drop_id}`)\n\n"
                f"💰 Miqdor: **+{db.fmt_vc(amount)} 🪙** har biriga\n"
                f"📨 Yuborildi: **{sent}** ta | ❌ Xatolik: **{failed}** ta\n"
                f"⏳ Amal qilish: 3 kun"
            )
            return

    # Broadcast: any text goes out immediately
    if state == "adm_hol_broadcast":
        text = (message.text or "").strip()
        if len(text) < 2:
            await message.reply_text("❌ Xabar juda qisqa. Qayta yozing:")
            return
        user_states.pop(uid, None)
        users = await db.get_all_users()
        ids = [u["user_id"] for u in users]
        status = await message.reply_text(f"⏳ {len(ids)} ta foydalanuvchiga yuborilmoqda...")
        sent, failed = await broadcast_text(client, text, ids)
        await status.edit_text(f"✅ Tabrik yuborildi!\n\n📨 Yuborildi: **{sent}** ta\n❌ Xatolik: **{failed}** ta")
        return

    # Edit existing holiday field: adm_hol_edit|field|hid
    if state.startswith("adm_hol_edit|"):
        try:
            _, field, hid_s = state.split("|")
            hid = int(hid_s)
        except (ValueError, IndexError):
            user_states.pop(uid, None)
            return
        text = (message.text or "").strip()
        if field == "date":
            m = re.fullmatch(r"(\d{1,2})\.(\d{1,2})", text)
            if not m or not (1 <= int(m.group(2)) <= 12 and 1 <= int(m.group(1)) <= 31):
                await message.reply_text("❌ Sana formati noto'g'ri. `DD.MM` ko'rinishida yuboring (masalan `21.03`):")
                return
            value = f"{int(m.group(1)):02d}.{int(m.group(2)):02d}"
        elif field == "days":
            if not text.isdigit() or int(text) > 30:
                await message.reply_text("❌ 0-30 orasidagi butun son yuboring:")
                return
            value = int(text)
        elif field == "time":
            if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", text):
                await message.reply_text("❌ Vaqt formati noto'g'ri. `HH:MM` ko'rinishida yuboring (masalan `07:00`, `00:00`, `23:59`):")
                return
            value = text
        elif field == "name":
            if len(text) < 2 or len(text) > 100:
                await message.reply_text("❌ Nom 2-100 belgi orasida bo'lsin:")
                return
            value = text
        else:  # greet
            if len(text) < 2:
                await message.reply_text("❌ Tabriknoma bo'sh bo'lishi mumkin emas:")
                return
            value = text

        field_map = {"name": "name", "date": "date_str", "days": "days_before", "time": "send_time", "greet": "greeting_text"}
        await db.update_holiday(hid, **{field_map[field]: value})
        _scheduler_wake.set()
        user_states.pop(uid, None)
        await message.reply_text(f"✅ `{field}` yangilandi.")
        await _admin_list_view(client, message=message)
        return

    # Add-new-holiday wizard
    if state == "adm_hol_add":
        draft = _user_drafts.get(uid)
        if not draft:
            user_states.pop(uid, None)
            await message.reply_text("❌ Vaqt o'tdi, qaytadan boshlang.")
            return
        step = draft["step"]
        text = (message.text or "").strip()

        if step == "name":
            if len(text) < 2 or len(text) > 100:
                await message.reply_text("❌ Nom 2-100 belgi orasida bo'lsin:")
                return
            draft["data"]["name"] = text
            draft["step"] = "date"
            await message.reply_text("2/5 — Sanani yuboring (`DD.MM`, masalan `21.03`):")
        elif step == "date":
            m = re.fullmatch(r"(\d{1,2})\.(\d{1,2})", text)
            if not m or not (1 <= int(m.group(2)) <= 12 and 1 <= int(m.group(1)) <= 31):
                await message.reply_text("❌ Format noto'g'ri. `DD.MM` ko'rinishida yuboring:")
                return
            draft["data"]["date_str"] = f"{int(m.group(1)):02d}.{int(m.group(2)):02d}"
            draft["step"] = "days"
            await message.reply_text("3/5 — Nechta kun oldin yuborilsin? (`0` =, `1`, `2`...):")
        elif step == "days":
            if not text.isdigit() or int(text) > 30:
                await message.reply_text("❌ 0-30 orasidagi butun son yuboring:")
                return
            draft["data"]["days_before"] = int(text)
            draft["step"] = "time"
            await message.reply_text("4/5 — Yuborish vaqtini yuboring (`HH:MM`, masalan `09:00`, `00:00`, `07:30`):")
        elif step == "time":
            if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", text):
                await message.reply_text("❌ Vaqt formati noto'g'ri. `HH:MM` ko'rinishida yuboring (masalan `09:00`):")
                return
            draft["data"]["send_time"] = text
            draft["step"] = "greeting"
            await message.reply_text("5/5 — Tabriknoma matnini yuboring:")
        elif step == "greeting":
            if len(text) < 2:
                await message.reply_text("❌ Tabriknoma bo'sh bo'lishi mumkin emas:")
                return
            d = draft["data"]
            await db.add_holiday(d["name"], d["date_str"], text, d.get("days_before", 0), d.get("send_time", "09:00"))
            _scheduler_wake.set()
            _user_drafts.pop(uid, None)
            user_states.pop(uid, None)
            await message.reply_text(f"✅ Bayram qo'shildi: **{d['name']}** ({d['date_str']} 🕒{d.get('send_time', '09:00')})")
            await _admin_list_view(client, message=message)
        return


# ===================== Holiday Drop claim =====================

@Client.on_callback_query(filters.regex(r"^claim_drop[:_](\d+)$"))
async def claim_drop_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    drop_id = int(cq.matches[0].group(1))
    drop = await db.get_holiday_drop(drop_id)
    if not drop:
        await cq.answer("❌ Sovg'a topilmadi.", show_alert=True)
        return
    # Expiry check (Tashkent time, string ISO compare)
    if db._drop_now_str() >= (drop.get("expires_at") or ""):
        try:
            await cq.message.edit_text("⏳ Ushbu sovg'aning amal qilish muddati (3 kun) tugagan.")
        except Exception:
            pass
        await cq.answer("⏳ Muddat tugagan.", show_alert=True)
        return
    if await db.has_claimed_drop(drop_id, uid):
        await cq.answer("✅ Siz ushbu sovg'ani allaqachon olgansiz.", show_alert=True)
        return
    claimed, already = await db.claim_holiday_drop(drop_id, uid)
    if already:
        await cq.answer("✅ Siz ushbu sovg'ani allaqachon olgansiz.", show_alert=True)
        return
    if not claimed:
        await cq.answer("❌ Xatolik yuz berdi, qaytadan urinib ko'ring.", show_alert=True)
        return
    amount = drop["amount"]
    try:
        await db.add_vencoin(uid, amount)
    except Exception as e:
        logger.error(f"claim_drop add_vencoin failed ({uid}, drop {drop_id}): {e}")
        await cq.answer("❌ Balansga qo'shishda xatolik, administratorga murojaat qiling.", show_alert=True)
        return
    try:
        await cq.message.edit_text(
            f"🎉 **Tabriklaymiz!**\n\n"
            f"Siz **+{db.fmt_vc(amount)} 🪙 VenCoin** sovg'asini oldingiz!\n"
            f"⏳ Esda tuting: sovg'alar 3 kun ichida olinishi kerak."
        )
    except Exception:
        pass
    await cq.answer(f"🎁 +{db.fmt_vc(amount)} 🪙 qabul qilindi!", show_alert=True)


async def maybe_offer_holiday_drop(client: Client, message: Message, uid: int):
    """On /start: if an active (non-expired) holiday drop exists that this user
    hasn't claimed yet, send the claim prompt. Non-fatal, silent on any error."""
    try:
        drop = await db.get_unclaimed_active_drop_for_user(uid)
        if not drop:
            return
        from pyrogram.types import InlineKeyboardMarkup as _IKM, InlineKeyboardButton as _IKB
        markup = _IKM([[_IKB(f"🎁 Sovg'ani olish (+{db.fmt_vc(drop['amount'])} 🪙)", callback_data=f"claim_drop:{drop['id']}")]])
        note = f"\n\n💌 {drop['note']}" if drop.get("note") else ""
        await message.reply_text(
            f"🎉 **Sizga sovg'a tayyor!**\n\n"
            f"Botdan **+{db.fmt_vc(drop['amount'])} 🪙 VenCoin** sovg'asi keldi!{note}\n\n"
            f"⏳ Amal qilish muddati: **3 kun** — tugmasini bosing va oling!",
            reply_markup=markup,
        )
    except Exception as e:
        logger.debug(f"maybe_offer_holiday_drop failed ({uid}): {e}")


# ===================== Scheduler =====================

_last_birthday_date = None


def _holiday_date_this_or_next_year(date_str: str, today):
    """Return (date, year) for DD.MM: this year if not past, else next year."""
    try:
        d, m = date_str.split(".")[:2]  # date_str is DD.MM -> day first, then month
        hol = datetime(today.year, int(m), int(d)).date()
        if hol < today:
            hol = datetime(today.year + 1, int(m), int(d)).date()
        return hol, hol.year
    except Exception:
        return None, None


async def _run_birthday_greetings(client: Client, today):
    """Send birthday-eve greetings for tomorrow's birthdays (once per day)."""
    tomorrow = today + timedelta(days=1)
    year = today.year
    try:
        mmdd = tomorrow.strftime("%d.%m")
        birthdays = await db.get_birthdays_for_mmdd(mmdd, year)
        for b in birthdays:
            name = b.get("first_name") or "foydalanuvchi"
            text = (
                f"🎂🎉 **Ertaga sizning tug'ilgan kuningiz!**\n\n"
                f"Assalomu alaykum, **{name}**!\n\n"
                f"Sizning tug'ilgan kuningiz yaqinlashmoqda — biz sizni tabriklaymiz! "
                f"Omingizga barcha ezgu tilaklar, baxt va muvaffaqiyat tilaymiz. "
                f"Tug'ilgan kuningiz muborak bo'lsin! 🎈🎁"
            )
            try:
                await client.send_message(b["user_id"], text)
            except Exception as e:
                logger.warning(f"Birthday greeting failed for {b['user_id']}: {e}")
            try:
                await db.mark_birthday_reminded(b["user_id"], year)
            except Exception as e:
                logger.warning(f"mark_birthday_reminded failed: {e}")

            # Public birthday card -> Admin Log Group
            try:
                from utils.log_group import send_admin_log
                priv = await db.get_privacy_settings(b["user_id"])
                if priv.get("public_birthday", 1):
                    binfo = await db.get_user_birthday(b["user_id"])
                    prof = await db.get_vencoin_profile(b["user_id"])
                    full_name = " ".join(x for x in [binfo.get("first_name") if binfo else None,
                                                     binfo.get("last_name") if binfo else None] if x) or (b.get("first_name") or "—")
                    age_str = ""
                    try:
                        by = int((binfo or {}).get("birthday", "").split(".")[-1])
                        if len(str(by)) == 4:
                            age_str = f", {year - by} yosh"
                    except Exception:
                        pass
                    streak_day = ((prof["streak_days"] - 1) % 7) + 1 if prof["streak_days"] > 0 else 0
                    uname = ""
                    try:
                        ku = await db.get_known_user(b["user_id"])
                        uname = f" (@{ku['username']})" if ku and ku.get("username") else ""
                    except Exception:
                        pass
                    await send_admin_log(
                        client, "birthday",
                        f"🎂 **{full_name}**{age_str}\n"
                        f"🆔 `{b['user_id']}`{uname}\n"
                        f"💰 {db.fmt_vc(prof['vencoin'])} 🪙 | 🔥 Streak: {streak_day}-kun"
                    )
            except Exception as e:
                logger.debug(f"Birthday log card failed: {e}")
        if birthdays:
            logger.info(f"Birthday greetings sent: {len(birthdays)}")
    except Exception as e:
        logger.error(f"Birthday scheduler error: {e}")


async def _send_due_holidays(client: Client, today, now_hm: str):
    """Send every holiday whose date is today, send_time <= now, not yet sent this year.
    Acts as automatic catch-up after restarts."""
    try:
        holidays = await db.get_all_holidays()
    except Exception as e:
        logger.error(f"Holiday fetch error: {e}")
        return
    for h in holidays:
        try:
            hol_date, target_year = _holiday_date_this_or_next_year(h["date_str"], today)
            if hol_date is None or hol_date != today:
                continue
            send_time = (h.get("send_time") or "09:00").strip()
            # Normalize "H:MM" -> "HH:MM" so lexicographic compare with now_hm works
            try:
                _sh, _sm = send_time.split(":")[:2]
                send_time = f"{int(_sh):02d}:{int(_sm):02d}"
            except Exception:
                send_time = "09:00"
            if now_hm < send_time:
                continue
            if h.get("last_sent_year") == target_year:
                continue
            try:
                ids = await db.get_all_known_user_ids()
            except Exception:
                users = await db.get_all_users()
                ids = [u["user_id"] for u in users]
            try:
                notify_map = await db.get_notify_holidays_map()
            except Exception:
                notify_map = {}
            ids = [int(u) for u in ids if notify_map.get(int(u), 1)]
            # Always include admins — they must receive scheduled greetings too
            try:
                from config import ADMIN_IDS as _ADMIN_IDS
                _admin_set = {int(a) for a in (_ADMIN_IDS or []) if a}
                ids = list(dict.fromkeys(ids + [a for a in _admin_set if a not in ids]))
            except Exception:
                pass
            logger.info(f"[HOLIDAY] Due: '{h['name']}' id={h['id']} date={h['date_str']} send_time={send_time} -> {len(ids)} recipients")
            if not ids:
                logger.warning(f"[HOLIDAY] '{h['name']}' has 0 recipients — marking sent anyway")
            from pyrogram.types import InlineKeyboardMarkup as _IKM, InlineKeyboardButton as _IKB
            markup = _IKM([[_IKB("🎁 Sovg'a yuborish", callback_data=f"gift_hol:{h['id']}")]])
            sent, failed = await broadcast_text(
                client, h.get("greeting_text") or f"🎉 {h['name']} bilan tabriklaymiz!",
                ids, markup=markup
            )
            logger.info(f"[HOLIDAY] '{h['name']}' ({send_time}) broadcast done: sent={sent} failed={failed}")
            try:
                await db.mark_holiday_sent(h["id"], target_year)
            except Exception as e:
                logger.warning(f"mark_holiday_sent failed: {e}")
        except Exception as e:
            logger.error(f"Holiday '{h.get('name')}' send error: {e}")


async def holiday_scheduler_task(client: Client):
    """Precision scheduler: checks every 30s (Asia/Tashkent UTC+5) for due
    birthdays (once daily at/after 09:00) and per-holiday send_time greetings.
    Catch-up safe: any holiday whose send_time already passed today and was
    not sent this year will fire on the next check. Admin add/edit/delete
    sets _scheduler_wake to trigger an immediate re-check."""
    global _last_birthday_date
    logger.info("[HOLIDAY] Scheduler started (30s tick, Asia/Tashkent UTC+5)")
    while True:
        try:
            now = _now()
            today = now.date()
            now_hm = f"{now.hour:02d}:{now.minute:02d}"
            logger.info(f"[HOLIDAY] Tick {now_hm} ({today})")

            # Birthdays: once daily at/after 09:00 Tashkent (eve-of greeting)
            if _last_birthday_date != today and now_hm >= "09:00":
                _last_birthday_date = today
                await _run_birthday_greetings(client, today)

            # Holidays: fresh DB read every tick, per-row send_time, catch-up enabled
            await _send_due_holidays(client, today, now_hm)

            # Sleep until next tick OR until admin wakes us (add/edit/delete holiday)
            _scheduler_wake.clear()
            try:
                await asyncio.wait_for(_scheduler_wake.wait(), timeout=30)
                logger.info("[HOLIDAY] Scheduler woken early by admin action")
            except asyncio.TimeoutError:
                pass
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"Holiday scheduler loop error: {e}")
            await asyncio.sleep(60)

import logging
from pyrogram import Client, filters
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from config import is_owner
from plugins.admin import is_admin_callback_filter, is_admin_filter

logger = logging.getLogger(__name__)


async def _collect_state():
    from eco_mode import get_limits, is_eco_mode, heavy_enabled, HEAVY_MODULES
    eco = await is_eco_mode()
    limits = get_limits(eco)
    heavy = {}
    for key in (HEAVY_MODULES or {}):
        try:
            heavy[key] = await heavy_enabled(key)
        except Exception:
            heavy[key] = True
    return eco, limits, heavy


def _eco_text(eco, limits, heavy):
    from eco_mode import HEAVY_MODULES
    mode = "ECO (yengil)" if eco else "FULL (toliq)"
    lines = [
        "ECO rejim - server yengillik paneli",
        "",
        "Rejim: " + mode,
        "workers: %s | DB: %s-%s" % (limits.get("workers"), limits.get("db_min"), limits.get("db_max")),
        "sessiya: %s | queue: %s" % (limits.get("max_concurrent_sessions"), limits.get("queue_max_concurrent")),
        "",
        "Ogir modullar:",
    ]
    for key, name in (HEAVY_MODULES or {}).items():
        on = heavy.get(key, True)
        lines.append("- %s: %s" % (name, "ON" if on else "OFF"))
    return "\n".join(lines)


def _eco_kb(eco, heavy):
    from eco_mode import HEAVY_MODULES
    rows = [[InlineKeyboardButton(
        "Rejim: ECO - almashtirish" if eco else "Rejim: FULL - almashtirish",
        callback_data="eco|toggle_mode")]]
    for key, name in (HEAVY_MODULES or {}).items():
        on = heavy.get(key, True)
        rows.append([InlineKeyboardButton(
            "%s - %s" % (name, "ON" if on else "OFF"),
            callback_data="eco|heavy|%s" % key)])
    rows.append([InlineKeyboardButton("RAM/CPU holat", callback_data="eco|status")])
    rows.append([InlineKeyboardButton("Admin panel", callback_data="menu_admin")])
    return InlineKeyboardMarkup(rows)


@Client.on_callback_query(filters.regex(r"^admin_eco$") & is_admin_callback_filter)
async def admin_eco_callback(client, cq):
    if not is_owner(cq.from_user.id):
        await cq.answer("Faqat owner uchun.", show_alert=True)
        return
    eco, limits, heavy = await _collect_state()
    await cq.message.edit_text(_eco_text(eco, limits, heavy), reply_markup=_eco_kb(eco, heavy))
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^eco\|") & is_admin_callback_filter)
async def eco_toggle_callback(client, cq):
    if not is_owner(cq.from_user.id):
        await cq.answer("Faqat owner uchun.", show_alert=True)
        return
    parts = (cq.data or "").split("|")
    from eco_mode import set_eco_mode, set_heavy_enabled, heavy_enabled
    if len(parts) >= 2 and parts[1] == "toggle_mode":
        eco, _, _ = await _collect_state()
        ok = await set_eco_mode(not eco)
        await cq.answer("ECO yoqildi" if not eco else "FULL yoqildi" if ok else "Saqlanmadi")
    elif len(parts) == 3 and parts[1] == "heavy":
        cur = await heavy_enabled(parts[2])
        ok = await set_heavy_enabled(parts[2], not cur)
        await cq.answer(("%s yoqildi" % parts[2]) if not cur else ("%s ochirildi" % parts[2]) if ok else "Saqlanmadi")
    elif len(parts) >= 2 and parts[1] == "status":
        try:
            import psutil
            vm = psutil.virtual_memory()
            cpu = psutil.cpu_percent(interval=None)
            msg = "CPU %d%% | RAM %d%% (%dMB)" % (cpu, vm.percent, vm.used // 1024 // 1024)
        except Exception:
            msg = "Holat olinmadi"
        await cq.answer(msg, show_alert=True)
        return
    eco, limits, heavy = await _collect_state()
    await cq.message.edit_text(_eco_text(eco, limits, heavy), reply_markup=_eco_kb(eco, heavy))


@Client.on_message(filters.command("eco") & filters.private & is_admin_filter)
async def eco_command(client, message):
    if not is_owner(message.from_user.id):
        await message.reply_text("Bu buyruq faqat owner uchun.")
        return
    parts = (message.text or "").split()
    from eco_mode import HEAVY_MODULES
    if len(parts) == 1 or (len(parts) == 2 and parts[1] == "status"):
        eco, limits, heavy = await _collect_state()
        await message.reply_text(_eco_text(eco, limits, heavy), reply_markup=_eco_kb(eco, heavy))
        return
    if len(parts) == 2 and parts[1] in ("on", "off"):
        from eco_mode import set_eco_mode
        ok = await set_eco_mode(parts[1] == "on")
        eco, limits, heavy = await _collect_state()
        await message.reply_text(("ECO yoqildi" if parts[1] == "on" else "FULL yoqildi") if ok else "Saqlanmadi")
        await message.reply_text(_eco_text(eco, limits, heavy), reply_markup=_eco_kb(eco, heavy))
        return
    if len(parts) == 4 and parts[1] == "heavy" and parts[2] in (HEAVY_MODULES or {}) and parts[3] in ("on", "off"):
        from eco_mode import set_heavy_enabled
        ok = await set_heavy_enabled(parts[2], parts[3] == "on")
        await message.reply_text("%s -> %s (%s)" % (parts[2], parts[3], "ok" if ok else "xato"))
        return
    mods = ", ".join((HEAVY_MODULES or {}).keys())
    await message.reply_text("/eco | /eco on|off | /eco status | /eco heavy <modul> on|off\nModullar: " + mods)

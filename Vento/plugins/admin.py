from pathlib import Path
from pyrogram import Client, filters, ContinuePropagation
from pyrogram.enums import ParseMode
from pyrogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery, ReplyKeyboardRemove
from pyrogram.errors import FloodWait, SessionPasswordNeeded
from config import SUPER_ADMIN_ID, SECOND_ADMIN_ID, is_admin, is_owner, OWNER_ID, can_broadcast, can_ban, can_clear_db, can_manage_users, can_add_admin, can_manage_promo, can_manage_paybot, can_manage_pricing, can_manage_broadcast, can_manage_paylog, can_manage_calculator, can_manage_ventoghost, can_manage_ventoapi
import config
from locales import get_text
from database import get_known_user
from plugins.utag import TAG_MESSAGES
from database import (
    add_or_update_user, remove_user, get_all_users,
    add_violation, remove_ban,
    add_free_user, remove_free_user, get_all_free_users,
    get_all_scraped_groups_admin, get_group_member_count,
    get_group_info, delete_scraped_group, get_user_info_from_scraped,
    clean_users_without_username, get_admin_stats,
    get_user_funnel_stats,
    get_all_registered_user_ids, get_all_admins, get_admin_info,
    add_admin, remove_admin, update_admin_permission, log_admin_action,
    get_all_complaints, get_complaint_by_id, mark_complaint_read, reply_to_complaint, get_complaint_count, get_pending_complaints, get_complaints_by_status,
    get_most_active_users, get_activity_by_period,
    create_promo_code, get_all_promo_codes, delete_promo_code, toggle_promo_code_active, get_promo_code_usage_count,
    get_all_bot_groups, get_broadcast_user_stats, get_broadcast_group_stats, mark_user_blocked
)
import time
import asyncio
import json
import logging
import os
import subprocess
import signal
import sys
from datetime import datetime

logger = logging.getLogger(__name__)
from rate_limiter import check_rate_limit
from spambot_unlock import send_and_check_unlock, check_if_locked
from queue_manager import get_all_active_tasks, terminate_user_task
from config import ADMIN_REPORT_CHAT_ID


# Track running subprocesses for VentoGhost and VentoAPI
_ventoghost_process = None
_ventoapi_process = None


def restart_ventoghost():
    """Restart VentoGhost bot as a background subprocess."""
    global _ventoghost_process
    from pathlib import Path
    
    base_dir = Path(__file__).resolve().parents[2]
    ghost_dir = base_dir / "VentoGhost"
    ghost_script = ghost_dir / "bot.py"
    
    # Kill existing process if running
    if _ventoghost_process and _ventoghost_process.poll() is None:
        try:
            _ventoghost_process.terminate()
            _ventoghost_process.wait(timeout=5)
        except:
            try:
                _ventoghost_process.kill()
            except:
                pass
    
    # Find Python executable
    venv_python = ghost_dir / ".venv" / "Scripts" / "python.exe"
    if not venv_python.exists():
        venv_python = ghost_dir / ".venv" / "bin" / "python"
    if not venv_python.exists():
        venv_python = Path(sys.executable)
    
    # Start new process
    try:
        _ventoghost_process = subprocess.Popen(
            [str(venv_python), str(ghost_script)],
            cwd=str(ghost_dir),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == 'nt' else 0
        )
        logger.info(f"VentoGhost restarted (PID: {_ventoghost_process.pid})")
        return True, f"VentoGhost ishga tushirildi! (PID: {_ventoghost_process.pid})"
    except Exception as e:
        logger.error(f"Failed to restart VentoGhost: {e}")
        return False, f"VentoGhost ishga tushirilmadi: {e}"


def restart_ventoapi():
    """Restart VentoAPI bot as a background subprocess."""
    global _ventoapi_process
    from pathlib import Path
    
    base_dir = Path(__file__).resolve().parents[2]
    api_dir = base_dir / "VentoAPI"
    api_script = api_dir / "bot.py"
    
    # Kill existing process if running
    if _ventoapi_process and _ventoapi_process.poll() is None:
        try:
            _ventoapi_process.terminate()
            _ventoapi_process.wait(timeout=5)
        except:
            try:
                _ventoapi_process.kill()
            except:
                pass
    
    # Find Python executable
    venv_python = api_dir / ".venv" / "Scripts" / "python.exe"
    if not venv_python.exists():
        venv_python = api_dir / ".venv" / "bin" / "python"
    if not venv_python.exists():
        venv_python = Path(sys.executable)
    
    # Start new process
    try:
        _ventoapi_process = subprocess.Popen(
            [str(venv_python), str(api_script)],
            cwd=str(api_dir),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == 'nt' else 0
        )
        logger.info(f"VentoAPI restarted (PID: {_ventoapi_process.pid})")
        return True, f"VentoAPI ishga tushirildi! (PID: {_ventoapi_process.pid})"
    except Exception as e:
        logger.error(f"Failed to restart VentoAPI: {e}")
        return False, f"VentoAPI ishga tushirilmadi: {e}"


def admin_filter(_, __, message: Message):
    return message.from_user and is_admin(message.from_user.id)

is_admin_filter = filters.create(admin_filter)

def admin_callback_filter(_, __, query: CallbackQuery):
    return query.from_user and is_admin(query.from_user.id)

is_admin_callback_filter = filters.create(admin_callback_filter)

# User state tracking for multi-step interactions
user_states = {}

def build_2_column_keyboard(buttons: list, single_row_button=None) -> list:
    """
    Build a strict 2-column inline keyboard.
    
    Args:
        buttons: List of InlineKeyboardButton objects to arrange in pairs
        single_row_button: Optional button to place on its own row at the end (e.g., back button)
    
    Returns:
        List of button rows, each containing exactly 2 buttons (except single_row_button)
    """
    keyboard = []
    
    # Pair buttons into rows of 2
    for i in range(0, len(buttons), 2):
        if i + 1 < len(buttons):
            keyboard.append([buttons[i], buttons[i + 1]])
        else:
            # Odd number of buttons - place the last one in a single row
            keyboard.append([buttons[i]])
    
    # Add single row button if provided (e.g., back button)
    if single_row_button:
        keyboard.append([single_row_button])
    
    return keyboard


async def build_zoned_admin_keyboard(lang: str, is_owner_user: bool, can_manage_admins: bool = False) -> InlineKeyboardMarkup:
    """
    Build the admin panel keyboard with 4 distinct operational zones.
    
    Args:
        lang: User language code
        is_owner_user: Whether the user is an owner (for owner-only buttons)
    
    Returns:
        InlineKeyboardMarkup with organized zones and dividers
    """
    keyboard = []
    
    # 👑 ZONE 1: TIZIM VA BOSHQARUV (System & Admin Operations)
    keyboard.append([InlineKeyboardButton("─── 👑 TIZIM VA BOSHQARUV ───", callback_data="ignore_click")])
    zone1_buttons = []
    
    if is_owner_user:
        zone1_buttons.append(InlineKeyboardButton("👁️ Chat monitoring", callback_data="owner_chat_monitor"))
        zone1_buttons.append(InlineKeyboardButton("🌱 ECO rejim", callback_data="admin_eco"))
    if is_owner_user or can_manage_admins:
        zone1_buttons.append(InlineKeyboardButton(get_text("manage_admins", lang), callback_data="admin_manage_admins"))
    
    zone1_buttons.append(InlineKeyboardButton("🎟️ Promokodlar", callback_data="admin_promo_codes"))
    zone1_buttons.append(InlineKeyboardButton("💎 Tariflar va Narxlar", callback_data="admin_pricing"))
    zone1_buttons.append(InlineKeyboardButton("💳 VentoPay", callback_data="admin_paybot"))
    zone1_buttons.append(InlineKeyboardButton("👻 VentoGhost", callback_data="admin_ventoghost"))
    zone1_buttons.append(InlineKeyboardButton("🚀 VentoAPI", callback_data="admin_ventoapi"))
    
    # Pair zone 1 buttons
    for i in range(0, len(zone1_buttons), 2):
        if i + 1 < len(zone1_buttons):
            keyboard.append([zone1_buttons[i], zone1_buttons[i + 1]])
        else:
            keyboard.append([zone1_buttons[i]])
    
    # ⚡️ ZONE 2: MASS-TEG VA TEZLIK (SuperTag & Queue Engines)
    keyboard.append([InlineKeyboardButton("─── ⚡️ MASS-TEG VA TEZLIK ───", callback_data="ignore_click")])
    zone2_buttons = [
        InlineKeyboardButton("⏳ Navbatdagilar", callback_data="admin_queue"),
        InlineKeyboardButton("⚡️ Active User Tasks", callback_data="admin_active_tasks_0"),
        InlineKeyboardButton(get_text("tag_messages", lang), callback_data="admin_tag_messages"),
        InlineKeyboardButton("📢 Reklama Tarqatish", callback_data="admin_broadcast"),
    ]
    
    for i in range(0, len(zone2_buttons), 2):
        if i + 1 < len(zone2_buttons):
            keyboard.append([zone2_buttons[i], zone2_buttons[i + 1]])
        else:
            keyboard.append([zone2_buttons[i]])
    
    # 👥 ZONE 3: FOYDALANUVCHILAR VA BAZA (User & DB Infrastructure)
    keyboard.append([InlineKeyboardButton("─── 👥 FOYDALANUVCHILAR VA BAZA ───", callback_data="ignore_click")])
    zone3_buttons = [
        InlineKeyboardButton(get_text("manage_users", lang), callback_data="adm_users_0"),
        InlineKeyboardButton(get_text("subscribed_users", lang), callback_data="admin_sub_list"),
        InlineKeyboardButton(get_text("free_users_list", lang), callback_data="admin_free_list"),
        InlineKeyboardButton(get_text("banned_list", lang), callback_data="adm_bans"),
        InlineKeyboardButton(get_text("all_databases", lang), callback_data="admin_all_bazalar"),
        InlineKeyboardButton(get_text("new_database", lang), callback_data="baza_new_manual"),
    ]
    
    for i in range(0, len(zone3_buttons), 2):
        if i + 1 < len(zone3_buttons):
            keyboard.append([zone3_buttons[i], zone3_buttons[i + 1]])
        else:
            keyboard.append([zone3_buttons[i]])
    
    # 📊 ZONE 4: STATISTIKA VA YORDAM (Analytics & Support)
    keyboard.append([InlineKeyboardButton("─── 📊 STATISTIKA VA YORDAM ───", callback_data="ignore_click")])
    zone4_buttons = [
        InlineKeyboardButton(get_text("statistics", lang), callback_data="admin_stats"),
        InlineKeyboardButton("📊 Eng faol foydalanuvchilar", callback_data="admin_active_users_daily"),
        InlineKeyboardButton(get_text("search_user", lang), callback_data="adm_search"),
        InlineKeyboardButton(get_text("recent_actions", lang), callback_data="adm_acts_list_0"),
        InlineKeyboardButton("👥 Referral", callback_data="admin_referrals"),
        InlineKeyboardButton("📢 Majburiy obuna", callback_data="admin_force_join"),
        InlineKeyboardButton("🎁 Konkurs majburiy obuna kanali", callback_data="admin_gw_force_sub"),
        InlineKeyboardButton("📰 Yangiliklar", callback_data="admin_news"),
        InlineKeyboardButton("📺 VentoTV", callback_data="admin_tv"),
        InlineKeyboardButton(get_text("updates", lang), callback_data="admin_updates"),
        InlineKeyboardButton("📩 Shikoyatlar", callback_data="admin_complaints"),
        InlineKeyboardButton("🎉 Bayramlar boshqaruvi", callback_data="adm_holidays"),
        InlineKeyboardButton("🪙 VenCoin & Sovg'alar boshqaruvi", callback_data="adm_vencoin"),
        InlineKeyboardButton("⏰ Budilnik Akkaunti", callback_data="alarm_admin"),
        InlineKeyboardButton("📢 Support / Log Guruh", callback_data="adm_loggroup"),
        InlineKeyboardButton("⚖️ Jarima berish", callback_data="pen_admin"),
        InlineKeyboardButton("📝 AI Taklif va Muammolar", callback_data="adm_ai_feedback"),
        InlineKeyboardButton("🧠 AI Boshqaruvi", callback_data="ai_admin_panel"),
        InlineKeyboardButton("🧮 Kalkulyator", callback_data="admin_calculator"),
    ]
    
    # Add alarm feature toggle button with dynamic state
    try:
        from database import is_alarm_feature_enabled
        _alarm_on = await is_alarm_feature_enabled()
        _alarm_label = "⏰ Budilnik: 🟢 Yoniq" if _alarm_on else "⏰ Budilnik: 🔴 O'chiq"
        zone4_buttons.append(InlineKeyboardButton(_alarm_label, callback_data="alarm_feature_toggle"))
    except Exception:
        pass
    
    # Add Free Trial toggle and duration buttons
    try:
        from database import get_free_trial_enabled, get_free_trial_days
        _trial_on = await get_free_trial_enabled()
        _trial_days = await get_free_trial_days()
        _trial_status = "🟢 Yoniq" if _trial_on else "🔴 O'chiq"
        _trial_label = f"🎁 Free Trial: {_trial_status}"
        _trial_days_label = f"⏳ Trial muddati: {_trial_days} kun"
        zone4_buttons.append(InlineKeyboardButton(_trial_label, callback_data="free_trial_toggle"))
        zone4_buttons.append(InlineKeyboardButton(_trial_days_label, callback_data="free_trial_days"))
    except Exception:
        pass
    
    # Add VentoGuard Archive button
    try:
        from plugins.ventoguard import get_guard_archive_chat_id
        _archive_id = await get_guard_archive_chat_id()
        _archive_label = f"🛡 VentoGuard Arxiv: {'✅ Sozlangan' if _archive_id else '❌ Sozlanmagan'}"
        zone4_buttons.append(InlineKeyboardButton(_archive_label, callback_data="vg_admin_archive"))
    except Exception:
        pass
    
    # Add VentoMusic toggle button
    try:
        from plugins.ventomusic import get_music_enabled
        _music_on = await get_music_enabled()
        _music_status = "🟢 Yoniq" if _music_on else "🔴 O'chiq"
        _music_label = f"🎵 VentoMusic: {_music_status}"
        zone4_buttons.append(InlineKeyboardButton(_music_label, callback_data="music_toggle"))
    except Exception:
        pass
    
    # Add VentoNews toggle button
    try:
        from plugins.ventonews import get_news_enabled
        _news_on = await get_news_enabled()
        _news_status = "🟢 Yoniq" if _news_on else "🔴 O'chiq"
        _news_label = f"📰 VentoNews: {_news_status}"
        zone4_buttons.append(InlineKeyboardButton(_news_label, callback_data="news_toggle"))
    except Exception:
        pass
    
    for i in range(0, len(zone4_buttons), 2):
        if i + 1 < len(zone4_buttons):
            keyboard.append([zone4_buttons[i], zone4_buttons[i + 1]])
        else:
            keyboard.append([zone4_buttons[i]])
    
    # Navigation: Back button on its own row at the bottom
    keyboard.append([InlineKeyboardButton(get_text("back", lang), callback_data="menu_main")])
    
    return InlineKeyboardMarkup(keyboard)


@Client.on_message(filters.command("admin") & filters.private & is_admin_filter)
async def admin_command_handler(client: Client, message: Message):
    user = await get_known_user(message.from_user.id)
    lang = user.get("language", "uz") if user else "uz"
    
    stats = await get_admin_stats()
    funnel = await get_user_funnel_stats()

    text = (
        f"**{get_text('admin_panel', lang)}**\n\n"
        f"👥 Jami: **{funnel['total']}** ta • ✅ Tasdiqlangan: **{funnel['successful']}** ta\n"
        f"🟡 Tasdiqlash kutilmoqda: **{funnel['middle']}** ta • 🟣 Boshlang'ich: **{funnel['beginner']}** ta\n"
        f"{get_text('active_subs', lang)}: **{stats['active_subs']}** ta\n"
        f"{get_text('free_users', lang)}: **{stats['free']}** ta\n"
        f"{get_text('banned_users', lang)}: **{stats['banned']}** ta\n"
        f"{get_text('databases', lang)}: **{stats['databases']}** ta\n\n"
        f"{get_text('select_section', lang)}"
    )

    # Build zoned keyboard with 4 operational zones
    _uid = message.from_user.id
    keyboard = await build_zoned_admin_keyboard(
        lang, is_owner(_uid),
        can_manage_admins=is_owner(_uid) or await can_add_admin(_uid),
    )

    await message.reply_text(text, reply_markup=keyboard)


@Client.on_callback_query(filters.regex("^menu_admin$") & is_admin_callback_filter)
async def admin_panel_callback(client: Client, cq: CallbackQuery):
    try:
        del_msg = await cq.message.reply_text("⏳", reply_markup=ReplyKeyboardRemove())
        await del_msg.delete()
    except:
        pass
    
    user = await get_known_user(cq.from_user.id)
    lang = user.get("language", "uz") if user else "uz"
    
    stats = await get_admin_stats()
    funnel = await get_user_funnel_stats()

    text = (
        f"**{get_text('admin_panel', lang)}**\n\n"
        f"👥 Jami: **{funnel['total']}** ta • ✅ Tasdiqlangan: **{funnel['successful']}** ta\n"
        f"🟡 Tasdiqlash kutilmoqda: **{funnel['middle']}** ta • 🟣 Boshlang'ich: **{funnel['beginner']}** ta\n"
        f"{get_text('active_subs', lang)}: **{stats['active_subs']}** ta\n"
        f"{get_text('free_users', lang)}: **{stats['free']}** ta\n"
        f"{get_text('banned_users', lang)}: **{stats['banned']}** ta\n"
        f"{get_text('databases', lang)}: **{stats['databases']}** ta\n\n"
        f"{get_text('select_section', lang)}"
    )

    # Build zoned keyboard with 4 operational zones
    _uid = cq.from_user.id
    keyboard = await build_zoned_admin_keyboard(
        lang, is_owner(_uid),
        can_manage_admins=is_owner(_uid) or await can_add_admin(_uid),
    )

    await cq.message.edit_text(text, reply_markup=keyboard)
    await cq.answer()


@Client.on_callback_query(filters.regex("^ignore_click$") & is_admin_callback_filter)
async def ignore_click_handler(client: Client, cq: CallbackQuery):
    """
    Handler for divider buttons that should not trigger any action.
    Prevents infinite loading wheel on zone dividers.
    """
    await cq.answer()


@Client.on_callback_query(filters.regex("^alarm_feature_toggle$") & is_admin_callback_filter)
async def alarm_feature_toggle_callback(client: Client, cq: CallbackQuery):
    from database import is_alarm_feature_enabled, set_alarm_feature_enabled
    current = await is_alarm_feature_enabled()
    new_val = not current
    await set_alarm_feature_enabled(new_val)
    status = "🟢 YONIQ" if new_val else "🔴 O'CHIQ"
    await cq.answer(f"⏰ Budilnik: {status}", show_alert=True)
    # Refresh admin panel
    user = await get_known_user(cq.from_user.id)
    lang = user.get("language", "uz") if user else "uz"
    stats = await get_admin_stats()
    funnel = await get_user_funnel_stats()
    text = (
        f"**{get_text('admin_panel', lang)}**\n\n"
        f"👥 Jami: **{funnel['total']}** ta • ✅ Tasdiqlangan: **{funnel['successful']}** ta\n"
        f"🟡 Tasdiqlash kutilmoqda: **{funnel['middle']}** ta • 🟣 Boshlang'ich: **{funnel['beginner']}** ta\n"
        f"{get_text('active_subs', lang)}: **{stats['active_subs']}** ta\n"
        f"{get_text('free_users', lang)}: **{stats['free']}** ta\n"
        f"{get_text('banned_users', lang)}: **{stats['banned']}** ta\n"
        f"{get_text('databases', lang)}: **{stats['databases']}** ta\n\n"
        f"{get_text('select_section', lang)}"
    )
    _uid = cq.from_user.id
    keyboard = await build_zoned_admin_keyboard(
        lang, is_owner(_uid),
        can_manage_admins=is_owner(_uid) or await can_add_admin(_uid),
    )
    await cq.message.edit_text(text, reply_markup=keyboard)


# ===================== Tariflar va Narxlar (Pricing Manager) =====================

_pricing_input_states = {}  # admin_id -> {"plan": plan_key}


async def _build_pricing_text() -> str:
    from database import get_plan_configs
    configs = await get_plan_configs()
    lines = ["💎 **Tariflar va Narxlar**\n\n"]
    lines.append("Har bir tarif uchun narx va ko'rinishini o'zgartiring:\n\n")
    for key in ("plus", "pro", "max", "ultra", "noads"):
        cfg = configs.get(key)
        if not cfg:
            continue
        name = cfg.get("name", key.title())
        days_label = cfg.get("days_label", "")
        stars = int(cfg.get("stars", 0))
        enabled = cfg.get("enabled", True)
        status = "🟢 Faol" if enabled else "🔴 O'chiq"
        lines.append(f"**{name}** ({days_label})\n")
        lines.append(f"  💰 Narx: {stars} ⭐\n")
        lines.append(f"  📊 Holat: {status}\n\n")
    lines.append("Tahrirlash uchun pastdagi tugmalardan foydalaning.")
    return "".join(lines)


async def _build_pricing_keyboard() -> InlineKeyboardMarkup:
    from database import get_plan_configs
    configs = await get_plan_configs()
    rows = []
    for key in ("plus", "pro", "max", "ultra", "noads"):
        cfg = configs.get(key)
        if not cfg:
            continue
        name = cfg.get("name", key.title())
        enabled = cfg.get("enabled", True)
        toggle_label = "🔴 O'chirish" if enabled else "🟢 Yoqish"
        rows.append([
            InlineKeyboardButton(f"💰 {name} narx", callback_data=f"admin_pricing_edit_{key}"),
            InlineKeyboardButton(toggle_label, callback_data=f"admin_pricing_toggle_{key}"),
        ])
    rows.append([InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")])
    return InlineKeyboardMarkup(rows)


@Client.on_callback_query(filters.regex("^admin_pricing$"))
async def admin_pricing_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_pricing(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q!", show_alert=True)
        return
    text = await _build_pricing_text()
    kb = await _build_pricing_keyboard()
    await cq.message.edit_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^admin_pricing_edit_(plus|pro|max|ultra|noads)$"))
async def admin_pricing_edit_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_pricing(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q!", show_alert=True)
        return
    plan_key = cq.matches[0].group(1)
    _pricing_input_states[cq.from_user.id] = {"plan": plan_key}
    from database import get_plan_config
    cfg = await get_plan_config(plan_key)
    name = cfg.get("name", plan_key.title()) if cfg else plan_key.title()
    current_stars = int(cfg.get("stars", 0)) if cfg else 0
    await cq.message.edit_text(
        f"💰 **{name}** tarifining yangi narxini kiriting:\n\n"
        f"Joriy narx: {current_stars} ⭐\n\n"
        f"Yangi narxni faqat raqam ko'rinishida yozing (masalan: 150):",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="admin_pricing")]]),
        parse_mode=ParseMode.HTML,
    )
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^admin_pricing_toggle_(plus|pro|max|ultra|noads)$"))
async def admin_pricing_toggle_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_pricing(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q!", show_alert=True)
        return
    plan_key = cq.matches[0].group(1)
    from database import get_plan_config, update_plan_config
    cfg = await get_plan_config(plan_key)
    if not cfg:
        await cq.answer("❌ Tarif topilmadi!", show_alert=True)
        return
    current_enabled = cfg.get("enabled", True)
    new_enabled = not current_enabled
    await update_plan_config(plan_key, enabled=new_enabled)
    status = "🟢 Faol" if new_enabled else "🔴 O'chiq"
    await cq.answer(f"{cfg.get('name', plan_key)}: {status}", show_alert=True)
    # Refresh the pricing screen
    text = await _build_pricing_text()
    kb = await _build_pricing_keyboard()
    await cq.message.edit_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)


@Client.on_message(filters.private & filters.text & ~filters.bot)
async def admin_pricing_input_handler(client: Client, message: Message):
    uid = message.from_user.id
    if uid not in _pricing_input_states:
        return
    state = _pricing_input_states.pop(uid)
    plan_key = state.get("plan")
    if not plan_key:
        return
    text = message.text.strip()
    try:
        new_stars = int(text)
        if new_stars < 1:
            raise ValueError
    except ValueError:
        await message.reply_text("❌ Noto'g'ri format! Faqat musbat raqam kiriting.")
        return
    from database import update_plan_config, get_plan_config
    await update_plan_config(plan_key, stars=new_stars)
    cfg = await get_plan_config(plan_key)
    name = cfg.get("name", plan_key.title()) if cfg else plan_key.title()
    await message.reply_text(
        f"✅ **{name}** tarifining narxi yangilandi: {new_stars} ⭐",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("💎 Tariflar", callback_data="admin_pricing")]]),
        parse_mode=ParseMode.HTML,
    )


# ===================== VentoGhost Management =====================

_ventoghost_states = {}
_vg_helper_flow = {}


def _vg_ghost_dir():
    from pathlib import Path
    return Path(__file__).resolve().parents[2] / "VentoGhost"


def _vg_helper_data_dir():
    """VentoGhost data dir: Railway volume / absolute VENTO_DATA_DIR > local VentoGhost/data."""
    import os
    volume = os.getenv("RAILWAY_VOLUME_MOUNT_PATH", "").strip()
    if volume:
        return Path(volume) / "ventoghost"
    vdata = os.getenv("VENTO_DATA_DIR", "").strip()
    if vdata and os.path.isabs(vdata):
        return Path(vdata) / "ventoghost"
    return _vg_ghost_dir() / "data"


def _vg_helper_db_path():
    return _vg_helper_data_dir() / "ghost.db"


def _vg_helper_session_path():
    return _vg_helper_data_dir() / "sessions" / "ghost_helper"


def _vg_helper_session_exists():
    ghost_dir = _vg_ghost_dir()
    data_dir = _vg_helper_data_dir()
    candidates = [
        data_dir / "sessions" / "ghost_helper.session",
        data_dir / "ghost_helper.session",
        ghost_dir / "ghost_helper.session",
    ]
    return any(p.exists() for p in candidates)


def _vg_helper_db_read():
    import sqlite3
    ghost_db = _vg_helper_db_path()
    if not ghost_db.exists():
        return None
    try:
        conn = sqlite3.connect(str(ghost_db))
        cur = conn.execute("SELECT phone, session_file, is_linked FROM helper_account WHERE id = 1")
        row = cur.fetchone()
        conn.close()
        return row
    except Exception as e:
        logger.error(f"Error reading VentoGhost helper_account: {e}")
        return None


def _vg_helper_db_set_linked(phone, session_file):
    import sqlite3
    ghost_db = _vg_helper_db_path()
    try:
        ghost_db.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(ghost_db))
        conn.execute("CREATE TABLE IF NOT EXISTS helper_account (id INTEGER PRIMARY KEY CHECK (id = 1), phone TEXT, session_file TEXT, is_linked INTEGER)")
        conn.execute("INSERT OR REPLACE INTO helper_account (id, phone, session_file, is_linked) VALUES (1, ?, ?, 1)", (phone, session_file))
        conn.commit()
        conn.close()
    except Exception as e:
        logger.error(f"Error writing VentoGhost helper_account: {e}")


def _vg_helper_db_unlink():
    import sqlite3
    ghost_db = _vg_helper_db_path()
    if not ghost_db.exists():
        return
    try:
        conn = sqlite3.connect(str(ghost_db))
        conn.execute("UPDATE helper_account SET is_linked = 0 WHERE id = 1")
        conn.commit()
        conn.close()
    except Exception as e:
        logger.error(f"Error unlinking VentoGhost helper_account: {e}")


async def _vg_helper_cleanup(uid):
    flow = _vg_helper_flow.pop(uid, None)
    if flow and flow.get("client"):
        try:
            await flow["client"].disconnect()
        except Exception:
            pass


async def _vg_helper_finish(flow_client, message, phone):
    try:
        me = await flow_client.get_me()
    except Exception:
        me = None
    try:
        await flow_client.disconnect()
    except Exception:
        pass
    try:
        storage = getattr(flow_client, "storage", None)
        if storage is not None and hasattr(storage, "close"):
            storage.close()
    except Exception:
        pass
    _vg_helper_db_set_linked(phone, str(_vg_helper_session_path()))
    ghost_started, ghost_msg = restart_ventoghost()
    name = getattr(me, "first_name", "") or ""
    username = getattr(me, "username", "") or ""
    detail = f"@{username}" if username else name
    reply_text = f"✅ Helper akkaunt muvaffaqiyatli ulandi va tekshirildi!\n\n📱 `{phone}`"
    if detail:
        reply_text += f"\n👤 {detail}"
    if ghost_started:
        reply_text += f"\n\n✅ {ghost_msg}"
    else:
        reply_text += f"\n\n⚠️ {ghost_msg}"
    await message.reply_text(
        reply_text,
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")]])
    )


@Client.on_callback_query(filters.regex("^admin_ventoghost$"))
async def admin_ventoghost_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_ventoghost(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q!", show_alert=True)
        return
    
    text = "👻 **VentoGhost Boshqaruvi**\n\nQuyidagi bo'limni tanlang:"
    keyboard = [
        [InlineKeyboardButton("🔑 Token sozlamasi", callback_data="vg_token_menu")],
        [InlineKeyboardButton("👤 Helper akkaunt", callback_data="vg_helper_menu")],
        [InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")],
    ]
    await cq.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard))
    await cq.answer()


async def _vg_token_view(client: Client, cq: CallbackQuery):
    from database import get_bot_setting
    from config import VENTOGHOST_URL
    
    token = await get_bot_setting("ventoghost_bot_token")
    masked_token = f"{token[:8]}••••••••••{token[-4:]}" if token else "❌ Sozlanmagan"
    
    text = "🔑 **VentoGhost Token sozlamasi**\n\n"
    if VENTOGHOST_URL:
        text += f"🔗 URL: `{VENTOGHOST_URL}`\n\n"
    else:
        text += "⚠️ URL sozlanmagan!\n\n"
    
    text += f"🔑 Bot Token: `{masked_token}`\n\n"
    text += "VentoGhost - anonim ko'rish bot."
    
    keyboard = []
    if token:
        keyboard.append([InlineKeyboardButton("🔄 Tokenni o'zgartirish", callback_data="vg_set_token")])
        keyboard.append([InlineKeyboardButton("🗑 Tokenni o'chirish", callback_data="vg_delete_token")])
    else:
        keyboard.append([InlineKeyboardButton("🔑 Tokenni ulash", callback_data="vg_set_token")])
    keyboard.append([InlineKeyboardButton("⬅️ Orqaga", callback_data="admin_ventoghost")])
    
    await cq.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard))


@Client.on_callback_query(filters.regex("^vg_token_menu$"))
async def vg_token_menu_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_ventoghost(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q!", show_alert=True)
        return
    await _vg_token_view(client, cq)
    await cq.answer()


async def _vg_helper_menu_view(client: Client, cq: CallbackQuery):
    session_exists = _vg_helper_session_exists()
    row = _vg_helper_db_read()
    phone = row[0] if row else None
    is_linked = bool(row and row[2])
    active = session_exists and is_linked
    
    text = "👤 **Helper akkaunt**\n\n"
    if active:
        text += f"🟢 Ulangan\n📱 `{phone}`\n\nBu akkaunt VentoGhost tomonidan stories/postlarni ko'rish uchun ishlatiladi."
    else:
        text += "🔴 Ulanmagan\n\nHelper akkaunt ulang — Telegram akkauntingiz bilan kirish kodingizni yuboring."
    
    keyboard = [
        [InlineKeyboardButton("🔌 Uzish (Logout)", callback_data="vg_helper_unlink")] if active else [InlineKeyboardButton("📲 Akkaunt ulash", callback_data="vg_helper_link")],
        [InlineKeyboardButton("⬅️ Orqaga", callback_data="admin_ventoghost")],
    ]
    await cq.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard))


@Client.on_callback_query(filters.regex("^vg_helper_menu$"))
async def vg_helper_menu_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_ventoghost(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q!", show_alert=True)
        return
    await _vg_helper_menu_view(client, cq)
    await cq.answer()


@Client.on_callback_query(filters.regex("^vg_helper_link$"))
async def vg_helper_link_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_ventoghost(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q!", show_alert=True)
        return
    _ventoghost_states[cq.from_user.id] = "vg_helper_phone"
    await cq.message.edit_text(
        "📱 **Helper akkaunt ulash**\n\nTelefon raqamingizni yuboring (masalan: `+998901234567`).\n\nTelegram ilovasiga tasdiqlash kodi yuboriladi.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Orqaga", callback_data="vg_helper_menu")]])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^vg_helper_unlink$"))
async def vg_helper_unlink_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_ventoghost(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q!", show_alert=True)
        return
    from pathlib import Path
    removed = False
    for base in (_vg_helper_session_path().parent, _vg_helper_data_dir(), _vg_ghost_dir()):
        for suffix in (".session", ".session-journal", ".session-wal", ".session-shm"):
            p = base / f"ghost_helper{suffix}"
            try:
                if p.exists():
                    p.unlink()
                    removed = True
            except Exception as e:
                logger.error(f"Failed to remove {p}: {e}")
    _vg_helper_db_unlink()
    ghost_started, ghost_msg = restart_ventoghost()
    text = "✅ Helper akkaunt uzildi." if removed else "ℹ️ Helper session fayli topilmadi, lekin holat tozalandi."
    if ghost_started:
        text += f"\n\n✅ {ghost_msg}"
    else:
        text += f"\n\n⚠️ {ghost_msg}"
    await cq.answer("✅ Helper uzildi.")
    await cq.message.edit_text(
        text,
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Orqaga", callback_data="vg_helper_menu")]])
    )


@Client.on_callback_query(filters.regex("^vg_set_token$"))
async def vg_set_token_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_ventoghost(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q!", show_alert=True)
        return
    _ventoghost_states[cq.from_user.id] = "waiting_token"
    await cq.message.edit_text(
        "🔑 **VentoGhost Bot Token**\n\nBotFather'dan olingan tokenni yuboring:\n\nFormat: `1234567890:ABCdefGHIjklMNOpqrSTUvwxYZ`",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="admin_ventoghost")]])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^vg_delete_token$"))
async def vg_delete_token_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_ventoghost(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q!", show_alert=True)
        return
    from database import set_bot_setting
    await set_bot_setting("ventoghost_bot_token", "")
    await cq.answer("✅ Token o'chirildi.")
    await _vg_token_view(client, cq)


# ===================== VentoAPI Management =====================

_ventoapi_states = {}

@Client.on_callback_query(filters.regex("^admin_ventoapi$"))
async def admin_ventoapi_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_ventoapi(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q!", show_alert=True)
        return
    
    from database import get_bot_setting, set_bot_setting
    from config import VENTOAPI_URL
    
    token = await get_bot_setting("ventoapi_bot_token")
    masked_token = f"{token[:8]}••••••••••{token[-4:]}" if token else "❌ Sozlanmagan"
    
    text = "🚀 **VentoAPI Boshqaruvi**\n\n"
    if VENTOAPI_URL:
        text += f"🔗 URL: `{VENTOAPI_URL}`\n\n"
    else:
        text += "⚠️ URL sozlanmagan!\n\n"
    
    text += f"🔑 Bot Token: `{masked_token}`\n\n"
    text += "VentoAPI - dasturchilar portali (AI Gateway + Ghost API)."
    
    keyboard = []
    if token:
        keyboard.append([InlineKeyboardButton("🔄 Tokenni o'zgartirish", callback_data="vapi_set_token")])
        keyboard.append([InlineKeyboardButton("🗑 Tokenni o'chirish", callback_data="vapi_delete_token")])
    else:
        keyboard.append([InlineKeyboardButton("🔑 Tokenni ulash", callback_data="vapi_set_token")])
    keyboard.append([InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")])
    
    await cq.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard))
    await cq.answer()


@Client.on_callback_query(filters.regex("^vapi_set_token$"))
async def vapi_set_token_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_ventoapi(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q!", show_alert=True)
        return
    _ventoapi_states[cq.from_user.id] = "waiting_token"
    await cq.message.edit_text(
        "🔑 **VentoAPI Bot Token**\n\nBotFather'dan olingan tokenni yuboring:\n\nFormat: `1234567890:ABCdefGHIjklMNOpqrSTUvwxYZ`",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="admin_ventoapi")]])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^vapi_delete_token$"))
async def vapi_delete_token_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_ventoapi(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q!", show_alert=True)
        return
    from database import set_bot_setting
    await set_bot_setting("ventoapi_bot_token", "")
    await cq.answer("✅ Token o'chirildi.")
    await admin_ventoapi_callback(client, cq)


@Client.on_message(filters.private & filters.text & ~filters.bot, group=-15)
async def vento_subsystem_input_handler(client: Client, message: Message):
    uid = message.from_user.id
    vg_state = _ventoghost_states.get(uid)
    vapi_state = _ventoapi_states.get(uid)
    
    if vg_state == "waiting_token":
        text = message.text.strip()
        if not text.startswith(("1", "2", "3", "4", "5", "6", "7", "8", "9")) or ":" not in text:
            await message.reply_text("❌ Noto'g'ri token format!")
            await message.stop_propagation()
            return
        
        import httpx
        try:
            async with httpx.AsyncClient(timeout=10) as http_client:
                response = await http_client.get(f"https://api.telegram.org/bot{text}/getMe")
                data = response.json()
                if not data.get("ok"):
                    await message.reply_text(f"❌ Noto'g'ri token: {data.get('description', 'Unknown error')}")
                    await message.stop_propagation()
                    return
                bot_info = data["result"]
                username = bot_info.get("username", "")
                
                from database import set_bot_setting
                await set_bot_setting("ventoghost_bot_token", text)
                
                from pathlib import Path
                ghost_env_path = Path(__file__).resolve().parents[2] / "VentoGhost" / ".env"
                try:
                    ghost_env_path.parent.mkdir(parents=True, exist_ok=True)
                    if ghost_env_path.exists():
                        lines = ghost_env_path.read_text().splitlines()
                    else:
                        lines = []
                    with open(ghost_env_path, "w") as f:
                        token_updated = False
                        for line in lines:
                            if line.startswith("GHOST_BOT_TOKEN="):
                                f.write(f"GHOST_BOT_TOKEN={text}\n")
                                token_updated = True
                            elif line.startswith("BOT_TOKEN="):
                                f.write(f"BOT_TOKEN={text}\n")
                                token_updated = True
                            else:
                                f.write(line + "\n")
                        if not token_updated:
                            f.write(f"GHOST_BOT_TOKEN={text}\n")
                except Exception as e:
                    logger.error(f"Error syncing token to VentoGhost .env: {e}")
                
                _ventoghost_states.pop(uid, None)
                
                # Restart VentoGhost
                ghost_started, ghost_msg = restart_ventoghost()
                
                masked = f"{text[:8]}••••••••••{text[-4:]}"
                reply_text = f"✅ Token saqlandi!\n\n🤖 Bot: @{username}\n🔑 Token: `{masked}`"
                if ghost_started:
                    reply_text += f"\n\n✅ {ghost_msg}"
                else:
                    reply_text += f"\n\n⚠️ {ghost_msg}"
                
                await message.reply_text(
                    reply_text,
                    reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")]])
                )
        except Exception as e:
            await message.reply_text(f"❌ Noto'g'ri token: {e}")
        
        await message.stop_propagation()
    
    elif vg_state == "vg_helper_phone":
        phone = message.text.strip().replace(" ", "")
        if not (phone.startswith("+") and phone[1:].isdigit()):
            await message.reply_text("❌ Noto'g'ri telefon raqami! Masalan: `+998901234567`")
            await message.stop_propagation()
            return
        sessions_dir = _vg_helper_session_path().parent
        sessions_dir.mkdir(parents=True, exist_ok=True)
        temp_helper = Client(str(_vg_helper_session_path()), api_id=config.API_ID, api_hash=config.API_HASH)
        try:
            await temp_helper.connect()
            sent = await temp_helper.send_code(phone)
        except Exception as e:
            try:
                await temp_helper.disconnect()
            except Exception:
                pass
            await message.reply_text(f"❌ Kod yuborilmadi: {e}")
            _ventoghost_states.pop(uid, None)
            await message.stop_propagation()
            return
        _vg_helper_flow[uid] = {"client": temp_helper, "phone": phone, "phone_code_hash": sent.phone_code_hash}
        _ventoghost_states[uid] = "vg_helper_otp"
        await message.reply_text("🔐 Telegram ilovasiga yuborilgan tasdiqlash kodini kiriting (masalan: `1 2 3 4 5`):")
        await message.stop_propagation()
    
    elif vg_state == "vg_helper_otp":
        flow = _vg_helper_flow.get(uid)
        if not flow:
            _ventoghost_states.pop(uid, None)
            await message.reply_text("❌ Sessiya muddati tugagan. Qaytadan urinib ko'ring.")
            await message.stop_propagation()
            return
        code = message.text.strip().replace(" ", "")
        try:
            await flow["client"].sign_in(flow["phone"], flow["phone_code_hash"], code)
        except SessionPasswordNeeded:
            _ventoghost_states[uid] = "vg_helper_2fa"
            await message.reply_text("🔐 2FA (cloud) parolini kiriting:")
            await message.stop_propagation()
            return
        except Exception as e:
            await _vg_helper_cleanup(uid)
            _ventoghost_states.pop(uid, None)
            await message.reply_text(f"❌ Kod xato yoki xatolik: {e}")
            await message.stop_propagation()
            return
        await _vg_helper_finish(flow["client"], message, flow["phone"])
        await _vg_helper_cleanup(uid)
        _ventoghost_states.pop(uid, None)
        await message.stop_propagation()
    
    elif vg_state == "vg_helper_2fa":
        flow = _vg_helper_flow.get(uid)
        if not flow:
            _ventoghost_states.pop(uid, None)
            await message.reply_text("❌ Sessiya muddati tugagan. Qaytadan urinib ko'ring.")
            await message.stop_propagation()
            return
        try:
            await flow["client"].check_password(message.text.strip())
        except Exception as e:
            await message.reply_text(f"❌ Parol xato: {e}\nQaytadan kiriting:")
            await message.stop_propagation()
            return
        await _vg_helper_finish(flow["client"], message, flow["phone"])
        await _vg_helper_cleanup(uid)
        _ventoghost_states.pop(uid, None)
        await message.stop_propagation()
    
    elif vapi_state == "waiting_token":
        text = message.text.strip()
        if not text.startswith(("1", "2", "3", "4", "5", "6", "7", "8", "9")) or ":" not in text:
            await message.reply_text("❌ Noto'g'ri token format!")
            await message.stop_propagation()
            return
        
        import httpx
        try:
            async with httpx.AsyncClient(timeout=10) as http_client:
                response = await http_client.get(f"https://api.telegram.org/bot{text}/getMe")
                data = response.json()
                if not data.get("ok"):
                    await message.reply_text(f"❌ Noto'g'ri token: {data.get('description', 'Unknown error')}")
                    await message.stop_propagation()
                    return
                bot_info = data["result"]
                username = bot_info.get("username", "")
                
                from database import set_bot_setting
                await set_bot_setting("ventoapi_bot_token", text)
                
                from pathlib import Path
                ventoapi_env_path = Path(__file__).resolve().parents[2] / "VentoAPI" / ".env"
                try:
                    ventoapi_env_path.parent.mkdir(parents=True, exist_ok=True)
                    if ventoapi_env_path.exists():
                        lines = ventoapi_env_path.read_text().splitlines()
                    else:
                        lines = []
                    with open(ventoapi_env_path, "w") as f:
                        token_updated = False
                        for line in lines:
                            if line.startswith("API_BOT_TOKEN="):
                                f.write(f"API_BOT_TOKEN={text}\n")
                                token_updated = True
                            elif line.startswith("BOT_TOKEN="):
                                f.write(f"BOT_TOKEN={text}\n")
                                token_updated = True
                            else:
                                f.write(line + "\n")
                        if not token_updated:
                            f.write(f"API_BOT_TOKEN={text}\n")
                except Exception as e:
                    logger.error(f"Error syncing token to VentoAPI .env: {e}")
                
                _ventoapi_states.pop(uid, None)
                
                # Restart VentoAPI
                api_started, api_msg = restart_ventoapi()
                
                masked = f"{text[:8]}••••••••••{text[-4:]}"
                reply_text = f"✅ Token saqlandi!\n\n🤖 Bot: @{username}\n🔑 Token: `{masked}`"
                if api_started:
                    reply_text += f"\n\n✅ {api_msg}"
                else:
                    reply_text += f"\n\n⚠️ {api_msg}"
                
                await message.reply_text(
                    reply_text,
                    reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")]])
                )
        except Exception as e:
            await message.reply_text(f"❌ Noto'g'ri token: {e}")
        
        await message.stop_propagation()


# ===================== Broadcast & Group Ad Manager =====================

_broadcast_states = {}  # admin_id -> broadcast state dict
_broadcast_tasks = {}   # task_id -> asyncio.Task
_broadcast_controls = {}  # task_id -> {"pause": bool, "stop": bool}


async def _get_broadcast_targets(mode: str):
    """Get target list based on broadcast mode."""
    targets = []
    if mode in ("users", "both"):
        user_ids = await get_all_registered_user_ids()
        user_ids = [u for u in user_ids if not is_admin(u)]
        targets.extend([("user", u) for u in user_ids])
    if mode in ("groups", "both"):
        groups = await get_all_bot_groups(active_only=True)
        targets.extend([("group", g["chat_id"]) for g in groups])
    return targets


async def _build_broadcast_preflight(mode: str) -> str:
    """Build pre-flight summary text."""
    lines = ["📢 **Reklama Tarqatish — Pre-Flight Summary**\n"]

    if mode in ("users", "both"):
        user_stats = await get_broadcast_user_stats()
        lines.append("👤 **Foydalanuvchilar:**")
        lines.append(f"  • Jami: {user_stats['total_users']} ta")
        lines.append(f"  • Faol (bloklamagan): {user_stats['active_users']} ta")
        lines.append(f"  • Bloklagan: {user_stats['blocked_users']} ta\n")

    if mode in ("groups", "both"):
        group_stats = await get_broadcast_group_stats()
        lines.append("👥 **Guruhlar:**")
        lines.append(f"  • Jami guruhlar: {group_stats['total_groups']} ta")
        lines.append(f"  • Yozish mumkin: {group_stats['writable_groups']} ta")
        lines.append(f"  • Cheklangan: {group_stats['restricted_groups']} ta")
        lines.append(f"  • Jami a'zolar: {group_stats['total_members']} nafar\n")

    targets = await _get_broadcast_targets(mode)
    lines.append(f"🎯 **Jami nishonlar:** {len(targets)} ta")
    lines.append("\nQuyidagi xabaringizni yuboring (matn, rasm, video, GIF, ovoz, sticker, Premium emoji, inline tugmalar yoki forward qilingan xabar):")

    return "\n".join(lines)


@Client.on_callback_query(filters.regex("^admin_broadcast$"))
async def admin_broadcast_callback(client: Client, cq: CallbackQuery):
    """Show broadcast mode selection."""
    if not await can_manage_broadcast(cq.from_user.id):
        await cq.answer("❌ Sizda Reklama Tarqatish huquqi yo'q!", show_alert=True)
        return

    text = (
        "📢 **Reklama Tarqatish**\n\n"
        "Qaysi nishonga reklama tarqatmoqchisiz?\n\n"
        "👤 **Foydalanuvchilar** — faqat DM xabarlar\n"
        "👥 **Guruhlar** — faqat bot turgan guruhlar\n"
        "🌐 **Ikkalasi** — DM va guruhlar"
    )

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("👤 Foydalanuvchilar", callback_data="broadcast_mode_users")],
        [InlineKeyboardButton("👥 Guruhlar", callback_data="broadcast_mode_groups")],
        [InlineKeyboardButton("🌐 Ikkalasi", callback_data="broadcast_mode_both")],
        [InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")],
    ])

    await cq.message.edit_text(text, reply_markup=keyboard)
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^broadcast_mode_(users|groups|both)$"))
async def broadcast_mode_callback(client: Client, cq: CallbackQuery):
    """Handle broadcast mode selection and show pre-flight summary."""
    if not await can_broadcast(cq.from_user.id):
        await cq.answer("❌ Sizda bu amallni bajarish uchun Broadcast huquqi yo'q!", show_alert=True)
        return

    mode = cq.matches[0].group(1)
    admin_id = cq.from_user.id

    # Store mode in state
    _broadcast_states[admin_id] = {"mode": mode, "step": "waiting_message"}

    # Build pre-flight summary
    preflight_text = await _build_broadcast_preflight(mode)

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("❌ Bekor qilish", callback_data="broadcast_cancel")],
    ])

    await cq.message.edit_text(preflight_text, reply_markup=keyboard)
    await cq.answer()


@Client.on_message(filters.private & ~filters.command(["start"]))
async def broadcast_message_handler(client: Client, message: Message):
    """Handle admin's broadcast message input."""
    admin_id = message.from_user.id
    state = _broadcast_states.get(admin_id)

    if not state or state.get("step") != "waiting_message":
        return

    if not await can_broadcast(admin_id):
        await message.reply_text("❌ Sizda bu amallni bajarish uchun Broadcast huquqi yo'q!")
        _broadcast_states.pop(admin_id, None)
        return

    # Store the message for broadcasting
    state["source_msg_id"] = message.id
    state["chat_id"] = message.chat.id
    state["step"] = "confirm"

    # Show preview confirmation
    mode = state.get("mode", "users")
    mode_label = {"users": "👤 Foydalanuvchilar", "groups": "👥 Guruhlar", "both": "🌐 Ikkalasi"}.get(mode, mode)

    preview_text = (
        f"📢 **Broadcastni tasdiqlash**\n\n"
        f"🎯 **Nishon:** {mode_label}\n\n"
        f"📝 **Xabar:**\n"
        f"(Yuborilgan xabar preview)\n\n"
        f"Qaysi usulda yuborilsin?"
    )

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("📋 Copy (Premium emoji & media)", callback_data="broadcast_copy")],
        [InlineKeyboardButton("↪️ Forward", callback_data="broadcast_forward")],
        [InlineKeyboardButton("🚀 Boshlash", callback_data="broadcast_start")],
        [InlineKeyboardButton("❌ Bekor qilish", callback_data="broadcast_cancel")],
    ])

    await message.reply_text(preview_text, reply_markup=keyboard)


@Client.on_callback_query(filters.regex(r"^broadcast_(copy|forward)$"))
async def broadcast_method_callback(client: Client, cq: CallbackQuery):
    """Handle copy vs forward method selection."""
    admin_id = cq.from_user.id
    state = _broadcast_states.get(admin_id)

    if not state or state.get("step") != "confirm":
        await cq.answer("❌ Broadcast holati topilmadi!", show_alert=True)
        return

    method = cq.matches[0].group(1)
    state["method"] = method

    # Update the confirmation message to show selected method
    mode = state.get("mode", "users")
    mode_label = {"users": "👤 Foydalanuvchilar", "groups": "👥 Guruhlar", "both": "🌐 Ikkalasi"}.get(mode, mode)
    method_label = "📋 Copy" if method == "copy" else "↪️ Forward"

    preview_text = (
        f"📢 **Broadcastni tasdiqlash**\n\n"
        f"🎯 **Nishon:** {mode_label}\n"
        f"📤 **Usul:** {method_label}\n\n"
        f"🚀 Boshlash uchun tugmani bosing:"
    )

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🚀 Boshlash", callback_data="broadcast_start")],
        [InlineKeyboardButton("❌ Bekor qilish", callback_data="broadcast_cancel")],
    ])

    await cq.message.edit_text(preview_text, reply_markup=keyboard)
    await cq.answer()


@Client.on_callback_query(filters.regex("^broadcast_start$"))
async def broadcast_start_callback(client: Client, cq: CallbackQuery):
    """Start the broadcast."""
    admin_id = cq.from_user.id
    state = _broadcast_states.get(admin_id)

    if not state or state.get("step") != "confirm":
        await cq.answer("❌ Broadcast holati topilmadi!", show_alert=True)
        return

    if not await can_broadcast(admin_id):
        await cq.answer("❌ Sizda bu amallni bajarish uchun Broadcast huquqi yo'q!", show_alert=True)
        return

    mode = state.get("mode", "users")
    method = state.get("method", "copy")
    source_msg_id = state.get("source_msg_id")
    chat_id = state.get("chat_id")

    if not source_msg_id or not chat_id:
        await cq.answer("❌ Xabar topilmadi!", show_alert=True)
        return

    # Get targets
    targets = await _get_broadcast_targets(mode)
    if not targets:
        await cq.answer("❌ Nishonlar topilmadi!", show_alert=True)
        return

    # Create task ID and control flags (use timestamp as ID for callback compatibility)
    task_id = str(int(time.time() * 1000))
    _broadcast_controls[task_id] = {"pause": False, "stop": False}

    # Start broadcast task
    task = asyncio.create_task(
        _run_broadcast(client, admin_id, task_id, targets, source_msg_id, chat_id, method, cq.message)
    )
    _broadcast_tasks[task_id] = task

    await cq.answer("📢 Broadcast boshlandi!")


@Client.on_callback_query(filters.regex("^broadcast_cancel$"))
async def broadcast_cancel_callback(client: Client, cq: CallbackQuery):
    """Cancel broadcast."""
    admin_id = cq.from_user.id
    _broadcast_states.pop(admin_id, None)

    try:
        await cq.message.edit_text("❌ Broadcast bekor qilindi.")
    except Exception:
        pass
    await cq.answer("Bekor qilindi!")


@Client.on_callback_query(filters.regex(r"^broadcast_pause_(\d+)$"))
async def broadcast_pause_callback(client: Client, cq: CallbackQuery):
    """Pause/resume broadcast."""
    task_id = cq.matches[0].group(1)
    controls = _broadcast_controls.get(task_id)

    if not controls:
        await cq.answer("❌ Broadcast topilmadi!", show_alert=True)
        return

    controls["pause"] = not controls["pause"]
    status = "⏸ Pauza" if controls["pause"] else "▶️ Davom etmoqda"
    await cq.answer(f"{status}", show_alert=False)


@Client.on_callback_query(filters.regex(r"^broadcast_stop_(\d+)$"))
async def broadcast_stop_callback(client: Client, cq: CallbackQuery):
    """Stop broadcast."""
    task_id = cq.matches[0].group(1)
    controls = _broadcast_controls.get(task_id)

    if not controls:
        await cq.answer("❌ Broadcast topilmadi!", show_alert=True)
        return

    controls["stop"] = True
    await cq.answer("⏹ To'xtatish so'raldi...", show_alert=False)


async def _run_broadcast(client, admin_id, task_id, targets, source_msg_id, chat_id, method, status_msg):
    """Run the broadcast task with progress tracking."""
    controls = _broadcast_controls.get(task_id, {})
    sent = 0
    failed = 0
    blocked = 0
    start_time = time.time()

    total = len(targets)

    async def _edit_status():
        try:
            progress = int((sent + failed + blocked) / total * 100) if total > 0 else 0
            bar_length = 10
            filled = int(bar_length * progress / 100)
            bar = "█" * filled + "░" * (bar_length - filled)

            pause_btn = "▶️ Davom ettirish" if controls.get("pause") else "⏸ Pauza"
            pause_cb = f"broadcast_pause_{task_id}"

            text = (
                f"📢 **Broadcast davom etmoqda...**\n\n"
                f"[{bar}] {progress}%\n"
                f"✅ Yetkazildi: {sent}\n"
                f"❌ Xato: {failed}\n"
                f"🚫 Bloklagan: {blocked}\n"
                f"📊 Jami: {total}"
            )

            keyboard = InlineKeyboardMarkup([
                [InlineKeyboardButton(pause_btn, callback_data=pause_cb)],
                [InlineKeyboardButton("⏹ Tugatish", callback_data=f"broadcast_stop_{task_id}")],
            ])

            await status_msg.edit_text(text, reply_markup=keyboard)
        except Exception:
            pass

    # Initial status
    await _edit_status()

    for i, (target_type, target_id) in enumerate(targets, 1):
        # Check stop flag
        if controls.get("stop"):
            break

        # Check pause flag
        while controls.get("pause") and not controls.get("stop"):
            await asyncio.sleep(0.5)

        if controls.get("stop"):
            break

        try:
            if method == "copy":
                await client.copy_message(
                    chat_id=target_id,
                    from_chat_id=chat_id,
                    message_id=source_msg_id
                )
            else:  # forward
                await client.forward_message(
                    chat_id=target_id,
                    from_chat_id=chat_id,
                    message_id=source_msg_id
                )
            sent += 1
        except FloodWait as e:
            await asyncio.sleep(e.value + 2)
            try:
                if method == "copy":
                    await client.copy_message(
                        chat_id=target_id,
                        from_chat_id=chat_id,
                        message_id=source_msg_id
                    )
                else:
                    await client.forward_message(
                        chat_id=target_id,
                        from_chat_id=chat_id,
                        message_id=source_msg_id
                    )
                sent += 1
            except Exception:
                failed += 1
        except Exception as e:
            err = str(e).lower()
            if "blocked" in err or "user is deactivated" in err or "chat not found" in err:
                blocked += 1
                # Mark user as blocked if it's a user target
                if target_type == "user":
                    try:
                        await mark_user_blocked(target_id)
                    except Exception:
                        pass
            else:
                failed += 1

        # Update status every 10 items or at the end
        if i % 10 == 0 or i == total:
            await _edit_status()

        # Throttle to avoid flood
        await asyncio.sleep(0.1)

    # Final report
    elapsed = time.time() - start_time
    elapsed_str = f"{int(elapsed // 60)} daqiqa {int(elapsed % 60)} soniya"

    final_text = (
        f"✅ **Broadcast yakunlandi!**\n\n"
        f"✅ Yetkazildi: **{sent}** ta\n"
        f"❌ Xato: **{failed}** ta\n"
        f"🚫 Bloklagan: **{blocked}** ta\n"
        f"📊 Jami: **{total}** ta\n"
        f"⏱ Sarflangan vaqt: **{elapsed_str}**"
    )

    try:
        await status_msg.edit_text(final_text)
    except Exception:
        pass

    # Cleanup
    _broadcast_controls.pop(task_id, None)
    _broadcast_tasks.pop(task_id, None)
    _broadcast_states.pop(admin_id, None)


# ===================== VentoPay Admin Monitoring =====================

@Client.on_callback_query(filters.regex("^admin_paybot$") & is_admin_callback_filter)
async def admin_paybot_callback(client: Client, cq: CallbackQuery):
    """Show VentoPay admin monitoring panel."""
    if not await can_manage_paybot(cq.from_user.id):
        await cq.answer("❌ Sizda VentoPay boshqarish huquqi yo'q!", show_alert=True)
        return

    try:
        from plugins.paybot import get_paybot_status, get_paybot_transactions_page
        status = await get_paybot_status()
        stats = status.get("stats", {})

        # Build status text
        running_status = "🟢 Ishlayapti" if status.get("running") else "🔴 O'chiq"
        username = status.get("username") or "N/A"

        token_status = "✅ O'rnatilgan" if status.get('token_set') else "❌ O'rnatilmagan"

        # Safe stats extraction with None handling
        inflows = stats.get('inflows') or {}
        card_stats = inflows.get('card') or {}
        stars_stats = inflows.get('stars') or {}
        gift_stats = inflows.get('gift') or {}

        card_total = card_stats.get('total') or 0
        card_count = card_stats.get('count') or 0
        stars_total = stars_stats.get('total') or 0
        stars_count = stars_stats.get('count') or 0
        gift_total = gift_stats.get('total') or 0
        gift_count = gift_stats.get('count') or 0
        total_spent = stats.get('total_spent') or 0
        total_spent_count = stats.get('total_spent_count') or 0
        pending_checks = stats.get('pending_checks') or 0
        total_balance = stats.get('total_balance') or 0

        text = (
            f"💳 **VentoPay Boshqaruvi**\n\n"
            f"🤖 **PayBot:** {running_status}\n"
            f"📱 **Username:** @{username}\n"
            f"🔑 **Token:** {token_status}\n\n"
            f"💳 **Karta:** `{status.get('card_number', 'N/A')}`\n"
            f"👤 **Egasi:** {status.get('card_holder', 'N/A')}\n"
            f"💱 **Kurs:** 1⭐ = {status.get('star_rate_uzs', 250)} UZS\n"
            f"💸 **Komissiya:** {status.get('commission_percent', 0)}%\n\n"
            f"📊 **Statistika:**\n"
            f"  • Karta orqali: {card_total:.2f}⭐ ({card_count} ta)\n"
            f"  • Telegram Stars: {stars_total:.2f}⭐ ({stars_count} ta)\n"
            f"  • Gift: {gift_total:.2f}⭐ ({gift_count} ta)\n"
            f"  • Jami sarflangan: {total_spent:.2f}⭐ ({total_spent_count} ta)\n"
            f"  • Kutilayotgan cheklar: {pending_checks} ta\n"
            f"  • Jami balans: {total_balance:.2f}⭐"
        )

        # Check paylog permission for button visibility
        can_paylog = await can_manage_paylog(cq.from_user.id)

        keyboard = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("▶️ Ishga tushirish" if not status.get("running") else "⏹ To'xtatish",
                                   callback_data="paybot_toggle"),
                InlineKeyboardButton("🔄 Qayta ishga tushirish", callback_data="paybot_restart"),
            ],
            [
                InlineKeyboardButton("🔑 Token kiritish", callback_data="paybot_set_token"),
                InlineKeyboardButton("⚙️ Sozlamalar", callback_data="paybot_settings"),
            ],
            [
                InlineKeyboardButton("💳 To'lov manzillari", callback_data="paybot_methods"),
                InlineKeyboardButton("📜 Tranzaksiyalar", callback_data="paybot_transactions_0"),
            ],
            [
                InlineKeyboardButton("🔍 ID tekshirish", callback_data="paybot_check_user"),
                InlineKeyboardButton("💰 Balans tahrirlash", callback_data="paybot_adjust"),
            ],
        ])

        # Add Log Guruhi button if user has permission
        if can_paylog:
            keyboard.inline_keyboard.append([
                InlineKeyboardButton("📢 Log Guruhi", callback_data="paybot_log_group")
            ])

        keyboard.inline_keyboard.append([InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")])

        await cq.message.edit_text(text, reply_markup=keyboard)
        await cq.answer()

    except Exception as e:
        logger.error(f"VentoPay admin panel error: {e}")
        await cq.answer("❌ Xatolik yuz berdi", show_alert=True)


@Client.on_callback_query(filters.regex("^paybot_toggle$") & is_admin_callback_filter)
async def paybot_toggle_callback(client: Client, cq: CallbackQuery):
    """Toggle PayBot on/off."""
    if not await can_manage_paybot(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q", show_alert=True)
        return

    try:
        from plugins.paybot import is_paybot_running, start_paybot, stop_paybot

        if is_paybot_running():
            await stop_paybot()
            await cq.answer("⏹ PayBot to'xtatildi", show_alert=True)
        else:
            success = await start_paybot()
            if success:
                await cq.answer("▶️ PayBot ishga tushdi", show_alert=True)
            else:
                await cq.answer("❌ PayBot ishga tushmadi. Tokenni tekshiring.", show_alert=True)

        # Refresh panel
        await admin_paybot_callback(client, cq)

    except Exception as e:
        logger.error(f"PayBot toggle error: {e}")
        await cq.answer("❌ Xatolik", show_alert=True)


@Client.on_callback_query(filters.regex("^paybot_restart$") & is_admin_callback_filter)
async def paybot_restart_callback(client: Client, cq: CallbackQuery):
    """Restart PayBot."""
    if not await can_manage_paybot(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q", show_alert=True)
        return

    try:
        from plugins.paybot import restart_paybot
        success = await restart_paybot()
        if success:
            await cq.answer("🔄 PayBot qayta ishga tushdi", show_alert=True)
        else:
            await cq.answer("❌ Qayta ishga tushirish muvaffaqiyatsiz", show_alert=True)

        await admin_paybot_callback(client, cq)

    except Exception as e:
        logger.error(f"PayBot restart error: {e}")
        await cq.answer("❌ Xatolik", show_alert=True)


@Client.on_callback_query(filters.regex("^paybot_settings$"))
async def paybot_settings_callback(client: Client, cq: CallbackQuery):
    """Show PayBot settings menu with editable options."""
    if not await can_manage_paybot(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q", show_alert=True)
        return

    try:
        from plugins.paybot import get_paybot_status
        status = await get_paybot_status()

        token_status = "✅ O'rnatilgan" if status.get('token_set') else "❌ O'rnatilmagan"
        text = (
            f"⚙️ **VentoPay Sozlamalari**\n\n"
            f"🔑 **Token:** {token_status}\n"
            f"📱 **Username:** @{status.get('username', 'N/A')}\n"
            f"💳 **Karta raqami:** `{status.get('card_number', 'N/A')}`\n"
            f"👤 **Karta egasi:** {status.get('card_holder', 'N/A')}\n"
            f"💱 **Kurs (UZS/⭐):** {status.get('star_rate_uzs', 250)}\n"
            f"💸 **Komissiya:** {status.get('commission_percent', 0)}%\n\n"
            f"O'zgartirish uchun tugmani bosing:"
        )

        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("🔑 Bot Token ulash", callback_data="paybot_set_token")],
            [InlineKeyboardButton("💳 Karta raqami", callback_data="paybot_set_card")],
            [InlineKeyboardButton("👤 Karta egasi", callback_data="paybot_set_holder")],
            [InlineKeyboardButton("💱 Stars kursi (UZS)", callback_data="paybot_set_rate")],
            [InlineKeyboardButton("📊 Komissiya (%)", callback_data="paybot_set_commission")],
            [InlineKeyboardButton("🔙 Orqaga", callback_data="admin_paybot")],
        ])

        await cq.message.edit_text(text, reply_markup=keyboard)
        await cq.answer()

    except Exception as e:
        logger.error(f"PayBot settings error: {e}")
        await cq.answer("❌ Xatolik", show_alert=True)


@Client.on_callback_query(filters.regex("^paybot_set_token$"))
async def paybot_set_token_callback(client: Client, cq: CallbackQuery):
    """Prompt for PayBot token input."""
    if not await can_manage_paybot(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q", show_alert=True)
        return

    from plugins.menu import user_states
    user_states[cq.from_user.id] = "paybot_set_token"

    await cq.message.edit_text(
        "🔑 **Bot Token kiritish**\n\n"
        "@BotFather'dan olgan tokenni yuboring:\n\n"
        "Format: `123456789:ABCdefGHIjklMNOpqrsTUVwxyz`",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("❌ Bekor qilish", callback_data="paybot_settings")],
        ])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^paybot_set_card$"))
async def paybot_set_card_callback(client: Client, cq: CallbackQuery):
    """Prompt for card number input."""
    if not await can_manage_paybot(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q", show_alert=True)
        return

    from plugins.menu import user_states
    user_states[cq.from_user.id] = "paybot_set_card"

    await cq.message.edit_text(
        "💳 **Karta raqami kiritish**\n\n"
        "To'lov qabul qilinadigan karta raqamini yuboring:",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("❌ Bekor qilish", callback_data="paybot_settings")],
        ])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^paybot_set_holder$"))
async def paybot_set_holder_callback(client: Client, cq: CallbackQuery):
    """Prompt for card holder name input."""
    if not await can_manage_paybot(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q", show_alert=True)
        return

    from plugins.menu import user_states
    user_states[cq.from_user.id] = "paybot_set_holder"

    await cq.message.edit_text(
        "👤 **Karta egasi kiritish**\n\n"
        "Karta egasining to'liq ismini yuboring:",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("❌ Bekor qilish", callback_data="paybot_settings")],
        ])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^paybot_set_rate$"))
async def paybot_set_rate_callback(client: Client, cq: CallbackQuery):
    """Prompt for star rate input."""
    if not await can_manage_paybot(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q", show_alert=True)
        return

    from plugins.menu import user_states
    user_states[cq.from_user.id] = "paybot_set_rate"

    await cq.message.edit_text(
        "💱 **Stars kursi kiritish**\n\n"
        "1⭐ = necha UZS? (faqat raqam):",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("❌ Bekor qilish", callback_data="paybot_settings")],
        ])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^paybot_set_commission$"))
async def paybot_set_commission_callback(client: Client, cq: CallbackQuery):
    """Prompt for commission input."""
    if not await can_manage_paybot(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q", show_alert=True)
        return

    from plugins.menu import user_states
    user_states[cq.from_user.id] = "paybot_set_commission"

    await cq.message.edit_text(
        "📊 **Komissiya kiritish**\n\n"
        "Komissiya foizi (0-100):",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("❌ Bekor qilish", callback_data="paybot_settings")],
        ])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^paybot_methods$"))
async def paybot_methods_callback(client: Client, cq: CallbackQuery):
    """Show payment methods management menu."""
    if not await can_manage_paybot(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q", show_alert=True)
        return

    try:
        from plugins.paybot import get_payment_methods
        methods = get_payment_methods()

        text = "💳 **To'lov manzillari**\n\n"
        if not methods:
            text += "Hozircha to'lov usullari yo'q.\n\nYangi qo'shish uchun tugmani bosing:"
        else:
            text += f"Jami: {len(methods)} ta\n\n"
            for m in methods:
                status = "🟢" if m.get("enabled") else "🔴"
                text += f"{status} `#{m['id']}` **{m['title']}**\n"
                text += f"   📍 `{m['address']}`\n"
                if m.get("holder_note"):
                    text += f"   👤 {m['holder_note']}\n"
                text += "\n"

        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("➕ Yangi qo'shish", callback_data="paybot_method_add")],
        ])

        # Add buttons for each method
        for m in methods:
            method_id = m["id"]
            status = "🟢" if m.get("enabled") else "🔴"
            keyboard.inline_keyboard.append([
                InlineKeyboardButton(f"{status} {m['title']}", callback_data=f"paybot_method_edit_{method_id}")
            ])

        keyboard.inline_keyboard.append([InlineKeyboardButton("🔙 Orqaga", callback_data="admin_paybot")])

        await cq.message.edit_text(text, reply_markup=keyboard)
        await cq.answer()

    except Exception as e:
        logger.error(f"PayBot methods error: {e}")
        await cq.answer("❌ Xatolik", show_alert=True)


@Client.on_callback_query(filters.regex("^paybot_method_add$"))
async def paybot_method_add_callback(client: Client, cq: CallbackQuery):
    """Start adding new payment method."""
    if not await can_manage_paybot(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q", show_alert=True)
        return

    from plugins.menu import user_states
    user_states[cq.from_user.id] = "paybot_method_title"

    await cq.message.edit_text(
        "➕ **Yangi to'lov usuli qo'shish**\n\n"
        "1-qadam: Usul nomini kiriting\n"
        "(masalan: `💳 Uzcard`, `💎 Telegram Wallet (TON)`):",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("❌ Bekor qilish", callback_data="paybot_methods")],
        ])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^paybot_method_edit_(\d+)$"))
async def paybot_method_edit_callback(client: Client, cq: CallbackQuery):
    """Show payment method edit options."""
    if not await can_manage_paybot(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q", show_alert=True)
        return

    method_id = int(cq.matches[0].group(1))
    from plugins.paybot import get_payment_method, toggle_payment_method, delete_payment_method
    method = get_payment_method(method_id)

    if not method:
        await cq.answer("❌ Usul topilmadi", show_alert=True)
        return

    status = "🟢 Faol" if method.get("enabled") else "🔴 O'chiq"
    text = (
        f"💳 **{method['title']}**\n\n"
        f"📍 **Manzil:** `{method['address']}`\n"
        f"👤 **Ega/Izoh:** {method.get('holder_note', '—')}\n"
        f"📊 **Holat:** {status}\n\n"
        f"Amalni tanlang:"
    )

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("✏️ Manzilni tahrirlash", callback_data=f"paybot_method_addr_{method_id}")],
        [InlineKeyboardButton("👤 Ega/Izohni tahrirlash", callback_data=f"paybot_method_note_{method_id}")],
        [InlineKeyboardButton("🔄 Holatni almashtirish", callback_data=f"paybot_method_toggle_{method_id}")],
        [InlineKeyboardButton("🗑 O'chirib tashlash", callback_data=f"paybot_method_delete_{method_id}")],
        [InlineKeyboardButton("🔙 Orqaga", callback_data="paybot_methods")],
    ])

    await cq.message.edit_text(text, reply_markup=keyboard)
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^paybot_method_addr_(\d+)$"))
async def paybot_method_addr_callback(client: Client, cq: CallbackQuery):
    """Prompt for address edit."""
    if not await can_manage_paybot(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q", show_alert=True)
        return

    method_id = int(cq.matches[0].group(1))
    from plugins.menu import user_states
    user_states[cq.from_user.id] = f"paybot_method_addr_{method_id}"

    await cq.message.edit_text(
        "✏️ **Manzilni tahrirlash**\n\n"
        "Yangi manzil/raqamni kiriting:",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("❌ Bekor qilish", callback_data=f"paybot_method_edit_{method_id}")],
        ])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^paybot_method_note_(\d+)$"))
async def paybot_method_note_callback(client: Client, cq: CallbackQuery):
    """Prompt for holder note edit."""
    if not await can_manage_paybot(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q", show_alert=True)
        return

    method_id = int(cq.matches[0].group(1))
    from plugins.menu import user_states
    user_states[cq.from_user.id] = f"paybot_method_note_{method_id}"

    await cq.message.edit_text(
        "👤 **Ega/Izohni tahrirlash**\n\n"
        "Yangi ega ismi yoki izohni kiriting:",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("❌ Bekor qilish", callback_data=f"paybot_method_edit_{method_id}")],
        ])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^paybot_method_toggle_(\d+)$"))
async def paybot_method_toggle_callback(client: Client, cq: CallbackQuery):
    """Toggle payment method enabled status."""
    if not await can_manage_paybot(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q", show_alert=True)
        return

    method_id = int(cq.matches[0].group(1))
    from plugins.paybot import toggle_payment_method
    success = toggle_payment_method(method_id)

    if success:
        await cq.answer("✅ Holat o'zgartirildi", show_alert=True)
        await paybot_method_edit_callback(client, cq)
    else:
        await cq.answer("❌ Xatolik", show_alert=True)


@Client.on_callback_query(filters.regex(r"^paybot_method_delete_(\d+)$"))
async def paybot_method_delete_callback(client: Client, cq: CallbackQuery):
    """Delete payment method."""
    if not await can_manage_paybot(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q", show_alert=True)
        return

    method_id = int(cq.matches[0].group(1))
    from plugins.paybot import delete_payment_method
    success = delete_payment_method(method_id)

    if success:
        await cq.answer("✅ O'chirildi", show_alert=True)
        await paybot_methods_callback(client, cq)
    else:
        await cq.answer("❌ Xatolik", show_alert=True)


@Client.on_callback_query(filters.regex(r"^paybot_transactions_(\d+)$") & is_admin_callback_filter)
async def paybot_transactions_callback(client: Client, cq: CallbackQuery):
    """Show paginated transactions."""
    if not await can_manage_paybot(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q", show_alert=True)
        return

    try:
        page = int(cq.matches[0].group(1))
        from plugins.paybot import get_paybot_transactions_page

        txs, total = await get_paybot_transactions_page(page=page, per_page=10)
        total_pages = (total + 9) // 10

        if not txs:
            text = "📜 **Tranzaksiyalar**\n\nHozircha tranzaksiyalar yo'q."
        else:
            text = f"📜 **Tranzaksiyalar** (Sahifa {page + 1}/{total_pages})\n\n"
            for tx in txs:
                tx_id = tx["tx_id"]
                user_id = tx["user_id"]
                source = tx["source"]
                amount = tx["amount_stars"]
                created = datetime.fromtimestamp(tx["created_at"]).strftime("%d.%m %H:%M")
                sign = "+" if amount > 0 else ""
                text += f"`#{tx_id}` U:{user_id} {sign}{amount:.2f}⭐ [{source}] {created}\n"

        # Pagination buttons
        nav_buttons = []
        if page > 0:
            nav_buttons.append(InlineKeyboardButton("◀️", callback_data=f"paybot_transactions_{page - 1}"))
        nav_buttons.append(InlineKeyboardButton(f"{page + 1}/{total_pages}", callback_data="ignore_click"))
        if page < total_pages - 1:
            nav_buttons.append(InlineKeyboardButton("▶️", callback_data=f"paybot_transactions_{page + 1}"))

        keyboard = InlineKeyboardMarkup([
            nav_buttons,
            [InlineKeyboardButton("🔙 Orqaga", callback_data="admin_paybot")],
        ])

        await cq.message.edit_text(text, reply_markup=keyboard)
        await cq.answer()

    except Exception as e:
        logger.error(f"PayBot transactions error: {e}")
        await cq.answer("❌ Xatolik", show_alert=True)


@Client.on_callback_query(filters.regex("^paybot_check_user$") & is_admin_callback_filter)
async def paybot_check_user_callback(client: Client, cq: CallbackQuery):
    """Prompt for user ID to check balance."""
    if not await can_manage_paybot(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q", show_alert=True)
        return

    # Set state for user ID input
    from plugins.menu import user_states
    user_states[cq.from_user.id] = "paybot_check_user"

    await cq.message.edit_text(
        "🔍 **ID bo'yicha tekshirish**\n\n"
        "Foydalanuvchi ID'sini kiriting:",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("❌ Bekor qilish", callback_data="admin_paybot")],
        ])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^paybot_adjust$") & is_admin_callback_filter)
async def paybot_adjust_callback(client: Client, cq: CallbackQuery):
    """Prompt for balance adjustment."""
    if not await can_manage_paybot(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q", show_alert=True)
        return

    # Set state for balance adjustment
    from plugins.menu import user_states
    user_states[cq.from_user.id] = "paybot_adjust"

    await cq.message.edit_text(
        "💰 **Balans tahrirlash**\n\n"
        "Format: `user_id amount_stars reason`\n"
        "Masalan: `123456789 50 Bonus uchun`\n"
        "Manfiy summa uchun: `123456789 -20 Jarima`",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("❌ Bekor qilish", callback_data="admin_paybot")],
        ])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^paybot_log_group$"))
async def paybot_log_group_callback(client: Client, cq: CallbackQuery):
    """Show Pay Log group management panel."""
    if not await can_manage_paylog(cq.from_user.id):
        await cq.answer("❌ Sizda Pay Log Guruhi boshqarish huquqi yo'q!", show_alert=True)
        return

    try:
        from plugins.paybot import get_pay_log_chat_id, get_pay_log_topic_id

        chat_id = get_pay_log_chat_id()
        topic_id = get_pay_log_topic_id()

        if chat_id:
            topic_info = f" (Topic: `{topic_id}`)" if topic_id else ""
            text = (
                f"📢 **Pay Log Guruhi**\n\n"
                f"✅ **Bog'langan:**\n"
                f"📢 **Chat ID:** `{chat_id}`{topic_info}\n\n"
                f"🔍 Barcha tranzaksiyalar bu guruhga yuboriladi.\n"
                f"Qidirish: `#TX_123`, `#ID_456789`, `#KARTA`, `#STARS`"
            )
        else:
            text = (
                f"📢 **Pay Log Guruhi**\n\n"
                f"❌ **Bog'lanmagan**\n\n"
                f"Tranzaksiya loglarini qayerga yuborishni tanlang:\n\n"
                f"1. Guruhga o'ting\n"
                f"2. `/setpaylog` buyrug'ini yuboring\n"
                f"3. Yoki bu yerda chat ID kiriting"
            )

        keyboard = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("➕ Yangi guruhga bog'lash", callback_data="paybot_log_bind"),
                InlineKeyboardButton("❌ O'chirish", callback_data="paybot_log_unbind"),
            ],
            [InlineKeyboardButton("🔙 Orqaga", callback_data="admin_paybot")],
        ])

        await cq.message.edit_text(text, reply_markup=keyboard)
        await cq.answer()

    except Exception as e:
        logger.error(f"PayBot log group error: {e}")
        await cq.answer("❌ Xatolik", show_alert=True)


@Client.on_callback_query(filters.regex("^paybot_log_bind$"))
async def paybot_log_bind_callback(client: Client, cq: CallbackQuery):
    """Prompt for chat ID to bind."""
    if not await can_manage_paylog(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q", show_alert=True)
        return

    from plugins.menu import user_states
    user_states[cq.from_user.id] = "paybot_log_bind"

    await cq.message.edit_text(
        "📢 **Pay Log guruhini bog'lash**\n\n"
        "Chat ID'ni kiriting (masalan: `-1001234567890`):\n\n"
        "💡 **Maslahat:** Guruhga `/setpaylog` buyrug'ini yuborish osonroq!",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("❌ Bekor qilish", callback_data="paybot_log_group")],
        ])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^paybot_log_unbind$"))
async def paybot_log_unbind_callback(client: Client, cq: CallbackQuery):
    """Unbind Pay Log group."""
    if not await can_manage_paylog(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q", show_alert=True)
        return

    try:
        from plugins.paybot import clear_pay_log_group
        clear_pay_log_group()
        await cq.answer("✅ Pay Log guruhi o'chirildi", show_alert=True)
        await paybot_log_group_callback(client, cq)
    except Exception as e:
        logger.error(f"PayBot log unbind error: {e}")
        await cq.answer("❌ Xatolik", show_alert=True)


@Client.on_message(filters.private & filters.text & ~filters.command("start") & ~filters.bot, group=-2)
async def paybot_admin_input_handler(client: Client, message: Message):
    """Handle admin input for PayBot user check, balance adjust, and log group bind."""
    user_id = message.from_user.id

    from plugins.menu import user_states
    state = user_states.get(user_id)

    # Check appropriate permission based on state
    if state == "paybot_log_bind":
        if not await can_manage_paylog(user_id):
            user_states.pop(user_id, None)
            await message.reply_text("❌ Ruxsat yo'q!")
            return
    else:
        # Check if user is admin with paybot permission
        if not await can_manage_paybot(user_id):
            raise ContinuePropagation

    if state == "paybot_check_user":
        try:
            target_id = int(message.text.strip())
            from plugins.paybot import get_balance, get_transactions

            balance = get_balance(target_id)
            txs = get_transactions(user_id=target_id, limit=5)

            text = f"👤 **Foydalanuvchi:** `{target_id}`\n\n💰 **Balans:** `{balance:.2f}` ⭐\n\n📜 **So'nggi tranzaksiyalar:**\n"
            if txs:
                for tx in txs:
                    tx_id = tx["tx_id"]
                    source = tx["source"]
                    amount = tx["amount_stars"]
                    created = datetime.fromtimestamp(tx["created_at"]).strftime("%d.%m %H:%M")
                    sign = "+" if amount > 0 else ""
                    text += f"`#{tx_id}` {sign}{amount:.2f}⭐ [{source}] {created}\n"
            else:
                text += "Tranzaksiyalar yo'q"

            await message.reply_text(text)
            user_states.pop(user_id, None)

        except ValueError:
            await message.reply_text("❌ Noto'g'ri format. Faqat raqam kiriting.")
        except Exception as e:
            logger.error(f"PayBot check user error: {e}")
            await message.reply_text("❌ Xatolik yuz berdi")

    elif state == "paybot_adjust":
        try:
            parts = message.text.strip().split(None, 2)
            if len(parts) < 2:
                await message.reply_text("❌ Format: `user_id amount_stars reason`")
                return

            target_id = int(parts[0])
            amount = float(parts[1])
            reason = parts[2] if len(parts) > 2 else "Admin adjustment"

            from plugins.paybot import admin_adjust_balance
            success = await admin_adjust_balance(user_id, target_id, amount, reason)

            if success:
                await message.reply_text(f"✅ Balans tahrirlandi: `{target_id}` {amount:+.2f}⭐")
                user_states.pop(user_id, None)
            else:
                await message.reply_text("❌ Balans tahrirlashda xatolik")

        except ValueError:
            await message.reply_text("❌ Noto'g'ri format. `user_id amount_stars reason`")
        except Exception as e:
            logger.error(f"PayBot adjust error: {e}")
            await message.reply_text("❌ Xatolik yuz berdi")

    elif state == "paybot_set_token":
        try:
            token = message.text.strip()
            if not token or ":" not in token:
                await message.reply_text("❌ Noto'g'ri token formati. @BotFather'dan olingan to'liq tokenni yuboring.")
                return

            # Validate token by creating temporary client
            from pyrogram import Client as PyroClient
            temp_client = PyroClient("temp_paybot_check", api_id=6, api_hash="eb06d4abfb49dc3eeb1aeb98ae0f581e", bot_token=token)
            try:
                await temp_client.start()
                me = await temp_client.get_me()
                username = me.username or ""
                await temp_client.stop()
            except Exception as e:
                await message.reply_text(f"❌ Token yaroqsiz: {e}")
                return

            # Save settings
            from plugins.paybot import set_paybot_settings, start_paybot
            set_paybot_settings(token=token, username=username)

            # Hot-start PayBot
            success = await start_paybot(token=token, username=username)

            user_states.pop(user_id, None)
            if success:
                await message.reply_text(
                    f"✅ **PayBot muvaffaqiyatli ishga tushdi!**\n\n"
                    f"🤖 **Bot:** @{username}\n"
                    f"🔑 **Token:** saqlandi\n\n"
                    f"Endi PayBot foydalanuvchilar bilan ishlay oladi."
                )
            else:
                await message.reply_text(
                    f"⚠️ **Token saqlandi, lekin PayBot ishga tushmadi**\n\n"
                    f"🤖 **Bot:** @{username}\n\n"
                    f"Admin paneldan qayta ishga tushirishga harakat qiling."
                )

        except Exception as e:
            logger.error(f"PayBot token set error: {e}")
            await message.reply_text("❌ Xatolik yuz berdi")

    elif state == "paybot_set_card":
        try:
            card_number = message.text.strip()
            if not card_number:
                await message.reply_text("❌ Karta raqami bo'sh bo'lishi mumkin emas.")
                return

            from plugins.paybot import set_paybot_settings
            set_paybot_settings(card_number=card_number)
            user_states.pop(user_id, None)
            await message.reply_text(f"✅ **Karta raqami saqlandi:** `{card_number}`")

        except Exception as e:
            logger.error(f"PayBot card set error: {e}")
            await message.reply_text("❌ Xatolik yuz berdi")

    elif state == "paybot_set_holder":
        try:
            card_holder = message.text.strip()
            if not card_holder:
                await message.reply_text("❌ Karta egasi bo'sh bo'lishi mumkin emas.")
                return

            from plugins.paybot import set_paybot_settings
            set_paybot_settings(card_holder=card_holder)
            user_states.pop(user_id, None)
            await message.reply_text(f"✅ **Karta egasi saqlandi:** {card_holder}")

        except Exception as e:
            logger.error(f"PayBot holder set error: {e}")
            await message.reply_text("❌ Xatolik yuz berdi")

    elif state == "paybot_set_rate":
        try:
            rate = float(message.text.strip())
            if rate <= 0:
                await message.reply_text("❌ Kurs 0 dan katta bo'lishi kerak.")
                return

            from plugins.paybot import set_paybot_settings
            set_paybot_settings(star_rate_uzs=rate)
            user_states.pop(user_id, None)
            await message.reply_text(f"✅ **Stars kursi saqlandi:** 1⭐ = {rate} UZS")

        except ValueError:
            await message.reply_text("❌ Noto'g'ri format. Faqat raqam kiriting (masalan: `250`)")
        except Exception as e:
            logger.error(f"PayBot rate set error: {e}")
            await message.reply_text("❌ Xatolik yuz berdi")

    elif state == "paybot_set_commission":
        try:
            commission = float(message.text.strip())
            if commission < 0 or commission > 100:
                await message.reply_text("❌ Komissiya 0-100 oralig'ida bo'lishi kerak.")
                return

            from plugins.paybot import set_paybot_settings
            set_paybot_settings(commission_percent=commission)
            user_states.pop(user_id, None)
            await message.reply_text(f"✅ **Komissiya saqlandi:** {commission}%")

        except ValueError:
            await message.reply_text("❌ Noto'g'ri format. Faqat raqam kiriting (masalan: `5`)")
        except Exception as e:
            logger.error(f"PayBot commission set error: {e}")
            await message.reply_text("❌ Xatolik yuz berdi")

    elif state == "paybot_method_title":
        try:
            title = message.text.strip()
            if not title:
                await message.reply_text("❌ Nom bo'sh bo'lishi mumkin emas.")
                return

            # Store title temporarily and ask for address
            from plugins.menu import user_states
            user_states[user_id] = f"paybot_method_addr_new_{title}"
            await message.reply_text(
                f"✅ Nom: **{title}**\n\n"
                f"2-qadam: Manzil/raqamni kiriting\n"
                f"(masalan: `8600 1234 5678 9012` yoki `UQ...`):"
            )

        except Exception as e:
            logger.error(f"PayBot method title error: {e}")
            await message.reply_text("❌ Xatolik yuz berdi")

    elif state and state.startswith("paybot_method_addr_new_"):
        try:
            # Extract title from state
            title = state.replace("paybot_method_addr_new_", "")
            address = message.text.strip()
            if not address:
                await message.reply_text("❌ Manzil bo'sh bo'lishi mumkin emas.")
                return

            # Store address and ask for holder note
            from plugins.menu import user_states
            user_states[user_id] = f"paybot_method_note_new_{title}|{address}"
            await message.reply_text(
                f"✅ Manzil: `{address}`\n\n"
                f"3-qadam: Ega ismi yoki izoh (ixtiyoriy, `-` bosing):"
            )

        except Exception as e:
            logger.error(f"PayBot method address error: {e}")
            await message.reply_text("❌ Xatolik yuz berdi")

    elif state and state.startswith("paybot_method_note_new_"):
        try:
            # Extract title and address from state
            parts = state.replace("paybot_method_note_new_", "").split("|")
            title = parts[0]
            address = parts[1] if len(parts) > 1 else ""
            holder_note = message.text.strip()
            if holder_note == "-":
                holder_note = ""

            # Add payment method
            from plugins.paybot import add_payment_method
            method_id = add_payment_method(title, address, holder_note)

            from plugins.menu import user_states
            user_states.pop(user_id, None)

            if method_id:
                await message.reply_text(
                    f"✅ **To'lov usuli qo'shildi!**\n\n"
                    f"💳 **{title}**\n"
                    f"📍 `{address}`\n"
                    f"👤 {holder_note or '—'}\n"
                    f"🆔 ID: `#{method_id}`"
                )
            else:
                await message.reply_text("❌ Qo'shishda xatolik")

        except Exception as e:
            logger.error(f"PayBot method note error: {e}")
            await message.reply_text("❌ Xatolik yuz berdi")

    elif state and state.startswith("paybot_method_addr_") and not state.startswith("paybot_method_addr_new_"):
        try:
            method_id = int(state.replace("paybot_method_addr_", ""))
            address = message.text.strip()
            if not address:
                await message.reply_text("❌ Manzil bo'sh bo'lishi mumkin emas.")
                return

            from plugins.paybot import update_payment_method
            success = update_payment_method(method_id, address=address)

            from plugins.menu import user_states
            user_states.pop(user_id, None)

            if success:
                await message.reply_text(f"✅ **Manzil yangilandi:** `{address}`")
            else:
                await message.reply_text("❌ Yangilashda xatolik")

        except ValueError:
            await message.reply_text("❌ Noto'g'ri format")
        except Exception as e:
            logger.error(f"PayBot method addr update error: {e}")
            await message.reply_text("❌ Xatolik yuz berdi")

    elif state and state.startswith("paybot_method_note_") and not state.startswith("paybot_method_note_new_"):
        try:
            method_id = int(state.replace("paybot_method_note_", ""))
            holder_note = message.text.strip()
            if holder_note == "-":
                holder_note = ""

            from plugins.paybot import update_payment_method
            success = update_payment_method(method_id, holder_note=holder_note)

            from plugins.menu import user_states
            user_states.pop(user_id, None)

            if success:
                await message.reply_text(f"✅ **Ega/Izoh yangilandi:** {holder_note or '—'}")
            else:
                await message.reply_text("❌ Yangilashda xatolik")

        except ValueError:
            await message.reply_text("❌ Noto'g'ri format")
        except Exception as e:
            logger.error(f"PayBot method note update error: {e}")
            await message.reply_text("❌ Xatolik yuz berdi")

    elif state == "paybot_log_bind":
        # Check paylog permission
        if not await can_manage_paylog(user_id):
            user_states.pop(user_id, None)
            await message.reply_text("❌ Ruxsat yo'q!")
            return

        try:
            chat_id = int(message.text.strip())
            from plugins.paybot import set_pay_log_group
            set_pay_log_group(chat_id, 0)
            user_states.pop(user_id, None)
            await message.reply_text(
                f"✅ **Pay Log guruhi bog'landi!**\n\n"
                f"📢 **Chat ID:** `{chat_id}`\n"
                f"🔍 Barcha tranzaksiyalar bu guruhga yuboriladi."
            )
        except ValueError:
            await message.reply_text("❌ Noto'g'ri format. Faqat raqam kiriting (masalan: `-1001234567890`)")
        except Exception as e:
            logger.error(f"PayBot log bind error: {e}")
            await message.reply_text("❌ Xatolik yuz berdi")

    # Not a PayBot state — let later handlers (baza, etc.) process the message
    raise ContinuePropagation


# ===================== Pay Log Group Commands =====================

@Client.on_message(filters.command("setpaylog"))
async def setpaylog_command(client: Client, message: Message):
    """Bind current chat as Pay Log group."""
    user_id = message.from_user.id

    # Check admin permission
    if not await can_manage_paylog(user_id):
        await message.reply_text("❌ Ruxsat yo'q! Faqat `can_manage_paylog` huquqiga ega adminlar ishlata oladi.")
        return

    chat_id = message.chat.id
    topic_id = getattr(message, "message_thread_id", 0) or 0

    # Bind the group
    from plugins.paybot import set_pay_log_group
    set_pay_log_group(chat_id, topic_id)

    topic_info = f" (Topic: `{topic_id}`)" if topic_id else ""
    await message.reply_text(
        f"✅ **Pay Log guruhi bog'landi!**\n\n"
        f"📢 **Chat ID:** `{chat_id}`{topic_info}\n"
        f"🔍 Endi barcha tranzaksiyalar bu yerga yuboriladi.\n\n"
        f"Qidirish uchun: `#TX_123`, `#ID_456789`, `#KARTA`, `#STARS` va h.k."
    )

    logger.info(f"Pay Log group bound: chat_id={chat_id}, topic_id={topic_id}, by={user_id}")


@Client.on_message(filters.command("clearpaylog"))
async def clearpaylog_command(client: Client, message: Message):
    """Remove Pay Log group binding."""
    user_id = message.from_user.id

    # Check admin permission
    if not await can_manage_paylog(user_id):
        await message.reply_text("❌ Ruxsat yo'q! Faqat `can_manage_paylog` huquqiga ega adminlar ishlata oladi.")
        return

    from plugins.paybot import clear_pay_log_group
    clear_pay_log_group()
    await message.reply_text("✅ **Pay Log guruhi o'chirildi!** Tranzaksiya loglari endi yuborilmaydi.")
    logger.info(f"Pay Log group cleared by={user_id}")


@Client.on_callback_query(filters.regex("^admin_sub_list$") & is_admin_callback_filter)
async def admin_sub_list_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_users(cq.from_user.id):
        await cq.answer("❌ Sizda bu amallni bajarish uchun Foydalanuvchilarni boshqarish yo'q!", show_alert=True)
        return
    users = await get_all_users()
    
    if not users:
        await cq.message.edit_text(
            "📋 **Obunali foydalanuvchilar**\n\n📭 Hozircha obunali foydalanuvchi yo'q.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")
            ]])
        )
        await cq.answer()
        return
    
    lines = ["📋 **Obunali foydalanuvchilar ro'yxati:**\n"]
    for i, user in enumerate(users, 1):
        user_id = user["user_id"]
        expiry = user["expiry_date"]
        warned = user["warned"]
        username = user.get("username")
        first_name = user.get("first_name")
        
        if not username and not first_name:
            scraped_info = await get_user_info_from_scraped(user_id)
            if scraped_info:
                username = scraped_info.get("username")
                first_name = scraped_info.get("first_name")
        
        now = int(time.time())
        remaining_days = (expiry - now) // 86400 if expiry > now else 0
        
        if expiry <= now:
            status = "❌ Tugagan"
        elif warned:
            status = "⚠️ Ogohlantirilgan"
        else:
            status = "✅ Faol"
        
        expiry_str = datetime.fromtimestamp(expiry).strftime("%d.%m.%Y %H:%M")
        
        if username:
            user_display = f"@{username}"
        elif first_name:
            user_display = first_name
        else:
            user_display = f"ID: {user_id}"
        
        lines.append(
            f"{i}. {user_display}\n"
            f"   Muddati: {expiry_str}\n"
            f"   Qolgan: {remaining_days} kun\n"
            f"   Holati: {status}\n"
        )
    
    lines.append(f"\n**Jami: {len(users)} ta**")
    
    # Build button list for 2-column grid
    buttons = []
    for user in users[:15]:
        user_id = user["user_id"]
        username = user.get("username")
        label = f"@{username}" if username else f"ID: {user_id}"
        buttons.append(InlineKeyboardButton(f"👤 {label}", callback_data=f"adm_user_{user_id}"))
    
    # Build 2-column keyboard with back button
    back_button = InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")
    keyboard = build_2_column_keyboard(buttons, single_row_button=back_button)

    await cq.message.edit_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(keyboard)
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^admin_free_list$") & is_admin_callback_filter)
async def admin_free_list_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_users(cq.from_user.id):
        await cq.answer("❌ Sizda bu amallni bajarish uchun Foydalanuvchilarni boshqarish yo'q!", show_alert=True)
        return
    free_users = await get_all_free_users()
    
    if not free_users:
        await cq.message.edit_text(
            "🆓 **Bepul foydalanuvchilar**\n\n📭 Hozircha bepul foydalanuvchi yo'q.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")
            ]])
        )
        await cq.answer()
        return
    
    lines = ["🆓 **Bepul foydalanuvchilar ro'yxati:**"]
    for i, user in enumerate(free_users, 1):
        user_id = user["user_id"]
        username = user.get("username")
        
        if username:
            user_display = f"@{username}"
        else:
            user_display = f"ID: {user_id}"
        
        lines.append(f"{i}. {user_display}")
    
    lines.append(f"**Jami: {len(free_users)} ta**")
    
    # Build button list for 2-column grid
    buttons = []
    for user in free_users[:15]:
        user_id = user["user_id"]
        username = user.get("username")
        label = f"@{username}" if username else f"ID: {user_id}"
        buttons.append(InlineKeyboardButton(f"👤 {label}", callback_data=f"adm_user_{user_id}"))
    
    # Build 2-column keyboard with back button
    back_button = InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")
    keyboard = build_2_column_keyboard(buttons, single_row_button=back_button)

    await cq.message.edit_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(keyboard)
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^admin_all_bazalar$") & is_admin_callback_filter)
async def admin_all_bazalar_callback(client: Client, cq: CallbackQuery):
    groups = await get_all_scraped_groups_admin()

    if not groups:
        await cq.answer("Hech qanday baza yo'q!", show_alert=True)
        return

    by_owner: dict = {}
    for g in groups:
        oid = g["owner_id"]
        if oid not in by_owner:
            by_owner[oid] = []
        by_owner[oid].append(g)

    lines = ["🌐 **Barcha foydalanuvchi bazalari**\n"]
    buttons = []

    # Build button list for 2-column grid
    buttons = []
    for owner_id, owner_groups in by_owner.items():
        owner_label = f"👤 Admin" if is_admin(owner_id) else f"👤 User `{owner_id}`"
        lines.append(f"\n{owner_label}:")
        for g in owner_groups:
            cnt = await get_group_member_count(g["group_id"])
            date_str = datetime.fromtimestamp(g["date_scraped"]).strftime("%d.%m.%Y %H:%M")
            lines.append(
                f"  📁 **{g['group_title']}**\n"
                f"  👥 {cnt} ta · 📅 {date_str} · 🆔 `{g['group_id']}`\n"
            )
            buttons.append(InlineKeyboardButton(
                f"📁 {g['group_title']} ({cnt} ta)",
                callback_data=f"admin_view_baza_{g['group_id']}"
            ))
        if not is_admin(owner_id):
            buttons.append(InlineKeyboardButton(
                f"👤 {owner_label} profili", callback_data=f"adm_user_{owner_id}"
            ))

    # Build 2-column keyboard with back button
    back_button = InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")
    keyboard = build_2_column_keyboard(buttons, single_row_button=back_button)

    await cq.message.edit_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(keyboard)
    )
    await cq.answer()

@Client.on_callback_query(filters.regex(r"^admin_view_baza_(.+)$") & is_admin_callback_filter)
async def admin_view_baza_callback(client: Client, cq: CallbackQuery):
    gid = cq.matches[0].group(1)
    group = await get_group_info(gid)
    if not group:
        await cq.answer("Baza topilmadi!", show_alert=True)
        return

    cnt = await get_group_member_count(gid)
    date_str = datetime.fromtimestamp(group["date_scraped"]).strftime("%d.%m.%Y %H:%M")
    owner_id = group.get("owner_id", 0)
    owner_str = "Admin" if is_admin(owner_id) else f"`{owner_id}`"

    # Build button list for 2-column grid
    buttons = [
        InlineKeyboardButton("📋 Ro'yxatni ko'rish", callback_data=f"baza_list_{gid}_0"),
        InlineKeyboardButton("📨 Xabar yuborish", callback_data=f"baza_send_{gid}"),
        InlineKeyboardButton("🗑 Bazani o'chirish", callback_data=f"admin_del_baza_confirm_{gid}"),
    ]
    if owner_id and not is_admin(owner_id):
        buttons.append(InlineKeyboardButton("👤 Egasi profili", callback_data=f"adm_user_{owner_id}"))
    
    # Build 2-column keyboard with back button
    back_button = InlineKeyboardButton("🔙 Barcha bazalar", callback_data="admin_all_bazalar")
    keyboard = build_2_column_keyboard(buttons, single_row_button=back_button)

    await cq.message.edit_text(
        f"📁 **{group['group_title']}**\n\n"
        f"🆔 Baza ID: `{gid}`\n"
        f"👤 Egasi: {owner_str}\n"
        f"👥 A'zolar soni: **{cnt} ta**\n"
        f"📅 Oxirgi yangilanish: {date_str}\n\n"
        "Quyidagi amallardan birini tanlang:",
        reply_markup=InlineKeyboardMarkup(buttons)
    )
    await cq.answer()

@Client.on_callback_query(filters.regex(r"^admin_del_baza_confirm_(.+)$") & is_admin_callback_filter)
async def admin_del_baza_confirm_callback(client: Client, cq: CallbackQuery):
    if not await can_clear_db(cq.from_user.id):
        await cq.answer("❌ Sizda bu amallni bajarish uchun Bazani tozalash yo'q!", show_alert=True)
        return
    gid = cq.matches[0].group(1)
    group = await get_group_info(gid)
    if not group:
        await cq.answer("Baza topilmadi!", show_alert=True)
        return

    await cq.message.edit_text(
        f"⚠️ **{group['group_title']}** bazasini o'chirishni tasdiqlaysizmi?\n"
        "(Bu amal qaytarib bo'lmaydi!)",
        reply_markup=InlineKeyboardMarkup([
            [
                InlineKeyboardButton("✅ Ha, o'chirish", callback_data=f"admin_del_baza_do_{gid}"),
                InlineKeyboardButton("❌ Yo'q", callback_data=f"admin_view_baza_{gid}"),
            ]
        ])
    )
    await cq.answer()

@Client.on_callback_query(filters.regex(r"^admin_del_baza_do_(.+)$") & is_admin_callback_filter)
async def admin_del_baza_do_callback(client: Client, cq: CallbackQuery):
    if not await can_clear_db(cq.from_user.id):
        await cq.answer("❌ Sizda bu amallni bajarish uchun Bazani tozalash yo'q!", show_alert=True)
        return
    gid = cq.matches[0].group(1)
    await delete_scraped_group(gid)
    await cq.message.edit_text(
        "🗑 Baza o'chirildi.",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("🌐 Barcha bazalar", callback_data="admin_all_bazalar")
        ]])
    )
    await cq.answer("O'chirildi!", show_alert=True)


@Client.on_message(filters.command("add_member") & is_admin_filter)
async def add_member_handler(client: Client, message: Message):
    user = await get_known_user(message.from_user.id)
    lang = user.get("language", "uz") if user else "uz"
    
    allowed, remaining = check_rate_limit(message.from_user.id, "default")
    if not allowed:
        await message.reply_text(f"⏳ So'rov limitga yetdingiz! Iltimos, biroz kutib turing.")
        return
    
    if not await can_manage_users(message.from_user.id):
        await message.reply_text(get_text("no_manage_users_permission", lang))
        return
    
    try:
        args = message.text.split()
        if len(args) != 3:
            await message.reply_text("Format: `/add_member [user_id] [kun_soni]`")
            return
        target_id = int(args[1])
        days = int(args[2])
        if days <= 0:
            await message.reply_text("Kun soni 0 dan katta bo'lishi kerak.")
            return

        username = None
        first_name = None
        try:
            user_info = await client.get_users(target_id)
            username = user_info.username
            first_name = user_info.first_name
        except:
            pass

        from database import grant_subscription
        from datetime import datetime
        from zoneinfo import ZoneInfo
        new_expiry = await grant_subscription(target_id, days)
        if username or first_name:
            from database import get_db_connection
            async with get_db_connection() as db:
                await db.execute(
                    "UPDATE users SET username = ?, first_name = ? WHERE user_id = ?",
                    (username, first_name, target_id),
                )
                await db.commit()
        stamp = datetime.fromtimestamp(new_expiry, ZoneInfo("Asia/Tashkent")).strftime("%d.%m.%Y %H:%M")
        await message.reply_text(
            f"✅ `{target_id}` ga **{days} kun** qo'shildi.\n"
            f"Tugash vaqti: `{stamp}`"
        )
        
        await log_admin_action(message.from_user.id, "add_subscription", target_id, f"Days: {days}")
        
        try:
            await client.send_message(target_id, f"🎉 Sizga admin tomonidan **{days} kunlik** obuna taqdim etildi!\n/start ni bosing.")
        except:
            pass
    except ValueError:
        await message.reply_text("ID va kun soni faqat raqam bo'lishi kerak!")
    except Exception as e:
        await message.reply_text(f"Xatolik: {e}")


@Client.on_message(filters.command("givevc") & is_admin_filter)
async def givevc_command(client: Client, message: Message):
    """Quick VenCoin adjustment.
    Usage: /givevc <user_id> <amount>  OR  reply to a user with /givevc <amount>
    Amount supports fractions (10.5) and negatives (-5)."""
    if not message.from_user or not is_admin(message.from_user.id):
        return
    args = message.text.split()
    target_id = None
    amount = None
    if message.reply_to_message and message.reply_to_message.from_user:
        if len(args) >= 2:
            try:
                amount = float(args[1])
                target_id = message.reply_to_message.from_user.id
            except ValueError:
                pass
    if target_id is None and len(args) >= 3:
        try:
            target_id = int(args[1])
            amount = float(args[2])
        except ValueError:
            pass
    if target_id is None or amount is None:
        await message.reply_text(
            "Format: `/givevc <user_id> <amount>` yoki foydalanuvchi xabariga reply qilib `/givevc <amount>`\n"
            "Misol: `/givevc 123456789 10.5` yoki `/givevc -5`"
        )
        return
    try:
        from database import get_db_connection
        async with get_db_connection() as db:
            await db.execute(
                "UPDATE known_users SET vencoin = ROUND(COALESCE(vencoin, 0) + ?, 2) WHERE user_id = ?",
                (amount, target_id),
            )
            cur = await db.execute("SELECT vencoin FROM known_users WHERE user_id = ?", (target_id,))
            row = await cur.fetchone()
            await db.commit()
        new_bal = row[0] if row else 0
        sign = "+" if amount >= 0 else ""
        await message.reply_text(
            f"✅ Foydalanuvchi {target_id} balansiga {sign}{amount:g} 🪙 qo'shildi. Yangi balans: {new_bal:g} 🪙"
        )
        await log_admin_action(message.from_user.id, "givevc", target_id, f"Amount: {amount}")
    except Exception as e:
        await message.reply_text(f"Xatolik: {e}")


@Client.on_message(filters.command("del_member") & is_admin_filter)
async def del_member_handler(client: Client, message: Message):
    user = await get_known_user(message.from_user.id)
    lang = user.get("language", "uz") if user else "uz"
    
    allowed, remaining = check_rate_limit(message.from_user.id, "default")
    if not allowed:
        await message.reply_text(f"⏳ So'rov limitga yetdingiz! Iltimos, biroz kutib turing.")
        return
    
    if not await can_manage_users(message.from_user.id):
        await message.reply_text(get_text("no_manage_users_permission", lang))
        return
    
    try:
        args = message.text.split()
        if len(args) != 2:
            await message.reply_text("Format: `/del_member [user_id]`")
            return
        target_id = int(args[1])
        await remove_user(target_id)
        await message.reply_text(f"✅ `{target_id}` ning obunasi o'chirildi.")
        
        await log_admin_action(message.from_user.id, "remove_subscription", target_id)
        
        try:
            await client.send_message(target_id, "❌ Obunangiz admin tomonidan o'chirildi.")
        except:
            pass
    except ValueError:
        await message.reply_text("ID faqat raqam bo'lishi kerak!")
    except Exception as e:
        await message.reply_text(f"Xatolik: {e}")


@Client.on_callback_query(filters.regex("^admin_active_users_daily$") & is_admin_callback_filter)
async def admin_active_users_daily_callback(client: Client, cq: CallbackQuery):
    try:
        active_users = await get_most_active_users(limit=20, days=1)
    except Exception as e:
        logger.error(f"Active users error: {e}")
        await cq.answer("Statistika olishda xatolik!", show_alert=True)
        return
    
    if not active_users:
        await cq.message.edit_text(
            "📊 **Eng faol foydalanuvchilar (Kunlik)**\n\n📭 Hozircha ma'lumot yo'q.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")]
            ])
        )
        await cq.answer()
        return
    
    lines = ["📊 **Eng faol foydalanuvchilar (Kunlik)**\n\n"]
    lines.append("🔥 **Kunlik ishlatishlar asosida tartiblangan**\n")
    
    for i, user in enumerate(active_users, 1):
        user_id = user["user_id"]
        username = user.get("username")
        first_name = user.get("first_name")
        
        if username:
            user_display = f"@{username}"
        elif first_name:
            user_display = first_name
        else:
            user_display = f"ID: {user_id}"
        
        activity_score = user["activity_score"]
        daily_utag = user["daily_utag_count"]
        daily_scraper = user["daily_scraper_count"]
        daily_massdm = user["daily_massdm_count"]
        
        lines.append(
            f"{i}. {user_display}\n"
            f"   🏷 Kunlik utag: {daily_utag} marta\n"
            f"   🔍 Kunlik scraper: {daily_scraper} marta\n"
            f"   📨 Kunlik massdm: {daily_massdm} marta\n"
            f"   📊 Faollik balli: {activity_score}\n"
        )
    
    keyboard = [
        [InlineKeyboardButton("📅 Haftalik", callback_data="admin_active_users_weekly")],
        [InlineKeyboardButton("📆 Oylik", callback_data="admin_active_users_monthly")],
        [InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")]
    ]
    
    await cq.message.edit_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(keyboard)
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^admin_active_users_weekly$") & is_admin_callback_filter)
async def admin_active_users_weekly_callback(client: Client, cq: CallbackQuery):
    try:
        active_users = await get_activity_by_period(period="weekly", limit=20)
    except Exception as e:
        logger.error(f"Active users error: {e}")
        await cq.answer("Statistika olishda xatolik!", show_alert=True)
        return
    
    if not active_users:
        await cq.message.edit_text(
            "📊 **Eng faol foydalanuvchilar (Haftalik)**\n\n📭 Hozircha ma'lumot yo'q.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")]
            ])
        )
        await cq.answer()
        return
    
    lines = ["📊 **Eng faol foydalanuvchilar (Haftalik)**\n\n"]
    lines.append("🔥 **So'nggi 7 kun ichida eng ko'p ishlatganlar**\n")
    
    for i, user in enumerate(active_users, 1):
        user_id = user["user_id"]
        username = user.get("username")
        first_name = user.get("first_name")
        
        if username:
            user_display = f"@{username}"
        elif first_name:
            user_display = first_name
        else:
            user_display = f"ID: {user_id}"
        
        activity_score = user["activity_score"]
        utag_count = user["utag_count"]
        scraper_count = user["scraper_count"]
        massdm_count = user["massdm_count"]
        
        lines.append(
            f"{i}. {user_display}\n"
            f"   🏷 Utag: {utag_count} marta\n"
            f"   🔍 Scraper: {scraper_count} marta\n"
            f"   📨 MassDM: {massdm_count} marta\n"
            f"   📊 Faollik balli: {activity_score}\n"
        )
    
    keyboard = [
        [InlineKeyboardButton("📅 Kunlik", callback_data="admin_active_users_daily")],
        [InlineKeyboardButton("📆 Oylik", callback_data="admin_active_users_monthly")],
        [InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")]
    ]
    
    await cq.message.edit_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(keyboard)
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^admin_active_users_monthly$") & is_admin_callback_filter)
async def admin_active_users_monthly_callback(client: Client, cq: CallbackQuery):
    try:
        active_users = await get_activity_by_period(period="monthly", limit=20)
    except Exception as e:
        logger.error(f"Active users error: {e}")
        await cq.answer("Statistika olishda xatolik!", show_alert=True)
        return
    
    if not active_users:
        await cq.message.edit_text(
            "📊 **Eng faol foydalanuvchilar (Oylik)**\n\n📭 Hozircha ma'lumot yo'q.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")]
            ])
        )
        await cq.answer()
        return
    
    lines = ["📊 **Eng faol foydalanuvchilar (Oylik)**\n\n"]
    lines.append("🔥 **So'nggi 30 kun ichida eng ko'p ishlatganlar**\n")
    
    for i, user in enumerate(active_users, 1):
        user_id = user["user_id"]
        username = user.get("username")
        first_name = user.get("first_name")
        
        if username:
            user_display = f"@{username}"
        elif first_name:
            user_display = first_name
        else:
            user_display = f"ID: {user_id}"
        
        activity_score = user["activity_score"]
        utag_count = user["utag_count"]
        scraper_count = user["scraper_count"]
        massdm_count = user["massdm_count"]
        
        lines.append(
            f"{i}. {user_display}\n"
            f"   🏷 Utag: {utag_count} marta\n"
            f"   🔍 Scraper: {scraper_count} marta\n"
            f"   📨 MassDM: {massdm_count} marta\n"
            f"   📊 Faollik balli: {activity_score}\n"
        )
    
    keyboard = [
        [InlineKeyboardButton("📅 Kunlik", callback_data="admin_active_users_daily")],
        [InlineKeyboardButton("📆 Haftalik", callback_data="admin_active_users_weekly")],
        [InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")]
    ]
    
    await cq.message.edit_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(keyboard)
    )
    await cq.answer()


@Client.on_message(filters.command("free") & is_admin_filter)
async def free_handler(client: Client, message: Message):
    user = await get_known_user(message.from_user.id)
    lang = user.get("language", "uz") if user else "uz"
    
    allowed, remaining = check_rate_limit(message.from_user.id, "default")
    if not allowed:
        await message.reply_text(f"⏳ So'rov limitga yetdingiz! Iltimos, biroz kutib turing.")
        return
    
    if not await can_manage_users(message.from_user.id):
        await message.reply_text(get_text("no_manage_users_permission", lang))
        return
    
    try:
        args = message.text.split()
        if len(args) != 2:
            await message.reply_text(
                "Format: `/free [user_id]`\n\n"
                "Bu foydalanuvchi obunasiz, to'lovsiz botdan foydalanishi mumkin bo'ladi.\n"
                "Unga faqat login qilish qoladi."
            )
            return
        target_id = int(args[1])
        await add_free_user(target_id)
        await message.reply_text(
            f"✅ `{target_id}` bepul foydalanuvchilar ro'yxatiga qo'shildi.\n"
            "Endi bu foydalanuvchi obunasiz botdan foydalana oladi."
        )
        
        await log_admin_action(message.from_user.id, "add_free_user", target_id)
        
        try:
            await client.send_message(
                target_id,
                "🎉 **Tabriklaymiz!**\n\n"
                "Siz admin tomonidan bepul (VIP) foydalanuvchi sifatida qo'shildingiz.\n"
                "Endi botdan to'liq foydalanishingiz mumkin! /start"
            )
        except:
            pass
    except ValueError:
        await message.reply_text("ID faqat raqam bo'lishi kerak!")
    except Exception as e:
        await message.reply_text(f"Xatolik: {e}")


@Client.on_message(filters.command("unfree") & is_admin_filter)
async def unfree_handler(client: Client, message: Message):
    user = await get_known_user(message.from_user.id)
    lang = user.get("language", "uz") if user else "uz"
    
    allowed, remaining = check_rate_limit(message.from_user.id, "default")
    if not allowed:
        await message.reply_text(f"⏳ So'rov limitga yetdingiz! Iltimos, biroz kutib turing.")
        return
    
    if not await can_manage_users(message.from_user.id):
        await message.reply_text(get_text("no_manage_users_permission", lang))
        return
    
    try:
        args = message.text.split()
        if len(args) != 2:
            await message.reply_text("Format: `/unfree [user_id]`")
            return
        target_id = int(args[1])
        await remove_free_user(target_id)
        await message.reply_text(f"✅ `{target_id}` bepul ro'yxatdan chiqarildi.")
        
        await log_admin_action(message.from_user.id, "remove_free_user", target_id)
        
        try:
            await client.send_message(
                target_id,
                "ℹ️ Sizning bepul kirish huquqingiz admin tomonidan o'chirildi.\n"
                "Davom etish uchun obuna oling."
            )
        except:
            pass
    except ValueError:
        await message.reply_text("ID faqat raqam bo'lishi kerak!")
    except Exception as e:
        await message.reply_text(f"Xatolik: {e}")


@Client.on_message(filters.command("freelist") & is_admin_filter)
async def freelist_handler(client: Client, message: Message):
    user = await get_known_user(message.from_user.id)
    lang = user.get("language", "uz") if user else "uz"
    
    allowed, remaining = check_rate_limit(message.from_user.id, "default")
    if not allowed:
        await message.reply_text(f"⏳ So'rov limitga yetdingiz! Iltimos, biroz kutib turing.")
        return
    
    if not await can_manage_users(message.from_user.id):
        await message.reply_text(get_text("no_manage_users_permission", lang))
        return
    
    try:
        free_users = await get_all_free_users()
        if not free_users:
            await message.reply_text("🆓 Bepul foydalanuvchilar yo'q.")
            return
        lines = ["🆓 **Bepul foydalanuvchilar ro'yxati:**\n"]
        for i, user in enumerate(free_users, 1):
            user_id = user["user_id"]
            username = user.get("username")
            
            if username:
                user_display = f"@{username}"
            else:
                user_display = f"ID: {user_id}"
            
            lines.append(f"{i}. {user_display}")
        lines.append(f"\n**Jami: {len(free_users)} ta**")
        await message.reply_text("\n".join(lines))
    except Exception as e:
        await message.reply_text(f"Xatolik: {e}")


@Client.on_message(filters.command("ban") & is_admin_filter)
async def ban_handler(client: Client, message: Message):
    user = await get_known_user(message.from_user.id)
    lang = user.get("language", "uz") if user else "uz"
    
    allowed, remaining = check_rate_limit(message.from_user.id, "ban")
    if not allowed:
        await message.reply_text(f"⏳ Ban limitga yetdingiz! Iltimos, biroz kutib turing.")
        return
    
    if not await can_ban(message.from_user.id):
        await message.reply_text(get_text("no_ban_permission", lang))
        return
    
    try:
        args = message.text.split()
        if len(args) != 2:
            await message.reply_text("Format: `/ban [user_id]`")
            return
        target_id = int(args[1])
        new_count = await add_violation(target_id)
        if new_count == 1:
            await message.reply_text(f"✅ `{target_id}` birinchi marta bloklandi.")
            try:
                await client.send_message(target_id, "⚠️ Siz bot qoidalarini buzganingiz uchun ogohlantirildi!")
            except:
                pass
        else:
            await message.reply_text(f"✅ `{target_id}` **{new_count}** marta bloklandi.")
            try:
                keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("⚖️ Qonunchilik", callback_data="show_laws")]])
                await client.send_message(
                    target_id,
                    "🚨 **DIQQAT! QATTIQ OGOHLANTIRISH!**\n\n"
                    "Agar davom etsangiz akkountingizdan ayrilasiz.",
                    reply_markup=keyboard
                )
            except:
                pass
        
        await log_admin_action(message.from_user.id, "ban_user", target_id, f"Ban count: {new_count}")
    except Exception as e:
        await message.reply_text(f"Xatolik: {e}")


@Client.on_message(filters.command("unban") & is_admin_filter)
async def unban_handler(client: Client, message: Message):
    user = await get_known_user(message.from_user.id)
    lang = user.get("language", "uz") if user else "uz"
    
    allowed, remaining = check_rate_limit(message.from_user.id, "default")
    if not allowed:
        await message.reply_text(f"⏳ So'rov limitga yetdingiz! Iltimos, biroz kutib turing.")
        return
    
    if not await can_ban(message.from_user.id):
        await message.reply_text(get_text("no_ban_permission", lang))
        return
    
    try:
        args = message.text.split()
        if len(args) != 2:
            await message.reply_text("Format: `/unban [user_id]`")
            return
        target_id = int(args[1])
        await remove_ban(target_id)
        await message.reply_text(f"✅ `{target_id}` blokdan chiqarildi.")
        
        await log_admin_action(message.from_user.id, "unban_user", target_id)
        
        try:
            await client.send_message(target_id, "✅ Blokdan chiqarildingiz! Botdan foydalanishni davom ettirishingiz mumkin.")
        except:
            pass
    except Exception as e:
        await message.reply_text(f"Xatolik: {e}")


@Client.on_message(filters.command("clean_db") & is_admin_filter)
async def clean_db_handler(client: Client, message: Message):
    user = await get_known_user(message.from_user.id)
    lang = user.get("language", "uz") if user else "uz"
    
    allowed, remaining = check_rate_limit(message.from_user.id, "default")
    if not allowed:
        await message.reply_text(f"⏳ So'rov limitga yetdingiz! Iltimos, biroz kutib turing.")
        return
    
    if not await can_clear_db(message.from_user.id):
        await message.reply_text(get_text("no_clear_db_permission", lang))
        return
    
    try:
        await message.reply_text(
            "🧹 **Baza tozalanmoqda...**\n\n"
            "Username'siz barcha userlar o'chirilmoqda...",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("❌ Bekor qilish", callback_data="menu_main")
            ]])
        )
        
        deleted_count = await clean_users_without_username()
        
        await log_admin_action(message.from_user.id, "clean_db", None, f"Deleted {deleted_count} users")
        
        await message.reply_text(
            f"✅ **Baza tozalandi!**\n\n"
            f"🗑 O'chirilgan userlar: **{deleted_count}** ta\n\n"
            f"Endi faqat @username bor userlar qoldi.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🏠 Bosh menyu", callback_data="menu_main")
            ]])
        )
    except Exception as e:
        await message.reply_text(f"❌ Xatolik: {e}")


@Client.on_callback_query(filters.regex(r"^approve_sub_(?P<uid>\d+)_(?P<days>\d+)$") & is_admin_callback_filter)
async def approve_sub_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_users(cq.from_user.id):
        await cq.answer("❌ Sizda foydalanuvchilarni boshqarish huquqi yo'q!", show_alert=True)
        return
    
    target_id = int(cq.matches[0].group("uid"))
    days = int(cq.matches[0].group("days"))
    from database import grant_subscription
    await grant_subscription(target_id, days)
    await cq.message.edit_text(
        f"{cq.message.text}\n\n✅ **Tasdiqlandi!** `{target_id}` ga {days} kunlik obuna berildi."
    )
    try:
        await client.send_message(target_id, f"🎉 Admin tasdiqladi! Sizga **{days} kunlik** obuna berildi.\n/start")
    except:
        pass
    await cq.answer("Tasdiqlandi!")

@Client.on_callback_query(filters.regex(r"^reject_sub_(?P<uid>\d+)$") & is_admin_callback_filter)
async def reject_sub_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_users(cq.from_user.id):
        await cq.answer("❌ Sizda foydalanuvchilarni boshqarish huquqi yo'q!", show_alert=True)
        return
    
    target_id = int(cq.matches[0].group("uid"))
    await cq.message.edit_text(f"{cq.message.text}\n\n❌ **Rad etildi!**")
    try:
        await client.send_message(target_id, "❌ Obuna so'rovingiz admin tomonidan rad etildi.")
    except:
        pass
    await cq.answer("Rad etildi!")


@Client.on_message(filters.command("broadcast") & is_admin_filter)
async def broadcast_handler(client: Client, message: Message):
    user = await get_known_user(message.from_user.id)
    lang = user.get("language", "uz") if user else "uz"

    allowed, remaining = check_rate_limit(message.from_user.id, "broadcast")
    if not allowed:
        await message.reply_text("⏳ Broadcast limitga yetdingiz! Iltimos, 5 daqiqa so'ng urinib ko'ring.")
        return

    if not await can_broadcast(message.from_user.id):
        await message.reply_text(get_text("no_broadcast_permission", lang))
        return

    from config import user_states

    if message.reply_to_message:
        source_msg_id = message.reply_to_message.id
        text = None
    elif len(message.text.split(maxsplit=1)) > 1:
        source_msg_id = None
        text = message.text.split(maxsplit=1)[1]
    else:
        user_states[message.from_user.id] = "broadcast_waiting_text"
        await message.reply_text(
            "📢 **Broadcast xabari**\n\n"
            "Yubormoqchi bo'lgan xabaringizni yozing:",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("❌ Bekor qilish", callback_data="bc_cancel")
            ]])
        )
        return

    user_states[message.from_user.id] = {
        "type": "broadcast_confirm",
        "source_msg_id": source_msg_id,
        "text": text,
        "chat_id": message.chat.id,
    }

    preview = text or "🖼 (reply qilingan xabar)"
    await message.reply_text(
        f"📢 **Broadcastni tasdiqlash**\n\n"
        f"📝 Xabar:\n{preview}\n\n"
        f"👥 Qabul qiluvchilar: hamma ro'yxatdagi foydalanuvchilar (adminlardan tashqari)\n\n"
        f"Yuborishni tasdiqlaysizmi?",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Ha, yuborish", callback_data="bc_send")],
            [InlineKeyboardButton("❌ Bekor qilish", callback_data="bc_cancel")]
        ])
    )


@Client.on_callback_query(filters.regex("^bc_send$") & is_admin_callback_filter)
async def bc_send_callback(client: Client, cq: CallbackQuery):
    if not await can_broadcast(cq.from_user.id):
        await cq.answer("❌ Sizda bu amallni bajarish uchun Broadcast huquqi yo'q!", show_alert=True)
        return

    from config import user_states
    uid = cq.from_user.id
    state = user_states.get(uid)
    if not isinstance(state, dict) or state.get("type") != "broadcast_confirm":
        await cq.answer("❌ Broadcast ma'lumotlari topilmadi! Qaytadan /broadcast bosing.", show_alert=True)
        return
    user_states.pop(uid, None)

    user_ids = await get_all_registered_user_ids()
    if not user_ids:
        await cq.answer("❌ Hech qanday foydalanuvchi topilmadi.", show_alert=True)
        return
    user_ids = [u for u in user_ids if not is_admin(u)]

    await _broadcast_send_all(
        client,
        uid,
        user_ids,
        source_msg_id=state.get("source_msg_id"),
        text=state.get("text"),
        chat_id=state.get("chat_id"),
        status=cq.message,
    )


@Client.on_callback_query(filters.regex("^bc_cancel$") & is_admin_callback_filter)
async def bc_cancel_callback(client: Client, cq: CallbackQuery):
    from config import user_states
    user_states.pop(cq.from_user.id, None)
    try:
        await cq.message.edit_text("❌ Broadcast bekor qilindi.")
    except Exception:
        pass
    await cq.answer("Bekor qilindi!", show_alert=False)


async def _broadcast_send_all(client, owner_id, user_ids, source_msg_id, text, chat_id, status):
    await status.edit_text("🔓 Spambot unlock qilinmoqda...")
    unlock_success = await send_and_check_unlock(client)
    if unlock_success:
        await status.edit_text("✅ Spambot unlock muvaffaqiyatli!")
    else:
        await status.edit_text("⚠️ Spambot unlock muvaffaqiyatsiz, ammo davom etmoqda...")

    await status.edit_text(
        f"📢 **Broadcast boshlandi...**\n\n"
        f"👥 Jami: {len(user_ids)} ta foydalanuvchi\n"
        f"⏳ Yuborilmoqda..."
    )

    sent = 0
    failed = 0
    blocked = 0
    consecutive_failures = 0
    failed_users = []

    async def _edit_status(msg: str, extra: str = ""):
        try:
            await status.edit_text(msg + (f"\n\n{extra}" if extra else ""))
        except Exception:
            pass

    for i, uid in enumerate(user_ids, 1):
        try:
            if source_msg_id:
                await client.copy_message(chat_id=uid, from_chat_id=chat_id, message_id=source_msg_id)
            else:
                await client.send_message(uid, text)
            sent += 1
            consecutive_failures = 0
        except FloodWait as e:
            await asyncio.sleep(e.value + 2)
            try:
                if source_msg_id:
                    await client.copy_message(chat_id=uid, from_chat_id=chat_id, message_id=source_msg_id)
                else:
                    await client.send_message(uid, text)
                sent += 1
                consecutive_failures = 0
            except Exception:
                failed += 1
                consecutive_failures += 1
                failed_users.append(uid)
        except Exception as e:
            err = str(e).lower()
            if "blocked" in err or "user is deactivated" in err or "chat not found" in err:
                blocked += 1
                consecutive_failures = 0
            else:
                failed += 1
                consecutive_failures += 1
                failed_users.append(uid)

        if i == 10:
            await _edit_status(
                "🔓 **10 ta xabar yuborildi! Auto-unlock qilinmoqda...**",
                f"📊 Yuborildi: {sent} | Xato: {failed} | Blok: {blocked}",
            )
            await send_and_check_unlock(client)
            await _edit_status(
                "✅ **Unlock tugadi! Davom etmoqda...**",
                f"📊 Yuborildi: {sent} | Xato: {failed} | Blok: {blocked}",
            )

        if i == 35:
            await _edit_status(
                "🔓 **35 ta xabar yuborildi! Auto-unlock qilinmoqda...**",
                f"📊 Yuborildi: {sent} | Xato: {failed} | Blok: {blocked}",
            )
            await send_and_check_unlock(client)
            await _edit_status(
                "✅ **Unlock tugadi! Davom etmoqda...**",
                f"📊 Yuborildi: {sent} | Xato: {failed} | Blok: {blocked}",
            )

        if consecutive_failures >= 10:
            await _edit_status(
                "⚠️ **Account locked bo'lishi mumkin! Auto-unlock qilinmoqda...**",
                f"📊 Yuborildi: {sent} | Xato: {failed} | Blok: {blocked}",
            )
            unlock_success = await send_and_check_unlock(client)
            if unlock_success:
                await _edit_status(
                    "✅ **Auto-unlock muvaffaqiyatli! Davom etmoqda...**",
                    f"📊 Yuborildi: {sent} | Xato: {failed} | Blok: {blocked}",
                )
            consecutive_failures = 0

        await asyncio.sleep(0.05)

        if i % 50 == 0:
            try:
                await status.edit_text(
                    f"📢 **Broadcast...**\n\n"
                    f"✅ Yuborildi: {sent}\n🚫 Bloklagan: {blocked}\n❌ Xato: {failed}"
                )
            except Exception:
                pass

    await _edit_status(
        "🔓 **Broadcast tugadi! Oxirgi unlock qilinmoqda...**",
        f"📊 Yuborildi: {sent} | Xato: {failed} | Blok: {blocked}",
    )
    await send_and_check_unlock(client)

    if failed_users:
        from config import user_states
        user_states[owner_id] = {
            "type": "broadcast_retry",
            "failed_users": failed_users,
            "source_msg_id": source_msg_id,
            "text": text,
            "chat_id": chat_id,
        }
        keyboard = [[InlineKeyboardButton("🔄 Xatoga tushganlarga qayta urinish", callback_data="broadcast_retry")]]
    else:
        keyboard = []

    result_text = (
        f"✅ **Broadcast yakunlandi!**\n\n"
        f"✅ Yuborildi: **{sent}** ta\n"
        f"🚫 Botni bloklagan: **{blocked}** ta\n"
        f"❌ Boshqa xato: **{failed}** ta\n"
        f"👥 Jami: **{len(user_ids)}** ta"
    )
    await status.edit_text(
        result_text,
        reply_markup=InlineKeyboardMarkup(keyboard) if keyboard else None
    )


@Client.on_callback_query(filters.regex("^broadcast_retry$") & is_admin_callback_filter)
async def broadcast_retry_callback(client: Client, cq: CallbackQuery):
    if not await can_broadcast(cq.from_user.id):
        await cq.answer("❌ Sizda bu amallni bajarish uchun Broadcast yo'q!", show_alert=True)
        return
    from config import user_states
    
    uid = cq.from_user.id
    state = user_states.get(uid)
    
    if not state or state.get("type") != "broadcast_retry":
        await cq.answer("❌ Retry ma'lumotlari topilmadi!", show_alert=True)
        return
    
    failed_users = state.get("failed_users", [])
    source_msg_id = state.get("source_msg_id")
    text = state.get("text")
    chat_id = state.get("chat_id")
    
    if not failed_users:
        await cq.answer("❌ Xatoga tushgan userlar yo'q!", show_alert=True)
        return
    
    await cq.message.edit_text("🔓 Spambot unlock qilinmoqda...")
    await send_and_check_unlock(client)
    
    status = await cq.message.edit_text(
        f"🔄 **Qayta yuborilmoqda...**\n\n"
        f"👥 Jami: {len(failed_users)} ta user\n"
        f"⏳ Yuborilmoqda..."
    )
    
    sent = 0
    failed = 0
    new_failed_users = []
    
    for retry_uid in failed_users:
        try:
            if source_msg_id:
                await client.copy_message(
                    chat_id=retry_uid,
                    from_chat_id=chat_id,
                    message_id=source_msg_id
                )
            else:
                await client.send_message(retry_uid, text)
            sent += 1
        except Exception as e:
            failed += 1
            new_failed_users.append(retry_uid)
        
        await asyncio.sleep(0.05)
    
    if new_failed_users:
        user_states[uid] = {
            "type": "broadcast_retry",
            "failed_users": new_failed_users,
            "source_msg_id": source_msg_id,
            "text": text,
            "chat_id": chat_id
        }
        retry_button = InlineKeyboardButton("🔄 Yana qayta urinish", callback_data="broadcast_retry")
        keyboard = [[retry_button]]
    else:
        user_states.pop(uid, None)
        keyboard = []
    
    await status.edit_text(
        f"✅ **Qayta yuborish yakunlandi!**\n\n"
        f"✅ Yuborildi: **{sent}** ta\n"
        f"❌ Xato: **{failed}** ta\n"
        f"👥 Jami: **{len(failed_users)}** ta",
        reply_markup=InlineKeyboardMarkup(keyboard) if keyboard else None
    )
    
    await cq.answer("Qayta yuborish tugadi!")


def owner_filter(_, __, query: CallbackQuery):
    return query.from_user and is_owner(query.from_user.id)

is_owner_filter = filters.create(owner_filter)


# ---------- Granular admin-management permissions ----------

async def _can_manage_admins(_, __, query: CallbackQuery) -> bool:
    """Owner always; regular admins need can_add_admin permission."""
    if not query or not query.from_user:
        return False
    uid = query.from_user.id
    if not is_admin(uid):
        return False
    if is_owner(uid):
        return True
    return await can_add_admin(uid)


can_manage_admins_filter = filters.create(_can_manage_admins)

# .env-managed admins: visible & permission-editable, but NEVER removable
ENV_ADMIN_IDS = {i for i in (SUPER_ADMIN_ID, SECOND_ADMIN_ID) if i and i > 0}

PERM_DEFS = [
    ("add", "can_add_admin", "➕ Admin qo'shish"),
    ("ban", "can_ban", "⚠️ Ban"),
    ("clear", "can_clear_db", "🧹 DB tozalash"),
    ("broadcast", "can_broadcast", "📢 Broadcast"),
    ("users", "can_manage_users", "👥 User boshqarish"),
    ("scraper", "can_manage_scraper", "🧠 Scraper"),
    ("ownerux", "can_use_owner_ux", "🎯 Owner UX"),
    ("xp", "can_manage_xp", "🏆 XP nazorati"),
    ("promo", "can_manage_promo", "🎟 Kupon & Vazifalar"),
    ("penalty", "can_manage_penalty", "⚖️ Jarima nazorati"),
    ("vencoin", "can_manage_vencoin", "🪙 VenCoin & Bayramlar"),
    ("alarm", "can_manage_alarm", "⏰ Budilnik akkaunti"),
    ("ai", "can_manage_ai", "🧠 AI Boshqaruvi"),
    ("paybot", "can_manage_paybot", "💳 VentoPay"),
    ("pricing", "can_manage_pricing", "💎 Tariflar & Narxlar"),
    ("broadcast_mgr", "can_manage_broadcast", "📢 Reklama Tarqatish"),
    ("paylog", "can_manage_paylog", "📢 Pay Log Guruhi"),
    ("ventoghost", "can_manage_ventoghost", "👻 VentoGhost"),
]


async def _render_admin_profile(client: Client, admin_id: int):
    """Single source of truth for admin profile text + keyboard (all 12 perms)."""
    admin_info = await get_admin_info(admin_id)
    if not admin_info:
        return None, None

    try:
        tg_user = await client.get_users(admin_id)
        if isinstance(tg_user, list):
            tg_user = tg_user[0]
        username = tg_user.username
        first_name = tg_user.first_name
    except Exception:
        username = None
        first_name = None

    joined_str = datetime.fromtimestamp(admin_info["joined_date"]).strftime("%d.%m.%Y %H:%M")
    admin_date_str = datetime.fromtimestamp(admin_info["admin_date"]).strftime("%d.%m.%Y %H:%M")
    display = f"@{username}" if username else (first_name if first_name else f"ID: {admin_id}")
    owner_badge = " 👑 **Owner**" if admin_id == OWNER_ID else (" 🔐 .env" if admin_id in ENV_ADMIN_IDS else "")
    env_badge = " 🔐 `.env` admin — o'chirib bo'lmaydi" if admin_id in ENV_ADMIN_IDS else ""

    perm_labels = {
        "add": "Yangi admin qo'shish", "ban": "Ban qilish", "clear": "Bazani tozalash",
        "broadcast": "Broadcast", "users": "Foydalanuvchilarni boshqarish",
        "scraper": "Scraper sozlamalari", "ownerux": "Owner UX komandalar",
        "xp": "XP nazorati", "promo": "Kupon & Vazifalar", "penalty": "Jarima nazorati",
        "vencoin": "VenCoin & Bayramlar", "alarm": "Budilnik akkaunti",
        "paybot": "VentoPay", "pricing": "Tariflar & Narxlar", "broadcast_mgr": "Reklama Tarqatish",
        "paylog": "Pay Log Guruhi",
    }
    is_owner_or_env = admin_id == OWNER_ID or admin_id in ENV_ADMIN_IDS
    perm_lines = "\n".join(
        f"{lbl}: {'✅ On' if (is_owner_or_env or admin_info.get(col)) else '❌ Off'}"
        for _, col, lbl in PERM_DEFS
    )
    text = (
        f"👑 **Admin profili**{owner_badge}\n\n"
        f"👤 **Ism:** {display}\n"
        f"🆔 **ID:** `{admin_id}`{env_badge}\n"
        f"📅 **Botga qo'shilgan:** {joined_str}\n"
        f"👑 **Admin qilingan:** {admin_date_str}\n\n"
        f"**Huquqlar:**\n{perm_lines}"
    )

    buttons = []
    # permission toggles in rows of 2 (shown for all admins including Owner)
    for i in range(0, len(PERM_DEFS), 2):
        row = [
            InlineKeyboardButton(lbl, callback_data=f"_perm_{key}_{admin_id}")
            for key, _, lbl in PERM_DEFS[i:i + 2]
        ]
        buttons.append(row)
    if admin_id not in ENV_ADMIN_IDS and admin_id != OWNER_ID:
        buttons.append([InlineKeyboardButton("❌ Adminlikdan olish", callback_data=f"_admin_remove_confirm_{admin_id}")])
    buttons.append([InlineKeyboardButton("🔙 Ro'yxatga qaytish", callback_data="admin_manage_admins")])
    return text, InlineKeyboardMarkup(buttons)

@Client.on_callback_query(filters.regex("^admin_manage_admins$") & can_manage_admins_filter)
async def admin_manage_admins_callback(client: Client, cq: CallbackQuery):
    # Materialize .env admins into DB so they appear & are permission-manageable
    import time as _time
    for env_id in ENV_ADMIN_IDS:
        try:
            await add_admin(env_id, int(_time.time()), int(_time.time()))
        except Exception:
            pass
    await config.load_admin_ids_from_db()

    admins = await get_all_admins()
    
    if not admins:
        await cq.message.edit_text(
            "👑 **Adminlarni boshqarish**\n\n📭 Hozircha admin yo'q.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("➕ Yangi admin qo'shish", callback_data="admin_add_new"),
                InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")
            ]])
        )
        await cq.answer()
        return
    
    lines = ["👑 **Adminlar ro'yxati:**\n"]
    buttons = []
    
    for i, admin in enumerate(admins, 1):
        admin_id = admin["admin_id"]
        admin_date_str = datetime.fromtimestamp(admin["admin_date"]).strftime("%d.%m.%Y")
        
        try:
            tg_user = await client.get_users(admin_id)
            display = f"@{tg_user.username}" if tg_user.username else tg_user.first_name
        except:
            display = f"ID: {admin_id}"
        
        owner_badge = " 👑" if admin_id == OWNER_ID else ""
        lines.append(f"{i}. {display}{owner_badge} — {admin_date_str}")
        buttons.append(InlineKeyboardButton(
            f"👤 {display[:30]}{' 👑' if admin_id == OWNER_ID else ''}", 
            callback_data=f"_admin_view_{admin_id}"
        ))
    
    lines.append(f"\n**Jami: {len(admins)} ta**")
    buttons.append(InlineKeyboardButton("➕ Yangi admin qo'shish", callback_data="admin_add_new"))
    
    # Build 2-column keyboard with back button
    back_button = InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")
    keyboard = build_2_column_keyboard(buttons, single_row_button=back_button)
    
    await cq.message.edit_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(keyboard)
    )
    await cq.answer()

@Client.on_callback_query(filters.regex(r"^_admin_view_(\d+)$") & can_manage_admins_filter)
async def admin_view_callback(client: Client, cq: CallbackQuery):
    admin_id = int(cq.matches[0].group(1))
    if admin_id == OWNER_ID and not is_owner(cq.from_user.id):
        await cq.answer("❌ Owner profilini faqat Owner ko'ra oladi!", show_alert=True)
        return
    text, kb = await _render_admin_profile(client, admin_id)
    if not text:
        await cq.answer("Admin topilmadi!", show_alert=True)
        return
    await cq.message.edit_text(text, reply_markup=kb)
    await cq.answer()

@Client.on_callback_query(filters.regex(r"^_perm_(\w+)_(\d+)$") & can_manage_admins_filter)
async def admin_toggle_permission_callback(client: Client, cq: CallbackQuery):
    permission = cq.matches[0].group(1)
    admin_id = int(cq.matches[0].group(2))

    perm_map = {key: col for key, col, _ in PERM_DEFS}
    db_perm = perm_map.get(permission)
    if not db_perm:
        await cq.answer("Noto'g'ri huquq!", show_alert=True)
        return

    # Protections: owner can't be edited by non-owners; nobody can strip own can_add_admin
    if admin_id == OWNER_ID and not is_owner(cq.from_user.id):
        await cq.answer("❌ Owner profilini faqat Owner tahrirlay oladi!", show_alert=True)
        return
    if admin_id in ENV_ADMIN_IDS and db_perm == "can_add_admin":
        await cq.answer("❌ .env admin o'ziga o'zi admin qo'shish huquqini o'chira olmaydi!", show_alert=True)
        return
    if admin_id == cq.from_user.id and db_perm == "can_add_admin":
        await cq.answer("❌ O'zingizning admin qo'shish huquqingizni o'chira olmaysiz!", show_alert=True)
        return
    if admin_id == cq.from_user.id and not is_owner(cq.from_user.id):
        await cq.answer("❌ O'zingizning huquqingizni o'chira olmaysiz!", show_alert=True)
        return

    admin_info = await get_admin_info(admin_id)
    if not admin_info:
        await cq.answer("Admin topilmadi!", show_alert=True)
        return

    new_value = not admin_info[db_perm]
    await update_admin_permission(admin_id, db_perm, new_value)
    await cq.answer("✅ Yoqildi!" if new_value else "❌ O'chirildi!", show_alert=True)
    await log_admin_action(cq.from_user.id, "toggle_permission", admin_id, f"Permission: {db_perm}, New value: {new_value}")
    await config.load_admin_ids_from_db()

    text, kb = await _render_admin_profile(client, admin_id)
    await cq.message.edit_text(text, reply_markup=kb)

@Client.on_callback_query(filters.regex(r"^_admin_remove_confirm_(\d+)$") & can_manage_admins_filter)
async def admin_remove_confirm_callback(client: Client, cq: CallbackQuery):
    admin_id = int(cq.matches[0].group(1))

    if admin_id == OWNER_ID or admin_id in ENV_ADMIN_IDS:
        await cq.answer("❌ .env adminlarni o'chirib bo'lmaydi!", show_alert=True)
        return
    if admin_id == cq.from_user.id and not is_owner(cq.from_user.id):
        await cq.answer("❌ O'zingizni adminlikdan olisha olmaysiz!", show_alert=True)
        return
    
    try:
        tg_user = await client.get_users(admin_id)
        display = f"@{tg_user.username}" if tg_user.username else tg_user.first_name
    except:
        display = f"ID: {admin_id}"
    
    await cq.message.edit_text(
        f"⚠️ **{display}** ni adminlikdan olishni tasdiqlaysizmi?\n"
        "(Bu amal qaytarib bo'lmaydi!)",
        reply_markup=InlineKeyboardMarkup([
            [
                InlineKeyboardButton("✅ Ha, olish", callback_data=f"_admin_remove_do_{admin_id}"),
                InlineKeyboardButton("❌ Yo'q", callback_data=f"_admin_view_{admin_id}"),
            ]
        ])
    )
    await cq.answer()

@Client.on_callback_query(filters.regex(r"^_admin_remove_do_(\d+)$") & can_manage_admins_filter)
async def admin_remove_do_callback(client: Client, cq: CallbackQuery):
    admin_id = int(cq.matches[0].group(1))

    if admin_id == OWNER_ID or admin_id in ENV_ADMIN_IDS:
        await cq.answer("❌ .env adminlarni o'chirib bo'lmaydi!", show_alert=True)
        return
    if admin_id == cq.from_user.id and not is_owner(cq.from_user.id):
        await cq.answer("❌ O'zingizni adminlikdan olisha olmaysiz!", show_alert=True)
        return

    await remove_admin(admin_id)
    
    await log_admin_action(cq.from_user.id, "remove_admin", admin_id)
    
    await config.load_admin_ids_from_db()
    
    await cq.answer("Adminlikdan olindi!", show_alert=True)
    
    admins = await get_all_admins()
    
    if not admins:
        await cq.message.edit_text(
            "👑 **Adminlarni boshqarish**\n\n📭 Hozircha admin yo'q.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("➕ Yangi admin qo'shish", callback_data="admin_add_new"),
                InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")
            ]])
        )
        return
    
    lines = ["👑 **Adminlar ro'yxati:**\n"]
    buttons = []
    
    for i, admin in enumerate(admins, 1):
        aid = admin["admin_id"]
        admin_date_str = datetime.fromtimestamp(admin["admin_date"]).strftime("%d.%m.%Y")
        
        try:
            tg_user = await client.get_users(aid)
            display = f"@{tg_user.username}" if tg_user.username else tg_user.first_name
        except:
            display = f"ID: {aid}"
        
        owner_badge = " 👑" if aid == OWNER_ID else ""
        lines.append(f"{i}. {display}{owner_badge} — {admin_date_str}")
        buttons.append([InlineKeyboardButton(
            f"👤 {display[:30]}{' 👑' if aid == OWNER_ID else ''}", 
            callback_data=f"_admin_view_{aid}"
        )])
    
    lines.append(f"\n**Jami: {len(admins)} ta**")
    buttons.append([InlineKeyboardButton("➕ Yangi admin qo'shish", callback_data="admin_add_new")])
    buttons.append([InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")])
    
    await cq.message.edit_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(buttons)
    )

@Client.on_callback_query(filters.regex("^admin_add_new$") & can_manage_admins_filter)
async def admin_add_new_callback(client: Client, cq: CallbackQuery):
    from config import user_states
    user_states[cq.from_user.id] = "admin_add_new"

    await cq.message.edit_text(
        "➕ **Yangi admin qo'shish**\n\n"
        "User ID yoki @username yuboring:\n"
        "Masalan: `123456789` yoki `@username`",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("❌ Bekor qilish", callback_data="admin_add_cancel")
        ]])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^admin_add_cancel$") & can_manage_admins_filter)
async def admin_add_cancel_callback(client: Client, cq: CallbackQuery):
    from config import user_states
    user_states.pop(cq.from_user.id, None)
    await cq.message.edit_text(
        "👑 **Adminlarni boshqarish**\n\nAdmin qo'shish bekor qilindi.",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("👥 Adminlar ro'yxati", callback_data="admin_manage_admins"),
            InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")
        ]])
    )
    await cq.answer()

@Client.on_message(filters.private, group=-2)
async def admin_add_handler(client: Client, message: Message):
    from config import user_states
    from pyrogram import ContinuePropagation
    uid = message.from_user.id
    
    state = user_states.get(uid)
    
    # Skip if this is a command
    if message.text and message.text.startswith("/"):
        raise ContinuePropagation
    if state == "broadcast_waiting_text":
        broadcast_text = message.text.strip()
        if not broadcast_text:
            await message.reply_text(
                "❌ Matn bo'sh bo'lishi mumkin emas! Qaytadan yozing yoki bekor qiling.",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("❌ Bekor qilish", callback_data="bc_cancel")
                ]])
            )
            return

        user_states[uid] = {
            "type": "broadcast_confirm",
            "source_msg_id": None,
            "text": broadcast_text,
            "chat_id": message.chat.id,
        }
        await message.reply_text(
            f"📢 **Broadcastni tasdiqlash**\n\n"
            f"📝 Xabar:\n{broadcast_text}\n\n"
            f"👥 Qabul qiluvchilar: hamma ro'yxatdagi foydalanuvchilar (adminlardan tashqari)\n\n"
            f"Yuborishni tasdiqlaysizmi?",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ Ha, yuborish", callback_data="bc_send")],
                [InlineKeyboardButton("❌ Bekor qilish", callback_data="bc_cancel")]
            ])
        )
        return

    if state == "waiting_for_tag_message":
        user_states.pop(uid, None)
        
        new_message = message.text.strip()
        if not new_message:
            await message.reply_text(
                "❌ Matn bo'sh bo'lishi mumkin emas!",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("🔙 Tag matnlari", callback_data="admin_tag_messages")
                ]])
            )
            return
        
        from plugins.utag import TAG_MESSAGES
        new_id = max(TAG_MESSAGES.keys()) + 1 if TAG_MESSAGES else 1
        TAG_MESSAGES[new_id] = new_message
        
        await message.reply_text(
            f"✅ **Matn qo'shildi!**\n\n"
            f"🆔 ID: **{new_id}**\n"
            f"💬 Matn: {new_message}",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🔙 Tag matnlari", callback_data="admin_tag_messages")
            ]])
        )
        return
    
    # Force-join states are now handled by force_join.py with higher priority (group=-10)
    if state in ("admin_fj_add_channel",) or (isinstance(state, str) and state.startswith("admin_fj_add_name|")):
        raise ContinuePropagation

    if state == "admin_add_new":
        if not await _can_manage_admins(None, None, message):
            user_states.pop(uid, None)
            await message.reply_text("⛔ Sizda bu bo'lim uchun ruxsat yo'q!")
            return
    else:
        raise ContinuePropagation

    import re as _re

    # NOTE: state intentionally NOT popped here — invalid input keeps the
    # flow alive so the admin can retry or cancel explicitly.
    raw = (message.text or "").strip()
    lowered = raw.lower()

    link_markers = ("t.me/", "telegram.me/", "telegram.dog/", "http://", "https://", "joinchat", "tg://")
    if any(m in lowered for m in link_markers) or lowered.startswith("+"):
        await message.reply_text(
            "❌ **Havola yuborildi!**\n\n"
            "Guruh yoki profil havolasi qabul qilinmaydi.\n"
            "Faqat **user ID** yoki **@username** yuboring:\n"
            "Masalan: `123456789` yoki `@username`",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🔙 Admin panel", callback_data="admin_add_cancel")
            ]])
        )
        return

    query = raw.lstrip("@").strip()

    if query.isdigit():
        target_id = int(query)
    elif _re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,31}", query):
        try:
            resolved = await client.get_users(f"@{query}")
            if isinstance(resolved, list):
                resolved = resolved[0]
        except Exception:
            await message.reply_text(
                f"❌ `@{query}` Telegramda topilmadi yoki bu kanal/guruh.\n"
                "Faqat odam akkountining ID yoki @username yuboring.",
                reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🔙 Admin panel", callback_data="admin_add_cancel")
            ]])
            )
            return
        if getattr(resolved, "is_bot", False):
            await message.reply_text(
                f"❌ `@{query}` — bu **bot** akkounti!\n"
                "Faqat odam (inson) akkountlarini admin qilish mumkin.",
                reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🔙 Admin panel", callback_data="admin_add_cancel")
            ]])
            )
            return
        target_id = resolved.id
    else:
        await message.reply_text(
            "❌ **Noto'g'ri format!**\n\n"
            "Faqat **user ID** (`123456789`) yoki **@username** yuboring.\n"
            "Havola (t.me/...) yubormang!",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🔙 Admin panel", callback_data="admin_add_cancel")
            ]])
        )
        return
    
    if is_admin(target_id):
        await message.reply_text(
            f"❌ Bu foydalanuvchi allaqachon admin!",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🔙 Admin panel", callback_data="admin_add_cancel")
            ]])
        )
        return
    
    try:
        tg_user = await client.get_users(target_id)
        if isinstance(tg_user, list):
            tg_user = tg_user[0]
        username = tg_user.username
        first_name = tg_user.first_name
    except Exception:
        await message.reply_text(
            "❌ Foydalanuvchi topilmadi! ID noto'g'ri yoki bu kanal/guruh.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🔙 Admin panel", callback_data="admin_add_cancel")
            ]])
        )
        return

    if getattr(tg_user, "is_bot", False):
        await message.reply_text(
            f"❌ `{target_id}` — bu **bot** akkounti!\n"
            "Faqat odam (inson) akkountlarini admin qilish mumkin.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🔙 Admin panel", callback_data="admin_add_cancel")
            ]])
        )
        return
    
    from database import get_known_user, register_known_user
    known = await get_known_user(target_id)
    if known:
        joined_date = known["joined_date"]
    else:
        import time
        joined_date = int(time.time())
        await register_known_user(target_id, username, first_name)
    
    import time
    admin_date = int(time.time())
    user_states.pop(uid, None)  # success — clear add-admin state
    await add_admin(target_id, joined_date, admin_date)
    
    await log_admin_action(message.from_user.id, "add_admin", target_id, f"Joined: {joined_date}, Admin date: {admin_date}")
    
    await config.load_admin_ids_from_db()
    
    display = f"@{username}" if username else first_name
    
    await message.reply_text(
        f"✅ **{display}** admin qilindi!\n\n"
        f"🆔 ID: `{target_id}`\n"
        f"👑 Admin qilingan: {datetime.fromtimestamp(admin_date).strftime('%d.%m.%Y %H:%M')}",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")
        ]])
    )
    
    try:
        await client.send_message(
            target_id,
            f"🎉 **Tabriklaymiz!**\n\n"
            f"Siz admin tomonidan admin qilindingiz!\n"
            f"Endi admin paneldan foydalanishingiz mumkin."
        )
    except:
        pass


@Client.on_callback_query(filters.regex("^admin_tag_messages$") & is_admin_callback_filter)
async def admin_tag_messages_callback(client: Client, cq: CallbackQuery):
    import time
    start_time = time.time()

    try:
        try:
            tags = dict(TAG_MESSAGES)
        except Exception:
            tags = {}

        lines = ["💬 **Tag Matnlari Ro'yxati**\n\n"]

        sorted_ids = sorted(tags.keys())
        MAX_SHOWN = 50
        for msg_id in sorted_ids[:MAX_SHOWN]:
            msg_text = str(tags[msg_id])
            lines.append(f"**{msg_id}.** {msg_text}")
        if len(sorted_ids) > MAX_SHOWN:
            lines.append(f"\n… va yana **{len(sorted_ids) - MAX_SHOWN}** ta matn")
        lines.append(f"\n📊 Jami: **{len(tags)}** ta matn")

        text = "\n".join(lines)

        keyboard = [
            [InlineKeyboardButton("➕ Yangi matn qo'shish", callback_data="admin_tag_add")],
            [InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")]
        ]

        try:
            await cq.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard))
        except Exception as edit_err:
            logger.debug("admin_tag_messages edit_text xatolik: %s", edit_err)
        await cq.answer()

        duration_ms = (time.time() - start_time) * 1000
        if duration_ms > 2000:
            logger.warning("HANDLER_SLOW: handler=admin_tag_messages_callback duration_ms=%.2f", duration_ms)
    except Exception as e:
        duration_ms = (time.time() - start_time) * 1000
        try:
            await cq.answer()
        except Exception:
            pass


@Client.on_callback_query(filters.regex("^admin_tag_add$") & is_admin_callback_filter)
async def admin_tag_add_callback(client: Client, cq: CallbackQuery):
    from config import user_states
    
    user_states[cq.from_user.id] = "waiting_for_tag_message"
    
    await cq.message.edit_text(
        "✍️ **Yangi Tag Matn Qo'shish**\n\n"
        "Matnni yuboring:\n"
        "Masalan: salom do'stim",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor qilish", callback_data="admin_tag_messages")]])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^admin_complaints$") & is_admin_callback_filter)
async def admin_complaints_callback(client: Client, cq: CallbackQuery):
    import time
    start_time = time.time()
    
    try:
        complaints = await get_all_complaints(limit=20)
        pending_count = await get_complaint_count("pending")
        read_count = await get_complaint_count("read")
        replied_count = await get_complaint_count("replied")
        
        text = (
            f"📩 **Shikoyatlar**\n\n"
            f"⏳ Kutilayotgan: **{pending_count}** ta\n"
            f"📖 O'qilgan: **{read_count}** ta\n"
            f"✅ Javob berilgan: **{replied_count}** ta\n\n"
            f"**Jami: {pending_count + read_count + replied_count}** ta\n\n"
            "Quyidagi bo'limlardan birini tanlang:"
        )
        
        keyboard = [
            [InlineKeyboardButton(f"⏳ Kutilayotgan ({pending_count})", callback_data="complaints_pending_0")],
            [InlineKeyboardButton(f"📖 O'qilgan ({read_count})", callback_data="complaints_read_0")],
            [InlineKeyboardButton(f"✅ Javob berilgan ({replied_count})", callback_data="complaints_replied_0")],
            [InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")],
        ]
        
        await cq.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard))
        await cq.answer()
        
        duration_ms = (time.time() - start_time) * 1000
        if duration_ms > 2000:
            logger.warning("HANDLER_SLOW: handler=admin_complaints_callback duration_ms=%.2f", duration_ms)
    except Exception as e:
        duration_ms = (time.time() - start_time) * 1000
        raise

@Client.on_callback_query(filters.regex(r"^complaints_(pending|read|replied)_(\d+)$") & is_admin_callback_filter)
async def complaints_list_callback(client: Client, cq: CallbackQuery):
    status = cq.matches[0].group(1)
    offset = int(cq.matches[0].group(2))
    
    complaints = await get_complaints_by_status(status, limit=10, offset=offset)
    title_map = {
        "pending": "⏳ **Kutilayotgan shikoyatlar**",
        "read": "📖 **O'qilgan shikoyatlar**",
        "replied": "✅ **Javob berilgan shikoyatlar**"
    }
    title = title_map.get(status, f"📋 **Shikoyatlar ro'yxati**")
    
    if not complaints:
        await cq.message.edit_text(
            f"{title}\n\n📭 Hozircha shikoyat yo'q.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Shikoyatlar", callback_data="admin_complaints")]])
        )
        await cq.answer()
        return
    
    lines = [f"{title}\n\n"]
    buttons = []
    
    for complaint in complaints:
        cid = complaint["id"]
        user_id = complaint["user_id"]
        subject = complaint["subject"]
        status_emoji = "⏳" if complaint["status"] == "pending" else "📖" if complaint["status"] == "read" else "✅"
        
        lines.append(f"{status_emoji} **#{cid}** - {subject}\n")
        buttons.append([InlineKeyboardButton(
            f"{status_emoji} #{cid} - {subject[:30]}",
            callback_data=f"complaint_view_{cid}"
        )])
    
    if offset > 0:
        buttons.append([InlineKeyboardButton("◀️ Oldingi", callback_data=f"complaints_{status}_{offset-10}")])
    if len(complaints) == 10:
        buttons.append([InlineKeyboardButton("▶️ Keyingi", callback_data=f"complaints_{status}_{offset+10}")])
    
    buttons.append([InlineKeyboardButton("🔙 Shikoyatlar", callback_data="admin_complaints")])
    
    await cq.message.edit_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(buttons)
    )
    await cq.answer()

@Client.on_callback_query(filters.regex(r"^complaint_view_(\d+)$") & is_admin_callback_filter)
async def complaint_view_callback(client: Client, cq: CallbackQuery):
    complaint_id = int(cq.matches[0].group(1))
    complaint = await get_complaint_by_id(complaint_id)
    
    if not complaint:
        await cq.answer("Shikoyat topilmadi!", show_alert=True)
        return
    
    status_text = {
        "pending": "⏳ Kutilayotgan",
        "read": "📖 O'qilgan",
        "replied": "✅ Javob berilgan"
    }.get(complaint["status"], "❓ Noma'lum")
    
    created_str = datetime.fromtimestamp(complaint["created_at"]).strftime("%d.%m.%Y %H:%M")
    
    text = (
        f"📩 **Shikoyat #{complaint['id']}**\n\n"
        f"👤 **Foydalanuvchi:** {complaint['first_name']}"
        f" (@{complaint['username']})" if complaint['username'] else f"\n👤 **Foydalanuvchi:** {complaint['first_name']}\n"
        f"🆔 **User ID:** `{complaint['user_id']}`\n\n"
        f"📋 **Sarlavha:** {complaint['subject']}\n\n"
        f"💬 **Xabar:**\n{complaint['message']}\n\n"
        f"📊 **Holat:** {status_text}\n"
        f"📅 **Yuborilgan:** {created_str}"
    )
    
    if complaint["status"] == "replied" and complaint["admin_reply"]:
        replied_str = datetime.fromtimestamp(complaint["replied_at"]).strftime("%d.%m.%Y %H:%M")
        text += f"\n\n💬 **Javob:** {complaint['admin_reply']}\n📅 {replied_str}"
    
    buttons = []
    
    if complaint["status"] == "pending":
        buttons.append([InlineKeyboardButton("📖 O'qildi deb belgilash", callback_data=f"complaint_read_{complaint_id}")])
    
    buttons.append([InlineKeyboardButton("💬 Javob yozish", callback_data=f"complaint_reply_{complaint_id}")])
    buttons.append([InlineKeyboardButton("🔙 Shikoyatlar", callback_data="admin_complaints")])
    
    if complaint.get("photo_file_id"):
        try:
            await cq.message.reply_photo(
                complaint["photo_file_id"],
                caption=text,
                reply_markup=InlineKeyboardMarkup(buttons)
            )
            await cq.answer()
            return
        except:
            pass
    
    await cq.message.edit_text(text, reply_markup=InlineKeyboardMarkup(buttons))
    await cq.answer()

@Client.on_callback_query(filters.regex(r"^complaint_read_(\d+)$") & is_admin_callback_filter)
async def complaint_read_callback(client: Client, cq: CallbackQuery):
    complaint_id = int(cq.matches[0].group(1))
    
    await mark_complaint_read(complaint_id)
    
    complaint = await get_complaint_by_id(complaint_id)
    if complaint:
        try:
            await client.send_message(
                complaint["user_id"],
                "✅ **Murojaatingiz haqida Adminlar habar topdi!**\n\n"
                "Tez orada hal qilinadi yoki siz bilan bog'lanishadi."
            )
        except:
            pass
    
    await cq.answer("✅ O'qilgan deb belgilandi!", show_alert=True)
    
    cq.data = f"complaint_view_{complaint_id}"
    await complaint_view_callback(client, cq)

@Client.on_callback_query(filters.regex(r"^complaint_reply_(\d+)$") & is_admin_callback_filter)
async def complaint_reply_callback(client: Client, cq: CallbackQuery):
    from config import user_states
    
    complaint_id = int(cq.matches[0].group(1))
    user_states[cq.from_user.id] = f"waiting_complaint_reply|{complaint_id}"
    
    await cq.message.edit_text(
        f"💬 **Shikoyat #{complaint_id} ga javob yozish**\n\n"
        "Javob matnini yuboring:",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor qilish", callback_data=f"complaint_view_{complaint_id}")]])
    )
    await cq.answer()

@Client.on_message(filters.private & filters.text & ~filters.command(["start"]))
async def complaint_reply_handler(client: Client, message: Message):
    from config import user_states
    from pyrogram import ContinuePropagation
    
    uid = message.from_user.id
    state = user_states.get(uid)
    
    if not state or not state.startswith("waiting_complaint_reply|"):
        raise ContinuePropagation
    
    complaint_id = int(state.replace("waiting_complaint_reply|", ""))
    reply_text = message.text.strip()
    
    if len(reply_text) < 5:
        await message.reply_text(
            "❌ Javob kamida 5 ta belgidan iborat bo'lishi kerak.\n"
            "Qaytadan kiriting:",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor qilish", callback_data=f"complaint_view_{complaint_id}")]])
        )
        return
    
    await reply_to_complaint(complaint_id, reply_text)
    
    user_states.pop(uid, None)
    
    complaint = await get_complaint_by_id(complaint_id)
    if complaint:
        try:
            await client.send_message(
                complaint["user_id"],
                f"💬 **Sizning shikoyatingizga javob!**\n\n"
                f"📋 **Sarlavha:** {complaint['subject']}\n\n"
                f"💬 **Javob:**\n{reply_text}"
            )
        except:
            pass
    
    await message.reply_text(
        f"✅ **Javob yuborildi!**\n\n"
        f"Shikoyat #{complaint_id} ga javob yozildi va foydalanuvchiga yuborildi.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Shikoyatlar", callback_data="admin_complaints")]])
    )


@Client.on_callback_query(filters.regex(r"^admin_active_tasks_(\d+)$") & is_admin_callback_filter)
async def admin_active_tasks_callback(client: Client, cq: CallbackQuery):
    page = int(cq.matches[0].group(1))
    per_page = 5
    
    active_tasks = await get_all_active_tasks()
    
    if not active_tasks:
        await cq.message.edit_text(
            "⚡️ **Active User Tasks**\n\n📭 Hozircha faol task yo'q.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")]])
        )
        await cq.answer()
        return
    
    task_list = list(active_tasks.items())
    total_tasks = len(task_list)
    total_pages = max(1, (total_tasks + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    
    start_idx = page * per_page
    end_idx = min(start_idx + per_page, total_tasks)
    page_tasks = task_list[start_idx:end_idx]
    
    lines = [f"⚡️ **Active User Tasks** ({total_tasks} ta)\n"]
    buttons = []
    
    for user_id, task_info in page_tasks:
        task_type = task_info.get("task_type", "unknown")
        target = task_info.get("target", "N/A")
        progress = task_info.get("progress", 0)
        start_time = task_info.get("start_time", 0)
        
        elapsed = int(time.time() - start_time) if start_time else 0
        elapsed_str = f"{elapsed // 60} daqiqa" if elapsed < 3600 else f"{elapsed // 3600} soat"
        
        try:
            tg_user = await client.get_users(user_id)
            user_display = f"@{tg_user.username}" if tg_user.username else tg_user.first_name
        except:
            user_display = f"ID: {user_id}"
        
        lines.append(
            f"👤 **{user_display}**\n"
            f"   📋 Task: {task_type}\n"
            f"   🎯 Target: {target}\n"
            f"   📊 Progress: {progress}\n"
            f"   ⏱ Vaqt: {elapsed_str}\n"
        )
        
        buttons.append([InlineKeyboardButton(
            f"👤 {user_display[:25]} - {task_type}",
            callback_data=f"admin_task_control_{user_id}"
        )])
    
    if total_pages > 1:
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton("◀️ Oldingi", callback_data=f"admin_active_tasks_{page - 1}"))
        if page < total_pages - 1:
            nav.append(InlineKeyboardButton("▶️ Keyingi", callback_data=f"admin_active_tasks_{page + 1}"))
        if nav:
            buttons.append(nav)
    
    buttons.append([InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")])
    
    await cq.message.edit_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(buttons)
    )
    await cq.answer()

@Client.on_callback_query(filters.regex(r"^admin_task_control_(\d+)$") & is_admin_callback_filter)
async def admin_task_control_callback(client: Client, cq: CallbackQuery):
    user_id = int(cq.matches[0].group(1))
    
    active_tasks = await get_all_active_tasks()
    task_info = active_tasks.get(user_id)
    
    if not task_info:
        await cq.answer("Bu userda faol task yo'q!", show_alert=True)
        return
    
    task_type = task_info.get("task_type", "unknown")
    target = task_info.get("target", "N/A")
    progress = task_info.get("progress", 0)
    
    try:
        tg_user = await client.get_users(user_id)
        user_display = f"@{tg_user.username}" if tg_user.username else tg_user.first_name
    except:
        user_display = f"ID: {user_id}"
    
    text = (
        f"⚙️ **Task Control Panel**\n\n"
        f"👤 **User:** {user_display}\n"
        f"🆔 **ID:** `{user_id}`\n"
        f"📋 **Task:** {task_type}\n"
        f"🎯 **Target:** {target}\n"
        f"📊 **Progress:** {progress}\n\n"
        f"Quyidagi amallardan birini tanlang:"
    )
    
    buttons = [
        [InlineKeyboardButton("🛑 Terminate Task", callback_data=f"admin_task_terminate_{user_id}")],
        [InlineKeyboardButton("🚫 Terminate & Ban User", callback_data=f"admin_task_terminate_ban_{user_id}")],
        [InlineKeyboardButton("🔙 Active Tasks", callback_data="admin_active_tasks_0")],
    ]
    
    await cq.message.edit_text(text, reply_markup=InlineKeyboardMarkup(buttons))
    await cq.answer()

@Client.on_callback_query(filters.regex(r"^admin_task_terminate_(\d+)$") & is_admin_callback_filter)
async def admin_task_terminate_callback(client: Client, cq: CallbackQuery):
    if not await can_ban(cq.from_user.id):
        await cq.answer("❌ Sizda bu amallni bajarish uchun Ban qilish yo'q!", show_alert=True)
        return
    user_id = int(cq.matches[0].group(1))
    
    success = await terminate_user_task(user_id, ban_user=False)
    
    if success:
        try:
            await client.send_message(
                user_id,
                "⚠️ **Your active task was forcibly terminated by an Admin.**\n\n"
                "Iltimos, keyinroq qayta urinib ko'ring."
            )
        except:
            pass
        
        await cq.answer("✅ Task to'xtatildi!", show_alert=True)
    else:
        await cq.answer("❌ Task topilmadi yoki allaqachon to'xtatilgan!", show_alert=True)
    
    cq.data = "admin_active_tasks_0"
    await admin_active_tasks_callback(client, cq)

@Client.on_callback_query(filters.regex(r"^admin_task_terminate_ban_(\d+)$") & is_admin_callback_filter)
async def admin_task_terminate_ban_callback(client: Client, cq: CallbackQuery):
    if not await can_ban(cq.from_user.id):
        await cq.answer("❌ Sizda bu amallni bajarish uchun Ban qilish yo'q!", show_alert=True)
        return
    user_id = int(cq.matches[0].group(1))
    
    success = await terminate_user_task(user_id, ban_user=True)
    
    if success:
        try:
            await client.send_message(
                user_id,
                "🚫 **Your active task was terminated and your account has been banned by an Admin.**\n\n"
                "Agar shikoyatingiz bo'lsa, admin bilan bog'laning."
            )
        except:
            pass
        
        await cq.answer("✅ Task to'xtatildi va user ban qilindi!", show_alert=True)
    else:
        await cq.answer("❌ Task topilmadi yoki allaqachon to'xtatilgan!", show_alert=True)
    
    cq.data = "admin_active_tasks_0"
    await admin_active_tasks_callback(client, cq)


@Client.on_callback_query(filters.regex("^admin_referrals$") & is_admin_callback_filter)
async def admin_referrals_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_users(cq.from_user.id):
        await cq.answer("❌ Foydalanuvchilarni boshqarish huquqi yo'q!", show_alert=True)
        return

    from database import get_referral_overview, get_top_referrers
    from feature_flags import is_referral_enabled

    enabled = await is_referral_enabled()
    overview = await get_referral_overview()
    top = await get_top_referrers(10)

    status_label = "🟢 Yoqilgan" if enabled else "🔴 O'chirilgan"
    medals = ["🥇", "🥈", "🥉"]
    lines = [
        "👥 **Referral Statistikasi**\n",
        f"⚙️ Holati: {status_label}",
        f"🔗 Jami taklif qilinganlar: **{overview['total_referred']}** ta",
        f"👤 Taklif qilgan foydalanuvchilar: **{overview['distinct_referrers']}** ta",
        f"💎 Obuna olgan takliflar: **{overview['converted']}** ta ({overview['conversion_pct']}%)",
    ]
    buttons = [
        [InlineKeyboardButton(
            "🔴 O'chirish" if enabled else "🟢 Yoqish",
            callback_data="admin_ref_toggle",
        )]
    ]
    if top:
        lines.append("\n🏆 **Eng ko'p taklif qilganlar:**")
        for i, t in enumerate(top):
            medal = medals[i] if i < len(medals) else f"{i + 1}."
            name = f"@{t['username']}" if t['username'] else (t['first_name'] or str(t['referrer_id']))
            lines.append(f"{medal} {name} — {t['invited']} ta taklif, {t['paid']} ta obuna")
            buttons.append([InlineKeyboardButton(
                f"📋 {name} ({t['invited']})",
                callback_data=f"admin_ref_detail_{t['referrer_id']}",
            )])
    else:
        lines.append("\n📭 Hozircha hech kim taklif qilmagan.")

    buttons.append([InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")])

    await cq.message.edit_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(buttons))
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^admin_ref_detail_(\d+)$") & is_admin_callback_filter)
async def admin_ref_detail_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_users(cq.from_user.id):
        await cq.answer("❌ Foydalanuvchilarni boshqarish huquqi yo'q!", show_alert=True)
        return

    from database import get_referral_invitees, _get_user_display

    referrer_id = int(cq.matches[0].group(1))
    invitees = await get_referral_invitees(referrer_id, 30)
    r_username, r_first_name = await _get_user_display(referrer_id)
    referrer_label = f"@{r_username}" if r_username else (r_first_name or str(referrer_id))

    lines = [f"👥 **{referrer_label}** (`{referrer_id}`) — taklif qilganlari: **{len(invitees)}** ta\n"]

    converted = 0
    if invitees:
        for inv in invitees:
            uname = f"@{inv['username']}" if inv['username'] else (inv['first_name'] or str(inv['user_id']))
            has_sub = inv['payment_granted'] or inv['has_active_sub']
            if has_sub:
                converted += 1
            status = "💎 Obuna" if has_sub else "⏳ Obunasiz"
            try:
                date_str = datetime.fromtimestamp(inv['created_at']).strftime("%d.%m.%Y")
            except Exception:
                date_str = "?"
            lines.append(f"• {uname} (`{inv['user_id']}`) — {status} — {date_str}")
        pct = round(converted * 100.0 / len(invitees), 1)
        lines.append(f"\n💎 Konversiya: **{converted}/{len(invitees)}** ({pct}%)")
    else:
        lines.append("\n📭 Taklif qilinganlar topilmadi.")

    buttons = [
        [InlineKeyboardButton("🔙 Referral statistika", callback_data="admin_referrals")],
        [InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")],
    ]

    await cq.message.edit_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(buttons))
    await cq.answer()


@Client.on_callback_query(filters.regex("^admin_ref_toggle$") & is_admin_callback_filter)
async def admin_ref_toggle_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_users(cq.from_user.id):
        await cq.answer("❌ Foydalanuvchilarni boshqarish huquqi yo'q!", show_alert=True)
        return

    from feature_flags import is_referral_enabled, set_bot_setting

    enabled = await is_referral_enabled()
    if not await set_bot_setting("referral_enabled", "0" if enabled else "1"):
        await cq.answer("❌ Sozlama saqlashda xatolik. Qaytadan urinib ko'ring.", show_alert=True)
        return

    try:
        from database import log_admin_action
        await log_admin_action(cq.from_user.id, "referral_toggle", None, f"enabled={not enabled}")
    except Exception:
        pass


# Promo codes section
@Client.on_callback_query(filters.regex("^admin_promo_codes$") & is_admin_callback_filter)
async def admin_promo_codes_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_promo(cq.from_user.id):
        await cq.answer("❌ Foydalanuvchilarni boshqarish huquqi yo'q!", show_alert=True)
        return

    promo_codes = await get_all_promo_codes()
    
    if not promo_codes:
        text = "🎟️ **Promokodlar**\n\nHozircha promokodlar yo'q."
        keyboard = [
            [InlineKeyboardButton("➕ Yangi promokod", callback_data="admin_promo_create")],
            [InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")],
        ]
    else:
        lines = ["🎟️ **Promokodlar**\n\n"]
        keyboard = []
        for promo in promo_codes[:10]:
            status = "✅" if promo["is_active"] else "❌"
            expires_str = datetime.fromtimestamp(promo["expires_at"]).strftime("%d.%m.%Y %H:%M")
            lines.append(f"{status} `{promo['code']}` — {promo['discount_percent']}% chegirma\n"
                        f"   Ishlatildi: {promo['used_count']}/{promo['max_uses']} • Muddati: {expires_str}")
            
            # Add management buttons for each promo
            action_text = "🔴 O'chirish" if promo["is_active"] else "🟢 Faollashtirish"
            keyboard.append([
                InlineKeyboardButton(action_text, callback_data=f"admin_promo_toggle_{promo['id']}"),
                InlineKeyboardButton("🗑️ O'chirish", callback_data=f"admin_promo_delete_{promo['id']}")
            ])
        
        if len(promo_codes) > 10:
            lines.append(f"\n... va yana {len(promo_codes) - 10} ta promokod")
        
        text = "\n".join(lines)
        keyboard.append([InlineKeyboardButton("➕ Yangi promokod", callback_data="admin_promo_create")])
        keyboard.append([InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")])
    
    await cq.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard))
    await cq.answer()


# Promo code creation state
promo_creation_states = {}


@Client.on_callback_query(filters.regex("^admin_promo_create$") & is_admin_callback_filter)
async def admin_promo_create_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_promo(cq.from_user.id):
        await cq.answer("❌ Foydalanuvchilarni boshqarish huquqi yo'q!", show_alert=True)
        return

    user_id = cq.from_user.id
    promo_creation_states[user_id] = {"step": "code"}
    
    await cq.message.edit_text(
        "🎟️ **Yangi promokod yaratish**\n\n"
        "Promokodni kiriting (masalan: NEWYEAR50):",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor qilish", callback_data="admin_promo_codes")]])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^admin_promo_cancel$") & is_admin_callback_filter)
async def admin_promo_cancel_callback(client: Client, cq: CallbackQuery):
    user_id = cq.from_user.id
    promo_creation_states.pop(user_id, None)
    await admin_promo_codes_callback(client, cq)


@Client.on_message(filters.private & filters.text & is_admin_filter)
async def admin_promo_create_message_handler(client: Client, message: Message):
    user_id = message.from_user.id
    if user_id not in promo_creation_states:
        return
    if not await can_manage_promo(user_id):
        promo_creation_states.pop(user_id, None)
        await message.reply_text("⛔ Sizda bu bo'lim uchun ruxsat yo'q!")
        return
    
    state = promo_creation_states[user_id]
    text = message.text.strip()
    
    if state["step"] == "code":
        if len(text) < 3 or len(text) > 20:
            await message.reply_text("❌ Promokod 3-20 belgidan iborat bo'lishi kerak!")
            return
        
        state["code"] = text.upper()
        state["step"] = "discount"
        promo_creation_states[user_id] = state
        
        await message.reply_text(
            f"🎟️ **Yangi promokod yaratish**\n\n"
            f"Promokod: `{state['code']}`\n\n"
            f"Chegirma foizini kiriting (1-99):",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor qilish", callback_data="admin_promo_cancel")]])
        )
    
    elif state["step"] == "discount":
        try:
            discount = int(text)
            if discount < 1 or discount > 99:
                await message.reply_text("❌ Chegirma 1-99% orasida bo'lishi kerak!")
                return
        except ValueError:
            await message.reply_text("❌ Noto'g'ri format! Faqat raqam kiriting.")
            return
        
        state["discount"] = discount
        state["step"] = "max_uses"
        promo_creation_states[user_id] = state
        
        await message.reply_text(
            f"🎟️ **Yangi promokod yaratish**\n\n"
            f"Promokod: `{state['code']}`\n"
            f"Chegirma: {state['discount']}%\n\n"
            f"Maksimal ishlatish sonini kiriting:",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor qilish", callback_data="admin_promo_cancel")]])
        )
    
    elif state["step"] == "max_uses":
        try:
            max_uses = int(text)
            if max_uses < 1:
                await message.reply_text("❌ Kamida 1 bo'lishi kerak!")
                return
        except ValueError:
            await message.reply_text("❌ Noto'g'ri format! Faqat raqam kiriting.")
            return
        
        state["max_uses"] = max_uses
        state["step"] = "description"
        promo_creation_states[user_id] = state
        
        await message.reply_text(
            f"🎟️ **Yangi promokod yaratish**\n\n"
            f"Promokod: `{state['code']}`\n"
            f"Chegirma: {state['discount']}%\n"
            f"Maksimal ishlatish: {state['max_uses']}\n\n"
            f"Izohni kiriting (ixtiyoriy):",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor qilish", callback_data="admin_promo_cancel")]])
        )
    
    elif state["step"] == "description":
        state["description"] = text if text else ""
        state["step"] = "expires_days"
        promo_creation_states[user_id] = state
        
        desc_text = state['description'] if state['description'] else "Yo'q"
        await message.reply_text(
            f"🎟️ **Yangi promokod yaratish**\n\n"
            f"Promokod: `{state['code']}`\n"
            f"Chegirma: {state['discount']}%\n"
            f"Maksimal ishlatish: {state['max_uses']}\n"
            f"Izoh: {desc_text}\n\n"
            f"Qancha kun amal qilishini kiriting:",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor qilish", callback_data="admin_promo_cancel")]])
        )
    
    elif state["step"] == "expires_days":
        try:
            days = int(text)
            if days < 1:
                await message.reply_text("❌ Kamida 1 kun bo'lishi kerak!")
                return
        except ValueError:
            await message.reply_text("❌ Noto'g'ri format! Faqat raqam kiriting.")
            return
        
        expires_at = int(time.time()) + (days * 86400)
        
        await create_promo_code(
            state["code"],
            state["discount"],
            state["description"],
            state["max_uses"],
            expires_at,
            user_id
        )
        
        promo_creation_states.pop(user_id, None)
        
        desc_final = state['description'] if state['description'] else "Yo'q"
        await message.reply_text(
            f"✅ **Promokod yaratildi!**\n\n"
            f"Kod: `{state['code']}`\n"
            f"Chegirma: {state['discount']}%\n"
            f"Maksimal ishlatish: {state['max_uses']}\n"
            f"Izoh: {desc_final}\n"
            f"Amal qilish muddati: {days} kun"
        )
        
        try:
            from database import log_admin_action
            await log_admin_action(user_id, "promo_create", None, f"code={state['code']} discount={state['discount']}%")
        except Exception:
            pass


@Client.on_callback_query(filters.regex(r"^admin_promo_toggle_(\d+)$") & is_admin_callback_filter)
async def admin_promo_toggle_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_promo(cq.from_user.id):
        await cq.answer("❌ Foydalanuvchilarni boshqarish huquqi yo'q!", show_alert=True)
        return

    promo_id = int(cq.matches[0].group(1))
    promo_codes = await get_all_promo_codes()
    promo = next((p for p in promo_codes if p["id"] == promo_id), None)
    
    if not promo:
        await cq.answer("❌ Promokod topilmadi!", show_alert=True)
        return
    
    new_status = not promo["is_active"]
    await toggle_promo_code_active(promo_id, new_status)
    
    status_text = "faollashtirildi" if new_status else "o'chirildi"
    await cq.answer(f"✅ Promokod {status_text}")
    await admin_promo_codes_callback(client, cq)


@Client.on_callback_query(filters.regex(r"^admin_promo_delete_(\d+)$") & is_admin_callback_filter)
async def admin_promo_delete_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_promo(cq.from_user.id):
        await cq.answer("❌ Foydalanuvchilarni boshqarish huquqi yo'q!", show_alert=True)
        return

    promo_id = int(cq.matches[0].group(1))
    await delete_promo_code(promo_id)
    
    await cq.answer("✅ Promokod o'chirildi")
    await admin_promo_codes_callback(client, cq)


# ===================== AI feedback viewer =====================

_FEEDBACK_JSONL = os.path.join(config.BASE_DIR, "data", "ai_feedback.jsonl")


def _read_ai_feedback(limit: int = 15):
    import json as _json
    try:
        if not os.path.exists(_FEEDBACK_JSONL):
            return []
        with open(_FEEDBACK_JSONL, "r", encoding="utf-8") as f:
            lines = [l for l in f.read().splitlines() if l.strip()]
        out = []
        for l in lines[-limit:]:
            try:
                out.append(_json.loads(l))
            except Exception:
                continue
        return list(reversed(out))
    except Exception:
        return []


@Client.on_callback_query(filters.regex(r"^adm_ai_feedback$") & is_admin_callback_filter)
async def adm_ai_feedback_callback(client: Client, cq: CallbackQuery):
    entries = _read_ai_feedback(15)
    if not entries:
        text = "📝 **AI Taklif va Muammolar**\n\nHozircha yozuvlar yo'q."
    else:
        lines = ["📝 **AI Taklif va Muammolar** (so'nggi 15)\n"]
        for e in entries:
            tag = "🐛 Bug" if e.get("type") == "bug" else "💡 Taklif"
            uname = f"@{e.get('username')}" if e.get("username") else f"ID:{e.get('user_id')}"
            ts = (e.get("timestamp") or "")[:16].replace("T", " ")
            lines.append(f"{tag} • {uname} • `{ts}`\n   {e.get('text','')[:200]}")
        text = "\n\n".join(lines)
    
    await cq.message.edit_text(
        text,
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")]
        ]),
        parse_mode=ParseMode.MARKDOWN
    )
    await cq.answer()


# ===================== Calculator Admin Panel =====================

_calc_admin_states = {}  # admin_id -> {"mode": str}


async def _build_calc_admin_text() -> str:
    """Build calculator admin panel text."""
    from database import get_calc_enabled, get_calc_api_base_url, get_calc_api_model, get_calc_api_key
    
    enabled = await get_calc_enabled()
    status = "🟢 Yoniq" if enabled else "🔴 O'chiq"
    
    base_url = await get_calc_api_base_url()
    model = await get_calc_api_model()
    api_key = await get_calc_api_key()
    
    # Strict key masking
    if api_key and len(api_key) >= 10:
        masked_key = f"{api_key[:6]}••••••••••{api_key[-4:]}"
    else:
        masked_key = "⚪ O'rnatilmagan"
    
    lines = [
        "🧮 **Kalkulyator Boshqaruvi**\n\n",
        f"**Holat:** {status}\n\n",
        "**API Sozlamalari:**\n",
    ]
    
    if base_url:
        lines.append(f"🌐 Base URL: `{base_url}`\n")
    else:
        lines.append("🌐 Base URL: ⚪ O'rnatilmagan\n")
    
    if model:
        lines.append(f"🤖 Model: `{model}`\n")
    else:
        lines.append("🤖 Model: ⚪ O'rnatilmagan\n")
    
    lines.append(f"🔑 API Kalit: `{masked_key}`\n")
    
    return "".join(lines)


async def _build_calc_admin_keyboard() -> InlineKeyboardMarkup:
    """Build calculator admin panel keyboard."""
    from database import get_calc_enabled, get_calc_api_base_url, get_calc_api_key
    
    enabled = await get_calc_enabled()
    toggle_label = "🔴 O'chirish" if enabled else "🟢 Yoqish"
    
    base_url = await get_calc_api_base_url()
    api_key = await get_calc_api_key()
    
    rows = [
        [InlineKeyboardButton(toggle_label, callback_data="calc_toggle_enabled")],
        [InlineKeyboardButton("🌐 Base URL", callback_data="calc_set_base_url")],
    ]
    
    # API settings - gated by can_manage_calc_api
    if api_key:
        rows.append([InlineKeyboardButton("🔑 API Kalitni o'chirish", callback_data="calc_clear_api_key")])
    else:
        rows.append([InlineKeyboardButton("🔑 API Kalit", callback_data="calc_set_api_key")])
    
    if base_url and api_key:
        rows.append([InlineKeyboardButton("📋 Mavjud modellar", callback_data="calc_fetch_models")])
    
    if api_key:
        rows.append([InlineKeyboardButton("🤖 Model kiritish", callback_data="calc_set_model")])
    
    rows.append([InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")])
    
    return InlineKeyboardMarkup(rows)


@Client.on_callback_query(filters.regex("^admin_calculator$") & is_admin_callback_filter)
async def admin_calculator_callback(client: Client, cq: CallbackQuery):
    """Show calculator admin panel."""
    if not await can_manage_calculator(cq.from_user.id):
        await cq.answer("❌ Sizda Kalkulyator boshqaruvi huquqi yo'q!", show_alert=True)
        return
    
    text = await _build_calc_admin_text()
    kb = await _build_calc_admin_keyboard()
    await cq.message.edit_text(text, reply_markup=kb, parse_mode=ParseMode.MARKDOWN)
    await cq.answer()


@Client.on_callback_query(filters.regex("^calc_toggle_enabled$") & is_admin_callback_filter)
async def calc_toggle_enabled_callback(client: Client, cq: CallbackQuery):
    """Toggle calculator enabled status."""
    if not await can_manage_calculator(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q!", show_alert=True)
        return
    
    from database import get_calc_enabled, set_calc_enabled
    current = await get_calc_enabled()
    new_val = not current
    await set_calc_enabled(new_val)
    status = "🟢 YONIQ" if new_val else "🔴 O'CHIQ"
    await cq.answer(f"🧮 Kalkulyator: {status}", show_alert=True)
    
    # Refresh panel
    text = await _build_calc_admin_text()
    kb = await _build_calc_admin_keyboard()
    await cq.message.edit_text(text, reply_markup=kb, parse_mode=ParseMode.MARKDOWN)


@Client.on_callback_query(filters.regex("^calc_set_base_url$") & is_admin_callback_filter)
async def calc_set_base_url_callback(client: Client, cq: CallbackQuery):
    """Prompt for API base URL."""
    if not await can_manage_calc_api(cq.from_user.id):
        await cq.answer("❌ Sizda API sozlamalari huquqi yo'q!", show_alert=True)
        return
    
    _calc_admin_states[cq.from_user.id] = {"mode": "set_base_url"}
    await cq.message.edit_text(
        "🌐 **API Base URL**\n\n"
        "OpenAI-compatible API endpoint manzilini kiriting:\n\n"
        "Masalan: `https://api.openai.com/v1`",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Orqaga", callback_data="admin_calculator")]
        ]),
        parse_mode=ParseMode.MARKDOWN
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^calc_set_api_key$") & is_admin_callback_filter)
async def calc_set_api_key_callback(client: Client, cq: CallbackQuery):
    """Prompt for API key."""
    if not await can_manage_calc_api(cq.from_user.id):
        await cq.answer("❌ Sizda API sozlamalari huquqi yo'q!", show_alert=True)
        return
    
    _calc_admin_states[cq.from_user.id] = {"mode": "set_api_key"}
    await cq.message.edit_text(
        "🔑 **API Kalit**\n\n"
        "API kalitini kiriting. Kalit hech qachon to'liq ko'rsatilmaydi:\n\n"
        "Masalan: `sk-...`",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Orqaga", callback_data="admin_calculator")]
        ]),
        parse_mode=ParseMode.MARKDOWN
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^calc_clear_api_key$") & is_admin_callback_filter)
async def calc_clear_api_key_callback(client: Client, cq: CallbackQuery):
    """Clear API key."""
    if not await can_manage_calc_api(cq.from_user.id):
        await cq.answer("❌ Sizda API sozlamalari huquqi yo'q!", show_alert=True)
        return
    
    from database import clear_calc_api_key
    await clear_calc_api_key()
    await cq.answer("✅ API kalit o'chirildi")
    
    # Refresh panel
    text = await _build_calc_admin_text()
    kb = await _build_calc_admin_keyboard()
    await cq.message.edit_text(text, reply_markup=kb, parse_mode=ParseMode.MARKDOWN)


@Client.on_callback_query(filters.regex("^calc_set_model$") & is_admin_callback_filter)
async def calc_set_model_callback(client: Client, cq: CallbackQuery):
    """Prompt for model ID."""
    if not await can_manage_calc_api(cq.from_user.id):
        await cq.answer("❌ Sizda API sozlamalari huquqi yo'q!", show_alert=True)
        return
    
    _calc_admin_states[cq.from_user.id] = {"mode": "set_model"}
    await cq.message.edit_text(
        "🤖 **Model ID**\n\n"
        "Foydalanish uchun model ID sini kiriting:\n\n"
        "Masalan: `gpt-4o` yoki `claude-3-opus-20240229`",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Orqaga", callback_data="admin_calculator")]
        ]),
        parse_mode=ParseMode.MARKDOWN
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^calc_fetch_models$") & is_admin_callback_filter)
async def calc_fetch_models_callback(client: Client, cq: CallbackQuery):
    """Fetch available models from API."""
    if not await can_manage_calc_api(cq.from_user.id):
        await cq.answer("❌ Sizda API sozlamalari huquqi yo'q!", show_alert=True)
        return
    
    from database import get_calc_api_base_url, get_calc_api_key
    base_url = await get_calc_api_base_url()
    api_key = await get_calc_api_key()
    
    if not base_url or not api_key:
        await cq.answer("❌ Avval Base URL va API kalitni o'rnating!", show_alert=True)
        return
    
    await cq.message.edit_text(
        "📋 **Mavjud modellar yuklanmoqda...**\n\n"
        "Iltimos, kuting...",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Orqaga", callback_data="admin_calculator")]
        ])
    )
    
    try:
        import aiohttp
        endpoint = f"{base_url.rstrip('/')}/models"
        headers = {"Authorization": f"Bearer {api_key}"}
        
        async with aiohttp.ClientSession() as session:
            async with session.get(endpoint, headers=headers, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    models = data.get("data", [])
                    
                    # Sort: vision/flash/pro first, then alphabetically
                    def model_sort_key(m):
                        mid = m.get("id", "")
                        if any(k in mid.lower() for k in ["vision", "flash", "pro"]):
                            return (0, mid)
                        return (1, mid)
                    
                    models.sort(key=model_sort_key)
                    
                    # Limit to 35 models
                    models = models[:35]
                    
                    if models:
                        lines = ["📋 **Mavjud modellar**\n\n"]
                        lines.append("Model ID sini nusxalash uchun ustiga bosing:\n\n")
                        
                        for m in models:
                            mid = m.get("id", "")
                            lines.append(f"<code>{mid}</code>\n")
                        
                        lines.append("\nNusxalang va pastdagi '🤖 Model kiritish' tugmasini bosing.")
                        
                        text = "".join(lines)
                        
                        # Auto-enter model input state
                        _calc_admin_states[cq.from_user.id] = {"mode": "set_model"}
                        
                        await cq.message.edit_text(
                            text,
                            reply_markup=InlineKeyboardMarkup([
                                [InlineKeyboardButton("🤖 Model kiritish", callback_data="calc_set_model")],
                                [InlineKeyboardButton("🔙 Orqaga", callback_data="admin_calculator")]
                            ]),
                            parse_mode=ParseMode.HTML
                        )
                    else:
                        await cq.message.edit_text(
                            "📋 **Mavjud modellar**\n\n"
                            "❌ Hech qanday model topilmadi.",
                            reply_markup=InlineKeyboardMarkup([
                                [InlineKeyboardButton("🔙 Orqaga", callback_data="admin_calculator")]
                            ])
                        )
                else:
                    await cq.message.edit_text(
                        f"📋 **Mavjud modellar**\n\n"
                        f"❌ Xatolik: HTTP {resp.status}",
                        reply_markup=InlineKeyboardMarkup([
                            [InlineKeyboardButton("🔙 Orqaga", callback_data="admin_calculator")]
                        ])
                    )
    except Exception as e:
        await cq.message.edit_text(
            f"📋 **Mavjud modellar**\n\n"
            f"❌ Xatolik: {str(e)}",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 Orqaga", callback_data="admin_calculator")]
            ])
        )
    
    await cq.answer()


# Calculator admin input handler
@Client.on_message(filters.private & filters.text, group=-10)
async def calc_admin_input_handler(client: Client, message: Message):
    """Handle calculator admin input."""
    uid = message.from_user.id
    if uid not in _calc_admin_states:
        return
    
    state = _calc_admin_states.pop(uid)
    mode = state.get("mode")
    text = message.text.strip()
    
    from database import set_calc_api_base_url, set_calc_api_key, set_calc_api_model
    
    if mode == "set_base_url":
        await set_calc_api_base_url(text)
        await message.reply_text(
            f"✅ Base URL yangilandi: `{text}`",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🧮 Kalkulyator", callback_data="admin_calculator")]
            ]),
            parse_mode=ParseMode.MARKDOWN
        )
    elif mode == "set_api_key":
        await set_calc_api_key(text)
        # Show masked confirmation
        if len(text) >= 10:
            masked = f"{text[:6]}••••••••••{text[-4:]}"
        else:
            masked = "••••••••••"
        await message.reply_text(
            f"✅ API kalit yangilandi: `{masked}`",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🧮 Kalkulyator", callback_data="admin_calculator")]
            ]),
            parse_mode=ParseMode.MARKDOWN
        )
    elif mode == "set_model":
        await set_calc_api_model(text)
        await message.reply_text(
            f"✅ Model yangilandi: `{text}`",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🧮 Kalkulyator", callback_data="admin_calculator")]
            ]),
            parse_mode=ParseMode.MARKDOWN
        )
    else:
        # Invalid state, return to panel
        await message.reply_text(
            "❌ Noto'g'ri holat. Admin panelga qaytish.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🧮 Kalkulyator", callback_data="admin_calculator")]
            ])
        )


@Client.on_callback_query(filters.regex(r"^adm_ai_feedback_clear$") & is_admin_callback_filter)
async def adm_ai_feedback_clear_callback(client: Client, cq: CallbackQuery):
    if not is_owner(cq.from_user.id):
        await cq.answer("❌ Faqat Owner tozalay oladi!", show_alert=True)
        return
    try:
        if os.path.exists(_FEEDBACK_JSONL):
            os.remove(_FEEDBACK_JSONL)
        await cq.answer("✅ Ro'yxat tozalandi!")
    except Exception as e:
        await cq.answer(f"❌ Xatolik: {e}", show_alert=True)
        return
    await adm_ai_feedback_callback(client, cq)


# ===================== Free Trial Admin Callbacks =====================

@Client.on_callback_query(filters.regex("^free_trial_toggle$") & is_admin_callback_filter)
async def free_trial_toggle_callback(client: Client, cq: CallbackQuery):
    """Toggle free trial enabled status."""
    from database import get_free_trial_enabled, set_free_trial_enabled
    current = await get_free_trial_enabled()
    new_val = not current
    await set_free_trial_enabled(new_val)
    status = "🟢 YONIQ" if new_val else "🔴 O'CHIQ"
    await cq.answer(f"🎁 Free Trial: {status}", show_alert=True)
    
    # Refresh admin panel
    lang = "uz"
    user = await get_known_user(cq.from_user.id)
    if user:
        lang = user.get("language", "uz")
    kb = await _build_admin_keyboard(cq.from_user.id, lang)
    await cq.message.edit_reply_markup(reply_markup=kb)


@Client.on_callback_query(filters.regex("^free_trial_days$") & is_admin_callback_filter)
async def free_trial_days_callback(client: Client, cq: CallbackQuery):
    """Show free trial days selection."""
    from database import get_free_trial_days
    current_days = await get_free_trial_days()
    
    text = f"⏳ **Trial muddati (kun)**\n\nHozirgi: {current_days} kun\n\nYangi muddatni tanlang:"
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("1 kun", callback_data="free_trial_set_1")],
        [InlineKeyboardButton("3 kun", callback_data="free_trial_set_3")],
        [InlineKeyboardButton("5 kun", callback_data="free_trial_set_5")],
        [InlineKeyboardButton("7 kun", callback_data="free_trial_set_7")],
        [InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")]
    ])
    await cq.message.edit_text(text, reply_markup=kb, parse_mode=ParseMode.MARKDOWN)
    await cq.answer()


@Client.on_callback_query(filters.regex("^free_trial_set_(\\d+)$") & is_admin_callback_filter)
async def free_trial_set_callback(client: Client, cq: CallbackQuery):
    """Set free trial days."""
    from database import set_free_trial_days
    days = int(cq.matches[0].group(1))
    await set_free_trial_days(days)
    await cq.answer(f"✅ Trial muddati {days} kunga o'zgartirildi", show_alert=True)
    
    # Refresh admin panel
    lang = "uz"
    user = await get_known_user(cq.from_user.id)
    if user:
        lang = user.get("language", "uz")
    kb = await _build_admin_keyboard(cq.from_user.id, lang)
    await cq.message.edit_reply_markup(reply_markup=kb)


# ===================== VentoGuard Admin Callbacks =====================

@Client.on_callback_query(filters.regex("^vg_admin_archive$") & is_admin_callback_filter)
async def vg_admin_archive_callback(client: Client, cq: CallbackQuery):
    """Show VentoGuard archive settings."""
    from plugins.ventoguard import get_guard_archive_chat_id
    
    archive_id = await get_guard_archive_chat_id()
    
    if archive_id:
        text = f"🛡 **VentoGuard Arxiv Sozlamalari**\n\nArxiv chat ID: `{archive_id}`\n\nXavfli fayllar shu chatga arxivlanadi."
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("🔄 O'zgartirish", callback_data="vg_set_archive")],
            [InlineKeyboardButton("🗑 O'chirish", callback_data="vg_remove_archive")],
            [InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")]
        ])
    else:
        text = "🛡 **VentoGuard Arxiv Sozlamalari**\n\nArxiv chat sozlanmagan.\n\nXavfli fayllar arxivlanmaydi (tavsiya etilmaydi)!"
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("➕ Sozlash", callback_data="vg_set_archive")],
            [InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")]
        ])
    
    await cq.message.edit_text(text, reply_markup=kb, parse_mode=ParseMode.MARKDOWN)
    await cq.answer()


@Client.on_callback_query(filters.regex("^vg_set_archive$") & is_admin_callback_filter)
async def vg_set_archive_callback(client: Client, cq: CallbackQuery):
    """Prompt for archive chat ID."""
    user_states[cq.from_user.id] = "waiting_for_vg_archive_id"
    
    text = "🛡 **VentoGuard Arxiv Chat**\n\nArxiv chat ID sini kiriting:\n\n"
    "Bu chat xavfli fayllar (.apk, .exe, .bat, .scr) uchun arxiv bo'ladi.\n\n"
    "Chat ID ni olish uchun:\n"
    "1. Botni arxiv qilmoqchi bo'lgan guruhga qo'shing\n"
    "2. Guruhda `/setguardarchive` buyrug'ini yuboring\n"
    "3. Yoki chat ID ni qo'lda kiriting (masalan: `-1001234567890`)"
    
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔙 Orqaga", callback_data="vg_admin_archive")]
    ])
    
    await cq.message.edit_text(text, reply_markup=kb, parse_mode=ParseMode.MARKDOWN)
    await cq.answer()


@Client.on_callback_query(filters.regex("^vg_remove_archive$") & is_admin_callback_filter)
async def vg_remove_archive_callback(client: Client, cq: CallbackQuery):
    """Remove archive chat."""
    from plugins.ventoguard import set_guard_archive_chat_id
    
    await set_guard_archive_chat_id(0)
    await cq.answer("✅ Arxiv chat o'chirildi")
    
    # Refresh panel
    await vg_admin_archive_callback(client, cq)


@Client.on_message(filters.private & filters.text & is_admin_filter, group=-5)
async def vg_archive_id_handler(client: Client, message: Message):
    """Handle archive chat ID input."""
    uid = message.from_user.id
    state = user_states.get(uid)
    
    # Check if waiting for archive ID OR if message looks like a chat ID (negative number)
    text = message.text.strip()
    is_chat_id = text.startswith("-") and text.lstrip("-").isdigit()
    
    if state != "waiting_for_vg_archive_id" and not is_chat_id:
        raise ContinuePropagation
    
    user_states.pop(uid, None)
    
    try:
        chat_id = int(text)
        from plugins.ventoguard import set_guard_archive_chat_id
        
        # Verify bot access BEFORE saving
        try:
            await client.get_chat(chat_id)
        except Exception as ge:
            await message.reply_text(
                f"❌ Chat ID xato yoki bot bu chatda emas: `{ge}`\n\n"
                "Botni avval arxiv guruhiga qo'shing, keyin qayta urinib ko'ring.",
                parse_mode=ParseMode.MARKDOWN
            )
            return
        
        await set_guard_archive_chat_id(chat_id)
        
        # Confirm directly inside the Archive Group
        try:
            await client.send_message(
                chat_id,
                "✅ VentoGuard Arxiv guruhi muvaffaqiyatli ulandi! Karantin fayllar shu yerga yo'naltiriladi."
            )
        except Exception as e:
            logger.warning(f"VentoGuard archive confirm msg failed ({chat_id}): {e}")
        
        await message.reply_text(
            f"✅ Arxiv chat ID `{chat_id}` sozlandi va tasdiqlandi!",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")]
            ]),
            parse_mode=ParseMode.MARKDOWN
        )
    except ValueError:
        await message.reply_text("❌ Noto'g'ri format! Chat ID raqam bo'lishi kerak (masalan: -1001234567890).")
    except Exception as e:
        logger.error(f"VentoGuard archive set error: {e}")
        await message.reply_text(f"❌ Xatolik: {str(e)}")


@Client.on_message(filters.command("setguardarchive") & filters.group)
async def setguardarchive_command(client: Client, message: Message):
    """Set guard archive chat from within the archive group."""
    if not is_admin(message.from_user.id):
        return
    
    chat_id = message.chat.id
    from plugins.ventoguard import set_guard_archive_chat_id
    
    await set_guard_archive_chat_id(chat_id)
    await message.reply_text(
        f"✅ Bu guruh VentoGuard arxivi sifatida sozlandi! (ID: {chat_id})\n\n"
        "✅ VentoGuard Arxiv guruhi muvaffaqiyatli ulandi! Karantin fayllar shu yerga yo'naltiriladi."
    )


# ===================== VentoMusic Admin Callbacks =====================

@Client.on_callback_query(filters.regex("^music_toggle$") & is_admin_callback_filter)
async def music_toggle_callback(client: Client, cq: CallbackQuery):
    """Toggle VentoMusic enabled status."""
    from plugins.ventomusic import get_music_enabled, set_music_enabled
    current = await get_music_enabled()
    new_val = not current
    await set_music_enabled(new_val)
    status = "🟢 YONIQ" if new_val else "🔴 O'CHIQ"
    await cq.answer(f"🎵 VentoMusic: {status}", show_alert=True)
    
    # Refresh admin panel
    lang = "uz"
    user = await get_known_user(cq.from_user.id)
    if user:
        lang = user.get("language", "uz")
    kb = await _build_admin_keyboard(cq.from_user.id, lang)
    await cq.message.edit_reply_markup(reply_markup=kb)


@Client.on_callback_query(filters.regex("^news_toggle$") & is_admin_callback_filter)
async def news_toggle_callback(client: Client, cq: CallbackQuery):
    """Toggle VentoNews enabled status."""
    from plugins.ventonews import get_news_enabled, set_news_enabled
    current = await get_news_enabled()
    new_val = not current
    await set_news_enabled(new_val)
    status = "🟢 YONIQ" if new_val else "🔴 O'CHIQ"
    await cq.answer(f"📰 VentoNews: {status}", show_alert=True)
    
    # Refresh admin panel
    lang = "uz"
    user = await get_known_user(cq.from_user.id)
    if user:
        lang = user.get("language", "uz")
    kb = await _build_admin_keyboard(cq.from_user.id, lang)
    await cq.message.edit_reply_markup(reply_markup=kb)


@Client.on_callback_query(filters.regex("^admin_news$") & is_admin_callback_filter)
async def admin_news_callback(client: Client, cq: CallbackQuery):
    """Open VentoNews management screen."""
    from plugins.ventonews import admin_news_menu
    await admin_news_menu(client, cq)


@Client.on_callback_query(filters.regex("^admin_tv$") & is_admin_callback_filter)
async def admin_tv_callback(client: Client, cq: CallbackQuery):
    """Open VentoTV management screen."""
    from plugins.ventotv import admin_tv_menu
    await admin_tv_menu(client, cq)

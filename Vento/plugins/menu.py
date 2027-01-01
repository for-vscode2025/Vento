from pyrogram import Client, filters, ContinuePropagation
from pyrogram.types import (
    Message, InlineKeyboardMarkup, InlineKeyboardButton,
    CallbackQuery, ReplyKeyboardMarkup, KeyboardButton, WebAppInfo,
    ChatMemberUpdated, ChatPrivileges
)
from database import get_user_subscription, is_free_user, register_known_user, get_unread_updates_count, get_update_notification_pref, get_known_user, upsert_bot_group, remove_bot_group
from locales import get_text
import os
import time
from config import SUPER_ADMIN_ID, SECOND_ADMIN_ID, SESSIONS_DIR, user_states, login_data, is_admin, MINI_APP_URL, OWNER_ID, VENTOGHOST_URL
from rate_limiter import check_rate_limit
from login_system import login_service, LoginState
import logging

logger = logging.getLogger(__name__)

PENDING_DIR = os.path.join(SESSIONS_DIR, "pending")

def _is_admin(uid: int) -> bool:
    return is_admin(uid)

def _has_session(uid: int) -> bool:
    try:
        from session_manager import has_active_sessions
        return has_active_sessions(uid)
    except Exception:
        return os.path.exists(os.path.join(SESSIONS_DIR, f"user_{uid}.session"))

async def _has_access(uid: int) -> bool:
    if _is_admin(uid):
        return True
    if await is_free_user(uid):
        return True
    sub_val = await get_user_subscription(uid)
    return (sub_val.get("days_left", 0) > 0) if isinstance(sub_val, dict) else ((sub_val or 0) > 0)

def _mini_app_url() -> str | None:
    """Dynamic MINI_APP_URL — only valid HTTPS URLs (never stale import-time value)."""
    try:
        import config
        url = (getattr(config, "MINI_APP_URL", "") or "").strip()
        return url if url.startswith("https://") else None
    except Exception:
        return None


def _cabinet_keyboard() -> InlineKeyboardMarkup | None:
    """Inline WebApp button — the ONLY reliable way Telegram passes initData
    (ReplyKeyboard web_app buttons do NOT receive initData)."""
    url = _mini_app_url()
    if not url:
        return None
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("👤 Shaxsiy kabinet", web_app=WebAppInfo(url=url))]
    ])


async def _send_menu_with_cabinet(message, text: str, kb) -> None:
    """Send greeting with inline 👤 Shaxsiy kabinet (web_app → initData works),
    then the ReplyKeyboardMarkup on a short functional follow-up.
    Telegram cannot attach ReplyKeyboardMarkup + InlineKeyboardMarkup to one message."""
    cab = _cabinet_keyboard()
    if cab:
        await message.reply_text(text, reply_markup=cab)
        await message.reply_text("📋 Menyuni tanlang:", reply_markup=kb)
    else:
        await message.reply_text(text, reply_markup=kb)


async def get_main_keyboard(uid: int) -> ReplyKeyboardMarkup:
    sess = _has_session(uid)
    acc  = await _has_access(uid)
    adm  = _is_admin(uid)

    try:
        from feature_flags import is_referral_enabled
        referral_on = await is_referral_enabled()
    except Exception:
        referral_on = True

    if sess and acc:
        sub_val = await get_user_subscription(uid)
        has_paid_sub = (sub_val.get("days_left", 0) > 0) if isinstance(sub_val, dict) else ((sub_val or 0) > 0)
        is_free = await is_free_user(uid)

        rows = [
            [KeyboardButton("🔍 Scraper"), KeyboardButton("🗂 Bazalar")],
            [KeyboardButton("📨 Mass DM"), KeyboardButton("🏷 Utag")],
            [KeyboardButton("💬 Chatlar"), KeyboardButton("🔍 Guruh qidirish")],
            [KeyboardButton("🎁 Konkurs"), KeyboardButton("📊 Darajamni ko'rish")],
            [KeyboardButton("🎉 Bayramlar"), KeyboardButton("🪙 VenCoin & Sovg'alar")],
        ]
        tools_row_a = [KeyboardButton("🌤 Ob-havo"), KeyboardButton("👻 Anti-Delete")]
        tools_row_b = [KeyboardButton("📊 Shaxsiy Hisobchi")]
        try:
            from database import get_calc_enabled
            if await get_calc_enabled():
                tools_row_b.append(KeyboardButton("🧮 Kalkulyator"))
        except Exception:
            pass
        tools_row_b.append(KeyboardButton("🛡 VentoGuard"))
        try:
            from plugins.ventomusic import get_music_enabled
            if await get_music_enabled():
                tools_row_b.append(KeyboardButton("🎵 VentoMusic"))
        except Exception:
            pass
        try:
            from plugins.ventonews import get_news_enabled
            if await get_news_enabled():
                tools_row_b.append(KeyboardButton("📰 Dunyo yangiliklari"))
        except Exception:
            pass
        # 📺 VentoTV — Mini App live TV route; always available (independent of RTMP stream status)
        tools_row_b.append(KeyboardButton("📺 VentoTV"))
        try:
            from plugins.alarm import is_alarm_ready
            from database import is_alarm_feature_enabled
            if await is_alarm_feature_enabled() or adm:
                if await is_alarm_ready():
                    tools_row_b.append(KeyboardButton("⏰ Budilnik"))
        except Exception:
            pass
        rows.append(tools_row_a)
        rows.append(tools_row_b)

        # Account / settings / subscription row
        if is_free and not has_paid_sub and not adm:
            rows.append([KeyboardButton("⭐️ Obuna sotib olish"), KeyboardButton("🔒 Maxfiylik va Sozlamalar")])
        else:
            rows.append([KeyboardButton("🔒 Maxfiylik va Sozlamalar")])
        acc_row_a = []
        if referral_on:
            acc_row_a.append(KeyboardButton("👥 Takliflar"))
        acc_row_a.append(KeyboardButton("👤 Mening Kabinetim"))
        acc_row_a.append(KeyboardButton("🤖 AI Yordamchi"))
        rows.append(acc_row_a)
        
        acc_row_b = [KeyboardButton("🤵 Avto-kotib"), KeyboardButton("🌐 Tarjimon")]
        rows.append(acc_row_b)

        # Admin / owner / contact rows
        if adm:
            try:
                from profile_scoring_settings import PROFILE_SCORING_BTN
                profile_scoring_available = True
            except ImportError:
                profile_scoring_available = False
            feat_row = [KeyboardButton("⚙️ Funksiyalar")]
            if profile_scoring_available:
                feat_row.append(KeyboardButton(PROFILE_SCORING_BTN))
            rows.append(feat_row)
            admin_row = [KeyboardButton("🛠 Admin Panel")]
            if uid == SUPER_ADMIN_ID:
                admin_row += [KeyboardButton("👑 Owner Panel"), KeyboardButton("📣 Yangiliklar")]
            else:
                admin_row.append(KeyboardButton("📣 Yangiliklar"))
            rows.append(admin_row)
        else:
            rows.append([KeyboardButton("📞 Bog'lanish"), KeyboardButton("📣 Yangiliklar")])
    elif sess:
        sub_row = [KeyboardButton("⭐️ Obuna sotib olish")]
        if referral_on:
            sub_row.append(KeyboardButton("👥 Takliflar"))
        rows.append(sub_row)
        
        acc_row_a = [KeyboardButton("👤 Akkaunt"), KeyboardButton("📣 Yangiliklar")]
        try:
            from plugins.alarm import is_alarm_ready
            from database import is_alarm_feature_enabled
            if (await is_alarm_feature_enabled() or adm) and await is_alarm_ready():
                acc_row_a.append(KeyboardButton("⏰ Budilnik"))
            else:
                acc_row_a.append(KeyboardButton("🤖 AI Yordamchi"))
        except Exception:
            acc_row_a.append(KeyboardButton("🤖 AI Yordamchi"))
        rows.append(acc_row_a)
        
        acc_row_b = [KeyboardButton("🤵 Avto-kotib"), KeyboardButton("🌐 Tarjimon")]
        rows.append(acc_row_b)
    else:
        first_row = [KeyboardButton("📱 Akkaunt ulash"), KeyboardButton("⭐️ Obuna haqida")]
        if referral_on:
            first_row.append(KeyboardButton("👥 Takliflar"))
        rows = [first_row]
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)

async def get_minimal_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup([[KeyboardButton("🔙 Bosh menyu")]], resize_keyboard=True)

_MENU_TEXTS = {
    "🔍 Scraper", "🗂 Bazalar", "📨 Mass DM", "🏷 Utag",
    "⭐️ Obuna", "⭐️ Obuna sotib olish", "⭐️ Obuna haqida",
    "👤 Akkaunt", "👻 Mening Kabinetim", "👻 VentoGhost", "🛠 Admin Panel", "📱 Akkaunt ulash", "🔙 Bosh menyu",
    "📣 Yangiliklar", "📞 Bog'lanish", "💬 Chatlar", "🌐 Til",
    "⚙️ Funksiyalar", "👥 Takliflar", "🎁 Konkurs", "📊 Darajamni ko'rish",
    "👑 Owner Panel", "🔍 Guruh qidirish", "🎉 Bayramlar", "🪙 VenCoin & Sovg'alar",
    "🔒 Maxfiylik va Sozlamalar", "⏰ Budilnik", "🌤 Ob-havo", "🤖 AI Yordamchi",
    "🤵 Avto-kotib", "🌐 Tarjimon", "👻 Anti-Delete", "📊 Shaxsiy Hisobchi",
    "🧮 Kalkulyator", "🛡 VentoGuard", "🎵 VentoMusic", "📰 Dunyo yangiliklari",
    "📺 VentoTV",
}



@Client.on_message(filters.private & filters.text, group=-10)
async def state_cleaner(client: Client, message: Message):
    txt = (message.text or "").strip()
    uid = message.from_user.id
    current_state = user_states.get(uid)
    logger.info(f"[STATE_CLEANER] User {uid}, text={txt[:30]}, state={current_state}")
    
    if txt.startswith("/") or txt in _MENU_TEXTS:
        logger.info(f"[STATE_CLEANER] Command/menu detected, cleaning state and propagating")
        # /bye is handled by ai_support_chat — keep the state intact for it
        if txt.lower().startswith("/bye"):
            raise ContinuePropagation
        user_states.pop(uid, None)
        try:
            from login_system import login_service
            await login_service.state_manager.cleanup_session(uid)
            login_service.session_manager.cleanup_pending(uid)
        except Exception:
            pass
        raise ContinuePropagation
    
    if current_state in ["waiting_for_phone", "waiting_for_code", "waiting_for_password", "waiting_for_admin_approval"]:
        raise ContinuePropagation
    if current_state in ["waiting_contact_subject", "waiting_contact_message", "chat_viewing_chats", "chat_viewing_messages", "chat_sending_message", "chat_searching_user", "group_search_state", "sec_waiting_msg"]:
        raise ContinuePropagation
    if current_state and current_state.startswith("waiting_for_timer_"):
        raise ContinuePropagation
    if current_state and current_state.startswith("tr_mode:"):
        raise ContinuePropagation
    # Preserve all paybot_* states for admin input handlers
    if current_state and current_state.startswith("paybot_"):
        raise ContinuePropagation
    # Preserve force-join input states (admin_fj_add_channel, admin_fj_add_name|)
    if current_state and (current_state == "admin_fj_add_channel" or current_state.startswith("admin_fj_add_name|")):
        raise ContinuePropagation
    raise ContinuePropagation

@Client.on_message(filters.command("start") & filters.private, group=-20)
async def start_handler(client: Client, message: Message):
    logger.info(f"[START_TRACE] Handler entered, text={message.text}")
    
    # Handle giveaway payloads first
    parts = (message.text or "").split()
    if len(parts) >= 2:
        payload = parts[1]
        if payload == "giveaway":
            from plugins.giveaway import giveaway_private_cmd
            await giveaway_private_cmd(client, message)
            return
        if payload == "me":
            from plugins.me import send_me_card
            await send_me_card(client, message)
            return
        if payload.startswith("vt_"):
            from plugins.giveaway import _process_vote
            try:
                _, _cid, _seq = payload.split("_", 2)
                await _process_vote(client, message, _cid, int(_seq))
            except (ValueError, IndexError):
                await message.reply_text("❌ Havola noto'g'ri.")
            return
        if payload.startswith("drop_"):
            from services import ventodrop_service as _vd
            _code = payload[5:].strip()
            _meta = await _vd.get_drop_meta(_code)
            if _meta is None:
                await message.reply_text("❌ VentoDrop topilmadi yoki muddati o'tgan.")
                return
            await message.reply_text(
                f"🔐 <b>VentoDrop #{_code}</b> topildi!\n\n"
                f"📁 Tur: {_meta.get('media_type')}\n"
                f"📏 Hajmi: {_meta.get('file_size') or '—'} bayt\n\n"
                "PIN-kodni yuboring: <code>/drop " + _code + " &lt;PIN&gt;</code>",
                parse_mode="HTML",
            )
            return
    
    logger.info("[START_TRACE] STEP1: Handler entered")
    logger.info(f"[DIAGNOSTIC] /start received from user {message.from_user.id if message.from_user else 'unknown'}")

    uid = getattr(message.from_user, "id", None)
    if uid is None:
        return

    # 3-day VenCoin airdrop auto-offer (non-fatal)
    try:
        from plugins.holidays import maybe_offer_holiday_drop
        await maybe_offer_holiday_drop(client, message, uid)
    except Exception as e:
        logger.warning(f"Holiday drop offer failed for {uid}: {e}")

    try:
        # /start = fresh start: clear ALL non-critical input/chat states
        # (ai_support_chat, weather, promo/quest, admin flows...).
        # Security/billing locks live in DB (penalties, force_join) — untouched.
        user_states.pop(uid, None)
        name = message.from_user.first_name
        logger.info(f"[START_TRACE] STEP2: Got uid={uid}, name={name}")

        try:
            login_service.session_manager.clear_add_slot(uid)
        except Exception:
            pass

        try:
            from feature_flags import is_referral_enabled
            referral_on = await is_referral_enabled()
        except Exception:
            referral_on = True
        try:
            if referral_on:
                parts = (message.text or "").split()
                if len(parts) > 1 and parts[1].startswith("ref_") and parts[1][4:].isdigit():
                    ref_id = int(parts[1][4:])
                    if ref_id and ref_id != uid:
                        from database import set_user_referrer, apply_referral_bonus, add_vencoin, REFERRAL_BONUS_REGISTRATION_DAYS
                        if await set_user_referrer(uid, ref_id):
                            # Stage-1 VenCoin reward (+3) — only on first-ever referral record
                            try:
                                await add_vencoin(ref_id, 3)
                            except Exception as e:
                                logger.warning(f"referral VC stage1 failed for {ref_id}: {e}")
                            if await apply_referral_bonus(ref_id, REFERRAL_BONUS_REGISTRATION_DAYS):
                                try:
                                    await client.send_message(
                                        ref_id,
                                        f"🎉 **Yangi taklif!**\n\n"
                                        f"{message.from_user.mention} sizning havolangiz orqali botga qo'shildi.\n"
                                        f"🎁 Sizga +{REFERRAL_BONUS_REGISTRATION_DAYS} kun obuna va **+3 VenCoin** berildi!",
                                    )
                                except Exception:
                                    pass
        except Exception as e:
            logger.warning(f"Referral capture failed for {uid}: {e}")

        try:
            from plugins.force_join import enforce_force_join
            _fj_ok = await enforce_force_join(client, message)
            logger.info(f"[START_TRACE] STEP2b result: force_join_ok={_fj_ok}")
            if not _fj_ok:
                logger.info("[START_TRACE] STEP2b: Force join gate blocked, returning")
                return
        except Exception as e:
            logger.warning(f"Force join gate failed for {uid}: {e}. Proceeding without it.")

        from database_adapter import LoginDatabaseAdapter
        from login_system import LoginState
        logger.info("[START_TRACE] STEP3: Imports done")
        
        logger.info("[START_TRACE] STEP4: About to call get_user_active_status")
        is_db_active = await LoginDatabaseAdapter.get_user_active_status(uid)
        logger.info(f"[START_TRACE] STEP5: get_user_active_status returned={is_db_active}")
        
        if not is_db_active:
            logger.info("[START_TRACE] STEP6: User not authenticated, showing login screen")
            from database import users_row_exists
            from config import is_admin, is_owner
            
            # Get user's language preference
            user = await get_known_user(uid)
            lang = user.get("language", "uz") if user else "uz"
            logger.info(f"[START_TRACE] STEP6a: User language={lang}")
            
            # Check if user is admin/owner before showing pending approval
            if is_admin(uid) or is_owner(uid):
                logger.info("[START_TRACE] STEP6a: User is admin/owner, granting access despite no DB record")
                kb = await get_main_keyboard(uid)
                welcome_text = get_text("start_admin", lang).format(name=name)
                await _send_menu_with_cabinet(message, welcome_text, kb)
                return
            
            if _has_session(uid) and not await users_row_exists(uid):
                logger.info("[START_TRACE] STEP6a: Pending approval, showing waiting message")
                user_states.pop(uid, None)
                from login_system import LoginConstants
                _cab = _cabinet_keyboard()
                kb_inline = InlineKeyboardMarkup([
                    [InlineKeyboardButton(LoginConstants.BUTTON_CHECK_APPROVAL, callback_data="check_login_approval")]
                ] + (_cab.keyboard if _cab else []))
                pending_text = get_text("start_pending", lang).format(name=name)
                await message.reply_text(pending_text, reply_markup=kb_inline)
                kb = await get_main_keyboard(uid)
                await message.reply_text(get_text("back", lang), reply_markup=kb)
                return
            user_states.pop(uid, None)
            
            old_data = login_data.pop(uid, None)
            logger.info(f"[START_TRACE] STEP7: old_data={old_data is not None}")
            if old_data and old_data.get("client"):
                try:
                    await old_data["client"].disconnect()
                    logger.info("[START_TRACE] STEP8: Disconnected old client")
                except:
                    pass

            for ext in (".session", ".session-journal"):
                p = os.path.join(PENDING_DIR, f"user_{uid}{ext}")
                try:
                    if os.path.exists(p):
                        os.remove(p)
                        logger.info(f"[START_TRACE] STEP9: Removed {p}")
                except:
                    pass

            user_states[uid] = "waiting_for_phone"
            login_data[uid]  = {}
            logger.info("[START_TRACE] STEP10: States set")
            
            from login_system import login_service
            logger.info("[START_TRACE] STEP11: About to call login_service.start_login")
            await login_service.start_login(uid)
            logger.info("[START_TRACE] STEP12: login_service.start_login done")
            
            logger.info("[START_TRACE] STEP13: About to send login message")
            login_text = get_text("login_welcome", lang).format(name=name)
            cancel_text = get_text("cancel", lang)
            await message.reply_text(
                login_text,
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton(cancel_text, callback_data="cancel_login")]
                ])
            )
            logger.info("[START_TRACE] STEP14: Login message sent, returning")
            return
        
        user_states.pop(uid, None)
        logger.info("[START_TRACE] STEP15: User authenticated, cleared states")

        logger.info("[START_TRACE] STEP16: About to call check_rate_limit")
        allowed, remaining = check_rate_limit(uid, "start")
        logger.info(f"[START_TRACE] STEP17: check_rate_limit returned allowed={allowed}")
        if not allowed:
            await message.reply_text("⏳ Iltimos, biroz kutib turing. /start command tez-tez ishlatilmoqda.")
            return

        logger.info("[START_TRACE] STEP18: About to call register_known_user")
        await register_known_user(uid, message.from_user.username, name)
        logger.info("[START_TRACE] STEP19: register_known_user done")

        # Try to grant one-time free trial
        try:
            from database import try_grant_one_time_trial
            trial_days = await try_grant_one_time_trial(uid)
            if trial_days > 0:
                trial_msg = f"🎉 Xush kelibsiz! Sizga {trial_days} kunlik bepul sinov muddati (Free Trial) avtomatik faollashtirildi — barcha funksiyalardan to'liq foydalanib ko'ring!"
                await message.reply_text(trial_msg)
        except Exception as e:
            logger.warning(f"Free trial grant failed for {uid}: {e}")

        logger.info("[START_TRACE] STEP20: About to check _has_session")
        has_session = _has_session(uid)
        logger.info(f"[START_TRACE] STEP21: _has_session returned={has_session}")
        if not has_session:
            logger.info("[START_TRACE] STEP22: No session file, cleaning up")
            old_data = login_data.pop(uid, None)
            if old_data and old_data.get("client"):
                try:
                    await old_data["client"].disconnect()
                except:
                    pass

            for ext in (".session", ".session-journal"):
                p = os.path.join(PENDING_DIR, f"user_{uid}{ext}")
                try:
                    if os.path.exists(p):
                        os.remove(p)
                except:
                    pass

            user_states[uid] = "waiting_for_phone"
            login_data[uid]  = {}
            
            # Get user's language preference
            user = await get_known_user(uid)
            lang = user.get("language", "uz") if user else "uz"
            logger.info(f"[START_TRACE] STEP22a: User language={lang}")
            
            from login_system import login_service, LoginState
            logger.info("[START_TRACE] STEP23: About to call login_service.start_login (second time)")
            await login_service.start_login(uid)
            logger.info("[START_TRACE] STEP24: login_service.start_login done")
            logger.info("[START_TRACE] STEP25: About to send re-login message")
            login_text = get_text("login_welcome", lang).format(name=name)
            cancel_text = get_text("cancel", lang)
            await message.reply_text(
                login_text,
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton(cancel_text, callback_data="cancel_login")]
                ])
            )
            logger.info("[START_TRACE] STEP26: Re-login message sent, returning")
            return

        logger.info("[START_TRACE] STEP27: About to call _has_access")
        # Check admin/owner status first with refreshed ADMIN_IDS
        from config import is_admin, is_owner
        is_user_admin = is_admin(uid)
        is_user_owner = is_owner(uid)
        
        # Get user's language preference
        user = await get_known_user(uid)
        lang = user.get("language", "uz") if user else "uz"
        logger.info(f"[START_TRACE] STEP27a: User language={lang}")
        
        # If user is admin or owner, grant access (skip the "not verified" message)
        if is_user_admin or is_user_owner:
            logger.info("[START_TRACE] STEP28: User %s is admin/owner, granting access", uid)
            kb = await get_main_keyboard(uid)
            welcome_text = get_text("start_admin", lang).format(name=name)
            await _send_menu_with_cabinet(message, welcome_text, kb)
            return
        else:
            logger.info("[START_TRACE] STEP28: User doesn't have access")
            kb = await get_main_keyboard(uid)
            pending_text = get_text("start_pending", lang).format(name=name)
            await _send_menu_with_cabinet(message, pending_text, kb)
            try:
                from plugins.payment import send_plans_offer
                await send_plans_offer(client, message.chat.id)
            except Exception:
                pass
            return

        logger.info("[START_TRACE] STEP29: About to call get_main_keyboard")
        kb = await get_main_keyboard(uid)
        logger.info("[START_TRACE] STEP30: get_main_keyboard done")
        logger.info("[START_TRACE] STEP31: About to send final welcome message")
        welcome_text = get_text("start", lang).format(name=name)
        await _send_menu_with_cabinet(message, welcome_text, kb)
        logger.info("[START_TRACE] STEP32: Final message sent, handler complete")
    except Exception as e:
        logger.error(f"[START_HANDLER_ROOT_CAUSE] Exception in /start handler | uid={uid}")
        logger.exception(f"[START_HANDLER_ROOT_CAUSE] Full traceback:")
        try:
            await message.reply_text(
                "❌ /start bajarishda xatolik yuz berdi. "
                "Iltimos, qaytadan urinib ko'ring yoki administrator bilan bog'laning."
            )
        except Exception:
            pass


async def _check_updates_notification(uid: int) -> str:
    try:
        if not _has_session(uid):
            return ""
        
        notif_disabled = await get_update_notification_pref(uid)
        if notif_disabled:
            return ""
        
        unread = await get_unread_updates_count(uid)
        if unread > 0:
            return (
                f"\n\n📣 **{unread} ta o'qilmagan yangilanish** bor!\n"
                f"Yangiliklarni ko'rish uchun \"📣 Yangiliklar\" tugmasini bosing."
            )
    except Exception:
        pass
    return ""


@Client.on_callback_query(filters.regex("^analytics_today$"))
async def analytics_today_callback(client: Client, cq: CallbackQuery):
    """Show today's analytics."""
    uid = cq.from_user.id
    from plugins.chat_analytics import get_today_stats
    today = get_today_stats(uid)

    text = (
        "📅 **Bugungi statistika**\n\n"
        f"👥 Shaxsiy chatlar: `{today['private_peers']}`\n"
        f"👥 Guruhlar: `{today['group_peers']}`\n"
        f"📤 Yuborilgan: `{today['sent']}`\n"
        f"📥 Qabul qilingan: `{today['recv']}`\n"
        f"📊 Jami: `{today['total']}`"
    )

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔙 Orqaga", callback_data="analytics_back")],
    ])
    await cq.message.edit_text(text, reply_markup=keyboard)
    await cq.answer()


@Client.on_callback_query(filters.regex("^analytics_weekly$"))
async def analytics_weekly_callback(client: Client, cq: CallbackQuery):
    """Show weekly analytics."""
    uid = cq.from_user.id
    from plugins.chat_analytics import get_weekly_stats
    weekly = get_weekly_stats(uid, 7)

    text = f"📆 **Haftalik statistika (7 kun)**\n\n📊 Jami: `{weekly['total']}` xabar\n📤 Yuborilgan: `{weekly['sent']}` | 📥 Qabul: `{weekly['recv']}`\n\n"

    if weekly["top_private"]:
        text += "**Top shaxsiy chatlar:**\n"
        for i, p in enumerate(weekly["top_private"], 1):
            name = p.get("peer_title") or p.get("peer_username") or f"ID:{p['peer_id']}"
            text += f"  {i}. {name} — `{p['total']}`\n"
        text += "\n"

    if weekly["top_groups"]:
        text += "**Top guruhlar:**\n"
        for i, g in enumerate(weekly["top_groups"], 1):
            name = g.get("peer_title") or g.get("peer_username") or f"ID:{g['peer_id']}"
            text += f"  {i}. {name} — `{g['total']}`\n"

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔙 Orqaga", callback_data="analytics_back")],
    ])
    await cq.message.edit_text(text, reply_markup=keyboard)
    await cq.answer()


@Client.on_callback_query(filters.regex("^analytics_alltime$"))
async def analytics_alltime_callback(client: Client, cq: CallbackQuery):
    """Show all-time analytics."""
    uid = cq.from_user.id
    from plugins.chat_analytics import get_alltime_stats
    alltime = get_alltime_stats(uid)

    text = (
        f"🏆 **Umumiy statistika**\n\n"
        f"📊 Jami: `{alltime['total']}` xabar\n"
        f"📤 Yuborilgan: `{alltime['sent']}` | 📥 Qabul: `{alltime['recv']}`\n"
        f"👥 Unikal chatlar: `{alltime['unique_peers']}`\n"
        f"📅 Boshlanish: `{alltime['first_date'] or '—'}`\n\n"
    )

    if alltime["top_private"]:
        text += "**Top shaxsiy chatlar:**\n"
        for i, p in enumerate(alltime["top_private"], 1):
            name = p.get("peer_title") or p.get("peer_username") or f"ID:{p['peer_id']}"
            text += f"  {i}. {name} — `{p['total']}`\n"
        text += "\n"

    if alltime["top_groups"]:
        text += "**Top guruhlar:**\n"
        for i, g in enumerate(alltime["top_groups"], 1):
            name = g.get("peer_title") or g.get("peer_username") or f"ID:{g['peer_id']}"
            text += f"  {i}. {name} — `{g['total']}`\n"

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔙 Orqaga", callback_data="analytics_back")],
    ])
    await cq.message.edit_text(text, reply_markup=keyboard)
    await cq.answer()


@Client.on_callback_query(filters.regex("^analytics_daily_toggle$"))
async def analytics_daily_toggle_callback(client: Client, cq: CallbackQuery):
    """Toggle daily report."""
    uid = cq.from_user.id
    from plugins.chat_analytics import is_daily_report_enabled, set_daily_report_enabled
    current = is_daily_report_enabled(uid)
    set_daily_report_enabled(uid, not current)
    new_status = "🟢 Yoniq" if not current else "🔴 O'chiq"
    await cq.answer(f"Kunlik hisobot: {new_status}", show_alert=True)
    # Refresh the menu
    await analytics_back_callback(client, cq)


@Client.on_callback_query(filters.regex("^analytics_dialogs$"))
async def analytics_dialogs_callback(client: Client, cq: CallbackQuery):
    """Show groups & channels ownership audit."""
    uid = cq.from_user.id
    from plugins.chat_analytics import scan_user_dialogs

    # Show loading message
    await cq.message.edit_text("⏳ Dialoglar skan qilinmoqda...", reply_markup=None)
    await cq.answer()

    # Scan dialogs
    audit = await scan_user_dialogs(uid)

    if audit.get("error"):
        text = f"❌ Xatolik: {audit['error']}"
    else:
        groups = audit["groups"]
        channels = audit["channels"]
        private_count = audit["private_count"]
        bot_count = audit["bot_count"]
        scan_date = audit.get("scan_date", "—")

        text = (
            "🗂 **Guruh & Kanallar Auditi**\n\n"
            f"📅 Oxirgi skan: `{scan_date}`\n\n"
            "**👥 Guruhlar:**\n"
            f"  • Jami: `{groups['total']}`\n"
            f"  • 👑 Owner: `{groups['owner']}`\n"
            f"  • 👮‍♂️ Admin: `{groups['admin']}`\n"
            f"  • 👤 A'zo: `{groups['member']}`\n\n"
            "**📢 Kanallar:**\n"
            f"  • Jami: `{channels['total']}`\n"
            f"  • 👑 Owner: `{channels['owner']}`\n"
            f"  • 👮‍♂️ Admin: `{channels['admin']}`\n"
            f"  • 👤 A'zo: `{channels['member']}`\n\n"
            f"💬 Lichkalar: `{private_count}`\n"
            f"🤖 Botlar: `{bot_count}`\n"
        )

        # Add owner/admin lists
        if groups["owner_admin_list"]:
            text += "\n**👑/👮‍♂️ Guruhlar (Owner/Admin):**\n"
            for item in groups["owner_admin_list"][:10]:  # Limit to 10
                role_icon = "👑" if item["role"] == "owner" else "👮‍♂️"
                name = item["title"]
                if item["username"]:
                    name += f" (@{item['username']})"
                text += f"  {role_icon} {name}\n"
            if len(groups["owner_admin_list"]) > 10:
                text += f"  ... va yana {len(groups['owner_admin_list']) - 10} ta\n"

        if channels["owner_admin_list"]:
            text += "\n**👑/👮‍♂️ Kanallar (Owner/Admin):**\n"
            for item in channels["owner_admin_list"][:10]:  # Limit to 10
                role_icon = "👑" if item["role"] == "owner" else "👮‍♂️"
                name = item["title"]
                if item["username"]:
                    name += f" (@{item['username']})"
                text += f"  {role_icon} {name}\n"
            if len(channels["owner_admin_list"]) > 10:
                text += f"  ... va yana {len(channels['owner_admin_list']) - 10} ta\n"

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔄 Yangilash", callback_data="analytics_dialogs_refresh")],
        [InlineKeyboardButton("🔙 Orqaga", callback_data="analytics_back")],
    ])
    await cq.message.edit_text(text, reply_markup=keyboard)
    await cq.answer()


@Client.on_callback_query(filters.regex("^analytics_dialogs_refresh$"))
async def analytics_dialogs_refresh_callback(client: Client, cq: CallbackQuery):
    """Force refresh dialog audit."""
    uid = cq.from_user.id
    from plugins.chat_analytics import scan_user_dialogs, save_dialog_audit_cache

    # Clear cache to force fresh scan
    conn = None
    try:
        from plugins.chat_analytics import _get_db
        conn = _get_db()
        conn.execute("DELETE FROM dialog_audit WHERE owner_user_id = ?", (uid,))
        conn.commit()
    except Exception:
        pass
    finally:
        if conn:
            conn.close()

    # Re-run the main handler
    await analytics_dialogs_callback(client, cq)


@Client.on_callback_query(filters.regex("^analytics_back$"))
async def analytics_back_callback(client: Client, cq: CallbackQuery):
    """Back to analytics main menu."""
    uid = cq.from_user.id
    from plugins.chat_analytics import get_today_stats, get_weekly_stats, get_alltime_stats, is_daily_report_enabled
    today = get_today_stats(uid)
    weekly = get_weekly_stats(uid, 7)
    alltime = get_alltime_stats(uid)
    daily_enabled = is_daily_report_enabled(uid)

    daily_status = "🟢 Yoniq" if daily_enabled else "🔴 O'chiq"
    text = (
        "📊 **Shaxsiy Hisobchi**\n\n"
        f"📅 **Bugun:** {today['total']} ta xabar\n"
        f"  • Shaxsiy: {today['private_peers']} ta\n"
        f"  • Guruhlar: {today['group_peers']} ta\n"
        f"  • Yuborilgan: {today['sent']} | Qabul: {today['recv']}\n\n"
        f"📆 **Haftalik:** {weekly['total']} ta xabar\n"
        f"🏆 **Umumiy:** {alltime['total']} ta xabar\n"
        f"  • {alltime['unique_peers']} ta unikal chat\n"
        f"  • {alltime['first_date'] or '—'} dan beri\n\n"
        f"🌙 **Kunlik hisobot:** {daily_status}"
    )

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("📅 Bugun", callback_data="analytics_today")],
        [InlineKeyboardButton("📆 Haftalik", callback_data="analytics_weekly")],
        [InlineKeyboardButton("🏆 Umumiy", callback_data="analytics_alltime")],
        [InlineKeyboardButton("🗂 Guruh & Kanallar", callback_data="analytics_dialogs")],
        [InlineKeyboardButton("🌙 Kunlik hisobot: " + ("🟢 Yoniq" if daily_enabled else "🔴 O'chiq"), callback_data="analytics_daily_toggle")],
        [InlineKeyboardButton("🔙 Bosh menyu", callback_data="menu_main")],
    ])
    await cq.message.edit_text(text, reply_markup=keyboard)
    await cq.answer()


@Client.on_callback_query(filters.regex("^menu_main$"))
async def menu_main_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    user_states.pop(uid, None)
    kb = await get_main_keyboard(uid)
    
    notif_text = await _check_updates_notification(uid)
    main_text = "🏠 **Bosh menyu**" + notif_text
    
    try:
        await cq.message.delete()
    except:
        pass
    await _send_menu_with_cabinet(cq.message, main_text, kb)
    await cq.answer()


@Client.on_callback_query(filters.regex("^check_menu_approval$"))
async def check_approval_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    
    if user_states.get(uid) == "waiting_for_admin_approval":
        await cq.answer("⏳ Hali tasdiqlanmagan. Kuting...", show_alert=True)
        return
        
    if await _has_access(uid):
        kb = await get_main_keyboard(uid)
        try:
            await cq.message.delete()
        except:
            pass
        await cq.message.reply_text(
            "✅ Tasdiqlandi! **Vento Bot**ga xush kelibsiz 🎉",
            reply_markup=kb
        )
        await cq.answer("Tasdiqlandi!", show_alert=True)
    else:
        await cq.answer("⏳ Hali tasdiqlanmagan. Kuting...", show_alert=True)


async def _accountant_view(uid: int):
    from plugins.chat_analytics import get_today_stats, get_weekly_stats, get_alltime_stats, is_daily_report_enabled
    today = get_today_stats(uid)
    weekly = get_weekly_stats(uid, 7)
    alltime = get_alltime_stats(uid)
    daily_enabled = is_daily_report_enabled(uid)

    daily_status = "🟢 Yoniq" if daily_enabled else "🔴 O'chiq"
    text = (
        "📊 **Shaxsiy Hisobchi**\n\n"
        f"📅 **Bugun:** {today['total']} ta xabar\n"
        f"  • Shaxsiy: {today['private_peers']} ta\n"
        f"  • Guruhlar: {today['group_peers']} ta\n"
        f"  • Yuborilgan: {today['sent']} | Qabul: {today['recv']}\n\n"
        f"📆 **Haftalik:** {weekly['total']} ta xabar\n"
        f"🏆 **Umumiy:** {alltime['total']} ta xabar\n"
        f"  • {alltime['unique_peers']} ta unikal chat\n"
        f"  • {alltime['first_date'] or '—'} dan beri\n\n"
        f"🌙 **Kunlik hisobot:** {daily_status}"
    )

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("📅 Bugun", callback_data="analytics_today")],
        [InlineKeyboardButton("📆 Haftalik", callback_data="analytics_weekly")],
        [InlineKeyboardButton("🏆 Umumiy", callback_data="analytics_alltime")],
        [InlineKeyboardButton("🗂 Guruh & Kanallar", callback_data="analytics_dialogs")],
        [InlineKeyboardButton("🌙 Kunlik hisobot: " + ("🟢 Yoniq" if daily_enabled else "🔴 O'chiq"), callback_data="analytics_daily_toggle")],
        [InlineKeyboardButton("🔙 Bosh menyu", callback_data="menu_main")],
    ])
    return text, keyboard


@Client.on_message(filters.private & filters.text & ~filters.command(["start"]), group=1)
async def menu_button_handler(client: Client, message: Message):
    try:
        uid  = message.from_user.id
        txt  = message.text.strip()
        
        state = user_states.get(uid)
        if state in ["waiting_for_phone", "waiting_for_code", "waiting_for_password", 
                     "waiting_for_scrape_target", "waiting_msg_count", "group_search_state",
                     "waiting_contact_subject", "waiting_contact_message", "sec_waiting_msg"]:
            raise ContinuePropagation
        
        if isinstance(state, str) and state.startswith("acc_rename_inp|"):
            try:
                slot = int(state.split("|", 1)[1])
            except (ValueError, IndexError):
                user_states.pop(uid, None)
                raise ContinuePropagation
            user_states.pop(uid, None)
            name = (message.text or "").strip()
            from session_manager import update_account_name
            if not name:
                await message.reply_text("❌ Nom bo'sh bo'lishi mumkin emas. Qaytadan urinib ko'ring.")
                return
            if len(name) > 32:
                await message.reply_text("❌ Nom juda uzun (maks. 32 belgi). Qaytadan yuboring.")
                return
            if update_account_name(uid, slot, name):
                await message.reply_text(f"✅ Akkount nomi o'zgartirildi: **{name}**\n\n(bu nom faqat bot ichida ko'rinadi, real Telegram ismi o'zgarmaydi)")
            else:
                await message.reply_text("❌ Akkount topilmadi.")
            return
        
        sess = _has_session(uid)
        acc  = await _has_access(uid)
        adm  = _is_admin(uid)

        if txt == "📱 Akkaunt ulash":
            if sess:
                await message.reply_text("✅ Akkaunt allaqachon ulangan.")
                return
            user_states[uid] = "waiting_for_phone"
            login_data[uid]  = {}
            try:
                from login_system import login_service
                await login_service.start_login(uid)
            except Exception:
                pass
            await message.reply_text(
                "📱 Telegram raqamingizni xalqaro formatda yuboring:\nMasalan: `+998901234567`, `+79001234567`, `+14155552671`, `+905001234567`",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("❌ Bekor qilish", callback_data="cancel_login")]
                ])
            )
            return

        if txt == "🌐 Til":
            if not adm:
                await message.reply_text("⛔️ Bu bo'lim vaqtincha yopiq.")
                return
            from plugins.language import language_command
            await language_command(client, message)
            return

        if txt == "👥 Takliflar":
            from plugins.referral import handle_referral_menu
            await handle_referral_menu(client, message)
            return

        if txt == "👤 Akkaunt":
            if not sess:
                await message.reply_text("Avval akkauntingizni ulang.")
                return
            from session_manager import get_accounts, get_active_slot, MAX_SESSIONS_PER_USER, ensure_accounts_metadata
            try:
                bot_tg_id = getattr(getattr(client, "me", None), "id", None)
                await ensure_accounts_metadata(uid, bot_tg_id=bot_tg_id)
            except Exception:
                pass
            accounts = get_accounts(uid)
            active_slot = get_active_slot(uid)
            active_name = next((a["name"] for a in accounts if a["slot"] == active_slot),
                               accounts[0]["name"] if accounts else "Nomsiz")

            acc_lines = ", ".join(f"{a['slot']}: {a['name']}" for a in accounts) or "—"

            # Plan + NoAds status
            plan_line = ""
            noads_line = ""
            try:
                from database import get_user_plan_tier, get_user_subscription, get_noads_status, SUBSCRIPTION_PLANS
                tier = await get_user_plan_tier(uid)
                if tier and tier != "none":
                    plan = SUBSCRIPTION_PLANS.get(tier, {})
                    plan_name = plan.get("name", tier.title())
                    exp = await get_user_subscription(uid)
                    if exp and int(exp) > int(time.time()):
                        days_left = (int(exp) - int(time.time())) // 86400
                        plan_line = f"⭐️ Tarif: **{plan_name}** ({days_left} kun qoldi)\n"
                    else:
                        plan_line = f"⭐️ Tarif: **{plan_name}** (muddati tugagan)\n"
                else:
                    plan_line = "⭐️ Tarif: yo'q\n"

                noads = await get_noads_status(uid)
                if noads.get("active"):
                    noads_line = f"🚫 NoAds: **Faol** ({noads.get('remaining_days', 0)} kun qoldi)\n"
                elif noads.get("paused"):
                    noads_line = f"🚫 NoAds: **Pauza** ({noads.get('remaining_days', 0)} kun qoldi)\n"
                elif noads.get("remaining_seconds", 0) > 0:
                    noads_line = f"� NoAds: **Pauza** ({noads.get('remaining_days', 0)} kun qoldi)\n"
                else:
                    noads_line = "🚫 NoAds: yo'q\n"
            except Exception:
                pass

            text = (
                "�👤 **Akkaunt sozlamalari**\n\n"
                f"🟢 Faol akkaunt: **{active_name}**\n"
                f"👥 Ulangan akkauntlar: **{len(accounts)}/{MAX_SESSIONS_PER_USER}**\n"
                f"📋 {acc_lines}\n\n"
                f"{plan_line}{noads_line}"
            )
            buttons = []
            _murl = _mini_app_url()
            if _murl:
                buttons.append([InlineKeyboardButton("📱 Mini App-ni ochish", web_app=WebAppInfo(url=_murl))])
            buttons.append([InlineKeyboardButton("⚙️ Action Sozlamalari", callback_data="action_status_menu_account")])
            if len(accounts) < MAX_SESSIONS_PER_USER:
                buttons.append([InlineKeyboardButton("➕ Akkount qo'shish", callback_data="acc_add")])
            if len(accounts) >= 2:
                buttons.append([InlineKeyboardButton("👥 Akkauntni almashtirish", callback_data="acc_list")])
                buttons.append([InlineKeyboardButton("✏️ Akkount nomlash", callback_data="acc_rename")])
                buttons.append([InlineKeyboardButton("🗑 Akkount o'chirish", callback_data="acc_remove")])
            buttons.append([InlineKeyboardButton("🚪 Akkauntni uzish (Logout)", callback_data="logout")])
            buttons.append([InlineKeyboardButton("🔙 Bosh menyu", callback_data="menu_main")])
            await message.reply_text(text, reply_markup=InlineKeyboardMarkup(buttons))
            return

        if txt in {"🔍 Scraper", "🗂 Bazalar", "📨 Mass DM", "🏷 Utag"}:
            if not sess:
                await message.reply_text(
                    "❌ Avval akkauntingizni ulashingiz kerak.",
                    reply_markup=InlineKeyboardMarkup([
                        [InlineKeyboardButton("📱 Akkaunt ulash", callback_data="do_link_account")]
                    ])
                )
                return
            if not acc:
                await message.reply_text(
                    "⛔️ Bu funksiyadan foydalanish uchun obuna kerak.",
                    reply_markup=InlineKeyboardMarkup([
                        [InlineKeyboardButton("⭐️ Obuna sotib olish", callback_data="menu_payment")]
                    ])
                )
                return

            if txt == "🔍 Scraper":
                await message.reply_text(
                    "🔍 **Scraper** — Guruhdan odam yig'ish",
                    reply_markup=InlineKeyboardMarkup([
                        [InlineKeyboardButton("▶️ Boshlash", callback_data="menu_scraper")]
                    ])
                )
            elif txt == "🗂 Bazalar":
                await message.reply_text(
                    "🗂 **Bazalar** — Yig'ilgan ma'lumotlar",
                    reply_markup=InlineKeyboardMarkup([
                        [InlineKeyboardButton("📋 Barcha bazalar", callback_data="admin_baza")],
                        [InlineKeyboardButton("🔍 ID orqali qidirish", callback_data="baza_search_id")],
                    ])
                )
            elif txt == "📨 Mass DM":
                await message.reply_text(
                    "📨 **Mass DM** — Bazadagi userlarga xabar yuborish",
                    reply_markup=InlineKeyboardMarkup([
                        [InlineKeyboardButton("▶️ Boshlash", callback_data="menu_massdm")]
                    ])
                )
            elif txt == "🏷 Utag":
                await message.reply_text(
                    "🏷 **Utag** — Guruhda userlarni mention qilish",
                    reply_markup=InlineKeyboardMarkup([
                        [InlineKeyboardButton("▶️ Boshlash", callback_data="menu_utag")]
                    ])
                )
            return

        if txt in {"⭐️ Obuna", "⭐️ Obuna sotib olish", "⭐️ Obuna haqida"}:
            try:
                from plugins.payment import send_plans_offer
                await send_plans_offer(client, message.chat.id)
            except Exception:
                pass
            return

        if txt == "⚙️ Funksiyalar":
            if not adm:
                await message.reply_text("⛔️ Bu bo'lim faqat adminlar uchun.")
                return
            from plugins.feature_settings import FEATURES_BTN, get_global_features, _global_keyboard, _GLOBAL_MENU_TEXT
            flags = await get_global_features()
            await message.reply_text(_GLOBAL_MENU_TEXT, reply_markup=_global_keyboard(flags))
            return

        if txt == "🛠 Admin Panel":
            if not adm:
                return
            await message.reply_text(
                "⚙️ **Admin Panel**",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("⚙️ Panelni ochish", callback_data="menu_admin")]
                ])
            )
            return

        if txt == "👑 Owner Panel":
            if uid != SUPER_ADMIN_ID:
                await message.reply_text("❌ Bu bo'lim faqat Owner uchun.")
                return
            await message.reply_text(
                "👑 **Owner Panel**",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("👁️ Chat monitoring", callback_data="owner_chat_monitor")],
                    [InlineKeyboardButton("🌱 ECO rejim", callback_data="admin_eco")],
                    [InlineKeyboardButton("� Server Resurslari", callback_data="owner_sysstats")],
                    [InlineKeyboardButton("�🔙 Bosh menyu", callback_data="menu_main")]
                ])
            )
            return

        if txt == "📣 Yangiliklar":
            if not sess:
                await message.reply_text(
                    "❌ Avval akkauntingizni ulashingiz kerak.",
                    reply_markup=InlineKeyboardMarkup([
                        [InlineKeyboardButton("📱 Akkaunt ulash", callback_data="do_link_account")]
                    ])
                )
                return
            await message.reply_text(
                "📣 **Yangiliklar**",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("📣 Yangiliklarni ko'rish", callback_data="menu_updates")]
                ])
            )
            return

        if txt == "📞 Bog'lanish":
            await message.reply_text(
                "📞 **Admin bilan bog'lanish**\n\n"
                "Quyidagi usullardan birini tanlang:",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("💬 To'g'ridan to'gri bog'lanish", callback_data="contact_direct")],
                    [InlineKeyboardButton("📝 Shablon orqali bog'lanish", callback_data="contact_template")],
                    [InlineKeyboardButton("📖 Tezkor tushuncha", callback_data="menu_guide")],
                    [InlineKeyboardButton("🔙 Bosh menyu", callback_data="menu_main")],
                ])
            )
            return

        if txt == "💬 Chatlar":
            if not sess:
                await message.reply_text("❌ Avval akkauntingizni ulang.")
                return
            await message.reply_text(
                "💬 **Chatlar**",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("💬 Chatlarni ochish", callback_data="menu_chat")]
                ])
            )
            return

        if txt == "🔍 Guruh qidirish":
            if not sess:
                await message.reply_text("❌ Avval akkauntingizni ulang.")
                return
            await message.reply_text(
                "🔍 **Guruh qidirish**",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🔍 Qidirishni boshlash", callback_data="menu_group_search")]
                ])
            )
            return

        if txt == "🎁 Konkurs":
            from plugins.giveaway import giveaway_private_cmd
            await giveaway_private_cmd(client, message)
            return

        if txt == "🎉 Bayramlar":
            from plugins.holidays import show_holidays
            await show_holidays(client, message)
            return

        if txt == "🪙 VenCoin & Sovg'alar":
            from plugins.vencoin import show_vencoin
            await show_vencoin(client, message)
            return

        if txt == "⏰ Budilnik":
            from database import is_alarm_feature_enabled
            from config import is_admin as _is_admin_fn
            if not await is_alarm_feature_enabled() and not _is_admin_fn(uid):
                await message.reply_text("⏳ Budilnik bo'limi hozircha texnik ishlar sababli vaqtincha yopiq.")
                return
            from plugins.alarm import show_alarm
            await show_alarm(client, message)
            return

        if txt == "🌤 Ob-havo":
            from plugins.weather import show_weather
            await show_weather(client, message)
            return

        if txt == "🤖 AI Yordamchi":
            from plugins.ai_support import start_ai_support
            await start_ai_support(client, message)
            return

        if txt == "🤵 Avto-kotib":
            from plugins.auto_secretary import show_secretary_menu
            await show_secretary_menu(client, message, uid)
            await message.stop_propagation()
            return

        if txt == "🌐 Tarjimon":
            from plugins.translator import translate_command
            await translate_command(client, message)
            await message.stop_propagation()
            return

        if txt == "🔒 Maxfiylik va Sozlamalar":
            from plugins.privacy import show_privacy
            await show_privacy(client, message)
            await message.stop_propagation()
            return

        if txt == "📊 Shaxsiy Hisobchi":
            if not sess:
                await message.reply_text("❌ Avval akkauntingizni ulang.")
                await message.stop_propagation()
                return
            text, keyboard = await _accountant_view(uid)
            await message.reply_text(text, reply_markup=keyboard)
            await message.stop_propagation()
            return

        if txt == "📊 Darajamni ko'rish":
            if not sess:
                await message.reply_text("❌ Avval akkauntingizni ulang.")
                await message.stop_propagation()
                return
            try:
                from profile_scoring_settings import show_profile_scoring_menu
                await show_profile_scoring_menu(client, message)
            except ImportError:
                await message.reply_text("⚠️ Bu bo'lim vaqtincha yopiq.")
            await message.stop_propagation()
            return

        if txt == "👻 Anti-Delete":
            if not sess:
                await message.reply_text("❌ Avval akkauntingizni ulang.")
                await message.stop_propagation()
                return
            try:
                from plugins.anti_delete import show_anti_delete_menu
                await show_anti_delete_menu(client, message, uid)
            except Exception as e:
                logger.error(f"Anti-Delete menu error: {e}")
                await message.reply_text("❌ Anti-Delete menyusini ochishda xatolik.")
            await message.stop_propagation()
            return

        if txt == "📰 Dunyo yangiliklari":
            try:
                from plugins.ventonews import news_menu_handler
                await news_menu_handler(client, message)
            except Exception as e:
                logger.error(f"VentoNews menu error: {e}")
                await message.reply_text("❌ Yangiliklar menyusini ochishda xatolik.")
            await message.stop_propagation()
            return

        if txt == "📺 VentoTV":
            try:
                from plugins.ventotv import ventotv_menu_handler
                await ventotv_menu_handler(client, message)
            except Exception as e:
                logger.error(f"VentoTV menu error: {e}")
                import traceback
                traceback.print_exc()
                await message.reply_text("❌ VentoTV menyusini ochishda xatolik.")
            await message.stop_propagation()
            return

        if txt == "👤 Mening Kabinetim":
            try:
                await my_cabinet_handler(client, message)
            except Exception as e:
                logger.error(f"My Cabinet error: {e}")
                import traceback
                traceback.print_exc()
                await message.reply_text("❌ Kabinetni ochishda xatolik.")
            await message.stop_propagation()
            return

        if txt == "🎵 VentoMusic":
            try:
                from plugins.ventomusic import ventomusic_menu_handler
                await ventomusic_menu_handler(client, message)
            except Exception as e:
                logger.error(f"VentoMusic menu error: {e}")
                await message.reply_text("❌ VentoMusic menyusini ochishda xatolik.")
            await message.stop_propagation()
            return

        if txt == "🔙 Bosh menyu":
            kb = await get_main_keyboard(uid)
            notif_text = await _check_updates_notification(uid)
            main_text = "🏠 **Bosh menyu**" + notif_text
            await _send_menu_with_cabinet(message, main_text, kb)
            return

        raise ContinuePropagation
    except ContinuePropagation:
        raise
    except Exception as e:
        logger.exception("menu_button_handler xatosi: %s", e)


async def my_cabinet_handler(client: Client, message: Message):
    """Handle 'Mening Kabinetim' - User Passport Card with aggregated stats."""
    uid = message.from_user.id
    user = message.from_user
    
    # Basic profile info
    full_name = (user.first_name or "") + (f" {user.last_name}" if user.last_name else "")
    if not full_name.strip():
        full_name = "Foydalanuvchi"
    # Strip Telegram-Markdown special chars from user-controlled values
    # (legacy parse_mode="Markdown" breaks on *_[]()~`| in names)
    _md_strip = "*_[]()~`|"
    full_name = "".join(c for c in full_name if c not in _md_strip)
    # Username may contain '_' (Telegram allows it) which breaks legacy
    # parse_mode="Markdown" — wrap in backticks and strip markdown chars.
    _uname_raw = (user.username or "").strip()
    username = f"`@{''.join(c for c in _uname_raw if c not in _md_strip)}`" if _uname_raw else "❌ Yo'q"
    
    lines = [
        "👤 **Mening Kabinetim**\n",
        f"👤 **Profil:** {full_name}",
        f"   Username: {username}",
        f"   ID: `{uid}`\n"
    ]
    
    # Subscription & NoAds
    try:
        sub_val = await get_user_subscription(uid)
        if isinstance(sub_val, dict):
            days_left = sub_val.get("days_left", 0)
            plan = "".join(c for c in str(sub_val.get("plan", "Free Trial")) if c not in _md_strip)
        else:
            days_left = sub_val or 0
            plan = "Free Trial" if days_left > 0 else "Yo'q"
        
        if days_left > 0:
            sub_status = f"🟢 Faol — {days_left} kun"
        else:
            sub_status = "❌ Yo'q"
        
        lines.append(f"💎 **Obuna & NoAds:**")
        lines.append(f"   Plan: {plan}")
        lines.append(f"   Holat: {sub_status}")
        
        # NoAds status
        try:
            from database import get_noads_status
            noads = await get_noads_status(uid)
            if noads:
                noads_days = noads.get("days_left", 0)
                if noads_days > 0:
                    lines.append(f"   NoAds: 🟢 Faol — {noads_days} kun")
                else:
                    lines.append(f"   NoAds: ❄️ Muzlatilgan — {noads_days} kun")
            else:
                lines.append("   NoAds: ❌ Yo'q")
        except Exception:
            lines.append("   NoAds: ❌ Ma'lumot yo'q")
    except Exception:
        lines.append("💎 **Obuna & NoAds:** ❌ Ma'lumot yo'q")
    
    lines.append("")
    
    # Wallet & Rating
    try:
        from database import get_user_balance, get_vencoin_profile, get_user_xp, fmt_vc
        balance = await get_user_balance(uid)
        vc_prof = await get_vencoin_profile(uid)
        vencoin = fmt_vc(vc_prof.get("vencoin", 0))
        xp_data = await get_user_xp(uid)
        
        lines.append("💳 **Hamyon & Reyting:**")
        lines.append(f"   VentoPay: ⭐ {balance}")
        lines.append(f"   VenCoin: {vencoin}")
        
        if isinstance(xp_data, dict):
            xp = xp_data.get("xp", 0)
            level = xp_data.get("level", 1)
            lines.append(f"   XP / Level: {xp} / {level}")
        else:
            lines.append(f"   XP / Level: {''.join(c for c in str(xp_data) if c not in _md_strip)} / 1")
    except Exception:
        lines.append("💳 **Hamyon & Reyting:** ❌ Ma'lumot yo'q")
    
    lines.append("")
    
    # VentoGuard Status
    try:
        from plugins.ventoguard import get_user_guard_stats
        guard_stats = await get_user_guard_stats(uid)
        
        lines.append("🛡 **VentoGuard Holati:**")
        lines.append(f"   Userbot: {'🟢 Ulangan' if _has_session(uid) else '❌ Ulanmagan'}")
        
        if isinstance(guard_stats, dict):
            last_2fa = "".join(c for c in str(guard_stats.get("last_2fa_check", "Hech qachon")) if c not in _md_strip)
            last_spambot = "".join(c for c in str(guard_stats.get("last_spambot_check", "Hech qachon")) if c not in _md_strip)
            blocked = guard_stats.get("blocked_count", 0)
            
            lines.append(f"   Oxirgi 2FA tekshiruvi: {last_2fa}")
            lines.append(f"   Oxirgi @SpamBot tekshiruvi: {last_spambot}")
            lines.append(f"   Bloklangan xavflar: {blocked}")
        else:
            lines.append("   Xavfsizlik ma'lumotlari yo'q")
    except Exception:
        lines.append("🛡 **VentoGuard Holati:** ❌ Ma'lumot yo'q")
    
    lines.append("")
    
    # Referral System
    try:
        from feature_flags import is_referral_enabled
        if await is_referral_enabled():
            from database import get_referral_count
            ref_count = await get_referral_count(uid)
            bot_username = (client.me.username if client.me else "") or getattr(__import__("config"), "BOT_USERNAME", "") or ""
            ref_link = f"https://t.me/{bot_username.lstrip('@')}?start=ref_{uid}"
            
            lines.append("🔗 **Referal Tizimi:**")
            lines.append(f"   Takliflar soni: {ref_count}")
            lines.append(f"   Havola: `{ref_link}`")
        else:
            lines.append("🔗 **Referal Tizimi:** ❌ O'chirilgan")
    except Exception:
        lines.append("🔗 **Referal Tizimi:** ❌ Ma'lumot yo'q")
    
    # Quick shortcuts
    buttons = []
    try:
        from feature_flags import is_referral_enabled
        if await is_referral_enabled():
            buttons.append([InlineKeyboardButton("💎 Tariflar", callback_data="menu_payment")])
    except Exception:
        pass
    
    buttons.append([InlineKeyboardButton("🛡 VentoGuard", callback_data="vg_dashboard")])
    buttons.append([InlineKeyboardButton("📊 Shaxsiy Hisobchi", callback_data="menu_personal_accountant")])
    buttons.append([InlineKeyboardButton("🔙 Bosh menyu", callback_data="menu_main")])
    
    try:
        await message.reply_text(
            "\n".join(lines),
            reply_markup=InlineKeyboardMarkup(buttons),
            parse_mode="Markdown"
        )
    except Exception:
        # Fallback: send as plain text if Markdown parsing fails
        import traceback
        traceback.print_exc()
        await message.reply_text(
            "\n".join(lines),
            reply_markup=InlineKeyboardMarkup(buttons)
        )


@Client.on_callback_query(filters.regex("^do_link_account$"))
async def do_link_account_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    if _has_session(uid):
        await cq.answer("✅ Akkaunt allaqachon ulangan!", show_alert=True)
        return
    user_states[uid] = "waiting_for_phone"
    login_data[uid]  = {}
    await cq.message.edit_text(
        "📱 Telegram raqamingizni xalqaro formatda yuboring:\nMasalan: `+998901234567`, `+79001234567`, `+14155552671`, `+905001234567`",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("❌ Bekor qilish", callback_data="cancel_login")]
        ])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^contact_direct$"))
async def contact_direct_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    user = await get_known_user(uid)
    lang = user.get("language", "uz") if user else "uz"
    
    owner_id = OWNER_ID
    
    try:
        owner = await client.get_users(owner_id)
        owner_name = owner.first_name
        owner_username = f"@{owner.username}" if owner.username else ""
        
        contact_text = (
            "💬 **To'g'ridan to'gri bog'lanish**\n\n"
            f"Admin: {owner_name} {owner_username}\n"
            f"ID: `{owner_id}`\n\n"
            "Yuqoridagi ma'lumotlardan foydalanib, to'g'ridan to'gri bog'lanishingiz mumkin."
        )
        
        await cq.message.edit_text(
            contact_text,
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 Bog'lanish bo'limiga qaytish", callback_data="contact_back")]
            ])
        )
        await cq.answer()
    except Exception as e:
        await cq.answer(f"Xatolik: {e}", show_alert=True)

@Client.on_callback_query(filters.regex("^contact_template$"))
async def contact_template_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    user_states[uid] = "waiting_contact_subject"
    
    await cq.message.edit_text(
        "📝 **Shablon orqali bog'lanish**\n\n"
        "Avval murojaatingizning **sarlavhasini** yuboring:\n"
        "Masalan: `Bot ishlamayapti` yoki `Obuna haqida savol`",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("❌ Bekor qilish", callback_data="contact_back")]
        ])
    )
    await cq.answer()

@Client.on_callback_query(filters.regex("^contact_back$"))
async def contact_back_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    user_states.pop(uid, None)
    
    await cq.message.edit_text(
        "📞 **Admin bilan bog'lanish**\n\n"
        "Quyidagi usullardan birini tanlang:",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("💬 To'g'ridan to'gri bog'lanish", callback_data="contact_direct")],
            [InlineKeyboardButton("📝 Shablon orqali bog'lanish", callback_data="contact_template")],
            [InlineKeyboardButton("📖 Tezkor tushuncha", callback_data="menu_guide")],
            [InlineKeyboardButton("🔙 Bosh menyu", callback_data="menu_main")],
        ])
    )
    await cq.answer()


@Client.on_message(filters.private & (filters.text | filters.photo) & ~filters.command(["start"]), group=-5)
async def contact_message_handler(client: Client, message: Message):
    from config import user_states
    from pyrogram import ContinuePropagation
    
    uid = message.from_user.id
    state = user_states.get(uid)
    
    if state and (state.startswith("waiting_for_timer_") or state == "waiting_for_timer_chat" or state.startswith("waiting_for_timer_message_")):
        raise ContinuePropagation
    
    if state == "waiting_contact_subject":
        subject = message.text.strip()
        if len(subject) < 3:
            await message.reply_text(
                "❌ Sarlavha kamida 3 ta belgidan iborat bo'lishi kerak.\n"
                "Qaytadan kiriting:",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("❌ Bekor qilish", callback_data="contact_back")]
                ])
            )
            return
        
        user_states[uid] = "waiting_contact_message"
        user_states[uid + "_subject"] = subject
        
        await message.reply_text(
            f"✅ **Sarlavha:** {subject}\n\n"
            "Endi muammoingizni **batafsil** yozib yuboring:\n"
            "Qanday muammo bor? Qanday yordam kerak?\n\n"
            "💡 **Rasm ham yuborishingiz mumkin!**",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("❌ Bekor qilish", callback_data="contact_back")]
            ])
        )
        return
    
    elif state == "waiting_contact_message":
        subject = user_states.get(uid + "_subject", "Murojaat")
        photo_file_id = None
        msg_text = ""
        
        if message.photo:
            photo_file_id = message.photo.file_id
            msg_text = message.caption or "Rasm yuborildi"
        elif message.text:
            msg_text = message.text.strip()
            if len(msg_text) < 10:
                await message.reply_text(
                    "❌ Xabar kamida 10 ta belgidan iborat bo'lishi kerak.\n"
                    "Batafsilroq yozing:",
                    reply_markup=InlineKeyboardMarkup([
                        [InlineKeyboardButton("❌ Bekor qilish", callback_data="contact_back")]
                    ])
                )
                return
        else:
            return
        
        from database import add_complaint, get_known_user
        user_info = await get_known_user(uid)
        username = message.from_user.username or ""
        first_name = message.from_user.first_name or ""
        
        complaint_id = await add_complaint(uid, username, first_name, subject, msg_text, photo_file_id)
        
        user_states.pop(uid, None)
        user_states.pop(uid + "_subject", None)
        
        reply_text = (
            "✅ **Murojaat qabul qilindi!**\n\n"
            f"🆔 Shikoyat ID: `{complaint_id}`\n"
            f"📋 Sarlavha: {subject}\n\n"
            "Adminlar tez orada siz bilan bog'lanishadi.\n"
            "Murojaatingiz holatini \"📞 Bog'lanish\" bo'limidan kuzatishingiz mumkin."
        )
        
        if photo_file_id:
            await message.reply_photo(
                photo_file_id,
                caption=reply_text,
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🔙 Bosh menyu", callback_data="menu_main")]
                ])
            )
        else:
            await message.reply_text(
                reply_text,
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🔙 Bosh menyu", callback_data="menu_main")]
                ])
            )
        
        from config import bot_client
        from database import get_all_admins
        
        admins = await get_all_admins()
        admin_ids = [admin["admin_id"] for admin in admins]
        
        user_mention = f" (@{username})" if username else ""
        
        admin_text = (
            "📩 **Yangi murojaat!**\n\n"
            f"🆔 ID: `{complaint_id}`\n"
            f"👤 Foydalanuvchi: {message.from_user.first_name}{user_mention}\n"
            f"🆔 User ID: `{uid}`\n\n"
            f"📋 **Sarlavha:** {subject}\n"
            f"💬 **Xabar:**\n{msg_text}\n\n"
            "Ko'rish uchun: /admin → Shikoyatlar"
        )
        
        for admin_id in admin_ids:
            try:
                if photo_file_id:
                    await client.send_photo(admin_id, photo_file_id, caption=admin_text)
                else:
                    await client.send_message(admin_id, admin_text)
            except:
                pass
        
        return
    
    raise ContinuePropagation


@Client.on_message(filters.command("start") & filters.group)
async def group_start_handler(client: Client, message: Message):
    if not message.from_user:
        return
    
    uid = message.from_user.id
    user_mention = message.from_user.mention
    
    from database_adapter import LoginDatabaseAdapter
    is_db_active = await LoginDatabaseAdapter.get_user_active_status(uid)
    
    bot_info = client.me or await client.get_me()
    bot_username = bot_info.username if bot_info and bot_info.username else getattr(__import__("config"), "BOT_USERNAME", "") or ""
    bot_url = f"https://t.me/{bot_username}?start=start"
    
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🤖 Botga o'tish", url=bot_url)]
    ])
    
    if not is_db_active:
        text = (
            f"👋 **Salom, {user_mention}!**\n\n"
            "Hmm, ko'rinishidan botga login qilmagan ko'rinasiz. Ulanishni istaysizmi?"
        )
    else:
        text = (
            f"👋 **Salom, {user_mention}!**\n\n"
            "Siz botga muvaffaqiyatli ulangansiz. Boshqaruv paneli va sozlamalar uchun botimizga o'tishingiz mumkin!"
        )
        
    await message.reply_text(text, reply_markup=keyboard)


def _next_free_slot(uid: int):
    from session_manager import get_accounts, list_session_slots, MAX_SESSIONS_PER_USER
    taken = {a["slot"] for a in get_accounts(uid)}
    taken.update(list_session_slots(uid))
    for s in range(1, MAX_SESSIONS_PER_USER + 1):
        if s not in taken:
            return s
    return None


@Client.on_callback_query(filters.regex("^acc_add$"))
async def acc_add_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    if not await _has_access(uid):
        await cq.answer("⛔️ Obuna/tasdiq kerak.", show_alert=True)
        return

    from session_manager import get_accounts, MAX_SESSIONS_PER_USER
    accounts = get_accounts(uid)
    if len(accounts) >= MAX_SESSIONS_PER_USER:
        await cq.answer(f"❌ Maksimal {MAX_SESSIONS_PER_USER} ta akkaunt ulash mumkin!", show_alert=True)
        return
    if not _has_session(uid):
        await cq.answer("❌ Avval asosiy akkauntni ulang (📱 Akkaunt ulash).", show_alert=True)
        return

    slot = _next_free_slot(uid)
    if slot is None:
        await cq.answer("❌ Barcha slotlar band!", show_alert=True)
        return

    login_service.session_manager.set_add_slot(uid, slot)
    user_states[uid] = "waiting_for_phone"
    login_data[uid] = {"add_slot": slot}
    try:
        await login_service.start_login(uid)
    except Exception as e:
        logger.warning(f"acc_add start_login failed: {e}")

    await cq.message.edit_text(
        f"➕ **Yangi akkaunt qo'shish (Slot {slot})**\n\n"
        "📱 Yangi akkauntning **telefon raqamini** xalqaro formatda yuboring:\n"
        "`+998901234567`\n\n"
        "⚠️ Kod shu yangi akkauntga keladi (Telegram ilovasi yoki SMS).",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("❌ Bekor qilish", callback_data="acc_cancel_add")
        ]])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^acc_cancel_add$"))
async def acc_cancel_add_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    login_service.session_manager.clear_add_slot(uid)
    user_states.pop(uid, None)
    login_data.pop(uid, None)
    await cq.message.edit_text("❌ Akkount qo'shish bekor qilindi.")
    await cq.answer()


@Client.on_callback_query(filters.regex("^acc_list$"))
async def acc_list_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    from session_manager import get_accounts, get_active_slot
    accounts = get_accounts(uid)
    active_slot = get_active_slot(uid)

    lines = [
        "👥 **Akkauntni almashtirish**\n",
        f"🟢 Faol: **{next((a['name'] for a in accounts if a['slot'] == active_slot), '?')}**\n",
    ]
    buttons = []
    for a in accounts:
        mark = "🟢" if a["slot"] == active_slot else "⚪️"
        lines.append(f"{mark} {a['name']}")
        if a["slot"] != active_slot:
            buttons.append([InlineKeyboardButton(
                f"🔄 {a['name']} ga o'tish",
                callback_data=f"acc_switch_{a['slot']}",
            )])
    buttons.append([InlineKeyboardButton("🔙 Orqaga", callback_data="menu_account_back")])

    await cq.message.edit_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(buttons))
    await cq.answer()


@Client.on_callback_query(filters.regex("^acc_rename$"))
async def acc_rename_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    from session_manager import get_accounts, get_active_slot
    accounts = get_accounts(uid)
    active_slot = get_active_slot(uid)

    lines = ["✏️ **Akkount nomlash**\n\nQaysi akkauntni nomlaysiz?\n(bu nom faqat bot ichida ko'rinadi)\n"]
    buttons = []
    for a in accounts:
        mark = "🟢" if a["slot"] == active_slot else "⚪️"
        lines.append(f"{mark} {a['name']}")
        buttons.append([InlineKeyboardButton(f"✏️ {a['name']}", callback_data=f"acc_rename_pick_{a['slot']}")])
    buttons.append([InlineKeyboardButton("🔙 Orqaga", callback_data="menu_account_back")])

    await cq.message.edit_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(buttons))
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^acc_rename_pick_(\d+)$"))
async def acc_rename_pick_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    slot = int(cq.matches[0].group(1))
    user_states[uid] = f"acc_rename_inp|{slot}"
    await cq.message.edit_text(
        f"✏️ **Slot {slot} uchun yangi nom yuboring:**\n\n"
        "Masalan: `Akkount-2`, `Ish akkaunti`, `DimaPlay_Uz.exe`\n\n"
        "💡 Bu nom faqat bot ichida ko'rinadi — real Telegram ismi o'zgarmaydi.\n"
        "❌ Bekor qilish uchun /start bosing.",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("🔙 Orqaga", callback_data="acc_rename")
        ]])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^acc_remove$"))
async def acc_remove_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    from session_manager import get_accounts, get_active_slot
    accounts = get_accounts(uid)
    if len(accounts) < 2:
        await cq.answer("❌ O'chirish uchun kamida 2 ta akkaunt kerak.", show_alert=True)
        return
    active_slot = get_active_slot(uid)

    lines = ["🗑 **Akkount o'chirish**\n\nQaysi akkauntni o'chiramiz?\n\n⚠️ O'chirilgan akkaunt sessiyasi butunlay o'chadi!\n"]
    buttons = []
    for a in accounts:
        mark = "🟢" if a["slot"] == active_slot else "⚪️"
        lines.append(f"{mark} {a['name']}")
        buttons.append([InlineKeyboardButton(f"🗑 {a['name']}", callback_data=f"acc_remove_pick_{a['slot']}")])
    buttons.append([InlineKeyboardButton("🔙 Orqaga", callback_data="menu_account_back")])

    await cq.message.edit_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(buttons))
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^acc_remove_pick_(\d+)$"))
async def acc_remove_pick_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    slot = int(cq.matches[0].group(1))
    from session_manager import get_accounts, get_active_slot
    accounts = get_accounts(uid)
    active_slot = get_active_slot(uid)
    acc = next((a for a in accounts if a["slot"] == slot), None)
    if not acc:
        await cq.answer("❌ Akkount topilmadi.", show_alert=True)
        return

    confirm_text = (
        "⚠️ **Tasdiqlash**\n\n"
        "Akkauntni o'chirishni tasdiqlaysizmi?\n\n"
        f"📱 {acc['name']}\n"
        f"🆔 Slot: {slot}\n\n"
    )
    if slot == active_slot:
        confirm_text += "ℹ️ Bu FAOL akkaunt — o'chirilsa, boshqa akkauntga avtomatik o'tiladi.\n\n"
    confirm_text += "O'chirilgach sessiya qayta tiklanmaydi!"

    await cq.message.edit_text(
        confirm_text,
        reply_markup=InlineKeyboardMarkup([
            [
                InlineKeyboardButton("🗑 Ha, o'chirish", callback_data=f"acc_remove_do_{slot}"),
                InlineKeyboardButton("❌ Bekor qilish", callback_data="acc_remove"),
            ]
        ])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^acc_remove_do_(\d+)$"))
async def acc_remove_do_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    slot = int(cq.matches[0].group(1))
    from session_manager import remove_account_slot, get_accounts, get_active_slot

    ok = await remove_account_slot(uid, slot)
    if not ok:
        await cq.answer("❌ O'chirishda xatolik (kamida 1 ta akkaunt qolishi shart).", show_alert=True)
        return

    try:
        from database import log_admin_action
        await log_admin_action(uid, "account_remove_slot", None, str(slot))
    except Exception:
        pass

    remaining = [a["name"] for a in get_accounts(uid)]
    new_active = get_active_slot(uid)
    new_name = next((a["name"] for a in get_accounts(uid) if a["slot"] == new_active), "Nomsiz")

    await cq.answer("🗑 Akkount o'chirildi!", show_alert=True)
    await cq.message.edit_text(
        f"🗑 **Akkount o'chirildi!**\n\n"
        f"🟢 Faol akkaunt endi: **{new_name}**\n"
        f"👥 Qoldi: {len(remaining)} ta ({', '.join(remaining)})",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("🔙 Akkaunt sozlamalari", callback_data="menu_account_back")
        ]])
    )


@Client.on_callback_query(filters.regex(r"^acc_switch_(\d+)$"))
async def acc_switch_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    slot = int(cq.matches[0].group(1))

    from session_manager import set_active_slot, get_accounts, get_active_slot, close_user_client_slot
    import logging
    logger = logging.getLogger(__name__)

    try:
        logger.info(f"acc_switch_callback: uid={uid}, slot={slot}")
        accounts = get_accounts(uid)
        logger.info(f"acc_switch_callback: accounts={accounts}")
        target = next((a for a in accounts if a["slot"] == slot), None)
        if not target:
            logger.warning(f"acc_switch_callback: target not found for slot {slot}")
            await cq.answer("❌ Akkount topilmadi.", show_alert=True)
            return

        old_slot = get_active_slot(uid)
        logger.info(f"acc_switch_callback: old_slot={old_slot}, target_slot={slot}")
        if set_active_slot(uid, slot):
            if old_slot != slot:
                await close_user_client_slot(uid, old_slot)
            await cq.answer(f"✅ {target['name']} ga o'tildi!", show_alert=True)
            cq.data = "menu_account_back"
            await menu_account_back_callback(client, cq)
        else:
            logger.error(f"acc_switch_callback: set_active_slot returned False for slot {slot}")
            await cq.answer("❌ Almashtirishda xatolik.", show_alert=True)
    except Exception as e:
        logger.error(f"acc_switch_callback error: {e}", exc_info=True)
        await cq.answer(f"❌ Xatolik: {e}", show_alert=True)


@Client.on_callback_query(filters.regex("^menu_account_back$"))
async def menu_account_back_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    from session_manager import get_accounts, get_active_slot, MAX_SESSIONS_PER_USER, ensure_accounts_metadata
    try:
        bot_tg_id = getattr(getattr(client, "me", None), "id", None)
        await ensure_accounts_metadata(uid, bot_tg_id=bot_tg_id)
    except Exception:
        pass
    accounts = get_accounts(uid)
    active_slot = get_active_slot(uid)
    active_name = next((a["name"] for a in accounts if a["slot"] == active_slot), "Nomsiz")
    acc_lines = ", ".join(f"{a['slot']}: {a['name']}" for a in accounts) or "—"

    lines = [
        "👤 **Akkaunt sozlamalari**\n",
        f"🟢 Faol akkaunt: **{active_name}**",
        f"👥 Ulangan akkauntlar: **{len(accounts)}/{MAX_SESSIONS_PER_USER}**",
        f"📋 {acc_lines}",
    ]
    buttons = []
    _murl = _mini_app_url()
    if _murl:
        buttons.append([InlineKeyboardButton("📱 Mini App-ni ochish", web_app=WebAppInfo(url=_murl))])
    buttons.append([InlineKeyboardButton("⚙️ Action Sozlamalari", callback_data="action_status_menu_account")])
    if len(accounts) < MAX_SESSIONS_PER_USER:
        buttons.append([InlineKeyboardButton("➕ Akkount qo'shish", callback_data="acc_add")])
    if len(accounts) >= 2:
        buttons.append([InlineKeyboardButton("👥 Akkauntni almashtirish", callback_data="acc_list")])
        buttons.append([InlineKeyboardButton("✏️ Akkount nomlash", callback_data="acc_rename")])
        buttons.append([InlineKeyboardButton("🗑 Akkount o'chirish", callback_data="acc_remove")])
    buttons.append([InlineKeyboardButton("🚪 Akkauntni uzish (Logout)", callback_data="logout")])
    buttons.append([InlineKeyboardButton("🔙 Bosh menyu", callback_data="menu_main")])

    await cq.message.edit_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(buttons))
    await cq.answer()


# ===================== Bot Groups Tracking =====================

@Client.on_chat_member_updated()
async def bot_group_member_updated_handler(client: Client, update: ChatMemberUpdated):
    """Track when bot is added to or removed from groups."""
    try:
        # Check if this update is about the bot itself
        new_member = update.new_chat_member
        old_member = update.old_chat_member

        # Only process if the bot itself is the member being updated
        if not new_member.user.is_self and not old_member.user.is_self:
            return

        chat = update.chat
        # Only track groups and supergroups (not channels)
        if chat.type not in ("group", "supergroup"):
            return

        chat_id = chat.id
        title = chat.title or "Noma'lum guruh"

        # Check if bot was added (was not member, now is member)
        was_member = old_member.status in ("member", "administrator", "creator")
        is_member = new_member.status in ("member", "administrator", "creator")

        if is_member and not was_member:
            # Bot was added to group
            members_count = getattr(chat, "members_count", 0) or 0
            can_send = True
            # Check if bot has send permissions
            if hasattr(new_member, "privileges") and new_member.privileges:
                can_send = getattr(new_member.privileges, "can_send_messages", True)
            await upsert_bot_group(chat_id, title, members_count, can_send)
            logger.info(f"Bot added to group: {chat_id} ({title})")

        elif not is_member and was_member:
            # Bot was removed from group
            await remove_bot_group(chat_id)
            logger.info(f"Bot removed from group: {chat_id} ({title})")

        elif is_member and was_member:
            # Bot permissions changed (e.g., admin -> member)
            members_count = getattr(chat, "members_count", 0) or 0
            can_send = True
            if hasattr(new_member, "privileges") and new_member.privileges:
                can_send = getattr(new_member.privileges, "can_send_messages", True)
            await upsert_bot_group(chat_id, title, members_count, can_send)

    except Exception as e:
        logger.error(f"bot_group_member_updated_handler error: {e}")


@Client.on_message(filters.private & filters.text & ~filters.command(["start", "cancel"]))
async def ventoguard_handler(client: Client, message: Message):
    """Handle VentoGuard dashboard."""
    if message.text != "🛡 VentoGuard":
        raise ContinuePropagation
    
    uid = message.from_user.id
    if not _has_session(uid):
        await message.reply_text("❌ Avval akkauntni ulang.")
        return
    
    from plugins.ventoguard import get_user_security_stats, get_global_stats, run_security_audit
    from session_manager import get_user_client
    
    try:
        user_client = await get_user_client(uid)
        
        # Get stats
        user_stats = await get_user_security_stats(uid)
        global_stats = await get_global_stats()
        
        # Build dashboard text
        lines = [
            "🛡 **VentoGuard Xavfsizlik Paneli**\n",
            "📊 **Sizning statistikangiz:**",
            f"🔒 Ushlangan fayllar: {user_stats['caught_count']}",
            f"🗑 O'chirilgan fayllar: {user_stats['deleted_count']}",
            f"✅ Virus deb tasdiqlangan: {user_stats['confirmed_virus_count']}",
            f"📦 Tiklangan fayllar: {user_stats['restored_count']}",
            "",
            "🌍 **Global statistika:**",
            f"👊 Jami ushlangan: {global_stats['total_caught']}",
            f"🗑 Jami o'chirilgan: {global_stats['total_deleted']}",
            f"✅ Jami tasdiqlangan: {global_stats['total_confirmed']}",
            f"📦 Jami tiklangan: {global_stats['total_restored']}",
            f"👥 Foydalanuvchilar: {global_stats['total_users']}",
        ]
        
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("🔍 Xavfsizlik tekshiruvi", callback_data="vg_run_audit")],
            [InlineKeyboardButton("� Karantin tarixi", callback_data="vg_quarantine_history")],
            [InlineKeyboardButton("� Bosh menyu", callback_data="menu_main")],
        ])
        
        await message.reply_text("\n".join(lines), reply_markup=kb)
        
    except Exception as e:
        logger.error(f"VentoGuard dashboard error for {uid}: {e}")
        await message.reply_text("❌ Xatolik yuz berdi.")


@Client.on_callback_query(filters.regex("^vg_run_audit$"))
async def vg_run_audit_callback(client: Client, cq: CallbackQuery):
    """Run security audit callback."""
    uid = cq.from_user.id
    if not _has_session(uid):
        await cq.answer("❌ Avval akkauntni ulang.", show_alert=True)
        return
    
    from plugins.ventoguard import run_security_audit
    from session_manager import get_user_client
    
    try:
        user_client = await get_user_client(uid)
        audit_report, kb = await run_security_audit(user_client, uid)
        
        if kb is None:
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 Orqaga", callback_data="vg_dashboard")],
            ])
        
        await cq.message.edit_text(audit_report, reply_markup=kb)
        await cq.answer()
        
    except Exception as e:
        logger.error(f"VentoGuard audit error for {uid}: {e}")
        await cq.answer("❌ Xatolik yuz berdi.", show_alert=True)


@Client.on_callback_query(filters.regex("^vg_dashboard$"))
async def vg_dashboard_callback(client: Client, cq: CallbackQuery):
    """Return to VentoGuard dashboard."""
    uid = cq.from_user.id
    if not _has_session(uid):
        await cq.answer("❌ Avval akkauntni ulang.", show_alert=True)
        return
    
    from plugins.ventoguard import get_user_security_stats, get_global_stats
    
    try:
        user_stats = await get_user_security_stats(uid)
        global_stats = await get_global_stats()
        
        lines = [
            "🛡 **VentoGuard Xavfsizlik Paneli**\n",
            "📊 **Sizning statistikangiz:**",
            f"🔒 Ushlangan fayllar: {user_stats['caught_count']}",
            f"🗑 O'chirilgan fayllar: {user_stats['deleted_count']}",
            f"✅ Virus deb tasdiqlangan: {user_stats['confirmed_virus_count']}",
            f"📦 Tiklangan fayllar: {user_stats['restored_count']}",
            "",
            "🌍 **Global statistika:**",
            f"👊 Jami ushlangan: {global_stats['total_caught']}",
            f"🗑 Jami o'chirilgan: {global_stats['total_deleted']}",
            f"✅ Jami tasdiqlangan: {global_stats['total_confirmed']}",
            f"📦 Jami tiklangan: {global_stats['total_restored']}",
            f"👥 Foydalanuvchilar: {global_stats['total_users']}",
        ]
        
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("🔍 Xavfsizlik tekshiruvi", callback_data="vg_run_audit")],
            [InlineKeyboardButton("📦 Karantin tarixi", callback_data="vg_quarantine_history")],
            [InlineKeyboardButton("🔙 Bosh menyu", callback_data="menu_main")],
        ])
        
        await cq.message.edit_text("\n".join(lines), reply_markup=kb)
        await cq.answer()
        
    except Exception as e:
        logger.error(f"VentoGuard dashboard error for {uid}: {e}")
        await cq.answer("❌ Xatolik yuz berdi.", show_alert=True)


@Client.on_callback_query(filters.regex("^menu_personal_accountant$"))
async def menu_personal_accountant_callback(client: Client, cq: CallbackQuery):
    """Show personal accountant view from inline shortcut."""
    uid = cq.from_user.id
    if not _has_session(uid):
        await cq.answer("❌ Avval akkauntingizni ulang.", show_alert=True)
        return
    text, keyboard = await _accountant_view(uid)
    await cq.message.edit_text(text, reply_markup=keyboard)
    await cq.answer()


@Client.on_callback_query(filters.regex("^vg_quarantine_history$"))
async def vg_quarantine_history_callback(client: Client, cq: CallbackQuery):
    """Show quarantine history."""
    uid = cq.from_user.id
    if not _has_session(uid):
        await cq.answer("❌ Avval akkauntni ulang.", show_alert=True)
        return
    
    from plugins.ventoguard import get_quarantine_history
    
    try:
        history = await get_quarantine_history(uid, limit=10)
        
        if not history:
            text = "📦 **Karantin Tarixi**\n\nHozircha karantinda fayl yo'q."
        else:
            lines = ["📦 **Karantin Tarixi (oxirgi 10)**\n"]
            for item in history:
                status_emoji = "✅" if item["restored"] else ("🔒" if item["confirmed_virus"] else "⏳")
                file_size_kb = item["file_size"] / 1024 if item["file_size"] else 0
                size_str = f"{file_size_kb:.1f} KB" if file_size_kb < 1024 else f"{file_size_kb/1024:.1f} MB"
                lines.append(
                    f"{status_emoji} **#VG_{item['guard_id']}** - {item['file_name']}\n"
                    f"   {size_str} | {item['file_extension']}"
                )
            text = "\n".join(lines)
        
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Orqaga", callback_data="vg_dashboard")],
        ])
        
        await cq.message.edit_text(text, reply_markup=kb)
        await cq.answer()
        
    except Exception as e:
        logger.error(f"VentoGuard quarantine history error for {uid}: {e}")
        await cq.answer("❌ Xatolik yuz berdi.", show_alert=True)


@Client.on_callback_query(filters.regex("^vg_confirm_virus_(\\d+)$"))
async def vg_confirm_virus_callback(client: Client, cq: CallbackQuery):
    """Confirm virus callback."""
    uid = cq.from_user.id
    guard_id = int(cq.matches[0].group(1))
    
    from plugins.ventoguard import confirm_virus, get_archive_owner_id
    
    # Strict ownership guard: only the protected account owner (recipient) may confirm
    owner_id = await get_archive_owner_id(guard_id)
    if owner_id is None:
        await cq.answer("❌ Arxiv yozuvi topilmadi.", show_alert=True)
        return
    if uid != owner_id:
        await cq.answer("⛔️ Bu amal faqat faylni qabul qilgan akkaunt egasi uchun!", show_alert=True)
        return
    
    result = await confirm_virus(uid, guard_id)
    await cq.answer(result, show_alert=True)
    
    # Remove buttons
    await cq.message.edit_reply_markup(reply_markup=None)


@Client.on_callback_query(filters.regex("^vg_restore_file_(\\d+)$"))
async def vg_restore_file_callback(client: Client, cq: CallbackQuery):
    """Restore file callback."""
    uid = cq.from_user.id
    guard_id = int(cq.matches[0].group(1))
    
    from plugins.ventoguard import restore_archived_file, get_archive_owner_id
    
    # Strict ownership guard: only the protected account owner (recipient) may restore
    owner_id = await get_archive_owner_id(guard_id)
    if owner_id is None:
        await cq.answer("❌ Arxiv yozuvi topilmadi.", show_alert=True)
        return
    if uid != owner_id:
        await cq.answer("⛔️ Bu amal faqat faylni qabul qilgan akkaunt egasi uchun!", show_alert=True)
        return
    
    from session_manager import get_user_client
    
    try:
        user_client = await get_user_client(uid)
        result = await restore_archived_file(user_client, client, uid, guard_id)
        await cq.answer(result, show_alert=True)
        
        # Remove buttons
        await cq.message.edit_reply_markup(reply_markup=None)
        
    except Exception as e:
        logger.error(f"VentoGuard restore error for {uid}: {e}")
        await cq.answer("❌ Xatolik yuz berdi.", show_alert=True)


@Client.on_message(filters.group)
async def bot_group_message_handler(client: Client, message: Message):
    """Update group member count when bot receives messages in groups."""
    try:
        chat = message.chat
        if chat.type not in ("group", "supergroup"):
            return

        chat_id = chat.id
        # Update member count periodically (every message is too frequent, but we can throttle)
        # For now, update on every message - it's lightweight
        members_count = getattr(chat, "members_count", 0) or 0
        title = chat.title or "Noma'lum guruh"

        # Check if bot can send messages in this group
        can_send = True
        try:
            bot_member = await client.get_chat_member(chat_id, "me")
            if hasattr(bot_member, "privileges") and bot_member.privileges:
                can_send = getattr(bot_member.privileges, "can_send_messages", True)
        except Exception:
            pass

        await upsert_bot_group(chat_id, title, members_count, can_send)

    except Exception as e:
        logger.debug(f"bot_group_message_handler error: {e}")

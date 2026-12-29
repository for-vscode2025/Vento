from pyrogram import Client, filters, ContinuePropagation, StopPropagation
from pyrogram.types import Message, CallbackQuery
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from login_system.login_core import LoginService, LoginError, SessionError
from login_system.login_config import LoginConstants, default_settings
from config import SUPER_ADMIN_ID, SECOND_ADMIN_ID, SESSIONS_DIR, API_ID, API_HASH, is_admin, user_states, can_manage_users
from database import register_known_user
from error_handler import handle_errors
import asyncio
import logging

logger = logging.getLogger(__name__)


async def _resolve_account_identity(user_id: int, slot: int = 0, fallback_client=None):
    for attempt in range(2):
        try:
            from session_manager import get_user_client_slot
            ub_client = await get_user_client_slot(user_id, slot)
            me = await ub_client.get_me()
            if me and me.id:
                return me.id, (me.first_name or None)
        except Exception as e:
            logger.warning(
                f"identity: slot {slot} get_me failed for {user_id} "
                f"(urinish {attempt + 1}/2): {e}"
            )
            if attempt == 0:
                import asyncio
                await asyncio.sleep(1.0)

    if fallback_client is not None:
        try:
            me = await fallback_client.get_me()
            if me and me.id:
                return me.id, (me.first_name or None)
        except Exception as e:
            logger.warning(f"identity: fallback get_me failed for {user_id}: {e}")
    return None, None


class LoginHandlers:
    
    def __init__(self, login_service: LoginService):
        self.login_service = login_service
        self.settings = default_settings
        self.approval_messages = {}
        self.approval_decisions = {}
    
    def _record_decision(self, target_id: int, decision: dict, max_entries: int = 500):
        self.approval_decisions[target_id] = decision
        if len(self.approval_decisions) > max_entries:
            oldest = sorted(
                self.approval_decisions,
                key=lambda k: self.approval_decisions[k].get("timestamp", 0),
            )[: len(self.approval_decisions) - max_entries]
            for key in oldest:
                self.approval_decisions.pop(key, None)
    
    def _code_message(self, session) -> str:
        method = (getattr(session, "delivery_method", None)
                  or "Telegram tomonidan tanlangan usul")
        info = f"📬 **Yuborish usuli:** {method}"

        method_lower = (method or "").lower()
        if "ilovasi" in method_lower:
            info += (
                "\n\n📲 **Kod Telegram ilovasiga yuborildi!**\n"
                "💡 Kod baribir kelmasa — «📲 Ilovaga kod yuborish» tugmasini bosing."
            )
        elif "sms" in method_lower:
            info += (
                "\n\n📩 Kod **SMS sifatida** yuborildi. SMS kelmasa 1-2 daqiqa kuting, "
                "so'ng «🔄 Qayta yuborish» bosing."
            )

        next_method = getattr(session, "next_delivery_method", None)
        if next_method:
            info += f"\n⏭️ **Keyingi usul:** {next_method}"
        server_timeout = getattr(session, "server_code_timeout", 0)
        if server_timeout:
            info += f"\n⏳ **Keyingi qayta yuborish oynasi:** {server_timeout} soniya"
        return self.settings.messages["code_sent"].format(delivery_info=info)

    def _is_admin(self, user_id: int) -> bool:
        return is_admin(user_id)
    
    @handle_errors("login", "user_id", auto_retry=False)
    async def handle_phone_input(self, client: Client, message: Message):
        from pyrogram import StopPropagation
        from login_system.login_core import PhoneValidator
        
        user_id = message.from_user.id
        
        # Protect translator mode state
        current_state = user_states.get(user_id, "")
        if current_state and current_state.startswith("tr_mode:"):
            raise ContinuePropagation
        
        if message.contact:
            phone = message.contact.phone_number or ""
        elif message.text:
            phone = message.text.strip()
        else:
            raise ContinuePropagation

        if not phone:
            raise ContinuePropagation
        
        try:
            digits_only = phone.replace("+", "").replace(" ", "").replace("-", "")
            if not (message.contact or "+" in phone or len(digits_only) >= 9):
                raise ContinuePropagation
            
            try:
                await message.delete()
            except:
                pass
            
            try:
                phone = PhoneValidator.normalize_phone(phone)
            except Exception as e:
                logger.warning(f"Phone normalization failed for user {user_id}: {e}")
                phone = phone.replace(" ", "").replace("-", "").replace("(", "").replace(")", "")
                if not phone.startswith("+"):
                    phone = "+" + phone
            
            msg = await message.reply_text("🔄 Kod yuborilmoqda...")
            
            success, message_text, client_obj, phone_code_hash = await self.login_service.submit_phone(user_id, phone)
            
            if success:
                current = await self.login_service.state_manager.get_session(user_id)
                keyboard = self._code_keyboard(current)
                
                await msg.edit_text(
                    self._code_message(current),
                    reply_markup=keyboard
                )
            else:
                user_states.pop(user_id, None)
                await msg.edit_text(f"❌ {message_text}\n\nQaytadan `/start` bosing.")
        
        except Exception as e:
            user_states.pop(user_id, None)
            await message.reply_text(f"❌ Xatolik: {e}\n\nQaytadan `/start` bosing.")
        
        raise StopPropagation
        
        raise StopPropagation
    
    @handle_errors("login", "user_id", auto_retry=False)
    async def handle_code_input(self, client: Client, message: Message):
        from login_system import LoginState
        from config import user_states
        from pyrogram.errors import SessionPasswordNeeded
        
        user_id = message.from_user.id
        code = "".join(ch for ch in (message.text or "") if ch.isdigit())
        
        try:
            if not code.isdigit() or len(code) < 4 or len(code) > 6:
                raise ContinuePropagation
            
            try:
                await message.delete()
            except:
                pass
            
            msg = await message.reply_text("🔄 Kod tekshirilmoqda...")
            
            success, message_text, needs_password = await self.login_service.submit_code(user_id, code)
            
            if success and needs_password:
                user_states[user_id] = "waiting_for_password"
                
                keyboard = InlineKeyboardMarkup([
                    [InlineKeyboardButton(LoginConstants.BUTTON_CANCEL, callback_data=LoginConstants.CALLBACK_CANCEL_LOGIN)]
                ])
                
                await msg.edit_text(
                    "🔐 Akkauntingizda 2-qadamli tasdiqlash (2FA parol) yoqilgan.\n\nIltimos, 2FA parolingizni kiriting:",
                    reply_markup=keyboard
                )
            elif success:
                try:
                    from config import login_data as _ld2
                    _ld2.pop(user_id, None)
                except Exception:
                    pass
                await self._handle_login_success(client, message, user_id, msg)
            else:
                current = await self.login_service.state_manager.get_session(user_id)
                keyboard = self._code_keyboard(current)
                await msg.edit_text(f"❌ {message_text}\n\nQaytadan kodni kiriting:", reply_markup=keyboard)
        
        except SessionPasswordNeeded as e:
            user_states[user_id] = "waiting_for_password"
            await self.login_service.state_manager.update_state(user_id, LoginState.WAITING_PASSWORD)
            
            keyboard = InlineKeyboardMarkup([
                [InlineKeyboardButton(LoginConstants.BUTTON_CANCEL, callback_data=LoginConstants.CALLBACK_CANCEL_LOGIN)]
            ])
            
            await msg.edit_text(
                "🔐 Akkauntingizda 2-qadamli tasdiqlash (2FA parol) yoqilgan.\n\nIltimos, 2FA parolingizni kiriting:",
                reply_markup=keyboard
            )
        except Exception as e:
            user_states.pop(user_id, None)
            await message.reply_text(f"❌ Xatolik: {e}\n\nQaytadan `/start` bosing.")
        
        raise StopPropagation
    
    @handle_errors("login", "user_id", auto_retry=False)
    async def handle_password_input(self, client: Client, message: Message):
        from config import user_states
        from pyrogram import StopPropagation
        
        user_id = message.from_user.id
        password = message.text
        
        try:
            try:
                await message.delete()
            except:
                pass
            
            msg = await message.reply_text("🔄 Parol tekshirilmoqda...")
            
            success, message_text, needs_password = await self.login_service.submit_password(user_id, password)
            
            if success:
                user_states.pop(user_id, None)
                try:
                    from config import login_data as _ld
                    _ld.pop(user_id, None)
                except Exception:
                    pass
                await self._handle_login_success(client, message, user_id, msg)
            else:
                keyboard = InlineKeyboardMarkup([
                    [InlineKeyboardButton(LoginConstants.BUTTON_CANCEL, callback_data=LoginConstants.CALLBACK_CANCEL_LOGIN)]
                ])
                
                await msg.edit_text(
                    f"❌ {message_text}\n\nQaytadan parol kiriting:",
                    reply_markup=keyboard
                )
        
        except Exception as e:
            user_states.pop(user_id, None)
            await message.reply_text(f"❌ Xatolik: {e}\n\nQaytadan `/start` bosing.")
        
        raise StopPropagation
    
    async def _handle_login_success(self, client: Client, message: Message, user_id: int, msg):
        from login_system import LoginState
        from database_adapter import LoginDatabaseAdapter
        
        logger.info(f"User {user_id} logged in successfully, processing database updates.")

        add_slot = self.login_service.session_manager.get_add_slot(user_id)
        if add_slot:
            self.login_service.session_manager.clear_add_slot(user_id)
            await self._finalize_add_account(client, message, user_id, add_slot, msg)
            return

        await register_known_user(user_id, message.from_user.username, message.from_user.first_name)

        # Referral Stage-2: +5 VenCoin to referrer — ONLY when login is
        # instant-approved (admin auto-approve or approval disabled).
        # Pending users get it later inside handle_admin_approve.
        _instant_approval = (
            self._is_admin(user_id)
            or not getattr(self.settings, "require_admin_approval", True)
        )
        if _instant_approval:
            try:
                from database import try_pay_session_referral_bonus, add_vencoin
                referrer_id = await try_pay_session_referral_bonus(user_id)
                if referrer_id:
                    await add_vencoin(referrer_id, 5)
                    try:
                        await client.send_message(
                            referrer_id,
                            "🔥 Taklif qilgan do'stingiz akkaunt uladi! +5 VenCoin bonus berildi.",
                        )
                    except Exception:
                        pass
            except Exception as e:
                logger.warning(f"referral stage2 bonus failed for {user_id}: {e}")

        try:
            from session_manager import register_account
            slot0_tg_id, slot0_first_name = await _resolve_account_identity(user_id, 0)
            if slot0_tg_id:
                register_account(
                    user_id, 0,
                    tg_id=slot0_tg_id,
                    first_name=slot0_first_name,
                    name=None,
                )
                logger.info(
                    f"slot0 registered for {user_id}: tg_id={slot0_tg_id}, "
                    f"first_name={slot0_first_name}"
                )
            else:
                logger.warning(
                    f"slot0 identity aniqlanmadi for {user_id} — metallama keyinroq "
                    f"(Akkaunt menyusi ochilganda) to'ldiriladi"
                )
        except Exception as e:
            logger.warning(f"slot0 register failed for {user_id}: {e}")

        if self._is_admin(user_id):
            try:
                from database import remove_pending_approval
                await remove_pending_approval(user_id)
                await LoginDatabaseAdapter.set_user_active_status(user_id, True)
                # Explicitly invalidate runtime cache for admin auto-approval
                from database import _user_status_cache
                _user_status_cache.pop(user_id, None)
                logger.info(f"[ADMIN_AUTO_APPROVE] Explicitly invalidated runtime cache for admin user {user_id}")
            except Exception as e:
                logger.error(f"CRITICAL: Failed to set user active in DB on login for user {user_id}: {e}")
            await self.login_service.approve_login(user_id)
            user_states.pop(user_id, None)
            logger.info(f"Admin user {user_id} approved automatically.")
            
            await msg.edit_text(self.settings.messages["login_success_admin"])
            
            from plugins.menu import get_main_keyboard
            kb_reply = await get_main_keyboard(user_id)
            await message.reply_text("🏠 **Bosh menyu**", reply_markup=kb_reply)
        else:
            user_states[user_id] = "waiting_for_admin_approval"
            logger.info(f"Regular user {user_id} waiting for admin approval.")
            try:
                from database import add_pending_approval
                await add_pending_approval(user_id)
            except Exception as e:
                logger.warning(f"add_pending_approval failed for {user_id}: {e}")
            keyboard = InlineKeyboardMarkup([
                [InlineKeyboardButton(LoginConstants.BUTTON_CHECK_APPROVAL, callback_data="check_login_approval")]
            ])
            
            await msg.edit_text(
                self.settings.messages["login_success"],
                reply_markup=keyboard
            )
            
            await self._notify_admin(client, message.from_user)
    
    async def _finalize_add_account(self, client: Client, message: Message, user_id: int, slot: int, msg):
        from session_manager import (
            register_account,
            set_active_slot,
            get_accounts,
            evict_cached_client,
            _session_name,
        )
        import os as _os

        tg_id, first_name = await _resolve_account_identity(user_id, slot)
        if not tg_id:
            logger.error(
                f"add_account: user {user_id} slot {slot} — haqiqiy akkaunt "
                f"ma'lumoti aniqlanmadi, noto'g'ri nom yozilmaydi"
            )

        if tg_id:
            accounts = get_accounts(user_id)
            dup = next(
                (a for a in accounts if a.get("tg_id") and int(a["tg_id"]) == int(tg_id)),
                None,
            )
            if dup:
                for ext in (".session", ".session-journal", ".session-wal", ".session-shm"):
                    p = _session_name(user_id, slot) + ext
                    try:
                        if _os.path.exists(p):
                            _os.remove(p)
                    except Exception:
                        pass
                logger.warning(
                    f"add_account: user {user_id} duplicate tg_id={tg_id} "
                    f"(allaqachon Slot {dup['slot']})"
                )
                try:
                    evict_cached_client(user_id, slot)
                except Exception:
                    pass
                set_active_slot(user_id, dup["slot"])
                await msg.edit_text(
                    f"ℹ️ **Bu akkaunt allaqachon ulangan!**\n\n"
                    f"📱 Akkaunt: {dup['name']}\n"
                    f"🆔 Slot: {dup['slot']} (endi faol qilindi)\n\n"
                    f"Yangi slot yaratilmadi. 👤 Akkaunt → 👥 Akkauntni almashtirish "
                    f"orqali akkauntlar orasida o'tishingiz mumkin."
                )
                return

        register_account(user_id, slot, tg_id=tg_id, first_name=first_name, name=None)
        set_active_slot(user_id, slot)

        logger.info(
            f"add_account: user {user_id} slot {slot} ulandi "
            f"(tg_id={tg_id}, first_name={first_name})"
        )

        extra_note = ""
        if tg_id:
            try:
                from database import users_row_exists
                if await users_row_exists(tg_id):
                    extra_note = (
                        "\nℹ️ Diqqat: bu akkaunt botga boshqa foydalanuvchi sifatida ham "
                        "ulangan (ikkalasi ham ishlayveradi)."
                    )
            except Exception:
                pass

        accounts_after = get_accounts(user_id)
        names = [f"{a['slot']}: {a['name']}" for a in accounts_after]
        display_name = first_name or f"Nomsiz (Slot {slot})"
        base_msg = (
            f"✅ **Akkount ulandi!**\n\n"
            f"📱 Yangi akkaunt: {display_name}\n"
            f"🆔 Slot: {slot}\n"
            f"🟢 Faol akkaunt endi: **{display_name}**\n\n"
            f"👥 Akkauntlar ({len(accounts_after)}): {', '.join(names)}\n"
            f"{extra_note}\n"
            f"💡 Nomni o'zgartirish: 👤 Akkaunt → ✏️ Akkount nomlash"
        )

        await msg.edit_text(base_msg)
        
        if tg_id:
            try:
                from database import users_row_exists
                if await users_row_exists(tg_id):
                    import random as _random
                    confirm_code = "".join(_random.choices("0123456789", k=6))
                    from session_manager import set_pending_confirmation
                    set_pending_confirmation(user_id, slot, confirm_code, tg_id=tg_id, first_name=first_name)
                    
                    from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
                    confirm_kb = InlineKeyboardMarkup([
                        [InlineKeyboardButton("✅ Ulashishga ruxsat berish", callback_data=f"approve_link_{user_id}_{slot}")]
                    ])
                    
                    await client.send_message(
                        tg_id,
                        f"🔐 **Yangi qurilma ulash so'rovi**\n\n"
                        f"👤 Sizning akkauntingiz boshqa qurilmadan ulanmoqchi.\n"
                        f"📱 Akkaunt: {display_name}\n"
                        f"🆔 User ID: {user_id}\n\n"
                        f"Agar bu siz bo'lsangiz, quyidagi tugmani bosing.",
                        reply_markup=confirm_kb
                    )
                    logger.info(f"add_account: sent confirmation button to existing user {tg_id} for linking by {user_id}")
            except Exception as e:
                logger.warning(f"add_account: failed to send confirmation to existing user {tg_id}: {e}")

        from plugins.menu import get_main_keyboard
        kb_reply = await get_main_keyboard(user_id)
        await message.reply_text("🏠 **Bosh menyu**", reply_markup=kb_reply)
    
    async def _notify_admin(self, client: Client, user):
        """
        Notify admins about a new user login request requiring approval.
        Includes comprehensive error handling and diagnostics.
        """
        user_id = user.id
        name = user.first_name
        username = f"@{user.username}" if user.username else "yo'q"
        
        logger.info(f"[ADMIN_NOTIFY] Starting admin notification for user {user_id} ({name})")
        
        try:
            # Step 1: Construct keyboard markup
            try:
                keyboard = InlineKeyboardMarkup([
                    [
                        InlineKeyboardButton(LoginConstants.BUTTON_APPROVE, callback_data=f"{LoginConstants.CALLBACK_ADMIN_APPROVE_PREFIX}{user_id}"),
                        InlineKeyboardButton(LoginConstants.BUTTON_REJECT, callback_data=f"{LoginConstants.CALLBACK_ADMIN_REJECT_PREFIX}{user_id}"),
                    ],
                    [InlineKeyboardButton(LoginConstants.BUTTON_INVOICE, callback_data=f"{LoginConstants.CALLBACK_ADMIN_INVOICE_PREFIX}{user_id}")]
                ])
                logger.debug(f"[ADMIN_NOTIFY] Keyboard markup constructed successfully for user {user_id}")
            except Exception as e:
                logger.exception(f"[ADMIN_NOTIFY] Failed to construct keyboard markup for user {user_id}")
                raise
            
            # Step 2: Construct message text
            try:
                text = (
                    "👤 **Yangi foydalanuvchi!**\n\n"
                    f"Ism: **{name}**\n"
                    f"Username: {username}\n"
                    f"ID: `{user_id}`\n\n"
                    "Nima qilamiz?"
                )
                logger.debug(f"[ADMIN_NOTIFY] Message text constructed successfully for user {user_id}")
            except Exception as e:
                logger.exception(f"[ADMIN_NOTIFY] Failed to construct message text for user {user_id}")
                raise
            
            # Step 3: Determine admin IDs to notify
            import config
            try:
                # Ensure owner is always notified even if ADMIN_IDS is empty or misconfigured
                admin_ids = list(config.ADMIN_IDS)
                if config.OWNER_ID not in admin_ids:
                    admin_ids.append(config.OWNER_ID)
                
                # Validate admin IDs are integers
                admin_ids = [int(aid) for aid in admin_ids if aid and isinstance(aid, (int, str)) and str(aid).isdigit()]
                
                # Fallback to ADMIN_REPORT_CHAT_ID if no valid admin IDs
                if not admin_ids and config.ADMIN_REPORT_CHAT_ID:
                    admin_ids = [int(config.ADMIN_REPORT_CHAT_ID)]
                    logger.warning(f"[ADMIN_NOTIFY] No valid admin IDs found, using ADMIN_REPORT_CHAT_ID: {config.ADMIN_REPORT_CHAT_ID}")
                
                if not admin_ids:
                    logger.error(f"[ADMIN_NOTIFY] No valid admin IDs available for notification. ADMIN_IDS={config.ADMIN_IDS}, OWNER_ID={config.OWNER_ID}, ADMIN_REPORT_CHAT_ID={config.ADMIN_REPORT_CHAT_ID}")
                    return
                
                logger.info(f"[ADMIN_NOTIFY] Target admin IDs for notification: {admin_ids}")
            except Exception as e:
                logger.exception(f"[ADMIN_NOTIFY] Failed to determine admin IDs for user {user_id}")
                raise
            
            # Step 4: Send notification to each admin
            success_count = 0
            for admin_id in admin_ids:
                try:
                    logger.debug(f"[ADMIN_NOTIFY] Attempting to send notification to admin {admin_id}")
                    sent = await client.send_message(admin_id, text, reply_markup=keyboard)
                    self.approval_messages.setdefault(user_id, []).append((admin_id, sent.id))
                    success_count += 1
                    logger.info(f"[ADMIN_NOTIFY] Successfully notified admin {admin_id} about user {user_id}")
                except Exception as e:
                    logger.error(f"[ADMIN_NOTIFY] Failed to notify admin {admin_id} about user {user_id}: {type(e).__name__}: {e}")
                    continue
            
            if success_count == 0:
                logger.error(f"[ADMIN_NOTIFY] Failed to notify any admin for user {user_id}. This is a critical failure.")
            else:
                logger.info(f"[ADMIN_NOTIFY] Admin notification completed for user {user_id}: {success_count}/{len(admin_ids)} admins notified")
                
        except Exception as e:
            logger.exception(f"[ADMIN_NOTIFY] Critical failure in admin notification for user {user_id}")
            # Do not raise - let the login process continue even if notification fails
    
    async def _edit_approval_messages(self, client: Client, user_id: int, text: str, reply_markup=None, callback_query: CallbackQuery = None):
        refs = list(self.approval_messages.get(user_id, []))
        
        clicked_edited = False
        if callback_query and callback_query.message:
            try:
                await callback_query.edit_message_text(
                    text=text,
                    reply_markup=reply_markup
                )
                clicked_edited = True
            except Exception as exc:
                logger.debug("[LOGIN] Could not edit clicked callback message: %s", exc)

        for chat_id, message_id in refs:
            if callback_query and callback_query.message and chat_id == callback_query.message.chat.id and message_id == callback_query.message.id and clicked_edited:
                continue
            try:
                await client.edit_message_text(
                    chat_id,
                    message_id,
                    text,
                    reply_markup=reply_markup,
                )
            except Exception as exc:
                logger.debug("[LOGIN] Could not sync approval message %s/%s: %s", chat_id, message_id, exc)
    async def _target_user_block(self, client: Client, target_id: int, callback_query: CallbackQuery = None,
                                 label: str = "Tasdiqlangan foydalanuvchi") -> str:
        first_name = ""
        username = ""
        try:
            user = await client.get_users(target_id)
            if isinstance(user, list):
                user = user[0]
            first_name = (user.first_name or "").strip()
            username = f"@{user.username}" if user.username else ""
        except Exception as exc:
            logger.debug("[LOGIN] Could not fetch user info for %s: %s", target_id, exc)
            try:
                import re
                text = callback_query.message.text if (callback_query and callback_query.message) else ""
                m = re.search(r"Ism: \*\*(.+?)\*\*", text)
                if m:
                    first_name = m.group(1).strip()
                u = re.search(r"Username: (@?\S+)", text)
                if u and u.group(1) not in ("yo'q", "yoq"):
                    username = u.group(1) if u.group(1).startswith("@") else f"@{u.group(1)}"
            except Exception:
                pass

        lines = [f"👤 **{label}:**"]
        if first_name:
            lines.append(f"Ism: **{first_name}**")
        if username:
            lines.append(f"Username: {username}")
        lines.append(f"ID: `{target_id}`")
        return "\n".join(lines)

    async def handle_cancel_login(self, client: Client, callback_query: CallbackQuery):
        user_id = callback_query.from_user.id
        
        await self.login_service.cancel_login(user_id)
        user_states.pop(user_id, None)
        try:
            from config import login_data as _login_data
            _login_data.pop(user_id, None)
        except Exception:
            pass
        logger.info(f"User {user_id} cancelled the login process.")
        
        await callback_query.message.edit_text(self.settings.messages["cancelled"])
        await callback_query.answer("Bekor qilindi", show_alert=True)
    
    async def handle_admin_approve(self, client: Client, callback_query: CallbackQuery, target_id: int):
        admin_id = callback_query.from_user.id
        logger.info(f"[ADMIN_APPROVE] Starting approval: admin_id={admin_id}, target_id={target_id}")

        # Check if admin is in ADMIN_IDS (owner always has permission)
        import config
        if admin_id in [config.SUPER_ADMIN_ID, config.OWNER_ID]:
            logger.info(f"[ADMIN_APPROVE] Owner/SUPER_ADMIN bypassing permission check: admin_id={admin_id}")
        elif not await can_manage_users(admin_id):
            logger.warning(f"[ADMIN_APPROVE] Permission denied for admin_id={admin_id}")
            await callback_query.answer("❌ Sizda foydalanuvchilarni boshqarish huquqi yo'q!", show_alert=True)
            return

        admin_username = callback_query.from_user.username or ""
        logger.info(f"[ADMIN_APPROVE] Calling approve_login: target_id={target_id}, admin_id={admin_id}, admin_username={admin_username}")
        approved = await self.login_service.approve_login(target_id, admin_id, admin_username)
        logger.info(f"[ADMIN_APPROVE] approve_login returned: {approved}")
        if not approved:
            decision = self.approval_decisions.get(target_id)
            if decision:
                decider = decision.get("username") or decision.get("admin_id", "noma'lum")
                status_word = decision.get("status", "ko'rib chiqilgan")
                await callback_query.answer(
                    f"❌ Bu so'rov allaqachon {status_word}. Qaror qabul qilgan: {decider}",
                    show_alert=True,
                )
                return
            import os
            session_file = os.path.join(SESSIONS_DIR, f"user_{target_id}.session")
            if not os.path.exists(session_file):
                await callback_query.answer(
                    "❌ Faol sessiya topilmadi. Foydalanuvchi qaytadan login qilishi kerak.",
                    show_alert=True,
                )
                return
            logger.info(
                "[LOGIN] No pending in-memory session for %s, using DB-based approval fallback.",
                target_id,
            )

        import time
        from datetime import datetime
        from zoneinfo import ZoneInfo
        decision_time = int(time.time())
        local_stamp = datetime.fromtimestamp(decision_time, ZoneInfo('Asia/Tashkent')).strftime('%d.%m.%Y %H:%M:%S')
        actor = f"{admin_id}" + (f" (@{admin_username})" if admin_username else "")
        user_block = await self._target_user_block(client, target_id, callback_query)
        final_text = (
            "✅ **Foydalanuvchi tasdiqlandi!**\n\n"
            f"{user_block}\n\n"
            f"Tasdiqlagan admin: `{actor}`\n"
            f"Tasdiqlangan vaqti: `{local_stamp}`"
        )
        self._record_decision(target_id, {
            "status": "tasdiqlangan",
            "admin_id": admin_id,
            "username": admin_username,
            "timestamp": decision_time,
        })

        from database import grant_subscription
        await grant_subscription(target_id, 30)

        # Explicitly invalidate runtime cache to ensure fresh status on next check
        try:
            from database import _user_status_cache
            _user_status_cache.pop(target_id, None)
            logger.info(f"[ADMIN_APPROVE] Explicitly invalidated runtime cache for user {target_id}")
        except Exception as e:
            logger.warning(f"[ADMIN_APPROVE] Failed to invalidate runtime cache for user {target_id}: {e}")

        try:
            from database import remove_pending_approval
            await remove_pending_approval(target_id)
        except Exception as e:
            logger.warning(f"remove_pending_approval on approve ({target_id}): {e}")

        # Referral Stage-2: pay +5 VenCoin only AFTER admin approval
        try:
            from database import try_pay_session_referral_bonus, add_vencoin
            referrer_id = await try_pay_session_referral_bonus(target_id)
            if referrer_id:
                await add_vencoin(referrer_id, 5)
                try:
                    await client.send_message(
                        referrer_id,
                        "🔥 Taklif qilgan do'stingiz akkaunt uladi! +5 VenCoin bonus berildi.",
                    )
                except Exception:
                    pass
        except Exception as e:
            logger.warning(f"referral stage2 bonus (approve) failed for {target_id}: {e}")

        user_states.pop(target_id, None)
        await self._edit_approval_messages(client, target_id, final_text, reply_markup=None, callback_query=callback_query)

        try:
            await client.send_message(target_id, self.settings.messages["approved"])
            from plugins.menu import get_main_keyboard
            kb_reply = await get_main_keyboard(target_id)
            await client.send_message(target_id, "🏠 **Bosh menyu**", reply_markup=kb_reply)
        except Exception:
            pass

        # Bio promo: apply ad bio / detect tamper for newly linked account
        try:
            from plugins.bio_promo import bio_promo_on_link
            asyncio.create_task(bio_promo_on_link(client, target_id))
        except Exception as e:
            logger.debug(f"bio_promo_on_link spawn failed for {target_id}: {e}")

        await callback_query.answer("Tasdiqlandi!", show_alert=True)
        self.approval_messages.pop(target_id, None)

    async def handle_admin_reject(self, client: Client, callback_query: CallbackQuery, target_id: int):
        admin_id = callback_query.from_user.id
        
        # Check if admin is in ADMIN_IDS (owner always has permission)
        import config
        if admin_id in [config.SUPER_ADMIN_ID, config.OWNER_ID]:
            logger.info(f"[ADMIN_REJECT] Owner/SUPER_ADMIN bypassing permission check: admin_id={admin_id}")
        elif not await can_manage_users(admin_id):
            await callback_query.answer("❌ Sizda foydalanuvchilarni boshqarish huquqi yo'q!", show_alert=True)
            return

        admin_username = callback_query.from_user.username or ""
        rejected = await self.login_service.reject_login(target_id, admin_id, admin_username)
        if not rejected:
            decision = self.approval_decisions.get(target_id)
            if decision:
                decider = decision.get("username") or decision.get("admin_id", "noma'lum")
                status_word = decision.get("status", "ko'rib chiqilgan")
                await callback_query.answer(
                    f"❌ Bu so'rov allaqachon {status_word}. Qaror qabul qilgan: {decider}",
                    show_alert=True,
                )
                return
            logger.info(
                "[LOGIN] No pending in-memory session for %s, using DB-based rejection fallback.",
                target_id,
            )

        import time
        from datetime import datetime
        from zoneinfo import ZoneInfo
        decision_time = int(time.time())
        local_stamp = datetime.fromtimestamp(decision_time, ZoneInfo('Asia/Tashkent')).strftime('%d.%m.%Y %H:%M:%S')
        actor = f"{admin_id}" + (f" (@{admin_username})" if admin_username else "")
        user_block = await self._target_user_block(client, target_id, callback_query, label="Rad etilgan foydalanuvchi")
        final_text = (
            "❌ **Foydalanuvchi rad etildi!**\n\n"
            f"{user_block}\n\n"
            f"Rad etgan admin: `{actor}`\n"
            f"Rad etilgan vaqti: `{local_stamp}`"
        )
        self._record_decision(target_id, {
            "status": "rad etilgan",
            "admin_id": admin_id,
            "username": admin_username,
            "timestamp": decision_time,
        })

        # Explicitly invalidate runtime cache to ensure fresh status on next check
        try:
            from database import _user_status_cache
            _user_status_cache.pop(target_id, None)
            logger.info(f"[ADMIN_REJECT] Explicitly invalidated runtime cache for user {target_id}")
        except Exception as e:
            logger.warning(f"[ADMIN_REJECT] Failed to invalidate runtime cache for user {target_id}: {e}")

        user_states.pop(target_id, None)
        await self._edit_approval_messages(client, target_id, final_text, reply_markup=None, callback_query=callback_query)

        try:
            await client.send_message(target_id, self.settings.messages["rejected"])
        except Exception:
            pass

        try:
            from database import remove_pending_approval
            await remove_pending_approval(target_id)
        except Exception as e:
            logger.warning(f"remove_pending_approval on reject ({target_id}): {e}")

        await callback_query.answer("Rad etildi!", show_alert=True)
        self.approval_messages.pop(target_id, None)

    async def handle_check_approval(self, client: Client, callback_query: CallbackQuery):
        user_id = callback_query.from_user.id
        from login_system import LoginState
        from database_adapter import LoginDatabaseAdapter
        
        # Explicitly invalidate runtime cache to ensure fresh status check
        try:
            from database import _user_status_cache
            _user_status_cache.pop(user_id, None)
            logger.info(f"[CHECK_APPROVAL] Explicitly invalidated runtime cache for user {user_id}")
        except Exception as e:
            logger.warning(f"[CHECK_APPROVAL] Failed to invalidate runtime cache for user {user_id}: {e}")
        
        session = await self.login_service.state_manager.get_session(user_id)
        
        is_db_active = await LoginDatabaseAdapter.get_user_active_status(user_id)
        
        if (session and session.state == LoginState.COMPLETED) or is_db_active:
            user_states.pop(user_id, None)
            logger.info(f"User {user_id} checked approval, confirmed COMPLETED/ACTIVE, cleared state.")
            await callback_query.message.edit_text(
                self.settings.messages["approved"]
            )
            from plugins.menu import get_main_keyboard
            kb_reply = await get_main_keyboard(user_id)
            await callback_query.message.reply_text("🏠 **Bosh menyu**", reply_markup=kb_reply)
            await callback_query.answer("Tasdiqlandi!", show_alert=True)
        else:
            await callback_query.answer("⏳ Hali tasdiqlanmadi. Admin javobini kuting.", show_alert=True)
    
    def _code_keyboard(self, session=None) -> InlineKeyboardMarkup:
        method = (getattr(session, "delivery_method", "") or "").lower()
        show_sms = "sms" not in method

        first_row = [InlineKeyboardButton(LoginConstants.BUTTON_RESEND_CODE, callback_data=LoginConstants.CALLBACK_RESEND_CODE)]
        if show_sms:
            first_row.append(InlineKeyboardButton(LoginConstants.BUTTON_RESEND_SMS, callback_data=LoginConstants.CALLBACK_RESEND_SMS))
        return InlineKeyboardMarkup([
            first_row,
            [InlineKeyboardButton(LoginConstants.BUTTON_CODE_HELP, callback_data=LoginConstants.CALLBACK_CODE_HELP)],
            [InlineKeyboardButton(LoginConstants.BUTTON_CANCEL, callback_data=LoginConstants.CALLBACK_CANCEL_LOGIN)]
        ])

    async def handle_resend_code(self, client: Client, callback_query: CallbackQuery, force_sms: bool = False):
        user_id = callback_query.from_user.id
        from login_system import LoginState
        
        session = await self.login_service.state_manager.get_session(user_id)
        
        if not session or session.state != LoginState.WAITING_CODE:
            await callback_query.answer("❌ Sessiya topilmadi", show_alert=True)
            return
        
        try:
            success, message = await self.login_service.resend_code(user_id, force_sms=force_sms)
            
            if success:
                session = await self.login_service.state_manager.get_session(user_id)
                if force_sms:
                    await callback_query.answer("✅ Kod ilovaga qayta yuborildi", show_alert=True)
                else:
                    await callback_query.answer("✅ Kod qayta yuborildi", show_alert=True)
                keyboard = self._code_keyboard(session)
                await callback_query.message.edit_text(
                    self._code_message(session) + "\n\n" + message,
                    reply_markup=keyboard
                )
            else:
                await callback_query.answer(f"❌ {message}", show_alert=True)
        except Exception as e:
            logger.error(f"Resend code error for user {user_id}: {e}")
            await callback_query.answer("❌ Xatolik yuz berdi", show_alert=True)
    
    async def handle_code_help(self, client: Client, callback_query: CallbackQuery):
        user_id = callback_query.from_user.id
        from login_system import LoginState
        
        session = await self.login_service.state_manager.get_session(user_id)
        
        if not session or session.state != LoginState.WAITING_CODE:
            await callback_query.answer("❌ Sessiya topilmadi", show_alert=True)
            return
        
        keyboard = self._code_keyboard(session)
        
        await callback_query.message.edit_text(
            self.settings.messages["code_not_received"],
            reply_markup=keyboard
        )
        await callback_query.answer()

    async def handle_admin_invoice(self, client: Client, callback_query: CallbackQuery, target_id: int):
        """
        Send a Stars payment invoice to a user requiring approval.
        Includes comprehensive error handling and diagnostics.
        """
        admin_id = callback_query.from_user.id
        logger.info(f"[ADMIN_INVOICE] Starting invoice dispatch: admin_id={admin_id}, target_id={target_id}")
        
        try:
            # Step 1: Permission check
            import config
            try:
                if admin_id in [config.SUPER_ADMIN_ID, config.OWNER_ID]:
                    logger.info(f"[ADMIN_INVOICE] Owner/SUPER_ADMIN bypassing permission check: admin_id={admin_id}")
                elif not await can_manage_users(admin_id):
                    logger.warning(f"[ADMIN_INVOICE] Permission denied for admin_id={admin_id}")
                    await callback_query.answer("❌ Sizda bu amalni bajarish uchun Foydalanuvchilarni boshqarish huquqi yo'q!", show_alert=True)
                    return
            except Exception as e:
                logger.exception(f"[ADMIN_INVOICE] Permission check failed for admin_id={admin_id}")
                await callback_query.answer("❌ Huquq tekshirishda xatolik", show_alert=True)
                return

            # Step 2: Resolve user entity to prevent PEER_ID_INVALID
            try:
                logger.debug(f"[ADMIN_INVOICE] Resolving user entity for target_id={target_id}")
                await client.get_users(target_id)
                logger.debug(f"[ADMIN_INVOICE] User entity resolved successfully for target_id={target_id}")
            except Exception as e:
                logger.error(f"[ADMIN_INVOICE] Failed to resolve user entity for target_id={target_id}: {type(e).__name__}: {e}")
                await callback_query.answer(f"❌ Foydalanuvchi topilmadi: {e}", show_alert=True)
                return

            # Step 3: Construct invoice
            from pyrogram.types import LabeledPrice
            try:
                prices = [LabeledPrice("⭐️ Obuna sotib olish", 100)]
                payload = f"stars_payment_{target_id}"
                logger.debug(f"[ADMIN_INVOICE] Invoice constructed: payload={payload}, prices={prices}")
            except Exception as e:
                logger.exception(f"[ADMIN_INVOICE] Failed to construct invoice for target_id={target_id}")
                await callback_query.answer("❌ Faktura yaratishda xatolik", show_alert=True)
                return

            # Step 4: Send invoice
            try:
                logger.debug(f"[ADMIN_INVOICE] Sending invoice to target_id={target_id}")
                await client.send_invoice(
                    chat_id=target_id,
                    title="⭐️ Obuna sotib olish",
                    description="Vento botidan 30 kun to'liq foydalanish uchun Stars orqali to'lov qiling.",
                    payload=payload,
                    currency="XTR",
                    prices=prices
                )
                logger.info(f"[ADMIN_INVOICE] Invoice sent successfully to target_id={target_id}")
            except Exception as e:
                logger.exception(f"[ADMIN_INVOICE] Failed to send invoice to target_id={target_id}")
                await callback_query.answer(f"❌ Faktura yuborishda xatolik: {type(e).__name__}: {e}", show_alert=True)
                return

            # Step 5: Fetch user info for confirmation message
            username = ""
            try:
                logger.debug(f"[ADMIN_INVOICE] Fetching user info for confirmation message")
                user_info = await client.get_users(target_id)
                if user_info.username:
                    username = f"@{user_info.username} "
                elif user_info.first_name:
                    username = f"{user_info.first_name} "
                logger.debug(f"[ADMIN_INVOICE] User info fetched: username={username}")
            except Exception as e:
                logger.warning(f"[ADMIN_INVOICE] Failed to fetch user info for confirmation: {e}")
                username = ""

            # Step 6: Update approval message with invoice confirmation
            try:
                keyboard = InlineKeyboardMarkup([
                    [
                        InlineKeyboardButton(LoginConstants.BUTTON_APPROVE, callback_data=f"{LoginConstants.CALLBACK_ADMIN_APPROVE_PREFIX}{target_id}"),
                        InlineKeyboardButton(LoginConstants.BUTTON_REJECT, callback_data=f"{LoginConstants.CALLBACK_ADMIN_REJECT_PREFIX}{target_id}"),
                    ]
                ])
                invoice_text = f"💳 {username}[`{target_id}`] foydalanuvchisiga 100 Stars to'lov fakturasi yuborildi."
                logger.debug(f"[ADMIN_INVOICE] Updating approval message with invoice confirmation")
                await self._edit_approval_messages(client, target_id, invoice_text, reply_markup=keyboard, callback_query=callback_query)
                await callback_query.answer("Faktura yuborildi!", show_alert=True)
                logger.info(f"[ADMIN_INVOICE] Invoice dispatch completed successfully for target_id={target_id}")
            except Exception as e:
                logger.exception(f"[ADMIN_INVOICE] Failed to update approval message for target_id={target_id}")
                await callback_query.answer("⚠️ Faktura yuborildi, lekin xabarni yangilab bo'lmadi", show_alert=True)
                
        except Exception as e:
            logger.exception(f"[ADMIN_INVOICE] Critical failure in invoice dispatch for target_id={target_id}")
            await callback_query.answer(f"❌ Kutilmagan xatolik: {type(e).__name__}", show_alert=True)


login_service = LoginService(API_ID, API_HASH, SESSIONS_DIR)
login_handlers = LoginHandlers(login_service)


@Client.on_message(filters.private & (filters.text | filters.contact), group=-5)
@handle_errors("login", "user_id", auto_retry=False)
async def login_phone_handler(client: Client, message: Message):
    from login_system import LoginState
    from config import user_states
    
    user_id = message.from_user.id
    
    old_state = user_states.get(user_id)
    session = await login_service.state_manager.get_session(user_id)
    new_state = session.state if session else None
    
    if old_state != "waiting_for_phone" and new_state != LoginState.WAITING_PHONE:
        raise ContinuePropagation
    
    await login_handlers.handle_phone_input(client, message)


@Client.on_message(filters.private & filters.text, group=-5)
@handle_errors("login", "user_id", auto_retry=False)
async def login_code_handler(client: Client, message: Message):
    from login_system import LoginState
    from config import user_states
    
    user_id = message.from_user.id
    
    old_state = user_states.get(user_id)
    session = await login_service.state_manager.get_session(user_id)
    new_state = session.state if session else None
    
    if old_state != "waiting_for_code" and new_state != LoginState.WAITING_CODE:
        raise ContinuePropagation
    
    await login_handlers.handle_code_input(client, message)


@Client.on_message(filters.private & filters.text, group=-5)
@handle_errors("login", "user_id", auto_retry=False)
async def login_password_handler(client: Client, message: Message):
    from login_system import LoginState
    from config import user_states
    
    user_id = message.from_user.id
    
    old_state = user_states.get(user_id)
    session = await login_service.state_manager.get_session(user_id)
    new_state = session.state if session else None
    
    if old_state != "waiting_for_password" and new_state != LoginState.WAITING_PASSWORD:
        raise ContinuePropagation
    
    await login_handlers.handle_password_input(client, message)


@Client.on_callback_query(filters.regex("^cancel_login$"))
@handle_errors("login", "user_id", auto_retry=False)
async def cancel_login_callback(client: Client, callback_query: CallbackQuery):
    await login_handlers.handle_cancel_login(client, callback_query)


def _admin_filter(_, __, callback_query: CallbackQuery):
    if not callback_query or not callback_query.from_user:
        return False
    user_id = callback_query.from_user.id
    import config
    is_admin_result = user_id in config.ADMIN_IDS or user_id in config.DEBUG_ADMIN_IDS
    logger.info(f"[ADMIN_FILTER] callback_data={callback_query.data} user_id={user_id} is_admin={is_admin_result} ADMIN_IDS={config.ADMIN_IDS}")
    return is_admin_result


_admin_callback_filter = filters.create(_admin_filter)


@Client.on_callback_query(filters.regex(r"^admin_approve_(\d+)$") & _admin_callback_filter)
@handle_errors("login", "user_id", auto_retry=False)
async def admin_approve_callback(client: Client, callback_query: CallbackQuery):
    try:
        target_id = int(callback_query.matches[0].group(1))
        await login_handlers.handle_admin_approve(client, callback_query, target_id)
    except Exception as e:
        await callback_query.answer(f"❌ Xatolik: {e}", show_alert=True)


@Client.on_callback_query(filters.regex(r"^admin_reject_(\d+)$") & _admin_callback_filter)
@handle_errors("login", "user_id", auto_retry=False)
async def admin_reject_callback(client: Client, callback_query: CallbackQuery):
    target_id = int(callback_query.matches[0].group(1))
    await login_handlers.handle_admin_reject(client, callback_query, target_id)


@Client.on_callback_query(filters.regex("^check_login_approval$"))
@handle_errors("login", "user_id", auto_retry=False)
async def check_approval_callback(client: Client, callback_query: CallbackQuery):
    await login_handlers.handle_check_approval(client, callback_query)


@Client.on_callback_query(filters.regex(r"^admin_invoice_(\d+)$") & _admin_callback_filter)
@handle_errors("login", "user_id", auto_retry=False)
async def admin_invoice_callback(client: Client, callback_query: CallbackQuery):
    target_id = int(callback_query.matches[0].group(1))
    await login_handlers.handle_admin_invoice(client, callback_query, target_id)


@Client.on_callback_query(filters.regex(r"^approve_link_(\d+)_(\d+)$"))
@handle_errors("login", "user_id", auto_retry=False)
async def approve_link_callback(client: Client, callback_query: CallbackQuery):
    try:
        requester_user_id = int(callback_query.matches[0].group(1))
        slot = int(callback_query.matches[0].group(2))
        approver_user_id = callback_query.from_user.id
        
        from session_manager import get_pending_confirmation, ACCOUNT_CONFIRM_TTL
        pending = get_pending_confirmation(requester_user_id)
        
        if not pending or pending.get("slot") != slot:
            await callback_query.answer("❌ Tasdiqlash ma'lumotlari topilmadi yoki muddati tugagan.", show_alert=True)
            return
        
        import time
        if time.time() - pending.get("created", 0) > ACCOUNT_CONFIRM_TTL:
            await callback_query.answer("❌ Tasdiqlash so'rovi muddati tugagan (10 daqiqa).", show_alert=True)
            return
        
        if pending.get("tg_id") != approver_user_id:
            await callback_query.answer("❌ Siz bu akkaunt egasi emassiz!", show_alert=True)
            return
        
        code = pending.get("code")
        
        try:
            from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
            await client.send_message(
                requester_user_id,
                f"✅ **Ulashish tasdiqlandi!**\n\n"
                f"📱 Akkaunt: {pending.get('first_name') or f'Nomsiz (Slot {slot})'}\n\n"
                f"🔐 **Tasdiqlash kodi:** `{code}`\n"
                f" Telegramdagi boshqa qurilmadan kirishini tasdiqlamak uchun.\n"
                f" Kod 10 daqiqa amal qiladi. Agar kod so'ralsa, shu yerda kiriting."
            )
        except Exception as e:
            logger.error(f"approve_link_callback: failed to send code to requester {requester_user_id}: {e}")
        
        await callback_query.message.edit_text(
            f"✅ **Ulashishga ruxsat berildi!**\n\n"
            f"📱 Akkaunt: {pending.get('first_name') or f'Nomsiz (Slot {slot})'}\n"
            f"🆔 User ID: {requester_user_id}\n\n"
            f"Tasdiqlash kodi yuborildi."
        )
        await callback_query.answer("✅ Ulashishga ruxsat berildi")
        
    except Exception as e:
        await callback_query.answer(f"❌ Xatolik: {e}", show_alert=True)


@Client.on_callback_query(filters.regex("^resend_code$"))
@handle_errors("login", "user_id", auto_retry=False)
async def resend_code_callback(client: Client, callback_query: CallbackQuery):
    await login_handlers.handle_resend_code(client, callback_query)


@Client.on_callback_query(filters.regex("^resend_code_sms$"))
@handle_errors("login", "user_id", auto_retry=False)
async def resend_code_sms_callback(client: Client, callback_query: CallbackQuery):
    await login_handlers.handle_resend_code(client, callback_query, force_sms=True)


@Client.on_callback_query(filters.regex("^code_help$"))
@handle_errors("login", "user_id", auto_retry=False)
async def code_help_callback(client: Client, callback_query: CallbackQuery):
    await login_handlers.handle_code_help(client, callback_query)


@Client.on_callback_query(filters.regex("^close_help$"))
@handle_errors("login", "user_id", auto_retry=False)
async def close_help_callback(client: Client, callback_query: CallbackQuery):
    user_id = callback_query.from_user.id
    from login_system import LoginState
    
    session = await login_service.state_manager.get_session(user_id)
    
    if not session or session.state != LoginState.WAITING_CODE:
        await callback_query.answer("❌ Sessiya topilmadi", show_alert=True)
        return
    
    keyboard = login_handlers._code_keyboard(session)
    
    await callback_query.message.edit_text(
        login_handlers._code_message(session),
        reply_markup=keyboard
    )
    await callback_query.answer()

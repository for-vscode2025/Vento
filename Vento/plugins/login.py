import logging
from pyrogram import Client, filters, ContinuePropagation, StopPropagation
from pyrogram.types import Message, CallbackQuery
import config
from config import user_states, is_admin
from error_handler import handle_errors

from login_system import (
    login_service, 
    login_handlers, 
    LoginState,
    LoginConstants
)

logger = logging.getLogger(__name__)


@Client.on_message(filters.private & (filters.text | filters.contact), group=-12)
async def login_phone_handler(client: Client, message: Message):
    user_id = message.from_user.id
    
    # Skip /start command to let start_handler handle it
    if message.text and message.text.strip().startswith("/start"):
        raise ContinuePropagation
    
    # NOTE: admins/owners also need userbot sessions (scraper/utag/massdm) —
    # do NOT skip them here or "📱 Akkaunt ulash" dead-ends silently.
    
    old_state = user_states.get(user_id)
    old_state_str = old_state.value if hasattr(old_state, "value") else str(old_state or "")

    # Budilnik (alarm) linking flow owns alarm_* states — never consume them.
    if old_state_str.startswith("alarm_"):
        raise ContinuePropagation
    
    # Auto-secretary message input state — never consume it.
    if old_state_str == "sec_waiting_msg":
        raise ContinuePropagation
    
    session = await login_service.state_manager.get_session(user_id)
    new_state = session.state if session else None
    new_state_str = new_state.value if hasattr(new_state, "value") else str(new_state or "")
    
    logger.info(f"[LOGIN_PHONE_TRACE] User {user_id} input received, old_state={old_state_str}, new_state={new_state_str}")
    if user_states.get(message.from_user.id) == "ai_support_chat": raise ContinuePropagation
    
    is_phone_state = (old_state_str == "waiting_for_phone" or new_state_str == "waiting_for_phone")
    is_own_contact = message.contact is not None and message.contact.user_id == user_id
    
    if not is_phone_state and not is_own_contact:
        txt = (message.text or "").strip()
        digits = "".join(c for c in txt if c.isdigit())
        if not old_state_str and (txt.startswith("+") or (len(digits) in (9, 12) and digits.startswith("9"))):
            logger.info(f"[LOGIN_PHONE_TRACE] User {user_id} sent phone number without active state. Auto-starting login.")
            try:
                user_states[user_id] = "waiting_for_phone"
                await login_service.start_login(user_id)
                is_phone_state = True
            except Exception as e:
                logger.error(f"Failed to auto-start login for {user_id}: {e}")
    
    if not is_phone_state and not is_own_contact:
        raise ContinuePropagation
    
    try:
        await login_handlers.handle_phone_input(client, message)
    except (ContinuePropagation, StopPropagation):
        raise
    except Exception as e:
        logger.error(f"[LOGIN_PHONE_ERROR] User {user_id} error: {e}", exc_info=True)
        try:
            await message.reply_text(f"❌ Xatolik yuz berdi: {e}\n\nIltimos, qaytadan `/start` bosing.")
        except Exception:
            pass


@Client.on_message(filters.private & filters.text, group=-12)
@handle_errors("login", "user_id", auto_retry=False)
async def login_code_handler(client: Client, message: Message):
    user_id = message.from_user.id
    
    # Skip /start command to let start_handler handle it
    if message.text and message.text.strip().startswith("/start"):
        raise ContinuePropagation
    
    old_state = user_states.get(user_id)
    old_state_str = old_state.value if hasattr(old_state, "value") else str(old_state or "")

    if old_state_str.startswith("alarm_"):
        raise ContinuePropagation
    
    session = await login_service.state_manager.get_session(user_id)
    new_state = session.state if session else None
    new_state_str = new_state.value if hasattr(new_state, "value") else str(new_state or "")
    
    if old_state_str != "waiting_for_code" and new_state_str != "waiting_for_code":
        raise ContinuePropagation
    
    await login_handlers.handle_code_input(client, message)


@Client.on_message(filters.private & filters.text, group=-12)
@handle_errors("login", "user_id", auto_retry=False)
async def login_password_handler(client: Client, message: Message):
    user_id = message.from_user.id
    
    # Skip /start command to let start_handler handle it
    if message.text and message.text.strip().startswith("/start"):
        raise ContinuePropagation
    
    old_state = user_states.get(user_id)
    old_state_str = old_state.value if hasattr(old_state, "value") else str(old_state or "")

    if old_state_str.startswith("alarm_"):
        raise ContinuePropagation
    
    session = await login_service.state_manager.get_session(user_id)
    new_state = session.state if session else None
    new_state_str = new_state.value if hasattr(new_state, "value") else str(new_state or "")
    
    if old_state_str != "waiting_for_password" and new_state_str != "waiting_for_password":
        raise ContinuePropagation
    
    await login_handlers.handle_password_input(client, message)


@Client.on_callback_query(filters.regex("^cancel_login$"))
@handle_errors("login", "user_id", auto_retry=False)
async def cancel_login_callback(client: Client, callback_query: CallbackQuery):
    await login_handlers.handle_cancel_login(client, callback_query)


@Client.on_callback_query(filters.regex(r"^admin_approve_(\d+)$"))
@handle_errors("login", "user_id", auto_retry=False)
async def admin_approve_callback(client: Client, callback_query: CallbackQuery):
    target_id = int(callback_query.data.split("_")[2])
    await login_handlers.handle_admin_approve(client, callback_query, target_id)


@Client.on_callback_query(filters.regex(r"^admin_reject_(\d+)$"))
@handle_errors("login", "user_id", auto_retry=False)
async def admin_reject_callback(client: Client, callback_query: CallbackQuery):
    target_id = int(callback_query.data.split("_")[2])
    await login_handlers.handle_admin_reject(client, callback_query, target_id)


@Client.on_callback_query(filters.regex(r"^admin_invoice_(\d+)$"))
@handle_errors("login", "user_id", auto_retry=False)
async def admin_invoice_callback(client: Client, callback_query: CallbackQuery):
    target_id = int(callback_query.data.split("_")[2])
    await login_handlers.handle_admin_invoice(client, callback_query, target_id)


@Client.on_callback_query(filters.regex("^check_login_approval$"))
@handle_errors("login", "user_id", auto_retry=False)
async def check_approval_callback(client: Client, callback_query: CallbackQuery):
    await login_handlers.handle_check_approval(client, callback_query)


@Client.on_callback_query(filters.regex("^logout$"))
async def logout_callback(client: Client, callback_query: CallbackQuery):
    from session_manager import close_user_client
    from database_adapter import LoginDatabaseAdapter
    
    user_id = callback_query.from_user.id
    
    await close_user_client(user_id)
    
    try:
        await LoginDatabaseAdapter.set_user_active_status(user_id, False)
    except Exception as e:
        logger.error("CRITICAL: Failed to set user inactive in DB on logout: %s", e)
    
    # Explicitly invalidate runtime cache on logout
    try:
        from database import _user_status_cache
        _user_status_cache.pop(user_id, None)
        logger.info(f"[LOGOUT] Explicitly invalidated runtime cache for user {user_id}")
    except Exception as e:
        logger.warning(f"[LOGOUT] Failed to invalidate runtime cache for user {user_id}: {e}")
    
    user_states.pop(user_id, None)
    user_states[user_id] = LoginState.LOGGED_OUT.value

    try:
        await login_service.state_manager.cleanup_session(user_id)
        login_service.session_manager.cleanup_pending(user_id)
        logger.info("Logout: Cleaned up login state manager session for user %s", user_id)
    except Exception as e:
        logger.warning("Failed to clear LoginStateManager state: %s", e)
    
    try:
        from session_manager import archive_user_session
        if archive_user_session(user_id):
            logger.info("Logout: Session files archived to logged_out/ for user %s", user_id)
    except Exception as e:
        logger.warning("Failed to archive session files on logout: %s", e)

    try:
        from database import remove_pending_approval
        await remove_pending_approval(user_id)
    except Exception as e:
        logger.warning("Failed to remove pending approval on logout: %s", e)
    
    await callback_query.message.edit_text(
        "👋 Akkaunt botdan uzildi.\n\nQaytadan ulash uchun `/start` yuboring."
    )
    await callback_query.answer("Chiqildi.", show_alert=True)


async def start_login_process(user_id: int):
    session = await login_service.start_login(user_id)
    user_states[user_id] = LoginState.WAITING_PHONE.value
    return session


async def get_login_state(user_id: int):
    session = await login_service.state_manager.get_session(user_id)
    if session:
        return session.state.value
    return None


async def get_login_session(user_id: int):
    return await login_service.state_manager.get_session(user_id)


async def cancel_user_login(user_id: int) -> bool:
    await login_service.cancel_login(user_id)
    return True

"""🤵 Avto-kotib (Auto-Secretary) — Telegram Business-style Instant Auto-Reply with Premium Emoji support."""
import json
import logging
import time
import asyncio
from pyrogram import Client, filters, ContinuePropagation, StopPropagation, raw
from pyrogram.handlers import MessageHandler, RawUpdateHandler
from pyrogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, MessageEntity
from database import get_auto_secretary_settings, set_auto_secretary_enabled, set_auto_secretary_message, set_auto_secretary_cooldown, clear_auto_secretary_message, check_auto_secretary_cooldown, update_auto_secretary_log
from config import user_states
from error_handler import handle_errors

logger = logging.getLogger(__name__)

_last_outgoing_ts: dict[int, float] = {}
_instant_test_mode: dict[int, bool] = {}


def _serialize_entities(entities) -> str:
    """Serialize Pyrogram MessageEntity objects to JSON."""
    if not entities:
        return "[]"
    serialized = []
    for e in entities:
        serialized.append({
            "type": e.type.value,
            "offset": e.offset,
            "length": e.length,
            "custom_emoji_id": getattr(e, "custom_emoji_id", None),
            "url": getattr(e, "url", None),
            "language": getattr(e, "language", None),
        })
    return json.dumps(serialized)


def _deserialize_entities(entities_json: str):
    """Deserialize JSON to Pyrogram MessageEntity objects."""
    try:
        data = json.loads(entities_json)
        entities = []
        for e in data:
            entity_type = e.get("type")
            entity_kwargs = {
                "offset": e.get("offset", 0),
                "length": e.get("length", 0),
            }
            if e.get("custom_emoji_id"):
                entity_kwargs["custom_emoji_id"] = e.get("custom_emoji_id")
            if e.get("url"):
                entity_kwargs["url"] = e.get("url")
            if e.get("language"):
                entity_kwargs["language"] = e.get("language")
            try:
                entities.append(MessageEntity(type=entity_type, **entity_kwargs))
            except Exception:
                pass
        return entities
    except Exception:
        return None


@Client.on_message(filters.private & filters.command(["secretary", "kotib"], prefixes=["/"]))
@handle_errors("auto_secretary", "user_id")
async def secretary_command(client: Client, message: Message):
    uid = message.from_user.id
    await show_secretary_menu(client, message, uid, is_callback=False)


@Client.on_message(filters.private & filters.text, group=-1)
@handle_errors("auto_secretary", "user_id")
async def secretary_waiting_msg_handler(client: Client, message: Message):
    """High-priority handler for sec_waiting_msg state to capture message input."""
    uid = message.from_user.id
    state = user_states.get(uid)
    
    if state == "sec_waiting_msg":
        user_states.pop(uid, None)
        
        reply_text = message.text or ""
        entities_json = _serialize_entities(message.entities or [])
        
        await set_auto_secretary_message(uid, reply_text, entities_json)
        
        await message.reply_text("✅ Avto-kotib xabari saqlandi!")
        await show_secretary_menu(client, message, uid, is_callback=False)
        raise StopPropagation
    
    raise ContinuePropagation


async def show_secretary_menu(client: Client, message_or_cq, uid: int, is_callback: bool = False):
    from config import is_admin, is_owner
    
    settings = await get_auto_secretary_settings(uid)
    is_enabled = bool(settings["is_enabled"])
    cooldown_hours = settings["cooldown_hours"]
    reply_text = settings["reply_text"]
    entities_json = settings["entities_json"]
    instant_mode = _instant_test_mode.get(uid, True)
    
    # Ensure userbot is running if auto-secretary is enabled
    if is_enabled and reply_text:
        try:
            from session_manager import get_user_client_slot
            await get_user_client_slot(uid)
        except Exception as e:
            logger.warning(f"[AUTO_SEC] Failed to ensure userbot running for {uid}: {e}")
    
    status_emoji = "🟢 Yoqilgan" if is_enabled else "🔴 O'chirilgan"
    cooldown_label = f"{cooldown_hours} soat"
    mode_label = "⚙️ Test (darhol)" if instant_mode else "⏳ 15 daq. faollik"
    
    # Check if user is admin/owner for test mode visibility
    # (config.is_admin/is_owner are SYNC — do not await them)
    try:
        is_privileged = bool(is_admin(uid)) or bool(is_owner(uid))
    except Exception:
        is_privileged = False
    
    text = f"🤵 **Avto-kotib**\n\n"
    text += f"Holat: {status_emoji}\n"
    text += f"Oraliq vaqt: {cooldown_label}\n"
    
    # Show mode line only for admin/owner
    if is_privileged:
        text += f"Rejim: {mode_label}\n"
    
    text += "\n"
    
    if reply_text:
        text += f"💬 Xabar preview:\n\n{reply_text}"
    else:
        text += "💬 Xabar: *o'rnatilmagan*"
    
    buttons = [
        [InlineKeyboardButton("🔄 Yoqish/O'chirish", callback_data="sec_toggle")],
        [InlineKeyboardButton("✏️ Xabarni sozlash", callback_data="sec_set_msg")],
    ]
    
    if reply_text:
        buttons.append([InlineKeyboardButton("🗑 Xabarni o'chirish", callback_data="sec_delete_msg")])
    
    # Show advanced controls only for admin/owner
    if is_privileged:
        buttons.append([InlineKeyboardButton(f"⚙️ Rejim: {mode_label}", callback_data="sec_mode")])
        cooldown_options = "⏱ Oraliq vaqt: " + cooldown_label
        buttons.append([InlineKeyboardButton(cooldown_options, callback_data="sec_cooldown")])
    
    buttons.append([InlineKeyboardButton("🔙 Bosh menyu", callback_data="menu_main")])
    
    keyboard = InlineKeyboardMarkup(buttons)
    
    # Use entities for the preview if available
    entities = _deserialize_entities(entities_json) if reply_text else None
    
    if is_callback:
        # Update existing message in-place
        try:
            if entities:
                await message_or_cq.edit_text(text, entities=entities, reply_markup=keyboard)
            else:
                await message_or_cq.edit_text(text, reply_markup=keyboard)
        except Exception:
            await message_or_cq.edit_text(text, reply_markup=keyboard)
    else:
        # Send new message
        try:
            if entities:
                await message_or_cq.reply_text(text, entities=entities, reply_markup=keyboard)
            else:
                await message_or_cq.reply_text(text, reply_markup=keyboard)
        except Exception:
            await message_or_cq.reply_text(text, reply_markup=keyboard)


@Client.on_callback_query(filters.regex("^sec_"))
@handle_errors("auto_secretary", "user_id")
async def secretary_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    data = cq.data
    
    if data == "sec_toggle":
        await cq.answer()
        
        from session_manager import has_active_sessions, get_user_client_slot
        if not has_active_sessions(uid):
            await cq.message.edit_text(
                "⚠️ Avto-kotib ishlashi uchun avval 📱 Akkaunt ulash bo'limidan shaxsiy Telegram akkauntingizni ulang!"
            )
            return
        
        settings = await get_auto_secretary_settings(uid)
        new_enabled = not bool(settings["is_enabled"])
        await set_auto_secretary_enabled(uid, new_enabled)
        
        if new_enabled:
            try:
                client = await get_user_client_slot(uid)
                # Force Telegram update stream activation (fast, no 2-min timeout)
                try:
                    await asyncio.wait_for(client.get_me(), timeout=5.0)
                    await asyncio.wait_for(client.invoke(raw.functions.updates.GetState()), timeout=5.0)
                except Exception as e:
                    logger.warning(f"[AUTO_SEC] Update stream activation failed for {uid}: {e}")
            except Exception as e:
                logger.warning(f"Failed to start userbot for auto-secretary {uid}: {e}")
        
        await show_secretary_menu(client, cq.message, uid, is_callback=True)
        return
    
    if data == "sec_set_msg":
        user_states[uid] = "sec_waiting_msg"
        await cq.message.edit_text(
            "✏️ Avto-javob xabarni yuboring:\n\n"
            "Telegram Premium animatsiyalangan emoji, bold, italic va boshqa formatlardan foydalanishingiz mumkin.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("❌ Bekor qilish", callback_data="sec_cancel")]
            ])
        )
        await cq.answer()
        return
    
    if data == "sec_cancel":
        user_states.pop(uid, None)
        await show_secretary_menu(client, cq.message, uid, is_callback=True)
        await cq.answer()
        return
    
    if data == "sec_delete_msg":
        await clear_auto_secretary_message(uid)
        await cq.answer("Xabar o'chirildi")
        await show_secretary_menu(client, cq.message, uid, is_callback=True)
        return
    
    if data == "sec_cooldown":
        settings = await get_auto_secretary_settings(uid)
        current = settings["cooldown_hours"]
        options = [1, 6, 12, 24]
        try:
            idx = options.index(current)
            new_hours = options[(idx + 1) % len(options)]
        except ValueError:
            new_hours = 6
        await set_auto_secretary_cooldown(uid, new_hours)
        await cq.answer(f"Oraliq vaqt: {new_hours} soat")
        await show_secretary_menu(client, cq.message, uid, is_callback=True)
        return
    
    if data == "sec_mode":
        from config import is_admin, is_owner
        if not (is_admin(uid) or is_owner(uid)):
            await cq.answer("⚠️ Ruxsat yo'q", show_alert=True)
            return
        _instant_test_mode[uid] = not _instant_test_mode.get(uid, True)
        new_mode = _instant_test_mode[uid]
        await cq.answer(f"Rejim: {'Test (darhol)' if new_mode else '15 daq. faollik'}")
        await show_secretary_menu(client, cq.message, uid, is_callback=True)
        return
    
    await cq.answer()


async def auto_secretary_incoming(client: Client, message: Message, owner_id: int):
    """Incoming private message handler for auto-secretary on userbot."""
    try:
        if getattr(message, "outgoing", False):
            return
        
        sender_id = message.from_user.id
        logger.info(f"[AUTO_SEC] Incoming DM owner={owner_id} from={sender_id} text={getattr(message, 'text', '')[:30]}")
        
        if sender_id == owner_id:
            return
        
        settings = await get_auto_secretary_settings(owner_id)
        if not bool(settings["is_enabled"]) or not settings["reply_text"]:
            return
        
        # Check 15-minute idle rule if not in test mode
        instant_mode = _instant_test_mode.get(owner_id, True)
        if not instant_mode:
            last_outgoing = _last_outgoing_ts.get(owner_id, 0)
            if time.time() - last_outgoing < 900:  # 15 minutes = 900 seconds
                logger.info(f"[AUTO_SEC] Skipping reply for {owner_id} - owner active ({int(time.time() - last_outgoing)}s ago)")
                return
        
        cooldown_hours = settings["cooldown_hours"]
        if not await check_auto_secretary_cooldown(owner_id, sender_id, cooldown_hours):
            return
        
        reply_text = settings["reply_text"]
        entities_json = settings["entities_json"]
        
        entities = _deserialize_entities(entities_json)
        
        try:
            if entities:
                await client.send_message(sender_id, reply_text, entities=entities or None)
            else:
                await client.send_message(sender_id, reply_text)
        except Exception as e:
            logger.exception(f"Auto-secretary reply failed: {e}")
            try:
                await client.send_message(sender_id, reply_text)
            except Exception as e2:
                logger.exception(f"Auto-secretary fallback reply failed: {e2}")
        
        await update_auto_secretary_log(owner_id, sender_id)
        logger.info(f"[AUTO_SECRETARY] Replied to {sender_id} for owner {owner_id}")
        
    except Exception as e:
        logger.error(f"[AUTO_SECRETARY] Error: {e}")


async def register_auto_secretary_handler(client: Client, owner_id: int):
    """Register incoming private message listener for auto-secretary on userbot using RawUpdateHandler."""
    # Bind client.loop to current event loop to fix pyrotgfork filter issues
    client.loop = asyncio.get_running_loop()
    
    logger.info(f"[AUTO_SEC] Attached handler to {type(client).__name__} for owner={owner_id}")
    
    # RawUpdateHandler to bypass pyrotgfork filter issues
    async def _on_raw_update(client, update, users, chats):
        try:
            # Check for new message update
            if not isinstance(update, raw.types.UpdateNewMessage):
                return
            
            msg = update.message
            if not isinstance(msg, raw.types.Message):
                return
            
            # Skip outgoing messages (but track owner activity)
            if getattr(msg, "out", False):
                if isinstance(msg.peer_id, raw.types.PeerUser):
                    sender_id = msg.peer_id.user_id
                    if sender_id == owner_id:
                        _last_outgoing_ts[owner_id] = time.time()
                        logger.debug(f"[AUTO_SEC] Owner {owner_id} sent message, updated activity timestamp")
                return
            
            # Check if private message
            if not isinstance(msg.peer_id, raw.types.PeerUser):
                return
            
            sender_id = msg.peer_id.user_id
            
            # Skip if from owner
            if sender_id == owner_id:
                return
            
            # Skip if from bot
            sender_user = users.get(sender_id)
            if getattr(sender_user, "bot", False):
                return
            
            # Extract message text
            message_text = getattr(msg, "message", "")
            logger.info(f"[AUTO_SEC] Incoming DM owner={owner_id} from={sender_id} text={str(message_text)[:30]}")
            
            # Check settings
            settings = await get_auto_secretary_settings(owner_id)
            if not bool(settings["is_enabled"]) or not settings["reply_text"]:
                return
            
            # Check 15-minute idle rule if not in test mode
            # Non-admin users always use production mode (15-min idle)
            from config import is_admin, is_owner
            is_privileged = is_admin(owner_id) or is_owner(owner_id)
            instant_mode = is_privileged and _instant_test_mode.get(owner_id, True)
            if not instant_mode:
                last_outgoing = _last_outgoing_ts.get(owner_id, 0)
                if time.time() - last_outgoing < 900:
                    logger.info(f"[AUTO_SEC] Skipping reply for {owner_id} - owner active ({int(time.time() - last_outgoing)}s ago)")
                    return
            
            # Check cooldown
            cooldown_hours = settings["cooldown_hours"]
            if not await check_auto_secretary_cooldown(owner_id, sender_id, cooldown_hours):
                return
            
            # Send reply
            reply_text = settings["reply_text"]
            entities_json = settings["entities_json"]
            entities = _deserialize_entities(entities_json)
            
            try:
                if entities:
                    await client.send_message(sender_id, reply_text, entities=entities or None)
                else:
                    await client.send_message(sender_id, reply_text)
            except Exception as e:
                logger.exception(f"Auto-secretary reply failed: {e}")
                try:
                    await client.send_message(sender_id, reply_text)
                except Exception as e2:
                    logger.exception(f"Auto-secretary fallback reply failed: {e2}")
            
            await update_auto_secretary_log(owner_id, sender_id)
            logger.info(f"[AUTO_SECRETARY] Replied to {sender_id} for owner {owner_id}")
            
        except Exception as e:
            logger.error(f"[AUTO_SEC] Raw update handler error: {e}")
    
    handler = RawUpdateHandler(_on_raw_update)
    client.add_handler(handler, group=-1)
    
    logger.info(f"[AUTO_SEC] RawUpdateHandler active for owner={owner_id}")


async def start_enabled_auto_secretary_sessions():
    """Start userbot clients for all users with auto-secretary enabled."""
    started_count = 0
    try:
        from database import get_db_connection
        async with get_db_connection() as conn:
            rows = await conn.fetch(
                "SELECT user_id FROM user_auto_secretary WHERE is_enabled = 1"
            )
            for row in rows:
                # Handle both tuple rows (uid,) and dict rows {"user_id": uid}
                user_id = row[0] if isinstance(row, (tuple, list)) else row.get("user_id")
                if not user_id:
                    continue
                try:
                    from session_manager import get_user_client_slot
                    logger.info(f"[AUTO_SEC] Booting userbot for uid={user_id}")
                    client = await get_user_client_slot(user_id)
                    # Force Telegram update stream activation (fast, no 2-min timeout)
                    try:
                        await asyncio.wait_for(client.get_me(), timeout=5.0)
                        await asyncio.wait_for(client.invoke(raw.functions.updates.GetState()), timeout=5.0)
                    except Exception as e:
                        logger.warning(f"[AUTO_SEC] Update stream activation failed for {user_id}: {e}")
                    logger.info(f"[AUTO_SEC] Started userbot for enabled auto-secretary user {user_id}")
                    started_count += 1
                except Exception as e:
                    logger.warning(f"[AUTO_SEC] Failed to start userbot for {user_id}: {e}")
    except Exception as e:
        logger.error(f"[AUTO_SEC] Error starting enabled sessions: {e}")
    
    logger.info(f"[AUTO_SEC] Enabled sessions started: {started_count}")

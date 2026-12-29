from pyrogram import Client, filters, ContinuePropagation, raw
from pyrogram.types import Message, CallbackQuery
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from pyrogram.enums import MessageEntityType, ChatMemberStatus, ChatMembersFilter
from pyrogram.errors import PeerIdInvalid
import html

from utag_system.utag_config import UtagSettings, UtagConstants, default_settings
from utag_system.utag_core import UtagService, UtagError, ValidationError
from utag_system.utag_helpers import get_utag_start_message
from config import is_admin, user_states
from error_handler import handle_errors
import logging

logger = logging.getLogger(__name__)


def get_raw_channel_id(chat_id: int) -> int:
    """
    Extract the raw channel_id from Pyrogram's marked ID format.
    For supergroups/channels (-100XXXXXXX): strips the -100 prefix
    For basic groups (-XXXXXXX): removes the negative sign
    For user IDs (positive): returns as-is
    """
    chat_str = str(chat_id)
    if chat_str.startswith("-100"):
        return int(chat_str[4:])  # Strip -100 prefix
    elif chat_str.startswith("-"):
        return abs(chat_id)  # Basic group
    else:
        return chat_id  # User ID (shouldn't happen for channels)


async def ensure_peer_resolved(client: Client, chat_id: int, access_hash: int = None) -> bool:
    """
    Ensure the peer (chat) is resolved in the session cache to avoid PEER_ID_INVALID errors.
    First tries direct resolution, then scans dialogs if needed.
    If access_hash is provided, uses InputPeerChannel for instant resolution and persists to storage.
    Returns True if peer was successfully resolved, False otherwise.
    """
    # Normalize positive chat_id to Pyrogram's marked format
    if chat_id > 0:
        logger.warning(f"[UTAG_PEER] Positive chat_id detected, normalizing: {chat_id} -> -100{chat_id}")
        chat_id = int(f"-100{chat_id}")

    try:
        # If access_hash is provided, use InputPeerChannel for instant resolution
        if access_hash:
            try:
                raw_channel_id = get_raw_channel_id(chat_id)
                peer = raw.types.InputPeerChannel(channel_id=raw_channel_id, access_hash=access_hash)
                # Test the peer by invoking a simple call
                await client.invoke(raw.functions.channels.GetFullChannel(channel=peer))
                logger.info(f"[UTAG_PEER] Instant resolution with access_hash succeeded for chat_id={chat_id}")

                # Explicitly persist peer to Pyrogram's storage to prevent CHANNEL_INVALID on send_message
                try:
                    await client.storage.update_peers([(chat_id, access_hash, "channel", None)])
                    logger.debug(f"[UTAG_PEER] Peer persisted to storage: chat_id={chat_id}")
                except Exception as storage_err:
                    logger.warning(f"[UTAG_PEER] Failed to persist peer to storage: {storage_err}")

                return True
            except Exception as hash_err:
                logger.warning(f"[UTAG_PEER] Access hash resolution failed for chat_id={chat_id}: {hash_err}, falling back to standard resolution")

        # Try direct resolution first
        await client.resolve_peer(chat_id)
        logger.debug(f"[UTAG_PEER] Direct resolve succeeded for chat_id={chat_id}")
        return True
    except (PeerIdInvalid, KeyError) as e:
        logger.warning(f"[UTAG_PEER] Direct resolve failed for chat_id={chat_id}: {e}, scanning dialogs...")
        try:
            # Scan dialogs to force Pyrogram to cache the access_hash
            async for dialog in client.get_dialogs(limit=200):
                if dialog.chat.id == chat_id:
                    logger.info(f"[UTAG_PEER] Found chat in dialogs: chat_id={chat_id}")
                    # Try get_chat to ensure it's fully cached
                    await client.get_chat(chat_id)
                    return True
        except Exception as scan_err:
            logger.error(f"[UTAG_PEER] Dialog scan failed for chat_id={chat_id}: {scan_err}")
        return False
    except Exception as e:
        logger.error(f"[UTAG_PEER] Unexpected error resolving peer chat_id={chat_id}: {e}")
        return False


def _convert_entities_to_html(message: Message) -> str:
    """
    Convert message text with custom emoji entities to HTML format.
    This preserves premium animated emojis by converting MessageEntity.custom_emoji
    to <tg-emoji emoji-id="ID">emoji</tg-emoji> tags.
    """
    if not message.text:
        return ""

    text = message.text
    entities = message.entities or []

    if not entities:
        return text

    # Build HTML from entities
    result = ""
    last_offset = 0

    for entity in sorted(entities, key=lambda e: e.offset):
        # Add text before this entity
        result += html.escape(text[last_offset:entity.offset])
        
        # Extract the entity text
        entity_text = text[entity.offset:entity.offset + entity.length]
        
        # Handle custom emoji entities
        if entity.type == MessageEntityType.CUSTOM_EMOJI:
            emoji_id = getattr(entity, 'custom_emoji_id', None)
            if emoji_id:
                result += f'<tg-emoji emoji-id="{emoji_id}">{html.escape(entity_text)}</tg-emoji>'
            else:
                result += html.escape(entity_text)
        else:
            # For other entity types, just escape the text
            result += html.escape(entity_text)
        
        last_offset = entity.offset + entity.length

    # Add remaining text
    result += html.escape(text[last_offset:])

    return result


class UtagHandlers:
    
    def __init__(self, utag_service: UtagService):
        self.utag_service = utag_service
        self.settings = default_settings
        self.user_states = user_states
        self.user_data = {}
    
    def _is_admin(self, user_id: int) -> bool:
        return is_admin(user_id)
    
    @handle_errors("utag", "user_id", auto_retry=False)
    async def handle_utag_start(self, client: Client, message: Message):
        user_id = message.from_user.id
        
        keyboard = self._build_main_keyboard()
        await message.reply_text(
            self.settings.messages["setup_welcome"],
            reply_markup=keyboard
        )
        
        self.user_states[user_id] = UtagConstants.STATE_IDLE

    async def handle_utag_start_callback(self, client: Client, callback_query: CallbackQuery):
        user_id = callback_query.from_user.id
        
        keyboard = self._build_main_keyboard()
        try:
            await callback_query.message.edit_text(
                self.settings.messages["setup_welcome"],
                reply_markup=keyboard
            )
        except Exception:
            try:
                await callback_query.message.reply_text(
                    self.settings.messages["setup_welcome"],
                    reply_markup=keyboard
                )
            except:
                pass
                
        self.user_states[user_id] = UtagConstants.STATE_IDLE
        await callback_query.answer()
    
    def _build_main_keyboard(self) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup([
            [
                InlineKeyboardButton(UtagConstants.BUTTON_ADD_COMMAND, callback_data=UtagConstants.CALLBACK_UTAG_ADD_COMMAND),
                InlineKeyboardButton(UtagConstants.BUTTON_REMOVE_COMMAND, callback_data=UtagConstants.CALLBACK_UTAG_REMOVE_COMMAND)
            ],
            [
                InlineKeyboardButton(UtagConstants.BUTTON_LIST_COMMANDS, callback_data=UtagConstants.CALLBACK_UTAG_LIST_COMMANDS),
                InlineKeyboardButton(UtagConstants.BUTTON_SET_TIMER, callback_data=UtagConstants.CALLBACK_UTAG_SET_TIMER)
            ],
            [InlineKeyboardButton(UtagConstants.BUTTON_CANCEL, callback_data=UtagConstants.CALLBACK_UTAG_CANCEL)]
        ])
    
    async def handle_add_command(self, client: Client, callback_query: CallbackQuery):
        user_id = callback_query.from_user.id
        
        self.user_states[user_id] = UtagConstants.STATE_SETUP_COMMAND
        
        await callback_query.message.edit_text(
            "➕ **Komanda qo'shish**\n\nKomandani kiriting (masalan: /salom):",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton(UtagConstants.BUTTON_CANCEL, callback_data=UtagConstants.CALLBACK_UTAG_CANCEL)]
            ])
        )
        
        await callback_query.answer()
    
    async def handle_message_input(self, client: Client, message: Message):
        user_id = message.from_user.id
        state = self.user_states.get(user_id)
        
        if state == UtagConstants.STATE_SETUP_COMMAND:
            command = message.text.strip()
            
            is_valid, err_msg = self.utag_service.validator.validate_command(command)
            if not is_valid:
                await message.reply_text(f"❌ {err_msg}\n\nQaytadan kiriting (masalan: /salom):")
                return
            
            exists = await self.utag_service.command_manager.command_exists(user_id, command)
            if exists:
                await message.reply_text("❌ Bu komanda allaqachon mavjud.\n\nQaytadan kiriting:")
                return
            
            self.user_data[user_id] = {"command": command}
            self.user_states[user_id] = UtagConstants.STATE_SETUP_COMMAND_MESSAGE
            
            await message.reply_text(
                "✍️ **Xabarni kiriting**\n\nTag xabarni yozing:",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton(UtagConstants.BUTTON_CANCEL, callback_data=UtagConstants.CALLBACK_UTAG_CANCEL)]
                ])
            )
            return
            
        elif state == UtagConstants.STATE_SETUP_COMMAND_MESSAGE:
            if user_id not in self.user_data or "command" not in self.user_data[user_id]:
                self.user_states[user_id] = UtagConstants.STATE_IDLE
                raise ContinuePropagation
            
            command = self.user_data[user_id]["command"]
            # Convert message with custom emoji entities to HTML format
            message_text = _convert_entities_to_html(message)
            
            success, result = await self.utag_service.add_custom_command(user_id, command, message_text)
            if success:
                logger.info(f"User {user_id} created custom tag command '{command}' -> '{message_text[:30]}'")
            
            self.user_states[user_id] = UtagConstants.STATE_IDLE
            self.user_data.pop(user_id, None)
            
            await message.reply_text(result)
            return
            
        else:
            command = message.text.strip()
            if command.startswith("/"):
                await self._execute_custom_command(client, message, user_id, command)
            raise ContinuePropagation
            
    async def _execute_custom_command(self, client: Client, message: Message, user_id: int, command: str):
        message_text = await self.utag_service.execute_command(user_id, command)
        
        if message_text:
            await message.reply_text(message_text)
        else:
            raise ContinuePropagation
    
    async def handle_list_commands(self, client: Client, callback_query: CallbackQuery):
        user_id = callback_query.from_user.id
        
        commands = await self.utag_service.get_user_commands(user_id)
        
        if not commands:
            await callback_query.message.edit_text("📭 Komandalar yo'q.")
            await callback_query.answer()
            return
        
        command_list = "\n".join([f"{cmd.command} -> {cmd.message[:30]}..." for cmd in commands])
        
        await callback_query.message.edit_text(
            self.settings.messages["command_list"].format(commands=command_list),
            reply_markup=self._build_main_keyboard()
        )
        
        await callback_query.answer()
    
    async def handle_remove_command(self, client: Client, callback_query: CallbackQuery):
        user_id = callback_query.from_user.id
        
        commands = await self.utag_service.get_user_commands(user_id)
        
        if not commands:
            await callback_query.message.edit_text("📭 Komandalar yo'q.")
            await callback_query.answer()
            return
        
        buttons = []
        for cmd in commands:
            buttons.append([
                InlineKeyboardButton(
                    cmd.command,
                    callback_data=f"utag_remove_{cmd.command}"
                )
            ])
        
        buttons.append([InlineKeyboardButton(UtagConstants.BUTTON_BACK, callback_data=UtagConstants.CALLBACK_UTAG_START)])
        
        await callback_query.message.edit_text(
            "🗑 **Komandani tanlang**",
            reply_markup=InlineKeyboardMarkup(buttons)
        )
        
        await callback_query.answer()
    
    async def handle_command_removal(self, client: Client, callback_query: CallbackQuery, command: str):
        user_id = callback_query.from_user.id
        
        success, result = await self.utag_service.remove_custom_command(user_id, command)
        
        await callback_query.message.edit_text(
            result,
            reply_markup=self._build_main_keyboard()
        )
        
        await callback_query.answer()
    
    async def handle_cancel(self, client: Client, callback_query: CallbackQuery):
        user_id = callback_query.from_user.id
        
        self.user_states.pop(user_id, None)
        self.user_data.pop(user_id, None)
        
        await callback_query.message.edit_text("❌ Bekor qilindi.")
        await callback_query.answer()

    async def handle_group_message(self, client: Client, message: Message):
        if not message.from_user or not message.chat:
            return
        user_id = message.from_user.id
        chat_id = message.chat.id
        
        text = message.text.strip()
        
        is_custom_shortcut = False
        target_message_content = ""
        use_random_messages = False
        
        if text.startswith("/"):
            parts = text.split(maxsplit=1)
            cmd = parts[0].split("@", 1)[0]
            tag_command = await self.utag_service.command_manager.get_command(user_id, cmd)
            if tag_command:
                is_custom_shortcut = True
                target_message_content = tag_command.message
                if len(parts) > 1:
                    target_message_content = f"{target_message_content} {parts[1]}"
            else:
                raise ContinuePropagation
        
        elif text.startswith("."):
            raise ContinuePropagation
        else:
            raise ContinuePropagation

        from plugins.menu import _has_access
        if not await _has_access(user_id):
            await message.reply_text("❌ Botdan foydalanish uchun obuna sotib oling yoki admin ruxsatini kuting!")
            return
            
        from session_manager import get_user_client
        try:
            user_client = await get_user_client(user_id)
            if not user_client:
                await message.reply_text("❌ Akkauntingiz botga ulanmagan! Raqamingizni ulab qayta bosing.")
                return
        except Exception as e:
            await message.reply_text(f"❌ Akkauntga ulanishda xatolik: {e}")
            return
            
        members = []
        try:
            # Ensure peer is resolved to avoid PEER_ID_INVALID
            if not await ensure_peer_resolved(user_client, chat_id):
                logger.error(f"[UTAG] Failed to resolve peer for chat_id={chat_id}")
                await message.reply_text("❌ Sizning akkauntingiz bu guruhda a'zo emas.")
                return

            # Check userbot's role in the group before fetching members
            try:
                my_member = await user_client.get_chat_member(chat_id, "me")
                is_admin = my_member.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER)
                logger.info(f"[UTAG] Userbot role check: is_admin={is_admin}, status={my_member.status}")
            except Exception as status_err:
                logger.error(f"[UTAG] Failed to check userbot membership: {status_err}")
                await message.reply_text("❌ Sizning akkauntingiz bu guruhda a'zo emas.")
                return

            # Fetch members based on role: admins get all, regular members get only admins
            member_filter = None if is_admin else ChatMembersFilter.ADMINISTRATORS
            async for member in user_client.get_chat_members(chat_id, filter=member_filter):
                u = member.user
                if u and not u.is_bot and u.username:
                    members.append(u.username)
        except Exception as e:
            logger.error(f"[UTAG] Failed to fetch members for chat {chat_id} using user {user_id}: {e}")
            err_str = str(e).upper()
            if "AUTH_KEY_UNREGISTERED" in err_str or "AUTH_KEY_INVALID" in err_str or "401" in err_str or "SESSION_EXPIRED" in err_str or "SESSION_REVOKED" in err_str:
                from session_manager import invalidate_user_client
                await invalidate_user_client(user_id)
                await message.reply_text("❌ **Sizning Telegram akkauntingiz sessiyasi bekor qilingan! (AUTH_KEY_UNREGISTERED)**\n\nBotga qayta kirish uchun **/start** tugmasini bosing.")
                return
            await message.reply_text("❌ Guruh a'zolarini o'qib bo'lmadi. Sizning akkauntingiz guruhda a'zo ekanligini tekshiring.")
            return
            
        if not members:
            await message.reply_text("📭 Guruhda tag qilinadigan a'zolar topilmadi.")
            return

        from config import user_settings
        settings = user_settings.get(user_id, {})
        
        success, err_msg = await self.utag_service.start_tagging(
            user_id, chat_id, client, user_client, members,
            target_message_content, use_random_messages, settings, text
        )
        
        if success:
            logger.info(f"User {user_id} started tagging task in chat {chat_id}.")
            try:
                # Use dynamic branding based on speed mode (SuperTag vs Standard)
                start_message = get_utag_start_message(settings)
                await message.reply_text(start_message)
            except:
                pass
        else:
            await message.reply_text(f"❌ {err_msg}")


utag_service = UtagService(default_settings)
utag_handlers = UtagHandlers(utag_service)


@Client.on_message(filters.private & filters.command("utag"))
@handle_errors("utag", "user_id", auto_retry=False)
async def utag_start_command(client: Client, message: Message):
    from feature_flags import gate_feature
    if not await gate_feature(message, "utag"):
        return
    await utag_handlers.handle_utag_start(client, message)


@Client.on_message(filters.private & filters.text)
@handle_errors("utag", "user_id", auto_retry=False)
async def utag_message_handler(client: Client, message: Message):
    await utag_handlers.handle_message_input(client, message)


@Client.on_callback_query(filters.regex("^(menu_utag|utag_start)$"))
@handle_errors("utag", "user_id", auto_retry=False)
async def utag_start_callback(client: Client, callback_query: CallbackQuery):
    from feature_flags import gate_feature
    if not await gate_feature(callback_query, "utag"):
        return
    await utag_handlers.handle_utag_start_callback(client, callback_query)


@Client.on_callback_query(filters.regex("^utag_add_command$"))
@handle_errors("utag", "user_id", auto_retry=False)
async def utag_add_command_callback(client: Client, callback_query: CallbackQuery):
    await utag_handlers.handle_add_command(client, callback_query)


@Client.on_callback_query(filters.regex("^utag_list_commands$"))
@handle_errors("utag", "user_id", auto_retry=False)
async def utag_list_commands_callback(client: Client, callback_query: CallbackQuery):
    await utag_handlers.handle_list_commands(client, callback_query)


@Client.on_callback_query(filters.regex("^utag_remove_command$"))
@handle_errors("utag", "user_id", auto_retry=False)
async def utag_remove_command_callback(client: Client, callback_query: CallbackQuery):
    await utag_handlers.handle_remove_command(client, callback_query)


@Client.on_callback_query(filters.regex("^utag_remove_(.+)$"))
@handle_errors("utag", "user_id", auto_retry=False)
async def utag_remove_specific_callback(client: Client, callback_query: CallbackQuery):
    command = callback_query.matches[0].group(1)
    await utag_handlers.handle_command_removal(client, callback_query, command)


@Client.on_callback_query(filters.regex("^utag_cancel$"))
@handle_errors("utag", "user_id", auto_retry=False)
async def utag_cancel_callback(client: Client, callback_query: CallbackQuery):
    await utag_handlers.handle_cancel(client, callback_query)


@Client.on_message(filters.text & filters.group)
@handle_errors("utag", "user_id", auto_retry=False)
async def group_utag_message_handler(client: Client, message: Message):
    await utag_handlers.handle_group_message(client, message)


@Client.on_callback_query(filters.regex(r"^stop_utag_(\d+)$"))
@handle_errors("utag", "user_id", auto_retry=False)
async def stop_utag_callback(client: Client, callback_query: CallbackQuery):
    chat_id = int(callback_query.matches[0].group(1))
    user_id = callback_query.from_user.id
    success = await utag_service.stop_tagging(user_id, chat_id)
    if success:
        await callback_query.answer("🛑 Jarayon to'xtatildi!", show_alert=True)
        try:
            await callback_query.message.edit_text("🛑 Jarayon to'xtatildi!")
        except:
            pass
    else:
        await callback_query.answer("⚠️ Faol jarayon topilmadi", show_alert=True)

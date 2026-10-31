import logging
import asyncio
import html
from pyrogram import Client, filters, ContinuePropagation
from pyrogram.types import Message, CallbackQuery
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from pyrogram.enums import MessageEntityType

from massdm_system.massdm_config import MassDMSettings, MassDMConstants, default_settings
from massdm_system.massdm_core import MassDMService, MassDMError, RateLimitError
from config import is_admin, user_states
from database import get_all_scraped_groups, get_members_by_group_paginated
from error_handler import handle_errors
from session_manager import get_user_client

logger = logging.getLogger(__name__)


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
            # For other entity types, just escape the text (we could add full HTML support later)
            result += html.escape(entity_text)
        
        last_offset = entity.offset + entity.length

    # Add remaining text
    result += html.escape(text[last_offset:])

    return result


class MassDMHandlers:
    
    def __init__(self, massdm_service: MassDMService):
        self.massdm_service = massdm_service
        self.settings = default_settings
        self.user_states = user_states
        self.user_data = {}
    
    def _is_admin(self, user_id: int) -> bool:
        return is_admin(user_id)
    
    @handle_errors("massdm", "user_id", auto_retry=False)
    async def handle_start_massdm(self, client: Client, message: Message):
        user_id = message.from_user.id
        
        if not await self._check_access(user_id):
            await message.reply_text("⛔️ Ruxsat yo'q!")
            return
        
        active_task = await self.massdm_service.get_user_task(user_id)
        if active_task:
            await message.reply_text("⚠️ Sizda allaqachon aktiv MassDM bor!")
            return
        
        groups = await get_all_scraped_groups(owner_id=user_id)
        if not groups:
            await message.reply_text(self.settings.messages["no_groups"])
            return
        
        keyboard = self._build_group_selection_keyboard(groups)
        await message.reply_text(
            self.settings.messages["select_group"],
            reply_markup=keyboard
        )
        
        self.user_states[user_id] = MassDMConstants.STATE_SETUP_SELECT_GROUP

    async def handle_start_massdm_callback(self, client: Client, callback_query: CallbackQuery):
        user_id = callback_query.from_user.id
        
        if not await self._check_access(user_id):
            await callback_query.answer("⛔️ Ruxsat yo'q!", show_alert=True)
            return
        
        active_task = await self.massdm_service.get_user_task(user_id)
        if active_task:
            await callback_query.answer("⚠️ Sizda allaqachon aktiv MassDM bor!", show_alert=True)
            return
        
        groups = await get_all_scraped_groups(owner_id=user_id)
        if not groups:
            await callback_query.message.edit_text(self.settings.messages["no_groups"])
            await callback_query.answer()
            return
        
        keyboard = self._build_group_selection_keyboard(groups)
        await callback_query.message.edit_text(
            self.settings.messages["select_group"],
            reply_markup=keyboard
        )
        
        self.user_states[user_id] = MassDMConstants.STATE_SETUP_SELECT_GROUP
        await callback_query.answer()
    
    def _build_group_selection_keyboard(self, groups: list) -> InlineKeyboardMarkup:
        buttons = []
        for group in groups[:10]:
            group_id = group["group_id"]
            group_title = group["group_title"][:30]
            buttons.append([
                InlineKeyboardButton(
                    group_title,
                    callback_data=f"{MassDMConstants.CALLBACK_MASSDM_SELECT_GROUP_PREFIX}{group_id}"
                )
            ])
        
        buttons.append([InlineKeyboardButton(MassDMConstants.BUTTON_CANCEL, callback_data=MassDMConstants.CALLBACK_MASSDM_CANCEL)])
        
        return InlineKeyboardMarkup(buttons)
    
    @handle_errors("massdm", "user_id", auto_retry=False)
    async def handle_group_selection(self, client: Client, callback_query: CallbackQuery, group_id: str):
        user_id = callback_query.from_user.id
        
        self.user_data[user_id] = {"group_id": int(group_id)}
        
        self.user_states[user_id] = MassDMConstants.STATE_SETUP_ENTER_MESSAGE
        
        await callback_query.message.edit_text(
            self.settings.messages["enter_message"],
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton(MassDMConstants.BUTTON_CANCEL, callback_data=MassDMConstants.CALLBACK_MASSDM_CANCEL)]
            ])
        )
        
        await callback_query.answer()
    
    async def handle_message_input(self, client: Client, message: Message):
        user_id = message.from_user.id

        if self.user_states.get(user_id) != MassDMConstants.STATE_SETUP_ENTER_MESSAGE:
            raise ContinuePropagation

        # Convert message with custom emoji entities to HTML format
        message_text = _convert_entities_to_html(message)
        self.user_data[user_id]["message"] = message_text

        self.user_states[user_id] = MassDMConstants.STATE_SETUP_CONFIRM

        group_id = self.user_data[user_id]["group_id"]
        message_text = self.user_data[user_id]["message"]

        preview = f"📁 Baza: `{group_id}`\n\n✍️ Xabar:\n{message_text[:200]}..."

        keyboard = InlineKeyboardMarkup([
            [
                InlineKeyboardButton(MassDMConstants.BUTTON_CONFIRM, callback_data=MassDMConstants.CALLBACK_MASSDM_CONFIRM),
                InlineKeyboardButton(MassDMConstants.BUTTON_CANCEL, callback_data=MassDMConstants.CALLBACK_MASSDM_CANCEL)
            ]
        ])

        await message.reply_text(
            f"{self.settings.messages['confirm_start']}\n\n{preview}",
            reply_markup=keyboard
        )
    
    @handle_errors("massdm", "user_id", auto_retry=False)
    async def handle_confirm_start(self, client: Client, callback_query: CallbackQuery):
        user_id = callback_query.from_user.id

        group_id = self.user_data[user_id]["group_id"]
        message_text = self.user_data[user_id]["message"]

        members = await get_members_by_group_paginated(group_id, 0, 1000)
        if not members:
            await callback_query.message.edit_text(self.settings.messages["no_members"])
            await callback_query.answer()
            return

        from session_manager import get_user_client
        try:
            user_client = await get_user_client(user_id)
            if not user_client or not user_client.is_connected:
                raise Exception("User client not connected")
        except Exception as e:
            error_type = type(e).__name__
            error_detail = f"{error_type}: {str(e)}"
            logger.error(f"[MassDM] Failed to get user client: {error_detail}")
            await callback_query.message.edit_text(
                f"❌ **Sessiya xatosi**\n\n"
                f"Xatolik turi: `{error_type}`\n"
                f"Tafsilot: `{str(e)}`\n\n"
                f"Iltimos, akkauntingizni qayta ulang va qaytadan urinib ko'ring.",
                parse_mode=None
            )
            await callback_query.answer()
            return

        stop_flag = [False]
        execution_error = None

        async def status_callback(stats):
            nonlocal execution_error
            try:
                if stats.get("auto_stop_reason") or stats.get("progress") >= 100:
                    if stats.get("auto_stop_reason"):
                        final_text = self.settings.messages["auto_stopped"].format(
                            reason=stats["auto_stop_reason"],
                            success=stats["success"],
                            failed=stats["failed"]
                        )
                    elif stats.get("progress") >= 100:
                        final_text = self.settings.messages["completed"].format(
                            success=stats["success"],
                            failed=stats["failed"],
                            total=stats["total"]
                        )
                    else:
                        final_text = self.settings.messages["stopped"].format(
                            success=stats["success"],
                            failed=stats["failed"],
                            total=stats["total"]
                        )

                    keyboard = None
                    if stats.get("failed", 0) > 0:
                        keyboard = InlineKeyboardMarkup([
                            [InlineKeyboardButton("❌ Xatolik sababini ko'rish", callback_data="massdm_errors_0")]
                        ])

                    await callback_query.message.edit_text(final_text, reply_markup=keyboard, parse_mode=None)
                else:
                    progress_text = self.settings.messages["progress"].format(
                        success=stats["success"],
                        failed=stats["failed"],
                        progress=int(stats["progress"])
                    )
                    await callback_query.message.edit_text(progress_text, parse_mode=None)
            except Exception as e:
                execution_error = f"StatusCallbackError: {type(e).__name__}: {str(e)}"
                logger.error(f"[MassDM] Status callback error: {execution_error}")

        import asyncio
        from task_supervisor import schedule_guarded

        try:
            task = schedule_guarded("MassDM Task", self.massdm_service.start_massdm(
                user_id,
                user_client,
                members,
                message_text,
                status_callback,
                stop_flag,
                group_id
            ))
        except Exception as e:
            error_type = type(e).__name__
            error_detail = f"{error_type}: {str(e)}"
            logger.error(f"[MassDM] Task start failed: {error_detail}")
            await callback_query.message.edit_text(
                f"❌ **MassDM boshlashda xatolik**\n\n"
                f"Xatolik turi: `{error_type}`\n"
                f"Tafsilot: `{str(e)}`",
                parse_mode=None
            )
            await callback_query.answer()
            return

        self.user_states[user_id] = MassDMConstants.STATE_RUNNING

        keyboard = InlineKeyboardMarkup([
            [
                InlineKeyboardButton(MassDMConstants.BUTTON_STOP, callback_data=MassDMConstants.CALLBACK_MASSDM_STOP)
            ]
        ])

        await callback_query.message.edit_text(
            "🚀 **MassDM boshlandi!**",
            reply_markup=keyboard
        )

        await callback_query.answer()
    
    async def handle_stop(self, client: Client, callback_query: CallbackQuery):
        user_id = callback_query.from_user.id
        
        success = await self.massdm_service.stop_massdm(user_id)
        
        if success:
            self.user_states[user_id] = MassDMConstants.STATE_STOPPED
            
            task = await self.massdm_service.get_user_task(user_id)
            keyboard = None
            if task and "tracker" in task:
                tracker = task["tracker"]
                if tracker.failed > 0:
                    keyboard = InlineKeyboardMarkup([
                        [InlineKeyboardButton("❌ Xatolik sababini ko'rish", callback_data="massdm_errors_0")]
                    ])
            
            await callback_query.message.edit_text(
                self.settings.messages["stopped"],
                reply_markup=keyboard
            )
        else:
            from queue_manager import queue_manager
            removed = await queue_manager.remove_from_queue(user_id)
            if removed:
                await callback_query.message.edit_text(
                    "🛑 **Tarqatish navbati bekor qilindi.**",
                    reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Asosiy menyu", callback_data="menu_main")]])
                )
                await callback_query.answer("Navbat bekor qilindi!", show_alert=True)
                return
            else:
                await callback_query.answer("MassDM topilmadi yoki allaqachon yakunlangan.", show_alert=True)
    
    async def handle_cancel(self, client: Client, callback_query: CallbackQuery):
        user_id = callback_query.from_user.id
        
        self.user_states.pop(user_id, None)
        self.user_data.pop(user_id, None)
        
        await callback_query.message.edit_text("❌ Bekor qilindi.")
        await callback_query.answer()
    
    async def _check_access(self, user_id: int) -> bool:
        return True
    
    async def handle_toggle_autostop(self, client: Client, callback_query: CallbackQuery):
        user_id = callback_query.from_user.id
        
        current_settings = await self.massdm_service._get_user_settings(user_id)
        auto_stop = current_settings.get("auto_stop_on_high_risk", True)
        
        new_setting = not auto_stop
        await self.massdm_service.set_user_settings(user_id, {"auto_stop_on_high_risk": new_setting})
        
        status = "✅ YOQILGAN" if new_setting else "❌ O'CHIRILGAN"
        auto_stop_btn = "✅ Auto-Stop: YOQIQ" if new_setting else "❌ Auto-Stop: O'CHIQ"
        
        await callback_query.message.edit_text(
            f"🛡 **Emergency Auto-Stop rejimi:** {status}\n\n"
            f"**Yoqilganda:** Kritik xavf aniqlansa (SpamBot cheklovi, ketma-ket 5+ xato, "
            f"300+ soniya FloodWait) MassDM jarayoni AVTOMATIK to'xtatiladi va "
            f"kelgan joyidan davom ettirish imkoniyati beriladi.\n\n"
            f"**O'chirilganda:** Jarayon hech qachon avtomatik to'xtatilmaydi — "
            f"faqat ogohlantirish yuboriladi va tezlik sekinlashtiriladi.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton(auto_stop_btn, callback_data="massdm_toggle_autostop")],
                [InlineKeyboardButton("🏠 Asosiy menyu", callback_data="menu_main")]
            ])
        )
        await callback_query.answer()
    
    async def handle_view_errors(self, client: Client, callback_query: CallbackQuery, page: int):
        user_id = callback_query.from_user.id
        
        errors = await self.massdm_service.get_completed_task_errors(user_id)
        
        if not errors:
            task = await self.massdm_service.get_user_task(user_id)
            if task and "tracker" in task:
                errors = task["tracker"].errors
        
        if not errors:
            await callback_query.answer("Xato ma'lumotlari topilmadi yoki muddati o'tgan.", show_alert=True)
            return
        
        PER_PAGE = 50
        total = len(errors)
        total_pages = max(1, (total + PER_PAGE - 1) // PER_PAGE)
        page = max(0, min(page, total_pages - 1))
        
        start = page * PER_PAGE
        chunk = errors[start : start + PER_PAGE]
        
        reason_counts = {}
        for _, reason in chunk:
            reason_counts[reason] = reason_counts.get(reason, 0) + 1
        
        summary_lines = [f"  {reason}: <b>{count}</b> ta" for reason, count in sorted(reason_counts.items(), key=lambda x: -x[1])]
        
        header = (
            f"<b>❌ Xato sabablari ({total} ta)</b>\n"
            f"<i>Sahifa {page + 1} / {total_pages}</i>\n\n"
            + "\n".join(summary_lines)
            + "\n\n" + "─" * 20 + "\n"
        )
        
        lines = []
        for i, (display, reason) in enumerate(chunk, start + 1):
            lines.append(f"{i}. {display} — {reason}")
        
        text = header + "\n".join(lines)
        
        if len(text) > 4090:
            text = text[:4087] + "..."
        
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton("⬅️ Oldingi", callback_data=f"massdm_errors_{page - 1}"))
        if page < total_pages - 1:
            nav.append(InlineKeyboardButton("Keyingi ➡️", callback_data=f"massdm_errors_{page + 1}"))
        
        buttons = []
        if nav:
            buttons.append(nav)
        buttons.append([InlineKeyboardButton("🔙 Orqaga", callback_data="menu_main")])
        
        await callback_query.message.edit_text(
            text,
            parse_mode=None,
            reply_markup=InlineKeyboardMarkup(buttons),
            disable_web_page_preview=True
        )
        await callback_query.answer()
    
    async def handle_delete_options(self, client: Client, callback_query: CallbackQuery):
        user_id = callback_query.from_user.id
        
        task = await self.massdm_service.get_user_task(user_id)
        if not task or "tracker" not in task:
            await callback_query.answer("O'chirish uchun xabarlar topilmadi!", show_alert=True)
            return
        
        await callback_query.message.edit_text(
            "🗑 **Tarqatilgan xabarlarni o'chirish**\n\n"
            "Nimani o'chirmoqchisiz?\n\n"
            "• **Faqat rek habari:** Faqat yuborilgan reklama xabari o'chadi.\n"
            "• **Butun chat:** Shu foydalanuvchilar bilan bo'lgan BARCHA yozishmalar o'chib ketadi.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("1️⃣ Faqat rek habari", callback_data="massdm_del_ad")],
                [InlineKeyboardButton("2️⃣ Butun chat", callback_data="massdm_del_all")],
                [InlineKeyboardButton("🔙 Orqaga", callback_data="menu_main")]
            ])
        )
        await callback_query.answer()
    
    async def handle_delete_ads(self, client: Client, callback_query: CallbackQuery):
        user_id = callback_query.from_user.id
        
        task = await self.massdm_service.get_user_task(user_id)
        if not task or "tracker" not in task:
            await callback_query.answer("Xabarlar topilmadi", show_alert=True)
            return
        
        status_msg = await callback_query.message.edit_text("🗑 Faqat tarqatilgan xabarlar o'chirilmoqda...")
        
        try:
            user_client = await get_user_client(user_id)
            deleted = 0
            
            tracker = task.get("tracker")
            history = tracker.history if tracker else {}
            
            for target_user_id, msg_id in history.items():
                if msg_id == 0:
                    continue
                try:
                    await user_client.delete_messages(target_user_id, msg_id)
                    deleted += 1
                except Exception:
                    pass
                await asyncio.sleep(0.5)
            
            await status_msg.edit_text(
                f"✅ **Xabarlar o'chirildi!**\n\n🗑 O'chirilgan xabarlar soni: {deleted}",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Asosiy menyu", callback_data="menu_main")]])
            )
        except Exception as e:
            logger.error(f"Delete ads error: {e}")
            await status_msg.edit_text(f"❌ Xatolik: {e}")
        
        await callback_query.answer()
    
    async def handle_delete_all(self, client: Client, callback_query: CallbackQuery):
        user_id = callback_query.from_user.id
        
        task = await self.massdm_service.get_user_task(user_id)
        if not task or "tracker" not in task:
            await callback_query.answer("Xabarlar topilmadi", show_alert=True)
            return
        
        status_msg = await callback_query.message.edit_text("🗑 Chatlar butunlay tozalanmoqda...")
        
        try:
            user_client = await get_user_client(user_id)
            deleted = 0
            
            tracker = task.get("tracker")
            history = tracker.history if tracker else {}
            
            for target_user_id in list(history.keys()):
                try:
                    await user_client.delete_history(target_user_id)
                    deleted += 1
                except Exception:
                    pass
                await asyncio.sleep(0.5)
            
            await status_msg.edit_text(
                f"✅ **Chatlar butunlay tozalandi!**\n\n🗑 Tozalangan chatlar soni: {deleted}",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Asosiy menyu", callback_data="menu_main")]])
            )
        except Exception as e:
            logger.error(f"Delete all error: {e}")
            await status_msg.edit_text(f"❌ Xatolik: {e}")
        
        await callback_query.answer()


massdm_service = MassDMService(default_settings)
massdm_handlers = MassDMHandlers(massdm_service)


@Client.on_message(filters.private & filters.command("massdm"))
@handle_errors("massdm", "user_id", auto_retry=False)
async def massdm_start_command(client: Client, message: Message):
    from feature_flags import gate_feature
    if not await gate_feature(message, "massdm"):
        return
    await massdm_handlers.handle_start_massdm(client, message)


@Client.on_message(filters.private & filters.text, group=5)
@handle_errors("massdm", "user_id", auto_retry=False)
async def massdm_message_handler(client: Client, message: Message):
    await massdm_handlers.handle_message_input(client, message)


@Client.on_callback_query(filters.regex("^massdm_select_(.+)$"))
@handle_errors("massdm", "user_id", auto_retry=False)
async def massdm_select_group_callback(client: Client, callback_query: CallbackQuery):
    group_id = callback_query.matches[0].group(1)
    await massdm_handlers.handle_group_selection(client, callback_query, group_id)


@Client.on_callback_query(filters.regex("^massdm_confirm$"))
@handle_errors("massdm", "user_id", auto_retry=False)
async def massdm_confirm_callback(client: Client, callback_query: CallbackQuery):
    await massdm_handlers.handle_confirm_start(client, callback_query)


@Client.on_callback_query(filters.regex("^massdm_stop$"))
@handle_errors("massdm", "user_id", auto_retry=False)
async def massdm_stop_callback(client: Client, callback_query: CallbackQuery):
    await massdm_handlers.handle_stop(client, callback_query)


@Client.on_callback_query(filters.regex("^massdm_cancel$"))
@handle_errors("massdm", "user_id", auto_retry=False)
async def massdm_cancel_callback(client: Client, callback_query: CallbackQuery):
    await massdm_handlers.handle_cancel(client, callback_query)


@Client.on_callback_query(filters.regex("^menu_massdm$"))
@handle_errors("massdm", "user_id", auto_retry=False)
async def massdm_start_callback(client: Client, callback_query: CallbackQuery):
    from feature_flags import gate_feature
    if not await gate_feature(callback_query, "massdm"):
        return
    await massdm_handlers.handle_start_massdm_callback(client, callback_query)


@Client.on_callback_query(filters.regex("^massdm_toggle_autostop$"))
@handle_errors("massdm", "user_id", auto_retry=False)
async def massdm_toggle_autostop_callback(client: Client, callback_query: CallbackQuery):
    await massdm_handlers.handle_toggle_autostop(client, callback_query)


@Client.on_callback_query(filters.regex(r"^massdm_errors_(\d+)$"))
@handle_errors("massdm", "user_id", auto_retry=False)
async def massdm_errors_callback(client: Client, callback_query: CallbackQuery):
    page = int(callback_query.matches[0].group(1))
    await massdm_handlers.handle_view_errors(client, callback_query, page)


@Client.on_callback_query(filters.regex("^massdm_delete_opts$"))
@handle_errors("massdm", "user_id", auto_retry=False)
async def massdm_delete_opts_callback(client: Client, callback_query: CallbackQuery):
    await massdm_handlers.handle_delete_options(client, callback_query)


@Client.on_callback_query(filters.regex("^massdm_del_ad$"))
@handle_errors("massdm", "user_id", auto_retry=False)
async def massdm_del_ad_callback(client: Client, callback_query: CallbackQuery):
    await massdm_handlers.handle_delete_ads(client, callback_query)


@Client.on_callback_query(filters.regex("^massdm_del_all$"))
@handle_errors("massdm", "user_id", auto_retry=False)
async def massdm_del_all_callback(client: Client, callback_query: CallbackQuery):
    await massdm_handlers.handle_delete_all(client, callback_query)

from pyrogram import Client, filters
from pyrogram.enums import ChatMemberStatus
from pyrogram.types import Message
from config import is_admin, SAY_COMMAND_ENABLED

import time

_group_admin_cache = {}
_GROUP_ADMIN_CACHE_TTL = 60


async def say_admin_filter(client: Client, _, message: Message):
    if message.from_user and is_admin(message.from_user.id):
        return True

    if message.sender_chat and message.sender_chat.id == message.chat.id:
        return True
    if message.from_user and message.from_user.id == 1087968824:
        return True

    if not message.from_user:
        return False

    chat_id = message.chat.id
    user_id = message.from_user.id
    now = time.time()

    chat_cache = _group_admin_cache.setdefault(chat_id, {})
    cached = chat_cache.get(user_id)
    if cached:
        is_grp_admin, ts = cached
        if now - ts < _GROUP_ADMIN_CACHE_TTL:
            return is_grp_admin

    try:
        member = await client.get_chat_member(chat_id, user_id)
        result = member.status in (ChatMemberStatus.OWNER, ChatMemberStatus.ADMINISTRATOR)
    except Exception:
        result = False

    chat_cache[user_id] = (result, now)
    return result


say_admin_only = filters.create(say_admin_filter)


if SAY_COMMAND_ENABLED:
    @Client.on_message(filters.command("say") & filters.group & say_admin_only)
    async def say_command_handler(client: Client, message: Message):

        if len(message.command) < 2:
            return

        parts = message.text.split(maxsplit=1)
        if len(parts) < 2:
            return

        args_text = parts[1].strip()
        if not args_text:
            return

        lower_args = args_text.lower()

        if lower_args.startswith("anon ") or lower_args == "anon":
            msg_text = args_text[4:].strip()
            if not msg_text:
                return

            reply_text = f"Anonim habari - {msg_text}"
        else:
            msg_text = args_text
            user = message.from_user

            if not user:
                return

            if user.username:
                user_str = f"@{user.username}"
            else:
                name = user.first_name or "Foydalanuvchi"
                user_str = f"[{name}](tg://user?id={user.id})"

            reply_text = f"{user_str} - {msg_text}"

        reply_to_id = message.reply_to_message.id if message.reply_to_message else None

        try:
            await message.delete()
        except Exception:
            pass

        await client.send_message(message.chat.id, reply_text, reply_to_message_id=reply_to_id)

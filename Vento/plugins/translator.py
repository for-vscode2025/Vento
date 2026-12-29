"""🌐 Tarjimon — Free multi-endpoint translator with TTS."""
import asyncio
import logging
import aiohttp
from pyrogram import Client, filters, ContinuePropagation, StopPropagation, enums
from pyrogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from config import user_states
from urllib.parse import quote

logger = logging.getLogger(__name__)

# Cache for TTS voice messages to enable self-cleaning
_tts_cache: dict[int, dict] = {}  # {user_id: {msg_id: {"voice_msg_id": int, "text": str, "lang": str}}}

# Language pairs for interactive mode
LANG_PAIRS = {
    "auto_uz": ("auto", "uz", "🇺🇿 O'zbek"),
    "uz_en": ("uz", "en", "🇺🇸 Ingliz"),
    "en_uz": ("en", "uz", "🇺🇿 O'zbek"),
    "uz_ru": ("uz", "ru", "🇷🇺 Rus"),
    "ru_uz": ("ru", "uz", "🇺🇿 O'zbek"),
    "auto_tr": ("auto", "tr", "🇹🇷 Turk"),
    "auto_ar": ("auto", "ar", "🇸🇦 Arab"),
    "auto_ko": ("auto", "ko", "🇰🇷 Koreys"),
}

# Valid language codes for /tr command
VALID_LANGS = {"uz", "en", "ru", "tr", "ar", "ko", "de", "fr", "es", "it", "ja", "zh", "hi", "auto"}


async def translate_text(text: str, target_lang: str = "uz", source_lang: str = "auto") -> tuple[str, str]:
    """
    Translate text using Google Translate (free) with MyMemory fallback.
    Returns (translated_text, detected_lang).
    """
    detected = source_lang
    
    try:
        # Try Google Translate first
        url = f"https://translate.googleapis.com/translate_a/single?client=gtx&sl={source_lang}&tl={target_lang}&dt=t&q={quote(text)}"
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
            async with session.get(url) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    if data and data[0]:
                        translated = "".join([item[0] for item in data[0] if item[0]])
                        if translated:
                            return translated, detected
    except Exception as e:
        logger.warning(f"Google Translate failed: {e}")
    
    try:
        # Fallback to MyMemory
        url = f"https://api.mymemory.translated.net/get?q={quote(text)}&langpair={source_lang}|{target_lang}"
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
            async with session.get(url) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    if data.get("responseStatus") == 200:
                        translated = data["responseData"]["translatedText"]
                        detected = data["responseData"].get("detectedLanguage", source_lang)
                        return translated, detected
    except Exception as e:
        logger.warning(f"MyMemory fallback failed: {e}")
    
    return text, detected


async def send_tts_voice(client: Client, chat_id: int, text: str, lang: str) -> Message | None:
    """Send TTS voice note using Google's free TTS endpoint."""
    try:
        url = f"https://translate.googleapis.com/translate_tts?tl={lang}&client=tw-ob&ie=UTF-8&q={quote(text)}"
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
            async with session.get(url) as resp:
                if resp.status == 200:
                    audio_data = await resp.read()
                    import io
                    voice_file = io.BytesIO(audio_data)
                    voice_file.name = f"tts_{lang}.mp3"
                    msg = await client.send_voice(chat_id, voice_file)
                    return msg
    except Exception as e:
        logger.warning(f"TTS failed: {e}")
    return None


def build_tr_keyboard(pair: str, with_tts: bool = True, with_swap: bool = False) -> InlineKeyboardMarkup:
    """Build translator inline keyboard."""
    buttons = []
    
    if with_tts:
        buttons.append([InlineKeyboardButton("🔊 Ovozli eshitish", callback_data=f"tr_tts_{pair}")])
    
    if with_swap:
        buttons.append([InlineKeyboardButton("🔄 Teskari tarjima", callback_data=f"tr_swap_{pair}")])
    
    buttons.append([InlineKeyboardButton("🌐 Tilni o'zgartirish", callback_data="tr_menu")])
    buttons.append([InlineKeyboardButton("🗑 Yopish", callback_data="tr_del_msg")])
    
    return InlineKeyboardMarkup(buttons)


def build_lang_selector_keyboard() -> InlineKeyboardMarkup:
    """Build language pair selector keyboard."""
    buttons = [
        [InlineKeyboardButton("🔄 Avto → 🇺🇿 O'zbekcha", callback_data="tr_lang_auto_uz")],
        [InlineKeyboardButton("🇺🇿 O'zbek → 🇺🇸 Ingliz", callback_data="tr_lang_uz_en"), InlineKeyboardButton("🇺🇸 Ingliz → 🇺🇿 O'zbek", callback_data="tr_lang_en_uz")],
        [InlineKeyboardButton("🇺🇿 O'zbek → 🇷🇺 Rus", callback_data="tr_lang_uz_ru"), InlineKeyboardButton("🇷🇺 Rus → 🇺🇿 O'zbek", callback_data="tr_lang_ru_uz")],
        [InlineKeyboardButton("🇹🇷 Turk", callback_data="tr_lang_auto_tr"), InlineKeyboardButton("🇸🇦 Arab", callback_data="tr_lang_auto_ar"), InlineKeyboardButton("🇰🇷 Koreys", callback_data="tr_lang_auto_ko")],
        [InlineKeyboardButton("🔙 Bosh menyu", callback_data="tr_exit")]
    ]
    return InlineKeyboardMarkup(buttons)


@Client.on_message(filters.command("tr") & ~filters.bot, group=-5)
async def tr_command(client: Client, message: Message):
    """Handle /tr command (inline text or reply-based)."""
    uid = message.from_user.id if message.from_user else 0
    args = message.text.split(maxsplit=2)[1:] if len(message.text.split()) > 1 else []
    
    target_lang = "uz"
    text_to_translate = ""
    
    # Case A: Reply to a message
    if message.reply_to_message:
        reply_msg = message.reply_to_message
        text_to_translate = reply_msg.text or reply_msg.caption or ""
        if args and args[0].lower() in VALID_LANGS:
            target_lang = args[0].lower()
    
    # Case B: Inline text /tr <lang> <text> or /tr <text>
    elif args:
        if args[0].lower() in VALID_LANGS:
            target_lang = args[0].lower()
            text_to_translate = " ".join(args[1:]) if len(args) > 1 else ""
        else:
            text_to_translate = " ".join(args)
    
    if not text_to_translate:
        await message.reply_text(
            "🌐 **Tarjimon**\n\n"
            "Ishlatish:\n"
            "• `/tr uz salom` — tarjima qilish\n"
            "• `/tr` (xabarga javob) — javoblangan xabarni tarjima qilish\n"
            "• `/translate` — interaktiv rejim",
            parse_mode=enums.ParseMode.MARKDOWN
        )
        return
    
    translated, detected = await translate_text(text_to_translate, target_lang)
    
    response_text = f"🌐 **Tarjima** ({detected} → {target_lang})\n\n{translated}"
    
    pair = f"{detected}_{target_lang}"
    with_tts = target_lang != "uz"
    keyboard = build_tr_keyboard(pair, with_tts=with_tts, with_swap=False)
    
    msg = await message.reply_text(response_text, reply_markup=keyboard, parse_mode=enums.ParseMode.MARKDOWN)
    
    # Cache for TTS
    _tts_cache[uid] = _tts_cache.get(uid, {})
    _tts_cache[uid][msg.id] = {"text": translated, "lang": target_lang, "voice_msg_id": None}
    
    raise StopPropagation


@Client.on_message(filters.command("translate") & filters.private)
async def translate_command(client: Client, message: Message):
    """Handle /translate command — enter interactive mode."""
    uid = message.from_user.id if message.from_user else 0
    
    keyboard = build_lang_selector_keyboard()
    await message.reply_text(
        "🌐 **Tarjimon**\n\n"
        "Tarjima yo'nalishini tanlang:",
        reply_markup=keyboard,
        parse_mode=enums.ParseMode.MARKDOWN
    )
    raise StopPropagation


@Client.on_message(filters.private & filters.regex(r"^🌐 Tarjimon$"))
async def translator_button_handler(client: Client, message: Message):
    """Backup handler for 🌐 Tarjimon button."""
    await translate_command(client, message)
    raise StopPropagation


@Client.on_message(filters.private & filters.text, group=-15)
async def tr_mode_handler(client: Client, message: Message):
    """Handle text in interactive translator mode."""
    uid = message.from_user.id if message.from_user else 0
    state = user_states.get(uid, "")
    
    if not state.startswith("tr_mode:"):
        raise ContinuePropagation
    
    pair = state.split(":")[1]
    if pair not in LANG_PAIRS:
        user_states.pop(uid, None)
        raise ContinuePropagation
    
    src, tgt, label = LANG_PAIRS[pair]
    text = message.text or ""
    
    if not text:
        raise ContinuePropagation
    
    translated, detected = await translate_text(text, tgt, src)
    
    response_text = f"🌐 **Tarjima** ({detected} → {tgt})\n\n{translated}"
    with_tts = tgt != "uz"
    keyboard = build_tr_keyboard(pair, with_tts=with_tts, with_swap=True)
    
    msg = await message.reply_text(response_text, reply_markup=keyboard, parse_mode=enums.ParseMode.MARKDOWN)
    
    # Cache for TTS
    _tts_cache[uid] = _tts_cache.get(uid, {})
    _tts_cache[uid][msg.id] = {"text": translated, "lang": tgt, "voice_msg_id": None}
    
    raise StopPropagation


@Client.on_callback_query(filters.regex("^tr_lang_"))
async def tr_lang_callback(client: Client, cq: CallbackQuery):
    """Handle language pair selection."""
    uid = cq.from_user.id
    pair = cq.data.split("_", 2)[2]
    
    if pair not in LANG_PAIRS:
        await cq.answer("Noto'g'ri til juftligi", show_alert=True)
        return
    
    src, tgt, label = LANG_PAIRS[pair]
    user_states[uid] = f"tr_mode:{pair}"
    
    await cq.message.edit_text(
        f"🌐 **Tarjimon**\n\n"
        f"Hozirgi rejim: {label}\n\n"
        f"Xabar yuboring — avtomatik tarjima qilinadi!",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🌐 Tilni o'zgartirish", callback_data="tr_menu")],
            [InlineKeyboardButton("🚪 Chiqish", callback_data="tr_exit")]
        ]),
        parse_mode=enums.ParseMode.MARKDOWN
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^tr_tts_"))
async def tr_tts_callback(client: Client, cq: CallbackQuery):
    """Handle TTS voice pronunciation request."""
    uid = cq.from_user.id
    pair = cq.data.split("_", 2)[2]
    
    # Find cached translation
    cached = _tts_cache.get(uid, {}).get(cq.message.id)
    if not cached:
        await cq.answer("Tarjima topilmadi", show_alert=True)
        return
    
    text = cached["text"]
    lang = cached["lang"]
    
    await cq.answer("Ovozli eshitish...")
    
    voice_msg = await send_tts_voice(client, cq.message.chat.id, text, lang)
    if voice_msg:
        # Update cache with voice message ID
        _tts_cache[uid][cq.message.id]["voice_msg_id"] = voice_msg.id
        
        # Add self-cleaning delete button to voice message
        await voice_msg.edit_reply_markup(
            InlineKeyboardMarkup([
                [InlineKeyboardButton("🗑 Yopish", callback_data=f"tr_del_voice_{voice_msg.id}")]
            ])
        )


@Client.on_callback_query(filters.regex("^tr_del_voice_"))
async def tr_del_voice_callback(client: Client, cq: CallbackQuery):
    """Delete voice message on button click."""
    voice_msg_id = int(cq.data.split("_")[4])
    try:
        await client.delete_messages(cq.message.chat.id, voice_msg_id)
        await cq.answer("Ovozli xabar o'chirildi")
    except Exception as e:
        logger.warning(f"Failed to delete voice message: {e}")
        await cq.answer("Xabarni o'chirib bo'lmadi", show_alert=True)


@Client.on_callback_query(filters.regex("^tr_del_msg"))
async def tr_del_msg_callback(client: Client, cq: CallbackQuery):
    """Delete translation message."""
    try:
        await cq.message.delete()
        await cq.answer()
    except Exception as e:
        logger.warning(f"Failed to delete message: {e}")
        await cq.answer("Xabarni o'chirib bo'lmadi", show_alert=True)


@Client.on_callback_query(filters.regex("^tr_swap_"))
async def tr_swap_callback(client: Client, cq: CallbackQuery):
    """Reverse translation direction."""
    uid = cq.from_user.id
    pair = cq.data.split("_", 2)[2]
    
    if pair not in LANG_PAIRS:
        await cq.answer("Noto'g'ri til juftligi", show_alert=True)
        return
    
    src, tgt, label = LANG_PAIRS[pair]
    # Swap: find reverse pair
    reverse_pair = f"{tgt}_{src}"
    if reverse_pair not in LANG_PAIRS:
        reverse_pair = f"auto_{tgt}"
    
    if reverse_pair not in LANG_PAIRS:
        await cq.answer("Teskari tarjima mumkin emas", show_alert=True)
        return
    
    # Get cached text
    cached = _tts_cache.get(uid, {}).get(cq.message.id)
    if not cached:
        await cq.answer("Tarjima topilmadi", show_alert=True)
        return
    
    # Translate back
    text_to_translate = cached["text"]
    new_src, new_tgt, new_label = LANG_PAIRS[reverse_pair]
    
    translated, detected = await translate_text(text_to_translate, new_tgt, new_src)
    
    response_text = f"🌐 **Tarjima** ({detected} → {new_tgt})\n\n{translated}"
    with_tts = new_tgt != "uz"
    keyboard = build_tr_keyboard(reverse_pair, with_tts=with_tts, with_swap=True)
    
    await cq.message.edit_text(response_text, reply_markup=keyboard, parse_mode=enums.ParseMode.MARKDOWN)
    
    # Update cache
    _tts_cache[uid][cq.message.id] = {"text": translated, "lang": new_tgt, "voice_msg_id": None}
    await cq.answer()


@Client.on_callback_query(filters.regex("^tr_menu"))
async def tr_menu_callback(client: Client, cq: CallbackQuery):
    """Show language selector menu."""
    keyboard = build_lang_selector_keyboard()
    await cq.message.edit_text(
        "🌐 **Tarjimon**\n\n"
        "Tarjima yo'nalishini tanlang:",
        reply_markup=keyboard,
        parse_mode=enums.ParseMode.MARKDOWN
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^tr_exit"))
async def tr_exit_callback(client: Client, cq: CallbackQuery):
    """Exit interactive translator mode."""
    uid = cq.from_user.id
    user_states.pop(uid, None)
    
    await cq.message.edit_text(
        "🌐 **Tarjimon**\n\n"
        "Rejimdan chiqildi. `/translate` bilan qayta kirishingiz mumkin.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Bosh menyu", callback_data="menu_main")]
        ]),
        parse_mode=enums.ParseMode.MARKDOWN
    )
    await cq.answer()

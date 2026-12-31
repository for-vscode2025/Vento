import os
import io
import time
import random
import asyncio
import logging
from pyrogram import Client, filters, idle
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton, Message, CallbackQuery, BotCommand, BotCommandScopeDefault
from pyrogram.errors import UserNotParticipant, MessageNotModified
import config
import db

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

key_wizard_states = {}
admin_states = {}
key_ping_cooldowns = {}  # key_id -> last ping timestamp (20s per-key anti-flood)

# Get BOT_TOKEN from DB - MUST be separate from main Vento bot token
BOT_TOKEN = config.get_bot_token_from_db()  # Only load from DB, no fallback to config.BOT_TOKEN

# Main Vento token (for cross-bot OTP notices) - resolved once from config
MAIN_VENTO_TOKEN = config.get_main_vento_bot_token()

if not BOT_TOKEN:
    logger.error("❌ VentoAPI CRITICAL: No ventoapi_bot_token found in database!")
    logger.error("Please set the VentoAPI bot token in Vento Admin Panel (bot_settings) with key 'ventoapi_bot_token'")
    logger.error("VentoAPI will NOT start. Exiting.")
    import sys
    sys.exit(1)

if MAIN_VENTO_TOKEN and BOT_TOKEN == MAIN_VENTO_TOKEN:
    logger.error("❌ VentoAPI CRITICAL: Bot token matches main Vento bot token!")
    logger.error("VentoAPI MUST use a SEPARATE bot token from the main Vento bot.")
    logger.error("Please create a new bot via @BotFather and set it as 'ventoapi_bot_token' in Vento Admin Panel.")
    logger.error("VentoAPI will NOT start. Exiting.")
    import sys
    sys.exit(1)

logger.info(f"✅ VentoAPI token validated (length: {len(BOT_TOKEN)})")

app = Client(config.BOT_SESSION_NAME, api_id=config.API_ID, api_hash=config.API_HASH, bot_token=BOT_TOKEN)


def _safe_button_url(url):
    """Return a Telegram-safe https:// URL for InlineKeyboardButton(url=...).
    Telegram rejects http://, localhost, 127.0.0.1 and empty URLs."""
    if url and url.strip().lower().startswith("https://"):
        return url.strip()
    return config.DEFAULT_WEBAPP_URL


async def _safe_edit(callback_query, text, reply_markup=None):
    """Edit the callback message in place. Ignores MessageNotModified.
    If the message was deleted/unavailable (AyuGram cached buttons etc.),
    falls back to sending a fresh message to the user."""
    try:
        msg = callback_query.message
        if msg is None:
            raise RuntimeError("callback message unavailable")
        await msg.edit_text(text, reply_markup=reply_markup)
    except MessageNotModified:
        pass
    except Exception as e:
        logger.warning(f"edit_text failed ({e}), falling back to send_message")
        try:
            await app.send_message(callback_query.from_user.id, text, reply_markup=reply_markup)
        except Exception as e2:
            logger.error(f"send_message fallback failed: {e2}")


async def _safe_answer(callback_query, *args, **kwargs):
    """Answer a callback query, silently ignoring stale/invalid query errors
    (deleted messages, AyuGram cached buttons, expired callback queries)."""
    try:
        await callback_query.answer(*args, **kwargs)
    except Exception as e:
        logger.debug(f"callback.answer failed (ignored): {e}")


def _min_key_balance_ok(user_id):
    return db.get_vencoin_balance(user_id) >= config.MIN_KEY_CREATE_BALANCE


async def _reject_low_key_balance(callback, user_id, back_data):
    """Show Uzbek insufficient-balance message if balance < MIN_KEY_CREATE_BALANCE.
    Returns True if rejected."""
    balance = db.get_vencoin_balance(user_id)
    if balance >= config.MIN_KEY_CREATE_BALANCE:
        return False
    await _safe_edit(
        callback,
        f"❌ **Balans yetarli emas!**\n\nKalit yaratish uchun kamida {db.fmt_vc(config.MIN_KEY_CREATE_BALANCE)} 🪙 VenCoin kerak.\n\n🪙 Joriy balans: {db.fmt_vc(balance)}\n\n{db.fmt_vc(config.MIN_KEY_CREATE_BALANCE)} 🪙 vaqtincha tekshiruv uchun bloklanadi va darhol qaytariladi (0 🪙 yechildi).",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data=back_data)]]),
    )
    return True


_START_TEXT = "🚀 **VentoAPI - Dasturchilar Portali**\n\n🤖 AI API Gateway\n👻 VentoGhost API\n⚡ Vento Core API\n🪙 VenCoin bilan to'lov\n\n📱 Mini Appdan foydalaning:"


def _start_markup():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🤖 AI Provider API", callback_data="ai_provider_section")],
        [InlineKeyboardButton("👻 VentoGhost API", callback_data="ventoghost_section")],
        [InlineKeyboardButton("⚡ Vento Core API", callback_data="vento_core_section")],
        [InlineKeyboardButton("🔑 Mening Kalitlarim", callback_data="my_keys")],
        [InlineKeyboardButton("💰 VenCoin & Tariflar", callback_data="vencoin_balance")],
        [InlineKeyboardButton("📊 Jonli Statistika", callback_data="live_stats")],
        [InlineKeyboardButton("📘 API Hujjatlar", callback_data="api_docs")],
        [InlineKeyboardButton("📱 Mini Appni Ochish", url=_safe_button_url(config.WEBAPP_URL))]
    ])


last_token = BOT_TOKEN

async def token_watchdog():
    global last_token
    while True:
        await asyncio.sleep(10)
        current_token = config.get_bot_token_from_db()  # Only load from DB
        if current_token != last_token:
            logger.info("BOT_TOKEN changed, restarting...")
            os._exit(0)


@app.on_message(filters.command("start"))
async def start_handler(client, message):
    user_id = message.from_user.id
    db.add_vencoin(user_id, 0)  # Ensure user exists in main Vento DB
    await message.reply_text(_START_TEXT, reply_markup=_start_markup())


@app.on_callback_query(filters.regex("^ai_provider_section$"))
async def ai_provider_section_callback(client, callback):
    await _safe_answer(callback, )
    user_id = callback.from_user.id
    balance = db.get_vencoin_balance(user_id)
    text = f"🤖 **AI Provider API**\n\n🔹 Endpoint: `/v1/chat/completions`\n🔹 Models: `/v1/models`\n💰 Narx: {db.fmt_vc(config.AI_MODEL_DEFAULT_COST)} 🪙 VenCoin/so'rov (modellar: {db.fmt_vc(config.AI_MODEL_PRICE_MIN)}–{db.fmt_vc(config.AI_MODEL_PRICE_MAX)} 🪙)\n\n🪙 Balans: {db.fmt_vc(balance)}\n\nKey prefix: `vapi-ai-...`"
    await _safe_edit(callback, text, reply_markup=InlineKeyboardMarkup([
        [InlineKeyboardButton("➕ Yangi AI Kalit", callback_data="create_ai_key")],
        [InlineKeyboardButton("🔙 Orqaga", callback_data="back_main")]
    ]))


@app.on_callback_query(filters.regex("^ventoghost_section$"))
async def ventoghost_section_callback(client, callback):
    await _safe_answer(callback, )
    user_id = callback.from_user.id
    balance = db.get_vencoin_balance(user_id)
    text = f"👻 **VentoGhost API**\n\n🔹 Stories: `/v1/ghost/stories/{{target}}`\n🔹 Posts: `/v1/ghost/posts/{{target}}`\n💰 Narx: {db.fmt_vc(config.GHOST_STORY_COST)} 🪙 Story, {db.fmt_vc(config.GHOST_POST_COST)} 🪙 Post\n\n🪙 Balans: {db.fmt_vc(balance)}\n\nKey prefix: `vapi-gh-...`"
    await _safe_edit(callback, text, reply_markup=InlineKeyboardMarkup([
        [InlineKeyboardButton("➕ Yangi Ghost Kalit", callback_data="create_ghost_key")],
        [InlineKeyboardButton("🔙 Orqaga", callback_data="back_main")]
    ]))


@app.on_callback_query(filters.regex("^vento_core_section$"))
async def vento_core_section_callback(client, callback):
    await _safe_answer(callback, )
    user_id = callback.from_user.id
    balance = db.get_vencoin_balance(user_id)
    text = f"⚡ **Vento Core API**\n\n🔹 Status: `/v1/vento/status`\n🔹 Music: `/v1/music/search`\n💰 Narx: {db.fmt_vc(config.CORE_API_COST)} 🪙 VenCoin/so'rov\n\n🪙 Balans: {db.fmt_vc(balance)}\n\nKey prefix: `vapi-vc-...`"
    await _safe_edit(callback, text, reply_markup=InlineKeyboardMarkup([
        [InlineKeyboardButton("➕ Yangi Core Kalit", callback_data="create_core_key")],
        [InlineKeyboardButton("🔙 Orqaga", callback_data="back_main")]
    ]))


@app.on_callback_query(filters.regex("^vencoin_balance$"))
async def vencoin_balance_callback(client, callback):
    await _safe_answer(callback, )
    user_id = callback.from_user.id
    balance = db.get_vencoin_balance(user_id)
    text = f"💰 **VenCoin Balans & Tariflar**\n\n🪙 Joriy balans: {db.fmt_vc(balance)}\n\n📊 Tariflar:\n🤖 AI Provider: {db.fmt_vc(config.AI_MODEL_DEFAULT_COST)} 🪙/so'rov (modellar {db.fmt_vc(config.AI_MODEL_PRICE_MIN)}–{db.fmt_vc(config.AI_MODEL_PRICE_MAX)} 🪙)\n👻 VentoGhost: {db.fmt_vc(config.GHOST_STORY_COST)} 🪙 Story, {db.fmt_vc(config.GHOST_POST_COST)} 🪙 Post\n⚡ Vento Core: {db.fmt_vc(config.CORE_API_COST)} 🪙/so'rov\n\n🆓 Kunlik 3 ta bepul so'rov (VentoGhost)"
    await _safe_edit(callback, text, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="back_main")]]))


@app.on_callback_query(filters.regex("^live_stats$"))
async def live_stats_callback(client, callback):
    await _safe_answer(callback, )
    user_id = callback.from_user.id
    keys = db.get_user_api_keys(user_id)
    active_keys = sum(1 for k in keys if k["is_active"])
    text = f"📊 **Jonli Statistika**\n\n🔑 Faol kalitlar: {active_keys}\n📊 Jami kalitlar: {len(keys)}\n🪙 VenCoin: {db.fmt_vc(db.get_vencoin_balance(user_id))}\n\n⚡ Server: Online\n🌐 API Port: {config.VENTOAPI_PORT}"
    await _safe_edit(callback, text, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="back_main")]]))


@app.on_callback_query(filters.regex("^api_docs$"))
async def api_docs_callback(client, callback):
    await _safe_answer(callback, )
    user_id = callback.from_user.id
    text = "📘 **API Hujjatlar & Misollar**\n\n🤖 **AI Provider API:**\n```bash\ncurl -X POST https://ventouz.duckdns.org/v1/chat/completions \\\n  -H 'Authorization: Bearer vapi-ai-...' \\\n  -H 'Content-Type: application/json' \\\n  -d '{\"model\":\"gpt-4\",\"messages\":[{\"role\":\"user\",\"content\":\"Salom\"}]}'\n```\n\n👻 **VentoGhost API:**\n```bash\ncurl https://ventouz.duckdns.org/v1/ghost/stories/username \\\n  -H 'Authorization: Bearer vapi-gh-...'\n```\n\n⚡ **Vento Core API:**\n```bash\ncurl https://ventouz.duckdns.org/v1/vento/status \\\n  -H 'Authorization: Bearer vapi-vc-...'\n```"
    await _safe_edit(callback, text, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="back_main")]]))


@app.on_callback_query(filters.regex("^profile$"))
async def profile_callback(client, callback):
    await _safe_answer(callback, )
    user_id = callback.from_user.id
    balance = db.get_vencoin_balance(user_id)
    keys = db.get_user_api_keys(user_id)
    active_keys = sum(1 for k in keys if k["is_active"])
    text = f"👤 **Profil**\n\n🪙 VenCoin: {db.fmt_vc(balance)}\n🔑 API Kalitlari: {active_keys}/5"
    await _safe_edit(callback, text, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔑 API Kalitlarim", callback_data="my_keys")], [InlineKeyboardButton("📋 Vazifalar", callback_data="tasks")], [InlineKeyboardButton("🔙 Orqaga", callback_data="back_main")]]))


async def _render_my_keys(callback):
    """Render the API keys list into the callback message (no answer())."""
    user_id = callback.from_user.id
    keys = db.get_user_api_keys(user_id)
    if not keys:
        await _safe_edit(callback, "🔑 **Mening Kalitlarim**\n\nHali kalit yo'q.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("➕ Yangi Kalit", callback_data="create_key")], [InlineKeyboardButton("🔙 Orqaga", callback_data="profile")]]))
        return
    
    lines = ["🔑 **Mening Kalitlarim**\n"]
    buttons = []
    for k in keys:
        masked = f"{k['api_key'][:10]}••••••••••{k['api_key'][-4:]}"
        status = "✅ Faol" if k['is_active'] else "❌ O'chirilgan"
        if k['is_expired']:
            status = "⏰ Muddati tugagan"
        expiry_str = "❌ Muddati yo'q"
        if k['expires_at']:
            expiry_date = time.strftime("%d.%m.%Y", time.localtime(k['expires_at']))
            expiry_str = f"📅 {expiry_date}"
        
        # Determine key type from prefix
        if k['api_key'].startswith('vapi-ai-'):
            type_label = "🤖 AI Provider"
        elif k['api_key'].startswith('vapi-gh-'):
            type_label = "👻 VentoGhost"
        elif k['api_key'].startswith('vapi-vc-'):
            type_label = "⚡ Vento Core"
        else:
            type_label = "🔑 Generic"
        
        cert_mark = " 🛡️" if k.get('cert_fingerprint') else ""
        lines.append(f"\n📛 {k['key_name']} [{type_label}]{cert_mark}\n🔑 {masked}\n{status} | {expiry_str}")
        if k['is_active'] and not k['is_expired']:
            buttons.append([InlineKeyboardButton(f"🧪 {k['key_name']} — Sinash", callback_data=f"key_ping_{k['id']}")])
            buttons.append([InlineKeyboardButton(f"�️ {k['key_name']} — Sertifikat", callback_data=f"key_cert_{k['id']}")])
            buttons.append([InlineKeyboardButton(f"�🗑 {k['key_name']}", callback_data=f"delete_key_{k['id']}")])
    
    buttons.append([InlineKeyboardButton("➕ Yangi Kalit", callback_data="create_key")])
    buttons.append([InlineKeyboardButton("🔙 Orqaga", callback_data="profile")])
    await _safe_edit(callback, "\n".join(lines), reply_markup=InlineKeyboardMarkup(buttons))


@app.on_callback_query(filters.regex("^my_keys$"))
async def my_keys_callback(client, callback):
    await _safe_answer(callback, )
    await _render_my_keys(callback)


@app.on_callback_query(filters.regex("^create_key$"))
async def create_key_callback(client, callback):
    await _safe_answer(callback, )
    user_id = callback.from_user.id
    cooldown = db.get_key_cooldown(user_id)
    if cooldown > 0:
        minutes = cooldown // 60
        seconds = cooldown % 60
        await _safe_edit(callback, f"⏳ **Kuting**\n\n{minutes} daqiqa {seconds} soniya kuting.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="my_keys")]]))
        return
    
    active_count = db.count_active_api_keys(user_id)
    if active_count >= 5:
        await _safe_edit(callback, "⚠️ **Limit tugadi!**\n\nMaksimum 5 ta API kalit.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="my_keys")]]))
        return
    
    if await _reject_low_key_balance(callback, user_id, "my_keys"):
        return
    key_wizard_states[user_id] = "waiting_name"
    await _safe_edit(callback, "🔑 **API Kalit Yaratish**\n\nKalit nomini kiriting:", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="my_keys")]]))


@app.on_callback_query(filters.regex("^create_ai_key$"))
async def create_ai_key_callback(client, callback):
    await _safe_answer(callback, )
    user_id = callback.from_user.id
    cooldown = db.get_key_cooldown(user_id)
    if cooldown > 0:
        minutes = cooldown // 60
        seconds = cooldown % 60
        await _safe_edit(callback, f"⏳ **Kuting**\n\n{minutes} daqiqa {seconds} soniya kuting.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="ai_provider_section")]]))
        return
    
    active_count = db.count_active_api_keys(user_id)
    if active_count >= 5:
        await _safe_edit(callback, "⚠️ **Limit tugadi!**\n\nMaksimum 5 ta API kalit.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="ai_provider_section")]]))
        return
    
    if await _reject_low_key_balance(callback, user_id, "ai_provider_section"):
        return
    key_wizard_states[user_id] = {"type": "ai", "step": "waiting_name"}
    await _safe_edit(callback, "🤖 **AI Provider API Kalit**\n\nKalit nomini kiriting:", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="ai_provider_section")]]))


@app.on_callback_query(filters.regex("^create_ghost_key$"))
async def create_ghost_key_callback(client, callback):
    await _safe_answer(callback, )
    user_id = callback.from_user.id
    cooldown = db.get_key_cooldown(user_id)
    if cooldown > 0:
        minutes = cooldown // 60
        seconds = cooldown % 60
        await _safe_edit(callback, f"⏳ **Kuting**\n\n{minutes} daqiqa {seconds} soniya kuting.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="ventoghost_section")]]))
        return
    
    active_count = db.count_active_api_keys(user_id)
    if active_count >= 5:
        await _safe_edit(callback, "⚠️ **Limit tugadi!**\n\nMaksimum 5 ta API kalit.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="ventoghost_section")]]))
        return
    
    if await _reject_low_key_balance(callback, user_id, "ventoghost_section"):
        return
    key_wizard_states[user_id] = {"type": "ghost", "step": "waiting_name"}
    await _safe_edit(callback, "👻 **VentoGhost API Kalit**\n\nKalit nomini kiriting:", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="ventoghost_section")]]))


@app.on_callback_query(filters.regex("^create_core_key$"))
async def create_core_key_callback(client, callback):
    await _safe_answer(callback, )
    user_id = callback.from_user.id
    cooldown = db.get_key_cooldown(user_id)
    if cooldown > 0:
        minutes = cooldown // 60
        seconds = cooldown % 60
        await _safe_edit(callback, f"⏳ **Kuting**\n\n{minutes} daqiqa {seconds} soniya kuting.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="vento_core_section")]]))
        return
    
    active_count = db.count_active_api_keys(user_id)
    if active_count >= 5:
        await _safe_edit(callback, "⚠️ **Limit tugadi!**\n\nMaksimum 5 ta API kalit.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="vento_core_section")]]))
        return
    
    if await _reject_low_key_balance(callback, user_id, "vento_core_section"):
        return
    key_wizard_states[user_id] = {"type": "core", "step": "waiting_name"}
    await _safe_edit(callback, "⚡ **Vento Core API Kalit**\n\nKalit nomini kiriting:", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="vento_core_section")]]))


@app.on_message(filters.private & filters.text & ~filters.regex(r"^/"), group=1)
async def key_wizard_input_handler(client, message):
    user_id = message.from_user.id
    state = key_wizard_states.get(user_id)
    if not state:
        return
    
    text = message.text.strip()
    
    if isinstance(state, dict) and state.get("step") == "waiting_name":
        if len(text) < 3 or len(text) > 30:
            await message.reply_text("❌ Kalit nomi 3-30 belgi.")
            return
        state["name"] = text
        state["step"] = "waiting_expiry"
        key_type = state.get("type", "generic")
        type_emoji = {"ai": "🤖", "ghost": "👻", "core": "⚡"}.get(key_type, "🔑")
        await message.reply_text(
            f"{type_emoji} **API Kalit Yaratish**\n\nMuddatni tanlang:",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("7 kun", callback_data="key_exp_7")],
                [InlineKeyboardButton("30 kun", callback_data="key_exp_30")],
                [InlineKeyboardButton("90 kun", callback_data="key_exp_90")],
                [InlineKeyboardButton("1 yil", callback_data="key_exp_365")],
                [InlineKeyboardButton("🔙 Orqaga", callback_data="my_keys")]
            ])
        )
    
    elif state == "waiting_name":
        if len(text) < 3 or len(text) > 30:
            await message.reply_text("❌ Kalit nomi 3-30 belgi.")
            return
        key_wizard_states[user_id] = {"name": text}
        await message.reply_text(
            "🔑 **API Kalit Yaratish**\n\nMuddatni tanlang:",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("7 kun", callback_data="key_exp_7")],
                [InlineKeyboardButton("30 kun", callback_data="key_exp_30")],
                [InlineKeyboardButton("90 kun", callback_data="key_exp_90")],
                [InlineKeyboardButton("1 yil", callback_data="key_exp_365")],
                [InlineKeyboardButton("🔙 Orqaga", callback_data="my_keys")]
            ])
        )
    
    elif state == "waiting_cross_verification":
        ref_id, valid = db.validate_and_consume_otp(user_id, text)
        if not valid:
            await message.reply_text("❌ Noto'g'ri kod!")
            return
        
        key_data = key_wizard_states[user_id]
        db.set_reveal_unlock(user_id, key_data["key_id"], int(time.time()) + 86400)
        
        await message.reply_text(
            f"🔑 **To'liq API Kalit**\n\n`{key_data['api_key']}`\n\n⏰ 24 soat ichida ko'rish mumkin.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="my_keys")]])
        )
        key_wizard_states.pop(user_id, None)


@app.on_callback_query(filters.regex(r"^key_exp_(\d+)$"))
async def key_expiry_callback(client, callback):
    await _safe_answer(callback, )
    user_id = callback.from_user.id
    back_markup = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="my_keys")]])
    if user_id not in key_wizard_states:
        await _safe_edit(callback, "❌ Xatolik", reply_markup=back_markup)
        return
    
    state = key_wizard_states[user_id]
    if isinstance(state, dict) and "name" in state:
        key_name = state["name"]
        key_type = state.get("type", "generic")
    elif isinstance(state, dict) and "api_key" in state:
        await _safe_edit(callback, "❌ Kalit allaqachon yaratilgan", reply_markup=back_markup)
        return
    else:
        await _safe_edit(callback, "❌ Xatolik", reply_markup=back_markup)
        return
    
    days = int(callback.matches[0].group(1))
    expires_at = int(time.time()) + (days * 86400)

    # Create key with 5 VC pre-auth hold (atomically deducted + immediately refunded -> net 0)
    api_key, key_id = db.create_api_key_with_preauth(user_id, key_name, expires_at, key_type)
    if not api_key:
        balance = db.get_vencoin_balance(user_id)
        key_wizard_states.pop(user_id, None)
        await _safe_edit(
            callback,
            f"❌ **Balans yetarli emas!**\n\nKalit yaratish uchun kamida {db.fmt_vc(config.MIN_KEY_CREATE_BALANCE)} 🪙 VenCoin kerak.\n\n🪙 Joriy balans: {db.fmt_vc(balance)}",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="my_keys")]])
        )
        return

    key_wizard_states[user_id] = {"api_key": api_key, "key_id": key_id}

    type_emoji = {"ai": "🤖", "ghost": "👻", "core": "⚡"}.get(key_type, "🔑")
    await _safe_edit(
        callback,
        f"{type_emoji} **API Kalit Yaratildi!**\n\n📛 {key_name}\n📅 {days} kun\n\n`{api_key[:10]}••••••••••{api_key[-4:]}`\n\n🛡️ {db.fmt_vc(config.MIN_KEY_CREATE_BALANCE)} 🪙 vaqtincha tekshiruv uchun bloklandi va darhol qaytarildi (0 🪙 yechildi).",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("👁 To'liq kalitni ko'rish", callback_data="reveal_full_key")], [InlineKeyboardButton("🔙 Orqaga", callback_data="my_keys")]])
    )


@app.on_callback_query(filters.regex("^reveal_full_key$"))
async def reveal_key_callback(client, callback):
    await _safe_answer(callback, )
    user_id = callback.from_user.id
    back_markup = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="my_keys")]])
    if user_id not in key_wizard_states or "api_key" not in key_wizard_states[user_id]:
        await _safe_edit(callback, "❌ Xatolik", reply_markup=back_markup)
        return
    
    key_data = key_wizard_states[user_id]
    now = int(time.time())
    
    keys = db.get_user_api_keys(user_id)
    for k in keys:
        if k["id"] == key_data["key_id"] and k["reveal_unlocked_until"] > now:
            await _safe_edit(
                callback,
                f"🔑 **To'liq API Kalit**\n\n`{key_data['api_key']}`",
                reply_markup=back_markup
            )
            return
    
    code = random.randint(1000, 9999)
    ref_id = f"VAPI-{random.randint(100000, 999999)}"
    
    db.create_otp(user_id, ref_id, str(code), 1200)
    
    main_token = config.get_main_vento_bot_token()
    if not main_token:
        await _safe_edit(callback, "❌ Asosiy Vento bot topilmadi.", reply_markup=back_markup)
        return
    
    import aiohttp
    try:
        async with aiohttp.ClientSession() as session:
            url = f"https://api.telegram.org/bot{main_token}/sendMessage"
            first_name = callback.from_user.first_name or "Foydalanuvchi"
            message_text = f"🔐 <b>Hurmatli {first_name},</b>\n\n<b>VentoAPI</b> tizimi uchun tasdiqlash kodingiz: <code>{code}</code>\n⏳ <i>20 daqiqa, 1 marta amal qiladi.</i>\n\n⚠️ <b>Uni hech kimga bermang!</b>\n───────────────\n<code>🛡️ Vento orqali yuborildi | ID: #{ref_id}</code>"
            
            payload = {"chat_id": user_id, "text": message_text, "parse_mode": "HTML"}
            async with session.post(url, json=payload) as resp:
                result = await resp.json()
                if not result.get("ok"):
                    if result.get("description", "").startswith("Forbidden"):
                        _main_uname = config.get_main_vento_bot_username()
                        _main_url = f"https://t.me/{_main_uname}" if _main_uname else "https://t.me/"
                        await _safe_edit(
                            callback,
                            f"📩 **4 xonali kod yuborildi!**\n🆔 So'rov ID: `#{ref_id}`\n\nAsosiy botga kelgan kodni shu chatga yozing.",
                            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🚀 Asosiy botni ochish", url=_main_url)], [InlineKeyboardButton("🔙 Orqaga", callback_data="my_keys")]])
                        )
                        return
                    else:
                        raise Exception(result.get("description"))
        
        key_wizard_states[user_id] = "waiting_cross_verification"
        await _safe_edit(
            callback,
            f"📩 **4 xonali kod yuborildi!**\n🆔 So'rov ID: `#{ref_id}`\n\nAsosiy botga kelgan kodni shu chatga yozing.",
            reply_markup=back_markup
        )
    except Exception as e:
        logger.error(f"Error sending OTP: {e}")
        await _safe_edit(callback, f"❌ Xatolik: {str(e)}", reply_markup=back_markup)


async def _render_cert_menu(callback, key):
    """Render the API Security Certificate menu for a key."""
    has_cert = bool(key.get("cert_fingerprint"))
    required = bool(key.get("cert_required"))
    cert_status = "🟢 Faol" if has_cert else "⚪️ Chiqarilmagan"
    strict_status = "🔒 Majburiy" if required else "🔓 Ixtiyoriy"
    issued = key.get("cert_issued_at") or "—"
    masked = f"{key['api_key'][:10]}••••••••••{key['api_key'][-4:]}"
    text = (
        f"🛡️ **Xavfsizlik Sertifikati**\n\n"
        f"📛 {key['key_name']}\n"
        f"🔑 `{masked}`\n\n"
        f"Sertifikat: {cert_status}\n"
        f"Strict Mode: {strict_status}\n"
        f"Chiqarilgan: {issued}\n\n"
        "Sertifikat `X-Vento-Cert` header orqali yuboriladi."
    )
    buttons = []
    if has_cert:
        buttons.append([InlineKeyboardButton("📜 Sertifikat olish (.pem)", callback_data=f"cert_issue_{key['id']}")])
        buttons.append([InlineKeyboardButton("🔄 Qayta chiqarish (Rotate)", callback_data=f"cert_rotate_{key['id']}")])
        toggle_label = "🔓 Majburiy rejimni o'chirish" if required else "🔒 Majburiy rejimni yoqish"
        buttons.append([InlineKeyboardButton(toggle_label, callback_data=f"cert_toggle_{key['id']}")])
        buttons.append([InlineKeyboardButton("🚫 Bekor qilish (Revoke)", callback_data=f"cert_revoke_{key['id']}")])
    else:
        buttons.append([InlineKeyboardButton("📜 Sertifikat olish (.pem)", callback_data=f"cert_issue_{key['id']}")])
    buttons.append([InlineKeyboardButton("🧪 Kalitni sinash", callback_data=f"key_ping_{key['id']}")])
    buttons.append([InlineKeyboardButton("🔙 Orqaga", callback_data="my_keys")])
    await _safe_edit(callback, text, reply_markup=InlineKeyboardMarkup(buttons))


def _find_user_key(user_id, key_id):
    keys = db.get_user_api_keys(user_id)
    return next((k for k in keys if k["id"] == key_id), None)


@app.on_callback_query(filters.regex(r"^key_cert_(\d+)$"))
async def key_cert_callback(client, callback):
    await _safe_answer(callback, )
    user_id = callback.from_user.id
    key_id = int(callback.matches[0].group(1))
    key = _find_user_key(user_id, key_id)
    if not key:
        await _safe_edit(callback, "❌ Kalit topilmadi.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="my_keys")]]))
        return
    await _render_cert_menu(callback, key)


@app.on_callback_query(filters.regex(r"^cert_(issue|rotate)_(\d+)$"))
async def cert_issue_callback(client, callback):
    await _safe_answer(callback, )
    user_id = callback.from_user.id
    key_id = int(callback.matches[0].group(2))
    pem = db.issue_key_certificate(key_id, user_id)
    if not pem:
        await _safe_answer(callback, "❌ Kalit topilmadi.", show_alert=True)
        return
    caption = (
        "🛡️ **Vento Security Certificate**\n\n"
        "Bu `.pem` faylni saqlang. `X-Vento-Cert` header orqali yuboring.\n"
        "⚠️ Qayta chiqarish eski sertifikatni bekor qiladi.\n\n"
        "```python\n"
        "import httpx\n"
        "cert = open('vento_cert.pem').read()\n"
        "r = httpx.get('https://ventouz.duckdns.org/v1/models',\n"
        "    headers={'Authorization': 'Bearer vapi-...', 'X-Vento-Cert': cert})\n"
        "```"
    )
    await client.send_document(
        callback.message.chat.id,
        document=io.BytesIO(pem.encode("utf-8")),
        file_name=f"vento_cert_{key_id}.pem",
        caption=caption,
    )
    key = _find_user_key(user_id, key_id)
    if key:
        await _render_cert_menu(callback, key)


@app.on_callback_query(filters.regex(r"^cert_toggle_(\d+)$"))
async def cert_toggle_callback(client, callback):
    await _safe_answer(callback, )
    user_id = callback.from_user.id
    key_id = int(callback.matches[0].group(1))
    result = db.toggle_cert_required(key_id, user_id)
    if result == "need_cert":
        await _safe_answer(callback, "❌ Avval sertifikat oling.", show_alert=True)
        return
    if result is None:
        await _safe_answer(callback, "❌ Kalit topilmadi.", show_alert=True)
        return
    key = _find_user_key(user_id, key_id)
    if key:
        await _render_cert_menu(callback, key)


@app.on_callback_query(filters.regex(r"^cert_revoke_(\d+)$"))
async def cert_revoke_callback(client, callback):
    await _safe_answer(callback, )
    user_id = callback.from_user.id
    key_id = int(callback.matches[0].group(1))
    db.revoke_key_certificate(key_id, user_id)
    key = _find_user_key(user_id, key_id)
    if key:
        await _render_cert_menu(callback, key)


@app.on_callback_query(filters.regex(r"^key_ping_(\d+)$"))
async def key_ping_callback(client, callback):
    """🧪 Bot-only key test via internal /v1/key/ping (no VenCoin deducted).
    Per-key 20s anti-flood cooldown."""
    user_id = callback.from_user.id
    key_id = int(callback.matches[0].group(1))
    now = time.time()
    remaining = 20 - (now - key_ping_cooldowns.get(key_id, 0))
    if remaining > 0:
        await _safe_answer(callback, f"⏳ Flood himoyasi: ushbu kalitni qayta sinash uchun {int(remaining) + 1} soniya kuting.", show_alert=True)
        return
    key_ping_cooldowns[key_id] = now
    key = _find_user_key(user_id, key_id)
    if not key:
        await _safe_answer(callback, "❌ Kalit topilmadi.", show_alert=True)
        return

    headers = {
        "Authorization": f"Bearer {key['api_key']}",
        "X-Internal-Bot-Secret": config.INTERNAL_PING_SECRET,
    }
    if key.get("cert_fingerprint"):
        headers["X-Vento-Cert"] = key["cert_fingerprint"]

    t0 = time.perf_counter()
    status_code = 0
    payload = {}
    try:
        import aiohttp
        async with aiohttp.ClientSession() as session:
            async with session.get(
                f"http://127.0.0.1:{config.VENTOAPI_PORT}/v1/key/ping",
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                status_code = resp.status
                try:
                    payload = await resp.json()
                except Exception:
                    payload = {}
    except Exception as e:
        elapsed = time.perf_counter() - t0
        sec = int(elapsed)
        ms = int((elapsed - sec) * 1000)
        await _safe_edit(
            callback,
            f"🧪 **Kalit sinov natijasi**\n\n📛 {key['key_name']}\n\n❌ Yaroqsiz: serverga ulanib bo'lmadi ({e})\n⏱ Javob vaqti: {sec}s : {ms}ms (0 🪙 yechildi)",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔁 Qayta sinash", callback_data=f"key_ping_{key_id}")], [InlineKeyboardButton("🔙 Orqaga", callback_data="my_keys")]]),
        )
        return

    elapsed = time.perf_counter() - t0
    sec = int(elapsed)
    ms = int((elapsed - sec) * 1000)
    if status_code == 200 and payload.get("ok"):
        status_line = "✅ Yaroqli"
        reason = ""
    else:
        status_line = "❌ Yaroqsiz"
        reason = payload.get("detail") or f"HTTP {status_code}"
    scope = payload.get("scope", "—")
    cert_required = payload.get("cert_required", bool(key.get("cert_required")))
    cert_mark = "🔒 Majburiy" if cert_required else "🔓 Ixtiyoriy"
    masked = f"{key['api_key'][:10]}••••••••••{key['api_key'][-4:]}"
    text = (
        f"🧪 **Kalit sinov natijasi**\n\n"
        f"📛 {key['key_name']}\n"
        f"🔑 `{masked}`\n\n"
        f"{status_line}" + (f": {reason}" if reason else "") + "\n"
        f"📦 Scope: `{scope}`\n"
        f"🛡️ Sertifikat: {cert_mark}\n"
        f"⏱ Javob vaqti: {sec}s : {ms}ms (0 🪙 yechildi)"
    )
    await _safe_edit(
        callback,
        text,
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔁 Qayta sinash", callback_data=f"key_ping_{key_id}")],
            [InlineKeyboardButton("🔙 Orqaga", callback_data="my_keys")],
        ]),
    )


@app.on_callback_query(filters.regex(r"^delete_key_(\d+)$"))
async def delete_key_callback(client, callback):
    await _safe_answer(callback, "✅ Kalit o'chirildi.")
    user_id = callback.from_user.id
    key_id = int(callback.matches[0].group(1))
    db.delete_api_key_by_id(key_id)
    key_ping_cooldowns.pop(key_id, None)
    db.set_key_cooldown(user_id, 7200)
    await _render_my_keys(callback)


@app.on_callback_query(filters.regex("^tasks$"))
async def tasks_callback(client, callback):
    await _safe_answer(callback, )
    await _safe_edit(callback, "📋 **Vazifalar**\n\nHozircha vazifalar yo'q.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="profile")]]))


@app.on_callback_query(filters.regex("^back_main"))
async def back_main_callback(client, callback):
    await _safe_answer(callback, )
    await _safe_edit(callback, _START_TEXT, reply_markup=_start_markup())


if __name__ == "__main__":
    db.init_ventoapi_db()
    # NTP atomic clock sync: patch Pyrogram MsgId timestamp source (zero-admin)
    try:
        import sys as _sys, os as _os
        _repo_root = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
        if _repo_root not in _sys.path:
            _sys.path.insert(0, _repo_root)
        import ntp_sync
        _ntp_offset, _ntp_ok = ntp_sync.sync_and_patch()
        logger.info(f"NTP sync: offset={_ntp_offset:+.3f}s patched={_ntp_ok}")
    except Exception as _ntp_err:
        logger.warning(f"NTP sync skipped: {_ntp_err}")
    logger.info("🚀 VentoAPI ishga tushmoqda...")

    async def main():
        asyncio.create_task(token_watchdog())
        await app.start()
        try:
            await app.set_bot_commands(
                [BotCommand("start", "Botni ishga tushirish")],
                scope=BotCommandScopeDefault(),
            )
        except Exception as e:
            logger.warning(f"set_bot_commands failed: {e}")
        me = await app.get_me()
        logger.info(f"ONLINE: @{me.username} (ID: {me.id})")
        
        # Start FastAPI server concurrently
        import uvicorn
        from api_server import app as fastapi_app
        config_obj = uvicorn.Config(fastapi_app, host="0.0.0.0", port=config.VENTOAPI_PORT, log_level="info")
        server = uvicorn.Server(config_obj)
        await asyncio.gather(server.serve(), idle())
        await app.stop()

    app.run(main())

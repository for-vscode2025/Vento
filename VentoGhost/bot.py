import os
import re
import io
import sqlite3
import tempfile
import logging
import asyncio
from pyrogram import Client, filters, idle
from pyrogram.enums import ChatAction
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton, Message, CallbackQuery, BotCommand, BotCommandScopeDefault
from pyrogram.errors import FloodWait, UserNotParticipant, MessageNotModified
import config
import db

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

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

helper_client = None
helper_phone = None
admin_states = {}
key_wizard_states = {}
verification_codes = {}
story_selection_cache = {}
active_requests = set()
ACTIVE_BUSY_TEXT = "⏳ Siz allaqachon so'rov yuborgansiz, avvalgi jarayon tugashi va natijasini kuting."

USERNAME_PATTERN = r'^@?([a-zA-Z0-9_]{5,32})$'
USER_ID_PATTERN = r'^\d{1,15}$'
POST_LINK_PATTERN = r'^https?://t\.me/([a-zA-Z0-9_]+)/(\d+)$'
POST_C_LINK_PATTERN = r'^https?://t\.me/c/(\d+)/(\d+)$'
POST_AT_PATTERN = r'^@?([a-zA-Z0-9_]{5,32})\s+(\d+)$'


def _resolve_helper_session_path(session_file):
    """Resolve the helper session path robustly.
    Returns an absolute path WITHOUT the .session extension (Pyrogram appends it).
    Checks SESSIONS_DIR and BASE_DIR, with or without the .session suffix."""
    if not session_file:
        return None
    raw = session_file.strip()
    if os.path.isabs(raw):
        bases = [raw]
    else:
        bases = [
            os.path.join(config.SESSIONS_DIR, raw),
            os.path.join(config.BASE_DIR, raw),
        ]
    for base in bases:
        base_abs = os.path.abspath(base)
        stem = base_abs[:-len(".session")] if base_abs.endswith(".session") else base_abs
        for candidate in (stem, stem + ".session"):
            if os.path.exists(candidate):
                return stem
    fallback = os.path.abspath(bases[0])
    if fallback.endswith(".session"):
        fallback = fallback[:-len(".session")]
    return fallback


def _migrate_helper_session_schema(session_path):
    """Migrate the helper session DB to the schema expected by the installed Pyrogram.
    pyrogram 2.0.x (storage v3): peers.username column, no usernames table, version=3.
    pyrotgfork 2.2.x (storage v6): usernames table + update_state, version=6.
    Safe no-op if already compatible."""
    db_file = session_path + ".session"
    if not os.path.exists(db_file):
        return
    try:
        from pyrogram.storage.sqlite_storage import SQLiteStorage
        target_version = SQLiteStorage.VERSION
    except Exception:
        target_version = 3
    try:
        conn = sqlite3.connect(db_file, timeout=5)
        try:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "peers" not in tables or "version" not in tables:
                return
            peer_cols = {d[1] for d in conn.execute("PRAGMA table_info(peers)")}

            if target_version >= 6:
                # pyrotgfork schema: usernames table + update_state, version=6
                if "usernames" not in tables:
                    conn.execute("CREATE TABLE usernames (id INTEGER, username TEXT, FOREIGN KEY (id) REFERENCES peers(id))")
                    conn.execute("CREATE INDEX IF NOT EXISTS idx_usernames_username ON usernames (username)")
                    conn.execute("CREATE INDEX IF NOT EXISTS idx_usernames_id ON usernames (id)")
                    if "username" in peer_cols:
                        conn.execute("INSERT INTO usernames (id, username) SELECT id, username FROM peers WHERE username IS NOT NULL")
                if "update_state" not in tables:
                    conn.execute("CREATE TABLE update_state (id INTEGER PRIMARY KEY, pts INTEGER, qts INTEGER, date INTEGER, seq INTEGER)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_usernames_username ON usernames (username)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_usernames_id ON usernames (id)")
                conn.execute("UPDATE version SET number = 6")
                conn.commit()
                logger.info("Helper session schema ensured for pyrotgfork (storage v6)")
                return

            # pyrogram 2.0.x schema (storage v3)
            if "username" not in peer_cols:
                conn.execute("ALTER TABLE peers ADD COLUMN username TEXT")
            if "usernames" in tables:
                try:
                    conn.execute(
                        "UPDATE peers SET username = (SELECT username FROM usernames u WHERE u.id = peers.id) WHERE username IS NULL"
                    )
                except Exception:
                    pass
                try:
                    conn.execute("DROP TABLE usernames")
                except Exception:
                    pass
            conn.execute("CREATE INDEX IF NOT EXISTS idx_peers_id ON peers (id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_peers_username ON peers (username)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_peers_phone_number ON peers (phone_number)")
            conn.execute("UPDATE version SET number = 3")
            conn.commit()
            logger.info("Helper session schema migrated to Pyrogram storage v3")
        finally:
            conn.close()
    except Exception as e:
        logger.error(f"Helper session schema migration failed: {e}")


def get_helper_client():
    global helper_client, helper_phone
    if helper_client:
        return helper_client
    try:
        helper_data = db.get_helper_account()
    except Exception as e:
        logger.error(f"Helper account DB read failed: {e}")
        return None
    if not helper_data or not helper_data[3]:
        logger.warning("Helper account not linked (is_linked falsy) in ghost.db")
        return None
    helper_phone = helper_data[1]
    session_file = helper_data[2]
    session_path = _resolve_helper_session_path(session_file)
    if not session_path:
        logger.error("Helper session_file is empty in ghost.db")
        return None
    session_file_path = session_path + ".session"
    if not os.path.exists(session_file_path):
        logger.error(f"Helper session file not found: {session_file_path}")
        return None
    _migrate_helper_session_schema(session_path)
    try:
        helper_client = Client(session_path, api_id=config.API_ID, api_hash=config.API_HASH, workers=8, max_concurrent_transmissions=4)
    except Exception as e:
        logger.error(f"Failed to initialize helper Pyrogram client: {e}")
        helper_client = None
        return None
    return helper_client


async def ensure_helper_running():
    global helper_client
    if helper_client is not None and helper_client.is_connected:
        return helper_client
    # Client missing or disconnected: rebuild from ghost.db and reconnect
    if helper_client is not None:
        try:
            await helper_client.disconnect()
        except Exception:
            pass
        helper_client = None
    client = get_helper_client()
    if not client:
        return None
    try:
        await client.start()
    except Exception as e:
        logger.error(f"Helper client failed to start: {e}")
        try:
            await client.disconnect()
        except Exception:
            pass
        helper_client = None
        return None
    logger.info("Helper account connected successfully")
    return client


def parse_input(text):
    text = text.strip()
    post_c_match = re.match(POST_C_LINK_PATTERN, text)
    if post_c_match:
        return {"type": "post", "channel_id": int(post_c_match.group(1)), "msg_id": int(post_c_match.group(2))}
    post_match = re.match(POST_LINK_PATTERN, text)
    if post_match:
        return {"type": "post", "username": post_match.group(1), "msg_id": int(post_match.group(2))}
    post_at_match = re.match(POST_AT_PATTERN, text)
    if post_at_match:
        return {"type": "post", "username": post_at_match.group(1), "msg_id": int(post_at_match.group(2))}
    username_match = re.match(USERNAME_PATTERN, text)
    if username_match:
        return {"type": "username", "username": username_match.group(1)}
    if re.match(USER_ID_PATTERN, text):
        return {"type": "user_id", "user_id": int(text)}
    return None


async def fetch_stories(helper, username, limit=10):
    """Fetch active stories for a user/channel.
    Primary: raw stories.GetPeerStories (+ GetStoriesByID for skipped items,
    + GetPinnedStories fallback). Never calls ReadStories (100% anonymous).
    Fallback: high-level get_chat_active_stories generator.
    Returns a list of pyrogram.types.Story objects."""
    from pyrogram.raw import functions, types as raw_types
    from pyrogram import types as pyrogram_types

    async def _resolve_peer_fresh(target):
        """Resolve username/ID via Telegram first (fresh user_id + access_hash,
        cached in session DB), then resolve_peer by numeric ID."""
        clean = str(target).lstrip("@")
        try:
            users = await helper.get_users(clean)
            if isinstance(users, list):
                users = users[0] if users else None
            uid = getattr(users, "id", None) if users is not None else None
            if uid:
                return await helper.resolve_peer(uid)
        except Exception as e:
            logger.info(f"[GHOST] get_users({clean}) failed: {type(e).__name__}: {e}")
        try:
            chat = await helper.get_chat(clean)
            cid = getattr(chat, "id", None)
            if cid:
                return await helper.resolve_peer(cid)
        except Exception as e:
            logger.info(f"[GHOST] get_chat({clean}) failed: {type(e).__name__}: {e}")
        return await helper.resolve_peer(target)

    async def _fetch_raw_peer_entity(peer):
        """Fetch the raw User/Channel entity for the resolved peer so Story._parse
        can resolve chat (GetPeerStories response does NOT include the peer itself)."""
        extra_users, extra_chats = {}, {}
        try:
            if isinstance(peer, raw_types.InputPeerUser):
                ru = await helper.invoke(functions.users.GetUsers(id=[raw_types.InputUser(user_id=peer.user_id, access_hash=peer.access_hash)]))
                for u in ru or []:
                    extra_users[u.id] = u
            elif isinstance(peer, raw_types.InputPeerChannel):
                ch = await helper.invoke(functions.channels.GetChannels(id=[raw_types.InputChannel(channel_id=peer.channel_id, access_hash=peer.access_hash)]))
                for c in getattr(ch, "chats", []) or []:
                    extra_chats[c.id] = c
        except Exception:
            logger.exception(f"[GHOST] raw peer entity fetch failed for {username}")
        return extra_users, extra_chats

    async def _parse_story_items(res, peer, peer_obj, allow_expired=False, extra_users=None, extra_chats=None):
        """Parse a stories response into pyrogram Story objects.
        Handles both types.stories.PeerStories (wrapper) and types.stories.Stories,
        and fetches full StoryItem objects for StoryItemSkipped entries.
        allow_expired=True keeps pinned/highlight stories that still have media
        (Telegram profile highlights remain viewable after 24h)."""
        users = {i.id: i for i in getattr(res, "users", []) or []}
        chats = {i.id: i for i in getattr(res, "chats", []) or []}
        if extra_users:
            users.update(extra_users)
        if extra_chats:
            chats.update(extra_chats)
        inner = getattr(res, "stories", None)
        if inner is None:
            items = []
        elif hasattr(inner, "stories"):
            items = getattr(inner, "stories", None) or []
        else:
            items = inner  # types.stories.Stories -> stories vector directly
        # StoryItemSkipped has no media -> fetch full items via GetStoriesByID
        skipped_ids = [it.id for it in items if isinstance(it, raw_types.StoryItemSkipped)]
        if skipped_ids:
            try:
                full = await helper.invoke(functions.stories.GetStoriesByID(peer=peer, id=skipped_ids))
                for u in getattr(full, "users", []) or []:
                    users[u.id] = u
                for c in getattr(full, "chats", []) or []:
                    chats[c.id] = c
                full_map = {}
                for fi in getattr(full, "stories", []) or []:
                    if isinstance(fi, raw_types.StoryItem):
                        full_map[fi.id] = fi
                items = [full_map.get(it.id, it) if isinstance(it, raw_types.StoryItemSkipped) else it for it in items]
                logger.info(f"[GHOST] GetStoriesByID: fetched {len(full_map)}/{len(skipped_ids)} skipped stories")
            except Exception:
                logger.exception(f"[GHOST] GetStoriesByID failed for {username}")
        now = int(time.time())
        out = []
        for item in items:
            if len(out) >= limit:
                break
            if not isinstance(item, raw_types.StoryItem):
                continue
            expire = getattr(item, "expire_date", None)
            if not allow_expired and expire is not None and int(expire) <= now:
                continue
            if getattr(item, "media", None) is None:
                continue
            try:
                story_obj = await pyrogram_types.Story._parse(helper, users, chats, None, None, None, item, peer_obj)
            except Exception:
                logger.exception(f"[GHOST] Story parse failed id={getattr(item, 'id', None)}")
                continue
            out.append(story_obj)
        return out

    async def _via_raw():
        peer = await _resolve_peer_fresh(username)
        extra_users, extra_chats = await _fetch_raw_peer_entity(peer)
        res = await helper.invoke(functions.stories.GetPeerStories(peer=peer))
        inner = getattr(res, "stories", None)
        items = getattr(inner, "stories", None) or []
        peer_obj = getattr(inner, "peer", None)
        logger.info(f"[GHOST] GetPeerStories {username}: raw items={len(items)}")
        out = await _parse_story_items(res, peer, peer_obj, extra_users=extra_users, extra_chats=extra_chats)
        if not out:
            # Fallback: pinned/highlight profile stories (anonymous, no ReadStories).
            # Pinned highlights stay viewable on profiles after 24h, so expired
            # items with media are kept (allow_expired=True).
            try:
                pin = await helper.invoke(functions.stories.GetPinnedStories(peer=peer, offset_id=0, limit=15))
                p_items = getattr(pin, "stories", None) or []
                logger.info(f"[GHOST] GetPinnedStories {username}: raw items={len(p_items)}")
                if p_items:
                    out = await _parse_story_items(pin, peer, peer_obj, allow_expired=True, extra_users=extra_users, extra_chats=extra_chats)
            except Exception:
                logger.exception(f"[GHOST] GetPinnedStories failed for {username}")
        return out

    async def _via_high_level():
        out = []
        async for story in helper.get_chat_active_stories(username):
            if len(out) >= limit:
                break
            if getattr(story, "media", None) is None:
                continue
            out.append(story)
        return out

    try:
        stories = await _via_raw()
        logger.info(f"[GHOST] fetch_stories {username}: {len(stories)} active stories (raw path)")
        if stories:
            return stories
        logger.info(f"[GHOST] fetch_stories {username}: raw path empty, trying high-level fallback")
    except Exception:
        logger.exception(f"[GHOST] fetch_stories {username} raw path failed")
    try:
        stories = await _via_high_level()
        logger.info(f"[GHOST] fetch_stories {username}: {len(stories)} active stories (high-level fallback)")
        return stories
    except Exception:
        logger.exception(f"[GHOST] fetch_stories {username} high-level fallback failed")
        return []


async def fetch_post(helper, username=None, msg_id=None, channel_id=None):
    """Fetch a single post/message.
    Supports https://t.me/<channel>/<msg_id>, https://t.me/c/<id>/<msg_id>
    and @channel <msg_id> (parsed upstream into username/msg_id/channel_id)."""
    try:
        if channel_id:
            chat = await helper.get_chat(channel_id)
        else:
            chat = await helper.get_chat(username)
        message = await helper.get_messages(chat.id, msg_id)
        return message
    except Exception:
        logger.exception(f"Error fetching post {username or channel_id}/{msg_id}")
        return None


def check_free_quota(user_id):
    pricing = db.get_pricing()
    if not pricing:
        pricing = {"free_daily_limit": config.FREE_DAILY_LIMIT}
    used = db.get_daily_usage(user_id)
    return used < pricing["free_daily_limit"]


def use_free_quota(user_id):
    db.increment_daily_usage(user_id)


import time
import random

# Get BOT_TOKEN from DB - MUST be separate from main Vento bot token
BOT_TOKEN = config.get_bot_token_from_db()  # Only load from DB, no fallback to config.BOT_TOKEN
MAIN_VENTO_TOKEN = config.get_main_vento_bot_token()

if not BOT_TOKEN:
    logger.error("❌ VentoGhost CRITICAL: No ventoghost_bot_token found in database!")
    logger.error("Please set the VentoGhost bot token in Vento Admin Panel (bot_settings) with key 'ventoghost_bot_token'")
    logger.error("VentoGhost will NOT start. Exiting.")
    import sys
    sys.exit(1)

if MAIN_VENTO_TOKEN and BOT_TOKEN == MAIN_VENTO_TOKEN:
    logger.error("❌ VentoGhost CRITICAL: Bot token matches main Vento bot token!")
    logger.error("VentoGhost MUST use a SEPARATE bot token from the main Vento bot.")
    logger.error("Please create a new bot via @BotFather and set it as 'ventoghost_bot_token' in Vento Admin Panel.")
    logger.error("VentoGhost will NOT start. Exiting.")
    import sys
    sys.exit(1)

logger.info(f"✅ VentoGhost token validated (length: {len(BOT_TOKEN)})")

app = Client(config.BOT_SESSION_NAME, api_id=config.API_ID, api_hash=config.API_HASH, bot_token=BOT_TOKEN)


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


_START_TEXT = "👻 **VentoGhost - Anonim Ko'rish Bot**\n\n🔹 Username yoki ID yuboring\n🔹 Post linkini yuboring\n\n📸 Aktivlar ko'rinmaydi!\n📰 Postlar anonim yuklanida!\n\n🆓 Kunlik 3 ta bepul so'rov"


def _start_markup():
    return InlineKeyboardMarkup([[InlineKeyboardButton("👤 Profilim", callback_data="profile")]])


# Watchdog for token changes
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
    db.record_user(user_id, message.from_user.username, message.from_user.first_name)
    await message.reply_text(_START_TEXT, reply_markup=_start_markup())


@app.on_callback_query(filters.regex("^profile$"))
async def profile_callback(client, callback):
    await _safe_answer(callback, )
    user_id = callback.from_user.id
    pricing = db.get_pricing() or {}
    free_limit = pricing.get("free_daily_limit", config.FREE_DAILY_LIMIT)
    used = db.get_daily_usage(user_id)
    balance = db.get_vencoin_balance(user_id)
    stats = db.get_user_total_stats(user_id)
    text = f"👤 **Profilim**\n\n🆓 Bugun: {used}/{free_limit} bepul\n🪙 VenCoin: {db.fmt_vc(balance)}\n📊 Jami so'rovlar: {stats['total_requests']}\n💸 Sarflangan VenCoin: {stats['vencoin_spent']}"
    await _safe_edit(callback, text, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="back_main")]]))




@app.on_callback_query(filters.regex("^back_main"))
async def back_main_callback(client, callback):
    await _safe_answer(callback, )
    await _safe_edit(callback, _START_TEXT, reply_markup=_start_markup())


@app.on_message(filters.private & filters.text & ~filters.regex(r"^/"), group=1)
async def input_handler(client, message):
    user_id = message.from_user.id
    if int(user_id) in active_requests:
        await message.reply_text(ACTIVE_BUSY_TEXT)
        return
    text = message.text.strip()
    if db.is_user_banned(user_id):
        await message.reply_text("❌ Siz bloklangansiz.")
        return
    if not db.check_cooldown(user_id, config.COOLDOWN_SECONDS):
        remaining = db.get_cooldown_remaining(user_id, config.COOLDOWN_SECONDS)
        await message.reply_text(f"⏳ Iltimos, yana {remaining} soniya kuting.")
        return
    db.record_user(user_id, message.from_user.username, message.from_user.first_name)
    if config.FORCE_JOIN_CHANNEL:
        try:
            await client.get_chat_member(config.FORCE_JOIN_CHANNEL, user_id)
        except UserNotParticipant:
            await message.reply_text(f"❌ Kanalga a'zo bo'ling: @{config.FORCE_JOIN_CHANNEL}", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("📢 A'zo bo'lish", url=f"https://t.me/{config.FORCE_JOIN_CHANNEL}")]]))
            return
    parsed = parse_input(text)
    if not parsed:
        await message.reply_text("❌ Noto'g'ri format!")
        return
    helper = await ensure_helper_running()
    if not helper:
        await message.reply_text("❌ Helper bog'lanmagan.")
        return
    pricing = db.get_pricing() or {}
    if not db.is_ghost_admin(user_id) and not check_free_quota(user_id):
        balance = db.get_vencoin_balance(user_id)
        cost = pricing.get("post_cost", config.POST_COST) if parsed["type"] == "post" else pricing.get("story_cost", config.STORY_COST)
        if balance < cost:
            await message.reply_text(f"❌ VenCoin yetmaydi! Kerak: {db.fmt_vc(cost)}, Bor: {db.fmt_vc(balance)}")
            return
        success, new_balance = db.deduct_vencoin(user_id, cost)
        if not success:
            await message.reply_text(f"❌ {new_balance}")
            return
    active_requests.add(int(user_id))
    try:
        if parsed["type"] == "post":
            msg = await fetch_post(helper, parsed.get("username"), parsed["msg_id"], parsed.get("channel_id"))
            db.update_cooldown(user_id)
            if msg:
                if not db.is_ghost_admin(user_id) and check_free_quota(user_id):
                    use_free_quota(user_id)
                db.record_stat(user_id, "post", f"{parsed.get('username') or parsed.get('channel_id')}/{parsed['msg_id']}")
                if msg.media:
                    temp_path = None
                    try:
                        with tempfile.NamedTemporaryFile(delete=False) as f:
                            temp_path = f.name
                        await helper.download_media(msg, file_name=temp_path)
                        if msg.photo:
                            await client.send_photo(message.chat.id, temp_path, caption=msg.caption)
                        elif msg.video:
                            await client.send_video(message.chat.id, temp_path, caption=msg.caption)
                        elif msg.document:
                            await client.send_document(message.chat.id, temp_path, caption=msg.caption)
                    finally:
                        if temp_path and os.path.exists(temp_path):
                            os.unlink(temp_path)
                else:
                    await client.send_message(message.chat.id, msg.text or msg.caption or "")
            else:
                await message.reply_text("❌ Post topilmadi.")
        elif parsed["type"] in ("username", "user_id"):
            target = parsed.get("username") or parsed.get("user_id")
            db.record_stat(user_id, "profile", str(target))
            db.update_cooldown(user_id)
            await message.reply_text(f"👤 **{target}**\n\nQaysi ma'lumot?", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("📸 Stories", callback_data=f"stories_{target}"), InlineKeyboardButton("📰 Postlar", callback_data=f"posts_{target}")]]))
    finally:
        active_requests.discard(int(user_id))


def _story_media_kind(story):
    if getattr(story, "photo", None):
        return "photo"
    if getattr(story, "video", None):
        return "video"
    return "document"


def _story_caption(idx, bot_uname, orig_caption):
    base = f"{idx}-story.\n\n{bot_uname} - Vento orqali yuklandi"
    if not orig_caption:
        return base
    combined = f"{base}\n\n{orig_caption}"
    if len(combined) <= 1024:
        return combined
    room = 1024 - len(base) - 2
    return f"{base}\n\n{orig_caption[:max(0, room)]}" if room > 0 else base


async def _send_story_media(client, chat_id, source, caption, kind):
    if kind == "photo":
        return await client.send_photo(chat_id, source, caption=caption)
    if kind == "video":
        return await client.send_video(chat_id, source, caption=caption)
    return await client.send_document(chat_id, source, caption=caption)


def _extract_file_id(sent_msg, kind):
    if not sent_msg:
        return None
    if kind == "photo":
        p = getattr(sent_msg, "photo", None)
        return getattr(p, "file_id", None) if p else None
    if kind == "video":
        v = getattr(sent_msg, "video", None)
        return getattr(v, "file_id", None) if v else None
    d = getattr(sent_msg, "document", None)
    return getattr(d, "file_id", None) if d else None


def _story_count_keyboard(target, allowed_max, total_found):
    counts = sorted({c for c in (1, 3, 5, allowed_max) if 1 <= c <= allowed_max})
    buttons = []
    for c in counts:
        label = f"{c} ta"
        if allowed_max > 1 and c == allowed_max:
            label += " (Barchasi)" if allowed_max == total_found else " (Maksimal)"
        buttons.append(InlineKeyboardButton(label, callback_data=f"storycount_{target}_{c}"))
    return InlineKeyboardMarkup([buttons, [InlineKeyboardButton("⬅️ Orqaga", callback_data="back_main")]])


@app.on_callback_query(filters.regex(r"^stories_"))
async def stories_callback(client, callback):
    user_id = callback.from_user.id
    if int(user_id) in active_requests:
        await _safe_answer(callback, ACTIVE_BUSY_TEXT, show_alert=True)
        return
    active_requests.add(int(user_id))
    try:
        await _stories_callback_impl(client, callback)
    except Exception as e:
        logger.error(f"stories_callback error: {e}")
        await _safe_edit(callback, "⚠️ Xatolik yuz berdi, qaytadan urinib ko'ring.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="back_main")]]))
    finally:
        active_requests.discard(int(user_id))


async def _stories_callback_impl(client, callback):
    user_id = callback.from_user.id
    target = callback.data.split("_", 1)[1]
    if db.is_user_banned(user_id):
        await _safe_answer(callback, "❌ Siz bloklangansiz.")
        return
    pricing = db.get_pricing() or {}
    if not db.is_ghost_admin(user_id) and not check_free_quota(user_id):
        balance = db.get_vencoin_balance(user_id)
        cost = pricing.get("story_cost", config.STORY_COST)
        if balance < cost:
            await _safe_answer(callback, "❌ VenCoin yetmaydi!")
            return
        success, _ = db.deduct_vencoin(user_id, cost)
        if not success:
            await _safe_answer(callback, "❌ Xatolik")
            return
    helper = await ensure_helper_running()
    if not helper:
        await _safe_answer(callback, "❌ Helper bog'lanmagan.")
        return
    max_limit = getattr(config, "MAX_STORIES_LIMIT", 10)
    await _safe_edit(callback, "⏳ Storylar tekshirilmoqda, biroz kuting...")
    stories = await fetch_stories(helper, target, limit=100)
    if not stories:
        await _safe_edit(callback, "❌ Story topilmadi yoki maxfiy qilingan.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="back_main")]]))
        return
    total_found = len(stories)
    allowed_max = min(total_found, max_limit)
    story_selection_cache[user_id] = {"target": target, "stories": stories, "ts": time.time()}
    text = f"📸 {total_found} ta story aniqlandi!"
    if total_found > max_limit:
        text += f" (maksimal {max_limit} tagacha yuklash mumkin)"
    text += "\nNechtasini yuboray?"
    await _safe_edit(callback, text, reply_markup=_story_count_keyboard(target, allowed_max, total_found))


@app.on_callback_query(filters.regex(r"^storycount_"))
async def storycount_callback(client, callback):
    user_id = callback.from_user.id
    if int(user_id) in active_requests:
        await _safe_answer(callback, ACTIVE_BUSY_TEXT, show_alert=True)
        return
    active_requests.add(int(user_id))
    try:
        await _storycount_callback_impl(client, callback)
    except Exception as e:
        logger.error(f"storycount_callback error: {e}")
        await _safe_edit(callback, "⚠️ Xatolik yuz berdi, qaytadan urinib ko'ring.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="back_main")]]))
    finally:
        active_requests.discard(int(user_id))


async def _storycount_callback_impl(client, callback):
    user_id = callback.from_user.id
    rest = callback.data[len("storycount_"):]
    target, count_str = rest.rsplit("_", 1)
    try:
        count = int(count_str)
    except ValueError:
        await _safe_answer(callback, "❌ Noto'g'ri so'rov.")
        return
    entry = story_selection_cache.get(user_id)
    if not entry or entry.get("target") != target:
        await _safe_answer(callback, "⚠️ Bu tugma eskirgan, iltimos username ni qaytadan yuboring.")
        return
    if time.time() - entry.get("ts", 0) > 300:
        await _safe_answer(callback, "⚠️ Bu tugma eskirgan, iltimos username ni qaytadan yuboring.")
        return
    stories = entry["stories"]
    if count < 1 or count > len(stories):
        await _safe_answer(callback, "❌ Noto'g'ri son.")
        return
    helper = await ensure_helper_running()
    if not helper:
        await _safe_answer(callback, "❌ Helper bog'lanmagan.")
        return
    selected = stories[:count]
    await _safe_answer(callback, "📸 Yuklanmoqda...")
    await _safe_edit(callback, f"⏳ {count} ta story yuklanmoqda, biroz kuting...\n⏱ Bu taxminan 1-2 daqiqa (ko'p bo'lsa biroz ko'proq) vaqt olishi mumkin.")

    async def _keep_chat_action():
        while True:
            try:
                await client.send_chat_action(callback.message.chat.id, ChatAction.UPLOAD_VIDEO)
            except Exception:
                pass
            await asyncio.sleep(4)

    action_task = asyncio.create_task(_keep_chat_action())
    try:
        try:
            me = getattr(client, "me", None) or await client.get_me()
            bot_uname = f"@{me.username}" if me and getattr(me, "username", None) else "Vento"
        except Exception:
            bot_uname = "Vento"
        if not db.is_ghost_admin(user_id) and check_free_quota(user_id):
            use_free_quota(user_id)
        db.record_stat(user_id, "stories", str(target))
        sent = 0
        chat_id = callback.message.chat.id
        peer_key = str(getattr(getattr(selected[0], "chat", None), "id", None) or target) if selected else str(target)
        dl_sem = asyncio.Semaphore(3)
        for chunk_start in range(0, len(selected), 3):
            chunk = selected[chunk_start:chunk_start + 3]
            infos = []
            for story in chunk:
                kind = _story_media_kind(story)
                story_id = getattr(story, "id", None)
                cached = db.get_story_file_cache(peer_key, story_id) if story_id is not None else None
                infos.append({"kind": kind, "story_id": story_id, "cached": cached})
            bufs = [None] * len(chunk)

            async def _dl(j):
                info = infos[j]
                if info["cached"] and info["cached"].get("file_id"):
                    return
                async with dl_sem:
                    story = chunk[j]
                    ext = "jpg" if info["kind"] == "photo" else "mp4" if info["kind"] == "video" else "bin"
                    buf = await helper.download_media(story, in_memory=True)
                    if buf is None:
                        return
                    buf.name = f"story_{chunk_start + j + 1}.{ext}"
                    bufs[j] = buf

            await asyncio.gather(*[_dl(j) for j in range(len(chunk))])
            for j, story in enumerate(chunk):
                idx = chunk_start + j + 1
                info = infos[j]
                buf = bufs[j]
                try:
                    caption = _story_caption(idx, bot_uname, getattr(story, "caption", "") or "")
                    cached = info["cached"]
                    if cached and cached.get("file_id"):
                        sent_msg = await _send_story_media(client, chat_id, cached["file_id"], caption, cached.get("media_type") or info["kind"])
                    else:
                        if buf is None:
                            raise RuntimeError("download buffer missing")
                        sent_msg = await _send_story_media(client, chat_id, buf, caption, info["kind"])
                        fid = _extract_file_id(sent_msg, info["kind"])
                        if fid and info["story_id"] is not None:
                            db.save_story_file_cache(peer_key, info["story_id"], info["kind"], fid)
                    sent += 1
                except Exception as e:
                    logger.error(f"[GHOST] Error sending story {getattr(story, 'id', '?')}: {e}")
                finally:
                    if buf is not None:
                        try:
                            buf.close()
                        except Exception:
                            pass
                        bufs[j] = None
    finally:
        action_task.cancel()
    story_selection_cache.pop(user_id, None)
    await _safe_edit(callback, f"✅ {sent} ta story muvaffaqiyatli yuklandi!", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="back_main")]]))


@app.on_callback_query(filters.regex(r"^posts_"))
async def posts_callback(client, callback):
    user_id = callback.from_user.id
    if int(user_id) in active_requests:
        await _safe_answer(callback, ACTIVE_BUSY_TEXT, show_alert=True)
        return
    active_requests.add(int(user_id))
    try:
        await _posts_callback_impl(client, callback)
    except Exception as e:
        logger.error(f"posts_callback error: {e}")
        await _safe_edit(callback, "⚠️ Xatolik yuz berdi, qaytadan urinib ko'ring.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="back_main")]]))
    finally:
        active_requests.discard(int(user_id))


async def _posts_callback_impl(client, callback):
    user_id = callback.from_user.id
    target = callback.data.split("_", 1)[1]
    if db.is_user_banned(user_id):
        await _safe_answer(callback, "❌ Siz bloklangansiz.")
        return
    pricing = db.get_pricing() or {}
    if not db.is_ghost_admin(user_id) and not check_free_quota(user_id):
        balance = db.get_vencoin_balance(user_id)
        cost = pricing.get("post_cost", config.POST_COST)
        if balance < cost:
            await _safe_answer(callback, "❌ VenCoin yetmaydi!")
            return
        success, _ = db.deduct_vencoin(user_id, cost)
        if not success:
            await _safe_answer(callback, "❌ Xatolik")
            return
    helper = await ensure_helper_running()
    if not helper:
        await _safe_answer(callback, "❌ Helper bog'lanmagan.")
        return
    await _safe_answer(callback, "📰 Yuklanmoqda...")
    try:
        chat = await helper.get_chat(target)
        messages = []
        async for msg in helper.get_chat_history(chat.id, limit=5):
            messages.append(msg)
        if not messages:
            await _safe_edit(callback, "❌ Postlar topilmadi.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="back_main")]]))
            return
        if not db.is_ghost_admin(user_id) and check_free_quota(user_id):
            use_free_quota(user_id)
        db.record_stat(user_id, "posts", str(target))
        sent = 0
        for msg in reversed(messages):
            if sent >= 5:
                break
            try:
                if msg.media:
                    temp_path = None
                    try:
                        with tempfile.NamedTemporaryFile(delete=False) as f:
                            temp_path = f.name
                        await helper.download_media(msg, file_name=temp_path)
                        if msg.photo:
                            await client.send_photo(callback.message.chat.id, temp_path, caption=msg.caption)
                        elif msg.video:
                            await client.send_video(callback.message.chat.id, temp_path, caption=msg.caption)
                        elif msg.document:
                            await client.send_document(callback.message.chat.id, temp_path, caption=msg.caption)
                    finally:
                        if temp_path and os.path.exists(temp_path):
                            os.unlink(temp_path)
                else:
                    await client.send_message(callback.message.chat.id, msg.text or msg.caption or "")
                sent += 1
            except Exception as e:
                logger.error(f"Error sending post: {e}")
        await _safe_edit(callback, f"✅ {sent} ta post yuborildi.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="back_main")]]))
    except Exception as e:
        logger.error(f"Error fetching posts: {e}")
        await _safe_edit(callback, "❌ Xatolik yuz berdi.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="back_main")]]))


async def _render_admin_panel(callback):
    """Render the admin panel into the callback message (no answer())."""
    user_id = callback.from_user.id
    helper_data = db.get_helper_account()
    is_linked = helper_data and helper_data[3]
    stats = db.get_stats()
    pricing = db.get_pricing() or {}
    text = f"👻 **VentoGhost Admin Panel**\n\n👊 Foydalanuvchilar: {stats[0]}\n📊 Jami so'rovlar: {stats[1]}\n\n"
    linked_status = "✅ Bog'langan" if is_linked else "❌ Bog'lanmagan"
    text += f"🔗 Helper: {linked_status}\n"
    if is_linked:
        text += f"📱 {helper_data[1]}\n\n"
    else:
        text += "\n"
    text += f"💰 Narxlar:\n📸 Story: {pricing.get('story_cost', 10)} VC\n📰 Post: {pricing.get('post_cost', 5)} VC\n🆓 Bepul: {pricing.get('free_daily_limit', 3)}\n"
    await _safe_edit(callback, text, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(" Narxlarni o'zgartirish", callback_data="edit_pricing")], [InlineKeyboardButton("👤 Foydalanuvchi boshqaruvi", callback_data="user_management")], [InlineKeyboardButton("🔄 Statistika", callback_data="refresh_stats")], [InlineKeyboardButton("🔙 Orqaga", callback_data="back_main")]]))


@app.on_callback_query(filters.regex("^admin_panel"))
async def admin_panel_handler(client, callback):
    await _safe_answer(callback, )
    user_id = callback.from_user.id
    if not db.is_admin_synced(user_id):
        await _safe_edit(callback, "❌ Ruxsat yo'q.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="back_main")]]))
        return
    await _render_admin_panel(callback)


@app.on_callback_query(filters.regex("^refresh_stats"))
async def refresh_stats_handler(client, callback):
    await _safe_answer(callback, )
    if not db.is_admin_synced(callback.from_user.id):
        await _safe_edit(callback, "❌ Ruxsat yo'q.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="back_main")]]))
        return
    await _render_admin_panel(callback)


@app.on_callback_query(filters.regex("^edit_pricing"))
async def edit_pricing_handler(client, callback):
    await _safe_answer(callback, )
    user_id = callback.from_user.id
    if not db.is_admin_synced(user_id):
        await _safe_edit(callback, "❌ Ruxsat yo'q.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="back_main")]]))
        return
    admin_states[user_id] = "waiting_pricing"
    pricing = db.get_pricing() or {}
    text = f"💰 **Narxlarni o'zgartirish**\n\nHozirgi:\n📸 Story: {pricing.get('story_cost', 10)} VC\n📰 Post: {pricing.get('post_cost', 5)} VC\n🆓 Bepul kunlik: {pricing.get('free_daily_limit', 3)}\n\nFormat: story|post|free (masalan: 10|5|3)"
    await _safe_edit(callback, text, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="admin_panel")]]))


@app.on_callback_query(filters.regex("^user_management"))
async def user_management_handler(client, callback):
    await _safe_answer(callback, )
    user_id = callback.from_user.id
    if not db.is_admin_synced(user_id):
        await _safe_edit(callback, "❌ Ruxsat yo'q.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="back_main")]]))
        return
    admin_states[user_id] = "waiting_user_id"
    await _safe_edit(callback, "👤 **Foydalanuvchi boshqaruvi**\n\nFoydalanuvchi ID yoki @username kiriting:", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="admin_panel")]]))


@app.on_message(filters.private & filters.text)
async def admin_input_handler(client, message):
    user_id = message.from_user.id
    if not db.is_admin_synced(user_id):
        return
    state = admin_states.get(user_id)
    if not state:
        return
    text = message.text.strip()
    
    if state == "waiting_pricing":
        parts = text.split("|")
        if len(parts) == 3:
            try:
                story_cost = int(parts[0])
                post_cost = int(parts[1])
                free_limit = int(parts[2])
                db.update_pricing(story_cost=story_cost, post_cost=post_cost, free_daily_limit=free_limit)
                admin_states.pop(user_id, None)
                await message.reply_text("✅ Narxlar yangilandi!")
            except ValueError:
                await message.reply_text("❌ Noto'g'ri format! story|post|free")
        else:
            await message.reply_text("❌ Noto'g'ri format! story|post|free")
    
    elif state == "waiting_user_id":
        admin_states[user_id] = f"user_action_{text}"
        await message.reply_text(f"👤 {text} uchun amalni tanlang:", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🚫 Ban", callback_data=f"ban_{text}")], [InlineKeyboardButton("✅ Unban", callback_data=f"unban_{text}")], [InlineKeyboardButton("🔙 Orqaga", callback_data="admin_panel")]]))


@app.on_callback_query(filters.regex("^ban_"))
async def ban_user_callback(client, callback):
    user_id = callback.from_user.id
    if not db.is_admin_synced(user_id):
        await _safe_answer(callback, "❌ Ruxsat yo'q.")
        return
    target = callback.data.split("_", 1)[1]
    try:
        target_id = int(target)
    except:
        target_id = target
    db.ban_user(target_id, "Admin tomonidan")
    await _safe_answer(callback, "✅ Foydalanuvchi banlandi.")
    await _render_admin_panel(callback)


@app.on_callback_query(filters.regex("^unban_"))
async def unban_user_callback(client, callback):
    user_id = callback.from_user.id
    if not db.is_admin_synced(user_id):
        await _safe_answer(callback, "❌ Ruxsat yo'q.")
        return
    target = callback.data.split("_", 1)[1]
    try:
        target_id = int(target)
    except:
        target_id = target
    db.unban_user(target_id)
    await _safe_answer(callback, "✅ Foydalanuvchi unbanlandi.")
    await _render_admin_panel(callback)


# API Functions for VentoAPI
ghost_semaphore = asyncio.Semaphore(1)
ghost_cache = {}
CACHE_DURATION = 300  # 5 minutes


async def fetch_stories_for_api(target):
    """Fetch stories for VentoAPI with semaphore and cache."""
    cache_key = f"stories_{target}"
    now = int(time.time())
    
    # Check cache
    if cache_key in ghost_cache:
        cached_data, cached_time = ghost_cache[cache_key]
        if now - cached_time < CACHE_DURATION:
            return cached_data
    
    async with ghost_semaphore:
        await asyncio.sleep(2.5)  # Anti-flood delay
        helper = await ensure_helper_running()
        if not helper:
            return {"error": "Helper not connected"}
        
        stories = await fetch_stories(helper, target, limit=10)
        safe = []
        for s in stories:
            media = getattr(s, "media", None)
            safe.append({
                "id": getattr(s, "id", None),
                "date": getattr(s, "date", None).isoformat() if getattr(s, "date", None) else None,
                "expire_date": getattr(s, "expire_date", None).isoformat() if getattr(s, "expire_date", None) else None,
                "caption": getattr(s, "caption", "") or "",
                "media_type": getattr(media, "name", None).lower() if media else None,
                "has_media": media is not None,
            })
        ghost_cache[cache_key] = (safe, now)
        return safe


async def fetch_posts_for_api(target):
    """Fetch posts for VentoAPI with semaphore and cache."""
    cache_key = f"posts_{target}"
    now = int(time.time())
    
    # Check cache
    if cache_key in ghost_cache:
        cached_data, cached_time = ghost_cache[cache_key]
        if now - cached_time < CACHE_DURATION:
            return cached_data
    
    async with ghost_semaphore:
        await asyncio.sleep(2.5)  # Anti-flood delay
        helper = await ensure_helper_running()
        if not helper:
            return {"error": "Helper not connected"}
        
        try:
            chat = await helper.get_chat(target)
            messages = []
            async for msg in helper.get_chat_history(chat.id, limit=5):
                messages.append(msg)
            ghost_cache[cache_key] = (messages, now)
            return messages
        except Exception as e:
            return {"error": str(e)}


if __name__ == "__main__":
    db.init_ghost_db()
    logger.info("👻 VentoGhost ishga tushmoqda...")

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
        helper = await ensure_helper_running()
        if helper:
            try:
                hme = await helper.get_me()
                logger.info(f"Helper account ulandi: {getattr(hme, 'first_name', '')} (@{getattr(hme, 'username', '')})")
            except Exception as e:
                logger.warning(f"Helper account tekshirib bo'lmadi: {e}")
        else:
            logger.info("Helper account ulanmagan (Vento Admin Panel orqali ulashing).")
        await idle()
        await app.stop()

    app.run(main())

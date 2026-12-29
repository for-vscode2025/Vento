"""⏰ Telegram Alarm Clock (Budilnik).

Users set a daily/once alarm; a dedicated Admin-linked "alarm" Telegram
account (data/sessions/alarm_bot.session) places a real voice call via
phone.RequestCall, backed by interactive Dismiss/Snooze bot messages.

Visibility gate: the user-facing Budilnik menu only appears once an admin
has linked a working alarm caller account (session file + authorized).
"""
import asyncio
import hashlib
import logging
import os
import random
import time
from datetime import datetime, timedelta, timezone

from pyrogram import Client, filters, ContinuePropagation
from pyrogram import raw
from pyrogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
)
from pyrogram.errors import (
    SessionPasswordNeeded, PhoneCodeInvalid, PhoneCodeExpired,
    PhoneNumberInvalid, PasswordHashInvalid, FloodWait,
)

from config import API_ID, API_HASH, SESSIONS_DIR, user_states, can_manage_alarm, is_admin
import database as db

logger = logging.getLogger(__name__)

TZ = timezone(timedelta(hours=5))
ALARM_SESSION_PATH = os.path.join(SESSIONS_DIR, "alarm_bot")
ALARM_VOICE_DIR = os.path.join(os.path.dirname(SESSIONS_DIR), "alarm_voices")

_alarm_client: Client | None = None
_alarm_lock = asyncio.Lock()
_ready_cache = {"ok": False, "ts": 0.0}
_last_alarm_error = ""
READY_CACHE_TTL = 60.0
_pending_login = {}  # admin_uid -> {"phone":..., "phone_code_hash":...}

# Active outbound alarm calls: user_id -> call session
_active_calls: dict[int, dict] = {}


def _session_file_exists() -> bool:
    return os.path.exists(ALARM_SESSION_PATH + ".session")


async def _get_alarm_client() -> Client | None:
    """Lazily create/return the dedicated alarm caller client.
    The session file is created on first successful sign_in, so the client
    must be constructible even before linking."""
    global _alarm_client
    if _alarm_client is not None:
        return _alarm_client
    try:
        _alarm_client = Client(
            "alarm_bot",
            api_id=API_ID,
            api_hash=API_HASH,
            workdir=SESSIONS_DIR,
            no_updates=False,  # MUST be False — phone.RequestCall needs UpdatePhoneCall signaling
            ipv6=False,        # Force IPv4 — IPv6 hangs on many ISPs
            workers=2,         # dispatcher workers for update processing
        )
        if not _alarm_client.is_connected:
            await asyncio.wait_for(_alarm_client.start(), timeout=25.0)
        return _alarm_client
    except Exception as e:
        logger.warning(f"alarm client init failed: {e}")
        _alarm_client = None
        return None


async def _ensure_alarm_connected() -> Client | None:
    """Single-flight connect/authorize check for the alarm client.
    Reuses the global _alarm_client — never spawns duplicates (avoids
    SQLite .session lock conflicts)."""
    global _alarm_client, _last_alarm_error
    _last_alarm_error = ""
    async with _alarm_lock:
        client = await _get_alarm_client()
        if client is None:
            _last_alarm_error = "client_yaratilmadi"
            return None
        try:
            if not client.is_connected:
                await asyncio.wait_for(client.start(), timeout=25.0)
            # Pyrogram has no is_user_authorized() — get_me() proves auth
            me = await client.get_me()
            if me is None:
                _last_alarm_error = "session_not_authorized"
                logger.info("alarm client connected but get_me() returned None")
                return None
            # Warm peer cache once per process so resolve_peer() finds access_hashes
            global _dialogs_warmed
            if not _dialogs_warmed:
                try:
                    async for _ in client.get_dialogs(limit=200):
                        pass
                    _dialogs_warmed = True
                except Exception as e:
                    logger.debug(f"alarm dialog warm-up failed: {e}")
            return client
        except Exception as e:
            _last_alarm_error = f"{type(e).__name__}: {str(e)[:200]}"
            logger.exception(f"alarm client connect/authorize failed: {_last_alarm_error}")
            # Stale/revoked session -> delete files so admin can re-link cleanly
            ename = type(e).__name__
            if ename in ("AuthKeyUnregistered", "SessionRevoked", "AuthKeyInvalid", "AuthKeyDuplicated", "SessionExpired"):
                try:
                    await client.disconnect()
                except Exception:
                    pass
                _alarm_client = None
                for suffix in (".session", ".session-journal"):
                    try:
                        os.remove(ALARM_SESSION_PATH + suffix)
                    except OSError:
                        pass
                await db.clear_alarm_session_info()
                _ready_cache = {"ok": False, "ts": time.time()}
                _last_alarm_error += " (eski session o'chirildi — qayta ulang)"
                return None
            try:
                await client.disconnect()
            except Exception:
                pass
            _alarm_client = None
            return None


async def stop_alarm_client():
    """Gracefully stop the alarm client on bot shutdown — prevents
    'Task was destroyed but it is pending! coro=<Dispatcher.handler_worker()>'"""
    global _alarm_client
    if _alarm_client is not None:
        try:
            if _alarm_client.is_connected:
                await asyncio.wait_for(_alarm_client.stop(), timeout=10.0)
        except Exception as e:
            logger.debug(f"alarm client stop failed: {e}")
        _alarm_client = None


async def is_alarm_ready() -> bool:
    """True only when alarm session file exists AND the account is authorized."""
    global _ready_cache
    now = time.time()
    if now - _ready_cache["ts"] < READY_CACHE_TTL:
        return _ready_cache["ok"]
    ok = False
    if _session_file_exists():
        try:
            ok = await _ensure_alarm_connected() is not None
        except Exception as e:
            logger.debug(f"alarm readiness check failed: {e}")
            ok = False
    _ready_cache = {"ok": ok, "ts": now}
    return ok


# ===================== Voice call primitive =====================

async def _resolve_alarm_peer(alarm_client: Client, user_id: int, username: str | None = None):
    """Best-effort InputPeerUser resolution for the alarm account.
    Populates Pyrogram's peer cache via dialogs + get_users before giving up.
    NEVER falls back to OWNER_ID / admin — returns None if user_id cannot be resolved."""
    # 1) direct resolve (works if peer already cached)
    try:
        peer = await alarm_client.resolve_peer(user_id)
        if isinstance(peer, raw.types.InputPeerUser):
            return peer
    except Exception:
        pass
    # 2) populate peer cache from recent dialogs, then retry
    try:
        async for _ in alarm_client.get_dialogs(limit=200):
            pass
    except Exception as e:
        logger.debug(f"alarm get_dialogs cache-fill failed: {e}")
    try:
        peer = await alarm_client.resolve_peer(user_id)
        if isinstance(peer, raw.types.InputPeerUser):
            return peer
    except Exception:
        pass
    # 3) get_users (fetches access_hash via users.GetUsers)
    try:
        users = await alarm_client.get_users(user_id)
        if users:
            u = users[0] if isinstance(users, list) else users
            return raw.types.InputPeerUser(user_id=u.id, access_hash=getattr(u, "access_hash", 0) or 0)
    except Exception as e:
        logger.debug(f"alarm get_users failed for {user_id}: {e}")
    # 4) raw users.GetUsers fallback
    try:
        res = await alarm_client.invoke(
            raw.functions.users.GetUsers([raw.types.InputUser(user_id=user_id, access_hash=0)])
        )
        for u in getattr(res, "users", []) or []:
            return raw.types.InputPeerUser(user_id=u.id, access_hash=u.access_hash)
    except Exception as e:
        logger.debug(f"alarm peer resolve failed for {user_id}: {e}")
    # 5) @username resolution — alarm_bot can resolve a stranger's access_hash
    #    via their public @username even if they've never messaged alarm_bot.
    if username:
        uname = username.lstrip("@")
        if uname:
            # 5a) contacts.ResolveUsername — raw API, works for ANY public @username
            try:
                res = await alarm_client.invoke(
                    raw.functions.contacts.ResolveUsername(username=uname)
                )
                for u in getattr(res, "users", []) or []:
                    if getattr(u, "id", None) == user_id:
                        ah = getattr(u, "access_hash", 0) or 0
                        if ah:
                            logger.info(f"[ALARM_PEER_RESOLVE] uid={user_id} via ResolveUsername(@{uname})")
                            return raw.types.InputPeerUser(user_id=u.id, access_hash=ah)
            except Exception as e:
                logger.debug(f"alarm ResolveUsername(@{uname}) failed for {user_id}: {e}")
            # 5b) get_users fallback
            try:
                users = await alarm_client.get_users(uname)
                if users:
                    u = users[0] if isinstance(users, list) else users
                    if getattr(u, "id", None) == user_id:
                        return raw.types.InputPeerUser(
                            user_id=u.id,
                            access_hash=getattr(u, "access_hash", 0) or 0,
                        )
            except Exception as e:
                logger.debug(f"alarm get_users(@{uname}) failed for {user_id}: {e}")
            # 5c) resolve_peer fallback
            try:
                peer = await alarm_client.resolve_peer(uname)
                if isinstance(peer, raw.types.InputPeerUser) and peer.user_id == user_id:
                    return peer
            except Exception as e:
                logger.debug(f"alarm resolve_peer(@{uname}) failed for {user_id}: {e}")
    return None


_dh_config_cache = {"p": None, "g": None}
_dialogs_warmed = False


async def _get_dh_params(alarm_client: Client):
    """Fetch DH config (p, g) once per process for phone.call g_a_hash."""
    if _dh_config_cache["p"] is not None:
        return _dh_config_cache["p"], _dh_config_cache["g"]
    for _ in range(2):
        try:
            cfg = await alarm_client.invoke(
                raw.functions.messages.GetDhConfig(version=0, random_length=256)
            )
            p = getattr(cfg, "p", None)
            g = getattr(cfg, "g", None)
            if p and g:
                _dh_config_cache["p"] = int.from_bytes(p, "big")
                _dh_config_cache["g"] = int.from_bytes(g, "big")
                return _dh_config_cache["p"], _dh_config_cache["g"]
        except Exception as e:
            logger.debug(f"GetDhConfig failed: {e}")
    return None, None


def _make_g_a_hash(alarm_client_p: int, g: int) -> bytes:
    """g_a_hash = SHA256 of 256-byte big-endian g^a mod p."""
    a = random.SystemRandom().randrange(2, alarm_client_p - 1)
    ga = pow(g, a, alarm_client_p)
    return hashlib.sha256(ga.to_bytes(256, "big")).digest()


async def _hangup_active_call(user_id: int):
    """Idempotent hangup: safe against button-tap/answer races (ms precision)."""
    entry = _active_calls.get(user_id)
    if entry is None:
        return
    async with entry["lock"]:
        if entry["discarded"]:
            _active_calls.pop(user_id, None)
            return
        entry["discarded"] = True
    try:
        await entry["client"].invoke(raw.functions.phone.DiscardCall(
            peer=entry["peer"],
            duration=0,
            reason=raw.types.PhoneCallDiscardReasonHangup(),
            connection_id=entry.get("conn_id", 0),
        ))
    except Exception:
        pass  # CALL_ALREADY_ACCEPTED / CALL_DISCARDED etc. — already gone
    _active_calls.pop(user_id, None)


def _ensure_raw_call_handler(alarm_client: Client):
    """Register a one-time raw UpdatePhoneCall listener for accept/discard events."""
    if getattr(alarm_client, "_alarm_raw_registered", False):
        return
    alarm_client._alarm_raw_registered = True

    @alarm_client.on_raw_update(group=-10)
    async def _on_alarm_raw(c, update, users, chats):
        for u in getattr(update, "updates", []) or []:
            if not isinstance(u, raw.types.UpdatePhoneCall):
                continue
            pc = u.phone_call
            pc_id = getattr(pc, "id", None)
            pc_ah = getattr(pc, "access_hash", None)
            cname = type(pc).__name__
            for entry in list(_active_calls.values()):
                if entry.get("call_id") != pc_id or entry.get("access_hash") != pc_ah:
                    continue
                if "Accepted" in cname:
                    entry["answered_event"].set()
                elif any(k in cname for k in ("Discarded", "Busy", "Missed")):
                    entry["discarded"] = True
                    entry["cancel_event"].set()


async def place_alarm_call(user_id: int, ring_seconds: int = 20):
    """Request a real Telegram voice call, ring ~ring_seconds, then discard.
    ring_seconds is clamped to the admin cap `alarm_max_ring_seconds`.
    Returns (ok, error_str)."""
    cap = await db.get_alarm_max_ring_seconds(60)
    ring_seconds = max(5, min(int(ring_seconds), cap))
    alarm_client = await _ensure_alarm_connected()
    if alarm_client is None:
        return False, "no_client_or_unauthorized"
    # Fetch @username from DB so _resolve_alarm_peer can try username-based
    # resolution as a last resort (stranger with public @username).
    # Query users table first (where ToObi's @ToObiEYE is stored), then known_users.
    uname = None
    try:
        import database as _db
        async with _db.get_db_connection() as _conn:
            async with _conn.execute(
                "SELECT username FROM users WHERE user_id = ?", (user_id,)
            ) as cur:
                row = await cur.fetchone()
                if row and row[0]:
                    uname = row[0].lstrip("@")
            if not uname:
                async with _conn.execute(
                    "SELECT username FROM known_users WHERE user_id = ?", (user_id,)
                ) as cur:
                    row = await cur.fetchone()
                    if row and row[0]:
                        uname = row[0].lstrip("@")
    except Exception as e:
        logger.debug(f"[ALARM_PEER_LOOKUP] uid={user_id} db query failed: {e}")
    logger.info(f"[ALARM_PEER_LOOKUP] uid={user_id} db_username={uname!r}")
    try:
        peer = await _resolve_alarm_peer(alarm_client, user_id, username=uname)
        if peer is None:
            logger.info(
                f"[ALARM_CALL_RESULT] uid={user_id} ok=False reason=peer_unresolved "
                f"uname={uname!r} (user has no @username or hasn't messaged alarm_bot)"
            )
            return False, "peer"
        proto = raw.types.PhoneCallProtocol(
            min_layer=65, max_layer=140,
            library_versions=["11.0.0", "10.0.0", "9.0.0", "8.0.0", "7.0.0", "6.0.0", "5.0.0", "4.0.0"],
            udp_p2p=True, udp_reflector=True,
        )
        phone_peer = raw.types.InputPhoneCall(id=peer.user_id, access_hash=peer.access_hash)
        # Real DH g_a_hash (SHA256 of 256-byte g^a mod p) for a clean RequestCall
        p_int, g_int = await _get_dh_params(alarm_client)
        g_a_hash = _make_g_a_hash(p_int, g_int) if p_int and g_int else os.urandom(32)
        # pyrogram 2.x: RequestCall(user_id=InputUser, ...)
        # 25s timeout — Telegram DC can be slow; without this, invoke hangs forever
        updates = await asyncio.wait_for(
            alarm_client.invoke(raw.functions.phone.RequestCall(
                user_id=raw.types.InputUser(user_id=peer.user_id, access_hash=peer.access_hash),
                random_id=random.randint(1, 2_147_483_647),  # TL int32
                g_a_hash=g_a_hash,
                protocol=proto,
            )),
            timeout=25.0,
        )
        phone_call = getattr(updates, "phone_call", None)
        if phone_call is None:
            for u in getattr(updates, "updates", []) or []:
                if isinstance(u, raw.types.UpdatePhoneCall):
                    phone_call = u.phone_call
                    break
                # nested updates container (e.g. updates too long / channel diffs)
                for sub in getattr(u, "updates", []) or []:
                    if isinstance(sub, raw.types.UpdatePhoneCall):
                        phone_call = sub.phone_call
                        break
                if phone_call is not None:
                    break
        if phone_call is None:
            logger.warning(f"RequestCall for {user_id} returned no UpdatePhoneCall: {updates!r}"[:500])
            logger.info(f"[ALARM_CALL_RESULT] uid={user_id} ok=False reason=no_call_obj")
            return False, "no_call_obj"

        # Register active call for ms-precision cancellation / auto-hangup-on-answer
        entry = {
            "call_id": getattr(phone_call, "id", 0),
            "access_hash": getattr(phone_call, "access_hash", 0),
            "cancel_event": asyncio.Event(),
            "answered_event": asyncio.Event(),
            "lock": asyncio.Lock(),
            "discarded": False,
            "client": alarm_client,
            "peer": phone_peer,
            "conn_id": getattr(phone_call, "connection_id", 0) or 0,
        }
        _active_calls[user_id] = entry
        _ensure_raw_call_handler(alarm_client)

        # Event-driven ring wait: cancel (button/hangup) | answered | timeout
        deadline = time.time() + max(5, int(ring_seconds))
        while True:
            remaining = deadline - time.time()
            if remaining <= 0 or entry["cancel_event"].is_set() or entry["discarded"]:
                break
            cancel_wait = asyncio.ensure_future(entry["cancel_event"].wait())
            ans_wait = asyncio.ensure_future(entry["answered_event"].wait())
            done, pending = await asyncio.wait(
                {cancel_wait, ans_wait}, timeout=remaining,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for t in pending:
                t.cancel()
            if entry["answered_event"].is_set() and not entry["cancel_event"].is_set() and not entry["discarded"]:
                # User answered -> grace 1.5s (abort early on cancel) then hang up
                try:
                    await asyncio.wait_for(entry["cancel_event"].wait(), timeout=1.5)
                except asyncio.TimeoutError:
                    pass
                break
            if entry["cancel_event"].is_set() or entry["discarded"]:
                break
        await _hangup_active_call(user_id)
        logger.info(f"[ALARM_CALL_RESULT] uid={user_id} ok=True reason=call_completed ring={ring_seconds}s")
        return True, None
    except FloodWait as e:
        logger.warning(f"alarm call FloodWait {e.value}s for {user_id}")
        logger.info(f"[ALARM_CALL_RESULT] uid={user_id} ok=False reason=flood_{e.value}")
        return False, f"flood_{e.value}"
    except asyncio.TimeoutError:
        logger.error(f"alarm call to {user_id} TIMED OUT after 25s (RequestCall or connect)")
        logger.info(f"[ALARM_CALL_RESULT] uid={user_id} ok=False reason=timeout_25s")
        return False, "timeout_25s"
    except Exception as e:
        name = type(e).__name__
        logger.error(f"alarm call to {user_id} failed: {name}: {e!r}", exc_info=True)
        logger.info(f"[ALARM_CALL_RESULT] uid={user_id} ok=False reason={name}: {str(e)[:120]}")
        return False, f"{name}: {str(e)[:120]}"


# ===================== Scheduler =====================

# ===================== Trilingual voice greetings =====================

def _voice_period(hour: int) -> str:
    if 5 <= hour < 12:
        return "morning"
    if 12 <= hour < 17:
        return "afternoon"
    if 17 <= hour < 22:
        return "evening"
    return "night"


async def _send_trilingual_voice(bot_client: Client, uid: int, caption: str, reply_markup=None) -> bool:
    """Send cached trilingual voice note via alarm client (fallback: bot).
    Every send is individually guarded — a blocked user never crashes others."""
    path = os.path.join(ALARM_VOICE_DIR, f"{_voice_period(datetime.now(TZ).hour)}.ogg")
    if os.path.exists(path):
        senders = []
        ac = await _get_alarm_client()
        if ac is not None:
            senders.append(("alarm", ac))
        senders.append(("bot", bot_client))
        for who, c in senders:
            try:
                await c.send_voice(uid, path, caption=(caption or "")[:1024] or None,
                                   reply_markup=reply_markup)
                return True
            except Exception as e:
                logger.info(f"voice send via {who} to {uid} failed: {type(e).__name__}: {e}")
    # Fallback: plain text DM with same buttons
    try:
        await bot_client.send_message(uid, (caption or "⏰ Budilnik!")[:4000], reply_markup=reply_markup)
        return True
    except Exception as e:
        logger.info(f"alarm text fallback to {uid} failed: {type(e).__name__}")
        return False


async def _send_pre_alert(bot_client: Client, uid: int):
    text = "⏰ Eslatma: 1 daqiqadan so'ng budilnik chalinadi!"
    try:
        await bot_client.send_message(uid, text)
    except Exception as e:
        logger.info(f"pre-alert bot DM to {uid} failed: {type(e).__name__}")
    try:
        ac = await _get_alarm_client()
        if ac is not None:
            await ac.send_message(uid, text)
    except Exception as e:
        logger.info(f"pre-alert alarm DM to {uid} failed: {type(e).__name__}")


def _repeat_allows(alarm: dict, on_date) -> bool:
    mode = alarm.get("repeat_mode", "daily")
    if mode == "once":
        return not alarm.get("last_triggered_date")
    if mode == "weekdays":
        return on_date.weekday() < 5
    return True


async def _fire_alarm(client: Client, alarm: dict, is_snooze: bool = False):
    uid = int(alarm["user_id"])
    logger.info(f"[ALARM_FIRE] uid={uid} time={alarm.get('alarm_time')} mode={alarm.get('repeat_mode')} snooze={is_snooze}")
    # Re-check live DB state right before dialing — a dismissed alarm never rings again
    try:
        fresh = await db.get_user_alarm(uid)
    except Exception:
        fresh = None
    if not fresh or not fresh["is_enabled"]:
        return
    if is_snooze and int(fresh["snooze_until_ts"] or 0) <= 0:
        return  # snooze was dismissed/cleared between scheduling and dialing
    today = datetime.now(TZ).strftime("%Y-%m-%d")
    try:
        await db.mark_alarm_triggered(uid, today)
    except Exception as e:
        logger.warning(f"mark_alarm_triggered({uid}): {e}")

    sess = await db.get_alarm_session_info()
    caller = f"@{sess['username']}" if sess.get("username") else "budilnik akkaunti"
    mode_txt = {"daily": "har kuni", "weekdays": "ish kunlari", "once": "bir marta"}.get(
        alarm.get("repeat_mode"), "har kuni")
    title = "💤 **Snooze vaqti keldi!**" if is_snooze else "⏰ **Budilnik!**"
    text = (
        f"{title}\n\n"
        f"Soat: **{alarm['alarm_time']}** ({mode_txt})\n"
        f"Qo'ng'iroq `budilnik` akkauntidan ({caller}) kelyapti..."
    )
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Uyg'ondim", callback_data="alarm_dismiss"),
        InlineKeyboardButton("💤 +5 daqiqa", callback_data="alarm_snooze"),
    ]])

    # 1) Real voice call first
    ring = int(alarm.get("ring_seconds") or 20)
    call_ok, err = await place_alarm_call(uid, ring_seconds=ring)
    logger.info(f"[ALARM_CALL_RESULT] uid={uid} ok={call_ok} reason={err or 'success'}")
    # 2) 5.5s delay, then trilingual voice note + buttons
    await asyncio.sleep(5.5)
    await _send_trilingual_voice(client, uid, text, kb)

    if not call_ok:
        sess = await db.get_alarm_session_info()
        alarm_uname = sess.get("username") or ""
        alarm_tg_id = sess.get("user_id") or 0
        err_lower = (err or "").lower()
        is_privacy = "privacy" in err_lower or "restricted" in err_lower
        if is_privacy:
            # Privacy-restricted: send trilingual instruction + direct button
            privacy_kb = await _privacy_reminder_kb()
            try:
                await client.send_message(
                    uid,
                    f"⚠️ **Budilnik eslatmasi**\n\n{await _privacy_reminder_text()}",
                    reply_markup=privacy_kb,
                )
            except Exception:
                pass
        else:
            # Build a direct t.me link to alarm_bot so User C can message it in one tap.
            if alarm_uname:
                alarm_link = f"https://t.me/{alarm_uname}?start=wake"
            elif alarm_tg_id:
                alarm_link = f"tg://user?id={alarm_tg_id}"
            else:
                alarm_link = None
            hint = (
                "\n\n📵 **Qo'ng'iroq yetib bormadi.**\n"
                "Telegram maxfiylik sozlamalaringiz begona qo'ng'iroqlarni cheklagan bo'lishi mumkin.\n"
                f"Budilnik akkauntiga (`{caller}`) **bir marta xabar yozing** — shundan so'ng qo'ng'iroq yetib boradi.\n"
                "Yoki Sozlamalar → Maxfiylik → Qo'ng'iroqlar → «Hammaga» qiling."
            )
            hint_kb = None
            if alarm_link:
                hint_kb = InlineKeyboardMarkup([[
                    InlineKeyboardButton("📞 Budilnik akkauntiga yozish", url=alarm_link),
                ]])
            try:
                await client.send_message(uid, f"⚠️ Budilnik eslatmasi{hint}"[:4000], reply_markup=hint_kb)
            except Exception:
                pass
        logger.info(f"alarm call failed for {uid}: {err}")

    # Auto-snooze loop: if user did NOT dismiss (snooze still clear) and hasn't
    # manually snoozed, re-arm in ~5min (+10-15s jitter), max 5 retries.
    try:
        cur = await db.get_user_alarm(uid)
        if (cur and cur["is_enabled"]
                and int(cur["snooze_until_ts"] or 0) == 0
                and int(cur.get("snooze_count", 0)) < 5):
            until = int(time.time()) + 300 + random.randint(10, 15)
            armed = await db.arm_auto_snooze(uid, until, max_retries=5)
            if armed:
                logger.info(f"auto-snooze armed for {uid} at +{until - int(time.time())}s")
    except Exception as e:
        logger.debug(f"auto-snooze arm failed for {uid}: {e}")


async def alarm_scheduler_task(client: Client):
    """Every 15s: fire enabled alarms matching Asia/Tashkent HH:MM or snooze."""
    # Auto-connect the singleton alarm client on startup if session exists
    if _session_file_exists():
        try:
            await _ensure_alarm_connected()
            _ready_cache["ts"] = 0.0  # force fresh readiness check
        except Exception as e:
            logger.debug(f"alarm client startup connect failed: {e}")
    while True:
        try:
            await asyncio.sleep(15)
            if not await is_alarm_ready():
                continue
            now = datetime.now(TZ)
            today = now.strftime("%Y-%m-%d")
            hhmm = now.strftime("%H:%M")
            now_ts = time.time()
            for a in await db.get_enabled_alarms():
                uid = int(a["user_id"])
                # --- 1-minute pre-alert (bot DM + alarm account DM) ---
                try:
                    ah, am = (int(x) for x in str(a["alarm_time"]).split(":"))
                    alarm_dt = now.replace(hour=ah, minute=am, second=0, microsecond=0)
                    pre_dt = alarm_dt - timedelta(minutes=1)
                    if (now.strftime("%H:%M") == pre_dt.strftime("%H:%M")
                            and a.get("pre_alert_date") != today
                            and _repeat_allows(a, pre_dt.date())):
                        await _send_pre_alert(client, uid)
                        await db.mark_alarm_pre_alert(uid, today)
                except Exception as e:
                    logger.debug(f"pre-alert failed for {uid}: {e}")
                # --- trigger ---
                is_snooze = False
                if a["snooze_until_ts"] and now_ts >= int(a["snooze_until_ts"]):
                    is_snooze = True
                else:
                    if a["alarm_time"] != hhmm or a["last_triggered_date"] == today:
                        continue
                    if not _repeat_allows(a, now.date()):
                        continue
                await _fire_alarm(client, a, is_snooze=is_snooze)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning(f"alarm_scheduler error: {e}")
            await asyncio.sleep(15)


# ===================== User menu =====================

def _alarm_menu_kb(alarm) -> InlineKeyboardMarkup:
    rows = []
    if alarm:
        rows.append([
            InlineKeyboardButton("⏰ Vaqtni o'zgartirish", callback_data="alarm_set_time"),
            InlineKeyboardButton("🔁 Takrorlash", callback_data="alarm_cycle_mode"),
        ])
        rows.append([InlineKeyboardButton("🔔 Qo'ng'iroq uzunligi", callback_data="alarm_ring")])
        rows.append([
            InlineKeyboardButton("❌ O'chirish", callback_data="alarm_delete"),
            InlineKeyboardButton("🔙 Orqaga", callback_data="menu_main"),
        ])
    else:
        rows.append([InlineKeyboardButton("➕ Budilnik o'rnatish", callback_data="alarm_set_time")])
        rows.append([InlineKeyboardButton("🔙 Orqaga", callback_data="menu_main")])
    return InlineKeyboardMarkup(rows)


_MODE_LABEL = {"daily": "Har kuni", "weekdays": "Ish kunlari (Du-Ju)", "once": "Bir marta"}
_MODE_NEXT = {"daily": "weekdays", "weekdays": "once", "once": "daily"}


async def _privacy_reminder_text() -> str:
    """Trilingual privacy reminder — tells user to allow calls from alarm_bot."""
    sess = await db.get_alarm_session_info()
    uname = sess.get("username") or ""
    caller = f"@{uname}" if uname else "budilnik akkaunti"
    return (
        "⚠️ **Muhim eslatma / Важное напоминание / Important reminder:**\n\n"
        "🇺🇿 Telegram → Sozlamalar → Maxfiylik → Qo'ng'iroqlar bo'limidan "
        "**«Hamma»** ni tanlang yoki budilnik akkauntini "
        f"(`{caller}`) **«Har doim ruxsat berish»** ro'yxatiga qo'shing!\n\n"
        "🇷🇺 Telegram → Настройки → Конфиденциальность → Звонки — "
        "выберите **«Все»** или добавьте budilnik аккаунт "
        f"(`{caller}`) в список **«Всегда разрешать»**!\n\n"
        "🇬🇧 Telegram → Settings → Privacy → Calls — select **«Everybody»** "
        "or add the alarm account "
        f"(`{caller}`) to **«Always Allow»**!"
    )


async def _privacy_reminder_kb() -> InlineKeyboardMarkup | None:
    """Button linking directly to alarm_bot's t.me profile."""
    sess = await db.get_alarm_session_info()
    uname = sess.get("username") or ""
    tg_id = sess.get("user_id") or 0
    if uname:
        url = f"https://t.me/{uname}"
    elif tg_id:
        url = f"tg://user?id={tg_id}"
    else:
        return None
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("📞 Budilnik akkauntini ochish / Открыть / Open", url=url),
    ]])


async def _alarm_menu_text(uid: int) -> str:
    alarm = await db.get_user_alarm(uid)
    sess = await db.get_alarm_session_info()
    caller = f"@{sess['username']}" if sess.get("username") else "_(ulanmagan)_"
    privacy = await _privacy_reminder_text()
    if not alarm:
        return (
            "⏰ **Budilnik**\n\n"
            "Hali budilnik o'rnatilmagan.\n"
            "Vaqtni kiriting (masalan `07:00`) — biz sizni Telegram **qo'ng'iroq** bilan uyg'otamiz.\n\n"
            f"📞 Qo'ng'iroq akkaunti: {caller}\n\n"
            f"{privacy}"
        )
    enabled = "✅ Yoqilgan" if alarm["is_enabled"] else "❌ O'chirilgan"
    snooze = ""
    if alarm["snooze_until_ts"] and int(alarm["snooze_until_ts"]) > time.time():
        left = int(alarm["snooze_until_ts"] - time.time())
        snooze = f"\n💤 Snooze: ~{left // 60} daqiqa qoldi"
    return (
        "⏰ **Budilnik**\n\n"
        f"🕐 Vaqt: **{alarm['alarm_time']}** (Asia/Tashkent)\n"
        f"🔁 Takrorlash: **{_MODE_LABEL.get(alarm['repeat_mode'], alarm['repeat_mode'])}**\n"
        f"📞 Ring: **{alarm.get('ring_seconds', 20)}s**\n"
        f"Status: **{enabled}**{snooze}\n\n"
        f"📞 Qo'ng'iroq akkaunti: {caller}\n\n"
        f"{privacy}"
    )


@Client.on_callback_query(filters.regex("^alarm_menu$"))
async def alarm_menu_callback(client: Client, cq: CallbackQuery):
    if not await _alarm_feature_gate(cq.from_user.id):
        await cq.answer("⏳ Budilnik bo'limi vaqtincha yopiq.", show_alert=True)
        return
    await cq.message.edit_text(await _alarm_menu_text(cq.from_user.id), reply_markup=_alarm_menu_kb(await db.get_user_alarm(cq.from_user.id)))
    await cq.answer()


@Client.on_callback_query(filters.regex("^alarm_set_time$"))
async def alarm_set_time_callback(client: Client, cq: CallbackQuery):
    if not await _alarm_feature_gate(cq.from_user.id):
        await cq.answer("⏳ Budilnik bo'limi vaqtincha yopiq.", show_alert=True)
        return
    user_states[cq.from_user.id] = "alarm_time"
    await cq.message.edit_text(
        "⏰ Budilnik vaqtini kiriting (HH:MM, masalan `07:30`):",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor", callback_data="alarm_menu")]])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^alarm_cycle_mode$"))
async def alarm_cycle_mode_callback(client: Client, cq: CallbackQuery):
    if not await _alarm_feature_gate(cq.from_user.id):
        await cq.answer("⏳ Budilnik bo'limi vaqtincha yopiq.", show_alert=True)
        return
    uid = cq.from_user.id
    alarm = await db.get_user_alarm(uid)
    if not alarm:
        await cq.answer("Avval vaqt o'rnating.", show_alert=True)
        return
    new_mode = _MODE_NEXT.get(alarm["repeat_mode"], "daily")
    await db.upsert_user_alarm(uid, alarm["alarm_time"], new_mode)
    await cq.message.edit_text(await _alarm_menu_text(uid), reply_markup=_alarm_menu_kb(await db.get_user_alarm(uid)))
    await cq.answer(f"🔁 {_MODE_LABEL[new_mode]}", show_alert=True)


@Client.on_callback_query(filters.regex("^alarm_toggle$"))
async def alarm_toggle_callback(client: Client, cq: CallbackQuery):
    if not await _alarm_feature_gate(cq.from_user.id):
        await cq.answer("⏳ Budilnik bo'limi vaqtincha yopiq.", show_alert=True)
        return
    uid = cq.from_user.id
    alarm = await db.get_user_alarm(uid)
    if not alarm:
        await cq.answer("Avval vaqt o'rnating.", show_alert=True)
        return
    await db.set_alarm_enabled(uid, not alarm["is_enabled"])
    await cq.message.edit_text(await _alarm_menu_text(uid), reply_markup=_alarm_menu_kb(await db.get_user_alarm(uid)))
    await cq.answer()


_RING_PRESETS = [10, 15, 20, 30, 45, 60]


@Client.on_callback_query(filters.regex("^alarm_ring$"))
async def alarm_ring_callback(client: Client, cq: CallbackQuery):
    if not await _alarm_feature_gate(cq.from_user.id):
        await cq.answer("⏳ Budilnik bo'limi vaqtincha yopiq.", show_alert=True)
        return
    uid = cq.from_user.id
    alarm = await db.get_user_alarm(uid)
    if not alarm:
        await cq.answer("Avval vaqt o'rnating.", show_alert=True)
        return
    cap = await db.get_alarm_max_ring_seconds(60)
    cur = int(alarm.get("ring_seconds") or 20)
    nxt = next((p for p in _RING_PRESETS if p > cur), _RING_PRESETS[0])
    nxt = min(nxt, cap)
    await db.set_alarm_ring_seconds(uid, nxt)
    await cq.message.edit_text(await _alarm_menu_text(uid), reply_markup=_alarm_menu_kb(await db.get_user_alarm(uid)))
    await cq.answer(f"📞 Ring: {nxt}s", show_alert=True)


@Client.on_callback_query(filters.regex("^alarm_delete$"))
async def alarm_delete_callback(client: Client, cq: CallbackQuery):
    if not await _alarm_feature_gate(cq.from_user.id):
        await cq.answer("⏳ Budilnik bo'limi vaqtincha yopiq.", show_alert=True)
        return
    await db.delete_user_alarm(cq.from_user.id)
    await cq.message.edit_text(await _alarm_menu_text(cq.from_user.id), reply_markup=_alarm_menu_kb(None))
    await cq.answer("🗑 Budilnik o'chirildi.", show_alert=True)


@Client.on_callback_query(filters.regex("^alarm_dismiss$"))
async def alarm_dismiss_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    # Kill the ringing call within milliseconds — before anything else
    entry = _active_calls.get(uid)
    if entry is not None:
        entry["cancel_event"].set()
    await _hangup_active_call(uid)
    today = datetime.now(TZ).strftime("%Y-%m-%d")
    try:
        await db.set_alarm_dismiss(uid, today)
    except Exception as e:
        logger.warning(f"set_alarm_dismiss({uid}): {e}")
    await cq.answer("☀️ Xayrli tong! KunGroupingga omad!")
    try:
        await cq.message.edit_text("✅ Uyg'ondim — budilnik to'xtatildi!")
    except Exception:
        pass


@Client.on_callback_query(filters.regex("^alarm_snooze$"))
async def alarm_snooze_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    entry = _active_calls.get(uid)
    if entry is not None:
        entry["cancel_event"].set()
    await _hangup_active_call(uid)
    until = int(time.time()) + 300 + random.randint(10, 15)
    await db.set_alarm_snooze(uid, until)
    await cq.answer("💤 5 daqiqadan so'ng qayta qo'ng'iroq qilinadi!", show_alert=True)
    try:
        await cq.message.edit_text("💤 Budilnik 5 daqiqaga uzatildi. Yaxshi uxlang!")
    except Exception:
        pass


async def _alarm_feature_gate(uid: int) -> bool:
    """True if Budilnik feature is globally enabled OR user is admin/owner."""
    if is_admin(uid):
        return True
    try:
        return await db.is_alarm_feature_enabled()
    except Exception:
        return False


async def show_alarm(client: Client, message: Message):
    """Entry point from the reply keyboard '⏰ Budilnik' button."""
    if not await _alarm_feature_gate(message.from_user.id):
        await message.reply_text("⏳ Budilnik bo'limi hozircha texnik ishlar sababli vaqtincha yopiq.")
        return
    if not await is_alarm_ready():
        await message.reply_text("⏰ Budilnik vaqtincha unavailable.")
        return
    await message.reply_text(
        await _alarm_menu_text(message.from_user.id),
        reply_markup=_alarm_menu_kb(await db.get_user_alarm(message.from_user.id)),
    )


# ===================== Admin: alarm caller account =====================

async def _admin_alarm_text() -> str:
    global _last_alarm_error
    sess = await db.get_alarm_session_info()
    ready = await is_alarm_ready()
    err_line = ""
    if not ready and _last_alarm_error:
        err_line = f"\n⚠️ Xatolik: `{_last_alarm_error}`"
    if sess.get("user_id"):
        status = "✅ Ulangan va faol" if ready else "⚠️ Sessiya mavjud, lekin faol emas"
        who = f"`{sess['user_id']}`" + (f" (@{sess['username']})" if sess.get("username") else "")
    else:
        status = "❌ Ulanmagan"
        who = "—"
    maxring = await db.get_alarm_max_ring_seconds(60)
    return (
        "⏰ **Budilnik Akkaunti**\n\n"
        f"Status: **{status}**{err_line}\n"
        f"Telegram ID: {who}\n"
        f"Max ring vaqti: **{maxring}s**\n"
        "Session fayl: `data/sessions/alarm_bot.session`\n\n"
        "Bu akkaunt foydalanuvchilarga **real ovozli qo'ng'iroq** qiladi."
    )


def _admin_alarm_kb(ready: bool) -> InlineKeyboardMarkup:
    rows = []
    if ready:
        rows.append([InlineKeyboardButton("📞 Test qo'ng'iroq", callback_data="alarm_test")])
        rows.append([InlineKeyboardButton("🔌 Akkauntni uzish", callback_data="alarm_unlink")])
    else:
        rows.append([InlineKeyboardButton("📱 Akkaunt ulash", callback_data="alarm_link_phone")])
    rows.append([InlineKeyboardButton("⏱ Max ring vaqti", callback_data="alarm_maxring")])
    rows.append([InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")])
    return InlineKeyboardMarkup(rows)


@Client.on_callback_query(filters.regex("^alarm_admin$") & filters.private)
async def alarm_admin_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_alarm(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    global _ready_cache
    _ready_cache["ts"] = 0.0  # force live re-check when admin opens panel
    ready = await is_alarm_ready()
    await cq.message.edit_text(await _admin_alarm_text(), reply_markup=_admin_alarm_kb(ready))
    await cq.answer()


@Client.on_callback_query(filters.regex("^alarm_link_phone$"))
async def alarm_link_phone_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_alarm(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    user_states[cq.from_user.id] = "alarm_phone"
    await cq.message.edit_text(
        "📱 Budilnik akkauntining **telefon raqamini** yuboring (masalan `+998901234567`):",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor", callback_data="alarm_admin")]])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^alarm_unlink$"))
async def alarm_unlink_callback(client: Client, cq: CallbackQuery):
    global _alarm_client, _ready_cache
    if not await can_manage_alarm(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    if _alarm_client is not None:
        try:
            await _alarm_client.disconnect()
        except Exception:
            pass
        _alarm_client = None
    for suffix in (".session", ".session-journal"):
        try:
            os.remove(ALARM_SESSION_PATH + suffix)
        except OSError:
            pass
    await db.clear_alarm_session_info()
    _ready_cache = {"ok": False, "ts": 0.0}
    await cq.message.edit_text(await _admin_alarm_text(), reply_markup=_admin_alarm_kb(False))
    await cq.answer("🔌 Akkaunt uzildi.", show_alert=True)


@Client.on_callback_query(filters.regex("^alarm_maxring$"))
async def alarm_maxring_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_alarm(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    user_states[cq.from_user.id] = "alarm_maxring"
    cap = await db.get_alarm_max_ring_seconds(60)
    await cq.message.edit_text(
        f"⏱ **Max ring vaqti** (sekundlarda, 10–300, joriy: {cap}s)\n\nYangi qiymatni yuboring:",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor", callback_data="alarm_admin")]])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^alarm_test$"))
async def alarm_test_callback(client: Client, cq: CallbackQuery):
    if not await can_manage_alarm(cq.from_user.id):
        await cq.answer("❌ Ruxsat yo'q.", show_alert=True)
        return
    await cq.answer("📞 Test qo'ng'iroq yuborilmoqda...", show_alert=False)
    ok, err = await place_alarm_call(cq.from_user.id, ring_seconds=15)
    await asyncio.sleep(5.5)
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Uyg'ondim", callback_data="alarm_dismiss"),
        InlineKeyboardButton("💤 +5 daqiqa", callback_data="alarm_snooze"),
    ]])
    await _send_trilingual_voice(client, cq.from_user.id, "🧪 **Test budilnik ovozi** — budilnik akkauntidan!", kb)
    if ok:
        await cq.message.reply_text("✅ Test qo'ng'iroq yuborildi! 15 soniya chalindi.")
    else:
        await cq.message.reply_text(
            f"❌ Test qo'ng'iroq muvaffaqiyatsiz: `{err}`\n\n"
            "Agar `peer`/`no_access_hash` — avval budilnik akkauntiga o'zingizdan bitta xabar yozing, "
            "keyin qayta urinib ko'ring."
        )


# ===================== Phone / code / 2FA / alarm-time input =====================

@Client.on_message(filters.private & filters.text, group=-5)
async def alarm_input_handler(client: Client, message: Message):
    uid = message.from_user.id
    text = (message.text or "").strip()
    if text.startswith("/"):
        raise ContinuePropagation
    state = user_states.get(uid, "")
    if not isinstance(state, str):
        raise ContinuePropagation

    # ---------- Admin: alarm account linking ----------
    if state == "alarm_phone":
        if not await can_manage_alarm(uid):
            user_states.pop(uid, None)
            raise ContinuePropagation
        phone = text.replace(" ", "")
        alarm_client = await _get_alarm_client()
        if alarm_client is None:
            await message.reply_text("❌ Alarm client yaratilmadi. Qayta urinib ko'ring.")
            return
        try:
            sent = await alarm_client.send_code(phone)
            _pending_login[uid] = {"phone": phone, "phone_code_hash": sent.phone_code_hash}
            user_states[uid] = "alarm_code"
            await message.reply_text(f"📩 Telegram `{phone}` raqamiga kod yuborildi. Kodni kiriting:")
        except PhoneNumberInvalid:
            await message.reply_text("❌ Noto'g'ri telefon raqami.")
        except FloodWait as e:
            await message.reply_text(f"⏳ FloodWait: {e.value} soniya kuting.")
        except Exception as e:
            await message.reply_text(f"❌ Xatolik: {type(e).__name__}: {e}")
        return

    if state == "alarm_code":
        if not await can_manage_alarm(uid):
            user_states.pop(uid, None)
            raise ContinuePropagation
        pend = _pending_login.get(uid)
        if not pend:
            user_states.pop(uid, None)
            await message.reply_text("❌ Sessiya eskirgan, qayta boshlang.")
            return
        alarm_client = await _get_alarm_client()
        try:
            await alarm_client.sign_in(pend["phone"], pend["phone_code_hash"], phone_code=text)
        except SessionPasswordNeeded:
            user_states[uid] = "alarm_2fa"
            await message.reply_text("🔐 2FA parolingizni yuboring:")
            return
        except (PhoneCodeInvalid, PhoneCodeExpired):
            await message.reply_text("❌ Kod noto'g'ri yoki muddati o'tgan. Qayta boshlang.")
            user_states.pop(uid, None)
            _pending_login.pop(uid, None)
            return
        except Exception as e:
            await message.reply_text(f"❌ Xatolik: {type(e).__name__}: {e}")
            user_states.pop(uid, None)
            _pending_login.pop(uid, None)
            return
        await _finish_alarm_login(client, message, alarm_client, uid)
        return

    if state == "alarm_maxring":
        if not await can_manage_alarm(uid):
            user_states.pop(uid, None)
            raise ContinuePropagation
        user_states.pop(uid, None)
        if text.isdigit() and 10 <= int(text) <= 300:
            await db.set_alarm_max_ring_seconds(int(text))
            await message.reply_text(f"✅ Max ring vaqti: **{int(text)}s**")
        else:
            await message.reply_text("❌ 10–300 orasida son yuboring (sekund):")
            user_states[uid] = "alarm_maxring"
        return

    if state == "alarm_2fa":
        if not await can_manage_alarm(uid):
            user_states.pop(uid, None)
            raise ContinuePropagation
        pend = _pending_login.get(uid)
        alarm_client = await _get_alarm_client()
        try:
            await alarm_client.check_password(text)
        except PasswordHashInvalid:
            await message.reply_text("❌ Parol noto'g'ri. Qayta yuboring:")
            return
        except Exception as e:
            await message.reply_text(f"❌ Xatolik: {type(e).__name__}: {e}")
            user_states.pop(uid, None)
            _pending_login.pop(uid, None)
            return
        await _finish_alarm_login(client, message, alarm_client, uid)
        return

    # ---------- User: alarm time ----------
    if state == "alarm_time":
        if not await _alarm_feature_gate(uid):
            user_states.pop(uid, None)
            await message.reply_text("⏳ Budilnik bo'limi hozircha texnik ishlar sababli vaqtincha yopiq.")
            return
        user_states.pop(uid, None)
        import re as _re
        if not _re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", text):
            await message.reply_text("❌ Format: `HH:MM` (masalan `07:00`). Qayta kiriting:")
            user_states[uid] = "alarm_time"
            return
        hh, mm = text.split(":")
        alarm_time = f"{int(hh):02d}:{mm}"
        existing = await db.get_user_alarm(uid)
        mode = existing["repeat_mode"] if existing else "daily"
        await db.upsert_user_alarm(uid, alarm_time, mode)
        alarm = await db.get_user_alarm(uid)
        await message.reply_text(
            await _alarm_menu_text(uid),
            reply_markup=_alarm_menu_kb(alarm)
        )
        # Send privacy reminder with direct button to alarm_bot
        privacy_kb = await _privacy_reminder_kb()
        await message.reply_text(
            await _privacy_reminder_text(),
            reply_markup=privacy_kb,
        )
        return

    raise ContinuePropagation


async def _finish_alarm_login(bot_client: Client, message: Message, alarm_client: Client, admin_uid: int):
    try:
        me = await alarm_client.get_me()
        uname = getattr(me, "username", None) or ""
        await db.set_alarm_session_info(me.id, uname)
        # Keep the SAME connected client; invalidate readiness cache so the
        # admin panel flips to ✅ Faol immediately.
        try:
            if not alarm_client.is_connected:
                await alarm_client.connect()
        except Exception:
            pass
        _ready_cache = {"ok": True, "ts": time.time()}
        user_states.pop(admin_uid, None)
        _pending_login.pop(admin_uid, None)
        await message.reply_text(
            f"✅ **Budilnik akkaunti ulandi!**\n\n"
            f"👤 @{uname or me.id}\n"
            "Endi foydalanuvchilar menyusida `⏰ Budilnik` tugmasi paydo bo'ladi."
        )
        try:
            from utils.log_group import send_admin_log
            await send_admin_log(
                bot_client, "system",
                f"⏰ Admin `{admin_uid}` budilnik akkauntini uladi: {me.id}"
            )
        except Exception:
            pass
    except Exception as e:
        await message.reply_text(f"❌ Yakuniy xatolik: {type(e).__name__}: {e}")
        user_states.pop(admin_uid, None)
        _pending_login.pop(admin_uid, None)

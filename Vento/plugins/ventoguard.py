"""VentoGuard Security Module.

Self-contained security system with SQLite storage for:
- Account security audit (2FA, @SpamBot, Premium, 7-day notice)
- Login alert monitoring (777000 + GetAuthorizations)
- Anti-flood guard for outgoing messages
- .apk virus shield with archive chat system
"""
import asyncio
import aiosqlite
import html
import logging
import os
import time
from datetime import datetime
from typing import Optional, Dict, List, Tuple
from pyrogram import Client, filters
from pyrogram.enums import ParseMode
from pyrogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery, ChatPermissions
from pyrogram.errors import (
    HashInvalid,
    FloodWait,
    ChatWriteForbidden,
    UserBannedInChannel,
)
from pyrogram.raw import functions
from pyrogram.raw.types import account as account_types
from pyrogram import ContinuePropagation

logger = logging.getLogger(__name__)

# Database path — Railway /data volume when mounted, else local Vento/data/
if os.path.isdir("/data"):
    DB_PATH = "/data/ventoguard.db"
else:
    DB_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "ventoguard.db")
os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)

# VirusTotal scan results keyed by sha256 prefix (for vt_flagged:/vt_summary: callbacks)
_vt_scan_cache: Dict[str, dict] = {}

# VentoScan results keyed by sha256 prefix (for vs_flagged:/vs_summary: callbacks)
_vs_scan_cache: Dict[str, dict] = {}

# Dangerous file extensions
DANGEROUS_EXTENSIONS = {
    ".apk", ".exe", ".bat", ".scr", ".msi", ".dll", ".com", ".pif",
    ".cmd", ".ps1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh",
    ".hta", ".lnk", ".reg", ".jar", ".cpl", ".inf", ".iso", ".img",
}
DANGEROUS_MIME_TYPES = {
    "application/vnd.android.package-archive",
    "application/x-msdownload",
    "application/x-msdos-program",
    "application/x-bat",
    "application/x-sh",
}

# Anti-flood settings
FLOOD_WINDOW_SECONDS = 30
FLOOD_THRESHOLD = 5
FLOOD_MESSAGE_CACHE: Dict[int, List[Tuple[str, float]]] = {}

# Session alert tracking
PENDING_LOGIN_ALERTS: Dict[int, Dict] = {}

# 777000 message tracking
SEEN_777000_MESSAGES: Dict[int, set] = {}


async def _init_db():
    """Initialize SQLite database with WAL mode."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute("PRAGMA foreign_keys=ON")
        
        # Guard archive chat settings
        await db.execute("""
            CREATE TABLE IF NOT EXISTS guard_settings (
                key TEXT PRIMARY KEY,
                value TEXT
            )
        """)
        
        # User security stats
        await db.execute("""
            CREATE TABLE IF NOT EXISTS user_security_stats (
                user_id INTEGER PRIMARY KEY,
                caught_count INTEGER DEFAULT 0,
                deleted_count INTEGER DEFAULT 0,
                confirmed_virus_count INTEGER DEFAULT 0,
                restored_count INTEGER DEFAULT 0,
                last_audit_time INTEGER DEFAULT 0,
                last_updated INTEGER DEFAULT 0
            )
        """)
        
        # Archived dangerous files
        await db.execute("""
            CREATE TABLE IF NOT EXISTS archived_files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guard_id INTEGER UNIQUE,
                user_id INTEGER NOT NULL,
                archive_chat_id INTEGER NOT NULL,
                archive_message_id INTEGER NOT NULL,
                original_chat_id INTEGER,
                original_message_id INTEGER,
                file_name TEXT,
                file_size INTEGER,
                file_extension TEXT,
                mime_type TEXT,
                sender_name TEXT,
                sender_username TEXT,
                sender_id INTEGER,
                archived_at INTEGER DEFAULT 0,
                restored INTEGER DEFAULT 0,
                confirmed_virus INTEGER DEFAULT 0
            )
        """)
        
        # Add guard_id column if not exists (for existing databases)
        try:
            await db.execute("ALTER TABLE archived_files ADD COLUMN guard_id INTEGER UNIQUE")
        except Exception:
            pass
        
        # Login alerts
        await db.execute("""
            CREATE TABLE IF NOT EXISTS login_alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                auth_hash TEXT,
                device_model TEXT,
                platform TEXT,
                ip TEXT,
                country TEXT,
                alert_time INTEGER DEFAULT 0,
                acknowledged INTEGER DEFAULT 0,
                revoked INTEGER DEFAULT 0
            )
        """)
        
        # Flood warnings
        await db.execute("""
            CREATE TABLE IF NOT EXISTS flood_warnings (
                user_id INTEGER PRIMARY KEY,
                last_warning_time INTEGER DEFAULT 0,
                warning_count INTEGER DEFAULT 0
            )
        """)
        
        await db.commit()


async def get_guard_archive_chat_id() -> Optional[int]:
    """Get the guard archive chat ID."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT value FROM guard_settings WHERE key = 'archive_chat_id'"
        ) as cursor:
            row = await cursor.fetchone()
            if row:
                try:
                    return int(row[0])
                except ValueError:
                    return None
    return None


async def set_guard_archive_chat_id(chat_id: int) -> None:
    """Set the guard archive chat ID."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO guard_settings (key, value) VALUES ('archive_chat_id', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = ?",
            (str(chat_id), str(chat_id))
        )
        await db.commit()


async def get_user_security_stats(user_id: int) -> Dict:
    """Get user security statistics."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT caught_count, deleted_count, confirmed_virus_count, restored_count, last_audit_time "
            "FROM user_security_stats WHERE user_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if row:
                return {
                    "caught_count": row[0] or 0,
                    "deleted_count": row[1] or 0,
                    "confirmed_virus_count": row[2] or 0,
                    "restored_count": row[3] or 0,
                    "last_audit_time": row[4] or 0,
                }
    return {
        "caught_count": 0,
        "deleted_count": 0,
        "confirmed_virus_count": 0,
        "restored_count": 0,
        "last_audit_time": 0,
    }


async def increment_user_stat(user_id: int, stat: str) -> None:
    """Increment a user security statistic."""
    valid_stats = ["caught_count", "deleted_count", "confirmed_virus_count", "restored_count"]
    if stat not in valid_stats:
        return
    
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(f"""
            INSERT INTO user_security_stats (user_id, {stat}, last_updated)
            VALUES (?, 1, ?)
            ON CONFLICT(user_id) DO UPDATE SET {stat} = {stat} + 1, last_updated = ?
        """, (user_id, int(time.time()), int(time.time())))
        await db.commit()


async def update_last_audit_time(user_id: int) -> None:
    """Update the last audit time for a user."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT INTO user_security_stats (user_id, last_audit_time, last_updated)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET last_audit_time = ?, last_updated = ?
        """, (user_id, int(time.time()), int(time.time()), int(time.time()), int(time.time())))
        await db.commit()


async def get_global_stats() -> Dict:
    """Get global security statistics."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("""
            SELECT 
                SUM(caught_count) as total_caught,
                SUM(deleted_count) as total_deleted,
                SUM(confirmed_virus_count) as total_confirmed,
                SUM(restored_count) as total_restored,
                COUNT(*) as total_users
            FROM user_security_stats
        """) as cursor:
            row = await cursor.fetchone()
            if row:
                return {
                    "total_caught": row[0] or 0,
                    "total_deleted": row[1] or 0,
                    "total_confirmed": row[2] or 0,
                    "total_restored": row[3] or 0,
                    "total_users": row[4] or 0,
                }
    return {
        "total_caught": 0,
        "total_deleted": 0,
        "total_confirmed": 0,
        "total_restored": 0,
        "total_users": 0,
    }


async def run_security_audit(user_client: Client, user_id: int) -> Tuple[str, Optional[InlineKeyboardMarkup]]:
    """
    Run security audit on user's connected userbot client.
    Returns formatted audit report and optional keyboard with deep link buttons.
    """
    report_lines = ["🛡 **VentoGuard Xavfsizlik Tekshiruvi**\n"]
    
    # 7-day fresh session notice
    report_lines.append(
        "⚠️ **7 Kunlik Xavfsizlik Eslatmasi:**\n"
        "Telegram yangi ulangan sessiyalarni 7 kunlik (1 hafta) xavfsizlik kuzatuvi ostida saqlaydi. "
        "Bu vaqt ichida eski sessiyalarni API orqali tugatish vaqtinchalik cheklangan bo'lishi mumkin. "
        "Biroq, real-time login ogohlantirishlari va `.apk` virus himoyasi darhol 100% faol!\n"
    )
    
    buttons = []
    
    try:
        # 2FA Check
        try:
            password_result = await user_client.invoke(functions.account.GetPassword())
            has_2fa = getattr(password_result, "has_password", False)
            if has_2fa:
                report_lines.append("✅ **2FA:** O'rnatilgan")
            else:
                report_lines.append("❌ **2FA:** O'rnatilmagan — zudlik bilan ikki bosqichli parol qo'ying!")
                # Add 2FA deep link button
                buttons.append([InlineKeyboardButton("🔐 2FA Parol O'rnatish", url="tg://settings/privacy")])
                buttons.append([InlineKeyboardButton("🔄 Qayta tekshirish", callback_data="vg_run_audit")])
        except Exception as e:
            logger.warning(f"2FA check failed for {user_id}: {e}")
            report_lines.append("⚠️ **2FA:** Tekshirib bo'lmadi")
        
        # Telegram Premium Check
        try:
            me = await user_client.get_me()
            is_premium = getattr(me, "is_premium", False)
            if is_premium:
                report_lines.append("✅ **Telegram Premium:** Faol")
            else:
                report_lines.append("ℹ️ **Telegram Premium:** Faol emas")
        except Exception as e:
            logger.warning(f"Premium check failed for {user_id}: {e}")
            report_lines.append("⚠️ **Telegram Premium:** Tekshirib bo'lmadi")
        
        # @SpamBot Check
        try:
            spambot = await user_client.get_chat("SpamBot")
            spam_msg = await user_client.send_message("SpamBot", "/start")
            await asyncio.sleep(2)
            
            async for msg in user_client.get_chat_history("SpamBot", limit=5):
                if msg.from_user and msg.from_user.id == spambot.id:
                    text = msg.text or ""
                    if "Good news" in text or "no limits" in text.lower():
                        report_lines.append("✅ **@SpamBot:** Spam cheklovi yo'q")
                    elif "limited" in text.lower() or "restricted" in text.lower():
                        # Try to extract expiry date
                        expiry_text = ""
                        for line in text.split('\n'):
                            if "until" in line.lower() or "date" in line.lower():
                                expiry_text = line.strip()
                                break
                        report_lines.append(f"❌ **@SpamBot:** Spam cheklovi bor! {expiry_text}")
                    else:
                        report_lines.append("⚠️ **@SpamBot:** Holat noaniq")
                    break
        except Exception as e:
            logger.warning(f"@SpamBot check failed for {user_id}: {e}")
            report_lines.append("⚠️ **@SpamBot:** Tekshirib bo'lmadi")
        
    except Exception as e:
        logger.error(f"Security audit failed for {user_id}: {e}")
        report_lines.append("❌ Xatolik yuz berdi")
    
    await update_last_audit_time(user_id)
    
    # Add back button if no other buttons
    if not buttons:
        buttons.append([InlineKeyboardButton("🔙 Orqaga", callback_data="vg_dashboard")])
    else:
        buttons.append([InlineKeyboardButton("🔙 Orqaga", callback_data="vg_dashboard")])
    
    return "\n".join(report_lines), InlineKeyboardMarkup(buttons) if buttons else None


async def handle_777000_message(user_client: Client, user_id: int, message: Message) -> None:
    """
    Handle incoming message from 777000 (Telegram login alerts).
    Fetch authorizations and send alert via main bot.
    """
    if user_id in SEEN_777000_MESSAGES:
        if message.id in SEEN_777000_MESSAGES[user_id]:
            return
        SEEN_777000_MESSAGES[user_id].add(message.id)
    else:
        SEEN_777000_MESSAGES[user_id] = {message.id}
    
    try:
        # Get authorizations
        auths = await user_client.invoke(functions.account.GetAuthorizations())
        if not auths.authorizations:
            return
        
        # Get newest authorization
        newest_auth = max(auths.authorizations, key=lambda a: getattr(a, "date_active", 0), default=None)
        if not newest_auth:
            return
        
        auth_hash = getattr(newest_auth, "hash", "")
        device_model = getattr(newest_auth, "device_model", "Noma'lum")
        platform = getattr(newest_auth, "platform", "Noma'lum")
        ip = getattr(newest_auth, "ip", "Noma'lum")
        country = getattr(newest_auth, "country", "Noma'lum")
        
        # Store in database
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("""
                INSERT INTO login_alerts 
                (user_id, auth_hash, device_model, platform, ip, country, alert_time, acknowledged, revoked)
                VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0)
            """, (user_id, str(auth_hash), device_model, platform, ip, country, int(time.time())))
            await db.commit()
        
        # Store in memory for callback handling
        PENDING_LOGIN_ALERTS[user_id] = {
            "auth_hash": auth_hash,
            "device_model": device_model,
            "platform": platform,
            "ip": ip,
            "country": country,
        }
        
        # Send alert via main bot (will be called from session_manager)
        # This is a placeholder - actual bot message sending will be handled in session_manager
        logger.info(f"Login alert for {user_id}: {device_model} ({platform}) from {ip}, {country}")
        
    except Exception as e:
        logger.error(f"777000 message handling failed for {user_id}: {e}")


async def revoke_session(user_client: Client, user_id: int, auth_hash: str) -> str:
    """
    Revoke a session using ResetAuthorization.
    Returns result message.
    """
    try:
        await user_client.invoke(functions.account.ResetAuthorization(hash=int(auth_hash)))
        
        # Mark as revoked in database
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("""
                UPDATE login_alerts SET revoked = 1 
                WHERE user_id = ? AND auth_hash = ?
            """, (user_id, str(auth_hash)))
            await db.commit()
        
        return "✅ Sessiya muvaffaqiyatli chiqarib yuborildi!"
        
    except HashInvalid:
        return "Allaqachon Telegramdan chiqarib yuborilgan!"
    
    except Exception as e:
        error_str = str(e).upper()
        if "FRESH_RESET" in error_str or "RESET_AUTHORISATION_FORBIDDEN" in error_str:
            return (
                "⚠️ Telegram yangi sessiya xavfsizlik qulfi (7 kunlik) tufayli "
                "masofadan sessiyani tugatish vaqtinchalik cheklangan.\n\n"
                "🔧 **Yechim:** Telegram ilovasida **Sozlamalar → Qurilmalar** bo'limiga o'ting "
                "va shu qurilmani shu yerda chiqarib yuboring."
            )
        logger.error(f"Session revocation failed for {user_id}: {e}")
        return f"❌ Xatolik: {str(e)}"


async def check_flood_risk(user_id: int, message_text: str) -> bool:
    """
    Check if outgoing message risks triggering spam limits.
    Returns True if flood risk detected.
    """
    now = time.time()
    
    if user_id not in FLOOD_MESSAGE_CACHE:
        FLOOD_MESSAGE_CACHE[user_id] = []
    
    # Clean old messages
    FLOOD_MESSAGE_CACHE[user_id] = [
        (text, ts) for text, ts in FLOOD_MESSAGE_CACHE[user_id]
        if now - ts < FLOOD_WINDOW_SECONDS
    ]
    
    # Add current message
    FLOOD_MESSAGE_CACHE[user_id].append((message_text, now))
    
    # Check for identical messages
    recent_messages = FLOOD_MESSAGE_CACHE[user_id]
    identical_count = sum(1 for text, _ in recent_messages if text == message_text)
    
    if identical_count >= FLOOD_THRESHOLD:
        # Check last warning time
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                "SELECT last_warning_time, warning_count FROM flood_warnings WHERE user_id = ?",
                (user_id,)
            ) as cursor:
                row = await cursor.fetchone()
                if row:
                    last_warning = row[0] or 0
                    warning_count = row[1] or 0
                    if now - last_warning < 60:  # Don't spam warnings
                        return True
                else:
                    warning_count = 0
        
        # Update warning stats
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("""
                INSERT INTO flood_warnings (user_id, last_warning_time, warning_count)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET last_warning_time = ?, warning_count = warning_count + 1
            """, (user_id, int(now), warning_count + 1, int(now)))
            await db.commit()
        
        return True
    
    return False


async def _ensure_userbot_in_archive(user_client: Client, bot_client: Client, archive_chat_id: int) -> bool:
    """Ensure the protected userbot can access the archive group.

    If the userbot is not a member / lacks peer access_hash, generate a
    single-use invite link via bot_client and join silently, then retry.
    """
    try:
        await user_client.get_chat(archive_chat_id)
        return True
    except Exception as e:
        logger.info(f"Userbot cannot access archive {archive_chat_id} yet ({e}) — trying invite join")
    try:
        link = await bot_client.create_chat_invite_link(archive_chat_id, member_limit=1)
        invite = getattr(link, "invite_link", None) or str(link)
        await user_client.join_chat(invite)
        await user_client.get_chat(archive_chat_id)
        logger.info(f"Userbot joined archive group {archive_chat_id} via invite")
        return True
    except Exception as e:
        logger.warning(f"Invite join to archive {archive_chat_id} failed: {e}")
        return False


# ===================== VentoScan helpers =====================

async def _vs_restrict_sender(user_client: Client, chat_id: int, user_id: int, seconds: int = 60) -> bool:
    """Temporarily mute a sender (60s quarantine). Graceful on admins/private/no-perms."""
    try:
        perms = ChatPermissions(
            can_send_messages=False,
            can_send_media_messages=False,
            can_send_polls=False,
            can_send_other_messages=False,
            can_add_web_page_previews=False,
            can_change_info=False,
            can_invite_users=False,
            can_pin_messages=False,
        )
        await user_client.restrict_chat_member(
            chat_id, user_id, permissions=perms,
            until_date=int(time.time()) + seconds,
        )
        return True
    except Exception as e:
        logger.info(f"[VentoScan] restrict skipped (admin/private/no-perms): {e}")
        return False


async def _vs_unrestrict_sender(user_client: Client, chat_id: int, user_id: int) -> bool:
    """Lift the temporary quarantine mute."""
    try:
        perms = ChatPermissions(
            can_send_messages=True,
            can_send_media_messages=True,
            can_send_polls=True,
            can_send_other_messages=True,
            can_add_web_page_previews=True,
            can_change_info=False,
            can_invite_users=True,
            can_pin_messages=False,
        )
        await user_client.restrict_chat_member(
            chat_id, user_id, permissions=perms, until_date=0,
        )
        return True
    except Exception as e:
        logger.info(f"[VentoScan] unrestrict skipped: {e}")
        return False


def _vs_verdict_badge(verdict: str) -> str:
    return {
        "malicious": "🔴 XAVFLI",
        "suspicious": "🟡 SHUBHALI",
        "clean": "🟢 XAVFSIZ",
    }.get(verdict, "⚪️ NOMALUM")


def _vs_summary_text(res: dict) -> str:
    badge = _vs_verdict_badge(res.get("verdict", ""))
    mal = res.get("malicious", 0)
    sus = res.get("suspicious", 0)
    total = res.get("total_engines", 0)
    lines = [
        "🛡 <b>VentoScan Tahlil Natijasi</b>\n",
        f"<b>Verdikt:</b> {badge}\n",
        f"<b>Deteksiya:</b> {mal + sus} / {total} antivirus xavf aniqladi\n",
    ]
    label = res.get("threat_label")
    if label:
        lines.append(f"<b>Tahdid turi:</b> {html.escape(str(label))}\n")
    _fname = html.escape(str(res.get("file_name") or "Noma'lum"))
    lines.append(
        f"\n📁 <b>Fayl:</b> <code>{_fname}</code>\n"
        f"📏 <b>Hajmi:</b> {res.get('file_size', 0)} bayt\n"
        f"🔑 <b>SHA-256:</b> <code>{res.get('sha256', '')}</code>"
    )
    if res.get("from_cache"):
        lines.append("\n\n<i>📦 Natija keshdan olindi.</i>")
    return "".join(lines)


def _vs_summary_keyboard(res: dict) -> InlineKeyboardMarkup:
    rows = []
    n = res.get("flagged_count", 0)
    if n > 0:
        prefix = (res.get("sha256") or "")[:12]
        rows.append([InlineKeyboardButton(
            f"📋 Xavf aniqlaganlar ({n})", callback_data=f"vs_flagged:{prefix}"
        )])
    rows.append([InlineKeyboardButton("⬅️ Orqaga", callback_data="vg_quarantine")])
    return InlineKeyboardMarkup(rows)


async def handle_dangerous_file(
    user_client: Client,
    bot_client: Client,
    user_id: int,
    message: Message,
    file_name: str,
    file_size: int,
    mime_type: Optional[str]
) -> None:
    """
    Handle dangerous file (.apk, .exe, etc.).
    Archives it, deletes from chat, sends receipt to Saved Messages, sends alert to user.
    """
    archive_chat_id = await get_guard_archive_chat_id()
    # Fallback to Saved Messages so archiving always works server-side
    archive_target = archive_chat_id or "me"
    if not archive_chat_id:
        logger.info(f"No archive chat set — archiving to Saved Messages for user {user_id}")
    
    try:
        # Ensure the userbot can actually reach the configured archive group
        # (join via single-use invite link if it is not a member yet)
        if archive_chat_id:
            await _ensure_userbot_in_archive(user_client, bot_client, archive_chat_id)

        # Archive via server-side forward_messages (<1s, zero media download/upload)
        archive_msg_id = None
        try:
            fwd = await user_client.forward_messages(
                archive_target,
                message.chat.id,
                message.id
            )
            if isinstance(fwd, list):
                archive_msg_id = fwd[0].id if fwd else None
            elif fwd is not None:
                archive_msg_id = fwd.id
        except Exception as e:
            logger.warning(f"Archive forward failed for {user_id}: {e}")

        # Get sender info (from_user, or sender_chat for anonymous admins)
        sender_name = "Noma'lum"
        sender_username = None
        sender_id = None
        _fu = message.from_user
        if _fu:
            _fn = (_fu.first_name or "").strip()
            _ln = (_fu.last_name or "").strip()
            sender_name = f"{_fn} {_ln}".strip() or "Noma'lum"
            sender_username = _fu.username
            sender_id = _fu.id
        elif getattr(message, "sender_chat", None):
            sender_name = getattr(message.sender_chat, "title", None) or "Noma'lum"
            sender_id = getattr(message.sender_chat, "id", None)

        # Get chat info
        chat_title = getattr(message.chat, "title", getattr(message.chat, "first_name", "Private DM"))
        chat_id = message.chat.id

        # File extension
        file_ext = os.path.splitext(file_name)[1].lower()

        # Human-readable file size
        if file_size >= 1024 * 1024:
            size_str = f"{file_size / (1024 * 1024):.2f} MB"
        else:
            size_str = f"{file_size / 1024:.2f} KB"

        # If archiving failed, still notify + count stats (file already deleted)
        if archive_msg_id is None:
            try:
                await user_client.delete_messages(message.chat.id, message.id, revoke=True)
            except Exception:
                try:
                    await message.delete()
                except (ChatWriteForbidden, UserBannedInChannel) as e:
                    logger.warning(f"Cannot delete dangerous file for {user_id}: {e}")
                    try:
                        await bot_client.send_message(
                            user_id,
                            "⚠️ Xavfli fayl topildi, lekin uni o'chirib bo'lmadi. Iltimos, uni o'zingiz o'chirib tashlang."
                        )
                    except Exception:
                        pass
            await increment_user_stat(user_id, "caught_count")
            await increment_user_stat(user_id, "deleted_count")
            _sdisp = html.escape(sender_name or "Noma'lum")
            _slink = f'<a href="tg://user?id={sender_id}">{_sdisp}</a>' if sender_id else _sdisp
            _uname = f" (@{html.escape(sender_username)})" if sender_username else ""
            _sid = f" | <code>{sender_id}</code>" if sender_id else ""
            try:
                await bot_client.send_message(
                    user_id,
                    "🚨 <b>Xavfli fayl o'chirildi!</b>\n\n"
                    f"👤 <b>Kimdan:</b> {_slink}{_uname}{_sid}\n"
                    f"📁 <b>Fayl:</b> <code>{html.escape(file_name)}</code>\n"
                    f"📏 <b>Hajmi:</b> {size_str}\n\n"
                    "⚠️ Fayl xavfli formatda edi va o'chirildi (arxiv nusxasi saqlanmadi).",
                    parse_mode="HTML"
                )
            except Exception as e:
                logger.warning(f"Failed to send no-archive alert to {user_id}: {e}")
            return

        # Generate unique guard_id (starting from 1000)
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute("SELECT MAX(guard_id) FROM archived_files") as cursor:
                row = await cursor.fetchone()
                max_guard_id = row[0] if row and row[0] else 999
                guard_id = max_guard_id + 1

            await db.execute("""
                INSERT INTO archived_files
                (guard_id, user_id, archive_chat_id, archive_message_id, original_chat_id, original_message_id,
                 file_name, file_size, file_extension, mime_type, sender_name, sender_username,
                 sender_id, archived_at, restored, confirmed_virus)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0)
            """, (
                guard_id, user_id, archive_target, archive_msg_id, chat_id, message.id,
                file_name, file_size, file_ext, mime_type, sender_name, sender_username,
                sender_id, int(time.time())
            ))
            await db.commit()

        # Increment stats
        await increment_user_stat(user_id, "caught_count")
        await increment_user_stat(user_id, "deleted_count")

        # ---- VentoScan auto-scan setting (per-chat, default OFF) ----
        auto_scan = False
        try:
            from services.ventoscan_service import is_auto_scan_enabled
            auto_scan = await is_auto_scan_enabled(chat_id) or await is_auto_scan_enabled(user_id)
        except Exception as e:
            logger.warning(f"[VentoScan] auto-scan check failed: {e}")

        if not auto_scan:
            # ===== Case A: manual scan on demand =====
            # Delete from original chat for BOTH sides (revoke)
            try:
                await user_client.delete_messages(message.chat.id, message.id, revoke=True)
            except Exception:
                try:
                    await message.delete()
                except (ChatWriteForbidden, UserBannedInChannel) as e:
                    logger.warning(f"Cannot delete dangerous file for {user_id}: {e}")
                    try:
                        await bot_client.send_message(
                            user_id,
                            "⚠️ Xavfli fayl topildi, lekin uni o'chirib bo'lmadi. Iltimos, uni o'zingiz o'chirib tashlang."
                        )
                    except Exception:
                        pass

            # Send detailed receipt to Saved Messages
            timestamp = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
            unknown_label = "Noma'lum"
            sender_part = f" (@{sender_username})" if sender_username else ""
            receipt_text = f"""🛡 **VentoGuard Xavfsizlik Hisobot**

🆔 **Karantin ID:** #VG_{guard_id}
📅 **Vaqt:** {timestamp}
💬 **Chat:** {chat_title} (ID: {chat_id})
👤 **Yuboruvchi:** {sender_name}{sender_part} (ID: {sender_id})
📁 **Fayl nomi:** {file_name}
📏 **Hajmi:** {size_str}
🔧 **Format:** {file_ext} ({mime_type or unknown_label})

⚠️ Bu fayl xavfli deb belgilandi va arxivlandi.
Agar faylni tiklamoqchi bo'lsangiz, bot orqali murojaat qiling."""

            try:
                await user_client.send_message("me", receipt_text)
            except Exception as e:
                logger.warning(f"Failed to send receipt to Saved Messages for {user_id}: {e}")

            # Alert with VentoScan manual-scan button
            _sdisp = html.escape(sender_name or "Noma'lum")
            _slink = f'<a href="tg://user?id={sender_id}">{_sdisp}</a>' if sender_id else _sdisp
            _uname = f" (@{html.escape(sender_username)})" if sender_username else ""
            _sid = f" | <code>{sender_id}</code>" if sender_id else ""
            alert_text = (
                "🚨 <b>Xavfli fayl topildi!</b>\n\n"
                f"🆔 <b>Karantin ID:</b> #VG_{guard_id}\n"
                f"👤 <b>Kimdan:</b> {_slink}{_uname}{_sid}\n"
                f"📁 <b>Fayl:</b> <code>{html.escape(file_name)}</code>\n"
                f"📏 <b>Hajmi:</b> {size_str}\n\n"
                f"Bu fayl xavfli formatda ({html.escape(file_ext)}) va avtomatik o'chirildi.\n"
                "Arxivlangan nusxasi saqlanmoqda."
            )

            _vs_chat = str(archive_target)
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("🛡 VentoScan bilan tekshirish",
                                      callback_data=f"vs_scan:{_vs_chat}:{archive_msg_id}")],
                [InlineKeyboardButton("🙏 Rahmat (virus deb tasdiqlash)", callback_data=f"vg_confirm_virus_{guard_id}")],
                [InlineKeyboardButton("📦 Bu virus emas (tiklash)", callback_data=f"vg_restore_file_{guard_id}")],
            ])

            try:
                await bot_client.send_message(user_id, alert_text, reply_markup=kb, parse_mode="HTML")
            except Exception as e:
                logger.warning(f"Failed to send alert to {user_id}: {e}")
            return

        # ===== Case B: automatic VentoScan =====
        # 1) Restrict/mute sender for 60 seconds (graceful on admins/private/no-perms)
        if sender_id:
            await _vs_restrict_sender(user_client, chat_id, sender_id, seconds=60)

        # 2) Status message
        status_msg = None
        try:
            status_msg = await bot_client.send_message(
                user_id,
                "⏳ <b>VentoScan</b> xavfsizlik tekshiruvi sababli 60 soniyaga karantinga olindi. "
                "Tahlil tugaguncha kuting...",
                parse_mode="HTML",
            )
        except Exception as e:
            logger.warning(f"[VentoScan] status message failed for {user_id}: {e}")

        # 3) Zero-disk scan of the archived copy
        res = None
        try:
            arch_msg = await user_client.get_messages(archive_target, archive_msg_id)
            if arch_msg:
                data = await user_client.download_media(arch_msg, in_memory=True)
                if data:
                    from services.ventoscan_service import scan_bytes
                    res = await scan_bytes(data, file_name=file_name or "", file_size=file_size)
        except Exception as e:
            logger.error(f"[VentoScan] auto scan failed for {user_id}: {e}")

        flagged = bool(res and (res.get("malicious", 0) > 0 or res.get("suspicious", 0) > 0))

        if flagged:
            # 4a) Malicious/suspicious: delete original, keep restriction, show report
            try:
                await user_client.delete_messages(message.chat.id, message.id, revoke=True)
            except Exception:
                try:
                    await message.delete()
                except Exception:
                    pass

            prefix = (res.get("sha256") or "")[:12]
            _vs_scan_cache[prefix] = res
            if len(_vs_scan_cache) > 200:
                for k in list(_vs_scan_cache.keys())[:50]:
                    _vs_scan_cache.pop(k, None)

            report_text = _vs_summary_text(res)
            report_kb = _vs_summary_keyboard(res)
            try:
                if status_msg:
                    await status_msg.edit_text(report_text, reply_markup=report_kb, parse_mode="HTML")
                else:
                    await bot_client.send_message(user_id, report_text, reply_markup=report_kb, parse_mode="HTML")
            except Exception as e:
                logger.warning(f"[VentoScan] report send failed for {user_id}: {e}")
        else:
            # 4b) Clean: lift quarantine mute immediately
            if sender_id:
                await _vs_unrestrict_sender(user_client, chat_id, sender_id)
            try:
                if status_msg:
                    await status_msg.edit_text(
                        "🟢 <b>VentoScan</b>: Fayl xavfsiz (0 ta tahdid). Karantin bekor qilindi.",
                        parse_mode="HTML",
                    )
                else:
                    await bot_client.send_message(
                        user_id,
                        "🟢 <b>VentoScan</b>: Fayl xavfsiz (0 ta tahdid). Karantin bekor qilindi.",
                        parse_mode="HTML",
                    )
            except Exception as e:
                logger.warning(f"[VentoScan] clean-status edit failed for {user_id}: {e}")

    except Exception as e:
        logger.error(f"Dangerous file handling failed for {user_id}: {e}")


async def restore_archived_file(
    user_client: Client,
    bot_client: Client,
    user_id: int,
    guard_id: int
) -> str:
    """
    Restore an archived file back to the user by guard_id.
    """
    # Resolve archive location from DB (fallback to Saved Messages)
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                "SELECT archive_chat_id FROM archived_files WHERE guard_id = ?",
                (guard_id,)
            ) as cursor:
                row = await cursor.fetchone()
                stored_archive_chat = row[0] if row else None
    except Exception:
        stored_archive_chat = None
    archive_target = stored_archive_chat or (await get_guard_archive_chat_id()) or "me"
    
    try:
        # Get archive info
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                "SELECT archive_message_id, restored, user_id FROM archived_files WHERE guard_id = ?",
                (guard_id,)
            ) as cursor:
                row = await cursor.fetchone()
                if not row:
                    return "❌ Arxiv yozuvi topilmadi"
                archive_message_id = row[0]
                if row[1]:
                    return "ℹ️ Bu fayl allaqachon tiklangan"
                owner_user_id = row[2]
        
        # Verify ownership — ONLY the protected account owner (recipient) may restore
        if user_id != owner_user_id:
            return "⛔️ Bu amal faqat faylni qabul qilgan akkaunt egasi uchun!"
        
        # Copy message back to the owner — server-side copy_message, zero media download
        await user_client.copy_message(owner_user_id, archive_target, archive_message_id)
        
        # Mark as restored
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("""
                UPDATE archived_files SET restored = 1 
                WHERE guard_id = ?
            """, (guard_id,))
            await db.commit()
        
        # Update archive message with restoration note
        try:
            await user_client.edit_message_text(
                archive_target,
                archive_message_id,
                f"✅ Tiklandi! (#VG_{guard_id})"
            )
        except Exception:
            pass
        
        # Increment stats
        await increment_user_stat(owner_user_id, "restored_count")
        
        return f"✅ Fayl muvaffaqiyatly tiklandi! (#VG_{guard_id})"
        
    except Exception as e:
        logger.error(f"File restoration failed for {user_id}: {e}")
        return f"❌ Xatolik: {str(e)}"


async def confirm_virus(user_id: int, guard_id: int) -> str:
    """
    Confirm that a file is indeed a virus by guard_id.
    """
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                "SELECT user_id FROM archived_files WHERE guard_id = ?",
                (guard_id,)
            ) as cursor:
                row = await cursor.fetchone()
                if not row:
                    return "❌ Arxiv yozuvi topilmadi"
                owner_user_id = row[0]
        
        # Verify ownership — ONLY the protected account owner (recipient) may confirm
        if user_id != owner_user_id:
            return "⛔️ Bu amal faqat faylni qabul qilgan akkaunt egasi uchun!"
        
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("""
                UPDATE archived_files SET confirmed_virus = 1 
                WHERE guard_id = ?
            """, (guard_id,))
            await db.commit()
        
        await increment_user_stat(user_id, "confirmed_virus_count")
        return f"✅ Tasdiqlandi! (#VG_{guard_id})"
        
    except Exception as e:
        logger.error(f"Virus confirmation failed for {user_id}: {e}")
        return f"❌ Xatolik: {str(e)}"


async def get_archive_owner_id(guard_id: int) -> Optional[int]:
    """Return the protected account owner (recipient) for a quarantined file."""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                "SELECT user_id FROM archived_files WHERE guard_id = ?",
                (guard_id,)
            ) as cursor:
                row = await cursor.fetchone()
                return int(row[0]) if row else None
    except Exception:
        return None


async def get_quarantine_history(user_id: int, limit: int = 10) -> List[Dict]:
    """
    Get quarantine history for a user.
    """
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            """SELECT guard_id, file_name, file_size, file_extension, 
                      archived_at, restored, confirmed_virus 
               FROM archived_files 
               WHERE user_id = ? 
               ORDER BY archived_at DESC 
               LIMIT ?""",
            (user_id, limit)
        ) as cursor:
            rows = await cursor.fetchall()
            return [
                {
                    "guard_id": row[0],
                    "file_name": row[1],
                    "file_size": row[2],
                    "file_extension": row[3],
                    "archived_at": row[4],
                    "restored": row[5],
                    "confirmed_virus": row[6],
                }
                for row in rows
            ]


async def restore_by_guard_id_command(user_client: Client, bot_client: Client, user_id: int, guard_id: int) -> str:
    """
    Restore file by guard_id via command (owner or owner of file).
    """
    return await restore_archived_file(user_client, bot_client, user_id, guard_id)


async def revoke_session(user_client: Client, user_id: int, auth_hash: str) -> Tuple[str, Optional[InlineKeyboardMarkup]]:
    """
    Revoke a session using ResetAuthorization.
    Returns result message and optional keyboard with deep link button.
    """
    try:
        await user_client.invoke(functions.account.ResetAuthorization(hash=int(auth_hash)))
        
        # Mark as revoked in database
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("""
                UPDATE login_alerts SET revoked = 1 
                WHERE user_id = ? AND auth_hash = ?
            """, (user_id, str(auth_hash)))
            await db.commit()
        
        return "✅ Sessiya muvaffaqiyatli chiqarib yuborildi!", None
        
    except HashInvalid:
        return "Allaqachon Telegramdan chiqarib yuborilgan!", None
    
    except Exception as e:
        error_str = str(e).upper()
        if "FRESH_RESET" in error_str or "RESET_AUTHORISATION_FORBIDDEN" in error_str:
            msg = (
                "⚠️ Telegram yangi sessiya xavfsizlik qulfi (7 kunlik) tufayli "
                "masofadan sessiyani tugatish vaqtinchalik cheklangan.\n\n"
                "🔧 **Yechim:** Telegram ilovasida **Sozlamalar → Qurilmalar** bo'limiga o'ting "
                "va shu qurilmani shu yerda chiqarib yuboring."
            )
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("📱 Qurilmalarni ochish", url="tg://settings/devices")]
            ])
            return msg, kb
        logger.error(f"Session revocation failed for {user_id}: {e}")
        return f"❌ Xatolik: {str(e)}", None


def is_dangerous_file(message: Message) -> Tuple[bool, Optional[str], Optional[int], Optional[str]]:
    """
    Check if a message contains a dangerous file.
    Returns (is_dangerous, file_name, file_size, mime_type).
    """
    if not message.document:
        return False, None, None, None
    
    file_name = message.document.file_name or ""
    file_ext = os.path.splitext(file_name)[1].lower()
    mime_type = message.document.mime_type
    file_size = message.document.file_size or 0
    
    if file_ext in DANGEROUS_EXTENSIONS:
        return True, file_name, file_size, mime_type
    
    if mime_type in DANGEROUS_MIME_TYPES:
        return True, file_name, file_size, mime_type
    
    return False, None, None, None


async def _check_premium_status(user_client: Client, fallback_user=None) -> bool:
    """Live premium check via get_me(), OR'ed with the Telegram from_user flag."""
    is_premium = False
    try:
        me = await user_client.get_me()
        is_premium = bool(getattr(me, "is_premium", False))
    except Exception as e:
        logger.warning(f"Premium get_me check failed: {e}")
    if not is_premium and fallback_user is not None:
        is_premium = bool(getattr(fallback_user, "is_premium", False))
    return is_premium


# Initialize database on module load
async def init_ventoguard():
    await _init_db()
    logger.info("VentoGuard module initialized")


# ===================== Command Handlers =====================

@Client.on_message(filters.command("restore") & filters.private)
async def restore_command_handler(client: Client, message: Message):
    """Handle /restore {guard_id} command to restore quarantined files."""
    uid = message.from_user.id
    
    # Parse guard_id from command
    parts = message.text.split()
    if len(parts) < 2:
        await message.reply_text(
            "❌ Foydalanish: `/restore {guard_id}`\n\nMasalan: `/restore VG_1001` yoki `/restore 1001`",
            parse_mode="Markdown"
        )
        return
    
    guard_id_str = parts[1].strip()
    # Remove VG_ prefix if present
    if guard_id_str.upper().startswith("VG_"):
        guard_id_str = guard_id_str[3:]
    
    try:
        guard_id = int(guard_id_str)
    except ValueError:
        await message.reply_text("❌ Noto'g'ri guard_id format! Raqam bo'lishi kerak.")
        return
    
    # Get user client
    from session_manager import get_user_client
    try:
        user_client = await get_user_client(uid)
    except Exception:
        await message.reply_text("❌ Avval akkauntni ulang.")
        return
    
    # Restore file
    result = await restore_by_guard_id_command(user_client, client, uid, guard_id)
    await message.reply_text(result)


# ===================== VentoGuard Menu (24h audit cache) =====================

_audit_cache = {}  # uid -> {"ts": float, "two_fa": str, "spambot": str, "premium": str, "notice": str}
_AUDIT_TTL = 24 * 3600  # 24 hours


async def _get_audit_statuses(user_client: Client, uid: int, from_user, force: bool = False) -> dict:
    """Return cached audit statuses (24h TTL) or run live RPC checks."""
    cached = _audit_cache.get(uid)
    if not force and cached and (time.time() - cached["ts"] < _AUDIT_TTL):
        logger.info(f"[VG] Audit cache hit for {uid} (age {int(time.time() - cached['ts'])}s)")
        return cached

    two_fa_status = "❌"
    spambot_status = "❌"
    premium_status = "❌"
    fresh_session_notice = ""

    # Check 2FA
    try:
        password_info = await user_client.invoke(functions.account.GetPassword())
        two_fa_status = "✅" if password_info.has_password else "❌"
    except Exception:
        pass

    # Check @SpamBot
    try:
        await user_client.send_message("SpamBot", "/start")
        await asyncio.sleep(1.8)
        async for msg in user_client.get_chat_history("SpamBot", limit=2):
            if not msg.outgoing and msg.text:
                normalized_text = msg.text.replace("ʻ", "'").replace("'", "'").replace("'", "'").lower()
                clean_phrases = [
                    "hech qanday cheklov yo'q", "xushxabarimiz bor", "erkin qushsiz",
                    "cheklovlar yo'q", "cheklov yo'q",
                    "хорошие новости", "ограничений нет", "свободны от любых ограничений", "нет ограничений",
                    "good news", "no limits", "free as a bird", "currently no limits",
                ]
                if any(phrase in normalized_text for phrase in clean_phrases):
                    spambot_status = "✅"
                break
        await user_client.read_chat_history("SpamBot")
    except Exception:
        pass

    # Check Premium (live get_me + from_user fallback)
    try:
        premium_status = "✅" if await _check_premium_status(user_client, from_user) else "❌"
    except Exception:
        pass

    # Check for fresh session (7-day notice)
    try:
        authorizations = await user_client.invoke(functions.account.GetAuthorizations())
        if authorizations.authorizations:
            now = int(time.time())
            for auth in authorizations.authorizations:
                if auth.date_active and (now - auth.date_active) < 7 * 24 * 3600:
                    fresh_session_notice = "\n⚠️ **7 kunlik yangi sessiya xavfsizlik qulfi faol!**"
                    break
    except Exception:
        pass

    result = {
        "ts": time.time(),
        "two_fa": two_fa_status,
        "spambot": spambot_status,
        "premium": premium_status,
        "notice": fresh_session_notice,
    }
    _audit_cache[uid] = result
    logger.info(f"[VG] Audit refreshed for {uid}: 2FA={two_fa_status} SpamBot={spambot_status} Premium={premium_status}")
    return result


async def _build_ventoguard_view(uid: int, st: dict):
    """Build (text, keyboard) for the VentoGuard menu from audit statuses."""
    stats = await get_user_security_stats(uid)

    lines = [
        "🛡 **VentoGuard - Xavfsizlik Auditi**\n\n",
        "**🔍 Xavfsizlik Tekshiruvi:**\n",
        f"{st['two_fa']} 2FA (ikki bosqichli parol)\n",
        f"{st['spambot']} @SpamBot tekshiruvi\n",
        f"{st['premium']} Telegram Premium\n",
        st.get("notice", ""),
        "\n**📦 Karantin Statistikasi:**\n",
        f"🚫 Bloklangan xavflar: {stats.get('caught_count', 0)}\n",
        f"🗑️ O'chirilgan fayllar: {stats.get('deleted_count', 0)}\n",
        f"🦠 Tasdiqlangan viruslar: {stats.get('confirmed_virus_count', 0)}\n",
        f"♻️ Qayta tiklangan: {stats.get('restored_count', 0)}\n",
    ]
    text = "".join(lines)

    buttons = [
        [InlineKeyboardButton("🔄 Qayta tekshirish", callback_data="vg_refresh_audit")],
        [InlineKeyboardButton("🔐 2FA tekshirish", callback_data="vg_check_2fa")],
        [InlineKeyboardButton("📛 @SpamBot tekshirish", callback_data="vg_check_spambot")],
        [InlineKeyboardButton("📱 Qurilmalar ro'yxati", callback_data="vg_devices")],
        [InlineKeyboardButton("🚫 Karantin fayllar", callback_data="vg_quarantine")],
    ]
    if st["two_fa"] == "❌":
        buttons.append([InlineKeyboardButton("🔐 2FA Parol O'rnatish", url="tg://settings/privacy/two-step-verification")])
    # Admin-only VentoScan auto-quarantine toggle
    try:
        import config as _config
        if _config.is_admin(uid):
            from services.ventoscan_service import is_auto_scan_enabled
            _vs_on = await is_auto_scan_enabled(uid)
            buttons.append([InlineKeyboardButton(
                f"🛡 VentoScan Avto-karantin: {'🟢 ON' if _vs_on else '🔴 OFF'}",
                callback_data=f"vs_toggle_auto:{uid}"
            )])
    except Exception:
        pass
    buttons.append([InlineKeyboardButton("🔙 Bosh menyu", callback_data="menu_main")])
    return text, InlineKeyboardMarkup(buttons)


@Client.on_message(filters.private & filters.text & filters.regex("^🛡 VentoGuard$"), group=-8)
async def ventoguard_menu_handler(client: Client, message: Message):
    """Handle VentoGuard menu button — audit cached for 24h."""
    uid = message.from_user.id
    
    # Check if user has session
    from session_manager import has_active_sessions
    if not has_active_sessions(uid):
        await message.reply_text(
            "❌ Avval akkauntingizni ulang.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("📱 Akkaunt ulash", callback_data="do_link_account")
            ]])
        )
        await message.stop_propagation()
        return
    
    # Show loading message
    loading_msg = await message.reply_text("⏳ Akkaunt xavfsizligi tekshirilmoqda, kutib turing...")
    
    # Show security audit menu
    from session_manager import get_user_client
    try:
        user_client = await get_user_client(uid)
    except Exception:
        await loading_msg.edit_text("❌ Avval akkauntingizni ulang.")
        await message.stop_propagation()
        return
    
    # Audit statuses: 24h cache (instant) or live RPC refresh
    st = await _get_audit_statuses(user_client, uid, message.from_user, force=False)
    text, keyboard = await _build_ventoguard_view(uid, st)

    await loading_msg.edit_text(text, reply_markup=keyboard, parse_mode=ParseMode.MARKDOWN)
    await message.stop_propagation()


@Client.on_callback_query(filters.regex("^vg_refresh_audit$"), group=-5)
async def vg_refresh_audit_callback(client: Client, query: CallbackQuery):
    """Manual '🔄 Qayta tekshirish' — bypasses the 24h cache."""
    uid = query.from_user.id
    await query.answer("🔄 Qayta tekshirilmoqda...")
    try:
        from session_manager import get_user_client
        user_client = await get_user_client(uid)
        st = await _get_audit_statuses(user_client, uid, query.from_user, force=True)
        text, keyboard = await _build_ventoguard_view(uid, st)
        await query.message.edit_text(text, reply_markup=keyboard, parse_mode=ParseMode.MARKDOWN)
    except Exception as e:
        logger.error(f"[VG] Refresh audit failed for {uid}: {e}")
        await query.answer("❌ Xatolik yuz berdi.", show_alert=True)
    await query.stop_propagation()


# ===================== VentoGuard Callback Handlers =====================

@Client.on_callback_query(filters.regex("^vg_check_2fa$"), group=-5)
async def vg_check_2fa_callback(client: Client, query: CallbackQuery):
    """Handle 2FA check button."""
    from session_manager import get_user_client
    uid = query.from_user.id
    
    await query.answer()
    
    try:
        user_client = await get_user_client(uid)
        password_info = await user_client.invoke(functions.account.GetPassword())
        
        if password_info.has_password:
            text = "✅ **2FA yoqilgan**\n\n✅ Hisobingiz ikki bosqichli autentifikatsiya bilan himoyalangan."
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("⬅️ Orqaga", callback_data="vg_back_main")]
            ])
        else:
            text = "❌ **2FA o'chirilgan**\n\n⚠️ Hisobingiz himoyalanmagan! 2FA ni yoqish tavsiya etiladi."
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("🔐 2FA yoqish", url="tg://settings/privacy/two-step-verification")],
                [InlineKeyboardButton("⬅️ Orqaga", callback_data="vg_back_main")]
            ])
        
        await query.message.edit_text(text, reply_markup=kb, parse_mode=ParseMode.MARKDOWN)
    except Exception as e:
        logger.error(f"2FA check failed for {uid}: {e}")
        await query.message.edit_text(f"❌ Xatolik: {str(e)}")
    
    await query.stop_propagation()


@Client.on_callback_query(filters.regex("^vg_check_spambot$"), group=-5)
async def vg_check_spambot_callback(client: Client, query: CallbackQuery):
    """Handle @SpamBot check button."""
    from session_manager import get_user_client
    uid = query.from_user.id
    
    await query.answer()
    
    try:
        user_client = await get_user_client(uid)
        
        # Check with @SpamBot
        await user_client.send_message("SpamBot", "/start")
        await asyncio.sleep(1.8)
        response_text = None
        async for msg in user_client.get_chat_history("SpamBot", limit=2):
            if not msg.outgoing and msg.text:
                response_text = msg.text
                break
        await user_client.read_chat_history("SpamBot")
        
        if response_text:
            # Normalize apostrophes
            normalized_text = response_text.replace("ʻ", "'").replace("'", "'").replace("'", "'").lower()
            
            # Check for clean status in all languages
            clean_phrases = [
                # Uzbek
                "hech qanday cheklov yo'q",
                "xushxabarimiz bor",
                "erkin qushsiz",
                "cheklovlar yo'q",
                "cheklov yo'q",
                # Russian
                "хорошие новости",
                "ограничений нет",
                "свободны от любых ограничений",
                "нет ограничений",
                # English
                "good news",
                "no limits",
                "free as a bird",
                "currently no limits"
            ]
            
            if any(phrase in normalized_text for phrase in clean_phrases):
                text = "✅ **@SpamBot tekshiruvi (Cheklov yo'q)**\n\n✅ Hisobingiz spam ro'yxatida yo'q."
            elif "limited" in normalized_text or "restricted" in normalized_text:
                text = "⚠️ **Hisobingiz cheklangan**\n\n⚠️ @SpamBot hisobingizni cheklangan deb belgilagan."
            else:
                text = f"ℹ️ **@SpamBot javobi:**\n\n{response_text[:500]}"
        else:
            text = "❌ @SpamBot javob bermadi."
        
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("⬅️ Orqaga", callback_data="vg_back_main")]
        ])
        await query.message.edit_text(text, reply_markup=kb)
    except Exception as e:
        logger.error(f"SpamBot check failed for {uid}: {e}")
        await query.message.edit_text(f"❌ Xatolik: {str(e)}")
    
    await query.stop_propagation()


@Client.on_callback_query(filters.regex("^vg_devices$"), group=-5)
async def vg_devices_callback(client: Client, query: CallbackQuery):
    """Handle devices list button."""
    from session_manager import get_user_client
    uid = query.from_user.id
    
    await query.answer()
    
    try:
        user_client = await get_user_client(uid)
        authorizations = await user_client.invoke(functions.account.GetAuthorizations())
        
        if not authorizations.authorizations:
            text = "ℹ️ **Faol sessiyalar yo'q**"
        else:
            lines = ["📱 **Faol sessiyalar:**\n"]
            for auth in authorizations.authorizations:
                device = auth.device_model or "Noma'lum"
                platform = auth.platform or "Noma'lum"
                app = auth.app_name or "Telegram"
                date = auth.date_active or 0
                import time
                date_str = time.strftime("%Y-%m-%d %H:%M", time.localtime(date))
                lines.append(f"• {device} ({platform}) - {app}\n  Oxgi faollik: {date_str}")
            
            text = "\n".join(lines)
        
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("📱 Qurilmalarni boshqarish", url="tg://settings/devices")],
            [InlineKeyboardButton("⬅️ Orqaga", callback_data="vg_back_main")]
        ])
        
        await query.message.edit_text(text, reply_markup=kb)
    except Exception as e:
        logger.error(f"Devices check failed for {uid}: {e}")
        await query.message.edit_text(f"❌ Xatolik: {str(e)}")
    
    await query.stop_propagation()


@Client.on_callback_query(filters.regex("^vg_quarantine$"), group=-5)
async def vg_quarantine_callback(client: Client, query: CallbackQuery):
    """Handle quarantine files button."""
    uid = query.from_user.id
    
    await query.answer()
    
    try:
        history = await get_quarantine_history(uid, limit=20)
        
        if not history:
            text = "📦 **Karantin tarixi bo'sh**\n\nHozircha karantinda fayl yo'q."
        else:
            lines = ["📦 **Karantin fayllari:**\n"]
            for item in history:
                guard_id = item["guard_id"]
                file_name = item["file_name"] or "Noma'lum"
                file_size = item["file_size"] or 0
                restored = item["restored"]
                confirmed = item["confirmed_virus"]
                
                status = "♻️ Tiklangan" if restored else ("🦠 Virus" if confirmed else "⚠️ Karantinda")
                size_mb = round(file_size / (1024 * 1024), 2) if file_size else 0
                
                lines.append(f"**#VG_{guard_id}** {status}\n📄 {file_name}\n📊 {size_mb} MB\n")
            
            text = "\n".join(lines)
        
        kb_rows = []
        # VirusTotal scan buttons for the most recent items (keyboard row limit = 10)
        for item in history[:8]:
            gid = item["guard_id"]
            kb_rows.append([InlineKeyboardButton(
                f"🔬 VT skan #{gid}", callback_data=f"vt_scan:{gid}"
            )])
        kb_rows.append([InlineKeyboardButton("⬅️ Orqaga", callback_data="vg_back_main")])
        kb = InlineKeyboardMarkup(kb_rows)

        await query.message.edit_text(text, reply_markup=kb, parse_mode=ParseMode.MARKDOWN)
    except Exception as e:
        logger.error(f"Quarantine check failed for {uid}: {e}")
        await query.message.edit_text(f"❌ Xatolik: {str(e)}")

    await query.stop_propagation()


# ===================== VirusTotal Scanner (zero-disk) =====================

def _vt_verdict_badge(verdict: str) -> str:
    return {
        "malicious": "🔴 XAVFLI",
        "suspicious": "🟡 SHUBHALI",
        "clean": "🟢 XAVFSIZ",
    }.get(verdict, "⚪️ NOMALUM")


def _vt_summary_text(res: dict) -> str:
    badge = _vt_verdict_badge(res.get("verdict", ""))
    mal = res.get("malicious", 0)
    sus = res.get("suspicious", 0)
    total = res.get("total_engines", 0)
    flagged_n = res.get("flagged_count", mal + sus)
    lines = [
        f"🦠 <b>VirusTotal Hisoboti</b>\n",
        f"<b>Verdikt:</b> {badge}\n",
        f"<b>Deteksiya:</b> {mal + sus} / {total} antivirus xavf aniqladi\n",
    ]
    label = res.get("threat_label")
    if label:
        lines.append(f"<b>Tahdid turi:</b> {html.escape(str(label))}\n")
    _fname = html.escape(str(res.get("file_name") or "Noma'lum"))
    lines.append(
        f"\n📁 <b>Fayl:</b> <code>{_fname}</code>\n"
        f"📏 <b>Hajmi:</b> {res.get('file_size', 0)} bayt\n"
        f"🔑 <b>SHA-256:</b> <code>{res.get('sha256', '')}</code>"
    )
    if res.get("from_cache"):
        lines.append("\n\n<i>📦 Natija keshdan olindi.</i>")
    return "".join(lines)


def _vt_summary_keyboard(res: dict) -> InlineKeyboardMarkup:
    rows = []
    n = res.get("flagged_count", 0)
    if n > 0:
        prefix = (res.get("sha256") or "")[:12]
        rows.append([InlineKeyboardButton(
            f"📋 Xavf aniqlaganlar ({n})", callback_data=f"vt_flagged:{prefix}"
        )])
    rows.append([InlineKeyboardButton("⬅️ Orqaga", callback_data="vg_quarantine")])
    return InlineKeyboardMarkup(rows)


async def _vt_render_summary(query: CallbackQuery, res: dict) -> None:
    await query.message.edit_text(
        _vt_summary_text(res),
        reply_markup=_vt_summary_keyboard(res),
        parse_mode="HTML",
    )


@Client.on_callback_query(filters.regex("^vt_scan:(\\d+)$"), group=-5)
async def vt_scan_callback(client: Client, query: CallbackQuery):
    """Scan an archived quarantine file via VirusTotal (zero-disk streaming)."""
    uid = query.from_user.id
    guard_id = int(query.matches[0].group(1))
    await query.answer("🔬 VirusTotal skanerlash boshlandi...")

    try:
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                "SELECT archive_chat_id, archive_message_id, file_name, file_size "
                "FROM archived_files WHERE guard_id = ? AND user_id = ?",
                (guard_id, uid),
            ) as cur:
                row = await cur.fetchone()
        if not row:
            await query.answer("❌ Fayl topilmadi.", show_alert=True)
            return
        archive_chat_id, archive_msg_id, file_name, file_size = row

        if not archive_msg_id:
            await query.answer("❌ Arxiv xabari topilmadi.", show_alert=True)
            return

        from session_manager import get_user_client
        user_client = await get_user_client(uid)

        msg = await user_client.get_messages(archive_chat_id, archive_msg_id)
        if not msg:
            await query.answer("❌ Arxiv xabarini o'qib bo'lmadi.", show_alert=True)
            return

        data = await user_client.download_media(msg, in_memory=True)
        if not data:
            await query.answer("❌ Faylni yuklab bo'lmadi.", show_alert=True)
            return

        from services.virustotal_service import scan_bytes
        res = await scan_bytes(data, file_name=file_name or "", file_size=file_size)
        if not res:
            await query.message.edit_text(
                "❌ VirusTotal skanerlash muvaffaqiyatsiz.\n"
                "(API kalit sozlanmagan yoki limit tugagan.)",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("⬅️ Orqaga", callback_data="vg_quarantine")
                ]]),
            )
            return

        prefix = (res.get("sha256") or "")[:12]
        _vt_scan_cache[prefix] = res
        # Keep cache bounded
        if len(_vt_scan_cache) > 200:
            for k in list(_vt_scan_cache.keys())[:50]:
                _vt_scan_cache.pop(k, None)

        await _vt_render_summary(query, res)
    except Exception as e:
        logger.error(f"[VT] scan failed for user {uid} guard {guard_id}: {e}")
        try:
            await query.answer("❌ Xatolik yuz berdi.", show_alert=True)
        except Exception:
            pass
    await query.stop_propagation()


@Client.on_callback_query(filters.regex("^vt_flagged:(.+)$"), group=-5)
async def vt_flagged_callback(client: Client, query: CallbackQuery):
    """Show ONLY the antivirus engines that flagged the file."""
    uid = query.from_user.id
    prefix = query.matches[0].group(1)
    await query.answer()

    res = _vt_scan_cache.get(prefix)
    if not res:
        await query.answer("❌ Ma'lumot topilmadi — qayta skanerlang.", show_alert=True)
        return

    engines = res.get("flagged_engines") or []
    lines = ["🚨 <b>Xavf aniqlagan antiviruslar:</b>\n"]
    used = len(lines[0])
    shown = 0
    for eng in engines:
        _cat = html.escape(str(eng.get("category", "")))
        line = (
            f"• <b>{html.escape(str(eng.get('engine', '?')))}</b>: "
            f"<code>{html.escape(str(eng.get('result', '—')))}</code> "
            f"({_cat})\n"
        )
        if used + len(line) > 3800:
            break
        lines.append(line)
        used += len(line)
        shown += 1
    remaining = len(engines) - shown
    if remaining > 0:
        lines.append(f"\n<i>…va yana {remaining} ta</i>")

    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("🔙 Orqaga", callback_data=f"vt_summary:{prefix}")
    ]])
    await query.message.edit_text("".join(lines), reply_markup=kb, parse_mode="HTML")
    await query.stop_propagation()


@Client.on_callback_query(filters.regex("^vt_summary:(.+)$"), group=-5)
async def vt_summary_callback(client: Client, query: CallbackQuery):
    """Back to the VirusTotal summary view."""
    uid = query.from_user.id
    prefix = query.matches[0].group(1)
    await query.answer()

    res = _vt_scan_cache.get(prefix)
    if not res:
        await query.answer("❌ Ma'lumot topilmadi — qayta skanerlang.", show_alert=True)
        return

    await _vt_render_summary(query, res)
    await query.stop_propagation()


# ===================== VentoScan Callback Handlers =====================

@Client.on_callback_query(filters.regex("^vs_toggle_auto:(\\d+)$"), group=-5)
async def vs_toggle_auto_callback(client: Client, query: CallbackQuery):
    """Admin-only toggle for VentoScan auto-quarantine (per-chat setting)."""
    uid = query.from_user.id
    chat_id = int(query.matches[0].group(1))
    await query.answer()

    try:
        import config as _config
        if not _config.is_admin(uid):
            await query.answer("❌ Ruxsat yo'q — faqat adminlar.", show_alert=True)
            return
    except Exception:
        await query.answer("❌ Ruxsat yo'q — faqat adminlar.", show_alert=True)
        return

    try:
        from services.ventoscan_service import is_auto_scan_enabled, set_auto_scan
        current = await is_auto_scan_enabled(chat_id)
        await set_auto_scan(chat_id, not current)
        new_state = "🟢 ON" if not current else "🔴 OFF"
        await query.message.edit_text(
            f"🛡 <b>VentoScan Avto-karantin</b>\n\n"
            f"Holat: {new_state}\n\n"
            "ON — xavfli formatdagi fayllar avtomatik 60 soniyaga karantinlanib, "
            "VentoScan bilan tekshiriladi.\n"
            "OFF — fayl o'chiriladi va qo'lda tekshirish tugmasi beriladi.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("⬅️ Orqaga", callback_data="vg_menu")
            ]]),
            parse_mode="HTML",
        )
    except Exception as e:
        logger.error(f"[VentoScan] toggle failed for {uid}: {e}")
        await query.answer("❌ Xatolik yuz berdi.", show_alert=True)
    await query.stop_propagation()


@Client.on_callback_query(filters.regex("^vs_scan:([^:]+):(\\d+)$"), group=-5)
async def vs_scan_callback(client: Client, query: CallbackQuery):
    """Manual VentoScan of an archived file (Case A button)."""
    uid = query.from_user.id
    chat_id_raw = query.matches[0].group(1)
    msg_id = int(query.matches[0].group(2))
    await query.answer("🛡 VentoScan tahlili boshlandi...")

    try:
        from session_manager import get_user_client
        user_client = await get_user_client(uid)

        chat_id = "me" if chat_id_raw == "me" else int(chat_id_raw)
        msg = await user_client.get_messages(chat_id, msg_id)
        if not msg:
            await query.answer("❌ Fayl topilmadi.", show_alert=True)
            return

        data = await user_client.download_media(msg, in_memory=True)
        if not data:
            await query.answer("❌ Faylni yuklab bo'lmadi.", show_alert=True)
            return

        doc = getattr(msg, "document", None)
        file_name = getattr(doc, "file_name", "") or ""
        file_size = getattr(doc, "file_size", None)

        from services.ventoscan_service import scan_bytes
        res = await scan_bytes(data, file_name=file_name, file_size=file_size)
        if not res:
            await query.message.edit_text(
                "❌ VentoScan tahlili muvaffaqiyatsiz.\n"
                "(API kalit sozlanmagan yoki limit tugagan.)",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("⬅️ Orqaga", callback_data="vg_quarantine")
                ]]),
            )
            return

        prefix = (res.get("sha256") or "")[:12]
        _vs_scan_cache[prefix] = res
        if len(_vs_scan_cache) > 200:
            for k in list(_vs_scan_cache.keys())[:50]:
                _vs_scan_cache.pop(k, None)

        await query.message.edit_text(
            _vs_summary_text(res),
            reply_markup=_vs_summary_keyboard(res),
            parse_mode="HTML",
        )
    except Exception as e:
        logger.error(f"[VentoScan] manual scan failed for {uid}: {e}")
        try:
            await query.answer("❌ Xatolik yuz berdi.", show_alert=True)
        except Exception:
            pass
    await query.stop_propagation()


@Client.on_callback_query(filters.regex("^vs_flagged:(.+)$"), group=-5)
async def vs_flagged_callback(client: Client, query: CallbackQuery):
    """Show ONLY the antivirus engines that flagged the file (VentoScan)."""
    uid = query.from_user.id
    prefix = query.matches[0].group(1)
    await query.answer()

    res = _vs_scan_cache.get(prefix)
    if not res:
        await query.answer("❌ Ma'lumot topilmadi — qayta skanerlang.", show_alert=True)
        return

    engines = res.get("flagged_engines") or []
    lines = ["🚨 <b>VentoScan — Xavf aniqlagan antiviruslar:</b>\n"]
    used = len(lines[0])
    shown = 0
    for eng in engines:
        _cat = html.escape(str(eng.get("category", "")))
        line = (
            f"• <b>{html.escape(str(eng.get('engine', '?')))}</b>: "
            f"<code>{html.escape(str(eng.get('result', '—')))}</code> "
            f"({_cat})\n"
        )
        if used + len(line) > 3800:
            break
        lines.append(line)
        used += len(line)
        shown += 1
    remaining = len(engines) - shown
    if remaining > 0:
        lines.append(f"\n<i>…va yana {remaining} ta</i>")

    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("🔙 Orqaga", callback_data=f"vs_summary:{prefix}")
    ]])
    await query.message.edit_text("".join(lines), reply_markup=kb, parse_mode="HTML")
    await query.stop_propagation()


@Client.on_callback_query(filters.regex("^vs_summary:(.+)$"), group=-5)
async def vs_summary_callback(client: Client, query: CallbackQuery):
    """Back to the VentoScan summary view."""
    uid = query.from_user.id
    prefix = query.matches[0].group(1)
    await query.answer()

    res = _vs_scan_cache.get(prefix)
    if not res:
        await query.answer("❌ Ma'lumot topilmadi — qayta skanerlang.", show_alert=True)
        return

    await query.message.edit_text(
        _vs_summary_text(res),
        reply_markup=_vs_summary_keyboard(res),
        parse_mode="HTML",
    )
    await query.stop_propagation()


@Client.on_callback_query(filters.regex("^vg_menu$"), group=-5)
async def vg_menu_callback(client: Client, query: CallbackQuery):
    """Handle back to VentoGuard menu."""
    uid = query.from_user.id
    
    await query.answer()
    
    # Re-show VentoGuard menu
    from session_manager import has_active_sessions, get_user_client
    if not has_active_sessions(uid):
        await query.message.edit_text("❌ Avval akkauntingizni ulang.")
        return
    
    try:
        user_client = await get_user_client(uid)
    except Exception:
        await query.message.edit_text("❌ Avval akkauntingizni ulang.")
        return
    
    stats = await get_user_security_stats(uid)
    
    text = (
        "🛡 **VentoGuard - Xavfsizlik Auditi**\n\n"
        f"🚫 **Bloklangan xavflar:** {stats.get('caught_count', 0)}\n"
        f"🗑️ **O'chirilgan fayllar:** {stats.get('deleted_count', 0)}\n"
        f"🦠 **Tasdiqlangan viruslar:** {stats.get('confirmed_virus_count', 0)}\n"
        f"♻️ **Qayta tiklangan:** {stats.get('restored_count', 0)}\n\n"
        "Xavfsizlikni tekshirish uchun quyidagi tugmalardan foydalaning:"
    )
    
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔐 2FA tekshirish", callback_data="vg_check_2fa")],
        [InlineKeyboardButton("📛 @SpamBot tekshirish", callback_data="vg_check_spambot")],
        [InlineKeyboardButton("📱 Qurilmalar ro'yxati", callback_data="vg_devices")],
        [InlineKeyboardButton("🚫 Karantin fayllar", callback_data="vg_quarantine")],
        [InlineKeyboardButton("🔙 Bosh menyu", callback_data="menu_main")],
    ])
    
    await query.message.edit_text(text, reply_markup=keyboard, parse_mode=ParseMode.MARKDOWN)
    await query.stop_propagation()


@Client.on_callback_query(filters.regex("^vg_back_main$"), group=-5)
async def vg_back_main_callback(client: Client, query: CallbackQuery):
    """Handle back to VentoGuard main dashboard."""
    uid = query.from_user.id
    
    await query.answer()
    
    # Re-show VentoGuard menu with auto-scan
    from session_manager import has_active_sessions, get_user_client
    if not has_active_sessions(uid):
        await query.message.edit_text("❌ Avval akkauntingizni ulang.")
        return
    
    try:
        user_client = await get_user_client(uid)
    except Exception:
        await query.message.edit_text("❌ Avval akkauntingizni ulang.")
        return
    
    # Run auto-scan checks
    two_fa_status = "❌"
    spambot_status = "❌"
    premium_status = "❌"
    fresh_session_notice = ""
    
    # Check 2FA
    try:
        password_info = await user_client.invoke(functions.account.GetPassword())
        two_fa_status = "✅" if password_info.has_password else "❌"
    except Exception:
        pass
    
    # Check @SpamBot
    try:
        await user_client.send_message("SpamBot", "/start")
        await asyncio.sleep(1.8)
        async for msg in user_client.get_chat_history("SpamBot", limit=2):
            if not msg.outgoing and msg.text:
                # Normalize apostrophes
                normalized_text = msg.text.replace("ʻ", "'").replace("'", "'").replace("'", "'").lower()
                
                # Check for clean status in all languages
                clean_phrases = [
                    # Uzbek
                    "hech qanday cheklov yo'q",
                    "xushxabarimiz bor",
                    "erkin qushsiz",
                    "cheklovlar yo'q",
                    "cheklov yo'q",
                    # Russian
                    "хорошие новости",
                    "ограничений нет",
                    "свободны от любых ограничений",
                    "нет ограничений",
                    # English
                    "good news",
                    "no limits",
                    "free as a bird",
                    "currently no limits"
                ]
                
                if any(phrase in normalized_text for phrase in clean_phrases):
                    spambot_status = "✅"
                break
        await user_client.read_chat_history("SpamBot")
    except Exception:
        pass
    
    # Check Premium (live get_me + from_user fallback)
    try:
        premium_status = "✅" if await _check_premium_status(user_client, query.from_user) else "❌"
    except Exception:
        pass
    
    # Check for fresh session (7-day notice)
    try:
        authorizations = await user_client.invoke(functions.account.GetAuthorizations())
        if authorizations.authorizations:
            import time
            now = int(time.time())
            for auth in authorizations.authorizations:
                if auth.date_active and (now - auth.date_active) < 7 * 24 * 3600:
                    fresh_session_notice = "\n⚠️ **7 kunlik yangi sessiya xavfsizlik qulfi faol!**"
                    break
    except Exception:
        pass
    
    # Get quarantine stats
    stats = await get_user_security_stats(uid)
    
    # Build checklist
    lines = [
        "🛡 **VentoGuard - Xavfsizlik Auditi**\n\n",
        "**🔍 Xavfsizlik Tekshiruvi:**\n",
        f"{two_fa_status} 2FA (ikki bosqichli parol)\n",
        f"{spambot_status} @SpamBot tekshiruvi\n",
        f"{premium_status} Telegram Premium\n",
        fresh_session_notice,
        "\n**📦 Karantin Statistikasi:**\n",
        f"🚫 Bloklangan xavflar: {stats.get('caught_count', 0)}\n",
        f"🗑️ O'chirilgan fayllar: {stats.get('deleted_count', 0)}\n",
        f"🦠 Tasdiqlangan viruslar: {stats.get('confirmed_virus_count', 0)}\n",
        f"♻️ Qayta tiklangan: {stats.get('restored_count', 0)}\n"
    ]
    
    text = "".join(lines)
    
    # Build keyboard
    buttons = [
        [InlineKeyboardButton("🔐 2FA tekshirish", callback_data="vg_check_2fa")],
        [InlineKeyboardButton("📛 @SpamBot tekshirish", callback_data="vg_check_spambot")],
        [InlineKeyboardButton("📱 Qurilmalar ro'yxati", callback_data="vg_devices")],
        [InlineKeyboardButton("🚫 Karantin fayllar", callback_data="vg_quarantine")],
    ]
    
    # Add 2FA setup button if disabled
    if two_fa_status == "❌":
        buttons.append([InlineKeyboardButton("🔐 2FA Parol O'rnatish", url="tg://settings/privacy/two-step-verification")])
    
    buttons.append([InlineKeyboardButton("🔙 Bosh menyu", callback_data="menu_main")])
    
    keyboard = InlineKeyboardMarkup(buttons)
    
    await query.message.edit_text(text, reply_markup=keyboard, parse_mode=ParseMode.MARKDOWN)
    await query.stop_propagation()

"""
Chat Analytics - Lightweight per-user message counter.
Self-contained SQLite module with WAL mode. No message text/media stored.
"""
import os
import sqlite3
import time
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "chat_analytics.db")

# Ensure data directory exists
os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)


def _get_db() -> sqlite3.Connection:
    """Get SQLite connection with WAL mode."""
    conn = sqlite3.connect(DB_PATH, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA cache_size=-64000")  # 64MB cache
    return conn


def init_db():
    """Initialize database schema."""
    conn = _get_db()
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS chat_stats (
                owner_user_id INTEGER NOT NULL,
                date_str TEXT NOT NULL,
                peer_id INTEGER NOT NULL,
                peer_type TEXT NOT NULL,
                peer_title TEXT,
                peer_username TEXT,
                sent_count INTEGER DEFAULT 0,
                recv_count INTEGER DEFAULT 0,
                PRIMARY KEY (owner_user_id, date_str, peer_id, peer_type)
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_stats_owner_date ON chat_stats(owner_user_id, date_str)
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_stats_owner_peer ON chat_stats(owner_user_id, peer_id, peer_type)
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS daily_summary (
                owner_user_id INTEGER NOT NULL,
                date_str TEXT NOT NULL,
                sent_count INTEGER DEFAULT 0,
                recv_count INTEGER DEFAULT 0,
                unique_peers INTEGER DEFAULT 0,
                PRIMARY KEY (owner_user_id, date_str)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                owner_user_id INTEGER PRIMARY KEY,
                daily_report_enabled INTEGER DEFAULT 0,
                last_report_date TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS dialog_audit (
                owner_user_id INTEGER PRIMARY KEY,
                audit_data TEXT,
                scan_time REAL
            )
        """)
        conn.commit()
    finally:
        conn.close()


def record_message(owner_user_id: int, peer_id: int, peer_type: str,
                   peer_title: str = "", peer_username: str = "",
                   direction: str = "sent"):
    """
    Record a message counter atomically.
    direction: "sent" or "recv"
    """
    date_str = datetime.now().strftime("%Y-%m-%d")
    conn = _get_db()
    try:
        if direction == "sent":
            conn.execute("""
                INSERT INTO chat_stats (owner_user_id, date_str, peer_id, peer_type, peer_title, peer_username, sent_count, recv_count)
                VALUES (?, ?, ?, ?, ?, ?, 1, 0)
                ON CONFLICT(owner_user_id, date_str, peer_id, peer_type)
                DO UPDATE SET sent_count = sent_count + 1,
                              peer_title = excluded.peer_title,
                              peer_username = excluded.peer_username
            """, (owner_user_id, date_str, peer_id, peer_type, peer_title, peer_username))
        else:
            conn.execute("""
                INSERT INTO chat_stats (owner_user_id, date_str, peer_id, peer_type, peer_title, peer_username, sent_count, recv_count)
                VALUES (?, ?, ?, ?, ?, ?, 0, 1)
                ON CONFLICT(owner_user_id, date_str, peer_id, peer_type)
                DO UPDATE SET recv_count = recv_count + 1,
                              peer_title = excluded.peer_title,
                              peer_username = excluded.peer_username
            """, (owner_user_id, date_str, peer_id, peer_type, peer_title, peer_username))
        conn.commit()
    except Exception:
        pass
    finally:
        conn.close()


def get_today_stats(owner_user_id: int) -> Dict:
    """Get today's statistics."""
    today = datetime.now().strftime("%Y-%m-%d")
    conn = _get_db()
    try:
        # Unique private chats
        private_peers = conn.execute("""
            SELECT COUNT(DISTINCT peer_id) as cnt FROM chat_stats
            WHERE owner_user_id = ? AND date_str = ? AND peer_type = 'private'
        """, (owner_user_id, today)).fetchone()["cnt"]

        # Unique groups
        group_peers = conn.execute("""
            SELECT COUNT(DISTINCT peer_id) as cnt FROM chat_stats
            WHERE owner_user_id = ? AND date_str = ? AND peer_type = 'group'
        """, (owner_user_id, today)).fetchone()["cnt"]

        # Total sent/received
        totals = conn.execute("""
            SELECT COALESCE(SUM(sent_count), 0) as sent, COALESCE(SUM(recv_count), 0) as recv
            FROM chat_stats
            WHERE owner_user_id = ? AND date_str = ?
        """, (owner_user_id, today)).fetchone()

        return {
            "private_peers": private_peers,
            "group_peers": group_peers,
            "sent": totals["sent"],
            "recv": totals["recv"],
            "total": totals["sent"] + totals["recv"]
        }
    finally:
        conn.close()


def get_weekly_stats(owner_user_id: int, days: int = 7) -> Dict:
    """Get last N days statistics."""
    start_date = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
    conn = _get_db()
    try:
        # Top private chats
        top_private = conn.execute("""
            SELECT peer_id, peer_title, peer_username,
                   SUM(sent_count + recv_count) as total
            FROM chat_stats
            WHERE owner_user_id = ? AND date_str >= ? AND peer_type = 'private'
            GROUP BY peer_id
            ORDER BY total DESC
            LIMIT 5
        """, (owner_user_id, start_date)).fetchall()

        # Top groups
        top_groups = conn.execute("""
            SELECT peer_id, peer_title, peer_username,
                   SUM(sent_count + recv_count) as total
            FROM chat_stats
            WHERE owner_user_id = ? AND date_str >= ? AND peer_type = 'group'
            GROUP BY peer_id
            ORDER BY total DESC
            LIMIT 5
        """, (owner_user_id, start_date)).fetchall()

        # Totals
        totals = conn.execute("""
            SELECT COALESCE(SUM(sent_count), 0) as sent, COALESCE(SUM(recv_count), 0) as recv
            FROM chat_stats
            WHERE owner_user_id = ? AND date_str >= ?
        """, (owner_user_id, start_date)).fetchone()

        return {
            "top_private": [dict(r) for r in top_private],
            "top_groups": [dict(r) for r in top_groups],
            "sent": totals["sent"],
            "recv": totals["recv"],
            "total": totals["sent"] + totals["recv"]
        }
    finally:
        conn.close()


def get_alltime_stats(owner_user_id: int) -> Dict:
    """Get all-time statistics."""
    conn = _get_db()
    try:
        # Top private chats (all time)
        top_private = conn.execute("""
            SELECT peer_id, peer_title, peer_username,
                   SUM(sent_count + recv_count) as total
            FROM chat_stats
            WHERE owner_user_id = ? AND peer_type = 'private'
            GROUP BY peer_id
            ORDER BY total DESC
            LIMIT 5
        """, (owner_user_id,)).fetchall()

        # Top groups (all time)
        top_groups = conn.execute("""
            SELECT peer_id, peer_title, peer_username,
                   SUM(sent_count + recv_count) as total
            FROM chat_stats
            WHERE owner_user_id = ? AND peer_type = 'group'
            GROUP BY peer_id
            ORDER BY total DESC
            LIMIT 5
        """, (owner_user_id,)).fetchall()

        # Totals
        totals = conn.execute("""
            SELECT COALESCE(SUM(sent_count), 0) as sent, COALESCE(SUM(recv_count), 0) as recv,
                   COUNT(DISTINCT peer_id) as unique_peers
            FROM chat_stats
            WHERE owner_user_id = ?
        """, (owner_user_id,)).fetchone()

        # First activity date
        first_date = conn.execute("""
            SELECT MIN(date_str) as first_date FROM chat_stats
            WHERE owner_user_id = ?
        """, (owner_user_id,)).fetchone()["first_date"]

        return {
            "top_private": [dict(r) for r in top_private],
            "top_groups": [dict(r) for r in top_groups],
            "sent": totals["sent"],
            "recv": totals["recv"],
            "total": totals["sent"] + totals["recv"],
            "unique_peers": totals["unique_peers"],
            "first_date": first_date
        }
    finally:
        conn.close()


def get_daily_summary(owner_user_id: int, date_str: str) -> Optional[Dict]:
    """Get daily summary for a specific date."""
    conn = _get_db()
    try:
        row = conn.execute("""
            SELECT * FROM daily_summary
            WHERE owner_user_id = ? AND date_str = ?
        """, (owner_user_id, date_str)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def save_daily_summary(owner_user_id: int, date_str: str, sent: int, recv: int, unique_peers: int):
    """Save daily summary."""
    conn = _get_db()
    try:
        conn.execute("""
            INSERT INTO daily_summary (owner_user_id, date_str, sent_count, recv_count, unique_peers)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(owner_user_id, date_str)
            DO UPDATE SET sent_count = excluded.sent_count,
                          recv_count = excluded.recv_count,
                          unique_peers = excluded.unique_peers
        """, (owner_user_id, date_str, sent, recv, unique_peers))
        conn.commit()
    finally:
        conn.close()


def is_daily_report_enabled(owner_user_id: int) -> bool:
    """Check if daily report is enabled."""
    conn = _get_db()
    try:
        row = conn.execute("""
            SELECT daily_report_enabled FROM settings
            WHERE owner_user_id = ?
        """, (owner_user_id,)).fetchone()
        return bool(row["daily_report_enabled"]) if row else False
    finally:
        conn.close()


def set_daily_report_enabled(owner_user_id: int, enabled: bool):
    """Set daily report enabled status."""
    conn = _get_db()
    try:
        conn.execute("""
            INSERT INTO settings (owner_user_id, daily_report_enabled)
            VALUES (?, ?)
            ON CONFLICT(owner_user_id)
            DO UPDATE SET daily_report_enabled = excluded.daily_report_enabled
        """, (owner_user_id, 1 if enabled else 0))
        conn.commit()
    finally:
        conn.close()


def get_last_report_date(owner_user_id: int) -> Optional[str]:
    """Get last report date."""
    conn = _get_db()
    try:
        row = conn.execute("""
            SELECT last_report_date FROM settings
            WHERE owner_user_id = ?
        """, (owner_user_id,)).fetchone()
        return row["last_report_date"] if row else None
    finally:
        conn.close()


def set_last_report_date(owner_user_id: int, date_str: str):
    """Set last report date."""
    conn = _get_db()
    try:
        conn.execute("""
            INSERT INTO settings (owner_user_id, last_report_date)
            VALUES (?, ?)
            ON CONFLICT(owner_user_id)
            DO UPDATE SET last_report_date = excluded.last_report_date
        """, (owner_user_id, date_str))
        conn.commit()
    finally:
        conn.close()


def get_all_enabled_users() -> List[int]:
    """Get all users with daily report enabled."""
    conn = _get_db()
    try:
        rows = conn.execute("""
            SELECT owner_user_id FROM settings
            WHERE daily_report_enabled = 1
        """).fetchall()
        return [r["owner_user_id"] for r in rows]
    finally:
        conn.close()


def generate_daily_report_text(owner_user_id: int, date_str: str) -> str:
    """Generate daily report text for a specific date."""
    conn = _get_db()
    try:
        # Get stats for the date
        private_peers = conn.execute("""
            SELECT COUNT(DISTINCT peer_id) as cnt FROM chat_stats
            WHERE owner_user_id = ? AND date_str = ? AND peer_type = 'private'
        """, (owner_user_id, date_str)).fetchone()["cnt"]

        group_peers = conn.execute("""
            SELECT COUNT(DISTINCT peer_id) as cnt FROM chat_stats
            WHERE owner_user_id = ? AND date_str = ? AND peer_type = 'group'
        """, (owner_user_id, date_str)).fetchone()["cnt"]

        totals = conn.execute("""
            SELECT COALESCE(SUM(sent_count), 0) as sent, COALESCE(SUM(recv_count), 0) as recv
            FROM chat_stats
            WHERE owner_user_id = ? AND date_str = ?
        """, (owner_user_id, date_str)).fetchone()

        # Top 3 private chats
        top_private = conn.execute("""
            SELECT peer_title, peer_username, SUM(sent_count + recv_count) as total
            FROM chat_stats
            WHERE owner_user_id = ? AND date_str = ? AND peer_type = 'private'
            GROUP BY peer_id
            ORDER BY total DESC
            LIMIT 3
        """, (owner_user_id, date_str)).fetchall()

        # Top 3 groups
        top_groups = conn.execute("""
            SELECT peer_title, peer_username, SUM(sent_count + recv_count) as total
            FROM chat_stats
            WHERE owner_user_id = ? AND date_str = ? AND peer_type = 'group'
            GROUP BY peer_id
            ORDER BY total DESC
            LIMIT 3
        """, (owner_user_id, date_str)).fetchall()

        text = f"📊 **Kunlik hisobot — {date_str}**\n\n"
        text += f"👥 Shaxsiy chatlar: `{private_peers}`\n"
        text += f"👥 Guruhlar: `{group_peers}`\n"
        text += f"📤 Yuborilgan: `{totals['sent']}`\n"
        text += f"📥 Qabul qilingan: `{totals['recv']}`\n"
        text += f"📊 Jami: `{totals['sent'] + totals['recv']}`\n\n"

        if top_private:
            text += "**Top shaxsiy chatlar:**\n"
            for i, p in enumerate(top_private, 1):
                name = p["peer_title"] or p["peer_username"] or f"ID:{p['peer_id']}"
                text += f"  {i}. {name} — `{p['total']}`\n"
            text += "\n"

        if top_groups:
            text += "**Top guruhlar:**\n"
            for i, g in enumerate(top_groups, 1):
                name = g["peer_title"] or g["peer_username"] or f"ID:{g['peer_id']}"
                text += f"  {i}. {name} — `{g['total']}`\n"

        return text
    finally:
        conn.close()


# ===================== Dialog Scanner & Ownership Audit =====================

async def scan_user_dialogs(user_id: int) -> Dict:
    """
    Scan user's dialogs and compute ownership/admin audit.
    Returns cached stats from DB or fresh scan.
    """
    # Check cache first (valid for 1 hour)
    cached = get_dialog_audit_cache(user_id)
    if cached and (time.time() - cached.get("scan_time", 0)) < 3600:
        return cached

    try:
        from session_manager import get_user_client_slot, get_active_slot
        slot = get_active_slot(user_id)
        client = await get_user_client_slot(user_id, slot)

        groups = {"total": 0, "owner": 0, "admin": 0, "member": 0, "owner_admin_list": []}
        channels = {"total": 0, "owner": 0, "admin": 0, "member": 0, "owner_admin_list": []}
        private_count = 0
        bot_count = 0

        async for dialog in client.get_dialogs():
            chat = dialog.chat
            if not chat:
                continue

            # Skip Saved Messages
            if getattr(chat, "is_saved_messages", False):
                continue

            # Determine chat type
            chat_type = getattr(chat, "type", "")

            # Get member status
            is_creator = getattr(dialog, "is_creator", False) or getattr(chat, "is_creator", False)
            is_admin = getattr(dialog, "is_admin", False) or getattr(chat, "is_admin", False)

            # Get title/name
            title = getattr(chat, "title", None) or getattr(chat, "first_name", None) or "N/A"
            username = getattr(chat, "username", None) or ""

            if chat_type in ("group", "supergroup"):
                groups["total"] += 1
                if is_creator:
                    groups["owner"] += 1
                    groups["owner_admin_list"].append({"title": title, "username": username, "role": "owner"})
                elif is_admin:
                    groups["admin"] += 1
                    groups["owner_admin_list"].append({"title": title, "username": username, "role": "admin"})
                else:
                    groups["member"] += 1
            elif chat_type == "channel":
                channels["total"] += 1
                if is_creator:
                    channels["owner"] += 1
                    channels["owner_admin_list"].append({"title": title, "username": username, "role": "owner"})
                elif is_admin:
                    channels["admin"] += 1
                    channels["owner_admin_list"].append({"title": title, "username": username, "role": "admin"})
                else:
                    channels["member"] += 1
            elif chat_type == "private":
                if getattr(chat, "is_bot", False):
                    bot_count += 1
                else:
                    private_count += 1

        result = {
            "groups": groups,
            "channels": channels,
            "private_count": private_count,
            "bot_count": bot_count,
            "scan_time": time.time(),
            "scan_date": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        }

        # Cache result
        save_dialog_audit_cache(user_id, result)
        return result

    except Exception as e:
        logger.error(f"scan_user_dialogs failed for {user_id}: {e}")
        # Return cached or empty result
        cached = get_dialog_audit_cache(user_id)
        if cached:
            return cached
        return {
            "groups": {"total": 0, "owner": 0, "admin": 0, "member": 0, "owner_admin_list": []},
            "channels": {"total": 0, "owner": 0, "admin": 0, "member": 0, "owner_admin_list": []},
            "private_count": 0,
            "bot_count": 0,
            "scan_time": 0,
            "scan_date": "—",
            "error": str(e)
        }


def get_dialog_audit_cache(user_id: int) -> Optional[Dict]:
    """Get cached dialog audit from DB."""
    conn = _get_db()
    try:
        row = conn.execute("""
            SELECT audit_data, scan_time FROM dialog_audit
            WHERE owner_user_id = ?
        """, (user_id,)).fetchone()
        if row:
            import json
            return json.loads(row["audit_data"])
        return None
    except Exception:
        return None
    finally:
        conn.close()


def save_dialog_audit_cache(user_id: int, data: Dict):
    """Save dialog audit to DB."""
    conn = _get_db()
    try:
        import json
        conn.execute("""
            INSERT INTO dialog_audit (owner_user_id, audit_data, scan_time)
            VALUES (?, ?, ?)
            ON CONFLICT(owner_user_id)
            DO UPDATE SET audit_data = excluded.audit_data, scan_time = excluded.scan_time
        """, (user_id, json.dumps(data, ensure_ascii=False), data.get("scan_time", time.time())))
        conn.commit()
    except Exception as e:
        logger.error(f"save_dialog_audit_cache failed: {e}")
    finally:
        conn.close()


# Initialize on import
init_db()


# ===================== Pyrogram Handler Registration =====================

async def register_analytics_handlers(client, owner_user_id: int):
    """
    Register passive message counter handlers for a userbot client.
    Called from session_manager.py when a userbot client starts.
    """
    from pyrogram import filters
    from pyrogram.types import Message

    @client.on_message(filters.private | filters.group, group=99)
    async def _analytics_counter(client, message: Message):
        """Passive message counter - runs at group=99 (lowest priority)."""
        try:
            # Skip service messages, bots, and self
            if not message.from_user or message.from_user.is_bot:
                return
            if message.from_user.id == owner_user_id:
                return
            if message.service:
                return

            # Determine peer info
            chat = message.chat
            peer_id = chat.id
            peer_type = "private" if chat.type == "private" else "group"
            peer_title = getattr(chat, "title", None) or getattr(chat, "first_name", None) or ""
            peer_username = getattr(chat, "username", None) or ""

            # Determine direction: sent by owner or received
            # In userbot context, outgoing messages have out=True
            direction = "sent" if getattr(message, "out", False) else "recv"

            # Record asynchronously (non-blocking)
            import asyncio
            loop = asyncio.get_event_loop()
            loop.run_in_executor(
                None,
                record_message,
                owner_user_id, peer_id, peer_type, peer_title, peer_username, direction
            )
        except Exception:
            pass  # Silent fail - analytics should never break message flow


# ===================== Daily Report Scheduler =====================

async def daily_report_scheduler_task(bot_client):
    """
    Background task that sends daily analytics reports at 22:00 Asia/Tashkent.
    Checks every 60 seconds if it's time to send reports.
    """
    import asyncio
    from datetime import datetime, timezone, timedelta

    TASHKENT_TZ = timezone(timedelta(hours=5))
    REPORT_HOUR = 22  # 22:00

    while True:
        try:
            now = datetime.now(TASHKENT_TZ)
            today_str = now.strftime("%Y-%m-%d")

            # Check if it's time (22:00 or later, but not already sent today)
            if now.hour >= REPORT_HOUR:
                # Get all users with daily report enabled
                enabled_users = get_all_enabled_users()

                for uid in enabled_users:
                    try:
                        # Check if already sent today
                        last_report = get_last_report_date(uid)
                        if last_report == today_str:
                            continue

                        # Generate and send report
                        report_text = generate_daily_report_text(uid, today_str)
                        if report_text:
                            await bot_client.send_message(uid, report_text)
                            set_last_report_date(uid, today_str)
                            logger.info(f"Daily analytics report sent to user {uid}")
                    except Exception as e:
                        logger.warning(f"Failed to send daily report to {uid}: {e}")

            # Sleep for 60 seconds before next check
            await asyncio.sleep(60)

        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"Daily report scheduler error: {e}")
            await asyncio.sleep(60)

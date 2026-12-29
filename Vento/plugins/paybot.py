"""
VentoPay - PayBot module for Telegram Stars payments.

Features:
- Unified internal balance (PayBalance in ⭐)
- Card top-up with admin approval
- Telegram Stars top-up via XTR invoices
- Gift auto-conversion to PayBalance
- Plan/NoAds purchase with PayBalance
- Transaction ledger with audit trail
- Admin monitoring & management
"""

import os
import time
import asyncio
import logging
import sqlite3
import json
from datetime import datetime
from typing import Optional, Dict, Any, List, Tuple

from pyrogram import Client, filters, raw
from pyrogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
    PreCheckoutQuery, LabeledPrice
)
from pyrogram.errors import FloodWait, UserIsBlocked, InputUserDeactivated

logger = logging.getLogger(__name__)

# ===================== Database Setup =====================

_DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "paybot.db")
os.makedirs(os.path.dirname(_DB_PATH), exist_ok=True)


def _get_db() -> sqlite3.Connection:
    """Get database connection with WAL mode."""
    conn = sqlite3.connect(_DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def _init_db():
    """Initialize paybot tables."""
    conn = _get_db()
    try:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS paybot_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS paybot_balances (
                user_id INTEGER PRIMARY KEY,
                balance_stars REAL NOT NULL DEFAULT 0,
                updated_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS paybot_transactions (
                tx_id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                source TEXT NOT NULL,
                amount_stars REAL NOT NULL,
                balance_before REAL NOT NULL,
                balance_after REAL NOT NULL,
                admin_id INTEGER,
                telegram_charge_id TEXT,
                reason TEXT,
                created_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS paybot_pending (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                type TEXT NOT NULL,
                amount_uzs REAL,
                amount_stars REAL,
                receipt_file_id TEXT,
                receipt_message_id INTEGER,
                status TEXT DEFAULT 'pending',
                admin_id INTEGER,
                created_at REAL NOT NULL,
                resolved_at REAL
            );

            CREATE TABLE IF NOT EXISTS paybot_methods (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                address TEXT NOT NULL,
                holder_note TEXT,
                enabled INTEGER DEFAULT 1,
                created_at REAL NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_paybot_tx_user ON paybot_transactions(user_id);
            CREATE INDEX IF NOT EXISTS idx_paybot_tx_created ON paybot_transactions(created_at);
            CREATE INDEX IF NOT EXISTS idx_paybot_pending_status ON paybot_pending(status);
            CREATE INDEX IF NOT EXISTS idx_paybot_methods_enabled ON paybot_methods(enabled);
        """)
        conn.commit()
    finally:
        conn.close()


_init_db()


# ===================== Settings Helpers =====================

def _get_setting(key: str, default: Any = None) -> Any:
    """Get setting value."""
    conn = _get_db()
    try:
        row = conn.execute("SELECT value FROM paybot_settings WHERE key = ?", (key,)).fetchone()
        if row:
            try:
                return json.loads(row["value"])
            except:
                return row["value"]
        return default
    finally:
        conn.close()


def _set_setting(key: str, value: Any) -> bool:
    """Set setting value."""
    conn = _get_db()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO paybot_settings (key, value) VALUES (?, ?)",
            (key, json.dumps(value))
        )
        conn.commit()
        return True
    except Exception as e:
        logger.error(f"paybot setting save failed {key}: {e}")
        return False
    finally:
        conn.close()


def get_paybot_token() -> str:
    return _get_setting("paybot_token", "")


def get_paybot_username() -> str:
    return _get_setting("paybot_username", "")


def get_card_number() -> str:
    return _get_setting("card_number", "")


def get_card_holder() -> str:
    return _get_setting("card_holder", "")


def get_star_rate_uzs() -> float:
    return float(_get_setting("star_rate_uzs", 250))


def get_commission_percent() -> float:
    return float(_get_setting("commission_percent", 0))


def get_pay_log_chat_id() -> int:
    """Get Pay Log group chat ID."""
    return int(_get_setting("pay_log_chat_id", 0))


def get_pay_log_topic_id() -> int:
    """Get Pay Log topic ID (for forum groups)."""
    return int(_get_setting("pay_log_topic_id", 0))


def set_pay_log_group(chat_id: int, topic_id: int = 0) -> bool:
    """Set Pay Log group binding."""
    _set_setting("pay_log_chat_id", chat_id)
    _set_setting("pay_log_topic_id", topic_id)
    return True


def clear_pay_log_group() -> bool:
    """Remove Pay Log group binding."""
    _set_setting("pay_log_chat_id", 0)
    _set_setting("pay_log_topic_id", 0)
    return True


def set_paybot_settings(token: str = None, username: str = None, card_number: str = None,
                        card_holder: str = None, star_rate_uzs: float = None,
                        commission_percent: float = None) -> bool:
    """Update paybot settings."""
    updates = {}
    if token is not None:
        updates["paybot_token"] = token
    if username is not None:
        updates["paybot_username"] = username
    if card_number is not None:
        updates["card_number"] = card_number
    if card_holder is not None:
        updates["card_holder"] = card_holder
    if star_rate_uzs is not None:
        updates["star_rate_uzs"] = star_rate_uzs
    if commission_percent is not None:
        updates["commission_percent"] = commission_percent

    for key, value in updates.items():
        if not _set_setting(key, value):
            return False
    return True


# ===================== Payment Methods =====================

def get_payment_methods(enabled_only: bool = False) -> List[Dict[str, Any]]:
    """Get all payment methods."""
    conn = _get_db()
    try:
        if enabled_only:
            rows = conn.execute(
                "SELECT * FROM paybot_methods WHERE enabled = 1 ORDER BY id"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM paybot_methods ORDER BY id"
            ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def get_payment_method(method_id: int) -> Optional[Dict[str, Any]]:
    """Get single payment method by ID."""
    conn = _get_db()
    try:
        row = conn.execute("SELECT * FROM paybot_methods WHERE id = ?", (method_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def add_payment_method(title: str, address: str, holder_note: str = "") -> Optional[int]:
    """Add new payment method. Returns method ID or None."""
    conn = _get_db()
    try:
        cursor = conn.execute(
            "INSERT INTO paybot_methods (title, address, holder_note, enabled, created_at) VALUES (?, ?, ?, 1, ?)",
            (title, address, holder_note, time.time())
        )
        conn.commit()
        return cursor.lastrowid
    except Exception as e:
        logger.error(f"paybot method add failed: {e}")
        return None
    finally:
        conn.close()


def update_payment_method(method_id: int, title: str = None, address: str = None,
                         holder_note: str = None, enabled: bool = None) -> bool:
    """Update payment method fields."""
    conn = _get_db()
    try:
        updates = []
        params = []
        if title is not None:
            updates.append("title = ?")
            params.append(title)
        if address is not None:
            updates.append("address = ?")
            params.append(address)
        if holder_note is not None:
            updates.append("holder_note = ?")
            params.append(holder_note)
        if enabled is not None:
            updates.append("enabled = ?")
            params.append(1 if enabled else 0)

        if not updates:
            return False

        params.append(method_id)
        conn.execute(
            f"UPDATE paybot_methods SET {', '.join(updates)} WHERE id = ?",
            params
        )
        conn.commit()
        return True
    except Exception as e:
        logger.error(f"paybot method update failed: {e}")
        return False
    finally:
        conn.close()


def delete_payment_method(method_id: int) -> bool:
    """Delete payment method."""
    conn = _get_db()
    try:
        conn.execute("DELETE FROM paybot_methods WHERE id = ?", (method_id,))
        conn.commit()
        return True
    except Exception as e:
        logger.error(f"paybot method delete failed: {e}")
        return False
    finally:
        conn.close()


def toggle_payment_method(method_id: int) -> bool:
    """Toggle payment method enabled status."""
    method = get_payment_method(method_id)
    if not method:
        return False
    return update_payment_method(method_id, enabled=not method.get("enabled", False))


# ===================== Balance Helpers =====================

def get_balance(user_id: int) -> float:
    """Get user's PayBalance in stars."""
    conn = _get_db()
    try:
        row = conn.execute("SELECT balance_stars FROM paybot_balances WHERE user_id = ?", (user_id,)).fetchone()
        return float(row["balance_stars"]) if row else 0.0
    finally:
        conn.close()


def _update_balance(user_id: int, amount: float) -> Tuple[float, float]:
    """Update balance and return (before, after)."""
    conn = _get_db()
    try:
        # Get current balance
        row = conn.execute("SELECT balance_stars FROM paybot_balances WHERE user_id = ?", (user_id,)).fetchone()
        before = float(row["balance_stars"]) if row else 0.0
        after = before + amount

        conn.execute(
            "INSERT OR REPLACE INTO paybot_balances (user_id, balance_stars, updated_at) VALUES (?, ?, ?)",
            (user_id, after, time.time())
        )
        conn.commit()
        return before, after
    finally:
        conn.close()


def add_balance(user_id: int, amount_stars: float, source: str, admin_id: int = None,
                telegram_charge_id: str = None, reason: str = None) -> Tuple[float, float, int]:
    """Add stars to balance and log transaction. Returns (before, after, tx_id)."""
    before, after = _update_balance(user_id, amount_stars)

    conn = _get_db()
    try:
        cursor = conn.execute(
            """INSERT INTO paybot_transactions
               (user_id, source, amount_stars, balance_before, balance_after, admin_id, telegram_charge_id, reason, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (user_id, source, amount_stars, before, after, admin_id, telegram_charge_id, reason, time.time())
        )
        conn.commit()
        tx_id = cursor.lastrowid

        # Send receipt to log group (async, non-blocking)
        tx_data = {
            "tx_id": tx_id,
            "user_id": user_id,
            "source": source,
            "amount_stars": amount_stars,
            "balance_before": before,
            "balance_after": after,
            "admin_id": admin_id,
            "reason": reason,
            "created_at": time.time(),
        }
        asyncio.create_task(_send_receipt_async(tx_data))

        return before, after, tx_id
    finally:
        conn.close()


async def _send_receipt_async(tx_data: Dict[str, Any]):
    """Send transaction receipt asynchronously."""
    try:
        # Get user info for display
        user_name = ""
        username = ""
        try:
            from database import get_known_user
            user_info = await get_known_user(tx_data["user_id"])
            if user_info:
                user_name = user_info.get("first_name", "")
                username = user_info.get("username", "")
        except Exception:
            pass

        # Use paybot client if available, otherwise try main bot client
        client = _paybot_client
        if not client or not client.is_connected:
            try:
                import config
                client = config.bot_client
            except Exception:
                pass

        if client:
            await send_transaction_receipt(client, tx_data, user_name, username)
    except Exception as e:
        logger.debug(f"Receipt send error: {e}")


def deduct_balance(user_id: int, amount_stars: float, source: str, admin_id: int = None,
                   reason: str = None) -> Tuple[float, float, int]:
    """Deduct stars from balance and log transaction. Returns (before, after, tx_id)."""
    before, after = _update_balance(user_id, -amount_stars)

    conn = _get_db()
    try:
        cursor = conn.execute(
            """INSERT INTO paybot_transactions
               (user_id, source, amount_stars, balance_before, balance_after, admin_id, telegram_charge_id, reason, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (user_id, source, -amount_stars, before, after, admin_id, None, reason, time.time())
        )
        conn.commit()
        tx_id = cursor.lastrowid

        # Send receipt to log group (async, non-blocking)
        tx_data = {
            "tx_id": tx_id,
            "user_id": user_id,
            "source": source,
            "amount_stars": -amount_stars,
            "balance_before": before,
            "balance_after": after,
            "admin_id": admin_id,
            "reason": reason,
            "created_at": time.time(),
        }
        asyncio.create_task(_send_receipt_async(tx_data))

        return before, after, tx_id
    finally:
        conn.close()


def get_transactions(user_id: int = None, limit: int = 50, offset: int = 0) -> List[Dict]:
    """Get transactions, optionally filtered by user."""
    conn = _get_db()
    try:
        if user_id:
            rows = conn.execute(
                """SELECT * FROM paybot_transactions WHERE user_id = ?
                   ORDER BY created_at DESC LIMIT ? OFFSET ?""",
                (user_id, limit, offset)
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT * FROM paybot_transactions
                   ORDER BY created_at DESC LIMIT ? OFFSET ?""",
                (limit, offset)
            ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_transaction_stats() -> Dict[str, Any]:
    """Get aggregate transaction statistics."""
    conn = _get_db()
    try:
        # Inflows by source
        inflows = conn.execute(
            """SELECT source, SUM(amount_stars) as total, COUNT(*) as count
               FROM paybot_transactions WHERE amount_stars > 0
               GROUP BY source"""
        ).fetchall()

        # Outflows
        outflows = conn.execute(
            """SELECT SUM(ABS(amount_stars)) as total, COUNT(*) as count
               FROM paybot_transactions WHERE amount_stars < 0"""
        ).fetchone()

        # Pending checks
        pending = conn.execute(
            "SELECT COUNT(*) as count FROM paybot_pending WHERE status = 'pending'"
        ).fetchone()

        # Total balance
        total_balance = conn.execute(
            "SELECT SUM(balance_stars) as total FROM paybot_balances"
        ).fetchone()

        return {
            "inflows": {r["source"]: {"total": r["total"], "count": r["count"]} for r in inflows},
            "total_spent": outflows["total"] if outflows else 0,
            "total_spent_count": outflows["count"] if outflows else 0,
            "pending_checks": pending["count"] if pending else 0,
            "total_balance": total_balance["total"] if total_balance else 0,
        }
    finally:
        conn.close()


# ===================== Transaction Receipt Logging =====================

_SOURCE_TAGS = {
    "card": "#KARTA",
    "stars": "#STARS",
    "gift": "#GIFT",
    "plan_purchase": "#XARID",
    "admin_adjust": "#ADMIN_ADJUST",
    "refund": "#REFUND",
}


async def send_transaction_receipt(client: Client, tx: Dict[str, Any], user_name: str = "", username: str = ""):
    """Send structured receipt to Pay Log group with searchable hashtags."""
    chat_id = get_pay_log_chat_id()
    if not chat_id:
        return

    topic_id = get_pay_log_topic_id()

    tx_id = tx.get("tx_id", 0)
    user_id = tx.get("user_id", 0)
    source = tx.get("source", "unknown")
    amount = tx.get("amount_stars", 0)
    before = tx.get("balance_before", 0)
    after = tx.get("balance_after", 0)
    admin_id = tx.get("admin_id")
    created_at = tx.get("created_at", time.time())

    # Build receipt text
    source_tag = _SOURCE_TAGS.get(source, f"#{source.upper()}")
    amount_sign = "+" if amount > 0 else ""
    timestamp = datetime.fromtimestamp(created_at).strftime("%d.%m.%Y %H:%M:%S")

    user_display = user_name or f"User {user_id}"
    if username:
        user_display += f" (@{username})"

    lines = [
        f"💳 **VentoPay Tranzaksiya**\n",
        f"🆔 `#TX_{tx_id}` | 👤 `#ID_{user_id}` | {source_tag}\n",
        f"👤 **Foydalanuvchi:** {user_display}\n",
        f"💰 **Miqdor:** `{amount_sign}{amount:.2f}` ⭐\n",
        f"📊 **Balans:** `{before:.2f}` ➔ `{after:.2f}` ⭐\n",
    ]

    if admin_id:
        lines.append(f"👑 **Admin:** `{admin_id}`\n")

    if tx.get("reason"):
        lines.append(f"📝 **Sabab:** {tx['reason']}\n")

    lines.append(f"🕐 **Vaqt:** {timestamp}")

    text = "\n".join(lines)

    try:
        send_kwargs = {"chat_id": chat_id, "text": text}
        if topic_id:
            send_kwargs["message_thread_id"] = topic_id
        await client.send_message(**send_kwargs)
    except Exception as e:
        logger.warning(f"PayBot receipt send failed: {e}")


# ===================== Pending Payments =====================

def create_pending_payment(user_id: int, ptype: str, amount_uzs: float = None,
                           amount_stars: float = None, receipt_file_id: str = None,
                           receipt_message_id: int = None) -> int:
    """Create pending payment record."""
    conn = _get_db()
    try:
        cursor = conn.execute(
            """INSERT INTO paybot_pending
               (user_id, type, amount_uzs, amount_stars, receipt_file_id, receipt_message_id, status, created_at)
               VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)""",
            (user_id, ptype, amount_uzs, amount_stars, receipt_file_id, receipt_message_id, time.time())
        )
        conn.commit()
        return cursor.lastrowid
    finally:
        conn.close()


def get_pending_payments(status: str = "pending", limit: int = 50) -> List[Dict]:
    """Get pending payments."""
    conn = _get_db()
    try:
        rows = conn.execute(
            """SELECT * FROM paybot_pending WHERE status = ?
               ORDER BY created_at DESC LIMIT ?""",
            (status, limit)
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def resolve_pending_payment(payment_id: int, admin_id: int, approve: bool) -> bool:
    """Approve or reject pending payment."""
    conn = _get_db()
    try:
        row = conn.execute("SELECT * FROM paybot_pending WHERE id = ?", (payment_id,)).fetchone()
        if not row or row["status"] != "pending":
            return False

        new_status = "approved" if approve else "rejected"
        conn.execute(
            "UPDATE paybot_pending SET status = ?, admin_id = ?, resolved_at = ? WHERE id = ?",
            (new_status, admin_id, time.time(), payment_id)
        )
        conn.commit()
        return True
    finally:
        conn.close()


def get_pending_payment(payment_id: int) -> Optional[Dict]:
    """Get single pending payment."""
    conn = _get_db()
    try:
        row = conn.execute("SELECT * FROM paybot_pending WHERE id = ?", (payment_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


# ===================== PayBot Client Management =====================

_paybot_client: Optional[Client] = None
_paybot_task: Optional[asyncio.Task] = None
_paybot_user_id: Optional[int] = None


def get_paybot_client() -> Optional[Client]:
    """Get current PayBot client instance."""
    return _paybot_client


async def start_paybot(token: str = None, username: str = None) -> bool:
    """Start or hot-swap PayBot client."""
    global _paybot_client, _paybot_task, _paybot_user_id

    # Stop existing if running
    if _paybot_client and _paybot_client.is_connected:
        try:
            await _paybot_client.stop()
        except Exception:
            pass
        _paybot_client = None

    if _paybot_task and not _paybot_task.done():
        _paybot_task.cancel()
        try:
            await _paybot_task
        except asyncio.CancelledError:
            pass
        _paybot_task = None

    # Get token
    if token is None:
        token = get_paybot_token()
    if not token:
        logger.warning("PayBot token not set")
        return False

    # Update settings if provided
    if username:
        set_paybot_settings(username=username)

    try:
        # Create new client
        _paybot_client = Client(
            "paybot_session",
            api_id=6,  # Bot API ID
            api_hash="eb06d4abfb49dc3eeb1aeb98ae0f581e",  # Bot API hash
            bot_token=token,
            workdir=os.path.dirname(_DB_PATH)
        )

        # Register handlers
        _register_paybot_handlers(_paybot_client)

        # Start client
        await _paybot_client.start()

        # Get bot info
        me = await _paybot_client.get_me()
        _paybot_user_id = me.id

        # Update username if changed
        if me.username:
            set_paybot_settings(username=me.username)

        logger.info(f"PayBot started: @{me.username} (ID: {me.id})")
        return True

    except Exception as e:
        logger.error(f"PayBot start failed: {e}")
        _paybot_client = None
        return False


async def stop_paybot() -> bool:
    """Stop PayBot client."""
    global _paybot_client, _paybot_task, _paybot_user_id

    if _paybot_client and _paybot_client.is_connected:
        try:
            await _paybot_client.stop()
        except Exception as e:
            logger.warning(f"PayBot stop error: {e}")

    _paybot_client = None
    _paybot_user_id = None

    if _paybot_task and not _paybot_task.done():
        _paybot_task.cancel()
        try:
            await _paybot_task
        except asyncio.CancelledError:
            pass
        _paybot_task = None

    logger.info("PayBot stopped")
    return True


async def restart_paybot() -> bool:
    """Restart PayBot with current settings."""
    return await start_paybot()


def is_paybot_running() -> bool:
    """Check if PayBot is running."""
    return _paybot_client is not None and _paybot_client.is_connected


# ===================== PayBot Handlers =====================

def _register_paybot_handlers(client: Client):
    """Register all PayBot handlers."""

    @client.on_message(filters.command("start") & filters.private)
    async def paybot_start(client: Client, message: Message):
        """Handle /start command."""
        user_id = message.from_user.id
        balance = get_balance(user_id)

        text = (
            f"💳 **VentoPay**\n\n"
            f"💰 **PayBalance:** `{balance:.2f}` ⭐\n\n"
            f"Quyidagi amallardan birini tanlang:"
        )

        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("💳 Karta orqali to'ldirish", callback_data="paybot_card_topup")],
            [InlineKeyboardButton("⭐️ Telegram Stars orqali to'ldirish", callback_data="paybot_stars_topup")],
            [InlineKeyboardButton("🎁 Gift yuborish (Avto-Stars)", callback_data="paybot_gift_info")],
            [InlineKeyboardButton("💎 Tarif / NoAds sotib olish", callback_data="paybot_buy_plan")],
            [InlineKeyboardButton("📜 Mening tarixim", callback_data="paybot_history")],
        ])

        await message.reply_text(text, reply_markup=keyboard)

    @client.on_callback_query(filters.regex(r"^paybot_card_topup$"))
    async def paybot_card_topup_callback(client: Client, cq: CallbackQuery):
        """Show payment methods for top-up."""
        methods = get_payment_methods(enabled_only=True)
        rate = get_star_rate_uzs()

        if not methods:
            # Fallback to legacy card settings
            card_number = get_card_number()
            card_holder = get_card_holder()
            text = (
                f"💳 **Karta orqali to'ldirish**\n\n"
                f"💳 **Karta raqami:** `{card_number}`\n"
                f"👤 **Egasi:** {card_holder}\n"
                f"💱 **Kurs:** 1⭐ = {rate} UZS\n\n"
                f"1. Kerakli summani kartaga o'tkazing\n"
                f"2. Chek rasmini yuboring\n"
                f"3. Admin tasdiqlagach, balansingiz to'ldiriladi"
            )
            keyboard = InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 Orqaga", callback_data="paybot_back")],
            ])
            await cq.message.edit_text(text, reply_markup=keyboard)
            await cq.answer()
            return

        # Show payment methods as buttons
        text = (
            f"💳 **To'lov usulini tanlang**\n\n"
            f"💱 **Kurs:** 1⭐ = {rate} UZS\n\n"
            f"Kerakli usulni bosing:"
        )

        buttons = []
        for method in methods:
            method_id = method["id"]
            title = method["title"]
            buttons.append([InlineKeyboardButton(title, callback_data=f"paybot_method_{method_id}")])

        buttons.append([InlineKeyboardButton("🔙 Orqaga", callback_data="paybot_back")])
        keyboard = InlineKeyboardMarkup(buttons)

        await cq.message.edit_text(text, reply_markup=keyboard)
        await cq.answer()

    @client.on_callback_query(filters.regex(r"^paybot_method_(\d+)$"))
    async def paybot_method_callback(client: Client, cq: CallbackQuery):
        """Show specific payment method details."""
        method_id = int(cq.matches[0].group(1))
        method = get_payment_method(method_id)

        if not method or not method.get("enabled"):
            await cq.answer("❌ Usul topilmadi yoki o'chirilgan", show_alert=True)
            return

        rate = get_star_rate_uzs()
        title = method["title"]
        address = method["address"]
        holder_note = method.get("holder_note", "")

        text = (
            f"💳 **{title}**\n\n"
            f"💳 **Manzil/Raqam:** `{address}`\n"
        )
        if holder_note:
            text += f"👤 **Ega/Izoh:** {holder_note}\n"
        text += (
            f"💱 **Kurs:** 1⭐ = {rate} UZS\n\n"
            f"1. Kerakli summani o'tkazing\n"
            f"2. Chek rasmini yuboring\n"
            f"3. Admin tasdiqlagach, balansingiz to'ldiriladi"
        )

        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("📸 Chek yuborish", callback_data=f"paybot_send_receipt_{method_id}")],
            [InlineKeyboardButton("🔙 Orqaga", callback_data="paybot_card_topup")],
        ])

        await cq.message.edit_text(text, reply_markup=keyboard)
        await cq.answer()

    @client.on_callback_query(filters.regex(r"^paybot_stars_topup$"))
    async def paybot_stars_topup_callback(client: Client, cq: CallbackQuery):
        """Show stars top-up options."""
        text = (
            f"⭐️ **Telegram Stars orqali to'ldirish**\n\n"
            f"Kerakli Stars miqdorini tanlang yoki qo'lda kiriting:"
        )

        keyboard = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("10⭐", callback_data="paybot_stars_10"),
                InlineKeyboardButton("25⭐", callback_data="paybot_stars_25"),
                InlineKeyboardButton("50⭐", callback_data="paybot_stars_50"),
                InlineKeyboardButton("100⭐", callback_data="paybot_stars_100"),
            ],
            [InlineKeyboardButton("🔙 Orqaga", callback_data="paybot_back")],
        ])

        await cq.message.edit_text(text, reply_markup=keyboard)
        await cq.answer()

    @client.on_callback_query(filters.regex(r"^paybot_stars_(\d+)$"))
    async def paybot_stars_amount_callback(client: Client, cq: CallbackQuery):
        """Handle stars amount selection."""
        amount = int(cq.matches[0].group(1))
        user_id = cq.from_user.id

        # Create invoice
        try:
            await client.send_invoice(
                cq.from_user.id,
                title=f"VentoPay - {amount}⭐",
                description=f"PayBalance to'ldirish: {amount} Telegram Stars",
                invoice_payload=f"paybot_topup_{user_id}_{amount}",
                provider_token="",  # Stars don't need provider token
                currency="XTR",
                prices=[LabeledPrice(f"{amount} Stars", amount)],
            )
            await cq.answer("✅ Invoice yuborildi!")
        except Exception as e:
            logger.error(f"PayBot invoice failed: {e}")
            await cq.answer("❌ Invoice yuborishda xatolik", show_alert=True)

    @client.on_callback_query(filters.regex(r"^paybot_gift_info$"))
    async def paybot_gift_info_callback(client: Client, cq: CallbackQuery):
        """Show gift info."""
        text = (
            f"🎁 **Gift yuborish (Avto-Stars)**\n\n"
            f"Telegram'da gift yuboring - u avtomatik ravishda\n"
            f"PayBalance'ga aylantiriladi!\n\n"
            f"⭐ Har bir gift yulduzi = 1⭐ PayBalance"
        )

        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Orqaga", callback_data="paybot_back")],
        ])

        await cq.message.edit_text(text, reply_markup=keyboard)
        await cq.answer()

    @client.on_callback_query(filters.regex(r"^paybot_buy_plan$"))
    async def paybot_buy_plan_callback(client: Client, cq: CallbackQuery):
        """Show plan purchase options."""
        # Get plans from database
        try:
            from database import get_plan_configs
            plans = await get_plan_configs()
        except Exception:
            plans = []

        # Get NoAds price
        try:
            from database import get_noads_price
            noads_price = await get_noads_price()
        except Exception:
            noads_price = 0

        balance = get_balance(cq.from_user.id)

        text = f"💎 **Tarif / NoAds sotib olish**\n\n💰 **PayBalance:** `{balance:.2f}` ⭐\n\n"

        keyboard_buttons = []

        # Add plan buttons
        for plan in plans:
            if plan.get("enabled", True):
                name = plan.get("name", "Plan")
                price = plan.get("price_stars", 0)
                plan_id = plan.get("id", name.lower())
                keyboard_buttons.append([
                    InlineKeyboardButton(f"{name} - {price}⭐", callback_data=f"paybot_plan_{plan_id}")
                ])

        # Add NoAds button
        if noads_price > 0:
            keyboard_buttons.append([
                InlineKeyboardButton(f"NoAds - {noads_price}⭐", callback_data="paybot_plan_noads")
            ])

        keyboard_buttons.append([InlineKeyboardButton("🔙 Orqaga", callback_data="paybot_back")])

        await cq.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard_buttons))
        await cq.answer()

    @client.on_callback_query(filters.regex(r"^paybot_plan_(\w+)$"))
    async def paybot_plan_purchase_callback(client: Client, cq: CallbackQuery):
        """Handle plan purchase."""
        plan_id = cq.matches[0].group(1)
        user_id = cq.from_user.id

        # Get plan details
        try:
            from database import get_plan_configs, get_noads_price
            plans = await get_plan_configs()
        except Exception:
            plans = []

        # Find plan
        plan = None
        price = 0
        plan_name = ""

        if plan_id == "noads":
            try:
                price = await get_noads_price()
                plan_name = "NoAds"
            except Exception:
                price = 0
        else:
            for p in plans:
                if p.get("id", p.get("name", "").lower()) == plan_id:
                    plan = p
                    price = p.get("price_stars", 0)
                    plan_name = p.get("name", plan_id)
                    break

        if price <= 0:
            await cq.answer("❌ Narx topilmadi", show_alert=True)
            return

        # Check balance
        balance = get_balance(user_id)
        if balance < price:
            await cq.answer(f"❌ Balans yetarli emas! Kerak: {price}⭐, Mavjud: {balance:.2f}⭐", show_alert=True)
            return

        # Deduct balance
        try:
            before, after, tx_id = deduct_balance(user_id, price, "plan_purchase", reason=f"Plan: {plan_name}")
        except Exception as e:
            logger.error(f"PayBot plan purchase failed: {e}")
            await cq.answer("❌ Xatolik yuz berdi", show_alert=True)
            return

        # Activate plan
        try:
            if plan_id == "noads":
                from database import grant_noads
                await grant_noads(user_id, days=30)
            else:
                from database import grant_plan
                await grant_plan(user_id, plan_id, days=30)
        except Exception as e:
            logger.error(f"PayBot plan activation failed: {e}")
            # Refund on failure
            add_balance(user_id, price, "refund", reason=f"Plan activation failed: {plan_name}")
            await cq.answer("❌ Plan faollashtirishda xatolik. Pul qaytarildi.", show_alert=True)
            return

        await cq.answer(f"✅ {plan_name} faollashtirildi!", show_alert=True)

        # Show success message
        text = (
            f"✅ **{plan_name} muvaffaqiyatli sotib olindi!**\n\n"
            f"💰 To'langan: `{price}` ⭐\n"
            f"💳 Qoldiq: `{after:.2f}` ⭐\n"
            f"🆔 TX: `#{tx_id}`"
        )

        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Bosh menyu", callback_data="paybot_back")],
        ])

        await cq.message.edit_text(text, reply_markup=keyboard)

    @client.on_callback_query(filters.regex(r"^paybot_history$"))
    async def paybot_history_callback(client: Client, cq: CallbackQuery):
        """Show transaction history."""
        user_id = cq.from_user.id
        txs = get_transactions(user_id=user_id, limit=20)

        if not txs:
            text = "📜 **Mening tarixim**\n\nHozircha tranzaksiyalar yo'q."
        else:
            text = "📜 **Mening tarixim**\n\n"
            for tx in txs[:10]:
                tx_id = tx["tx_id"]
                source = tx["source"]
                amount = tx["amount_stars"]
                created = datetime.fromtimestamp(tx["created_at"]).strftime("%d.%m %H:%M")
                sign = "+" if amount > 0 else ""
                text += f"`#{tx_id}` {sign}{amount:.2f}⭐ [{source}] {created}\n"

        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Orqaga", callback_data="paybot_back")],
        ])

        await cq.message.edit_text(text, reply_markup=keyboard)
        await cq.answer()

    @client.on_callback_query(filters.regex(r"^paybot_back$"))
    async def paybot_back_callback(client: Client, cq: CallbackQuery):
        """Go back to main menu."""
        user_id = cq.from_user.id
        balance = get_balance(user_id)

        text = (
            f"💳 **VentoPay**\n\n"
            f"💰 **PayBalance:** `{balance:.2f}` ⭐\n\n"
            f"Quyidagi amallardan birini tanlang:"
        )

        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("💳 Karta orqali to'ldirish", callback_data="paybot_card_topup")],
            [InlineKeyboardButton("⭐️ Telegram Stars orqali to'ldirish", callback_data="paybot_stars_topup")],
            [InlineKeyboardButton("🎁 Gift yuborish (Avto-Stars)", callback_data="paybot_gift_info")],
            [InlineKeyboardButton("💎 Tarif / NoAds sotib olish", callback_data="paybot_buy_plan")],
            [InlineKeyboardButton("📜 Mening tarixim", callback_data="paybot_history")],
        ])

        await cq.message.edit_text(text, reply_markup=keyboard)
        await cq.answer()

    # Handle successful payments
    @client.on_pre_checkout_query()
    async def paybot_pre_checkout(client: Client, query: PreCheckoutQuery):
        """Handle pre-checkout for Stars payments."""
        try:
            await client.answer_pre_checkout_query(query.id, ok=True)
        except Exception as e:
            logger.error(f"PayBot pre-checkout failed: {e}")

    @client.on_message(filters.successful_payment)
    async def paybot_successful_payment(client: Client, message: Message):
        """Handle successful Stars payment."""
        try:
            user_id = message.from_user.id
            payment = message.successful_payment

            # Parse payload: paybot_topup_{user_id}_{amount}
            payload = payment.invoice_payload
            parts = payload.split("_")

            if len(parts) >= 4 and parts[0] == "paybot" and parts[1] == "topup":
                amount = int(parts[3])
                charge_id = payment.telegram_payment_charge_id

                # Add to balance
                before, after, tx_id = add_balance(
                    user_id, amount, "stars",
                    telegram_charge_id=charge_id,
                    reason="Telegram Stars top-up"
                )

                # Send confirmation
                await message.reply_text(
                    f"✅ **To'lov muvaffaqiyatli!**\n\n"
                    f"💰 Qo'shilgan: `{amount}` ⭐\n"
                    f"💳 Yangi balans: `{after:.2f}` ⭐\n"
                    f"🆔 TX: `#{tx_id}`"
                )

                logger.info(f"PayBot stars topup: user={user_id}, amount={amount}, tx={tx_id}")

        except Exception as e:
            logger.error(f"PayBot successful_payment error: {e}")

    # Handle gift messages (service messages with gift)
    @client.on_message(filters.service)
    async def paybot_gift_handler(client: Client, message: Message):
        """Handle incoming gifts - convert to PayBalance."""
        try:
            # Check if this is a gift message
            if not hasattr(message, "gift") or not message.gift:
                return

            gift = message.gift
            star_count = getattr(gift, "star_count", 0)

            if star_count <= 0:
                return

            user_id = message.from_user.id if message.from_user else None
            if not user_id:
                return

            # Add to balance
            before, after, tx_id = add_balance(
                user_id, star_count, "gift",
                reason=f"Gift: {getattr(gift, 'title', 'Unknown')}"
            )

            # Send confirmation
            await message.reply_text(
                f"🎁 **Gift qabul qilindi!**\n\n"
                f"⭐ Qiymati: `{star_count}` ⭐\n"
                f"💳 Yangi balans: `{after:.2f}` ⭐\n"
                f"🆔 TX: `#{tx_id}`"
            )

            logger.info(f"PayBot gift received: user={user_id}, stars={star_count}, tx={tx_id}")

        except Exception as e:
            logger.debug(f"PayBot gift handler error: {e}")

    # Handle receipt upload for specific payment method
    @client.on_callback_query(filters.regex(r"^paybot_send_receipt_(\d+)$"))
    async def paybot_send_receipt_callback(client: Client, cq: CallbackQuery):
        """Prompt user to send receipt for specific payment method."""
        method_id = int(cq.matches[0].group(1))
        method = get_payment_method(method_id)

        if not method or not method.get("enabled"):
            await cq.answer("❌ Usul topilmadi", show_alert=True)
            return

        # Store method_id in user state for receipt handler
        try:
            from plugins.menu import user_states
            user_states[cq.from_user.id] = f"paybot_receipt_{method_id}"
        except Exception:
            pass

        await cq.message.edit_text(
            f"📸 **{method['title']} orqali to'lov**\n\n"
            f"Chek rasmini yuboring (foto yoki fayl):",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("❌ Bekor qilish", callback_data="paybot_card_topup")],
            ])
        )
        await cq.answer()

    # Handle card top-up receipts (photos/documents)
    @client.on_message(filters.photo | filters.document)
    async def paybot_receipt_handler(client: Client, message: Message):
        """Handle receipt uploads for card top-up."""
        try:
            user_id = message.from_user.id

            # Check if user has pending receipt state
            method_id = None
            try:
                from plugins.menu import user_states
                state = user_states.get(user_id, "")
                if state.startswith("paybot_receipt_"):
                    method_id = int(state.split("_")[-1])
                    user_states.pop(user_id, None)
            except Exception:
                pass

            # Get file_id
            if message.photo:
                file_id = message.photo.file_id
            elif message.document:
                file_id = message.document.file_id
            else:
                return

            # Get method title for notification
            method_title = "Karta"
            if method_id:
                method = get_payment_method(method_id)
                if method:
                    method_title = method["title"]

            # Create pending payment
            payment_id = create_pending_payment(
                user_id=user_id,
                ptype="card",
                receipt_file_id=file_id,
                receipt_message_id=message.id
            )

            # Notify user
            await message.reply_text(
                f"📸 **Chek qabul qilindi!**\n\n"
                f"💳 Usul: {method_title}\n"
                f"🆔 ID: `#{payment_id}`\n"
                f"⏳ Admin tasdiqlashini kuting..."
            )

            # Notify admins
            try:
                from database import get_all_admins
                admins = await get_all_admins()
                for admin in admins:
                    if admin.get("can_manage_paybot", False):
                        admin_id = admin["user_id"]
                        try:
                            await client.send_message(
                                admin_id,
                                f"💳 **Yangi to'lov so'rovi**\n\n"
                                f"👤 User: `{user_id}`\n"
                                f"💳 Usul: {method_title}\n"
                                f"🆔 Payment ID: `#{payment_id}`\n"
                                f"📸 Chek yuborildi",
                                reply_markup=InlineKeyboardMarkup([
                                    [
                                        InlineKeyboardButton("✅ Tasdiqlash", callback_data=f"paybot_approve_{payment_id}"),
                                        InlineKeyboardButton("❌ Rad etish", callback_data=f"paybot_reject_{payment_id}"),
                                    ]
                                ])
                            )
                        except Exception:
                            pass
            except Exception as e:
                logger.error(f"PayBot admin notification failed: {e}")

        except Exception as e:
            logger.error(f"PayBot receipt handler error: {e}")

    # Handle /setpaylog command (works in groups/topics)
    @client.on_message(filters.command("setpaylog"))
    async def paybot_setpaylog_handler(client: Client, message: Message):
        """Bind current chat as Pay Log group."""
        user_id = message.from_user.id

        # Check admin permission
        try:
            from config import can_manage_paylog
            if not await can_manage_paylog(user_id):
                await message.reply_text("❌ Ruxsat yo'q! Faqat `can_manage_paylog` huquqiga ega adminlar ishlata oladi.")
                return
        except Exception as e:
            logger.error(f"setpaylog permission check failed: {e}")
            await message.reply_text("❌ Ruxsat tekshirishda xatolik")
            return

        chat_id = message.chat.id
        topic_id = getattr(message, "message_thread_id", 0) or 0

        # Bind the group
        set_pay_log_group(chat_id, topic_id)

        topic_info = f" (Topic: `{topic_id}`)" if topic_id else ""
        await message.reply_text(
            f"✅ **Pay Log guruhi bog'landi!**\n\n"
            f"📢 **Chat ID:** `{chat_id}`{topic_info}\n"
            f"🔍 Endi barcha tranzaksiyalar bu yerga yuboriladi.\n\n"
            f"Qidirish uchun: `#TX_123`, `#ID_456789`, `#KARTA`, `#STARS` va h.k."
        )

        logger.info(f"Pay Log group bound: chat_id={chat_id}, topic_id={topic_id}, by={user_id}")

    # Handle /clearpaylog command
    @client.on_message(filters.command("clearpaylog"))
    async def paybot_clearpaylog_handler(client: Client, message: Message):
        """Remove Pay Log group binding."""
        user_id = message.from_user.id

        # Check admin permission
        try:
            from config import can_manage_paylog
            if not await can_manage_paylog(user_id):
                await message.reply_text("❌ Ruxsat yo'q! Faqat `can_manage_paylog` huquqiga ega adminlar ishlata oladi.")
                return
        except Exception as e:
            logger.error(f"clearpaylog permission check failed: {e}")
            await message.reply_text("❌ Ruxsat tekshirishda xatolik")
            return

        clear_pay_log_group()
        await message.reply_text("✅ **Pay Log guruhi o'chirildi!** Tranzaksiya loglari endi yuborilmaydi.")
        logger.info(f"Pay Log group cleared by={user_id}")

    # Admin approval callbacks
    @client.on_callback_query(filters.regex(r"^paybot_approve_(\d+)$"))
    async def paybot_approve_callback(client: Client, cq: CallbackQuery):
        """Approve pending card payment."""
        payment_id = int(cq.matches[0].group(1))
        admin_id = cq.from_user.id

        # Check admin permission
        try:
            from database import get_admin_info
            admin_info = await get_admin_info(admin_id)
            if not admin_info or not admin_info.get("can_manage_paybot", False):
                await cq.answer("❌ Ruxsat yo'q", show_alert=True)
                return
        except Exception:
            await cq.answer("❌ Ruxsat yo'q", show_alert=True)
            return

        # Get payment details
        payment = get_pending_payment(payment_id)
        if not payment or payment["status"] != "pending":
            await cq.answer("❌ To'lov topilmadi yoki allaqachon ko'rib chiqilgan", show_alert=True)
            return

        # For now, we'll use a default amount (in production, admin would input amount)
        # This is a simplified flow
        amount_uzs = payment.get("amount_uzs") or 0
        rate = get_star_rate_uzs()
        amount_stars = amount_uzs / rate if amount_uzs > 0 else 0

        if amount_stars <= 0:
            await cq.answer("❌ Summa kiritilmagan. Avval summani kiriting.", show_alert=True)
            return

        # Resolve payment
        if resolve_pending_payment(payment_id, admin_id, approve=True):
            # Add to balance
            user_id = payment["user_id"]
            before, after, tx_id = add_balance(
                user_id, amount_stars, "card",
                admin_id=admin_id,
                reason=f"Card payment approved (ID: {payment_id})"
            )

            # Notify user
            try:
                await client.send_message(
                    user_id,
                    f"✅ **To'lov tasdiqlandi!**\n\n"
                    f"💰 Qo'shilgan: `{amount_stars:.2f}` ⭐\n"
                    f"💳 Yangi balans: `{after:.2f}` ⭐\n"
                    f"🆔 TX: `#{tx_id}`"
                )
            except Exception:
                pass

            await cq.answer("✅ To'lov tasdiqlandi", show_alert=True)
        else:
            await cq.answer("❌ Xatolik yuz berdi", show_alert=True)

    @client.on_callback_query(filters.regex(r"^paybot_reject_(\d+)$"))
    async def paybot_reject_callback(client: Client, cq: CallbackQuery):
        """Reject pending card payment."""
        payment_id = int(cq.matches[0].group(1))
        admin_id = cq.from_user.id

        # Check admin permission
        try:
            from database import get_admin_info
            admin_info = await get_admin_info(admin_id)
            if not admin_info or not admin_info.get("can_manage_paybot", False):
                await cq.answer("❌ Ruxsat yo'q", show_alert=True)
                return
        except Exception:
            await cq.answer("❌ Ruxsat yo'q", show_alert=True)
            return

        # Get payment details
        payment = get_pending_payment(payment_id)
        if not payment or payment["status"] != "pending":
            await cq.answer("❌ To'lov topilmadi yoki allaqachon ko'rib chiqilgan", show_alert=True)
            return

        # Resolve payment
        if resolve_pending_payment(payment_id, admin_id, approve=False):
            # Notify user
            user_id = payment["user_id"]
            try:
                await client.send_message(
                    user_id,
                    f"❌ **To'lov rad etildi**\n\n"
                    f"Sabab: Chek tasdiqlanmadi yoki xato"
                )
            except Exception:
                pass

            await cq.answer("❌ To'lov rad etildi", show_alert=True)
        else:
            await cq.answer("❌ Xatolik yuz berdi", show_alert=True)


# ===================== Admin Monitoring Functions =====================

async def get_paybot_status() -> Dict[str, Any]:
    """Get PayBot status for admin panel."""
    stats = get_transaction_stats()

    return {
        "running": is_paybot_running(),
        "username": get_paybot_username(),
        "token_set": bool(get_paybot_token()),
        "card_number": get_card_number(),
        "card_holder": get_card_holder(),
        "star_rate_uzs": get_star_rate_uzs(),
        "commission_percent": get_commission_percent(),
        "stats": stats,
    }


async def get_paybot_transactions_page(page: int = 0, per_page: int = 10) -> Tuple[List[Dict], int]:
    """Get paginated transactions for admin."""
    offset = page * per_page
    txs = get_transactions(limit=per_page, offset=offset)

    # Get total count
    conn = _get_db()
    try:
        total = conn.execute("SELECT COUNT(*) as count FROM paybot_transactions").fetchone()["count"]
    finally:
        conn.close()

    return txs, total


async def admin_adjust_balance(admin_id: int, user_id: int, amount_stars: float, reason: str) -> bool:
    """Admin manually adjust user balance."""
    try:
        if amount_stars > 0:
            add_balance(user_id, amount_stars, "admin_adjust", admin_id=admin_id, reason=reason)
        else:
            deduct_balance(user_id, abs(amount_stars), "admin_adjust", admin_id=admin_id, reason=reason)
        return True
    except Exception as e:
        logger.error(f"Admin balance adjust failed: {e}")
        return False


async def refund_stars(charge_id: str, admin_id: int) -> bool:
    """Refund Stars by charge ID."""
    # This would integrate with Telegram Bot API refundStars
    # For now, just log the attempt
    logger.info(f"Stars refund requested: charge_id={charge_id}, admin={admin_id}")
    return True

try:
    import asyncpg
except ImportError:
    asyncpg = None
import random
import string
import re
from contextlib import asynccontextmanager
import os
import asyncio
import logging
import time
from typing import Optional

try:
    from dotenv import load_dotenv
    load_dotenv(override=False)
except ImportError:
    pass

try:
    import aiosqlite
except ImportError:
    aiosqlite = None

logger = logging.getLogger(__name__)

DATABASE_URL = os.getenv("DATABASE_URL", "")
_DB_URL = (DATABASE_URL or "").strip()
SQLITE_MODE = (not _DB_URL) or _DB_URL.lower().startswith(("sqlite:", "sqlite3:"))

if SQLITE_MODE:
    _volume = os.getenv("RAILWAY_VOLUME_MOUNT_PATH", "").strip()
    _vdata = os.getenv("VENTO_DATA_DIR", "").strip()
    if os.path.isdir("/data"):
        _DATA_DIR = os.path.join("/data", "vento")
    elif _volume:
        _DATA_DIR = os.path.join(_volume, "vento")
    elif _vdata:
        _DATA_DIR = _vdata
    else:
        _DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
    SQLITE_PATH = os.path.join(_DATA_DIR, "database", "bot_database.db")
    os.makedirs(os.path.dirname(SQLITE_PATH), exist_ok=True)
else:
    SQLITE_PATH = None


def translate_query(sql, parameters):
    if not parameters:
        return sql, []
    
    parts = sql.split('?')
    if len(parts) == 1:
        return sql, list(parameters)
        
    new_sql = []
    for i, part in enumerate(parts[:-1]):
        new_sql.append(part)
        new_sql.append(f"${i+1}")
    new_sql.append(parts[-1])
    
    return "".join(new_sql), list(parameters)


_SQLITE_DIALECT_FIXES = [
    (re.compile(r"\bBIGSERIAL\s+PRIMARY\s+KEY", re.IGNORECASE), "INTEGER PRIMARY KEY AUTOINCREMENT"),
    (re.compile(r"\bSERIAL\s+PRIMARY\s+KEY", re.IGNORECASE), "INTEGER PRIMARY KEY AUTOINCREMENT"),
    (re.compile(r"\bADD\s+COLUMN\s+IF\s+NOT\s+EXISTS", re.IGNORECASE), "ADD COLUMN"),
    (re.compile(r"\bILIKE\b", re.IGNORECASE), "LIKE"),
    (re.compile(r"\bGREATEST\s*\(", re.IGNORECASE), "max("),
]


def _sqlite_dialect(sql: str) -> str:
    for pattern, repl in _SQLITE_DIALECT_FIXES:
        sql = pattern.sub(repl, sql)
    return sql


def translate_sqlite(sql, parameters):
    """Normalize SQL + params for SQLite. Accepts both ? and $n placeholders."""
    sql = _sqlite_dialect(sql)
    if not parameters:
        return sql, []
    if "?" in sql:
        return sql, list(parameters)
    # Convert $1..$n positional params to ?
    idx = [0]
    def _sub(m):
        idx[0] += 1
        return "?"
    sql = re.sub(r"\$\d+", _sub, sql)
    return sql, list(parameters)


class SqliteRow(tuple):
    """Tuple row that also supports row['column'] access like asyncpg.Record."""
    _cols = ()

    def __new__(cls, values, cols):
        obj = super().__new__(cls, values)
        obj._cols = cols or []
        return obj

    def __getitem__(self, key):
        if isinstance(key, str):
            try:
                return super().__getitem__(self._cols.index(key))
            except ValueError:
                raise KeyError(key)
        return super().__getitem__(key)

    def get(self, key, default=None):
        try:
            return self[key]
        except (KeyError, IndexError):
            return default


class AioSqliteCursor:
    def __init__(self, cursor):
        self._cur = cursor
        try:
            self._cols = [d[0] for d in (cursor.description or [])]
        except Exception:
            self._cols = []

    @property
    def rowcount(self):
        try:
            return self._cur.rowcount
        except Exception:
            return -1

    def _wrap(self, row):
        return SqliteRow(row, self._cols) if row is not None else None

    async def fetchone(self):
        return self._wrap(await self._cur.fetchone())

    async def fetchall(self):
        return [self._wrap(r) for r in await self._cur.fetchall()]

    async def close(self):
        try:
            await self._cur.close()
        except Exception:
            pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.close()
        return False


class SqliteDatabaseConnection:
    """asyncpg-compatible facade over aiosqlite for local testing."""

    def __init__(self, conn):
        self._conn = conn

    @staticmethod
    async def _empty_cursor(conn):
        return AioSqliteCursor(await conn.execute("SELECT 1 WHERE 0"))

    def execute(self, sql, parameters=None):
        async def _run():
            pg_sql, pg_params = translate_sqlite(sql, parameters)
            last_err = None
            for attempt in range(4):
                try:
                    cur = await self._conn.execute(pg_sql, pg_params)
                    return AioSqliteCursor(cur)
                except Exception as e:
                    msg = str(e).lower()
                    if "duplicate column name" in msg or "already exists" in msg:
                        logger.debug(f"SQLite idempotent skip: {pg_sql[:80]}")
                        return await self._empty_cursor(self._conn)
                    if ("database is locked" in msg or "database table is locked" in msg) and attempt < 3:
                        last_err = e
                        await asyncio.sleep(0.05 * (attempt + 1))
                        continue
                    logger.error(f"SQLite Execute Error: {e} | SQL: {pg_sql} | Params: {pg_params}")
                    raise
            raise last_err

        return SafeCursorContextManager(self, _run)

    def executemany(self, sql, seq_of_parameters):
        async def _run():
            first = seq_of_parameters[0] if seq_of_parameters else None
            pg_sql, _ = translate_sqlite(sql, first)
            try:
                await self._conn.executemany(pg_sql, seq_of_parameters)
                return AioSqliteCursor(await self._conn.execute("SELECT 1 WHERE 0"))
            except Exception as e:
                logger.error(f"SQLite Executemany Error: {e} | SQL: {pg_sql}")
                raise

        return SafeCursorContextManager(self, _run)

    async def fetchrow(self, sql, *parameters):
        pg_sql, pg_params = translate_sqlite(sql, parameters)
        cur = await self._conn.execute(pg_sql, pg_params)
        try:
            row = await cur.fetchone()
            cols = [d[0] for d in (cur.description or [])]
            return SqliteRow(row, cols) if row is not None else None
        finally:
            await cur.close()

    async def fetch(self, sql, *parameters):
        pg_sql, pg_params = translate_sqlite(sql, parameters)
        cur = await self._conn.execute(pg_sql, pg_params)
        try:
            cols = [d[0] for d in (cur.description or [])]
            return [SqliteRow(r, cols) for r in await cur.fetchall()]
        finally:
            await cur.close()

    async def fetchval(self, sql, *parameters):
        row = await self.fetchrow(sql, *parameters)
        return row[0] if row is not None else None

    async def commit(self):
        try:
            await self._conn.commit()
        except Exception:
            pass

    async def rollback(self):
        try:
            await self._conn.rollback()
        except Exception:
            pass

    async def close(self):
        pass

    def __getattr__(self, name):
        return getattr(self._conn, name)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        pass
        return False


class MockSQLiteCursor:
    def __init__(self, rows):
        self._rows = rows
        self._index = 0

    async def fetchone(self):
        if self._index < len(self._rows):
            row = self._rows[self._index]
            self._index += 1
            return row
        return None

    async def fetchall(self):
        rows = self._rows[self._index:]
        self._index = len(self._rows)
        return rows

    async def close(self):
        pass
        
    async def __aenter__(self):
        return self
        
    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.close()
        return False

class SafeCursorContextManager:
    def __init__(self, connection, query_runner):
        self._connection = connection
        self._query_runner = query_runner
        self._cursor = None

    def __await__(self):
        return self._query_runner().__await__()

    async def __aenter__(self):
        self._cursor = await self._query_runner()
        return self._cursor

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if self._cursor:
            await self._cursor.close()
        return False

class SafeDatabaseConnection:
    def __init__(self, conn):
        self._conn = conn
        self._tx = None

    def execute(self, sql, parameters=None):
        async def _run():
            pg_sql, pg_params = translate_query(sql, parameters)
            try:
                rows = await self._conn.fetch(pg_sql, *pg_params)
                return MockSQLiteCursor(rows)
            except Exception as e:
                logger.error(f"PostgreSQL Execute Error: {e} | SQL: {pg_sql} | Params: {pg_params}")
                raise

        return SafeCursorContextManager(self, _run)

    def executemany(self, sql, seq_of_parameters):
        async def _run():
            pg_sql, _ = translate_query(sql, seq_of_parameters[0] if seq_of_parameters else None)
            try:
                await self._conn.executemany(pg_sql, seq_of_parameters)
                return MockSQLiteCursor([])
            except Exception as e:
                logger.error(f"PostgreSQL Executemany Error: {e} | SQL: {pg_sql}")
                raise

        return SafeCursorContextManager(self, _run)

    async def fetchrow(self, sql, *parameters):
        pg_sql, pg_params = translate_query(sql, parameters)
        return await self._conn.fetchrow(pg_sql, *pg_params)

    async def fetch(self, sql, *parameters):
        pg_sql, pg_params = translate_query(sql, parameters)
        return await self._conn.fetch(pg_sql, *pg_params)

    async def fetchval(self, sql, *parameters):
        pg_sql, pg_params = translate_query(sql, parameters)
        return await self._conn.fetchval(pg_sql, *pg_params)

    async def commit(self):
        pass

    async def rollback(self):
        pass

    async def close(self):
        pass

    def __getattr__(self, name):
        return getattr(self._conn, name)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        pass
        return False

db_pool = None
sqlite_conn = None
db_pool_lock = asyncio.Lock()

async def init_pool():
    global db_pool, sqlite_conn
    async with db_pool_lock:
        if SQLITE_MODE:
            if sqlite_conn is None:
                if aiosqlite is None:
                    raise RuntimeError("SQLite rejimi uchun 'aiosqlite' kutubxonasi kerak: pip install aiosqlite")
                sqlite_conn = await aiosqlite.connect(SQLITE_PATH, isolation_level=None)
                try:
                    await sqlite_conn.execute("PRAGMA journal_mode=WAL")
                    await sqlite_conn.execute("PRAGMA foreign_keys=ON")
                    await sqlite_conn.execute("PRAGMA busy_timeout=5000")
                except Exception:
                    pass
                logger.info(f"Bot SQLite (local test) ulanishi: {SQLITE_PATH}")
            return
        if db_pool is None:
            if asyncpg is None:
                raise RuntimeError("PostgreSQL rejimi uchun 'asyncpg' kerak: pip install asyncpg")
            try:
                from eco_mode import get_limits as _eco_limits, is_eco_sync as _is_eco_sync
                _lim = _eco_limits(_is_eco_sync())
                _min, _max = int(_lim.get("db_min", 1)), int(_lim.get("db_max", 5))
            except Exception:
                _min, _max = 1, 5
            db_pool = await asyncpg.create_pool(
                DATABASE_URL,
                min_size=_min,
                max_size=_max,
                ssl="require",
                statement_cache_size=0
            )
            logger.info(f"Bot PostgreSQL global pool yaratildi (min={_min}, max={_max})")

@asynccontextmanager
async def get_db_connection():
    global db_pool, sqlite_conn
    if SQLITE_MODE:
        await init_pool()
        yield SqliteDatabaseConnection(sqlite_conn)
        return

    if db_pool is None:
        await init_pool()

    conn = await db_pool.acquire()
    safe_conn = SafeDatabaseConnection(conn)
    try:
        yield safe_conn
    finally:
        await db_pool.release(conn)


async def close_db():
    """Close DB resources on shutdown (SQLite connection / asyncpg pool)."""
    global db_pool, sqlite_conn
    if sqlite_conn is not None:
        try:
            await sqlite_conn.close()
        except Exception:
            pass
        sqlite_conn = None
    if db_pool is not None:
        try:
            await db_pool.close()
        except Exception:
            pass
        db_pool = None

async def init_db():
    pass


_user_status_cache = {}
CACHE_TTL = 30.0
_violation_cache = {}
_VIOLATION_CACHE_TTL = 60.0

async def _get_cached_user_data(user_id: int):
    now = time.time()
    cached = _user_status_cache.get(user_id)
    if cached and (now - cached["timestamp"]) < CACHE_TTL:
        return cached

    async with get_db_connection() as db:
        async with db.execute("SELECT is_active, expiry_date FROM users WHERE user_id = ?", (user_id,)) as cursor:
            user_row = await cursor.fetchone()
        
        async with db.execute("SELECT 1 FROM free_users WHERE user_id = ?", (user_id,)) as cursor:
            free_row = await cursor.fetchone()
            
        async with db.execute(
            "SELECT user_id, username, first_name, joined_date, last_seen, language FROM known_users WHERE user_id = ?",
            (user_id,)
        ) as cursor:
            known_row = await cursor.fetchone()

    is_active = bool(user_row[0]) if user_row else False
    expiry_date = user_row[1] if user_row else 0
    is_free = bool(free_row)
    known_user = {
        "user_id": known_row[0], "username": known_row[1], "first_name": known_row[2],
        "joined_date": known_row[3], "last_seen": known_row[4], "language": known_row[5]
    } if known_row else None

    data = {
        "is_active": is_active,
        "is_free": is_free,
        "expiry_date": expiry_date,
        "known_user": known_user,
        "timestamp": now
    }
    _user_status_cache[user_id] = data
    return data

async def get_user_subscription(user_id):
    data = await _get_cached_user_data(user_id)
    return data["expiry_date"]


async def grant_subscription(user_id: int, days: int = 30) -> int:
    import time
    now = int(time.time())
    current = await get_user_subscription(user_id)
    base = max(current, now)
    try:
        pending_days = await _consume_pending_referral_bonus(user_id)
    except Exception as e:
        logger.warning(f"Failed to consume pending referral bonus for {user_id}: {e}")
        pending_days = 0
    if pending_days:
        days = days + pending_days
    new_expiry = base + days * 86400

    _user_status_cache.pop(user_id, None)
    now = int(time.time())
    async with get_db_connection() as db:
        await db.execute(
            "INSERT INTO users (user_id, expiry_date, joined_date, last_seen, warned, username, first_name, is_active, is_trial) "
            "VALUES ($1, $2, $3, $4, 0, NULL, NULL, 1, 0) "
            "ON CONFLICT(user_id) DO UPDATE SET expiry_date = $5, warned = 0, is_active = 1, is_trial = 0",
            (user_id, new_expiry, now, now, new_expiry)
        )
        await db.commit()

    return new_expiry


async def record_payment(payment_id: str, user_id: int, amount: int, currency: str, invoice_payload: str = "") -> bool:
    import time
    async with get_db_connection() as db:
        cur = await db.execute(
            "INSERT INTO payments "
            "(payment_id, user_id, amount, currency, invoice_payload, status, grant_status, created_at) "
            "VALUES (?, ?, ?, ?, ?, 'paid', 'pending', ?) "
            "ON CONFLICT (payment_id) DO NOTHING",
            (payment_id, user_id, amount, currency, invoice_payload, int(time.time()))
        )
        await db.commit()
        return cur.rowcount > 0


async def get_payment_record(payment_id: str):
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT payment_id, user_id, amount, currency, invoice_payload, status, grant_status, granted_expiry, created_at, granted_at "
            "FROM payments WHERE payment_id = ?", (payment_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if row:
                cols = [d[0] for d in cursor.description]
                return dict(zip(cols, row))
            return None


async def is_payment_granted(payment_id: str) -> bool:
    rec = await get_payment_record(payment_id)
    if not rec:
        return False
    return rec.get("grant_status") == "granted"


async def mark_payment_granted(payment_id: str, granted_expiry: int) -> None:
    import time
    async with get_db_connection() as db:
        await db.execute(
            "UPDATE payments SET grant_status = 'granted', granted_expiry = ?, granted_at = ? WHERE payment_id = ?",
            (granted_expiry, int(time.time()), payment_id)
        )
        await db.commit()


REFERRAL_BONUS_REGISTRATION_DAYS = 1
REFERRAL_BONUS_PAYMENT_DAYS = 3


async def _ensure_referral_tables():
    async with get_db_connection() as db:
        await db.execute('''
            CREATE TABLE IF NOT EXISTS referrals (
                user_id BIGINT PRIMARY KEY,
                referrer_id BIGINT NOT NULL,
                created_at BIGINT NOT NULL
            )
        ''')
        await db.execute('''
            CREATE TABLE IF NOT EXISTS referral_bonuses (
                user_id BIGINT PRIMARY KEY,
                pending_days INTEGER NOT NULL DEFAULT 0
            )
        ''')
        try:
            await db.execute("ALTER TABLE referrals ADD COLUMN IF NOT EXISTS session_bonus_paid INT DEFAULT 0")
        except Exception:
            pass


async def try_pay_session_referral_bonus(user_id: int):
    """Stage-2 VenCoin bonus: if user was referred and session bonus unpaid,
    atomically mark paid and return referrer_id (else None)."""
    await _ensure_referral_tables()
    async with get_db_connection() as db:
        async with db.execute('''
            UPDATE referrals SET session_bonus_paid = 1
            WHERE user_id = ? AND session_bonus_paid = 0
            RETURNING referrer_id
        ''', (int(user_id),)) as cur:
            row = await cur.fetchone()
            await db.commit()
            return int(row[0]) if row else None


async def get_referral_link_info(user_id: int):
    await _ensure_referral_tables()
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT referrer_id, session_bonus_paid FROM referrals WHERE user_id = ?",
            (int(user_id),)
        ) as cur:
            r = await cur.fetchone()
            if r:
                return {"referrer_id": int(r[0]), "session_bonus_paid": int(r[1] or 0)}
    return None


async def set_user_referrer(user_id: int, referrer_id: int) -> bool:
    if not referrer_id or referrer_id <= 0 or referrer_id == user_id:
        return False
    await _ensure_referral_tables()
    import time
    async with get_db_connection() as db:
        cur = await db.execute(
            "INSERT INTO referrals (user_id, referrer_id, created_at) VALUES (?, ?, ?) "
            "ON CONFLICT (user_id) DO NOTHING",
            (user_id, referrer_id, int(time.time()))
        )
        await db.commit()
        return cur.rowcount > 0


async def get_referrer(user_id: int):
    await _ensure_referral_tables()
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT referrer_id FROM referrals WHERE user_id = ?", (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else None


async def get_referral_count(referrer_id: int) -> int:
    await _ensure_referral_tables()
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT COUNT(*) FROM referrals WHERE referrer_id = ?", (referrer_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else 0


async def apply_referral_bonus(referrer_id: int, days: int) -> bool:
    if not referrer_id or referrer_id <= 0 or days <= 0:
        return False
    await _ensure_referral_tables()
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT 1 FROM users WHERE user_id = ?", (referrer_id,)
        ) as cursor:
            has_row = await cursor.fetchone()
    if has_row:
        await grant_subscription(referrer_id, days)
        return True
    async with get_db_connection() as db:
        await db.execute(
            "INSERT INTO referral_bonuses (user_id, pending_days) VALUES (?, ?) "
            "ON CONFLICT (user_id) DO UPDATE SET pending_days = referral_bonuses.pending_days + ?",
            (referrer_id, days, days)
        )
        await db.commit()
    return True


async def _consume_pending_referral_bonus(user_id: int) -> int:
    await _ensure_referral_tables()
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT pending_days FROM referral_bonuses WHERE user_id = ?", (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
        if not row or not row[0]:
            return 0
        await db.execute("DELETE FROM referral_bonuses WHERE user_id = ?", (user_id,))
        await db.commit()
        return int(row[0])


async def _get_user_display(user_id: int):
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT username, first_name FROM known_users WHERE user_id = ?", (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
        if row and (row[0] or row[1]):
            return row[0], row[1]
        async with db.execute(
            "SELECT username, first_name FROM users WHERE user_id = ?", (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
        return (row[0], row[1]) if row else (None, None)


async def get_referral_overview() -> dict:
    await _ensure_referral_tables()
    import time
    now = int(time.time())
    async with get_db_connection() as db:
        async with db.execute("SELECT COUNT(*) FROM referrals") as cursor:
            row = await cursor.fetchone()
            total = row[0] if row else 0
        async with db.execute("SELECT COUNT(DISTINCT referrer_id) FROM referrals") as cursor:
            row = await cursor.fetchone()
            referrers = row[0] if row else 0
        async with db.execute("""
            SELECT COUNT(*) FROM referrals r
            WHERE EXISTS (
                SELECT 1 FROM payments p
                WHERE p.user_id = r.user_id AND p.grant_status = 'granted'
            ) OR EXISTS (
                SELECT 1 FROM users u
                WHERE u.user_id = r.user_id AND u.expiry_date > ?
            )
        """, (now,)) as cursor:
            row = await cursor.fetchone()
            converted = row[0] if row else 0
    pct = round(converted * 100.0 / total, 1) if total else 0.0
    return {
        "total_referred": total,
        "distinct_referrers": referrers,
        "converted": converted,
        "conversion_pct": pct,
    }


async def get_top_referrers(limit: int = 10):
    await _ensure_referral_tables()
    import time
    now = int(time.time())
    async with get_db_connection() as db:
        async with db.execute("""
            SELECT r.referrer_id,
                   COUNT(*) AS invited,
                   SUM(CASE WHEN EXISTS (
                       SELECT 1 FROM payments p
                       WHERE p.user_id = r.user_id AND p.grant_status = 'granted'
                   ) OR EXISTS (
                       SELECT 1 FROM users u
                       WHERE u.user_id = r.user_id AND u.expiry_date > ?
                   ) THEN 1 ELSE 0 END) AS paid
            FROM referrals r
            GROUP BY r.referrer_id
            ORDER BY invited DESC, paid DESC
            LIMIT ?
        """, (now, limit)) as cursor:
            rows = await cursor.fetchall()
    result = []
    for r in rows:
        username, first_name = await _get_user_display(r[0])
        result.append({
            "referrer_id": r[0],
            "username": username,
            "first_name": first_name,
            "invited": r[1],
            "paid": int(r[2] or 0),
        })
    return result


async def get_referral_invitees(referrer_id: int, limit: int = 30):
    await _ensure_referral_tables()
    import time
    now = int(time.time())
    async with get_db_connection() as db:
        async with db.execute("""
            SELECT r.user_id, r.created_at,
                   EXISTS (
                       SELECT 1 FROM payments p
                       WHERE p.user_id = r.user_id AND p.grant_status = 'granted'
                   ),
                   EXISTS (
                       SELECT 1 FROM users u
                       WHERE u.user_id = r.user_id AND u.expiry_date > ?
                   )
            FROM referrals r
            WHERE r.referrer_id = ?
            ORDER BY r.created_at DESC
            LIMIT ?
        """, (now, referrer_id, limit)) as cursor:
            rows = await cursor.fetchall()
    result = []
    for r in rows:
        username, first_name = await _get_user_display(r[0])
        result.append({
            "user_id": r[0],
            "created_at": r[1],
            "payment_granted": bool(r[2]),
            "has_active_sub": bool(r[3]),
            "username": username,
            "first_name": first_name,
        })
    return result


async def get_latest_pending_payment(user_id: int):
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT payment_id, user_id, amount, currency, created_at FROM payments "
            "WHERE user_id = ? AND grant_status = 'pending' ORDER BY created_at DESC LIMIT 1",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if row:
                return {
                    "payment_id": row[0], "user_id": row[1], "amount": row[2],
                    "currency": row[3], "created_at": row[4],
                }
            return None


async def claim_pending_payment(payment_id: str, new_status: str, granted_expiry: int = 0) -> bool:
    if new_status not in ("granted", "rejected"):
        return False
    import time
    async with get_db_connection() as db:
        cur = await db.execute(
            "UPDATE payments SET grant_status = ?, granted_expiry = ?, granted_at = ? "
            "WHERE payment_id = ? AND grant_status = 'pending'",
            (new_status, granted_expiry, int(time.time()), payment_id)
        )
        await db.commit()
        return cur.rowcount > 0


async def add_or_update_user(user_id, expiry_date, username=None, first_name=None):
    _user_status_cache.pop(user_id, None)
    now = int(time.time())
    async with get_db_connection() as db:
        await db.execute('''
            INSERT INTO users (user_id, expiry_date, joined_date, last_seen, warned, username, first_name, is_active)
            VALUES ($1, $2, $3, $4, 0, $5, $6, 1)
            ON CONFLICT(user_id) DO UPDATE SET expiry_date = $7, warned = 0, username = $8, first_name = $9, is_active = 1
        ''', (user_id, expiry_date, now, now, username, first_name, expiry_date, username, first_name))
        try:
            await db.execute("DELETE FROM pending_approvals WHERE user_id = $1", (user_id,))
        except Exception:
            pass
        await db.commit()

async def set_user_active_status(user_id: int, is_active: bool) -> bool:
    _user_status_cache.pop(user_id, None)
    async with get_db_connection() as db:
        await db.execute("UPDATE users SET is_active = $1 WHERE user_id = $2", (1 if is_active else 0, user_id))
        await db.commit()
        return True

async def get_user_active_status(user_id: int) -> bool:
    data = await _get_cached_user_data(user_id)
    return data["is_active"]

async def users_row_exists(user_id: int) -> bool:
    async with get_db_connection() as db:
        async with db.execute("SELECT 1 FROM users WHERE user_id = ?", (user_id,)) as cursor:
            row = await cursor.fetchone()
            return row is not None


async def remove_user(user_id):
    _user_status_cache.pop(user_id, None)
    async with get_db_connection() as db:
        await db.execute("DELETE FROM users WHERE user_id = ?", (user_id,))
        await db.commit()


async def delete_user(user_id):
    _user_status_cache.pop(user_id, None)
    async with get_db_connection() as db:
        await db.execute("DELETE FROM users WHERE user_id = ?", (user_id,))
        await db.commit()
        return True

async def get_all_known_user_ids():
    """All registered user_ids from known_users (canonical store)."""
    async with get_db_connection() as db:
        async with db.execute("SELECT user_id FROM known_users") as cursor:
            rows = await cursor.fetchall()
            return [r[0] for r in rows]


async def get_all_users():
    async with get_db_connection() as db:
        async with db.execute("SELECT user_id, expiry_date, warned, username, first_name FROM users") as cursor:
            rows = await cursor.fetchall()
            return [{"user_id": r[0], "expiry_date": r[1], "warned": r[2], "username": r[3], "first_name": r[4]} for r in rows]

async def mark_user_warned(user_id):
    async with get_db_connection() as db:
        await db.execute("UPDATE users SET warned = 1 WHERE user_id = $1", (user_id,))
        await db.commit()

async def add_scraped_group(chat_id, title, last_scraped, owner_id=0):
    title = (title or "Baza").split("\n")[0].strip()[:60]
    async with get_db_connection() as db:
        await db.execute('''
            INSERT INTO scraped_groups (chat_id, title, last_scraped, owner_id)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (chat_id) DO UPDATE SET
                title = EXCLUDED.title,
                last_scraped = EXCLUDED.last_scraped,
                owner_id = EXCLUDED.owner_id
        ''', (chat_id, title, last_scraped, owner_id))
        await db.commit()

async def add_scraped_member(user_id, username, first_name, chat_id):
    async with get_db_connection() as db:
        await db.execute('''
            INSERT INTO scraped_members (chat_id, user_id, username, first_name)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (chat_id, user_id) DO NOTHING
        ''', (chat_id, user_id, username, first_name))
        await db.commit()

async def add_scraped_members_batch(members_batch):
    async with get_db_connection() as db:
        await db.executemany('''
            INSERT INTO scraped_members (chat_id, user_id, username, first_name)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (chat_id, user_id) DO NOTHING
        ''', members_batch)
        await db.commit()

async def get_members_by_group(chat_id):
    async with get_db_connection() as db:
        async with db.execute("SELECT user_id, username, first_name FROM scraped_members WHERE chat_id = ?", (chat_id,)) as cursor:
            rows = await cursor.fetchall()
            return [{"user_id": r[0], "username": r[1], "first_name": r[2]} for r in rows]

async def stream_members_by_group(chat_id, offset=0):
    async with get_db_connection() as db:
        async with db.execute("SELECT user_id, username, first_name FROM scraped_members WHERE chat_id = ? LIMIT -1 OFFSET ?", (chat_id, offset)) as cursor:
            async for row in cursor:
                yield {"user_id": row[0], "username": row[1], "first_name": row[2]}

async def get_all_scraped_groups(owner_id=None):
    async with get_db_connection() as db:
        if owner_id is not None:
            async with db.execute(
                "SELECT chat_id, title, last_scraped, owner_id FROM scraped_groups WHERE owner_id = ?",
                (owner_id,)
            ) as cursor:
                rows = await cursor.fetchall()
        else:
            async with db.execute(
                "SELECT chat_id, title, last_scraped, owner_id FROM scraped_groups"
            ) as cursor:
                rows = await cursor.fetchall()
        return [{"group_id": r[0], "group_title": r[1], "date_scraped": r[2], "owner_id": r[3]} for r in rows]

async def search_groups(query: str, limit: int = 20, owner_id: int = None):
    async with get_db_connection() as db:
        clean_q = query.strip()
        pattern = f"%{clean_q}%"
        if owner_id is not None:
            sql = """SELECT chat_id, title, last_scraped, owner_id
                     FROM scraped_groups
                     WHERE (chat_id = ? OR CAST(chat_id AS TEXT) ILIKE ? OR title ILIKE ?) AND owner_id = ?
                     ORDER BY last_scraped DESC
                     LIMIT ?"""
            params = (clean_q.upper(), pattern, pattern, owner_id, limit)
        else:
            sql = """SELECT chat_id, title, last_scraped, owner_id
                     FROM scraped_groups
                     WHERE chat_id = ? OR CAST(chat_id AS TEXT) ILIKE ? OR title ILIKE ? OR CAST(owner_id AS TEXT) = ?
                     ORDER BY last_scraped DESC
                     LIMIT ?"""
            params = (clean_q.upper(), pattern, pattern, clean_q, limit)
            
        async with db.execute(sql, params) as cursor:
            rows = await cursor.fetchall()
            return [{"group_id": r[0], "group_title": r[1], "date_scraped": r[2], "owner_id": r[3]} for r in rows]

async def get_group_member_count(chat_id: str) -> int:
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT COUNT(*) FROM scraped_members WHERE chat_id = ?",
            (chat_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else 0

async def get_user_info_from_scraped(user_id):
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT username, first_name FROM scraped_members WHERE user_id = ? LIMIT 1",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if row:
                return {"username": row[0], "first_name": row[1]}
            return None

async def get_all_scraped_groups_admin():
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT chat_id, title, last_scraped, owner_id FROM scraped_groups ORDER BY owner_id, last_scraped DESC"
        ) as cursor:
            rows = await cursor.fetchall()
        return [{"group_id": r[0], "group_title": r[1], "date_scraped": r[2], "owner_id": r[3]} for r in rows]

async def delete_scraped_group(chat_id):
    async with get_db_connection() as db:
        await db.execute("DELETE FROM scraped_members WHERE chat_id = ?", (chat_id,))
        await db.execute("DELETE FROM scraped_groups WHERE chat_id = ?", (chat_id,))
        await db.commit()

async def delete_all_scraped_groups():
    async with get_db_connection() as db:
        await db.execute("DELETE FROM scraped_members")
        await db.execute("DELETE FROM scraped_groups")
        await db.commit()

async def get_violation_count(user_id):
    now = time.time()
    cached = _violation_cache.get(user_id)
    if cached and (now - cached["timestamp"]) < _VIOLATION_CACHE_TTL:
        return cached["count"]

    async with get_db_connection() as db:
        async with db.execute("SELECT violation_count FROM banned_users WHERE user_id = ?", (user_id,)) as cursor:
            row = await cursor.fetchone()
            count = row[0] if row else 0

    _violation_cache[user_id] = {"count": count, "timestamp": now}
    return count

async def add_violation(user_id, reason=None):
    async with get_db_connection() as db:
        async with db.execute("SELECT violation_count FROM banned_users WHERE user_id = ?", (user_id,)) as cursor:
            row = await cursor.fetchone()
        count = row[0] if row else 0
        new_count = count + 1
        if count == 0:
            await db.execute("INSERT INTO banned_users (user_id, violation_count) VALUES (?, ?)", (user_id, new_count))
        else:
            await db.execute("UPDATE banned_users SET violation_count = ? WHERE user_id = ?", (new_count, user_id))
        await db.commit()
    _violation_cache[user_id] = {"count": new_count, "timestamp": time.time()}
    return new_count

async def remove_ban(user_id):
    _violation_cache.pop(user_id, None)
    async with get_db_connection() as db:
        await db.execute("DELETE FROM banned_users WHERE user_id = ?", (user_id,))
        await db.commit()


async def get_group_info(chat_id):
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT chat_id, title, last_scraped, owner_id FROM scraped_groups WHERE chat_id = ?",
            (chat_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                return None
            return {"group_id": row[0], "group_title": row[1], "date_scraped": row[2], "owner_id": row[3]}

async def get_members_by_group_paginated(chat_id, offset=0, limit=50):
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT user_id, username, first_name FROM scraped_members WHERE chat_id = ? LIMIT ? OFFSET ?",
            (chat_id, limit, offset)
        ) as cursor:
            rows = await cursor.fetchall()
            return [{"user_id": r[0], "username": r[1], "first_name": r[2]} for r in rows]

async def add_manual_members(chat_id, members):
    async with get_db_connection() as db:
        for m in members:
            await db.execute(
                "INSERT INTO scraped_members (chat_id, user_id, username, first_name) VALUES (?, ?, ?, ?) ON CONFLICT (chat_id, user_id) DO NOTHING",
                (chat_id, m.get("user_id"), m.get("username"), m.get("first_name", ""))
            )
        await db.commit()

async def generate_unique_group_id():
    async with get_db_connection() as db:
        while True:
            new_id = int(''.join(random.choices(string.digits, k=10)))
            async with db.execute("SELECT 1 FROM scraped_groups WHERE chat_id = ?", (new_id,)) as cursor:
                if not await cursor.fetchone():
                    return new_id

async def get_group_id_by_title(group_title: str, owner_id: int = None):
    async with get_db_connection() as db:
        if owner_id is not None:
            async with db.execute(
                "SELECT chat_id FROM scraped_groups WHERE title = ? AND owner_id = ?",
                (group_title, owner_id)
            ) as cursor:
                row = await cursor.fetchone()
        else:
            async with db.execute(
                "SELECT chat_id FROM scraped_groups WHERE title = ?",
                (group_title,)
            ) as cursor:
                row = await cursor.fetchone()
        return row[0] if row else None

async def update_group_date(chat_id: str, last_scraped: int):
    async with get_db_connection() as db:
        await db.execute("UPDATE scraped_groups SET last_scraped = ? WHERE chat_id = ?", (last_scraped, chat_id))
        await db.commit()

async def clean_users_without_username():
    async with get_db_connection() as db:
        cursor = await db.execute("DELETE FROM scraped_members WHERE username IS NULL OR username = ''")
        deleted_count = cursor.rowcount
        await db.commit()
        return deleted_count


async def add_free_user(user_id: int):
    _user_status_cache.pop(user_id, None)
    async with get_db_connection() as db:
        await db.execute("INSERT INTO free_users (user_id) VALUES (?) ON CONFLICT (user_id) DO NOTHING", (user_id,))
        await db.commit()

async def remove_free_user(user_id: int):
    _user_status_cache.pop(user_id, None)
    async with get_db_connection() as db:
        await db.execute("DELETE FROM free_users WHERE user_id = ?", (user_id,))
        await db.commit()

async def is_free_user(user_id: int) -> bool:
    data = await _get_cached_user_data(user_id)
    return data["is_free"]

async def get_all_free_users():
    async with get_db_connection() as db:
        async with db.execute("""
            SELECT f.user_id, s.username, s.first_name 
            FROM free_users f 
            LEFT JOIN scraped_members s ON f.user_id = s.user_id
        """) as cursor:
            rows = await cursor.fetchall()
            return [{"user_id": r[0], "username": r[1], "first_name": r[2]} for r in rows]


async def register_known_user(user_id: int, username=None, first_name=None, language='uz'):
    import time
    now = int(time.time())
    async with get_db_connection() as db:
        await db.execute("""
            INSERT INTO known_users (user_id, username, first_name, joined_date, last_seen, language)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT (user_id) DO UPDATE SET
                username = EXCLUDED.username,
                first_name = EXCLUDED.first_name,
                last_seen = EXCLUDED.last_seen,
                language = EXCLUDED.language
        """, (user_id, username, first_name, now, now, language))
        await db.commit()

    # Ensure cache is updated with the new language
    cached = _user_status_cache.get(user_id)
    if cached:
        existing_known = cached.get("known_user") or {}
        cached["known_user"] = {
            "user_id": user_id,
            "username": username,
            "first_name": first_name,
            "joined_date": existing_known.get("joined_date", now),
            "last_seen": now,
            "language": language,
        }
        cached["timestamp"] = time.time()
    else:
        _user_status_cache[user_id] = {
            "known_user": {
                "user_id": user_id, "username": username, "first_name": first_name,
                "joined_date": now, "last_seen": now, "language": language,
            },
            "is_active": False, "is_free": False, "expiry_date": 0,
            "timestamp": time.time()
        }

async def get_known_user(user_id: int):
    data = await _get_cached_user_data(user_id)
    return data["known_user"]

async def update_user_language(user_id: int, language: str):
    async with get_db_connection() as db:
        await db.execute(
            "UPDATE known_users SET language = ? WHERE user_id = ?",
            (language, user_id)
        )
        await db.commit()

    # Update runtime cache immediately after database commit
    cached = _user_status_cache.get(user_id)
    if cached and cached.get("known_user"):
        cached["known_user"]["language"] = language
        cached["timestamp"] = time.time()
    else:
        # If not in cache, remove to force fresh fetch on next access
        _user_status_cache.pop(user_id, None)

async def get_all_registered_user_ids():
    async with get_db_connection() as db:
        async with db.execute("""
            SELECT DISTINCT user_id FROM (
                SELECT user_id FROM known_users
                UNION SELECT user_id FROM users
                UNION SELECT user_id FROM free_users
                UNION SELECT user_id FROM banned_users
                UNION SELECT owner_id AS user_id FROM scraped_groups WHERE owner_id > 0
            ) ORDER BY user_id DESC
        """) as cursor:
            rows = await cursor.fetchall()
            return [r[0] for r in rows]


# ===================== Bot Groups & Broadcast Stats =====================

async def upsert_bot_group(chat_id: int, title: str = None, members_count: int = 0, can_send: bool = True):
    """Insert or update a bot group record."""
    import time
    now = int(time.time())
    async with get_db_connection() as db:
        await db.execute('''
            INSERT INTO bot_groups (chat_id, title, members_count, can_send, is_active, updated_at)
            VALUES (?, ?, ?, ?, TRUE, ?)
            ON CONFLICT (chat_id) DO UPDATE SET
                title = COALESCE(EXCLUDED.title, bot_groups.title),
                members_count = EXCLUDED.members_count,
                can_send = EXCLUDED.can_send,
                is_active = TRUE,
                updated_at = EXCLUDED.updated_at
        ''', (chat_id, title, members_count, can_send, now))
        await db.commit()


async def remove_bot_group(chat_id: int):
    """Mark a bot group as inactive (bot removed from group)."""
    import time
    now = int(time.time())
    async with get_db_connection() as db:
        await db.execute(
            "UPDATE bot_groups SET is_active = FALSE, updated_at = ? WHERE chat_id = ?",
            (now, chat_id)
        )
        await db.commit()


async def get_all_bot_groups(active_only: bool = True):
    """Get all bot groups, optionally only active ones."""
    async with get_db_connection() as db:
        if active_only:
            async with db.execute(
                "SELECT chat_id, title, members_count, can_send, is_active, updated_at FROM bot_groups WHERE is_active = TRUE"
            ) as cursor:
                rows = await cursor.fetchall()
        else:
            async with db.execute(
                "SELECT chat_id, title, members_count, can_send, is_active, updated_at FROM bot_groups"
            ) as cursor:
                rows = await cursor.fetchall()
        return [
            {
                "chat_id": r[0],
                "title": r[1],
                "members_count": r[2],
                "can_send": r[3],
                "is_active": r[4],
                "updated_at": r[5],
            }
            for r in rows
        ]


async def get_broadcast_user_stats():
    """Get broadcast user statistics: total, active (not blocked), blocked."""
    async with get_db_connection() as db:
        # Total registered users
        async with db.execute("SELECT COUNT(*) FROM known_users") as cursor:
            row = await cursor.fetchone()
            total_users = row[0] if row else 0

        # Blocked users (in banned_users table)
        async with db.execute("SELECT COUNT(*) FROM banned_users") as cursor:
            row = await cursor.fetchone()
            blocked_users = row[0] if row else 0

        # Active users = total - blocked
        active_users = max(0, total_users - blocked_users)

        return {
            "total_users": total_users,
            "active_users": active_users,
            "blocked_users": blocked_users,
        }


async def get_broadcast_group_stats():
    """Get broadcast group statistics: total, writable, restricted, total members."""
    groups = await get_all_bot_groups(active_only=True)

    total_groups = len(groups)
    writable_groups = sum(1 for g in groups if g["can_send"])
    restricted_groups = total_groups - writable_groups
    total_members = sum(g["members_count"] for g in groups)

    return {
        "total_groups": total_groups,
        "writable_groups": writable_groups,
        "restricted_groups": restricted_groups,
        "total_members": total_members,
    }


async def mark_user_blocked(user_id: int):
    """Mark a user as blocked (add to banned_users if not already there)."""
    async with get_db_connection() as db:
        await db.execute(
            "INSERT INTO banned_users (user_id, violation_count) VALUES (?, 0) ON CONFLICT (user_id) DO NOTHING",
            (user_id,)
        )
        await db.commit()


async def search_users(query: str):
    query = query.strip().lstrip("@")
    async with get_db_connection() as db:
        if query.isdigit():
            uid = int(query)
            async with db.execute("""
                SELECT DISTINCT user_id FROM (
                    SELECT user_id FROM known_users WHERE user_id = ?
                    UNION SELECT user_id FROM users WHERE user_id = ?
                    UNION SELECT user_id FROM free_users WHERE user_id = ?
                    UNION SELECT user_id FROM banned_users WHERE user_id = ?
                    UNION SELECT owner_id AS user_id FROM scraped_groups WHERE owner_id = ?
                )
            """, (uid, uid, uid, uid, uid)) as cursor:
                rows = await cursor.fetchall()
                return [r[0] for r in rows]
        async with db.execute(
            "SELECT user_id FROM known_users WHERE username ILIKE $1",
            f"%{query}%"
        ) as cursor:
            rows = await cursor.fetchall()
            ids = [r[0] for r in rows]
        if not ids:
            async with db.execute(
                "SELECT DISTINCT user_id FROM scraped_members WHERE username ILIKE $1 LIMIT 20",
                f"%{query}%"
            ) as cursor:
                rows = await cursor.fetchall()
                ids = [r[0] for r in rows]
        return ids

async def get_user_database_stats(owner_id: int):
    groups = await get_all_scraped_groups(owner_id=owner_id)
    total_members = 0
    for g in groups:
        total_members += await get_group_member_count(g["group_id"])
    return {"group_count": len(groups), "total_members": total_members, "groups": groups}

async def delete_user_databases(owner_id: int):
    groups = await get_all_scraped_groups(owner_id=owner_id)
    for g in groups:
        await delete_scraped_group(g["group_id"])
    return len(groups)

async def get_all_banned_users():
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT user_id, violation_count FROM banned_users ORDER BY violation_count DESC"
        ) as cursor:
            rows = await cursor.fetchall()
            return [{"user_id": r[0], "violation_count": r[1]} for r in rows]

async def get_admin_stats():
    async with get_db_connection() as db:
        stats = {}
        for table, key in [
            ("known_users", "total_known"),
            ("users", "subscribed"),
            ("free_users", "free"),
            ("banned_users", "banned"),
            ("scraped_groups", "databases"),
            ("scraped_members", "total_scraped_members"),
        ]:
            async with db.execute(f"SELECT COUNT(*) FROM {table}") as cursor:
                row = await cursor.fetchone()
                stats[key] = row[0] if row else 0
        import time
        now = int(time.time())
        async with db.execute("SELECT COUNT(*) FROM users WHERE expiry_date > ?", (now,)) as cursor:
            row = await cursor.fetchone()
            stats["active_subs"] = row[0] if row else 0
        return stats


async def get_user_funnel_stats() -> dict:
    async with get_db_connection() as db:
        async with db.execute("SELECT user_id FROM known_users") as cursor:
            known_rows = await cursor.fetchall()
        async with db.execute("SELECT user_id FROM users") as cursor:
            user_rows = await cursor.fetchall()

    known_ids = {r[0] for r in known_rows}
    approved_ids = {r[0] for r in user_rows}

    pending = await get_pending_approvals()
    middle_ids = {p["user_id"] for p in pending}

    total_ids = known_ids | approved_ids

    total = len(total_ids)
    successful = len(approved_ids)
    middle = len(middle_ids - approved_ids)
    beginner = max(0, total - successful - middle)

    return {
        "total": total,
        "beginner": beginner,
        "middle": middle,
        "successful": successful,
    }


async def _ensure_pending_approvals_table():
    async with get_db_connection() as db:
        await db.execute('''
            CREATE TABLE IF NOT EXISTS pending_approvals (
                user_id BIGINT PRIMARY KEY,
                created_at BIGINT DEFAULT 0,
                phone TEXT
            )
        ''')
        await db.commit()


async def add_pending_approval(user_id: int, phone: str = None) -> bool:
    try:
        await _ensure_pending_approvals_table()
        import time
        now = int(time.time())
        async with get_db_connection() as db:
            await db.execute('''
                INSERT INTO pending_approvals (user_id, created_at, phone)
                VALUES ($1, $2, $3)
                ON CONFLICT (user_id) DO UPDATE SET created_at = $2, phone = $3
            ''', (user_id, now, phone))
            await db.commit()
        return True
    except Exception as e:
        logger.warning(f"add_pending_approval ({user_id}) xatolik: {e}")
        return False


async def remove_pending_approval(user_id: int) -> bool:
    try:
        await _ensure_pending_approvals_table()
        async with get_db_connection() as db:
            await db.execute("DELETE FROM pending_approvals WHERE user_id = $1", (user_id,))
            await db.commit()
        return True
    except Exception as e:
        logger.warning(f"remove_pending_approval ({user_id}) xatolik: {e}")
        return False


def _session_file_pending_ids() -> set:
    import os
    from config import SESSIONS_DIR
    session_ids = set()
    try:
        for fname in os.listdir(SESSIONS_DIR):
            if fname.startswith("user_") and fname.endswith(".session") and "_acc_" not in fname:
                try:
                    session_ids.add(int(fname[len("user_"):-len(".session")]))
                except ValueError:
                    continue
    except OSError:
        pass
    return session_ids


async def get_pending_approvals() -> list:
    await _ensure_pending_approvals_table()
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT user_id, created_at, phone FROM pending_approvals ORDER BY created_at ASC"
        ) as cursor:
            rows = await cursor.fetchall()

    if rows:
        return [{"user_id": r[0], "created_at": r[1] or 0, "phone": r[2]} for r in rows]

    session_ids = _session_file_pending_ids()
    async with get_db_connection() as db:
        async with db.execute("SELECT user_id FROM users") as cursor:
            user_rows = await cursor.fetchall()
    approved_ids = {r[0] for r in user_rows}

    pending = sorted(session_ids - approved_ids)
    result = []
    import time
    now = int(time.time())
    for uid in pending:
        try:
            async with get_db_connection() as db:
                await db.execute('''
                    INSERT INTO pending_approvals (user_id, created_at, phone)
                    VALUES ($1, $2, NULL) ON CONFLICT (user_id) DO NOTHING
                ''', (uid, now))
                await db.commit()
        except Exception as e:
            logger.warning(f"backfill pending_approvals ({uid}): {e}")
        result.append({"user_id": uid, "created_at": 0, "phone": None})
    return result

async def get_user_full_profile(user_id: int):
    known = await get_known_user(user_id)
    sub_expiry = await get_user_subscription(user_id)
    is_free = await is_free_user(user_id)
    violations = await get_violation_count(user_id)
    db_stats = await get_user_database_stats(user_id)

    username = known.get("username") if known else None
    first_name = known.get("first_name") if known else None
    if not username or not first_name:
        scraped = await get_user_info_from_scraped(user_id)
        if scraped:
            username = username or scraped.get("username")
            first_name = first_name or scraped.get("first_name")

    async with get_db_connection() as db:
        async with db.execute(
            "SELECT expiry_date, warned, username, first_name FROM users WHERE user_id = ?",
            (user_id,)
        ) as cursor:
            user_row = await cursor.fetchone()
    if user_row:
        username = username or user_row[2]
        first_name = first_name or user_row[3]

    return {
        "user_id": user_id,
        "username": username,
        "first_name": first_name,
        "joined_date": known.get("joined_date") if known else None,
        "last_seen": known.get("last_seen") if known else None,
        "expiry_date": sub_expiry,
        "warned": user_row[1] if user_row else False,
        "is_free": is_free,
        "violation_count": violations,
        "database_count": db_stats["group_count"],
        "total_members": db_stats["total_members"],
        "groups": db_stats["groups"],
    }


async def add_update(title: str, content: str, created_by: int):
    import time
    now = int(time.time())
    async with get_db_connection() as db:
        cursor = await db.execute(
            "INSERT INTO updates (title, content, created_at, created_by) VALUES (?, ?, ?, ?)",
            (title, content, now, created_by)
        )
        await db.commit()
        return cursor.lastrowid

async def get_all_updates():
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT id, title, content, created_at, created_by FROM updates ORDER BY created_at DESC"
        ) as cursor:
            rows = await cursor.fetchall()
            return [{"id": r[0], "title": r[1], "content": r[2], "created_at": r[3], "created_by": r[4]} for r in rows]

async def get_latest_update():
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT id, title, content, created_at, created_by FROM updates ORDER BY created_at DESC LIMIT 1"
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                return None
            return {"id": row[0], "title": row[1], "content": row[2], "created_at": row[3], "created_by": row[4]}

async def get_update_by_id(update_id: int):
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT id, title, content, created_at, created_by FROM updates WHERE id = ?",
            (update_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                return None
            return {"id": row[0], "title": row[1], "content": row[2], "created_at": row[3], "created_by": row[4]}

async def delete_update(update_id: int):
    async with get_db_connection() as db:
        await db.execute("DELETE FROM updates WHERE id = ?", (update_id,))
        await db.execute("DELETE FROM read_updates WHERE update_id = ?", (update_id,))
        await db.commit()

async def mark_update_read(user_id: int, update_id: int):
    async with get_db_connection() as db:
        await db.execute(
            "INSERT INTO read_updates (user_id, update_id) VALUES (?, ?) ON CONFLICT (user_id, update_id) DO NOTHING",
            (user_id, update_id)
        )
        await db.commit()

async def has_user_read_update(user_id: int, update_id: int) -> bool:
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT 1 FROM read_updates WHERE user_id = ? AND update_id = ?",
            (user_id, update_id)
        ) as cursor:
            return bool(await cursor.fetchone())

async def get_unread_updates_count(user_id: int) -> int:
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT COUNT(*) FROM updates WHERE id NOT IN (SELECT update_id FROM read_updates WHERE user_id = ?)",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else 0

async def get_update_notification_pref(user_id: int) -> bool:
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT disable_update_notifications FROM user_preferences WHERE user_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return bool(row[0]) if row else False

async def get_user_utag_commands(user_id: int) -> dict:
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT utag_atag_cmd, utag_stop_cmd, utag_pause_cmd, utag_resume_cmd FROM user_preferences WHERE user_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
    if row:
        return {
            "atag": row[0] if row[0] else "atag",
            "stop": row[1] if row[1] else "stop",
            "pause": row[2] if row[2] else "pause",
            "resume": row[3] if row[3] else "resume",
        }
    return {"atag": "atag", "stop": "stop", "pause": "pause", "resume": "resume"}


async def save_user_utag_command(user_id: int, cmd_type: str, command: str):
    existing = await get_user_utag_commands(user_id)
    atag = command if cmd_type == "atag" else existing["atag"]
    stop = command if cmd_type == "stop" else existing["stop"]
    pause = command if cmd_type == "pause" else existing["pause"]
    resume = command if cmd_type == "resume" else existing["resume"]
    
    async with get_db_connection() as db:
        await db.execute('''
            INSERT INTO user_preferences (user_id, utag_atag_cmd, utag_stop_cmd, utag_pause_cmd, utag_resume_cmd)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET utag_atag_cmd=?, utag_stop_cmd=?, utag_pause_cmd=?, utag_resume_cmd=?
        ''', (user_id, atag, stop, pause, resume, atag, stop, pause, resume))
        await db.commit()


async def set_update_notification_pref(user_id: int, disabled: bool):
    async with get_db_connection() as db:
        await db.execute('''
            INSERT INTO user_preferences (user_id, disable_update_notifications)
            VALUES (?, ?)
            ON CONFLICT(user_id) DO UPDATE SET disable_update_notifications=?
        ''', (user_id, 1 if disabled else 0, 1 if disabled else 0))
        await db.commit()

async def get_last_nakrutka_time(user_id: int) -> int:
    async with get_db_connection() as db:
        async with db.execute("SELECT last_nakrutka_time FROM user_limits WHERE user_id = ?", (user_id,)) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else 0

async def update_last_nakrutka_time(user_id: int, timestamp: int):
    async with get_db_connection() as db:
        await db.execute('''
            INSERT INTO user_limits (user_id, last_nakrutka_time)
            VALUES (?, ?)
            ON CONFLICT(user_id) DO UPDATE SET last_nakrutka_time = ?
        ''', (user_id, timestamp, timestamp))
        await db.commit()

async def log_user_action(user_id: int, action: str):
    import time
    now = int(time.time())
    async with get_db_connection() as db:
        await db.execute(
            "INSERT INTO user_actions (user_id, action, timestamp) VALUES (?, ?, ?)",
            (user_id, action, now)
        )
        await db.commit()

async def get_user_recent_actions(user_id: int, limit: int = 10):
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT action, timestamp FROM user_actions WHERE user_id = ? ORDER BY timestamp DESC LIMIT ?",
            (user_id, limit)
        ) as cursor:
            rows = await cursor.fetchall()
            return [{"action": r[0], "timestamp": r[1]} for r in rows]


_admin_cols_ensured = False
_db_tables_initialized = False


async def init_database_tables():
    """Initialize all core database tables if they don't exist."""
    global _db_tables_initialized
    if _db_tables_initialized:
        return
    
    async with get_db_connection() as db:
        # Core user tables
        await db.execute('''
            CREATE TABLE IF NOT EXISTS known_users (
                user_id BIGINT PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                joined_date BIGINT NOT NULL,
                last_seen BIGINT NOT NULL,
                language TEXT DEFAULT 'uz'
            )
        ''')
        
        await db.execute('''
            CREATE TABLE IF NOT EXISTS users (
                user_id BIGINT PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                joined_date BIGINT NOT NULL,
                last_seen BIGINT NOT NULL,
                language TEXT DEFAULT 'uz',
                expiry_date BIGINT,
                warned INTEGER DEFAULT 0,
                is_active INTEGER DEFAULT 1,
                plan_tier VARCHAR(16) DEFAULT 'none'
            )
        ''')
        # Backfill is_active column for existing databases that lack it
        await db.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS is_active INTEGER DEFAULT 1')
        await db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS plan_tier VARCHAR(16) DEFAULT 'none'")
        await db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS noads_until BIGINT DEFAULT 0")
        await db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS original_bio TEXT DEFAULT ''")
        await db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS bio_tamper_count INTEGER DEFAULT 0")
        await db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS bio_ad_active INTEGER DEFAULT 0")
        await db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS trial_used INTEGER DEFAULT 0")
        await db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS is_trial INTEGER DEFAULT 0")
        
        await db.execute('''
            CREATE TABLE IF NOT EXISTS free_users (
                user_id BIGINT PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                joined_date BIGINT NOT NULL,
                last_seen BIGINT NOT NULL,
                language TEXT DEFAULT 'uz'
            )
        ''')
        
        await db.execute('''
            CREATE TABLE IF NOT EXISTS banned_users (
                user_id BIGINT PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                joined_date BIGINT NOT NULL,
                last_seen BIGINT NOT NULL,
                language TEXT DEFAULT 'uz'
            )
        ''')
                # Backfill violation_count column for existing databases that lack it
        try:
            await db.execute("ALTER TABLE banned_users ADD COLUMN IF NOT EXISTS violation_count INTEGER DEFAULT 0")
        except Exception:
            pass
        # Scraper tables
        await db.execute('''
            CREATE TABLE IF NOT EXISTS scraped_groups (
                chat_id BIGINT PRIMARY KEY,
                title TEXT,
                owner_id BIGINT,
                member_count INTEGER DEFAULT 0,
                last_scraped BIGINT
            )
        ''')
        
        await db.execute('''
            CREATE TABLE IF NOT EXISTS scraped_members (
                chat_id BIGINT,
                user_id BIGINT,
                username TEXT,
                first_name TEXT,
                last_seen BIGINT,
                PRIMARY KEY (chat_id, user_id)
            )
        ''')
        
        # Referral tables
        await db.execute('''
            CREATE TABLE IF NOT EXISTS referrals (
                user_id BIGINT PRIMARY KEY,
                referrer_id BIGINT NOT NULL,
                created_at BIGINT NOT NULL
            )
        ''')
        
        await db.execute('''
            CREATE TABLE IF NOT EXISTS referral_bonuses (
                user_id BIGINT PRIMARY KEY,
                pending_days INTEGER NOT NULL DEFAULT 0
            )
        ''')
        
        # Approval tables
        await db.execute('''
            CREATE TABLE IF NOT EXISTS pending_approvals (
                user_id BIGINT PRIMARY KEY,
                created_at BIGINT DEFAULT 0,
                phone TEXT
            )
        ''')

        # Mini App login sessions
        await db.execute('''
            CREATE TABLE IF NOT EXISTS user_sessions (
                user_id BIGINT PRIMARY KEY,
                session_str TEXT,
                created_at BIGINT DEFAULT 0,
                last_used BIGINT DEFAULT 0
            )
        ''')

        await db.execute('''
            CREATE TABLE IF NOT EXISTS login_sessions (
                user_id BIGINT PRIMARY KEY,
                phone TEXT,
                session_str TEXT,
                step TEXT DEFAULT 'idle',
                phone_code_hash TEXT,
                created_at BIGINT DEFAULT 0,
                updated_at BIGINT DEFAULT 0
            )
        ''')

        # Admin loglari
        await db.execute('''
            CREATE TABLE IF NOT EXISTS admin_logs (
                id SERIAL PRIMARY KEY,
                admin_id BIGINT NOT NULL,
                action TEXT NOT NULL,
                target_id BIGINT,
                details TEXT,
                timestamp BIGINT NOT NULL
            )
        ''')

        # Foydalanuvchi harakatlari
        await db.execute('''
            CREATE TABLE IF NOT EXISTS user_actions (
                id SERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL,
                action TEXT NOT NULL,
                timestamp BIGINT NOT NULL
            )
        ''')

        # To'lovlar
        await db.execute('''
            CREATE TABLE IF NOT EXISTS payments (
                payment_id TEXT PRIMARY KEY,
                user_id BIGINT NOT NULL,
                amount INTEGER NOT NULL,
                currency TEXT NOT NULL,
                invoice_payload TEXT,
                status TEXT NOT NULL DEFAULT 'paid',
                grant_status TEXT NOT NULL DEFAULT 'pending',
                granted_expiry BIGINT DEFAULT 0,
                created_at BIGINT DEFAULT 0,
                granted_at BIGINT DEFAULT 0
            )
        ''')

        # Adminlar
        await db.execute('''
            CREATE TABLE IF NOT EXISTS admins (
                admin_id BIGINT PRIMARY KEY,
                joined_date BIGINT NOT NULL,
                admin_date BIGINT NOT NULL,
                can_add_admin INTEGER DEFAULT 0,
                can_ban INTEGER DEFAULT 0,
                can_clear_db INTEGER DEFAULT 0,
                can_broadcast INTEGER DEFAULT 0,
                can_manage_users INTEGER DEFAULT 1,
                can_manage_scraper INTEGER DEFAULT 1,
                can_use_owner_ux INTEGER DEFAULT 1,
                can_manage_xp INTEGER DEFAULT 1,
                can_manage_promo INTEGER DEFAULT 0,
                can_manage_penalty INTEGER DEFAULT 0,
                can_manage_vencoin INTEGER DEFAULT 0,
                can_manage_ai INTEGER DEFAULT 0,
                can_manage_alarm INTEGER DEFAULT 0
            )
        ''')

        # Yangilanishlar
        await db.execute('''
            CREATE TABLE IF NOT EXISTS updates (
                id SERIAL PRIMARY KEY,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at BIGINT NOT NULL,
                created_by BIGINT NOT NULL
            )
        ''')

        # O'qilgan yangilanishlar
        await db.execute('''
            CREATE TABLE IF NOT EXISTS read_updates (
                user_id BIGINT NOT NULL,
                update_id INTEGER NOT NULL,
                PRIMARY KEY (user_id, update_id)
            )
        ''')

        # Foydalanuvchi sozlamalari
        await db.execute('''
            CREATE TABLE IF NOT EXISTS user_preferences (
                user_id BIGINT PRIMARY KEY,
                disable_update_notifications INTEGER DEFAULT 0,
                utag_atag_cmd TEXT DEFAULT 'atag',
                utag_stop_cmd TEXT DEFAULT 'stop',
                utag_pause_cmd TEXT DEFAULT 'pause',
                utag_resume_cmd TEXT DEFAULT 'resume'
            )
        ''')

        # Foydalanuvchi limitleri
        await db.execute('''
            CREATE TABLE IF NOT EXISTS user_limits (
                user_id BIGINT PRIMARY KEY,
                last_nakrutka_time BIGINT DEFAULT 0
            )
        ''')

        # Feature flags
        await db.execute('''
            CREATE TABLE IF NOT EXISTS user_feature_flags (
                user_id BIGINT NOT NULL,
                feature TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY (user_id, feature)
            )
        ''')
        
        await db.execute('''
            CREATE TABLE IF NOT EXISTS bot_settings (
                key TEXT PRIMARY KEY,
                value TEXT
            )
        ''')
        # Seed default free trial settings
        await db.execute(
            "INSERT INTO bot_settings (key, value) VALUES ('free_trial_enabled', '1') ON CONFLICT(key) DO NOTHING"
        )
        await db.execute(
            "INSERT INTO bot_settings (key, value) VALUES ('free_trial_days', '3') ON CONFLICT(key) DO NOTHING"
        )
        
        # Complaints
        await db.execute('''
            CREATE TABLE IF NOT EXISTS complaints (
                id SERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL,
                username TEXT,
                message TEXT NOT NULL,
                status TEXT DEFAULT 'pending',
                created_at BIGINT NOT NULL,
                reply TEXT
            )
        ''')
        
        # User activity stats
        await db.execute('''
            CREATE TABLE IF NOT EXISTS user_activity_stats (
                user_id BIGINT PRIMARY KEY,
                utag_count INTEGER DEFAULT 0,
                scraper_count INTEGER DEFAULT 0,
                massdm_count INTEGER DEFAULT 0,
                utag_members_count INTEGER DEFAULT 0,
                scraper_members_count INTEGER DEFAULT 0,
                massdm_members_count INTEGER DEFAULT 0,
                daily_utag_count INTEGER DEFAULT 0,
                daily_scraper_count INTEGER DEFAULT 0,
                daily_massdm_count INTEGER DEFAULT 0,
                daily_utag_members INTEGER DEFAULT 0,
                daily_scraper_members INTEGER DEFAULT 0,
                daily_massdm_members INTEGER DEFAULT 0,
                last_activity BIGINT,
                last_daily_reset BIGINT
            )
        ''')
        
        # Group challenges
        await db.execute('''
            CREATE TABLE IF NOT EXISTS group_challenges (
                id SERIAL PRIMARY KEY,
                chat_id BIGINT NOT NULL,
                title TEXT NOT NULL,
                description TEXT,
                start_date BIGINT,
                end_date BIGINT,
                status TEXT DEFAULT 'active'
            )
        ''')
                # Backfill challenge columns for existing databases that lack them
        for col_sql in (
            "ALTER TABLE group_challenges ADD COLUMN IF NOT EXISTS challenge_type TEXT DEFAULT 'generic'",
            "ALTER TABLE group_challenges ADD COLUMN IF NOT EXISTS target_count INTEGER DEFAULT 0",
            "ALTER TABLE group_challenges ADD COLUMN IF NOT EXISTS current_count INTEGER DEFAULT 0",
            "ALTER TABLE group_challenges ADD COLUMN IF NOT EXISTS start_time BIGINT",
            "ALTER TABLE group_challenges ADD COLUMN IF NOT EXISTS end_time BIGINT DEFAULT 0",
            "ALTER TABLE group_challenges ADD COLUMN IF NOT EXISTS is_completed BOOLEAN DEFAULT FALSE",
            "ALTER TABLE group_challenges ADD COLUMN IF NOT EXISTS is_active BOOLEAN DEFAULT TRUE",
            "ALTER TABLE group_challenges ADD COLUMN IF NOT EXISTS created_by BIGINT",
        ):
            try:
                await db.execute(col_sql)
            except Exception:
                pass
        # Group stats
        await db.execute('''
            CREATE TABLE IF NOT EXISTS group_user_activity (
                chat_id BIGINT,
                user_id BIGINT,
                first_name TEXT,
                username TEXT,
                message_count INTEGER DEFAULT 0,
                last_active BIGINT,
                PRIMARY KEY (chat_id, user_id)
            )
        ''')
# Add missing columns to group_user_activity for existing databases
        for col_sql in (
            "ALTER TABLE group_user_activity ADD COLUMN IF NOT EXISTS daily_messages INTEGER DEFAULT 0",
            "ALTER TABLE group_user_activity ADD COLUMN IF NOT EXISTS weekly_messages INTEGER DEFAULT 0",
            "ALTER TABLE group_user_activity ADD COLUMN IF NOT EXISTS total_messages INTEGER DEFAULT 0",
            "ALTER TABLE group_user_activity ADD COLUMN IF NOT EXISTS last_msg_date TIMESTAMP",
            "ALTER TABLE group_user_activity ADD COLUMN IF NOT EXISTS last_week_number INTEGER",
            "ALTER TABLE group_user_activity ADD COLUMN IF NOT EXISTS last_active_time BIGINT",
        ):
            try:
                await db.execute(col_sql)
            except Exception:
                pass
        
        # last_active_time is already BIGINT, no migration needed
        
        await db.execute('''
            CREATE TABLE IF NOT EXISTS group_stats_settings (
                chat_id BIGINT PRIMARY KEY,
                is_enabled BOOLEAN DEFAULT TRUE,
                ignore_bots BOOLEAN DEFAULT TRUE,
                update_interval INTEGER DEFAULT 300
            )
        ''')
                # Backfill group stats settings columns for existing databases that lack them
        for col_sql in (
            "ALTER TABLE group_stats_settings ADD COLUMN IF NOT EXISTS ignore_admins BOOLEAN DEFAULT TRUE",
            "ALTER TABLE group_stats_settings ADD COLUMN IF NOT EXISTS top_limit INTEGER DEFAULT 20",
            "ALTER TABLE group_stats_settings ADD COLUMN IF NOT EXISTS min_msg_len INTEGER DEFAULT 1",
        ):
            try:
                await db.execute(col_sql)
            except Exception:
                pass
        # Group XP
        await db.execute('''
            CREATE TABLE IF NOT EXISTS group_user_xp (
                chat_id BIGINT,
                user_id BIGINT,
                xp BIGINT DEFAULT 0,
                level INTEGER DEFAULT 0,
                last_xp_gain BIGINT,
                PRIMARY KEY (chat_id, user_id)
            )
        ''')
        
        await db.execute('''
            CREATE TABLE IF NOT EXISTS group_xp_settings (
                chat_id BIGINT PRIMARY KEY,
                is_enabled BOOLEAN DEFAULT TRUE,
                announce_levelup BOOLEAN DEFAULT TRUE,
                xp_per_message INTEGER DEFAULT 1
            )
        ''')
        
        # UTAG tables
        # Create utag_timers if missing (no data wipe on restart)
        await db.execute('''
            CREATE TABLE IF NOT EXISTS utag_timers (
                id SERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL,
                chat_id BIGINT NOT NULL,
                message_text TEXT,
                interval_minutes INTEGER,
                repeat_count INTEGER DEFAULT 1,
                repeat_delay INTEGER DEFAULT 0,
                is_active INTEGER DEFAULT 1,
                last_sent BIGINT,
                created_at BIGINT NOT NULL
            )
        ''')
        for _col, _type in (
            ("message_text", "TEXT"),
            ("interval_minutes", "INTEGER"),
            ("repeat_count", "INTEGER DEFAULT 1"),
            ("repeat_delay", "INTEGER DEFAULT 0"),
            ("is_active", "INTEGER DEFAULT 1"),
            ("last_sent", "BIGINT"),
            ("created_at", "BIGINT"),
        ):
            try:
                await db.execute(f"ALTER TABLE utag_timers ADD COLUMN IF NOT EXISTS {_col} {_type}")
            except Exception:
                pass
        
        await db.execute('''
            CREATE TABLE IF NOT EXISTS utag_custom_commands (
                id SERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL,
                command TEXT NOT NULL,
                message TEXT NOT NULL,
                created_at BIGINT NOT NULL
            )
        ''')
        
        # ---- Migrate legacy subscription-discount promos out of the
        # `promo_codes` name so it can host VenCoin promo codes (spec).
        try:
            if SQLITE_MODE:
                async with db.execute("PRAGMA table_info(promo_codes)") as _pc:
                    _pcols = [r[1] for r in await _pc.fetchall()]
            else:
                async with db.execute(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'promo_codes'"
                ) as _pc:
                    _pcols = [r[0] for r in await _pc.fetchall()]
            if _pcols and "discount_percent" in _pcols:
                await db.execute("ALTER TABLE promo_codes RENAME TO subscription_promo_codes")
                logger.info("Migrated legacy subscription promos -> subscription_promo_codes")
        except Exception as _mig_err:
            logger.debug(f"promo_codes migration skipped: {_mig_err}")
        # Migrate usage rows (separate try — table may not exist)
        try:
            async with db.execute("SELECT 1 FROM subscription_promo_codes LIMIT 1") as _t:
                await _t.fetchone()
            # Check if promo_code_usage table exists before renaming
            if SQLITE_MODE:
                async with db.execute("PRAGMA table_info(promo_code_usage)") as _chk:
                    _cols = await _chk.fetchall()
                    if _cols:
                        await db.execute("ALTER TABLE promo_code_usage RENAME TO subscription_promo_code_usage_old")
                        await db.execute('''
                            CREATE TABLE subscription_promo_code_usage (
                                id SERIAL PRIMARY KEY,
                                promo_code_id INTEGER NOT NULL,
                                user_id BIGINT NOT NULL,
                                used_at BIGINT NOT NULL,
                                FOREIGN KEY (promo_code_id) REFERENCES subscription_promo_codes(id)
                            )
                        ''')
                        await db.execute('''
                            INSERT INTO subscription_promo_code_usage (id, promo_code_id, user_id, used_at)
                            SELECT id, promo_code_id, user_id, used_at FROM subscription_promo_code_usage_old
                        ''')
                        await db.execute("DROP TABLE subscription_promo_code_usage_old")
            else:
                async with db.execute(
                    "SELECT table_name FROM information_schema.tables WHERE table_name = 'promo_code_usage'"
                ) as _chk:
                    _exists = await _chk.fetchone()
                    if _exists:
                        await db.execute("ALTER TABLE promo_code_usage RENAME TO subscription_promo_code_usage_old")
                        await db.execute('''
                            CREATE TABLE subscription_promo_code_usage (
                                id SERIAL PRIMARY KEY,
                                promo_code_id INTEGER NOT NULL,
                                user_id BIGINT NOT NULL,
                                used_at BIGINT NOT NULL,
                                FOREIGN KEY (promo_code_id) REFERENCES subscription_promo_codes(id)
                            )
                        ''')
                        await db.execute('''
                            INSERT INTO subscription_promo_code_usage (id, promo_code_id, user_id, used_at)
                            SELECT id, promo_code_id, user_id, used_at FROM subscription_promo_code_usage_old
                        ''')
                        await db.execute("DROP TABLE subscription_promo_code_usage_old")
        except Exception as _mig2:
            logger.debug(f"promo usage migration skipped: {_mig2}")

        # Legacy subscription-discount promo codes (payment.py flow)
        await db.execute('''
            CREATE TABLE IF NOT EXISTS subscription_promo_codes (
                id SERIAL PRIMARY KEY,
                code TEXT NOT NULL UNIQUE,
                discount_percent INTEGER NOT NULL,
                description TEXT,
                max_uses INTEGER NOT NULL,
                used_count INTEGER DEFAULT 0,
                expires_at BIGINT NOT NULL,
                created_at BIGINT NOT NULL,
                created_by BIGINT NOT NULL,
                is_active INTEGER DEFAULT 1
            )
        ''')

        # Legacy subscription promo usage tracking
        await db.execute('''
            CREATE TABLE IF NOT EXISTS subscription_promo_code_usage (
                id SERIAL PRIMARY KEY,
                promo_code_id INTEGER NOT NULL,
                user_id BIGINT NOT NULL,
                used_at BIGINT NOT NULL,
                FOREIGN KEY (promo_code_id) REFERENCES subscription_promo_codes(id)
            )
        ''')

        # VenCoin promo codes (spec schema)
        await db.execute('''
            CREATE TABLE IF NOT EXISTS promo_codes (
                id SERIAL PRIMARY KEY,
                code VARCHAR(32) NOT NULL UNIQUE,
                reward INTEGER NOT NULL,
                max_uses INTEGER NOT NULL,
                used_count INTEGER DEFAULT 0,
                is_active INTEGER DEFAULT 1
            )
        ''')
        await db.execute('''
            CREATE TABLE IF NOT EXISTS promo_redemptions (
                id SERIAL PRIMARY KEY,
                promo_id INTEGER NOT NULL,
                user_id BIGINT NOT NULL,
                redeemed_at BIGINT NOT NULL,
                UNIQUE(promo_id, user_id)
            )
        ''')

        # Dynamic quests / daily tasks
        await db.execute('''
            CREATE TABLE IF NOT EXISTS quests (
                id SERIAL PRIMARY KEY,
                title TEXT NOT NULL,
                quest_type VARCHAR(20) NOT NULL,
                target_value TEXT,
                reward INTEGER NOT NULL,
                is_active INTEGER DEFAULT 1
            )
        ''')
        await db.execute('''
            CREATE TABLE IF NOT EXISTS user_quests (
                id SERIAL PRIMARY KEY,
                quest_id INTEGER NOT NULL,
                user_id BIGINT NOT NULL,
                completed_date VARCHAR(10) NOT NULL,
                UNIQUE(quest_id, user_id, completed_date)
            )
        ''')

        # Telegram Alarm Clock (Budilnik) — user alarms
        await db.execute('''
            CREATE TABLE IF NOT EXISTS user_alarms (
                user_id BIGINT PRIMARY KEY,
                alarm_time VARCHAR(5) NOT NULL,
                repeat_mode VARCHAR(16) NOT NULL DEFAULT 'daily',
                is_enabled INTEGER DEFAULT 1,
                snooze_until_ts BIGINT DEFAULT 0,
                last_triggered_date VARCHAR(10) DEFAULT '',
                ring_seconds INTEGER DEFAULT 20,
                pre_alert_date VARCHAR(10) DEFAULT '',
                snooze_count INTEGER DEFAULT 0
            )
        ''')
        for _ac in ("ring_seconds INTEGER DEFAULT 20", "pre_alert_date VARCHAR(10) DEFAULT ''", "snooze_count INTEGER DEFAULT 0"):
            try:
                await db.execute(f"ALTER TABLE user_alarms ADD COLUMN IF NOT EXISTS {_ac}")
            except Exception:
                pass
        
        # Bot groups tracking table for broadcast manager
        await db.execute('''
            CREATE TABLE IF NOT EXISTS bot_groups (
                chat_id BIGINT PRIMARY KEY,
                title TEXT,
                members_count INTEGER DEFAULT 0,
                can_send BOOLEAN DEFAULT TRUE,
                is_active BOOLEAN DEFAULT TRUE,
                updated_at BIGINT
            )
        ''')

        # MassDM settings table
        await db.execute('''
            CREATE TABLE IF NOT EXISTS massdm_settings (
                user_id BIGINT PRIMARY KEY,
                auto_stop_on_high_risk INTEGER DEFAULT 1
            )
        ''')
        
        # MassDM progress table
        await db.execute('''
            CREATE TABLE IF NOT EXISTS massdm_progress (
                user_id BIGINT NOT NULL,
                group_id BIGINT NOT NULL,
                last_index INTEGER DEFAULT 0,
                updated_at BIGINT NOT NULL,
                PRIMARY KEY (user_id, group_id)
            )
        ''')

        # MassDM auto-stopped tasks table
        await db.execute('''
            CREATE TABLE IF NOT EXISTS massdm_auto_stopped (
                stop_key TEXT PRIMARY KEY,
                user_id BIGINT NOT NULL,
                group_id TEXT,
                resume_after BIGINT,
                reason TEXT,
                message_to_copy_id BIGINT,
                delay_hours INTEGER,
                created_at BIGINT
            )
        ''')

        # Auto-Secretary (Avto-kotib) tables
        await db.execute('''
            CREATE TABLE IF NOT EXISTS user_auto_secretary (
                user_id BIGINT PRIMARY KEY,
                is_enabled INTEGER DEFAULT 0,
                reply_text TEXT DEFAULT '',
                entities_json TEXT DEFAULT '[]',
                cooldown_hours INTEGER DEFAULT 6
            )
        ''')
        await db.execute('''
            CREATE TABLE IF NOT EXISTS auto_secretary_logs (
                owner_id BIGINT NOT NULL,
                sender_id BIGINT NOT NULL,
                last_replied_at BIGINT NOT NULL,
                PRIMARY KEY (owner_id, sender_id)
            )
        ''')

        # Holidays & birthdays tables
        await db.execute('''
            CREATE TABLE IF NOT EXISTS holidays (
                id SERIAL PRIMARY KEY,
                name TEXT NOT NULL,
                date_str VARCHAR(5) NOT NULL,
                greeting_text TEXT,
                days_before INTEGER DEFAULT 0,
                last_sent_year INTEGER,
                send_time TEXT DEFAULT '09:00'
            )
        ''')
        try:
            await db.execute("ALTER TABLE holidays ADD COLUMN IF NOT EXISTS days_before INTEGER DEFAULT 0")
        except Exception:
            pass
        try:
            await db.execute("ALTER TABLE holidays ADD COLUMN IF NOT EXISTS last_sent_year INTEGER")
        except Exception:
            pass
        try:
            await db.execute("ALTER TABLE holidays ADD COLUMN IF NOT EXISTS send_time TEXT DEFAULT '09:00'")
        except Exception:
            pass

        # 3-day expiring mass VenCoin gift (Bayram Sovg'asi / Airdrop)
        await db.execute('''
            CREATE TABLE IF NOT EXISTS holiday_drops (
                id SERIAL PRIMARY KEY,
                amount REAL NOT NULL,
                title TEXT,
                note TEXT,
                created_at TEXT,
                expires_at TEXT
            )
        ''')
        await db.execute('''
            CREATE TABLE IF NOT EXISTS holiday_drop_claims (
                drop_id INTEGER NOT NULL,
                user_id BIGINT NOT NULL,
                claimed_at TEXT,
                UNIQUE(drop_id, user_id)
            )
        ''')
        # Defensive column checks (older DBs may lack note/title/created_by)
        for _col, _type in (
            ("title", "TEXT"), ("note", "TEXT"),
            ("created_at", "TEXT"), ("expires_at", "TEXT"),
            ("created_by", "BIGINT"),
        ):
            try:
                await db.execute(f"ALTER TABLE holiday_drops ADD COLUMN IF NOT EXISTS {_col} {_type}")
            except Exception:
                pass

        # VenCoin currency columns (canonical store: known_users)
        # NOTE: vencoin uses REAL for fractional (2-decimal) support.
        # SQLite INTEGER-affinity columns already preserve non-lossless REALs,
        # but we migrate Postgres INTEGER -> REAL cleanly below.
        for _tbl in ("known_users", "users"):
            for _col, _type in (
                ("vencoin", "REAL DEFAULT 0"),
                ("last_name", "TEXT"),
                ("birthday_locked", "INTEGER DEFAULT 0"),
                ("streak_days", "INTEGER DEFAULT 0"),
                ("last_checkin_ts", "BIGINT DEFAULT 0"),
                ("streak_freezes", "INTEGER DEFAULT 0"),
                ("daily_utag_count", "INTEGER DEFAULT 0"),
                ("daily_utag_date", "VARCHAR(10)"),
                ("daily_utag_rewarded", "INTEGER DEFAULT 0"),
            ):
                try:
                    await db.execute(f"ALTER TABLE {_tbl} ADD COLUMN IF NOT EXISTS {_col} {_type}")
                except Exception:
                    pass

        # Migrate vencoin INTEGER -> REAL for Postgres (SQLite handles REAL in INTEGER-affinity natively)
        if not SQLITE_MODE:
            for _tbl in ("known_users", "users"):
                try:
                    await db.execute(f"ALTER TABLE {_tbl} ALTER COLUMN vencoin TYPE REAL USING vencoin::REAL")
                except Exception:
                    pass
        else:
            # SQLite: ensure existing vencoin values are treated as REAL by rebuilding column type
            # SQLite doesn't support ALTER COLUMN TYPE, but INTEGER affinity preserves non-lossless REALs.
            # We verify the column exists and values are numeric; fractional values will be stored as REAL.
            pass

        # Privacy / activity columns
        for _tbl in ("known_users", "users"):
            for _col, _type in (
                ("last_active_ts", "BIGINT DEFAULT 0"),
                ("allow_gifts", "INTEGER DEFAULT 1"),
                ("notify_holidays", "INTEGER DEFAULT 1"),
                ("public_birthday", "INTEGER DEFAULT 1"),
            ):
                try:
                    await db.execute(f"ALTER TABLE {_tbl} ADD COLUMN IF NOT EXISTS {_col} {_type}")
                except Exception:
                    pass

        # System stats key-value store (treasury, log group, etc.)
        await db.execute('''
            CREATE TABLE IF NOT EXISTS system_stats (
                stat_key TEXT PRIMARY KEY,
                stat_value TEXT
            )
        ''')
        await db.execute(
            "INSERT INTO system_stats (stat_key, stat_value) VALUES ('bot_treasury', '0') ON CONFLICT(stat_key) DO NOTHING"
        )

        # Gift catalog & user gifts tables
        await db.execute('''
            CREATE TABLE IF NOT EXISTS gift_catalog (
                id SERIAL PRIMARY KEY,
                name TEXT NOT NULL,
                emoji VARCHAR(16),
                price REAL NOT NULL DEFAULT 0
            )
        ''')
        await db.execute('''
            CREATE TABLE IF NOT EXISTS user_gifts (
                id SERIAL PRIMARY KEY,
                sender_id BIGINT NOT NULL,
                receiver_id BIGINT NOT NULL,
                gift_id INTEGER NOT NULL,
                message TEXT,
                created_at BIGINT,
                gift_key TEXT,
                gift_name TEXT,
                gift_emoji TEXT,
                price_vc REAL DEFAULT 0,
                is_anonymous INTEGER DEFAULT 0,
                status TEXT DEFAULT 'active',
                converted_vc REAL DEFAULT 0,
                converted_at BIGINT
            )
        ''')
        # Extend existing user_gifts with fractional/conversion columns (idempotent)
        for _col, _type in (
            ("gift_key", "TEXT"),
            ("gift_name", "TEXT"),
            ("gift_emoji", "TEXT"),
            ("price_vc", "REAL DEFAULT 0"),
            ("is_anonymous", "INTEGER DEFAULT 0"),
            ("status", "TEXT DEFAULT 'active'"),
            ("converted_vc", "REAL DEFAULT 0"),
            ("converted_at", "BIGINT"),
        ):
            try:
                await db.execute(f"ALTER TABLE user_gifts ADD COLUMN IF NOT EXISTS {_col} {_type}")
            except Exception:
                pass
        # Migrate gift_catalog price INTEGER -> REAL for Postgres
        if not SQLITE_MODE:
            try:
                await db.execute("ALTER TABLE gift_catalog ALTER COLUMN price TYPE REAL USING price::REAL")
            except Exception:
                pass
        try:
            async with db.execute("SELECT COUNT(*) FROM gift_catalog") as _cur:
                _gcnt = await _cur.fetchone()
            if not _gcnt or _gcnt[0] == 0:
                for _gn, _ge, _gp in [
                    ("Atirgul", "🌹", 3), ("Tort", "🎂", 5),
                    ("Olmos", "💎", 10), ("Toj", "👑", 15),
                ]:
                    await db.execute(
                        "INSERT INTO gift_catalog (name, emoji, price) VALUES (?, ?, ?)",
                        (_gn, _ge, _gp),
                    )
            # One-time safe migration: scale legacy default gift prices (5/15/30/50) down.
            # Only rows still holding old defaults are touched; admin-customized prices preserved.
            for _gn, _old, _new in [
                ("Atirgul", 5, 3), ("Tort", 15, 5), ("Olmos", 30, 10), ("Toj", 50, 15),
            ]:
                await db.execute(
                    "UPDATE gift_catalog SET price = ? WHERE name = ? AND price = ?",
                    (_new, _gn, _old),
                )
        except Exception as e:
            logger.warning(f"Gift catalog seed failed: {e}")

        # Birthday columns (users table per spec; canonical storage is known_users)
        for _tbl in ("users", "known_users"):
            try:
                await db.execute(f"ALTER TABLE {_tbl} ADD COLUMN IF NOT EXISTS birthday VARCHAR(10)")
            except Exception:
                pass
            try:
                await db.execute(f"ALTER TABLE {_tbl} ADD COLUMN IF NOT EXISTS birthday_reminded_year INTEGER")
            except Exception:
                pass

        # Seed default Uzbekistan holidays if table is empty
        try:
            async with db.execute("SELECT COUNT(*) FROM holidays") as _cur:
                _cnt = await _cur.fetchone()
            if not _cnt or _cnt[0] == 0:
                _seed = [
                    ("Yangi yil", "01.01", "Yangi yilingiz bilan tabriklaymiz! 🎄 Omad, baxt va barcha rejangiz ro'yobga chiqsin! Yangi yilingiz muborak bo'lsin! 🎉"),
                    ("Vatan himoyachilari kuni", "14.01", "Vatan himoyachilari kuni bilan tabriklaymiz! 🇺🇿 Oqilona, jasur va vatanparvar bo'ling! Kunga omadingiz kelsin!"),
                    ("Xalqaro xotin-qizlar kuni", "08.03", "Xalqaro xotin-qizlar kuni bilan tabriklaymiz! 🌸 Siz — eng zo'r, eng go'zal va eng kuchli ayollarsiz! Baxtli va shod bo'ling!"),
                    ("Navro'z bayrami", "21.03", "Navro'z bayrami bilan tabriklaymiz! 🌸 Bahor keldi — barcha rejangiz ro'yobga chiqsin! Yangi zafarlar tilaymiz!"),
                    ("Xotira va qadrlash kuni", "09.05", "Xotira va qadrlash kuni bilan tabriklaymiz! 🕊 Ulug' yutuqlarimiz xotirasini e'zozlab, kelajak avlodlarga namuna bo'lamiz!"),
                    ("Mustaqillik kuni", "01.09", "Mustaqillik kuni bilan tabriklaymiz! 🇺🇿 O'zbekistonning mustaqillik kuni muborak! Tinchtoshlik, baraka va farovonlik tilaymiz!"),
                    ("O'qituvchi va murabbiylar kuni", "01.10", "O'qituvchi va murabbiylar kuni bilan tabriklaymiz! 📚 Sizning mehnatingiz, bilim va sabringiz bolalarning kelajagini yaratadi! Minnatdormiz!"),
                    ("Konstitutsiya kuni", "08.12", "Konstitutsiya kuni bilan tabriklaymiz! 📜 Konstitutsiya kuniga bag'ishlangan — qonun ustuvorligi va adolatli jamiyat uchun!"),
                ]
                for _n, _d, _g in _seed:
                    await db.execute(
                        "INSERT INTO holidays (name, date_str, greeting_text, days_before, last_sent_year) VALUES (?, ?, ?, 0, NULL)",
                        (_n, _d, _g),
                    )
                logger.info("Default bayramlar bazaga qo'shildi (8 ta)")
        except Exception as e:
            logger.warning(f"Holidays seed failed: {e}")

        # Ensure New Year entries: 00:00 midnight + 07:00 morning greetings on 01.01
        try:
            async with db.execute("SELECT id, name, send_time FROM holidays WHERE date_str = '01.01'") as _cur:
                _ny = await _cur.fetchall()
            _ny_times = [(r[2] or "09:00") for r in _ny]
            if "00:00" not in _ny_times:
                _ny_named = next((r for r in _ny if r[1] == "Yangi yil"), None)
                if _ny_named:
                    await db.execute("UPDATE holidays SET send_time = '00:00' WHERE id = ?", (_ny_named[0],))
                else:
                    await db.execute(
                        "INSERT INTO holidays (name, date_str, greeting_text, days_before, last_sent_year, send_time) VALUES (?, ?, ?, 0, NULL, '00:00')",
                        ("Yangi yil", "01.01", "🎄 Yangi yilingiz bilan tabriklaymiz! Omad, baxt va barcha rejangiz ro'yobga chiqsin! Yangi yilingiz muborak bo'lsin! 🎉"),
                    )
            if "07:00" not in _ny_times:
                await db.execute(
                    "INSERT INTO holidays (name, date_str, greeting_text, days_before, last_sent_year, send_time) VALUES (?, ?, ?, 0, NULL, '07:00')",
                    ("Yangi yil tongi", "01.01", "🌅 Yangi yil tongi muborak! Yangi kunga yangi umidlar, baxt va muvaffaqiyat tilaymiz. Kuningiz yorug' va shod o'tsin! ☀️🎉"),
                )
            await db.commit()
        except Exception as e:
            logger.warning(f"New Year holidays ensure failed: {e}")
        
        # Add missing columns to existing tables
        try:
            await db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS expiry_date BIGINT")
        except Exception:
            pass
        try:
            await db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS warned INTEGER DEFAULT 0")
        except Exception:
            pass
        try:
            await db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS plan_tier VARCHAR(16) DEFAULT 'none'")
        except Exception:
            pass
        
        await db.commit()
    
    _db_tables_initialized = True
    logger.info("Barcha asosiy jadvallar yaratildi yoki allaqachon mavjud")


# ===================== Calculator Settings =====================

async def get_calc_enabled() -> bool:
    """Get calculator enabled status from system_stats."""
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT stat_value FROM system_stats WHERE stat_key = ?",
            ("calc_enabled",)
        ) as cursor:
            row = await cursor.fetchone()
            if row and row[0]:
                return row[0].strip().lower() in ("1", "true", "yes", "on")
            return True  # Default enabled


async def set_calc_enabled(enabled: bool) -> None:
    """Set calculator enabled status in system_stats."""
    async with get_db_connection() as db:
        val = "1" if enabled else "0"
        await db.execute(
            "INSERT INTO system_stats (stat_key, stat_value) VALUES (?, ?) "
            "ON CONFLICT(stat_key) DO UPDATE SET stat_value = ?",
            ("calc_enabled", val, val)
        )
        await db.commit()


async def get_calc_api_base_url() -> str:
    """Get calculator API base URL from system_stats."""
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT stat_value FROM system_stats WHERE stat_key = ?",
            ("calc_api_base_url",)
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else ""


async def set_calc_api_base_url(url: str) -> None:
    """Set calculator API base URL in system_stats."""
    async with get_db_connection() as db:
        await db.execute(
            "INSERT INTO system_stats (stat_key, stat_value) VALUES (?, ?) "
            "ON CONFLICT(stat_key) DO UPDATE SET stat_value = ?",
            ("calc_api_base_url", url or "", url or "")
        )
        await db.commit()


async def get_calc_api_model() -> str:
    """Get calculator API model from system_stats."""
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT stat_value FROM system_stats WHERE stat_key = ?",
            ("calc_api_model",)
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else ""


async def set_calc_api_model(model: str) -> None:
    """Set calculator API model in system_stats."""
    async with get_db_connection() as db:
        await db.execute(
            "INSERT INTO system_stats (stat_key, stat_value) VALUES (?, ?) "
            "ON CONFLICT(stat_key) DO UPDATE SET stat_value = ?",
            ("calc_api_model", model or "", model or "")
        )
        await db.commit()


async def get_calc_api_key() -> str:
    """Get calculator API key from system_stats."""
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT stat_value FROM system_stats WHERE stat_key = ?",
            ("calc_api_key",)
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else ""


async def set_calc_api_key(key: str) -> None:
    """Set calculator API key in system_stats."""
    async with get_db_connection() as db:
        await db.execute(
            "INSERT INTO system_stats (stat_key, stat_value) VALUES (?, ?) "
            "ON CONFLICT(stat_key) DO UPDATE SET stat_value = ?",
            ("calc_api_key", key or "", key or "")
        )
        await db.commit()


async def clear_calc_api_key() -> None:
    """Clear calculator API key from system_stats."""
    async with get_db_connection() as db:
        await db.execute(
            "DELETE FROM system_stats WHERE stat_key = ?",
            ("calc_api_key",)
        )
        await db.commit()


async def _ensure_admin_permission_columns():
    global _admin_cols_ensured
    if _admin_cols_ensured:
        return
    async with get_db_connection() as db:
        # Create admins table if it doesn't exist (canonical schema)
        await db.execute('''
            CREATE TABLE IF NOT EXISTS admins (
                admin_id BIGINT PRIMARY KEY,
                joined_date BIGINT NOT NULL,
                admin_date BIGINT NOT NULL,
                can_add_admin INTEGER DEFAULT 0,
                can_ban INTEGER DEFAULT 0,
                can_clear_db INTEGER DEFAULT 0,
                can_broadcast INTEGER DEFAULT 0,
                can_manage_users INTEGER DEFAULT 1,
                can_manage_scraper INTEGER DEFAULT 1,
                can_use_owner_ux INTEGER DEFAULT 1,
                can_manage_xp INTEGER DEFAULT 1,
                can_manage_promo INTEGER DEFAULT 0,
                can_manage_penalty INTEGER DEFAULT 0,
                can_manage_vencoin INTEGER DEFAULT 0,
                can_manage_ai INTEGER DEFAULT 0,
                can_manage_alarm INTEGER DEFAULT 0
            )
        ''')
        await db.commit()

        # Add columns if they don't exist (for existing tables)
        for col, default in (
            ("can_manage_scraper", 1), ("can_use_owner_ux", 1), ("can_manage_xp", 1),
            ("can_manage_promo", 0), ("can_manage_penalty", 0),
            ("can_manage_vencoin", 0), ("can_manage_alarm", 0), ("can_manage_ai", 0),
            ("can_manage_paybot", 0), ("can_manage_pricing", 0),
            ("can_manage_broadcast", 0), ("can_manage_paylog", 0),
            ("can_manage_calculator", 1), ("can_manage_calc_api", 0),
            ("can_manage_ventoghost", 0),
        ):
            try:
                await db.execute(f"ALTER TABLE admins ADD COLUMN IF NOT EXISTS {col} INTEGER DEFAULT {default}")
                await db.commit()
            except Exception:
                pass
    _admin_cols_ensured = True


async def add_admin(admin_id: int, joined_date: int, admin_date: int):
    await _ensure_admin_permission_columns()
    async with get_db_connection() as db:
        await db.execute('''
            INSERT INTO admins (admin_id, joined_date, admin_date, can_add_admin, can_ban, can_clear_db, can_broadcast, can_manage_users, can_manage_scraper, can_use_owner_ux, can_manage_xp, can_manage_promo, can_manage_penalty, can_manage_vencoin, can_manage_alarm, can_manage_ai, can_manage_calculator, can_manage_calc_api, can_manage_ventoghost)
            VALUES (?, ?, ?, 0, 0, 0, 0, 1, 0, 0, 1, 0, 0, 0, 0, 0, 1, 0, 0)
            ON CONFLICT (admin_id) DO UPDATE SET
                joined_date = EXCLUDED.joined_date,
                admin_date = EXCLUDED.admin_date
        ''', (admin_id, joined_date, admin_date))
        await db.commit()

async def remove_admin(admin_id: int):
    async with get_db_connection() as db:
        await db.execute("DELETE FROM admins WHERE admin_id = ?", (admin_id,))
        await db.commit()

async def get_all_admins():
    await _ensure_admin_permission_columns()
    async with get_db_connection() as db:
        async with db.execute("""
            SELECT admin_id, joined_date, admin_date, can_add_admin, can_ban, can_clear_db, can_broadcast, can_manage_users, can_manage_scraper, can_use_owner_ux, can_manage_xp, can_manage_promo, can_manage_penalty, can_manage_vencoin, can_manage_alarm, can_manage_ai, can_manage_paybot, can_manage_pricing, can_manage_broadcast, can_manage_paylog, can_manage_calculator, can_manage_calc_api, can_manage_ventoghost
            FROM admins
        """) as cursor:
            rows = await cursor.fetchall()
            return [{
                "admin_id": r[0], "joined_date": r[1], "admin_date": r[2],
                "can_add_admin": bool(r[3]), "can_ban": bool(r[4]), "can_clear_db": bool(r[5]),
                "can_broadcast": bool(r[6]), "can_manage_users": bool(r[7]),
                "can_manage_scraper": bool(r[8] if len(r) > 8 and r[8] is not None else True),
                "can_use_owner_ux": bool(r[9] if len(r) > 9 and r[9] is not None else True),
                "can_manage_xp": bool(r[10] if len(r) > 10 and r[10] is not None else True),
                "can_manage_promo": bool(r[11] if len(r) > 11 and r[11] is not None else False),
                "can_manage_penalty": bool(r[12] if len(r) > 12 and r[12] is not None else False),
                "can_manage_vencoin": bool(r[13] if len(r) > 13 and r[13] is not None else False),
                "can_manage_alarm": bool(r[14] if len(r) > 14 and r[14] is not None else False),
                "can_manage_ai": bool(r[15] if len(r) > 15 and r[15] is not None else False),
                "can_manage_paybot": bool(r[16] if len(r) > 16 and r[16] is not None else False),
                "can_manage_pricing": bool(r[17] if len(r) > 17 and r[17] is not None else False),
                "can_manage_broadcast": bool(r[18] if len(r) > 18 and r[18] is not None else False),
                "can_manage_paylog": bool(r[19] if len(r) > 19 and r[19] is not None else False),
                "can_manage_calculator": bool(r[20] if len(r) > 20 and r[20] is not None else True),
                "can_manage_calc_api": bool(r[21] if len(r) > 21 and r[21] is not None else False),
                "can_manage_ventoghost": bool(r[22] if len(r) > 22 and r[22] is not None else False)
            } for r in rows]

async def log_admin_action(admin_id: int, action: str, target_id: int = None, details: str = None):
    import time
    now = int(time.time())
    async with get_db_connection() as db:
        await db.execute(
            "INSERT INTO admin_logs (admin_id, action, target_id, details, timestamp) VALUES (?, ?, ?, ?, ?)",
            (admin_id, action, target_id, details, now)
        )
        await db.commit()

async def get_admin_logs(limit: int = 50, admin_id: int = None):
    async with get_db_connection() as db:
        if admin_id:
            async with db.execute(
                "SELECT id, admin_id, action, target_id, details, timestamp FROM admin_logs WHERE admin_id = ? ORDER BY timestamp DESC LIMIT ?",
                (admin_id, limit)
            ) as cursor:
                rows = await cursor.fetchall()
        else:
            async with db.execute(
                "SELECT id, admin_id, action, target_id, details, timestamp FROM admin_logs ORDER BY timestamp DESC LIMIT ?",
                (limit,)
            ) as cursor:
                rows = await cursor.fetchall()
        return [{
            "id": r[0], "admin_id": r[1], "action": r[2], "target_id": r[3],
            "details": r[4], "timestamp": r[5]
        } for r in rows]

async def get_admin_info(admin_id: int):
    await _ensure_admin_permission_columns()
    async with get_db_connection() as db:
        async with db.execute("""
            SELECT admin_id, joined_date, admin_date, can_add_admin, can_ban, can_clear_db, can_broadcast, can_manage_users, can_manage_scraper, can_use_owner_ux, can_manage_xp, can_manage_promo, can_manage_penalty, can_manage_vencoin, can_manage_alarm, can_manage_ai, can_manage_paybot, can_manage_pricing, can_manage_broadcast, can_manage_paylog, can_manage_calculator, can_manage_calc_api, can_manage_ventoghost
            FROM admins WHERE admin_id = ?
        """, (admin_id,)) as cursor:
            row = await cursor.fetchone()
            if not row:
                return None
            return {
                "admin_id": row[0], "joined_date": row[1], "admin_date": row[2],
                "can_add_admin": bool(row[3]), "can_ban": bool(row[4]), "can_clear_db": bool(row[5]),
                "can_broadcast": bool(row[6]), "can_manage_users": bool(row[7]),
                "can_manage_scraper": bool(row[8] if len(row) > 8 and row[8] is not None else True),
                "can_use_owner_ux": bool(row[9] if len(row) > 9 and row[9] is not None else True),
                "can_manage_xp": bool(row[10] if len(row) > 10 and row[10] is not None else True),
                "can_manage_promo": bool(row[11] if len(row) > 11 and row[11] is not None else False),
                "can_manage_penalty": bool(row[12] if len(row) > 12 and row[12] is not None else False),
                "can_manage_vencoin": bool(row[13] if len(row) > 13 and row[13] is not None else False),
                "can_manage_alarm": bool(row[14] if len(row) > 14 and row[14] is not None else False),
                "can_manage_ai": bool(row[15] if len(row) > 15 and row[15] is not None else False),
                "can_manage_paybot": bool(row[16] if len(row) > 16 and row[16] is not None else False),
                "can_manage_pricing": bool(row[17] if len(row) > 17 and row[17] is not None else False),
                "can_manage_broadcast": bool(row[18] if len(row) > 18 and row[18] is not None else False),
                "can_manage_paylog": bool(row[19] if len(row) > 19 and row[19] is not None else False),
                "can_manage_calculator": bool(row[20] if len(row) > 20 and row[20] is not None else True),
                "can_manage_calc_api": bool(row[21] if len(row) > 21 and row[21] is not None else False),
                "can_manage_ventoghost": bool(row[22] if len(row) > 22 and row[22] is not None else False)
            }

async def update_admin_permission(admin_id: int, permission: str, value: bool):
    await _ensure_admin_permission_columns()
    async with get_db_connection() as db:
        await db.execute(f"UPDATE admins SET {permission} = ? WHERE admin_id = ?", (1 if value else 0, admin_id))
        await db.commit()


async def create_complaint_table(db=None):
    if db is not None:
        await db.execute('''
            CREATE TABLE IF NOT EXISTS complaints (
                id SERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL,
                username TEXT,
                first_name TEXT,
                subject TEXT NOT NULL,
                message TEXT NOT NULL,
                photo_file_id TEXT,
                status TEXT DEFAULT 'pending',
                created_at INTEGER NOT NULL,
                read_at INTEGER,
                admin_reply TEXT,
                replied_at INTEGER
            )
        ''')
    else:
        async with get_db_connection() as conn:
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS complaints (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    username TEXT,
                    first_name TEXT,
                    subject TEXT NOT NULL,
                    message TEXT NOT NULL,
                    photo_file_id TEXT,
                    status TEXT DEFAULT 'pending',
                    created_at INTEGER NOT NULL,
                    read_at INTEGER,
                    admin_reply TEXT,
                    replied_at INTEGER
                )
            ''')
            await conn.commit()

async def add_complaint(user_id: int, username: str, first_name: str, subject: str, message: str, photo_file_id: str = None) -> int:
    import time
    now = int(time.time())
    async with get_db_connection() as db:
        cursor = await db.execute(
            "INSERT INTO complaints (user_id, username, first_name, subject, message, photo_file_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user_id, username, first_name, subject, message, photo_file_id, now)
        )
        await db.commit()
        return cursor.lastrowid

async def get_complaint_by_id(complaint_id: int):
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT id, user_id, username, first_name, subject, message, photo_file_id, status, created_at, read_at, admin_reply, replied_at FROM complaints WHERE id = ?",
            (complaint_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                return None
            return {
                "id": row[0], "user_id": row[1], "username": row[2], "first_name": row[3],
                "subject": row[4], "message": row[5], "photo_file_id": row[6],
                "status": row[7], "created_at": row[8], "read_at": row[9],
                "admin_reply": row[10], "replied_at": row[11]
            }

async def get_all_complaints(limit: int = 50, offset: int = 0):
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT id, user_id, username, first_name, subject, message, photo_file_id, status, created_at, read_at, admin_reply, replied_at FROM complaints ORDER BY created_at DESC LIMIT ? OFFSET ?",
            (limit, offset)
        ) as cursor:
            rows = await cursor.fetchall()
            return [{
                "id": r[0], "user_id": r[1], "username": r[2], "first_name": r[3],
                "subject": r[4], "message": r[5], "photo_file_id": r[6],
                "status": r[7], "created_at": r[8], "read_at": r[9],
                "admin_reply": r[10], "replied_at": r[11]
            } for r in rows]

async def get_complaint_count(status: str = None):
    if status:
        async with get_db_connection() as db:
            async with db.execute("SELECT COUNT(*) FROM complaints WHERE status = ?", (status,)) as cursor:
                row = await cursor.fetchone()
                return row[0] if row else 0
    else:
        async with get_db_connection() as db:
            async with db.execute("SELECT COUNT(*) FROM complaints") as cursor:
                row = await cursor.fetchone()
                return row[0] if row else 0

async def get_pending_complaints(limit: int = 50, offset: int = 0):
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT id, user_id, username, first_name, subject, message, photo_file_id, status, created_at, read_at, admin_reply, replied_at FROM complaints WHERE status = 'pending' ORDER BY created_at DESC LIMIT ? OFFSET ?",
            (limit, offset)
        ) as cursor:
            rows = await cursor.fetchall()
            return [{
                "id": r[0], "user_id": r[1], "username": r[2], "first_name": r[3],
                "subject": r[4], "message": r[5], "photo_file_id": r[6],
                "status": r[7], "created_at": r[8], "read_at": r[9],
                "admin_reply": r[10], "replied_at": r[11]
            } for r in rows]

async def get_complaints_by_status(status: str, limit: int = 50, offset: int = 0):
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT id, user_id, username, first_name, subject, message, photo_file_id, status, created_at, read_at, admin_reply, replied_at FROM complaints WHERE status = ? ORDER BY created_at DESC LIMIT ? OFFSET ?",
            (status, limit, offset)
        ) as cursor:
            rows = await cursor.fetchall()
            return [{
                "id": r[0], "user_id": r[1], "username": r[2], "first_name": r[3],
                "subject": r[4], "message": r[5], "photo_file_id": r[6],
                "status": r[7], "created_at": r[8], "read_at": r[9],
                "admin_reply": r[10], "replied_at": r[11]
            } for r in rows]

async def has_accepted_chat_terms(user_id: int) -> bool:
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT 1 FROM chat_terms_accepted WHERE user_id = ?",
            (user_id,)
        ) as cursor:
            return bool(await cursor.fetchone())


async def create_user_activity_stats_table():
    async with get_db_connection() as db:
        await db.execute('''
            CREATE TABLE IF NOT EXISTS user_activity_stats (
                user_id BIGINT PRIMARY KEY,
                utag_count INTEGER DEFAULT 0,
                utag_members_count INTEGER DEFAULT 0,
                scraper_count INTEGER DEFAULT 0,
                scraper_members_count INTEGER DEFAULT 0,
                massdm_count INTEGER DEFAULT 0,
                massdm_members_count INTEGER DEFAULT 0,
                last_activity INTEGER DEFAULT 0,
                daily_utag_count INTEGER DEFAULT 0,
                daily_scraper_count INTEGER DEFAULT 0,
                daily_massdm_count INTEGER DEFAULT 0,
                daily_utag_members INTEGER DEFAULT 0,
                daily_scraper_members INTEGER DEFAULT 0,
                daily_massdm_members INTEGER DEFAULT 0,
                last_daily_reset INTEGER DEFAULT 0
            )
        ''')
        await db.commit()

async def record_utag_activity(user_id: int, members_tagged: int):
    import time
    now = int(time.time())
    await create_user_activity_stats_table()
    
    async with get_db_connection() as db:
        await db.execute('''
            UPDATE user_activity_stats 
            SET daily_utag_count = 0, daily_scraper_count = 0, daily_massdm_count = 0,
                daily_utag_members = 0, daily_scraper_members = 0, daily_massdm_members = 0,
                last_daily_reset = ?
            WHERE user_id = ? AND last_daily_reset < ?
        ''', (now, user_id, now - 86400))
        
        await db.execute('''
            INSERT INTO user_activity_stats 
            (user_id, utag_count, utag_members_count, last_activity, daily_utag_count, daily_utag_members, last_daily_reset)
            VALUES (?, 1, ?, ?, 1, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                utag_count = user_activity_stats.utag_count + 1,
                utag_members_count = user_activity_stats.utag_members_count + ?,
                last_activity = ?,
                daily_utag_count = user_activity_stats.daily_utag_count + 1,
                daily_utag_members = user_activity_stats.daily_utag_members + ?
        ''', (user_id, members_tagged, now, members_tagged, now, members_tagged, now, members_tagged))
        await db.commit()

async def record_scraper_activity(user_id: int, members_scraped: int):
    import time
    now = int(time.time())
    await create_user_activity_stats_table()
    
    async with get_db_connection() as db:
        await db.execute('''
            UPDATE user_activity_stats 
            SET daily_utag_count = 0, daily_scraper_count = 0, daily_massdm_count = 0,
                daily_utag_members = 0, daily_scraper_members = 0, daily_massdm_members = 0,
                last_daily_reset = ?
            WHERE user_id = ? AND last_daily_reset < ?
        ''', (now, user_id, now - 86400))
        
        await db.execute('''
            INSERT INTO user_activity_stats 
            (user_id, scraper_count, scraper_members_count, last_activity, daily_scraper_count, daily_scraper_members, last_daily_reset)
            VALUES (?, 1, ?, ?, 1, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                scraper_count = user_activity_stats.scraper_count + 1,
                scraper_members_count = user_activity_stats.scraper_members_count + ?,
                last_activity = ?,
                daily_scraper_count = user_activity_stats.daily_scraper_count + 1,
                daily_scraper_members = user_activity_stats.daily_scraper_members + ?
        ''', (user_id, members_scraped, now, members_scraped, now, members_scraped, now, members_scraped))
        await db.commit()

async def record_massdm_activity(user_id: int, members_sent: int):
    import time
    now = int(time.time())
    await create_user_activity_stats_table()
    
    async with get_db_connection() as db:
        await db.execute('''
            UPDATE user_activity_stats 
            SET daily_utag_count = 0, daily_scraper_count = 0, daily_massdm_count = 0,
                daily_utag_members = 0, daily_scraper_members = 0, daily_massdm_members = 0,
                last_daily_reset = ?
            WHERE user_id = ? AND last_daily_reset < ?
        ''', (now, user_id, now - 86400))
        
        await db.execute('''
            INSERT INTO user_activity_stats 
            (user_id, massdm_count, massdm_members_count, last_activity, daily_massdm_count, daily_massdm_members, last_daily_reset)
            VALUES (?, 1, ?, ?, 1, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                massdm_count = user_activity_stats.massdm_count + 1,
                massdm_members_count = user_activity_stats.massdm_members_count + ?,
                last_activity = ?,
                daily_massdm_count = user_activity_stats.daily_massdm_count + 1,
                daily_massdm_members = user_activity_stats.daily_massdm_members + ?
        ''', (user_id, members_sent, now, members_sent, now, members_sent, now, members_sent))
        await db.commit()

async def get_user_activity_stats(user_id: int):
    await create_user_activity_stats_table()
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT * FROM user_activity_stats WHERE user_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if row:
                return {
                    "user_id": row[0],
                    "utag_count": row[1],
                    "utag_members_count": row[2],
                    "scraper_count": row[3],
                    "scraper_members_count": row[4],
                    "massdm_count": row[5],
                    "massdm_members_count": row[6],
                    "last_activity": row[7],
                    "daily_utag_count": row[8],
                    "daily_scraper_count": row[9],
                    "daily_massdm_count": row[10],
                    "daily_utag_members": row[11],
                    "daily_scraper_members": row[12],
                    "daily_massdm_members": row[13],
                    "last_daily_reset": row[14]
                }
            return None

async def get_most_active_users(limit: int = 20, days: int = 7):
    await create_user_activity_stats_table()
    import time
    now = int(time.time())
    cutoff_time = now - (days * 86400)
    
    async with get_db_connection() as db:
        async with db.execute('''
            SELECT uas.user_id, ku.username, ku.first_name,
                   uas.daily_utag_count, uas.daily_scraper_count, uas.daily_massdm_count,
                   uas.utag_count, uas.scraper_count, uas.massdm_count,
                   uas.utag_members_count, uas.scraper_members_count, uas.massdm_members_count,
                   uas.last_activity
            FROM user_activity_stats uas
            LEFT JOIN known_users ku ON uas.user_id = ku.user_id
            WHERE uas.last_activity > ?
            ORDER BY (uas.daily_utag_count + uas.daily_scraper_count + uas.daily_massdm_count) DESC,
                     (uas.utag_count + uas.scraper_count + uas.massdm_count) DESC
            LIMIT ?
        ''', (cutoff_time, limit)) as cursor:
            rows = await cursor.fetchall()
    
    result = []
    for r in rows:
        result.append({
            "user_id": r[0],
            "username": r[1],
            "first_name": r[2],
            "daily_utag_count": r[3],
            "daily_scraper_count": r[4],
            "daily_massdm_count": r[5],
            "total_utag_count": r[6],
            "total_scraper_count": r[7],
            "total_massdm_count": r[8],
            "total_utag_members": r[9],
            "total_scraper_members": r[10],
            "total_massdm_members": r[11],
            "last_activity": r[12],
            "activity_score": r[3] + r[4] + r[5]
        })
    return result

async def get_activity_by_period(period: str = "daily", limit: int = 20):
    await create_user_activity_stats_table()
    
    if period == "daily":
        async with get_db_connection() as db:
            async with db.execute('''
                SELECT uas.user_id, ku.username, ku.first_name,
                       uas.daily_utag_count, uas.daily_scraper_count, uas.daily_massdm_count,
                       uas.daily_utag_members, uas.daily_scraper_members, uas.daily_massdm_members,
                       uas.last_activity
                FROM user_activity_stats uas
                LEFT JOIN known_users ku ON uas.user_id = ku.user_id
                WHERE uas.last_daily_reset > ?
                ORDER BY (uas.daily_utag_count + uas.daily_scraper_count + uas.daily_massdm_count) DESC
                LIMIT ?
            ''', (int(time.time()) - 86400, limit)) as cursor:
                rows = await cursor.fetchall()
    elif period == "weekly":
        import time
        cutoff = int(time.time()) - (7 * 86400)
        async with get_db_connection() as db:
            async with db.execute('''
                SELECT uas.user_id, ku.username, ku.first_name,
                       uas.utag_count, uas.scraper_count, uas.massdm_count,
                       uas.utag_members_count, uas.scraper_members_count, uas.massdm_members_count,
                       uas.last_activity
                FROM user_activity_stats uas
                LEFT JOIN known_users ku ON uas.user_id = ku.user_id
                WHERE uas.last_activity > ?
                ORDER BY (uas.utag_count + uas.scraper_count + uas.massdm_count) DESC
                LIMIT ?
            ''', (cutoff, limit)) as cursor:
                rows = await cursor.fetchall()
    elif period == "monthly":
        import time
        cutoff = int(time.time()) - (30 * 86400)
        async with get_db_connection() as db:
            async with db.execute('''
                SELECT uas.user_id, ku.username, ku.first_name,
                       uas.utag_count, uas.scraper_count, uas.massdm_count,
                       uas.utag_members_count, uas.scraper_members_count, uas.massdm_members_count,
                       uas.last_activity
                FROM user_activity_stats uas
                LEFT JOIN known_users ku ON uas.user_id = ku.user_id
                WHERE uas.last_activity > ?
                ORDER BY (uas.utag_count + uas.scraper_count + uas.massdm_count) DESC
                LIMIT ?
            ''', (cutoff, limit)) as cursor:
                rows = await cursor.fetchall()
    else:
        return []
    
    result = []
    for r in rows:
        if period == "daily":
            result.append({
                "user_id": r[0],
                "username": r[1],
                "first_name": r[2],
                "utag_count": r[3],
                "scraper_count": r[4],
                "massdm_count": r[5],
                "utag_members": r[6],
                "scraper_members": r[7],
                "massdm_members": r[8],
                "last_activity": r[9],
                "activity_score": r[3] + r[4] + r[5]
            })
        else:
            result.append({
                "user_id": r[0],
                "username": r[1],
                "first_name": r[2],
                "utag_count": r[3],
                "scraper_count": r[4],
                "massdm_count": r[5],
                "utag_members": r[6],
                "scraper_members": r[7],
                "massdm_members": r[8],
                "last_activity": r[9],
                "activity_score": r[3] + r[4] + r[5]
            })
    return result

async def accept_chat_terms(user_id: int):
    import time
    now = int(time.time())
    async with get_db_connection() as db:
        await db.execute(
            "INSERT INTO chat_terms_accepted (user_id, accepted_at) VALUES (?, ?) ON CONFLICT (user_id) DO NOTHING",
            (user_id, now)
        )
        await db.commit()

async def send_chat_message(sender_id: int, receiver_id: int, message: str, photo_file_id: str = None) -> int:
    import time
    now = int(time.time())
    async with get_db_connection() as db:
        cursor = await db.execute(
            "INSERT INTO chat_messages (sender_id, receiver_id, message, photo_file_id, timestamp) VALUES (?, ?, ?, ?, ?)",
            (sender_id, receiver_id, message, photo_file_id, now)
        )
        await db.commit()
        return cursor.lastrowid

async def get_chat_messages(user_id: int, other_user_id: int, limit: int = 50, offset: int = 0):
    async with get_db_connection() as db:
        async with db.execute(
            """SELECT id, sender_id, receiver_id, message, photo_file_id, timestamp, is_read 
               FROM chat_messages 
               WHERE (sender_id = ? AND receiver_id = ?) OR (sender_id = ? AND receiver_id = ?)
               ORDER BY timestamp DESC LIMIT ? OFFSET ?""",
            (user_id, other_user_id, other_user_id, user_id, limit, offset)
        ) as cursor:
            rows = await cursor.fetchall()
            return [{
                "id": r[0], "sender_id": r[1], "receiver_id": r[2],
                "message": r[3], "photo_file_id": r[4],
                "timestamp": r[5], "is_read": bool(r[6])
            } for r in rows]

async def mark_chat_messages_read(user_id: int, other_user_id: int):
    async with get_db_connection() as db:
        await db.execute(
            "UPDATE chat_messages SET is_read = 1 WHERE sender_id = ? AND receiver_id = ?",
            (other_user_id, user_id)
        )
        await db.commit()

async def get_unread_chat_count(user_id: int) -> int:
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT COUNT(*) FROM chat_messages WHERE receiver_id = ? AND is_read = 0",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else 0

async def get_chat_history(user_id: int, other_user_id: int = None, limit: int = 50, offset: int = 0):
    if other_user_id:
        return await get_chat_messages(user_id, other_user_id, limit, offset)
    
    async with get_db_connection() as db:
        async with db.execute(
            """SELECT DISTINCT
               CASE WHEN sender_id = ? THEN receiver_id ELSE sender_id END as other_user_id,
               MAX(timestamp) as last_timestamp
               FROM chat_messages
               WHERE sender_id = ? OR receiver_id = ?
               GROUP BY other_user_id
               ORDER BY last_timestamp DESC""",
            (user_id, user_id, user_id)
        ) as cursor:
            rows = await cursor.fetchall()
            return [{"other_user_id": r[0], "last_timestamp": r[1]} for r in rows]


async def block_user(blocker_id: int, blocked_id: int):
    import time
    now = int(time.time())
    async with get_db_connection() as db:
        await db.execute(
            "INSERT INTO chat_blocks (blocker_id, blocked_id, timestamp) VALUES (?, ?, ?) "
            "ON CONFLICT (blocker_id, blocked_id) DO UPDATE SET timestamp = EXCLUDED.timestamp",
            (blocker_id, blocked_id, now)
        )
        await db.commit()

async def unblock_user(blocker_id: int, blocked_id: int):
    async with get_db_connection() as db:
        await db.execute(
            "DELETE FROM chat_blocks WHERE blocker_id = ? AND blocked_id = ?",
            (blocker_id, blocked_id)
        )
        await db.commit()

async def is_user_blocked(blocker_id: int, blocked_id: int) -> bool:
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT 1 FROM chat_blocks WHERE blocker_id = ? AND blocked_id = ?",
            (blocker_id, blocked_id)
        ) as cursor:
            return bool(await cursor.fetchone())

async def get_blocked_users(user_id: int):
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT blocked_id, timestamp FROM chat_blocks WHERE blocker_id = ?",
            (user_id,)
        ) as cursor:
            rows = await cursor.fetchall()
            return [{"blocked_id": r[0], "timestamp": r[1]} for r in rows]

async def mute_user(muter_id: int, muted_id: int):
    import time
    now = int(time.time())
    async with get_db_connection() as db:
        await db.execute(
            "INSERT INTO chat_mutes (muter_id, muted_id, timestamp) VALUES (?, ?, ?) "
            "ON CONFLICT (muter_id, muted_id) DO UPDATE SET timestamp = EXCLUDED.timestamp",
            (muter_id, muted_id, now)
        )
        await db.commit()

async def unmute_user(muter_id: int, muted_id: int):
    async with get_db_connection() as db:
        await db.execute(
            "DELETE FROM chat_mutes WHERE muter_id = ? AND muted_id = ?",
            (muter_id, muted_id)
        )
        await db.commit()

async def is_user_muted(muter_id: int, muted_id: int) -> bool:
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT 1 FROM chat_mutes WHERE muter_id = ? AND muted_id = ?",
            (muter_id, muted_id)
        ) as cursor:
            return bool(await cursor.fetchone())

async def get_muted_users(user_id: int):
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT muted_id, timestamp FROM chat_mutes WHERE muter_id = ?",
            (user_id,)
        ) as cursor:
            rows = await cursor.fetchall()
            return [{"muted_id": r[0], "timestamp": r[1]} for r in rows]

async def get_all_chats_for_owner(user_id: int):
    async with get_db_connection() as db:
        async with db.execute("""
            SELECT DISTINCT 
                CASE WHEN sender_id = ? THEN receiver_id ELSE sender_id END as other_user_id
            FROM chat_messages
            WHERE sender_id = ? OR receiver_id = ?
        """, (user_id, user_id, user_id)) as cursor:
            rows = await cursor.fetchall()
            return [{"user_id": r[0]} for r in rows]

async def get_chat_messages_for_owner(user_id: int, other_user_id: int, limit: int = 50, offset: int = 0):
    return await get_chat_messages(user_id, other_user_id, limit, offset)

async def delete_chat(user_id: int, other_user_id: int):
    async with get_db_connection() as db:
        await db.execute(
            "DELETE FROM chat_messages WHERE (sender_id = ? AND receiver_id = ?) OR (sender_id = ? AND receiver_id = ?)",
            (user_id, other_user_id, other_user_id, user_id)
        )
        await db.commit()

async def has_chat_before(user_id: int, other_user_id: int) -> bool:
    async with get_db_connection() as db:
        async with db.execute(
            """SELECT 1 FROM chat_messages 
               WHERE (sender_id = ? AND receiver_id = ?) OR (sender_id = ? AND receiver_id = ?)""",
            (user_id, other_user_id, other_user_id, user_id)
        ) as cursor:
            return bool(await cursor.fetchone())

async def mark_complaint_read(complaint_id: int):
    import time
    now = int(time.time())
    async with get_db_connection() as db:
        await db.execute("UPDATE complaints SET read_at = ?, status = 'read' WHERE id = ?", (now, complaint_id))
        await db.commit()

async def reply_to_complaint(complaint_id: int, admin_reply: str):
    import time
    now = int(time.time())
    async with get_db_connection() as db:
        await db.execute(
            "UPDATE complaints SET admin_reply = ?, replied_at = ?, status = 'replied' WHERE id = ?",
            (admin_reply, now, complaint_id)
        )
        await db.commit()


async def add_utag_timer(user_id: int, chat_id: int, message_text: str, interval_minutes: int, repeat_count: int = 1, repeat_delay: int = 5):
    import time
    now = int(time.time())
    async with get_db_connection() as db:
        await db.execute('''
            INSERT INTO utag_timers (user_id, chat_id, message_text, interval_minutes, repeat_count, repeat_delay, is_active, last_sent, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 1, 0, ?)
            ON CONFLICT (user_id, chat_id) DO UPDATE SET
                message_text = EXCLUDED.message_text,
                interval_minutes = EXCLUDED.interval_minutes,
                repeat_count = EXCLUDED.repeat_count,
                repeat_delay = EXCLUDED.repeat_delay,
                is_active = 1,
                last_sent = 0,
                created_at = EXCLUDED.created_at
        ''', (user_id, chat_id, message_text, interval_minutes, repeat_count, repeat_delay, now))
        await db.commit()

async def get_utag_timer(user_id: int, chat_id: int):
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT id, user_id, chat_id, message_text, interval_minutes, repeat_count, repeat_delay, is_active, last_sent, created_at FROM utag_timers WHERE user_id = ? AND chat_id = ?",
            (user_id, chat_id)
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                return None
            return {
                "id": row[0], "user_id": row[1], "chat_id": row[2],
                "message_text": row[3], "interval_minutes": row[4],
                "repeat_count": row[5], "repeat_delay": row[6],
                "is_active": bool(row[7]), "last_sent": row[8], "created_at": row[9]
            }

async def get_user_utag_timers(user_id: int):
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT id, chat_id, message_text, interval_minutes, repeat_count, repeat_delay, is_active, last_sent FROM utag_timers WHERE user_id = ?",
            (user_id,)
        ) as cursor:
            rows = await cursor.fetchall()
            return [{
                "id": r[0], "chat_id": r[1], "message_text": r[2],
                "interval_minutes": r[3], "repeat_count": r[4], "repeat_delay": r[5],
                "is_active": bool(r[6]), "last_sent": r[7]
            } for r in rows]

async def update_utag_timer_last_sent(timer_id: int, timestamp: int):
    async with get_db_connection() as db:
        await db.execute("UPDATE utag_timers SET last_sent = ? WHERE id = ?", (timestamp, timer_id))
        await db.commit()

async def set_utag_timer_active(timer_id: int, is_active: bool):
    async with get_db_connection() as db:
        await db.execute("UPDATE utag_timers SET is_active = ? WHERE id = ?", (1 if is_active else 0, timer_id))
        await db.commit()

async def delete_utag_timer(user_id: int, chat_id: int):
    async with get_db_connection() as db:
        await db.execute("DELETE FROM utag_timers WHERE user_id = ? AND chat_id = ?", (user_id, chat_id))
        await db.commit()

async def get_all_active_utag_timers():
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT id, user_id, chat_id, message_text, interval_minutes, repeat_count, repeat_delay, last_sent FROM utag_timers WHERE is_active = 1"
        ) as cursor:
            rows = await cursor.fetchall()
            return [{
                "id": r[0], "user_id": r[1], "chat_id": r[2],
                "message_text": r[3], "interval_minutes": r[4],
                "repeat_count": r[5], "repeat_delay": r[6], "last_sent": r[7]
            } for r in rows]


async def save_massdm_progress(user_id: int, group_id: str, last_index: int):
    import time
    now = int(time.time())
    async with get_db_connection() as db:
        await db.execute('''
            INSERT INTO massdm_progress (user_id, group_id, last_index, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id, group_id) DO UPDATE SET last_index = ?, updated_at = ?
        ''', (user_id, group_id, last_index, now, last_index, now))
        await db.commit()

async def get_massdm_progress(user_id: int, group_id: str) -> int:
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT last_index FROM massdm_progress WHERE user_id = ? AND group_id = ?",
            (user_id, group_id)
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else 0

async def reset_massdm_progress(user_id: int, group_id: str):
    async with get_db_connection() as db:
        await db.execute(
            "DELETE FROM massdm_progress WHERE user_id = ? AND group_id = ?",
            (user_id, group_id)
        )
        await db.commit()

async def save_massdm_setting(user_id: int, auto_stop_on_high_risk: bool):
    async with get_db_connection() as db:
        await db.execute('''
            INSERT INTO massdm_settings (user_id, auto_stop_on_high_risk)
            VALUES (?, ?)
            ON CONFLICT(user_id) DO UPDATE SET auto_stop_on_high_risk = ?
        ''', (user_id, 1 if auto_stop_on_high_risk else 0, 1 if auto_stop_on_high_risk else 0))
        await db.commit()

async def get_massdm_setting(user_id: int) -> bool:
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT auto_stop_on_high_risk FROM massdm_settings WHERE user_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return bool(row[0]) if row else False

async def save_auto_stopped_task(stop_key: str, user_id: int, group_id: str, resume_after: int, reason: str, message_to_copy_id: int, delay_hours: int):
    import time
    now = int(time.time())
    async with get_db_connection() as db:
        await db.execute('''
            INSERT INTO massdm_auto_stopped (stop_key, user_id, group_id, resume_after, reason, message_to_copy_id, delay_hours, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (stop_key) DO UPDATE SET
                user_id = EXCLUDED.user_id,
                group_id = EXCLUDED.group_id,
                resume_after = EXCLUDED.resume_after,
                reason = EXCLUDED.reason,
                message_to_copy_id = EXCLUDED.message_to_copy_id,
                delay_hours = EXCLUDED.delay_hours,
                created_at = EXCLUDED.created_at
        ''', (stop_key, user_id, str(group_id), resume_after, reason, message_to_copy_id, delay_hours, now))
        await db.commit()

async def get_auto_stopped_task(stop_key: str):
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT stop_key, user_id, group_id, resume_after, reason, message_to_copy_id, delay_hours, created_at FROM massdm_auto_stopped WHERE stop_key = ?",
            (stop_key,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                return None
            return {
                "stop_key": row[0], "user_id": row[1], "group_id": row[2],
                "resume_after": row[3], "reason": row[4],
                "message_to_copy_id": row[5], "delay_hours": row[6], "created_at": row[7]
            }

async def delete_auto_stopped_task(stop_key: str):
    async with get_db_connection() as db:
        await db.execute("DELETE FROM massdm_auto_stopped WHERE stop_key = ?", (stop_key,))
        await db.commit()

async def get_all_auto_stopped_tasks_for_user(user_id: int):
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT stop_key, user_id, group_id, resume_after, reason, message_to_copy_id, delay_hours, created_at FROM massdm_auto_stopped WHERE user_id = ?",
            (user_id,)
        ) as cursor:
            rows = await cursor.fetchall()
            return [{
                "stop_key": r[0], "user_id": r[1], "group_id": r[2],
                "resume_after": r[3], "reason": r[4],
                "message_to_copy_id": r[5], "delay_hours": r[6], "created_at": r[7]
            } for r in rows]

async def save_user_custom_command(user_id: int, command: str, message: str, created_at: int):
    async with get_db_connection() as db:
        await db.execute('''
            INSERT INTO utag_custom_commands (user_id, command, message, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (user_id, command) DO UPDATE SET
                message = EXCLUDED.message,
                created_at = EXCLUDED.created_at
        ''', (user_id, command, message, created_at))
        await db.commit()

async def delete_user_custom_command(user_id: int, command: str):
    async with get_db_connection() as db:
        await db.execute(
            "DELETE FROM utag_custom_commands WHERE user_id = ? AND command = ?",
            (user_id, command)
        )
        await db.commit()

async def get_user_custom_commands(user_id: int):
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT user_id, command, message, created_at FROM utag_custom_commands WHERE user_id = ?",
            (user_id,)
        ) as cursor:
            rows = await cursor.fetchall()
            return [{
                "user_id": r[0],
                "command": r[1],
                "message": r[2],
                "created_at": r[3]
            } for r in rows]

async def get_all_custom_commands():
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT user_id, command, message, created_at FROM utag_custom_commands"
        ) as cursor:
            rows = await cursor.fetchall()
            return [{
                "user_id": r[0],
                "command": r[1],
                "message": r[2],
                "created_at": r[3]
            } for r in rows]

# Promo code functions
async def create_promo_code(code: str, discount_percent: int, description: str, max_uses: int, expires_at: int, created_by: int):
    created_at = int(time.time())
    async with get_db_connection() as db:
        await db.execute('''
            INSERT INTO subscription_promo_codes (code, discount_percent, description, max_uses, expires_at, created_at, created_by)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        ''', (code, discount_percent, description, max_uses, expires_at, created_at, created_by))
        await db.commit()

async def get_promo_code(code: str):
    async with get_db_connection() as db:
        async with db.execute('''
            SELECT id, code, discount_percent, description, max_uses, used_count, expires_at, created_at, created_by, is_active
            FROM subscription_promo_codes WHERE code = ?
        ''', (code,)) as cursor:
            row = await cursor.fetchone()
            if not row:
                return None
            return {
                "id": row[0],
                "code": row[1],
                "discount_percent": row[2],
                "description": row[3],
                "max_uses": row[4],
                "used_count": row[5],
                "expires_at": row[6],
                "created_at": row[7],
                "created_by": row[8],
                "is_active": bool(row[9])
            }

async def get_all_promo_codes():
    async with get_db_connection() as db:
        async with db.execute('''
            SELECT id, code, discount_percent, description, max_uses, used_count, expires_at, created_at, created_by, is_active
            FROM subscription_promo_codes ORDER BY created_at DESC
        ''') as cursor:
            rows = await cursor.fetchall()
            return [{
                "id": r[0],
                "code": r[1],
                "discount_percent": r[2],
                "description": r[3],
                "max_uses": r[4],
                "used_count": r[5],
                "expires_at": r[6],
                "created_at": r[7],
                "created_by": r[8],
                "is_active": bool(r[9])
            } for r in rows]

async def use_promo_code(promo_code_id: int, user_id: int):
    used_at = int(time.time())
    async with get_db_connection() as db:
        # Record usage
        await db.execute('''
            INSERT INTO subscription_promo_code_usage (promo_code_id, user_id, used_at)
            VALUES (?, ?, ?)
        ''', (promo_code_id, user_id, used_at))
        # Increment used_count
        await db.execute('''
            UPDATE subscription_promo_codes SET used_count = used_count + 1 WHERE id = ?
        ''', (promo_code_id,))
        await db.commit()

async def delete_promo_code(promo_code_id: int):
    async with get_db_connection() as db:
        await db.execute("DELETE FROM subscription_promo_codes WHERE id = ?", (promo_code_id,))
        await db.execute("DELETE FROM subscription_promo_code_usage WHERE promo_code_id = ?", (promo_code_id,))
        await db.commit()

async def toggle_promo_code_active(promo_code_id: int, is_active: bool):
    async with get_db_connection() as db:
        await db.execute("UPDATE subscription_promo_codes SET is_active = ? WHERE id = ?", (1 if is_active else 0, promo_code_id))
        await db.commit()

async def get_promo_code_usage_count(promo_code_id: int):
    async with get_db_connection() as db:
        async with db.execute('''
            SELECT COUNT(*) FROM subscription_promo_code_usage WHERE promo_code_id = ?
        ''', (promo_code_id,)) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else 0

# ===================== Holidays & Birthdays =====================

async def get_all_holidays():
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT id, name, date_str, greeting_text, days_before, last_sent_year, send_time FROM holidays ORDER BY date_str"
        ) as cursor:
            rows = await cursor.fetchall()
            return [{
                "id": r[0], "name": r[1], "date_str": r[2],
                "greeting_text": r[3], "days_before": r[4] or 0,
                "last_sent_year": r[5], "send_time": r[6] or "09:00",
            } for r in rows]


async def get_holiday(holiday_id: int):
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT id, name, date_str, greeting_text, days_before, last_sent_year, send_time FROM holidays WHERE id = ?",
            (holiday_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                return None
            return {
                "id": row[0], "name": row[1], "date_str": row[2],
                "greeting_text": row[3], "days_before": row[4] or 0,
                "last_sent_year": row[5], "send_time": row[6] or "09:00",
            }


async def add_holiday(name: str, date_str: str, greeting_text: str, days_before: int = 0, send_time: str = "09:00"):
    async with get_db_connection() as db:
        async with db.execute(
            "INSERT INTO holidays (name, date_str, greeting_text, days_before, last_sent_year, send_time) VALUES (?, ?, ?, ?, NULL, ?)",
            (name, date_str, greeting_text, int(days_before), send_time or "09:00")
        ) as cursor:
            await db.commit()
            return getattr(cursor, "lastrowid", None)


async def update_holiday(holiday_id: int, name=None, date_str=None, greeting_text=None, days_before=None, send_time=None):
    sets, params = [], []
    if name is not None:
        sets.append("name = ?"); params.append(name)
    if date_str is not None:
        sets.append("date_str = ?"); params.append(date_str)
    if greeting_text is not None:
        sets.append("greeting_text = ?"); params.append(greeting_text)
    if days_before is not None:
        sets.append("days_before = ?"); params.append(int(days_before))
    if send_time is not None:
        sets.append("send_time = ?"); params.append(send_time)
    if not sets:
        return False
    params.append(holiday_id)
    async with get_db_connection() as db:
        await db.execute(
            f"UPDATE holidays SET {', '.join(sets)} WHERE id = ?", tuple(params)
        )
        await db.commit()
        return True


async def delete_holiday(holiday_id: int):
    async with get_db_connection() as db:
        await db.execute("DELETE FROM holidays WHERE id = ?", (holiday_id,))
        await db.commit()
        return True


async def mark_holiday_sent(holiday_id: int, year: int):
    async with get_db_connection() as db:
        await db.execute(
            "UPDATE holidays SET last_sent_year = ? WHERE id = ?", (int(year), holiday_id)
        )
        await db.commit()


# ===================== Holiday Drops (3-day VenCoin airdrop) =====================

def _drop_now_str():
    from datetime import datetime, timedelta, timezone
    return datetime.now(timezone(timedelta(hours=5))).strftime("%Y-%m-%d %H:%M:%S")


async def create_holiday_drop(amount: float, title: str = None, note: str = None, ttl_hours: int = 72, created_by: int = None):
    """Create a holiday drop expiring `ttl_hours` from now (Tashkent UTC+5).
    Returns the new drop id, or None on failure (never raises silently)."""
    from datetime import datetime, timedelta, timezone
    tz = timezone(timedelta(hours=5))
    now = datetime.now(tz)
    created = now.strftime("%Y-%m-%d %H:%M:%S")
    expires = (now + timedelta(hours=ttl_hours)).strftime("%Y-%m-%d %H:%M:%S")
    try:
        async with get_db_connection() as db:
            async with db.execute(
                "INSERT INTO holiday_drops (amount, title, note, created_at, expires_at, created_by) "
                "VALUES (?, ?, ?, ?, ?, ?) RETURNING id",
                (float(amount), title, note, created, expires, created_by),
            ) as cursor:
                row = await cursor.fetchone()
                await db.commit()
                return int(row[0]) if row else None
    except Exception as e:
        print(f"[HOLIDAY_DROP] create error: {e}", flush=True)
        logger.error(f"create_holiday_drop failed: {e}")
        return None


async def get_holiday_drop(drop_id: int):
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT id, amount, title, note, created_at, expires_at FROM holiday_drops WHERE id = ?",
            (int(drop_id),)
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                return None
            return {
                "id": row[0], "amount": row[1], "title": row[2], "note": row[3],
                "created_at": row[4], "expires_at": row[5],
            }


async def get_active_holiday_drops():
    """All drops whose expires_at is still in the future (Tashkent time)."""
    now = _drop_now_str()
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT id, amount, title, note, created_at, expires_at FROM holiday_drops WHERE expires_at > ? ORDER BY id DESC",
            (now,)
        ) as cursor:
            rows = await cursor.fetchall()
            return [{
                "id": r[0], "amount": r[1], "title": r[2], "note": r[3],
                "created_at": r[4], "expires_at": r[5],
            } for r in rows]


async def has_claimed_drop(drop_id: int, user_id: int):
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT 1 FROM holiday_drop_claims WHERE drop_id = ? AND user_id = ?",
            (int(drop_id), int(user_id))
        ) as cursor:
            return await cursor.fetchone() is not None


async def get_unclaimed_active_drop_for_user(user_id: int):
    """Latest active (non-expired) drop the user has NOT claimed yet, else None."""
    now = _drop_now_str()
    async with get_db_connection() as db:
        async with db.execute(
            """SELECT d.id, d.amount, d.title, d.note, d.created_at, d.expires_at
               FROM holiday_drops d
               WHERE d.expires_at > ?
                 AND NOT EXISTS (SELECT 1 FROM holiday_drop_claims c WHERE c.drop_id = d.id AND c.user_id = ?)
               ORDER BY d.id DESC LIMIT 1""",
            (now, int(user_id))
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                return None
            return {
                "id": row[0], "amount": row[1], "title": row[2], "note": row[3],
                "created_at": row[4], "expires_at": row[5],
            }


async def claim_holiday_drop(drop_id: int, user_id: int):
    """Atomically record a claim. Returns (claimed: bool, already: bool).
    claimed=True means this call recorded the claim (caller should credit VC)."""
    now = _drop_now_str()
    async with get_db_connection() as db:
        try:
            await db.execute(
                "INSERT INTO holiday_drop_claims (drop_id, user_id, claimed_at) VALUES (?, ?, ?)",
                (int(drop_id), int(user_id), now)
            )
            await db.commit()
            return True, False
        except Exception:
            # UNIQUE(drop_id, user_id) violation -> already claimed
            return False, True


async def set_user_birthday(user_id: int, birthday: str):
    now = int(time.time())
    async with get_db_connection() as db:
        await db.execute('''
            INSERT INTO known_users (user_id, username, first_name, joined_date, last_seen, language, birthday, birthday_reminded_year)
            VALUES (?, NULL, NULL, ?, ?, 'uz', ?, NULL)
            ON CONFLICT(user_id) DO UPDATE SET birthday = EXCLUDED.birthday
        ''', (user_id, now, now, birthday))
        await db.commit()
        return True


async def get_user_birthday(user_id: int):
    async with get_db_connection() as db:
        async with db.execute('''
            SELECT birthday, birthday_reminded_year, COALESCE(birthday_locked,0), first_name, last_name
            FROM known_users WHERE user_id = ?
        ''', (user_id,)) as cursor:
            row = await cursor.fetchone()
            if not row or not row[0]:
                return None
            return {"birthday": row[0], "reminded_year": row[1], "locked": bool(row[2]),
                    "first_name": row[3], "last_name": row[4]}


async def get_birthdays_for_mmdd(mmdd: str, year: int):
    async with get_db_connection() as db:
        async with db.execute('''
            SELECT user_id, first_name FROM known_users
            WHERE substr(birthday, 1, 5) = ?
              AND (birthday_reminded_year IS NULL OR birthday_reminded_year != ?)
        ''', (mmdd, int(year))) as cursor:
            rows = await cursor.fetchall()
            return [{"user_id": r[0], "first_name": r[1]} for r in rows]


async def mark_birthday_reminded(user_id: int, year: int):
    async with get_db_connection() as db:
        await db.execute(
            "UPDATE known_users SET birthday_reminded_year = ? WHERE user_id = ?",
            (int(year), user_id)
        )
        await db.commit()

# ===================== VenCoin & Gifts =====================

def fmt_vc(amount) -> str:
    """Format VenCoin amount: strip trailing zeros. 10.0->'10', 14.25->'14.25', 0.50->'0.5'."""
    try:
        v = round(float(amount), 2)
    except (TypeError, ValueError):
        return "0"
    if v == int(v):
        return str(int(v))
    s = f"{v:.2f}".rstrip("0").rstrip(".")
    return s


def _vc_round(amount) -> float:
    """Round VenCoin amount to 2 decimal places."""
    try:
        return round(float(amount), 2)
    except (TypeError, ValueError):
        return 0.0


async def _ensure_known_user_row(user_id: int):
    now = int(time.time())
    async with get_db_connection() as db:
        await db.execute(
            "INSERT INTO known_users (user_id, joined_date, last_seen) VALUES (?, ?, ?) ON CONFLICT(user_id) DO NOTHING",
            (user_id, now, now)
        )
        await db.commit()


async def get_vencoin_profile(user_id: int):
    async with get_db_connection() as db:
        async with db.execute('''
            SELECT COALESCE(vencoin,0), COALESCE(streak_days,0), COALESCE(streak_freezes,0),
                   COALESCE(last_checkin_ts,0), COALESCE(birthday_locked,0),
                   COALESCE(daily_utag_count,0), COALESCE(daily_utag_date,''), COALESCE(daily_utag_rewarded,0)
            FROM known_users WHERE user_id = ?
        ''', (user_id,)) as cursor:
            row = await cursor.fetchone()
            if not row:
                return {"vencoin": 0.0, "streak_days": 0, "streak_freezes": 0,
                        "last_checkin_ts": 0, "birthday_locked": 0,
                        "daily_utag_count": 0, "daily_utag_date": "", "daily_utag_rewarded": 0}
            return {"vencoin": _vc_round(row[0]), "streak_days": row[1], "streak_freezes": row[2],
                    "last_checkin_ts": row[3], "birthday_locked": row[4],
                    "daily_utag_count": row[5], "daily_utag_date": row[6], "daily_utag_rewarded": row[7]}


async def add_vencoin(user_id: int, amount) -> float:
    """Add VenCoin (supports fractional). Returns new balance rounded to 2 decimals."""
    amount = _vc_round(amount)
    await _ensure_known_user_row(user_id)
    async with get_db_connection() as db:
        async with db.execute(
            "UPDATE known_users SET vencoin = ROUND(COALESCE(vencoin,0) + ?, 2) WHERE user_id = ?",
            (amount, user_id)
        ) as cursor:
            await db.commit()
        async with db.execute(
            "SELECT COALESCE(vencoin,0) FROM known_users WHERE user_id = ?", (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return _vc_round(row[0]) if row else 0.0


async def spend_vencoin(user_id: int, amount):
    """Atomic spend (supports fractional). Returns new balance or None if insufficient."""
    amount = _vc_round(amount)
    await _ensure_known_user_row(user_id)
    async with get_db_connection() as db:
        async with db.execute('''
            UPDATE known_users SET vencoin = ROUND(COALESCE(vencoin,0) - ?, 2)
            WHERE user_id = ? AND COALESCE(vencoin,0) >= ?
            RETURNING vencoin
        ''', (amount, user_id, amount)) as cursor:
            row = await cursor.fetchone()
            await db.commit()
            if row is None:
                return None
            return _vc_round(row[0])


async def set_streak_state(user_id: int, streak_days: int, last_checkin_ts: int, streak_freezes_delta: int = 0):
    await _ensure_known_user_row(user_id)
    async with get_db_connection() as db:
        await db.execute('''
            UPDATE known_users
            SET streak_days = ?, last_checkin_ts = ?,
                streak_freezes = GREATEST(0, COALESCE(streak_freezes,0) + ?)
            WHERE user_id = ?
        ''', (int(streak_days), int(last_checkin_ts), int(streak_freezes_delta), user_id))
        await db.commit()


async def set_streak_freezes(user_id: int, freezes: int):
    await _ensure_known_user_row(user_id)
    async with get_db_connection() as db:
        await db.execute(
            "UPDATE known_users SET streak_freezes = ? WHERE user_id = ?",
            (max(0, int(freezes)), user_id)
        )
        await db.commit()


async def save_birthday_profile(user_id: int, birthday: str, first_name, last_name):
    now = int(time.time())
    async with get_db_connection() as db:
        await db.execute('''
            INSERT INTO known_users (user_id, joined_date, last_seen, language, birthday, birthday_reminded_year,
                                     first_name, last_name, birthday_locked)
            VALUES (?, ?, ?, 'uz', ?, NULL, ?, ?, 1)
            ON CONFLICT(user_id) DO UPDATE SET
                birthday = EXCLUDED.birthday,
                first_name = COALESCE(EXCLUDED.first_name, known_users.first_name),
                last_name = COALESCE(EXCLUDED.last_name, known_users.last_name),
                birthday_locked = 1
        ''', (user_id, now, now, birthday, first_name, last_name))
        await db.commit()
        return True


async def increment_daily_utag(user_id: int, tashkent_date: str):
    """Increment today's utag counter; returns (count, already_rewarded)."""
    await _ensure_known_user_row(user_id)
    async with get_db_connection() as db:
        async with db.execute('''
            UPDATE known_users
            SET daily_utag_count = CASE WHEN daily_utag_date = ? THEN COALESCE(daily_utag_count,0) + 1 ELSE 1 END,
                daily_utag_date = ?,
                daily_utag_rewarded = CASE WHEN daily_utag_date = ? THEN COALESCE(daily_utag_rewarded,0) ELSE 0 END
            WHERE user_id = ?
            RETURNING daily_utag_count, daily_utag_rewarded
        ''', (tashkent_date, tashkent_date, tashkent_date, user_id)) as cursor:
            row = await cursor.fetchone()
            await db.commit()
            if row is None:
                return 0, 0
            return int(row[0]), int(row[1])


async def mark_utag_rewarded(user_id: int):
    async with get_db_connection() as db:
        await db.execute(
            "UPDATE known_users SET daily_utag_rewarded = 1 WHERE user_id = ?", (user_id,)
        )
        await db.commit()


async def get_gift_catalog():
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT id, name, emoji, price FROM gift_catalog ORDER BY price"
        ) as cursor:
            rows = await cursor.fetchall()
            return [{"id": r[0], "name": r[1], "emoji": r[2], "price": _vc_round(r[3])} for r in rows]


async def get_gift(gift_id: int):
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT id, name, emoji, price FROM gift_catalog WHERE id = ?", (gift_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                return None
            return {"id": row[0], "name": row[1], "emoji": row[2], "price": _vc_round(row[3])}


async def add_gift(name: str, emoji: str, price):
    async with get_db_connection() as db:
        await db.execute(
            "INSERT INTO gift_catalog (name, emoji, price) VALUES (?, ?, ?)",
            (name, emoji, _vc_round(price))
        )
        await db.commit()


async def update_gift(gift_id: int, name=None, emoji=None, price=None):
    sets, params = [], []
    if name is not None:
        sets.append("name = ?"); params.append(name)
    if emoji is not None:
        sets.append("emoji = ?"); params.append(emoji)
    if price is not None:
        sets.append("price = ?"); params.append(_vc_round(price))
    if not sets:
        return False
    params.append(gift_id)
    async with get_db_connection() as db:
        await db.execute(f"UPDATE gift_catalog SET {', '.join(sets)} WHERE id = ?", tuple(params))
        await db.commit()
        return True


async def delete_gift(gift_id: int):
    async with get_db_connection() as db:
        await db.execute("DELETE FROM user_gifts WHERE gift_id = ?", (gift_id,))
        await db.execute("DELETE FROM gift_catalog WHERE id = ?", (gift_id,))
        await db.commit()
        return True


async def save_user_gift(sender_id: int, receiver_id: int, gift_id: int, message: str,
                         gift_key: str = None, gift_name: str = None, gift_emoji: str = None,
                         price_vc=None, is_anonymous: int = 0):
    """Record a sent gift with full details for later VenCoin conversion. Returns gift record id."""
    async with get_db_connection() as db:
        async with db.execute(
            """INSERT INTO user_gifts
               (sender_id, receiver_id, gift_id, message, created_at,
                gift_key, gift_name, gift_emoji, price_vc, is_anonymous, status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active') RETURNING id""",
            (sender_id, receiver_id, gift_id, message, int(time.time()),
             gift_key, gift_name, gift_emoji, _vc_round(price_vc) if price_vc is not None else 0.0,
             int(is_anonymous))
        ) as cursor:
            row = await cursor.fetchone()
            await db.commit()
            return int(row[0]) if row else None


async def delete_user_gift_by_id(gift_record_id: int):
    async with get_db_connection() as db:
        await db.execute("DELETE FROM user_gifts WHERE id = ?", (gift_record_id,))
        await db.commit()


async def delete_user_gift(sender_id: int, receiver_id: int, gift_id: int):
    async with get_db_connection() as db:
        await db.execute(
            "DELETE FROM user_gifts WHERE sender_id = ? AND receiver_id = ? AND gift_id = ?",
            (sender_id, receiver_id, gift_id)
        )
        await db.commit()


async def get_user_gifts_received(user_id: int, limit: int = 10):
    async with get_db_connection() as db:
        async with db.execute('''
            SELECT g.id, g.sender_id, g.gift_id, g.message, g.created_at, c.name, c.emoji,
                   g.gift_key, g.gift_name, g.gift_emoji, g.price_vc, g.is_anonymous,
                   g.status, g.converted_vc, g.converted_at
            FROM user_gifts g LEFT JOIN gift_catalog c ON g.gift_id = c.id
            WHERE g.receiver_id = ? ORDER BY g.created_at DESC LIMIT ?
        ''', (user_id, int(limit))) as cursor:
            rows = await cursor.fetchall()
            return [{
                "id": r[0], "sender_id": r[1], "gift_id": r[2], "message": r[3],
                "created_at": r[4], "gift_name": r[5] or r[8], "gift_emoji": r[6] or r[9],
                "gift_key": r[7], "price_vc": _vc_round(r[10] or 0),
                "is_anonymous": bool(r[11]), "status": r[12] or "active",
                "converted_vc": _vc_round(r[13] or 0), "converted_at": r[14],
            } for r in rows]


async def get_active_gifts_for_user(user_id: int, limit: int = 50):
    """Get active (unconverted) gifts received by user, with conversion preview."""
    pct = await get_gift_convert_percent()
    gifts = await get_user_gifts_received(user_id, limit)
    result = []
    for g in gifts:
        if g.get("status") == "active":
            g["convert_percent"] = pct
            g["converted_preview"] = _vc_round(g["price_vc"] * pct / 100.0)
            result.append(g)
    return result


async def convert_gift_to_vencoin(gift_record_id: int, user_id: int):
    """Atomically convert an active gift to VenCoin. Returns (ok, converted_vc, error)."""
    pct = await get_gift_convert_percent()
    async with get_db_connection() as db:
        # Fetch the gift and verify ownership + active status
        async with db.execute(
            "SELECT id, receiver_id, price_vc, status FROM user_gifts WHERE id = ?",
            (gift_record_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                return False, 0.0, "Sovg'a topilmadi."
            gid, receiver_id, price_vc, status = row
            if receiver_id != user_id:
                return False, 0.0, "Bu sovg'a sizga tegishli emas."
            if status != "active":
                return False, 0.0, "Bu sovg'a allaqachon aylantirilgan."
            converted = _vc_round(_vc_round(price_vc) * pct / 100.0)
            if converted < 0.01:
                return False, 0.0, "Konvertatsiya miqdori juda kichik."
            # Atomic update: only if still active (prevents double conversion)
            async with db.execute(
                "UPDATE user_gifts SET status = 'converted', converted_vc = ?, converted_at = ? "
                "WHERE id = ? AND status = 'active'",
                (converted, int(time.time()), gift_record_id)
            ) as cursor:
                if cursor.rowcount == 0:
                    await db.rollback()
                    return False, 0.0, "Bu sovg'a allaqachon aylantirilgan."
            # Credit VenCoin to receiver
            await db.execute(
                "UPDATE known_users SET vencoin = ROUND(COALESCE(vencoin,0) + ?, 2) WHERE user_id = ?",
                (converted, user_id)
            )
            await db.commit()
            return True, converted, None


async def get_gift_convert_percent() -> int:
    """Get gift conversion percentage (1-99, default 85)."""
    val = await get_bot_setting("gift_convert_percent", "85")
    try:
        pct = int(float(val))
        return max(1, min(99, pct))
    except (TypeError, ValueError):
        return 85


async def set_gift_convert_percent(pct: int):
    pct = max(1, min(99, int(pct)))
    await set_bot_setting("gift_convert_percent", str(pct))


async def get_vc_transfer_settings() -> dict:
    """Get P2P transfer settings: fee_percent (0-50, default 5) and min_amount (default 1.0)."""
    fee_raw = await get_bot_setting("vc_transfer_fee_percent", "5")
    min_raw = await get_bot_setting("vc_transfer_min_amount", "1.0")
    try:
        fee = float(fee_raw)
        fee = max(0.0, min(50.0, fee))
    except (TypeError, ValueError):
        fee = 5.0
    try:
        min_amt = _vc_round(float(min_raw))
        if min_amt < 0.01:
            min_amt = 1.0
    except (TypeError, ValueError):
        min_amt = 1.0
    return {"fee_percent": fee, "min_amount": min_amt}


async def set_vc_transfer_fee_percent(pct):
    try:
        pct = float(pct)
    except (TypeError, ValueError):
        pct = 5.0
    pct = max(0.0, min(50.0, pct))
    await set_bot_setting("vc_transfer_fee_percent", str(pct))


async def set_vc_transfer_min_amount(amount):
    amt = _vc_round(amount)
    if amt < 0.01:
        amt = 1.0
    await set_bot_setting("vc_transfer_min_amount", str(amt))

# ===================== System Stats, Privacy & Transfers =====================

async def get_system_stat(key: str, default=None):
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT stat_value FROM system_stats WHERE stat_key = ?", (key,)
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else default


async def set_system_stat(key: str, value):
    async with get_db_connection() as db:
        await db.execute(
            "INSERT INTO system_stats (stat_key, stat_value) VALUES (?, ?) "
            "ON CONFLICT(stat_key) DO UPDATE SET stat_value = EXCLUDED.stat_value",
            (key, str(value))
        )
        await db.commit()


async def increment_system_stat(key: str, delta) -> float:
    """Atomically increment a system stat (single-statement SQL, safe under concurrency)."""
    try:
        delta = _vc_round(float(delta))
    except (TypeError, ValueError):
        delta = 0.0
    async with get_db_connection() as db:
        await db.execute(
            "INSERT INTO system_stats (stat_key, stat_value) VALUES (?, '0') ON CONFLICT(stat_key) DO NOTHING",
            (key,)
        )
        await db.execute(
            "UPDATE system_stats SET stat_value = ROUND(CAST(COALESCE(stat_value,'0') AS REAL) + ?, 2) WHERE stat_key = ?",
            (delta, key)
        )
        await db.commit()
        async with db.execute(
            "SELECT stat_value FROM system_stats WHERE stat_key = ?", (key,)
        ) as cursor:
            row = await cursor.fetchone()
            try:
                return _vc_round(float(row[0])) if row else 0.0
            except (TypeError, ValueError):
                return 0.0


async def touch_user_active(user_id: int):
    now = int(time.time())
    async with get_db_connection() as db:
        await db.execute('''
            INSERT INTO known_users (user_id, joined_date, last_seen, last_active_ts)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET last_active_ts = EXCLUDED.last_active_ts
        ''', (user_id, now, now, now))
        await db.commit()


_PRIVACY_FLAGS = {"allow_gifts", "notify_holidays", "public_birthday"}


async def get_privacy_settings(user_id: int):
    async with get_db_connection() as db:
        async with db.execute('''
            SELECT COALESCE(allow_gifts,1), COALESCE(notify_holidays,1), COALESCE(public_birthday,1)
            FROM known_users WHERE user_id = ?
        ''', (user_id,)) as cursor:
            row = await cursor.fetchone()
            if not row:
                return {"allow_gifts": 1, "notify_holidays": 1, "public_birthday": 1}
            return {"allow_gifts": row[0], "notify_holidays": row[1], "public_birthday": row[2]}


async def set_privacy_flag(user_id: int, flag: str, value: int):
    if flag not in _PRIVACY_FLAGS:
        return False
    await _ensure_known_user_row(user_id)
    async with get_db_connection() as db:
        await db.execute(
            f"UPDATE known_users SET {flag} = ? WHERE user_id = ?",
            (1 if value else 0, user_id)
        )
        await db.commit()
        return True


async def get_notify_holidays_map():
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT user_id, COALESCE(notify_holidays,1) FROM known_users"
        ) as cursor:
            rows = await cursor.fetchall()
            return {r[0]: r[1] for r in rows}


# ---------- User preferences (theme, animations, etc.) ----------

async def _ensure_user_prefs():
    async with get_db_connection() as db:
        await db.execute('''
            CREATE TABLE IF NOT EXISTS user_prefs (
                user_id INTEGER NOT NULL,
                pref_key TEXT NOT NULL,
                pref_value TEXT,
                updated_at INTEGER,
                PRIMARY KEY (user_id, pref_key)
            )
        ''')
        await db.commit()


async def get_user_pref(user_id: int, key: str, default=None):
    try:
        await _ensure_user_prefs()
        async with get_db_connection() as db:
            async with db.execute(
                "SELECT pref_value FROM user_prefs WHERE user_id = ? AND pref_key = ?",
                (user_id, key),
            ) as cursor:
                row = await cursor.fetchone()
                return row[0] if row else default
    except Exception as e:
        logger.debug(f"get_user_pref({user_id},{key}) failed: {e}")
        return default


async def set_user_pref(user_id: int, key: str, value) -> bool:
    try:
        await _ensure_user_prefs()
        async with get_db_connection() as db:
            await db.execute('''
                INSERT INTO user_prefs (user_id, pref_key, pref_value, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id, pref_key) DO UPDATE SET
                    pref_value = EXCLUDED.pref_value,
                    updated_at = EXCLUDED.updated_at
            ''', (user_id, key, str(value), int(time.time())))
            await db.commit()
            return True
    except Exception as e:
        logger.error(f"set_user_pref({user_id},{key}) failed: {e}")
        return False


async def get_platform_stats():
    async with get_db_connection() as db:
        async with db.execute("SELECT COUNT(*) FROM known_users") as c:
            total = (await c.fetchone())[0]
        async with db.execute("SELECT COUNT(*) FROM known_users WHERE last_active_ts > ?", (int(time.time()) - 300,)) as c:
            active = (await c.fetchone())[0]
        async with db.execute("SELECT COALESCE(SUM(COALESCE(vencoin,0)),0) FROM known_users") as c:
            coins = (await c.fetchone())[0]
        # Exclude admin IDs (env + DB admin list) from Top-7 for fair leaderboard
        from config import ADMIN_IDS
        admin_set = set(ADMIN_IDS or [])
        try:
            for _a in await get_all_admins():
                admin_set.add(_a["admin_id"])
        except Exception:
            pass
        placeholders = ",".join(["?"] * len(admin_set)) if admin_set else "0"
        if admin_set:
            query = f'''
                SELECT user_id, first_name, username, COALESCE(vencoin,0)
                FROM known_users WHERE COALESCE(vencoin,0) > 0 AND user_id NOT IN ({placeholders})
                ORDER BY vencoin DESC LIMIT 7
            '''
            async with db.execute(query, tuple(admin_set)) as c:
                top = [{"user_id": r[0], "first_name": r[1], "username": r[2], "vencoin": _vc_round(r[3])} for r in await c.fetchall()]
        else:
            async with db.execute('''
                SELECT user_id, first_name, username, COALESCE(vencoin,0)
                FROM known_users WHERE COALESCE(vencoin,0) > 0
                ORDER BY vencoin DESC LIMIT 7
            ''') as c:
                top = [{"user_id": r[0], "first_name": r[1], "username": r[2], "vencoin": _vc_round(r[3])} for r in await c.fetchall()]
    treasury = await get_system_stat("bot_treasury", "0")
    try:
        treasury = round(float(treasury), 2)
    except (TypeError, ValueError):
        treasury = 0.0
    return {"total": total, "active_5m": active, "total_vencoin": _vc_round(coins),
            "treasury": treasury, "top": top}


async def transfer_vencoin(sender_id: int, receiver_id: int, amount, fee_percent: float = None):
    """Transfer VenCoin with percentage fee. Returns (ok, sender_bal, receiver_bal, fee_vc, net_vc).

    If fee_percent is None, uses vc_transfer_fee_percent setting (default 5%).
    Sender is charged `amount` (the full amount they specified).
    Receiver gets `net_vc = amount - fee_vc` where fee_vc = amount * fee_percent / 100.
    """
    amount = _vc_round(amount)
    if amount < 0.01:
        return False, None, None, 0.0, 0.0
    if fee_percent is None:
        settings = await get_vc_transfer_settings()
        fee_percent = settings["fee_percent"]
    fee_percent = max(0.0, min(50.0, float(fee_percent)))
    fee_vc = _vc_round(amount * fee_percent / 100.0)
    net_vc = _vc_round(amount - fee_vc)
    if net_vc < 0.01:
        net_vc = 0.01
        fee_vc = _vc_round(amount - net_vc)
    # Sender pays the full `amount`; receiver gets `net_vc`; fee goes to treasury
    sender_bal = await spend_vencoin(sender_id, amount)
    if sender_bal is None:
        return False, None, None, fee_vc, net_vc
    await add_vencoin(receiver_id, net_vc)
    if fee_vc > 0:
        await increment_system_stat("bot_treasury", fee_vc)
    recv = await get_vencoin_profile(receiver_id)
    return True, sender_bal, recv["vencoin"], fee_vc, net_vc


async def get_birthday_users_today(mmdd: str, year: int):
    async with get_db_connection() as db:
        async with db.execute('''
            SELECT user_id, first_name, last_name, birthday
            FROM known_users WHERE substr(birthday, 1, 5) = ?
        ''', (mmdd,)) as cursor:
            rows = await cursor.fetchall()
            return [{"user_id": r[0], "first_name": r[1], "last_name": r[2], "birthday": r[3]} for r in rows]


# ===================== VenCoin Promo Codes =====================

async def create_vc_promo_code(code: str, reward: int, max_uses: int):
    """Create a VenCoin promo code (uppercase). Returns True on success."""
    code = (code or "").strip().upper()[:32]
    if not code or int(reward) <= 0 or int(max_uses) <= 0:
        return False
    async with get_db_connection() as db:
        try:
            await db.execute(
                "INSERT INTO promo_codes (code, reward, max_uses) VALUES (?, ?, ?)",
                (code, int(reward), int(max_uses))
            )
            await db.commit()
            return True
        except Exception:
            await db.rollback()
            return False


async def list_vc_promo_codes():
    async with get_db_connection() as db:
        async with db.execute('''
            SELECT id, code, reward, max_uses, used_count, is_active
            FROM promo_codes ORDER BY id DESC
        ''') as cursor:
            rows = await cursor.fetchall()
            return [{
                "id": r[0], "code": r[1], "reward": r[2],
                "max_uses": r[3], "used_count": r[4], "is_active": bool(r[5]),
            } for r in rows]


async def get_vc_promo_code(code: str):
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT id, code, reward, max_uses, used_count, is_active FROM promo_codes WHERE code = ?",
            ((code or "").strip().upper(),)
        ) as cursor:
            r = await cursor.fetchone()
            if not r:
                return None
            return {"id": r[0], "code": r[1], "reward": r[2], "max_uses": r[3],
                    "used_count": r[4], "is_active": bool(r[5])}


async def set_vc_promo_active(promo_id: int, active: bool):
    async with get_db_connection() as db:
        await db.execute("UPDATE promo_codes SET is_active = ? WHERE id = ?",
                         (1 if active else 0, int(promo_id)))
        await db.commit()


async def delete_vc_promo_code(promo_id: int):
    async with get_db_connection() as db:
        await db.execute("DELETE FROM promo_redemptions WHERE promo_id = ?", (int(promo_id),))
        await db.execute("DELETE FROM promo_codes WHERE id = ?", (int(promo_id),))
        await db.commit()


async def redeem_vc_promo(code: str, user_id: int):
    """Atomic redeem. Returns (ok, reward_or_error_str)."""
    code = (code or "").strip().upper()
    async with get_db_connection() as db:
        # already redeemed?
        async with db.execute('''
            SELECT r.id FROM promo_redemptions r
            JOIN promo_codes p ON p.id = r.promo_id
            WHERE p.code = ? AND r.user_id = ?
        ''', (code, user_id)) as cur:
            if await cur.fetchone():
                return False, "already"
        # atomic slot claim
        async with db.execute('''
            UPDATE promo_codes SET used_count = used_count + 1
            WHERE code = ? AND is_active = 1 AND used_count < max_uses
            RETURNING id, reward
        ''', (code,)) as cur:
            row = await cur.fetchone()
            if not row:
                return False, "invalid"
            promo_id, reward = int(row[0]), int(row[1])
        await db.execute(
            "INSERT INTO promo_redemptions (promo_id, user_id, redeemed_at) VALUES (?, ?, ?)",
            (promo_id, user_id, int(time.time()))
        )
        await db.commit()
    await add_vencoin(user_id, reward)
    return True, reward


# ===================== Quests / Daily Tasks =====================

async def create_quest(title: str, quest_type: str, target_value, reward: int):
    quest_type = (quest_type or "").strip().lower()
    if quest_type not in ("channel", "gift", "utag") or int(reward) <= 0:
        return None
    async with get_db_connection() as db:
        async with db.execute(
            "INSERT INTO quests (title, quest_type, target_value, reward) VALUES (?, ?, ?, ?) RETURNING id",
            ((title or "").strip()[:200], quest_type, str(target_value or "")[:200], int(reward))
        ) as cur:
            row = await cur.fetchone()
            await db.commit()
            return int(row[0]) if row else None


async def list_quests(active_only: bool = True):
    q = "SELECT id, title, quest_type, target_value, reward, is_active FROM quests"
    if active_only:
        q += " WHERE is_active = 1"
    q += " ORDER BY id"
    async with get_db_connection() as db:
        async with db.execute(q) as cursor:
            rows = await cursor.fetchall()
            return [{
                "id": r[0], "title": r[1], "quest_type": r[2],
                "target_value": r[3], "reward": r[4], "is_active": bool(r[5]),
            } for r in rows]


async def delete_quest(quest_id: int):
    async with get_db_connection() as db:
        await db.execute("DELETE FROM user_quests WHERE quest_id = ?", (int(quest_id),))
        await db.execute("DELETE FROM quests WHERE id = ?", (int(quest_id),))
        await db.commit()


async def is_quest_done(quest_id: int, user_id: int, completed_date: str) -> bool:
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT 1 FROM user_quests WHERE quest_id = ? AND user_id = ? AND completed_date = ?",
            (int(quest_id), user_id, completed_date)
        ) as cur:
            return bool(await cur.fetchone())


async def complete_quest(quest_id: int, user_id: int, completed_date: str) -> bool:
    """Insert completion row; returns False if already completed."""
    async with get_db_connection() as db:
        try:
            await db.execute(
                "INSERT INTO user_quests (quest_id, user_id, completed_date) VALUES (?, ?, ?)",
                (int(quest_id), user_id, completed_date)
            )
            await db.commit()
            return True
        except Exception:
            await db.rollback()
            return False


async def count_user_gifts_today(user_id: int, day_start_ts: int) -> int:
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT COUNT(*) FROM user_gifts WHERE sender_id = ? AND created_at >= ?",
            (user_id, int(day_start_ts))
        ) as cur:
            row = await cur.fetchone()
            return int(row[0]) if row else 0


# ===================== Telegram Alarm Clock (Budilnik) =====================

async def get_user_alarm(user_id: int):
    async with get_db_connection() as db:
        async with db.execute('''
            SELECT alarm_time, repeat_mode, is_enabled, snooze_until_ts, last_triggered_date, ring_seconds, pre_alert_date, snooze_count
            FROM user_alarms WHERE user_id = ?
        ''', (user_id,)) as cursor:
            r = await cursor.fetchone()
            if not r:
                return None
            return {"alarm_time": r[0], "repeat_mode": r[1], "is_enabled": bool(r[2]),
                    "snooze_until_ts": int(r[3] or 0), "last_triggered_date": r[4] or "",
                    "ring_seconds": int(r[5] or 20), "pre_alert_date": r[6] or "",
                    "snooze_count": int(r[7] or 0)}


async def upsert_user_alarm(user_id: int, alarm_time: str, repeat_mode: str):
    async with get_db_connection() as db:
        await db.execute('''
            INSERT INTO user_alarms (user_id, alarm_time, repeat_mode, is_enabled, snooze_until_ts, last_triggered_date)
            VALUES (?, ?, ?, 1, 0, '')
            ON CONFLICT(user_id) DO UPDATE SET
                alarm_time = EXCLUDED.alarm_time,
                repeat_mode = EXCLUDED.repeat_mode,
                is_enabled = 1,
                snooze_until_ts = 0
        ''', (user_id, alarm_time, repeat_mode))
        await db.commit()


async def set_alarm_enabled(user_id: int, enabled: bool):
    async with get_db_connection() as db:
        await db.execute(
            "UPDATE user_alarms SET is_enabled = ? WHERE user_id = ?",
            (1 if enabled else 0, user_id)
        )
        await db.commit()


async def delete_user_alarm(user_id: int):
    async with get_db_connection() as db:
        await db.execute("DELETE FROM user_alarms WHERE user_id = ?", (user_id,))
        await db.commit()


async def is_alarm_feature_enabled() -> bool:
    """Global admin toggle for the Budilnik feature. Default: False (hidden)."""
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT value FROM bot_settings WHERE key = 'alarm_enabled'"
        ) as cursor:
            row = await cursor.fetchone()
            if row is None:
                return False
            return str(row[0]) == "1"


async def set_alarm_feature_enabled(enabled: bool):
    async with get_db_connection() as db:
        await db.execute(
            "INSERT INTO bot_settings (key, value) VALUES ('alarm_enabled', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = ?",
            ("1" if enabled else "0", "1" if enabled else "0")
        )
        await db.commit()


async def get_enabled_alarms():
    async with get_db_connection() as db:
        async with db.execute('''
            SELECT user_id, alarm_time, repeat_mode, snooze_until_ts, last_triggered_date, ring_seconds, pre_alert_date
            FROM user_alarms WHERE is_enabled = 1
        ''') as cursor:
            rows = await cursor.fetchall()
            return [{"user_id": r[0], "alarm_time": r[1], "repeat_mode": r[2],
                     "snooze_until_ts": int(r[3] or 0), "last_triggered_date": r[4] or "",
                     "ring_seconds": int(r[5] or 20), "pre_alert_date": r[6] or ""}
                    for r in rows]


async def mark_alarm_triggered(user_id: int, date_str: str):
    async with get_db_connection() as db:
        await db.execute('''
            UPDATE user_alarms SET last_triggered_date = ?, snooze_until_ts = 0
            WHERE user_id = ?
        ''', (date_str, user_id))
        await db.commit()


async def set_alarm_ring_seconds(user_id: int, seconds: int):
    await _ensure_alarm_row(user_id)
    async with get_db_connection() as db:
        await db.execute(
            "UPDATE user_alarms SET ring_seconds = ? WHERE user_id = ?",
            (max(5, min(120, int(seconds))), user_id)
        )
        await db.commit()


async def _ensure_alarm_row(user_id: int):
    async with get_db_connection() as db:
        await db.execute(
            "INSERT INTO user_alarms (user_id, alarm_time, repeat_mode) VALUES (?, '07:00', 'daily') "
            "ON CONFLICT(user_id) DO NOTHING",
            (user_id,)
        )
        await db.commit()


async def get_alarm_max_ring_seconds(default: int = 60) -> int:
    try:
        v = await get_system_stat("alarm_max_ring_seconds", str(default))
        v = int(v)
        return max(10, min(300, v))
    except Exception:
        return default


async def set_alarm_max_ring_seconds(seconds: int):
    await set_system_stat("alarm_max_ring_seconds", str(max(10, min(300, int(seconds)))))


async def mark_alarm_pre_alert(user_id: int, date_str: str):
    async with get_db_connection() as db:
        await db.execute(
            "UPDATE user_alarms SET pre_alert_date = ? WHERE user_id = ?",
            (date_str, user_id)
        )
        await db.commit()


async def set_alarm_snooze(user_id: int, until_ts: int):
    async with get_db_connection() as db:
        await db.execute(
            "UPDATE user_alarms SET snooze_until_ts = ?, snooze_count = COALESCE(snooze_count,0) + 1, is_enabled = 1 WHERE user_id = ?",
            (int(until_ts), user_id)
        )
        await db.commit()


async def set_alarm_dismiss(user_id: int, date_str: str):
    """User woke up: clear snooze, reset count, mark triggered; disable once-mode."""
    async with get_db_connection() as db:
        await db.execute('''
            UPDATE user_alarms
            SET snooze_until_ts = 0, snooze_count = 0, last_triggered_date = ?,
                is_enabled = CASE WHEN repeat_mode = 'once' THEN 0 ELSE is_enabled END
            WHERE user_id = ?
        ''', (date_str, user_id))
        await db.commit()


async def arm_auto_snooze(user_id: int, until_ts: int, max_retries: int = 5) -> bool:
    """Arm auto-snooze only if user hasn't dismissed and retry cap not hit."""
    async with get_db_connection() as db:
        async with db.execute('''
            UPDATE user_alarms
            SET snooze_until_ts = ?, snooze_count = COALESCE(snooze_count,0) + 1, is_enabled = 1
            WHERE user_id = ? AND is_enabled = 1
              AND COALESCE(snooze_until_ts,0) = 0
              AND COALESCE(snooze_count,0) < ?
            RETURNING snooze_until_ts
        ''', (int(until_ts), user_id, int(max_retries))) as cur:
            row = await cur.fetchone()
            await db.commit()
            return row is not None


async def set_alarm_session_info(user_id: int, username: str):
    await set_system_stat("alarm_session_user_id", str(user_id))
    await set_system_stat("alarm_session_username", username or "")


async def get_alarm_session_info():
    uid = await get_system_stat("alarm_session_user_id", "")
    uname = await get_system_stat("alarm_session_username", "")
    return {"user_id": int(uid) if str(uid).isdigit() else 0,
            "username": uname or ""}


async def clear_alarm_session_info():
    await set_system_stat("alarm_session_user_id", "")
    await set_system_stat("alarm_session_username", "")


# ===================== Instant-Lock Penalty System (Jarima) =====================

_penalty_cache = {}  # user_id -> penalty dict | None

_TASHKENT_TZ = None

def _tashkent_now_str() -> str:
    global _TASHKENT_TZ
    try:
        from datetime import datetime, timedelta, timezone
        if _TASHKENT_TZ is None:
            _TASHKENT_TZ = timezone(timedelta(hours=5))
        return datetime.now(_TASHKENT_TZ).strftime("%d.%m.%Y %H:%M")
    except Exception:
        return time.strftime("%d.%m.%Y %H:%M")


async def _ensure_penalty_table():
    async with get_db_connection() as db:
        await db.execute('''
            CREATE TABLE IF NOT EXISTS user_penalties (
                id SERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL,
                amount_stars INTEGER NOT NULL,
                reason TEXT,
                issued_by_id BIGINT,
                issued_by_name TEXT,
                issued_at VARCHAR(32),
                status VARCHAR(16) DEFAULT 'unpaid',
                paid_at VARCHAR(32)
            )
        ''')
        try:
            await db.execute("CREATE INDEX IF NOT EXISTS idx_user_penalties_uid ON user_penalties(user_id)")
        except Exception:
            pass
        await db.commit()


async def issue_penalty(user_id: int, amount_stars: int, reason: str,
                        issued_by_id: int, issued_by_name: str):
    await _ensure_penalty_table()
    issued_at = _tashkent_now_str()
    async with get_db_connection() as db:
        async with db.execute('''
            INSERT INTO user_penalties (user_id, amount_stars, reason, issued_by_id, issued_by_name, issued_at, status)
            VALUES (?, ?, ?, ?, ?, ?, 'unpaid') RETURNING id
        ''', (int(user_id), int(amount_stars), (reason or "")[:500], int(issued_by_id),
              (issued_by_name or "")[:200], issued_at)) as cur:
            row = await cur.fetchone()
            await db.commit()
            pid = int(row[0]) if row else 0
    _penalty_cache.pop(int(user_id), None)
    return pid


async def get_penalty(penalty_id: int):
    await _ensure_penalty_table()
    async with get_db_connection() as db:
        async with db.execute('''
            SELECT id, user_id, amount_stars, reason, issued_by_id, issued_by_name, issued_at, status, paid_at
            FROM user_penalties WHERE id = ?
        ''', (int(penalty_id),)) as cur:
            r = await cur.fetchone()
            if not r:
                return None
            return {"id": r[0], "user_id": r[1], "amount_stars": r[2], "reason": r[3],
                    "issued_by_id": r[4], "issued_by_name": r[5], "issued_at": r[6],
                    "status": r[7], "paid_at": r[8]}


async def get_active_unpaid_penalty(user_id: int):
    """Most recent unpaid penalty, with immediate-invalidation cache."""
    uid = int(user_id)
    if uid in _penalty_cache:
        return _penalty_cache[uid]
    await _ensure_penalty_table()
    pen = None
    async with get_db_connection() as db:
        async with db.execute('''
            SELECT id, user_id, amount_stars, reason, issued_by_id, issued_by_name, issued_at, status, paid_at
            FROM user_penalties WHERE user_id = ? AND status = 'unpaid'
            ORDER BY id DESC LIMIT 1
        ''', (uid,)) as cur:
            r = await cur.fetchone()
            if r:
                pen = {"id": r[0], "user_id": r[1], "amount_stars": r[2], "reason": r[3],
                       "issued_by_id": r[4], "issued_by_name": r[5], "issued_at": r[6],
                       "status": r[7], "paid_at": r[8]}
    _penalty_cache[uid] = pen
    return pen


async def mark_penalty_paid(penalty_id: int, method: str = "stars"):
    await _ensure_penalty_table()
    paid_at = _tashkent_now_str()
    status = "paid" if method == "stars" else "paid_manual"
    async with get_db_connection() as db:
        await db.execute(
            "UPDATE user_penalties SET status = ?, paid_at = ? WHERE id = ?",
            (status, paid_at, int(penalty_id))
        )
        await db.commit()
    pen = await get_penalty(penalty_id)
    if pen:
        _penalty_cache.pop(int(pen["user_id"]), None)
    return pen


async def pardon_user_penalties(user_id: int):
    await _ensure_penalty_table()
    async with get_db_connection() as db:
        await db.execute(
            "UPDATE user_penalties SET status = 'pardoned', paid_at = ? WHERE user_id = ? AND status = 'unpaid'",
            (_tashkent_now_str(), int(user_id))
        )
        await db.commit()
    _penalty_cache.pop(int(user_id), None)


async def get_user_penalty_stats(user_id: int):
    await _ensure_penalty_table()
    uid = int(user_id)
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT COUNT(*) FROM user_penalties WHERE user_id = ?", (uid,)
        ) as cur:
            total = int((await cur.fetchone())[0])
    active = await get_active_unpaid_penalty(uid)
    return {"total_count": total, "has_active": active is not None, "active_penalty": active}


# ===================== Subscription Plans & VenCoin Store =====================

SUBSCRIPTION_PLANS = {
    "plus":  {"key": "plus",  "name": "Plus",  "days_label": "1 oylik",  "days": 30,  "stars": 100, "vc_bonus": 70,  "mult": 1},
    "pro":   {"key": "pro",   "name": "Pro",   "days_label": "3 oylik",  "days": 90,  "stars": 250, "vc_bonus": 250, "mult": 2},
    "max":   {"key": "max",   "name": "Max",   "days_label": "6 oylik",  "days": 180, "stars": 500, "vc_bonus": 450, "mult": 3},
    "ultra": {"key": "ultra", "name": "Ultra", "days_label": "1 yillik", "days": 365, "stars": 900, "vc_bonus": 800, "mult": 5},
}

VC_BUNDLES = {
    "50":   {"vc": 50,   "bonus": 0,   "stars": 40,  "label": "50 VenCoin"},
    "165":  {"vc": 165,  "bonus": 15,  "stars": 110, "label": "165 VenCoin (150+15 bonus)"},
    "575":  {"vc": 575,  "bonus": 75,  "stars": 350, "label": "575 VenCoin (500+75 bonus)"},
    "1800": {"vc": 1800, "bonus": 300, "stars": 950, "label": "1800 VenCoin (1500+300 bonus)"},
}

_PLAN_TIER_MULT = {"plus": 1, "pro": 2, "max": 3, "ultra": 5, "vip": 1, "none": 1}


async def _ensure_plan_tier_column():
    try:
        async with get_db_connection() as db:
            await db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS plan_tier VARCHAR(16) DEFAULT 'none'")
            await db.commit()
    except Exception:
        pass


async def get_user_plan_tier(user_id: int) -> str:
    await _ensure_plan_tier_column()
    try:
        async with get_db_connection() as db:
            async with db.execute("SELECT plan_tier FROM users WHERE user_id = ?", (int(user_id),)) as cur:
                row = await cur.fetchone()
                return (row[0] or "none") if row else "none"
    except Exception:
        return "none"


async def set_plan_tier(user_id: int, tier: str):
    await _ensure_plan_tier_column()
    try:
        async with get_db_connection() as db:
            await db.execute(
                "UPDATE users SET plan_tier = ? WHERE user_id = ?", (tier, int(user_id))
            )
            await db.commit()
    except Exception as e:
        logger.warning(f"set_plan_tier({user_id},{tier}): {e}")


async def can_buy_subscription(user_id: int) -> bool:
    """False for admins/VIP or users with an active paid plan."""
    try:
        from config import is_admin
        if is_admin(user_id):
            return False
    except Exception:
        pass
    tier = await get_user_plan_tier(user_id)
    if tier == "vip":
        return False
    expiry = await get_user_subscription(user_id)
    if tier != "none" and expiry and int(expiry) > int(time.time()):
        return False
    return True


async def get_plan_multiplier(user_id: int) -> int:
    tier = await get_user_plan_tier(user_id)
    return _PLAN_TIER_MULT.get(tier, 1)


async def grant_plan(user_id: int, plan_key: str):
    """Activate a subscription plan: expiry + tier + bonus VenCoin. Returns (expiry, plan)."""
    # Use dynamic config if available, fallback to static SUBSCRIPTION_PLANS
    cfg = await get_plan_config(plan_key)
    if cfg:
        plan = {
            "key": plan_key,
            "name": cfg.get("name", plan_key.title()),
            "days_label": cfg.get("days_label", ""),
            "days": int(cfg.get("days", 30)),
            "stars": int(cfg.get("stars", 0)),
            "vc_bonus": int(cfg.get("vc_bonus", 0)),
            "mult": int(cfg.get("mult", 1)),
        }
    else:
        plan = SUBSCRIPTION_PLANS.get(plan_key)
    if not plan:
        return 0, None
    expiry = await grant_subscription(user_id, days=int(plan["days"]))
    await set_plan_tier(user_id, plan_key)
    if int(plan["vc_bonus"]) > 0:
        try:
            await add_vencoin(user_id, int(plan["vc_bonus"]))
        except Exception as e:
            logger.warning(f"plan vc_bonus failed for {user_id}: {e}")
    try:
        _user_status_cache.pop(user_id, None)
    except Exception:
        pass
    return expiry, plan


async def buy_vc_bundle(user_id: int, bundle_key: str):
    """Credit a VenCoin top-up bundle. Returns bundle dict or None."""
    bundle = VC_BUNDLES.get(str(bundle_key))
    if not bundle:
        return None
    await add_vencoin(user_id, int(bundle["vc"]))
    return bundle


# ===================== Stars payment dedup log =====================

async def _ensure_stars_payment_log():
    try:
        async with get_db_connection() as db:
            await db.execute('''
                CREATE TABLE IF NOT EXISTS stars_payment_log (
                    charge_id TEXT PRIMARY KEY,
                    user_id BIGINT,
                    payload TEXT,
                    credited_at TEXT
                )
            ''')
            await db.commit()
    except Exception:
        pass


async def is_stars_charge_processed(charge_id: str) -> bool:
    """True if this telegram_payment_charge_id was already credited."""
    if not charge_id:
        return False
    await _ensure_stars_payment_log()
    try:
        async with get_db_connection() as db:
            async with db.execute(
                "SELECT 1 FROM stars_payment_log WHERE charge_id = ?", (str(charge_id),)
            ) as cur:
                return await cur.fetchone() is not None
    except Exception:
        return False


async def mark_stars_charge_processed(charge_id: str, user_id: int, payload: str):
    await _ensure_stars_payment_log()
    try:
        async with get_db_connection() as db:
            await db.execute(
                "INSERT OR IGNORE INTO stars_payment_log (charge_id, user_id, payload, credited_at) VALUES (?, ?, ?, ?)",
                (str(charge_id), int(user_id), str(payload), time.strftime("%Y-%m-%d %H:%M:%S")),
            )
            await db.commit()
    except Exception as e:
        logger.warning(f"mark_stars_charge_processed failed ({charge_id}): {e}")


# ===================== NoAds (ad-free) subscription =====================

async def _ensure_noads_columns():
    try:
        async with get_db_connection() as db:
            await db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS noads_until BIGINT DEFAULT 0")
            await db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS original_bio TEXT DEFAULT ''")
            await db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS bio_tamper_count INTEGER DEFAULT 0")
            await db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS bio_ad_active INTEGER DEFAULT 0")
            await db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS noads_remaining_seconds BIGINT DEFAULT 0")
            await db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS noads_active_since BIGINT DEFAULT 0")
            await db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS noads_purchased_at BIGINT DEFAULT 0")
            await db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS bio_ad_placed_at BIGINT DEFAULT 0")
            await db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS bio_tamper_total_seconds BIGINT DEFAULT 0")
            await db.commit()
    except Exception:
        pass


async def has_noads(user_id: int) -> bool:
    """True if user has active NoAds OR an active paid plan (Pro/NoAds privilege)."""
    await _ensure_noads_columns()
    try:
        now = int(time.time())
        async with get_db_connection() as db:
            async with db.execute(
                "SELECT noads_until, plan_tier, expiry_date FROM users WHERE user_id = ?",
                (int(user_id),)
            ) as cur:
                row = await cur.fetchone()
                if not row:
                    return False
                noads_until = int(row[0] or 0)
                # Active paid plan counts as NoAds privilege
                tier = row[1] or "none"
                expiry = int(row[2] or 0)
                if tier != "none" and expiry > now:
                    return True
                # Check new NoAds engine
                if noads_until > now:
                    return True
                # Sync state to get accurate remaining
                state = await sync_noads_state(user_id)
                return state.get("active", False)
    except Exception:
        return False


async def sync_noads_state(user_id: int):
    """Synchronize NoAds pause/resume state with the main subscription plan.

    Rules:
    - If main plan is active: NoAds remaining seconds decrement in real time.
    - If main plan expires: NoAds pauses, remaining seconds are preserved.
    - If a new main plan is purchased: NoAds resumes from preserved seconds.
    - If NoAds remaining seconds reach 0: NoAds is considered inactive.

    Returns dict with current NoAds state.
    """
    await _ensure_noads_columns()
    now = int(time.time())
    try:
        async with get_db_connection() as db:
            async with db.execute(
                "SELECT noads_remaining_seconds, noads_active_since, noads_until, "
                "plan_tier, expiry_date, noads_purchased_at FROM users WHERE user_id = ?",
                (int(user_id),)
            ) as cur:
                row = await cur.fetchone()
                if not row:
                    return {"active": False, "remaining_seconds": 0, "paused": False}

                remaining = int(row[0] or 0)
                active_since = int(row[1] or 0)
                noads_until = int(row[2] or 0)
                tier = row[3] or "none"
                expiry = int(row[4] or 0)
                purchased_at = int(row[5] or 0)

                main_active = (tier != "none" and expiry > now)

                # If NoAds was active (active_since > 0) and main plan is now inactive,
                # pause it: compute elapsed and store remaining.
                if active_since > 0 and not main_active:
                    elapsed = now - active_since
                    remaining = max(0, remaining - elapsed)
                    # Clear active_since to mark paused
                    await db.execute(
                        "UPDATE users SET noads_remaining_seconds = ?, noads_active_since = 0 WHERE user_id = ?",
                        (remaining, int(user_id))
                    )
                    await db.commit()
                    return {"active": False, "remaining_seconds": remaining, "paused": True}

                # If NoAds was paused (active_since == 0, remaining > 0) and main plan is now active,
                # resume it: set active_since to now.
                if active_since == 0 and remaining > 0 and main_active:
                    await db.execute(
                        "UPDATE users SET noads_active_since = ? WHERE user_id = ?",
                        (now, int(user_id))
                    )
                    await db.commit()
                    return {"active": True, "remaining_seconds": remaining, "paused": False}

                # If NoAds is active and main plan is active, decrement remaining in real time.
                if active_since > 0 and main_active:
                    elapsed = now - active_since
                    remaining = max(0, remaining - elapsed)
                    if remaining <= 0:
                        # NoAds expired — clear state
                        await db.execute(
                            "UPDATE users SET noads_remaining_seconds = 0, noads_active_since = 0, noads_until = 0 WHERE user_id = ?",
                            (int(user_id),)
                        )
                        await db.commit()
                        return {"active": False, "remaining_seconds": 0, "paused": False}
                    # Update remaining and reset active_since to now for next tick
                    await db.execute(
                        "UPDATE users SET noads_remaining_seconds = ?, noads_active_since = ? WHERE user_id = ?",
                        (remaining, now, int(user_id))
                    )
                    await db.commit()
                    return {"active": True, "remaining_seconds": remaining, "paused": False}

                # NoAds not active and no remaining — check legacy noads_until
                if noads_until > now:
                    # Legacy: convert to new system
                    legacy_seconds = noads_until - now
                    if main_active:
                        await db.execute(
                            "UPDATE users SET noads_remaining_seconds = ?, noads_active_since = ?, noads_until = 0 WHERE user_id = ?",
                            (legacy_seconds, now, int(user_id))
                        )
                        await db.commit()
                        return {"active": True, "remaining_seconds": legacy_seconds, "paused": False}
                    else:
                        await db.execute(
                            "UPDATE users SET noads_remaining_seconds = ?, noads_active_since = 0, noads_until = 0 WHERE user_id = ?",
                            (legacy_seconds, int(user_id))
                        )
                        await db.commit()
                        return {"active": False, "remaining_seconds": legacy_seconds, "paused": True}

                return {"active": False, "remaining_seconds": remaining, "paused": False}
    except Exception as e:
        logger.warning(f"sync_noads_state({user_id}): {e}")
        return {"active": False, "remaining_seconds": 0, "paused": False}


async def grant_noads(user_id: int, days: int = 30):
    """Grant NoAds for `days` days. Stacks on existing remaining time.
    Returns new noads_until timestamp (for backward compat)."""
    await _ensure_noads_columns()
    now = int(time.time())
    seconds_to_add = int(days) * 86400
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT noads_remaining_seconds, noads_active_since, plan_tier, expiry_date FROM users WHERE user_id = ?",
            (int(user_id),)
        ) as cur:
            row = await cur.fetchone()
            remaining = int(row[0] or 0) if row else 0
            active_since = int(row[1] or 0) if row else 0
            tier = row[2] or "none" if row else "none"
            expiry = int(row[3] or 0) if row else 0

        main_active = (tier != "none" and expiry > now)

        # If NoAds is currently active, first sync to get accurate remaining
        if active_since > 0 and main_active:
            elapsed = now - active_since
            remaining = max(0, remaining - elapsed)

        # Stack new seconds on top of remaining
        new_remaining = remaining + seconds_to_add

        if main_active:
            # Main plan active — NoAds resumes immediately
            await db.execute(
                "INSERT INTO users (user_id, noads_remaining_seconds, noads_active_since, noads_purchased_at, joined_date, last_seen, warned, is_active) "
                "VALUES (?, ?, ?, ?, ?, ?, 0, 1) "
                "ON CONFLICT(user_id) DO UPDATE SET "
                "noads_remaining_seconds = ?, noads_active_since = ?, noads_purchased_at = ?",
                (int(user_id), new_remaining, now, now, now, now, new_remaining, now, now)
            )
        else:
            # Main plan inactive — NoAds is paused, store remaining only
            await db.execute(
                "INSERT INTO users (user_id, noads_remaining_seconds, noads_active_since, noads_purchased_at, joined_date, last_seen, warned, is_active) "
                "VALUES (?, ?, 0, ?, ?, ?, 0, 1) "
                "ON CONFLICT(user_id) DO UPDATE SET "
                "noads_remaining_seconds = ?, noads_active_since = 0, noads_purchased_at = ?",
                (int(user_id), new_remaining, now, now, now, new_remaining, now)
            )
        await db.commit()

    # Also update legacy noads_until for backward compat
    new_until = now + new_remaining if main_active else now + new_remaining
    try:
        async with get_db_connection() as db:
            await db.execute(
                "UPDATE users SET noads_until = ? WHERE user_id = ?",
                (new_until, int(user_id))
            )
            await db.commit()
    except Exception:
        pass

    try:
        _user_status_cache.pop(user_id, None)
    except Exception:
        pass
    return new_until


async def get_noads_status(user_id: int):
    """Return detailed NoAds status for display.
    Returns dict with: active, paused, remaining_seconds, remaining_days,
    purchased_at, tamper_count, tamper_total_seconds, bio_ad_active."""
    await _ensure_noads_columns()
    state = await sync_noads_state(user_id)
    try:
        async with get_db_connection() as db:
            async with db.execute(
                "SELECT noads_purchased_at, bio_tamper_count, bio_tamper_total_seconds, bio_ad_active, "
                "noads_active_since, noads_remaining_seconds FROM users WHERE user_id = ?",
                (int(user_id),)
            ) as cur:
                row = await cur.fetchone()
                if row:
                    purchased_at = int(row[0] or 0)
                    tamper_count = int(row[1] or 0)
                    tamper_total = int(row[2] or 0)
                    bio_ad_active = bool(row[3] or 0)
                    active_since = int(row[4] or 0)
                    remaining = int(row[5] or 0)
                else:
                    purchased_at = tamper_count = tamper_total = 0
                    bio_ad_active = False
                    active_since = 0
                    remaining = 0
    except Exception:
        purchased_at = tamper_count = tamper_total = 0
        bio_ad_active = False
        active_since = 0
        remaining = state.get("remaining_seconds", 0)

    remaining_days = remaining // 86400 if remaining > 0 else 0
    remaining_hours = (remaining % 86400) // 3600 if remaining > 0 else 0

    return {
        "active": state.get("active", False),
        "paused": state.get("paused", False),
        "remaining_seconds": remaining,
        "remaining_days": remaining_days,
        "remaining_hours": remaining_hours,
        "purchased_at": purchased_at,
        "tamper_count": tamper_count,
        "tamper_total_seconds": tamper_total,
        "bio_ad_active": bio_ad_active,
        "active_since": active_since,
    }


# ===================== Dynamic Plan & Pricing Manager =====================

# Default plan configurations (used when DB has no override)
_DEFAULT_PLAN_CONFIGS = {
    "plus":  {"stars": 100, "enabled": True,  "name": "Plus",  "days_label": "1 oylik",  "days": 30,  "vc_bonus": 70,  "mult": 1},
    "pro":   {"stars": 250, "enabled": True,  "name": "Pro",   "days_label": "3 oylik",  "days": 90,  "vc_bonus": 250, "mult": 2},
    "max":   {"stars": 500, "enabled": True,  "name": "Max",   "days_label": "6 oylik",  "days": 180, "vc_bonus": 450, "mult": 3},
    "ultra": {"stars": 900, "enabled": True,  "name": "Ultra", "days_label": "1 yillik", "days": 365, "vc_bonus": 800, "mult": 5},
    "noads": {"stars": 50,  "enabled": True,  "name": "NoAds", "days_label": "1 oylik",  "days": 30,  "vc_bonus": 0,   "mult": 1},
}


async def get_plan_configs() -> dict:
    """Return all plan configs merged with DB overrides.
    Each plan: {key, name, days_label, days, stars, vc_bonus, mult, enabled}."""
    configs = {}
    for key, default in _DEFAULT_PLAN_CONFIGS.items():
        cfg = dict(default)
        cfg["key"] = key
        # Check DB override
        try:
            async with get_db_connection() as db:
                async with db.execute(
                    "SELECT value FROM bot_settings WHERE key = ?",
                    (f"plan_config_{key}",)
                ) as cur:
                    row = await cur.fetchone()
                    if row and row[0]:
                        import json
                        override = json.loads(row[0])
                        cfg.update(override)
        except Exception:
            pass
        configs[key] = cfg
    return configs


async def get_plan_config(plan_key: str) -> dict | None:
    """Return config for a single plan, or None if not found."""
    configs = await get_plan_configs()
    return configs.get(plan_key)


async def update_plan_config(plan_key: str, stars: int = None, enabled: bool = None):
    """Update plan config in DB. Only provided fields are changed."""
    if plan_key not in _DEFAULT_PLAN_CONFIGS:
        return False
    try:
        import json
        # Get current config
        current = await get_plan_config(plan_key)
        if not current:
            return False
        # Apply overrides
        if stars is not None:
            current["stars"] = int(stars)
        if enabled is not None:
            current["enabled"] = bool(enabled)
        # Store only the override fields in DB
        override = {}
        if stars is not None:
            override["stars"] = int(stars)
        if enabled is not None:
            override["enabled"] = bool(enabled)
        async with get_db_connection() as db:
            await db.execute(
                "INSERT INTO bot_settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = ?",
                (f"plan_config_{plan_key}", json.dumps(override), json.dumps(override))
            )
            await db.commit()
        return True
    except Exception as e:
        logger.warning(f"update_plan_config({plan_key}): {e}")
        return False


async def get_enabled_plans() -> list:
    """Return list of enabled plan configs (for purchase UI)."""
    configs = await get_plan_configs()
    return [cfg for cfg in configs.values() if cfg.get("enabled", True)]


async def get_plan_stars(plan_key: str) -> int:
    """Return current Stars price for a plan."""
    cfg = await get_plan_config(plan_key)
    if cfg:
        return int(cfg.get("stars", 0))
    return 0


async def is_plan_enabled(plan_key: str) -> bool:
    """Return True if plan is enabled for purchase."""
    cfg = await get_plan_config(plan_key)
    if cfg:
        return bool(cfg.get("enabled", True))
    return False


async def get_bio_state(user_id: int):
    """Return dict with original_bio, bio_tamper_count, bio_ad_active, and timing fields."""
    await _ensure_noads_columns()
    try:
        async with get_db_connection() as db:
            async with db.execute(
                "SELECT original_bio, bio_tamper_count, bio_ad_active, bio_ad_placed_at, bio_tamper_total_seconds FROM users WHERE user_id = ?",
                (int(user_id),)
            ) as cur:
                row = await cur.fetchone()
                if row:
                    return {
                        "original_bio": row[0] or "",
                        "bio_tamper_count": int(row[1] or 0),
                        "bio_ad_active": bool(row[2] or 0),
                        "bio_ad_placed_at": int(row[3] or 0),
                        "bio_tamper_total_seconds": int(row[4] or 0),
                    }
    except Exception:
        pass
    return {"original_bio": "", "bio_tamper_count": 0, "bio_ad_active": False,
            "bio_ad_placed_at": 0, "bio_tamper_total_seconds": 0}


async def set_original_bio(user_id: int, bio: str):
    await _ensure_noads_columns()
    try:
        async with get_db_connection() as db:
            await db.execute(
                "UPDATE users SET original_bio = ? WHERE user_id = ?",
                (bio or "", int(user_id))
            )
            await db.commit()
    except Exception as e:
        logger.warning(f"set_original_bio({user_id}): {e}")


async def set_bio_ad_active(user_id: int, active: bool):
    await _ensure_noads_columns()
    try:
        async with get_db_connection() as db:
            if active:
                now = int(time.time())
                await db.execute(
                    "UPDATE users SET bio_ad_active = 1, bio_ad_placed_at = ? WHERE user_id = ?",
                    (now, int(user_id))
                )
            else:
                await db.execute(
                    "UPDATE users SET bio_ad_active = 0 WHERE user_id = ?",
                    (int(user_id),)
                )
            await db.commit()
    except Exception as e:
        logger.warning(f"set_bio_ad_active({user_id}): {e}")


async def set_bio_ad_placed_at(user_id: int, ts: int):
    await _ensure_noads_columns()
    try:
        async with get_db_connection() as db:
            await db.execute(
                "UPDATE users SET bio_ad_placed_at = ? WHERE user_id = ?",
                (int(ts), int(user_id))
            )
            await db.commit()
    except Exception as e:
        logger.warning(f"set_bio_ad_placed_at({user_id}): {e}")


async def increment_bio_tamper(user_id: int) -> int:
    """Increment tamper count and total tamper seconds, return new count."""
    await _ensure_noads_columns()
    try:
        async with get_db_connection() as db:
            await db.execute(
                "UPDATE users SET bio_tamper_count = bio_tamper_count + 1, "
                "bio_tamper_total_seconds = bio_tamper_total_seconds + 1 WHERE user_id = ?",
                (int(user_id),)
            )
            await db.commit()
            async with db.execute(
                "SELECT bio_tamper_count FROM users WHERE user_id = ?", (int(user_id),)
            ) as cur:
                row = await cur.fetchone()
                return int(row[0]) if row else 1
    except Exception as e:
        logger.warning(f"increment_bio_tamper({user_id}): {e}")
        return 0


async def reset_bio_tamper(user_id: int):
    await _ensure_noads_columns()
    try:
        async with get_db_connection() as db:
            await db.execute(
                "UPDATE users SET bio_tamper_count = 0 WHERE user_id = ?", (int(user_id),)
            )
            await db.commit()
    except Exception:
        pass


# ===================== Weather prefs =====================

async def _ensure_weather_table():
    async with get_db_connection() as db:
        await db.execute('''
            CREATE TABLE IF NOT EXISTS user_weather_prefs (
                user_id BIGINT PRIMARY KEY,
                city_name VARCHAR(64) DEFAULT 'Toshkent',
                lat FLOAT DEFAULT 41.2995,
                lon FLOAT DEFAULT 69.2401,
                daily_alert INT DEFAULT 0,
                last_alert_date VARCHAR(10) DEFAULT ''
            )
        ''')
        await db.commit()


async def get_weather_prefs(user_id: int):
    await _ensure_weather_table()
    async with get_db_connection() as db:
        async with db.execute('''
            SELECT city_name, lat, lon, daily_alert, last_alert_date
            FROM user_weather_prefs WHERE user_id = ?
        ''', (int(user_id),)) as cur:
            r = await cur.fetchone()
            if r:
                return {"city_name": r[0], "lat": float(r[1]), "lon": float(r[2]),
                        "daily_alert": int(r[3] or 0), "last_alert_date": r[4] or ""}
    return {"city_name": "Toshkent", "lat": 41.2995, "lon": 69.2401,
            "daily_alert": 0, "last_alert_date": ""}


async def set_weather_prefs(user_id: int, city_name: str, lat: float, lon: float):
    await _ensure_weather_table()
    async with get_db_connection() as db:
        await db.execute('''
            INSERT INTO user_weather_prefs (user_id, city_name, lat, lon)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET city_name = ?, lat = ?, lon = ?
        ''', (int(user_id), city_name[:64], float(lat), float(lon),
              city_name[:64], float(lat), float(lon)))
        await db.commit()


async def set_weather_daily_alert(user_id: int, enabled: int):
    await _ensure_weather_table()
    async with get_db_connection() as db:
        await db.execute('''
            INSERT INTO user_weather_prefs (user_id, daily_alert)
            VALUES (?, ?)
            ON CONFLICT(user_id) DO UPDATE SET daily_alert = ?
        ''', (int(user_id), int(enabled), int(enabled)))
        await db.commit()


async def set_weather_last_alert(user_id: int, date_str: str):
    await _ensure_weather_table()
    async with get_db_connection() as db:
        await db.execute(
            "UPDATE user_weather_prefs SET last_alert_date = ? WHERE user_id = ?",
            (date_str, int(user_id))
        )
        await db.commit()


async def get_weather_alert_users():
    await _ensure_weather_table()
    async with get_db_connection() as db:
        async with db.execute('''
            SELECT user_id, city_name, lat, lon, last_alert_date
            FROM user_weather_prefs WHERE daily_alert = 1
        ''') as cur:
            return [{"user_id": r[0], "city_name": r[1], "lat": float(r[2]),
                     "lon": float(r[3]), "last_alert_date": r[4] or ""} for r in await cur.fetchall()]


# ===================== AI Support (trust score + usage) =====================

async def _ensure_ai_tables():
    async with get_db_connection() as db:
        await db.execute('''
            CREATE TABLE IF NOT EXISTS user_ai_usage (
                user_id BIGINT PRIMARY KEY,
                usage_date VARCHAR(10) DEFAULT '',
                count INT DEFAULT 0,
                profanity_warnings INT DEFAULT 0,
                offtopic_streak INT DEFAULT 0
            )
        ''')
        try:
            await db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS trust_score INT DEFAULT 50")
        except Exception:
            pass
        await db.commit()


async def get_trust_score(user_id: int) -> int:
    await _ensure_ai_tables()
    async with get_db_connection() as db:
        async with db.execute("SELECT trust_score FROM users WHERE user_id = ?", (int(user_id),)) as cur:
            r = await cur.fetchone()
            if r and r[0] is not None:
                return max(0, min(100, int(r[0])))
    return 50


async def adjust_trust_score(user_id: int, delta: int) -> int:
    await _ensure_ai_tables()
    async with get_db_connection() as db:
        await db.execute('''
            INSERT INTO users (user_id, trust_score) VALUES (?, ?)
            ON CONFLICT(user_id) DO UPDATE SET trust_score = ?
        ''', (int(user_id), 50 + delta, 50 + delta))
        await db.commit()
    # ensure clamped value stored
    cur = await get_trust_score(user_id)
    if cur != 50 + delta:
        async with get_db_connection() as db:
            await db.execute("UPDATE users SET trust_score = ? WHERE user_id = ?", (cur, int(user_id)))
            await db.commit()
    return cur


async def _bump_trust(user_id: int, delta: int):
    score = await get_trust_score(user_id)
    new = max(0, min(100, score + delta))
    await _ensure_ai_tables()
    now = int(__import__("time").time())
    async with get_db_connection() as db:
        cur = await db.execute(
            "UPDATE users SET trust_score = ? WHERE user_id = ?", (new, int(user_id))
        )
        if getattr(cur, "rowcount", 0) in (0, -1):
            try:
                await db.execute(
                    "INSERT INTO users (user_id, joined_date, last_seen, trust_score) VALUES (?, ?, ?, ?)",
                    (int(user_id), now, now, new)
                )
            except Exception:
                pass
        await db.commit()
    return new


async def get_ai_usage(user_id: int):
    await _ensure_ai_tables()
    today = __import__("datetime").datetime.now().strftime("%Y-%m-%d")
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT usage_date, count, profanity_warnings, offtopic_streak FROM user_ai_usage WHERE user_id = ?",
            (int(user_id),)
        ) as cur:
            r = await cur.fetchone()
            if not r:
                return {"usage_date": today, "count": 0, "profanity_warnings": 0, "offtopic_streak": 0}
            return {"usage_date": r[0], "count": int(r[1] or 0),
                    "profanity_warnings": int(r[2] or 0), "offtopic_streak": int(r[3] or 0)}


async def ai_usage_increment(user_id: int) -> int:
    """Increment today's message count (resets on new day). Returns new count."""
    await _ensure_ai_tables()
    today = __import__("datetime").datetime.now().strftime("%Y-%m-%d")
    usage = await get_ai_usage(user_id)
    if usage["usage_date"] != today:
        count = 1
    else:
        count = usage["count"] + 1
    async with get_db_connection() as db:
        await db.execute('''
            INSERT INTO user_ai_usage (user_id, usage_date, count, profanity_warnings, offtopic_streak)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET usage_date = ?, count = ?, profanity_warnings = ?, offtopic_streak = ?
        ''', (int(user_id), today, count, usage["profanity_warnings"], usage["offtopic_streak"],
              today, count, usage["profanity_warnings"], usage["offtopic_streak"]))
        await db.commit()
    return count


async def ai_usage_bump_profanity(user_id: int) -> int:
    await _ensure_ai_tables()
    usage = await get_ai_usage(user_id)
    warnings = usage["profanity_warnings"] + 1
    async with get_db_connection() as db:
        await db.execute(
            "UPDATE user_ai_usage SET profanity_warnings = ? WHERE user_id = ?",
            (warnings, int(user_id))
        )
        await db.commit()
    return warnings


async def ai_usage_bump_offtopic(user_id: int) -> int:
    await _ensure_ai_tables()
    usage = await get_ai_usage(user_id)
    streak = usage["offtopic_streak"] + 1
    async with get_db_connection() as db:
        await db.execute(
            "UPDATE user_ai_usage SET offtopic_streak = ? WHERE user_id = ?",
            (streak, int(user_id))
        )
        await db.commit()
    return streak


async def ai_usage_reset_offtopic(user_id: int):
    await _ensure_ai_tables()
    async with get_db_connection() as db:
        await db.execute(
            "UPDATE user_ai_usage SET offtopic_streak = 0 WHERE user_id = ?",
            (int(user_id),)
        )
        await db.commit()


# ---- AI feedback count + trust badge ----

async def _ensure_feedback_count_column():
    await _ensure_ai_tables()
    async with get_db_connection() as db:
        try:
            await db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS feedback_count INT DEFAULT 0")
        except Exception:
            pass
        await db.commit()


async def get_feedback_count(user_id: int) -> int:
    await _ensure_feedback_count_column()
    async with get_db_connection() as db:
        async with db.execute("SELECT feedback_count FROM users WHERE user_id = ?", (int(user_id),)) as cur:
            r = await cur.fetchone()
            return int(r[0]) if r and r[0] is not None else 0


async def bump_feedback_count(user_id: int) -> int:
    await _ensure_feedback_count_column()
    now = int(__import__("time").time())
    async with get_db_connection() as db:
        cur = await db.execute(
            "UPDATE users SET feedback_count = COALESCE(feedback_count,0) + 1 WHERE user_id = ?",
            (int(user_id),)
        )
        if getattr(cur, "rowcount", 0) in (0, -1):
            # row may not exist yet — try insert with required cols
            try:
                await db.execute(
                    "INSERT INTO users (user_id, joined_date, last_seen, feedback_count) VALUES (?, ?, ?, 1)",
                    (int(user_id), now, now)
                )
            except Exception:
                pass
        await db.commit()
    return await get_feedback_count(user_id)


def get_user_trust_badge(trust_score: int, feedback_count: int) -> str:
    if feedback_count >= 10:
        return "🦅 Lochin ko'z"
    if trust_score >= 85:
        return "🛡 Ishonchli Hamkor"
    if trust_score >= 65:
        return "⭐ Faol Foydalanuvchi"
    if trust_score >= 35:
        return "🔹 Oddiy"
    return "⚠️ Past ishonch"


# ===================== Auto-Secretary (Avto-kotib) =====================

async def _ensure_auto_secretary_tables():
    async with get_db_connection() as db:
        await db.execute('''
            CREATE TABLE IF NOT EXISTS user_auto_secretary (
                user_id BIGINT PRIMARY KEY,
                is_enabled INTEGER DEFAULT 0,
                reply_text TEXT DEFAULT '',
                entities_json TEXT DEFAULT '[]',
                cooldown_hours INTEGER DEFAULT 6
            )
        ''')
        await db.execute('''
            CREATE TABLE IF NOT EXISTS auto_secretary_logs (
                owner_id BIGINT NOT NULL,
                sender_id BIGINT NOT NULL,
                last_replied_at BIGINT NOT NULL,
                PRIMARY KEY (owner_id, sender_id)
            )
        ''')
        await db.commit()


async def get_auto_secretary_settings(user_id: int):
    await _ensure_auto_secretary_tables()
    async with get_db_connection() as db:
        async with db.execute('''
            SELECT is_enabled, reply_text, entities_json, cooldown_hours
            FROM user_auto_secretary WHERE user_id = ?
        ''', (int(user_id),)) as cur:
            r = await cur.fetchone()
            if not r:
                return {"is_enabled": 0, "reply_text": "", "entities_json": "[]", "cooldown_hours": 6}
            return {"is_enabled": int(r[0]), "reply_text": r[1] or "", 
                    "entities_json": r[2] or "[]", "cooldown_hours": int(r[3] or 6)}


async def set_auto_secretary_enabled(user_id: int, enabled: bool):
    await _ensure_auto_secretary_tables()
    async with get_db_connection() as db:
        await db.execute('''
            INSERT INTO user_auto_secretary (user_id, is_enabled)
            VALUES (?, ?)
            ON CONFLICT(user_id) DO UPDATE SET is_enabled = ?
        ''', (int(user_id), 1 if enabled else 0, 1 if enabled else 0))
        await db.commit()


async def set_auto_secretary_message(user_id: int, reply_text: str, entities_json: str):
    await _ensure_auto_secretary_tables()
    async with get_db_connection() as db:
        await db.execute('''
            INSERT INTO user_auto_secretary (user_id, reply_text, entities_json, is_enabled)
            VALUES (?, ?, ?, 1)
            ON CONFLICT(user_id) DO UPDATE SET reply_text = ?, entities_json = ?, is_enabled = 1
        ''', (int(user_id), reply_text, entities_json, reply_text, entities_json))
        await db.commit()


async def set_auto_secretary_cooldown(user_id: int, hours: int):
    await _ensure_auto_secretary_tables()
    async with get_db_connection() as db:
        await db.execute('''
            INSERT INTO user_auto_secretary (user_id, cooldown_hours)
            VALUES (?, ?)
            ON CONFLICT(user_id) DO UPDATE SET cooldown_hours = ?
        ''', (int(user_id), int(hours), int(hours)))
        await db.commit()


async def clear_auto_secretary_message(user_id: int):
    await _ensure_auto_secretary_tables()
    async with get_db_connection() as db:
        await db.execute('''
            UPDATE user_auto_secretary SET reply_text = '', entities_json = '[]', is_enabled = 0
            WHERE user_id = ?
        ''', (int(user_id),))
        await db.commit()


async def check_auto_secretary_cooldown(owner_id: int, sender_id: int, cooldown_hours: int) -> bool:
    await _ensure_auto_secretary_tables()
    now = int(__import__("time").time())
    async with get_db_connection() as db:
        async with db.execute('''
            SELECT last_replied_at FROM auto_secretary_logs
            WHERE owner_id = ? AND sender_id = ?
        ''', (int(owner_id), int(sender_id))) as cur:
            r = await cur.fetchone()
            if not r:
                return True
            last_replied = int(r[0])
            return (now - last_replied) >= (cooldown_hours * 3600)


async def update_auto_secretary_log(owner_id: int, sender_id: int):
    await _ensure_auto_secretary_tables()
    now = int(__import__("time").time())
    async with get_db_connection() as db:
        await db.execute('''
            INSERT INTO auto_secretary_logs (owner_id, sender_id, last_replied_at)
            VALUES (?, ?, ?)
            ON CONFLICT(owner_id, sender_id) DO UPDATE SET last_replied_at = ?
        ''', (int(owner_id), int(sender_id), now, now))
        await db.commit()


# ===================== Free Trial System =====================

async def get_free_trial_enabled() -> bool:
    """Get free trial enabled status from bot_settings."""
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT value FROM bot_settings WHERE key = ?",
            ("free_trial_enabled",)
        ) as cursor:
            row = await cursor.fetchone()
            if row and row[0]:
                return row[0].strip().lower() in ("1", "true", "yes", "on")
            return True  # Default enabled


async def set_free_trial_enabled(enabled: bool) -> None:
    """Set free trial enabled status in bot_settings."""
    async with get_db_connection() as db:
        val = "1" if enabled else "0"
        await db.execute(
            "INSERT INTO bot_settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = ?",
            ("free_trial_enabled", val, val)
        )
        await db.commit()


async def get_free_trial_days() -> int:
    """Get free trial days from bot_settings."""
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT value FROM bot_settings WHERE key = ?",
            ("free_trial_days",)
        ) as cursor:
            row = await cursor.fetchone()
            if row and row[0]:
                try:
                    return int(row[0])
                except ValueError:
                    pass
            return 3  # Default 3 days


async def set_free_trial_days(days: int) -> None:
    """Set free trial days in bot_settings."""
    async with get_db_connection() as db:
        await db.execute(
            "INSERT INTO bot_settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = ?",
            ("free_trial_days", str(days), str(days))
        )
        await db.commit()


async def is_active_free_trial(user_id: int) -> bool:
    """Check if user has an active free trial."""
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT is_trial, expiry_date FROM users WHERE user_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                return False
            is_trial = bool(row[0]) if row[0] is not None else False
            expiry_date = row[1] if len(row) > 1 else None
            if not is_trial or not expiry_date:
                return False
            now = int(__import__("time").time())
            return expiry_date > now


async def try_grant_one_time_trial(user_id: int) -> int:
    """
    Try to grant one-time free trial to user.
    Returns number of days granted (0 if not granted).
    """
    from config import is_admin, is_owner
    
    # Check if free trial is enabled
    if not await get_free_trial_enabled():
        return 0
    
    # Check if user is admin/owner
    if await is_admin(user_id) or await is_owner(user_id):
        return 0
    
    async with get_db_connection() as db:
        # Check if trial already used
        async with db.execute(
            "SELECT trial_used, plan_tier, expiry_date FROM users WHERE user_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                return 0
            
            trial_used = bool(row[0]) if row[0] is not None else False
            plan_tier = row[1] if len(row) > 1 else "none"
            expiry_date = row[2] if len(row) > 2 else None
            
            # If trial already used, never grant again
            if trial_used:
                return 0
            
            # If user has active paid plan, don't grant trial
            now = int(__import__("time").time())
            if plan_tier != "none" and expiry_date and expiry_date > now:
                return 0
        
        # Grant trial
        trial_days = await get_free_trial_days()
        expires_at = now + (trial_days * 86400)
        
        await db.execute('''
            UPDATE users
            SET trial_used = 1, is_trial = 1, plan_tier = 'trial', expiry_date = ?
            WHERE user_id = ?
        ''', (expires_at, user_id))
        await db.commit()
        
        return trial_days


async def get_bot_setting(key: str, default: str = "") -> str:
    """Get a bot setting value by key."""
    async with get_db_connection() as db:
        async with db.execute(
            "SELECT value FROM bot_settings WHERE key = ?",
            (key,)
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else default


async def set_bot_setting(key: str, value: str) -> None:
    """Set a bot setting value by key."""
    async with get_db_connection() as db:
        await db.execute(
            "INSERT INTO bot_settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = ?",
            (key, value, value)
        )
        await db.commit()


# ===================== VentoTV live channels =====================

# Real open HLS channels — modern, entertaining Uzbekistan TV + international feeds
VENTOTV_SEED_CHANNELS = [
    # (name, category, stream_url, logo_emoji, sort_order)
    # 🇺🇿 O'zbekiston — ko'ngilochar & umumiy
    ("Sevimli TV", "O'zbekiston", "https://stream8.cinerama.uz/1017/tracks-v1a1/playlist.m3u8", "❤️", 1),
    ("Zo'r TV", "O'zbekiston", "https://stream8.cinerama.uz/1016/tracks-v1a1/mono.m3u8", "✨", 2),
    ("Milliy TV", "O'zbekiston", "http://milliy.tv/hls/index.m3u8", "📰", 3),
    ("BIZ TV", "O'zbekiston", "https://fl.biztv.media/biz_tv_720_36367652424234562245/playlist.m3u8", "📺", 4),
    # 🎬 Kino & ko'ngilochar
    ("BIZ Cinema", "Kino & Ko'ngilochar", "https://fl.biztv.media/cinema_720_EMfSyXgoRdiIHgldXTZICucKTIeCKO/index.m3u8", "🎬", 5),
    ("Kinoteatr", "Kino & Ko'ngilochar", "http://185.121.1.163:8083/Kinoteatr/index.m3u8", "🍿", 6),
    ("MiMi TV (Bolalar)", "Kino & Ko'ngilochar", "https://fl.biztv.media/MiMiTV_720/playlist.m3u8", "🧸", 7),
    # 🎵 Musiqa
    ("FTV", "Musiqa", "https://stream8.cinerama.uz/1018/playlist.m3u8", "🎵", 8),
    ("BIZ Music", "Musiqa", "https://fl.biztv.media/music_720_73026269529687735399/index.m3u8", "🎶", 9),
    # 📰 Yangiliklar
    ("O'zbekiston 24", "Yangiliklar", "https://stream8.cinerama.uz/1002/tracks-v1a1/playlist.m3u8", "🗞", 10),
    # ⚽ Sport
    ("Sport TV", "Sport", "https://stream8.cinerama.uz/1004/tracks-v1a1/playlist.m3u8", "⚽", 11),
    # Jahon
    ("Al Jazeera English", "Jahon", "https://live-hls-web-aje.getaj.net/AJE/index.m3u8", "🌍", 12),
    ("France 24", "Jahon", "https://live.france24.com/hls/live/2031088/F24_EN_HI_HLS/master.m3u8", "🇫🇷", 13),
    ("DW News", "Jahon", "https://dwamdstream102.akamaized.net/hls/live/2015520/dwstream102/index.m3u8", "🇩🇪", 14),
    ("NASA TV", "Jahon", "https://ntv1.akamaized.net/hls/live/2014071/NASA-NTV1-HLS/master.m3u8", "🚀", 15),
    ("Al Zahra TV", "Jahon", "https://live.al-zahratv.com/live/playlist.m3u8", "🕌", 16),
]

# Legacy/old channels — purged on startup, never re-seeded
VENTOTV_LEGACY_NAMES = ["Navo", "Yoshlar", "Mahalla", "Madaniyat", "O'zbekiston tarixi", "Milliy", "MiMi TV"]

# Dead placeholder/test streams from the old seed — purge on ensure
VENTOTV_DEAD_URLS = [
    "https://test-streams.mux.dev/x36xhzz/x36xhzz.m3u8",
    "https://cph-p2p-msl.akamaized.net/hls/live/2000341/test/master.m3u8",
    "https://bitdash-a.akamaihd.net/content/sintel/hls/playlist.m3u8",
    "https://test-streams.mux.dev/pts_shift/master.m3u8",
    "https://demo.unified-streaming.com/k8s/features/stable/video/tears-of-steel/tears-of-steel.ism/.m3u8",
    "https://devstreaming-cdn.apple.com/videos/streaming/examples/img_bipbop_adv_example_fmp4/master.m3u8",
    "https://devstreaming-cdn.apple.com/videos/streaming/examples/img_bipbop_adv_example_hevc/master.m3u8",
    # superseded seed URLs (replaced by updated catalog above)
    "https://fl.biztv.media/biz_tv_720_uni8jhub4h8fub4idejswh8dh3j94finbu4nidj39inwsj92in3d/index.m3u8",
    "https://fl.biztv.media/music_720_QAKpGmVUjaPApCNjpsgBxrdqNihAkl/index.m3u8",
]


async def _ensure_ventotv_channels():
    """Create ventotv_channels table and seed starter catalog if empty."""
    try:
        async with get_db_connection() as db:
            await db.execute('''
                CREATE TABLE IF NOT EXISTS ventotv_channels (
                    id BIGSERIAL PRIMARY KEY,
                    name TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'Jahon',
                    stream_url TEXT NOT NULL,
                    logo_emoji TEXT DEFAULT '📺',
                    is_active INTEGER DEFAULT 1,
                    sort_order INTEGER DEFAULT 0
                )
            ''')
            await db.commit()
            # Purge dead placeholder streams + legacy/old channels
            for dead in VENTOTV_DEAD_URLS:
                await db.execute("DELETE FROM ventotv_channels WHERE stream_url = ?", (dead,))
            for legacy in VENTOTV_LEGACY_NAMES:
                await db.execute("DELETE FROM ventotv_channels WHERE name = ?", (legacy,))
            await db.commit()
            # Existing stream_urls for dedupe
            async with db.execute("SELECT stream_url FROM ventotv_channels") as cur:
                existing = {r[0] for r in await cur.fetchall()}
            added = 0
            for name, category, url, emoji, order in VENTOTV_SEED_CHANNELS:
                if url in existing:
                    continue
                await db.execute(
                    "INSERT INTO ventotv_channels (name, category, stream_url, logo_emoji, is_active, sort_order) VALUES (?, ?, ?, ?, 1, ?)",
                    (name, category, url, emoji, order),
                )
                added += 1
            if added:
                await db.commit()
                logger.info(f"VentoTV: seeded {added} starter channels")
    except Exception as e:
        logger.warning(f"_ensure_ventotv_channels failed: {e}")


async def get_ventotv_channels(active_only: bool = True) -> list:
    await _ensure_ventotv_channels()
    try:
        async with get_db_connection() as db:
            sql = "SELECT id, name, category, stream_url, logo_emoji, is_active, sort_order FROM ventotv_channels"
            if active_only:
                sql += " WHERE is_active = 1"
            sql += " ORDER BY sort_order ASC, id ASC"
            async with db.execute(sql) as cur:
                rows = await cur.fetchall()
            return [
                {
                    "id": int(r[0]),
                    "name": r[1],
                    "category": r[2],
                    "stream_url": r[3],
                    "logo_emoji": r[4] or "📺",
                    "is_active": bool(r[5]),
                    "sort_order": int(r[6] or 0),
                }
                for r in rows
            ]
    except Exception as e:
        logger.warning(f"get_ventotv_channels failed: {e}")
        return []


async def get_ventotv_channel(channel_id: int) -> Optional[dict]:
    await _ensure_ventotv_channels()
    try:
        async with get_db_connection() as db:
            async with db.execute(
                "SELECT id, name, category, stream_url, logo_emoji, is_active, sort_order FROM ventotv_channels WHERE id = ?",
                (int(channel_id),)
            ) as cur:
                r = await cur.fetchone()
            if not r:
                return None
            return {
                "id": int(r[0]),
                "name": r[1],
                "category": r[2],
                "stream_url": r[3],
                "logo_emoji": r[4] or "📺",
                "is_active": bool(r[5]),
                "sort_order": int(r[6] or 0),
            }
    except Exception as e:
        logger.warning(f"get_ventotv_channel failed: {e}")
        return None


async def add_ventotv_channel(name: str, category: str, stream_url: str, logo_emoji: str = "📺", sort_order: int = 0) -> Optional[int]:
    await _ensure_ventotv_channels()
    try:
        async with get_db_connection() as db:
            async with db.execute(
                "INSERT INTO ventotv_channels (name, category, stream_url, logo_emoji, is_active, sort_order) VALUES (?, ?, ?, ?, 1, ?) RETURNING id",
                (name, category, stream_url, logo_emoji, int(sort_order)),
            ) as cur:
                row = await cur.fetchone()
            await db.commit()
            return int(row[0]) if row else None
    except Exception as e:
        logger.warning(f"add_ventotv_channel failed: {e}")
        return None


async def set_ventotv_channel_active(channel_id: int, is_active: bool) -> bool:
    await _ensure_ventotv_channels()
    try:
        async with get_db_connection() as db:
            await db.execute(
                "UPDATE ventotv_channels SET is_active = ? WHERE id = ?",
                (1 if is_active else 0, int(channel_id)),
            )
            await db.commit()
        return True
    except Exception as e:
        logger.warning(f"set_ventotv_channel_active failed: {e}")
        return False


async def delete_ventotv_channel(channel_id: int) -> bool:
    await _ensure_ventotv_channels()
    try:
        async with get_db_connection() as db:
            await db.execute("DELETE FROM ventotv_channels WHERE id = ?", (int(channel_id),))
            await db.commit()
        return True
    except Exception as e:
        logger.warning(f"delete_ventotv_channel failed: {e}")
        return False


# ===================== VentoTV 24/7 virtual channel playlist =====================

async def _ensure_ventotv_playlist():
    """Create ventotv_playlist table for the 24/7 YouTube virtual channel."""
    try:
        async with get_db_connection() as db:
            await db.execute('''
                CREATE TABLE IF NOT EXISTS ventotv_playlist (
                    id BIGSERIAL PRIMARY KEY,
                    title TEXT NOT NULL,
                    youtube_url TEXT NOT NULL,
                    duration_sec INTEGER DEFAULT 0,
                    sort_order INTEGER DEFAULT 0,
                    is_active INTEGER DEFAULT 1,
                    added_at BIGINT DEFAULT 0
                )
            ''')
            await db.commit()
    except Exception as e:
        logger.warning(f"_ensure_ventotv_playlist failed: {e}")


async def get_ventotv_playlist(active_only: bool = True) -> list:
    await _ensure_ventotv_playlist()
    try:
        async with get_db_connection() as db:
            sql = "SELECT id, title, youtube_url, duration_sec, sort_order, is_active, added_at FROM ventotv_playlist"
            if active_only:
                sql += " WHERE is_active = 1"
            sql += " ORDER BY sort_order ASC, id ASC"
            async with db.execute(sql) as cur:
                rows = await cur.fetchall()
            return [
                {
                    "id": int(r[0]),
                    "title": r[1],
                    "youtube_url": r[2],
                    "duration_sec": int(r[3] or 0),
                    "sort_order": int(r[4] or 0),
                    "is_active": bool(r[5]),
                    "added_at": int(r[6] or 0),
                }
                for r in rows
            ]
    except Exception as e:
        logger.warning(f"get_ventotv_playlist failed: {e}")
        return []


async def add_ventotv_playlist_item(title: str, youtube_url: str, duration_sec: int = 0) -> Optional[int]:
    await _ensure_ventotv_playlist()
    try:
        async with get_db_connection() as db:
            async with db.execute("SELECT COALESCE(MAX(sort_order), 0) + 1 FROM ventotv_playlist") as cur:
                row = await cur.fetchone()
            nxt = int(row[0]) if row else 1
            import time as _time
            async with db.execute(
                "INSERT INTO ventotv_playlist (title, youtube_url, duration_sec, sort_order, is_active, added_at) VALUES (?, ?, ?, ?, 1, ?) RETURNING id",
                (title, youtube_url, int(duration_sec or 0), nxt, int(_time.time())),
            ) as cur:
                row = await cur.fetchone()
            await db.commit()
            return int(row[0]) if row else None
    except Exception as e:
        logger.warning(f"add_ventotv_playlist_item failed: {e}")
        return None


async def set_ventotv_playlist_active(item_id: int, is_active: bool) -> bool:
    await _ensure_ventotv_playlist()
    try:
        async with get_db_connection() as db:
            await db.execute(
                "UPDATE ventotv_playlist SET is_active = ? WHERE id = ?",
                (1 if is_active else 0, int(item_id)),
            )
            await db.commit()
        return True
    except Exception as e:
        logger.warning(f"set_ventotv_playlist_active failed: {e}")
        return False


async def delete_ventotv_playlist_item(item_id: int) -> bool:
    await _ensure_ventotv_playlist()
    try:
        async with get_db_connection() as db:
            await db.execute("DELETE FROM ventotv_playlist WHERE id = ?", (int(item_id),))
            await db.commit()
        return True
    except Exception as e:
        logger.warning(f"delete_ventotv_playlist_item failed: {e}")
        return False


async def move_ventotv_playlist_item(item_id: int, direction: int) -> bool:
    """Swap sort_order with neighbour. direction: -1 up, +1 down."""
    await _ensure_ventotv_playlist()
    try:
        async with get_db_connection() as db:
            async with db.execute(
                "SELECT id, sort_order FROM ventotv_playlist WHERE id = ?", (int(item_id),)
            ) as cur:
                row = await cur.fetchone()
            if not row:
                return False
            cur_order = int(row[1] or 0)
            async with db.execute(
                "SELECT id, sort_order FROM ventotv_playlist WHERE sort_order {} ? ORDER BY sort_order {} LIMIT 1".format(
                    "<" if direction < 0 else ">", "DESC" if direction < 0 else "ASC"
                ),
                (cur_order,),
            ) as cur:
                neighbour = await cur.fetchone()
            if not neighbour:
                return False
            await db.execute(
                "UPDATE ventotv_playlist SET sort_order = ? WHERE id = ?", (int(neighbour[1]), int(item_id),)
            )
            await db.execute(
                "UPDATE ventotv_playlist SET sort_order = ? WHERE id = ?", (cur_order, int(neighbour[0]),)
            )
            await db.commit()
        return True
    except Exception as e:
        logger.warning(f"move_ventotv_playlist_item failed: {e}")
        return False


# ===================== VentoTV EPG + reminders =====================

async def _ensure_ventotv_epg():
    """Create ventotv_epg + ventotv_reminders tables."""
    try:
        async with get_db_connection() as db:
            await db.execute('''
                CREATE TABLE IF NOT EXISTS ventotv_epg (
                    id BIGSERIAL PRIMARY KEY,
                    channel_id BIGINT NOT NULL,
                    program_date TEXT NOT NULL,
                    start_time TEXT NOT NULL,
                    end_time TEXT NOT NULL,
                    title TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    source TEXT DEFAULT 'xmltv',
                    UNIQUE(channel_id, program_date, start_time)
                )
            ''')
            await db.execute('''
                CREATE TABLE IF NOT EXISTS ventotv_reminders (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    channel_id BIGINT NOT NULL,
                    channel_name TEXT NOT NULL,
                    program_title TEXT NOT NULL,
                    start_ts BIGINT NOT NULL,
                    notified INTEGER DEFAULT 0,
                    UNIQUE(user_id, channel_id, start_ts)
                )
            ''')
            await db.commit()
    except Exception as e:
        logger.warning(f"_ensure_ventotv_epg failed: {e}")


async def upsert_ventotv_epg(channel_id: int, program_date: str, start_time: str,
                             end_time: str, title: str, description: str = "", source: str = "xmltv") -> bool:
    await _ensure_ventotv_epg()
    try:
        async with get_db_connection() as db:
            await db.execute(
                "INSERT INTO ventotv_epg (channel_id, program_date, start_time, end_time, title, description, source) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(channel_id, program_date, start_time) DO UPDATE SET "
                "end_time = EXCLUDED.end_time, title = EXCLUDED.title, description = EXCLUDED.description",
                (int(channel_id), program_date, start_time, end_time, title[:200], description[:500], source),
            )
            await db.commit()
        return True
    except Exception as e:
        logger.warning(f"upsert_ventotv_epg failed: {e}")
        return False


async def get_ventotv_epg_for_date(channel_id: int, program_date: str) -> list:
    """program_date: 'YYYY-MM-DD' (Tashkent). Returns ordered schedule."""
    await _ensure_ventotv_epg()
    try:
        async with get_db_connection() as db:
            async with db.execute(
                "SELECT id, channel_id, program_date, start_time, end_time, title, description, source "
                "FROM ventotv_epg WHERE channel_id = ? AND program_date = ? ORDER BY start_time ASC",
                (int(channel_id), program_date),
            ) as cur:
                rows = await cur.fetchall()
            return [
                {
                    "id": int(r[0]), "channel_id": int(r[1]), "program_date": r[2],
                    "start_time": r[3], "end_time": r[4], "title": r[5],
                    "description": r[6] or "", "source": r[7] or "xmltv",
                }
                for r in rows
            ]
    except Exception as e:
        logger.warning(f"get_ventotv_epg_for_date failed: {e}")
        return []


async def clear_ventotv_epg_for_channel(channel_id: int, program_date: str) -> bool:
    await _ensure_ventotv_epg()
    try:
        async with get_db_connection() as db:
            await db.execute(
                "DELETE FROM ventotv_epg WHERE channel_id = ? AND program_date = ?",
                (int(channel_id), program_date),
            )
            await db.commit()
        return True
    except Exception as e:
        logger.warning(f"clear_ventotv_epg_for_channel failed: {e}")
        return False


async def add_ventotv_reminder(user_id: int, channel_id: int, channel_name: str,
                               program_title: str, start_ts: int) -> bool:
    """Add reminder; returns True if newly added, False if duplicate."""
    await _ensure_ventotv_epg()
    try:
        async with get_db_connection() as db:
            async with db.execute(
                "INSERT INTO ventotv_reminders (user_id, channel_id, channel_name, program_title, start_ts, notified) "
                "VALUES (?, ?, ?, ?, ?, 0) ON CONFLICT(user_id, channel_id, start_ts) DO NOTHING RETURNING id",
                (int(user_id), int(channel_id), channel_name[:120], program_title[:200], int(start_ts)),
            ) as cur:
                row = await cur.fetchone()
            await db.commit()
            return row is not None
    except Exception as e:
        logger.warning(f"add_ventotv_reminder failed: {e}")
        return False


async def remove_ventotv_reminder(user_id: int, channel_id: int, start_ts: int) -> bool:
    await _ensure_ventotv_epg()
    try:
        async with get_db_connection() as db:
            await db.execute(
                "DELETE FROM ventotv_reminders WHERE user_id = ? AND channel_id = ? AND start_ts = ?",
                (int(user_id), int(channel_id), int(start_ts)),
            )
            await db.commit()
        return True
    except Exception as e:
        logger.warning(f"remove_ventotv_reminder failed: {e}")
        return False


async def has_ventotv_reminder(user_id: int, channel_id: int, start_ts: int) -> bool:
    await _ensure_ventotv_epg()
    try:
        async with get_db_connection() as db:
            async with db.execute(
                "SELECT 1 FROM ventotv_reminders WHERE user_id = ? AND channel_id = ? AND start_ts = ? LIMIT 1",
                (int(user_id), int(channel_id), int(start_ts)),
            ) as cur:
                return await cur.fetchone() is not None
    except Exception as e:
        logger.warning(f"has_ventotv_reminder failed: {e}")
        return False


async def get_pending_ventotv_reminders(now_ts: int, window_before: int = 120, window_after: int = 300) -> list:
    """Reminders due: start_ts - window_before <= now <= start_ts + window_after, not yet notified."""
    await _ensure_ventotv_epg()
    try:
        async with get_db_connection() as db:
            async with db.execute(
                "SELECT id, user_id, channel_id, channel_name, program_title, start_ts "
                "FROM ventotv_reminders WHERE notified = 0 AND start_ts - ? <= ? AND ? <= start_ts + ?",
                (int(window_before), int(now_ts), int(now_ts), int(window_after)),
            ) as cur:
                rows = await cur.fetchall()
            return [
                {"id": int(r[0]), "user_id": int(r[1]), "channel_id": int(r[2]),
                 "channel_name": r[3], "program_title": r[4], "start_ts": int(r[5])}
                for r in rows
            ]
    except Exception as e:
        logger.warning(f"get_pending_ventotv_reminders failed: {e}")
        return []


async def mark_ventotv_reminder_notified(reminder_id: int) -> bool:
    await _ensure_ventotv_epg()
    try:
        async with get_db_connection() as db:
            await db.execute("UPDATE ventotv_reminders SET notified = 1 WHERE id = ?", (int(reminder_id),))
            await db.commit()
        return True
    except Exception as e:
        logger.warning(f"mark_ventotv_reminder_notified failed: {e}")
        return False

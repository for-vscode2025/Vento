import asyncpg
import random
import string
from contextlib import asynccontextmanager
import os
import asyncio
import logging
import time

logger = logging.getLogger(__name__)

DATABASE_URL = os.getenv("DATABASE_URL", "")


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
db_pool_lock = asyncio.Lock()

async def init_pool():
    global db_pool
    async with db_pool_lock:
        if db_pool is None:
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
    global db_pool
    if db_pool is None:
        await init_pool()

    conn = await db_pool.acquire()
    safe_conn = SafeDatabaseConnection(conn)
    try:
        yield safe_conn
    finally:
        await db_pool.release(conn)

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
            "INSERT INTO users (user_id, expiry_date, joined_date, last_seen, warned, username, first_name, is_active) "
            "VALUES ($1, $2, $3, $4, 0, NULL, NULL, 1) "
            "ON CONFLICT(user_id) DO UPDATE SET expiry_date = $5, warned = 0, is_active = 1",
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
                is_active INTEGER DEFAULT 1
            )
        ''')
        # Backfill is_active column for existing databases that lack it
        await db.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS is_active INTEGER DEFAULT 1')
        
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
                can_add_admin INTEGER DEFAULT 1,
                can_ban INTEGER DEFAULT 1,
                can_clear_db INTEGER DEFAULT 1,
                can_broadcast INTEGER DEFAULT 1,
                can_manage_users INTEGER DEFAULT 1,
                can_manage_scraper INTEGER DEFAULT 1,
                can_use_owner_ux INTEGER DEFAULT 1,
                can_manage_xp INTEGER DEFAULT 1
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
        # Drop and recreate utag_timers with correct schema
        try:
            await db.execute("DROP TABLE IF EXISTS utag_timers")
        except Exception:
            pass
        await db.execute('''
            CREATE TABLE utag_timers (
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
        
        await db.execute('''
            CREATE TABLE IF NOT EXISTS utag_custom_commands (
                id SERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL,
                command TEXT NOT NULL,
                message TEXT NOT NULL,
                created_at BIGINT NOT NULL
            )
        ''')
        
        # Promo codes table
        await db.execute('''
            CREATE TABLE IF NOT EXISTS promo_codes (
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
        
        # Promo code usage tracking
        await db.execute('''
            CREATE TABLE IF NOT EXISTS promo_code_usage (
                id SERIAL PRIMARY KEY,
                promo_code_id INTEGER NOT NULL,
                user_id BIGINT NOT NULL,
                used_at BIGINT NOT NULL,
                FOREIGN KEY (promo_code_id) REFERENCES promo_codes(id)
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
        
        # Add missing columns to existing tables
        try:
            await db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS expiry_date BIGINT")
        except Exception:
            pass
        try:
            await db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS warned INTEGER DEFAULT 0")
        except Exception:
            pass
        
        await db.commit()
    
    _db_tables_initialized = True
    logger.info("Barcha asosiy jadvallar yaratildi yoki allaqachon mavjud")


async def _ensure_admin_permission_columns():
    global _admin_cols_ensured
    if _admin_cols_ensured:
        return
    async with get_db_connection() as db:
        # Create admins table if it doesn't exist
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
                can_manage_xp INTEGER DEFAULT 1
            )
        ''')
        await db.commit()
        
        # Add columns if they don't exist (for existing tables)
        for col in ("can_manage_scraper", "can_use_owner_ux", "can_manage_xp"):
            try:
                await db.execute(f"ALTER TABLE admins ADD COLUMN IF NOT EXISTS {col} INTEGER DEFAULT 1")
                await db.commit()
            except Exception:
                pass
    _admin_cols_ensured = True


async def add_admin(admin_id: int, joined_date: int, admin_date: int):
    await _ensure_admin_permission_columns()
    async with get_db_connection() as db:
        await db.execute('''
            INSERT INTO admins (admin_id, joined_date, admin_date, can_add_admin, can_ban, can_clear_db, can_broadcast, can_manage_users, can_manage_scraper, can_use_owner_ux, can_manage_xp)
            VALUES (?, ?, ?, 0, 0, 0, 0, 1, 0, 0, 1)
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
            SELECT admin_id, joined_date, admin_date, can_add_admin, can_ban, can_clear_db, can_broadcast, can_manage_users, can_manage_scraper, can_use_owner_ux, can_manage_xp
            FROM admins
        """) as cursor:
            rows = await cursor.fetchall()
            return [{
                "admin_id": r[0], "joined_date": r[1], "admin_date": r[2],
                "can_add_admin": bool(r[3]), "can_ban": bool(r[4]), "can_clear_db": bool(r[5]),
                "can_broadcast": bool(r[6]), "can_manage_users": bool(r[7]),
                "can_manage_scraper": bool(r[8] if len(r) > 8 and r[8] is not None else True),
                "can_use_owner_ux": bool(r[9] if len(r) > 9 and r[9] is not None else True),
                "can_manage_xp": bool(r[10] if len(r) > 10 and r[10] is not None else True)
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
            SELECT admin_id, joined_date, admin_date, can_add_admin, can_ban, can_clear_db, can_broadcast, can_manage_users, can_manage_scraper, can_use_owner_ux, can_manage_xp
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
                "can_manage_xp": bool(row[10] if len(row) > 10 and row[10] is not None else True)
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
        ''', (stop_key, user_id, group_id, resume_after, reason, message_to_copy_id, delay_hours, now))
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
            INSERT INTO promo_codes (code, discount_percent, description, max_uses, expires_at, created_at, created_by)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        ''', (code, discount_percent, description, max_uses, expires_at, created_at, created_by))
        await db.commit()

async def get_promo_code(code: str):
    async with get_db_connection() as db:
        async with db.execute('''
            SELECT id, code, discount_percent, description, max_uses, used_count, expires_at, created_at, created_by, is_active
            FROM promo_codes WHERE code = ?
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
            FROM promo_codes ORDER BY created_at DESC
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
            INSERT INTO promo_code_usage (promo_code_id, user_id, used_at)
            VALUES (?, ?, ?)
        ''', (promo_code_id, user_id, used_at))
        # Increment used_count
        await db.execute('''
            UPDATE promo_codes SET used_count = used_count + 1 WHERE id = ?
        ''', (promo_code_id,))
        await db.commit()

async def delete_promo_code(promo_code_id: int):
    async with get_db_connection() as db:
        await db.execute("DELETE FROM promo_codes WHERE id = ?", (promo_code_id,))
        await db.execute("DELETE FROM promo_code_usage WHERE promo_code_id = ?", (promo_code_id,))
        await db.commit()

async def toggle_promo_code_active(promo_code_id: int, is_active: bool):
    async with get_db_connection() as db:
        await db.execute("UPDATE promo_codes SET is_active = ? WHERE id = ?", (1 if is_active else 0, promo_code_id))
        await db.commit()

async def get_promo_code_usage_count(promo_code_id: int):
    async with get_db_connection() as db:
        async with db.execute('''
            SELECT COUNT(*) FROM promo_code_usage WHERE promo_code_id = ?
        ''', (promo_code_id,)) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else 0

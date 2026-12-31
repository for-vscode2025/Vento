try:
    import asyncpg
except ImportError:
    asyncpg = None
import aiosqlite
import os
import logging

logger = logging.getLogger(__name__)

DATABASE_URL = os.getenv("DATABASE_URL", "")

_pool = None
_sqlite_conn = None
_sqlite_wrapper = None
_sqlite_mode = False


class SqlitePoolWrapper:
    """Wrapper to make aiosqlite connection behave like asyncpg pool."""
    def __init__(self, conn):
        self._conn = conn

    async def fetch(self, query, *args):
        cursor = await self._conn.execute(query.replace("$", "?"), args)
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    async def fetchrow(self, query, *args):
        cursor = await self._conn.execute(query.replace("$", "?"), args)
        row = await cursor.fetchone()
        return dict(row) if row else None

    async def fetchval(self, query, *args, column=0):
        row = await self.fetchrow(query, *args)
        if row is None:
            return None
        keys = list(row.keys())
        return row[keys[column]] if column < len(keys) else None

    async def execute(self, query, *args):
        await self._conn.execute(query.replace("$", "?"), args)
        return "EXECUTE"

    async def executemany(self, query, args_list):
        await self._conn.executemany(query.replace("$", "?"), args_list)
        return "EXECUTEMANY"


async def ensure_mini_app_tables(pool):
    """Ensure Mini App specific tables exist."""
    if is_sqlite_mode():
        # SQLite mode: use the wrapper's execute
        await pool.execute('''
            CREATE TABLE IF NOT EXISTS user_sessions (
                user_id INTEGER PRIMARY KEY,
                session_str TEXT,
                created_at INTEGER DEFAULT 0,
                last_used INTEGER DEFAULT 0
            )
        ''')
        await pool.execute('''
            CREATE TABLE IF NOT EXISTS login_sessions (
                user_id INTEGER PRIMARY KEY,
                phone TEXT,
                session_str TEXT,
                step TEXT DEFAULT 'idle',
                phone_code_hash TEXT,
                created_at INTEGER DEFAULT 0,
                updated_at INTEGER DEFAULT 0
            )
        ''')
        await pool.execute('''
            CREATE TABLE IF NOT EXISTS empire_bases (
                user_id INTEGER PRIMARY KEY,
                name TEXT DEFAULT 'My Base',
                house_lvl INTEGER DEFAULT 0,
                workers INTEGER DEFAULT 1,
                gold INTEGER DEFAULT 300,
                trophies INTEGER DEFAULT 0,
                walls_json TEXT DEFAULT '[]',
                troops_json TEXT DEFAULT '{}',
                troop_levels_json TEXT DEFAULT '{}',
                last_tick_ts INTEGER DEFAULT 0,
                house_upgrade_end_ts INTEGER DEFAULT 0
            )
        ''')
        # Auto-migrate: add house_upgrade_end_ts if missing
        try:
            await pool.execute("ALTER TABLE empire_bases ADD COLUMN house_upgrade_end_ts INTEGER DEFAULT 0")
        except:
            pass  # Column already exists
        await pool.execute('''
            CREATE TABLE IF NOT EXISTS empire_sessions (
                token TEXT PRIMARY KEY,
                user_id INTEGER DEFAULT 0,
                status TEXT DEFAULT 'pending',
                expires_at INTEGER DEFAULT 0
            )
        ''')
    else:
        # PostgreSQL mode
        await pool.execute('''
            CREATE TABLE IF NOT EXISTS user_sessions (
                user_id BIGINT PRIMARY KEY,
                session_str TEXT,
                created_at BIGINT DEFAULT 0,
                last_used BIGINT DEFAULT 0
            )
        ''')
        await pool.execute('''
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
        await pool.execute('''
            CREATE TABLE IF NOT EXISTS empire_bases (
                user_id BIGINT PRIMARY KEY,
                name VARCHAR(64) DEFAULT 'My Base',
                house_lvl INT DEFAULT 0,
                workers INT DEFAULT 1,
                gold INT DEFAULT 300,
                trophies INT DEFAULT 0,
                walls_json TEXT DEFAULT '[]',
                troops_json TEXT DEFAULT '{}',
                troop_levels_json TEXT DEFAULT '{}',
                last_tick_ts BIGINT DEFAULT 0,
                house_upgrade_end_ts BIGINT DEFAULT 0
            )
        ''')
        # Auto-migrate: add house_upgrade_end_ts if missing
        try:
            await pool.execute("ALTER TABLE empire_bases ADD COLUMN house_upgrade_end_ts BIGINT DEFAULT 0")
        except:
            pass  # Column already exists
        await pool.execute('''
            CREATE TABLE IF NOT EXISTS empire_sessions (
                token VARCHAR(64) PRIMARY KEY,
                user_id BIGINT DEFAULT 0,
                status VARCHAR(16) DEFAULT 'pending',
                expires_at BIGINT DEFAULT 0
            )
        ''')
    logger.info("Mini App tables ensured")


async def get_pool():
    global _pool, _sqlite_conn, _sqlite_wrapper, _sqlite_mode
    if _pool is not None:
        return _pool
    if _sqlite_wrapper is not None:
        return _sqlite_wrapper

    if DATABASE_URL:
        if asyncpg is None:
            raise RuntimeError("DATABASE_URL o'rnatilgan, lekin asyncpg o'rnatilmagan! `pip install asyncpg`")
        _pool = await asyncpg.create_pool(
            DATABASE_URL,
            min_size=2,
            max_size=10,
            command_timeout=30,
            ssl="require",
            statement_cache_size=0
        )
        logger.info("PostgreSQL pool yaratildi")
        return _pool
    else:
        _sqlite_mode = True
        # Same file as the bot: RAILWAY_VOLUME_MOUNT_PATH > VENTO_DATA_DIR > Vento/data
        from botdb import bot_db
        sqlite_path = bot_db.SQLITE_PATH
        _sqlite_conn = await aiosqlite.connect(sqlite_path)
        _sqlite_conn.row_factory = aiosqlite.Row
        await _sqlite_conn.execute("PRAGMA journal_mode=WAL")
        await _sqlite_conn.execute("PRAGMA busy_timeout=5000")
        _sqlite_wrapper = SqlitePoolWrapper(_sqlite_conn)
        logger.info(f"SQLite mod: {sqlite_path}")
        return _sqlite_wrapper


async def close_pool():
    global _pool, _sqlite_conn, _sqlite_wrapper, _sqlite_mode
    if _pool:
        await _pool.close()
        _pool = None
        logger.info("PostgreSQL pool yopildi")
    if _sqlite_conn:
        await _sqlite_conn.close()
        _sqlite_conn = None
        _sqlite_wrapper = None
        logger.info("SQLite yopildi")


def is_sqlite_mode():
    return _sqlite_mode

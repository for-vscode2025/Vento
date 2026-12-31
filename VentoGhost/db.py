import sqlite3
import logging
import time
from contextlib import contextmanager
from config import DB_PATH, MAIN_VENTO_DB_PATH
import os

logger = logging.getLogger(__name__)


@contextmanager
def get_ghost_db():
    """Connection to VentoGhost's own database."""
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    except Exception as e:
        conn.rollback()
        logger.error(f"Ghost DB error: {e}")
        raise
    finally:
        conn.close()


@contextmanager
def get_vento_db():
    """Connection to main Vento database for VenCoin sync."""
    vento_path = os.path.abspath(MAIN_VENTO_DB_PATH)
    if not os.path.exists(vento_path):
        logger.warning(f"Main Vento DB not found at {vento_path}")
        raise FileNotFoundError(f"Main Vento DB not found: {vento_path}")
    
    conn = sqlite3.connect(vento_path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    except Exception as e:
        conn.rollback()
        logger.error(f"Vento DB error: {e}")
        raise
    finally:
        conn.close()


def init_ghost_db():
    """Initialize VentoGhost database."""
    with get_ghost_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                last_used TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                is_banned BOOLEAN DEFAULT 0,
                ban_reason TEXT
            )
        """)
        
        conn.execute("""
            CREATE TABLE IF NOT EXISTS stats (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                action TEXT,
                target TEXT,
                timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(user_id)
            )
        """)
        
        conn.execute("""
            CREATE TABLE IF NOT EXISTS helper_account (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                phone TEXT,
                session_file TEXT,
                is_linked BOOLEAN DEFAULT 0,
                last_check TIMESTAMP
            )
        """)
        
        conn.execute("""
            CREATE TABLE IF NOT EXISTS cooldowns (
                user_id INTEGER PRIMARY KEY,
                last_request TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        
        conn.execute("""
            CREATE TABLE IF NOT EXISTS daily_usage (
                user_id INTEGER,
                date TEXT DEFAULT CURRENT_DATE,
                free_used INTEGER DEFAULT 0,
                PRIMARY KEY (user_id, date)
            )
        """)
        
        conn.execute("""
            CREATE TABLE IF NOT EXISTS pricing (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                story_cost INTEGER DEFAULT 2,
                post_cost INTEGER DEFAULT 2,
                api_story_cost INTEGER DEFAULT 2,
                api_post_cost INTEGER DEFAULT 2,
                free_daily_limit INTEGER DEFAULT 3
            )
        """)
        
        conn.execute("""
            CREATE TABLE IF NOT EXISTS api_keys (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                api_key TEXT UNIQUE,
                key_name TEXT,
                expires_at INTEGER,
                is_active BOOLEAN DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_used TIMESTAMP,
                reveal_unlocked_until INTEGER DEFAULT 0,
                FOREIGN KEY (user_id) REFERENCES users(user_id)
            )
        """)
        
        conn.execute("""
            CREATE TABLE IF NOT EXISTS api_rate_limit (
                user_id INTEGER PRIMARY KEY,
                request_count INTEGER DEFAULT 0,
                window_start TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        
        conn.execute("""
            CREATE TABLE IF NOT EXISTS target_cache (
                target TEXT PRIMARY KEY,
                data TEXT,
                cached_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        
        conn.execute("""
            CREATE TABLE IF NOT EXISTS user_key_cooldowns (
                user_id INTEGER PRIMARY KEY,
                next_key_create_at INTEGER DEFAULT 0
            )
        """)
        
        conn.execute("""
            CREATE TABLE IF NOT EXISTS verification_otps (
                user_id INTEGER,
                ref_id TEXT UNIQUE,
                code TEXT,
                expires_at INTEGER,
                used_at INTEGER DEFAULT NULL,
                PRIMARY KEY (user_id, ref_id)
            )
        """)
        
        conn.execute("""
            CREATE TABLE IF NOT EXISTS story_file_cache (
                peer_id TEXT NOT NULL,
                story_id INTEGER NOT NULL,
                media_type TEXT,
                file_id TEXT NOT NULL,
                cached_at INTEGER NOT NULL,
                PRIMARY KEY (peer_id, story_id)
            )
        """)

        conn.execute("""
            INSERT OR IGNORE INTO pricing (id, story_cost, post_cost, api_story_cost, api_post_cost, free_daily_limit)
            VALUES (1, 2, 2, 2, 2, 3)
        """)

        # One-time safe migration: reset legacy default prices (10/5/15/8) to 2 VC.
        # Only touches rows still holding the old defaults — admin-customized values are preserved.
        conn.execute("""
            UPDATE pricing SET story_cost = 2, post_cost = 2, api_story_cost = 2, api_post_cost = 2
            WHERE id = 1 AND story_cost = 10 AND post_cost = 5 AND api_story_cost = 15 AND api_post_cost = 8
        """)


def get_story_file_cache(peer_id, story_id, max_age=86400):
    """Return cached file_id for a story if fresh (default 24h), else None."""
    with get_ghost_db() as conn:
        row = conn.execute(
            "SELECT file_id, media_type, cached_at FROM story_file_cache WHERE peer_id = ? AND story_id = ?",
            (str(peer_id), int(story_id)),
        ).fetchone()
    if not row:
        return None
    file_id, media_type, cached_at = row
    try:
        if int(time.time()) - int(cached_at) > max_age:
            return None
    except Exception:
        return None
    return {"file_id": file_id, "media_type": media_type}


def save_story_file_cache(peer_id, story_id, media_type, file_id):
    with get_ghost_db() as conn:
        conn.execute(
            """INSERT OR REPLACE INTO story_file_cache (peer_id, story_id, media_type, file_id, cached_at)
               VALUES (?, ?, ?, ?, ?)""",
            (str(peer_id), int(story_id), media_type, file_id, int(time.time())),
        )


def record_user(user_id, username=None, first_name=None):
    with get_ghost_db() as conn:
        conn.execute("""
            INSERT OR REPLACE INTO users (user_id, username, first_name, last_used)
            VALUES (?, ?, ?, CURRENT_TIMESTAMP)
        """, (user_id, username, first_name))


def record_stat(user_id, action, target):
    with get_ghost_db() as conn:
        conn.execute("""
            INSERT INTO stats (user_id, action, target)
            VALUES (?, ?, ?)
        """, (user_id, action, target))


def check_cooldown(user_id, seconds):
    with get_ghost_db() as conn:
        cur = conn.execute("""
            SELECT last_request FROM cooldowns WHERE user_id = ?
        """, (user_id,))
        row = cur.fetchone()
        if not row:
            conn.execute("INSERT INTO cooldowns (user_id) VALUES (?)", (user_id,))
            return True
        
        import time
        last = row[0]
        if isinstance(last, str):
            from datetime import datetime
            last = datetime.fromisoformat(last).timestamp()
        return (time.time() - last) >= seconds


def update_cooldown(user_id):
    with get_ghost_db() as conn:
        conn.execute("""
            UPDATE cooldowns SET last_request = CURRENT_TIMESTAMP WHERE user_id = ?
        """, (user_id,))


def get_cooldown_remaining(user_id, seconds):
    """Return remaining cooldown seconds for user (0 if none/expired)."""
    import time
    with get_ghost_db() as conn:
        cur = conn.execute("""
            SELECT last_request FROM cooldowns WHERE user_id = ?
        """, (user_id,))
        row = cur.fetchone()
        if not row:
            return 0
        last = row[0]
        if isinstance(last, str):
            from datetime import datetime
            last = datetime.fromisoformat(last).timestamp()
        return max(0, int(seconds - (time.time() - last)))


def get_helper_account():
    with get_ghost_db() as conn:
        cur = conn.execute("SELECT id, phone, session_file, is_linked FROM helper_account WHERE id = 1")
        return cur.fetchone()


def set_helper_account(phone, session_file):
    with get_ghost_db() as conn:
        conn.execute("""
            INSERT OR REPLACE INTO helper_account (id, phone, session_file, is_linked)
            VALUES (1, ?, ?, 1)
        """, (phone, session_file))


def unlink_helper_account():
    with get_ghost_db() as conn:
        conn.execute("UPDATE helper_account SET is_linked = 0 WHERE id = 1")


def get_stats():
    with get_ghost_db() as conn:
        cur = conn.execute("""
            SELECT COUNT(DISTINCT user_id) as users, COUNT(*) as total_requests
            FROM stats
        """)
        return cur.fetchone()


def get_daily_usage(user_id):
    with get_ghost_db() as conn:
        cur = conn.execute("""
            SELECT free_used FROM daily_usage 
            WHERE user_id = ? AND date = CURRENT_DATE
        """, (user_id,))
        row = cur.fetchone()
        return row[0] if row else 0


def increment_daily_usage(user_id):
    with get_ghost_db() as conn:
        conn.execute("""
            INSERT INTO daily_usage (user_id, date, free_used)
            VALUES (?, CURRENT_DATE, 1)
            ON CONFLICT(user_id, date) DO UPDATE SET free_used = free_used + 1
        """, (user_id,))


def get_pricing():
    with get_ghost_db() as conn:
        cur = conn.execute("SELECT * FROM pricing WHERE id = 1")
        row = cur.fetchone()
        if row:
            return {
                "story_cost": row[1],
                "post_cost": row[2],
                "api_story_cost": row[3],
                "api_post_cost": row[4],
                "free_daily_limit": row[5]
            }
        return None


def update_pricing(story_cost=None, post_cost=None, api_story_cost=None, api_post_cost=None, free_daily_limit=None):
    with get_ghost_db() as conn:
        updates = []
        params = []
        if story_cost is not None:
            updates.append("story_cost = ?")
            params.append(story_cost)
        if post_cost is not None:
            updates.append("post_cost = ?")
            params.append(post_cost)
        if api_story_cost is not None:
            updates.append("api_story_cost = ?")
            params.append(api_story_cost)
        if api_post_cost is not None:
            updates.append("api_post_cost = ?")
            params.append(api_post_cost)
        if free_daily_limit is not None:
            updates.append("free_daily_limit = ?")
            params.append(free_daily_limit)
        
        if updates:
            params.append(1)
            conn.execute(f"""
                UPDATE pricing SET {', '.join(updates)} WHERE id = ?
            """, params)


def _vc_round(amount):
    """Round VenCoin amount to 2 decimal places."""
    try:
        return round(float(amount), 2)
    except (TypeError, ValueError):
        return 0.0


def fmt_vc(amount) -> str:
    """Format VenCoin amount: strip trailing zeros. 10.0->'10', 14.25->'14.25', 0.50->'0.5'."""
    v = _vc_round(amount)
    if v == int(v):
        return str(int(v))
    s = f"{v:.2f}".rstrip("0").rstrip(".")
    return s


def get_vencoin_balance(user_id):
    try:
        with get_vento_db() as conn:
            cur = conn.execute("""
                SELECT vencoin FROM known_users WHERE user_id = ?
            """, (user_id,))
            row = cur.fetchone()
            return _vc_round(row[0]) if row else 0.0
    except Exception as e:
        logger.error(f"Error reading VenCoin balance: {e}")
        return 0.0


def deduct_vencoin(user_id, amount):
    try:
        amount = _vc_round(amount)
        with get_vento_db() as conn:
            cur = conn.execute("""
                SELECT vencoin FROM known_users WHERE user_id = ?
            """, (user_id,))
            row = cur.fetchone()
            if not row:
                return False, "User not found in main Vento database"

            current = _vc_round(row[0] or 0)
            if current < amount:
                return False, f"Insufficient VenCoin balance (need {fmt_vc(amount)}, have {fmt_vc(current)})"

            new_balance = _vc_round(current - amount)
            conn.execute("""
                UPDATE known_users SET vencoin = ? WHERE user_id = ?
            """, (new_balance, user_id))
            return True, new_balance
    except Exception as e:
        logger.error(f"Error deducting VenCoin: {e}")
        return False, str(e)


def sync_admins_from_vento():
    try:
        with get_vento_db() as vento_conn:
            cur = vento_conn.execute("""
                SELECT admin_id FROM admins WHERE can_manage_ventoghost = 1
            """)
            admin_ids = [row[0] for row in cur.fetchall()]
        return admin_ids
    except Exception as e:
        logger.error(f"Error syncing admins: {e}")
        return []


def is_admin_synced(user_id):
    try:
        with get_vento_db() as conn:
            cur = conn.execute("""
                SELECT can_manage_ventoghost FROM admins WHERE admin_id = ?
            """, (user_id,))
            row = cur.fetchone()
            return row and row[0] == 1
    except Exception as e:
        logger.error(f"Error checking admin permission: {e}")
        return False


def is_ghost_admin(user_id):
    """Unlimited-VIP check: config.ADMIN_ID, SUPER_ADMIN_ID env var, or the user
    being listed in the main Vento DB `admins` / `bot_admins` tables."""
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return False
    try:
        import config
        admin_id = getattr(config, "ADMIN_ID", None)
        if admin_id and uid == int(admin_id):
            return True
    except Exception:
        pass
    try:
        super_id = int(os.getenv("SUPER_ADMIN_ID", "0") or 0)
        if super_id and uid == super_id:
            return True
    except Exception:
        pass
    try:
        with get_vento_db() as conn:
            for table, col in (("admins", "admin_id"), ("bot_admins", "admin_id"), ("bot_admins", "user_id")):
                try:
                    cur = conn.execute(f"SELECT 1 FROM {table} WHERE {col} = ? LIMIT 1", (uid,))
                    if cur.fetchone():
                        return True
                except Exception:
                    continue
    except Exception as e:
        logger.error(f"Error checking ghost admin: {e}")
    return False


def ban_user(user_id, reason=None):
    with get_ghost_db() as conn:
        conn.execute("""
            UPDATE users SET is_banned = 1, ban_reason = ? WHERE user_id = ?
        """, (reason, user_id))


def unban_user(user_id):
    with get_ghost_db() as conn:
        conn.execute("""
            UPDATE users SET is_banned = 0, ban_reason = NULL WHERE user_id = ?
        """, (user_id,))


def is_user_banned(user_id):
    with get_ghost_db() as conn:
        cur = conn.execute("""
            SELECT is_banned FROM users WHERE user_id = ?
        """, (user_id,))
        row = cur.fetchone()
        return row and row[0] == 1


def generate_api_key(user_id, key_name, expires_at):
    import secrets
    import time
    api_key = f"vg_live_{secrets.token_urlsafe(32)}"
    now = int(time.time())
    with get_ghost_db() as conn:
        conn.execute("""
            INSERT INTO api_keys (user_id, api_key, key_name, expires_at, created_at)
            VALUES (?, ?, ?, ?, ?)
        """, (user_id, api_key, key_name, expires_at, now))
    return api_key


def get_api_key(user_id):
    with get_ghost_db() as conn:
        cur = conn.execute("""
            SELECT api_key FROM api_keys 
            WHERE user_id = ? AND is_active = 1
            ORDER BY created_at DESC LIMIT 1
        """, (user_id,))
        row = cur.fetchone()
        return row[0] if row else None


def get_user_api_keys(user_id):
    import time
    now = int(time.time())
    with get_ghost_db() as conn:
        cur = conn.execute("""
            SELECT id, api_key, key_name, expires_at, is_active, created_at, reveal_unlocked_until
            FROM api_keys 
            WHERE user_id = ?
            ORDER BY created_at DESC
        """, (user_id,))
        keys = []
        for row in cur.fetchall():
            key_id, api_key, key_name, expires_at, is_active, created_at, reveal_unlocked = row
            is_expired = expires_at and expires_at <= now
            keys.append({
                "id": key_id,
                "api_key": api_key,
                "key_name": key_name,
                "expires_at": expires_at,
                "is_active": is_active and not is_expired,
                "created_at": created_at,
                "reveal_unlocked_until": reveal_unlocked,
                "is_expired": is_expired
            })
        return keys


def count_active_api_keys(user_id):
    import time
    now = int(time.time())
    with get_ghost_db() as conn:
        cur = conn.execute("""
            SELECT COUNT(*) FROM api_keys 
            WHERE user_id = ? AND is_active = 1 AND (expires_at IS NULL OR expires_at > ?)
        """, (user_id, now))
        return cur.fetchone()[0]


def revoke_api_key(api_key):
    import time
    with get_ghost_db() as conn:
        conn.execute("""
            UPDATE api_keys SET is_active = 0 WHERE api_key = ?
        """, (api_key,))


def delete_api_key_by_id(key_id):
    with get_ghost_db() as conn:
        conn.execute("DELETE FROM api_keys WHERE id = ?", (key_id,))


def set_key_cooldown(user_id, cooldown_seconds):
    import time
    now = int(time.time())
    with get_ghost_db() as conn:
        conn.execute("""
            INSERT OR REPLACE INTO user_key_cooldowns (user_id, next_key_create_at)
            VALUES (?, ?)
        """, (user_id, now + cooldown_seconds))


def get_key_cooldown(user_id):
    import time
    now = int(time.time())
    with get_ghost_db() as conn:
        cur = conn.execute("""
            SELECT next_key_create_at FROM user_key_cooldowns WHERE user_id = ?
        """, (user_id,))
        row = cur.fetchone()
        if not row:
            return 0
        return max(0, row[0] - now)


def set_reveal_unlock(user_id, key_id, unlock_until):
    with get_ghost_db() as conn:
        conn.execute("""
            UPDATE api_keys SET reveal_unlocked_until = ? WHERE id = ? AND user_id = ?
        """, (unlock_until, key_id, user_id))


def create_otp(user_id, ref_id, code, expires_in_seconds=1200):
    import time
    now = int(time.time())
    with get_ghost_db() as conn:
        conn.execute("""
            INSERT INTO verification_otps (user_id, ref_id, code, expires_at)
            VALUES (?, ?, ?, ?)
        """, (user_id, ref_id, code, now + expires_in_seconds))


def validate_and_consume_otp(user_id, code):
    import time
    now = int(time.time())
    with get_ghost_db() as conn:
        cur = conn.execute("""
            SELECT ref_id, expires_at, used_at FROM verification_otps
            WHERE user_id = ? AND code = ? AND used_at IS NULL
            ORDER BY expires_at DESC LIMIT 1
        """, (user_id, code))
        row = cur.fetchone()
        if not row:
            return None, False
        
        ref_id, expires_at, used_at = row
        if expires_at < now:
            return None, False  # Expired
        
        # Mark as used
        conn.execute("""
            UPDATE verification_otps SET used_at = ? WHERE user_id = ? AND ref_id = ?
        """, (now, user_id, ref_id))
        
        return ref_id, True


def validate_api_key(api_key):
    import time
    now = int(time.time())
    with get_ghost_db() as conn:
        cur = conn.execute("""
            SELECT user_id, expires_at FROM api_keys 
            WHERE api_key = ? AND is_active = 1
        """, (api_key,))
        row = cur.fetchone()
        if not row:
            return None
        user_id, expires_at = row
        if expires_at and expires_at <= now:
            return None
        return user_id


def check_api_rate_limit(user_id, max_per_minute):
    with get_ghost_db() as conn:
        cur = conn.execute("""
            SELECT request_count, window_start FROM api_rate_limit WHERE user_id = ?
        """, (user_id,))
        row = cur.fetchone()
        
        import time
        now = time.time()
        
        if not row:
            conn.execute("""
                INSERT INTO api_rate_limit (user_id, request_count, window_start)
                VALUES (?, 1, ?)
            """, (user_id, now))
            return True
        
        count, window_start = row
        if isinstance(window_start, str):
            from datetime import datetime
            window_start = datetime.fromisoformat(window_start).timestamp()
        
        if now - window_start > 60:
            conn.execute("""
                UPDATE api_rate_limit SET request_count = 1, window_start = ? WHERE user_id = ?
            """, (now, user_id))
            return True
        
        if count >= max_per_minute:
            return False
        
        conn.execute("""
            UPDATE api_rate_limit SET request_count = request_count + 1 WHERE user_id = ?
        """, (user_id,))
        return True


def get_cached_target(target):
    with get_ghost_db() as conn:
        cur = conn.execute("""
            SELECT data, cached_at FROM target_cache WHERE target = ?
        """, (target,))
        row = cur.fetchone()
        if row:
            import time
            from datetime import datetime
            cached_at = row[1]
            if isinstance(cached_at, str):
                cached_at = datetime.fromisoformat(cached_at).timestamp()
            if time.time() - cached_at < 300:
                import json
                return json.loads(row[0])
    return None


def set_cached_target(target, data):
    import json
    with get_ghost_db() as conn:
        conn.execute("""
            INSERT OR REPLACE INTO target_cache (target, data, cached_at)
            VALUES (?, ?, CURRENT_TIMESTAMP)
        """, (target, json.dumps(data)))


def get_user_total_stats(user_id):
    with get_ghost_db() as conn:
        cur = conn.execute("""
            SELECT COUNT(*) FROM stats WHERE user_id = ?
        """, (user_id,))
        total_requests = cur.fetchone()[0]
    return {"total_requests": total_requests, "vencoin_spent": 0}

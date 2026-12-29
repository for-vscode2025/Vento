import os
import sqlite3
import time
import secrets
import base64
import hashlib
import hmac
import json
import logging
import config

logger = logging.getLogger(__name__)

DB_PATH = config.DB_PATH
MAIN_VENTO_DB_PATH = os.path.abspath(config.MAIN_VENTO_DB_PATH)

def get_ventoapi_db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn

def get_vento_db():
    conn = sqlite3.connect(MAIN_VENTO_DB_PATH)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn

def init_ventoapi_db():
    with get_ventoapi_db() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS api_keys (id INTEGER PRIMARY KEY, user_id INTEGER, api_key TEXT UNIQUE, key_name TEXT, expires_at INTEGER, is_active BOOLEAN DEFAULT 1, created_at INTEGER, reveal_unlocked_until INTEGER DEFAULT 0)")
        conn.execute("CREATE TABLE IF NOT EXISTS user_key_cooldowns (user_id INTEGER PRIMARY KEY, next_key_create_at INTEGER DEFAULT 0)")
        conn.execute("CREATE TABLE IF NOT EXISTS verification_otps (user_id INTEGER, ref_id TEXT UNIQUE, code TEXT, expires_at INTEGER, used_at INTEGER DEFAULT NULL, PRIMARY KEY (user_id, ref_id))")
        conn.execute("CREATE TABLE IF NOT EXISTS ai_providers (id INTEGER PRIMARY KEY, name TEXT UNIQUE, api_key TEXT, base_url TEXT, is_active BOOLEAN DEFAULT 1)")
        conn.execute("CREATE TABLE IF NOT EXISTS ai_models (id INTEGER PRIMARY KEY, provider_id INTEGER, model_id TEXT UNIQUE, name TEXT, price REAL DEFAULT 0.5, is_online BOOLEAN DEFAULT 1, FOREIGN KEY (provider_id) REFERENCES ai_providers(id))")
        _ensure_ai_models_price_real(conn)
        conn.execute("CREATE TABLE IF NOT EXISTS tasks (id INTEGER PRIMARY KEY, title TEXT, channel_username TEXT, channel_link TEXT, reward INTEGER DEFAULT 10, is_active BOOLEAN DEFAULT 1)")
        conn.execute("CREATE TABLE IF NOT EXISTS referrals (referrer_id INTEGER, referred_id INTEGER, created_at INTEGER, PRIMARY KEY (referrer_id, referred_id))")
        conn.execute("CREATE TABLE IF NOT EXISTS task_completions (user_id INTEGER, task_id INTEGER, completed_at INTEGER, PRIMARY KEY (user_id, task_id))")
        _ensure_api_key_cert_columns(conn)


def _ensure_api_key_cert_columns(conn):
    """Safely add API Security Certificate columns to api_keys (idempotent)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(api_keys)").fetchall()}
    if "cert_fingerprint" not in cols:
        conn.execute("ALTER TABLE api_keys ADD COLUMN cert_fingerprint TEXT")
    if "cert_required" not in cols:
        conn.execute("ALTER TABLE api_keys ADD COLUMN cert_required INTEGER DEFAULT 0")
    if "cert_issued_at" not in cols:
        conn.execute("ALTER TABLE api_keys ADD COLUMN cert_issued_at TEXT")


def _ensure_ai_models_price_real(conn):
    """Migrate legacy INTEGER ai_models.price to REAL fractional VenCoin prices.
    Legacy integer prices (e.g. 50) are scaled to the 0.2-1.0 VC range (idempotent)."""
    try:
        info = conn.execute("PRAGMA table_info(ai_models)").fetchall()
        price_col = next((r for r in info if r[1] == "price"), None)
        if not price_col:
            return
        col_type = str(price_col[2] or "").upper()
        if col_type in ("REAL", "NUMERIC", "FLOAT", "DOUBLE"):
            return
        conn.execute("ALTER TABLE ai_models RENAME TO ai_models_legacy")
        conn.execute("CREATE TABLE ai_models (id INTEGER PRIMARY KEY, provider_id INTEGER, model_id TEXT UNIQUE, name TEXT, price REAL DEFAULT 0.5, is_online BOOLEAN DEFAULT 1, FOREIGN KEY (provider_id) REFERENCES ai_providers(id))")
        conn.execute(
            "INSERT INTO ai_models (id, provider_id, model_id, name, price, is_online) "
            "SELECT id, provider_id, model_id, name, "
            "MIN(?, MAX(?, ROUND(CASE WHEN price > 5 THEN price / 100.0 ELSE price END, 2))) AS price, is_online "
            "FROM ai_models_legacy",
            (config.AI_MODEL_PRICE_MAX, config.AI_MODEL_PRICE_MIN),
        )
        conn.execute("DROP TABLE ai_models_legacy")
    except Exception as e:
        logger.warning(f"ai_models price migration skipped: {e}")


_CERT_BEGIN = "-----BEGIN VENTO API CERTIFICATE-----"
_CERT_END = "-----END VENTO API CERTIFICATE-----"
_cert_secret_cache = None


def _cert_secret():
    """Server-side HMAC secret for certificate signing (never exposed)."""
    global _cert_secret_cache
    if _cert_secret_cache is None:
        secret = getattr(config, "API_HASH", "") or ""
        if not secret:
            try:
                secret = config.get_bot_token_from_db() or ""
            except Exception:
                secret = ""
        _cert_secret_cache = (secret or "ventoapi-cert-secret").encode("utf-8")
    return _cert_secret_cache


def _key_scope_from_api_key(api_key):
    if api_key and api_key.startswith("vapi-ai-"):
        return "ai"
    if api_key and api_key.startswith("vapi-gh-"):
        return "ghost"
    if api_key and api_key.startswith("vapi-vc-"):
        return "core"
    return "generic"


def _cert_fingerprint(b64_body):
    return hashlib.sha256(b64_body.encode("ascii")).hexdigest()


def _sign_cert_payload(kid, uid, scope, iat):
    msg = f"{kid}|{uid}|{scope}|{iat}".encode("utf-8")
    return hmac.new(_cert_secret(), msg, hashlib.sha256).hexdigest()


def issue_key_certificate(key_id, user_id):
    """Generate a signed .pem certificate for an API key, store its SHA-256
    fingerprint in DB, and return the PEM text (or None if key not found)."""
    with get_ventoapi_db() as conn:
        row = conn.execute("SELECT api_key, key_name FROM api_keys WHERE id = ? AND user_id = ?", (key_id, user_id)).fetchone()
        if not row:
            return None
        api_key, key_name = row
        scope = _key_scope_from_api_key(api_key)
        iat = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        sig = _sign_cert_payload(key_id, user_id, scope, iat)
        payload = {"kid": key_id, "uid": user_id, "scope": scope, "name": key_name or "", "iat": iat, "sig": sig}
        b64_body = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")).decode("ascii")
        fingerprint = _cert_fingerprint(b64_body)
        conn.execute("UPDATE api_keys SET cert_fingerprint = ?, cert_issued_at = ? WHERE id = ? AND user_id = ?", (fingerprint, iat, key_id, user_id))
    return f"{_CERT_BEGIN}\n{b64_body}\n{_CERT_END}"


def toggle_cert_required(key_id, user_id):
    """Toggle cert_required (0/1). Returns new state, 'need_cert' if enabling
    without an issued certificate, or None if the key is not found."""
    with get_ventoapi_db() as conn:
        row = conn.execute("SELECT cert_required, cert_fingerprint FROM api_keys WHERE id = ? AND user_id = ?", (key_id, user_id)).fetchone()
        if not row:
            return None
        current = row[0] or 0
        if current:
            conn.execute("UPDATE api_keys SET cert_required = 0 WHERE id = ? AND user_id = ?", (key_id, user_id))
            return 0
        if not row[1]:
            return "need_cert"
        conn.execute("UPDATE api_keys SET cert_required = 1 WHERE id = ? AND user_id = ?", (key_id, user_id))
        return 1


def revoke_key_certificate(key_id, user_id):
    """Clear cert_fingerprint and reset cert_required = 0."""
    with get_ventoapi_db() as conn:
        cur = conn.execute("UPDATE api_keys SET cert_fingerprint = NULL, cert_required = 0, cert_issued_at = NULL WHERE id = ? AND user_id = ?", (key_id, user_id))
        return cur.rowcount > 0


def verify_key_certificate(key_row, cert_header):
    """Validate the X-Vento-Cert header against the stored fingerprint and HMAC
    signature. Accepts the full .pem block, the raw base64 body, or the exact
    SHA-256 fingerprint hex. Returns True/False."""
    if not key_row:
        return False
    if not key_row.get("cert_required"):
        return True
    stored = (key_row.get("cert_fingerprint") or "").strip().lower()
    if not stored:
        return False
    header = (cert_header or "").strip()
    if not header:
        return False
    if header.lower() == stored:
        return True
    body = header
    if _CERT_BEGIN in header:
        try:
            before, rest = header.split(_CERT_BEGIN, 1)
            body_part, after = rest.split(_CERT_END, 1)
            if before.strip() or after.strip():
                return False
            body = body_part
        except Exception:
            return False
    body = "".join(body.split())
    if not body:
        return False
    try:
        if _cert_fingerprint(body) != stored:
            return False
    except Exception:
        return False
    try:
        padded = body + "=" * (-len(body) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except Exception:
        return False
    kid = payload.get("kid")
    uid = payload.get("uid")
    scope = payload.get("scope")
    iat = payload.get("iat")
    sig = payload.get("sig")
    if kid != key_row.get("id") or uid != key_row.get("user_id"):
        return False
    if scope != _key_scope_from_api_key(key_row.get("api_key") or ""):
        return False
    expected = _sign_cert_payload(kid, uid, scope, iat)
    return hmac.compare_digest(str(sig or ""), expected)


def get_api_key_row_by_key(api_key):
    """Fetch cert-relevant fields for a valid API key (call after validate_api_key)."""
    with get_ventoapi_db() as conn:
        row = conn.execute(
            "SELECT id, user_id, api_key, cert_fingerprint, cert_required FROM api_keys WHERE api_key = ? AND is_active = 1",
            (api_key,),
        ).fetchone()
        if not row:
            return None
        return {"id": row[0], "user_id": row[1], "api_key": row[2], "cert_fingerprint": row[3], "cert_required": bool(row[4])}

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
    with get_vento_db() as conn:
        row = conn.execute("SELECT vencoin FROM known_users WHERE user_id = ?", (user_id,)).fetchone()
        return _vc_round(row[0]) if row else 0.0

def add_vencoin(user_id, amount):
    amount = _vc_round(amount)
    now = int(time.time())
    with get_vento_db() as conn:
        conn.execute(
            "INSERT INTO known_users (user_id, joined_date, last_seen, vencoin) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET vencoin = ROUND(vencoin + ?, 2)",
            (user_id, now, now, amount, amount)
        )

def deduct_vencoin(user_id, amount):
    amount = _vc_round(amount)
    with get_vento_db() as conn:
        row = conn.execute("SELECT vencoin FROM known_users WHERE user_id = ?", (user_id,)).fetchone()
        if not row or _vc_round(row[0]) < amount:
            return False, "Insufficient balance"
        new_balance = _vc_round(_vc_round(row[0]) - amount)
        conn.execute("UPDATE known_users SET vencoin = ? WHERE user_id = ?", (new_balance, user_id))
        return True, new_balance

def is_admin_synced(user_id):
    with get_vento_db() as conn:
        return conn.execute("SELECT id FROM admins WHERE user_id = ?", (user_id,)).fetchone() is not None

_KEY_PREFIXES = {
    "ai": "vapi-ai-",
    "ghost": "vapi-gh-",
    "core": "vapi-vc-",
    "generic": "vapi-sk-",
}

def generate_api_key(user_id, key_name, expires_at, key_type="generic"):
    prefix = _KEY_PREFIXES.get(key_type, _KEY_PREFIXES["generic"])
    api_key = f"{prefix}{secrets.token_urlsafe(32)}"
    with get_ventoapi_db() as conn:
        conn.execute("INSERT INTO api_keys (user_id, api_key, key_name, expires_at, created_at) VALUES (?, ?, ?, ?, ?)", (user_id, api_key, key_name, expires_at, int(time.time())))
    return api_key


def _atomic_hold_vencoin(user_id, amount):
    """Atomically deduct `amount` VenCoin only if balance covers it (single UPDATE)."""
    amount = _vc_round(amount)
    with get_vento_db() as conn:
        cur = conn.execute(
            "UPDATE known_users SET vencoin = ROUND(COALESCE(vencoin, 0) - ?, 2) "
            "WHERE user_id = ? AND COALESCE(vencoin, 0) >= ?",
            (amount, user_id, amount),
        )
        return cur.rowcount > 0


def create_api_key_with_preauth(user_id, key_name, expires_at, key_type="generic"):
    """Create an API key with a temporary MIN_KEY_CREATE_BALANCE VenCoin pre-auth hold.

    The hold is deducted atomically, the key is inserted, and the hold is refunded
    immediately -> net balance change is 0 (key creation stays free).

    Returns (api_key, key_id) on success, or (None, reason) on failure where reason
    is 'insufficient_balance' or 'insert_failed'."""
    hold = _vc_round(config.MIN_KEY_CREATE_BALANCE)
    add_vencoin(user_id, 0)  # ensure known_users row exists
    if not _atomic_hold_vencoin(user_id, hold):
        return None, "insufficient_balance"
    try:
        api_key = generate_api_key(user_id, key_name, expires_at, key_type)
        with get_ventoapi_db() as conn:
            row = conn.execute("SELECT id FROM api_keys WHERE api_key = ?", (api_key,)).fetchone()
        key_id = row[0] if row else None
    except Exception:
        add_vencoin(user_id, hold)  # refund on failure
        raise
    add_vencoin(user_id, hold)  # immediate refund -> net 0
    return api_key, key_id

def get_user_api_keys(user_id):
    now = int(time.time())
    with get_ventoapi_db() as conn:
        cur = conn.execute("SELECT id, api_key, key_name, expires_at, is_active, created_at, reveal_unlocked_until, cert_fingerprint, cert_required, cert_issued_at FROM api_keys WHERE user_id = ? ORDER BY created_at DESC", (user_id,))
        return [{"id": r[0], "api_key": r[1], "key_name": r[2], "expires_at": r[3], "is_active": r[4] and (not r[3] or r[3] > now), "created_at": r[5], "reveal_unlocked_until": r[6], "is_expired": r[3] and r[3] <= now, "cert_fingerprint": r[7], "cert_required": bool(r[8]), "cert_issued_at": r[9]} for r in cur.fetchall()]

def count_active_api_keys(user_id):
    now = int(time.time())
    with get_ventoapi_db() as conn:
        return conn.execute("SELECT COUNT(*) FROM api_keys WHERE user_id = ? AND is_active = 1 AND (expires_at IS NULL OR expires_at > ?)", (user_id, now)).fetchone()[0]

def validate_api_key(api_key):
    now = int(time.time())
    with get_ventoapi_db() as conn:
        row = conn.execute("SELECT user_id, expires_at FROM api_keys WHERE api_key = ? AND is_active = 1", (api_key,)).fetchone()
        if not row or (row[1] and row[1] <= now):
            return None
        return row[0]

def delete_api_key_by_id(key_id):
    with get_ventoapi_db() as conn:
        conn.execute("DELETE FROM api_keys WHERE id = ?", (key_id,))

def set_key_cooldown(user_id, cooldown_seconds):
    with get_ventoapi_db() as conn:
        conn.execute("INSERT OR REPLACE INTO user_key_cooldowns (user_id, next_key_create_at) VALUES (?, ?)", (user_id, int(time.time()) + cooldown_seconds))

def get_key_cooldown(user_id):
    now = int(time.time())
    with get_ventoapi_db() as conn:
        row = conn.execute("SELECT next_key_create_at FROM user_key_cooldowns WHERE user_id = ?", (user_id,)).fetchone()
        return max(0, row[0] - now) if row else 0

def set_reveal_unlock(user_id, key_id, unlock_until):
    with get_ventoapi_db() as conn:
        conn.execute("UPDATE api_keys SET reveal_unlocked_until = ? WHERE id = ? AND user_id = ?", (unlock_until, key_id, user_id))

def create_otp(user_id, ref_id, code, expires_in_seconds=1200):
    with get_ventoapi_db() as conn:
        conn.execute("INSERT INTO verification_otps (user_id, ref_id, code, expires_at) VALUES (?, ?, ?, ?)", (user_id, ref_id, code, int(time.time()) + expires_in_seconds))

def validate_and_consume_otp(user_id, code):
    now = int(time.time())
    with get_ventoapi_db() as conn:
        row = conn.execute("SELECT ref_id, expires_at, used_at FROM verification_otps WHERE user_id = ? AND code = ? AND used_at IS NULL ORDER BY expires_at DESC LIMIT 1", (user_id, code)).fetchone()
        if not row or row[1] < now:
            return None, False
        conn.execute("UPDATE verification_otps SET used_at = ? WHERE user_id = ? AND ref_id = ?", (now, user_id, row[0]))
        return row[0], True

def get_ai_providers():
    """Active AI providers as (name, api_key, base_url, is_active) tuples."""
    with get_ventoapi_db() as conn:
        return conn.execute(
            "SELECT name, api_key, base_url, is_active FROM ai_providers WHERE is_active = 1"
        ).fetchall()

def get_ai_models():
    """AI models joined with provider name.
    Row layout: (id, model_id, name, price, is_online, provider_name)."""
    with get_ventoapi_db() as conn:
        return conn.execute('''
            SELECT m.id, m.model_id, m.name, m.price, m.is_online, p.name
            FROM ai_models m LEFT JOIN ai_providers p ON m.provider_id = p.id
            ORDER BY m.id
        ''').fetchall()

def get_model_price(model_id):
    with get_ventoapi_db() as conn:
        row = conn.execute("SELECT price FROM ai_models WHERE model_id = ? AND is_online = 1", (model_id,)).fetchone()
        return row[0] if row else config.AI_MODEL_DEFAULT_COST

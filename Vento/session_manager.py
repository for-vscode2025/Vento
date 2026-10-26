import os
import json
import asyncio
import time
import logging
from pyrogram import Client
from pyrogram.errors import AuthKeyUnregistered, AuthKeyDuplicated, SessionExpired, SessionRevoked
from config import API_ID, API_HASH, SESSIONS_DIR, BASE_DIR
from task_supervisor import schedule_guarded

logger = logging.getLogger(__name__)

_API_MAP_PATH = os.path.join(SESSIONS_DIR, "session_api_map.json")


def _get_session_api_pair(user_id: int, slot: int = None) -> tuple:
    try:
        with open(_API_MAP_PATH, "r", encoding="utf-8") as f:
            mapping = json.load(f) or {}
    except Exception:
        mapping = {}

    keys = []
    if slot is not None:
        try:
            keys.append(f"{int(user_id)}:{int(slot)}")
        except (TypeError, ValueError):
            pass
    keys.append(str(user_id))

    for key in keys:
        entry = mapping.get(key)
        if entry and entry.get("api_id") and entry.get("api_hash"):
            return int(entry["api_id"]), str(entry["api_hash"])
    return API_ID, API_HASH


def record_session_api(user_id: int, api_id: int, api_hash: str, slot: int = 0) -> None:
    try:
        mapping = {}
        try:
            with open(_API_MAP_PATH, "r", encoding="utf-8") as f:
                mapping = json.load(f) or {}
        except Exception:
            mapping = {}
        entry = {"api_id": int(api_id), "api_hash": str(api_hash)}
        mapping[str(user_id)] = entry
        try:
            mapping[f"{int(user_id)}:{int(slot)}"] = entry
        except (TypeError, ValueError):
            pass
        tmp = _API_MAP_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(mapping, f)
        os.replace(tmp, _API_MAP_PATH)
    except Exception as e:
        logger.warning(f"record_session_api saqlanmadi ({user_id}): {e}")

_user_clients = {}
_client_last_used = {}
_cleanup_task = None
_user_locks = {}

try:
    from eco_mode import get_limits_by_mode

    try:
        asyncio.get_running_loop()
        _mode = "default"
    except RuntimeError:
        from eco_mode import get_mode
        _mode = asyncio.run(get_mode())

    _ECO_LIMITS = get_limits_by_mode(_mode)
except Exception:
    _ECO_LIMITS = {"session_idle_ttl": 600.0}
# Session cheklovi yo'q - istagancha odam login qilishi mumkin
MAX_CONCURRENT_SESSIONS = 9999
MAX_SESSIONS_PER_USER = 9999


def _accounts_path(user_id: int) -> str:
    return os.path.join(SESSIONS_DIR, f"user_{user_id}_accounts.json")


def _as_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def list_session_slots(user_id: int) -> list:
    slots = set()
    try:
        if os.path.exists(os.path.join(SESSIONS_DIR, f"user_{user_id}.session")):
            slots.add(0)
        prefix = f"user_{user_id}_acc_"
        for name in os.listdir(SESSIONS_DIR):
            if not name.startswith(prefix) or not name.endswith(".session"):
                continue
            mid = name[len(prefix):-len(".session")]
            if mid.isdigit():
                slots.add(int(mid))
    except Exception as e:
        logger.warning(f"list_session_slots({user_id}) xato: {e}")
    return sorted(slots)


def _load_accounts_data(user_id: int) -> dict:
    try:
        with open(_accounts_path(user_id), "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"active_slot": 0, "accounts": {}}


def _save_accounts_data(user_id: int, data: dict) -> None:
    try:
        tmp = _accounts_path(user_id) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, _accounts_path(user_id))
    except Exception as e:
        logger.warning(f"multi-account: metallama saqlanmadi ({user_id}): {e}")


def _session_name(user_id: int, slot: int = 0) -> str:
    if slot in (0, None):
        return os.path.join(SESSIONS_DIR, f"user_{user_id}")
    return os.path.join(SESSIONS_DIR, f"user_{user_id}_acc_{int(slot)}")


def get_accounts(user_id: int) -> list:
    data = _load_accounts_data(user_id)
    accounts = []
    seen_slots = set()
    for slot_str, info in (data.get("accounts", {}) or {}).items():
        slot = _as_int(slot_str)
        if slot is None:
            continue
        info = info or {}
        seen_slots.add(slot)
        accounts.append({
            "slot": slot,
            "name": (info.get("name") or info.get("first_name") or f"Nomsiz (Slot {slot})"),
            "tg_id": _as_int(info.get("tg_id")),
            "first_name": info.get("first_name"),
            "added": info.get("added"),
        })

    for slot in list_session_slots(user_id):
        if slot in seen_slots:
            continue
        accounts.append({
            "slot": slot,
            "name": f"Nomsiz (Slot {slot})",
            "tg_id": None,
            "first_name": None,
            "added": None,
        })

    accounts.sort(key=lambda a: a["slot"])
    return accounts


def count_accounts(user_id: int) -> int:
    return len(get_accounts(user_id))


def get_active_slot(user_id: int) -> int:
    data = _load_accounts_data(user_id)
    try:
        return int(data.get("active_slot", 0) or 0)
    except (TypeError, ValueError):
        return 0


def set_active_slot(user_id: int, slot: int) -> bool:
    data = _load_accounts_data(user_id)
    if str(slot) not in data.get("accounts", {}):
        if slot in (0, None) and os.path.exists(_session_name(user_id, 0) + ".session"):
            data.setdefault("accounts", {})["0"] = {
                "name": None,
                "tg_id": None,
                "first_name": None,
                "added": int(time.time()),
            }
        else:
            return False
    data["active_slot"] = int(slot)
    _save_accounts_data(user_id, data)
    return True


def register_account(user_id: int, slot: int, tg_id=None, first_name=None, name=None) -> bool:
    data = _load_accounts_data(user_id)
    accounts = data.setdefault("accounts", {})
    key = str(int(slot))
    prev = accounts.get(key) or {}

    tg = _as_int(tg_id)
    prev_tg = _as_int(prev.get("tg_id"))
    real_name = (first_name or "").strip() or None
    saved_name = (prev.get("name") or "").strip() or None

    if name:
        final_name = name.strip() or real_name
    elif saved_name and (tg is None or prev_tg is None or prev_tg == tg):
        final_name = saved_name
    else:
        final_name = real_name

    accounts[key] = {
        "name": final_name,
        "tg_id": tg,
        "first_name": real_name,
        "added": prev.get("added") or int(time.time()),
    }
    data["active_slot"] = int(slot)
    _save_accounts_data(user_id, data)
    return True


def update_account_name(user_id: int, slot: int, name: str) -> bool:
    name = (name or "").strip()
    if not name:
        return False
    data = _load_accounts_data(user_id)
    acc = data.get("accounts", {}).get(str(slot))
    if not acc:
        return False
    acc["name"] = name
    _save_accounts_data(user_id, data)
    return True


async def ensure_accounts_metadata(user_id: int, bot_tg_id=None) -> bool:
    disk_slots = list_session_slots(user_id)
    if not disk_slots:
        return False

    data = _load_accounts_data(user_id)
    accounts = data.setdefault("accounts", {})
    changed = False

    for key in list(accounts.keys()):
        slot = _as_int(key)
        if slot is None or slot not in disk_slots:
            accounts.pop(key, None)
            changed = True

    for slot in disk_slots:
        if str(slot) not in accounts:
            accounts[str(slot)] = {
                "name": None,
                "tg_id": None,
                "first_name": None,
                "added": int(time.time()),
            }
            changed = True

    active = _as_int(data.get("active_slot"))
    if active is None or active not in disk_slots:
        data["active_slot"] = 0 if 0 in disk_slots else disk_slots[0]
        changed = True

    bot_id = _as_int(bot_tg_id)

    for slot in disk_slots:
        acc = accounts[str(slot)]
        stored_id = _as_int(acc.get("tg_id"))
        polluted = bot_id is not None and stored_id == bot_id
        if stored_id and (acc.get("name") or "").strip() and not polluted:
            continue
        try:
            from session_manager import get_user_client_slot
            client = await get_user_client_slot(user_id, slot)
            me = await client.get_me()
        except Exception as e:
            logger.warning(
                f"ensure_accounts_metadata: slot {slot} get_me failed ({user_id}): {e}"
            )
            continue
        if not me:
            continue
        if stored_id != me.id:
            acc["tg_id"] = me.id
            changed = True
        new_first = me.first_name or None
        if (acc.get("first_name") or None) != new_first:
            acc["first_name"] = new_first
            changed = True
        if not (acc.get("name") or "").strip() or polluted:
            acc["name"] = new_first
            changed = True

    if changed:
        _save_accounts_data(user_id, data)
        logger.info(f"ensure_accounts_metadata: user {user_id} metallama sinxronlandi")
    return changed


async def ensure_slot0_metadata(user_id: int) -> bool:
    return await ensure_accounts_metadata(user_id)


def has_active_sessions(user_id: int) -> bool:
    return bool(list_session_slots(user_id))


ACCOUNT_CONFIRM_TTL = 600

_pending_account_confirmations = {}


def set_pending_confirmation(user_id: int, slot: int, code: str, tg_id=None, first_name=None):
    _pending_account_confirmations[user_id] = {
        "slot": int(slot),
        "code": str(code),
        "tg_id": tg_id,
        "first_name": first_name,
        "created": time.time(),
    }


def get_pending_confirmation(user_id: int):
    return _pending_account_confirmations.get(user_id)


def evict_cached_client(user_id: int, slot: int = 0):
    key = (user_id, slot)
    client = _user_clients.pop(key, None)
    _client_last_used.pop(key, None)
    if client and getattr(client, "is_connected", False):
        try:
            try:
                loop = asyncio.get_running_loop()
                if loop.is_running():
                    loop.create_task(client.disconnect())
            except RuntimeError:
                pass
        except Exception:
            pass


async def invalidate_user_client(user_id: int, slot: int = None):
    if slot is None:
        slot = get_active_slot(user_id)
    key = (user_id, slot)
    user_lock = get_user_lock(user_id, slot)
    async with user_lock:
        client = _user_clients.pop(key, None)
        _client_last_used.pop(key, None)
        if client and getattr(client, "is_connected", False):
            try:
                await asyncio.wait_for(client.disconnect(), timeout=5.0)
            except Exception:
                pass


def move_session_to_final(user_id: int, slot: int = 0) -> bool:
    evict_cached_client(user_id, slot)
    try:
        import shutil
        src = os.path.join(SESSIONS_DIR, "pending", f"user_{user_id}.session")
        if slot:
            dst = _session_name(user_id, slot) + ".session"
        else:
            dst = os.path.join(SESSIONS_DIR, f"user_{user_id}.session")
        if os.path.exists(src):
            os.replace(src, dst)
            for ext in ("-wal", "-shm", "-journal"):
                s = src + ext
                d = dst + ext
                if os.path.exists(s):
                    os.replace(s, d)
        return True
    except Exception as e:
        logger.warning(f"move_session_to_final: {e}")
        return False


def remove_slot_files(user_id: int, slot: int):
    for ext in (".session", ".session-journal", ".session-wal", ".session-shm"):
        p = _session_name(user_id, slot) + ext
        try:
            if os.path.exists(p):
                os.remove(p)
        except Exception as e:
            logger.warning(f"remove_slot_files: {p}: {e}")

def get_user_lock(user_id: int, slot: int = 0) -> asyncio.Lock:
    key = (user_id, slot)
    if key not in _user_locks:
        _user_locks[key] = asyncio.Lock()
    return _user_locks[key]

async def cleanup_idle_clients():
    while True:
        await asyncio.sleep(300)
        try:
            try:
                from eco_mode import get_limits as _lim, is_eco_sync as _eco
                _ttl = float(_lim(_eco()).get("session_idle_ttl", 600.0))
            except Exception:
                _ttl = 600.0
            now = time.time()
            to_remove = []
            for key, last_used in list(_client_last_used.items()):
                if now - last_used > _ttl:
                    to_remove.append(key)
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"Idle cleanup xatosi: {e}")
            continue
                    
        for key in to_remove:
            try:
                user_id, slot = key
                if await is_login_flow_active(user_id):
                    continue
                user_lock = get_user_lock(user_id, slot)
                async with user_lock:
                    client = _user_clients.pop(key, None)
                    _client_last_used.pop(key, None)
                    if client and client.is_connected:
                        try:
                            await client.disconnect()
                            logger.info(f"Idle sessiya yopildi: user={user_id} slot={slot}")
                        except Exception:
                            pass
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.warning(f"Idle cleanup skip {key}: {e}")
                continue
        if to_remove:
            try:
                import gc
                gc.collect()
            except Exception:
                pass

def _client_fingerprint() -> dict:
    import os
    profile = (os.getenv("LOGIN_DEVICE_PROFILE") or "android").strip().lower()
    if profile == "ios":
        return {"device_model": "iPhone 13", "app_version": "11.7.2", "system_version": "iOS 17.5.1"}
    if profile == "windows":
        return {"device_model": "Desktop", "app_version": "6.5.0", "system_version": "Windows 11 Pro 24H2"}
    if profile == "ventologin":
        return {"device_model": "Vento Client", "app_version": "Vento Userbot v3.0", "system_version": "Windows 11 Pro 24H2"}
    return {"device_model": "Samsung SM-A136B", "app_version": "11.8.4", "system_version": "Android 14"}


def _build_user_client(user_id: int, slot: int = 0) -> Client:
    session_name = _session_name(user_id, slot)
    api_id, api_hash = _get_session_api_pair(user_id, slot)
    fp = _client_fingerprint()
    return Client(
        session_name,
        api_id=api_id,
        api_hash=api_hash,
        workdir=BASE_DIR,
        no_updates=False,
        device_model=fp["device_model"],
        app_version=fp["app_version"],
        system_version=fp["system_version"]
    )


def is_login_flow_active_sync(user_id: int) -> bool:
    try:
        _pend = os.path.join(SESSIONS_DIR, "pending")
        for ext in (".session", ".session-journal", ".session-wal", ".session-shm"):
            if os.path.exists(os.path.join(_pend, f"user_{user_id}{ext}")):
                return True
    except Exception:
        pass
    try:
        import sys as _sys
        _mod = _sys.modules.get("login_system.login_states")
        if _mod is not None:
            _mgr = getattr(_mod, "login_state_manager", None)
            _sess = getattr(_mgr, "_sessions", {}).get(int(user_id)) if _mgr else None
            if _sess is not None:
                return True
    except Exception:
        pass
    return False


async def is_login_flow_active(user_id: int) -> bool:
    return is_login_flow_active_sync(user_id)


async def get_user_client_slot(user_id: int, slot: int = 0) -> Client:
    global _cleanup_task
    if _cleanup_task is None:
        _cleanup_task = schedule_guarded("SessionCleanup", cleanup_idle_clients())

    session_file = _session_name(user_id, slot) + ".session"
    if not os.path.exists(session_file):
        raise Exception("sessiya tugagan")

    try:
        from eco_mode import get_mode, get_limits_by_mode
        _mode = await get_mode()
        # Session cheklovi yo'q
        _max_sess = 9999
    except Exception:
        _max_sess = MAX_CONCURRENT_SESSIONS

    key = (user_id, slot)
    user_lock = get_user_lock(user_id, slot)
    async with user_lock:
        _client_last_used[key] = time.time()

        client = _user_clients.get(key)
        if client is not None and client.is_connected:
            return client

        if client is None and len(_user_clients) >= _max_sess:
            raise Exception(f"⚠️ Serverda hozircha ko'p sessiya ochiq! Iltimos, keyinroq urinib ko'ring.")

        client = _build_user_client(user_id, slot)
        _user_clients[key] = client

        try:
            await asyncio.wait_for(client.connect(), timeout=10.0)
        except (AuthKeyUnregistered, AuthKeyDuplicated, SessionExpired, SessionRevoked):
            _user_clients.pop(key, None)
            _client_last_used.pop(key, None)
            raise Exception("sessiya tugagan")
        except Exception as e:
            _user_clients.pop(key, None)
            _client_last_used.pop(key, None)
            if "sessiya" in str(e).lower() or "session" in str(e).lower():
                raise Exception("sessiya tugagan")
            raise e

        return client

async def get_user_client(user_id: int) -> Client:
    slot = get_active_slot(user_id)
    return await get_user_client_slot(user_id, slot)

def has_slot_session(user_id: int, slot: int = 0) -> bool:
    try:
        return os.path.exists(_session_name(user_id, slot) + ".session")
    except Exception:
        return False


async def close_user_client(user_id: int):
    for key in [k for k in list(_user_clients.keys()) if k[0] == user_id]:
        user_lock = get_user_lock(*key)
        async with user_lock:
            client = _user_clients.pop(key, None)
            _client_last_used.pop(key, None)
            if client and client.is_connected:
                try:
                    await asyncio.wait_for(client.disconnect(), timeout=10.0)
                except Exception:
                    pass


async def remove_account_slot(user_id: int, slot: int) -> bool:
    accounts = get_accounts(user_id)
    if not any(a["slot"] == slot for a in accounts):
        return False
    if len(accounts) <= 1:
        return False

    await close_user_client_slot(user_id, slot)

    for ext in (".session", ".session-journal", ".session-wal", ".session-shm"):
        p = _session_name(user_id, slot) + ext
        try:
            if os.path.exists(p):
                os.remove(p)
        except Exception as e:
            logger.warning(f"remove_account_slot: fayl o'chirilmadi ({p}): {e}")

    data = _load_accounts_data(user_id)
    data.get("accounts", {}).pop(str(slot), None)
    if str(data.get("active_slot")) == str(slot):
        remaining = list(data.get("accounts", {}).keys())
        data["active_slot"] = int(remaining[0]) if remaining else 0
    _save_accounts_data(user_id, data)
    return True


async def close_user_client_slot(user_id: int, slot: int):
    key = (user_id, slot)
    user_lock = get_user_lock(user_id, slot)
    async with user_lock:
        client = _user_clients.pop(key, None)
        _client_last_used.pop(key, None)
        if client and client.is_connected:
            try:
                await asyncio.wait_for(client.disconnect(), timeout=10.0)
            except Exception:
                pass


LOGGED_OUT_DIR = os.path.join(SESSIONS_DIR, "logged_out")

_SESSION_FILE_EXTS = (".session", ".session-journal", ".session-wal", ".session-shm")


def get_archived_session_name(user_id: int) -> str:
    return os.path.join(LOGGED_OUT_DIR, f"user_{user_id}")


def has_archived_session(user_id: int) -> bool:
    return os.path.exists(get_archived_session_name(user_id) + ".session")


def archive_user_session(user_id: int) -> bool:
    for slot in list_session_slots(user_id):
        evict_cached_client(user_id, slot)
    evict_cached_client(user_id, 0)

    try:
        os.makedirs(LOGGED_OUT_DIR, exist_ok=True)
    except Exception as e:
        raise Exception(f"Arxiv papkasi yaratib bo'lmadi: {e}")

    targets = [(0, get_archived_session_name(user_id))]
    for slot in list_session_slots(user_id):
        if slot:
            targets.append((slot, get_archived_session_name(user_id) + f"_acc_{slot}"))

    moved = False
    for slot, dst_base in targets:
        src_base = _session_name(user_id, slot)
        for ext in _SESSION_FILE_EXTS:
            src = src_base + ext
            dst = dst_base + ext
            try:
                if os.path.exists(src):
                    if os.path.exists(dst):
                        os.remove(dst)
                    os.replace(src, dst)
                    moved = True
            except Exception as e:
                raise Exception(f"Sessiya faylini arxivlashda xatolik ({slot}{ext}): {e}")
    return moved


async def get_archived_user_client(user_id: int) -> Client:
    if not has_archived_session(user_id):
        raise Exception("sessiya arxivda topilmadi")

    session_name = get_archived_session_name(user_id)
    api_id, api_hash = _get_session_api_pair(user_id)
    fp = _client_fingerprint()
    client = Client(
        session_name,
        api_id=api_id,
        api_hash=api_hash,
        workdir=BASE_DIR,
        no_updates=True,
        device_model=fp["device_model"],
        app_version=fp["app_version"],
        system_version=fp["system_version"]
    )
    try:
        await asyncio.wait_for(client.connect(), timeout=10.0)
    except (AuthKeyUnregistered, AuthKeyDuplicated, SessionExpired, SessionRevoked):
        try:
            await client.disconnect()
        except Exception:
            pass
        raise Exception("sessiya tugagan (arxivdagi sessiya yaroqsiz)")
    except Exception as e:
        try:
            await client.disconnect()
        except Exception:
            pass
        raise e
    return client

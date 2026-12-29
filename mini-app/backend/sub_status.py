import time
from typing import Any, Optional


def build_sub_status(expiry: Optional[Any], is_free: bool, is_admin: bool = False) -> dict:
    now = int(time.time())
    try:
        expiry_ts = int(expiry or 0)
    except (TypeError, ValueError):
        expiry_ts = 0

    is_free = bool(is_free)
    is_admin = bool(is_admin)
    seconds_left = 0 if (is_free or is_admin) else max(0, expiry_ts - now)
    active = is_free or is_admin or seconds_left > 0

    if is_admin:
        status = "VIP"
    elif is_free:
        status = "free"
    elif seconds_left > 0:
        status = "active"
    elif expiry_ts > 0:
        status = "expired"
    else:
        status = "none"

    return {
        "is_free": is_free,
        "expiry_date": expiry_ts,
        "seconds_left": seconds_left,
        "days_left": seconds_left // 86400,
        "is_active": active,
        "has_subscription": active,
        "can_purchase": (not is_free) and (not is_admin) and (not active),
        "subscription_status": status,
        "subscription_expires_at": 0 if is_admin else expiry_ts,
        "subscription_days_left": None if is_admin else (seconds_left // 86400),
        "is_admin": is_admin,
    }

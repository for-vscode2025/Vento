import time
from collections import defaultdict

RATE_LIMITS = {
    "default": {"max_requests": 30, "window": 60},
    "admin": {"max_requests": 60, "window": 60},
    "broadcast": {"max_requests": 1, "window": 300},
    "ban": {"max_requests": 10, "window": 60},
    "start": {"max_requests": 3, "window": 10},
}

rate_limit_store = defaultdict(dict)

def check_rate_limit(user_id: int, action_type: str = "default"):
    limit_config = RATE_LIMITS.get(action_type, RATE_LIMITS["default"])
    max_requests = limit_config["max_requests"]
    window = limit_config["window"]
    
    current_time = time.time()
    user_data = rate_limit_store[user_id]
    
    action_data = user_data.get(action_type)
    
    if action_data is None:
        user_data[action_type] = {"count": 1, "window_start": current_time}
        return True, max_requests - 1
    
    if current_time - action_data["window_start"] > window:
        user_data[action_type] = {"count": 1, "window_start": current_time}
        return True, max_requests - 1
    
    if action_data["count"] >= max_requests:
        return False, 0
    
    action_data["count"] += 1
    remaining = max_requests - action_data["count"]
    return True, remaining

def reset_rate_limit(user_id: int, action_type: str = None):
    if action_type is None:
        rate_limit_store[user_id].clear()
    elif action_type in rate_limit_store[user_id]:
        del rate_limit_store[user_id][action_type]

def get_rate_limit_status(user_id: int, action_type: str = "default") -> dict:
    limit_config = RATE_LIMITS.get(action_type, RATE_LIMITS["default"])
    max_requests = limit_config["max_requests"]
    window = limit_config["window"]
    
    user_data = rate_limit_store[user_id]
    action_data = user_data.get(action_type)
    
    if action_data is None:
        return {
            "count": 0,
            "max_requests": max_requests,
            "window": window,
            "remaining": max_requests,
            "reset_time": 0
        }
    
    current_time = time.time()
    if current_time - action_data["window_start"] > window:
        return {
            "count": 0,
            "max_requests": max_requests,
            "window": window,
            "remaining": max_requests,
            "reset_time": 0
        }
    
    remaining = max(0, max_requests - action_data["count"])
    reset_time = action_data["window_start"] + window
    
    return {
        "count": action_data["count"],
        "max_requests": max_requests,
        "window": window,
        "remaining": remaining,
        "reset_time": reset_time
    }

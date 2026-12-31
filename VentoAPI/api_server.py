import sys
import os
import importlib.util
import logging

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
GHOST_DIR = os.path.join(os.path.dirname(BASE_DIR), "VentoGhost")

# VentoAPI's own modules MUST be imported before VentoGhost is put on sys.path,
# otherwise `import config` / `import db` would resolve to VentoGhost's modules.
import config
import db

logger = logging.getLogger(__name__)

_ventoapi_uname_cache = {"v": "", "ts": 0.0}


def _ventoapi_bot_username() -> str:
    """Resolve this service's own bot username via getMe (cached 1h)."""
    import time as _t
    now = _t.time()
    if _ventoapi_uname_cache["v"] and now - _ventoapi_uname_cache["ts"] < 3600:
        return _ventoapi_uname_cache["v"]
    uname = ""
    try:
        token = config.get_bot_token_from_db()
        if token:
            import json
            import urllib.request
            with urllib.request.urlopen(
                f"https://api.telegram.org/bot{token}/getMe", timeout=5
            ) as r:
                uname = (json.loads(r.read().decode())
                         .get("result", {}).get("username", "") or "")
    except Exception:
        uname = ""
    if uname:
        _ventoapi_uname_cache.update({"v": uname, "ts": now})
    return uname or "VentoAPI_Bot"


def _load_ghost_bot():
    """Load VentoGhost/bot.py under an isolated module name.

    VentoGhost/bot.py does `import config` / `import db` internally and expects
    VentoGhost's own modules. We temporarily swap sys.modules['config']/['db']
    while it executes, then restore VentoAPI's modules.
    """
    ghost_config_path = os.path.join(GHOST_DIR, "config.py")
    ghost_db_path = os.path.join(GHOST_DIR, "db.py")
    ghost_bot_path = os.path.join(GHOST_DIR, "bot.py")

    saved = {k: sys.modules.get(k) for k in ("config", "db", "ventoghost_bot")}

    def _load(name, path):
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        return mod

    try:
        _load("config", ghost_config_path)
        _load("db", ghost_db_path)
        spec = importlib.util.spec_from_file_location("ventoghost_bot", ghost_bot_path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["ventoghost_bot"] = mod
        spec.loader.exec_module(mod)
        return mod
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v


try:
    _ghost = _load_ghost_bot()
    fetch_stories_for_api = _ghost.fetch_stories_for_api
    fetch_posts_for_api = _ghost.fetch_posts_for_api
except Exception as e:
    logger.error(f"VentoGhost API bridge unavailable: {e}")

    async def fetch_stories_for_api(target):
        return {"error": "VentoGhost bridge unavailable"}

    async def fetch_posts_for_api(target):
        return {"error": "VentoGhost bridge unavailable"}

from fastapi import FastAPI, HTTPException, Header
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
import httpx
import asyncio
import hmac

app = FastAPI(title="VentoAPI", version="1.0.0")

_public_dir = os.path.join(BASE_DIR, "public")
if os.path.isdir(_public_dir):
    app.mount("/public", StaticFiles(directory=_public_dir), name="public")


# ---------- API key auth + scope enforcement ----------

_KEY_SCOPES = {
    "vapi-ai-": "ai",
    "vapi-gh-": "ghost",
    "vapi-vc-": "core",
}

# Which key scopes may access each endpoint family. "generic" (vapi-sk-) is legacy full-access.
_SCOPE_RULES = {
    "ai": {"ai", "generic"},
    "ghost": {"ghost", "generic"},
    "core": {"core", "generic"},
}


def _key_scope(api_key: str) -> str:
    for prefix, scope in _KEY_SCOPES.items():
        if api_key.startswith(prefix):
            return scope
    return "generic"


async def verify_api_key(authorization: str = None, required_scope: str = None, x_vento_cert: str = None):
    """Validate Bearer API key. Returns user_id.
    Raises 401 on missing/invalid key, 403 on scope mismatch or missing/invalid cert."""
    if not authorization:
        raise HTTPException(status_code=401, detail="Missing API key")
    api_key = authorization[7:] if authorization.startswith("Bearer ") else authorization
    user_id = db.validate_api_key(api_key)
    if not user_id:
        raise HTTPException(status_code=401, detail="Invalid or expired API key")
    key_row = db.get_api_key_row_by_key(api_key)
    if key_row and key_row.get("cert_required"):
        if not db.verify_key_certificate(key_row, x_vento_cert):
            raise HTTPException(status_code=403, detail="Missing or invalid Vento Security Certificate (X-Vento-Cert)")
    if required_scope:
        scope = _key_scope(api_key)
        allowed = _SCOPE_RULES.get(required_scope, {required_scope, "generic"})
        if scope not in allowed:
            raise HTTPException(
                status_code=403,
                detail=f"Key type '{scope}' has no access to this endpoint (requires '{required_scope}')",
            )
    return user_id


def _safe_post(m):
    """Serialize a pyrogram Message/post to a JSON-safe dict."""
    try:
        sender = getattr(m, "from_user", None)
        return {
            "id": getattr(m, "id", None),
            "date": getattr(m, "date", None).isoformat() if getattr(m, "date", None) else None,
            "text": (getattr(m, "text", None) or getattr(m, "caption", None) or "")[:500],
            "sender_id": getattr(sender, "id", None),
            "sender_username": getattr(sender, "username", None),
        }
    except Exception:
        return {"id": getattr(m, "id", None)}


@app.get("/")
async def root():
    return {"service": "VentoAPI", "version": "1.0.0", "status": "running"}


@app.get("/v1/models")
async def list_models(authorization: str = Header(None), x_vento_cert: str = Header(None)):
    await verify_api_key(authorization, "ai", x_vento_cert)
    models = db.get_ai_models()
    return {
        "object": "list",
        "data": [
            {
                "id": m[1],
                "object": "model",
                "owned_by": m[5],
                "pricing": m[3]
            }
            for m in models
        ]
    }


@app.post("/v1/chat/completions")
async def chat_completions(request: dict, authorization: str = Header(None), x_vento_cert: str = Header(None)):
    user_id = await verify_api_key(authorization, "ai", x_vento_cert)

    model = request.get("model")
    messages = request.get("messages", [])

    if not model or not messages:
        raise HTTPException(status_code=400, detail="Missing model or messages")

    # Check provider availability BEFORE charging VenCoin
    providers = db.get_ai_providers()
    if not providers:
        raise HTTPException(status_code=503, detail="No AI providers available")

    price = db.get_model_price(model)
    success, new_balance = db.deduct_vencoin(user_id, price)
    if not success:
        raise HTTPException(status_code=402, detail=f"Insufficient VenCoin. Required: {db.fmt_vc(price)}")

    provider = providers[0]
    provider_name, api_key, base_url, _ = provider

    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(
                f"{base_url}/v1/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
                json=request,
                timeout=60.0
            )
            response.raise_for_status()
            return response.json()
    except httpx.HTTPStatusError as e:
        db.add_vencoin(user_id, price)  # Refund on error
        raise HTTPException(status_code=e.response.status_code, detail=e.response.text)
    except Exception as e:
        db.add_vencoin(user_id, price)  # Refund on error
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/v1/ghost/stories/{target}")
async def ghost_stories(target: str, authorization: str = Header(None), x_vento_cert: str = Header(None)):
    user_id = await verify_api_key(authorization, "ghost", x_vento_cert)

    price = config.GHOST_STORY_COST
    success, _ = db.deduct_vencoin(user_id, price)
    if not success:
        raise HTTPException(status_code=402, detail=f"Insufficient VenCoin. Required: {db.fmt_vc(price)}")

    stories = await fetch_stories_for_api(target)
    if isinstance(stories, dict) and "error" in stories:
        db.add_vencoin(user_id, price)  # Refund on error
        raise HTTPException(status_code=503, detail=stories["error"])

    return {"target": target, "stories": stories}


@app.get("/v1/ghost/posts/{target}")
async def ghost_posts(target: str, authorization: str = Header(None), x_vento_cert: str = Header(None)):
    user_id = await verify_api_key(authorization, "ghost", x_vento_cert)

    price = config.GHOST_POST_COST
    success, _ = db.deduct_vencoin(user_id, price)
    if not success:
        raise HTTPException(status_code=402, detail=f"Insufficient VenCoin. Required: {db.fmt_vc(price)}")

    posts = await fetch_posts_for_api(target)
    if isinstance(posts, dict) and "error" in posts:
        db.add_vencoin(user_id, price)  # Refund on error
        raise HTTPException(status_code=503, detail=posts["error"])

    if isinstance(posts, list):
        posts = [_safe_post(m) for m in posts]

    return {"target": target, "posts": posts}


@app.get("/v1/key/ping", include_in_schema=False)
async def key_ping(
    authorization: str = Header(None),
    x_vento_cert: str = Header(None),
    x_internal_bot_secret: str = Header(None),
):
    """Bot-only internal key test. Requires X-Internal-Bot-Secret (derived from
    API_HASH). Runs full key validation WITHOUT deducting VenCoin."""
    expected_secret = config.INTERNAL_PING_SECRET
    if not x_internal_bot_secret or not hmac.compare_digest(str(x_internal_bot_secret), expected_secret):
        raise HTTPException(status_code=403, detail=f"External ping requests are forbidden. Use @{_ventoapi_bot_username()}.")

    if not authorization:
        raise HTTPException(status_code=401, detail="Missing API key")
    api_key = authorization[7:] if authorization.startswith("Bearer ") else authorization
    user_id = db.validate_api_key(api_key)  # existence + active + expiration
    if not user_id:
        raise HTTPException(status_code=401, detail="Invalid or expired API key")
    key_row = db.get_api_key_row_by_key(api_key)
    if key_row and key_row.get("cert_required"):
        if not db.verify_key_certificate(key_row, x_vento_cert):
            raise HTTPException(status_code=403, detail="Missing or invalid Vento Security Certificate (X-Vento-Cert)")
    scope = _key_scope(api_key)
    return {
        "ok": True,
        "key_id": key_row["id"] if key_row else None,
        "scope": scope,
        "cert_required": bool(key_row and key_row.get("cert_required")),
    }


@app.get("/v1/vento/status")
async def vento_status(authorization: str = Header(None), x_vento_cert: str = Header(None)):
    await verify_api_key(authorization, "core", x_vento_cert)
    return JSONResponse(
        status_code=501,
        content={"status": "coming_soon", "service": "vento_status"}
    )


@app.get("/v1/music/search")
async def music_search(authorization: str = Header(None), x_vento_cert: str = Header(None)):
    await verify_api_key(authorization, "core", x_vento_cert)
    return JSONResponse(
        status_code=501,
        content={"status": "coming_soon", "service": "music_search"}
    )


if __name__ == "__main__":
    import uvicorn
    db.init_ventoapi_db()
    uvicorn.run(app, host="0.0.0.0", port=config.VENTOAPI_PORT)

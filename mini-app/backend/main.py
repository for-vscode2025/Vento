from contextlib import asynccontextmanager
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
import os
import time
import logging
import asyncio
import json
import random
from typing import Dict, Set, Optional

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

# Load .env from main bot directory as primary, then local backend .env as fallback
if os.getenv("RAILWAY_ENVIRONMENT") is None:
    from dotenv import load_dotenv
    # Try loading from main bot .env first
    bot_env_path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "Vento", ".env")
    if os.path.exists(bot_env_path):
        load_dotenv(bot_env_path)
        logger.info(f"📂 Loaded .env from bot: {bot_env_path}")
    # Local backend .env fills any keys not already set (no override)
    load_dotenv()
    logger.info("📂 Loaded local backend .env fallback")
else:
    logger.info("☁️ Running on Railway - skipping .env file")

from db import get_pool, close_pool, ensure_mini_app_tables


@asynccontextmanager
async def lifespan(app):
    # DIAGNOSTIC LOGGING - Startup
    logger.info("=" * 60)
    logger.info("🚀 VENTO MINI APP BACKEND STARTING")
    logger.info("=" * 60)
    logger.info(f"🔧 PORT from env: {os.getenv('PORT', 'NOT SET')}")
    logger.info(f"🔧 DATABASE_URL set: {'YES' if os.getenv('DATABASE_URL') else 'NO'}")
    logger.info(f"🔧 BOT_TOKEN set: {'YES' if os.getenv('BOT_TOKEN') else 'NO'}")
    logger.info(f"🔧 VENTO_ALLOWED_ORIGINS: {os.getenv('VENTO_ALLOWED_ORIGINS', 'NOT SET')}")
    logger.info(f"🔧 DEV_MODE: {os.getenv('DEV_MODE', 'NOT SET')}")
    logger.info(f"🔧 RAILWAY_ENVIRONMENT: {os.getenv('RAILWAY_ENVIRONMENT', 'NOT SET')}")
    logger.info("=" * 60)
    
    pool = await get_pool()
    logger.info("✅ Database pool initialized")
    await ensure_mini_app_tables(pool)
    logger.info("✅ Mini App tables ensured")
    yield
    await close_pool()
    logger.info("🛑 Database pool closed")


app = FastAPI(title="Vento Mini App API", version="1.0.0", lifespan=lifespan)

allowed_origins_env = os.getenv("VENTO_ALLOWED_ORIGINS", "")
mini_app_url = os.getenv("MINI_APP_URL", "")
if allowed_origins_env:
    allowed_origins = [o.strip() for o in allowed_origins_env.split(",") if o.strip()]
else:
    allowed_origins = []

# Always allow local development origins
allowed_origins.extend([
    "http://localhost:5173",
    "http://localhost:8080",
    "http://127.0.0.1:5173",
    "http://127.0.0.1:8080",
])

# Add MINI_APP_URL if set and HTTPS
if mini_app_url and mini_app_url.startswith("https://"):
    allowed_origins.append(mini_app_url)

# Fallback to wildcard for Railway production
if not allowed_origins:
    allowed_origins = ["https://vento-production-c29e.up.railway.app", "*"]

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

from routers import users, subscription, commands, admin, stats, login, dashboard, gifts, vencoin, engage, ventotv, settings, drop, cast, enhance

# Dashboard router first so GET /api/stats (community) wins over /api/stats/ (user stats)
app.include_router(dashboard.router, prefix="/api", tags=["Dashboard"])
app.include_router(gifts.router, prefix="/api/gifts", tags=["Gifts"])
app.include_router(vencoin.router, prefix="/api/vencoin", tags=["VenCoin"])
app.include_router(engage.promo_router, prefix="/api/promo", tags=["Promo"])
app.include_router(engage.quests_router, prefix="/api/quests", tags=["Quests"])
app.include_router(users.router, prefix="/api/users", tags=["Users"])
app.include_router(subscription.router, prefix="/api/subscription", tags=["Subscription"])
app.include_router(commands.router, prefix="/api/commands", tags=["Commands"])
app.include_router(admin.router, prefix="/api/admin", tags=["Admin"])
app.include_router(stats.router, prefix="/api/stats", tags=["Stats"])
app.include_router(login.router, prefix="/api/login", tags=["Login"])
app.include_router(ventotv.router, prefix="/api/ventotv", tags=["VentoTV"])
app.include_router(drop.router, prefix="/api/drop", tags=["VentoDrop"])
app.include_router(cast.router, prefix="/api/cast", tags=["VentoCast"])
app.include_router(enhance.router, prefix="/api/enhance", tags=["VentoEnhance"])

# VentoMusic router — isolated so a broken service can NEVER 502 the whole Mini App
try:
    from routers import music
    app.include_router(music.router, prefix="/api/music", tags=["VentoMusic"])
except Exception as e:
    logger.error(f"[VentoMusic] router disabled due to import error: {e}")
app.include_router(settings.router, prefix="/api/settings", tags=["Settings"])

# ===== Arena WebSocket Multiplayer =====

# Weapon damage values
WEAPON_DAMAGE = {
    "M416": 26,
    "AKM": 34,
    "AWM": 95
}

HEADSHOT_MULTIPLIER = 1.8

# Queue: {(map, mode): [players]}
# Room: {room_id: {"map": str, "mode": str, "players": {uid: data}, "team_alpha": [uids], "team_bravo": [uids], "scores": {"alpha": 0, "bravo": 0}, "blue_zone": {"center": [x,z], "radius": r, "shrink_start": ts}}}
arena_queue: Dict[tuple, list] = {}
arena_rooms: Dict[str, dict] = {}
arena_connections: Dict[int, WebSocket] = {}  # uid -> websocket

def generate_room_id() -> str:
    return f"room_{int(time.time() * 1000)}_{random.randint(1000, 9999)}"

def get_queue_key(map_name: str, mode: str) -> tuple:
    return (map_name, mode)

def get_players_needed(mode: str) -> int:
    return 4 if mode == "2v2" else 6 if mode == "3v3" else 2

@app.websocket("/ws/arena")
async def arena_websocket(websocket: WebSocket):
    await websocket.accept()
    uid = None
    
    try:
        # First message must be auth with uid
        auth_msg = await websocket.receive_json()
        if auth_msg.get("type") != "AUTH":
            await websocket.close(code=4000, reason="AUTH required")
            return
        
        uid = auth_msg.get("uid")
        if not uid:
            await websocket.close(code=4001, reason="Invalid UID")
            return
        
        arena_connections[uid] = websocket
        logger.info(f"[ARENA] Player {uid} connected")
        
        while True:
            msg = await websocket.receive_json()
            msg_type = msg.get("type")
            
            # PING -> PONG
            if msg_type == "PING":
                await websocket.send_json({
                    "type": "PONG",
                    "ts": msg.get("ts", time.time())
                })
            
            # JOIN_QUEUE
            elif msg_type == "JOIN_QUEUE":
                map_name = msg.get("map", "CYBER_DOCK")
                mode = msg.get("mode", "2v2")
                player_name = msg.get("name", f"Player_{uid}")
                
                queue_key = get_queue_key(map_name, mode)
                if queue_key not in arena_queue:
                    arena_queue[queue_key] = []
                
                # Check if already in queue
                for p in arena_queue[queue_key]:
                    if p["uid"] == uid:
                        break
                else:
                    arena_queue[queue_key].append({
                        "uid": uid,
                        "name": player_name,
                        "map": map_name,
                        "mode": mode
                    })
                
                needed = get_players_needed(mode)
                count = len(arena_queue[queue_key])
                
                # Broadcast queue update
                for p in arena_queue[queue_key]:
                    if p["uid"] in arena_connections:
                        try:
                            await arena_connections[p["uid"]].send_json({
                                "type": "QUEUE_UPDATE",
                                "count": count,
                                "needed": needed,
                                "players": [{"uid": p["uid"], "name": p["name"]} for p in arena_queue[queue_key]]
                            })
                        except:
                            pass
                
                # Check if queue is full
                if count >= needed:
                    # Create room
                    room_id = generate_room_id()
                    players = arena_queue[queue_key][:needed]
                    arena_queue[queue_key] = arena_queue[queue_key][needed:]
                    
                    # Split into teams
                    random.shuffle(players)
                    team_alpha = players[:needed//2]
                    team_bravo = players[needed//2:]
                    
                    # Initialize room
                    arena_rooms[room_id] = {
                        "map": map_name,
                        "mode": mode,
                        "players": {p["uid"]: {
                            "uid": p["uid"],
                            "name": p["name"],
                            "team": "ALPHA" if p in team_alpha else "BRAVO",
                            "hp": 100,
                            "armor": 50,
                            "weapon": "M416",
                            "x": 0,
                            "y": 0,
                            "z": 0,
                            "yaw": 0,
                            "pitch": 0,
                            "in_vehicle": False,
                            "vehicle_id": None,
                            "alive": True
                        } for p in players},
                        "team_alpha": [p["uid"] for p in team_alpha],
                        "team_bravo": [p["uid"] for p in team_bravo],
                        "scores": {"alpha": 0, "bravo": 0},
                        "blue_zone": {
                            "center": [0, 0],
                            "radius": 120 if map_name == "APEX_VALLEY" else 50,
                            "shrink_start": time.time() + 60
                        } if map_name == "APEX_VALLEY" else None
                    }
                    
                    # Assign spawn coordinates
                    spawn_points_alpha = [[-20, 0, -20], [-20, 0, 20], [-30, 0, 0]]
                    spawn_points_bravo = [[20, 0, -20], [20, 0, 20], [30, 0, 0]]
                    
                    for i, p_uid in enumerate(arena_rooms[room_id]["team_alpha"]):
                        spawn = spawn_points_alpha[i % len(spawn_points_alpha)]
                        arena_rooms[room_id]["players"][p_uid]["x"] = spawn[0]
                        arena_rooms[room_id]["players"][p_uid]["z"] = spawn[2]
                    
                    for i, p_uid in enumerate(arena_rooms[room_id]["team_bravo"]):
                        spawn = spawn_points_bravo[i % len(spawn_points_bravo)]
                        arena_rooms[room_id]["players"][p_uid]["x"] = spawn[0]
                        arena_rooms[room_id]["players"][p_uid]["z"] = spawn[2]
                    
                    # Broadcast MATCH_START
                    for p in players:
                        if p["uid"] in arena_connections:
                            try:
                                await arena_connections[p["uid"]].send_json({
                                    "type": "MATCH_START",
                                    "room_id": room_id,
                                    "map": map_name,
                                    "mode": mode,
                                    "team": "ALPHA" if p in team_alpha else "BRAVO",
                                    "spawn": arena_rooms[room_id]["players"][p["uid"]],
                                    "team_alpha": [arena_rooms[room_id]["players"][uid]["name"] for uid in arena_rooms[room_id]["team_alpha"]],
                                    "team_bravo": [arena_rooms[room_id]["players"][uid]["name"] for uid in arena_rooms[room_id]["team_bravo"]]
                                })
                            except:
                                pass
                    
                    logger.info(f"[ARENA] Room {room_id} created with {len(players)} players")
            
            # STATE (player sync)
            elif msg_type == "STATE":
                room_id = msg.get("room_id")
                if room_id and room_id in arena_rooms and uid in arena_rooms[room_id]["players"]:
                    player = arena_rooms[room_id]["players"][uid]
                    player["x"] = msg.get("x", player["x"])
                    player["y"] = msg.get("y", player["y"])
                    player["z"] = msg.get("z", player["z"])
                    player["yaw"] = msg.get("yaw", player["yaw"])
                    player["pitch"] = msg.get("pitch", player["pitch"])
                    player["weapon"] = msg.get("weapon", player["weapon"])
                    player["in_vehicle"] = msg.get("in_vehicle", False)
                    player["vehicle_id"] = msg.get("vehicle_id")
                    
                    # Broadcast to other players
                    for p_uid, p_data in arena_rooms[room_id]["players"].items():
                        if p_uid != uid and p_uid in arena_connections:
                            try:
                                await arena_connections[p_uid].send_json({
                                    "type": "PLAYER_UPDATE",
                                    "uid": uid,
                                    "x": player["x"],
                                    "y": player["y"],
                                    "z": player["z"],
                                    "yaw": player["yaw"],
                                    "pitch": player["pitch"],
                                    "weapon": player["weapon"],
                                    "hp": player["hp"],
                                    "armor": player["armor"],
                                    "team": player["team"]
                                })
                            except:
                                pass
            
            # SHOOT
            elif msg_type == "SHOOT":
                room_id = msg.get("room_id")
                target_uid = msg.get("target_uid")
                weapon = msg.get("weapon", "M416")
                is_headshot = msg.get("headshot", False)
                
                if room_id and room_id in arena_rooms and uid in arena_rooms[room_id]["players"]:
                    if target_uid and target_uid in arena_rooms[room_id]["players"]:
                        target = arena_rooms[room_id]["players"][target_uid]
                        if not target["alive"]:
                            return
                        
                        damage = WEAPON_DAMAGE.get(weapon, 26)
                        if is_headshot:
                            damage = int(damage * HEADSHOT_MULTIPLIER)
                        
                        # Apply damage to armor first
                        if target["armor"] > 0:
                            if target["armor"] >= damage:
                                target["armor"] -= damage
                                damage = 0
                            else:
                                damage -= target["armor"]
                                target["armor"] = 0
                        
                        # Apply remaining damage to HP
                        target["hp"] -= damage
                        
                        # Broadcast DAMAGE
                        for p_uid in arena_rooms[room_id]["players"]:
                            if p_uid in arena_connections:
                                try:
                                    await arena_connections[p_uid].send_json({
                                        "type": "DAMAGE",
                                        "attacker": uid,
                                        "victim": target_uid,
                                        "damage": WEAPON_DAMAGE.get(weapon, 26) + (int(WEAPON_DAMAGE.get(weapon, 26) * (HEADSHOT_MULTIPLIER - 1)) if is_headshot else 0),
                                        "weapon": weapon,
                                        "headshot": is_headshot,
                                        "victim_hp": target["hp"],
                                        "victim_armor": target["armor"]
                                    })
                                except:
                                    pass
                        
                        # Check for kill
                        if target["hp"] <= 0:
                            target["alive"] = False
                            attacker_team = arena_rooms[room_id]["players"][uid]["team"]
                            victim_team = target["team"]
                            
                            if attacker_team == "ALPHA":
                                arena_rooms[room_id]["scores"]["alpha"] += 1
                            else:
                                arena_rooms[room_id]["scores"]["bravo"] += 1
                            
                            # Broadcast KILL
                            for p_uid in arena_rooms[room_id]["players"]:
                                if p_uid in arena_connections:
                                    try:
                                        await arena_connections[p_uid].send_json({
                                            "type": "KILL",
                                            "killer": uid,
                                            "victim": target_uid,
                                            "weapon": weapon,
                                            "team_scores": arena_rooms[room_id]["scores"]
                                        })
                                    except:
                                        pass
                            
                            # Check win condition for TDM
                            if arena_rooms[room_id]["map"] == "CYBER_DOCK":
                                if arena_rooms[room_id]["scores"]["alpha"] >= 20:
                                    await broadcast_room_end(room_id, "ALPHA")
                                elif arena_rooms[room_id]["scores"]["bravo"] >= 20:
                                    await broadcast_room_end(room_id, "BRAVO")
                            else:
                                # Check if one team eliminated in BR
                                alpha_alive = any(arena_rooms[room_id]["players"][uid]["alive"] for uid in arena_rooms[room_id]["team_alpha"])
                                bravo_alive = any(arena_rooms[room_id]["players"][uid]["alive"] for uid in arena_rooms[room_id]["team_bravo"])
                                
                                if not alpha_alive or not bravo_alive:
                                    winner = "ALPHA" if alpha_alive else "BRAVO"
                                    await broadcast_room_end(room_id, winner)
            
            # VEHICLE_UPDATE
            elif msg_type == "VEHICLE_UPDATE":
                room_id = msg.get("room_id")
                vehicle_id = msg.get("vehicle_id")
                x = msg.get("x")
                z = msg.get("z")
                yaw = msg.get("yaw")
                
                if room_id and room_id in arena_rooms:
                    for p_uid, p_data in arena_rooms[room_id]["players"].items():
                        if p_uid != uid and p_uid in arena_connections:
                            try:
                                await arena_connections[p_uid].send_json({
                                    "type": "VEHICLE_UPDATE",
                                    "vehicle_id": vehicle_id,
                                    "x": x,
                                    "z": z,
                                    "yaw": yaw
                                })
                            except:
                                pass
    
    except WebSocketDisconnect:
        logger.info(f"[ARENA] Player {uid} disconnected")
    except Exception as e:
        logger.error(f"[ARENA] WebSocket error for {uid}: {e}")
    finally:
        if uid and uid in arena_connections:
            del arena_connections[uid]
            # Remove from queue
            for queue_key in list(arena_queue.keys()):
                arena_queue[queue_key] = [p for p in arena_queue[queue_key] if p["uid"] != uid]
                if not arena_queue[queue_key]:
                    del arena_queue[queue_key]

async def broadcast_room_end(room_id: str, winner: str):
    """Broadcast match end to all players in room."""
    if room_id not in arena_rooms:
        return
    
    for p_uid in arena_rooms[room_id]["players"]:
        if p_uid in arena_connections:
            try:
                await arena_connections[p_uid].send_json({
                    "type": "MATCH_END",
                    "winner": winner,
                    "scores": arena_rooms[room_id]["scores"]
                })
            except:
                pass
    
    # Clean up room after delay
    await asyncio.sleep(10)
    if room_id in arena_rooms:
        del arena_rooms[room_id]


@app.exception_handler(Exception)
async def unhandled_exception_handler(request, exc):
    import traceback
    logger.error(
        "❌ Unhandled API error on %s %s:\n%s",
        request.method, request.url.path, traceback.format_exc(),
    )
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=500, content={"detail": "Internal Server Error"})


# Mount static files from frontend dist
frontend_dist = os.path.join(os.path.dirname(os.path.dirname(__file__)), "frontend", "dist")
if os.path.exists(frontend_dist):
    app.mount("/static", StaticFiles(directory=frontend_dist), name="static")
    # Mount vos directory for iOS simulator
    vos_dist = os.path.join(frontend_dist, "vos")
    if os.path.exists(vos_dist):
        app.mount("/vos", StaticFiles(directory=vos_dist, html=True), name="vos")
    # Mount devil directory for Level Devil game
    devil_dist = os.path.join(frontend_dist, "devil")
    if os.path.exists(devil_dist):
        app.mount("/devil", StaticFiles(directory=devil_dist, html=True), name="devil")


@app.get("/")
async def root():
    if os.path.exists(frontend_dist):
        return FileResponse(os.path.join(frontend_dist, "index.html"))
    return {"status": "ok", "message": "Vento Mini App API is running"}


@app.get("/vos")
async def vos_root_redirect():
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url="/vos/", status_code=307)


@app.get("/devil")
async def devil_root_redirect():
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url="/devil/", status_code=307)


@app.get("/vos/{path:path}")
async def vos_files(path: str):
    """Serve iOS simulator static files"""
    vos_dist = os.path.join(frontend_dist, "vos")
    file_path = os.path.join(vos_dist, path)
    if os.path.exists(file_path) and os.path.isfile(file_path):
        return FileResponse(file_path)
    # Fallback to index.html for SPA routing
    index_path = os.path.join(vos_dist, "index.html")
    if os.path.exists(index_path):
        return FileResponse(index_path)
    return {"error": "Not found"}


@app.get("/devil/{path:path}")
async def devil_files(path: str):
    """Serve Level Devil game static files"""
    devil_dist = os.path.join(frontend_dist, "devil")
    file_path = os.path.join(devil_dist, path)
    if os.path.exists(file_path) and os.path.isfile(file_path):
        return FileResponse(file_path)
    # Fallback to index.html for SPA routing
    index_path = os.path.join(devil_dist, "index.html")
    if os.path.exists(index_path):
        return FileResponse(index_path)
    return {"error": "Not found"}


@app.get("/health")
async def health():
    return {"status": "healthy", "timestamp": int(time.time())}


@app.get("/debug")
async def debug():
    """Diagnostic endpoint to verify environment variables"""
    return {
        "port": os.getenv("PORT", "NOT SET"),
        "database_url_set": bool(os.getenv("DATABASE_URL")),
        "bot_token_set": bool(os.getenv("BOT_TOKEN")),
        "allowed_origins": os.getenv("VENTO_ALLOWED_ORIGINS", "NOT SET"),
        "dev_mode": os.getenv("DEV_MODE", "NOT SET"),
        "railway_env": os.getenv("RAILWAY_ENVIRONMENT", "NOT SET"),
    }


_bot_info_cache = {"username": None, "ts": 0.0}


@app.get("/api/bot-info")
async def bot_info():
    """Public endpoint: real bot username via Telegram getMe (cached 1h)."""
    now = time.time()
    if _bot_info_cache["username"] and now - _bot_info_cache["ts"] < 3600:
        return {"username": _bot_info_cache["username"]}
    try:
        import httpx
        token = os.getenv("BOT_TOKEN", "")
        async with httpx.AsyncClient(timeout=8) as client:
            r = await client.get(f"https://api.telegram.org/bot{token}/getMe")
            if r.status_code == 200:
                un = (r.json().get("result") or {}).get("username")
                if un:
                    _bot_info_cache["username"] = un
                    _bot_info_cache["ts"] = now
                    return {"username": un}
    except Exception as e:
        logger.debug(f"bot-info getMe failed: {e}")
    return {"username": _bot_info_cache["username"] or ""}


@app.get("/{path:path}")
async def catch_all(path: str):
    if path.startswith("api/"):
        return {"detail": "Not Found"}
    if os.path.exists(frontend_dist):
        file_path = os.path.join(frontend_dist, path)
        if os.path.exists(file_path) and os.path.isfile(file_path):
            return FileResponse(file_path)
        return FileResponse(os.path.join(frontend_dist, "index.html"))
    return {"status": "ok", "message": "Vento Mini App API is running"}


if __name__ == "__main__":
    import uvicorn
    logger.info("🚀 Starting Uvicorn strictly on port 8080")
    uvicorn.run("main:app", host="0.0.0.0", port=8080)

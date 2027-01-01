"""VentoCast — real-time Live Watch Party & synchronized chat rooms.

100% zero-disk & ultra-lightweight RAM:
- Active rooms + last 50 chat messages per room live purely in memory.
- Rooms with zero participants for > 5 minutes are auto-destroyed.
- Video bytes are NEVER proxied through Python — clients play the VentoTV
  HLS stream directly; only sync events (play/pause/seek/channel) are relayed.

REST:
- POST /api/cast/create        -> create room from a VentoTV channel
- GET  /api/cast/rooms         -> public room list (for the Telegram bot)
- GET  /api/cast/{room_code}   -> room state + participants + recent messages
- DELETE /api/cast/{room_code} -> host ends the room

WebSocket: /api/cast/ws/{room_code}?initData=<telegram initData>
Events: presence | chat | reaction | sync (host) | kick (host) | end (host)
"""
import asyncio
import logging
import time
import random
from collections import deque
from typing import Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect, Query
from pydantic import BaseModel

from auth import get_current_user, validate_telegram_init_data

logger = logging.getLogger(__name__)
router = APIRouter()

EMPTY_ROOM_TTL = 300          # 5 minutes
CLEANUP_INTERVAL = 60
MAX_CHAT_LEN = 300
CHAT_RATE_LIMIT = 1.0         # 1 msg/sec per user
ALLOWED_REACTIONS = {"🔥", "⚽️", "😂", "❤️", "👏"}


class Room:
    __slots__ = (
        "room_code", "title", "host_id", "host_name", "stream_url",
        "channel_name", "is_playing", "playback_time", "participants",
        "banned_ids", "messages", "created_at", "last_activity",
        "last_chat_ts",
    )

    def __init__(self, room_code: str, title: str, host_id: int, host_name: str,
                 stream_url: str, channel_name: str):
        self.room_code = room_code
        self.title = title
        self.host_id = host_id
        self.host_name = host_name
        self.stream_url = stream_url
        self.channel_name = channel_name
        self.is_playing = True
        self.playback_time = 0.0
        self.participants: Dict[int, dict] = {}
        self.banned_ids: set = set()
        self.messages: deque = deque(maxlen=50)
        self.created_at = time.time()
        self.last_activity = time.time()
        self.last_chat_ts: Dict[int, float] = {}

    def touch(self):
        self.last_activity = time.time()


class CastRoomManager:
    def __init__(self):
        self.rooms: Dict[str, Room] = {}
        self._cleanup_task: Optional[asyncio.Task] = None

    def start(self):
        if self._cleanup_task is None:
            self._cleanup_task = asyncio.create_task(self._cleanup_loop())

    def stop(self):
        if self._cleanup_task:
            self._cleanup_task.cancel()
            self._cleanup_task = None

    async def _cleanup_loop(self):
        while True:
            try:
                await asyncio.sleep(CLEANUP_INTERVAL)
                now = time.time()
                dead = [
                    code for code, r in self.rooms.items()
                    if not r.participants and (now - r.last_activity) > EMPTY_ROOM_TTL
                ]
                for code in dead:
                    self.rooms.pop(code, None)
                    logger.info(f"[VentoCast] room {code} auto-closed (empty >5min)")
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"[VentoCast] cleanup error: {e}")

    def create(self, title: str, host_id: int, host_name: str,
               stream_url: str, channel_name: str) -> Room:
        for _ in range(50):
            code = f"{random.randint(0, 999999):06d}"
            if code not in self.rooms:
                room = Room(code, title, host_id, host_name, stream_url, channel_name)
                self.rooms[code] = room
                return room
        raise RuntimeError("room code allocation failed")

    def get(self, code: str) -> Optional[Room]:
        return self.rooms.get((code or "").strip())

    def public_list(self):
        return [
            {
                "room_code": r.room_code,
                "title": r.title,
                "channel_name": r.channel_name,
                "viewers": len(r.participants),
                "is_playing": r.is_playing,
            }
            for r in self.rooms.values()
        ]

    async def broadcast(self, room: Room, event: dict, exclude: Optional[int] = None):
        payload = None
        dead = []
        for uid, p in list(room.participants.items()):
            if uid == exclude:
                continue
            ws = p.get("ws")
            if ws is None:
                continue
            if payload is None:
                import json
                payload = json.dumps(event)
            try:
                await ws.send_text(payload)
            except Exception:
                dead.append(uid)
        for uid in dead:
            room.participants.pop(uid, None)


manager = CastRoomManager()


# ===================== REST =====================

class CreateRoomRequest(BaseModel):
    title: str = "VentoCast"
    stream_url: str
    channel_name: str = ""
    channel_id: Optional[str] = None


@router.post("/create")
async def create_room(body: CreateRoomRequest, user: dict = Depends(get_current_user)):
    if not body.stream_url:
        raise HTTPException(status_code=400, detail="stream_url kerak")
    name = (user.get("first_name") or "") + (" " + user["last_name"] if user.get("last_name") else "")
    name = name.strip() or user.get("username") or "Host"
    room = manager.create(
        title=body.title or body.channel_name or "VentoCast",
        host_id=int(user["id"]),
        host_name=name,
        stream_url=body.stream_url,
        channel_name=body.channel_name or body.title or "VentoTV",
    )
    return {
        "room_code": room.room_code,
        "title": room.title,
        "stream_url": room.stream_url,
        "channel_name": room.channel_name,
        "is_host": True,
    }


@router.get("/rooms")
async def list_rooms():
    """Public room list — used by the Telegram bot /cast command."""
    return {"rooms": manager.public_list()}


@router.get("/{room_code}")
async def room_state(room_code: str, user: dict = Depends(get_current_user)):
    room = manager.get(room_code)
    if room is None:
        raise HTTPException(status_code=404, detail="Xona topilmadi")
    return {
        "room_code": room.room_code,
        "title": room.title,
        "host_id": room.host_id,
        "host_name": room.host_name,
        "stream_url": room.stream_url,
        "channel_name": room.channel_name,
        "is_playing": room.is_playing,
        "playback_time": room.playback_time,
        "viewers": len(room.participants),
        "is_host": int(user["id"]) == room.host_id,
        "messages": list(room.messages),
    }


@router.delete("/{room_code}")
async def end_room(room_code: str, user: dict = Depends(get_current_user)):
    room = manager.get(room_code)
    if room is None:
        raise HTTPException(status_code=404, detail="Xona topilmadi")
    if int(user["id"]) != room.host_id:
        raise HTTPException(status_code=403, detail="Faqat host yopishi mumkin")
    await manager.broadcast(room, {"type": "end", "room_code": room.room_code})
    for p in list(room.participants.values()):
        try:
            await p["ws"].close(code=1000, reason="room ended")
        except Exception:
            pass
    manager.rooms.pop(room.room_code, None)
    return {"ok": True}


# ===================== WebSocket =====================

@router.websocket("/ws/{room_code}")
async def cast_ws(websocket: WebSocket, room_code: str, initData: str = Query(default="")):
    # Authenticate via Telegram initData query param
    try:
        user = validate_telegram_init_data(initData)
    except Exception:
        await websocket.close(code=4001, reason="auth failed")
        return

    uid = int(user["id"])
    room = manager.get(room_code)
    if room is None:
        await websocket.close(code=4004, reason="room not found")
        return
    if uid in room.banned_ids:
        await websocket.close(code=4003, reason="banned")
        return

    await websocket.accept()
    manager.start()

    name = ((user.get("first_name") or "") + (" " + user["last_name"] if user.get("last_name") else "")).strip() \
        or user.get("username") or "User"
    avatar = user.get("photo_url") or ""

    room.participants[uid] = {"name": name, "avatar": avatar, "ws": websocket}
    room.touch()

    await manager.broadcast(room, {
        "type": "presence",
        "viewers": len(room.participants),
        "user_id": uid,
        "name": name,
        "event": "join",
    }, exclude=uid)
    # Send current state to the new joiner
    try:
        import json as _json
        await websocket.send_text(_json.dumps({
            "type": "state",
            "room_code": room.room_code,
            "title": room.title,
            "host_id": room.host_id,
            "host_name": room.host_name,
            "stream_url": room.stream_url,
            "channel_name": room.channel_name,
            "is_playing": room.is_playing,
            "playback_time": room.playback_time,
            "viewers": len(room.participants),
            "is_host": uid == room.host_id,
            "messages": list(room.messages),
        }))
    except Exception:
        pass

    try:
        while True:
            raw = await websocket.receive_text()
            try:
                import json
                msg = json.loads(raw)
            except Exception:
                continue
            mtype = msg.get("type")
            room.touch()

            if mtype == "chat":
                text = (msg.get("text") or "").strip()[:MAX_CHAT_LEN]
                if not text:
                    continue
                now = time.time()
                if now - room.last_chat_ts.get(uid, 0) < CHAT_RATE_LIMIT:
                    continue
                room.last_chat_ts[uid] = now
                event = {
                    "type": "chat",
                    "user_id": uid,
                    "name": name,
                    "text": text,
                    "timestamp": now,
                }
                room.messages.append(event)
                await manager.broadcast(room, event)

            elif mtype == "reaction":
                emoji = msg.get("emoji")
                if emoji not in ALLOWED_REACTIONS:
                    continue
                await manager.broadcast(room, {
                    "type": "reaction",
                    "user_id": uid,
                    "name": name,
                    "emoji": emoji,
                    "timestamp": time.time(),
                })

            elif mtype == "sync":
                if uid != room.host_id:
                    continue
                action = msg.get("action")
                if action == "channel":
                    room.stream_url = msg.get("stream_url") or room.stream_url
                    room.channel_name = msg.get("channel_name") or room.channel_name
                    room.is_playing = True
                    room.playback_time = 0.0
                elif action == "play":
                    room.is_playing = True
                elif action == "pause":
                    room.is_playing = False
                elif action == "seek":
                    try:
                        room.playback_time = float(msg.get("time") or 0)
                    except (TypeError, ValueError):
                        pass
                await manager.broadcast(room, {
                    "type": "sync",
                    "action": action,
                    "stream_url": room.stream_url,
                    "channel_name": room.channel_name,
                    "is_playing": room.is_playing,
                    "playback_time": room.playback_time,
                    "timestamp": time.time(),
                })

            elif mtype == "kick":
                if uid != room.host_id:
                    continue
                target = int(msg.get("user_id") or 0)
                if target == uid or target == room.host_id:
                    continue
                target_p = room.participants.pop(target, None)
                if target_p is not None:
                    room.banned_ids.add(target)
                    try:
                        await target_p["ws"].close(code=4003, reason="kicked")
                    except Exception:
                        pass
                await manager.broadcast(room, {
                    "type": "presence",
                    "viewers": len(room.participants),
                    "user_id": target,
                    "name": (target_p or {}).get("name", "User"),
                    "event": "kick",
                })

            elif mtype == "end":
                if uid != room.host_id:
                    continue
                await manager.broadcast(room, {"type": "end", "room_code": room.room_code})
                for p in list(room.participants.values()):
                    try:
                        await p["ws"].close(code=1000, reason="room ended")
                    except Exception:
                        pass
                manager.rooms.pop(room.room_code, None)
                return

    except WebSocketDisconnect:
        pass
    except Exception as e:
        logger.error(f"[VentoCast] ws error room={room_code} uid={uid}: {e}")
    finally:
        p = room.participants.pop(uid, None)
        if p is not None:
            await manager.broadcast(room, {
                "type": "presence",
                "viewers": len(room.participants),
                "user_id": uid,
                "name": name,
                "event": "leave",
            })

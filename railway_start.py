"""Railway unified entrypoint: starts Vento, VentoGhost and VentoAPI,
then exposes a single $PORT reverse proxy.

Routing:
  /v1/*, /docs, /openapi.json, /redoc  -> VentoAPI  (127.0.0.1:8095)
  everything else (incl. WebSockets)   -> Vento     (127.0.0.1:8080)

Supervision: every child service is restarted independently after a
15-second backoff if it exits. The gateway (and Vento) stay alive
unconditionally, so a missing VentoGhost/VentoAPI token never kills
the container - once the admin saves tokens via /admin, the service
comes online automatically on the next retry.
"""

import asyncio
import logging
import os
import subprocess
import sys
import threading
import time

import aiohttp
from aiohttp import web, WSMsgType, ClientSession, ClientTimeout

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("railway_start")

ROOT = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.getenv("PORT", "8000"))
VENTO_PORT = int(os.getenv("VENTO_PORT", "8080"))
API_PORT = int(os.getenv("VENTOAPI_PORT", "8095"))
RESTART_BACKOFF = 15  # seconds

SERVICES = {
    "Vento": (os.path.join(ROOT, "Vento", "main.py"), os.path.join(ROOT, "Vento")),
    "VentoGhost": (os.path.join(ROOT, "VentoGhost", "bot.py"), os.path.join(ROOT, "VentoGhost")),
    "VentoAPI": (os.path.join(ROOT, "VentoAPI", "bot.py"), os.path.join(ROOT, "VentoAPI")),
}

_services = {}  # name -> {"script":..., "cwd":..., "proc":..., "restart_at":...}
_shutdown = False
_session = None
_supervisor_task = None


def _pipe_output(name, proc):
    try:
        for line in proc.stdout:
            logger.info(f"[{name}] {line.rstrip()}")
    except Exception:
        pass


def _spawn(name):
    script, cwd = SERVICES[name]
    logger.info(f"Starting {name}: {script}")
    proc = subprocess.Popen(
        [sys.executable, script],
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=1,
        universal_newlines=True,
    )
    threading.Thread(target=_pipe_output, args=(name, proc), daemon=True).start()
    return proc


def _start_all():
    for name in SERVICES:
        _services[name] = {
            "script": SERVICES[name][0],
            "cwd": SERVICES[name][1],
            "proc": _spawn(name),
            "restart_at": None,
        }


async def _supervisor():
    """Restart any exited child service after RESTART_BACKOFF seconds."""
    global _shutdown
    while not _shutdown:
        now = time.monotonic()
        for name, svc in _services.items():
            proc = svc.get("proc")
            if proc is not None and proc.poll() is not None:
                logger.warning(
                    f"[{name}] exited with code {proc.returncode}; "
                    f"restart in {RESTART_BACKOFF}s"
                )
                svc["proc"] = None
                svc["restart_at"] = now + RESTART_BACKOFF
            elif proc is None and svc.get("restart_at") and now >= svc["restart_at"]:
                svc["proc"] = _spawn(name)
                svc["restart_at"] = None
                logger.info(f"[{name}] restarted (pid {svc['proc'].pid})")
        await asyncio.sleep(2)


def _pick_backend(path: str) -> int:
    if path.startswith("/v1/") or path in ("/docs", "/openapi.json", "/redoc"):
        return API_PORT
    return VENTO_PORT


async def _proxy_http(request: web.Request) -> web.StreamResponse:
    backend_port = _pick_backend(request.path)
    target = f"http://127.0.0.1:{backend_port}{request.path}"
    if request.query_string:
        target += f"?{request.query_string}"

    headers = {k: v for k, v in request.headers.items() if k.lower() not in ("host", "content-length", "connection")}
    body = await request.read()

    try:
        async with _session.request(
            request.method,
            target,
            headers=headers,
            data=body if body else None,
            allow_redirects=False,
            timeout=ClientTimeout(total=300),
        ) as resp:
            out_headers = {k: v for k, v in resp.headers.items() if k.lower() not in ("transfer-encoding", "connection", "content-encoding")}
            response = web.StreamResponse(status=resp.status, headers=out_headers)
            await response.prepare(request)
            async for chunk in resp.content.iter_any():
                await response.write(chunk)
            await response.write_eof()
            return response
    except Exception as e:
        logger.error(f"Proxy error -> :{backend_port}{request.path}: {e}")
        return web.Response(status=502, text="Bad Gateway")


async def _proxy_ws(request: web.Request) -> web.WebSocketResponse:
    backend_port = _pick_backend(request.path)
    target = f"ws://127.0.0.1:{backend_port}{request.path}"
    if request.query_string:
        target += f"?{request.query_string}"

    client_ws = web.WebSocketResponse()
    await client_ws.prepare(request)

    try:
        async with _session.ws_connect(target, headers={k: v for k, v in request.headers.items() if k.lower() not in ("host", "connection")}) as backend_ws:
            async def client_to_backend():
                async for msg in client_ws:
                    if msg.type == WSMsgType.TEXT:
                        await backend_ws.send_str(msg.data)
                    elif msg.type == WSMsgType.BINARY:
                        await backend_ws.send_bytes(msg.data)
                    elif msg.type in (WSMsgType.CLOSE, WSMsgType.ERROR, WSMsgType.CLOSING):
                        break

            async def backend_to_client():
                async for msg in backend_ws:
                    if msg.type == WSMsgType.TEXT:
                        await client_ws.send_str(msg.data)
                    elif msg.type == WSMsgType.BINARY:
                        await client_ws.send_bytes(msg.data)
                    elif msg.type in (WSMsgType.CLOSE, WSMsgType.ERROR, WSMsgType.CLOSING):
                        break

            await asyncio.gather(client_to_backend(), backend_to_client())
    except Exception as e:
        logger.error(f"WS proxy error -> :{backend_port}{request.path}: {e}")
    finally:
        await client_ws.close()
    return client_ws


async def handle(request: web.Request):
    if request.headers.get("Upgrade", "").lower() == "websocket":
        return await _proxy_ws(request)
    return await _proxy_http(request)


async def health(request: web.Request):
    status = {}
    for name, svc in _services.items():
        proc = svc.get("proc")
        if proc is None:
            status[name] = "restarting"
        elif proc.poll() is None:
            status[name] = "running"
        else:
            status[name] = f"exited({proc.returncode})"
    return web.json_response({"status": "ok", "services": status})


async def on_startup(app):
    global _session, _supervisor_task, _shutdown
    _shutdown = False
    _session = ClientSession()
    _start_all()
    _supervisor_task = asyncio.create_task(_supervisor())


async def on_cleanup(app):
    global _shutdown, _supervisor_task
    _shutdown = True
    if _supervisor_task:
        _supervisor_task.cancel()
    for name, svc in _services.items():
        proc = svc.get("proc")
        if proc and proc.poll() is None:
            logger.info(f"Stopping {name} (pid {proc.pid})")
            proc.terminate()
    for name, svc in _services.items():
        proc = svc.get("proc")
        if proc:
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
    if _session:
        await _session.close()


def main():
    app = web.Application()
    app.router.add_get("/healthz", health)
    app.router.add_route("*", "/{tail:.*}", handle)
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    logger.info(f"Railway gateway listening on :{PORT} (Vento :{VENTO_PORT}, VentoAPI :{API_PORT})")
    web.run_app(app, host="0.0.0.0", port=PORT, print=None)


if __name__ == "__main__":
    main()

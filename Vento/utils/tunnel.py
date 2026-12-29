"""Zero-config Cloudflare Quick Tunnel manager for the Mini App.

Auto-downloads cloudflared, exposes http://127.0.0.1:8080 over HTTPS,
captures the trycloudflare.com URL, updates .env/config in-memory,
and points the Telegram menu button at the live URL.
"""
import asyncio
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import traceback
import urllib.request

logger = logging.getLogger(__name__)

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN_DIR = os.path.join(BASE_DIR, "bin")
ENV_PATH = os.path.join(BASE_DIR, ".env")
TUNNEL_PORT = 8080

URL_RE = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")
_DOWNLOAD_TIMEOUT = 120

_tunnel_proc = None
_tunnel_task = None
_url_event = asyncio.Event()
_captured_url = None
_client = None
_stopping = False


def _is_windows() -> bool:
    return sys.platform == "win32" or platform.system().lower().startswith("win")


def _asset_name() -> str:
    """Return (filename, is_tgz) for current platform/arch."""
    system = platform.system().lower()
    machine = platform.machine().lower()
    arch = "arm64" if machine in ("arm64", "aarch64") else "amd64"
    if system.startswith("win"):
        return f"cloudflared-windows-{arch}.exe", False
    if system.startswith("linux"):
        return f"cloudflared-linux-{arch}", False
    if system.startswith("darwin"):
        return f"cloudflared-darwin-{arch}.tgz", True
    raise RuntimeError(f"Qo'llab-quvvatlanmaydigan OS: {system}")


def _download_url() -> str:
    name, _ = _asset_name()
    return f"https://github.com/cloudflare/cloudflared/releases/latest/download/{name}"


def _find_binary() -> str | None:
    env_path = os.getenv("CLOUDFLARED_PATH", "").strip()
    if env_path and os.path.exists(env_path):
        return env_path
    exe_name = "cloudflared.exe" if _is_windows() else "cloudflared"
    local = os.path.join(BIN_DIR, exe_name)
    if os.path.exists(local):
        return local
    return shutil.which("cloudflared")


async def _download_binary(dest: str) -> None:
    url = _download_url()
    name, is_tgz = _asset_name()
    logger.info(f"cloudflared yuklab olinmoqda: {url}")

    def _fetch():
        with urllib.request.urlopen(url, timeout=_DOWNLOAD_TIMEOUT) as resp:
            data = resp.read()
        if not data:
            raise RuntimeError("cloudflared download bo'sh javob qaytardi")
        if is_tgz:
            with tempfile.NamedTemporaryFile(suffix=".tgz", delete=False) as tmp:
                tmp.write(data)
                tmp_path = tmp.name
            try:
                with tarfile.open(tmp_path, "r:gz") as tar:
                    member = next(m for m in tar.getmembers() if m.name.endswith("/cloudflared") or m.name == "cloudflared")
                    f = tar.extractfile(member)
                    payload = f.read() if f else b""
            finally:
                os.unlink(tmp_path)
            if not payload:
                raise RuntimeError("cloudflared tgz ichidan binary topilmadi")
            with open(dest, "wb") as out:
                out.write(payload)
        else:
            with open(dest, "wb") as out:
                out.write(data)

    await asyncio.to_thread(_fetch)
    if not _is_windows():
        os.chmod(dest, 0o755)
    logger.info(f"cloudflared o'rnatildi: {dest}")


async def ensure_cloudflared() -> str:
    existing = _find_binary()
    if existing:
        return existing

    os.makedirs(BIN_DIR, exist_ok=True)
    dest = os.path.join(BIN_DIR, "cloudflared.exe" if _is_windows() else "cloudflared")
    await _download_binary(dest)
    return dest


def _update_env_file(url: str) -> bool:
    """Replace or append MINI_APP_URL in .env without touching other keys."""
    try:
        lines = []
        if os.path.exists(ENV_PATH):
            with open(ENV_PATH, "r", encoding="utf-8") as f:
                lines = f.read().splitlines()
        replaced = False
        for i, line in enumerate(lines):
            if line.strip().startswith("MINI_APP_URL") and not line.strip().startswith("#"):
                lines[i] = f"MINI_APP_URL={url}"
                replaced = True
                break
        if not replaced:
            if lines and lines[-1].strip():
                lines.append("")
            lines.append(f"MINI_APP_URL={url}")
        with open(ENV_PATH, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        return True
    except Exception as e:
        logger.warning(f".env MINI_APP_URL yangilanmadi: {e}")
        return False


async def _on_url_captured(client, url: str) -> None:
    global _captured_url
    _captured_url = url

    _update_env_file(url)
    os.environ["MINI_APP_URL"] = url
    try:
        import config
        config.MINI_APP_URL = url
    except Exception:
        pass

    logger.info(f"🌐 Live Mini App URL: {url}")

    # NOTE: Telegram's cached bottom-left MenuButton is intentionally NOT set here.
    # The persistent "🚀 Vento App" button lives in the bot's reply keyboard
    # (plugins/menu.py get_main_keyboard) and always reads config.MINI_APP_URL.

    try:
        from utils.log_group import send_admin_log
        await send_admin_log(
            client, "system",
            f"📢 Mini App tunnel faollashtirildi:\n{url}"
        )
    except Exception:
        pass


class _QueueStream:
    """async readline() adapter fed by a daemon thread via asyncio.Queue.

    Required because Pyrogram forces WindowsSelectorEventLoopPolicy on Windows,
    and SelectorEventLoop does not support asyncio.create_subprocess_exec.
    """

    def __init__(self, queue: asyncio.Queue):
        self._queue = queue

    async def readline(self):
        line = await self._queue.get()
        if line is None:
            return b""
        if isinstance(line, bytes):
            return line
        return str(line).encode("utf-8", errors="replace")


def _spawn_cloudflared_sync(binary: str):
    return subprocess.Popen(
        [binary, "tunnel", "--url", f"http://127.0.0.1:{TUNNEL_PORT}", "--no-autoupdate"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )


async def _spawn_cloudflared(binary: str):
    """Spawn cloudflared via subprocess.Popen + daemon reader thread."""
    loop = asyncio.get_event_loop()
    queue: asyncio.Queue = asyncio.Queue()
    proc = await asyncio.to_thread(_spawn_cloudflared_sync, binary)

    def _reader():
        try:
            for line in proc.stdout:
                loop.call_soon_threadsafe(queue.put_nowait, line)
        except Exception:
            pass
        finally:
            try:
                loop.call_soon_threadsafe(queue.put_nowait, None)
            except Exception:
                pass

    threading.Thread(target=_reader, daemon=True, name="cloudflared-reader").start()
    return proc, _QueueStream(queue)


async def _read_stream(client, stream):
    try:
        while True:
            line = await stream.readline()
            if not line:
                break
            text = line.decode("utf-8", errors="replace")
            m = URL_RE.search(text)
            if m:
                url = m.group(0)
                if not _url_event.is_set():
                    _url_event.set()
                    asyncio.create_task(_on_url_captured(client, url))
    except Exception as e:
        logger.debug(f"tunnel stream o'qish xatosi: {e}")


async def _wait_for_port(port: int, timeout: float = 60.0) -> bool:
    """Wait until 127.0.0.1:port accepts TCP connections (Mini App sidecar up)."""
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
            return True
        except OSError:
            await asyncio.sleep(0.5)
    return False


async def _restart_tunnel(delay: float = 5.0) -> None:
    """Watchdog: respawn cloudflared after an unexpected exit."""
    global _stopping
    await asyncio.sleep(delay)
    if _stopping:
        return
    if _tunnel_proc is not None:
        return  # already restarted manually
    logger.warning("🔁 Tunnel watchdog: cloudflared qayta ishga tushirilmoqda...")
    try:
        await start_tunnel(_client)
    except Exception as e:
        logger.error(f"Tunnel watchdog restart xatosi: {e}")
        # retry once more via watchdog chain
        asyncio.create_task(_restart_tunnel(delay))


async def _monitor_proc(proc, client):
    global _tunnel_proc
    try:
        await asyncio.to_thread(proc.wait)
    except Exception:
        pass
    if _tunnel_proc is proc:
        _tunnel_proc = None
        if not _url_event.is_set():
            logger.warning("cloudflared jarayoni URL bermasdan tugadi")
        else:
            logger.warning("cloudflared jarayoni to'xtadi — tunnel o'chiq, watchdog restart")
        if not _stopping and client is not None:
            asyncio.create_task(_restart_tunnel())


async def start_tunnel(client) -> bool:
    """Start cloudflared quick tunnel. Returns True if process spawned."""
    global _tunnel_proc, _tunnel_task, _url_event, _captured_url, _client, _stopping

    if _tunnel_proc and _tunnel_proc.returncode is None:
        logger.info("Cloudflare tunnel allaqachon ishlayapti")
        return True

    _client = client
    _stopping = False

    # Reset capture state so a restart in the same process re-triggers URL handling
    _url_event = asyncio.Event()
    _captured_url = None

    # Wait until the Mini App sidecar is actually listening (prevents Error 1033)
    if not await _wait_for_port(TUNNEL_PORT, timeout=60):
        logger.warning(f"Port {TUNNEL_PORT} hali tinglamayapti — tunnel baribir ishga tushiriladi")

    try:
        binary = await ensure_cloudflared()
    except Exception as e:
        logger.error(f"cloudflared tayyorlab bo'lmadi: {e!r}\n{traceback.format_exc()}")
        return False

    try:
        proc, stream = await _spawn_cloudflared(binary)
    except Exception as e:
        logger.error(f"cloudflared ishga tushmadi: {e!r}\n{traceback.format_exc()}")
        return False

    _tunnel_proc = proc
    _tunnel_task = asyncio.create_task(_read_stream(client, stream))
    asyncio.create_task(_monitor_proc(proc, client))
    logger.info(f"Cloudflare Quick Tunnel ishga tushdi (PID {proc.pid}) -> localhost:{TUNNEL_PORT}")
    return True


async def stop_tunnel() -> None:
    global _tunnel_proc, _tunnel_task, _stopping
    _stopping = True
    proc = _tunnel_proc
    _tunnel_proc = None
    if _tunnel_task:
        _tunnel_task.cancel()
        _tunnel_task = None
    if proc and proc.returncode is None:
        try:
            proc.terminate()
            try:
                await asyncio.wait_for(asyncio.to_thread(proc.wait), timeout=5)
            except asyncio.TimeoutError:
                proc.kill()
        except Exception:
            pass
    logger.info("Cloudflare tunnel to'xtatildi")


def should_auto_tunnel(mini_app_url: str) -> bool:
    """Start tunnel only for local/dev URLs — never overwrite a custom domain."""
    force = os.getenv("AUTO_TUNNEL", "").strip().lower() in ("1", "true", "yes", "on")
    if force:
        return True
    url = (mini_app_url or "").strip().lower()
    if not url:
        return True
    return (
        "localhost" in url
        or "127.0.0.1" in url
        or "0.0.0.0" in url
        or "trycloudflare.com" in url
    )


async def maybe_start_tunnel(client) -> None:
    """Entry point called from main.py after the Mini App sidecar starts."""
    import config
    if not should_auto_tunnel(getattr(config, "MINI_APP_URL", "")):
        logger.info(f"AUTO_TUNNEL o'chiq va MINI_APP_URL custom ({config.MINI_APP_URL}) — tunnel ishga tushmaydi")
        return
    await start_tunnel(client)

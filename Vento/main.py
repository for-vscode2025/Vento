import asyncio
import sys
import logging
import time
import os

os.chdir(os.path.dirname(os.path.abspath(__file__)))

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

if sys.platform != "win32":
    asyncio.set_event_loop_policy(asyncio.DefaultEventLoopPolicy())

# NTP atomic clock sync: patch Pyrogram MsgId timestamp source (zero-admin)
try:
    _repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if _repo_root not in sys.path:
        sys.path.insert(0, _repo_root)
    import ntp_sync
    _ntp_offset, _ntp_ok = ntp_sync.sync_and_patch()
    logger.info(f"NTP sync: offset={_ntp_offset:+.3f}s patched={_ntp_ok}")
except Exception as _ntp_err:
    logger.warning(f"NTP sync skipped: {_ntp_err}")

from pyrogram import Client, idle
from pyrogram.types import BotCommand, BotCommandScopeAllPrivateChats, BotCommandScopeAllGroupChats, BotCommandScopeChat, MenuButtonWebApp, WebAppInfo
import fork_recovery  # noqa: E402
import vento_supervision  # noqa: E402
from config import API_ID, API_HASH, BOT_TOKEN, BASE_DIR, SESSIONS_DIR, bot_client
import config
from database import init_db, get_all_users, remove_user, mark_user_warned, get_known_user
from locales import get_text
from queue_manager import queue_manager
from plugins.utag import utag_timer_background_task, start_utag_sessions
from plugins.timer import shutdown_timers
from login_system import login_service
from service_initializer import initialize_services
from refresh_sessions import daily_session_refresh_task
from plugins.holidays import holiday_scheduler_task
from plugins.alarm import alarm_scheduler_task
from plugins.auto_secretary import start_enabled_auto_secretary_sessions

try:
    from eco_mode import get_limits as _eco_lim, is_eco_sync as _eco_sync
    _ECO_WORKERS = int(_eco_lim(_eco_sync()).get("workers", 4))
except Exception:
    _ECO_WORKERS = 4

app = None

async def subscription_checker():
    while True:
        try:
            now = int(time.time())
            users = await get_all_users()
            for user in users:
                user_id = user["user_id"]
                expiry = user.get("expiry_date") or 0
                warned = user.get("warned") or 0
                
                user_info = await get_known_user(user_id)
                lang = user_info.get("language", "uz") if user_info else "uz"
                
                if 0 < expiry < now:
                    try:
                        await app.send_message(
                            user_id, 
                            get_text("subscription_expired", lang)
                        )
                    except Exception:
                        pass
                    
                    await remove_user(user_id)
                    logger.info(f"Foydalanuvchi {user_id} obunasi tugadi va o'chirildi.")
                
                elif 0 < expiry - now <= 86400 and not warned:
                    try:
                        await app.send_message(
                            user_id,
                            get_text("subscription_warning", lang)
                        )
                        await mark_user_warned(user_id)
                    except Exception:
                        pass
                        
                await asyncio.sleep(0.5)
        except Exception as e:
            logger.error(f"Subscription checker xatosi: {e}")
        
        await asyncio.sleep(3600)

async def register_bot_commands():
    default_commands = [
        BotCommand("start", "Botni ishga tushirish / menyuni ochish"),
        BotCommand("giveaway", "Konkurs yaratish va boshqarish"),
        BotCommand("stats", "Guruh statistikasi va Top-20 faollar"),
        BotCommand("statssettings", "Guruh aktivligi va reyting sozlamalari (Adminlar)"),
        BotCommand("rank", "Foydalanuvchi darajasi va XP statistikasi"),
        BotCommand("top", "Guruhning Top-10 faol a'zolari reytingi"),
        BotCommand("challenge", "Guruh maqsadi va faoliyat rejasi"),
        BotCommand("setchallenge", "Yangi guruh maqsadi o'rnatish"),
        BotCommand("xpsettings", "Guruh XP va Level sozlamalari"),
        BotCommand("checkxp", "Foydalanuvchi XP paneli (Bot adminlari)"),
        BotCommand("atag", "Guruh a'zolarini tegish (utag jarayoni)"),
        BotCommand("taymer", "Taymer o'rnatish: /taymer <soniya> <xabar>"),
        BotCommand("cancel", "Faol taymerni bekor qilish"),
        BotCommand("stop", "Utug jarayonini to'xtatish"),
        BotCommand("pause", "Utug jarayonini pauza qilish"),
        BotCommand("resume", "Pauzadagi jarayonni davom ettirish"),
    ]
    private_commands = [
        BotCommand("start", "Botni ishga tushirish / menyuni ochish"),
        BotCommand("giveaway", "Konkurs yaratish va boshqarish"),
        BotCommand("rank", "Foydalanuvchi darajasi va XP statistikasi"),
        BotCommand("top", "Guruhning Top-10 faol a'zolari reytingi"),
        BotCommand("challenge", "Guruh maqsadi va faoliyat rejasi"),
        BotCommand("setchallenge", "Yangi guruh maqsadi o'rnatish"),
        BotCommand("atag", "Guruh a'zolarini tegish (utag jarayoni)"),
        BotCommand("taymer", "Taymer o'rnatish: /taymer <soniya> <xabar>"),
        BotCommand("cancel", "Faol taymerni bekor qilish"),
        BotCommand("stop", "Utug jarayonini to'xtatish"),
        BotCommand("pause", "Utug jarayonini pauza qilish"),
        BotCommand("resume", "Pauzadagi jarayonni davom ettirish"),
    ]
    try:
        await app.delete_bot_commands()

        await app.set_bot_commands(default_commands)

        await app.set_bot_commands(default_commands, scope=BotCommandScopeAllGroupChats())

        await app.set_bot_commands(private_commands, scope=BotCommandScopeAllPrivateChats())

        # Purge any previously cached per-chat admin command menus so
        # /givevc & friends disappear from the "/" menu for everyone.
        # Admin commands remain functional when typed manually (handler-level
        # is_admin checks are unchanged).
        for _aid in getattr(config, "ADMIN_IDS", []) or []:
            try:
                await app.delete_bot_commands(scope=BotCommandScopeChat(chat_id=_aid))
            except Exception:
                pass

        logger.info("Bot commands registered successfully (default, group & private scopes)")
    except Exception as e:
        logger.warning("Bot command registration failed: %r", e)


    # Reset chat menu button to default — the "🚀 Vento App" entry point is the
    # dynamic reply-keyboard button in plugins/menu.py (always reads live MINI_APP_URL).
    try:
        import json
        import urllib.request
        _BOT_TOKEN = config.BOT_TOKEN
        url = f"https://api.telegram.org/bot{_BOT_TOKEN}/setChatMenuButton"
        payload = {"menu_button": {"type": "default"}}
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        def _post_menu_button():
            with urllib.request.urlopen(req, timeout=10) as resp:
                return json.loads(resp.read().decode("utf-8"))

        result = await asyncio.to_thread(_post_menu_button)
        if result.get("ok"):
            logger.info("Menu button reset to default (Mini App via keyboard button)")
        else:
            logger.warning("Menu button API response: %s", result)
    except Exception as e:
        logger.warning("Menu button reset failed: %r", e)


async def main():
    logger.info("Ma'lumotlar bazasi tayyorlanmoqda...")
    await init_db()

    try:
        from eco_mode import get_mode, get_limits_by_mode, get_mode_description
        _mode = await get_mode()
        _lim = get_limits_by_mode(_mode)
        logger.info(f"Mode: {get_mode_description(_mode)} | limits={_lim}")
    except Exception as e:
        logger.warning(f"Mode o'qilmadi: {e}")

    logger.info("Ma'lumotlar bazasi jadvallari tayyorlanmoqda...")
    from database import init_database_tables
    await init_database_tables()

    # Clear all in-memory user states on startup to prevent stale state bleeding
    logger.info("Tozalash: barcha foydalanuvchi holatlari tozalanmoqda...")
    config.user_states.clear()
    config.login_data.clear()
    config.stop_flags.clear()
    config.pause_flags.clear()
    config.user_settings.clear()
    logger.info("Tozalash: foydalanuvchi holatlari tozalandi.")
    
    logger.info("Adminlar ro'yxati yuklanmoqda...")
    await config.load_admin_ids_from_db()
    logger.info(f"Jami {len(config.ADMIN_IDS)} ta admin yuklandi.")
    
    logger.info("Modular xizmatlar ishga tushmoqda...")
    services_initialized = await initialize_services()
    if not services_initialized:
        logger.error("Xizmatlarni ishga tushirish muvaffaqiyatsiz tugadi!")
        return
    
    logger.info("Bot ishga tushmoqda...")
    print("[BOT] Starting main bot...", flush=True)
    print("[BOT] Client mode: in_memory=True (no .session file read)", flush=True)

    global app
    _volume_mount = os.getenv("RAILWAY_VOLUME_MOUNT_PATH", "").strip()
    _session_name = os.path.join(SESSIONS_DIR, "vento_bot") if _volume_mount else "vento_bot"

    # --- Stale session guard: if BOT_TOKEN changed (or no fingerprint exists yet),
    # the old .session belongs to a different bot and must be recreated.
    # Userbot session files are strictly preserved. ---
    try:
        import hashlib
        _token_hash = hashlib.sha256(BOT_TOKEN.encode()).hexdigest()[:16]
        _hash_candidates = [
            os.path.join(SESSIONS_DIR, "vento_bot.token_hash"),
            os.path.join(BASE_DIR, "vento_bot.token_hash"),
        ]
        _hash_file = _hash_candidates[0] if _volume_mount else _hash_candidates[1]
        _prev_hash = ""
        for _hf_path in _hash_candidates:
            if os.path.exists(_hf_path):
                try:
                    with open(_hf_path, "r", encoding="utf-8") as _hf:
                        _prev_hash = _hf.read().strip()
                except Exception:
                    _prev_hash = ""
                break
        if _prev_hash != _token_hash:
            logger.warning("[BOT] BOT_TOKEN fingerprint mismatch/missing — purging main bot .session files...")
            print("[BOT] BOT_TOKEN changed or fingerprint missing — recreating bot session...", flush=True)
            # Purge in BOTH the data dir and the working directory
            for _sess_base in (
                os.path.join(SESSIONS_DIR, "vento_bot"),
                os.path.join(BASE_DIR, "vento_bot"),
            ):
                for _suffix in (".session", ".session-journal", ".session-wal", ".session-shm"):
                    _p = _sess_base + _suffix
                    try:
                        if os.path.exists(_p):
                            os.remove(_p)
                            logger.info(f"[BOT] Removed stale session file: {_p}")
                    except Exception as _e:
                        logger.warning(f"[BOT] session cleanup failed for {_p}: {_e}")
        for _hf_path in _hash_candidates:
            try:
                with open(_hf_path, "w", encoding="utf-8") as _hf:
                    _hf.write(_token_hash)
            except Exception:
                pass
    except Exception as _e:
        logger.warning(f"[BOT] session token-hash guard failed (non-fatal): {_e}")

    app = Client(
        _session_name,
        api_id=API_ID,
        api_hash=API_HASH,
        bot_token=BOT_TOKEN,
        in_memory=True,  # never read/write /data/*.session — token change always re-auths fresh
        workdir=BASE_DIR,
        plugins=dict(root="plugins"),
        workers=_ECO_WORKERS,
        device_model="iPhone",
        app_version="11.7.2",
        system_version="iOS 17.5.1"
    )
    config.bot_client = app
    
    vento_supervision.install_vento_supervision(app)
    logger.info("Vento diagnostic supervision installed.")
    
    await app.start()

    # Clear any leftover webhook on the (possibly new) bot token
    try:
        await app.delete_webhook(drop_pending_updates=False)
        logger.info("[BOT] delete_webhook OK")
    except Exception as _e:
        logger.warning(f"[BOT] delete_webhook failed (non-fatal): {_e}")

    # Resolve + publish runtime bot identity (BOT_TOKEN may change on Railway)
    try:
        _me = await app.get_me()
        config.set_bot_identity(
            getattr(_me, "id", 0),
            getattr(_me, "username", "") or "",
            getattr(_me, "first_name", "") or "",
        )
        print(f"[BOT] Connected as @{config.BOT_USERNAME} (id={config.BOT_ID})", flush=True)
        logger.info(f"[BOT] Connected as @{config.BOT_USERNAME} (id={config.BOT_ID})")
        if config.BOT_USERNAME:
            try:
                from database import set_bot_setting
                await set_bot_setting("main_bot_username", config.BOT_USERNAME)
            except Exception:
                pass
        # Env BOT_TOKEN is the single source of truth — mirror it into
        # bot_settings so child services (VentoAPI/VentoGhost) never read a stale token.
        try:
            from database import set_bot_setting
            await set_bot_setting("bot_token", BOT_TOKEN)
        except Exception:
            pass
        logger.info(f"Bot identity: @{config.BOT_USERNAME} (id={config.BOT_ID})")
    except Exception as e:
        logger.warning(f"Bot identity resolve failed: {e}")

    await register_bot_commands()

    # Startup announcement to support group (📢 Tizim e'lonlari) — non-fatal
    try:
        from utils import log_group
        _gid = await log_group.get_support_group_id()
        if not _gid:
            logger.warning("Startup announcement skipped: support_group_id not set in DB")
        else:
            _mini_app = getattr(config, "MINI_APP_URL", "") or "—"
            await log_group.send_admin_log(
                app,
                "system",
                f"✅ Vento tizimi ishga tushdi (Railway)\n🌐 Mini App: {_mini_app}",
            )
            logger.info("Startup announcement sent to support group.")
    except Exception as e:
        logger.warning(f"Startup announcement failed (non-fatal): {e}")

    logger.info("Bot tayyor! Smart plaginlar yuklandi.")


    await _spawn_guarded("Subscription Checker", subscription_checker())
    logger.info("Obuna tekshiruvchi (Subscription Checker) ishga tushdi.")
    
    await _spawn_guarded("UTAG Timer", utag_timer_background_task(app))
    logger.info("UTAG Timer ishga tushdi.")
    
    await queue_manager.start()
    logger.info("Queue manager ishga tushdi.")

    await _spawn_guarded("Login Cleanup", _login_cleanup_task())
    logger.info("Login system cleanup task ishga tushdi.")

    await _spawn_guarded("Daily Session Refresh", daily_session_refresh_task())
    logger.info("Daily session refresh ishga tushdi.")

    await _spawn_guarded("Holiday Scheduler", holiday_scheduler_task(app))
    logger.info("Holiday scheduler (30s check, Asia/Tashkent) ishga tushdi.")

    await _spawn_guarded("Alarm Scheduler", alarm_scheduler_task(app))
    logger.info("Budilnik scheduler (15s, Asia/Tashkent) ishga tushdi.")

    from plugins.weather import weather_scheduler_task
    await _spawn_guarded("Weather Scheduler", weather_scheduler_task(app))
    logger.info("Ob-havo scheduler (07:30 Asia/Tashkent) ishga tushdi.")

    from plugins.bio_promo import bio_promo_background_task
    await _spawn_guarded("Bio Promo", bio_promo_background_task(app))
    logger.info("Bio promo background task ishga tushdi.")

    # Start Mini App FastAPI server as sidecar
    try:
        import uvicorn
        import sys
        mini_app_path = os.path.join(os.path.dirname(BASE_DIR), "mini-app", "backend")
        if os.path.exists(mini_app_path):
            sys.path.insert(0, mini_app_path)
            uvicorn_config = uvicorn.Config(
                "main:app",
                host="0.0.0.0",
                port=8080,
                log_level="info",
            )
            server = uvicorn.Server(uvicorn_config)

            async def _mini_app_sidecar():
                try:
                    await server.serve()
                except Exception as e:
                    logger.error(f"[MINIAPP] FastAPI sidecar on :8080 CRASHED: {e}")
                    logger.exception("[MINIAPP] sidecar traceback:")
                    raise

            asyncio.create_task(_mini_app_sidecar())
            logger.info("Mini App FastAPI server started on port 8080")
        else:
            logger.warning(f"Mini App backend not found at {mini_app_path}")
    except Exception as e:
        logger.warning(f"Failed to start Mini App server: {e}")

    # Auto Cloudflare Quick Tunnel for Mini App (HTTPS exposure)
    try:
        from utils.tunnel import maybe_start_tunnel
        await maybe_start_tunnel(app)
    except Exception as e:
        logger.warning(f"Tunnel starter xatosi: {e}")

    # Start auto-secretary sessions for enabled users before idle
    try:
        asyncio.create_task(start_enabled_auto_secretary_sessions())
        logger.info("Auto-secretary session starter task spawned before idle.")
    except Exception as e:
        logger.warning(f"Failed to spawn auto-secretary session starter: {e}")

    # Start UTAG sessions for users with active sessions before idle
    try:
        asyncio.create_task(start_utag_sessions())
        logger.info("UTAG session starter task spawned before idle.")
    except Exception as e:
        logger.warning(f"Failed to spawn UTAG session starter: {e}")

    # Start PayBot if token is configured
    try:
        from plugins.paybot import start_paybot, get_paybot_token
        if get_paybot_token():
            await _spawn_guarded("PayBot", start_paybot())
            logger.info("PayBot auto-start initiated.")
        else:
            logger.info("PayBot token not set, skipping auto-start.")
    except Exception as e:
        logger.warning(f"PayBot auto-start failed: {e}")

    # Start daily analytics report scheduler (22:00 Asia/Tashkent)
    try:
        from plugins.chat_analytics import daily_report_scheduler_task
        await _spawn_guarded("Analytics Daily Report", daily_report_scheduler_task(app))
        logger.info("Analytics daily report scheduler (22:00) ishga tushdi.")
    except Exception as e:
        logger.warning(f"Analytics daily report scheduler failed: {e}")

    # Start VentoNews RSS auto-poster
    try:
        from plugins.ventonews import rss_auto_poster_task
        await _spawn_guarded("VentoNews RSS Auto-Poster", rss_auto_poster_task(app))
        logger.info("VentoNews RSS auto-poster ishga tushdi.")
    except Exception as e:
        logger.warning(f"VentoNews RSS auto-poster failed: {e}")

    # Start VentoTV EPG reminder worker (30s interval)
    try:
        from plugins.ventotv import ventotv_reminder_worker
        await _spawn_guarded("VentoTV Reminder Worker", ventotv_reminder_worker(app))
        logger.info("VentoTV reminder worker ishga tushdi.")
    except Exception as e:
        logger.warning(f"VentoTV reminder worker failed: {e}")

    try:
        await idle()
    except Exception as e:
        error_str = str(e).upper()
        # Bot sessiyasi uzilganda
        if any(kw in error_str for kw in ["AUTH_KEY_UNREGISTERED", "AUTH_KEY_INVALID", "SESSION_EXPIRED", "SESSION_REVOKED", "AUTH_KEY_DUPLICATED"]):
            logger.error(f"Bot sessiyasi uzildi: {e}")
            try:
                from database import get_all_users
                users = await get_all_users()
                for user in users:
                    user_id = user["user_id"]
                    try:
                        await app.send_message(
                            user_id,
                            "❌ **Bot akkauntingizdan uzildi!**\n\n"
                            "Telegram bot sessiyasi kutilmaganda tugagan yoki chiqarib yuborilgan.\n\n"
                            "🔧 **Yechim:**\n"
                            "Ishlatishda davom etish uchun qayta ulang - /start"
                        )
                    except Exception:
                        pass
            except Exception:
                pass
        else:
            logger.exception(f"Bot kutilmagan xatolik bilan to'xtadi: {e}")
    finally:
        logger.info("Shutdown sequence initiated...")
        
        # Stop Cloudflare tunnel
        try:
            from utils.tunnel import stop_tunnel
            await stop_tunnel()
        except Exception:
            pass
        
        # Stop timers
        await shutdown_timers()
        
        # Stop alarm client
        try:
            from plugins.alarm import stop_alarm_client
            await stop_alarm_client
        except Exception:
            pass
        
        # Stop all userbot clients from session_manager
        try:
            from session_manager import close_user_client
            from database import get_all_users
            users = await get_all_users()
            for user in users:
                user_id = user["user_id"]
                try:
                    await close_user_client(user_id)
                except Exception as e:
                    logger.warning(f"Failed to close userbot for user {user_id}: {e}")
        except Exception as e:
            logger.warning(f"Failed to stop userbot clients: {e}")
        
        # Cancel all background tasks with timeout
        current = asyncio.current_task()
        tasks_to_cancel = [
            task for task in list(_background_tasks)
            if task is not current and not task.done()
        ]
        if tasks_to_cancel:
            logger.info(f"Cancelling {len(tasks_to_cancel)} background tasks...")
            try:
                await asyncio.wait_for(
                    asyncio.gather(*tasks_to_cancel, return_exceptions=True),
                    timeout=3.0
                )
            except asyncio.TimeoutError:
                logger.warning("Background task cancellation timed out, forcing exit")
        
        # Stop bot client
        if app.is_connected:
            try:
                await asyncio.wait_for(app.stop(), timeout=3.0)
            except asyncio.TimeoutError:
                logger.warning("Bot stop timed out, forcing exit")
        
        # Close database
        try:
            from database import close_db
            await close_db()
        except Exception:
            pass
        
        logger.info("Bot to'xtatildi.")
        
        # Force exit to prevent lingering threads from keeping process alive
        logger.info("Forcing process exit...")
        os._exit(0)


_background_tasks: set = set()


def _log_task_failure(future: asyncio.Task):
    if future.cancelled():
        logger.warning("[BACKGROUND] A background task was cancelled.")
        return
    exc = future.exception()
    if exc is not None:
        logger.exception(
            "[BACKGROUND] A background task died with an unhandled exception. "
            "The affected subsystem is no longer running: %r", exc,
            exc_info=(type(exc), exc, exc.__traceback__)
        )
    _background_tasks.discard(future)


async def _spawn_guarded(name: str, coroutine) -> asyncio.Task:
    task = asyncio.create_task(coroutine)
    _background_tasks.add(task)
    task.add_done_callback(_log_task_failure)
    logger.info("Background task started: %s", name)
    return task


async def _login_cleanup_task():
    while True:
        try:
            await login_service.state_manager.cleanup_expired_sessions()
        except Exception as e:
            logger.error(f"Login cleanup error: {e}")
        await asyncio.sleep(300)

if __name__ == "__main__":
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(main())
    except KeyboardInterrupt:
        logger.info("Dastur foydalanuvchi tomonidan to'xtatildi.")
    except Exception as _e:
        print(f"[BOT] FATAL startup error: {_e!r}", flush=True)
        logger.exception("[BOT] FATAL startup error")
        raise
    finally:
        loop.close()

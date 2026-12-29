import asyncio
import logging

from pyrogram.session.session import Session

log = logging.getLogger("ventofork.recovery")

_installed = False
_orig_network_worker = None
_orig_ping_worker = None

_recovery_tasks: set = set()


def _log_recovery_task_done(future: asyncio.Task):
    if future.cancelled():
        log.warning("[recovery] Recovery task was cancelled")
    else:
        exc = future.exception()
        if exc is not None:
            log.exception(
                "[recovery] Recovery task failed with unhandled exception",
                exc_info=(type(exc), exc, exc.__traceback__)
            )
    _recovery_tasks.discard(future)


def _should_stop_retrying(session) -> bool:
    return bool(getattr(session, "_recovery_disabled", False))


async def _restart(session):
    if getattr(session, "_restart_inflight", False):
        return
    session._restart_inflight = True
    delay = 1.0
    attempt = 0
    try:
        while True:
            if _should_stop_retrying(session):
                return
            attempt += 1
            try:
                if hasattr(session, 'restart_lock'):
                    async with session.restart_lock:
                        await session.stop()
                        session._recovery_disabled = False
                        await session.start()
                else:
                    await session.stop()
                    session._recovery_disabled = False
                    await session.start()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.error(
                    "[recovery] %s: Session.restart attempt %d failed: %s",
                    session.client.name, attempt, e, exc_info=True,
                )
                if _should_stop_retrying(session):
                    return
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)
                continue

            ev = getattr(session, "is_connected", None) or getattr(session, "is_started", None)
            is_up = ev.is_set() if hasattr(ev, "is_set") else bool(ev)
            if is_up:
                log.warning("[recovery] %s: Session recovered after %d attempt(s).", session.client.name, attempt)
                return


            log.warning(
                "[recovery] %s: Session.start returned without CONNECTED (attempt %d); retrying.",
                session.client.name, attempt,
            )
            if _should_stop_retrying(session):
                return
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)
    finally:
        session._restart_inflight = False


def _request_recovery(session):
    try:
        session._recovery_disabled = False
        task = session.client.loop.create_task(_restart(session))
        _recovery_tasks.add(task)
        task.add_done_callback(_log_recovery_task_done)
    except (RuntimeError, AttributeError):
        pass


async def _network_worker(session):
    try:
        await _orig_network_worker(session)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.error("[recovery] %s: NetworkTask failed unexpectedly: %s", session.client.name, e, exc_info=True)
        _request_recovery(session)


async def _ping_worker(session):
    try:
        await _orig_ping_worker(session)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.error("[recovery] %s: PingTask failed unexpectedly: %s", session.client.name, e, exc_info=True)
        _request_recovery(session)


def install():
    global _installed, _orig_network_worker, _orig_ping_worker
    if _installed:
        return
    network_worker = getattr(Session, "network_worker", None)
    ping_worker = getattr(Session, "ping_worker", None)
    restart = getattr(Session, "restart", None)
    stop = getattr(Session, "stop", None)

    if not callable(stop):
        log.warning("[recovery] Session.stop is unavailable; recovery patch disabled.")
        _installed = True
        return

    if not callable(network_worker) and not callable(ping_worker) and not callable(restart):
        log.warning(
            "[recovery] This PyroTGFork Session implementation exposes none of "
            "network_worker/ping_worker/restart; skipping incompatible monkey-patch."
        )
        _installed = True
        return

    _orig_network_worker = network_worker
    _orig_ping_worker = ping_worker
    original_stop = stop

    async def _supervised_stop(session, *args, **kwargs):
        session._recovery_disabled = True
        try:
            return await original_stop(session, *args, **kwargs)
        finally:
            pass

    if callable(_orig_network_worker):
        Session.network_worker = _network_worker
    if callable(_orig_ping_worker):
        Session.ping_worker = _ping_worker
    if callable(restart):
        Session.restart = _restart
    Session.stop = _supervised_stop
    Session._request_recovery = _request_recovery
    _installed = True
    log.warning("[recovery] pyrotgfork Session recovery supervision installed (network_worker/ping_worker/restart patched).")


install()

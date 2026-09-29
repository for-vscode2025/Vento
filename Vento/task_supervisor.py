import asyncio
import logging

logger = logging.getLogger("task_supervisor")

_background_tasks: set = set()


def _log_task_failure(future: asyncio.Task) -> None:
    if future.cancelled():
        logger.warning("[BACKGROUND] A background task was cancelled.")
        _background_tasks.discard(future)
        return
    exc = future.exception()
    if exc is not None:
        logger.exception(
            "[BACKGROUND] A background task died with an unhandled exception. "
            "The affected subsystem is no longer running: %r", exc,
            exc_info=(type(exc), exc, exc.__traceback__),
        )
    _background_tasks.discard(future)


def _register(name: str, coroutine) -> asyncio.Task:
    task = asyncio.create_task(coroutine)
    _background_tasks.add(task)
    task.add_done_callback(_log_task_failure)
    logger.info("Background task started: %s", name)
    return task


async def spawn_guarded(name: str, coroutine) -> asyncio.Task:
    return _register(name, coroutine)


def schedule_guarded(name: str, coroutine) -> asyncio.Task:
    return _register(name, coroutine)

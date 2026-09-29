from pyrogram import Client, filters, ContinuePropagation
from pyrogram.types import Message, CallbackQuery
from config import user_states, stop_flags
from massdm_system import (
    massdm_service,
    massdm_handlers,
    MassDMConstants
)

from massdm_system.massdm_handlers import (
    massdm_start_command,
    massdm_message_handler,
    massdm_select_group_callback,
    massdm_confirm_callback,
    massdm_stop_callback,
    massdm_cancel_callback,
    massdm_start_callback,
    massdm_toggle_autostop_callback,
    massdm_errors_callback,
    massdm_delete_opts_callback,
    massdm_del_ad_callback,
    massdm_del_all_callback
)

massdm_lock = massdm_service._lock
massdm_progress = {}
massdm_errors = {}

async def get_massdm_progress_for_user(user_id: int) -> dict:
    task = await massdm_service.get_user_task(user_id)
    if task and "tracker" in task:
        return task["tracker"].get_stats()
    return {}

async def stop_user_massdm(user_id: int) -> bool:
    return await massdm_service.stop_massdm(user_id)

__all__ = [
    'massdm_start_command',
    'massdm_message_handler',
    'massdm_select_group_callback',
    'massdm_confirm_callback',
    'massdm_stop_callback',
    'massdm_cancel_callback',
    'massdm_start_callback',
    'massdm_lock',
    'massdm_progress',
    'massdm_errors',
    'get_massdm_progress_for_user',
    'stop_user_massdm',
]

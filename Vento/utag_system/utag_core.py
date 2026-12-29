import asyncio
import random
import time
import logging
import html
from typing import Dict, List, Optional, Any
from utag_system.action_engine import ActionEngine
from utag_system.utag_helpers import (
    get_utag_speed_seconds,
    send_completion_notification,
    ProgressThrottler,
    UTAG_SPEED_DEFAULT,
    is_supertag_mode,
)
from pyrogram import Client
from pyrogram.errors import FloodWait, ChatWriteForbidden, UserBannedInChannel
from pyrogram.enums import ParseMode

from utag_system.utag_config import UtagSettings, UtagConstants, DEFAULT_TAG_MESSAGES

logger = logging.getLogger(__name__)

# Per-account concurrency limit: each user session gets its own semaphore
# so one rate-limited account never blocks others.
UTAG_ACCOUNT_CONCURRENCY = 12


def _maybe_invalidate_dead_session(user_id: int, exc, ctx: str = "utag_core") -> None:
    """Fire-and-forget dead-session cleanup when a send fails with auth/session errors."""
    try:
        from session_manager import is_dead_session_error, invalidate_dead_session
        if is_dead_session_error(exc):
            asyncio.create_task(
                invalidate_dead_session(user_id, reason=f"{ctx}:{type(exc).__name__}")
            )
    except Exception:
        pass


class UtagError(Exception):
    pass


class ValidationError(UtagError):
    pass


class RateLimitError(UtagError):
    pass


class SpeedMonitor:
    """
    Periodically monitors and caches speed settings to reduce I/O load.
    Checks speed configuration every 2-3 seconds instead of on every iteration.
    Also enforces global admin ceiling for SuperTag batch sizes.
    """
    
    # Default batch sizes
    DEFAULT_USER_BATCH_SIZE = 30
    DEFAULT_GLOBAL_MAX_LIMIT = 50
    
    def __init__(self, user_id: int, settings: dict, check_interval: float = 2.5):
        self.user_id = user_id
        self.current_speed = get_utag_speed_seconds(settings)
        self.last_check_time = time.time()
        self.check_interval = check_interval
        self.last_mode = self.current_speed < 0.5
        self.mode_changed = False
        
        # Initialize global admin ceiling (will be refreshed on first check)
        self.global_max_limit = self.DEFAULT_GLOBAL_MAX_LIMIT
        self.user_batch_size = self.DEFAULT_USER_BATCH_SIZE
        self.previous_global_limit = self.DEFAULT_GLOBAL_MAX_LIMIT
    
    def should_refresh(self) -> bool:
        """Check if it's time to refresh the speed setting."""
        return time.time() - self.last_check_time >= self.check_interval
    
    async def refresh(self) -> bool:
        """
        Refresh speed settings from user_settings and global admin ceiling.
        Returns True if mode changed (Standard <-> SuperTag), False otherwise.
        Also updates the global max limit for batch size enforcement.
        """
        from config import user_settings
        current_time = time.time()
        
        if current_time - self.last_check_time < self.check_interval:
            return False
        
        self.last_check_time = current_time
        new_settings = user_settings.get(self.user_id, {})
        new_speed = get_utag_speed_seconds(new_settings)
        new_mode = new_speed < 0.5
        
        previous_mode = self.last_mode
        self.current_speed = new_speed
        self.last_mode = new_mode
        
        # Fetch and update global admin ceiling (supertag_max_limit)
        # This check happens in the same I/O cycle as speed check to maintain efficiency
        try:
            from config import admin_settings
            global_limit = admin_settings.get("supertag_max_limit", self.DEFAULT_GLOBAL_MAX_LIMIT)
            # Ensure the limit is a valid integer
            if isinstance(global_limit, (int, float)):
                self.global_max_limit = int(max(1, min(global_limit, 100)))  # Cap between 1-100
            else:
                self.global_max_limit = self.DEFAULT_GLOBAL_MAX_LIMIT
            
            # Log if global limit changed
            if self.global_max_limit != self.previous_global_limit:
                logger.info(
                    f"[SpeedMonitor] Global SuperTag limit changed: "
                    f"{self.previous_global_limit} -> {self.global_max_limit}"
                )
                self.previous_global_limit = self.global_max_limit
        except Exception as e:
            logger.warning(f"[SpeedMonitor] Failed to fetch global supertag_max_limit: {e}, using default {self.DEFAULT_GLOBAL_MAX_LIMIT}")
            self.global_max_limit = self.DEFAULT_GLOBAL_MAX_LIMIT
        
        # Calculate user's desired batch size based on speed
        # Higher speed = larger batch size (capped by global limit)
        if new_speed < 0.1:
            self.user_batch_size = min(50, self.global_max_limit)
        elif new_speed < 0.2:
            self.user_batch_size = min(40, self.global_max_limit)
        elif new_speed < 0.3:
            self.user_batch_size = min(35, self.global_max_limit)
        else:
            self.user_batch_size = min(self.DEFAULT_USER_BATCH_SIZE, self.global_max_limit)
        
        mode_changed = (previous_mode != new_mode)
        self.mode_changed = mode_changed
        
        if mode_changed:
            logger.info(
                f"[SpeedMonitor] Mode transition detected for user {self.user_id}: "
                f"{'SuperTag' if new_mode else 'Standard'} (speed: {new_speed:.2f}s, "
                f"batch_size: {self.user_batch_size}, global_limit: {self.global_max_limit})"
            )
        
        return mode_changed
    
    def is_supertag(self) -> bool:
        """Check if currently in SuperTag mode."""
        return self.last_mode
    
    def get_speed(self) -> float:
        """Get current cached speed value."""
        return self.current_speed
    
    def get_max_limit(self) -> int:
        """
        Get the effective batch size limit.
        Returns the minimum of user's calculated batch size and global admin ceiling.
        """
        return min(self.user_batch_size, self.global_max_limit)
    
    def get_global_limit(self) -> int:
        """Get the global admin ceiling for SuperTag batch size."""
        return self.global_max_limit


class CommandValidator:
    
    def __init__(self, settings: UtagSettings):
        self.settings = settings
    
    def validate_command(self, command: str) -> tuple[bool, str]:
        command = command.strip()
        
        if not command:
            return False, "Komanda bo'sh bo'lishi mumkin emas"
        
        if len(command) > self.settings.max_command_length:
            return False, f"Komanda juda uzun (max {self.settings.max_command_length} ta belgi)"
        
        if not command.startswith("/"):
            return False, "Komanda / bilan boshlanishi kerak"
        
        return True, ""
    
    def validate_timer_interval(self, interval: int) -> tuple[bool, str]:
        if interval < 60:
            return False, "Interval kamida 60 sekund bo'lishi kerak"
        
        if interval > 86400:
            return False, "Interval ko'pi bilan 24 soat bo'lishi mumkin"
        
        return True, ""


class TagMessageSelector:
    
    def __init__(self, messages: Dict[int, str] = None):
        self.messages = messages or DEFAULT_TAG_MESSAGES
    
    def get_random_message(self) -> str:
        if not self.messages:
            return "Salom! 👋"
        
        return random.choice(list(self.messages.values()))
    
    def get_message_by_id(self, message_id: int) -> Optional[str]:
        return self.messages.get(message_id)


class TagCommand:
    
    def __init__(self, user_id: int, command: str, message: str, created_at: float = 0):
        self.user_id = user_id
        self.command = command
        self.message = message
        self.created_at = created_at if created_at > 0 else time.time()
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            "user_id": self.user_id,
            "command": self.command,
            "message": self.message,
            "created_at": self.created_at
        }
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'TagCommand':
        return cls(
            data["user_id"],
            data["command"],
            data["message"],
            data.get("created_at", time.time())
        )


class TimerTask:
    
    def __init__(self, user_id: int, chat_id: int, interval: int, message: str = None, repeat_count: int = 1, repeat_delay: int = 5):
        self.user_id = user_id
        self.chat_id = chat_id
        self.interval = interval
        self.message = message
        self.repeat_count = repeat_count
        self.repeat_delay = repeat_delay
        self.last_sent = 0
        self.is_active = True
        self.created_at = time.time()
    
    def should_send(self) -> bool:
        if not self.is_active:
            return False
        
        return time.time() - self.last_sent >= self.interval
    
    def mark_sent(self):
        self.last_sent = time.time()
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            "user_id": self.user_id,
            "chat_id": self.chat_id,
            "interval": self.interval,
            "message": self.message,
            "repeat_count": self.repeat_count,
            "repeat_delay": self.repeat_delay,
            "last_sent": self.last_sent,
            "is_active": self.is_active,
            "created_at": self.created_at
        }
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'TimerTask':
        timer = cls(
            data["user_id"],
            data["chat_id"],
            data["interval"],
            data.get("message"),
            data.get("repeat_count", 1),
            data.get("repeat_delay", 5)
        )
        timer.last_sent = data.get("last_sent", 0)
        timer.is_active = data.get("is_active", True)
        timer.created_at = data.get("created_at", time.time())
        return timer


class CommandManager:
    
    def __init__(self, settings: UtagSettings):
        self.settings = settings
        self.commands: Dict[int, Dict[str, TagCommand]] = {}
        self._lock = asyncio.Lock()
    
    async def add_command(self, user_id: int, command: str, message: str) -> bool:
        async with self._lock:
            user_commands = self.commands.get(user_id, {})
            if len(user_commands) >= self.settings.max_custom_commands:
                return False
            
            try:
                from database_adapter import UtagDatabaseAdapter
                db_success = await UtagDatabaseAdapter.save_custom_command(user_id, command, message)
                if not db_success:
                    return False
                logger.info(f"[DB] Saved custom command '{command}' for user {user_id}")
            except Exception as e:
                logger.error(f"Error saving custom command to database: {e}")
                return False
            
            if user_id not in self.commands:
                self.commands[user_id] = {}
            
            self.commands[user_id][command] = TagCommand(user_id, command, message)
            return True
    
    async def remove_command(self, user_id: int, command: str) -> bool:
        async with self._lock:
            if user_id in self.commands and command in self.commands[user_id]:
                try:
                    from database_adapter import UtagDatabaseAdapter
                    db_success = await UtagDatabaseAdapter.delete_custom_command(user_id, command)
                    if not db_success:
                        return False
                    logger.info(f"[DB] Deleted custom command '{command}' for user {user_id}")
                except Exception as e:
                    logger.error(f"Error deleting custom command from database: {e}")
                    return False
                
                del self.commands[user_id][command]
                return True
            return False
    
    async def get_user_commands(self, user_id: int) -> List[TagCommand]:
        async with self._lock:
            return list(self.commands.get(user_id, {}).values())
    
    async def get_command(self, user_id: int, command: str) -> Optional[TagCommand]:
        async with self._lock:
            return self.commands.get(user_id, {}).get(command)
    
    async def command_exists(self, user_id: int, command: str) -> bool:
        async with self._lock:
            return command in self.commands.get(user_id, {})


class TimerManager:
    
    def __init__(self, settings: UtagSettings):
        self.settings = settings
        self.timers: Dict[int, List[TimerTask]] = {}
        self._lock = asyncio.Lock()
    
    async def add_timer(self, user_id: int, chat_id: int, interval: int, message: str = None) -> TimerTask:
        async with self._lock:
            timer = TimerTask(user_id, chat_id, interval, message)
            
            if user_id not in self.timers:
                self.timers[user_id] = []
            
            self.timers[user_id].append(timer)
            
            try:
                from database_adapter import UtagDatabaseAdapter
                await UtagDatabaseAdapter.save_timer(
                    user_id, chat_id, message or "", interval, 
                    timer.repeat_count, timer.repeat_delay
                )
            except Exception as e:
                logger.warning("Error saving timer to database: %s", e)
            
            return timer
    
    async def remove_timer(self, user_id: int, chat_id: int) -> bool:
        async with self._lock:
            if user_id in self.timers:
                self.timers[user_id] = [
                    t for t in self.timers[user_id] 
                    if t.chat_id != chat_id
                ]
                
                try:
                    from database_adapter import UtagDatabaseAdapter
                    await UtagDatabaseAdapter.delete_timer(user_id, chat_id)
                except Exception as e:
                    logger.warning("Error deleting timer from database: %s", e)
                
                return True
            return False
    
    async def get_user_timers(self, user_id: int) -> List[TimerTask]:
        async with self._lock:
            return self.timers.get(user_id, []).copy()
    
    async def get_due_timers(self) -> List[TimerTask]:
        async with self._lock:
            due_timers = []
            for user_id, timers in self.timers.items():
                for timer in timers:
                    if timer.should_send():
                        due_timers.append(timer)
            return due_timers
    
    async def load_timers_from_database(self):
        try:
            from database_adapter import UtagDatabaseAdapter
            all_timers = await UtagDatabaseAdapter.get_all_active_timers()
            
            async with self._lock:
                for timer_data in all_timers:
                    user_id = timer_data["user_id"]
                    chat_id = timer_data["chat_id"]
                    
                    if user_id not in self.timers:
                        self.timers[user_id] = []
                    
                    existing = any(t.chat_id == chat_id for t in self.timers[user_id])
                    if not existing:
                        timer = TimerTask.from_dict(timer_data)
                        self.timers[user_id].append(timer)
            
            logger.info("Loaded %d timers from database", len(all_timers))
        except Exception as e:
            logger.warning("Error loading timers from database: %s", e)
    
    async def update_timer_last_sent(self, user_id: int, chat_id: int):
        async with self._lock:
            if user_id in self.timers:
                for timer in self.timers[user_id]:
                    if timer.chat_id == chat_id:
                        timer.mark_sent()
                        
                        try:
                            from database_adapter import UtagDatabaseAdapter
                            await UtagDatabaseAdapter.update_timer_last_sent(
                                user_id, chat_id, int(timer.last_sent)
                            )
                        except Exception as e:
                            logger.warning("Error updating timer in database: %s", e)
                        break
    
    async def mark_timer_sent(self, timer: TimerTask):
        await self.update_timer_last_sent(timer.user_id, timer.chat_id)


class UtagService:
    
    def __init__(self, settings: UtagSettings):
        self.settings = settings
        self.validator = CommandValidator(settings)
        self.message_selector = TagMessageSelector()
        self.command_manager = CommandManager(settings)
        self.timer_manager = TimerManager(settings)
        self.active_tasks: Dict[int, Dict[str, Any]] = {}
        self._lock = asyncio.Lock()
        self._initialized = False
        self.user_commands: Dict[int, Dict[str, str]] = {}
        self._account_semaphores: Dict[int, asyncio.Semaphore] = {}

    def _get_account_semaphore(self, user_id: int) -> asyncio.Semaphore:
        sem = self._account_semaphores.get(user_id)
        if sem is None:
            sem = asyncio.Semaphore(UTAG_ACCOUNT_CONCURRENCY)
            self._account_semaphores[user_id] = sem
        return sem
    
    async def initialize(self):
        if not self._initialized:
            await self.timer_manager.load_timers_from_database()
            
            try:
                from database_adapter import UtagDatabaseAdapter
                all_cmds = await UtagDatabaseAdapter.get_all_custom_commands()
                for cmd_data in all_cmds:
                    u_id = cmd_data["user_id"]
                    cmd = cmd_data["command"]
                    msg = cmd_data["message"]
                    created = cmd_data.get("created_at", 0)
                    
                    if u_id not in self.command_manager.commands:
                        self.command_manager.commands[u_id] = {}
                    
                    self.command_manager.commands[u_id][cmd] = TagCommand(u_id, cmd, msg, created)
                logger.info(f"Loaded {len(all_cmds)} custom tag commands from database.")
            except Exception as e:
                logger.error(f"Error loading custom tag commands from database: {e}")
                
            self._initialized = True
    
    async def get_user_command(self, user_id: int, command_type: str) -> str:
        if user_id in self.user_commands and command_type in self.user_commands[user_id]:
            return self.user_commands[user_id][command_type]
        
        try:
            from database_adapter import UtagDatabaseAdapter
            custom_cmd = await UtagDatabaseAdapter.get_user_command_preference(user_id, command_type)
            
            if user_id not in self.user_commands:
                self.user_commands[user_id] = {}
            self.user_commands[user_id][command_type] = custom_cmd
            
            return custom_cmd
        except Exception as e:
            logger.warning("Error getting user command preference: %s", e)
            return command_type
    
    async def set_user_command(self, user_id: int, command_type: str, custom_command: str) -> bool:
        try:
            from database_adapter import UtagDatabaseAdapter
            success = await UtagDatabaseAdapter.set_user_command_preference(user_id, command_type, custom_command)
            
            if success:
                if user_id not in self.user_commands:
                    self.user_commands[user_id] = {}
                self.user_commands[user_id][command_type] = custom_command
            
            return success
        except Exception as e:
            logger.warning("Error setting user command preference: %s", e)
            return False
    
    async def add_custom_command(self, user_id: int, command: str, message: str) -> tuple[bool, str]:
        is_valid, error = self.validator.validate_command(command)
        if not is_valid:
            return False, error
        
        exists = await self.command_manager.command_exists(user_id, command)
        if exists:
            return False, "Komanda allaqachon mavjud"
        
        success = await self.command_manager.add_command(user_id, command, message)
        if success:
            return True, self.settings.messages["command_added"]
        else:
            return False, self.settings.messages["error_limit"]
    
    async def remove_custom_command(self, user_id: int, command: str) -> tuple[bool, str]:
        success = await self.command_manager.remove_command(user_id, command)
        if success:
            return True, self.settings.messages["command_removed"]
        else:
            return False, self.settings.messages["error_not_found"]
    
    async def get_user_commands(self, user_id: int) -> List[TagCommand]:
        return await self.command_manager.get_user_commands(user_id)
    
    async def execute_command(self, user_id: int, command: str) -> Optional[str]:
        tag_command = await self.command_manager.get_command(user_id, command)
        if tag_command:
            return tag_command.message
        return None
    
    async def add_timer(self, user_id: int, chat_id: int, interval: int, message: str = None) -> tuple[bool, str]:
        is_valid, error = self.validator.validate_timer_interval(interval)
        if not is_valid:
            return False, error
        
        await self.timer_manager.add_timer(user_id, chat_id, interval, message)
        return True, self.settings.messages["timer_set"]
    
    async def remove_timer(self, user_id: int, chat_id: int) -> tuple[bool, str]:
        success = await self.timer_manager.remove_timer(user_id, chat_id)
        if success:
            return True, self.settings.messages["timer_removed"]
        else:
            return False, self.settings.messages["error_not_found"]
    
    async def get_user_timers(self, user_id: int) -> List[TimerTask]:
        return await self.timer_manager.get_user_timers(user_id)
    
    async def process_due_timers(self, bot_client: Client) -> List[tuple[TimerTask, bool]]:
        due_timers = await self.timer_manager.get_due_timers()
        results = []

        for timer in due_timers:
            try:
                # Get userbot client for the timer owner
                from session_manager import get_user_client
                user_client = await get_user_client(timer.user_id)

                if user_client is None:
                    logger.warning(f"[UTAG_TIMER] No userbot client for user {timer.user_id}, skipping timer")
                    results.append((timer, False))
                    continue

                # Register owner in ACTIVE_UTAG_OWNERS to prevent refresh from disconnecting
                from plugins.utag import ACTIVE_UTAG_OWNERS
                ACTIVE_UTAG_OWNERS.add(timer.user_id)

                try:
                    # Ensure peer is resolved
                    from plugins.utag import ensure_peer_resolved
                    chat_id = timer.chat_id
                    if not await ensure_peer_resolved(user_client, chat_id):
                        logger.error(f"[UTAG_TIMER] Failed to resolve peer for chat {chat_id}")
                        results.append((timer, False))
                        continue

                    # Check userbot's role and fetch members
                    from pyrogram.enums import ChatMemberStatus
                    try:
                        my_member = await user_client.get_chat_member(chat_id, "me")
                        is_admin = my_member.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER)
                    except Exception as e:
                        logger.error(f"[UTAG_TIMER] Failed to check membership: {e}")
                        results.append((timer, False))
                        continue

                    # Fetch members based on role
                    members = []
                    if is_admin:
                        # Admins get all non-bot members
                        async for member in user_client.get_chat_members(chat_id):
                            u = member.user
                            if not u or u.is_bot or not u.first_name:
                                continue
                            members.append({"id": u.id, "first_name": u.first_name, "username": u.username})
                    else:
                        # Regular members get only admins
                        async for member in user_client.get_chat_members(chat_id, filter=ChatMembersFilter.ADMINISTRATORS):
                            u = member.user
                            if not u or u.is_bot or not u.first_name:
                                continue
                            members.append({"id": u.id, "first_name": u.first_name, "username": u.username})

                    logger.info(f"[UTAG_TIMER] Found {len(members)} members for chat {chat_id}, starting tagging")

                    # Tag all members with the timer message
                    message = timer.message or self.message_selector.get_random_message()
                    success_count = 0

                    for member in members:
                        try:
                            if member.get("username"):
                                mention = f"@{member['username']}"
                            else:
                                mention = f'<a href="tg://user?id={member["id"]}">{html.escape(member["first_name"])}</a>'

                            # Send with HTML parse mode
                            await user_client.send_message(
                                chat_id,
                                f"{mention} {message}",
                                parse_mode=ParseMode.HTML
                            )
                            success_count += 1
                            await asyncio.sleep(0.5)  # Rate limiting
                        except Exception as e:
                            logger.error(f"[UTAG_TIMER] Failed to tag member {member['id']}: {e}")
                            continue

                    logger.info(f"[UTAG_TIMER] Tagged {success_count}/{len(members)} members for chat {chat_id}")
                    await self.timer_manager.mark_timer_sent(timer)
                    results.append((timer, True))

                except FloodWait as e:
                    logger.warning(f"[UTAG_TIMER] FloodWait {e.value}s for chat {timer.chat_id}")
                    await asyncio.sleep(e.value + 1)
                    results.append((timer, False))
                except Exception as e:
                    logger.error(f"[UTAG_TIMER] Error processing timer for chat {timer.chat_id}: {e}")
                    results.append((timer, False))
                finally:
                    # Remove from ACTIVE_UTAG_OWNERS after processing
                    ACTIVE_UTAG_OWNERS.discard(timer.user_id)

            except Exception as e:
                logger.error(f"[UTAG_TIMER] Error getting userbot client for user {timer.user_id}: {e}")
                results.append((timer, False))

        return results

    async def get_active_tagging_count(self, user_id: int) -> int:
        async with self._lock:
            return sum(1 for k, v in self.active_tasks.items() if v["user_id"] == user_id)

    async def get_active_tagging_processes(self, user_id: int) -> list:
        async with self._lock:
            return [v for k, v in self.active_tasks.items() if v["user_id"] == user_id]

    async def stop_tagging(self, user_id: int, chat_id: int) -> bool:
        process_key = f"{user_id}_{chat_id}"
        async with self._lock:
            if process_key in self.active_tasks:
                self.active_tasks[process_key]["stop_flag"][0] = True
                logger.info(f"[UTAG] Requested stop tagging for user {user_id} in chat {chat_id}")
                return True
            return False

    async def stop_all_tagging(self, user_id: int) -> int:
        async with self._lock:
            count = 0
            for k, v in self.active_tasks.items():
                if v["user_id"] == user_id:
                    v["stop_flag"][0] = True
                    count += 1
            if count > 0:
                logger.info(f"[UTAG] Requested stop for all ({count}) tagging tasks of user {user_id}")
            return count

    async def pause_tagging(self, user_id: int, chat_id: int) -> bool:
        process_key = f"{user_id}_{chat_id}"
        async with self._lock:
            if process_key in self.active_tasks:
                self.active_tasks[process_key]["pause_flag"][0] = True
                logger.info(f"[UTAG] Paused tagging for user {user_id} in chat {chat_id}")
                return True
            return False

    async def resume_tagging(self, user_id: int, chat_id: int) -> bool:
        process_key = f"{user_id}_{chat_id}"
        async with self._lock:
            if process_key in self.active_tasks:
                self.active_tasks[process_key]["pause_flag"][0] = False
                logger.info(f"[UTAG] Resumed tagging for user {user_id} in chat {chat_id}")
                return True
            return False

    async def start_tagging(
        self,
        user_id: int,
        chat_id: int,
        client: Client,
        user_client: Client,
        members: List[str],
        tag_message: str,
        use_random_messages: bool,
        settings: dict,
        command: str
    ) -> tuple[bool, str]:
        process_key = f"{user_id}_{chat_id}"
        
        async with self._lock:
            if process_key in self.active_tasks:
                return False, "Siz allaqachon bu guruhda utag ishlatyapsiz!"
            
            active_count = sum(1 for k, v in self.active_tasks.items() if v["user_id"] == user_id)
            if active_count >= self.settings.max_parallel_utag:
                return False, f"Maksimal parallel utag limiti ({self.settings.max_parallel_utag}) ga yetdingiz."
            
            stop_flag = [False]
            pause_flag = [False]
            
            self.active_tasks[process_key] = {
                "user_id": user_id,
                "chat_id": chat_id,
                "stop_flag": stop_flag,
                "pause_flag": pause_flag,
                "tagged": 0,
                "failed": 0,
                "total": len(members),
                "start_time": time.time(),
                "last_message_id": None,
                "consecutive_deletions": 0,
                "consecutive_failures": 0
            }
            
            from task_supervisor import schedule_guarded
            task = schedule_guarded("UTAG Tagging Task", self._run_tagging_process(
                    user_id, chat_id, client, user_client, members, 
                    tag_message, use_random_messages, settings, stop_flag, pause_flag
                )
            )
            
            self.active_tasks[process_key]["task"] = task
            logger.info(f"[UTAG] Started tagging task for user {user_id} in chat {chat_id} with {len(members)} members.")
            
        return True, "Boshlandi"

    async def _process_single_tag(
        self,
        user_client: Client,
        chat_id: int,
        username: str,
        tag_message: str,
        use_random_messages: bool,
        used_messages: List[int],
        process_key: str,
        stop_flag: List[bool],
        pause_flag: List[bool],
        settings: dict,
        progress_throttler: ProgressThrottler,
        total_members: int,
        user_id: int
    ):
        """Process a single tag message (used in Standard mode)."""
        from queue_manager import update_task_progress

        sem = self._get_account_semaphore(user_id)
        
        # Select message text
        if use_random_messages:
            available = [k for k in DEFAULT_TAG_MESSAGES.keys() if k not in used_messages]
            if not available:
                used_messages.clear()
                available = list(DEFAULT_TAG_MESSAGES.keys())
            random_id = random.choice(available)
            used_messages.append(random_id)
            message_text = f"@{username} {DEFAULT_TAG_MESSAGES[random_id]}"
        elif tag_message:
            message_text = f"@{username} {tag_message}"
        else:
            message_text = f"@{username}"
        
        await ActionEngine.apply_dispatch_suppression(user_client, chat_id, settings, settings)

        # Detect custom emojis and HTML entities for Premium emoji support
        has_custom_emoji = "<tg-emoji" in message_text or "tg://emoji" in message_text
        has_html_entities = any(tag in message_text for tag in ["<b>", "<i>", "<u>", "<s>", "<code>", "<pre>", "<a href="])
        use_html_parse = has_custom_emoji or has_html_entities

        try:
            async with sem:
                if use_html_parse:
                    sent_msg = await user_client.send_message(chat_id, message_text, parse_mode=ParseMode.HTML)
                else:
                    sent_msg = await user_client.send_message(chat_id, message_text)

            async with self._lock:
                if process_key in self.active_tasks:
                    self.active_tasks[process_key]["tagged"] += 1
                    self.active_tasks[process_key]["consecutive_failures"] = 0
                    self.active_tasks[process_key]["last_message_id"] = sent_msg.id

                    progress_pct = int((self.active_tasks[process_key]["tagged"] / total_members) * 100)
                    if progress_throttler.should_update():
                        await update_task_progress(user_id, progress_pct)

            logger.debug(f"[SINGLE TAG] Sent to {username}: msg_id={sent_msg.id}")

        except FloodWait as e:
            logger.warning(f"[SINGLE TAG] FloodWait {e.value}s for {username}")
            await asyncio.sleep(e.value + 3)
            try:
                # Re-evaluate parse mode on retry
                has_custom_emoji = "<tg-emoji" in message_text or "tg://emoji" in message_text
                has_html_entities = any(tag in message_text for tag in ["<b>", "<i>", "<u>", "<s>", "<code>", "<pre>", "<a href="])
                use_html_parse = has_custom_emoji or has_html_entities

                async with sem:
                    if use_html_parse:
                        sent_msg = await user_client.send_message(chat_id, message_text, parse_mode=ParseMode.HTML)
                    else:
                        sent_msg = await user_client.send_message(chat_id, message_text)
                
                async with self._lock:
                    if process_key in self.active_tasks:
                        self.active_tasks[process_key]["tagged"] += 1
                        self.active_tasks[process_key]["consecutive_failures"] = 0
                        self.active_tasks[process_key]["last_message_id"] = sent_msg.id
            except Exception as ex:
                logger.error(f"[SINGLE TAG] Failed after FloodWait: {ex}")
                async with self._lock:
                    if process_key in self.active_tasks:
                        self.active_tasks[process_key]["failed"] += 1
                        self.active_tasks[process_key]["consecutive_failures"] += 1
        
        except (ChatWriteForbidden, UserBannedInChannel) as e:
            logger.warning(f"[SINGLE TAG] User restricted/banned: {e}")
            raise
        
        except Exception as e:
            logger.error(f"[SINGLE TAG] Exception for {username}: {e}")
            _maybe_invalidate_dead_session(user_id, e, "single_tag")
            async with self._lock:
                if process_key in self.active_tasks:
                    self.active_tasks[process_key]["failed"] += 1
                    self.active_tasks[process_key]["consecutive_failures"] += 1
    
    async def _process_supertag_batch(
        self,
        user_client: Client,
        chat_id: int,
        batch: List[str],
        tag_message: str,
        use_random_messages: bool,
        used_messages: List[int],
        process_key: str,
        stop_flag: List[bool],
        pause_flag: List[bool],
        settings: dict,
        progress_throttler: ProgressThrottler,
        total_members: int,
        user_id: int
    ):
        """Process a batch of tags in parallel using asyncio.gather (SuperTag mode)."""

        sem = self._get_account_semaphore(user_id)

        async def send_tag(username: str):
            """Coroutine to send a single tag within the batch."""
            if stop_flag[0]:
                return
            
            # Select message text
            if use_random_messages:
                available = [k for k in DEFAULT_TAG_MESSAGES.keys() if k not in used_messages]
                if not available:
                    used_messages.clear()
                    available = list(DEFAULT_TAG_MESSAGES.keys())
                random_id = random.choice(available)
                used_messages.append(random_id)
                message_text = f"@{username} {DEFAULT_TAG_MESSAGES[random_id]}"
            elif tag_message:
                message_text = f"@{username} {tag_message}"
            else:
                message_text = f"@{username}"
            
            # Detect custom emojis and HTML entities for Premium emoji support
            has_custom_emoji = "<tg-emoji" in message_text or "tg://emoji" in message_text
            has_html_entities = any(tag in message_text for tag in ["<b>", "<i>", "<u>", "<s>", "<code>", "<pre>", "<a href="])
            use_html_parse = has_custom_emoji or has_html_entities

            try:
                async with sem:
                    if use_html_parse:
                        sent_msg = await user_client.send_message(chat_id, message_text, parse_mode=ParseMode.HTML)
                    else:
                        sent_msg = await user_client.send_message(chat_id, message_text)

                async with self._lock:
                    if process_key in self.active_tasks:
                        self.active_tasks[process_key]["tagged"] += 1
                        self.active_tasks[process_key]["consecutive_failures"] = 0

                logger.debug(f"[SUPERTAG] Sent to {username}: msg_id={sent_msg.id}")
                return True

            except FloodWait as e:
                logger.warning(f"[SUPERTAG] FloodWait {e.value}s for {username}")
                await asyncio.sleep(e.value + 1)
                try:
                    # Re-evaluate parse mode on retry
                    has_custom_emoji = "<tg-emoji" in message_text or "tg://emoji" in message_text
                    has_html_entities = any(tag in message_text for tag in ["<b>", "<i>", "<u>", "<s>", "<code>", "<pre>", "<a href="])
                    use_html_parse = has_custom_emoji or has_html_entities

                    async with sem:
                        if use_html_parse:
                            sent_msg = await user_client.send_message(chat_id, message_text, parse_mode=ParseMode.HTML)
                        else:
                            sent_msg = await user_client.send_message(chat_id, message_text)
                    
                    async with self._lock:
                        if process_key in self.active_tasks:
                            self.active_tasks[process_key]["tagged"] += 1
                            self.active_tasks[process_key]["consecutive_failures"] = 0
                    return True
                except Exception as ex:
                    logger.error(f"[SUPERTAG] Failed after FloodWait for {username}: {ex}")
                    async with self._lock:
                        if process_key in self.active_tasks:
                            self.active_tasks[process_key]["failed"] += 1
                            self.active_tasks[process_key]["consecutive_failures"] += 1
                    return False
            
            except (ChatWriteForbidden, UserBannedInChannel) as e:
                logger.warning(f"[SUPERTAG] User restricted/banned {username}: {e}")
                async with self._lock:
                    if process_key in self.active_tasks:
                        self.active_tasks[process_key]["failed"] += 1
                        self.active_tasks[process_key]["consecutive_failures"] += 1
                return False
            
            except Exception as e:
                logger.error(f"[SUPERTAG] Exception for {username}: {e}")
                _maybe_invalidate_dead_session(user_id, e, "supertag")
                async with self._lock:
                    if process_key in self.active_tasks:
                        self.active_tasks[process_key]["failed"] += 1
                        self.active_tasks[process_key]["consecutive_failures"] += 1
                return False
        
        # Send all tags in the batch in parallel
        try:
            results = await asyncio.gather(*[send_tag(username) for username in batch], return_exceptions=True)
            logger.info(f"[SUPERTAG] Batch of {len(batch)} completed: {sum(1 for r in results if r is True)} succeeded")
        except Exception as e:
            logger.error(f"[SUPERTAG] Batch processing error: {e}")
    
    async def _record_utag_activity(self, user_client: Client, user_id: int, tagged_count: int):
        """Daily utag activity counter; awards +2 VenCoin at 1000 tags/day."""
        try:
            from datetime import datetime, timezone, timedelta
            import database as _db
            today = datetime.now(timezone(timedelta(hours=5))).strftime("%Y-%m-%d")
            total, rewarded = await _db.increment_daily_utag(user_id, today)
            if total >= 1000 and not rewarded:
                await _db.mark_utag_rewarded(user_id)
                await _db.add_vencoin(user_id, 2)
                try:
                    await user_client.send_message(
                        user_id,
                        "🪙 **Faollik bonusi!**\n\nBugun 1000+ ta userga utag qildingiz!\n🎁 +2 VenCoin"
                    )
                except Exception:
                    pass
                logger.info(f"[UTAG] Daily reward +2 VenCoin for user {user_id} ({total} tags)")
        except Exception as e:
            logger.debug(f"[UTAG] Activity reward tracking failed: {e}")

    async def _run_tagging_process(
        self,
        user_id: int,
        chat_id: int,
        client: Client,
        user_client: Client,
        members: List[str],
        tag_message: str,
        use_random_messages: bool,
        settings: dict,
        stop_flag: List[bool],
        pause_flag: List[bool]
    ):
        process_key = f"{user_id}_{chat_id}"
        
        logger.info(f"[STEP 1] Task started: user_id={user_id}, chat_id={chat_id}, members_count={len(members)}, use_random={use_random_messages}")
        logger.info(f"[DEBUG UTAG] Task Execution Started: user_id={user_id}, chat_id={chat_id}, members_count={len(members)}, use_random={use_random_messages}")
        
        try:
            logger.info("[STEP 2] About to import queue_manager functions")
            from queue_manager import register_active_task, update_task_progress, unregister_active_task
            logger.info("[STEP 2a] queue_manager functions imported successfully")
            
            logger.info("[STEP 2b] About to call asyncio.current_task()")
            background_task = asyncio.current_task()
            logger.info(f"[STEP 2b] Got current task: {background_task}")
            
            logger.info("[STEP 2c] About to call register_active_task()")
            logger.info(f"[STEP 2c1] Calling with user_id={user_id}, task_type=utag, target=Chat {chat_id}")
            await register_active_task(
                user_id=user_id,
                task_type="utag",
                target=f"Chat {chat_id}",
                stop_flag=stop_flag,
                task_object=background_task
            )
            logger.info("[STEP 2d] register_active_task() completed")
            
            logger.info("[STEP 3] About to parse settings")
            speed_seconds = get_utag_speed_seconds(settings)
            show_completion = settings.get("utag_completion_msg", True)
            typing_status = settings.get("utag_typing_status", True)
            auto_stop_on_delete = settings.get("utag_auto_stop_on_delete", True)
            delete_timer = settings.get("utag_delete_timer", 2)
            
            # Initialize SpeedMonitor for periodic configuration checks (every 2-3 seconds)
            speed_monitor = SpeedMonitor(user_id, settings, check_interval=2.5)
            
            # SuperTag configuration (encapsulated, only active when speed < 0.5s)
            is_supertag = speed_monitor.is_supertag()
            supertag_config = {
                "is_supertag": is_supertag,
                "users_per_second": 1.0 / speed_seconds if speed_seconds > 0 else 0,
                "base_cooldown": speed_seconds,
                "use_random_delay": True,
                "random_delay_range": 0.2  # ±20% variation
            }
            
            # Dynamic batch size for parallel processing (enforced by global admin ceiling)
            # Will be updated dynamically by SpeedMonitor.refresh() during execution
            initial_batch_size = speed_monitor.get_max_limit()
            mode_transition_notified = False

            logger.info(
                f"[STEP 3a] Config parsed: speed={speed_seconds}s, show_completion={show_completion}, "
                f"typing={typing_status}, auto_stop={auto_stop_on_delete}, is_supertag={is_supertag}, "
                f"batch_size={initial_batch_size}, global_limit={speed_monitor.get_global_limit()}"
            )
            used_messages = []
            progress_throttler = ProgressThrottler(speed_seconds)

            logger.info(f"[STEP 4] Pre-loop flag check: stop_flag={stop_flag[0]}, pause_flag={pause_flag[0]}, process_key in active_tasks={process_key in self.active_tasks}")
            logger.info(f"[FLAG CHECK] stop_flag[0]={stop_flag[0]}, pause_flag[0]={pause_flag[0]}, process_key={process_key}, in_active_tasks={process_key in self.active_tasks}")
            
            logger.info(f"[STEP 5] About to enter member loop with {len(members)} members")
            logger.info(f"[LOOP START] Entering for loop with {len(members)} members")
            
            # Main processing loop with dynamic mode switching
            current_index = 0
            while current_index < len(members):
                # Periodically check speed settings (every 2-3 seconds)
                mode_changed = await speed_monitor.refresh()
                
                if mode_changed and not mode_transition_notified:
                    # Mode transition detected - notify and switch execution path
                    new_mode = "SuperTag" if speed_monitor.is_supertag() else "Standard"
                    logger.info(f"[MODE SWITCH] Transitioning to {new_mode} mode at index {current_index}")
                    
                    try:
                        await user_client.send_message(chat_id, f"⚡️ SuperTag rejimga almashtirildi!")
                        mode_transition_notified = True
                    except Exception as e:
                        logger.warning(f"[MODE SWITCH] Failed to send transition notification: {e}")
                
                # Update current mode and config
                is_supertag = speed_monitor.is_supertag()
                current_speed = speed_monitor.get_speed()
                
                # Update supertag_config with current values
                supertag_config["is_supertag"] = is_supertag
                supertag_config["base_cooldown"] = current_speed
                supertag_config["users_per_second"] = 1.0 / current_speed if current_speed > 0 else 0
                
                # Get dynamic batch size (enforced by global admin ceiling)
                # This is recalculated on every refresh cycle (every 2-3 seconds)
                current_batch_size = speed_monitor.get_max_limit()
                logger.debug(f"[BATCH] Dynamic batch size: {current_batch_size} (user_calc: {speed_monitor.user_batch_size}, global_limit: {speed_monitor.global_max_limit})")
                
                # Check stop/pause flags
                if stop_flag[0] or process_key not in self.active_tasks:
                    logger.info(f"[BREAK] Stop flag or missing process_key: stop_flag={stop_flag[0]}, in_active_tasks={process_key in self.active_tasks}")
                    break
                
                if pause_flag[0]:
                    logger.info(f"[PAUSE] Task is paused. Waiting for resume...")
                    while pause_flag[0]:
                        if stop_flag[0] or process_key not in self.active_tasks:
                            break
                        await asyncio.sleep(1)
                    if stop_flag[0] or process_key not in self.active_tasks:
                        break
                
                # Get process stats
                async with self._lock:
                    process_info = self.active_tasks.get(process_key)
                    if not process_info:
                        logger.info(f"[BREAK] Process info not found for {process_key}")
                        break
                    consecutive_deletions = process_info.get("consecutive_deletions", 0)
                    consecutive_failures = process_info.get("consecutive_failures", 0)
                    last_message_id = process_info.get("last_message_id")
                
                # Check consecutive failures threshold
                if consecutive_failures >= 5:
                    logger.warning(f"[AUTO-STOP] Stopped due to {consecutive_failures} consecutive failures")
                    break
                
                # Check auto-stop on delete
                if last_message_id and auto_stop_on_delete:
                    try:
                        msg = await user_client.get_messages(chat_id, last_message_id)
                        if msg is None or msg.empty:
                            consecutive_deletions += 1
                            logger.info(f"[AUTO-STOP] Last tag message deleted. Consecutive deletions: {consecutive_deletions}")
                            async with self._lock:
                                if process_key in self.active_tasks:
                                    self.active_tasks[process_key]["consecutive_deletions"] = consecutive_deletions
                            
                            if consecutive_deletions >= 5:
                                logger.warning(f"[AUTO-STOP] Stopped due to {consecutive_deletions} consecutive deletions")
                                break
                        else:
                            consecutive_deletions = 0
                            async with self._lock:
                                if process_key in self.active_tasks:
                                    self.active_tasks[process_key]["consecutive_deletions"] = 0
                    except Exception as e:
                        logger.error(f"[AUTO-STOP] Error checking deleted message: {e}")
                
                # Determine batch size based on mode (enforced by global admin ceiling)
                if is_supertag:
                    batch_size = current_batch_size  # Dynamic batch size from SpeedMonitor
                else:
                    batch_size = 1  # Standard mode: process one at a time
                
                # Get batch of members
                batch = members[current_index:current_index + batch_size]
                if not batch:
                    break
                
                logger.info(
                    f"[BATCH] Processing batch of {len(batch)} members "
                    f"(mode: {'SuperTag' if is_supertag else 'Standard'}, "
                    f"batch_size: {batch_size}, "
                    f"global_limit: {speed_monitor.get_global_limit()}, "
                    f"index: {current_index})"
                )
                
                # Process batch
                if is_supertag and len(batch) > 1:
                    # SuperTag mode: parallel processing with asyncio.gather
                    await self._process_supertag_batch(
                        user_client, chat_id, batch, tag_message, use_random_messages,
                        used_messages, process_key, stop_flag, pause_flag, settings,
                        progress_throttler, len(members), user_id
                    )
                else:
                    # Standard mode or single member: sequential processing
                    for username in batch:
                        await self._process_single_tag(
                            user_client, chat_id, username, tag_message, use_random_messages,
                            used_messages, process_key, stop_flag, pause_flag, settings,
                            progress_throttler, len(members), user_id
                        )
                        
                        # Check if we should continue (flags might have changed during processing)
                        if stop_flag[0] or process_key not in self.active_tasks:
                            break
                        
                        # Apply delay for standard mode
                        if not is_supertag:
                            variation = current_speed * 0.2
                            random_delay = random.uniform(0, variation)
                            total_delay = current_speed + random_delay
                            logger.info(f"[DELAY] Standard mode: sleeping {total_delay:.2f}s")
                            await asyncio.sleep(total_delay)
                
                # Move to next batch
                current_index += len(batch)
                await self._record_utag_activity(user_client, user_id, len(batch))
                
                # Apply batch cooldown for SuperTag mode
                if is_supertag:
                    base = supertag_config["base_cooldown"]
                    range_pct = supertag_config["random_delay_range"]
                    variation = base * range_pct
                    random_delay = random.uniform(0, variation)
                    total_delay = base + random_delay
                    logger.info(f"[DELAY] SuperTag mode: sleeping {total_delay:.2f}s after batch")
                    await asyncio.sleep(total_delay)
                
                # Update progress
                async with self._lock:
                    if process_key in self.active_tasks:
                        tagged = self.active_tasks[process_key]["tagged"]
                        progress_pct = int((tagged / len(members)) * 100)
                        if progress_throttler.should_update():
                            await update_task_progress(user_id, progress_pct)
            
            logger.info(f"[STEP 19] Member loop finished. Total processed: {current_index}")
            
            logger.info(f"[STEP 20] Checking completion report: show_completion={show_completion}")
            if show_completion:
                async with self._lock:
                    tagged = 0
                    if process_key in self.active_tasks:
                        tagged = self.active_tasks[process_key]["tagged"]
                
                # Get latest settings for consistent branding in completion message
                from config import user_settings
                latest_settings = user_settings.get(user_id, {})
                
                await send_completion_notification(
                    user_client, chat_id, tagged, delete_timer, show_completion=True, settings=latest_settings
                )
                logger.info(f"[STEP 21] Completion notification sent: tagged={tagged}")
                    
        except Exception as e:
            logger.exception(f"[UNCAUGHT EXCEPTION] Unhandled exception in _run_tagging_process: {e}")
            logger.info(f"[FATAL] Task terminated due to uncaught exception")
            import traceback
            logger.info(f"[FATAL TRACEBACK]\n{traceback.format_exc()}")
        finally:
            logger.info(f"[STEP 22] Entering finally block for cleanup")
            async with self._lock:
                self.active_tasks.pop(process_key, None)
            
            logger.info(f"[STEP 23] About to unregister from queue_manager")
            await unregister_active_task(user_id)
            logger.info(f"[STEP 24] Unregistered from queue_manager")
            logger.info(f"[STEP 25] Task Execution Completed & Cleaned Up: user_id={user_id}, chat_id={chat_id}")
            logger.info(f"[DEBUG UTAG] Task Execution Completed & Cleaned Up: user_id={user_id}, chat_id={chat_id}")

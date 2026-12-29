import asyncio
import random
import time
import logging
from typing import Dict, List, Optional, Tuple, Any
from pyrogram import Client
from pyrogram.enums import ParseMode
from pyrogram.errors import (
    FloodWait, UserDeactivated, UserIsBlocked, PeerIdInvalid,
    ChatWriteForbidden, UserPrivacyRestricted, ChatAdminRequired,
    InputUserDeactivated, PeerFlood, ChannelPrivate, UserPrivacyRestricted,
    ChatRestricted, UserNotMutualContact, BadRequest
)

from massdm_system.massdm_config import MassDMSettings, MassDMConstants, SPAMBOT_UNLOCK_KEYWORDS, SPAMBOT_RESTRICTION_KEYWORDS

logger = logging.getLogger(__name__)

# Per-account send concurrency: each user session gets its own semaphore
# so one FloodWait-limited account never slows down other users.
MASSDM_ACCOUNT_CONCURRENCY = 12
MASSDM_SEND_CHUNK = 24
MAX_COMPLETED_TASKS = 200


def _maybe_invalidate_dead_session(client: Client, exc, ctx: str = "massdm") -> None:
    """Fire-and-forget dead-session cleanup on auth/session send failures."""
    try:
        from session_manager import (
            is_dead_session_error, invalidate_dead_session, _session_owner_from_client,
        )
        if not is_dead_session_error(exc):
            return
        owner_id = _session_owner_from_client(client)
        if owner_id:
            asyncio.create_task(
                invalidate_dead_session(owner_id, reason=f"{ctx}:{type(exc).__name__}")
            )
    except Exception:
        pass


class MassDMError(Exception):
    pass


class SessionError(MassDMError):
    pass


class RateLimitError(MassDMError):
    pass


class ValidationError(MassDMError):
    pass


class SpamBotRestrictedError(MassDMError):
    pass


class ErrorClassifier:
    
    @classmethod
    def classify(cls, error: Exception) -> str:
        error_name = type(error).__name__
        error_msg = str(error).lower()
        
        logger.info(f"[MassDM ErrorClassifier] error_name={error_name}, error_msg={error_msg}")
        
        if any(kw in error_msg for kw in ["stars", "paid_media", "payment_required", "stellar"]) or \
           any(kw in error_name for kw in ["StarsFeeRequired", "PaidMediaRequired", "PaymentRequired"]):
            return MassDMConstants.ERROR_PAYMENT
        
        if "blocked" in error_msg or "UserIsBlocked" in error_name:
            return MassDMConstants.ERROR_BLOCKED
        
        if "deactivated" in error_msg or "InputUserDeactivated" in error_name or "UserDeactivated" in error_name:
            return MassDMConstants.ERROR_DEACTIVATED
        
        if "privacy" in error_msg or "UserPrivacyRestricted" in error_name:
            return MassDMConstants.ERROR_PRIVACY
        
        if "not found" in error_msg or "PeerIdInvalid" in error_name or "ChannelPrivate" in error_name:
            return MassDMConstants.ERROR_NOT_FOUND
        
        if "write_forbidden" in error_msg or "ChatWriteForbidden" in error_name:
            return MassDMConstants.ERROR_WRITE_FORBIDDEN
        
        if "premium" in error_msg or "DirectMessagePremiumRequired" in error_name:
            return MassDMConstants.ERROR_PREMIUM
        
        if "FloodWait" in error_name or "PeerFlood" in error_name:
            return MassDMConstants.ERROR_FLOODWAIT
        
        if "forbidden" in error_msg or "Forbidden" in error_name or "ChatRestricted" in error_name:
            return MassDMConstants.ERROR_FORBIDDEN
        
        if "mutual" in error_msg or "UserNotMutualContact" in error_name:
            return MassDMConstants.ERROR_PRIVACY
        
        if "admin" in error_msg or "ChatAdminRequired" in error_name:
            return MassDMConstants.ERROR_FORBIDDEN
        
        if "bad request" in error_msg or "BadRequest" in error_name:
            return MassDMConstants.ERROR_FORBIDDEN
        
        if "connection" in error_msg or "ConnectionError" in error_name:
            return MassDMConstants.ERROR_SESSION
        
        if "not started" in error_msg or "client has not been started" in error_msg:
            return MassDMConstants.ERROR_SESSION
        
        logger.warning(f"[MassDM ErrorClassifier] Unknown error: {error_name} - {error_msg}")
        return MassDMConstants.ERROR_UNKNOWN


class SpamBotChecker:
    
    def __init__(self, timeout: float = 5.0):
        self.timeout = timeout
        self.unlock_keywords = SPAMBOT_UNLOCK_KEYWORDS
        self.restriction_keywords = SPAMBOT_RESTRICTION_KEYWORDS
    
    async def send_start(self, client: Client) -> str:
        try:
            await asyncio.wait_for(
                client.send_message("spambot", "/start"), 
                timeout=self.timeout
            )
            await asyncio.sleep(1)
            
            async for message in client.get_chat_history("spambot", limit=3):
                if message.from_user and message.from_user.username == "SpamBot":
                    if message.text:
                        text = message.text.lower()
                        if any(kw in text for kw in self.unlock_keywords):
                            return "clear"
                        if any(kw in text for kw in self.restriction_keywords):
                            return "restricted"
            return "unknown"
            
        except asyncio.TimeoutError:
            return "unknown"
        except Exception:
            return "unknown"
    
    async def double_start(self, client: Client) -> str:
        status1 = await self.send_start(client)
        await asyncio.sleep(random.uniform(1.0, 2.0))
        status2 = await self.send_start(client)
        
        if status1 == "clear" or status2 == "clear":
            return "clear"
        if status1 == "restricted" or status2 == "restricted":
            return "restricted"
        return "unknown"
    
    async def milestone_check(self, client: Client) -> str:
        return await self.send_start(client)
    
    async def failure_restart(self, client: Client) -> str:
        return await self.send_start(client)


class MessageSender:
    
    def __init__(self, settings: MassDMSettings):
        self.settings = settings
        self.error_classifier = ErrorClassifier()
        self.spambot_checker = SpamBotChecker(settings.spambot_timeout)
    
    async def initialize_session(self, client: Client) -> str:
        return await self.spambot_checker.double_start(client)
    
    async def send_message(
        self,
        client: Client,
        user_id: int,
        message: str,
        delay: Optional[float] = None
    ) -> Tuple[bool, str, Optional[int]]:
        if delay is None:
            delay = random.uniform(self.settings.min_delay, self.settings.max_delay)

        try:
            await asyncio.sleep(delay)

            # Use the active user client directly from memory (not bot client)
            # This avoids session path mismatches on Railway volumes
            if not client or not client.is_connected:
                error_msg = f"SessionError: Client not connected (user_id={user_id})"
                logger.error(f"[MassDM MessageSender] {error_msg}")
                return False, error_msg, None

            # Detect if message contains custom emoji or HTML entities
            # Use HTML parse mode to support Telegram Premium Custom Emojis (<tg-emoji>)
            has_custom_emoji = "<tg-emoji" in message or "tg://emoji" in message
            has_html_entities = any(tag in message for tag in ["<b>", "<i>", "<u>", "<s>", "<code>", "<pre>", "<a href="])

            parse_mode = ParseMode.HTML if (has_custom_emoji or has_html_entities) else None

            logger.debug(f"[MassDM MessageSender] parse_mode={parse_mode}, custom_emoji={has_custom_emoji}")

            # Send message with appropriate parse mode
            sent_msg = await client.send_message(user_id, message, parse_mode=parse_mode)

            return True, "", sent_msg.id

        except FloodWait as e:
            wait_time = e.value
            if wait_time > self.settings.floodwait_auto_stop_threshold:
                error_msg = f"FloodWait: {wait_time}s (threshold exceeded)"
                logger.warning(f"[MassDM MessageSender] {error_msg}")
                return False, error_msg, None

            logger.info(f"[MassDM MessageSender] FloodWait {wait_time}s, waiting...")
            await asyncio.sleep(wait_time + 1)
            try:
                # Retry after FloodWait using the same client
                has_custom_emoji = "<tg-emoji" in message or "tg://emoji" in message
                has_html_entities = any(tag in message for tag in ["<b>", "<i>", "<u>", "<s>", "<code>", "<pre>", "<a href="])
                parse_mode = ParseMode.HTML if (has_custom_emoji or has_html_entities) else None

                sent_msg = await client.send_message(user_id, message, parse_mode=parse_mode)
                return True, "", sent_msg.id
            except Exception as e:
                error_type = type(e).__name__
                error_detail = f"{error_type}: {str(e)}"
                logger.error(f"[MassDM MessageSender] Retry failed: {error_detail}")
                _maybe_invalidate_dead_session(client, e, "massdm_retry")
                return False, self.error_classifier.classify(e), None

        except Exception as e:
            error_type = type(e).__name__
            error_detail = f"{error_type}: {str(e)}"
            logger.error(f"[MassDM MessageSender] Send failed: {error_detail}")
            _maybe_invalidate_dead_session(client, e, "massdm_send")
            return False, self.error_classifier.classify(e), None
    
    async def check_spambot_milestone(self, client: Client) -> str:
        return await self.spambot_checker.milestone_check(client)
    
    async def check_spambot_failure(self, client: Client) -> str:
        return await self.spambot_checker.failure_restart(client)


class ProgressTracker:
    
    def __init__(self, total: int, settings: MassDMSettings, group_id: int = 0):
        self.total = total
        self.success = 0
        self.failed = 0
        self.consecutive_failures = 0
        self.errors: List[Tuple[str, str]] = []
        self.history: Dict[int, int] = {}
        self.start_time = time.time()
        self.last_update = time.time()
        self.settings = settings
        self.group_id = group_id
        
        self.spambot_status = "unknown"
        self.spambot_checked = False
        self.last_spambot_check = 0
        self.auto_stop_reason = None
    
    def add_success(self):
        self.success += 1
        self.consecutive_failures = 0
        self.last_update = time.time()
    
    def add_failure(self, user_display: str, error: str):
        self.failed += 1
        self.consecutive_failures += 1
        # Store both display-friendly error and raw exception string
        self.errors.append((user_display, error))
        self.last_update = time.time()
    
    def should_check_spambot_milestone(self) -> bool:
        current_total = self.success + self.failed
        
        milestones = self.settings.spambot_check_milestones
        return current_total in milestones
    
    def should_stop_on_consecutive_failures(self) -> bool:
        return self.consecutive_failures >= self.settings.consecutive_failures_auto_stop
    
    def should_stop_on_spambot_restriction(self) -> bool:
        if self.spambot_checked and "restricted" in self.spambot_status.lower():
            return self.consecutive_failures >= 3
        return False
    
    def update_spambot_status(self, status: str):
        self.spambot_status = f"✅ clear" if status == "clear" else f"⚠️ restricted" if status == "restricted" else "❓ unknown"
        self.spambot_checked = True
        self.last_spambot_check = time.time()
    
    def get_progress(self) -> float:
        if self.total == 0:
            return 0.0
        return ((self.success + self.failed) / self.total) * 100
    
    def get_elapsed_time(self) -> float:
        return time.time() - self.start_time
    
    def get_stats(self) -> Dict[str, Any]:
        return {
            "total": self.total,
            "success": self.success,
            "failed": self.failed,
            "consecutive_failures": self.consecutive_failures,
            "progress": self.get_progress(),
            "elapsed_time": self.get_elapsed_time(),
            "errors": self.errors[-10:],
            "spambot_status": self.spambot_status,
            "spambot_checked": self.spambot_checked,
            "auto_stop_reason": self.auto_stop_reason,
            "group_id": getattr(self, 'group_id', 0)
        }


class MassDMService:
    
    def __init__(self, settings: MassDMSettings):
        self.settings = settings
        self.message_sender = MessageSender(settings)
        self.active_tasks: Dict[int, Dict[str, Any]] = {}
        self.massdm_settings: Dict[int, Dict[str, Any]] = {}
        self.auto_stopped_tasks: Dict[str, Dict[str, Any]] = {}
        self.completed_tasks: Dict[int, Dict[str, Any]] = {}
        self._lock = asyncio.Lock()
        self._account_semaphores: Dict[int, asyncio.Semaphore] = {}

    def _get_account_semaphore(self, user_id: int) -> asyncio.Semaphore:
        sem = self._account_semaphores.get(user_id)
        if sem is None:
            sem = asyncio.Semaphore(MASSDM_ACCOUNT_CONCURRENCY)
            self._account_semaphores[user_id] = sem
        return sem

    def _purge_completed_locked(self) -> None:
        """Evict oldest completed task entries so the dict never grows unbounded."""
        if len(self.completed_tasks) <= MAX_COMPLETED_TASKS:
            return
        oldest = sorted(
            self.completed_tasks.items(),
            key=lambda kv: kv[1].get("timestamp", 0),
        )
        for key, _ in oldest[: len(self.completed_tasks) - MAX_COMPLETED_TASKS]:
            self.completed_tasks.pop(key, None)
    
    async def start_massdm(
        self,
        user_id: int,
        client: Client,
        target_users: List[Dict[str, Any]],
        message: str,
        status_callback,
        stop_flag: Dict[str, bool],
        group_id: int = 0
    ) -> Dict[str, Any]:
        async with self._lock:
            if len(self.active_tasks) >= self.settings.max_concurrent_massdm:
                raise RateLimitError("Maximum concurrent MassDM reached")
            
            if user_id in self.active_tasks:
                raise RateLimitError("User already has active MassDM")
        
        user_settings = await self._get_user_settings(user_id)
        
        if user_settings.get("auto_stop_on_high_risk", True):
            init_status = await self.message_sender.initialize_session(client)
            if init_status == "restricted":
                raise SpamBotRestrictedError("SpamBot restriction detected during initialization")
        
        tracker = ProgressTracker(len(target_users), self.settings, group_id)
        
        stop_key = f"{user_id}_{int(time.time())}"
        async with self._lock:
            self.active_tasks[user_id] = {
                "tracker": tracker,
                "stop_flag": stop_flag,
                "stop_key": stop_key,
                "start_time": time.time()
            }
        
        try:
            sem = self._get_account_semaphore(user_id)

            async def _send_one(user: Dict[str, Any]):
                target_id = user.get("user_id", 0)
                async with sem:
                    try:
                        return await self.message_sender.send_message(client, target_id, message)
                    except Exception as e:
                        logger.error(f"[MassDM] Unexpected send error: {e}")
                        return False, ErrorClassifier.classify(e), None

            processed = 0
            total_users = len(target_users)
            i = 0
            while i < total_users:
                if stop_flag[0]:
                    break

                chunk = target_users[i:i + MASSDM_SEND_CHUNK]
                results = await asyncio.gather(
                    *(_send_one(user) for user in chunk),
                    return_exceptions=True,
                )
                i += len(chunk)

                for user, res in zip(chunk, results):
                    processed += 1
                    if stop_flag[0]:
                        break

                    if isinstance(res, Exception):
                        success, error, sent_msg_id = False, ErrorClassifier.classify(res), None
                    else:
                        success, error, sent_msg_id = res

                    target_id = user.get("user_id", 0)
                    display_name = user.get("username", user.get("first_name", str(target_id)))

                    if success:
                        tracker.add_success()
                        if sent_msg_id:
                            tracker.history[target_id] = sent_msg_id
                    else:
                        tracker.add_failure(display_name, error)

                        if tracker.should_stop_on_consecutive_failures():
                            if user_settings.get("auto_stop_on_high_risk", True):
                                spambot_status = await self.message_sender.check_spambot_failure(client)
                                tracker.update_spambot_status(spambot_status)

                                if tracker.should_stop_on_spambot_restriction():
                                    tracker.auto_stop_reason = "🚫 SpamBot restriction confirmed"
                                    break

                    if tracker.should_check_spambot_milestone() and user_settings.get("auto_stop_on_high_risk", True):
                        spambot_status = await self.message_sender.check_spambot_milestone(client)
                        tracker.update_spambot_status(spambot_status)

                        if spambot_status == "restricted":
                            tracker.auto_stop_reason = "🚫 SpamBot restriction detected at milestone"
                            break

                    if processed % 5 == 0:
                        await status_callback(tracker.get_stats())

                    if tracker.auto_stop_reason:
                        break

                if tracker.auto_stop_reason or stop_flag[0]:
                    break

            await status_callback(tracker.get_stats())

            try:
                from database import record_massdm_activity
                await record_massdm_activity(user_id, tracker.success)
            except Exception as e:
                logger.warning(f"MassDM activity tracking xatosi: {e}")

            await self._save_progress(user_id, tracker.get_stats())

            return tracker.get_stats()

        except SpamBotRestrictedError as e:
            tracker.auto_stop_reason = str(e)
            await status_callback(tracker.get_stats())
            await self._save_auto_stopped_task(stop_key, user_id, tracker.get_stats(), str(e))
            return tracker.get_stats()
            
        finally:
            if user_id in self.active_tasks:
                task = self.active_tasks[user_id]
                if "tracker" in task:
                    tracker = task["tracker"]
                    if tracker.errors:
                        async with self._lock:
                            self._purge_completed_locked()
                            self.completed_tasks[user_id] = {
                                "errors": tracker.errors.copy(),
                                "timestamp": time.time()
                            }
            
            async with self._lock:
                self.active_tasks.pop(user_id, None)
    
    async def stop_massdm(self, user_id: int) -> bool:
        async with self._lock:
            if user_id in self.active_tasks:
                task_info = self.active_tasks[user_id]
                task_info["stop_flag"][0] = True
                return True
            return False
    
    async def _get_user_settings(self, user_id: int) -> Dict[str, Any]:
        async with self._lock:
            try:
                from database_adapter import MassDMDatabaseAdapter
                db_settings = await MassDMDatabaseAdapter.get_setting(user_id)
                self.massdm_settings[user_id] = db_settings
                return db_settings
            except Exception:
                return self.massdm_settings.get(user_id, {
                    "auto_stop_on_high_risk": True,
                    "resume_after": 0
                })
    
    async def set_user_settings(self, user_id: int, settings: Dict[str, Any]):
        async with self._lock:
            self.massdm_settings[user_id] = settings
            try:
                from database_adapter import MassDMDatabaseAdapter
                auto_stop = settings.get("auto_stop_on_high_risk", True)
                await MassDMDatabaseAdapter.save_setting(user_id, auto_stop)
            except Exception as e:
                logger.warning("Error saving settings to database: %s", e)
    
    async def _save_progress(self, user_id: int, stats: Dict[str, Any]):
        try:
            from database_adapter import MassDMDatabaseAdapter
            await MassDMDatabaseAdapter.save_progress(user_id, stats)
        except Exception as e:
            logger.warning("Error saving progress: %s", e)
    
    async def _save_auto_stopped_task(self, stop_key: str, user_id: int, stats: Dict[str, Any], reason: str):
        try:
            from database_adapter import MassDMDatabaseAdapter
            await MassDMDatabaseAdapter.save_auto_stopped_task(stop_key, user_id, stats, reason)
        except Exception as e:
            logger.warning("Error saving auto-stopped task: %s", e)
    
    async def get_active_tasks(self) -> Dict[int, Dict[str, Any]]:
        async with self._lock:
            return self.active_tasks.copy()
    
    async def get_user_task(self, user_id: int) -> Optional[Dict[str, Any]]:
        async with self._lock:
            return self.active_tasks.get(user_id)
    
    async def get_completed_task_errors(self, user_id: int) -> Optional[List[Tuple[str, str]]]:
        async with self._lock:
            completed = self.completed_tasks.get(user_id)
            if completed:
                return completed.get("errors")
        return None
    
    async def get_auto_stopped_tasks(self, user_id: int) -> List[Dict[str, Any]]:
        try:
            from database import get_all_auto_stopped_tasks_for_user
            return await get_all_auto_stopped_tasks_for_user(user_id)
        except Exception as e:
            logger.warning("Error getting auto-stopped tasks: %s", e)
            return []

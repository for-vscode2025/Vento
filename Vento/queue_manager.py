import asyncio
import time
import psutil
from typing import Dict, List, Optional, Callable, Any
from dataclasses import dataclass, field
from datetime import datetime
import logging

logger = logging.getLogger(__name__)

import asyncio
from typing import Dict, Any

active_user_tasks: Dict[int, Dict[str, Any]] = {}
active_tasks_lock = asyncio.Lock()

_massdm_service = None
_utag_service = None
_login_service = None

def set_massdm_service(service):
    global _massdm_service
    _massdm_service = service

def set_utag_service(service):
    global _utag_service
    _utag_service = service

def set_login_service(service):
    global _login_service
    _login_service = service

async def sync_active_tasks_from_services():
    global active_user_tasks
    
    try:
        if _massdm_service:
            massdm_tasks = await _massdm_service.get_active_tasks()
            for user_id, task_info in massdm_tasks.items():
                if "tracker" in task_info:
                    tracker = task_info["tracker"]
                    async with active_tasks_lock:
                        if user_id not in active_user_tasks:
                            active_user_tasks[user_id] = {
                                "task_type": "massdm",
                                "target": "Unknown",
                                "progress": tracker.get_progress(),
                                "stop_flag": task_info.get("stop_flag", [False]),
                                "task_object": None,
                                "start_time": task_info.get("start_time", time.time()),
                                "status": "running"
                            }
        
        if _utag_service:
            utag_tasks = await _utag_service.timer_manager.get_due_timers()
            for timer in utag_tasks:
                user_id = timer.user_id
                async with active_tasks_lock:
                    if user_id not in active_user_tasks:
                        active_user_tasks[user_id] = {
                            "task_type": "utag",
                            "target": f"Chat {timer.chat_id}",
                            "progress": 0,
                            "stop_flag": [False],
                            "task_object": None,
                            "start_time": timer.created_at,
                            "status": "running"
                        }
        
        logger.info(f"Synced {len(active_user_tasks)} active tasks from modular systems")
    except Exception as e:
        logger.error(f"Error syncing active tasks: {e}")

async def register_active_task(user_id: int, task_type: str, target: str, stop_flag: dict, task_object: asyncio.Task):
    async with active_tasks_lock:
        active_user_tasks[user_id] = {
            "task_type": task_type,
            "target": target,
            "progress": 0,
            "stop_flag": stop_flag,
            "task_object": task_object,
            "start_time": time.time(),
            "status": "running"
        }

async def update_task_progress(user_id: int, progress: int):
    async with active_tasks_lock:
        if user_id in active_user_tasks:
            active_user_tasks[user_id]["progress"] = progress

async def unregister_active_task(user_id: int):
    async with active_tasks_lock:
        active_user_tasks.pop(user_id, None)

async def get_all_active_tasks() -> Dict[int, Dict[str, Any]]:
    async with active_tasks_lock:
        return active_user_tasks.copy()

async def terminate_user_task(user_id: int, ban_user: bool = False) -> bool:
    async with active_tasks_lock:
        if user_id not in active_user_tasks:
            return False
        
        task_info = active_user_tasks[user_id]
        
        if task_info.get("stop_flag"):
            task_info["stop_flag"][0] = True
        
        task_obj = task_info.get("task_object")
        if task_obj and not task_obj.done():
            task_obj.cancel()
        
        if ban_user:
            try:
                from database import add_violation
                await add_violation(user_id, reason="Admin tomonidan task bekor qilindi")
            except Exception as e:
                logger.error(f"Ban xatosi: {e}")
        
        active_user_tasks.pop(user_id, None)
        return True

LOAD_THRESHOLDS = {
    "cpu_low": 50,
    "cpu_high": 80,
    "memory_low": 70,
    "memory_high": 90,
    "processes_low": 10,
    "processes_high": 25,
}

@dataclass
class QueueItem:
    user_id: int
    operation_type: str
    data: Dict[str, Any]
    callback: Callable
    timestamp: float = field(default_factory=time.time)
    priority: int = 0
    status_msg: Optional[Any] = None
    
    def __lt__(self, other):
        if self.priority != other.priority:
            return self.priority > other.priority
        return self.timestamp < other.timestamp

def _load_eco_mode() -> str:
    """Synchronously resolve the eco mode for non-async contexts.

    ``eco_mode.get_mode()`` is a coroutine, but ``__init__`` constructors cannot
    be ``async def``. When no event loop is running (e.g. module import time) we
    run the coroutine on a throwaway loop so the real mode is honored; when a
    loop is already running we must not block, so we fall back to ``"default"``.
    Async call sites should ``await get_mode()`` instead.
    """
    try:
        from eco_mode import get_mode

        try:
            asyncio.get_running_loop()
            return "default"
        except RuntimeError:
            return asyncio.run(get_mode())
    except Exception:
        return "default"


class LoadMonitor:
    def __init__(self):
        self.cpu_usage = 0.0
        self.memory_usage = 0.0
        self.active_processes = 0
        self.last_update = 0
        try:
            from eco_mode import get_limits_by_mode
            _mode = _load_eco_mode()
            self.update_interval = float(get_limits_by_mode(_mode).get("load_update_interval", 15.0))
        except Exception:
            self.update_interval = 15
    
    def update(self):
        now = time.time()
        if now - self.last_update < self.update_interval:
            return
        
        try:
            self.cpu_usage = psutil.cpu_percent(interval=None)
            self.memory_usage = psutil.virtual_memory().percent
            try:
                self.active_processes = len(psutil.Process().children(recursive=True))
            except Exception:
                self.active_processes = 0
            self.last_update = now
        except Exception as e:
            logger.error(f"Load monitor xatosi: {e}")
    
    def get_load_level(self) -> str:
        self.update()
        
        high_load_count = 0
        medium_load_count = 0
        
        if self.cpu_usage > LOAD_THRESHOLDS["cpu_high"]:
            high_load_count += 1
        elif self.cpu_usage > LOAD_THRESHOLDS["cpu_low"]:
            medium_load_count += 1
        
        if self.memory_usage > LOAD_THRESHOLDS["memory_high"]:
            high_load_count += 1
        elif self.memory_usage > LOAD_THRESHOLDS["memory_low"]:
            medium_load_count += 1
        
        if self.active_processes > LOAD_THRESHOLDS["processes_high"]:
            high_load_count += 1
        elif self.active_processes > LOAD_THRESHOLDS["processes_low"]:
            medium_load_count += 1
        
        if high_load_count >= 2:
            return "high"
        elif medium_load_count >= 2 or high_load_count >= 1:
            return "medium"
        else:
            return "low"
    
    def should_queue(self, operation_size: str = "medium") -> bool:
        load_level = self.get_load_level()
        
        if load_level == "high":
            return True
        elif load_level == "medium":
            return operation_size in ("medium", "large")
        else:
            return False
    
    def get_status(self) -> Dict[str, Any]:
        self.update()
        return {
            "cpu": self.cpu_usage,
            "memory": self.memory_usage,
            "processes": self.active_processes,
            "level": self.get_load_level()
        }

class QueueManager:
    def __init__(self):
        self.queue: List[QueueItem] = []
        self.processing: List[QueueItem] = []
        self.completed: List[Dict] = []
        self.load_monitor = LoadMonitor()
        try:
            from eco_mode import get_limits_by_mode
            _mode = _load_eco_mode()
            self.max_concurrent = int(get_limits_by_mode(_mode).get("queue_max_concurrent", 1))
        except Exception:
            self.max_concurrent = 1
        self.processor_task = None
        self._lock = asyncio.Lock()
    
    async def start(self):
        if self.processor_task is None:
            self.processor_task = asyncio.create_task(self._process_queue())
            logger.info("Queue processor boshlandi")
    
    async def stop(self):
        if self.processor_task:
            self.processor_task.cancel()
            try:
                await self.processor_task
            except asyncio.CancelledError:
                pass
            self.processor_task = None
            logger.info("Queue processor to'xtatildi")
    
    async def add_to_queue(
        self,
        user_id: int,
        operation_type: str,
        data: Dict[str, Any],
        callback: Callable,
        operation_size: str = "medium",
        priority: int = 0,
        status_msg: Optional[Any] = None
    ) -> bool:
        async with self._lock:
            if not self.load_monitor.should_queue(operation_size):
                logger.info(f"User {user_id} operatsiyasi darhol bajariladi (load: {self.load_monitor.get_load_level()})")
                return False
            
            item = QueueItem(
                user_id=user_id,
                operation_type=operation_type,
                data=data,
                callback=callback,
                priority=priority,
                status_msg=status_msg
            )
            
            self.queue.append(item)
            self.queue.sort()
            
            position = len(self.queue)
            logger.info(f"User {user_id} operatsiyasi queue ga qo'shildi. Position: {position}")
            
            if status_msg:
                try:
                    await status_msg.edit_text(
                        f"⏳ **Siz navbatga qo'yildingiz**\n\n"
                        f"📊 Tartib raqamingiz: **{position}** / {position}\n"
                        f"⚙️ Server load: {self.load_monitor.get_load_level()}\n\n"
                        f"⏱️ Taxminiy kutish vaqti: ~{position * 2} daqiqa",
                        reply_markup=status_msg.reply_markup
                    )
                except Exception as e:
                    logger.error(f"Notification xatosi: {e}")
            
            return True
    
    async def _process_queue(self):
        async def run_callback_wrapper(qi: QueueItem):
            try:
                await qi.callback(qi.data)
            except Exception as ex:
                logger.error(f"Queue item callback xatosi: {ex}")
            finally:
                async with self._lock:
                    if qi in self.processing:
                        self.processing.remove(qi)
                    self.completed.append({
                        "user_id": qi.user_id,
                        "operation_type": qi.operation_type,
                        "completed_at": time.time()
                    })
                    
                    if len(self.completed) > 100:
                        self.completed = self.completed[-100:]
                    
                    await self._update_queue_positions()

        while True:
            try:
                await asyncio.sleep(2)
                
                async with self._lock:
                    if not self.queue or len(self.processing) >= self.max_concurrent:
                        continue
                    
                    if self.load_monitor.get_load_level() == "high":
                        continue
                    
                    item = self.queue.pop(0)
                    self.processing.append(item)
                    
                    await self._update_queue_positions()
                
                from task_supervisor import schedule_guarded
                schedule_guarded("Queue Callback", run_callback_wrapper(item))
                
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Queue processor xatosi: {e}")
                await asyncio.sleep(5)
    
    async def _update_queue_positions(self):
        for i, item in enumerate(self.queue):
            if item.status_msg:
                try:
                    total = len(self.queue)
                    position = i + 1
                    await item.status_msg.edit_text(
                        f"⏳ **Siz navbatda**\n\n"
                        f"📊 Tartib raqamingiz: **{position}** / {total}\n"
                        f"⚙️ Server load: {self.load_monitor.get_load_level()}\n\n"
                        f"⏱️ Taxminiy kutish vaqti: ~{position * 2} daqiqa",
                        reply_markup=item.status_msg.reply_markup
                    )
                except Exception as e:
                    logger.error(f"Position update xatosi: {e}")
    
    def get_queue_status(self) -> Dict[str, Any]:
        return {
            "queue_length": len(self.queue),
            "processing_count": len(self.processing),
            "completed_count": len(self.completed),
            "load_status": self.load_monitor.get_status()
        }
    
    def get_user_position(self, user_id: int) -> Optional[int]:
        for i, item in enumerate(self.queue):
            if item.user_id == user_id:
                return i + 1
        return None
    
    async def remove_from_queue(self, user_id: int) -> bool:
        async with self._lock:
            for i, item in enumerate(self.queue):
                if item.user_id == user_id:
                    self.queue.pop(i)
                    await self._update_queue_positions()
                    return True
        return False

queue_manager = QueueManager()

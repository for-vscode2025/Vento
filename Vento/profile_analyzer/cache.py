import logging
import time
import hashlib
import json
from typing import Optional, Dict, Any
from pathlib import Path
import asyncio

logger = logging.getLogger(__name__)


class PhotoHashCache:
    
    def __init__(self, cache_dir: str, ttl: int = 604800):
        self.cache_dir = Path(cache_dir)
        self.ttl = ttl
        self.max_memory_entries = 500
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._memory_cache: Dict[str, Dict[str, Any]] = {}
        self._lock = asyncio.Lock()
    
    def _get_cache_path(self, image_hash: str) -> Path:
        return self.cache_dir / f"{image_hash}.json"
    
    def _is_expired(self, entry: Dict[str, Any]) -> bool:
        return time.time() - entry.get("timestamp", 0) > self.ttl
    
    def _evict_oldest_memory_entries(self):
        while len(self._memory_cache) > self.max_memory_entries:
            try:
                oldest_key = next(iter(self._memory_cache))
                del self._memory_cache[oldest_key]
            except Exception:
                break

    async def get(self, image_hash: str, model_version: str = "v1") -> Optional[Dict[str, Any]]:
        async with self._lock:
            if image_hash in self._memory_cache:
                entry = self._memory_cache[image_hash]
                if not self._is_expired(entry) and entry.get("model_version") == model_version:
                    return entry["data"]
                else:
                    del self._memory_cache[image_hash]
            
            cache_path = self._get_cache_path(image_hash)
            if cache_path.exists():
                try:
                    with open(cache_path, 'r', encoding='utf-8') as f:
                        entry = json.load(f)
                    
                    if not self._is_expired(entry) and entry.get("model_version") == model_version:
                        self._evict_oldest_memory_entries()
                        self._memory_cache[image_hash] = entry
                        return entry["data"]
                    else:
                        cache_path.unlink()
                except Exception as e:
                    logger.warning(f"Failed to read photo cache file: {e}")
            
            return None
    
    async def set(self, image_hash: str, data: Dict[str, Any], model_version: str = "v1"):
        async with self._lock:
            entry = {
                "data": data,
                "timestamp": time.time(),
                "model_version": model_version
            }
            
            self._evict_oldest_memory_entries()
            self._memory_cache[image_hash] = entry
            
            cache_path = self._get_cache_path(image_hash)
            try:
                with open(cache_path, 'w', encoding='utf-8') as f:
                    json.dump(entry, f)
            except Exception as e:
                logger.warning(f"Failed to write photo cache file: {e}")
    
    async def clear(self):
        async with self._lock:
            self._memory_cache.clear()
            for cache_file in self.cache_dir.glob("*.json"):
                try:
                    cache_file.unlink()
                except Exception as e:
                    logger.warning(f"Failed to delete cache file {cache_file}: {e}")


class ProfileResultCache:
    
    def __init__(self, cache_dir: str, ttl: int = 86400):
        self.cache_dir = Path(cache_dir)
        self.ttl = ttl
        self.max_memory_entries = 500
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._memory_cache: Dict[str, Dict[str, Any]] = {}
        self._lock = asyncio.Lock()
    
    def _compute_profile_hash(self, user_id: int, name: str, username: str, bio: str, photo_hash: str) -> str:
        profile_data = f"{user_id}|{name}|{username}|{bio}|{photo_hash}"
        return hashlib.sha256(profile_data.encode()).hexdigest()
    
    def _get_cache_path(self, profile_hash: str) -> Path:
        return self.cache_dir / f"{profile_hash}.json"
    
    def _is_expired(self, entry: Dict[str, Any]) -> bool:
        return time.time() - entry.get("timestamp", 0) > self.ttl

    def _evict_oldest_memory_entries(self):
        while len(self._memory_cache) > self.max_memory_entries:
            try:
                oldest_key = next(iter(self._memory_cache))
                del self._memory_cache[oldest_key]
            except Exception:
                break
    
    async def get(self, user_id: int, name: str, username: str, bio: str, photo_hash: str, analyzer_version: str = "v1") -> Optional[Dict[str, Any]]:
        profile_hash = self._compute_profile_hash(user_id, name, username, bio, photo_hash)
        
        async with self._lock:
            if profile_hash in self._memory_cache:
                entry = self._memory_cache[profile_hash]
                if not self._is_expired(entry) and entry.get("analyzer_version") == analyzer_version:
                    return entry["data"]
                else:
                    del self._memory_cache[profile_hash]
            
            cache_path = self._get_cache_path(profile_hash)
            if cache_path.exists():
                try:
                    with open(cache_path, 'r', encoding='utf-8') as f:
                        entry = json.load(f)
                    
                    if not self._is_expired(entry) and entry.get("analyzer_version") == analyzer_version:
                        self._evict_oldest_memory_entries()
                        self._memory_cache[profile_hash] = entry
                        return entry["data"]
                    else:
                        cache_path.unlink()
                except Exception as e:
                    logger.warning(f"Failed to read profile cache file: {e}")
            
            return None
    
    async def set(self, user_id: int, name: str, username: str, bio: str, photo_hash: str, data: Dict[str, Any], analyzer_version: str = "v1"):
        profile_hash = self._compute_profile_hash(user_id, name, username, bio, photo_hash)
        
        async with self._lock:
            entry = {
                "data": data,
                "timestamp": time.time(),
                "analyzer_version": analyzer_version
            }
            
            self._evict_oldest_memory_entries()
            self._memory_cache[profile_hash] = entry
            
            cache_path = self._get_cache_path(profile_hash)
            try:
                with open(cache_path, 'w', encoding='utf-8') as f:
                    json.dump(entry, f)
            except Exception as e:
                logger.warning(f"Failed to write profile cache file: {e}")
    
    async def clear(self):
        async with self._lock:
            self._memory_cache.clear()
            for cache_file in self.cache_dir.glob("*.json"):
                try:
                    cache_file.unlink()
                except Exception as e:
                    logger.warning(f"Failed to delete cache file {cache_file}: {e}")

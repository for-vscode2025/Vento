import os
import asyncio
import logging
from typing import Optional, Tuple, Dict, Any
from pyrogram import Client, StopPropagation
from pyrogram.errors import (
    PhoneCodeInvalid, PhoneCodeExpired,
    SessionPasswordNeeded, PhoneNumberInvalid,
    AuthKeyUnregistered, AuthKeyDuplicated, 
    SessionExpired, SessionRevoked,
    PhoneCodeHashEmpty, PhoneCodeEmpty,
    FloodWait, PhoneNumberBanned, PhoneNumberUnoccupied,
    ApiIdInvalid
)

from login_system.login_states import LoginState, LoginSession, LoginStateManager

logger = logging.getLogger(__name__)


class LoginError(Exception):
    pass


class SessionError(LoginError):
    pass


class ValidationError(LoginError):
    pass


class AuthenticationError(LoginError):
    pass


class SessionManager:
    
    def __init__(self, sessions_dir: str):
        self.sessions_dir = sessions_dir
        self.pending_dir = os.path.join(sessions_dir, "pending")
        self._api_map_path = os.path.join(sessions_dir, "session_api_map.json")
        self._add_slot_targets: dict = {}
        os.makedirs(self.pending_dir, exist_ok=True)
        os.makedirs(self.sessions_dir, exist_ok=True)

    def set_add_slot(self, user_id: int, slot: int):
        self._add_slot_targets[user_id] = int(slot)

    def get_add_slot(self, user_id: int) -> int:
        return self._add_slot_targets.get(user_id, 0)

    def clear_add_slot(self, user_id: int):
        self._add_slot_targets.pop(user_id, None)

    def record_session_api(self, user_id: int, api_id: int, api_hash: str, slot: int = 0):
        try:
            import json
            mapping = {}
            if os.path.exists(self._api_map_path):
                try:
                    with open(self._api_map_path, "r", encoding="utf-8") as f:
                        mapping = json.load(f)
                except Exception:
                    mapping = {}
            entry = {"api_id": int(api_id), "api_hash": api_hash}
            mapping[str(user_id)] = entry
            try:
                mapping[f"{int(user_id)}:{int(slot)}"] = entry
            except (TypeError, ValueError):
                pass
            tmp = self._api_map_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(mapping, f)
            os.replace(tmp, self._api_map_path)
        except Exception as e:
            logger.warning("Failed to record session api pair for %s: %s", user_id, e)
    
    def get_pending_session_path(self, user_id: int) -> str:
        return os.path.join(self.pending_dir, f"user_{user_id}")
    
    def get_final_session_path(self, user_id: int) -> str:
        slot = self._add_slot_targets.get(user_id, 0)
        if slot:
            return os.path.join(self.sessions_dir, f"user_{user_id}_acc_{int(slot)}")
        return os.path.join(self.sessions_dir, f"user_{user_id}")
    
    def cleanup_pending(self, user_id: int):
        for ext in (".session", ".session-journal"):
            path = os.path.join(self.pending_dir, f"user_{user_id}{ext}")
            try:
                if os.path.exists(path):
                    os.remove(path)
            except Exception:
                                pass
    
    def session_exists(self, user_id: int) -> bool:
        session_path = self.get_final_session_path(user_id) + ".session"
        return os.path.exists(session_path)


class PhoneValidator:
    
    BANNED_PREFIXES = ("+881", "+882", "+883", "+870", "+850", "+963")

    @staticmethod
    def normalize_phone(phone: str) -> str:
        raw = str(phone or "").strip()
        has_plus = raw.startswith("+") or raw.startswith("00")
        digits_only = "".join(c for c in raw if c.isdigit())
        if raw.startswith("00"):
            digits_only = digits_only[2:]

        if not has_plus:
            if len(digits_only) == 9 and digits_only.startswith("9"):
                digits_only = "998" + digits_only
                has_plus = True
            elif len(digits_only) == 12 and digits_only.startswith("998"):
                has_plus = True

        return f"+{digits_only}" if has_plus else digits_only

    @staticmethod
    def validate(phone: str) -> Tuple[bool, str]:
        phone = str(phone or "").strip()
        
        try:
            phone = PhoneValidator.normalize_phone(phone)
        except Exception:
            return False, "Telefon raqamini qayta ishlashda xatolik"
        
        if not phone.startswith("+"):
            return False, (
                "❌ **Davlat kodi kiritilmadi!**\n\n"
                "Xalqaro raqamlarni davlat kodi (+) bilan kiriting (Masalan: `+79001234567`, `+14155552671`, `+905001234567`).\n"
                "O'zbekiston raqamlari uchun 9 ta raqam (masalan `901234567`) yoki `+998...` kiriting."
            )
        
        if not phone[1:].isdigit():
            return False, "Telefon raqami faqat raqamlardan iborat bo'lishi kerak"

        for prefix in PhoneValidator.BANNED_PREFIXES:
            if phone.startswith(prefix):
                return False, f"🚫 `{prefix}` prefiksli raqamlar Telegram serverlarida taqiqlangan. Iltimos, mobil raqamingizni kiriting."
        
        digit_count = len(phone[1:])
        if digit_count < 10 or digit_count > 15:
            return False, f"❌ Telefon raqami uzunligi noto'g'ri (hozir {digit_count} ta raqam, 10-15 ta bo'lishi kerak)"
        
        try:
            import phonenumbers
            parsed = phonenumbers.parse(phone, None)
            if not phonenumbers.is_possible_number(parsed):
                return False, "Telefon raqami formati xalqaro standartga mos kelmaydi"
        except ImportError:
            pass
        except Exception:
            pass
        
        return True, ""


class ApiCredential:
    __slots__ = ("api_id", "api_hash", "label", "send_times", "last_used")

    def __init__(self, api_id: int, api_hash: str, label: str):
        self.api_id = api_id
        self.api_hash = api_hash
        self.label = label
        self.send_times = []
        self.last_used = -1

    def hourly_count(self) -> int:
        import time
        now = time.time()
        self.send_times = [t for t in self.send_times if now - t < 3600]
        return len(self.send_times)

    def record_send(self):
        import time
        self.send_times.append(time.time())
        count = self.hourly_count()
        if count in (10, 20) or (count > 20 and count % 10 == 0):
            logger.warning(
                "[CODE_THROTTLE_WATCH] api_id=%s (%s): %s ta sendCode oxirgi 1 soatda. "
                "Agar foydalanuvchilar 'kod kelmadi' desa, Telegram bu api_id uchun kod "
                "yetkazishni yashirin cheklayotgan bo'lishi mumkin.",
                self.api_id, self.label, count,
            )


class ApiCredentialPool:

    MAX_EXTRA = 10

    def __init__(self, primary_api_id: int, primary_api_hash: str):
        import os
        import itertools
        self._clock = itertools.count()
        self._credentials = []
        if primary_api_id and primary_api_hash:
            self._add(int(primary_api_id), primary_api_hash, "primary")
        for i in range(2, self.MAX_EXTRA + 1):
            aid = (os.getenv(f"API_ID_{i}") or "").strip()
            ahash = (os.getenv(f"API_HASH_{i}") or "").strip()
            if aid.isdigit() and ahash:
                self._add(int(aid), ahash, f"extra_{i}")
        if not self._credentials:
            logger.error("ApiCredentialPool: no valid api_id/api_hash available!")
        else:
            logger.info(
                "ApiCredentialPool: %s ta API kredensiali yuklandi (%s)",
                len(self._credentials),
                ", ".join(c.label for c in self._credentials),
            )

    def _add(self, api_id: int, api_hash: str, label: str):
        if any(c.api_id == api_id for c in self._credentials):
            return
        self._credentials.append(ApiCredential(api_id, api_hash, label))

    def pick(self) -> ApiCredential:
        if not self._credentials:
            raise LoginError("Hech qanday API kredensiali topilmadi (API_ID/API_HASH)")
        credential = min(
            self._credentials,
            key=lambda c: (c.hourly_count(), c.last_used),
        )
        credential.last_used = next(self._clock)
        return credential

    def get(self, index: int) -> ApiCredential:
        if not self._credentials:
            raise LoginError("Hech qanday API kredensiali topilmadi (API_ID/API_HASH)")
        if not 1 <= index <= len(self._credentials):
            raise LoginError(f"API juftlik indeksi 1..{len(self._credentials)} oralig'ida bo'lishi kerak")
        return self._credentials[index - 1]

    def candidates(self) -> list:
        return sorted(
            self._credentials,
            key=lambda c: (c.hourly_count(), c.last_used),
        )

    def mark_tried(self, credential: ApiCredential):
        try:
            credential.last_used = next(self._clock)
        except Exception:
            pass

    def __len__(self) -> int:
        return len(self._credentials)

    def stats(self) -> list:
        return [
            {
                "label": c.label,
                "api_id": c.api_id,
                "hourly_sends": c.hourly_count(),
            }
            for c in self._credentials
        ]


def _enable_official_lang_pack():
    try:
        import pyrogram.session.session as _sess
        from pyrogram.raw.functions import InvokeWithLayer, InitConnection as _InitConn

        if getattr(_sess.Session, "_vento_lang_pack_patched", False):
            return

        _orig_send = _sess.Session.send

        async def _send_with_lang_pack(self, data, *args, **kwargs):
            try:
                # Skip patch for bot clients and bot authorization to avoid FloodWait
                client = getattr(self, "client", None)
                
                # Check if this is a bot client
                if client and getattr(client, "bot_token", None):
                    return await _orig_send(self, data, *args, **kwargs)
                
                # Check if this is bot authorization (ImportBotAuthorization)
                if hasattr(data, "query") and hasattr(data.query, "__class__"):
                    class_name = data.query.__class__.__name__
                    if "ImportBotAuthorization" in class_name:
                        return await _orig_send(self, data, *args, **kwargs)
                
                if isinstance(data, InvokeWithLayer) and isinstance(data.query, _InitConn):
                    own = getattr(client, "lang_pack", "")
                    if own and not data.query.lang_pack:
                        data.query.lang_pack = own
            except Exception:
                pass
            return await _orig_send(self, data, *args, **kwargs)

        _sess.Session.send = _send_with_lang_pack
        _sess.Session._vento_lang_pack_patched = True
        logger.info("lang_pack patch enabled: official-app InitConnection signature active")
    except Exception as patch_error:
        logger.warning("lang_pack patch skipped (non-critical): %s", patch_error)


class AuthManager:
    
    def __init__(self, api_id: int, api_hash: str, session_manager: SessionManager):
        self.api_id = api_id
        self.api_hash = api_hash
        self.session_manager = session_manager
        self._user_api_pairs = {}
        self.credential_pool = ApiCredentialPool(api_id, api_hash)
        _enable_official_lang_pack()

    def _record_send_code_success(self, credential: ApiCredential):
        try:
            credential.record_send()
        except Exception:
            pass
    
    @staticmethod
    def _delivery_label(value) -> str:
        from enum import Enum
        if value is None:
            return "Telegram tomonidan tanlangan usul"

        name = ""
        if isinstance(value, Enum):
            name = (getattr(value, "name", "") or "").lower()
            name = name.replace("_", "")
        else:
            name = getattr(getattr(value, "__class__", None), "__name__", "") or type(value).__name__
            name = name.lower()

        labels = {
            "sentcodetypeapp": "Telegram ilovasi",
            "sentcodetypesms": "SMS",
            "sentcodetypecall": "telefon qo'ng'irog'i",
            "sentcodetypeflashcall": "flash qo'ng'iroq",
            "sentcodetypemissedcall": "missed call",
            "sentcodetypefragmentsms": "Fragment SMS",
            "sentcodetypesmsword": "SMS (so'z)",
            "sentcodetypesmsphrase": "SMS (ibora)",
            "sentcodetypesetupemailrequired": "email sozlamasi talab qilinadi",
            "sentcodetypeemailcode": "email",
            "sentcodetypefirebasesms": "SMS (Firebase)",
            "app": "Telegram ilovasi",
            "sms": "SMS",
            "call": "telefon qo'ng'irog'i",
            "flashcall": "flash qo'ng'iroq",
            "missedcall": "missed call",
            "fragmentsms": "Fragment SMS",
            "firebasesms": "SMS (Firebase)",
            "emailcode": "email",
            "setupemailrequired": "email sozlamasi talab qilinadi",
        }
        return labels.get(name, f"noma'lum usul ({name or '?'})")

    @classmethod
    def _sent_code_metadata(cls, sent) -> dict:
        sent_type = getattr(sent, "type", None)
        next_type = getattr(sent, "next_type", None)
        timeout = int(getattr(sent, "timeout", 0) or 0)
        return {
            "delivery_method": cls._delivery_label(sent_type),
            "next_delivery_method": cls._delivery_label(next_type) if next_type is not None else None,
            "server_timeout": timeout,
        }

    @staticmethod
    def _client_fingerprint() -> dict:
        import os
        profile = (os.getenv("LOGIN_DEVICE_PROFILE") or "android").strip().lower()
        if profile == "ios":
            return {
                "device_model": "iPhone 13",
                "app_version": "11.7.2",
                "system_version": "iOS 17.5.1",
                "lang_pack": "ios",
            }
        if profile == "windows":
            return {
                "device_model": "Desktop",
                "app_version": "6.5.0",
                "system_version": "Windows 11 Pro 24H2",
                "lang_pack": "desktop",
            }
        if profile == "ventologin":
            return {
                "device_model": "Vento Client",
                "app_version": "Vento Userbot v3.0",
                "system_version": "Windows 11 Pro 24H2",
                "lang_pack": "",
            }
        return {
            "device_model": "Samsung SM-A136B",
            "app_version": "11.8.4",
            "system_version": "Android 14",
            "lang_pack": "",
        }

    _NON_RETRYABLE_SEND_ERRORS = (
        "PHONE_NUMBER_FLOOD",
        "PHONE_PASSWORD_FLOOD",
        "PHONE_NUMBER_INVALID",
        "PHONE_NUMBER_UNOCCUPIED",
        "PHONE_NUMBER_BANNED",
        "PHONE_CODE_INVALID",
        "API_ID_PUBLISHED_FLOOD",
    )

    async def _invoke_send_code(self, client, phone: str, force_sms: bool):
        from pyrogram.raw.functions.auth import SendCode
        from pyrogram.raw.types import CodeSettings

        if force_sms:
            logger.info(
                "force_sms requested — standart CodeSettings ishlatilyapti, "
                "yetkazish usulini Telegram tanlaydi"
            )
        logger.info(
            "send_code used standart CodeSettings (test-bot bilan bir xil imzo)"
        )

        return await asyncio.wait_for(
            client.invoke(
                SendCode(
                    phone_number=phone,
                    api_id=client.api_id,
                    api_hash=client.api_hash,
                    settings=CodeSettings(),
                )
            ),
            timeout=10.0,
        )

    async def send_code(self, user_id: int, phone: str, force_sms: bool = False, pair_index: int = None) -> Tuple[Client, str, dict]:
        session_name = self.session_manager.get_pending_session_path(user_id)
        
        try:
            from pyrogram import Client as PyroClient
            if pair_index is not None:
                candidates = [self.credential_pool.get(int(pair_index))]
            else:
                candidates = self.credential_pool.candidates()
            fp = self._client_fingerprint()
            
            last_error = None
            total = len(candidates)
            for attempt, credential in enumerate(candidates, start=1):
                client = None
                code_sent = False
                try:
                    self.credential_pool.mark_tried(credential)
                    client = PyroClient(
                        session_name,
                        api_id=credential.api_id,
                        api_hash=credential.api_hash,
                        phone_number=phone,
                        device_model=fp.get("device_model", "Vento Client"),
                        app_version=fp.get("app_version", "Vento Userbot v3.0"),
                        system_version=fp.get("system_version", "Windows 11 Pro 24H2"),
                        lang_pack=fp.get("lang_pack", ""),
                        lang_code="en",
                        system_lang_code="en",
                    )
                    await asyncio.wait_for(client.connect(), timeout=10.0)
                    
                    sent = await self._invoke_send_code(client, phone, force_sms)
                    code_sent = True
                    logger.info(
                        "Code sent successfully to %s (api_id=%s, attempt=%s/%s, delivery=%s)",
                        self._mask_phone_number(phone),
                        credential.api_id,
                        attempt,
                        total,
                        self._delivery_label(getattr(sent, "type", None)),
                    )
                    self._record_send_code_success(credential)
                    self._user_api_pairs[user_id] = (credential.api_id, credential.api_hash)
                    sent_meta = self._sent_code_metadata(sent)
                    sent_meta["api_id"] = credential.api_id
                    sent_meta["force_sms"] = force_sms
                    return client, sent.phone_code_hash, sent_meta
                
                except (PhoneNumberInvalid, PhoneNumberBanned, ApiIdInvalid) as e:
                    last_error = e
                    break
                except FloodWait as e:
                    last_error = e
                    logger.warning(
                        "[SEND_CODE_FAILOVER] api_id=%s FloodWait %ss (urinish %s/%s) — keyingi juftlik sinab ko'riladi",
                        credential.api_id, getattr(e, "value", 60), attempt, total,
                    )
                except Exception as e:
                    last_error = e
                    msg_upper = str(e).upper()
                    if any(marker in msg_upper for marker in self._NON_RETRYABLE_SEND_ERRORS):
                        logger.error(
                            "[SEND_CODE_FAILOVER] api_id=%s qayta urinish ma'nosiz xato: %s",
                            credential.api_id, e,
                        )
                        break
                    logger.warning(
                        "[SEND_CODE_FAILOVER] api_id=%s xato: %s (urinish %s/%s) — keyingi juftlik sinab ko'riladi",
                        credential.api_id, e, attempt, total,
                    )
                finally:
                    if client is not None and not code_sent:
                        try:
                            if client.is_connected:
                                await client.disconnect()
                        except Exception:
                            pass
                    if not code_sent and attempt < total:
                        try:
                            self.session_manager.cleanup_pending(user_id)
                        except Exception:
                            pass
                        await asyncio.sleep(1.0)
            
            if last_error is None:
                raise LoginError("Kod yuborishda xatolik: API kredensiallari topilmadi")
            raise last_error
            
        except PhoneNumberInvalid as e:
            from login_system.login_config import default_settings
            error_msg = default_settings.messages.get("phone_number_invalid", "Telefon raqam noto'g'ri yoki ro'yxatdan o'tmagan")
            raise ValidationError(error_msg)
        except PhoneNumberBanned as e:
            from login_system.login_config import default_settings
            error_msg = default_settings.messages.get("phone_number_banned", "Bu telefon raqami Telegram tomonidan bloklangan")
            raise ValidationError(error_msg)
        except FloodWait as e:
            from login_system.login_config import default_settings
            wait_time = getattr(e, 'value', 60)
            error_msg = default_settings.messages.get("flood_wait", f"Telegram cheklovi: {wait_time} soniya kutish kerak").format(wait_time=wait_time)
            raise ValidationError(error_msg)
        except ApiIdInvalid as e:
            from login_system.login_config import default_settings
            error_msg = default_settings.messages.get("api_id_invalid", "API_ID noto'g'ri. Iltimos, admin bilan bog'laning.")
            raise ValidationError(error_msg)
        except Exception as e:
            err_msg = str(e)
            err_upper = err_msg.upper()
            from login_system.login_config import default_settings
            if "PHONE_NUMBER_INVALID" in err_upper or "PHONENUMBERINVALID" in err_upper:
                raise ValidationError("❌ Telefon raqami noto'g'ri yoki Telegram'da mavjud emas.")
            elif "PHONE_NUMBER_BANNED" in err_upper or "PHONENUMBERBANNED" in err_upper:
                raise ValidationError("🚫 Bu telefon raqami Telegram tomonidan bloklangan (Banned/VoIP).")
            elif "PHONE_NUMBER_FLOOD" in err_upper or "PHONE_PASSWORD_FLOOD" in err_upper:
                raise ValidationError("⏳ Bu raqamga juda ko'p kiritish so'ralgan. Birozdan so'ng qayta urining.")
            elif "PHONE_NUMBER_UNOCCUPIED" in err_upper:
                raise ValidationError("❌ Bu raqamda Telegram hisob mavjud emas. Avval Telegram rasmiy ilovasida ro'yxatdan o'ting.")
            elif "PHONE_CODE_EMPTY" in err_upper or "PHONECODEEMPTY" in err_upper:
                raise ValidationError("Kod bo'sh. Iltimos, qaytadan urinib ko'ring.")
            elif "SMS_BLOCKED" in err_upper:
                error_msg = default_settings.messages.get("sms_blocked", "SMS yuborish bloklangan.")
                raise ValidationError(error_msg)
            else:
                raise ValidationError(f"❌ Kod yuborishda xatolik: {err_msg}")
    
    async def resend_code(self, client: Client, phone: str, phone_code_hash: str, force_sms: bool = False) -> Tuple[bool, str, Optional[str], dict, int]:
        try:
            if force_sms:
                from pyrogram.raw.functions.auth import SendCode
                from pyrogram.raw.types import CodeSettings

                sent = await asyncio.wait_for(
                    client.invoke(
                        SendCode(
                            phone_number=phone,
                            api_id=client.api_id,
                            api_hash=client.api_hash,
                            settings=CodeSettings(
                                allow_flashcall=False,
                                current_number=False,
                                allow_app_hash=True,
                                allow_missed_call=False,
                                allow_firebase=False,
                                unknown_number=False,
                            ),
                        )
                    ),
                    timeout=10.0,
                )
                logger.info("resend_code: fresh auth.SendCode with allow_app_hash=True (mandatory in-app delivery)")
            else:
                sent = await asyncio.wait_for(
                    client.resend_code(phone, phone_code_hash),
                    timeout=10.0,
                )
            meta = self._sent_code_metadata(sent)
            wait = max(0, int(meta.get("server_timeout", 0) or 0))
            if force_sms:
                meta["delivery_method"] = "Telegram ilovasi (qayta so'raldi)"
                meta["force_sms_requested"] = True
            method = meta.get("delivery_method") or "Telegram tanlagan usul"
            logger.info(
                "Code resent to %s via %s; next=%s timeout=%ss",
                self._mask_phone_number(phone), method,
                meta.get("next_delivery_method") or "none", wait
            )
            return True, method, sent.phone_code_hash, meta, wait

        except FloodWait as e:
            wait_time = int(getattr(e, "value", 60) or 60)
            logger.warning("Telegram FloodWait on resend for %s: %ss", self._mask_phone_number(phone), wait_time)
            return False, f"Telegram cheklovi: {wait_time} soniya kuting", None, {"flood_wait": wait_time}, wait_time
        except Exception as e:
            msg = str(e)
            upper = msg.upper()
            if "PHONE_NUMBER_FLOOD" in upper or "PHONE_PASSWORD_FLOOD" in upper:
                return False, "Telegram hozircha yangi kod so'rovlarini chekladi. Keyinroq qayta urinib ko'ring.", None, {"server_flood": True}, 0
            if "SEND_CODE_UNAVAILABLE" in upper:
                return False, "Telegram hozircha boshqa kod yuborish usulini bermayapti.", None, {"send_code_unavailable": True}, 0
            logger.error("Resend code failed for %s: %s", self._mask_phone_number(phone), e)
            return False, "Qayta yuborishda xatolik yuz berdi.", None, {}, 0

    def _mask_phone_number(self, phone: str) -> str:
        if len(phone) < 8:
            return "***"
        return phone[:6] + "***" + phone[-4:] if len(phone) > 10 else phone[:4] + "***" + phone[-2:]
    
    async def verify_code(self, client: Client, phone: str, phone_code_hash: str, code: str) -> bool:
        try:
            await asyncio.wait_for(client.sign_in(phone, phone_code_hash, code), timeout=30.0)
            return False
        except SessionPasswordNeeded:
            return True
        except (PhoneCodeInvalid, PhoneCodeExpired) as e:
            logger.warning(f"Code verification failed for user: invalid/expired code")
            raise AuthenticationError("Kod noto'g'ri yoki muddati o'tgan")
        except FloodWait as e:
            wait_time = getattr(e, 'value', 0)
            logger.info(f"FloodWait during code verification: waiting {wait_time}s")
            raise ValidationError(f"FloodWait: {wait_time}s kutib turing")
        except Exception as e:
            logger.error(f"Unexpected error in verify_code for user: {e}", exc_info=True)
            raise LoginError(f"Kod tekshirishda kutish vaqtining o'tishi: {e}")
    
    async def verify_password(self, client: Client, password: str) -> bool:
        try:
            await asyncio.wait_for(client.check_password(password), timeout=10.0)
            return True
        except Exception as e:
            raise AuthenticationError(f"Parol xato: {e}")
    
    async def complete_login(self, client: Client, user_id: int, phone: str = None) -> bool:
        try:
            if client.is_connected:
                try:
                    await asyncio.wait_for(client.disconnect(), timeout=10.0)
                except Exception:
                    pass
            
            from session_manager import move_session_to_final as _move_session_to_final
            _slot = self.session_manager.get_add_slot(user_id)
            if not _move_session_to_final(user_id, _slot):
                raise SessionError("Sessiya faylini ko'chirishda xatolik")
            try:
                self.session_manager.clear_add_slot(user_id)
            except Exception:
                pass

            api_pair = self._user_api_pairs.pop(user_id, None)
            if api_pair:
                self.session_manager.record_session_api(user_id, api_pair[0], api_pair[1], _slot)
            
            from session_manager import has_slot_session as _has_slot_session
            if not _has_slot_session(user_id, _slot):
                raise SessionError("Sessiya fayli topilmadi")
            
            try:
                from database_adapter import LoginDatabaseAdapter
                from error_handler import log_system_event
                
                session_data = {
                    "expiry_date": 0,
                    "username": None,
                    "first_name": None
                }
                
                if not _slot:
                    await LoginDatabaseAdapter.save_user_session(user_id, phone or "", session_data)
                await log_system_event("login_system", user_id, "login_complete", f"Phone: {phone}")
                
            except Exception as db_error:
                logger.warning("Database save failed (non-critical): %s", db_error)
            
            try:
                logger.info(f"Auto-refreshing session for user {user_id} to get full group access...")
                
                from session_manager import get_user_client_slot, close_user_client_slot, invalidate_user_client
                temp_client = await get_user_client_slot(user_id, _slot)
                
                if temp_client and not temp_client.is_connected:
                    await temp_client.connect()
                
                try:
                    dialog_count = 0
                    async for _dialog in temp_client.get_dialogs(limit=100):
                        dialog_count += 1
                    logger.info(f"User {user_id} uchun {dialog_count} ta dialog yuklandi (full access)")
                except Exception as dialog_error:
                    logger.warning(f"Dialoglarni yuklashda xatolik: {dialog_error}")
                    err_str = str(dialog_error).upper()
                    if "AUTH_KEY_UNREGISTERED" in err_str or "AUTH_KEY_INVALID" in err_str or "401" in err_str:
                        await invalidate_user_client(user_id, _slot)
                
                await close_user_client_slot(user_id, _slot)
                
                logger.info(f"User {user_id} sessiyasi muvaffaqiyatli refresh qilindi")
                
            except Exception as refresh_error:
                logger.warning(f"Auto-refreshda xatolik (non-critical): {refresh_error}")
            
            return True
            
        except Exception as e:
            raise LoginError(f"Login tugatishda xatolik: {e}")


class LoginService:
    
    def __init__(self, api_id: int, api_hash: str, sessions_dir: str):
        self.session_manager = SessionManager(sessions_dir)
        self.phone_validator = PhoneValidator()
        self.auth_manager = AuthManager(api_id, api_hash, self.session_manager)
        self.state_manager = LoginStateManager()
    
    async def start_login(self, user_id: int) -> LoginSession:
        await self.state_manager.cleanup_session(user_id)
        session = await self.state_manager.create_session(user_id)
        
        await self.state_manager.update_state(user_id, LoginState.WAITING_PHONE)
        return session
    
    async def submit_phone(self, user_id: int, phone: str) -> Tuple[bool, str, Optional[Client], Optional[str]]:
        is_valid, error_msg = self.phone_validator.validate(phone)
        if not is_valid:
            try:
                from error_handler import log_system_event
                await log_system_event("login_system", user_id, "phone_validation_failed", error_msg)
            except Exception:
                pass
            await self.state_manager.cleanup_session(user_id)
            self.session_manager.cleanup_pending(user_id)
            return False, error_msg, None, None
        
        try:
            import os
            force_sms = False
            if (os.getenv("LOGIN_FORCE_SMS") or "").strip().lower() in ("1", "true", "yes", "on"):
                logger.warning(
                    "LOGIN_FORCE_SMS is set but SMS delivery is DISABLED — "
                    "ignoring it, in-app delivery is mandatory"
                )
            client, phone_code_hash, code_meta = await self.auth_manager.send_code(
                user_id, phone, force_sms=force_sms
            )
            
            from config import user_states
            await self.state_manager.ensure_code_session(
                user_id,
                phone=phone,
                client=client,
                phone_code_hash=phone_code_hash,
                delivery_method=code_meta.get("delivery_method"),
                next_delivery_method=code_meta.get("next_delivery_method"),
                server_code_timeout=int(code_meta.get("server_timeout", 0) or 0),
            )
            user_states[user_id] = "waiting_for_code"

            server_wait = int(code_meta.get("server_timeout", 0) or 0)
            initial_wait = max(20, server_wait)
            await self.state_manager.set_resend_cooldown(
                user_id, initial_wait, server_timeout=server_wait
            )
            
            try:
                from database_adapter import LoginDatabaseAdapter
                from error_handler import log_system_event
                masked_phone = self._mask_phone_number(phone)
                await LoginDatabaseAdapter.log_login_attempt(user_id, phone, False)
                await log_system_event("login_system", user_id, "code_sent_success", f"Phone: {masked_phone}, Method: app_notification")
                logger.info(f"Code sent successfully to user {user_id}, phone {masked_phone}")
            except Exception as e:
                logger.warning(f"Failed to log code send for user {user_id}: {e}")
            
            return True, "Kod yuborildi", client, phone_code_hash
            
        except ValidationError as e:
            await self.state_manager.cleanup_session(user_id)
            self.session_manager.cleanup_pending(user_id)
            logger.warning(f"Phone validation failed for user {user_id}: {e}")
            return False, str(e), None, None
        except LoginError as e:
            await self.state_manager.cleanup_session(user_id)
            self.session_manager.cleanup_pending(user_id)
            logger.error(f"Login error for user {user_id}: {e}")
            return False, str(e), None, None
        except Exception as e:
            await self.state_manager.cleanup_session(user_id)
            self.session_manager.cleanup_pending(user_id)
            logger.error(f"Unexpected error during phone submission for user {user_id}: {e}")
            return False, f"Xatolik yuz berdi: {e}", None, None
    
    def _mask_phone_number(self, phone: str) -> str:
        if len(phone) < 8:
            return "***"
        return phone[:6] + "***" + phone[-4:] if len(phone) > 10 else phone[:4] + "***" + phone[-2:]
    
    async def submit_code(self, user_id: int, code: str) -> Tuple[bool, str, bool]:
        from config import user_states
        
        session = await self.state_manager.get_session(user_id)
        if not session or session.state != LoginState.WAITING_CODE:
            return False, "Sessiya topilmadi", False
        
        try:
            needs_password = await self.auth_manager.verify_code(
                session.client,
                session.phone,
                session.phone_code_hash,
                code
            )
            
            if needs_password:
                await self.state_manager.update_state(user_id, LoginState.WAITING_PASSWORD)
                user_states[user_id] = "waiting_for_password"
                return True, "2FA parol kerak", True
            else:
                success = await self.auth_manager.complete_login(session.client, user_id, session.phone)
                if success:
                    try:
                        from database_adapter import LoginDatabaseAdapter
                        from error_handler import log_system_event
                        masked_phone = self._mask_phone_number(session.phone)
                        await LoginDatabaseAdapter.log_login_attempt(user_id, session.phone, True)
                        await log_system_event("login_system", user_id, "login_success", f"Phone: {masked_phone}")
                        logger.info(f"User {user_id} logged in successfully with phone {masked_phone}")
                    except Exception as e:
                        logger.warning(f"Failed to log successful login for user {user_id}: {e}")
                    
                    await self.state_manager.update_state(user_id, LoginState.WAITING_ADMIN_APPROVAL)
                    return True, "Login muvaffaqiyatli", False
                else:
                    return False, "Login tugatishda xatolik", False
                    
        except AuthenticationError as e:
            logger.warning(f"Authentication failed for user {user_id}: {e}")
            return False, str(e), False
        except LoginError as e:
            logger.warning(f"Login error for user {user_id}: {e}")
            await self.state_manager.update_state(user_id, LoginState.FAILED)
            self.session_manager.cleanup_pending(user_id)
            return False, str(e), False
        except ValidationError as e:
            logger.warning(f"Validation error for user {user_id}: {e}")
            return False, str(e), False
        except Exception as e:
            logger.error(f"Unexpected error in submit_code for user {user_id}: {e}", exc_info=True)
            await self.state_manager.update_state(user_id, LoginState.FAILED)
            self.session_manager.cleanup_pending(user_id)
            return False, f"Kod tekshirishda kutish vaqtining o'tishi: {e}", False
    
    async def submit_password(self, user_id: int, password: str) -> Tuple[bool, str, bool]:
        session = await self.state_manager.get_session(user_id)
        if not session or session.state != LoginState.WAITING_PASSWORD:
            return False, "Sessiya topilmadi", False
        
        try:
            await self.auth_manager.verify_password(session.client, password)
            
            success = await self.auth_manager.complete_login(session.client, user_id, session.phone)
            if success:
                try:
                    from database_adapter import LoginDatabaseAdapter
                    from error_handler import log_system_event
                    await LoginDatabaseAdapter.log_login_attempt(user_id, session.phone, True)
                    await log_system_event("login_system", user_id, "login_success", f"Phone: {session.phone} (2FA)")
                except Exception:
                    pass
                
                await self.state_manager.update_state(user_id, LoginState.WAITING_ADMIN_APPROVAL)
                return True, "Login muvaffaqiyatli", False
            else:
                return False, "Login tugatishda xatolik", False
                
        except AuthenticationError as e:
            try:
                from error_handler import global_error_handler
                await global_error_handler.handle_error(e, "login_system", user_id)
            except Exception:
                pass
            return False, str(e), False
        except LoginError as e:
            await self.state_manager.update_state(user_id, LoginState.FAILED)
            self.session_manager.cleanup_pending(user_id)
            try:
                from error_handler import global_error_handler
                await global_error_handler.handle_error(e, "login_system", user_id)
            except Exception:
                pass
            return False, str(e), False
    
    async def cancel_login(self, user_id: int) -> bool:
        await self.state_manager.update_state(user_id, LoginState.FAILED)
        self.session_manager.cleanup_pending(user_id)
        try:
            self.session_manager.clear_add_slot(user_id)
        except Exception:
            pass
        try:
            from config import user_states, login_data
            user_states.pop(user_id, None)
            login_data.pop(user_id, None)
        except Exception:
            pass
        await self.state_manager.cleanup_session(user_id)
        return True
    
    async def resend_code(self, user_id: int, force_sms: bool = False) -> Tuple[bool, str]:
        session = await self.state_manager.get_session(user_id)
        if not session or session.state != LoginState.WAITING_CODE:
            return False, "Sessiya topilmadi yoki kod kutish rejimida emas"
        
        try:
            allowed, remaining = await self.state_manager.can_resend_code(user_id)
            if not allowed:
                return False, f"Qayta yuborish uchun {remaining} soniya kuting"

            async def _apply_resend_success(resend_method, resend_hash, resend_meta, resend_wait):
                await self.state_manager.update_code_hash(user_id, resend_hash)
                await self.state_manager.update_code_delivery(
                    user_id,
                    delivery_method=resend_meta.get("delivery_method"),
                    next_delivery_method=resend_meta.get("next_delivery_method"),
                    server_timeout=int(resend_meta.get("server_timeout", 0) or 0),
                )
                adaptive = min(300, 20 * (2 ** max(0, session.resend_count - 1)))
                effective = max(adaptive, int(resend_wait or 0))
                await self.state_manager.set_resend_cooldown(user_id, effective, server_timeout=resend_wait)
                next_method = resend_meta.get("next_delivery_method")
                suffix = f". Keyingi usul: {next_method}." if next_method else "."
                return True, f"Kod {resend_method} orqali qayta yuborildi{suffix} Keyingi urinish uchun {effective} soniya kuting."

            success, method_or_message, new_hash, meta, server_wait = await self.auth_manager.resend_code(
                session.client,
                session.phone,
                session.phone_code_hash,
                force_sms=force_sms
            )
            if success and new_hash:
                return await _apply_resend_success(method_or_message, new_hash, meta, server_wait)

            if not force_sms and not server_wait and not meta.get("server_flood"):
                logger.warning(
                    "[RESEND_ESCALATION] user=%s oddiy resend ishlamadi (%s) — avtomatik majburiy SMS rejimi sinab ko'riladi",
                    user_id, method_or_message,
                )
                success, method_or_message, new_hash, meta, server_wait = await self.auth_manager.resend_code(
                    session.client,
                    session.phone,
                    session.phone_code_hash,
                    force_sms=True
                )
                if success and new_hash:
                    return await _apply_resend_success(
                        f"Ilova (avtomatik qayta so'rov: {method_or_message})", new_hash, meta, server_wait
                    )

            if server_wait:
                await self.state_manager.set_resend_cooldown(user_id, server_wait, server_timeout=server_wait)
                return False, f"Telegram cheklovi: {server_wait} soniyadan keyin qayta urinishingiz mumkin."

            if meta.get("server_flood"):
                fallback = min(900, 60 * (2 ** max(0, session.resend_count - 1)))
                await self.state_manager.set_resend_cooldown(user_id, fallback)
                return False, f"Telegram ko'p kod so'ralgani uchun vaqtincha chekladi. Taxminiy xavfsiz kutish: {fallback} soniya. Bu Telegram bergan aniq muddat emas."

            if meta.get("send_code_unavailable"):
                fallback = min(300, 30 * (2 ** max(0, session.resend_count - 1)))
                await self.state_manager.set_resend_cooldown(user_id, fallback)
                return False, f"Telegram hozircha boshqa yuborish usulini bermayapti. {fallback} soniyadan keyin urinib ko'ring."

            fallback = min(300, 30 * (2 ** max(0, session.resend_count - 1)))
            await self.state_manager.set_resend_cooldown(user_id, fallback)
            return False, f"{method_or_message} {fallback} soniyadan keyin qayta urinib ko'ring."
        except Exception as e:
            return False, f"Qayta yuborishda xatolik: {e}"
    
    async def approve_login(self, user_id: int, admin_id: int = 0, admin_username: str = "") -> bool:
        import time
        logger.info(f"[APPROVE_LOGIN] Starting: user_id={user_id}, admin_id={admin_id}, admin_username={admin_username}")
        try:
            result = await self.state_manager.update_state(
                user_id,
                LoginState.COMPLETED,
                decision_admin_id=admin_id,
                decision_admin_username=admin_username or None,
                decision_at=time.time(),
            )
            logger.info(f"[APPROVE_LOGIN] update_state returned: {result}")
            return result
        except Exception as e:
            logger.error(f"[APPROVE_LOGIN] Error: {e}", exc_info=True)
            return False

    async def reject_login(self, user_id: int, admin_id: int = 0, admin_username: str = "") -> bool:
        import time
        changed = await self.state_manager.update_state(
            user_id,
            LoginState.FAILED,
            decision_admin_id=admin_id,
            decision_admin_username=admin_username or None,
            decision_at=time.time(),
        )
        if changed:
            self.session_manager.cleanup_pending(user_id)
            await self.state_manager.cleanup_session(user_id)
        return changed

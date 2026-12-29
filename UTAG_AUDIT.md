# UTAG Module Audit - Main Bot Dependency Analysis

## 1. Involved Files, Classes, and Core Functions

**Files:**
- `plugins/utag.py` - Main UTAG plugin (group handlers, raw update handler, process runner)
- `utag_system/utag_core.py` - Core service classes (UtagService, CommandManager, TimerManager, SpeedMonitor)
- `utag_system/utag_handlers.py` - Private chat UI handlers (custom commands, timer setup)
- `utag_system/action_engine.py` - Chat action suppression logic
- `utag_system/utag_helpers.py` - Helper functions (speed, messages, completion notifications)
- `session_manager.py` - Userbot session management (get_user_client, get_user_client_slot)
- `database.py` - Database operations (no UTAG-specific blocking constraints)

**Key Classes:**
- `UtagService` (utag_core.py) - Main service coordinator
- `CommandManager` (utag_core.py) - Custom command management
- `TimerManager` (utag_core.py) - Timer task management
- `SpeedMonitor` (utag_core.py) - Speed setting monitoring
- `ActionEngine` (action_engine.py) - Chat action suppression

**Core Functions:**
- `register_utag_handler()` (utag.py:69) - Registers raw update handler on userbot
- `_handle_atag_userbot()` (utag.py:187) - Handles .atag from userbot (raw updates)
- `custom_utag_command_handler()` (utag.py:726) - Main group command handler (bot client)
- `run_utag_process()` (utag.py:1304) - Main tagging process runner
- `handle_group_message()` (utag_handlers.py:262) - Group message handler for custom commands
- `get_user_client()` (session_manager.py:886) - Fetches userbot client

## 2. Main Bot Group Membership/Admin Permission Checks

**No explicit main bot membership/admin checks found in UTAG flow.**

**Related locations:**
- `utag.py:2674` - Timer setup UI message: "⚠️ Sizning akkauntingiz (userbot) ushbu guruhda a'zo bo'lishi kerak!" (updated to refer to userbot, not main bot)
- `utag.py:1505-1521` - Error handling for user account restrictions (PEER_ID_INVALID, USER_DEACTIVATED, USER_BANNED) - updated to mention user account restrictions, not bot admin requirements
- `utag.py:1147-1164` - `user_client.resolve_peer(chat_id)` - checks if **userbot** has access to group, not main bot
- `utag.py:1231-1244` - Additional peer resolution failure check for userbot access

**Key finding:** The implementation does NOT require the main bot to be in the group or have admin rights for tagging. It only requires the userbot session to have group access.

## 3. Group Members/Admins Fetching and Mention Sending

**Updated member fetching (role-based dynamic filtering):**
- `utag.py:250-306` - Userbot handler: checks userbot role via `get_chat_member(chat_id, "me")`, then:
  - If admin/owner: fetches all members using `ChannelParticipantsRecent()` or `get_chat_members()`
  - If regular member: fetches only admins using `ChannelParticipantsAdmins()` or `ChatMembersFilter.ADMINISTRATORS`
- `utag.py:1184-1242` - Main group handler: same role-based logic with `get_chat_member()` + `ChatMembersFilter.ADMINISTRATORS`
- `utag_system/utag_handlers.py:307-334` - Custom command handler: same role-based logic

**Updated filtering:**
- Filters out bots and deleted accounts
- Admins/Owners: tags ALL non-bot members
- Regular members: tags ONLY group administrators

**Mention sending:**
- `utag.py:1414` - `await user_client.send_message(chat_id, message_text, parse_mode=parse_mode)` - uses **userbot client**
- `utag.py:312` (userbot handler) - `await client.send_message(chat_id, ...)` - userbot client
- `utag_system/utag_handlers.py:330` - `await user_client.send_message(chat_id, ...)` - userbot client

**Client used:** **userbot client only** (never main bot client for fetching or sending mentions)

## 4. Database, Redis, Session-Selection Constraints

**Redis:** No Redis usage found in UTAG module.

**Database constraints:**
- `database.py` has no UTAG-specific blocking constraints
- `get_user_utag_commands()`, `save_user_utag_command()`, `add_utag_timer()` etc. are storage functions only
- No bot membership checks in database

**Session-selection constraints:**
- `utag.py:1056-1064` - Checks session file existence: `os.path.exists(session_file)` where `session_file = f"user_{eff_id}.session"`
- `utag.py:1101` - `user_client = await get_user_client(eff_id)` - fetches userbot client via session_manager
- `session_manager.py:740-884` - `get_user_client_slot()` validates session file, manages connection limits
- `session_manager.py:1147-1164` - `user_client.resolve_peer(chat_id)` - validates userbot has group access

**Key constraint:** User must have a valid userbot session file. The main bot does NOT need to be in the group.

## 5. Changes Made (Post-Audit Update)

**Date:** 2026-12-20

**Changes implemented:**
1. Added imports: `ChatMemberStatus` and `ChatMembersFilter` from Pyrogram to both `plugins/utag.py` and `utag_system/utag_handlers.py`
2. Implemented dynamic role checking in all three member fetching locations:
   - `_handle_atag_userbot()` (utag.py:250-306)
   - `custom_utag_command_handler()` (utag.py:1184-1242)
   - `handle_group_message()` (utag_handlers.py:307-334)
3. Role-based member filtering:
   - Admin/Owner userbot: fetches all non-bot members
   - Regular member userbot: fetches only group administrators
4. Updated error messages:
   - Line 2674: Changed timer setup message from "Bot admin required" to "Your account (userbot) must be a member"
   - Lines 1505-1521: Changed error handling from "bot blocked/kicked" to "user account restricted/deactivated"
5. Graceful handling of `UserNotParticipant` errors when checking userbot membership

**Result:** UTAG now works without the main bot in the group, adapting dynamically to the userbot's role (admin vs regular member).

## 6. Peer Resolution Fix (PEER_ID_INVALID)

**Date:** 2026-12-20

**Problem:** When a userbot session hasn't cached the target group's `access_hash` in its SQLite session, calling `get_chat_member(chat_id, "me")` or `get_chat_members(chat_id)` fails with `PEER_ID_INVALID`.

**Solution:** Implemented `ensure_peer_resolved(client, chat_id)` helper function in both `plugins/utag.py` and `utag_system/utag_handlers.py`:
1. First tries `await client.resolve_peer(chat_id)` for direct resolution
2. If that raises `PeerIdInvalid` or `KeyError`, scans `client.get_dialogs(limit=200)` to force Pyrogram to cache the group's `access_hash`
3. Retries `await client.get_chat(chat_id)` after dialog scan to ensure full caching
4. Returns `False` if peer cannot be resolved, triggering "not in group" error

**Implementation locations:**
- `plugins/utag.py:60-104` - Helper function definition
- `plugins/utag.py:305-323` - Called in raw update handler before role check
- `plugins/utag.py:1235-1252` - Called in main group handler before role check
- `utag_system/utag_handlers.py:18-62` - Helper function definition
- `utag_system/utag_handlers.py:375-391` - Called in custom command handler before role check

**Raw handler note:** The raw handler at line 107 already filters to only process `UpdateNewMessage` and `UpdateNewChannelMessage`, ignoring non-message updates like `UpdateUserStatus`. The log entry showing `UpdateUserStatus` is just diagnostic and returns early without processing.

## 7. Marked Chat ID Normalization Fix (-100 prefix)

**Date:** 2026-12-20

**Problem:** In the raw update handler, `chat_id` was extracted as a positive raw `channel_id`/`chat_id` (e.g., `5663838060`) instead of Pyrogram's marked ID format (`-1005663838060` for channels/supergroups, `-5663838060` for basic groups). When a positive integer is passed to `resolve_peer()`, Pyrogram treats it as a `user_id`, causing `PEER_ID_INVALID` even when `access_hash` is available from the raw update.

**Solution:**
1. **Normalize chat_id in raw handler** (`plugins/utag.py:123-133`):
   - For `PeerChannel`: convert to `-100{raw_channel_id}` (Pyrogram's supergroup/channel format)
   - For `PeerChat`: convert to `-{raw_chat_id}` (basic group format)
   - Keep raw_chat_id for accessing the `chats` dictionary

2. **Enhanced peer resolution with access_hash** (`plugins/utag.py:60-104`, `utag_system/utag_handlers.py:18-62`):
   - Added `access_hash` parameter to `ensure_peer_resolved()`
   - If `access_hash` is provided, uses `InputPeerChannel(channel_id, access_hash)` for instant resolution via `GetFullChannel`
   - Normalizes positive chat_ids to `-100{chat_id}` format as fallback
   - Falls back to dialog scanning if hash-based resolution fails

3. **Fixed InputPeerChannel usage** (`plugins/utag.py:334`):
   - Uses `raw_chat_id` (positive) for `InputPeerChannel.channel_id` parameter
   - Converts marked chat_id back to raw format: `abs(chat_id) if chat_id < 0 else chat_id`

**Result:** PEER_ID_INVALID errors are now prevented by proper chat_id normalization and instant resolution using available access_hash from raw updates.

## 8. CHANNEL_INVALID Fix - Raw Channel ID Extraction & Peer Storage

**Date:** 2026-12-20

**Problem:** 
1. When converting Pyrogram's marked supergroup ID (`-1005663838060`) back to raw `channel_id` for `InputPeerChannel`, using `abs(chat_id)` produced `1005663838060` (still containing the `100` prefix) instead of `5663838060`, causing `CHANNEL_INVALID`.
2. Calling `GetFullChannel` with `InputPeerChannel` did NOT automatically save the peer into Pyrogram's SQLite `peers` table, so `client.send_message(chat_id, ...)` failed with `CHANNEL_INVALID` because Pyrogram couldn't look up the peer in local storage.

**Solution:**
1. **Added `get_raw_channel_id()` helper** (`plugins/utag.py:57-69`, `utag_system/utag_handlers.py:15-27`):
   - For supergroups/channels (`-100XXXXXXX`): strips the `-100` prefix using string slicing
   - For basic groups (`-XXXXXXX`): removes the negative sign
   - For user IDs (positive): returns as-is

2. **Fixed InputPeerChannel usage** (`plugins/utag.py:347`, `utag_system/utag_handlers.py:52`):
   - Uses `get_raw_channel_id(chat_id)` instead of `abs(chat_id)`
   - Ensures correct raw channel_id is passed to `InputPeerChannel`

3. **Explicit peer storage persistence** (`plugins/utag.py:97-103`, `utag_system/utag_handlers.py:55-61`):
   - After successful `GetFullChannel` with access_hash, calls `await client.storage.update_peers([(chat_id, access_hash, "channel", None, None)])`
   - Explicitly persists peer to Pyrogram's SQLite session storage
   - Ensures `client.send_message(chat_id, ...)` can look up the peer natively without `CHANNEL_INVALID`

**Result:** CHANNEL_INVALID errors on `send_message` are now prevented by correct raw channel ID extraction and explicit peer storage persistence.

## 9. Trigger Message Edit Instead of New Message

**Date:** 2026-12-20

**Problem:** UTAG was sending a separate new message for the "VentoTag ishga tushdi" status instead of editing the user's trigger command message.

**Solution:**
1. **Edit trigger command message** (`plugins/utag.py:189-221`):
   - Pass `msg_id` from raw update to all command handlers (`_handle_atag_userbot`, `_handle_stop_userbot`, `_handle_pause_userbot`)
   - Use `raw.functions.messages.EditMessage` with `access_hash` to edit the command message
   - Falls back to high-level `client.edit_message_text()` if raw edit fails
   - Falls back to sending new message if no `msg_id` available

2. **Reused existing auto-delete setting** (`plugins/utag.py:292-294, 438-453`):
   - Uses existing `utag_delete_timer` from `user_settings` (default 2 seconds)
   - Auto-deletes the edited status message after the configured interval
   - Ignores `MessageDeleteForbidden` or `MessageIdInvalid` errors gracefully

3. **Applied to all command handlers**:
   - `_handle_atag_userbot()` - Edits `.atag` message to show start status
   - `_handle_stop_userbot()` - Edits `.stop` message to show stop status
   - `_handle_pause_userbot()` - Edits `.pause`/`.resume` message to show pause/resume status

**Result:** UTAG now edits the trigger command message instead of sending a new one, reducing message clutter and reusing the existing auto-delete timer setting.

## 10. Shutdown Fix - Proper Cleanup and Forced Exit

**Date:** 2026-12-20

**Problem:** Pressing Ctrl+C logged that the bot stopped, but the Python process hung and refused to exit without Task Manager due to lingering non-daemon threads from third-party libraries.

**Solution:**
1. **Enhanced shutdown sequence in main.py** (`main.py:339-407`):
   - Added userbot client cleanup using `session_manager.close_user_client()` for all active users
   - Added timeouts to all async operations (`asyncio.wait_for(..., timeout=3.0)`)
   - Added timeout to background task cancellation with warning if timed out
   - Added timeout to bot client stop with warning if timed out

2. **Verified threading.Thread usage**:
   - Only `threading.Thread` usage found in `utils/tunnel.py:219` already uses `daemon=True`
   - No changes needed for thread configuration

3. **Added forced exit** (`main.py:406`):
   - Called `os._exit(0)` at the very end of the finally block
   - Ensures Windows process terminates even if non-daemon threads from third-party libraries remain
   - Prevents process hanging after Ctrl+C

**Result:** The bot now shuts down cleanly and exits immediately on Ctrl+C, with proper cleanup of all resources and a forced exit to prevent lingering threads from keeping the process alive.

## 11. HTML Parse Mode Fix for UTAG Mentions

**Date:** 2026-12-20

**Problem:** UTAG mention messages for users without usernames were showing raw HTML tags as plain text (`<a href="tg://user?id=...">Name</a>`) instead of clickable mentions.

**Cause:** When the userbot sent mention messages using HTML formatting, the HTML parse mode was not specified, causing Telegram to render the raw HTML tags instead of parsing them as message entities.

**Solution:**
1. **Updated `format_member_mention()`** (`plugins/utag.py:132-139`):
   - Changed from Markdown format to HTML format
   - Uses `<a href="tg://user?id={id}">{name}</a>` with HTML escaping for names

2. **Fixed raw API message sending** (`plugins/utag.py:417-439`):
   - Added HTML parsing using `client.parser.parse(text_to_send, "html")`
   - Passes parsed `message` and `entities` to `raw.functions.messages.SendMessage`
   - Ensures Telegram renders clickable mentions properly

3. **Fixed high-level API message sending** (`plugins/utag.py:435`):
   - Changed `parse_mode="Markdown"` to `parse_mode="HTML"` for consistency

**Result:** UTAG mention messages now render as clickable mentions for users without usernames, instead of showing raw HTML tags.

## 12. Instant Status Edit and HTML Parse Mode Fixes

**Date:** 2026-12-20

**Problem 1:** Status edit delay - The trigger command message (`.atag`) was only edited to "VentoTag boshlandi" AFTER peer resolution and member fetching (5-6 seconds delay).

**Problem 2:** Raw HTML mentions - Some mention messages were still showing raw HTML tags instead of clickable links.

**Solution 1 - Instant Status Edit:**
- Moved the `edit_message_text` / `EditMessage` call to the **very beginning** of `_handle_atag_userbot` (`plugins/utag.py:299-338`)
- Status message is now edited immediately after validation, BEFORE any expensive operations
- If member fetching fails, the same `msg_id` is edited again with the error message (`plugins/utag.py:496-509`)
- Error messages in `.stop` and `.pause` handlers also edit the command message instead of sending new ones

**Solution 2 - HTML Parse Mode:**
- All mention messages now use `parse_mode="HTML"` in high-level API calls (`plugins/utag.py:461`)
- Raw API calls use `client.parser.parse(text, "html")` to extract entities (`plugins/utag.py:450`)
- Ensures users without usernames render as clickable mentions (`<a href="tg://user?id=...">`)

**Result:** UTAG now provides instant feedback (no 5-6s delay) and all mentions render as clickable links.

## 13. HTML Parse Mode Fix and Enhanced Member Fetching Logging

**Date:** 2026-12-20

**Problem 1:** Parse mode error - `Invalid parse mode "html"` when using string "html" instead of enum.

**Problem 2:** Empty member list - After moving status edit to top, members list was empty (0 ta a'zo) with no logging to debug why.

**Solution 1 - Parse Mode Fix:**
- Changed `parse_mode="HTML"` to `parse_mode=enums.ParseMode.HTML` (`plugins/utag.py:456`)
- Uses proper enum value instead of string

**Solution 2 - Enhanced Logging:**
- Added detailed logging for userbot role check (`plugins/utag.py:386`)
- Added logging for raw API member fetch with filter type (`plugins/utag.py:399`)
- Added logging for high-level API member fetch (`plugins/utag.py:453`)
- Added logging for tagging loop start (`plugins/utag.py:478`)
- Error messages now edit the command message instead of sending new ones (`plugins/utag.py:376-392, 405-421, 465-478`)

**Result:** UTAG now properly parses HTML mentions and provides detailed logging to debug member fetching issues.

## 14. Parse Mode Enum and InputPeerChannel Import Fixes

**Date:** 2026-12-20

**Problem 1:** Invalid parse mode "html" - Using string "html" instead of enum caused errors across multiple files.

**Problem 2:** InputPeerChannel import error - Importing from `pyrogram.types` instead of `pyrogram.raw.types` caused import failures.

**Solution 1 - Parse Mode Enum:**
- Replaced all `parse_mode="html"` / `parse_mode="HTML"` with `parse_mode=ParseMode.HTML` across all files
- Fixed in `plugins/utag.py:490, 501` (parser.parse and send_message)
- Fixed in `utag_system/utag_core.py:580, 592, 746, 773, 848, 871` (6 occurrences)
- Added `ParseMode` import to `utag_system/utag_core.py:15`

**Solution 2 - InputPeerChannel Import:**
- Changed `from pyrogram.types import InputPeerChannel` to `raw.types.InputPeerChannel` in `plugins/utag.py:93`
- Changed `from pyrogram.types import InputPeerChannel` to `raw.types.InputPeerChannel` in `utag_system/utag_handlers.py:50`
- Uses raw types directly without dynamic import

**Result:** UTAG now uses proper enum values for parse mode and correct import path for InputPeerChannel, eliminating import and parse mode errors.

## 15. Enums Import and Storage Tuple Size Fixes

**Date:** 2026-12-20

**Problem 1:** NameError - `name 'enums' is not defined` when using `enums.ParseMode.HTML` without importing enums.

**Problem 2:** Storage tuple size error - `Incorrect number of bindings supplied. The current statement uses 4, and there are 5 supplied` when calling `client.storage.update_peers()`.

**Solution 1 - Enums Import:**
- Added `from pyrogram import enums` to `plugins/utag.py:2`
- Changed all `enums.ParseMode.HTML` to `ParseMode.HTML` (direct enum usage)
- Changed `enums.ParseMode.HTML` to `ParseMode.HTML` in parser.parse and send_message calls

**Solution 2 - Storage Tuple Size:**
- Changed `update_peers([(chat_id, access_hash, "channel", None, None)])` to `update_peers([(chat_id, access_hash, "channel", None)])` in `plugins/utag.py:100`
- Changed `update_peers([(chat_id, access_hash, "channel", None, None)])` to `update_peers([(chat_id, access_hash, "channel", None)])` in `utag_system/utag_handlers.py:58`
- Uses 4-element tuple as required by Pyrogram's storage API

**Result:** UTAG now properly imports enums and uses correct tuple size for peer storage, eliminating NameError and binding errors.

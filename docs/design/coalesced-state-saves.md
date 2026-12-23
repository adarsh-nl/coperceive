# State Saves Off the Event Loop (F2)

Proposed on 2026-12-22 for v0.1.4 (F2). Audited on `release/v0.1.4` at `ce70d357bd6928610ba557e8027dd3e2d2321754`.

## Problem

PR #284 showed the desktop event loop blocking on `state::save_state` during window move and resize events (`WindowEvent::Moved` / `WindowEvent::Resized`). Each save performs synchronous disk I/O and on Windows invokes `icacls` (~0.1 s per save).

## Audit of every `save_state` call site and quit path

### Call sites (`src-tauri/src/`)

**Fire-and-forget sites** (ignore `Result`; coalesce at ≤ 1 write / 500 ms, newest state wins):
- `src-tauri/src/main.rs:691, 723` — viewer window geometry save on open/restore
- `src-tauri/src/main.rs:844` — auto-connect `last_data_root` update
- `src-tauri/src/main.rs:2009, 2086` — scene/viewer preference updates
- `src-tauri/src/main.rs:2233, 2247` — theme / viewer state sync
- `src-tauri/src/main.rs:2669, 2722` — dataset download `pending_download` state
- `src-tauri/src/main.rs:4232` — welcome card dismissal
- `src-tauri/src/main.rs:5536` — startup cleared state
- `src-tauri/src/main.rs:5839, 5869, 5890` — `WindowEvent::Moved` / `WindowEvent::Resized` (event-loop hot path!)
- `src-tauri/src/controller.rs:547, 550` — loopback controller `POST /state` patch (test mode)

**Error-returning sites** (return `Result<(), String>` to user/frontend; enqueue to writer and wait off-event-loop with 2 s timeout):
- `src-tauri/src/main.rs:1285` — `update_persistent_state` command
- `src-tauri/src/main.rs:1455` — `set_auto_download_updates` command
- `src-tauri/src/main.rs:2586` — `set_library_root` / library config command
- `src-tauri/src/main.rs:2806` — `move_library_root` command
- `src-tauri/src/main.rs:2904` — cluster dataset grouping / settings save
- `src-tauri/src/main.rs:4070, 4102, 4121, 4183` — settings / viewer defaults / camera images / plugin python commands

### Quit paths (all must flush synchronously before exit, bounded by 2 s)
1. `WindowEvent::CloseRequested` for `"main"` (`src-tauri/src/main.rs:5920`)
2. `controller.rs` `POST /quit` → `cfg.app_quitter` (`src-tauri/src/main.rs:1550`)
3. `RunEvent::ExitRequested` and `RunEvent::Exit` (`src-tauri/src/main.rs:5983`)

## Design

1. **Single `StateWriter` off the event loop (`src-tauri/src/state.rs`):**
   - Dedicated background thread `state-writer` fed by a shared `Mutex<WriterInner>` + `Condvar`.
   - `mutate_state(f)` (fire-and-forget): mutates the canonical in-memory `AppPersistentState` under lock, clones the full updated snapshot into `pending` (so concurrent callers modifying different fields can never clobber each other), and notifies the worker. Never blocks the event loop.
   - Worker coalesces writes to at most one write per **500 ms** (`COALESCE_INTERVAL`), always writing the latest full `pending` snapshot.
   - `mutate_state_checked_async(f)` (for all 8 error-returning `#[tauri::command]` handlers, all converted to `async fn`): runs `state::mutate_state_checked(f)` inside `tauri::async_runtime::spawn_blocking`, waking the worker for an immediate write and waiting up to 2 s off the UI event loop.
   - `flush_on_exit(timeout)` (called on all 3 quit paths): wakes the worker for an immediate flush and waits up to **2 s**; logs `[state] flush on exit timed out after ...` if the timeout expires.
   - Failed writes or rename failures (e.g. read-only directory or Windows antivirus sharing violation) are logged to `stderr` (`[state] save failed: ...`), keep the pending snapshot for the next request/flush, and never panic or spin-loop.
2. **Atomic write (`write_state_atomic_inner`) and stale temp cleanup:**
   - Write serialized JSON to a sibling temporary file in the same directory (`state.json.tmp.<pid>.<seq>`), `flush()` + `sync_all()`, close the handle, then `fs::rename(&tmp, path)`. This also eliminates the torn-write risk from #328 (a second app instance per link on Windows and Linux).
   - `cleanup_stale_temp_files` runs on `StateWriter` startup, removing leftover `state.json.tmp.*` regular files (never following symlinks).
   - A test seam (`#[cfg(test)]` `set_crash_before_rename`) verifies that a crash between temp write and rename leaves the existing `state.json` intact and leaves 1 stale temp file that `cleanup_stale_temp_files` removes (T4).
3. **Permissions at creation, not on every write:**
   - **Unix:** parent dir `0700`, temp file created with `OpenOptionsExt::mode(0o600)`.
   - **Windows:** apply `platform::protect_dir_current_user` (`icacls <dir> /inheritance:r /grant:r "<user>:(OI)(CI)(F)"`) once per app start on the state directory, so every fresh temp file created inside it inherits the current-user-only ACL and preserves it across `fs::rename` with zero per-write `icacls` calls. T5 verifies `verify_file_current_user(&state_path)` after ≥ 2 coalesced writes and asserts `icacls` ran at most once.
4. **R1 enforcement:**
   - Removed synchronous `state::save_state`; `main.rs` and `controller.rs` use `mutate_state` / `mutate_state_checked_async`. Rust guard test `r1_no_direct_synchronous_state_saves_in_main` asserts zero direct synchronous saves in `main.rs`, asserts `mutate_state_checked` is called only inside `mutate_state_checked_async` (`spawn_blocking`), and asserts all 3 quit paths call `flush_on_exit`.
5. **R4 (unreadable state file on start):** `load_state_from_path` is unchanged — corrupt/unreadable state files log a warning and fall back to `AppPersistentState::default()`.

## Tests (T1–T6)

- **T1:** 70 `request_save` calls over 1 s produce ≤ 3 disk writes, and the final file holds state #70.
- **T2:** `request_save` followed by `flush_on_exit` within 100 ms persists that state before returning.
- **T3:** Read-only directory logs the error without panicking or looping, and a subsequent request succeeds once writable.
- **T4:** Simulated crash between temp write and rename leaves the previous `state.json` intact.
- **T5:** Unix asserts file `0600` and dir `0700`; Windows CI asserts `verify_file_current_user` on the renamed file and that `icacls` ran at most once during T1.
- **T6:** 3-OS CI smoke tests pass.

## Security

- **Attack surface:** `state.json` (contains recent paths and preferences) on shared/multi-user systems.
- **Window between temp creation and rename:** on Unix, the temp file is created with `mode(0o600)` inside a `0700` directory from open(2), so it is never world-readable at any instant. On Windows, `%APPDATA%`/`%LOCALAPPDATA%` is per-user and `protect_file_current_user` + `verify_file_current_user` ensure the final file is restricted to the current user.

## Estimated size

~240 non-test lines, ~220 test lines.

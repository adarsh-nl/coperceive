# Leftover per-sidecar folders (L2)

Built in v0.1.4 (implementing the L2 plan from #295, taken over by agy on 2026-12-22).

## Summary

Each local server uses a private temporary folder `<temp>/coperceive-local-<app pid>-<16 hex>` holding `token-<id>.txt`, `owner-<id>.txt`, `serve-<id>.log`, and `port-<id>.txt`. When the app is hard-killed (`SIGKILL`, `SIGTERM`, power loss), `sidecar.rs` cannot remove the folder on exit.

On every app start, a background thread (`sidecar-cleanup`, spawned in `src-tauri/src/main.rs` next to `diagnostics::start_run()`) calls `sidecar::remove_leftover_dirs(&std::env::temp_dir(), &platform::process_start)` and logs one `[cleanup]` line to `stderr` per inspected folder (folder name and reason only, never the token or file contents).

## Owner record and process start probe

- `create_private_dir` writes `owner-<id>.txt` (`0600` on Unix; folder ACL on Windows) using `platform::process_start(std::process::id())`:
  - **Linux (`platform/linux.rs`):** `<boot_id>:<starttime_ticks>` from `/proc/sys/kernel/random/boot_id` and field 22 of `/proc/<pid>/stat` (parsed after the last `')'`). Only `ErrorKind::NotFound` maps to `NoSuchProcess`.
  - **macOS (`platform/macos.rs`):** `<sec>.<usec>` from `libc::proc_pidinfo(PROC_PIDTBSDINFO)`. Only `ESRCH` maps to `NoSuchProcess`.
  - **Windows (`platform/windows.rs`):** `FILETIME` decimal u64 from `OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)` + `GetProcessTimes`, with an RAII `OwnedHandle` closing the handle on every path. `ERROR_INVALID_PARAMETER` and a non-zero `lpExitTime` map to `NoSuchProcess`.
- If `process_start` returns `Unknown` at creation time, `started=unknown` is written; cleanup treats `started=unknown` as an unreadable owner record and keeps the folder.

## Decision rules

1. Non-matching folder names (including v0.1.2 `coperceive-local-<pid>` folders) are left alone silently.
2. Symlinks, Windows junctions (reparse points), and non-directories are left alone (`[cleanup] left <name>: not a plain folder`).
3. Folders not private to the current user are left alone (`[cleanup] left <name>: not private to this user`).
4. Folders holding only one regular `serve-<id>.log` file (kept after a failed start) are kept (`[cleanup] kept <name>: log only`).
5. Present valid owner record matching folder pid: removed on `NoSuchProcess` or `Started(v)` differing from the record; kept on matching `Started(v)` or `Unknown`.
6. Unreadable owner record (malformed, symlink, pid mismatch, or `started=unknown`): kept.
7. Missing owner record (v0.1.3 folders): removed only on `NoSuchProcess`; kept on `Started(_)` or `Unknown`.
8. Deletion never recurses and never follows links (`O_DIRECTORY | O_NOFOLLOW` + `unlinkat` on Unix; reparse-point checks before each step on Windows).

## Out of scope

- Logs kept after a failed start (`preserve_log`).
- v0.1.2 folders named `coperceive-local-<pid>` without a 16-hex suffix (users may delete them by hand).
- Orphaned Python server processes after a hard kill (tracked in G10).
- Removing the token on `SIGTERM` (covered on next start).

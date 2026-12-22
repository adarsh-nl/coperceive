# Windows: No Console Window for Child Processes (F1)

Proposed on 2026-12-22 for v0.1.4 (F1). Audited on `release/v0.1.4` at `fb530b8803bc17021e990875daba4f6bfaba794a`.

## Problem

PR #284 added `CREATE_NO_WINDOW` (`platform::CONSOLE_CHILD_CREATION_FLAGS`) for bundled Python children (`platform::python_command`) and `icacls` (`platform::windows::icacls_command`). Other Windows-reachable `Command::new` sites still spawn console programs without `CREATE_NO_WINDOW`, which flashes a visible console window on Windows, steals focus, and can stall the event loop (~5 s in #284).

## Audit of every `Command::new` in `src-tauri/src`

Zero `tokio::process::Command::new` calls exist in `src-tauri/src`. Every `std::process::Command::new` call at `fb530b8`:

### (a) Reachable on Windows in the shipped app (to route through helper)

| File:Line | Program | Current state | Notes |
|---|---|---|---|
| `platform/mod.rs:98` | `python_bin` (`python_command`) | Already calls `hide_console_window` | Keep using helper |
| `platform/windows.rs:16` | `sh_bin` (`create_command` `.sh`) | No flag | Used by `ssh.rs:403,600` & `run_predictions.rs:202` |
| `platform/windows.rs:20` | `bin` (`create_command`) | No flag | Runs `ssh` with `BatchMode=yes` and piped/null stdio (no interactive prompts) |
| `platform/windows.rs:31` | `candidate` (`find_sh`) | No flag | Probes `sh`/`bash` with `-c "exit 0"` |
| `platform/windows.rs:41` | `explorer` (`reveal_path`) | No flag | GUI program, safe to route through helper (`CREATE_NO_WINDOW` is a no-op for GUI apps) |
| `platform/windows.rs:64` | `clip` (`copy_to_clipboard`) | No flag | Console program reading piped stdin |
| `platform/windows.rs:81` | `taskkill` (`terminate_process`) | No flag | Console program |
| `platform/windows.rs:155` | `icacls` (`icacls_command`) | Already calls `hide_console_window` | Route through single helper |
| `diagnostics.rs:80` | `sw_vers` (`os_version`) | Not `#[cfg]`-gated | Route through helper (or `#[cfg(target_os = "macos")]`) |
| `main.rs:899` | `sw_vers` (`copy_diagnostics_to_clipboard`) | Not `#[cfg]`-gated | Route through helper |
| `main.rs:2675` | `/bin/sh` (test-only `fake_job`) | Not `#[cfg(test)]`-gated | Route through helper |
| `main.rs:5762,5783,5788,5793` | `open` (menu handlers) | Not `#[cfg]`-gated | Route through helper |

**Interactive SSH prompt check (R2):** Every `ssh` invocation in `ssh.rs` (`:403`, `:600`) and `run_predictions.rs` (`:202`) sets `Stdio::null()` (or piped stdin) and uses `BatchMode=yes`. No flow relies on an interactive console prompt.

### (b) Unix-only (`#[cfg(target_os = "linux")]` / `#[cfg(target_os = "macos")]`)

- `platform/linux.rs:14, 23, 47, 55, 70` (`bin`, `xdg-open`, `zenity`, `wl-copy`, `xclip`)
- `platform/macos.rs:16, 20, 48, 55` (`bin`, `open`, `osascript`, `pbcopy`)

### (c) Test-only (`#[cfg(test)]`)

- `detect.rs:1779, 1790, 1809, 1817, 1829, 1844`
- `job_submit.rs:1541, 1613, 2488`
- `platform/mod.rs:433, 449`
- `remote_scan.rs:781`
- `run_plan.rs:4689..7334` (23 sites)
- `sidecar.rs:481, 627`
- `ssh.rs:912`
- `test_seams.rs:46` (`#[cfg(all(test, unix))]`)

## Design

1. **Single helper:** `pub fn console_command(program: impl AsRef<std::ffi::OsStr>) -> std::process::Command` in `src-tauri/src/platform/mod.rs`. It creates `std::process::Command::new(program)` and calls `hide_console_window(&mut cmd)` (which applies `CONSOLE_CHILD_CREATION_FLAGS = CREATE_NO_WINDOW = 0x0800_0000` on Windows, no-op on non-Windows).
2. Convert every type-(a) site above (including `python_command` and `icacls_command`) to call `crate::platform::console_command(...)`.
3. **Guard test (T1 & R3):** A Rust test in `src-tauri/src/platform/mod.rs` scans every `.rs` file under `src-tauri/src` outside `#[cfg(test)]` modules:
   - Any `Command::new(` (sync or `tokio::process::Command::new`) outside `platform::console_command` and an explicit allow-list of `platform/linux.rs` and `platform/macos.rs` fails the test.
   - Asserts `CREATE_NEW_CONSOLE` and `DETACHED_PROCESS` are never set in non-test code.
   - Includes a self-check function verifying that a planted unclassified `Command::new("cmd")` snippet is caught by the scanner.
4. **Source-level tests (T2):** Assert each converted file uses `console_command` (or `create_command` / `python_command`).
5. **Windows CI runtime tests (T3):** Round-trip `clip` via `copy_to_clipboard` (or `console_command("clip")`) and run `console_command("ssh").arg("-V")` on `desktop-windows`, verifying identical stdout/stderr/exit status.
6. **Smoke verification (T4):** `desktop-windows` smoke passes; report `/show-library` time from log.

## Security

- No new capabilities, dependencies, or network access.
- Because `ssh` already uses `BatchMode=yes` and `Stdio::null()`/`piped`, hiding the console window cannot suppress an interactive password/host-key prompt.
- `CREATE_NEW_CONSOLE` and `DETACHED_PROCESS` remain forbidden (guard-tested), preserving `CREATE_NO_WINDOW` semantics.

## Estimated size

~120 non-test lines, ~200 test lines.

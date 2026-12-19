# Leftover server folders after the app is killed

Proposed on 2026-12-19 for v0.1.4 (L2). The points the PM decided on 2026-12-19 are marked
**DECIDED**. Code is cited from `release/v0.1.4` at `9efb9ea`. This note is the plan: none of
it is built yet. Anything the code does not settle is marked **unverified**.

## Today

Since #288 each local server keeps its token, log and port report in a folder of its own,
`<temp>/coperceive-local-<app pid>-<16 hex>`:

| File | Written by |
|---|---|
| `token-<id>.txt` | the app, before the server starts (`src-tauri/src/sidecar.rs:126-127`) |
| `serve-<id>.log` | the app creates it; the server's output (`sidecar.rs:129-135`) |
| `port-<id>.txt` | the server (`coperceive/app/serve.py:36-50`) |

The folder is removed when the server stops (`sidecar.rs:233-236`). After a start that
failed, the log and so the folder are kept on purpose (`preserve_log`), and
`docs/desktop/hpc-and-viewer.md` says so. In that case everything but the log is removed
(`clear_private_dir`, `sidecar.rs:275-285`), so such a folder holds exactly one file, and
will after this change too: the owner record goes with the rest.

When the app itself is killed (force quit, `SIGKILL`, `SIGTERM`, power loss) nothing removes
the folder, so a token file stays on disk. The folder name carries the app's pid, but a pid
alone does not say whether that app is still running: the system gives the number to a new
process later.

## Decisions

- **DECIDED: an owner record inside each folder**, with the app's pid and its process
  creation time. The folder name pattern does not change.
- **DECIDED: clean-up runs when the app starts**, and removes a folder only when its owner
  is certainly gone:
  - record present, owner gone: remove;
  - record present, owner alive: keep;
  - no record (a folder from v0.1.3) and no process with the pid in the name: remove;
  - no record and the pid is in use: keep, because it cannot be told, and say so in the log.
- **DECIDED: a folder that holds only a kept log is skipped.** The folder and the log stay;
  one line `[cleanup] kept <name>: log only` is logged. The docs sentence about kept logs
  does not change.
- **DECIDED: on Linux the record includes the boot id** (`/proc/sys/kernel/random/boot_id`),
  so a record from before a reboot can never match a new process. On macOS and Windows the
  record holds the pid and the creation time alone.
- **DECIDED: the log is stderr**, one `[cleanup]` line per folder, with the folder name and
  the reason only. Never the token, a file's contents or the parent path.
- **DECIDED: nothing outside the temp folder is ever deleted, and no symlink or junction is
  followed out of it.**
- **DECIDED: the Windows junction test creates its junction with `cmd /C mklink /J`**, on
  the Windows CI runner only, inside a temporary folder the test creates and removes.
- **DECIDED: out of scope.** Logs kept after a failed start; a server that keeps running
  after the app is hard-killed; removing the token on `SIGTERM` (the next start covers it).

## Design

### 1. Owner record

When a folder is created, the app writes `owner-<id>.txt` inside it (mode 0600 on Unix; the
folder's ACL covers it on Windows):

```
pid=<decimal pid of the app>
started=<process creation time of the app, as the platform reports it>
```

### 2. Process creation time, one function per OS

New code, no new crate.

| OS | Source | `started=` value |
|---|---|---|
| Linux | `/proc/<pid>/stat` field 22 (start time in clock ticks since boot) and `/proc/sys/kernel/random/boot_id` | `<boot id>:<ticks>` (ticks alone repeat across boots) |
| macOS | `libc::proc_pidinfo(pid, PROC_PIDTBSDINFO, …)`: `pbi_start_tvsec`, `pbi_start_tvusec` (both in the pinned `libc` 0.2.191) | `<sec>.<usec>` |
| Windows | `OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)` and `GetProcessTimes` (one more hand-declared `kernel32` function beside the four in `platform/windows.rs:88-94`) | the creation `FILETIME` as one decimal number |

Each returns one of three answers: `Started(value)`, `NoSuchProcess`, or `Unknown` (any
error, access denied, a `/proc` that cannot be read). `Unknown` never counts as gone.

### 3. Clean-up at app start

Once, on a background thread, for each direct child of `std::env::temp_dir()`. The first row
that matches decides.

| Folder | Owner | Action | Line on stderr |
|---|---|---|---|
| name is not exactly `coperceive-local-<digits>-<16 lowercase hex>` | | leave alone | none |
| a symlink, a junction or not a directory | | leave alone | `[cleanup] left <name>: not a plain folder` |
| not this user's (Unix: another uid, or any group or other permission bit; Windows: `verify_file_current_user` fails) | | leave alone | `[cleanup] left <name>: not private to this user` |
| holds nothing but one regular file `serve-<id>.log` (a kept log) | | keep | `[cleanup] kept <name>: log only` |
| record present, `NoSuchProcess` | gone | **remove** | `[cleanup] removed <name>: its app (pid <n>) is gone` |
| record present, `Started(v)` and `v` differs from the record | gone, pid reused | **remove** | `[cleanup] removed <name>: pid <n> now belongs to another process` |
| record present, `Started(v)` and `v` equals the record | alive | keep | `[cleanup] kept <name>: its app (pid <n>) is running` |
| record present, `Unknown` | cannot tell | keep | `[cleanup] kept <name>: could not tell whether pid <n> is running` |
| record present but unreadable (not the two lines above, or its pid differs from the folder name) | cannot tell | keep | `[cleanup] kept <name>: unreadable owner record` |
| no record (v0.1.3), `NoSuchProcess` for the pid in the name | gone | **remove** | `[cleanup] removed <name>: its app (pid <n>) is gone` |
| no record, the pid is in use or `Unknown` | cannot tell | keep | `[cleanup] kept <name>: no owner record and pid <n> is in use` |
| removal failed (a file is still open, a folder inside) | | left as it is | `[cleanup] could not remove <name>: <os error>` |

The lines follow the existing `[viewer] …` lines (`eprintln!`, `src-tauri/src/main.rs:569`,
`:679`).

### 4. How a folder is removed

Never recursively. Only entries directly inside it, each checked with `symlink_metadata`
first: regular files and symlinks are unlinked (the link itself, never its target); a
directory or a junction inside makes the removal stop with "could not remove". Then
`remove_dir` on the folder.

On Unix the folder is opened with `O_DIRECTORY | O_NOFOLLOW` and entries are removed with
`unlinkat` on that handle, so the folder cannot be swapped for a link between the check and
the delete. On Windows the folder is checked as a directory that is not a reparse point
immediately before each step.

### 5. Never outside the parent

The parent is `std::env::temp_dir()` only. Candidates are its direct children, by name. No
path taken from a file's contents is ever used.

## Files and changes

| File | Change | Lines (estimate) |
|---|---|---|
| `src-tauri/src/sidecar.rs` | write the owner record in `create_private_dir` (`:250-255`); new `remove_leftover_dirs(parent: &Path, probe: &dyn Fn(u32) -> ProcessStart) -> Vec<CleanupOutcome>`; `parse_folder_name(&str) -> Option<(u32, &str)>`; `parse_owner_record(&str) -> Option<(u32, String)>`; `remove_private_dir(dir: &Path) -> io::Result<()>` | 160 |
| `src-tauri/src/platform/mod.rs` | `pub enum ProcessStart { Started(String), NoSuchProcess, Unknown }`; `pub fn process_start(pid: u32) -> ProcessStart`, one implementation per OS | 15 |
| `src-tauri/src/platform/linux.rs`, `macos.rs`, `windows.rs` | the three implementations above | 30 + 25 + 40 |
| `src-tauri/src/main.rs` | one call near `diagnostics::start_run()` (`:4767`): a thread that runs `sidecar::remove_leftover_dirs(&std::env::temp_dir(), &platform::process_start)` and prints each outcome's line | 8 |
| `docs/desktop/hpc-and-viewer.md` | add `owner-<id>.txt` to the folder listing (`:16-21`) and one sentence: leftovers of an app that was killed are removed the next time the app starts. The sentence about logs kept after a failed start (`:26`) is not changed. | 6 |

About 285 non-test lines and about 320 test lines.

No new dependency, no new Tauri capability, no network access and no new process started
by the app. The Windows junction test starts `cmd` once, in the test only.

## What changes for users

- Folders `coperceive-local-…` left in the temp folder by an app that was killed disappear
  the next time the app starts.
- Each server folder holds one more small file, `owner-<id>.txt`.
- New `[cleanup]` lines on stderr, visible when the app is started from a terminal.

## Tests

All use a temp parent made by the test and an injected `probe`, so no real process is
inspected except in the platform tests.

- `leftover_folder_of_a_dead_owner_is_removed`: record and `NoSuchProcess`; the folder and
  its token file are gone; the line names the folder.
- `folder_of_a_live_owner_is_kept`: record and `Started(same)`; untouched, byte for byte.
- `reused_pid_with_another_creation_time_counts_as_gone`: record and `Started(other)`;
  removed.
- `folder_without_a_record_and_a_live_pid_is_kept`: no record and `Started(_)`; kept, with
  the "no owner record" line.
- `folder_without_a_record_and_no_such_pid_is_removed`: the v0.1.3 case.
- `unknown_process_state_never_removes`: `Unknown`, with and without a record; kept.
- `unreadable_owner_record_keeps_the_folder`: garbage, a missing line, a pid that differs
  from the folder name, a record that is a symlink.
- `folder_with_only_a_kept_log_is_skipped`: one `serve-<id>.log` and `NoSuchProcess`; the
  folder and the log stay, byte for byte; the line is `[cleanup] kept <name>: log only`. A
  second case with a log and a token file is not "log only" and is removed.
- `planted_symlink_in_the_parent_is_not_followed` (Unix): a symlink named like a leftover,
  pointing at a folder with a file; link and target untouched.
- `planted_symlink_inside_a_leftover_is_unlinked_not_followed`: the target file survives.
- `planted_junction_is_not_followed` (Windows): the junction is made with
  `cmd /C mklink /J` inside the test's own temporary folder; junction and target untouched.
- `folder_with_another_name_is_left_alone`: `coperceive-local-12`,
  `coperceive-local-x-0123456789abcdef`, uppercase hex, 15 or 17 hex digits,
  `coperceive-local-1-0123456789abcdef.bak`.
- `folder_of_another_user_or_open_to_others_is_left_alone` (Unix: mode 0755).
- `nothing_outside_the_parent_is_touched`: a sibling tree is compared before and after.
- `cleanup_lines_never_contain_the_token`: every line is checked against the token written
  in the fixture.
- `owner_record_is_written_when_a_folder_is_created`, `owner_record_round_trips`.
- `linux_owner_record_includes_the_boot_id` (Linux): the `started=` value begins with the
  content of `/proc/sys/kernel/random/boot_id`; a record with another boot id and the same
  ticks counts as gone.
- Platform, on each OS's CI job: `process_start_of_this_process_is_stable` (two calls agree,
  `Started`), `process_start_of_an_exited_child_is_no_such_process`,
  `process_start_differs_between_two_processes`.

## Security

File deletion and tokens.

- **Untrusted:** every name in the temp folder (a shared `/tmp` on Linux), the contents of
  an owner record, pids.
- **Handled by:** the exact name pattern; ownership and mode or ACL before anything else; no
  recursion; no link followed; deletion through a directory handle on Unix; a three-valued
  process check where only a positive "gone" removes; lines without secrets.
- **Remaining risk:** on Windows the window between check and delete is not closed by a
  handle. The parent is per-user there.

## Out of scope

- Logs kept after a failed start (`preserve_log`, `main.rs:796`, `:1944`, `:2036`, `:4417`):
  not removed, docs sentence unchanged.
- The server that keeps running after the app is hard-killed.
- Removing the token on `SIGTERM` (`sidecar.rs:27-33` ends with `_exit(0)`): the next
  start's clean-up covers it.
- `ACTIVE_SIDECAR_PID` holding one pid for two servers.

## Risks

- Two app instances start at once: each sees the other's pid as alive, so neither removes
  the other's folder.
- A leftover whose orphaned server still holds its log open (Windows): removal fails, the
  line says so, and the next start tries again.
- The thread runs once at start. Whether it delays the window is **unverified** until it is
  measured with the app's own start-up log.
- A panic of the app may or may not unwind far enough to remove the folder
  (**unverified**); either way the next start treats it like any other leftover.

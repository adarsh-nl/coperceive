// SPDX-License-Identifier: Apache-2.0
//! Linux platform implementation.

use std::path::{Path, PathBuf};

pub fn apply_viewer_window_chrome<'a, R: tauri::Runtime, M: tauri::Manager<R>>(
    builder: tauri::WebviewWindowBuilder<'a, R, M>,
) -> tauri::WebviewWindowBuilder<'a, R, M> {
    // Native decorations on Linux
    builder
}

pub fn create_command(bin: &str) -> std::process::Command {
    std::process::Command::new(bin)
}

pub fn reveal_path(path: &Path) -> Result<(), String> {
    let target = if path.is_file() {
        path.parent().unwrap_or(path)
    } else {
        path
    };
    std::process::Command::new("xdg-open")
        .arg(target)
        .spawn()
        .map_err(|e| format!("Failed to reveal in file manager: {e}"))?;
    Ok(())
}

pub fn handle_fatal_error(err_msg: &str) {
    eprintln!("Fatal startup error: {err_msg}");
    let _ = std::io::Write::flush(&mut std::io::stderr());
    let log_dir = get_log_dir();
    let _ = std::fs::create_dir_all(&log_dir);
    let log_file = log_dir.join("startup-error.log");
    if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(&log_file) {
        use std::io::Write;
        let now = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_secs())
            .unwrap_or(0);
        let _ = writeln!(f, "[{now}] Fatal startup error: {err_msg}");
        let _ = f.flush();
    }

    if std::env::var("CI").is_err() && !crate::test_seams::test_env_active() {
        let _ = std::process::Command::new("zenity")
            .args(["--error", "--text", err_msg, "--title", "Coperceive Startup Error", "--timeout=15"])
            .status();
    }
}

pub fn copy_to_clipboard(text: &str) -> bool {
    // Try wl-copy (Wayland) first, then xclip (X11)
    if let Ok(mut child) = std::process::Command::new("wl-copy")
        .stdin(std::process::Stdio::piped())
        .spawn()
    {
        if let Some(mut stdin) = child.stdin.take() {
            let _ = std::io::Write::write_all(&mut stdin, text.as_bytes());
            let _ = std::io::Write::flush(&mut stdin);
            drop(stdin);
            if let Ok(status) = child.wait() {
                if status.success() {
                    return true;
                }
            }
        }
    }
    if let Ok(mut child) = std::process::Command::new("xclip")
        .args(["-selection", "clipboard"])
        .stdin(std::process::Stdio::piped())
        .spawn()
    {
        if let Some(mut stdin) = child.stdin.take() {
            let _ = std::io::Write::write_all(&mut stdin, text.as_bytes());
            let _ = std::io::Write::flush(&mut stdin);
            drop(stdin);
            if let Ok(status) = child.wait() {
                return status.success();
            }
        }
    }
    false
}

pub fn terminate_process(pid: u32) -> Result<(), String> {
    unsafe {
        libc::kill(pid as i32, libc::SIGTERM);
    }
    Ok(())
}

pub fn pause_process(pid: u32) -> Result<(), String> {
    unsafe {
        libc::kill(pid as i32, libc::SIGSTOP);
    }
    Ok(())
}

pub fn resume_process(pid: u32) -> Result<(), String> {
    unsafe {
        libc::kill(pid as i32, libc::SIGCONT);
    }
    Ok(())
}

/// No-op on Linux: parent-death teardown is enforced by the process-lifetime stdin pipe EOF watchdog.
#[derive(Debug)]
pub struct SidecarJobGuard;

/// Configures the sidecar `Command` on Linux to watch stdin for EOF.
///
/// Linux's `PR_SET_PDEATHSIG` fires when the *spawning thread* exits, which kills the
/// sidecar prematurely when spawned from a short-lived Tokio/worker thread. Holding
/// `child.stdin` open inside `SidecarSession` is strictly process-lifetime: the kernel
/// closes the pipe write end only when the entire desktop process exits (including
/// `SIGKILL`) or `SidecarSession` is dropped, causing the sidecar watchdog to exit within < 1 s.
pub fn configure_sidecar_parent_death(cmd: &mut std::process::Command) {
    cmd.arg("--exit-on-stdin-eof");
    cmd.stdin(std::process::Stdio::piped());
}

pub fn attach_sidecar_to_job(_child: &std::process::Child) -> std::io::Result<SidecarJobGuard> {
    Ok(SidecarJobGuard)
}

pub fn get_log_dir() -> PathBuf {
    if let Some(state_home) = std::env::var_os("XDG_STATE_HOME") {
        PathBuf::from(state_home).join("coperceive")
    } else if let Some(home) = std::env::var_os("HOME") {
        PathBuf::from(home).join(".local/state/coperceive")
    } else {
        PathBuf::from("logs")
    }
}

pub fn default_library_root() -> PathBuf {
    if let Some(dir) = std::env::var_os("COPERCEIVE_STATE_DIR") {
        if !dir.is_empty() {
            return PathBuf::from(dir).join("coperceive-data");
        }
    }
    if let Ok(home) = std::env::var("HOME") {
        PathBuf::from(home).join("coperceive-data")
    } else {
        PathBuf::from("coperceive-data")
    }
}

pub fn get_state_file_path() -> PathBuf {
    if let Some(dir) = std::env::var_os("COPERCEIVE_STATE_DIR") {
        if !dir.is_empty() {
            return PathBuf::from(dir).join("state.json");
        }
    }
    if let Some(xdg) = std::env::var_os("XDG_DATA_HOME") {
        return PathBuf::from(xdg)
            .join("nl.adarsh.coperceive")
            .join("state.json");
    }
    if let Some(home) = std::env::var_os("HOME") {
        return PathBuf::from(home)
            .join(".local")
            .join("share")
            .join("nl.adarsh.coperceive")
            .join("state.json");
    }
    PathBuf::from(".coperceive-state.json")
}

pub fn get_servers_file_path() -> PathBuf {
    if let Some(dir) = std::env::var_os("COPERCEIVE_STATE_DIR") {
        return PathBuf::from(dir).join("servers.json");
    }
    if let Some(xdg) = std::env::var_os("XDG_DATA_HOME") {
        return PathBuf::from(xdg)
            .join("nl.adarsh.coperceive")
            .join("servers.json");
    }
    if let Some(home) = std::env::var_os("HOME") {
        return PathBuf::from(home)
            .join(".local")
            .join("share")
            .join("nl.adarsh.coperceive")
            .join("servers.json");
    }
    PathBuf::from(".coperceive-servers.json")
}

pub fn resolve_python_candidates(res_dir: &Path) -> Vec<PathBuf> {
    super::resolve_python_candidates_for_layout(res_dir, crate::remote_static::OsLayout::Linux)
}

/// Parses field 22 (`starttime`, in clock ticks since boot) from `/proc/<pid>/stat`,
/// counting from after the last `')'` because `comm` may contain spaces and `')'`.
pub fn parse_proc_stat_starttime(stat: &str) -> Option<u64> {
    let close = stat.rfind(')')?;
    let after_comm = stat.get(close + 1..)?;
    // Field 3 (`state`) is index 0 after `')'`, so field 22 (`starttime`) is index 19.
    after_comm.split_whitespace().nth(19)?.parse::<u64>().ok()
}

/// Returns `<boot_id>:<starttime_ticks>` for `pid`.
///
/// Error mapping:
/// - Only `/proc/<pid>/stat` missing (`ErrorKind::NotFound`) maps to `NoSuchProcess`.
/// - Any other I/O error (`PermissionDenied`, unreadable `boot_id`, malformed stat) maps to `Unknown`.
pub fn process_start(pid: u32) -> super::ProcessStart {
    let stat_path = format!("/proc/{pid}/stat");
    let stat = match std::fs::read_to_string(&stat_path) {
        Ok(s) => s,
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => {
            return super::ProcessStart::NoSuchProcess;
        }
        Err(_) => return super::ProcessStart::Unknown,
    };
    let Some(ticks) = parse_proc_stat_starttime(&stat) else {
        return super::ProcessStart::Unknown;
    };
    let Ok(boot_id_raw) = std::fs::read_to_string("/proc/sys/kernel/random/boot_id") else {
        return super::ProcessStart::Unknown;
    };
    let boot_id = boot_id_raw.trim();
    if boot_id.is_empty() {
        return super::ProcessStart::Unknown;
    }
    super::ProcessStart::Started(format!("{boot_id}:{ticks}"))
}

#[cfg(test)]
mod process_start_tests {
    use super::*;
    use crate::platform::ProcessStart;

    #[test]
    fn parse_proc_stat_starttime_handles_comm_with_spaces_and_parens() {
        // Fields: 1=pid, 2=(comm), 3..21 (19 fields), 22=starttime
        let stat = "12345 (a) b (c) S 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 987654321 20 21";
        assert_eq!(parse_proc_stat_starttime(stat), Some(987654321));
        assert_eq!(parse_proc_stat_starttime("12345 no_parens"), None);
        assert_eq!(parse_proc_stat_starttime("12345 (short) S 1 2"), None);
    }

    #[test]
    fn process_start_of_this_process_is_stable() {
        let pid = std::process::id();
        let a = process_start(pid);
        let b = process_start(pid);
        assert_eq!(a, b);
        assert!(matches!(a, ProcessStart::Started(ref s) if s.contains(':')));
    }

    #[test]
    fn linux_owner_record_includes_the_boot_id() {
        let boot_id = std::fs::read_to_string("/proc/sys/kernel/random/boot_id")
            .expect("boot_id readable on Linux")
            .trim()
            .to_string();
        match process_start(std::process::id()) {
            ProcessStart::Started(v) => {
                assert!(
                    v.starts_with(&format!("{boot_id}:")),
                    "expected started value to begin with boot_id {boot_id}:, got {v}"
                );
            }
            other => panic!("expected Started, got {other:?}"),
        }
    }

    #[test]
    fn process_start_of_an_exited_child_is_no_such_process() {
        let mut child = std::process::Command::new("/bin/true")
            .spawn()
            .expect("spawn /bin/true");
        let child_pid = child.id();
        let status = child.wait().expect("reap child before probing");
        assert!(status.success(), "child exited cleanly: {status}");
        assert_eq!(process_start(child_pid), ProcessStart::NoSuchProcess);
    }

    #[test]
    fn process_start_differs_between_two_processes() {
        let self_start = process_start(std::process::id());
        let mut child = std::process::Command::new("/bin/sleep")
            .arg("5")
            .spawn()
            .expect("spawn sleep");
        let child_start = process_start(child.id());
        let _ = child.kill();
        let _ = child.wait();
        assert!(matches!(self_start, ProcessStart::Started(_)));
        assert!(matches!(child_start, ProcessStart::Started(_)));
        assert_ne!(self_start, child_start);
    }

    #[test]
    fn configure_sidecar_parent_death_spawns_and_exits_cleanly() {
        let mut cmd = std::process::Command::new("/bin/echo");
        configure_sidecar_parent_death(&mut cmd);
        let args: Vec<_> = cmd.get_args().map(|a| a.to_string_lossy().into_owned()).collect();
        assert!(args.contains(&"--exit-on-stdin-eof".to_string()));
        let mut child = cmd
            .stdout(std::process::Stdio::null())
            .spawn()
            .expect("spawn /bin/echo with piped stdin");
        drop(child.stdin.take());
        let status = child.wait().expect("wait for child");
        assert!(status.success(), "child failed: {status}");
    }
}

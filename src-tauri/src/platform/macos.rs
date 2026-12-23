// SPDX-License-Identifier: Apache-2.0
//! macOS platform implementation.

use std::path::{Path, PathBuf};

pub fn apply_viewer_window_chrome<'a, R: tauri::Runtime, M: tauri::Manager<R>>(
    builder: tauri::WebviewWindowBuilder<'a, R, M>,
) -> tauri::WebviewWindowBuilder<'a, R, M> {
    builder
        .title_bar_style(tauri::TitleBarStyle::Overlay)
        .hidden_title(true)
        .traffic_light_position(tauri::LogicalPosition::new(16.0, 18.0))
}

pub fn create_command(bin: &str) -> std::process::Command {
    std::process::Command::new(bin)
}

pub fn reveal_path(path: &Path) -> Result<(), String> {
    std::process::Command::new("open")
        .arg("-R")
        .arg(path)
        .spawn()
        .map_err(|e| format!("Failed to reveal in Finder: {e}"))?;
    Ok(())
}

pub fn handle_fatal_error(err_msg: &str) {
    eprintln!("Fatal startup error: {err_msg}");
    if let Some(home) = std::env::var_os("HOME") {
        let log_dir = PathBuf::from(home).join("Library/Logs/Coperceive");
        let _ = std::fs::create_dir_all(&log_dir);
        let log_file = log_dir.join("startup-error.log");
        if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(&log_file) {
            use std::io::Write;
            let now = std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|d| d.as_secs())
                .unwrap_or(0);
            let _ = writeln!(f, "[{now}] Fatal startup error: {err_msg}");
        }
    }

    let escaped = err_msg.replace('\\', "\\\\").replace('"', "\\\"").replace('\n', "\\n");
    let script = format!(
        "display alert \"Coperceive Startup Error\" message \"{escaped}\" as critical giving up after 15"
    );
    let _ = std::process::Command::new("osascript")
        .arg("-e")
        .arg(script)
        .status();
}

pub fn copy_to_clipboard(text: &str) -> bool {
    if let Ok(mut child) = std::process::Command::new("pbcopy")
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

/// No-op on macOS: parent-death teardown is enforced by the piped stdin EOF watchdog.
#[derive(Debug)]
pub struct SidecarJobGuard;

/// Configures the sidecar `Command` on macOS to watch stdin for EOF.
///
/// The desktop app keeps the write end of `child.stdin` open inside `SidecarSession`.
/// If the app exits, crashes, or is hard-killed (`SIGKILL`), the kernel closes the pipe
/// immediately, the sidecar's watchdog thread reads EOF, and the sidecar exits cleanly.
pub fn configure_sidecar_parent_death(cmd: &mut std::process::Command) {
    cmd.arg("--exit-on-stdin-eof");
    cmd.stdin(std::process::Stdio::piped());
}

pub fn attach_sidecar_to_job(_child: &std::process::Child) -> std::io::Result<SidecarJobGuard> {
    Ok(SidecarJobGuard)
}

pub fn get_log_dir() -> PathBuf {
    if let Some(home) = std::env::var_os("HOME") {
        PathBuf::from(home).join("Library/Logs/Coperceive")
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
    if let Some(home) = std::env::var_os("HOME") {
        return PathBuf::from(home)
            .join("Library")
            .join("Application Support")
            .join("nl.adarsh.coperceive")
            .join("state.json");
    }
    PathBuf::from(".coperceive-state.json")
}

pub fn get_servers_file_path() -> PathBuf {
    if let Some(dir) = std::env::var_os("COPERCEIVE_STATE_DIR") {
        return PathBuf::from(dir).join("servers.json");
    }
    if let Some(home) = std::env::var_os("HOME") {
        return PathBuf::from(home)
            .join("Library")
            .join("Application Support")
            .join("nl.adarsh.coperceive")
            .join("servers.json");
    }
    PathBuf::from(".coperceive-servers.json")
}

pub fn resolve_python_candidates(res_dir: &Path) -> Vec<PathBuf> {
    super::resolve_python_candidates_for_layout(res_dir, crate::remote_static::OsLayout::MacOS)
}

/// Returns `<sec>.<usec>` for `pid` via `proc_pidinfo(PROC_PIDTBSDINFO)`.
///
/// Error mapping:
/// - Only `ESRCH` maps to `NoSuchProcess`.
/// - `EPERM` and every other error map to `Unknown`.
pub fn process_start(pid: u32) -> super::ProcessStart {
    let Ok(c_pid) = libc::c_int::try_from(pid) else {
        return super::ProcessStart::Unknown;
    };
    let mut info: libc::proc_bsdinfo = unsafe { std::mem::zeroed() };
    let size = std::mem::size_of::<libc::proc_bsdinfo>() as libc::c_int;
    let ret = unsafe {
        libc::proc_pidinfo(
            c_pid,
            libc::PROC_PIDTBSDINFO,
            0,
            (&mut info as *mut libc::proc_bsdinfo).cast::<libc::c_void>(),
            size,
        )
    };
    if ret == size {
        return super::ProcessStart::Started(format!(
            "{}.{}",
            info.pbi_start_tvsec, info.pbi_start_tvusec
        ));
    }
    match std::io::Error::last_os_error().raw_os_error() {
        Some(libc::ESRCH) => super::ProcessStart::NoSuchProcess,
        _ => super::ProcessStart::Unknown,
    }
}

#[cfg(test)]
mod process_start_tests {
    use super::*;
    use crate::platform::ProcessStart;

    #[test]
    fn process_start_of_this_process_is_stable() {
        let pid = std::process::id();
        let a = process_start(pid);
        let b = process_start(pid);
        assert_eq!(a, b);
        assert!(matches!(a, ProcessStart::Started(ref s) if s.contains('.')));
    }

    #[test]
    fn process_start_of_an_exited_child_is_no_such_process() {
        let mut child = std::process::Command::new("/usr/bin/true")
            .spawn()
            .expect("spawn /usr/bin/true");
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
}

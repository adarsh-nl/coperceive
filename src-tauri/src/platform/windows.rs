// SPDX-License-Identifier: Apache-2.0
//! Windows platform implementation.

use std::path::{Path, PathBuf};

pub fn apply_viewer_window_chrome<'a, R: tauri::Runtime, M: tauri::Manager<R>>(
    builder: tauri::WebviewWindowBuilder<'a, R, M>,
) -> tauri::WebviewWindowBuilder<'a, R, M> {
    // Native decorations on Windows
    builder.decorations(true)
}

pub fn create_command(bin: &str) -> std::process::Command {
    if bin.ends_with(".sh") {
        let sh_bin = find_sh();
        let mut cmd = super::console_command(sh_bin);
        cmd.arg(bin);
        return cmd;
    }
    super::console_command(bin)
}

fn find_sh() -> String {
    for candidate in [
        "sh",
        "bash",
        r"C:\Program Files\Git\bin\sh.exe",
        r"C:\Program Files\Git\usr\bin\sh.exe",
        r"C:\Program Files (x86)\Git\bin\sh.exe",
    ] {
        if let Ok(status) = super::console_command(candidate).arg("-c").arg("exit 0").status() {
            if status.success() {
                return candidate.to_string();
            }
        }
    }
    "sh".to_string()
}

pub fn reveal_path(path: &Path) -> Result<(), String> {
    super::console_command("explorer")
        .arg(format!("/select,{}", path.display()))
        .spawn()
        .map_err(|e| format!("Failed to reveal in Explorer: {e}"))?;
    Ok(())
}

pub fn handle_fatal_error(err_msg: &str) {
    eprintln!("Fatal startup error: {err_msg}");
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
    }
}

pub fn copy_to_clipboard(text: &str) -> bool {
    if let Ok(mut child) = super::console_command("clip")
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
    let _ = super::console_command("taskkill")
        .args(["/PID", &pid.to_string(), "/F"])
        .status();
    Ok(())
}

#[repr(C)]
struct FileTime {
    dw_low_date_time: u32,
    dw_high_date_time: u32,
}

// Windows native process suspend/resume and creation-time query via kernel32.dll
#[link(name = "kernel32")]
extern "system" {
    fn OpenProcess(dwDesiredAccess: u32, bInheritHandle: i32, dwProcessId: u32) -> *mut std::ffi::c_void;
    fn CloseHandle(hObject: *mut std::ffi::c_void) -> i32;
    fn GetProcAddress(hModule: *mut std::ffi::c_void, lpProcName: *const u8) -> *const std::ffi::c_void;
    fn GetModuleHandleA(lpModuleName: *const u8) -> *mut std::ffi::c_void;
    fn GetProcessTimes(
        hProcess: *mut std::ffi::c_void,
        lpCreationTime: *mut FileTime,
        lpExitTime: *mut FileTime,
        lpKernelTime: *mut FileTime,
        lpUserTime: *mut FileTime,
    ) -> i32;
    fn GetLastError() -> u32;
    fn CreateJobObjectW(
        lpJobAttributes: *mut std::ffi::c_void,
        lpName: *const u16,
    ) -> *mut std::ffi::c_void;
    fn SetInformationJobObject(
        hJob: *mut std::ffi::c_void,
        JobObjectInformationClass: u32,
        lpJobObjectInformation: *const std::ffi::c_void,
        cbJobObjectInformationLength: u32,
    ) -> i32;
    fn AssignProcessToJobObject(
        hJob: *mut std::ffi::c_void,
        hProcess: *mut std::ffi::c_void,
    ) -> i32;
    #[cfg(test)]
    fn GetCurrentProcess() -> *mut std::ffi::c_void;
    #[cfg(test)]
    fn GetProcessHandleCount(hProcess: *mut std::ffi::c_void, pdwHandleCount: *mut u32) -> i32;
}

#[derive(Debug)]
struct OwnedHandle(*mut std::ffi::c_void);

impl Drop for OwnedHandle {
    fn drop(&mut self) {
        if !self.0.is_null() {
            unsafe {
                CloseHandle(self.0);
            }
        }
    }
}

#[repr(C)]
struct IoCounters {
    read_operation_count: u64,
    write_operation_count: u64,
    other_operation_count: u64,
    read_transfer_count: u64,
    write_transfer_count: u64,
    other_transfer_count: u64,
}

#[repr(C)]
struct JobObjectBasicLimitInformation {
    per_process_user_time_limit: i64,
    per_job_user_time_limit: i64,
    limit_flags: u32,
    minimum_working_set_size: usize,
    maximum_working_set_size: usize,
    active_process_limit: u32,
    affinity: usize,
    priority_class: u32,
    scheduling_class: u32,
}

#[repr(C)]
struct JobObjectExtendedLimitInformation {
    basic_limit_information: JobObjectBasicLimitInformation,
    io_info: IoCounters,
    process_memory_limit: usize,
    job_memory_limit: usize,
    peak_process_memory_used: usize,
    peak_job_memory_used: usize,
}

/// Holds a Windows Job Object configured with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`.
/// When dropped (or when the owning app exits, crashes, or is hard-killed), Windows
/// closes the handle and terminates every process in the job (sidecar and its children).
#[derive(Debug)]
pub struct SidecarJobGuard {
    _handle: OwnedHandle,
}

unsafe impl Send for SidecarJobGuard {}
unsafe impl Sync for SidecarJobGuard {}

/// No-op on Windows: parent-death teardown is enforced by `attach_sidecar_to_job`.
pub fn configure_sidecar_parent_death(_cmd: &mut std::process::Command) {}

/// Attaches the spawned sidecar child process to a dedicated Job Object with
/// `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` so no sidecar or child survives app death.
pub fn attach_sidecar_to_job(child: &std::process::Child) -> std::io::Result<SidecarJobGuard> {
    use std::os::windows::io::AsRawHandle;
    const JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS: u32 = 9;
    const JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: u32 = 0x0000_2000;

    let raw_job = unsafe { CreateJobObjectW(std::ptr::null_mut(), std::ptr::null()) };
    if raw_job.is_null() {
        return Err(std::io::Error::last_os_error());
    }
    let handle = OwnedHandle(raw_job);
    let mut info: JobObjectExtendedLimitInformation = unsafe { std::mem::zeroed() };
    info.basic_limit_information.limit_flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    let ok_set = unsafe {
        SetInformationJobObject(
            handle.0,
            JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
            (&info as *const JobObjectExtendedLimitInformation).cast::<std::ffi::c_void>(),
            std::mem::size_of::<JobObjectExtendedLimitInformation>() as u32,
        )
    };
    if ok_set == 0 {
        return Err(std::io::Error::last_os_error());
    }
    let ok_assign = unsafe { AssignProcessToJobObject(handle.0, child.as_raw_handle()) };
    if ok_assign == 0 {
        return Err(std::io::Error::last_os_error());
    }
    Ok(SidecarJobGuard { _handle: handle })
}

/// Returns the Windows `FILETIME` creation timestamp of `pid` as a decimal u64 string.
///
/// Error mapping:
/// - `OpenProcess` failing with `ERROR_INVALID_PARAMETER` (87) or `GetProcessTimes`
///   reporting a non-zero `lpExitTime` maps to `NoSuchProcess`.
/// - `ERROR_ACCESS_DENIED` (5) and every other error map to `Unknown`.
pub fn process_start(pid: u32) -> super::ProcessStart {
    const PROCESS_QUERY_LIMITED_INFORMATION: u32 = 0x1000;
    const ERROR_INVALID_PARAMETER: u32 = 87;

    let raw = unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid) };
    if raw.is_null() {
        let err = unsafe { GetLastError() };
        if err == ERROR_INVALID_PARAMETER {
            return super::ProcessStart::NoSuchProcess;
        }
        return super::ProcessStart::Unknown;
    }
    let handle = OwnedHandle(raw);
    let mut creation = FileTime { dw_low_date_time: 0, dw_high_date_time: 0 };
    let mut exit = FileTime { dw_low_date_time: 0, dw_high_date_time: 0 };
    let mut kernel = FileTime { dw_low_date_time: 0, dw_high_date_time: 0 };
    let mut user = FileTime { dw_low_date_time: 0, dw_high_date_time: 0 };
    let ok = unsafe {
        GetProcessTimes(
            handle.0,
            &mut creation,
            &mut exit,
            &mut kernel,
            &mut user,
        )
    };
    if ok == 0 {
        return super::ProcessStart::Unknown;
    }
    // On Windows, a terminated process's PID remains openable via OpenProcess until every
    // handle to its kernel process object is closed (e.g. by CSRSS/conhost/Defender).
    // GetProcessTimes populates lpExitTime once the process has exited (0 while running).
    if exit.dw_low_date_time != 0 || exit.dw_high_date_time != 0 {
        return super::ProcessStart::NoSuchProcess;
    }
    let ticks = ((creation.dw_high_date_time as u64) << 32) | (creation.dw_low_date_time as u64);
    super::ProcessStart::Started(ticks.to_string())
}

type NtSuspendProcessFn = unsafe extern "system" fn(*mut std::ffi::c_void) -> i32;
type NtResumeProcessFn = unsafe extern "system" fn(*mut std::ffi::c_void) -> i32;

pub fn pause_process(pid: u32) -> Result<(), String> {
    unsafe {
        let handle = OpenProcess(0x0800 | 0x0002, 0, pid); // PROCESS_SUSPEND_RESUME | PROCESS_TERMINATE
        if handle.is_null() {
            return Err(format!("Failed to open process {pid} for suspend"));
        }
        let ntdll = GetModuleHandleA(b"ntdll.dll\0".as_ptr());
        if ntdll.is_null() {
            CloseHandle(handle);
            return Err("Failed to get ntdll.dll handle".into());
        }
        let func_ptr = GetProcAddress(ntdll, b"NtSuspendProcess\0".as_ptr());
        if func_ptr.is_null() {
            CloseHandle(handle);
            return Err("NtSuspendProcess not found in ntdll.dll".into());
        }
        let nt_suspend: NtSuspendProcessFn = std::mem::transmute(func_ptr);
        let status = nt_suspend(handle);
        CloseHandle(handle);
        if status != 0 {
            return Err(format!("NtSuspendProcess failed with status {status:#x}"));
        }
    }
    Ok(())
}

pub fn resume_process(pid: u32) -> Result<(), String> {
    unsafe {
        let handle = OpenProcess(0x0800 | 0x0002, 0, pid);
        if handle.is_null() {
            return Err(format!("Failed to open process {pid} for resume"));
        }
        let ntdll = GetModuleHandleA(b"ntdll.dll\0".as_ptr());
        if ntdll.is_null() {
            CloseHandle(handle);
            return Err("Failed to get ntdll.dll handle".into());
        }
        let func_ptr = GetProcAddress(ntdll, b"NtResumeProcess\0".as_ptr());
        if func_ptr.is_null() {
            CloseHandle(handle);
            return Err("NtResumeProcess not found in ntdll.dll".into());
        }
        let nt_resume: NtResumeProcessFn = std::mem::transmute(func_ptr);
        let status = nt_resume(handle);
        CloseHandle(handle);
        if status != 0 {
            return Err(format!("NtResumeProcess failed with status {status:#x}"));
        }
    }
    Ok(())
}

/// `icacls`, created without a console window (see `CONSOLE_CHILD_CREATION_FLAGS`): the app
/// waits for it, often on the event-loop thread, and a console window for it must never
/// have to be activated while the app's own window holds the foreground.
fn icacls_command() -> std::process::Command {
    super::console_command("icacls")
}

/// Restricts file ACLs to the current user only using `icacls`.
pub fn protect_file_current_user(path: &Path) -> Result<(), String> {
    let username = std::env::var("USERNAME").unwrap_or_else(|_| "%USERNAME%".to_string());
    let grant = format!("{username}:(F)");
    let output = icacls_command()
        .arg(path)
        .arg("/inheritance:r")
        .arg("/grant:r")
        .arg(&grant)
        .output()
        .map_err(|e| format!("Failed to run icacls: {e}"))?;
    if !output.status.success() {
        let err = String::from_utf8_lossy(&output.stderr);
        return Err(format!("icacls failed: {err}"));
    }
    Ok(())
}

/// Restricts directory ACLs to the current user only with inheritance enabled (`(OI)(CI)(F)`),
/// so freshly created temporary files inside the directory inherit the current-user-only ACL
/// automatically and preserve it across atomic `fs::rename`.
pub fn protect_dir_current_user(dir: &Path) -> Result<(), String> {
    let username = std::env::var("USERNAME").unwrap_or_else(|_| "%USERNAME%".to_string());
    let grant = format!("{username}:(OI)(CI)(F)");
    let output = icacls_command()
        .arg(dir)
        .arg("/inheritance:r")
        .arg("/grant:r")
        .arg(&grant)
        .output()
        .map_err(|e| format!("Failed to run icacls: {e}"))?;
    if !output.status.success() {
        let err = String::from_utf8_lossy(&output.stderr);
        return Err(format!("icacls failed: {err}"));
    }
    Ok(())
}

/// Verifies that the file ACLs do not grant read access to Everyone or Authenticated Users.
pub fn verify_file_current_user(path: &Path) -> Result<(), String> {
    let output = icacls_command()
        .arg(path)
        .output()
        .map_err(|e| format!("Failed to run icacls: {e}"))?;
    if !output.status.success() {
        let err = String::from_utf8_lossy(&output.stderr);
        return Err(format!("icacls check failed: {err}"));
    }
    let stdout = String::from_utf8_lossy(&output.stdout);
    let forbidden = ["everyone", "builtin\\users", "nt authority\\authenticated users"];
    for group in forbidden {
        if stdout.to_lowercase().contains(group) {
            return Err(format!("File has loose permissions allowing {group}"));
        }
    }
    Ok(())
}

pub fn get_log_dir() -> PathBuf {
    if let Some(local_app) = std::env::var_os("LOCALAPPDATA") {
        PathBuf::from(local_app).join("Coperceive").join("logs")
    } else if let Some(profile) = std::env::var_os("USERPROFILE") {
        PathBuf::from(profile).join(".coperceive").join("logs")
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
    if let Ok(profile) = std::env::var("USERPROFILE") {
        PathBuf::from(profile).join("coperceive-data")
    } else if let Ok(home) = std::env::var("HOME") {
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
    if let Some(local_app) = std::env::var_os("LOCALAPPDATA") {
        return PathBuf::from(local_app)
            .join("Coperceive")
            .join("state")
            .join("state.json");
    }
    if let Some(profile) = std::env::var_os("USERPROFILE") {
        return PathBuf::from(profile)
            .join(".coperceive")
            .join("state.json");
    }
    PathBuf::from(".coperceive-state.json")
}

pub fn get_servers_file_path() -> PathBuf {
    if let Some(dir) = std::env::var_os("COPERCEIVE_STATE_DIR") {
        return PathBuf::from(dir).join("servers.json");
    }
    if let Some(local_app) = std::env::var_os("LOCALAPPDATA") {
        return PathBuf::from(local_app)
            .join("Coperceive")
            .join("servers.json");
    }
    if let Some(profile) = std::env::var_os("USERPROFILE") {
        return PathBuf::from(profile)
            .join(".coperceive")
            .join("servers.json");
    }
    PathBuf::from(".coperceive-servers.json")
}

pub fn resolve_python_candidates(res_dir: &Path) -> Vec<PathBuf> {
    super::resolve_python_candidates_for_layout(res_dir, crate::remote_static::OsLayout::Windows)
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
        assert!(matches!(a, ProcessStart::Started(ref s) if s.parse::<u64>().is_ok()));
    }

    #[test]
    fn process_start_of_an_exited_child_is_no_such_process() {
        let mut child = std::process::Command::new("cmd")
            .args(["/C", "exit", "0"])
            .spawn()
            .expect("spawn cmd");
        let child_pid = child.id();
        let status = child.wait().expect("reap child before probing");
        assert!(status.success(), "child exited cleanly: {status}");
        // On Windows the process object (and its PID) stays alive until all open
        // handles to it — including std::process::Child's own handle — are closed.
        drop(child);
        assert_eq!(process_start(child_pid), ProcessStart::NoSuchProcess);
    }

    #[test]
    fn process_start_differs_between_two_processes() {
        let self_start = process_start(std::process::id());
        let mut child = std::process::Command::new("cmd")
            .args(["/C", "ping", "-n", "6", "127.0.0.1", ">nul"])
            .spawn()
            .expect("spawn child");
        let child_start = process_start(child.id());
        let _ = child.kill();
        let _ = child.wait();
        assert!(matches!(self_start, ProcessStart::Started(_)));
        assert!(matches!(child_start, ProcessStart::Started(_)));
        assert_ne!(self_start, child_start);
    }

    #[test]
    fn process_start_does_not_leak_handles_over_1000_calls() {
        let pid = std::process::id();
        let mut before: u32 = 0;
        let mut after: u32 = 0;
        assert_ne!(unsafe { GetProcessHandleCount(GetCurrentProcess(), &mut before) }, 0);
        for _ in 0..1000 {
            let _ = process_start(pid);
        }
        assert_ne!(unsafe { GetProcessHandleCount(GetCurrentProcess(), &mut after) }, 0);
        assert!(
            after <= before + 16,
            "handle count grew unexpectedly over 1000 calls: before={before}, after={after}"
        );
    }

    #[test]
    fn job_object_kills_child_when_guard_is_dropped() {
        let mut child = super::super::console_command("cmd")
            .args(["/C", "ping -n 30 127.0.0.1 >nul"])
            .spawn()
            .expect("spawn long-running child");
        let guard = attach_sidecar_to_job(&child).expect("attach child to job object");
        // Drop the job handle -> JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE must terminate the child.
        drop(guard);
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(5);
        let mut exited = false;
        while std::time::Instant::now() < deadline {
            if let Ok(Some(_)) = child.try_wait() {
                exited = true;
                break;
            }
            std::thread::sleep(std::time::Duration::from_millis(50));
        }
        if !exited {
            let _ = child.kill();
            let _ = child.wait();
        }
        assert!(exited, "child in kill-on-close Job Object did not exit within 5 s");
    }
}

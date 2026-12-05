// SPDX-License-Identifier: Apache-2.0
//! Platform-specific operations for Coperceive Desktop.

use std::path::{Path, PathBuf};

use crate::remote_static::{default_resource_dir_for_exe, OsLayout};

#[cfg(target_os = "macos")]
mod macos;
#[cfg(target_os = "macos")]
pub use macos::*;

#[cfg(target_os = "linux")]
mod linux;
#[cfg(target_os = "linux")]
pub use linux::*;

#[cfg(target_os = "windows")]
mod windows;
#[cfg(target_os = "windows")]
pub use windows::*;

fn push_unique_dir(dirs: &mut Vec<PathBuf>, dir: PathBuf) {
    if !dirs.iter().any(|existing| existing == &dir) {
        dirs.push(dir);
    }
}

/// Returns candidate paths for the bundled Python interpreter inside a resource
/// directory for a given OS bundle layout.
pub fn resolve_python_candidates_for_layout(res_dir: &Path, layout: OsLayout) -> Vec<PathBuf> {
    match layout {
        OsLayout::Windows => vec![
            res_dir.join("resources").join("python").join("python.exe"),
            res_dir.join("python").join("python.exe"),
            res_dir.join("python").join("install").join("python.exe"),
            res_dir.join("resources").join("python").join("bin").join("python3.exe"),
            res_dir.join("python").join("bin").join("python3.exe"),
        ],
        OsLayout::MacOS | OsLayout::Linux => vec![
            res_dir.join("resources").join("python").join("bin").join("python3"),
            res_dir.join("python").join("bin").join("python3"),
            res_dir.join("python").join("install").join("bin").join("python3"),
        ],
    }
}

/// Resolves the bundled Python interpreter and its matching resource directory.
///
/// Checks `tauri_resource_dir` first, then infers the bundle resource directory
/// from `current_exe` (including its canonicalized target). This recovers on
/// macOS when `tauri::path::PathResolver::resource_dir` fails because the app
/// path traverses a symlink (such as `/tmp -> /private/tmp` or symlinked folders).
pub fn resolve_bundled_python_for_layout(
    tauri_resource_dir: Option<&Path>,
    current_exe: Option<&Path>,
    layout: OsLayout,
) -> Option<(PathBuf, PathBuf)> {
    let mut resource_dirs = Vec::new();
    if let Some(dir) = tauri_resource_dir {
        push_unique_dir(&mut resource_dirs, dir.to_path_buf());
    }
    if let Some(exe) = current_exe {
        let mut exe_paths = Vec::new();
        if let Ok(canon) = exe.canonicalize() {
            exe_paths.push(canon);
        }
        exe_paths.push(exe.to_path_buf());
        for exe_path in &exe_paths {
            if let Some(res) = default_resource_dir_for_exe(exe_path, layout) {
                push_unique_dir(&mut resource_dirs, res);
            }
            if let Some(parent) = exe_path.parent() {
                push_unique_dir(&mut resource_dirs, parent.to_path_buf());
            }
        }
    }

    for res_dir in resource_dirs {
        for candidate in resolve_python_candidates_for_layout(&res_dir, layout) {
            if candidate.is_file() {
                return Some((candidate, res_dir));
            }
        }
    }
    None
}

/// Builds a `Command` for invoking Python with `PYTHONSAFEPATH=1` so the
/// process's working directory cannot shadow the bundled `coperceive` package
/// (for example when launched from a source checkout whose web bundle is unbuilt),
/// and strips `PYTHONHOME`/`PYTHONPATH` so AppImage wrappers (`linuxdeploy`
/// `AppRun.wrapped`) cannot hijack the bundled interpreter's stdlib (`encodings`).
///
/// On Windows the child is also created with [`CONSOLE_CHILD_CREATION_FLAGS`], so no console
/// window appears for it.
pub fn python_command(python_bin: impl AsRef<std::ffi::OsStr>) -> std::process::Command {
    let mut cmd = std::process::Command::new(python_bin);
    cmd.env("PYTHONSAFEPATH", "1");
    cmd.env_remove("PYTHONHOME");
    cmd.env_remove("PYTHONPATH");
    hide_console_window(&mut cmd);
    cmd
}

/// DIAGNOSTIC ONLY (PR D; removed before review): wall-clock time in Unix ms, to line the
/// app's log up with the smoke script's foreground record.
pub fn diag_unix_ms() -> u128 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_millis())
        .unwrap_or(0)
}

/// DIAGNOSTIC ONLY (PR D; removed before review): logs when a piece of work starts, on which
/// thread, and when it ends. The event-loop thread is named `main`.
pub struct DiagSpan {
    what: String,
    started: std::time::Instant,
}

impl DiagSpan {
    pub fn new(what: impl Into<String>) -> Self {
        let what = what.into();
        eprintln!(
            "[diag] > {what} thread={} unix_ms={}",
            std::thread::current().name().unwrap_or("?"),
            diag_unix_ms()
        );
        Self { what, started: std::time::Instant::now() }
    }
}

impl Drop for DiagSpan {
    fn drop(&mut self) {
        eprintln!("[diag] < {} took {} ms", self.what, self.started.elapsed().as_millis());
    }
}

/// Win32 `CREATE_NO_WINDOW`: a console program runs without a console window.
pub const CREATE_NO_WINDOW: u32 = 0x0800_0000;

/// The Win32 process-creation flags for the console programs the app runs on Windows: every
/// Python child, and `icacls`.
///
/// The app is a GUI program with no console of its own. Without `CREATE_NO_WINDOW` Windows
/// opens a new, visible console window for each console child, and that window takes the
/// foreground from the app. With the flag the child still has its standard handles, so
/// piped output is read as before, and programs it starts share its windowless console.
///
/// For `icacls` this is more than cosmetic. It runs each time the app saves its state, often
/// on the event-loop thread, which then waits for it. While the app's own window held the
/// foreground, the child took about 5 s to finish (the time after which Windows marks the
/// waiting window as not responding) instead of about 0.1 s.
///
/// Windows ignores `CREATE_NO_WINDOW` when it is combined with `CREATE_NEW_CONSOLE` or
/// `DETACHED_PROCESS`, so neither may be added here.
pub const CONSOLE_CHILD_CREATION_FLAGS: u32 = CREATE_NO_WINDOW;

#[cfg(windows)]
fn hide_console_window(cmd: &mut std::process::Command) {
    use std::os::windows::process::CommandExt;
    cmd.creation_flags(CONSOLE_CHILD_CREATION_FLAGS);
}

#[cfg(not(windows))]
fn hide_console_window(_cmd: &mut std::process::Command) {}

/// The variables linuxdeploy's AppImage launcher (`AppRun.wrapped`) exports for a Python it
/// does not ship. Inherited by any child, they point a Python's stdlib at the image
/// (`No module named 'encodings'`): the bundled interpreter, and also a system Python that a
/// child starts, such as an ssh `ProxyCommand`.
pub const APPIMAGE_PYTHON_VARS: [&str; 2] = ["PYTHONHOME", "PYTHONPATH"];

/// Which of [`APPIMAGE_PYTHON_VARS`] to clear, given an environment lookup: those that are
/// set, and only when the process runs from an AppImage (`APPIMAGE` or `APPDIR` set by the
/// AppImage runtime). Outside an AppImage a user's own `PYTHONHOME`/`PYTHONPATH` are left
/// alone for every child but the bundled interpreter, which `python_command` still strips.
pub fn appimage_python_vars_to_clear(
    get: impl Fn(&str) -> Option<std::ffi::OsString>,
) -> Vec<&'static str> {
    if get("APPIMAGE").is_none() && get("APPDIR").is_none() {
        return Vec::new();
    }
    APPIMAGE_PYTHON_VARS
        .into_iter()
        .filter(|name| get(name).is_some())
        .collect()
}

/// Removes the AppImage launcher's `PYTHONHOME`/`PYTHONPATH` from this process's environment,
/// so no child inherits them. Returns the names removed.
///
/// Call it as the first statement of `main()`, before any thread or async runtime exists.
/// `std::env::remove_var` is not thread-safe on Unix: libc's `unsetenv` races with a
/// concurrent `getenv` in another thread. At that point the process is single-threaded, so
/// nothing can read the environment while it changes. This crate is edition 2021, where
/// `remove_var` is a safe function; edition 2024 marks it `unsafe` for exactly this reason,
/// and moving to 2024 needs an `unsafe` block here justified by the same single-thread rule.
pub fn clear_appimage_python_env() -> Vec<&'static str> {
    let names = appimage_python_vars_to_clear(|name| std::env::var_os(name));
    for name in &names {
        std::env::remove_var(name);
    }
    names
}

/// Resolves the bundled Python interpreter for the current OS layout.
pub fn resolve_bundled_python(
    tauri_resource_dir: Option<&Path>,
    current_exe: Option<&Path>,
) -> Option<(PathBuf, PathBuf)> {
    resolve_bundled_python_for_layout(tauri_resource_dir, current_exe, OsLayout::current())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn make_temp_dir(label: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_nanos();
        let dir = std::env::temp_dir().join(format!(
            "coperceive-platform-{}-{}-{}",
            label,
            std::process::id(),
            nanos
        ));
        fs::create_dir_all(&dir).expect("create temp dir");
        dir
    }

    #[cfg(unix)]
    #[test]
    fn resolves_macos_bundled_python_when_resource_dir_is_missing_behind_symlink() {
        use std::os::unix::fs::symlink;

        let root = make_temp_dir("macos-symlink");
        let real_app = root.join("real").join("Coperceive.app");
        let macos_dir = real_app.join("Contents").join("MacOS");
        let res_dir = real_app.join("Contents").join("Resources");
        let py_bin_dir = res_dir.join("resources").join("python").join("bin");
        fs::create_dir_all(&macos_dir).expect("mkdir MacOS");
        fs::create_dir_all(&py_bin_dir).expect("mkdir python bin");
        let exe_path = macos_dir.join("coperceive-desktop");
        fs::write(&exe_path, b"stub").expect("write stub exe");
        let py313 = py_bin_dir.join("python3.13");
        fs::write(&py313, b"stub-python").expect("write python3.13");
        let py3 = py_bin_dir.join("python3");
        symlink("python3.13", &py3).expect("symlink python3");

        let link_root = root.join("via-symlink");
        fs::create_dir_all(&link_root).expect("mkdir via-symlink");
        let linked_app = link_root.join("Coperceive.app");
        symlink(&real_app, &linked_app).expect("symlink Coperceive.app");
        let linked_exe = linked_app.join("Contents").join("MacOS").join("coperceive-desktop");

        // Simulates Tauri's resource_dir() returning Err on macOS when the
        // executable path contains a symlink ancestor (e.g. /tmp -> /private/tmp).
        let (found_py, found_res) =
            resolve_bundled_python_for_layout(None, Some(&linked_exe), OsLayout::MacOS)
                .expect("should resolve bundled python from symlinked bundle exe");

        assert_eq!(found_res, res_dir.canonicalize().expect("canon res_dir"));
        assert_eq!(found_py, py3.canonicalize().expect("canon py3").parent().unwrap().join("python3"));
        assert!(found_py.is_file());

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn resolves_windows_and_linux_bundled_python_layouts() {
        let root = make_temp_dir("win-linux");

        let win_exe = root.join("win-app").join("coperceive-desktop.exe");
        let win_py = root.join("win-app").join("resources").join("python").join("python.exe");
        fs::create_dir_all(win_exe.parent().unwrap()).expect("mkdir win");
        fs::create_dir_all(win_py.parent().unwrap()).expect("mkdir win py");
        fs::write(&win_exe, b"exe").expect("write win exe");
        fs::write(&win_py, b"py").expect("write win py");
        let (found_win, _) =
            resolve_bundled_python_for_layout(None, Some(&win_exe), OsLayout::Windows)
                .expect("should resolve windows bundled python");
        assert!(found_win.is_file());

        let linux_exe = root.join("usr").join("bin").join("coperceive-desktop");
        let linux_py = root
            .join("usr")
            .join("lib")
            .join("coperceive-desktop")
            .join("resources")
            .join("python")
            .join("bin")
            .join("python3");
        fs::create_dir_all(linux_exe.parent().unwrap()).expect("mkdir linux bin");
        fs::create_dir_all(linux_py.parent().unwrap()).expect("mkdir linux py");
        fs::write(&linux_exe, b"exe").expect("write linux exe");
        fs::write(&linux_py, b"py").expect("write linux py");
        let (found_linux, _) =
            resolve_bundled_python_for_layout(None, Some(&linux_exe), OsLayout::Linux)
                .expect("should resolve linux bundled python");
        assert!(found_linux.is_file());

        let unbundled_exe = root.join("dev").join("target").join("debug").join("coperceive-desktop");
        fs::create_dir_all(unbundled_exe.parent().unwrap()).expect("mkdir dev");
        fs::write(&unbundled_exe, b"exe").expect("write dev exe");
        assert!(resolve_bundled_python_for_layout(None, Some(&unbundled_exe), OsLayout::MacOS).is_none());

        let _ = fs::remove_dir_all(&root);
    }

    fn env_of(pairs: &[(&str, &str)]) -> impl Fn(&str) -> Option<std::ffi::OsString> {
        let owned: Vec<(String, String)> = pairs
            .iter()
            .map(|(k, v)| (k.to_string(), v.to_string()))
            .collect();
        move |name| {
            owned
                .iter()
                .find(|(k, _)| k == name)
                .map(|(_, v)| std::ffi::OsString::from(v))
        }
    }

    #[test]
    fn appimage_python_vars_are_cleared_only_inside_an_appimage() {
        let launcher = [
            ("PYTHONHOME", "/tmp/.mount_Coper/usr/"),
            ("PYTHONPATH", "/tmp/.mount_Coper/usr/share/pyshared/:"),
        ];
        // Outside an AppImage a user's own settings are kept.
        assert!(appimage_python_vars_to_clear(env_of(&launcher)).is_empty());
        // The AppImage runtime sets APPIMAGE (and APPDIR); either one is enough.
        for marker in ["APPIMAGE", "APPDIR"] {
            let mut env = launcher.to_vec();
            env.push((marker, "/home/u/Coperceive.AppImage"));
            assert_eq!(
                appimage_python_vars_to_clear(env_of(&env)),
                vec!["PYTHONHOME", "PYTHONPATH"],
                "{marker}"
            );
        }
        // Only the variables that are set are removed.
        let only_home = [("APPIMAGE", "/a"), ("PYTHONHOME", "/tmp/.mount_Coper/usr/")];
        assert_eq!(appimage_python_vars_to_clear(env_of(&only_home)), vec!["PYTHONHOME"]);
        assert!(appimage_python_vars_to_clear(env_of(&[("APPIMAGE", "/a")])).is_empty());
    }

    #[test]
    fn python_children_are_created_without_a_console_window() {
        // Win32 values (winbase.h). CREATE_NO_WINDOW is ignored when either of the other
        // two is set, so the flags must hold it and neither of them.
        const CREATE_NEW_CONSOLE: u32 = 0x0000_0010;
        const DETACHED_PROCESS: u32 = 0x0000_0008;
        assert_eq!(CREATE_NO_WINDOW, 0x0800_0000);
        assert_eq!(
            CONSOLE_CHILD_CREATION_FLAGS & CREATE_NO_WINDOW,
            CREATE_NO_WINDOW,
            "Python children must be created with CREATE_NO_WINDOW"
        );
        assert_eq!(
            CONSOLE_CHILD_CREATION_FLAGS & (CREATE_NEW_CONSOLE | DETACHED_PROCESS),
            0,
            "CREATE_NEW_CONSOLE or DETACHED_PROCESS would make Windows ignore CREATE_NO_WINDOW"
        );
    }

    /// `std::process::Command` has no getter for its creation flags, and this crate's tests
    /// cannot be built for Windows off Windows, so the wiring is checked in the source:
    /// `python_command` calls the helper, and the helper's Windows form passes exactly
    /// `CONSOLE_CHILD_CREATION_FLAGS` to `creation_flags`. Nothing else in this file may set
    /// creation flags, because a later `creation_flags` call replaces the earlier value.
    #[test]
    fn python_command_applies_the_creation_flags_on_windows() {
        fn body_of<'a>(code: &'a str, signature: &str) -> &'a str {
            let start = code.find(signature).unwrap_or_else(|| panic!("{signature} not found"));
            let rest = &code[start..];
            &rest[..rest.find("\n}\n").expect("the end of the function")]
        }
        // A Windows checkout may have CRLF line endings.
        let source = include_str!("mod.rs").replace("\r\n", "\n");
        let (code, _tests) = source.split_once("#[cfg(test)]").expect("a tests module");

        assert!(
            body_of(code, "pub fn python_command(").contains("hide_console_window(&mut cmd);"),
            "python_command must apply the Windows creation flags"
        );
        let windows_helper = "#[cfg(windows)]\nfn hide_console_window(cmd: &mut std::process::Command) {";
        assert!(
            body_of(code, windows_helper).contains("cmd.creation_flags(CONSOLE_CHILD_CREATION_FLAGS);"),
            "the Windows helper must pass CONSOLE_CHILD_CREATION_FLAGS to creation_flags"
        );

        // windows.rs is compiled on Windows only, so its use of the helper is checked here.
        let windows = include_str!("windows.rs").replace("\r\n", "\n");
        assert_eq!(
            windows.matches("Command::new(\"icacls\")").count(),
            1,
            "icacls must be started in one place only"
        );
        assert!(
            body_of(&windows, "fn icacls_command() -> std::process::Command {")
                .contains("super::hide_console_window(&mut cmd);"),
            "icacls must be created without a console window"
        );
        assert_eq!(
            windows.matches("icacls_command()").count(),
            3,
            "expected the definition of icacls_command and its two uses (protect and verify)"
        );
        assert_eq!(
            code.matches(".creation_flags(").count(),
            1,
            "only the Windows helper may set creation flags"
        );
    }

    /// The flag must not cost the child its standard handles: the app reads every Python
    /// child's output through pipes. Runs wherever a Python is on PATH; on Windows this is
    /// a spawn with `CREATE_NO_WINDOW`.
    #[test]
    fn python_command_child_output_is_still_captured() {
        for candidate in ["python3", "python"] {
            let Ok(output) = python_command(candidate)
                .args(["-c", "import sys; print('out'); print('err', file=sys.stderr)"])
                .output()
            else {
                continue;
            };
            if !output.status.success() {
                continue; // e.g. the Microsoft Store stub named python3 on Windows
            }
            assert_eq!(String::from_utf8_lossy(&output.stdout).trim(), "out");
            assert!(
                String::from_utf8_lossy(&output.stderr).lines().any(|line| line.trim() == "err"),
                "the child's stderr must reach the pipe"
            );
            return;
        }
    }

    #[test]
    fn python_command_sets_safe_path_env_and_avoids_cwd_shadowing() {
        let cmd = python_command("python3");
        let has_safe_path = cmd
            .get_envs()
            .any(|(k, v)| k == "PYTHONSAFEPATH" && v == Some(std::ffi::OsStr::new("1")));
        assert!(has_safe_path, "python_command must set PYTHONSAFEPATH=1");
        let removes_pythonhome = cmd
            .get_envs()
            .any(|(k, v)| k == "PYTHONHOME" && v.is_none());
        let removes_pythonpath = cmd
            .get_envs()
            .any(|(k, v)| k == "PYTHONPATH" && v.is_none());
        assert!(
            removes_pythonhome && removes_pythonpath,
            "python_command must clear inherited PYTHONHOME and PYTHONPATH"
        );

        // When a Python 3.11+ interpreter is available on PATH (always true in
        // CI and bundled environments), confirm cwd packages are not shadowed.
        for candidate in ["python3", "python"] {
            let probe = std::process::Command::new(candidate)
                .args(["-c", "import sys; print(int(sys.version_info >= (3, 11)))"])
                .output();
            let Ok(probe) = probe else {
                continue;
            };
            if !probe.status.success() || String::from_utf8_lossy(&probe.stdout).trim() != "1" {
                continue;
            }
            let root = make_temp_dir("safepath");
            let shadow_pkg = root.join("coperceive_shadow_probe");
            fs::create_dir_all(&shadow_pkg).expect("mkdir shadow pkg");
            fs::write(shadow_pkg.join("__init__.py"), "SHADOW = True\n")
                .expect("write shadow pkg");

            let check = "import importlib.util; print(importlib.util.find_spec('coperceive_shadow_probe') is not None)";
            let bare = std::process::Command::new(candidate)
                .current_dir(&root)
                .args(["-c", check])
                .output()
                .expect("run bare python");
            assert!(bare.status.success());
            assert_eq!(
                String::from_utf8_lossy(&bare.stdout).trim(),
                "True",
                "expected bare python without PYTHONSAFEPATH to see cwd package"
            );

            let safe = python_command(candidate)
                .current_dir(&root)
                .args(["-c", check])
                .output()
                .expect("run safe python");
            assert!(safe.status.success());
            assert_eq!(
                String::from_utf8_lossy(&safe.stdout).trim(),
                "False",
                "python_command with PYTHONSAFEPATH=1 must not import from cwd"
            );

            let _ = fs::remove_dir_all(&root);
            break;
        }
    }
}

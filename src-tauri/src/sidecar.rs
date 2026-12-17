// SPDX-License-Identifier: Apache-2.0

use std::fs;
use std::io::{self, Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Stdio};
use std::sync::atomic::{AtomicI32, Ordering};
use std::time::{Duration, Instant};

use crate::token::{generate_secure_token, write_token_file};

pub static ACTIVE_SIDECAR_PID: AtomicI32 = AtomicI32::new(0);

#[cfg(unix)]
extern "C" fn sidecar_exit_handler() {
    let pid = ACTIVE_SIDECAR_PID.swap(0, Ordering::SeqCst);
    if pid > 0 {
        unsafe {
            libc::kill(pid, libc::SIGTERM);
            std::thread::sleep(Duration::from_millis(50));
            libc::kill(pid, libc::SIGKILL);
        }
    }
}

#[cfg(unix)]
extern "C" fn sidecar_signal_handler(_sig: libc::c_int) {
    sidecar_exit_handler();
    unsafe {
        libc::_exit(0);
    }
}

pub fn register_process_exit_cleaner() {
    #[cfg(unix)]
    {
        static ONCE: std::sync::Once = std::sync::Once::new();
        ONCE.call_once(|| unsafe {
            libc::atexit(sidecar_exit_handler);
            libc::signal(libc::SIGTERM, sidecar_signal_handler as *const () as usize);
            libc::signal(libc::SIGINT, sidecar_signal_handler as *const () as usize);
        });
    }
}

#[derive(Debug)]
pub struct SidecarSession {
    child: Child,
    /// The port of the socket the server holds, as the server reported it. `None` until
    /// `wait_until_healthy` has read the report: the app never picks the port.
    port: Option<u16>,
    pub token: String,
    pub token_path: PathBuf,
    pub log_path: PathBuf,
    port_path: PathBuf,
    pub root: PathBuf,
    pub preserve_log: bool,
}

impl SidecarSession {
    /// Exit code if the server process ended on its own (not via stop()).
    pub fn unexpected_exit(&mut self) -> Option<i32> {
        match self.child.try_wait() {
            Ok(Some(status)) => Some(status.code().unwrap_or(-1)),
            _ => None,
        }
    }

    /// The port the server reported, once `wait_until_healthy` has read it.
    pub fn port(&self) -> Option<u16> {
        self.port
    }

    /// `http://127.0.0.1:<port>`, once the server has reported its port.
    pub fn origin(&self) -> Option<String> {
        self.port.map(|port| format!("http://127.0.0.1:{port}"))
    }

    /// Launches a local `coperceive serve` sidecar process with a mode 0600 token file.
    /// The server binds port 0 itself and reports the port it holds (ADR 0023).
    pub fn spawn(
        python_bin: &Path,
        data_root: &Path,
        allow_origin: Option<&str>,
    ) -> io::Result<Self> {
        Self::spawn_with_maps(python_bin, data_root, None, allow_origin)
    }

    pub fn spawn_with_maps(
        python_bin: &Path,
        data_root: &Path,
        maps_root: Option<&Path>,
        allow_origin: Option<&str>,
    ) -> io::Result<Self> {
        Self::spawn_with_args(python_bin, data_root, maps_root, allow_origin, &[])
    }

    /// The same, with extra `coperceive serve` arguments (e.g. the remote-view
    /// options that read a cluster dataset over SSH into `data_root`, a mirror).
    pub fn spawn_with_args(
        python_bin: &Path,
        data_root: &Path,
        maps_root: Option<&Path>,
        allow_origin: Option<&str>,
        extra_args: &[String],
    ) -> io::Result<Self> {
        let (dir, id) = create_private_dir(&std::env::temp_dir())?;
        let started = Self::start_in(&dir, &id, python_bin, data_root, maps_root, allow_origin, extra_args);
        if started.is_err() {
            clear_private_dir(&dir, None);
        }
        started
    }

    fn start_in(
        dir: &Path,
        id: &str,
        python_bin: &Path,
        data_root: &Path,
        maps_root: Option<&Path>,
        allow_origin: Option<&str>,
        extra_args: &[String],
    ) -> io::Result<Self> {
        let token = generate_secure_token()?;
        let token_path = dir.join(format!("token-{id}.txt"));
        write_token_file(&token_path, &token)?;

        let log_path = dir.join(format!("serve-{id}.log"));
        let port_path = dir.join(format!("port-{id}.txt"));
        let log_file = fs::OpenOptions::new()
            .create_new(true)
            .append(true)
            .open(&log_path)?;
        let err_file = log_file.try_clone()?;

        let mut cmd = crate::platform::python_command(python_bin);
        cmd.arg("-m")
            .arg("coperceive")
            .arg("serve")
            .arg("--host")
            .arg("127.0.0.1")
            .arg("--port")
            .arg("0")
            .arg("--port-file")
            .arg(&port_path)
            .arg("--token-file")
            .arg(&token_path)
            .arg("--root")
            .arg(data_root);

        if let Some(maps_root) = maps_root {
            cmd.arg("--maps").arg(maps_root);
        }
        if let Some(origin) = allow_origin {
            cmd.arg("--allow-origin").arg(origin);
        }
        cmd.args(extra_args);

        let child = cmd
            .stdout(Stdio::from(log_file))
            .stderr(Stdio::from(err_file))
            .spawn()?;

        register_process_exit_cleaner();
        let pid = child.id() as i32;
        ACTIVE_SIDECAR_PID.store(pid, Ordering::SeqCst);

        Ok(Self {
            child,
            port: None,
            token,
            token_path,
            log_path,
            port_path,
            root: data_root.to_path_buf(),
            preserve_log: false,
        })
    }

    /// Checks whether the child process is still running.
    pub fn is_alive(&mut self) -> bool {
        match self.child.try_wait() {
            Ok(None) => true,
            _ => false,
        }
    }

    /// Waits for the server's port report, then polls `/api/health` on that port, until
    /// ready, exited, or timed out. `timeout` covers both waits together.
    pub fn wait_until_healthy(&mut self, timeout: Duration) -> Result<(), String> {
        let deadline = Instant::now() + timeout;
        let port_path = self.port_path.clone();
        let port = wait_for_port_report(&port_path, deadline, || self.is_alive())?;
        self.port = Some(port);
        let token = self.token.clone();
        let left = deadline.saturating_duration_since(Instant::now());
        poll_health_until(port, &token, left, || self.is_alive())
    }

    /// Stops the sidecar process gracefully with SIGTERM, falling back to SIGKILL.
    pub fn stop(&mut self) -> io::Result<()> {
        let pid = self.child.id() as i32;
        if ACTIVE_SIDECAR_PID.load(Ordering::SeqCst) == pid {
            ACTIVE_SIDECAR_PID.store(0, Ordering::SeqCst);
        }
        // Send SIGTERM on Unix, or kill on Windows
        #[cfg(unix)]
        unsafe {
            libc::kill(pid, libc::SIGTERM);
        }
        #[cfg(not(unix))]
        {
            let _ = self.child.kill();
        }

        let deadline = Instant::now() + Duration::from_millis(3000);
        loop {
            match self.child.try_wait()? {
                Some(_) => break,
                None => {
                    if Instant::now() > deadline {
                        let _ = self.child.kill();
                        let _ = self.child.wait();
                        break;
                    }
                    std::thread::sleep(Duration::from_millis(50));
                }
            }
        }

        // Remove the token and the port report, and the folder with them. The log (and so
        // the folder) is kept only if preserve_log is set (a failed startup).
        if let Some(dir) = self.token_path.parent() {
            clear_private_dir(dir, self.preserve_log.then_some(self.log_path.as_path()));
        }

        Ok(())
    }
}

impl Drop for SidecarSession {
    fn drop(&mut self) {
        let _ = self.stop();
    }
}

/// Creates the folder one sidecar keeps its token, log and port report in, under `parent`:
/// a folder that did not exist before and that only the current user can use.
fn create_private_dir(parent: &Path) -> io::Result<(PathBuf, String)> {
    let id = generate_secure_token()?[..16].to_string();
    let dir = parent.join(format!("coperceive-local-{}-{id}", std::process::id()));
    create_private_dir_at(&dir)?;
    Ok((dir, id))
}

/// `create` fails if `dir` exists, so a folder someone else made first is never used.
fn create_private_dir_at(dir: &Path) -> io::Result<()> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        fs::DirBuilder::new().mode(0o700).create(dir)?;
    }
    #[cfg(not(unix))]
    fs::create_dir(dir)?;
    #[cfg(target_os = "windows")]
    let protected = crate::platform::protect_file_current_user(dir);
    #[cfg(not(target_os = "windows"))]
    let protected: Result<(), String> = Ok(());
    protected.and_then(|()| check_private_dir(dir)).map_err(|error| {
        let _ = fs::remove_dir(dir);
        io::Error::other(error)
    })
}

/// Removes the files directly inside a sidecar's folder, except `keep`, then the folder if
/// that left it empty. This also clears a temporary file a stopped server left behind.
fn clear_private_dir(dir: &Path, keep: Option<&Path>) {
    if let Ok(entries) = fs::read_dir(dir) {
        for path in entries.flatten().map(|entry| entry.path()) {
            if keep != Some(path.as_path()) {
                let _ = fs::remove_file(&path);
            }
        }
    }
    let _ = fs::remove_dir(dir);
}

/// Refuses what another user could have made or can change: a different owner, or any
/// permission bit for group or others.
#[cfg(unix)]
fn check_owner_only(metadata: &fs::Metadata, what: &str) -> Result<(), String> {
    use std::os::unix::fs::MetadataExt;
    if metadata.uid() != unsafe { libc::geteuid() } {
        return Err(format!("{what} belongs to another user"));
    }
    if metadata.mode() & 0o077 != 0 {
        return Err(format!("{what} is open to other users (mode {:o})", metadata.mode() & 0o777));
    }
    Ok(())
}

/// The sidecar's folder must be a real folder (not a link) that only the current user can
/// use: owner and mode on Unix, the ACL on Windows (`verify_file_current_user`).
fn check_private_dir(dir: &Path) -> Result<(), String> {
    let metadata = fs::symlink_metadata(dir)
        .map_err(|error| format!("could not look at the sidecar folder: {error}"))?;
    if metadata.file_type().is_symlink() || !metadata.is_dir() {
        return Err("the sidecar folder is not a plain folder".to_string());
    }
    #[cfg(unix)]
    check_owner_only(&metadata, "the sidecar folder")?;
    #[cfg(target_os = "windows")]
    crate::platform::verify_file_current_user(dir).map_err(|error| format!("the sidecar folder: {error}"))?;
    Ok(())
}

/// Opens `path` itself for reading: a symbolic link is never followed.
#[cfg(unix)]
fn open_without_following(path: &Path) -> io::Result<fs::File> {
    use std::os::unix::fs::OpenOptionsExt;
    fs::OpenOptions::new().read(true).custom_flags(libc::O_NOFOLLOW).open(path)
}

/// Opens `path` itself for reading: with `FILE_FLAG_OPEN_REPARSE_POINT` a link is opened as
/// a link, which the caller then refuses.
#[cfg(windows)]
fn open_without_following(path: &Path) -> io::Result<fs::File> {
    use std::os::windows::fs::OpenOptionsExt;
    const FILE_FLAG_OPEN_REPARSE_POINT: u32 = 0x0020_0000;
    fs::OpenOptions::new().read(true).custom_flags(FILE_FLAG_OPEN_REPARSE_POINT).open(path)
}

/// The one accepted report: `port=<1..65535>` and a newline, nothing else.
fn parse_port_report(text: &str) -> Result<u16, String> {
    let digits = text.strip_prefix("port=").and_then(|rest| rest.strip_suffix('\n')).unwrap_or("");
    let plain = !digits.is_empty() && digits.len() <= 5 && digits.bytes().all(|byte| byte.is_ascii_digit());
    match digits.parse::<u16>() {
        Ok(port) if plain && port != 0 => Ok(port),
        _ => Err("Local server reported an unreadable port".to_string()),
    }
}

/// Reads the port the server wrote with `serve --port-file`, or `None` while the file is not
/// there yet. The server renames a complete file into place, so a file that exists is whole.
/// Refused: a link or anything but a regular file, a folder that is not private to the
/// current user, and on Unix a file with another owner or open to group or others.
fn read_port_report(path: &Path) -> Result<Option<u16>, String> {
    let not_regular = || "the port report is not a regular file".to_string();
    match fs::symlink_metadata(path) {
        Ok(metadata) if metadata.file_type().is_symlink() || !metadata.is_file() => return Err(not_regular()),
        Ok(_) => {}
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(format!("could not look at the port report: {error}")),
    }
    check_private_dir(path.parent().ok_or("the port report has no folder")?)?;
    let mut file = open_without_following(path).map_err(|error| format!("could not open the port report: {error}"))?;
    let opened = file.metadata().map_err(|error| format!("could not look at the port report: {error}"))?;
    if opened.file_type().is_symlink() || !opened.is_file() {
        return Err(not_regular());
    }
    #[cfg(unix)]
    check_owner_only(&opened, "the port report")?;
    let mut text = String::new();
    Read::by_ref(&mut file)
        .take(64)
        .read_to_string(&mut text)
        .map_err(|error| format!("could not read the port report: {error}"))?;
    parse_port_report(&text).map(Some)
}

/// Waits until the server has written its port report, `!is_alive()`, or `deadline`.
fn wait_for_port_report<F>(path: &Path, deadline: Instant, mut is_alive: F) -> Result<u16, String>
where
    F: FnMut() -> bool,
{
    loop {
        if !is_alive() {
            return Err("Local server exited before reporting its port".to_string());
        }
        if let Some(port) = read_port_report(path)? {
            return Ok(port);
        }
        if Instant::now() >= deadline {
            return Err("Local server did not report its port".to_string());
        }
        std::thread::sleep(Duration::from_millis(50));
    }
}

/// Polls `/api/health` on loopback `port` until HTTP 200 OK, `!is_alive()`,
/// or `timeout` elapses.
pub fn poll_health_until<F>(
    port: u16,
    token: &str,
    timeout: Duration,
    mut is_alive: F,
) -> Result<(), String>
where
    F: FnMut() -> bool,
{
    let deadline = Instant::now() + timeout;

    while Instant::now() < deadline {
        if !is_alive() {
            return Err("Local server exited before becoming healthy".to_string());
        }
        let addr = SocketAddr::from(([127, 0, 0, 1], port));
        if let Ok(mut stream) = TcpStream::connect_timeout(&addr, Duration::from_millis(250)) {
            let _ = stream.set_read_timeout(Some(Duration::from_millis(800)));
            let _ = stream.set_write_timeout(Some(Duration::from_millis(800)));
            let req = format!(
                "GET /api/health HTTP/1.1\r\nHost: 127.0.0.1:{}\r\nAuthorization: Bearer {}\r\nConnection: close\r\n\r\n",
                port, token
            );
            if stream.write_all(req.as_bytes()).is_ok() {
                let mut resp_bytes = Vec::new();
                let mut chunk = [0u8; 1024];
                while let Ok(n) = stream.read(&mut chunk) {
                    if n == 0 {
                        break;
                    }
                    resp_bytes.extend_from_slice(&chunk[..n]);
                    if resp_bytes.windows(4).any(|w| w == b"\r\n\r\n") {
                        break;
                    }
                }
                let resp = String::from_utf8_lossy(&resp_bytes);
                if resp.contains("200 OK")
                    || resp.contains("HTTP/1.1 200")
                    || resp.contains("HTTP/1.0 200")
                {
                    return Ok(());
                }
            }
        }
        if !is_alive() {
            return Err("Local server exited before becoming healthy".to_string());
        }
        std::thread::sleep(Duration::from_millis(150));
    }
    Err("Health check probe timed out".to_string())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;
    use std::process::Command;

    /// A new, empty folder for one test, under the temp folder.
    fn test_dir(name: &str) -> PathBuf {
        let unique = generate_secure_token().expect("random name");
        let dir = std::env::temp_dir().join(format!("coperceive-sidecar-test-{}-{name}-{unique}", std::process::id()));
        fs::create_dir_all(&dir).expect("test folder");
        dir
    }

    /// Writes a report the way `serve --port-file` does: a complete file (0600 on Unix)
    /// renamed into place.
    fn write_report(path: &Path, text: &str) {
        let staging = path.with_extension("tmp");
        fs::write(&staging, text).expect("write the report");
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            fs::set_permissions(&staging, fs::Permissions::from_mode(0o600)).expect("chmod");
        }
        fs::rename(&staging, path).expect("rename the report");
    }

    #[cfg(unix)]
    #[test]
    fn test_sidecar_lifecycle_mock() {
        // Test lifecycle with python -c 'import time; time.sleep(10)'
        let python = "python3";
        let dir = std::env::temp_dir().join(format!("test-sidecar-root-{}", std::process::id()));
        let _ = fs::create_dir_all(&dir);

        // spawn-guard: allowed (test-only mock on the system `python3`, not the bundled interpreter)
        let mut child = Command::new(python)
            .arg("-c")
            .arg("import time; time.sleep(10)")
            .spawn()
            .expect("spawn mock");

        let pid = child.id() as i32;
        assert_eq!(child.try_wait().unwrap(), None, "child should be running");

        // Send SIGTERM
        unsafe {
            libc::kill(pid, libc::SIGTERM);
        }
        std::thread::sleep(Duration::from_millis(100));
        assert!(child.try_wait().unwrap().is_some(), "child should terminate on SIGTERM");

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn port_report_is_one_port_line_and_nothing_else() {
        assert_eq!(parse_port_report("port=40123\n"), Ok(40123));
        assert_eq!(parse_port_report("port=1\n"), Ok(1));
        assert_eq!(parse_port_report("port=65535\n"), Ok(65535));
        for text in [
            "",
            "\n",
            "port=\n",
            "port=40123",
            "port=40123\r\n",
            "port=40123\n\n",
            "port=40123\nport=40124\n",
            " port=40123\n",
            "port= 40123\n",
            "port=+40123\n",
            "port=-1\n",
            "port=0\n",
            "port=65536\n",
            "port=000001\n",
            "port=abc\n",
            "PORT=40123\n",
            "40123\n",
        ] {
            assert_eq!(
                parse_port_report(text),
                Err("Local server reported an unreadable port".to_string()),
                "{text:?} must be refused"
            );
        }
    }

    #[test]
    fn private_dir_is_new_and_never_an_existing_folder() {
        let parent = test_dir("new");
        let (first, first_id) = create_private_dir(&parent).expect("first folder");
        let (second, second_id) = create_private_dir(&parent).expect("second folder");
        assert_ne!(first, second, "each sidecar gets its own folder");
        assert_eq!(first_id.len(), 16);
        assert_ne!(first_id, second_id);
        let prefix = format!("coperceive-local-{}-", std::process::id());
        let name = first.file_name().and_then(|value| value.to_str()).expect("a name");
        assert_eq!(name, format!("{prefix}{first_id}"));
        assert_eq!(check_private_dir(&first), Ok(()));
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            assert_eq!(fs::metadata(&first).unwrap().permissions().mode() & 0o777, 0o700);
        }
        let error = create_private_dir_at(&first).expect_err("an existing folder must be refused");
        assert_eq!(error.kind(), io::ErrorKind::AlreadyExists);
        let _ = fs::remove_dir_all(&parent);
    }

    #[test]
    fn port_report_is_read_from_the_private_folder() {
        let parent = test_dir("read");
        let (dir, id) = create_private_dir(&parent).expect("private folder");
        let report = dir.join(format!("port-{id}.txt"));
        assert_eq!(read_port_report(&report), Ok(None), "no report yet");
        write_report(&report, "port=40123\n");
        assert_eq!(read_port_report(&report), Ok(Some(40123)));
        write_report(&report, "port=0\n");
        assert_eq!(
            read_port_report(&report),
            Err("Local server reported an unreadable port".to_string())
        );
        let _ = fs::remove_dir_all(&parent);
    }

    #[cfg(unix)]
    #[test]
    fn port_report_that_another_user_could_have_planted_is_refused() {
        use std::os::unix::fs::PermissionsExt;
        let parent = test_dir("planted");
        let (dir, id) = create_private_dir(&parent).expect("private folder");
        let report = dir.join(format!("port-{id}.txt"));

        // A symbolic link to a well-formed report somewhere else.
        let elsewhere = parent.join("elsewhere.txt");
        write_report(&elsewhere, "port=40123\n");
        std::os::unix::fs::symlink(&elsewhere, &report).expect("symlink");
        assert_eq!(read_port_report(&report), Err("the port report is not a regular file".to_string()));
        let error = open_without_following(&report).expect_err("the open itself must not follow the link");
        assert_eq!(error.raw_os_error(), Some(libc::ELOOP));
        fs::remove_file(&report).unwrap();

        // Not a file at all.
        fs::create_dir(&report).unwrap();
        assert_eq!(read_port_report(&report), Err("the port report is not a regular file".to_string()));
        fs::remove_dir(&report).unwrap();

        // A report that group or others can touch.
        write_report(&report, "port=40123\n");
        fs::set_permissions(&report, fs::Permissions::from_mode(0o620)).unwrap();
        let error = read_port_report(&report).expect_err("a group-writable report");
        assert!(error.contains("the port report is open to other users (mode 620)"), "got: {error}");
        fs::set_permissions(&report, fs::Permissions::from_mode(0o600)).unwrap();
        assert_eq!(read_port_report(&report), Ok(Some(40123)));

        // A folder that group or others can use.
        fs::set_permissions(&dir, fs::Permissions::from_mode(0o755)).unwrap();
        let error = read_port_report(&report).expect_err("a folder open to others");
        assert!(error.contains("the sidecar folder is open to other users (mode 755)"), "got: {error}");

        // The folder is itself a link.
        let link = parent.join("link-to-folder");
        fs::set_permissions(&dir, fs::Permissions::from_mode(0o700)).unwrap();
        std::os::unix::fs::symlink(&dir, &link).expect("symlink");
        let through_link = link.join(format!("port-{id}.txt"));
        assert_eq!(
            read_port_report(&through_link),
            Err("the sidecar folder is not a plain folder".to_string())
        );
        let _ = fs::remove_dir_all(&parent);
    }

    #[cfg(windows)]
    #[test]
    fn private_dir_on_windows_is_checked_through_its_acl() {
        let parent = test_dir("acl");
        let (dir, id) = create_private_dir(&parent).expect("private folder");
        let report = dir.join(format!("port-{id}.txt"));
        write_report(&report, "port=40123\n");
        assert_eq!(read_port_report(&report), Ok(Some(40123)));

        // Give Everyone (S-1-1-0) read access to the folder: the reader must now refuse it.
        let status = Command::new("icacls")
            .arg(&dir)
            .args(["/grant", "*S-1-1-0:(R)"])
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status()
            .expect("run icacls");
        assert!(status.success(), "icacls could not change the folder's ACL");
        let error = read_port_report(&report).expect_err("a folder Everyone can read");
        assert!(error.starts_with("the sidecar folder: ") && error.contains("everyone"), "got: {error}");
        let _ = fs::remove_dir_all(&parent);
    }

    #[cfg(windows)]
    #[test]
    fn port_report_link_is_refused_on_windows() {
        let parent = test_dir("link");
        let (dir, id) = create_private_dir(&parent).expect("private folder");
        let elsewhere = parent.join("elsewhere.txt");
        write_report(&elsewhere, "port=40123\n");
        let report = dir.join(format!("port-{id}.txt"));
        if let Err(error) = std::os::windows::fs::symlink_file(&elsewhere, &report) {
            // Windows lets only an elevated process, or any process in Developer Mode,
            // create a link. CI can, and must not skip this test.
            assert!(std::env::var_os("CI").is_none(), "could not create a link on CI: {error}");
            eprintln!("skipped: this account may not create a symbolic link ({error})");
            let _ = fs::remove_dir_all(&parent);
            return;
        }
        assert_eq!(read_port_report(&report), Err("the port report is not a regular file".to_string()));
        let opened = open_without_following(&report).expect("the link itself opens");
        assert!(
            opened.metadata().expect("metadata").file_type().is_symlink(),
            "the open must give the link, not the file it points to"
        );
        let _ = fs::remove_dir_all(&parent);
    }

    #[test]
    fn waiting_for_the_port_report_ends_when_the_process_exits() {
        let parent = test_dir("exited");
        let (dir, id) = create_private_dir(&parent).expect("private folder");
        let report = dir.join(format!("port-{id}.txt"));
        let start = Instant::now();
        let error = wait_for_port_report(&report, start + Duration::from_secs(30), || false)
            .expect_err("an exited process cannot report");
        assert_eq!(error, "Local server exited before reporting its port");
        assert!(start.elapsed() < Duration::from_secs(2), "took too long: {:?}", start.elapsed());
        let _ = fs::remove_dir_all(&parent);
    }

    #[test]
    fn waiting_for_the_port_report_ends_at_the_deadline() {
        let parent = test_dir("deadline");
        let (dir, id) = create_private_dir(&parent).expect("private folder");
        let report = dir.join(format!("port-{id}.txt"));
        let start = Instant::now();
        let error = wait_for_port_report(&report, start + Duration::from_millis(300), || true)
            .expect_err("no report before the deadline");
        assert_eq!(error, "Local server did not report its port");
        assert!(start.elapsed() >= Duration::from_millis(300), "gave up early: {:?}", start.elapsed());
        assert!(start.elapsed() < Duration::from_secs(5), "took too long: {:?}", start.elapsed());
        let _ = fs::remove_dir_all(&parent);
    }

    #[test]
    fn waiting_for_the_port_report_returns_the_port_once_it_is_written() {
        let parent = test_dir("late");
        let (dir, id) = create_private_dir(&parent).expect("private folder");
        let report = dir.join(format!("port-{id}.txt"));
        let late = report.clone();
        let writer = std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(200));
            write_report(&late, "port=40123\n");
        });
        let port = wait_for_port_report(&report, Instant::now() + Duration::from_secs(30), || true);
        let _ = writer.join();
        assert_eq!(port, Ok(40123));
        let _ = fs::remove_dir_all(&parent);
    }

    /// Stands in for `python -m coperceive serve`: binds port 0 itself, reports the port
    /// with a rename, and answers every request with 200. It records its arguments first.
    #[cfg(unix)]
    const FAKE_SERVE: &str = r#"#!/bin/sh
printf '%s\n' "$@" > "$(dirname "$0")/argv.txt"
port_file=""
while [ $# -gt 0 ]; do
    if [ "$1" = "--port-file" ]; then port_file="$2"; fi
    shift
done
exec python3 -c '
import os, socket, sys
path = sys.argv[1]
sock = socket.socket()
sock.bind(("127.0.0.1", 0))
sock.listen()
descriptor = os.open(path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
os.write(descriptor, ("port=%d\n" % sock.getsockname()[1]).encode())
os.close(descriptor)
os.replace(path + ".tmp", path)
while True:
    connection, _ = sock.accept()
    connection.recv(4096)
    connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
    connection.close()
' "$port_file"
"#;

    #[cfg(unix)]
    #[test]
    fn sidecar_serves_on_the_port_the_child_reports() {
        let parent = test_dir("spawn");
        let fake = parent.join("fake-serve");
        crate::test_seams::write_executable_atomically(&fake, FAKE_SERVE).expect("fake server");

        let mut session = SidecarSession::spawn(&fake, &parent, None).expect("spawn");
        assert_eq!(session.port(), None, "the app does not know the port before the report");
        assert_eq!(session.origin(), None);
        let dir = session.token_path.parent().expect("a folder").to_path_buf();
        let name = dir.file_name().and_then(|value| value.to_str()).expect("a name").to_string();
        let id = name
            .strip_prefix(&format!("coperceive-local-{}-", std::process::id()))
            .expect("the folder is named after the app's pid and a random id")
            .to_string();
        assert_eq!(session.token_path, dir.join(format!("token-{id}.txt")));
        assert_eq!(session.log_path, dir.join(format!("serve-{id}.log")));
        assert_eq!(check_private_dir(&dir), Ok(()));

        session.wait_until_healthy(Duration::from_secs(30)).expect("report, then health");
        let port = session.port().expect("a reported port");
        assert_eq!(session.origin(), Some(format!("http://127.0.0.1:{port}")));
        assert_eq!(read_port_report(&dir.join(format!("port-{id}.txt"))), Ok(Some(port)));

        let argv = fs::read_to_string(parent.join("argv.txt")).expect("recorded arguments");
        let argv: Vec<&str> = argv.lines().collect();
        let port_file = dir.join(format!("port-{id}.txt"));
        let expected = ["--port", "0", "--port-file", port_file.to_str().expect("utf-8 path")];
        assert!(
            argv.windows(4).any(|window| window == expected),
            "the child must be told to bind port 0 and report it: {argv:?}"
        );

        session.stop().expect("stop");
        assert!(!dir.exists(), "stop removes the token, the log, the report and the folder");
        let _ = fs::remove_dir_all(&parent);
    }

    #[cfg(unix)]
    #[test]
    fn sidecar_that_exits_without_a_report_fails_fast_and_keeps_its_log() {
        let parent = test_dir("silent");
        let fake = parent.join("fake-serve");
        crate::test_seams::write_executable_atomically(&fake, "#!/bin/sh\necho 'no server here' >&2\nexit 3\n")
            .expect("fake server");
        let mut session = SidecarSession::spawn(&fake, &parent, None).expect("spawn");
        let dir = session.token_path.parent().expect("a folder").to_path_buf();
        let start = Instant::now();
        let error = session
            .wait_until_healthy(Duration::from_secs(30))
            .expect_err("a child that exits cannot become healthy");
        assert_eq!(error, "Local server exited before reporting its port");
        assert!(start.elapsed() < Duration::from_secs(10), "took too long: {:?}", start.elapsed());
        assert_eq!(session.port(), None);

        session.preserve_log = true;
        session.stop().expect("stop");
        let left: Vec<PathBuf> = fs::read_dir(&dir).expect("the folder is kept").flatten().map(|entry| entry.path()).collect();
        assert_eq!(left, vec![session.log_path.clone()], "only the log is kept");
        assert_eq!(fs::read_to_string(&session.log_path).expect("log"), "no server here\n");
        let _ = fs::remove_dir_all(&dir);
        let _ = fs::remove_dir_all(&parent);
    }

    /// A port that is held for the whole test and never answers: nothing is accepted.
    fn silent_port() -> (TcpListener, u16) {
        let listener = TcpListener::bind(("127.0.0.1", 0)).expect("bind");
        let port = listener.local_addr().expect("addr").port();
        (listener, port)
    }

    #[test]
    fn poll_health_stops_immediately_when_process_exits() {
        let _port_guard = crate::test_seams::PORT_TEST_LOCK
            .lock()
            .unwrap_or_else(|p| p.into_inner());
        let (_listener, port) = silent_port();
        let start = Instant::now();
        let err = poll_health_until(port, "tok", Duration::from_secs(30), || false)
            .expect_err("exited process should abort polling early");
        assert!(err.contains("exited before becoming healthy"), "got: {err}");
        assert!(
            start.elapsed() < Duration::from_secs(2),
            "took too long: {:?}",
            start.elapsed()
        );
    }

    #[test]
    fn poll_health_aborts_within_connect_timeout_after_process_exits() {
        let _port_guard = crate::test_seams::PORT_TEST_LOCK
            .lock()
            .unwrap_or_else(|p| p.into_inner());
        let (_listener, port) = silent_port();
        let mut checks = 0usize;
        let start = Instant::now();
        let err = poll_health_until(port, "tok", Duration::from_secs(30), || {
            checks += 1;
            checks == 1
        })
        .expect_err("exited process after first probe should abort early");
        assert!(err.contains("exited before becoming healthy"), "got: {err}");
        assert!(
            start.elapsed() < Duration::from_secs(2),
            "took too long: {:?}",
            start.elapsed()
        );
    }

    #[test]
    fn poll_health_succeeds_on_200_ok() {
        let _port_guard = crate::test_seams::PORT_TEST_LOCK
            .lock()
            .unwrap_or_else(|p| p.into_inner());
        let listener = TcpListener::bind(("127.0.0.1", 0)).expect("bind");
        let port = listener.local_addr().expect("addr").port();
        let handle = std::thread::spawn(move || {
            if let Ok((mut stream, _)) = listener.accept() {
                let mut buf = [0u8; 512];
                let _ = stream.read(&mut buf);
                let _ = stream.write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok");
            }
        });
        let res = poll_health_until(port, "tok", Duration::from_secs(5), || true);
        let _ = handle.join();
        assert!(res.is_ok(), "expected Ok(()), got: {res:?}");
    }
}

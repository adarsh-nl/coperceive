// SPDX-License-Identifier: Apache-2.0

use std::fs;
use std::io::{self, Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Stdio};
use std::sync::atomic::{AtomicI32, Ordering};
use std::time::{Duration, Instant};

use crate::port::find_free_loopback_port;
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
    pub port: u16,
    pub token: String,
    pub token_path: PathBuf,
    pub log_path: PathBuf,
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

    /// Launches a local `coperceive serve` sidecar process.
    /// Allocates an ephemeral loopback port and a mode 0600 token file.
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
        let port = find_free_loopback_port()?;
        let token = generate_secure_token()?;

        let token_dir = std::env::temp_dir().join(format!("coperceive-local-{}", std::process::id()));
        fs::create_dir_all(&token_dir)?;
        let token_path = token_dir.join(format!("token-{}.txt", port));
        write_token_file(&token_path, &token)?;

        let log_path = token_dir.join(format!("serve-{}.log", port));
        let log_file = fs::OpenOptions::new()
            .create(true)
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
            .arg(port.to_string())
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
            port,
            token,
            token_path,
            log_path,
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

    /// Polls `/api/health` on this sidecar until ready, exited, or timed out.
    pub fn wait_until_healthy(&mut self, timeout: Duration) -> Result<(), String> {
        let origin = format!("http://127.0.0.1:{}", self.port);
        let token = self.token.clone();
        poll_health_until(&origin, &token, timeout, || self.is_alive())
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

        // Clean up token file
        let _ = fs::remove_file(&self.token_path);
        // Only remove log file if preserve_log is false (kept on failed startup)
        if !self.preserve_log {
            let _ = fs::remove_file(&self.log_path);
            if let Some(parent) = self.token_path.parent() {
                let _ = fs::remove_dir(parent);
            }
        }

        Ok(())
    }
}

impl Drop for SidecarSession {
    fn drop(&mut self) {
        let _ = self.stop();
    }
}

/// Polls `<origin>/api/health` using loopback TCP until HTTP 200 OK, `!is_alive()`,
/// or `timeout` elapses.
pub fn poll_health_until<F>(
    origin: &str,
    token: &str,
    timeout: Duration,
    mut is_alive: F,
) -> Result<(), String>
where
    F: FnMut() -> bool,
{
    let port_str = origin.split(':').last().unwrap_or("8731");
    let port: u16 = port_str.parse().unwrap_or(8731);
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
    fn poll_health_stops_immediately_when_process_exits() {
        let _port_guard = crate::test_seams::PORT_TEST_LOCK
            .lock()
            .unwrap_or_else(|p| p.into_inner());
        let port = find_free_loopback_port().expect("free port");
        let origin = format!("http://127.0.0.1:{port}");
        let start = Instant::now();
        let err = poll_health_until(&origin, "tok", Duration::from_secs(30), || false)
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
        let port = find_free_loopback_port().expect("free port");
        let origin = format!("http://127.0.0.1:{port}");
        let mut checks = 0usize;
        let start = Instant::now();
        let err = poll_health_until(&origin, "tok", Duration::from_secs(30), || {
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
        let origin = format!("http://127.0.0.1:{port}");
        let res = poll_health_until(&origin, "tok", Duration::from_secs(5), || true);
        let _ = handle.join();
        assert!(res.is_ok(), "expected Ok(()), got: {res:?}");
    }
}

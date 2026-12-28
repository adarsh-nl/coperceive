// SPDX-License-Identifier: Apache-2.0
//! SSH helpers: argument construction, POSIX quoting, bounded local execution.
//!
//! All remote commands are built as argv lists locally; the unavoidable remote
//! command line is a string that SSH hands to the remote login shell, so every
//! user-provided value in it is quoted with [`shell_quote`].

use std::io::{BufRead, BufReader, Read, Write};
use std::path::PathBuf;
use std::process::Stdio;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc;
use std::time::{Duration, Instant};

#[derive(Debug, PartialEq, Eq, Clone)]
pub enum SshErrorKind {
    /// Host unreachable or timed out (VPN down, DNS failure, no route).
    EduVpnOrNetworkUnreachable(String),
    /// Public key auth failed or passphrase required under BatchMode.
    PublicKeyAuthRequired(String),
    /// Host key verification failed.
    HostKeyMismatch(String),
    /// Generic or unrecognized SSH failure.
    Other(String),
}

impl std::fmt::Display for SshErrorKind {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::EduVpnOrNetworkUnreachable(msg) => write!(
                f,
                "We could not reach the cluster. Check that you are online and connected to the \
                 campus VPN (for example eduVPN), then try again. Details: {msg}"
            ),
            Self::PublicKeyAuthRequired(msg) => write!(
                f,
                "The cluster did not accept your SSH key. Open Terminal and run `ssh-add` to load \
                 your key, and check that ~/.ssh/config points at the right key for this host, then \
                 try again. Details: {msg}"
            ),
            Self::HostKeyMismatch(msg) => write!(
                f,
                "The cluster reported a different identity than last time. If you did not expect \
                 this, stop and ask your cluster administrators before continuing. Details: {msg}"
            ),
            Self::Other(msg) => write!(
                f,
                "Something went wrong while talking to the cluster. Try again, and if it keeps \
                 failing check that SSH works in Terminal. Details: {msg}"
            ),
        }
    }
}

impl std::error::Error for SshErrorKind {}

/// One ssh destination. An alias lets the user's `~/.ssh/config` own host, user,
/// port and jump hosts; explicit fields are only fallbacks.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct SshTarget {
    pub destination: String,
    pub port: Option<u16>,
    pub proxy_jump: Option<String>,
}

impl SshTarget {
    pub fn alias(alias: &str) -> Self {
        Self {
            destination: alias.to_string(),
            port: None,
            proxy_jump: None,
        }
    }
}

/// Quotes one argument for a POSIX shell. Single quotes are literal in every
/// POSIX shell; the `'` itself becomes `'\''`.
pub fn shell_quote(arg: &str) -> String {
    if arg.is_empty() {
        return "''".to_string();
    }
    if arg
        .chars()
        .all(|c| c.is_ascii_alphanumeric() || "_-./:@%+=,".contains(c))
    {
        return arg.to_string();
    }
    format!("'{}'", arg.replace('\'', "'\\''"))
}

/// Joins argv into one remote shell line with every argument quoted.
pub fn quote_remote_argv(argv: &[String]) -> String {
    argv.iter()
        .map(|arg| shell_quote(arg))
        .collect::<Vec<_>>()
        .join(" ")
}

/// Single source of truth for the non-login `bash` module-probe snippet.
/// Exposed as a macro so `concat!` (in [`bash_or_sh_module_probe_script!`]) and
/// [`MODULE_PROBE_BASH`] share one literal definition with zero duplication.
macro_rules! module_probe_bash {
    () => {
        r#"MOD=""
case "$(type -t module 2>/dev/null || true)" in
  function|builtin) MOD=module ;;
  file)
    CAND=$(command -v module 2>/dev/null || true)
    if [ -f "$CAND" ] && [ -x "$CAND" ]; then MOD=$CAND; fi
    ;;
esac"#
    };
}
pub(crate) use module_probe_bash;

/// Single source of truth for the POSIX `sh` fallback module-probe snippet.
/// Exposed as a macro so `concat!` (in [`bash_or_sh_module_probe_script!`]) and
/// [`MODULE_PROBE_SH`] share one literal definition with zero duplication.
macro_rules! module_probe_sh {
    () => {
        r#"MOD=$(command -v module 2>/dev/null || true)
case "$MOD" in
  */*) if [ ! -f "$MOD" ] || [ ! -x "$MOD" ]; then MOD=""; fi ;;
esac"#
    };
}
pub(crate) use module_probe_sh;

/// Shared non-login `bash` snippet that sets `MOD` to `module` (when defined as a
/// bash function or builtin, e.g. via `BASH_FUNC_module%%` or `BASH_ENV`) or to its
/// executable path (when `command -v module` resolves to a regular executable file).
/// Leaves `MOD` empty when `module` is absent, a directory, or non-executable.
///
/// Quoting contract: this snippet contains no single quotes (`'`), so callers may
/// embed it directly inside a single-quoted `bash -c '...'` body while passing all
/// dynamic values as [`shell_quote`]d positional parameters (`$1`, `$2`, ...).
pub const MODULE_PROBE_BASH: &str = module_probe_bash!();

/// Shared POSIX `sh` fallback snippet matching [`MODULE_PROBE_BASH`]. Sets `MOD`
/// when `module` is found on `PATH` as a regular executable file (or as a shell
/// function/builtin in the fallback shell). Contains no single quotes (`'`).
pub const MODULE_PROBE_SH: &str = module_probe_sh!();

/// Builds a `&'static str` remote probe that runs under non-login `bash -c` with
/// [`MODULE_PROBE_BASH`] and falls back to `sh -c` with [`MODULE_PROBE_SH`] when
/// `bash` is unavailable.
///
/// Running non-login `bash -c` first matches generated Slurm `#!/bin/bash` batch
/// scripts on clusters where `/bin/sh` is `dash` (which strips exported bash
/// functions and ignores `BASH_ENV`), without using `bash -lc` (which could accept
/// login-only functions missing in batch jobs).
///
/// Quoting contract: `$tag` and `$body` are static literals containing no single
/// quotes (`'`), because they are interpolated inside single-quoted `-c '...'`
/// strings. Pass any dynamic values outside as [`shell_quote`]d positional arguments.
macro_rules! bash_or_sh_module_probe_script {
    ($tag:literal, $body:literal) => {
        concat!(
            "bash -c '",
            $tag,
            "\n",
            $crate::ssh::module_probe_bash!(),
            "\n",
            $body,
            "' || sh -c '",
            $tag,
            "\n",
            $crate::ssh::module_probe_sh!(),
            "\n",
            $body,
            "'"
        )
    };
}
pub(crate) use bash_or_sh_module_probe_script;

/// Builds a runtime remote command that runs `body` under non-login `bash -c` with
/// [`MODULE_PROBE_BASH`] and falls back to `sh -c` with [`MODULE_PROBE_SH`] when
/// `bash` is absent.
///
/// Quoting contract: `tag` and `body` must be static shell text containing no single
/// quotes (`'`) because they sit inside single-quoted `-c '...'` arguments. Every
/// dynamic value must be passed in `quoted_args` via [`shell_quote`] so the shell
/// exposes it only as positional parameters (`$1`, `$2`, ...).
///
/// When `select_shell_first` is true, the script checks `command -v bash` before
/// executing the body in an `if ...; then ...; else ...; fi` branch, so a failing
/// command in `bash` (including under `SHELLOPTS=errexit` or `set -e` in `BASH_ENV`)
/// never triggers the `sh` fallback and never executes twice.
pub(crate) fn bash_or_sh_module_script(
    tag: &str,
    body: &str,
    quoted_args: &str,
    select_shell_first: bool,
) -> String {
    debug_assert!(!tag.contains('\''), "probe tag must not contain single quotes");
    debug_assert!(!body.contains('\''), "probe body must not contain single quotes");
    let args_suffix = if quoted_args.is_empty() {
        String::new()
    } else {
        format!(" {quoted_args}")
    };
    let bash_cmd = format!("bash -c '{tag}\n{MODULE_PROBE_BASH}\n{body}' bash{args_suffix}");
    let sh_cmd = format!("sh -c '{tag}\n{MODULE_PROBE_SH}\n{body}' sh{args_suffix}");
    if select_shell_first {
        format!("if command -v bash >/dev/null 2>&1; then {bash_cmd}; else {sh_cmd}; fi")
    } else {
        format!("{bash_cmd} || {sh_cmd}")
    }
}

/// Ensures `~/.coperceive` exists so ssh ControlMaster can create its socket.
pub(crate) fn ensure_control_dir() {
    if let Some(home) = std::env::var_os("HOME") {
        let dir = PathBuf::from(home).join(".coperceive");
        let _ = std::fs::create_dir_all(&dir);
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let _ = std::fs::set_permissions(&dir, std::fs::Permissions::from_mode(0o700));
        }
    }
}

/// Standard SSH arguments enforcing BatchMode, ControlMaster and an 8 s connect
/// timeout. BatchMode makes 2FA/passphrase prompts fail fast instead of hanging.
///
/// The destination always follows `--`, so ssh can never read it as an option
/// (an alias or host such as `-oProxyCommand=...` would otherwise run a local
/// command). Everything after the destination is the remote command.
pub fn standard_ssh_args(target: &SshTarget) -> Vec<String> {
    let mut args = ssh_option_args(target);
    push_destination(&mut args, target);
    args
}

/// Ends ssh's options with `--` and appends the destination.
fn push_destination(args: &mut Vec<String>, target: &SshTarget) {
    args.push("--".to_string());
    args.push(target.destination.clone());
}

/// The options of [`standard_ssh_args`], without the destination.
fn ssh_option_args(target: &SshTarget) -> Vec<String> {
    let mut args = vec![
        "-o".to_string(),
        "BatchMode=yes".to_string(),
    ];
    #[cfg(not(target_os = "windows"))]
    {
        args.extend([
            "-o".to_string(),
            "ControlMaster=auto".to_string(),
            "-o".to_string(),
            "ControlPath=~/.coperceive/ssh-%C".to_string(),
            "-o".to_string(),
            "ControlPersist=10m".to_string(),
        ]);
    }
    #[cfg(target_os = "windows")]
    {
        args.extend([
            "-o".to_string(),
            "ControlMaster=no".to_string(),
        ]);
    }
    args.extend([
        "-o".to_string(),
        "ConnectTimeout=8".to_string(),
    ]);
    if let Some(port) = target.port {
        args.push("-p".to_string());
        args.push(port.to_string());
    }
    if let Some(jump) = &target.proxy_jump {
        if !jump.trim().is_empty() && jump != "none" {
            args.push("-J".to_string());
            args.push(jump.clone());
        }
    }
    args
}

/// Builds the argument list for executing a remote command over SSH.
pub fn build_ssh_command(alias: &str, remote_cmd: &str) -> Vec<String> {
    build_ssh_command_for(&SshTarget::alias(alias), remote_cmd)
}

pub fn build_ssh_command_for(target: &SshTarget, remote_cmd: &str) -> Vec<String> {
    let mut args = standard_ssh_args(target);
    args.push(remote_cmd.to_string());
    args
}

/// Builds the argument list for establishing an SSH local port-forwarding tunnel.
/// Uses `-N` to forward ports without allocating a remote pseudo-terminal or running a shell.
pub fn build_ssh_tunnel_command(
    alias: &str,
    local_port: u16,
    remote_host: &str,
    remote_port: u16,
) -> Vec<String> {
    let target = SshTarget::alias(alias);
    let mut args = ssh_option_args(&target);
    // Options must come before `--`; after the destination they would be the
    // remote command.
    args.push("-N".to_string());
    args.push("-L".to_string());
    args.push(format!("127.0.0.1:{}:{}:{}", local_port, remote_host, remote_port));
    push_destination(&mut args, &target);
    args
}

/// Classifies stderr output from an SSH process exit.
pub fn classify_ssh_error(stderr: &str) -> SshErrorKind {
    let lower = stderr.to_lowercase();
    if lower.contains("permission denied (publickey")
        || lower.contains("permission denied")
        || lower.contains("passphrase")
        || lower.contains("sign_and_send_pubkey: signing failed")
        || lower.contains("no such identity")
    {
        SshErrorKind::PublicKeyAuthRequired(stderr.trim().to_string())
    } else if lower.contains("no route to host")
        || lower.contains("could not resolve hostname")
        || lower.contains("connection timed out")
        || lower.contains("network is unreachable")
        || lower.contains("operation timed out")
        || lower.contains("connection refused")
        || lower.contains("connection reset")
        || lower.contains("host is down")
    {
        SshErrorKind::EduVpnOrNetworkUnreachable(stderr.trim().to_string())
    } else if lower.contains("host key verification failed")
        || lower.contains("remote host identification has changed")
    {
        SshErrorKind::HostKeyMismatch(stderr.trim().to_string())
    } else {
        SshErrorKind::Other(stderr.trim().to_string())
    }
}

/// Result of a bounded local ssh invocation.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CommandResult {
    pub success: bool,
    pub stdout: String,
    pub stderr: String,
}

/// Runs `ssh <target> <remote_cmd>` with a hard local timeout.
///
/// The timeout bounds the whole login-node interaction, so a slow or hanging
/// cluster cannot stall the app. The child is killed on expiry.
pub fn run_ssh_command(
    ssh_bin: &str,
    target: &SshTarget,
    remote_cmd: &str,
    timeout: Duration,
    stdin: Option<&str>,
) -> std::io::Result<CommandResult> {
    run_local_command(
        ssh_bin,
        &build_ssh_command_for(target, remote_cmd),
        timeout,
        stdin,
    )
}

/// Runs `ssh -G <alias>` to read effective host settings locally. This never
/// contacts the cluster and never prints key material.
///
/// An alias starting with '-' is refused before ssh runs: ssh would read it as
/// an option.
pub fn run_ssh_g(
    ssh_bin: &str,
    alias: &str,
    timeout: Duration,
) -> std::io::Result<CommandResult> {
    if alias.trim_start().starts_with('-') {
        return Err(std::io::Error::new(
            std::io::ErrorKind::InvalidInput,
            format!("the SSH host name {alias:?} may not start with '-'"),
        ));
    }
    run_local_command(
        ssh_bin,
        &["-G".to_string(), alias.to_string()],
        timeout,
        None,
    )
}

/// The words of a command stopped by its time limit, as [`run_local_command`] (and so every
/// [`crate::slurm_adapter::RemoteRunner::run`] over SSH) reports it. A caller compares an
/// error with it to tell a timeout from other failures.
pub fn no_answer_within(timeout: Duration) -> String {
    format!(
        "The cluster did not answer within {} seconds.",
        timeout.as_secs()
    )
}

/// Runs a local command with a hard timeout and optional stdin.
pub fn run_local_command(
    bin: &str,
    args: &[String],
    timeout: Duration,
    stdin: Option<&str>,
) -> std::io::Result<CommandResult> {
    ensure_control_dir();
    // spawn-guard: allowed (the ssh binary, not the bundled interpreter)
    let mut child = crate::platform::create_command(bin)
        .args(args)
        .stdin(if stdin.is_some() {
            Stdio::piped()
        } else {
            Stdio::null()
        })
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()?;

    if let Some(input) = stdin {
        if let Some(mut pipe) = child.stdin.take() {
            pipe.write_all(input.as_bytes())?;
            // Dropping the pipe sends EOF, which sbatch needs to run.
        }
    }

    let deadline = Instant::now() + timeout;
    loop {
        match child.try_wait()? {
            Some(_status) => break,
            None => {
                if Instant::now() >= deadline {
                    let _ = child.kill();
                    let _ = child.wait();
                    return Err(std::io::Error::new(
                        std::io::ErrorKind::TimedOut,
                        no_answer_within(timeout),
                    ));
                }
                std::thread::sleep(Duration::from_millis(25));
            }
        }
    }

    let output = child.wait_with_output()?;
    Ok(CommandResult {
        success: output.status.success(),
        stdout: String::from_utf8_lossy(&output.stdout).to_string(),
        stderr: String::from_utf8_lossy(&output.stderr).to_string(),
    })
}

/// Most stdout one streamed command may send. Far above any document the app
/// asks for (an index lists at most 5000 scenes, a listing at most 1000
/// entries); it only bounds memory if a command misbehaves.
pub const STREAM_STDOUT_LIMIT: usize = 64 * 1024 * 1024;

/// How much of stderr a streamed command keeps (the rest is read and dropped,
/// so the command never blocks on a full pipe).
const STREAM_STDERR_KEEP: usize = 64 * 1024;

/// How often the owner of a streamed command checks its cancel flag and limits.
const STREAM_POLL: Duration = Duration::from_millis(25);

/// The time limits of one streamed command; see [`run_local_streaming`].
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct StreamLimits {
    /// From the start until the first stdout line the caller counts (its
    /// `on_line` returned true): SSH, the login shell and the remote program's
    /// start-up. A line the caller does not count, such as a login-shell
    /// banner, does not end it.
    pub first_line: Duration,
    /// Between two counted stdout lines once the first one arrived.
    pub idle: Duration,
    /// The whole command, however often it prints.
    pub total: Duration,
    /// Most stdout bytes kept; past it the command is stopped.
    pub max_stdout: usize,
}

impl StreamLimits {
    pub const fn new(first_line: Duration, idle: Duration, total: Duration) -> Self {
        Self {
            first_line,
            idle,
            total,
            max_stdout: STREAM_STDOUT_LIMIT,
        }
    }

    /// One wall clock, for a command that prints nothing until it ends (the
    /// same bound as [`run_local_command`]'s timeout).
    pub const fn wall(timeout: Duration) -> Self {
        Self::new(timeout, timeout, timeout)
    }
}

/// Why a streamed command did not finish. The limits carry their duration so
/// callers can name it in their own words.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum StreamError {
    /// No counted stdout line within [`StreamLimits::first_line`].
    FirstLine(Duration),
    /// No counted stdout line for [`StreamLimits::idle`] after the first one.
    Idle(Duration),
    /// The command ran past [`StreamLimits::total`].
    Total(Duration),
    /// The cancel flag was set.
    Cancelled,
    /// More stdout than [`StreamLimits::max_stdout`].
    TooLarge(usize),
    /// The command could not run (spawn or wait failed), or a runner's own error.
    Failed(String),
}

impl StreamError {
    /// True when the command was stopped by a limit or by the user rather than
    /// failing on its own: asking the server anything more cannot explain it.
    pub fn is_stop(&self) -> bool {
        !matches!(self, StreamError::Failed(_))
    }
}

/// `n s` for whole seconds, else one decimal (the tests use short limits).
pub fn seconds_text(duration: Duration) -> String {
    if duration.subsec_millis() == 0 {
        format!("{} s", duration.as_secs())
    } else {
        format!("{:.1} s", duration.as_secs_f64())
    }
}

impl std::fmt::Display for StreamError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            // The same words run_local_command uses for its timeout.
            StreamError::FirstLine(limit) => f.write_str(&no_answer_within(*limit)),
            StreamError::Idle(limit) => write!(
                f,
                "The cluster stopped answering for {}.",
                seconds_text(*limit)
            ),
            StreamError::Total(limit) => write!(
                f,
                "The cluster command ran longer than {} and was stopped.",
                seconds_text(*limit)
            ),
            StreamError::Cancelled => write!(f, "Stopped."),
            StreamError::TooLarge(limit) => write!(
                f,
                "The cluster sent more than {} MiB, so the command was stopped.",
                limit / (1024 * 1024)
            ),
            StreamError::Failed(message) => write!(f, "{message}"),
        }
    }
}

impl std::error::Error for StreamError {}

/// Which pipe of a streamed command a line came from ([`run_local_streaming_pipes`]).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Pipe {
    Stdout,
    Stderr,
}

/// The most of one stderr line [`run_local_streaming_pipes`] hands over; the rest
/// of a longer line is dropped there (the kept stderr is not affected).
const STREAM_STDERR_LINE: usize = 8 * 1024;

/// What a streamed command's reader threads hand to the thread that owns it.
enum Piece {
    Line(Vec<u8>),
    ErrLine(Vec<u8>),
    StdoutEnd,
    TooLarge,
    StderrEnd(String),
}

/// Runs `bin args…` for a long login-node command that prints progress lines.
///
/// Unlike [`run_local_command`], which keeps one wall clock and reads the pipes
/// only after the child exits, this:
/// - drains stdout and stderr on reader threads while the command runs, so a
///   large reply never stalls the child on a full pipe;
/// - hands each stdout line to `on_line` as it arrives (on this thread);
///   `on_line` returns whether the line counts for the limits: a progress
///   reader counts only its progress events, so a login-shell line printed
///   before the program started neither ends `first_line` nor resets `idle`,
///   and a wall-clock caller counts every line;
/// - stops the child when no counted line arrived within `limits.first_line`,
///   when no counted line arrived for `limits.idle` after that, at
///   `limits.total`, or when `cancel` is set (checked every 25 ms).
///
/// A stopped command's reader threads are not joined: a process the child
/// started can keep the pipe open after the kill, and waiting for it would
/// defeat the limit. They end when the pipe closes.
pub fn run_local_streaming(
    bin: &str,
    args: &[String],
    limits: StreamLimits,
    cancel: &AtomicBool,
    on_line: &mut dyn FnMut(&str) -> bool,
) -> Result<CommandResult, StreamError> {
    stream_local(bin, args, limits, cancel, false, &mut |pipe, line| {
        pipe == Pipe::Stdout && on_line(line)
    })
    .map(|(result, _)| result)
}

/// [`run_local_streaming`] that also hands each stderr line to `on_line` as it
/// arrives, with the pipe it came from: `git` and `pip` write much of what they
/// say to stderr. `on_line` answers whether the line counts for the limits, for
/// both pipes alike. The result is the same as [`run_local_streaming`]'s (stdout
/// whole, the first 64 KiB of stderr).
pub fn run_local_streaming_pipes(
    bin: &str,
    args: &[String],
    limits: StreamLimits,
    cancel: &AtomicBool,
    on_line: &mut dyn FnMut(Pipe, &str) -> bool,
) -> Result<CommandResult, StreamError> {
    run_local_streaming_code(bin, args, limits, cancel, on_line).map(|(result, _)| result)
}

/// [`run_local_streaming_pipes`] that also returns the exit code (None when a signal ended the
/// command). For ssh it is the remote command's own code, or 255 when ssh itself failed or lost
/// the connection.
pub fn run_local_streaming_code(
    bin: &str,
    args: &[String],
    limits: StreamLimits,
    cancel: &AtomicBool,
    on_line: &mut dyn FnMut(Pipe, &str) -> bool,
) -> Result<(CommandResult, Option<i32>), StreamError> {
    stream_local(bin, args, limits, cancel, true, on_line)
}

fn stream_local(
    bin: &str,
    args: &[String],
    limits: StreamLimits,
    cancel: &AtomicBool,
    stderr_lines: bool,
    on_line: &mut dyn FnMut(Pipe, &str) -> bool,
) -> Result<(CommandResult, Option<i32>), StreamError> {
    if cancel.load(Ordering::SeqCst) {
        return Err(StreamError::Cancelled);
    }
    ensure_control_dir();
    // spawn-guard: allowed (the ssh binary, not the bundled interpreter)
    let mut command = crate::platform::create_command(bin);
    command.args(args);
    stream_command(command, limits, cancel, stderr_lines, on_line)
}

/// [`run_local_streaming`] for a command the caller built, with the same
/// limits, cancel flag and line handler. The local scene check runs the bundled
/// Python this way (its command comes from `platform::python_command`). Only
/// stdout lines reach `on_line`, as in [`run_local_streaming`].
pub fn run_command_streaming(
    command: std::process::Command,
    limits: StreamLimits,
    cancel: &AtomicBool,
    on_line: &mut dyn FnMut(&str) -> bool,
) -> Result<CommandResult, StreamError> {
    stream_command(command, limits, cancel, false, &mut |pipe, line| {
        pipe == Pipe::Stdout && on_line(line)
    })
    .map(|(result, _)| result)
}

/// The streaming loop behind every function above: `stderr_lines` says whether
/// stderr lines reach `on_line` too, each with its pipe. Returns the exit code too.
fn stream_command(
    mut command: std::process::Command,
    limits: StreamLimits,
    cancel: &AtomicBool,
    stderr_lines: bool,
    on_line: &mut dyn FnMut(Pipe, &str) -> bool,
) -> Result<(CommandResult, Option<i32>), StreamError> {
    if cancel.load(Ordering::SeqCst) {
        return Err(StreamError::Cancelled);
    }
    let mut child = command
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|error| StreamError::Failed(error.to_string()))?;
    let started = Instant::now();
    let (sender, receiver) = mpsc::channel::<Piece>();

    let stdout = child.stdout.take();
    let stderr = child.stderr.take();
    let max_stdout = limits.max_stdout;
    let out_sender = sender.clone();
    std::thread::spawn(move || {
        let Some(pipe) = stdout else {
            let _ = out_sender.send(Piece::StdoutEnd);
            return;
        };
        let mut reader = BufReader::new(pipe);
        let mut used = 0usize;
        loop {
            let mut line = Vec::new();
            // One byte past the limit is enough to know it was passed.
            let budget = (max_stdout + 1).saturating_sub(used) as u64;
            match (&mut reader).take(budget).read_until(b'\n', &mut line) {
                Ok(0) | Err(_) => {
                    let _ = out_sender.send(Piece::StdoutEnd);
                    return;
                }
                Ok(read) => {
                    used += read;
                    if used > max_stdout {
                        let _ = out_sender.send(Piece::TooLarge);
                        return;
                    }
                    if out_sender.send(Piece::Line(line)).is_err() {
                        return;
                    }
                }
            }
        }
    });
    std::thread::spawn(move || {
        let mut kept = Vec::new();
        let mut line = Vec::new();
        if let Some(mut pipe) = stderr {
            let mut chunk = [0u8; 8 * 1024];
            loop {
                match pipe.read(&mut chunk) {
                    Ok(0) | Err(_) => break,
                    Ok(read) => {
                        let room = STREAM_STDERR_KEEP.saturating_sub(kept.len());
                        kept.extend_from_slice(&chunk[..read.min(room)]);
                        if !stderr_lines {
                            continue;
                        }
                        for &byte in &chunk[..read] {
                            if byte == b'\n' {
                                let _ = sender.send(Piece::ErrLine(std::mem::take(&mut line)));
                            } else if line.len() < STREAM_STDERR_LINE {
                                line.push(byte);
                            }
                        }
                    }
                }
            }
        }
        if !line.is_empty() {
            let _ = sender.send(Piece::ErrLine(line));
        }
        let _ = sender.send(Piece::StderrEnd(String::from_utf8_lossy(&kept).to_string()));
    });

    let stop = |child: &mut std::process::Child| {
        let _ = child.kill();
        let _ = child.wait();
    };
    let mut stdout_text = String::new();
    let mut stdout_open = true;
    let mut stderr_text: Option<String> = None;
    let mut last_line: Option<Instant> = None;
    let mut status: Option<std::process::ExitStatus> = None;
    loop {
        let mut pieces = Vec::new();
        match receiver.recv_timeout(STREAM_POLL) {
            Ok(piece) => pieces.push(piece),
            Err(mpsc::RecvTimeoutError::Timeout) => {}
            // Both readers are done; wait for the child without spinning.
            Err(mpsc::RecvTimeoutError::Disconnected) => std::thread::sleep(STREAM_POLL),
        }
        pieces.extend(receiver.try_iter());
        for piece in pieces {
            match piece {
                Piece::Line(bytes) => {
                    let text = String::from_utf8_lossy(&bytes);
                    if on_line(Pipe::Stdout, text.trim_end_matches(['\n', '\r'])) {
                        last_line = Some(Instant::now());
                    }
                    stdout_text.push_str(&text);
                }
                Piece::ErrLine(bytes) => {
                    let text = String::from_utf8_lossy(&bytes);
                    if on_line(Pipe::Stderr, text.trim_end_matches('\r')) {
                        last_line = Some(Instant::now());
                    }
                }
                Piece::StdoutEnd => stdout_open = false,
                Piece::TooLarge => {
                    stop(&mut child);
                    return Err(StreamError::TooLarge(max_stdout));
                }
                Piece::StderrEnd(text) => stderr_text = Some(text),
            }
        }
        if status.is_none() {
            match child.try_wait() {
                Ok(done) => status = done,
                Err(error) => {
                    stop(&mut child);
                    return Err(StreamError::Failed(error.to_string()));
                }
            }
        }
        if let (Some(done), false, Some(stderr)) = (status, stdout_open, stderr_text.as_ref()) {
            let result = CommandResult {
                success: done.success(),
                stdout: stdout_text,
                stderr: stderr.clone(),
            };
            return Ok((result, done.code()));
        }
        if cancel.load(Ordering::SeqCst) {
            stop(&mut child);
            return Err(StreamError::Cancelled);
        }
        let now = Instant::now();
        match last_line {
            None if now.duration_since(started) >= limits.first_line => {
                stop(&mut child);
                return Err(StreamError::FirstLine(limits.first_line));
            }
            Some(at) if now.duration_since(at) >= limits.idle => {
                stop(&mut child);
                return Err(StreamError::Idle(limits.idle));
            }
            _ => {}
        }
        if now.duration_since(started) >= limits.total {
            stop(&mut child);
            return Err(StreamError::Total(limits.total));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_classify_public_key_denied() {
        let err = classify_ssh_error(
            "alice@cluster-login: Permission denied (publickey,gssapi-keyex,gssapi-with-mic).",
        );
        match &err {
            SshErrorKind::PublicKeyAuthRequired(msg) => {
                assert!(msg.contains("Permission denied"));
                let formatted = format!("{}", err);
                assert!(formatted.contains("ssh-add"));

                assert!(formatted.contains("did not accept your SSH key"));
            }
            other => panic!("expected PublicKeyAuthRequired, got {:?}", other),
        }
    }

    #[test]
    fn test_classify_eduvpn_unreachable() {
        let cases = [
            "ssh: connect to host cluster.example.org port 22: No route to host",
            "ssh: Could not resolve hostname cluster-a: Name or service not known",
            "ssh: connect to host cluster.example.org port 22: Connection timed out",
            "ssh: connect to host 192.0.2.10 port 22: Network is unreachable",
        ];
        for case in cases {
            let err = classify_ssh_error(case);
            match err {
                SshErrorKind::EduVpnOrNetworkUnreachable(_) => {
                    let formatted = format!("{}", err);
                    assert!(
                        formatted.contains("VPN"),
                        "plain-language hint must mention the VPN: {formatted}"
                    );
                }
                other => panic!(
                    "expected EduVpnOrNetworkUnreachable for {:?}, got {:?}",
                    case, other
                ),
            }
        }
    }

    #[test]
    fn test_build_ssh_command_flags() {
        let args = build_ssh_command("cluster-a", "coperceive --version");
        assert!(args.contains(&"BatchMode=yes".to_string()));
        assert!(args.contains(&"ConnectTimeout=8".to_string()));
        assert_eq!(args.last(), Some(&"coperceive --version".to_string()));
    }

    #[test]
    fn test_build_ssh_command_for_typed_host_with_port_and_jump() {
        let target = SshTarget {
            destination: "alice@cluster.example.org".to_string(),
            port: Some(2222),
            proxy_jump: Some("jump.example.org".to_string()),
        };
        let args = build_ssh_command_for(&target, "true");
        assert!(args.contains(&"-p".to_string()));
        assert!(args.contains(&"2222".to_string()));
        assert!(args.contains(&"-J".to_string()));
        assert!(args.contains(&"jump.example.org".to_string()));
        assert_eq!(args.last(), Some(&"true".to_string()));
    }

    #[test]
    fn test_build_ssh_tunnel_command_flags() {
        let args = build_ssh_tunnel_command("cluster-a", 49152, "10.20.240.48", 8731);
        assert!(args.contains(&"-N".to_string()));
        assert!(args.contains(&"-L".to_string()));
        assert!(args.contains(&"127.0.0.1:49152:10.20.240.48:8731".to_string()));
    }

    #[test]
    fn test_shell_quote_handles_spaces_quotes_and_semicolons() {
        assert_eq!(shell_quote("plain"), "plain");
        assert_eq!(shell_quote("/tmp/a b"), "'/tmp/a b'");
        assert_eq!(shell_quote("it's"), "'it'\\''s'");
        assert_eq!(shell_quote("x; touch /tmp/x"), "'x; touch /tmp/x'");
        assert_eq!(
            shell_quote("/data/weird name/\"quoted\"; touch /tmp/x"),
            "'/data/weird name/\"quoted\"; touch /tmp/x'"
        );
    }

    #[test]
    fn test_quote_remote_argv_keeps_each_argument_whole() {
        let argv = vec![
            "coperceive".to_string(),
            "remote".to_string(),
            "start".to_string(),
            "--root".to_string(),
            "/data/my scenes; touch /tmp/x".to_string(),
        ];
        let line = quote_remote_argv(&argv);
        assert_eq!(
            line,
            "coperceive remote start --root '/data/my scenes; touch /tmp/x'"
        );
    }

    /// Index of the `--` that ends ssh's options, which must come right before
    /// the destination.
    fn end_of_options(args: &[String], destination: &str) -> usize {
        let at = args
            .iter()
            .position(|arg| arg == "--")
            .unwrap_or_else(|| panic!("no '--' before the destination: {args:?}"));
        assert_eq!(args.get(at + 1).map(String::as_str), Some(destination), "{args:?}");
        at
    }

    #[test]
    fn the_destination_follows_double_dash_so_ssh_never_reads_it_as_an_option() {
        let hostile = "-oProxyCommand=touch /tmp/coperceive-marker";
        let target = SshTarget {
            destination: hostile.to_string(),
            port: Some(2222),
            proxy_jump: Some("jump.example.org".to_string()),
        };
        let args = build_ssh_command_for(&target, "true");
        let at = end_of_options(&args, hostile);
        assert_eq!(args.len(), at + 3, "only the remote command follows: {args:?}");
        assert_eq!(args.last().map(String::as_str), Some("true"));
        for option in ["BatchMode=yes", "ConnectTimeout=8", "-p", "-J"] {
            let index = args.iter().position(|arg| arg == option).expect(option);
            assert!(index < at, "{option} must come before '--': {args:?}");
        }

        let plain = build_ssh_command("cluster-a", "coperceive --version");
        let at = end_of_options(&plain, "cluster-a");
        assert_eq!(plain[at + 2], "coperceive --version");
    }

    #[test]
    fn the_tunnel_options_come_before_double_dash() {
        let args = build_ssh_tunnel_command("cluster-a", 49152, "10.20.240.48", 8731);
        let at = end_of_options(&args, "cluster-a");
        assert_eq!(args.len(), at + 2, "nothing follows the alias: {args:?}");
        let n = args.iter().position(|arg| arg == "-N").expect("-N");
        assert_eq!(args[n + 1], "-L", "-N -L stay together: {args:?}");
        assert_eq!(args[n + 2], "127.0.0.1:49152:10.20.240.48:8731");
        assert!(n < at, "{args:?}");
    }

    #[test]
    fn ssh_g_refuses_an_alias_that_looks_like_an_option() {
        // A missing binary proves nothing was spawned: spawning would fail with
        // NotFound, the guard fails with InvalidInput first.
        let error = run_ssh_g(
            "/nonexistent/coperceive-test-ssh",
            "-oProxyCommand=touch /tmp/coperceive-marker",
            Duration::from_secs(1),
        )
        .expect_err("option-like alias");
        assert_eq!(error.kind(), std::io::ErrorKind::InvalidInput, "{error}");
        let error = run_ssh_g(
            "/nonexistent/coperceive-test-ssh",
            "cluster-a",
            Duration::from_secs(1),
        )
        .expect_err("missing binary");
        assert_eq!(error.kind(), std::io::ErrorKind::NotFound, "{error}");
    }

    /// The real OpenSSH client, without connecting (`-G` prints the resolved
    /// configuration and exits; `-F /dev/null` ignores every config file).
    #[test]
    #[cfg(unix)]
    fn openssh_accepts_double_dash_before_the_destination() {
        let run = |target: &SshTarget| {
            let mut args = vec!["-G".to_string(), "-F".to_string(), "/dev/null".to_string()];
            args.extend(build_ssh_command_for(target, "true"));
            std::process::Command::new("ssh").args(&args).output()
        };
        let plain = SshTarget {
            destination: "alice@cluster.example.org".to_string(),
            port: Some(2222),
            proxy_jump: Some("jump.example.org".to_string()),
        };
        let output = match run(&plain) {
            Ok(output) => output,
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
                eprintln!("ssh is not installed; skipping the OpenSSH argv check");
                return;
            }
            Err(error) => panic!("could not run ssh -G: {error}"),
        };
        let config = String::from_utf8_lossy(&output.stdout);
        assert!(output.status.success(), "{config}");
        for line in [
            "hostname cluster.example.org",
            "user alice",
            "port 2222",
            "proxyjump jump.example.org",
            "batchmode yes",
            "connecttimeout 8",
        ] {
            assert!(config.lines().any(|have| have == line), "{line}: {config}");
        }

        let hostile = SshTarget::alias("-oProxyCommand=touch /nonexistent/coperceive-marker");
        let output = run(&hostile).expect("ssh -G");
        let config = String::from_utf8_lossy(&output.stdout);
        assert!(
            !config.contains("proxycommand touch"),
            "the destination was read as an option: {config}"
        );
    }

    #[test]
    #[cfg(unix)]
    fn test_run_local_command_returns_timed_out_error() {
        let err = run_local_command(
            "sleep",
            &["30".to_string()],
            Duration::from_millis(150),
            None,
        )
        .expect_err("must time out");
        assert_eq!(err.kind(), std::io::ErrorKind::TimedOut);
    }

    /// Runs `script` with the real streaming function and `/bin/sh` as the binary.
    #[cfg(unix)]
    fn stream_sh(
        script: &str,
        limits: StreamLimits,
        cancel: &AtomicBool,
    ) -> (Result<CommandResult, StreamError>, Vec<String>, Duration) {
        let mut lines = Vec::new();
        let started = Instant::now();
        let result = run_local_streaming(
            "/bin/sh",
            &["-c".to_string(), script.to_string()],
            limits,
            cancel,
            &mut |line| {
                lines.push(line.to_string());
                true
            },
        );
        (result, lines, started.elapsed())
    }

    /// [`stream_sh`] counting only lines that start with `{`, as the progress
    /// readers count only progress events; every line is still handed over.
    #[cfg(unix)]
    fn stream_sh_counting_braces(
        script: &str,
        limits: StreamLimits,
    ) -> (Result<CommandResult, StreamError>, Vec<String>, Duration) {
        let cancel = AtomicBool::new(false);
        let mut lines = Vec::new();
        let started = Instant::now();
        let result = run_local_streaming(
            "/bin/sh",
            &["-c".to_string(), script.to_string()],
            limits,
            &cancel,
            &mut |line| {
                lines.push(line.to_string());
                line.starts_with('{')
            },
        );
        (result, lines, started.elapsed())
    }

    #[cfg(unix)]
    fn ms(millis: u64) -> Duration {
        Duration::from_millis(millis)
    }

    #[test]
    #[cfg(unix)]
    fn streaming_hands_over_each_line_and_the_whole_stdout() {
        let cancel = AtomicBool::new(false);
        let (result, lines, _) = stream_sh(
            "echo one; echo two >&2; printf 'three'; exit 3",
            StreamLimits::wall(Duration::from_secs(10)),
            &cancel,
        );
        let result = result.expect("ran");
        assert!(!result.success);
        assert_eq!(lines, ["one", "three"]);
        assert_eq!(result.stdout, "one\nthree");
        assert_eq!(result.stderr.trim(), "two");
    }

    /// A command the caller built goes through the same loop as
    /// [`run_local_streaming`]: only stdout lines reach the handler, and the
    /// result keeps stderr whole.
    #[test]
    #[cfg(unix)]
    fn streaming_a_built_command_hands_over_stdout_lines_only() {
        let cancel = AtomicBool::new(false);
        let mut command = std::process::Command::new("/bin/sh");
        command.args(["-c", "echo one; echo two >&2; printf 'three'; exit 3"]);
        let mut lines = Vec::new();
        let result = run_command_streaming(
            command,
            StreamLimits::wall(Duration::from_secs(10)),
            &cancel,
            &mut |line| {
                lines.push(line.to_string());
                true
            },
        )
        .expect("ran");
        assert!(!result.success);
        assert_eq!(lines, ["one", "three"]);
        assert_eq!(result.stdout, "one\nthree");
        assert_eq!(result.stderr.trim(), "two");
    }

    /// [`run_local_streaming_pipes`] on `script` under `/bin/sh`: the lines of
    /// each pipe, in the order they came.
    #[cfg(unix)]
    fn stream_sh_pipes(
        script: &str,
        limits: StreamLimits,
    ) -> (Result<CommandResult, StreamError>, Vec<String>, Vec<String>) {
        let cancel = AtomicBool::new(false);
        let (mut out, mut err) = (Vec::new(), Vec::new());
        let result = run_local_streaming_pipes(
            "/bin/sh",
            &["-c".to_string(), script.to_string()],
            limits,
            &cancel,
            &mut |pipe, line| {
                match pipe {
                    Pipe::Stdout => out.push(line.to_string()),
                    Pipe::Stderr => err.push(line.to_string()),
                }
                true
            },
        );
        (result, out, err)
    }

    #[test]
    #[cfg(unix)]
    fn streaming_pipes_hands_over_stderr_lines_and_keeps_the_same_result() {
        let (result, out, err) = stream_sh_pipes(
            "echo one; echo two >&2; printf 'three\\r\\nfour' >&2; exit 3",
            StreamLimits::wall(Duration::from_secs(10)),
        );
        let result = result.expect("ran");
        assert!(!result.success);
        assert_eq!(out, ["one"]);
        assert_eq!(err, ["two", "three", "four"]);
        assert_eq!(result.stdout, "one\n");
        assert_eq!(result.stderr, "two\nthree\r\nfour");
    }

    #[test]
    #[cfg(unix)]
    fn streaming_pipes_stderr_lines_keep_a_command_alive_past_idle() {
        // Eight stderr lines 0.25 s apart and no stdout: 2 s in all, twice the idle limit.
        let limits = StreamLimits::new(
            Duration::from_secs(10),
            Duration::from_secs(1),
            Duration::from_secs(20),
        );
        let (result, out, err) = stream_sh_pipes(
            "i=0; while [ $i -lt 8 ]; do i=$((i + 1)); echo line$i >&2; sleep 0.25; done",
            limits,
        );
        assert!(
            result
                .expect("a command that only writes to stderr finishes")
                .success
        );
        assert!(out.is_empty());
        assert_eq!(err.len(), 8, "{err:?}");
    }

    #[test]
    #[cfg(unix)]
    fn streaming_progress_lines_keep_a_long_command_alive_past_idle() {
        // Eight lines 0.25 s apart: 2 s in all, twice the idle limit.
        let cancel = AtomicBool::new(false);
        let limits = StreamLimits::new(Duration::from_secs(10), Duration::from_secs(1), Duration::from_secs(20));
        let (result, lines, elapsed) = stream_sh(
            "i=0; while [ $i -lt 8 ]; do i=$((i + 1)); echo line$i; sleep 0.25; done",
            limits,
            &cancel,
        );
        assert!(result.expect("chatty command finishes").success);
        assert_eq!(lines.len(), 8, "{lines:?}");
        assert!(elapsed > limits.idle, "{elapsed:?}");
    }

    #[test]
    #[cfg(unix)]
    fn streaming_silence_after_the_first_line_stops_at_idle() {
        let cancel = AtomicBool::new(false);
        let (result, lines, elapsed) = stream_sh(
            "echo started; sleep 30",
            StreamLimits::new(Duration::from_secs(10), ms(300), Duration::from_secs(20)),
            &cancel,
        );
        assert_eq!(result.expect_err("idle"), StreamError::Idle(ms(300)));
        assert_eq!(lines, ["started"]);
        assert!(elapsed < Duration::from_secs(5), "{elapsed:?}");
    }

    #[test]
    #[cfg(unix)]
    fn streaming_without_a_first_line_stops_at_first_line() {
        let cancel = AtomicBool::new(false);
        let (result, lines, elapsed) = stream_sh(
            "sleep 30",
            StreamLimits::new(ms(200), Duration::from_secs(10), Duration::from_secs(20)),
            &cancel,
        );
        let error = result.expect_err("first line");
        assert_eq!(error, StreamError::FirstLine(ms(200)));
        assert!(error.is_stop());
        assert!(lines.is_empty());
        assert!(elapsed < Duration::from_secs(5), "{elapsed:?}");
    }

    #[test]
    #[cfg(unix)]
    fn a_line_the_caller_does_not_count_keeps_the_first_line_allowance() {
        // A login-shell banner, then the program's first progress line 0.5 s
        // later: past the 200 ms idle limit but within the 2 s start-up
        // allowance, which the banner must not end.
        let limits = StreamLimits::new(Duration::from_secs(2), ms(200), Duration::from_secs(20));
        let (result, lines, _) = stream_sh_counting_braces(
            r#"echo noise; sleep 0.5; echo '{"schema":"coperceive-progress-1","event":"started"}'"#,
            limits,
        );
        let result = result.expect("the banner does not start the idle clock");
        assert!(result.success);
        assert_eq!(lines.len(), 2, "{lines:?}");
        assert_eq!(lines[0], "noise");
        assert_eq!(result.stdout.lines().next(), Some("noise"));

        // Uncounted lines alone never start the command: the start-up limit
        // ends it, not the idle one.
        let (result, lines, elapsed) = stream_sh_counting_braces(
            "echo noise; sleep 0.1; echo more noise; exec sleep 30",
            StreamLimits::new(ms(600), ms(200), Duration::from_secs(20)),
        );
        assert_eq!(result.expect_err("first line"), StreamError::FirstLine(ms(600)));
        assert_eq!(lines, ["noise", "more noise"]);
        assert!(elapsed >= ms(600), "{elapsed:?}");
        assert!(elapsed < Duration::from_secs(5), "{elapsed:?}");

        // Once a counted line arrived, uncounted lines do not keep it alive.
        let (result, _, elapsed) = stream_sh_counting_braces(
            "echo '{}'; i=0; while [ $i -lt 40 ]; do i=$((i + 1)); echo noise; sleep 0.05; done",
            StreamLimits::new(Duration::from_secs(10), ms(300), Duration::from_secs(20)),
        );
        assert_eq!(result.expect_err("idle"), StreamError::Idle(ms(300)));
        assert!(elapsed < Duration::from_secs(2), "{elapsed:?}");
    }

    #[test]
    #[cfg(unix)]
    fn streaming_a_chatty_command_still_stops_at_the_total_cap() {
        let cancel = AtomicBool::new(false);
        let (result, lines, elapsed) = stream_sh(
            "while :; do echo tick; sleep 0.05; done",
            StreamLimits::new(Duration::from_secs(10), Duration::from_secs(10), ms(500)),
            &cancel,
        );
        assert_eq!(result.expect_err("total"), StreamError::Total(ms(500)));
        assert!(!lines.is_empty());
        assert!(elapsed < Duration::from_secs(5), "{elapsed:?}");
    }

    #[test]
    #[cfg(unix)]
    fn streaming_cancel_kills_the_child() {
        let cancel = std::sync::Arc::new(AtomicBool::new(false));
        let setter = std::sync::Arc::clone(&cancel);
        let flip = std::thread::spawn(move || {
            std::thread::sleep(ms(200));
            setter.store(true, Ordering::SeqCst);
        });
        let (result, lines, elapsed) = stream_sh(
            "echo started; sleep 30",
            StreamLimits::wall(Duration::from_secs(20)),
            &cancel,
        );
        flip.join().expect("flag thread");
        assert_eq!(result.expect_err("cancelled"), StreamError::Cancelled);
        assert_eq!(lines, ["started"]);
        assert!(elapsed < Duration::from_secs(5), "{elapsed:?}");

        // A flag set before the start runs nothing.
        let (result, _, _) = stream_sh("echo never", StreamLimits::wall(Duration::from_secs(5)), &cancel);
        assert_eq!(result.expect_err("cancelled"), StreamError::Cancelled);
    }

    #[test]
    #[cfg(unix)]
    fn streaming_drains_a_large_reply_without_stalling() {
        // 300 KB on one line and 330 KB over 30,000 lines: both far past any pipe
        // buffer, which run_local_command would only read after the child exits.
        let cancel = AtomicBool::new(false);
        let (result, lines, _) = stream_sh(
            "head -c 300000 /dev/zero | tr '\\0' a",
            StreamLimits::wall(Duration::from_secs(20)),
            &cancel,
        );
        let result = result.expect("one long line");
        assert_eq!(result.stdout.len(), 300_000);
        assert_eq!(lines.len(), 1);

        let (result, lines, _) = stream_sh(
            "i=0; while [ $i -lt 30000 ]; do i=$((i + 1)); echo abcdefghij; done",
            StreamLimits::wall(Duration::from_secs(30)),
            &cancel,
        );
        let result = result.expect("many lines");
        assert_eq!(lines.len(), 30_000);
        assert_eq!(result.stdout.len(), 330_000);
    }

    #[test]
    #[cfg(unix)]
    fn streaming_stops_a_reply_over_the_limit() {
        let cancel = AtomicBool::new(false);
        let mut limits = StreamLimits::wall(Duration::from_secs(20));
        limits.max_stdout = 1000;
        let (result, _, _) = stream_sh("head -c 5000 /dev/zero | tr '\\0' a", limits, &cancel);
        assert_eq!(result.expect_err("too large"), StreamError::TooLarge(1000));
    }

    #[test]
    fn stream_errors_read_in_plain_words() {
        assert_eq!(
            StreamError::FirstLine(Duration::from_secs(120)).to_string(),
            "The cluster did not answer within 120 seconds."
        );
        assert_eq!(seconds_text(Duration::from_secs(30)), "30 s");
        assert_eq!(seconds_text(Duration::from_millis(300)), "0.3 s");
        assert!(!StreamError::Failed("ssh: not found".to_string()).is_stop());
        assert!(StreamError::Cancelled.is_stop());
    }

    #[test]
    fn module_probe_snippets_and_wrappers_obey_quoting_contract() {
        for snippet in [MODULE_PROBE_BASH, MODULE_PROBE_SH] {
            assert!(!snippet.contains('\''), "snippet must not contain single quotes: {snippet}");
            assert!(!snippet.contains("-lc"), "must not use login shell: {snippet}");
            assert!(!snippet.contains("MODULESHOME"), "must not rely on MODULESHOME: {snippet}");
        }
        assert!(MODULE_PROBE_BASH.contains("type -t module"));
        assert!(MODULE_PROBE_BASH.contains(r#"[ -f "$CAND" ] && [ -x "$CAND" ]"#));
        assert!(MODULE_PROBE_SH.contains(r#"[ ! -f "$MOD" ] || [ ! -x "$MOD" ]"#));

        const SAMPLE: &str =
            bash_or_sh_module_probe_script!("# coperceive-check:sample", "printf \"\\nMOD=%s\\n\" \"$MOD\"");
        assert!(SAMPLE.contains(MODULE_PROBE_BASH));
        assert!(SAMPLE.contains(MODULE_PROBE_SH));
        assert!(SAMPLE.starts_with("bash -c '# coperceive-check:sample\n"));
        assert!(SAMPLE.contains("|| sh -c '# coperceive-check:sample\n"));

        let runtime = bash_or_sh_module_script(
            "# coperceive-check:rt",
            "printf \"%s\\n\" \"$1\"",
            &shell_quote("a'b"),
            true,
        );
        assert!(runtime.starts_with("if command -v bash >/dev/null 2>&1; then bash -c '# coperceive-check:rt\n"));
        assert!(runtime.contains(MODULE_PROBE_BASH));
        assert!(runtime.contains(MODULE_PROBE_SH));
        assert!(runtime.contains("' bash 'a'\\''b'; else sh -c '# coperceive-check:rt\n"));
        assert!(runtime.ends_with("' sh 'a'\\''b'; fi"));
    }
}

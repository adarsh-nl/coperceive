// SPDX-License-Identifier: Apache-2.0
//! `coperceive remote scan` over the user's SSH connection.
//!
//! The scan is metadata only and runs on the cluster's login node, so the app
//! keeps it light: the Python command bounds the depth, the entries per folder,
//! the number of folders and the wall-clock time, and the UI shows when a bound
//! stopped it. This module only builds the argv, runs it over the same reused
//! SSH connection as the rest of the HPC workspace, and parses the JSON.
//!
//! Every value the user typed travels as its own argv element locally and is
//! POSIX-quoted for the one remote shell line SSH needs; nothing is ever
//! assembled into a local shell string.
//!
//! Browse lists one folder level at a time ([`list_folder`]): `remote scan
//! --shallow --progress-json` reads only the target folder and prints NDJSON
//! progress, so the app can tell a busy login node from a stuck folder, stop a
//! listing on Cancel, and keep every other folder usable.

use std::sync::atomic::Ordering;
use std::time::Duration;

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::hpc::ServerProfile;
use crate::slurm_adapter::{
    lacks_progress_flags, progress_document, progress_event, ProgressControl, RemoteRunner,
};
use crate::ssh::{
    classify_ssh_error, quote_remote_argv, run_ssh_command, seconds_text, SshTarget, StreamError,
    StreamLimits,
};

/// Limits mirrored from `coperceive.remote.scan`; kept in sync by
/// `tests/test_remote_scan.py` on the Python side and by the argv test here.
pub const DEFAULT_DEPTH: u32 = 2;
pub const MAX_DEPTH: u32 = 4;
pub const DEFAULT_TIMEOUT_S: f64 = 10.0;
pub const MAX_TIMEOUT_S: f64 = 30.0;
pub const DEFAULT_MAX_ENTRIES: u32 = 200;
pub const MAX_MAX_ENTRIES: u32 = 1000;
pub const DEFAULT_MAX_TOTAL: u32 = 2000;
pub const MAX_MAX_TOTAL: u32 = 10_000;

/// Slack on top of the scan's own budget for SSH setup, login shell and JSON
/// (the depth-limited [`run_scan`] only).
const SSH_OVERHEAD: Duration = Duration::from_secs(8);

/// Local limits of one Browse listing ([`list_folder`]).
///
/// - First line, 60 s: SSH plus Python start-up. On a loaded login node with
///   the environment on network storage, `coperceive --version`/`capabilities`
///   took 15-18 s and importing the dataset modules up to 45 s before any work
///   (measured 2026-12-04), so the old 18 s wall could not be met at all.
/// - Idle, 30 s: once started, the command prints a `loading` line every 5 s
///   while it imports, then `listing` and the result; 30 s of silence means a
///   stuck call (for example one slow network directory).
/// - Total, 120 s: login-node etiquette; a one-level listing should not hold a
///   shared login node longer, however often it prints.
pub const SCAN_STREAM_LIMITS: StreamLimits = StreamLimits::new(
    Duration::from_secs(60),
    Duration::from_secs(30),
    Duration::from_secs(120),
);

/// `remote scan --shallow` (one level, child counts unknown); see `coperceive capabilities`.
pub const SHALLOW_SCAN_CAPABILITY: &str = "remote-scan-shallow-1";
/// What [`list_folder`]'s first attempt needs: it sends `--shallow` and
/// `--progress-json` together. A kept probe that answered without either means
/// the plain `--depth 1` listing goes first
/// (`cluster_datasets::VersionCache::known_to_lack`).
pub const LISTING_CAPABILITIES: &[&str] =
    &[crate::cluster_datasets::PROGRESS_CAPABILITY, SHALLOW_SCAN_CAPABILITY];

/// One folder described by the scan; paths are relative to `root`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct FolderInfo {
    #[serde(default)]
    pub path: String,
    #[serde(default)]
    pub depth: u32,
    #[serde(default)]
    pub is_scene: bool,
    #[serde(default)]
    pub scene_id: Option<String>,
    #[serde(default)]
    pub dataset: bool,
    #[serde(default)]
    pub scene_count: u32,
    #[serde(default)]
    pub has_manifest: bool,
    #[serde(default)]
    pub has_complete: bool,
    #[serde(default)]
    pub subfolder_count: u32,
    #[serde(default)]
    pub file_count: u32,
    /// What the folder is ("OPV2V · train, test", "Griffin"), for the folders
    /// listed under the scanned path; absent from older coperceive builds.
    #[serde(default)]
    pub recognised: Option<String>,
    /// False for the children of a one-level (`--shallow`) listing: their
    /// `subfolder_count`, `file_count` and `scene_count` were not read. Older
    /// builds always counted, hence the default.
    #[serde(default = "counted_by_default")]
    pub counted: bool,
}

fn counted_by_default() -> bool {
    true
}

impl Default for FolderInfo {
    fn default() -> Self {
        Self {
            path: String::new(),
            depth: 0,
            is_scene: false,
            scene_id: None,
            dataset: false,
            scene_count: 0,
            has_manifest: false,
            has_complete: false,
            subfolder_count: 0,
            file_count: 0,
            recognised: None,
            counted: counted_by_default(),
        }
    }
}

/// One detected coperceive scene (a folder with `manifest.json` and `COMPLETE.json`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
pub struct SceneInfo {
    #[serde(default)]
    pub path: String,
    #[serde(default)]
    pub scene_id: String,
    #[serde(default)]
    pub folder_name: String,
}

/// A non-scene folder with at least one scene somewhere below it.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
pub struct DatasetInfo {
    #[serde(default)]
    pub path: String,
    #[serde(default)]
    pub scene_count: u32,
}

/// A directory entry the scan did not follow, and why (plain words from Python).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
pub struct SkippedInfo {
    #[serde(default)]
    pub path: String,
    #[serde(default)]
    pub reason: String,
}

/// The JSON document printed by `coperceive remote scan`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
pub struct ScanDocument {
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub root: String,
    #[serde(default)]
    pub path: String,
    #[serde(default)]
    pub relative_path: String,
    #[serde(default)]
    pub depth: u32,
    #[serde(default)]
    pub timeout_s: f64,
    #[serde(default)]
    pub max_entries: u32,
    #[serde(default)]
    pub max_total: u32,
    #[serde(default)]
    pub elapsed_ms: f64,
    #[serde(default)]
    pub truncated: bool,
    #[serde(default)]
    pub truncated_reason: Option<String>,
    #[serde(default)]
    pub folder_count: u32,
    #[serde(default)]
    pub scene_count: u32,
    #[serde(default)]
    pub dataset_count: u32,
    #[serde(default)]
    pub folders: Vec<FolderInfo>,
    #[serde(default)]
    pub scenes: Vec<SceneInfo>,
    #[serde(default)]
    pub datasets: Vec<DatasetInfo>,
    #[serde(default)]
    pub skipped: Vec<SkippedInfo>,
}

/// The error reply `coperceive remote scan` prints for a refused request.
#[derive(Debug, Clone, Deserialize, Default)]
struct ScanErrorReply {
    #[serde(default)]
    status: String,
    #[serde(default)]
    error: Option<String>,
}

/// The bounds of one scan, clamped to what the login-node command accepts.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ScanLimits {
    pub depth: u32,
    pub timeout_s: f64,
    pub max_entries: u32,
    pub max_total: u32,
}

impl Default for ScanLimits {
    fn default() -> Self {
        Self {
            depth: DEFAULT_DEPTH,
            timeout_s: DEFAULT_TIMEOUT_S,
            max_entries: DEFAULT_MAX_ENTRIES,
            max_total: DEFAULT_MAX_TOTAL,
        }
    }
}

impl ScanLimits {
    /// Clamps the UI's optional values into the range the Python command allows.
    ///
    /// Clamping instead of failing keeps a scan light on the login node even if
    /// a stale UI or a hand-edited value asks for more.
    pub fn resolve(
        depth: Option<u32>,
        timeout_s: Option<f64>,
        max_entries: Option<u32>,
        max_total: Option<u32>,
    ) -> Self {
        let mut limits = Self::default();
        if let Some(depth) = depth {
            limits.depth = depth.min(MAX_DEPTH);
        }
        if let Some(timeout_s) = timeout_s {
            if timeout_s.is_finite() && timeout_s > 0.0 {
                limits.timeout_s = timeout_s.min(MAX_TIMEOUT_S);
            }
        }
        if let Some(max_entries) = max_entries {
            limits.max_entries = max_entries.clamp(1, MAX_MAX_ENTRIES);
        }
        if let Some(max_total) = max_total {
            limits.max_total = max_total.clamp(1, MAX_MAX_TOTAL);
        }
        limits
    }

    /// The whole local budget for one scan: the command's own wall clock plus SSH.
    pub fn ssh_timeout(&self) -> Duration {
        Duration::from_secs_f64(self.timeout_s) + SSH_OVERHEAD
    }
}

fn normalized(path: &str) -> &str {
    path.trim().trim_end_matches('/')
}

/// A checked scan target: one of the profile's data folders and a path
/// relative to it ("" or "." for the folder itself).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ScanTarget {
    pub root: String,
    pub path: String,
}

impl ScanTarget {
    /// The absolute folder on the cluster, for messages.
    pub fn full_path(&self) -> String {
        let path = self.path.trim().trim_matches('/');
        if path.is_empty() || path == "." {
            return self.root.clone();
        }
        format!("{}/{}", self.root.trim_end_matches('/'), path)
    }
}

/// The non-empty, non-"." components of a slash-separated path.
fn path_parts(path: &str) -> Vec<&str> {
    path.split('/')
        .filter(|part| !part.is_empty() && *part != ".")
        .collect()
}

/// Refuses a scan target outside the server's chosen data folders, or a path
/// that could climb out of one.
///
/// `path` is either relative to `root` (which must be one of the profile's
/// data folders) or an absolute path typed by the user: that one is accepted
/// when it lies inside one of the data folders (the longest matching folder
/// wins) and becomes relative to it. The Python command enforces the same
/// confinement with real paths and symlinks; this is the cheap local check so a
/// typo never leaves the app.
pub fn validate_target(profile: &ServerProfile, root: &str, path: &str) -> Result<ScanTarget, String> {
    let path = path.trim();
    if path.contains('\n') || path.contains('\r') {
        return Err("The folder name contains a line break, which is not allowed.".to_string());
    }
    if path.split('/').any(|part| part == "..") {
        return Err(format!("{path:?} contains '..' and could leave the data folder."));
    }
    if path.starts_with('~') {
        // `~` is never expanded (the scan resolves real paths under a data folder),
        // so changing the data folder cannot help: ask for the full path.
        let folders: Vec<&str> = profile
            .data_roots
            .iter()
            .map(|chosen| chosen.trim())
            .filter(|chosen| !chosen.is_empty())
            .collect();
        let listed = if folders.is_empty() { "none yet".to_string() } else { folders.join(", ") };
        return Err(format!(
            "{path} starts with '~', which is not expanded. Type the folder's full path, \
             starting with '/', inside this server's data folders ({listed})."
        ));
    }
    if path.starts_with('/') {
        return resolve_absolute(profile, path);
    }

    let root = normalized(root);
    if root.is_empty() {
        return Err("Choose a data folder on this server to browse.".to_string());
    }
    if root.contains('\n') || root.contains('\r') {
        return Err("The data folder contains a line break, which is not allowed.".to_string());
    }
    let inside_profile = profile
        .data_roots
        .iter()
        .any(|chosen| normalized(chosen) == root);
    if !inside_profile {
        return Err(format!(
            "{root:?} is not one of this server's data folders. Choose a data folder you added \
             to the server first."
        ));
    }
    Ok(ScanTarget {
        root: root.to_string(),
        path: path.to_string(),
    })
}

/// An absolute typed path, made relative to the longest data folder holding it.
/// Folders are compared whole: `/data/scenes2` is not inside `/data/scenes`.
fn resolve_absolute(profile: &ServerProfile, path: &str) -> Result<ScanTarget, String> {
    let wanted = path_parts(path);
    let best = profile
        .data_roots
        .iter()
        .map(|chosen| chosen.trim())
        .filter(|chosen| chosen.starts_with('/') && path.starts_with('/'))
        .map(|chosen| (chosen, path_parts(chosen)))
        .filter(|(_, parts)| wanted.starts_with(parts))
        .max_by_key(|(_, parts)| parts.len());
    if let Some((chosen, parts)) = best {
        let root = match normalized(chosen) {
            "" => "/".to_string(),
            root => root.to_string(),
        };
        let rest = wanted[parts.len()..].join("/");
        return Ok(ScanTarget {
            root,
            path: if rest.is_empty() { ".".to_string() } else { rest },
        });
    }
    let folders: Vec<&str> = profile
        .data_roots
        .iter()
        .map(|chosen| chosen.trim())
        .filter(|chosen| !chosen.is_empty())
        .collect();
    if folders.is_empty() {
        return Err(format!(
            "{path} cannot be browsed: this server has no data folders yet. To add a data \
             root: in Servers, choose Edit on this server, then set \"Data folder on the cluster\" \
             and choose Save server."
        ));
    }
    Err(format!(
        "{path} is not inside this server's data folders ({}). Type a path inside one of them, or \
         change the data folder: in Servers, choose Edit on this server, set \"Data folder on the \
         cluster\" to a folder that contains this path (saving replaces this server's data folders with that one), \
         choose Save server, then browse again.",
        folders.join(", ")
    ))
}

/// Builds the full `coperceive remote scan ...` argv (program name first).
pub fn scan_argv(
    command: &[String],
    root: &str,
    path: &str,
    limits: ScanLimits,
) -> Vec<String> {
    let path = {
        let trimmed = path.trim();
        if trimmed.is_empty() {
            ".".to_string()
        } else {
            trimmed.to_string()
        }
    };
    let mut argv = command.to_vec();
    if argv.is_empty() {
        argv.push("coperceive".to_string());
    }
    argv.extend([
        "remote".to_string(),
        "scan".to_string(),
        "--root".to_string(),
        root.trim().to_string(),
        "--path".to_string(),
        path,
        "--depth".to_string(),
        limits.depth.to_string(),
        "--timeout".to_string(),
        format!("{}", limits.timeout_s),
        "--max-entries".to_string(),
        limits.max_entries.to_string(),
        "--max-total".to_string(),
        limits.max_total.to_string(),
    ]);
    argv
}

/// The one remote shell line SSH runs, every argument POSIX-quoted.
pub fn scan_command_line(
    command: &[String],
    root: &str,
    path: &str,
    limits: ScanLimits,
) -> String {
    quote_remote_argv(&scan_argv(command, root, path, limits))
}

/// Parses the command's stdout without ever replaying a large or secret reply.
///
/// A refused request (`{"status":"error",...}`) is the scan's own plain
/// explanation, for example "the path is a symlink that points outside the data
/// root"; it is passed through unchanged so the UI can show it.
pub fn parse_scan_output(
    stdout: &str,
    success: bool,
    stderr: &str,
) -> Result<ScanDocument, String> {
    let trimmed = stdout.trim();
    if trimmed.is_empty() {
        if success {
            return Err(
                "The cluster did not return a scan result. Check that coperceive is installed on \
                 the server, then try again."
                    .to_string(),
            );
        }
        return Err(classify_ssh_error(stderr).to_string());
    }

    if let Ok(reply) = serde_json::from_str::<ScanErrorReply>(trimmed) {
        if reply.status == "error" {
            let message = reply
                .error
                .filter(|text| !text.trim().is_empty())
                .unwrap_or_else(|| "The server refused to scan that folder.".to_string());
            return Err(message);
        }
    }

    match serde_json::from_str::<ScanDocument>(trimmed) {
        Ok(document) if document.status == "ok" => Ok(document),
        Ok(document) => Err(format!(
            "The server sent an unexpected scan reply (status {:?}). Check that coperceive is \
             installed and up to date on the server, then try again.",
            document.status
        )),
        Err(_) => Err(format!(
            "The server sent an unexpected reply to the scan request ({} bytes, not valid JSON). \
             Check that coperceive is installed and up to date on the server, then try again.",
            trimmed.len()
        )),
    }
}

/// The `remote scan --shallow --progress-json` argv for one folder level
/// (program name first). `--root` and `--path` come first, as in [`scan_argv`].
pub fn shallow_argv(command: &[String], target: &ScanTarget, limits: ScanLimits) -> Vec<String> {
    let mut argv = scan_argv(command, &target.root, &target.path, limits);
    // scan_argv ends with --depth N --timeout T --max-entries E --max-total M;
    // a shallow listing takes no depth and no folder total.
    argv.truncate(argv.len() - 8);
    argv.extend([
        "--shallow".to_string(),
        "--progress-json".to_string(),
        "--timeout".to_string(),
        format!("{}", limits.timeout_s),
        "--max-entries".to_string(),
        limits.max_entries.to_string(),
    ]);
    argv
}

/// The user's words for a listing stopped by a limit, by Cancel or by local SSH
/// trouble, naming the folder. `progress` says whether the command printed
/// progress lines, so the first-line limit covered only the start-up.
fn listing_stopped(error: &StreamError, full_path: &str, progress: bool) -> String {
    match error {
        StreamError::FirstLine(limit) if progress => format!(
            "No answer from the cluster within {} while starting coperceive to read {full_path}. \
             The login node may be busy; try again, or Cancel and pick another folder.",
            seconds_text(*limit)
        ),
        StreamError::FirstLine(limit) => format!(
            "No answer from the cluster within {} while reading {full_path}. The login node may \
             be busy; try again, or Cancel and pick another folder.",
            seconds_text(*limit)
        ),
        StreamError::Idle(limit) => {
            format!("Reading {full_path} stopped answering for {}.", seconds_text(*limit))
        }
        StreamError::Total(limit) => format!(
            "Reading {full_path} took longer than {} and was stopped to keep the login node \
             light. Try again later, or pick another folder.",
            seconds_text(*limit)
        ),
        StreamError::Cancelled => format!("Stopped reading {full_path}."),
        StreamError::TooLarge(_) => format!("The listing of {full_path} was stopped: {error}"),
        StreamError::Failed(message) => format!(
            "Reading {full_path} could not start because SSH failed locally: {message}"
        ),
    }
}

/// Lists one folder level for Browse and returns the parsed document or a
/// plain-language error naming the folder.
///
/// With a current coperceive this is `remote scan --shallow --progress-json`
/// under [`ProgressControl::limits`]; each progress line except the result is
/// handed to `on_progress`. Only progress lines count for the limits, so a
/// login-shell line printed before coperceive started leaves the start-up
/// allowance (`first_line`) in place. A build without those flags (argparse
/// exits 2 with "unrecognized arguments") gets the plain `--depth 1` scan with
/// one wall clock of `limits.first_line`, and `control.no_progress` is set so
/// the caller skips the refused attempt for this profile from then on. The caller also sets
/// `control.no_progress` up front when the session's kept probe answered
/// without [`LISTING_CAPABILITIES`]: a slow old build may not reach argparse's
/// refusal within the first-line limit.
pub fn list_folder(
    runner: &dyn RemoteRunner,
    command: &[String],
    target: &ScanTarget,
    limits: ScanLimits,
    control: &ProgressControl<'_>,
    on_progress: &mut dyn FnMut(&Value),
) -> Result<ScanDocument, String> {
    let full_path = target.full_path();
    if !control.no_progress.load(Ordering::SeqCst) {
        let line = quote_remote_argv(&shallow_argv(command, target, limits));
        let outcome = runner.run_streaming(&line, control.limits, control.cancel, &mut |text| {
            let Some(event) = progress_event(text) else {
                return false;
            };
            if event.get("event").and_then(Value::as_str) != Some("result") {
                on_progress(&event);
            }
            true
        });
        match outcome {
            Ok(result) if lacks_progress_flags(&result) => {
                control.no_progress.store(true, Ordering::SeqCst);
            }
            Ok(result) => {
                return parse_scan_output(
                    &progress_document(&result.stdout),
                    result.success,
                    &result.stderr,
                );
            }
            Err(error) => return Err(listing_stopped(&error, &full_path, true)),
        }
    }
    let plain = ScanLimits { depth: 1, ..limits };
    let line = scan_command_line(command, &target.root, &target.path, plain);
    let result = runner
        .run_streaming(
            &line,
            StreamLimits::wall(control.limits.first_line),
            control.cancel,
            // One wall clock: every line counts.
            &mut |_| true,
        )
        .map_err(|error| listing_stopped(&error, &full_path, false))?;
    parse_scan_output(&result.stdout, result.success, &result.stderr)
}

/// Runs one depth-limited scan over `ssh_bin` and returns the parsed document
/// or a plain-language error. The local timeout always bounds the whole
/// interaction. Browse uses [`list_folder`]; this full scan stays for the
/// packaged-app e2e seam, which checks a depth-2 listing.
pub fn run_scan(
    ssh_bin: &str,
    target: &SshTarget,
    command: &[String],
    root: &str,
    path: &str,
    limits: ScanLimits,
) -> Result<ScanDocument, String> {
    let remote_cmd = scan_command_line(command, root, path, limits);
    let wall = limits.ssh_timeout();
    let result = run_ssh_command(ssh_bin, target, &remote_cmd, wall, None)
        .map_err(|error| {
            if error.kind() == std::io::ErrorKind::TimedOut {
                let full_path = ScanTarget { root: root.trim().to_string(), path: path.to_string() }
                    .full_path();
                format!(
                    "The cluster did not finish reading {full_path} within {}. The login node \
                     may be busy; try again.",
                    seconds_text(wall)
                )
            } else {
                format!("The scan could not start because SSH failed locally: {error}.")
            }
        })?;
    parse_scan_output(&result.stdout, result.success, &result.stderr)
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;
    use std::fs;
    use std::path::PathBuf;
    use std::process::Command;

    use crate::hpc::{EnvironmentSetup, JobDefaults, SchedulerKind};

    fn profile(data_roots: &[&str]) -> ServerProfile {
        ServerProfile {
            name: "Cluster A".to_string(),
            ssh_alias: Some("cluster-a".to_string()),
            host: None,
            user: None,
            data_roots: data_roots.iter().map(|root| root.to_string()).collect(),
            scratch_template: "/scratch/$USER".to_string(),
            results_root: "/data/projects/runs".to_string(),
            code_roots: Vec::new(),
            scheduler: SchedulerKind::Slurm,
            defaults: JobDefaults::default(),
            environment: EnvironmentSetup::default(),
            notes: None,
        }
    }

    fn temp_dir(tag: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "coperceive-scan-{}-{}",
            tag,
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).expect("temp dir");
        dir
    }

    const FOLDER_JSON: &str = r#"{
        "status": "ok",
        "root": "/data/scenes",
        "path": "/data/scenes",
        "relative_path": ".",
        "depth": 2,
        "timeout_s": 10.0,
        "max_entries": 200,
        "max_total": 2000,
        "elapsed_ms": 12.5,
        "truncated": true,
        "truncated_reason": "entry limit",
        "folder_count": 2,
        "scene_count": 1,
        "dataset_count": 1,
        "folders": [
            {"path": ".", "depth": 0, "is_scene": false, "scene_id": null, "dataset": true,
             "scene_count": 1, "has_manifest": false, "has_complete": false,
             "subfolder_count": 2, "file_count": 0},
            {"path": "Town03-000", "depth": 1, "is_scene": true, "scene_id": "Town03-000",
             "dataset": false, "scene_count": 0, "has_manifest": true, "has_complete": true,
             "subfolder_count": 0, "file_count": 7}
        ],
        "scenes": [
            {"path": "Town03-000", "scene_id": "Town03-000", "folder_name": "Town03-000"}
        ],
        "datasets": [{"path": ".", "scene_count": 1}],
        "skipped": [{"path": "escape-link", "reason": "symlink target is outside the data root"}]
    }"#;

    #[test]
    fn test_scan_argv_is_argv_only_and_keeps_each_value_whole() {
        let root = "/data/my scenes; touch /tmp/x";
        let limits = ScanLimits::default();
        let argv = scan_argv(&["coperceive".to_string()], root, "sub folder", limits);
        assert_eq!(
            argv,
            vec![
                "coperceive",
                "remote",
                "scan",
                "--root",
                "/data/my scenes; touch /tmp/x",
                "--path",
                "sub folder",
                "--depth",
                "2",
                "--timeout",
                "10",
                "--max-entries",
                "200",
                "--max-total",
                "2000",
            ]
            .into_iter()
            .map(str::to_string)
            .collect::<Vec<String>>()
        );
        let line = scan_command_line(&["coperceive".to_string()], root, "sub folder", limits);
        assert!(
            line.contains("'/data/my scenes; touch /tmp/x'"),
            "the root must be one quoted argument: {line}"
        );
    }

    #[test]
    fn test_scan_command_line_uses_the_saved_coperceive_argv() {
        let limits = ScanLimits::default();
        let command = vec![
            "/home/u/venv/bin/python".to_string(),
            "-m".to_string(),
            "coperceive".to_string(),
        ];
        let line = scan_command_line(&command, "/data/scenes", "", limits);
        assert!(line.starts_with("/home/u/venv/bin/python -m coperceive remote scan"), "{line}");
    }

    #[test]
    fn test_scan_command_line_survives_spaces_quotes_and_semicolons() {
        let dir = temp_dir("injection");
        let bin_dir = PathBuf::from(concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/bin"));

        let marker = dir.join("pwned");
        let log = dir.join("argv.log");
        let malicious_root = format!(
            "/data/my scenes/\"quoted\"; touch /tmp/x; touch {}",
            marker.display()
        );
        // A value that would be a scan target if validation were skipped.
        let limits = ScanLimits::default();
        let line = scan_command_line(&["coperceive".to_string()], &malicious_root, "it's", limits);
        assert_eq!(
            line,
            format!(
                "coperceive remote scan --root '{}' --path 'it'\\''s' --depth 2 --timeout 10 \
                 --max-entries 200 --max-total 2000",
                malicious_root
            )
        );

        let path_sep = if cfg!(windows) { ";" } else { ":" };
        let path_env = format!(
            "{}{}{}",
            bin_dir.display(),
            path_sep,
            std::env::var("PATH").unwrap_or_default()
        );
        let status = Command::new("sh")
            .arg("-c")
            .arg(&line)
            .env("PATH", path_env)
            .env("FAKE_COPER_LOG", &log)
            .status()
            .expect("run scan line locally");
        assert!(status.success());
        assert!(
            !marker.exists(),
            "shell injection executed: the malicious root created {}",
            marker.display()
        );
        let received = fs::read_to_string(&log).expect("argv log");
        assert_eq!(
            received.lines().collect::<Vec<&str>>(),
            vec![
                "remote",
                "scan",
                "--root",
                malicious_root.as_str(),
                "--path",
                "it's",
                "--depth",
                "2",
                "--timeout",
                "10",
                "--max-entries",
                "200",
                "--max-total",
                "2000",
            ]
        );
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_parse_scan_output_reads_listings_truncation_and_skips() {
        let document = parse_scan_output(FOLDER_JSON, true, "").expect("scan parses");
        assert_eq!(document.status, "ok");
        assert_eq!(document.folder_count, 2);
        assert_eq!(document.scene_count, 1);
        assert_eq!(document.dataset_count, 1);
        assert!(document.truncated);
        assert_eq!(document.truncated_reason.as_deref(), Some("entry limit"));
        assert_eq!(document.scenes[0].scene_id, "Town03-000");
        assert_eq!(document.datasets[0].path, ".");
        assert_eq!(document.skipped[0].path, "escape-link");
        assert!(document.skipped[0].reason.contains("outside the data root"));
        assert!(document.folders[1].is_scene);
    }

    #[test]
    fn test_parse_scan_output_passes_the_path_refusal_through() {
        let refusal = r#"{"status": "error", "error": "the path is a symlink that points outside the data root: escape-link -> /etc"}"#;
        let error = parse_scan_output(refusal, false, "").expect_err("refusal is an error");
        assert!(error.contains("symlink that points outside the data root"), "{error}");
        assert!(error.contains("escape-link"), "{error}");
    }

    #[test]
    fn test_parse_scan_output_maps_ssh_failures_and_bad_json_to_plain_words() {
        let denied = parse_scan_output("", false, "Permission denied (publickey).")
            .expect_err("auth failure is an error");
        assert!(denied.contains("ssh-add"), "{denied}");

        let broken = parse_scan_output("not json at all", false, "")
            .expect_err("invalid JSON is an error");
        assert!(broken.contains("not valid JSON"), "{broken}");

        let empty_ok = parse_scan_output("", true, "").expect_err("empty reply is an error");
        assert!(empty_ok.contains("did not return a scan result"), "{empty_ok}");
    }

    #[test]
    fn test_validate_target_confines_the_scan_to_chosen_data_roots() {
        let profile = profile(&["/data/scenes", "/data/more/"]);

        assert!(validate_target(&profile, "/data/scenes", ".").is_ok());
        assert!(validate_target(&profile, "/data/more/", "sub").is_ok());
        assert!(validate_target(&profile, "/data/more", ".").is_ok());

        let outside = validate_target(&profile, "/etc", ".").expect_err("outside root refused");
        assert!(outside.contains("not one of this server's data folders"), "{outside}");

        let escape = validate_target(&profile, "/data/scenes", "../escape").expect_err(".. refused");
        assert!(escape.contains("'..'"), "{escape}");

        // A typed absolute path is accepted only inside a data folder (v0.1.3:
        // before, every absolute path was refused).
        let absolute =
            validate_target(&profile, "/data/scenes", "/etc/passwd").expect_err("absolute refused");
        assert!(absolute.contains("not inside this server's data folders"), "{absolute}");
        assert!(absolute.contains("/data/scenes, /data/more/"), "{absolute}");
        assert!(
            absolute.contains("change the data folder: in Servers, choose Edit on this server"),
            "{absolute}"
        );
        assert!(absolute.contains("(saving replaces this server's data folders with that one)"), "{absolute}");

        let empty = validate_target(&profile, "", ".").expect_err("empty root refused");
        assert!(empty.contains("Choose a data folder"), "{empty}");
    }

    #[test]
    fn test_resolve_limits_clamps_every_bound() {
        let requested = ScanLimits::resolve(Some(99), Some(3600.0), Some(0), Some(99_999));
        assert_eq!(requested.depth, MAX_DEPTH);
        assert_eq!(requested.timeout_s, MAX_TIMEOUT_S);
        assert_eq!(requested.max_entries, 1);
        assert_eq!(requested.max_total, MAX_MAX_TOTAL);

        let defaults = ScanLimits::resolve(None, None, None, None);
        assert_eq!(defaults, ScanLimits::default());
        assert_eq!(defaults.depth, DEFAULT_DEPTH);
        assert_eq!(defaults.timeout_s, DEFAULT_TIMEOUT_S);

        let bad_timeout = ScanLimits::resolve(None, Some(-3.0), None, None);
        assert_eq!(bad_timeout.timeout_s, DEFAULT_TIMEOUT_S);
        let infinite = ScanLimits::resolve(None, Some(f64::INFINITY), None, None);
        assert_eq!(infinite.timeout_s, DEFAULT_TIMEOUT_S);
    }

    #[test]
    fn test_run_scan_uses_fake_ssh_and_parses_the_listing() {
        let _turn = crate::test_seams::FAKE_SSH_LOCK.lock().unwrap_or_else(|p| p.into_inner());
        let root = "/data/scenes";
        let limits = ScanLimits::default();
        let ssh = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/hpc/fake_ssh.sh");
        let target = SshTarget::alias("cluster-a");
        let document = run_scan(ssh, &target, &["coperceive".to_string()], root, ".", limits).expect("fake scan works");
        assert_eq!(document.scene_count, 1);
        assert!(!document.truncated);
    }

    #[test]
    fn test_run_scan_reports_a_refused_path_from_the_server() {
        let _turn = crate::test_seams::FAKE_SSH_LOCK.lock().unwrap_or_else(|p| p.into_inner());
        let ssh = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/hpc/fake_ssh.sh");
        let target = SshTarget::alias("cluster-a");
        let error = run_scan(ssh, &target, &["coperceive".to_string()], "/data/scenes", "escape", ScanLimits::default())
            .expect_err("refusal is an error");
        assert!(error.contains("outside the data root"), "{error}");
    }

    #[test]
    fn test_validate_target_takes_a_typed_absolute_path_inside_a_data_root() {
        let profile = profile(&["/data", "/data/cv/", "/data/scenes"]);
        let target = |path: &str| validate_target(&profile, "/data", path).expect(path);

        // The longest data folder holding the path wins.
        assert_eq!(
            target("/data/cv/opencood/"),
            ScanTarget { root: "/data/cv".to_string(), path: "opencood".to_string() }
        );
        assert_eq!(
            target("/data/cv"),
            ScanTarget { root: "/data/cv".to_string(), path: ".".to_string() }
        );
        assert_eq!(
            target("/data/other//x"),
            ScanTarget { root: "/data".to_string(), path: "other/x".to_string() }
        );
        // Folders are compared whole.
        assert_eq!(target("/data/scenes2").root, "/data");
        assert_eq!(target("/data/scenes2").path, "scenes2");
        // A relative path stays relative to the current root.
        assert_eq!(
            target("cv/opencood"),
            ScanTarget { root: "/data".to_string(), path: "cv/opencood".to_string() }
        );
        assert_eq!(target("/data/cv/opencood").full_path(), "/data/cv/opencood");
        assert_eq!(target(".").full_path(), "/data");

        let only = profile_with(&["/data/scenes"]);
        let outside = validate_target(&only, "/data/scenes", "/data/scenes2/x").expect_err("outside");
        assert!(outside.starts_with("/data/scenes2/x is not inside"), "{outside}");
        let home = validate_target(&only, "/data/scenes", "~/data").expect_err("home");
        assert!(home.contains("(/data/scenes)"), "{home}");
        assert!(home.contains("starts with '~', which is not expanded"), "{home}");
        assert!(!home.contains("change the data folder"), "{home}");
        let climb = validate_target(&only, "/data/scenes", "/data/scenes/../../etc").expect_err("..");
        assert!(climb.contains("'..'"), "{climb}");
        let none = validate_target(&profile_with(&[]), "", "/data/x").expect_err("no roots");
        assert!(none.contains("no data folders yet"), "{none}");
    }

    fn profile_with(data_roots: &[&str]) -> ServerProfile {
        profile(data_roots)
    }

    #[test]
    fn test_folder_info_counts_unless_a_shallow_listing_says_otherwise() {
        let old: FolderInfo = serde_json::from_str(r#"{"path": "a"}"#).expect("old build");
        assert!(old.counted);
        assert!(FolderInfo::default().counted);
        let shallow: FolderInfo =
            serde_json::from_str(r#"{"path": "a", "counted": false}"#).expect("shallow");
        assert!(!shallow.counted);
    }

    // --- One-level listings through a fake slow runner ---------------------
    //
    // Each rule maps text in the remote command to a /bin/sh script that the
    // real streaming function runs, so the limits, cancel and pipe draining are
    // the production code; only the cluster is fake.

    use std::sync::atomic::AtomicBool;
    use std::sync::{Arc, Mutex};
    use std::time::Instant;

    use crate::slurm_adapter::ProgressControl;
    use crate::ssh::{run_local_streaming, CommandResult};

    struct SlowCluster {
        rules: Vec<(&'static str, String)>,
        calls: Mutex<Vec<String>>,
    }

    impl SlowCluster {
        fn new(rules: Vec<(&'static str, String)>) -> Self {
            Self { rules, calls: Mutex::new(Vec::new()) }
        }

        fn calls(&self) -> Vec<String> {
            self.calls.lock().unwrap().clone()
        }
    }

    impl RemoteRunner for SlowCluster {
        fn run(&self, remote_cmd: &str, timeout: Duration, _stdin: Option<&str>) -> Result<CommandResult, String> {
            self.run_streaming(remote_cmd, StreamLimits::wall(timeout), &AtomicBool::new(false), &mut |_| true)
                .map_err(|error| error.to_string())
        }

        fn run_streaming(
            &self,
            remote_cmd: &str,
            limits: StreamLimits,
            cancel: &AtomicBool,
            on_line: &mut dyn FnMut(&str) -> bool,
        ) -> Result<CommandResult, StreamError> {
            self.calls.lock().unwrap().push(remote_cmd.to_string());
            let (_, script) = self
                .rules
                .iter()
                .find(|(needle, _)| remote_cmd.contains(needle))
                .unwrap_or_else(|| panic!("no scripted answer for {remote_cmd}"));
            run_local_streaming("/bin/sh", &["-c".to_string(), script.clone()], limits, cancel, on_line)
        }
    }

    fn progress(fields: &str) -> String {
        format!(r#"{{"schema":"coperceive-progress-1",{fields}}}"#)
    }

    /// A one-level document for `/data/cv/<path>` with one uncounted child.
    fn listing(path: &str) -> String {
        format!(
            r#"{{"status":"ok","root":"/data/cv","path":"/data/cv/{path}","relative_path":"{path}","depth":0,"folder_count":2,"folders":[{{"path":"{path}","depth":0}},{{"path":"{path}/child","depth":1,"counted":false}}],"scenes":[],"datasets":[],"skipped":[]}}"#
        )
    }

    /// The script of a current build: started, listing, the result.
    fn answers(path: &str) -> String {
        format!(
            "cat <<'EOF'\n{}\n{}\n{}\nEOF\n",
            progress(r#""event":"started""#),
            progress(&format!(r#""event":"listing","path":"/data/cv/{path}""#)),
            progress(&format!(r#""event":"result","document":{}"#, listing(path))),
        )
    }

    /// Started, then silence.
    fn stuck() -> String {
        format!("echo '{}'; exec sleep 30", progress(r#""event":"started""#))
    }

    fn target(path: &str) -> ScanTarget {
        ScanTarget { root: "/data/cv".to_string(), path: path.to_string() }
    }

    fn ms(millis: u64) -> Duration {
        Duration::from_millis(millis)
    }

    fn list(
        runner: &SlowCluster,
        path: &str,
        limits: StreamLimits,
        cancel: &AtomicBool,
        no_progress: &AtomicBool,
        events: &mut Vec<Value>,
    ) -> Result<ScanDocument, String> {
        let control = ProgressControl { limits, cancel, no_progress };
        list_folder(
            runner,
            &["coperceive".to_string()],
            &target(path),
            ScanLimits::default(),
            &control,
            &mut |event| events.push(event.clone()),
        )
    }

    #[test]
    fn a_one_level_listing_returns_quickly_and_reports_progress() {
        let runner = SlowCluster::new(vec![("--path opencood", answers("opencood"))]);
        let mut events = Vec::new();
        let started = Instant::now();
        let document = list(
            &runner,
            "opencood",
            SCAN_STREAM_LIMITS,
            &AtomicBool::new(false),
            &AtomicBool::new(false),
            &mut events,
        )
        .expect("listing");
        assert!(started.elapsed() < Duration::from_secs(5));
        assert_eq!(document.relative_path, "opencood");
        assert!(document.folders[0].counted);
        assert!(!document.folders[1].counted);
        let kinds: Vec<&str> = events.iter().filter_map(|e| e["event"].as_str()).collect();
        assert_eq!(kinds, ["started", "listing"], "the result is the return value, not an event");

        let calls = runner.calls();
        assert_eq!(calls.len(), 1);
        assert_eq!(
            calls[0],
            "coperceive remote scan --root /data/cv --path opencood --shallow --progress-json \
             --timeout 10 --max-entries 200"
        );
    }

    #[test]
    fn a_stuck_folder_hits_its_own_limit_and_the_next_folder_still_lists() {
        let runner = SlowCluster::new(vec![
            ("--path griffin", stuck()),
            ("--path opencood", answers("opencood")),
        ]);
        let limits = StreamLimits::new(Duration::from_secs(10), ms(300), Duration::from_secs(20));
        let cancel = AtomicBool::new(false);
        let no_progress = AtomicBool::new(false);
        let mut events = Vec::new();
        let started = Instant::now();
        let error = list(&runner, "griffin", limits, &cancel, &no_progress, &mut events)
            .expect_err("stuck");
        assert_eq!(error, "Reading /data/cv/griffin stopped answering for 0.3 s.");
        assert!(started.elapsed() < Duration::from_secs(5));

        let document = list(&runner, "opencood", limits, &cancel, &no_progress, &mut events)
            .expect("the rest of the browser still works");
        assert_eq!(document.path, "/data/cv/opencood");
        assert!(!no_progress.load(Ordering::SeqCst));
    }

    #[test]
    fn a_login_shell_line_before_started_keeps_the_start_up_allowance() {
        // A noisy rc file prints a banner on stdout at once; coperceive prints
        // `started` 0.5 s later, past the 200 ms idle limit but within the 2 s
        // start-up allowance. The banner is not a progress line, so it neither
        // ends the start-up allowance nor is reported as progress.
        let script = format!("echo 'Welcome to the login node'; sleep 0.5; {}", answers("opencood"));
        let runner = SlowCluster::new(vec![("--path opencood", script)]);
        let limits = StreamLimits::new(Duration::from_secs(2), ms(200), Duration::from_secs(20));
        let mut events = Vec::new();
        let document = list(
            &runner,
            "opencood",
            limits,
            &AtomicBool::new(false),
            &AtomicBool::new(false),
            &mut events,
        )
        .expect("a slow start after a banner still lists");
        assert_eq!(document.relative_path, "opencood");
        let kinds: Vec<&str> = events.iter().filter_map(|e| e["event"].as_str()).collect();
        assert_eq!(kinds, ["started", "listing"]);

        // A banner and then nothing: the start-up limit names the start-up.
        let runner = SlowCluster::new(vec![("--path griffin", "echo banner; exec sleep 30".to_string())]);
        let limits = StreamLimits::new(ms(600), ms(200), Duration::from_secs(20));
        let error = list(
            &runner,
            "griffin",
            limits,
            &AtomicBool::new(false),
            &AtomicBool::new(false),
            &mut Vec::new(),
        )
        .expect_err("never started");
        assert!(
            error.starts_with("No answer from the cluster within 0.6 s while starting coperceive to read /data/cv/griffin."),
            "{error}"
        );
    }

    #[test]
    fn silence_before_the_first_line_names_the_folder_and_the_start_up() {
        let runner = SlowCluster::new(vec![("--path huggingface", "exec sleep 30".to_string())]);
        let limits = StreamLimits::new(ms(300), Duration::from_secs(10), Duration::from_secs(20));
        let error = list(
            &runner,
            "huggingface",
            limits,
            &AtomicBool::new(false),
            &AtomicBool::new(false),
            &mut Vec::new(),
        )
        .expect_err("no first line");
        assert_eq!(
            error,
            "No answer from the cluster within 0.3 s while starting coperceive to read \
             /data/cv/huggingface. The login node may be busy; try again, or Cancel and pick \
             another folder."
        );
        // The real limits read as the spec words them.
        let error = listing_stopped(
            &StreamError::FirstLine(SCAN_STREAM_LIMITS.first_line),
            "/data/cv",
            true,
        );
        assert!(error.starts_with("No answer from the cluster within 60 s while starting"), "{error}");
        let error = listing_stopped(&StreamError::Idle(SCAN_STREAM_LIMITS.idle), "/data/cv", true);
        assert_eq!(error, "Reading /data/cv stopped answering for 30 s.");
    }

    #[test]
    fn cancel_stops_the_listing() {
        let runner = SlowCluster::new(vec![("--path griffin", stuck())]);
        let cancel = Arc::new(AtomicBool::new(false));
        let setter = Arc::clone(&cancel);
        let flip = std::thread::spawn(move || {
            std::thread::sleep(ms(200));
            setter.store(true, Ordering::SeqCst);
        });
        let started = Instant::now();
        let error = list(
            &runner,
            "griffin",
            SCAN_STREAM_LIMITS,
            &cancel,
            &AtomicBool::new(false),
            &mut Vec::new(),
        )
        .expect_err("cancelled");
        flip.join().expect("flag thread");
        assert_eq!(error, "Stopped reading /data/cv/griffin.");
        assert!(started.elapsed() < Duration::from_secs(5));
    }

    #[test]
    fn progress_lines_keep_a_slow_listing_alive_past_idle() {
        // Six loading lines 0.15 s apart (0.9 s) under a 0.4 s idle limit.
        let script = format!(
            "i=0; while [ $i -lt 6 ]; do i=$((i + 1)); echo '{}'; sleep 0.15; done; {}",
            progress(r#""event":"loading","elapsed_s":1"#),
            answers("v2xset"),
        );
        let runner = SlowCluster::new(vec![("--path v2xset", script)]);
        let limits = StreamLimits::new(Duration::from_secs(10), ms(400), Duration::from_secs(20));
        let mut events = Vec::new();
        let started = Instant::now();
        let document = list(
            &runner,
            "v2xset",
            limits,
            &AtomicBool::new(false),
            &AtomicBool::new(false),
            &mut events,
        )
        .expect("a chatty listing finishes");
        assert!(started.elapsed() > limits.idle);
        assert_eq!(document.relative_path, "v2xset");
        assert_eq!(events.iter().filter(|e| e["event"] == "loading").count(), 6);
    }

    #[test]
    fn an_old_build_falls_back_to_depth_1_and_is_remembered() {
        let refused = "echo 'usage: coperceive [-h]' >&2; \
                       echo 'coperceive: error: unrecognized arguments: --shallow --progress-json' >&2; \
                       exit 2"
            .to_string();
        let plain = |path: &str| format!("cat <<'EOF'\n{}\nEOF\n", listing(path));
        let runner = SlowCluster::new(vec![
            ("--progress-json", refused),
            ("--path air-thu --depth 1", plain("air-thu")),
            ("--path opencood --depth 1", plain("opencood")),
        ]);
        let no_progress = AtomicBool::new(false);
        let cancel = AtomicBool::new(false);
        let document = list(&runner, "air-thu", SCAN_STREAM_LIMITS, &cancel, &no_progress, &mut Vec::new())
            .expect("fallback");
        assert_eq!(document.relative_path, "air-thu");
        assert!(no_progress.load(Ordering::SeqCst));
        let calls = runner.calls();
        assert_eq!(calls.len(), 2, "{calls:?}");
        assert!(calls[1].ends_with("--path air-thu --depth 1 --timeout 10 --max-entries 200 --max-total 2000"), "{}", calls[1]);
        assert!(!calls[1].contains("--shallow"), "{}", calls[1]);

        // Remembered: the next folder goes straight to the plain listing.
        list(&runner, "opencood", SCAN_STREAM_LIMITS, &cancel, &no_progress, &mut Vec::new())
            .expect("plain listing");
        let calls = runner.calls();
        assert_eq!(calls.len(), 3, "{calls:?}");
        assert!(!calls[2].contains("--progress-json"), "{}", calls[2]);
    }

    #[test]
    fn a_kept_probe_of_an_old_build_starts_with_the_plain_listing() {
        use crate::cluster_datasets::{parse_probe, VersionCache};
        // v0.1.2 reports cluster-datasets-5 but neither flag; its start-up
        // (45-90 s on a loaded login node) can outlast the first-line limit,
        // so the refused attempt is never made.
        let v012 = r#"{"schema":"coperceive-capabilities-1","version":"0.1.2","capabilities":["cluster-datasets-5"]}"#;
        let cache = VersionCache::default();
        cache.remember("fixture-cluster-a", &parse_probe(&profile(&["/data"]), "0.1.3", v012));
        let plain = |path: &str| format!("cat <<'EOF'\n{}\nEOF\n", listing(path));
        let runner = SlowCluster::new(vec![("--path air-thu --depth 1", plain("air-thu"))]);
        let no_progress = AtomicBool::new(cache.known_to_lack("fixture-cluster-a", LISTING_CAPABILITIES));
        assert!(no_progress.load(Ordering::SeqCst));
        let document = list(&runner, "air-thu", SCAN_STREAM_LIMITS, &AtomicBool::new(false), &no_progress, &mut Vec::new())
            .expect("plain listing");
        assert_eq!(document.relative_path, "air-thu");
        let calls = runner.calls();
        assert_eq!(calls.len(), 1, "{calls:?}");
        assert!(!calls[0].contains("--shallow") && !calls[0].contains("--progress-json"), "{}", calls[0]);
        // A current build, or no kept probe, still tries the progress listing first.
        let current = r#"{"schema":"coperceive-capabilities-1","version":"0.1.3","capabilities":["cluster-datasets-5","cluster-progress-1","remote-scan-shallow-1"]}"#;
        cache.remember("fixture-cluster-a", &parse_probe(&profile(&["/data"]), "0.1.3", current));
        assert!(!cache.known_to_lack("fixture-cluster-a", LISTING_CAPABILITIES));
        assert!(!cache.known_to_lack("fixture-cluster-b", LISTING_CAPABILITIES));
    }

    #[test]
    fn an_old_build_is_stopped_at_the_first_line_wall_with_its_own_words() {
        let runner = SlowCluster::new(vec![("--depth 1", "exec sleep 30".to_string())]);
        let limits = StreamLimits::new(ms(300), Duration::from_secs(10), Duration::from_secs(20));
        let error = list(
            &runner,
            "griffin",
            limits,
            &AtomicBool::new(false),
            &AtomicBool::new(true),
            &mut Vec::new(),
        )
        .expect_err("wall");
        assert!(
            error.starts_with("No answer from the cluster within 0.3 s while reading /data/cv/griffin."),
            "{error}"
        );
    }

    #[test]
    fn a_refusal_in_the_result_event_is_passed_through() {
        let refusal = progress(
            r#""event":"result","document":{"status":"error","error":"the path is outside the data root: /etc"}"#,
        );
        let script = format!("echo '{}'; echo '{refusal}'; exit 1", progress(r#""event":"started""#));
        let runner = SlowCluster::new(vec![("--path escape", script)]);
        let error = list(
            &runner,
            "escape",
            SCAN_STREAM_LIMITS,
            &AtomicBool::new(false),
            &AtomicBool::new(false),
            &mut Vec::new(),
        )
        .expect_err("refused");
        assert_eq!(error, "the path is outside the data root: /etc");
    }

    #[test]
    fn list_folder_over_fake_ssh_reads_the_progress_stream() {
        let _turn = crate::test_seams::FAKE_SSH_LOCK.lock().unwrap_or_else(|p| p.into_inner());
        let ssh = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/hpc/fake_ssh.sh");
        let runner = crate::slurm_adapter::SshRunner::new(ssh, SshTarget::alias("cluster-a"));
        let cancel = AtomicBool::new(false);
        let no_progress = AtomicBool::new(false);
        let control = ProgressControl { limits: SCAN_STREAM_LIMITS, cancel: &cancel, no_progress: &no_progress };
        let mut events = Vec::new();
        let target = validate_target(&profile(&["/data/scenes"]), "/data/scenes", "/data/scenes/datasets")
            .expect("typed path");
        let document = list_folder(
            &runner,
            &["coperceive".to_string()],
            &target,
            ScanLimits::default(),
            &control,
            &mut |event| events.push(event.clone()),
        )
        .expect("fake listing");
        assert_eq!(document.relative_path, "datasets");
        let kinds: Vec<&str> = events.iter().filter_map(|e| e["event"].as_str()).collect();
        assert_eq!(kinds, ["started", "listing"]);

        // A stuck folder on the fake cluster stops at its own limit.
        let stuck = ScanTarget { root: "/data/scenes".to_string(), path: "stuck".to_string() };
        let quick = StreamLimits::new(Duration::from_secs(10), ms(500), Duration::from_secs(20));
        let control = ProgressControl { limits: quick, cancel: &cancel, no_progress: &no_progress };
        let error = list_folder(&runner, &["coperceive".to_string()], &stuck, ScanLimits::default(), &control, &mut |_| {})
            .expect_err("stuck");
        assert_eq!(error, "Reading /data/scenes/stuck stopped answering for 0.5 s.");
    }
}

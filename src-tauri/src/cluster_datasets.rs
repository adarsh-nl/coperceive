// SPDX-License-Identifier: Apache-2.0
//! Remote dataset detect/index commands.
//!
//! Both are read-only and metadata-only: they run the saved coperceive argv on
//! the login node (`coperceive dataset detect|index`) and return its JSON. No
//! scene data is read and nothing is written.
//!
//! When one of them fails, [`explain_failure`] asks the server's coperceive
//! what it supports and which version it is (`coperceive capabilities`, kept
//! per profile for the app session in [`VersionCache`]), so an older build gets
//! "too old, update it with …" instead of raw argparse output, and an error
//! from a copy older than the app ends with the version hint
//! (`cluster_version`).

use std::collections::{HashMap, HashSet, VecDeque};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Condvar, Mutex, PoisonError};
use std::time::{Duration, Instant};

use serde_json::Value;

use crate::cluster_version::{
    target_ref, with_version_hint, ClusterInstall, ClusterVersionStatus, InstallKind,
    CLUSTER_VERSION_HINT_MARKER, COPERCEIVE_REPOSITORY,
};
use crate::hpc::{coperceive_argv, normalise_path, EnvironmentKind, ServerProfile};
use crate::slurm_adapter::{
    lacks_progress_flags, progress_document, progress_event, ProgressControl, RemoteRunner,
};
use crate::ssh::{quote_remote_argv, seconds_text, shell_quote, CommandResult, StreamError, StreamLimits};

pub const DETECT_SCHEMA: &str = "coperceive-cluster-detect-1";
pub const INDEX_SCHEMA: &str = "coperceive-cluster-index-1";
pub const PREVIEWS_SCHEMA: &str = "coperceive-cluster-previews-1";
pub const STATUS_SCHEMA: &str = "coperceive-cluster-scene-status-1";
const STATUS_TIMEOUT: Duration = Duration::from_secs(45);
const DETECT_TIMEOUT: Duration = Duration::from_secs(45);
const INDEX_TIMEOUT: Duration = Duration::from_secs(120);
/// Local limits of `dataset index --progress-json` ([`index_with_progress`]).
///
/// - First line, 120 s: today's whole index wall, kept as the start-up
///   allowance (not raised). On a loaded login node a V2V4Real test index (9
///   scenes) took 45-72 s end to end while its own work took 2.5-5 s; the rest
///   was SSH and Python start-up (importing the dataset modules alone took
///   45 s), all measured 2026-12-04.
/// - Idle, 60 s: once started, the command prints `loading` every 5 s while
///   it imports, then one line per scene and `checking` lines (at most one per
///   2 s) during the fingerprint walk, which took 0.57 s for 7,999 entries; a
///   minute of silence is a stuck call.
/// - Total, 600 s: the most one metadata index may hold a shared login node.
pub const INDEX_STREAM_LIMITS: StreamLimits = StreamLimits::new(
    INDEX_TIMEOUT,
    Duration::from_secs(60),
    Duration::from_secs(600),
);
pub const CAPABILITIES_SCHEMA: &str = "coperceive-capabilities-1";
/// What the dataset commands need from the server's coperceive (see `coperceive capabilities`).
pub const CLUSTER_DATASETS_CAPABILITY: &str = "cluster-datasets-5";
/// `dataset index` and `remote scan` take `--progress-json` (see `coperceive capabilities`).
pub const PROGRESS_CAPABILITY: &str = "cluster-progress-1";
/// What [`index_with_progress`]'s first attempt needs; a cached probe that
/// answered without it means the plain command goes first
/// ([`VersionCache::known_to_lack`]).
pub const INDEX_PROGRESS_CAPABILITIES: &[&str] = &[PROGRESS_CAPABILITY];
/// What `cluster_coperceive_status` says when the probe got no answer (SSH
/// trouble, or [`PROBE_LIMITS`] before `capabilities` answered): nothing is
/// known about the copy, so no verdict and no banner.
pub const PROBE_UNANSWERED_MESSAGE: &str =
    "The cluster's coperceive did not answer the version check in time; nothing is known about its version yet.";
/// The probe's limits ([`probe_cluster`]), sized to the coperceive start-up
/// measured on a loaded login node (2026-12-04, PR-A spec): `capabilities` and
/// `--version` of a current build took 15-18 s, and v0.1.2's `--version`, which
/// imports every module eagerly, took 87.6 s.
///
/// - First line, 60 s: until `capabilities` prints its line (or an old build's
///   refusal gives the missing marker), over three times the current build's
///   start-up. A v0.1.2 copy on the most loaded node can still miss it; the
///   probe then has no answer, explains nothing and is not kept.
/// - Idle, 30 s: after that the script prints the install facts (one
///   `find_spec` that does not import coperceive, two `git rev-parse`) and,
///   only for a build without `capabilities`, `--version`, its one other
///   start-up. Lines that arrived before a stop still count.
/// - Total, 90 s: the most the probe holds a login node, or a caller.
///
/// Only the script's own lines count for the limits ([`is_probe_line`]).
const PROBE_LIMITS: StreamLimits = StreamLimits::new(
    Duration::from_secs(60),
    Duration::from_secs(30),
    Duration::from_secs(90),
);
const MISSING_MARKER: &str = "coperceive-capabilities-missing";

/// What the server's coperceive says it supports.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum RemoteSupport {
    Supported { version: String },
    /// `update` is the whole sentence that says how to update the copy
    /// ([`ClusterVersionStatus::update_instruction`]).
    TooOld { found: String, update: String },
    /// The probe itself did not answer (ssh trouble, no coperceive at all).
    Unknown,
}

impl RemoteSupport {
    /// The user-facing sentence for a build that is too old, if it is.
    pub fn too_old_message(&self) -> Option<String> {
        match self {
            RemoteSupport::TooOld { found, update } => Some(format!(
                "coperceive on this server is too old for cluster datasets (found {found}, need \
                 a build with {CLUSTER_DATASETS_CAPABILITY}). {update}"
            )),
            _ => None,
        }
    }
}

/// One fixed read-only script that reads what the server's coperceive is, in
/// this order:
///
/// 1. the `capabilities` JSON line, or the missing marker for a build without
///    that command;
/// 2. when that JSON has no `install` block (every build before it) and the
///    argv is `<python> -m coperceive`: `LOCATION=`, the directory holding the
///    package (found with `importlib.util.find_spec`, which does not import it;
///    older builds import their heavy modules eagerly), and for a git checkout
///    `GIT=1`, `GIT_COMMIT=` and `GIT_REF=` (git looks no higher than that
///    directory, so a copy inside another repository is not misread);
/// 3. only for a build without `capabilities` (the missing marker): `VERSION=`
///    and the first line of `--version`. Every build with `capabilities`
///    reports its version there, so coperceive starts once; `--version` stays
///    last because it is a second start-up.
///
/// Every failing step prints nothing, and no remote output is used in a
/// command. The script only reads.
pub fn capability_probe_command(profile: &ServerProfile) -> String {
    let argv = coperceive_argv(profile, &[]);
    let quoted = argv.iter().map(|part| shell_quote(part)).collect::<Vec<_>>().join(" ");
    format!(
        r#"sh -c '# coperceive-check:capabilities
missing=0
if caps=$("$@" capabilities 2>/dev/null) && [ -n "$caps" ]; then printf "%s\n" "$caps"; else echo {MISSING_MARKER}; missing=1; fi
case "$caps" in
  *"\"install\""*) ;;
  *)
    if [ "$2" = "-m" ]; then
      loc=$("$1" -c "import importlib.util, os; spec = importlib.util.find_spec(\"coperceive\"); print(os.path.dirname(os.path.dirname(os.path.abspath(spec.origin))))" 2>/dev/null)
      if [ -n "$loc" ]; then
        printf "LOCATION=%s\n" "$loc"
        if [ -e "$loc/.git" ]; then
          echo GIT=1
          printf "GIT_COMMIT=%s\n" "$(GIT_CEILING_DIRECTORIES="$(dirname "$loc")" git -C "$loc" rev-parse HEAD 2>/dev/null)"
          printf "GIT_REF=%s\n" "$(GIT_CEILING_DIRECTORIES="$(dirname "$loc")" git -C "$loc" rev-parse --abbrev-ref HEAD 2>/dev/null)"
        else
          echo GIT=0
        fi
      fi
    fi
    ;;
esac
if [ "$missing" = 1 ]; then printf "VERSION=%s\n" "$("$@" --version 2>/dev/null | head -n 1)"; fi
exit 0' sh {quoted}"#
    )
}

/// What one probe read: the capability gate and the version status.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ClusterProbe {
    pub support: RemoteSupport,
    pub status: ClusterVersionStatus,
    /// False when the script printed nothing it would always print (SSH
    /// trouble, or a stop before `capabilities` answered). Such a probe
    /// explains no error and is not cached.
    pub answered: bool,
    /// The `capabilities` list the copy reported; empty for a build without
    /// that command (the missing marker) and for a probe without an answer.
    pub capabilities: Vec<String>,
    /// When the probe started, in [`probe_cluster`]'s start order for this app
    /// session (1, 2, …); 0 for output parsed without running a probe. The
    /// session cache never lets a probe replace or drop one that started
    /// later ([`VersionCache::remember`]).
    pub started: u64,
}

impl ClusterProbe {
    /// The version status, or [`PROBE_UNANSWERED_MESSAGE`] when the probe got
    /// no answer: its status then compares nothing the cluster said, and
    /// showing it would warn about an "old copy" that may be current.
    pub fn known_status(&self) -> Result<ClusterVersionStatus, String> {
        if self.answered {
            Ok(self.status.clone())
        } else {
            Err(PROBE_UNANSWERED_MESSAGE.to_string())
        }
    }

    /// True when this probe answered and the copy lacks one of `needs` (a
    /// build without `capabilities` lacks them all). A probe without an
    /// answer knows nothing, so it is false.
    pub fn lacks_any(&self, needs: &[&str]) -> bool {
        self.answered
            && needs
                .iter()
                .any(|need| !self.capabilities.iter().any(|have| have == need))
    }
}

/// The value after `key` on the first line that starts with it, if not empty.
fn probe_field<'a>(lines: &[&'a str], key: &str) -> Option<&'a str> {
    lines
        .iter()
        .copied()
        .find_map(|line| line.strip_prefix(key))
        .map(str::trim)
        .filter(|value| !value.is_empty())
}

fn is_python_m(argv: &[String]) -> bool {
    argv.len() >= 3 && argv[1] == "-m"
}

/// How the copy is installed, from the `install` block of `capabilities` or,
/// for an older build, from the probe's `LOCATION=`/`GIT*=` lines.
#[derive(Debug, Default)]
struct InstallFacts {
    location: Option<String>,
    git: bool,
    git_commit: Option<String>,
    git_ref: Option<String>,
    /// PEP 610 `dir_info.editable`; None when no distribution is installed.
    editable: Option<bool>,
    /// PEP 610 `vcs_info`: installed with `pip install git+…`.
    from_git: bool,
}

impl InstallFacts {
    fn from_block(block: &Value) -> Self {
        let text = |value: Option<&Value>| {
            value
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|text| !text.is_empty())
                .map(str::to_string)
        };
        let git = block.get("git").filter(|git| git.is_object());
        let direct_url = block
            .get("direct_url")
            .and_then(Value::as_str)
            .and_then(|text| serde_json::from_str::<Value>(text).ok());
        InstallFacts {
            location: text(block.get("location")),
            git: git.is_some(),
            git_commit: text(git.and_then(|git| git.get("commit"))),
            git_ref: text(git.and_then(|git| git.get("ref"))),
            editable: block.get("editable").and_then(Value::as_bool),
            from_git: direct_url.is_some_and(|url| url.get("vcs_info").is_some()),
        }
    }

    fn from_lines(lines: &[&str]) -> Self {
        let value = |key: &str| probe_field(lines, key).map(str::to_string);
        InstallFacts {
            location: value("LOCATION="),
            git: lines.contains(&"GIT=1"),
            git_commit: value("GIT_COMMIT="),
            git_ref: value("GIT_REF="),
            editable: None,
            from_git: false,
        }
    }

    fn into_install(self, profile: &ServerProfile) -> ClusterInstall {
        let kind = if profile.environment.kind == EnvironmentKind::Container {
            InstallKind::Container
        } else if self.git && self.location.is_some() {
            InstallKind::GitCheckout
        } else if self.editable == Some(true) {
            InstallKind::Editable
        } else if self.from_git {
            InstallKind::PipGit
        } else if !is_python_m(&coperceive_argv(profile, &[])) {
            InstallKind::BareCommand
        } else if self.editable == Some(false) {
            InstallKind::Wheel
        } else {
            InstallKind::Unknown
        };
        let (git_commit, git_ref) = if kind == InstallKind::GitCheckout {
            (self.git_commit, self.git_ref)
        } else {
            (None, None)
        };
        ClusterInstall {
            kind,
            location: self.location,
            git_commit,
            git_ref,
        }
    }
}

/// Read the probe's output. Pure, so the wording is unit-tested.
///
/// The version compared with the app is the one `capabilities` reports, else
/// the `--version` line's.
pub fn parse_probe(profile: &ServerProfile, app_version: &str, stdout: &str) -> ClusterProbe {
    let lines: Vec<&str> = stdout.lines().map(str::trim).filter(|l| !l.is_empty()).collect();
    let capabilities = lines.iter().copied().find_map(|line| {
        serde_json::from_str::<Value>(line)
            .ok()
            .filter(|document| document.get("schema").and_then(Value::as_str) == Some(CAPABILITIES_SCHEMA))
    });
    let missing = lines.contains(&MISSING_MARKER);
    let listed: Vec<String> = capabilities
        .as_ref()
        .and_then(|document| document.get("capabilities"))
        .and_then(Value::as_array)
        .map(|list| list.iter().filter_map(Value::as_str).map(str::to_string).collect())
        .unwrap_or_default();
    let version_line = probe_field(&lines, "VERSION=");
    let reported = capabilities
        .as_ref()
        .and_then(|document| document.get("version"))
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|version| !version.is_empty());
    let found = reported
        .map(str::to_string)
        .or_else(|| version_line.and_then(crate::detect::parse_coperceive_version));
    let facts = match capabilities.as_ref().and_then(|document| document.get("install")) {
        Some(block) if block.is_object() => InstallFacts::from_block(block),
        _ => InstallFacts::from_lines(&lines),
    };
    let status = version_status(profile, app_version, found, facts.into_install(profile));
    let support = if capabilities.is_some() {
        let version = reported.unwrap_or("unknown");
        let supported = listed.iter().any(|item| item == CLUSTER_DATASETS_CAPABILITY);
        if supported {
            RemoteSupport::Supported { version: version.to_string() }
        } else {
            RemoteSupport::TooOld {
                found: format!("coperceive {version} without {CLUSTER_DATASETS_CAPABILITY}"),
                update: status.update_instruction(),
            }
        }
    } else if missing {
        let found = match version_line {
            Some(line) if line.starts_with("coperceive ") && !line.contains("error") && line.len() <= 80 => {
                format!("{line}, which has no capabilities command")
            }
            _ => "a build without the capabilities command".to_string(),
        };
        RemoteSupport::TooOld {
            found,
            update: status.update_instruction(),
        }
    } else {
        RemoteSupport::Unknown
    };
    ClusterProbe {
        support,
        status,
        answered: capabilities.is_some() || missing,
        capabilities: listed,
        started: 0,
    }
}

/// [`parse_probe`]'s capability gate alone.
pub fn parse_capability_probe(profile: &ServerProfile, app_version: &str, stdout: &str) -> RemoteSupport {
    parse_probe(profile, app_version, stdout).support
}

/// The version status for `found`, with the update command and note for
/// `install`.
pub fn version_status(
    profile: &ServerProfile,
    app_version: &str,
    found: Option<String>,
    install: ClusterInstall,
) -> ClusterVersionStatus {
    let (update, update_note) = update_command(profile, &install, app_version);
    ClusterVersionStatus::new(found, app_version, install, update, update_note)
}

/// The exact command that moves the server's coperceive to this app's release
/// ([`target_ref`]), by how it is installed, and a note in words when the
/// command alone is not enough. The command is always runnable as it is (the
/// web offers to copy it); prose goes in the note only.
///
/// - a git checkout: fetch the tags, check out the release, reinstall it
///   editable (a release may add dependencies, so they are installed too);
/// - pip from git, editable without git, a wheel or unknown: pip from the
///   repository at the release;
/// - a bare command: the same with plain `pip`, and the note "in the
///   environment that provides <cmd>" (the interpreter is not known);
/// - a container: no command (empty), and the note "Rebuild the image …",
///   a sentence of its own (the web shows it in place of a command).
pub fn update_command(
    profile: &ServerProfile,
    install: &ClusterInstall,
    app_version: &str,
) -> (String, Option<String>) {
    let argv = coperceive_argv(profile, &[]);
    let command = argv.first().map(String::as_str).unwrap_or("coperceive");
    let python = is_python_m(&argv).then(|| shell_quote(&argv[0]));
    let reference = target_ref(app_version);
    let elsewhere = || Some(format!("in the environment that provides {command}"));
    match (install.kind, install.location.as_deref()) {
        (InstallKind::Container, _) => {
            let image = profile
                .environment
                .container_image
                .as_deref()
                .map(str::trim)
                .filter(|image| !image.is_empty());
            let note = match image {
                Some(image) => format!("Rebuild the image {image} with coperceive {}.", app_version.trim()),
                None => format!("Rebuild the image with coperceive {}.", app_version.trim()),
            };
            (String::new(), Some(note))
        }
        (InstallKind::GitCheckout, Some(dir)) => {
            let dir = shell_quote(dir);
            let checkout = format!(
                "git -C {dir} fetch --tags origin && git -C {dir} checkout {}",
                shell_quote(&reference)
            );
            match &python {
                Some(python) => (format!("{checkout} && {python} -m pip install -e {dir}"), None),
                None => (format!("{checkout} && pip install -e {dir}"), elsewhere()),
            }
        }
        _ => {
            let source = shell_quote(&format!("{COPERCEIVE_REPOSITORY}@{reference}"));
            match &python {
                Some(python) => (format!("{python} -m pip install --upgrade {source}"), None),
                None => (format!("pip install --upgrade {source}"), elsewhere()),
            }
        }
    }
}

/// A line the probe script prints itself: the `capabilities` JSON, the
/// missing marker, or one of its `KEY=` lines. Only these count for
/// [`PROBE_LIMITS`], so a login-shell banner does not end the start-up
/// allowance.
fn is_probe_line(line: &str) -> bool {
    let line = line.trim();
    line.starts_with('{')
        || line == MISSING_MARKER
        || ["LOCATION=", "GIT=", "GIT_COMMIT=", "GIT_REF=", "VERSION="]
            .iter()
            .any(|key| line.starts_with(key))
}

/// The start order of [`probe_cluster`] calls in this app session.
static PROBE_STARTS: AtomicU64 = AtomicU64::new(1);

/// Run the probe: one SSH command under [`PROBE_LIMITS`]. Lines that arrived
/// before a stop still count, so a slow `--version` on a loaded login node does
/// not lose what `capabilities` already said. The probe is stamped with its
/// start order ([`ClusterProbe::started`]) before it runs.
pub fn probe_cluster(runner: &dyn RemoteRunner, profile: &ServerProfile, app_version: &str) -> ClusterProbe {
    let started = PROBE_STARTS.fetch_add(1, Ordering::SeqCst);
    let never = AtomicBool::new(false);
    let mut received = String::new();
    let outcome = runner.run_streaming(
        &capability_probe_command(profile),
        PROBE_LIMITS,
        &never,
        &mut |line: &str| {
            received.push_str(line);
            received.push('\n');
            is_probe_line(line)
        },
    );
    let stdout = match &outcome {
        Ok(result) => result.stdout.as_str(),
        Err(_) => received.as_str(),
    };
    let mut probe = parse_probe(profile, app_version, stdout);
    probe.started = started;
    probe
}

/// One probe running through [`VersionCache::probe`] or
/// [`VersionCache::probe_since`]; callers for the same profile that arrive
/// meanwhile wait for its answer ([`VersionCache::probe_since`] callers only
/// when it began late enough).
#[derive(Debug)]
struct Flight {
    /// When the flight began, just before its probe started.
    opened: Instant,
    answer: Mutex<Option<ClusterProbe>>,
    finished: Condvar,
}

impl Flight {
    fn new() -> Self {
        Self {
            opened: Instant::now(),
            answer: Mutex::new(None),
            finished: Condvar::new(),
        }
    }

    /// Whether a caller may wait for this flight's answer: any caller when
    /// `since` is None, else only when the flight began after `since`.
    fn answers_since(&self, since: Option<Instant>) -> bool {
        match since {
            Some(since) => self.opened > since,
            None => true,
        }
    }

    fn wait(&self) -> ClusterProbe {
        let mut answer = self.answer.lock().unwrap_or_else(PoisonError::into_inner);
        loop {
            if let Some(probe) = answer.as_ref() {
                return probe.clone();
            }
            answer = self.finished.wait(answer).unwrap_or_else(PoisonError::into_inner);
        }
    }
}

/// Ends a [`Flight`] however its probe ends: waiters get the answer, or one
/// without an answer if the probe panicked, and the profile is free again.
struct FlightGuard<'a> {
    cache: &'a VersionCache,
    profile_id: &'a str,
    flight: Arc<Flight>,
    unanswered: ClusterProbe,
}

impl FlightGuard<'_> {
    fn finish(self, probe: &ClusterProbe) {
        *self.flight.answer.lock().unwrap_or_else(PoisonError::into_inner) = Some(probe.clone());
    }
}

impl Drop for FlightGuard<'_> {
    fn drop(&mut self) {
        {
            let mut answer = self.flight.answer.lock().unwrap_or_else(PoisonError::into_inner);
            if answer.is_none() {
                *answer = Some(self.unanswered.clone());
            }
        }
        let mut probing = self.cache.probing.lock().unwrap_or_else(PoisonError::into_inner);
        if probing
            .get(self.profile_id)
            .is_some_and(|running| Arc::ptr_eq(running, &self.flight))
        {
            probing.remove(self.profile_id);
        }
        drop(probing);
        self.flight.finished.notify_all();
    }
}

/// This app session's probe per server profile, so a failing dataset command
/// or a Browse error does not probe again (a probe holds the login node for up
/// to [`PROBE_LIMITS`]' 90 s). Test connection and `cluster_coperceive_status`
/// with `refresh` replace the entry.
///
/// Probing is single-flight per profile ([`VersionCache::probe`]; only
/// [`VersionCache::probe_since`] starts its own probe beside one that began
/// too early), and the entry is always the answer of the probe that started last
/// ([`VersionCache::remember`]), whichever finishes first.
#[derive(Debug, Default)]
pub struct VersionCache {
    probes: Mutex<HashMap<String, ClusterProbe>>,
    /// The profiles with a probe running through [`VersionCache::probe`] or
    /// [`VersionCache::probe_since`] (the one that started last).
    probing: Mutex<HashMap<String, Arc<Flight>>>,
}

impl VersionCache {
    /// The probe kept for this profile, without probing.
    pub fn cached(&self, profile_id: &str) -> Option<ClusterProbe> {
        self.probes.lock().ok()?.get(profile_id).cloned()
    }

    /// Drop the profile's kept probe: Test connection found no coperceive, so
    /// an earlier verdict no longer describes the server.
    pub fn forget(&self, profile_id: &str) {
        if let Ok(mut probes) = self.probes.lock() {
            probes.remove(profile_id);
        }
    }

    /// True when the profile's kept probe answered and the copy lacks one of
    /// `needs` ([`ClusterProbe::lacks_any`]). Reads the cache only and never
    /// probes: a cluster command uses it to start with the plain command on a
    /// build known to be old (a v0.1.2 start-up alone, 45-90 s on a loaded
    /// login node, can outlast the first-line limit before argparse refuses
    /// the new flags). No kept probe, or one without an answer, is false.
    pub fn known_to_lack(&self, profile_id: &str, needs: &[&str]) -> bool {
        self.cached(profile_id).is_some_and(|probe| probe.lacks_any(needs))
    }

    /// Whether a cluster command for this profile starts with the plain
    /// command (no `--progress-json`). `refused_before` says a command found
    /// this session that the build refused the new flags. A kept probe that
    /// answered decides, either way: an answer that lists every one of `needs`
    /// means the copy was updated since (Test connection or a refresh keeps
    /// the newer answer), so the old refusal no longer applies; one that lacks
    /// any of them means plain. Without a kept answer, `refused_before` decides.
    /// Reads the cache only and never probes.
    pub fn starts_plain(&self, profile_id: &str, needs: &[&str], refused_before: bool) -> bool {
        match self.cached(profile_id) {
            Some(probe) if probe.answered => probe.lacks_any(needs),
            _ => refused_before,
        }
    }

    /// Drop the kept answer when it lists every one of `needs`: a command was
    /// just refused those flags, so the answer describes another build (the
    /// command line changed since) and would otherwise win in
    /// [`VersionCache::starts_plain`] every time. An answer that lacks one of
    /// them agrees with the refusal and stays.
    pub fn forget_contradicted(&self, profile_id: &str, needs: &[&str]) {
        if !self.starts_plain(profile_id, needs, true) {
            self.forget(profile_id);
        }
    }

    /// Keep an answered probe; one that got no answer removes the profile's
    /// entry instead, which is stale after a refresh. Either only when the kept
    /// entry did not start later ([`ClusterProbe::started`]): a probe that
    /// started earlier and finished later (a card's probe stopped at its limit
    /// after Test connection answered) never replaces or drops a newer answer.
    pub fn remember(&self, profile_id: &str, probe: &ClusterProbe) {
        if profile_id.trim().is_empty() {
            return;
        }
        if let Ok(mut probes) = self.probes.lock() {
            if probes.get(profile_id).is_some_and(|kept| kept.started > probe.started) {
                return;
            }
            if probe.answered {
                probes.insert(profile_id.to_string(), probe.clone());
            } else {
                probes.remove(profile_id);
            }
        }
    }

    /// The kept probe, or a new one (always new with `refresh`).
    ///
    /// Single-flight per profile: a caller that finds a probe for the profile
    /// already running here waits for it and gets its answer instead of
    /// starting coperceive on the login node a second time. That includes a
    /// `refresh` caller: the running probe was started for the same question
    /// and answers it as freshly. When a probe that started later has been kept
    /// meanwhile (Test connection), that newer answer is returned.
    pub fn probe(
        &self,
        runner: &dyn RemoteRunner,
        profile: &ServerProfile,
        profile_id: &str,
        app_version: &str,
        refresh: bool,
    ) -> ClusterProbe {
        self.probe_joining(runner, profile, profile_id, app_version, refresh, None)
    }

    /// A new probe, as [`VersionCache::probe`] with `refresh`, whose answer
    /// comes from a probe that began after `since`: the copy changed at
    /// `since` (an update ended), so an answer from before is stale. A probe
    /// already running for the profile is joined only when it began after
    /// `since`. An older one is left to answer its own callers, and this one
    /// takes its place for the callers that arrive from now on.
    pub fn probe_since(
        &self,
        runner: &dyn RemoteRunner,
        profile: &ServerProfile,
        profile_id: &str,
        app_version: &str,
        since: Instant,
    ) -> ClusterProbe {
        self.probe_joining(runner, profile, profile_id, app_version, true, Some(since))
    }

    fn probe_joining(
        &self,
        runner: &dyn RemoteRunner,
        profile: &ServerProfile,
        profile_id: &str,
        app_version: &str,
        refresh: bool,
        since: Option<Instant>,
    ) -> ClusterProbe {
        if !refresh {
            if let Some(probe) = self.cached(profile_id) {
                return probe;
            }
        }
        if profile_id.trim().is_empty() {
            return probe_cluster(runner, profile, app_version);
        }
        let flight = {
            let mut probing = self.probing.lock().unwrap_or_else(PoisonError::into_inner);
            let joinable = probing
                .get(profile_id)
                .filter(|running| running.answers_since(since))
                .cloned();
            match joinable {
                Some(running) => Err(running),
                None => {
                    // A probe that ended since the check above has been kept by now.
                    if !refresh {
                        if let Some(probe) = self.cached(profile_id) {
                            return probe;
                        }
                    }
                    // Replaces an older flight: that one's guard frees the
                    // profile only while the entry is still its own.
                    let flight = Arc::new(Flight::new());
                    probing.insert(profile_id.to_string(), Arc::clone(&flight));
                    Ok(flight)
                }
            }
        };
        let flight = match flight {
            Ok(flight) => flight,
            Err(running) => return running.wait(),
        };
        let guard = FlightGuard {
            cache: self,
            profile_id,
            flight,
            unanswered: parse_probe(profile, app_version, ""),
        };
        let probe = probe_cluster(runner, profile, app_version);
        self.remember(profile_id, &probe);
        let answer = self
            .cached(profile_id)
            .filter(|kept| kept.started > probe.started)
            .unwrap_or(probe);
        guard.finish(&answer);
        answer
    }

    /// How many callers wait for the profile's running probe (tests only).
    #[cfg(test)]
    fn waiting(&self, profile_id: &str) -> usize {
        self.probing
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .get(profile_id)
            // The map and the probing caller hold one each.
            .map_or(0, |flight| Arc::strong_count(flight).saturating_sub(2))
    }
}

/// How many request ids cancelled before their command registered
/// [`CancelRegistry`] keeps; the oldest goes first.
pub const EARLY_CANCELS_KEPT: usize = 64;

/// The cancel flags of the running cluster commands (`remote_scan`,
/// `dataset_index`, `dataset_detect`) by the web's request id, and the last
/// [`EARLY_CANCELS_KEPT`] ids cancelled before their command registered.
///
/// A command registers when the async runtime first runs it, so the web's
/// cancel (a view that unmounts right after it started the command) can arrive
/// first. That cancel is kept, and the command then starts already cancelled.
/// Both lists share one lock, so a cancel is never lost between them.
#[derive(Debug, Default)]
pub struct CancelRegistry {
    lists: Mutex<CancelLists>,
}

#[derive(Debug, Default)]
struct CancelLists {
    running: HashMap<String, Arc<AtomicBool>>,
    early: VecDeque<String>,
}

impl CancelRegistry {
    /// The new command's cancel flag, listed under `request_id`; already set
    /// when a cancel for that id came first (which is then used up).
    pub fn register(&self, request_id: &str) -> Arc<AtomicBool> {
        let mut lists = self.lists.lock().unwrap_or_else(PoisonError::into_inner);
        let cancelled = match lists.early.iter().position(|id| id == request_id) {
            Some(at) => {
                lists.early.remove(at);
                true
            }
            None => false,
        };
        let cancel = Arc::new(AtomicBool::new(cancelled));
        lists.running.insert(request_id.to_string(), Arc::clone(&cancel));
        cancel
    }

    /// Set the running command's flag, or keep the id for a command that has
    /// not registered yet. An empty id is ignored, and so is a second call.
    pub fn cancel(&self, request_id: &str) {
        if request_id.trim().is_empty() {
            return;
        }
        let mut lists = self.lists.lock().unwrap_or_else(PoisonError::into_inner);
        if let Some(cancel) = lists.running.get(request_id) {
            cancel.store(true, Ordering::SeqCst);
            return;
        }
        if !lists.early.iter().any(|id| id == request_id) {
            lists.early.push_back(request_id.to_string());
            while lists.early.len() > EARLY_CANCELS_KEPT {
                lists.early.pop_front();
            }
        }
    }

    /// Unlist a command that ended. A later command may have reused the id;
    /// only the flag `register` gave this command is removed.
    pub fn release(&self, request_id: &str, cancel: &Arc<AtomicBool>) {
        let mut lists = self.lists.lock().unwrap_or_else(PoisonError::into_inner);
        if lists.running.get(request_id).is_some_and(|flag| Arc::ptr_eq(flag, cancel)) {
            lists.running.remove(request_id);
        }
    }

    /// How many ids wait for their command (tests only).
    #[cfg(test)]
    fn early(&self) -> Vec<String> {
        self.lists.lock().unwrap_or_else(PoisonError::into_inner).early.iter().cloned().collect()
    }
}

/// This app's version (the bundle version) and the session's [`VersionCache`]
/// for one profile: what the error funnel needs.
#[derive(Debug, Clone, Copy)]
pub struct VersionCheck<'a> {
    pub app_version: &'a str,
    pub profile_id: &'a str,
    pub cache: &'a VersionCache,
}

/// The error funnel for a dataset command that failed on the cluster.
///
/// An error that already carries the version hint is returned as it is.
/// Otherwise the profile's probe (kept for the session) replaces it with "too
/// old, update it with …" when the build cannot run cluster datasets at all,
/// and else appends the version hint ([`with_version_hint`]) when the copy is
/// older than the app, unversioned or unreadable. Same and Newer leave the
/// error unchanged, and so does a probe that got no answer. A kept "too old"
/// answer is probed again first: it replaces the error, and the copy may have
/// been updated since.
pub fn explain_failure(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    versions: &VersionCheck<'_>,
    error: String,
) -> String {
    if error.contains(CLUSTER_VERSION_HINT_MARKER) {
        return error;
    }
    let probe = match versions.cache.cached(versions.profile_id) {
        Some(kept) if !matches!(kept.support, RemoteSupport::TooOld { .. }) => kept,
        _ => versions.cache.probe(runner, profile, versions.profile_id, versions.app_version, true),
    };
    if let Some(message) = probe.support.too_old_message() {
        return message;
    }
    if !probe.answered {
        return error;
    }
    with_version_hint(error, &probe.status)
}

/// Why a dataset command gave no document: stopped by a limit or by Cancel
/// (the capability probe cannot explain that, and adds up to 90 s), or failed
/// on its own (the probe may explain it).
enum DocumentError {
    Stopped(String),
    Failed(String),
}

impl From<StreamError> for DocumentError {
    fn from(error: StreamError) -> Self {
        match error {
            StreamError::Failed(message) => DocumentError::Failed(message),
            stopped => DocumentError::Stopped(stopped.to_string()),
        }
    }
}

fn run_document(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    versions: &VersionCheck<'_>,
    args: &[String],
    timeout: Duration,
    expected_schema: &str,
    cancel: &AtomicBool,
) -> Result<Value, String> {
    match run_document_once(runner, profile, args, timeout, expected_schema, cancel) {
        Ok(document) => Ok(document),
        Err(DocumentError::Stopped(message)) => Err(message),
        Err(DocumentError::Failed(error)) => Err(explain_failure(runner, profile, versions, error)),
    }
}

/// The line sent over SSH for a dataset command, every word quoted. A dialog that shows
/// such a command shows this text.
fn document_command(profile: &ServerProfile, args: &[String]) -> String {
    quote_remote_argv(&coperceive_argv(profile, args))
}

/// One wall clock of `timeout` (the command prints its document at the end),
/// with the pipes drained while it runs; `cancel` stops it (Cancel, or a
/// reply nobody waits for).
fn run_document_once(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    args: &[String],
    timeout: Duration,
    expected_schema: &str,
    cancel: &AtomicBool,
) -> Result<Value, DocumentError> {
    let command = document_command(profile, args);
    // One wall clock: every line counts.
    let result = runner.run_streaming(&command, StreamLimits::wall(timeout), cancel, &mut |_| true)?;
    read_document(&result, &result.stdout, expected_schema).map_err(DocumentError::Failed)
}

/// The dataset document in `stdout` (the command's whole stdout, or the
/// `result` event's document), or the command's own error.
fn read_document(result: &CommandResult, stdout: &str, expected_schema: &str) -> Result<Value, String> {
    let stdout = stdout.trim();
    if !stdout.is_empty() {
        if let Ok(document) = serde_json::from_str::<Value>(stdout) {
            if document.get("status").and_then(Value::as_str) == Some("error") {
                return Err(document
                    .get("error")
                    .or_else(|| document.get("reason"))
                    .and_then(Value::as_str)
                    .filter(|text| !text.trim().is_empty())
                    .unwrap_or("The cluster refused the dataset request.")
                    .to_string());
            }
            if document.get("schema").and_then(Value::as_str) == Some(expected_schema) {
                return Ok(document);
            }
        }
    }
    if !result.success {
        let detail = if result.stderr.trim().is_empty() {
            "the cluster command failed"
        } else {
            result.stderr.trim()
        };
        return Err(format!("Dataset command failed: {detail}"));
    }
    Err("The cluster returned an unexpected dataset document. Update coperceive on the server and try again.".to_string())
}

/// Identify the built-in adapter and split for a raw path on the server.
pub fn detect(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    versions: &VersionCheck<'_>,
    path: &str,
) -> Result<Value, String> {
    detect_with_cancel(runner, profile, versions, path, &AtomicBool::new(false))
}

/// [`detect`] that `cancel` stops: its local ssh is killed and the error is
/// the plain "Stopped." with no capability probe. The Browse view cancels a
/// detect when the user moves to another row, so stepping through a folder
/// leaves no detects running on the login node.
pub fn detect_with_cancel(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    versions: &VersionCheck<'_>,
    path: &str,
    cancel: &AtomicBool,
) -> Result<Value, String> {
    if path.trim().is_empty() {
        return Err("Choose a raw dataset path on the cluster.".to_string());
    }
    run_document(
        runner,
        profile,
        versions,
        &[
            "dataset".to_string(),
            "detect".to_string(),
            "--path".to_string(),
            path.trim().to_string(),
        ],
        DETECT_TIMEOUT,
        DETECT_SCHEMA,
        cancel,
    )
}

/// The command line of the read-only streamer for viewing a prepared dataset
/// over SSH (no Slurm job): one long-lived `ssh` to `coperceive dataset stream`,
/// allowed to read the cache split directory and the dataset's raw root. Every
/// remote argument is shell-quoted; file paths later travel only on stdin.
pub fn stream_argv(
    ssh_bin: &str,
    target: &crate::ssh::SshTarget,
    profile: &ServerProfile,
    cache_root: &str,
    raw_root: &str,
) -> Vec<String> {
    let mut args = vec![
        "dataset".to_string(),
        "stream".to_string(),
        "--root".to_string(),
        cache_root.to_string(),
    ];
    // A run whose model reads no raw data (Open predictions on a plan without a raw
    // root) streams the prepared scenes only.
    if !raw_root.is_empty() {
        args.extend(["--root".to_string(), raw_root.to_string()]);
    }
    let remote = crate::hpc::coperceive_argv(profile, &args);
    let mut argv = vec![ssh_bin.to_string()];
    argv.extend(crate::ssh::build_ssh_command_for(target, &quote_remote_argv(&remote)));
    argv
}

/// The `dataset previews` arguments for this profile's cache.
fn previews_args(profile: &ServerProfile, remove: bool) -> Result<Vec<String>, String> {
    let results = crate::hpc::normalise_path(&profile.results_root, "results_root")?;
    let mut args = vec![
        "dataset".to_string(),
        "previews".to_string(),
        "--cache-root".to_string(),
        format!("{}/coperceive-cache", results.trim_end_matches('/')),
    ];
    if remove {
        args.push("--remove".to_string());
    }
    Ok(args)
}

/// The command that deletes this profile's camera previews, as the confirmation dialog shows
/// it and [`previews`] runs it. Contacts nothing.
pub fn remove_previews_command(profile: &ServerProfile) -> Result<String, String> {
    Ok(document_command(profile, &previews_args(profile, true)?))
}

/// Disk used by camera previews in this profile's cache; with `remove`, delete
/// them (only them). `remove` is the command the user confirmed: another text than
/// [`remove_previews_command`]'s is refused and nothing runs.
pub fn previews(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    versions: &VersionCheck<'_>,
    remove: Option<&str>,
) -> Result<Value, String> {
    if let Some(confirmed) = remove {
        if remove_previews_command(profile)? != confirmed {
            return Err(
                "The command changed after it was shown (the server profile was edited). Nothing \
                 was removed. Open the dialog again to see the new command."
                    .to_string(),
            );
        }
    }
    let args = previews_args(profile, remove.is_some())?;
    run_document(runner, profile, versions, &args, INDEX_TIMEOUT, PREVIEWS_SCHEMA, &AtomicBool::new(false))
}

/// The `dataset index` arguments, checked locally first.
fn index_args(adapter: &str, raw_root: &str, split: Option<&str>) -> Result<Vec<String>, String> {
    let adapter = adapter.trim();
    if !matches!(adapter, "griffin" | "opv2v" | "v2xset" | "v2v4real" | "dair-v2x-c") {
        return Err(format!("{adapter:?} is not a built-in cluster adapter."));
    }
    if raw_root.trim().is_empty() {
        return Err("Choose the raw dataset root on the cluster.".to_string());
    }
    let mut args = vec![
        "dataset".to_string(),
        "index".to_string(),
        "--adapter".to_string(),
        adapter.to_string(),
        "--raw-root".to_string(),
        raw_root.trim().to_string(),
    ];
    if let Some(split) = split.map(str::trim).filter(|split| !split.is_empty()) {
        args.push("--split".to_string());
        args.push(split.to_string());
    }
    Ok(args)
}

/// List every scene of one split of a raw dataset. Metadata only; writes
/// nothing. `split` is the one `detect` returned; without it a root holding
/// several splits is refused by the server rather than guessed.
pub fn index(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    versions: &VersionCheck<'_>,
    adapter: &str,
    raw_root: &str,
    split: Option<&str>,
) -> Result<Value, String> {
    let args = index_args(adapter, raw_root, split)?;
    run_document(runner, profile, versions, &args, INDEX_TIMEOUT, INDEX_SCHEMA, &AtomicBool::new(false))
}

/// The progress event [`index_with_progress`] sends itself before it runs the
/// plain `dataset index` of a build without `--progress-json`: the web then
/// shows "Indexing scenes on the cluster (metadata only)…", not "Starting".
pub const PLAIN_INDEX_EVENT: &str = "plain";

/// "v2v4real test", or the adapter alone without a split.
fn dataset_label(adapter: &str, split: Option<&str>) -> String {
    match split.map(str::trim).filter(|split| !split.is_empty()) {
        Some(split) => format!("{} {split}", adapter.trim()),
        None => adapter.trim().to_string(),
    }
}

/// The last thing an index reported, for the message when it stops.
#[derive(Debug, Default, Clone, PartialEq, Eq)]
enum IndexStage {
    #[default]
    Started,
    Loading,
    Listing,
    Scenes { total: u64 },
    Scene { done: u64, total: u64 },
    Checking { entries: u64 },
}

impl IndexStage {
    /// Follow one progress event; other events leave the stage as it was.
    fn follow(&mut self, event: &Value) {
        let number = |key: &str| event.get(key).and_then(Value::as_u64).unwrap_or(0);
        *self = match event.get("event").and_then(Value::as_str) {
            Some("started") => IndexStage::Started,
            Some("loading") => IndexStage::Loading,
            Some("listing") => IndexStage::Listing,
            Some("scenes") => IndexStage::Scenes { total: number("total") },
            Some("scene") => IndexStage::Scene { done: number("done"), total: number("total") },
            Some("checking") => IndexStage::Checking { entries: number("entries") },
            _ => return,
        };
    }

    fn describe(&self) -> String {
        match self {
            IndexStage::Started => "right after coperceive started".to_string(),
            IndexStage::Loading => "while coperceive was still loading".to_string(),
            IndexStage::Listing => "while listing the scenes".to_string(),
            IndexStage::Scenes { total } => format!("after finding {total} scenes"),
            IndexStage::Scene { done, total } => format!("after {done} of {total} scenes"),
            IndexStage::Checking { entries } => {
                format!("while checking the dataset's files, {entries} entries so far")
            }
        }
    }
}

/// The user's words for an index stopped by a limit, by Cancel or by local SSH
/// trouble. `progress` says whether the command printed progress lines (so the
/// first-line limit covered only the start-up).
fn index_stopped(error: &StreamError, label: &str, stage: &IndexStage, progress: bool) -> String {
    match error {
        StreamError::FirstLine(limit) if progress => format!(
            "Starting coperceive on the cluster's login node took longer than {}, so {label} was \
             not indexed. The login node may be busy; try again.",
            seconds_text(*limit)
        ),
        StreamError::FirstLine(limit) => format!(
            "The cluster did not answer within {}, so {label} was not indexed. The login node may \
             be busy; try again.",
            seconds_text(*limit)
        ),
        StreamError::Idle(limit) => format!(
            "Indexing {label} stopped answering for {} ({}).",
            seconds_text(*limit),
            stage.describe()
        ),
        StreamError::Total(limit) => format!(
            "Indexing {label} took longer than {} ({}) and was stopped to keep the login node \
             light. Try again later.",
            seconds_text(*limit),
            stage.describe()
        ),
        StreamError::Cancelled => format!("Stopped indexing {label}."),
        StreamError::TooLarge(_) => format!("Indexing {label} was stopped: {error}"),
        StreamError::Failed(message) => message.clone(),
    }
}

/// [`index`] with progress: `dataset index … --progress-json` under
/// [`ProgressControl::limits`] (see [`INDEX_STREAM_LIMITS`]), handing each
/// progress event except the result to `on_progress`. Only progress lines
/// count for the limits, so a login-shell line printed before coperceive
/// started leaves the 120 s start-up allowance in place.
///
/// A build without `--progress-json` (argparse exits 2 with "unrecognized
/// arguments") gets the plain command with one wall clock of
/// `limits.first_line` (today's 120 s), and `control.no_progress` is set so the
/// caller skips the refused attempt for this profile from then on. Before the
/// plain command runs, `on_progress` gets one `{"event": "plain"}`
/// ([`PLAIN_INDEX_EVENT`]), also when `control.no_progress` was set up front.
/// A stop by a limit or by Cancel is reported as such, without the capability
/// probe; any
/// other failure goes through [`explain_failure`] as before.
#[allow(clippy::too_many_arguments)]
pub fn index_with_progress(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    versions: &VersionCheck<'_>,
    adapter: &str,
    raw_root: &str,
    split: Option<&str>,
    control: &ProgressControl<'_>,
    on_progress: &mut dyn FnMut(&Value),
) -> Result<Value, String> {
    let args = index_args(adapter, raw_root, split)?;
    let label = dataset_label(adapter, split);
    if !control.no_progress.load(Ordering::SeqCst) {
        let mut progress_args = args.clone();
        progress_args.push("--progress-json".to_string());
        let command = quote_remote_argv(&coperceive_argv(profile, &progress_args));
        let mut stage = IndexStage::default();
        let outcome = runner.run_streaming(&command, control.limits, control.cancel, &mut |line| {
            let Some(event) = progress_event(line) else {
                return false;
            };
            stage.follow(&event);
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
                let document = progress_document(&result.stdout);
                return read_document(&result, &document, INDEX_SCHEMA)
                    .map_err(|error| explain_failure(runner, profile, versions, error));
            }
            Err(StreamError::Failed(error)) => return Err(explain_failure(runner, profile, versions, error)),
            Err(error) => return Err(index_stopped(&error, &label, &stage, true)),
        }
    }
    // The app's own event: no progress lines follow, so the caller shows the
    // neutral "indexing" text rather than "starting" for the whole run.
    on_progress(&serde_json::json!({ "event": PLAIN_INDEX_EVENT }));
    let command = quote_remote_argv(&coperceive_argv(profile, &args));
    let outcome = runner.run_streaming(
        &command,
        StreamLimits::wall(control.limits.first_line),
        control.cancel,
        // One wall clock: every line counts.
        &mut |_| true,
    );
    match outcome {
        Ok(result) => read_document(&result, &result.stdout, INDEX_SCHEMA)
            .map_err(|error| explain_failure(runner, profile, versions, error)),
        Err(StreamError::Failed(error)) => Err(explain_failure(runner, profile, versions, error)),
        Err(error) => Err(index_stopped(&error, &label, &IndexStage::Started, false)),
    }
}

/// `dataset status --cache <cache>` on the login node, plus `--live-claims` when
/// asked. The error is returned as is; callers add [`explain_failure`].
pub fn status_once(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    cache: &str,
    live_claims: bool,
) -> Result<Value, String> {
    let mut args = vec![
        "dataset".to_string(),
        "status".to_string(),
        "--cache".to_string(),
        cache.to_string(),
    ];
    if live_claims {
        args.push("--live-claims".to_string());
    }
    let command = quote_remote_argv(&coperceive_argv(profile, &args));
    let result = runner.run(&command, STATUS_TIMEOUT, None)?;
    let unexpected = || "The cluster returned an unexpected dataset status document.".to_string();
    let document = serde_json::from_str::<Value>(result.stdout.trim()).map_err(|_| unexpected())?;
    // An error document also carries the status schema: check the error first.
    if let Some(error) = document.get("error").and_then(Value::as_str) {
        return Err(error.to_string());
    }
    if document.get("schema").and_then(Value::as_str) != Some(STATUS_SCHEMA) {
        return Err(unexpected());
    }
    Ok(document)
}

/// The scenes "Prepare remaining" submits, in index order: those the cache
/// does not know, and those not prepared, failed or stale. A preparing scene
/// is left out while a job still holds its claim (`live_claims`). A status
/// without `live_claims` (an older coperceive on the server) holds every
/// preparing scene. A prepare task still checks each claim itself.
pub fn remaining_scene_ids(index: &Value, status: &Value) -> Vec<String> {
    let states: HashMap<&str, &str> = status
        .get("scenes")
        .and_then(Value::as_array)
        .map(|rows| {
            rows.iter()
                .filter_map(|row| {
                    Some((
                        row.get("scene_id")?.as_str()?,
                        row.get("state").and_then(Value::as_str).unwrap_or(""),
                    ))
                })
                .collect()
        })
        .unwrap_or_default();
    let held: Option<HashSet<&str>> = status
        .get("live_claims")
        .and_then(Value::as_array)
        .map(|ids| ids.iter().filter_map(Value::as_str).collect());
    index
        .get("scenes")
        .and_then(Value::as_array)
        .map(|rows| {
            rows.iter()
                .filter_map(|row| row.get("scene_id").and_then(Value::as_str))
                .filter(|id| match states.get(id).copied() {
                    None => true,
                    Some("ready") => false,
                    Some("preparing") => held.as_ref().is_some_and(|held| !held.contains(id)),
                    Some(_) => true,
                })
                .map(str::to_string)
                .collect()
        })
        .unwrap_or_default()
}

/// Read the cache's status for "Prepare remaining" and pick its scenes. The
/// cache is the split the index named (`cache.relative_path`), where the
/// prepare job writes. An older coperceive refuses `--live-claims`; then the
/// plain status is read.
pub fn remaining_scenes(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    cache_relative: &str,
    index: &Value,
) -> Result<Vec<String>, String> {
    let cache = normalise_path(
        &format!("{}/{}", profile.results_root.trim_end_matches('/'), cache_relative),
        "cache root",
    )?;
    let status = match status_once(runner, profile, &cache, true) {
        Ok(document) => document,
        Err(_) => status_once(runner, profile, &cache, false)?,
    };
    Ok(remaining_scene_ids(index, &status))
}

#[cfg(test)]
mod tests {
    use std::sync::Mutex;

    use super::*;
    use crate::cluster_version::VersionVerdict;
    use crate::ssh::CommandResult;

    /// This app's version in the tests.
    const APP: &str = "0.1.3";

    /// A fresh session cache for one test (leaked: tests only), so each test
    /// starts without a kept probe.
    fn versions() -> VersionCheck<'static> {
        VersionCheck {
            app_version: APP,
            profile_id: "fixture-cluster-b",
            cache: Box::leak(Box::new(VersionCache::default())),
        }
    }

    struct FakeRunner {
        calls: Mutex<Vec<String>>,
        output: String,
        success: bool,
    }

    impl FakeRunner {
        fn new(output: &str) -> Self {
            Self {
                calls: Mutex::new(Vec::new()),
                output: output.to_string(),
                success: true,
            }
        }
    }

    impl RemoteRunner for FakeRunner {
        fn run(
            &self,
            remote_cmd: &str,
            _timeout: Duration,
            _stdin: Option<&str>,
        ) -> Result<CommandResult, String> {
            self.calls.lock().unwrap().push(remote_cmd.to_string());
            Ok(CommandResult {
                success: self.success,
                stdout: self.output.clone(),
                stderr: String::new(),
            })
        }
    }

    fn profile() -> ServerProfile {
        let mut profile: ServerProfile = serde_json::from_str(include_str!(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/tests/fixtures/hpc/cluster-b.json"
        )))
        .map(|entry: crate::server_profiles::ServerEntry| entry.profile)
        .expect("fixture");
        profile.environment.coperceive_command = vec![
            "/home/u/venv/bin/python".to_string(),
            "-m".to_string(),
            "coperceive".to_string(),
        ];
        profile
    }

    #[test]
    fn detect_uses_the_saved_argv_and_parses_its_document() {
        let runner = FakeRunner::new(
            r#"{"schema":"coperceive-cluster-detect-1","status":"ok","adapter":"opv2v"}"#,
        );
        let result = detect(&runner, &profile(), &versions(), "/data/opv2v/test").expect("detect");
        assert_eq!(result["adapter"], "opv2v");
        let calls = runner.calls.lock().unwrap();
        assert_eq!(calls.len(), 1);
        assert!(
            calls[0].starts_with("/home/u/venv/bin/python -m coperceive dataset detect "),
            "{}",
            calls[0]
        );
        assert!(calls[0].contains("/data/opv2v/test"), "{}", calls[0]);
    }

    #[test]
    fn index_quotes_the_adapter_and_root() {
        let runner = FakeRunner::new(
            r#"{"schema":"coperceive-cluster-index-1","scene_count":0,"scenes":[]}"#,
        );
        index(
            &runner,
            &profile(),
            &versions(),
            "griffin",
            "/data/raw griffin; touch /tmp/x",
            None,
        )
        .expect("index");
        let calls = runner.calls.lock().unwrap();
        assert!(calls[0].contains("--adapter griffin"), "{}", calls[0]);
        assert!(
            calls[0].contains("'/data/raw griffin; touch /tmp/x'"),
            "{}",
            calls[0]
        );
        assert!(!calls[0].contains("--split"), "{}", calls[0]);
    }

    #[test]
    fn index_passes_the_split_quoted() {
        let runner = FakeRunner::new(
            r#"{"schema":"coperceive-cluster-index-1","scene_count":0,"scenes":[]}"#,
        );
        index(&runner, &profile(), &versions(), "opv2v", "/data/opv2v", Some("test; id")).expect("index");
        index(&runner, &profile(), &versions(), "opv2v", "/data/opv2v", Some("  ")).expect("index");
        let calls = runner.calls.lock().unwrap();
        assert!(
            calls[0].ends_with("--raw-root /data/opv2v --split 'test; id'"),
            "{}",
            calls[0]
        );
        assert!(!calls[1].contains("--split"), "{}", calls[1]);
    }

    #[test]
    fn the_stream_command_quotes_every_remote_argument() {
        let target = crate::ssh::SshTarget::alias("cluster-b");
        let argv = stream_argv("/usr/bin/ssh", &target, &profile(), "/r/cache dir; rm -rf ~", "/d/opv2v");
        assert_eq!(argv[0], "/usr/bin/ssh");
        assert!(argv.contains(&"BatchMode=yes".to_string()), "{argv:?}");
        let remote = argv.last().unwrap();
        assert!(remote.contains("dataset stream --root '/r/cache dir; rm -rf ~' --root /d/opv2v"), "{remote}");
        assert!(argv[argv.len() - 2] == "cluster-b", "{argv:?}");
        // No raw root: the prepared scenes only, never an empty --root.
        let scenes_only = stream_argv("/usr/bin/ssh", &target, &profile(), "/r/cache", "");
        let remote = scenes_only.last().unwrap();
        assert!(remote.ends_with("dataset stream --root /r/cache"), "{remote}");
    }

    const PREVIEWS_DOCUMENT: &str =
        r#"{"schema":"coperceive-cluster-previews-1","status":"ok","bytes":0,"scenes":0}"#;

    fn cluster_actions() -> Value {
        serde_json::from_str(include_str!(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../tests/fixtures/plan_parity/cluster_actions.json"
        )))
        .expect("cluster_actions.json")
    }

    /// tests/test_cluster_actions_parity.py gives the same text to the command line's parser.
    #[test]
    fn the_shown_previews_removal_is_the_command_that_runs() {
        let fixture = cluster_actions();
        let profile: ServerProfile =
            serde_json::from_value(fixture["profile"].clone()).expect("the fixture's profile");
        let words: Vec<String> =
            serde_json::from_value(fixture["previews"]["app_argv"].clone()).expect("app_argv");
        let args = previews_args(&profile, true).expect("arguments");
        assert_eq!(coperceive_argv(&profile, &args), words);
        let shown = remove_previews_command(&profile).expect("command");
        assert_eq!(shown, fixture["previews"]["command"].as_str().unwrap());

        let runner = FakeRunner::new(PREVIEWS_DOCUMENT);
        previews(&runner, &profile, &versions(), Some(&shown)).expect("removed");
        assert_eq!(*runner.calls.lock().unwrap(), vec![shown]);
    }

    #[test]
    fn an_edited_profile_or_an_unconfirmed_text_removes_no_previews() {
        let runner = FakeRunner::new(PREVIEWS_DOCUMENT);
        let shown = remove_previews_command(&profile()).expect("command");
        let mut edited = profile();
        edited.results_root = "/data/other-results".to_string();
        let without_remove = shown.trim_end_matches(" --remove").to_string();
        for (profile, confirmed) in [
            (edited, shown.as_str()),
            (profile(), ""),
            (profile(), without_remove.as_str()),
        ] {
            let error = previews(&runner, &profile, &versions(), Some(confirmed))
                .expect_err(confirmed);
            assert!(error.contains("Nothing was removed"), "{error}");
            assert!(error.contains("Open the dialog again"), "{error}");
        }
        assert!(runner.calls.lock().unwrap().is_empty());
    }

    #[test]
    fn reading_the_previews_usage_never_removes_them() {
        let runner = FakeRunner::new(PREVIEWS_DOCUMENT);
        let usage = previews(&runner, &profile(), &versions(), None).expect("usage");
        assert_eq!(usage["bytes"], 0);
        let calls = runner.calls.lock().unwrap();
        assert_eq!(calls.len(), 1);
        assert!(calls[0].contains(" dataset previews --cache-root "), "{}", calls[0]);
        assert!(!calls[0].contains("--remove"), "{}", calls[0]);
    }

    #[test]
    fn an_unknown_adapter_is_refused_locally() {
        let runner = FakeRunner::new("{}");
        assert!(index(&runner, &profile(), &versions(), "foo", "/data", None).is_err());
        assert!(runner.calls.lock().unwrap().is_empty());
    }

    #[test]
    fn a_plain_text_error_is_reported() {
        let mut runner = FakeRunner::new("not json");
        runner.success = false;
        let error = detect(&runner, &profile(), &versions(), "/data/nope").expect_err("error");
        assert!(error.contains("Dataset command failed"), "{error}");
    }

    /// Answers the capability probe and the dataset command separately.
    struct ScriptedRunner {
        calls: Mutex<Vec<String>>,
        probe: String,
        command: CommandResult,
    }

    impl RemoteRunner for ScriptedRunner {
        fn run(
            &self,
            remote_cmd: &str,
            _timeout: Duration,
            _stdin: Option<&str>,
        ) -> Result<CommandResult, String> {
            self.calls.lock().unwrap().push(remote_cmd.to_string());
            if remote_cmd.contains("coperceive-check:capabilities") {
                return Ok(CommandResult {
                    success: true,
                    stdout: self.probe.clone(),
                    stderr: String::new(),
                });
            }
            Ok(self.command.clone())
        }
    }

    fn old_cli(probe: &str) -> ScriptedRunner {
        ScriptedRunner {
            calls: Mutex::new(Vec::new()),
            probe: probe.to_string(),
            command: CommandResult {
                success: false,
                stdout: String::new(),
                stderr: "usage: coperceive dataset [-h] {catalog,dry-run,download} ...\n\
                         coperceive dataset: error: argument dataset_command: invalid choice: \
                         'detect' (choose from 'catalog', 'dry-run', 'download')"
                    .to_string(),
            },
        }
    }

    #[test]
    fn an_old_cli_is_reported_as_too_old_with_the_update_command() {
        let runner = old_cli(
            "coperceive-capabilities-missing\nLOCATION=/home/u/coperceive\nGIT=1\nGIT_COMMIT=\nGIT_REF=\n\
             VERSION=coperceive 0.0.0\n",
        );
        let error = detect(&runner, &profile(), &versions(), "/data/opv2v/test").expect_err("too old");
        assert_eq!(
            error,
            "coperceive on this server is too old for cluster datasets (found coperceive 0.0.0, \
             which has no capabilities command, need a build with cluster-datasets-5). Update it \
             with: git -C /home/u/coperceive fetch --tags origin && git -C /home/u/coperceive \
             checkout v0.1.3 && /home/u/venv/bin/python -m pip install -e /home/u/coperceive"
        );
        assert!(!error.contains("invalid choice"), "{error}");
        let calls = runner.calls.lock().unwrap();
        assert_eq!(calls.len(), 2, "{calls:?}");
        assert!(calls[1].starts_with("sh -c '# coperceive-check:capabilities"), "{}", calls[1]);
        assert!(
            calls[1].ends_with("' sh /home/u/venv/bin/python -m coperceive"),
            "{}",
            calls[1]
        );
    }

    #[test]
    fn a_build_without_the_capability_is_too_old_and_not_a_checkout_gets_pip() {
        let runner = old_cli(
            r#"{"schema":"coperceive-capabilities-1","version":"0.1.0","capabilities":["cluster-datasets-2"]}"#,
        );
        let error = index(&runner, &profile(), &versions(), "opv2v", "/data/opv2v", Some("test")).expect_err("too old");
        assert!(
            error.contains("(found coperceive 0.1.0 without cluster-datasets-5, need"),
            "{error}"
        );
        assert!(
            error.ends_with(
                "Update it with: /home/u/venv/bin/python -m pip install --upgrade \
                 git+https://github.com/adarsh-nl/coperceive@v0.1.3"
            ),
            "{error}"
        );
    }

    fn refused(runner: &mut ScriptedRunner) {
        runner.command = CommandResult {
            success: false,
            stdout: r#"{"schema":"coperceive-cluster-index-1","status":"error","error":"raw root is not a directory: /x"}"#.to_string(),
            stderr: String::new(),
        };
    }

    fn capabilities_of(version: &str) -> String {
        format!(
            r#"{{"schema":"coperceive-capabilities-1","version":"{version}","capabilities":["cluster-datasets-2","cluster-datasets-3","cluster-datasets-4","cluster-datasets-5"]}}"#
        )
    }

    #[test]
    fn a_supported_build_keeps_the_original_error() {
        // The same version as the app, and a newer one: nothing to add.
        for version in [APP, "0.4.0"] {
            let mut runner = old_cli(&capabilities_of(version));
            refused(&mut runner);
            let error = index(&runner, &profile(), &versions(), "opv2v", "/x", None).expect_err("error");
            assert_eq!(error, "raw root is not a directory: /x");
            assert_eq!(
                parse_capability_probe(&profile(), APP, &runner.probe),
                RemoteSupport::Supported { version: version.to_string() }
            );
        }
    }

    #[test]
    fn an_unanswered_probe_is_unknown_and_a_bare_command_gets_plain_pip() {
        assert_eq!(parse_capability_probe(&profile(), APP, ""), RemoteSupport::Unknown);
        let mut bare = profile();
        bare.environment.coperceive_command = vec!["coperceive".to_string()];
        let support = parse_capability_probe(&bare, APP, "coperceive-capabilities-missing\nVERSION=\n");
        let message = support.too_old_message().expect("too old");
        assert!(message.contains("(found a build without the capabilities command,"), "{message}");
        // Where to run the command is said in words; the command itself stays runnable.
        assert!(
            message.ends_with(
                "Update it in the environment that provides coperceive with: pip install --upgrade \
                 git+https://github.com/adarsh-nl/coperceive@v0.1.3"
            ),
            "{message}"
        );
        assert!(!message.contains("(in the environment"), "{message}");
    }

    // --- version check ---------------------------------------------------------

    /// The incident: a stale checkout of release/v0.1.1. It has `capabilities`
    /// (cluster-datasets-5, no install block) and reports version 0.0.0.
    const V011_CHECKOUT: &str = concat!(
        r#"{"schema": "coperceive-capabilities-1", "version": "0.0.0", "capabilities": ["cluster-datasets-2", "cluster-datasets-3", "cluster-datasets-4", "cluster-datasets-5"]}"#,
        "\nLOCATION=/home/u/coperceive-app\nGIT=1\n",
        "GIT_COMMIT=0123456789abcdef0123456789abcdef01234567\nGIT_REF=release/v0.1.1\n",
        "VERSION=coperceive 0.0.0\n",
    );

    const CHECKOUT_UPDATE: &str = "git -C /home/u/coperceive-app fetch --tags origin && git -C \
                                   /home/u/coperceive-app checkout v0.1.3 && \
                                   /home/u/venv/bin/python -m pip install -e /home/u/coperceive-app";

    #[test]
    fn the_v011_checkout_that_reports_0_0_0_is_unversioned_with_a_checkout_update() {
        let probe = parse_probe(&profile(), APP, V011_CHECKOUT);
        assert!(probe.answered);
        // The capability gate passes: the old copy runs dataset commands.
        assert_eq!(probe.support, RemoteSupport::Supported { version: "0.0.0".to_string() });
        let status = probe.status;
        assert_eq!(status.verdict, VersionVerdict::Unversioned);
        assert_eq!(status.found.as_deref(), Some("0.0.0"));
        assert_eq!(status.app_version, APP);
        assert_eq!(
            status.install,
            ClusterInstall {
                kind: InstallKind::GitCheckout,
                location: Some("/home/u/coperceive-app".to_string()),
                git_commit: Some("0123456789abcdef0123456789abcdef01234567".to_string()),
                git_ref: Some("release/v0.1.1".to_string()),
            }
        );
        assert_eq!(status.update, CHECKOUT_UPDATE);
        let message = status.message.clone().expect("a warning");
        assert!(
            message.contains(
                "placeholder version 0.0.0 (a git checkout of release/v0.1.1 at 0123456 in \
                 /home/u/coperceive-app), so it may be older than this app (0.1.3)"
            ),
            "{message}"
        );
        let hint = status.hint().expect("a hint");
        assert!(hint.ends_with(&format!("Update it with: {CHECKOUT_UPDATE}")), "{hint}");
    }

    #[test]
    fn a_kept_too_old_answer_is_checked_again_before_it_replaces_an_error() {
        let runner = old_cli("coperceive-capabilities-missing\nVERSION=coperceive 0.0.0\n");
        let versions = versions();
        for _ in 0..2 {
            let error = detect(&runner, &profile(), &versions, "/data/opv2v/test").expect_err("too old");
            assert!(error.starts_with("coperceive on this server is too old"), "{error}");
        }
        // The copy may have been updated since: each failure probes again.
        assert_eq!(probes(&runner), 2);
    }

    #[test]
    fn the_capabilities_version_wins_over_the_version_line() {
        // An editable v0.1.1 install: capabilities reads the metadata, --version
        // prints the hard-coded 0.0.0.
        let stdout = format!("{}\nVERSION=coperceive 0.0.0\n", capabilities_of("0.1.1"));
        let status = parse_probe(&profile(), APP, &stdout).status;
        assert_eq!(status.found.as_deref(), Some("0.1.1"));
        assert_eq!(status.verdict, VersionVerdict::Older);
        // Without capabilities, the version line is the version.
        let old = parse_probe(&profile(), APP, "coperceive-capabilities-missing\nVERSION=coperceive 0.1.1\n");
        assert_eq!(old.status.found.as_deref(), Some("0.1.1"));
        assert_eq!(old.status.verdict, VersionVerdict::Older);
        assert!(old.support.too_old_message().is_some());
    }

    fn with_install(install: &str) -> String {
        format!(
            r#"{{"schema":"coperceive-capabilities-1","version":"0.1.2","capabilities":["cluster-datasets-5"],"install":{install}}}"#
        )
    }

    #[test]
    fn the_install_block_chooses_the_update_command() {
        let pip = "/home/u/venv/bin/python -m pip install --upgrade git+https://github.com/adarsh-nl/coperceive@v0.1.3";
        let cases = [
            // A worktree (`.git` is a file): Python resolves it; editable too.
            (
                r#"{"location":"/home/u/my copy","editable":true,"git":{"commit":"89abcdef","ref":"HEAD"},"direct_url":null}"#,
                InstallKind::GitCheckout,
                "git -C '/home/u/my copy' fetch --tags origin && git -C '/home/u/my copy' checkout \
                 v0.1.3 && /home/u/venv/bin/python -m pip install -e '/home/u/my copy'",
            ),
            (
                r#"{"location":"/env/site-packages","editable":false,"git":null,"direct_url":"{\"url\":\"https://github.com/adarsh-nl/coperceive\",\"vcs_info\":{\"commit_id\":\"89abcdef\",\"vcs\":\"git\"}}"}"#,
                InstallKind::PipGit,
                pip,
            ),
            (
                r#"{"location":"/src/coperceive","editable":true,"git":null,"direct_url":"{\"dir_info\":{\"editable\":true},\"url\":\"file:///src/coperceive\"}"}"#,
                InstallKind::Editable,
                pip,
            ),
            (
                r#"{"location":"/env/site-packages","editable":false,"git":null,"direct_url":null}"#,
                InstallKind::Wheel,
                pip,
            ),
            (
                r#"{"location":"/src/coperceive","editable":null,"git":null,"direct_url":null}"#,
                InstallKind::Unknown,
                pip,
            ),
        ];
        for (install, kind, update) in cases {
            let probe = parse_probe(&profile(), APP, &with_install(install));
            assert_eq!(probe.status.install.kind, kind, "{install}");
            assert_eq!(probe.status.update, update, "{install}");
            assert_eq!(probe.status.verdict, VersionVerdict::Older, "{install}");
        }
        let worktree = parse_probe(&profile(), APP, &with_install(cases[0].0)).status.install;
        assert_eq!(worktree.git_commit.as_deref(), Some("89abcdef"));
        assert_eq!(worktree.git_ref.as_deref(), Some("HEAD"));

        // Each `-m` interpreter case needs no note.
        for (install, _, _) in cases {
            assert_eq!(parse_probe(&profile(), APP, &with_install(install)).status.update_note, None, "{install}");
        }

        // A bare command: the interpreter is not known. `update` is the
        // command alone (runnable as copied); where to run it is the note.
        let mut bare = profile();
        bare.environment.coperceive_command = vec!["/apps/coperceive/bin/coperceive".to_string()];
        let elsewhere = "in the environment that provides /apps/coperceive/bin/coperceive";
        let status = parse_probe(&bare, APP, &with_install(cases[3].0)).status;
        assert_eq!(status.install.kind, InstallKind::BareCommand);
        assert_eq!(status.update, "pip install --upgrade git+https://github.com/adarsh-nl/coperceive@v0.1.3");
        assert_eq!(status.update_note.as_deref(), Some(elsewhere));
        let hint = status.hint.clone().expect("a hint");
        assert!(
            hint.ends_with(&format!("Update it {elsewhere} with: {}", status.update)),
            "{hint}"
        );
        let status = parse_probe(&bare, APP, &with_install(cases[0].0)).status;
        assert!(status.update.ends_with("&& pip install -e '/home/u/my copy'"), "{}", status.update);
        assert_eq!(status.update_note.as_deref(), Some(elsewhere));
        assert!(!status.update.contains('('), "{}", status.update);

        // A container: nothing to run; the note says to rebuild the image.
        let mut container = profile();
        container.environment.kind = EnvironmentKind::Container;
        container.environment.container_image = Some("/images/coperceive.sif".to_string());
        let status = parse_probe(&container, APP, &with_install(cases[3].0)).status;
        assert_eq!(status.install.kind, InstallKind::Container);
        assert_eq!(status.update, "");
        assert_eq!(
            status.update_note.as_deref(),
            Some("Rebuild the image /images/coperceive.sif with coperceive 0.1.3.")
        );
        let hint = status.hint.clone().expect("a hint");
        assert!(
            hint.ends_with(". To update it: Rebuild the image /images/coperceive.sif with coperceive 0.1.3."),
            "{hint}"
        );
        assert!(!hint.contains("Update it with"), "{hint}");
        // The too-old sentence words it the same way, never "Update it with: " and nothing.
        let old = parse_probe(&container, APP, "coperceive-capabilities-missing\nVERSION=coperceive 0.1.0\n");
        let message = old.support.too_old_message().expect("too old");
        assert!(
            message.ends_with("). To update it: Rebuild the image /images/coperceive.sif with coperceive 0.1.3."),
            "{message}"
        );
    }

    #[test]
    fn a_non_ascii_checkout_folder_in_capabilities_is_read_as_written() {
        // `capabilities` reports the folder's own bytes as UTF-8 text, written by Python's
        // json.dumps with `\u` escapes; a byte that is not UTF-8 is reported as U+FFFD.
        const REST: &str =
            r#""editable": true, "git": {"commit": "89abcdef", "ref": "main"}, "direct_url": null"#;
        let probe = |location: &str| {
            let install = format!(r#"{{"location": "{location}", {REST}}}"#);
            parse_probe(&profile(), APP, &with_install(&install))
        };
        let status = probe(r"/home/u/home \u00fc/coperceive").status;
        assert_eq!(status.install.kind, InstallKind::GitCheckout);
        assert_eq!(
            status.install.location.as_deref(),
            Some("/home/u/home ü/coperceive")
        );
        let dir = "'/home/u/home ü/coperceive'";
        let update = format!(
            "git -C {dir} fetch --tags origin && git -C {dir} checkout v0.1.3 && \
             /home/u/venv/bin/python -m pip install -e {dir}"
        );
        assert_eq!(status.update, update);
        let marked = probe(r"/home/u/caf\ufffd");
        assert!(marked.answered);
        assert_eq!(
            marked.status.install.location.as_deref(),
            Some("/home/u/caf\u{fffd}")
        );
        // The lone surrogate escape json.dumps writes for such a byte when it is not marked:
        // the whole document is unreadable, so the probe has no answer at all.
        assert!(!probe(r"/home/u/caf\udcfc").answered);
    }

    #[test]
    fn the_probe_reads_install_facts_only_when_capabilities_lacks_them() {
        let script = capability_probe_command(&profile());
        assert!(script.starts_with("sh -c '# coperceive-check:capabilities\n"), "{script}");
        assert!(script.ends_with("' sh /home/u/venv/bin/python -m coperceive"), "{script}");
        // The body is one single-quoted shell word.
        let body = &script["sh -c '".len()..script.rfind("' sh ").expect("argv")];
        assert!(!body.contains('\''), "{body}");
        assert!(body.contains(r#"*"\"install\""*) ;;"#), "{body}");
        assert!(body.contains("importlib.util.find_spec"), "{body}");
        assert!(!body.contains("import coperceive"), "{body}");
        assert!(body.contains("GIT_CEILING_DIRECTORIES"), "{body}");
        // capabilities first, the install facts next, --version last.
        let at = |text: &str| body.find(text).unwrap_or_else(|| panic!("{text} in {body}"));
        assert!(at("capabilities 2>/dev/null") < at("LOCATION="));
        assert!(at("LOCATION=") < at("VERSION="));
        assert!(at("VERSION=") < at("--version"));
        // --version (a second start-up) runs only for a build without
        // `capabilities`: the missing branch sets the flag that guards it.
        assert_eq!(body.matches("--version").count(), 1, "{body}");
        assert!(body.contains("else echo coperceive-capabilities-missing; missing=1; fi"), "{body}");
        assert!(
            body.contains(r#"if [ "$missing" = 1 ]; then printf "VERSION=%s\n" "$("$@" --version"#),
            "{body}"
        );
        assert!(at("missing=0") < at("capabilities 2>/dev/null"));
        // Read-only: nothing in the script installs, writes or removes.
        for verb in ["pip", "rm ", "mkdir", "checkout", "fetch", ">"] {
            let writes = body.replace("2>/dev/null", "").replace(">/dev/null", "");
            assert!(!writes.contains(verb), "{verb} in {body}");
        }
    }

    #[test]
    fn the_probe_runs_under_its_start_up_limits_and_counts_only_its_own_lines() {
        assert_eq!(
            PROBE_LIMITS,
            StreamLimits::new(Duration::from_secs(60), Duration::from_secs(30), Duration::from_secs(90))
        );
        // A login-shell banner, then a v0.1.2-style answer; the idle limit
        // stops the script after the install facts. What arrived still counts.
        let lines = vec![
            "Welcome to the login node".to_string(),
            capabilities_of("0.1.2"),
            "LOCATION=/home/u/coperceive-app".to_string(),
            "GIT=1".to_string(),
        ];
        let runner = StreamingFake::new(vec![(
            "coperceive-check:capabilities",
            lines,
            Err(StreamError::Idle(PROBE_LIMITS.idle)),
        )]);
        let probe = probe_cluster(&runner, &profile(), APP);
        assert!(probe.answered);
        assert_eq!(probe.status.found.as_deref(), Some("0.1.2"));
        assert_eq!(probe.status.install.kind, InstallKind::GitCheckout);
        assert!(probe.started > 0, "stamped with its start order");
        let calls = runner.calls.lock().unwrap().clone();
        assert_eq!(calls.len(), 1);
        assert_eq!(calls[0].1, PROBE_LIMITS);
        // The banner does not end the start-up allowance; the script's lines do.
        assert_eq!(runner.counted(), [false, true, true, true]);
        for line in [MISSING_MARKER, "VERSION=coperceive 0.1.0", "GIT_COMMIT=abc", "GIT_REF=main", "GIT=0"] {
            assert!(is_probe_line(line), "{line}");
        }
        assert!(!is_probe_line("module: loaded gcc/12"));
        // Each probe starts later than the one before.
        let next = probe_cluster(&runner, &profile(), APP);
        assert!(next.started > probe.started);
    }

    #[test]
    fn the_funnel_appends_the_hint_for_older_unversioned_and_unreadable_copies() {
        for (probe, says) in [
            (capabilities_of("0.1.1"), "which is 0.1.1, older than this app (0.1.3)"),
            (V011_CHECKOUT.to_string(), "which reports the placeholder version 0.0.0"),
            (capabilities_of("garbled"), "which did not report a version this app can read"),
        ] {
            let mut runner = old_cli(&probe);
            refused(&mut runner);
            let versions = versions();
            let error = index(&runner, &profile(), &versions, "opv2v", "/x", None).expect_err("error");
            let (original, hint) = error.split_once("\n\n").expect("a hint paragraph");
            assert_eq!(original, "raw root is not a directory: /x");
            assert!(hint.starts_with(&format!("{CLUSTER_VERSION_HINT_MARKER}, {says}")), "{hint}");
            assert!(hint.contains(". Update it with: "), "{hint}");
            assert_eq!(error.matches(CLUSTER_VERSION_HINT_MARKER).count(), 1);
            // Idempotent: the funnel neither adds a second hint nor probes again.
            let calls = runner.calls.lock().unwrap().len();
            assert_eq!(explain_failure(&runner, &profile(), &versions, error.clone()), error);
            assert_eq!(runner.calls.lock().unwrap().len(), calls);
        }
    }

    fn probes(runner: &ScriptedRunner) -> usize {
        runner
            .calls
            .lock()
            .unwrap()
            .iter()
            .filter(|call| call.contains("coperceive-check:capabilities"))
            .count()
    }

    #[test]
    fn the_session_cache_probes_once_per_profile() {
        let mut runner = old_cli(V011_CHECKOUT);
        refused(&mut runner);
        let versions = versions();
        for _ in 0..3 {
            let error = index(&runner, &profile(), &versions, "opv2v", "/x", None).expect_err("error");
            assert!(error.contains(CLUSTER_VERSION_HINT_MARKER), "{error}");
        }
        assert_eq!(probes(&runner), 1);
        let kept = versions.cache.cached("fixture-cluster-b").expect("kept");
        assert_eq!(kept.status.verdict, VersionVerdict::Unversioned);
        // Another profile has its own entry.
        let other = VersionCheck { profile_id: "fixture-cluster-a", ..versions };
        index(&runner, &profile(), &other, "opv2v", "/x", None).expect_err("error");
        assert_eq!(probes(&runner), 2);
        // A refresh (Test connection, or the status command asked to) probes again.
        versions.cache.probe(&runner, &profile(), "fixture-cluster-b", APP, true);
        assert_eq!(probes(&runner), 3);
        versions.cache.probe(&runner, &profile(), "fixture-cluster-b", APP, false);
        assert_eq!(probes(&runner), 3);
    }

    #[test]
    fn a_probe_without_an_answer_explains_nothing_and_is_not_kept() {
        let mut runner = old_cli("");
        refused(&mut runner);
        let versions = versions();
        let error = index(&runner, &profile(), &versions, "opv2v", "/x", None).expect_err("error");
        assert_eq!(error, "raw root is not a directory: /x");
        assert!(versions.cache.cached("fixture-cluster-b").is_none());
        index(&runner, &profile(), &versions, "opv2v", "/x", None).expect_err("error");
        assert_eq!(probes(&runner), 2);
        // A refresh that gets no answer drops the kept probe: it is stale.
        let answered = parse_probe(&profile(), APP, V011_CHECKOUT);
        versions.cache.remember("fixture-cluster-b", &answered);
        assert!(versions.cache.cached("fixture-cluster-b").is_some());
        versions.cache.probe(&runner, &profile(), "fixture-cluster-b", APP, true);
        assert!(versions.cache.cached("fixture-cluster-b").is_none());
    }

    #[test]
    fn a_probe_that_started_earlier_never_replaces_or_drops_a_later_one() {
        let stamped = |stdout: &str, started: u64| {
            let mut probe = parse_probe(&profile(), APP, stdout);
            probe.started = started;
            probe
        };
        let id = "fixture-cluster-b";
        let cache = VersionCache::default();
        // The card's probe starts (1), Test connection's starts (2) and
        // answers first; the card's then stops at its limit without an answer.
        let tests_answer = stamped(V011_CHECKOUT, 2);
        cache.remember(id, &tests_answer);
        cache.remember(id, &stamped("", 1));
        assert_eq!(cache.cached(id), Some(tests_answer.clone()), "an earlier unanswered probe evicts nothing");
        // An earlier probe that did answer, finishing late, does not replace it either.
        cache.remember(id, &stamped(&capabilities_of("0.1.1"), 1));
        let kept = cache.cached(id).expect("kept");
        assert_eq!(kept.started, 2);
        assert_eq!(kept.status.verdict, VersionVerdict::Unversioned);
        // A later probe replaces it, and a later one without an answer drops it.
        cache.remember(id, &stamped(&capabilities_of(APP), 3));
        assert_eq!(cache.cached(id).map(|probe| probe.status.verdict), Some(VersionVerdict::Same));
        cache.remember(id, &stamped("", 4));
        assert!(cache.cached(id).is_none());
        // With nothing kept, any answer is kept.
        cache.remember(id, &stamped(&capabilities_of("0.1.1"), 1));
        assert!(cache.cached(id).is_some());
    }

    /// Answers the capability probe; the first call waits until released, so
    /// a test can run a second probe while the first one is still running.
    struct GateRunner {
        calls: std::sync::atomic::AtomicUsize,
        first: String,
        later: String,
        entered: Mutex<std::sync::mpsc::Sender<()>>,
        release: Mutex<std::sync::mpsc::Receiver<()>>,
    }

    impl GateRunner {
        /// The runner, a receiver told when the first call started, and the
        /// sender that releases it.
        fn new(
            first: &str,
            later: &str,
        ) -> (Self, std::sync::mpsc::Receiver<()>, std::sync::mpsc::Sender<()>) {
            let (entered, on_entered) = std::sync::mpsc::channel();
            let (release, on_release) = std::sync::mpsc::channel();
            let runner = Self {
                calls: std::sync::atomic::AtomicUsize::new(0),
                first: first.to_string(),
                later: later.to_string(),
                entered: Mutex::new(entered),
                release: Mutex::new(on_release),
            };
            (runner, on_entered, release)
        }

        fn calls(&self) -> usize {
            self.calls.load(Ordering::SeqCst)
        }
    }

    impl RemoteRunner for GateRunner {
        fn run(&self, remote_cmd: &str, _timeout: Duration, _stdin: Option<&str>) -> Result<CommandResult, String> {
            assert!(remote_cmd.contains("coperceive-check:capabilities"), "{remote_cmd}");
            let stdout = if self.calls.fetch_add(1, Ordering::SeqCst) == 0 {
                self.entered.lock().unwrap().send(()).expect("test waits");
                self.release.lock().unwrap().recv().expect("released");
                self.first.clone()
            } else {
                self.later.clone()
            };
            Ok(CommandResult { success: true, stdout, stderr: String::new() })
        }
    }

    const WAIT: Duration = Duration::from_secs(10);

    #[test]
    fn test_connection_answering_during_an_older_probe_keeps_its_answer() {
        // The card's probe gets no answer (its limit); Test's answers meanwhile.
        let (runner, entered, release) = GateRunner::new("", V011_CHECKOUT);
        let cache = VersionCache::default();
        let id = "fixture-cluster-b";
        std::thread::scope(|scope| {
            let card = scope.spawn(|| cache.probe(&runner, &profile(), id, APP, false));
            entered.recv_timeout(WAIT).expect("the card's probe started");
            // What detect.rs does for Test connection.
            let test = probe_cluster(&runner, &profile(), APP);
            assert!(test.answered);
            cache.remember(id, &test);
            release.send(()).expect("release");
            let card = card.join().expect("card thread");
            // The card gets the newer answer instead of its own empty one.
            assert!(card.answered);
            assert_eq!(card.started, test.started);
            let kept = cache.cached(id).expect("Test's answer survives the older probe");
            assert_eq!(kept, test);
        });
        assert_eq!(runner.calls(), 2);
        assert_eq!(cache.waiting(id), 0);
    }

    #[test]
    fn probes_for_one_profile_are_single_flight() {
        let (runner, entered, release) = GateRunner::new(V011_CHECKOUT, &capabilities_of(APP));
        let cache = VersionCache::default();
        let id = "fixture-cluster-b";
        std::thread::scope(|scope| {
            let first = scope.spawn(|| cache.probe(&runner, &profile(), id, APP, false));
            entered.recv_timeout(WAIT).expect("the first probe started");
            // A refresh while it runs (a failing index's explain_failure) waits for it.
            let second = scope.spawn(|| cache.probe(&runner, &profile(), id, APP, true));
            let deadline = std::time::Instant::now() + WAIT;
            while cache.waiting(id) < 1 {
                assert!(std::time::Instant::now() < deadline, "the second caller never joined");
                std::thread::sleep(Duration::from_millis(5));
            }
            release.send(()).expect("release");
            let first = first.join().expect("first thread");
            let second = second.join().expect("second thread");
            assert_eq!(first, second);
            assert_eq!(first.status.verdict, VersionVerdict::Unversioned);
        });
        assert_eq!(runner.calls(), 1, "one coperceive start-up for both callers");
        assert_eq!(cache.waiting(id), 0);
        // Once it ended, a refresh probes again, and another profile has its own flight.
        let fresh = cache.probe(&runner, &profile(), id, APP, true);
        assert_eq!(fresh.status.verdict, VersionVerdict::Same);
        assert_eq!(runner.calls(), 2);
        cache.probe(&runner, &profile(), "fixture-cluster-a", APP, false);
        assert_eq!(runner.calls(), 3);
    }

    #[test]
    fn a_probe_since_a_change_never_joins_one_that_began_before_it() {
        // A card's probe began before the copy was updated and still sees the old one.
        let (runner, entered, release) = GateRunner::new(V011_CHECKOUT, &capabilities_of(APP));
        let cache = VersionCache::default();
        let id = "fixture-cluster-b";
        std::thread::scope(|scope| {
            let card = scope.spawn(|| cache.probe(&runner, &profile(), id, APP, false));
            entered
                .recv_timeout(WAIT)
                .expect("the card's probe started");
            let updated = Instant::now();
            let fresh = cache.probe_since(&runner, &profile(), id, APP, updated);
            assert_eq!(fresh.status.verdict, VersionVerdict::Same, "its own probe");
            assert_eq!(runner.calls(), 2);
            assert_eq!(cache.cached(id).as_ref(), Some(&fresh));
            release.send(()).expect("release");
            // The card's older answer neither replaces the newer one nor is returned.
            let card = card.join().expect("card thread");
            assert_eq!(card, fresh);
            assert_eq!(cache.cached(id).as_ref(), Some(&fresh));
        });
        assert_eq!(cache.waiting(id), 0);
    }

    #[test]
    fn a_probe_since_a_change_joins_one_that_began_after_it() {
        let (runner, entered, release) = GateRunner::new(&capabilities_of(APP), V011_CHECKOUT);
        let cache = VersionCache::default();
        let id = "fixture-cluster-b";
        let updated = Instant::now();
        std::thread::scope(|scope| {
            let card = scope.spawn(|| cache.probe(&runner, &profile(), id, APP, true));
            entered
                .recv_timeout(WAIT)
                .expect("the card's probe started");
            let after = scope.spawn(|| cache.probe_since(&runner, &profile(), id, APP, updated));
            let deadline = Instant::now() + WAIT;
            while cache.waiting(id) < 1 {
                assert!(Instant::now() < deadline, "the later caller never joined");
                std::thread::sleep(Duration::from_millis(5));
            }
            release.send(()).expect("release");
            let card = card.join().expect("card thread");
            assert_eq!(after.join().expect("after thread"), card);
            assert_eq!(card.status.verdict, VersionVerdict::Same);
        });
        assert_eq!(
            runner.calls(),
            1,
            "one coperceive start-up for both callers"
        );
        assert_eq!(cache.waiting(id), 0);
    }

    #[test]
    fn the_status_command_reports_no_verdict_for_a_probe_without_an_answer() {
        // SSH trouble or PROBE_LIMITS before `capabilities` answered: the
        // status would compare nothing the cluster said ("unreadable"), so it
        // is an error with a plain sentence instead of an "old copy" banner.
        for stdout in ["", "VERSION=\n", "VERSION=coperceive 0.0.0\n"] {
            let probe = parse_probe(&profile(), APP, stdout);
            assert!(!probe.answered, "{stdout:?}");
            assert_eq!(probe.known_status(), Err(PROBE_UNANSWERED_MESSAGE.to_string()), "{stdout:?}");
        }
        assert_eq!(
            PROBE_UNANSWERED_MESSAGE,
            "The cluster's coperceive did not answer the version check in time; nothing is known \
             about its version yet."
        );
        // An answered probe gives its status, warning or not.
        let answered = parse_probe(&profile(), APP, V011_CHECKOUT);
        assert_eq!(answered.known_status(), Ok(answered.status.clone()));
        assert_eq!(answered.status.verdict, VersionVerdict::Unversioned);
        let current = parse_probe(&profile(), APP, &capabilities_of(APP));
        assert_eq!(current.known_status().map(|status| status.verdict), Ok(VersionVerdict::Same));
        // The unanswered refresh is not kept, and drops a stale kept answer.
        let mut runner = old_cli("");
        refused(&mut runner);
        let versions = versions();
        versions.cache.remember("fixture-cluster-b", &answered);
        let probe = versions.cache.probe(&runner, &profile(), "fixture-cluster-b", APP, true);
        assert!(probe.known_status().is_err());
        assert!(versions.cache.cached("fixture-cluster-b").is_none());
    }

    #[test]
    fn a_kept_answer_without_the_new_flags_starts_with_the_plain_command() {
        let scan_needs = crate::remote_scan::LISTING_CAPABILITIES;
        assert_eq!(INDEX_PROGRESS_CAPABILITIES, ["cluster-progress-1"]);
        assert_eq!(scan_needs, ["cluster-progress-1", "remote-scan-shallow-1"]);
        let with = |list: &[&str]| {
            let quoted: Vec<String> = list.iter().map(|item| format!("\"{item}\"")).collect();
            format!(
                r#"{{"schema":"coperceive-capabilities-1","version":"0.1.3","capabilities":[{}]}}"#,
                quoted.join(",")
            )
        };
        // The probe keeps the list it read.
        let current = parse_probe(
            &profile(),
            APP,
            &with(&["cluster-datasets-5", "cluster-progress-1", "remote-scan-shallow-1"]),
        );
        assert_eq!(
            current.capabilities,
            ["cluster-datasets-5", "cluster-progress-1", "remote-scan-shallow-1"]
        );
        assert!(!current.lacks_any(INDEX_PROGRESS_CAPABILITIES));
        assert!(!current.lacks_any(scan_needs));
        // v0.1.2: cluster-datasets-5 but neither new flag.
        let v012 = parse_probe(&profile(), APP, &capabilities_of("0.1.2"));
        assert!(v012.answered);
        assert!(v012.lacks_any(INDEX_PROGRESS_CAPABILITIES));
        assert!(v012.lacks_any(scan_needs));
        // Progress without the shallow listing: index streams, scan goes plain
        // (its first attempt sends --shallow and --progress-json together).
        let progress_only = parse_probe(&profile(), APP, &with(&["cluster-datasets-5", "cluster-progress-1"]));
        assert!(!progress_only.lacks_any(INDEX_PROGRESS_CAPABILITIES));
        assert!(progress_only.lacks_any(scan_needs));
        // A build without `capabilities` lacks everything.
        let missing = parse_probe(&profile(), APP, "coperceive-capabilities-missing\nVERSION=coperceive 0.1.0\n");
        assert!(missing.answered && missing.capabilities.is_empty());
        assert!(missing.lacks_any(INDEX_PROGRESS_CAPABILITIES));
        assert!(missing.lacks_any(scan_needs));
        // No answer knows nothing: the progress attempt still goes first.
        let silent = parse_probe(&profile(), APP, "");
        assert!(!silent.lacks_any(INDEX_PROGRESS_CAPABILITIES));
        assert!(!silent.lacks_any(scan_needs));
        // The cache answers from the kept probe only, per profile.
        let cache = VersionCache::default();
        assert!(!cache.known_to_lack("fixture-cluster-b", INDEX_PROGRESS_CAPABILITIES));
        cache.remember("fixture-cluster-b", &v012);
        cache.remember("fixture-cluster-a", &current);
        assert!(cache.known_to_lack("fixture-cluster-b", INDEX_PROGRESS_CAPABILITIES));
        assert!(cache.known_to_lack("fixture-cluster-b", scan_needs));
        assert!(!cache.known_to_lack("fixture-cluster-a", INDEX_PROGRESS_CAPABILITIES));
        assert!(!cache.known_to_lack("fixture-cluster-a", scan_needs));
        cache.forget("fixture-cluster-b");
        assert!(cache.cached("fixture-cluster-b").is_none());
        assert!(!cache.known_to_lack("fixture-cluster-b", scan_needs));
        assert!(cache.cached("fixture-cluster-a").is_some());
    }

    #[test]
    fn a_refusal_found_earlier_gives_way_to_a_refreshed_answer_with_the_flags() {
        let scan_needs = crate::remote_scan::LISTING_CAPABILITIES;
        let with = |list: &[&str]| {
            let quoted: Vec<String> = list.iter().map(|item| format!("\"{item}\"")).collect();
            format!(
                r#"{{"schema":"coperceive-capabilities-1","version":"0.1.3","capabilities":[{}]}}"#,
                quoted.join(",")
            )
        };
        let id = "fixture-cluster-b";
        let cache = VersionCache::default();
        // Nothing kept: a refusal found this session decides.
        assert!(cache.starts_plain(id, INDEX_PROGRESS_CAPABILITIES, true));
        assert!(!cache.starts_plain(id, INDEX_PROGRESS_CAPABILITIES, false));
        // A probe without an answer is not kept, so it changes nothing.
        cache.remember(id, &parse_probe(&profile(), APP, ""));
        assert!(cache.cached(id).is_none());
        assert!(cache.starts_plain(id, scan_needs, true));
        assert!(!cache.starts_plain(id, scan_needs, false));
        // The old build (v0.1.2) is kept: plain, refused before or not.
        cache.remember(id, &parse_probe(&profile(), APP, &capabilities_of("0.1.2")));
        assert!(cache.starts_plain(id, INDEX_PROGRESS_CAPABILITIES, true));
        assert!(cache.starts_plain(id, INDEX_PROGRESS_CAPABILITIES, false));
        assert!(cache.starts_plain(id, scan_needs, false));
        // The copy was updated and Test connection kept the new answer: the
        // refusal found earlier no longer applies, so the next index sends
        // --progress-json and the next listing --shallow again.
        let updated = parse_probe(
            &profile(),
            APP,
            &with(&["cluster-datasets-5", "cluster-progress-1", "remote-scan-shallow-1"]),
        );
        cache.remember(id, &updated);
        assert!(!cache.starts_plain(id, INDEX_PROGRESS_CAPABILITIES, true));
        assert!(!cache.starts_plain(id, scan_needs, true));
        // A command refused the flags although that answer lists them (the
        // command line changed since): the answer is dropped, and the refusal
        // decides again.
        cache.forget_contradicted(id, INDEX_PROGRESS_CAPABILITIES);
        assert!(cache.cached(id).is_none());
        assert!(cache.starts_plain(id, INDEX_PROGRESS_CAPABILITIES, true));
        // An answer that lacks the refused flags agrees with the refusal and
        // stays (the probe explain_failure just kept, say).
        let v012 = parse_probe(&profile(), APP, &capabilities_of("0.1.2"));
        cache.remember(id, &v012);
        cache.forget_contradicted(id, INDEX_PROGRESS_CAPABILITIES);
        assert_eq!(cache.cached(id), Some(v012));
        cache.remember(id, &updated);
        // Per need: a build with progress but no shallow listing streams the
        // index and lists plainly.
        cache.remember(id, &parse_probe(&profile(), APP, &with(&["cluster-datasets-5", "cluster-progress-1"])));
        assert!(!cache.starts_plain(id, INDEX_PROGRESS_CAPABILITIES, true));
        assert!(cache.starts_plain(id, scan_needs, true));
        // Another profile keeps its own refusal.
        assert!(cache.starts_plain("fixture-cluster-a", INDEX_PROGRESS_CAPABILITIES, true));
    }

    #[test]
    fn a_cancel_that_comes_before_its_command_is_kept_for_it() {
        let registry = CancelRegistry::default();
        // Cancel first (the view unmounted before the command registered).
        registry.cancel("R1");
        assert_eq!(registry.early(), ["R1"]);
        let cancel = registry.register("R1");
        assert!(cancel.load(Ordering::SeqCst), "the command starts cancelled");
        assert!(registry.early().is_empty(), "the kept cancel is used up");
        registry.release("R1", &cancel);
        // Used once only: a command that registers the id again runs.
        let again = registry.register("R1");
        assert!(!again.load(Ordering::SeqCst));
        registry.release("R1", &again);

        // A running command is cancelled in place, and nothing is kept.
        let running = registry.register("R2");
        assert!(!running.load(Ordering::SeqCst));
        registry.cancel("R2");
        registry.cancel("R2");
        assert!(running.load(Ordering::SeqCst));
        assert!(registry.early().is_empty());
        // Release removes only the flag register gave this command.
        let reused = registry.register("R2");
        registry.release("R2", &running);
        registry.cancel("R2");
        assert!(reused.load(Ordering::SeqCst), "the newer command is still listed");
        registry.release("R2", &reused);

        // Empty ids are ignored; repeats are kept once; the oldest goes first.
        registry.cancel("");
        registry.cancel("  ");
        registry.cancel("E0");
        registry.cancel("E0");
        assert_eq!(registry.early(), ["E0"]);
        for n in 1..=EARLY_CANCELS_KEPT {
            registry.cancel(&format!("E{n}"));
        }
        let early = registry.early();
        assert_eq!(early.len(), EARLY_CANCELS_KEPT);
        assert_eq!(early.first().map(String::as_str), Some("E1"), "E0 was dropped");
        assert_eq!(early.last().map(String::as_str), Some("E64"));
        assert!(!registry.register("E0").load(Ordering::SeqCst));
        assert!(registry.register("E64").load(Ordering::SeqCst));
    }

    #[test]
    fn a_cancelled_detect_stops_without_the_probe() {
        let runner = StreamingFake::new(vec![
            current_build(),
            ("dataset detect", Vec::new(), finished(r#"{"schema":"coperceive-cluster-detect-1"}"#)),
        ]);
        let cancel = AtomicBool::new(true);
        let error = detect_with_cancel(&runner, &profile(), &versions(), "/data/opv2v/test", &cancel)
            .expect_err("cancelled");
        assert_eq!(error, "Stopped.");
        let calls = runner.calls.lock().unwrap().clone();
        assert_eq!(calls.len(), 1, "no capability probe after a cancel: {calls:?}");
        assert!(calls[0].0.contains("dataset detect --path /data/opv2v/test"), "{}", calls[0].0);
        assert_eq!(calls[0].1, StreamLimits::wall(DETECT_TIMEOUT));

        // Not cancelled, the same detect returns its document.
        let runner = StreamingFake::new(vec![(
            "dataset detect",
            Vec::new(),
            finished(r#"{"schema":"coperceive-cluster-detect-1","adapter":"opv2v"}"#),
        )]);
        let document = detect_with_cancel(&runner, &profile(), &versions(), "/data/opv2v/test", &AtomicBool::new(false))
            .expect("detect");
        assert_eq!(document["adapter"], "opv2v");
    }

    /// Answers each command by the first rule whose text it contains.
    struct RuleRunner {
        calls: Mutex<Vec<String>>,
        rules: Vec<(&'static str, bool, String)>,
    }

    impl RemoteRunner for RuleRunner {
        fn run(
            &self,
            remote_cmd: &str,
            _timeout: Duration,
            _stdin: Option<&str>,
        ) -> Result<CommandResult, String> {
            self.calls.lock().unwrap().push(remote_cmd.to_string());
            let (_, success, stdout) = self
                .rules
                .iter()
                .find(|(needle, _, _)| remote_cmd.contains(needle))
                .expect("a scripted answer");
            Ok(CommandResult {
                success: *success,
                stdout: stdout.clone(),
                stderr: String::new(),
            })
        }
    }

    fn six_scene_index() -> Value {
        let scenes: Vec<Value> = ["s0", "s1", "s2", "s3", "s4", "s5"]
            .iter()
            .map(|id| serde_json::json!({ "scene_id": id }))
            .collect();
        serde_json::json!({ "schema": INDEX_SCHEMA, "scenes": scenes })
    }

    fn six_scene_status(live_claims: Option<&[&str]>) -> Value {
        let mut status = serde_json::json!({
            "schema": STATUS_SCHEMA,
            "scenes": [
                {"scene_id": "s0", "state": "ready"},
                {"scene_id": "s1", "state": "stale"},
                {"scene_id": "s2", "state": "failed"},
                {"scene_id": "s3", "state": "preparing"},
                {"scene_id": "s4", "state": "preparing"},
                {"scene_id": "s6", "state": "not_prepared"},
            ],
        });
        if let Some(ids) = live_claims {
            status["live_claims"] = serde_json::json!(ids);
        }
        status
    }

    #[test]
    fn remaining_leaves_out_ready_scenes_and_live_claims() {
        // s5 is not in the cache yet; s3's job still runs; s4's claim is dead.
        let remaining = remaining_scene_ids(&six_scene_index(), &six_scene_status(Some(&["s3"])));
        assert_eq!(remaining, ["s1", "s2", "s4", "s5"]);
        // s6 is in the cache but no longer in the index: never submitted.
    }

    #[test]
    fn remaining_without_live_claims_holds_every_preparing_scene() {
        let remaining = remaining_scene_ids(&six_scene_index(), &six_scene_status(None));
        assert_eq!(remaining, ["s1", "s2", "s5"]);
    }

    #[test]
    fn remaining_scenes_asks_for_live_claims_and_falls_back_for_an_older_build() {
        let status = six_scene_status(Some(&["s3"])).to_string();
        let runner = RuleRunner {
            calls: Mutex::new(Vec::new()),
            rules: vec![("--live-claims", true, status)],
        };
        let remaining =
            remaining_scenes(&runner, &profile(), "coperceive-cache/opv2v/h/test", &six_scene_index())
                .expect("remaining");
        assert_eq!(remaining, ["s1", "s2", "s4", "s5"]);
        let calls = runner.calls.lock().unwrap().clone();
        assert_eq!(calls.len(), 1, "{calls:?}");
        assert!(
            calls[0].contains("dataset status --cache /data/results/coperceive-cache/opv2v/h/test --live-claims"),
            "{calls:?}"
        );

        // An older coperceive: argparse refuses the flag, prints nothing on stdout.
        let old = RuleRunner {
            calls: Mutex::new(Vec::new()),
            rules: vec![
                ("--live-claims", false, String::new()),
                ("dataset status", true, six_scene_status(None).to_string()),
            ],
        };
        let remaining =
            remaining_scenes(&old, &profile(), "coperceive-cache/opv2v/h/test", &six_scene_index())
                .expect("fallback");
        assert_eq!(remaining, ["s1", "s2", "s5"]);
        assert_eq!(old.calls.lock().unwrap().len(), 2);
    }

    #[test]
    fn status_once_returns_the_error_document_as_an_error() {
        let runner = FakeRunner::new(
            r#"{"schema":"coperceive-cluster-scene-status-1","error":"cannot read /r/c/dataset.json"}"#,
        );
        let error = status_once(&runner, &profile(), "/r/c", false).expect_err("error");
        assert_eq!(error, "cannot read /r/c/dataset.json");
        let garbage = FakeRunner::new("not json");
        assert!(status_once(&garbage, &profile(), "/r/c", false).is_err());
    }

    // --- dataset index with progress ---------------------------------------

    type Ending = Result<CommandResult, StreamError>;

    /// Streams scripted lines, then ends as scripted (a stop is what the real
    /// streaming runner returns at a limit). Records each command and its limits.
    struct StreamingFake {
        calls: Mutex<Vec<(String, StreamLimits)>>,
        rules: Vec<(&'static str, Vec<String>, Ending)>,
        /// What the caller's `on_line` returned for each line: whether it
        /// counted for the limits.
        counted: Mutex<Vec<bool>>,
    }

    impl StreamingFake {
        fn new(rules: Vec<(&'static str, Vec<String>, Ending)>) -> Self {
            Self { calls: Mutex::new(Vec::new()), rules, counted: Mutex::new(Vec::new()) }
        }

        fn commands(&self) -> Vec<String> {
            self.calls.lock().unwrap().iter().map(|(command, _)| command.clone()).collect()
        }

        fn counted(&self) -> Vec<bool> {
            self.counted.lock().unwrap().clone()
        }
    }

    impl RemoteRunner for StreamingFake {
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
            self.calls.lock().unwrap().push((remote_cmd.to_string(), limits));
            let (_, lines, ending) = self
                .rules
                .iter()
                .find(|(needle, _, _)| remote_cmd.contains(needle))
                .unwrap_or_else(|| panic!("no scripted answer for {remote_cmd}"));
            for line in lines {
                let counts = on_line(line.as_str());
                self.counted.lock().unwrap().push(counts);
            }
            if cancel.load(Ordering::SeqCst) {
                return Err(StreamError::Cancelled);
            }
            ending.clone()
        }
    }

    fn progress(fields: &str) -> String {
        format!(r#"{{"schema":"coperceive-progress-1",{fields}}}"#)
    }

    fn finished(stdout: &str) -> Ending {
        Ok(CommandResult { success: true, stdout: stdout.to_string(), stderr: String::new() })
    }

    const NINE_SCENES: &str = r#"{"schema":"coperceive-cluster-index-1","scene_count":9,"scenes":[]}"#;

    fn current_build() -> (&'static str, Vec<String>, Ending) {
        (
            "coperceive-check:capabilities",
            Vec::new(),
            finished(r#"{"schema":"coperceive-capabilities-1","version":"0.1.3","capabilities":["cluster-datasets-5","cluster-progress-1"]}"#),
        )
    }

    /// Started, loading, the scene count and four scenes of nine.
    fn four_of_nine() -> Vec<String> {
        let mut lines = vec![
            progress(r#""event":"started""#),
            progress(r#""event":"loading","elapsed_s":5.0"#),
            progress(r#""event":"listing""#),
            progress(r#""event":"scenes","total":9"#),
        ];
        for done in 1..=4 {
            lines.push(progress(&format!(r#""event":"scene","done":{done},"total":9,"scene_id":"s{done}""#)));
        }
        lines
    }

    fn index_v2v4real(
        runner: &StreamingFake,
        cancel: &AtomicBool,
        no_progress: &AtomicBool,
        events: &mut Vec<Value>,
    ) -> Result<Value, String> {
        let control = ProgressControl { limits: INDEX_STREAM_LIMITS, cancel, no_progress };
        index_with_progress(
            runner,
            &profile(),
            &versions(),
            "v2v4real",
            "/data/v2v4real",
            Some("test"),
            &control,
            &mut |event| events.push(event.clone()),
        )
    }

    #[test]
    fn index_with_progress_hands_over_each_event_and_returns_the_document() {
        let mut lines = four_of_nine();
        lines.push(progress(&format!(r#""event":"result","document":{NINE_SCENES}"#)));
        let stdout = lines.join("\n");
        let runner = StreamingFake::new(vec![("--progress-json", lines, finished(&stdout))]);
        let mut events = Vec::new();
        let document = index_v2v4real(&runner, &AtomicBool::new(false), &AtomicBool::new(false), &mut events)
            .expect("index");
        assert_eq!(document["scene_count"], 9);
        let kinds: Vec<&str> = events.iter().filter_map(|e| e["event"].as_str()).collect();
        assert_eq!(kinds, ["started", "loading", "listing", "scenes", "scene", "scene", "scene", "scene"]);
        let calls = runner.calls.lock().unwrap().clone();
        assert_eq!(calls.len(), 1);
        assert!(
            calls[0].0.ends_with("dataset index --adapter v2v4real --raw-root /data/v2v4real --split test --progress-json"),
            "{}",
            calls[0].0
        );
        assert_eq!(calls[0].1, INDEX_STREAM_LIMITS);
    }

    #[test]
    fn only_progress_lines_count_for_the_index_limits() {
        // A login-shell banner before `started` is handed over but does not
        // count, so it cannot end the 120 s start-up allowance.
        let mut lines = vec!["Welcome to the login node".to_string()];
        lines.extend(four_of_nine());
        lines.push(progress(&format!(r#""event":"result","document":{NINE_SCENES}"#)));
        let stdout = lines.join("\n");
        let runner = StreamingFake::new(vec![("--progress-json", lines, finished(&stdout))]);
        let mut events = Vec::new();
        let document = index_v2v4real(&runner, &AtomicBool::new(false), &AtomicBool::new(false), &mut events)
            .expect("index");
        assert_eq!(document["scene_count"], 9);
        assert_eq!(runner.counted(), [false, true, true, true, true, true, true, true, true, true]);
        assert_eq!(events.len(), 8, "the banner is not an event");

        // The plain command of an old build keeps one wall clock: every line counts.
        let runner = StreamingFake::new(vec![("dataset index", vec!["banner".to_string(), NINE_SCENES.to_string()], finished(NINE_SCENES))]);
        index_v2v4real(&runner, &AtomicBool::new(false), &AtomicBool::new(true), &mut Vec::new()).expect("plain");
        assert_eq!(runner.counted(), [true, true]);
    }

    #[test]
    fn a_stalled_index_says_how_far_it_got_and_skips_the_probe() {
        let runner = StreamingFake::new(vec![
            current_build(),
            ("--progress-json", four_of_nine(), Err(StreamError::Idle(INDEX_STREAM_LIMITS.idle))),
        ]);
        let error = index_v2v4real(&runner, &AtomicBool::new(false), &AtomicBool::new(false), &mut Vec::new())
            .expect_err("stalled");
        assert_eq!(error, "Indexing v2v4real test stopped answering for 60 s (after 4 of 9 scenes).");
        assert_eq!(runner.commands().len(), 1, "no capability probe after a stop");
    }

    #[test]
    fn a_slow_start_names_the_start_up_and_skips_the_probe() {
        let runner = StreamingFake::new(vec![
            current_build(),
            ("--progress-json", Vec::new(), Err(StreamError::FirstLine(INDEX_STREAM_LIMITS.first_line))),
        ]);
        let error = index_v2v4real(&runner, &AtomicBool::new(false), &AtomicBool::new(false), &mut Vec::new())
            .expect_err("slow start");
        assert_eq!(
            error,
            "Starting coperceive on the cluster's login node took longer than 120 s, so v2v4real \
             test was not indexed. The login node may be busy; try again."
        );
        assert_eq!(runner.commands().len(), 1, "no capability probe after a stop");

        let runner = StreamingFake::new(vec![
            current_build(),
            ("--progress-json", four_of_nine(), Err(StreamError::Total(INDEX_STREAM_LIMITS.total))),
        ]);
        let error = index_v2v4real(&runner, &AtomicBool::new(false), &AtomicBool::new(false), &mut Vec::new())
            .expect_err("total");
        assert!(error.starts_with("Indexing v2v4real test took longer than 600 s (after 4 of 9 scenes)"), "{error}");
        assert_eq!(runner.commands().len(), 1);
    }

    #[test]
    fn a_cancelled_index_stops_without_the_probe() {
        let runner = StreamingFake::new(vec![current_build(), ("--progress-json", four_of_nine(), finished(""))]);
        let error = index_v2v4real(&runner, &AtomicBool::new(true), &AtomicBool::new(false), &mut Vec::new())
            .expect_err("cancelled");
        assert_eq!(error, "Stopped indexing v2v4real test.");
        assert_eq!(runner.commands().len(), 1);
    }

    #[test]
    fn an_old_build_reruns_the_plain_index_and_is_remembered() {
        let refused: Ending = Ok(CommandResult {
            success: false,
            stdout: String::new(),
            stderr: "usage: coperceive [-h]\ncoperceive: error: unrecognized arguments: --progress-json\n"
                .to_string(),
        });
        let runner = StreamingFake::new(vec![
            current_build(),
            ("--progress-json", Vec::new(), refused),
            ("dataset index", Vec::new(), finished(NINE_SCENES)),
        ]);
        let no_progress = AtomicBool::new(false);
        let mut events = Vec::new();
        let document = index_v2v4real(&runner, &AtomicBool::new(false), &no_progress, &mut events)
            .expect("plain index");
        assert_eq!(document["scene_count"], 9);
        assert!(no_progress.load(Ordering::SeqCst));
        let calls = runner.calls.lock().unwrap().clone();
        assert_eq!(calls.len(), 2, "{calls:?}");
        assert!(calls[1].0.ends_with("--split test"), "{}", calls[1].0);
        // The plain command keeps today's one 120 s wall.
        assert_eq!(calls[1].1, StreamLimits::wall(Duration::from_secs(120)));
        // The plain rerun is announced once, so the web shows the neutral
        // "Indexing scenes…" text instead of "Starting coperceive…".
        assert_eq!(events, [serde_json::json!({ "event": "plain" })]);

        // Remembered: the next index goes straight to the plain command, and
        // announces it the same way.
        let mut events = Vec::new();
        index_v2v4real(&runner, &AtomicBool::new(false), &no_progress, &mut events).expect("again");
        let commands = runner.commands();
        assert_eq!(commands.len(), 3);
        assert!(!commands[2].contains("--progress-json"), "{}", commands[2]);
        assert_eq!(events, [serde_json::json!({ "event": PLAIN_INDEX_EVENT })]);
    }

    #[test]
    fn an_old_build_that_times_out_is_not_probed_either() {
        let runner = StreamingFake::new(vec![
            current_build(),
            ("dataset index", Vec::new(), Err(StreamError::FirstLine(INDEX_TIMEOUT))),
        ]);
        let error = index_v2v4real(&runner, &AtomicBool::new(false), &AtomicBool::new(true), &mut Vec::new())
            .expect_err("wall");
        assert_eq!(
            error,
            "The cluster did not answer within 120 s, so v2v4real test was not indexed. The login \
             node may be busy; try again."
        );
        assert_eq!(runner.commands().len(), 1);
    }

    #[test]
    fn a_refusal_in_the_result_event_is_returned_after_the_probe() {
        let refusal = r#"{"schema":"coperceive-cluster-index-1","status":"error","error":"raw root holds several splits; choose one"}"#;
        let lines = vec![
            progress(r#""event":"started""#),
            progress(&format!(r#""event":"result","document":{refusal}"#)),
        ];
        let stdout = lines.join("\n");
        let ending = Ok(CommandResult { success: false, stdout: stdout.clone(), stderr: String::new() });
        let runner = StreamingFake::new(vec![current_build(), ("--progress-json", lines, ending)]);
        let error = index_v2v4real(&runner, &AtomicBool::new(false), &AtomicBool::new(false), &mut Vec::new())
            .expect_err("refused");
        assert_eq!(error, "raw root holds several splits; choose one");
        // A failure the command reported itself still gets the probe (a current
        // build here, so the message is kept).
        assert_eq!(runner.commands().len(), 2);
    }

    #[test]
    fn a_detect_that_times_out_is_not_probed() {
        let runner = StreamingFake::new(vec![
            current_build(),
            ("dataset detect", Vec::new(), Err(StreamError::FirstLine(DETECT_TIMEOUT))),
        ]);
        let error = detect(&runner, &profile(), &versions(), "/data/opv2v/test").expect_err("timeout");
        // The same words as run_local_command's timeout.
        assert_eq!(error, "The cluster did not answer within 45 seconds.");
        let calls = runner.calls.lock().unwrap().clone();
        assert_eq!(calls.len(), 1, "{calls:?}");
        assert_eq!(calls[0].1, StreamLimits::wall(DETECT_TIMEOUT));
    }
}

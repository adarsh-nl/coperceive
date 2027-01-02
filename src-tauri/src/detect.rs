// SPDX-License-Identifier: Apache-2.0
//! "Test connection": light, time-bounded read-only checks against one server.
//!
//! Every step is individually bounded and the whole check is designed to finish
//! in under a minute on any login node. Nothing is written on the cluster: all
//! commands are reads (`true`, `command -v`, `sinfo`, `scontrol show partition`,
//! `df`, `quota`, `coperceive --version`, `coperceive capabilities`). Missing
//! things are reported with a plain-language explanation, never silently filled
//! with a guessed default. A cluster copy of coperceive older than this app is
//! reported as a failing check that blocks nothing (`cluster_version`).

use std::collections::BTreeSet;
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};

use crate::cluster_datasets::VersionCache;
use crate::cluster_version::{ClusterVersionStatus, VersionVerdict, NOTHING_BLOCKED_HINT};
use crate::hpc::{
    DiscoveredPartition, EnvironmentSetup, SchedulerAdapter, SchedulerKind, ServerProfile,
};
use crate::scratch_check::{not_checked_detail, scratch_check_script};
use crate::server_profiles::{
    proposed_environment, DiscoveredEnvironment, DiscoveredServer, ServerEntry, SshHostSettings,
};
use crate::slurm_adapter::{SlurmAdapter, SshRunner, SCHEDULER_DETECT_SCRIPT};
use crate::ssh::{
    classify_ssh_error, no_answer_within, quote_remote_argv, run_ssh_g, shell_quote, CommandResult,
    SshErrorKind, SshTarget,
};

/// One line in the connection checklist shown to the user.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, Default)]
pub struct CheckReport {
    pub name: String,
    pub label: String,
    pub ok: bool,
    /// The login node could not look, so the check neither passed nor failed. `ok` is then
    /// true, as in a plan's checks; the page says "not checked" and counts it apart.
    #[serde(default)]
    pub not_checked: bool,
    pub duration_ms: u64,
    pub detail: String,
    #[serde(default)]
    pub hint: Option<String>,
}

/// Per-user scratch result.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, Default)]
pub struct ScratchReport {
    #[serde(default)]
    pub path: Option<String>,
    pub writable: bool,
    /// Nothing of the path exists on the login node, so it could not be looked at there.
    #[serde(default)]
    pub not_checked: bool,
    #[serde(default)]
    pub free_bytes: Option<u64>,
    #[serde(default)]
    pub quota: Option<String>,
    pub detail: String,
}

/// Full report of one "Test connection".
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DetectionReport {
    pub reachable: bool,
    pub signed_in: bool,
    pub scheduler: SchedulerKind,
    #[serde(default)]
    pub scheduler_note: Option<String>,
    #[serde(default)]
    pub partitions: Vec<DiscoveredPartition>,
    #[serde(default)]
    pub gpu_types: Vec<String>,
    #[serde(default)]
    pub environment: EnvironmentSetup,
    #[serde(default)]
    pub discovered: DiscoveredServer,
    #[serde(default)]
    pub scratch: ScratchReport,
    #[serde(default)]
    pub checks: Vec<CheckReport>,
    #[serde(default)]
    pub ssh: SshHostSettings,
    pub total_ms: u64,
    /// The cluster's coperceive compared with this app, when coperceive was
    /// found (`cluster_coperceive_status` returns the same object).
    #[serde(default)]
    pub cluster_version: Option<ClusterVersionStatus>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DetectOptions {
    pub ssh_bin: String,
    /// This app's version, from `updater::app_version(&app.package_info().version)`:
    /// the cluster's coperceive is compared with it. No default: Cargo's own
    /// version is not the app's (see `updater::app_version`).
    pub app_version: String,
}

const REACHABLE_TIMEOUT: Duration = Duration::from_secs(8);
const SCHEDULER_TIMEOUT: Duration = Duration::from_secs(8);
const ENVIRONMENT_TIMEOUT: Duration = Duration::from_secs(8);
const COPERCEIVE_TIMEOUT: Duration = Duration::from_secs(10);
const SCRATCH_TIMEOUT: Duration = Duration::from_secs(8);
const SSH_G_TIMEOUT: Duration = Duration::from_secs(4);

/// Fixed remote script: prints KEY=VALUE lines for login-node environment facts.
///
/// Shares [`crate::ssh::bash_or_sh_module_probe_script!`] with the run-plan probes
/// so Environment Modules bash functions are detected consistently when `/bin/sh`
/// is `dash`. Emits a leading newline before `MODULE=` so a noisy `BASH_ENV` banner
/// without a trailing newline cannot merge onto the `MODULE=` line.
pub const ENVIRONMENT_SCRIPT: &str = crate::ssh::bash_or_sh_module_probe_script!(
    "# coperceive-check:environment",
    r#"printf "\nMODULE=%s\n" "$MOD"
printf "LMOD=%s\n" "${LMOD_CMD:-}"
printf "CONDA=%s\n" "$(command -v conda 2>/dev/null || true)"
printf "CONDA_ENV=%s\n" "${CONDA_DEFAULT_ENV:-}"
printf "VIRTUAL_ENV=%s\n" "${VIRTUAL_ENV:-}"
printf "PYTHON=%s\n" "$(command -v python3 2>/dev/null || true)"
printf "APPTAINER=%s\n" "$(command -v apptainer 2>/dev/null || true)"
printf "SINGULARITY=%s\n" "$(command -v singularity 2>/dev/null || true)"
printf "COPERCEIVE=%s\n" "$(command -v coperceive 2>/dev/null || true)"
printf "SCRATCH=%s\n" "${SCRATCH:-}"
printf "WORK=%s\n" "${WORK:-}"
printf "TMPDIR=%s\n" "${TMPDIR:-}"
printf "HOME=%s\n" "${HOME:-}""#
);

/// Shell text that defines `ask`: it runs one coperceive command and reports it in marked
/// lines, so that nothing a login shell prints passes for its answer. What the command prints
/// stands between COPERCEIVE_RUNS and COPERCEIVE_ANSWER=<exit status>; its errors follow as
/// COPERCEIVE_ERR= lines, cut short because the app reads the output only when the command
/// has ended. Contains no single quotes (`'`).
const ASK_COPERCEIVE: &str = r#"exec 3>&1
ask() {
  printf "\nCOPERCEIVE_RUNS\n"
  err=$("$@" 2>&1 >&3 3>&-)
  rc=$?
  printf "\nCOPERCEIVE_ANSWER=%s\n" "$rc"
  printf "%s\n" "$err" | tail -n 60 | cut -c1-500 | sed "s/^/COPERCEIVE_ERR=/"
  return "$rc"
}"#;

/// Remote script: asks the coperceive command `argv` for its version, for
/// [`coperceive_answer`] to read.
pub(crate) fn coperceive_version_script(argv: &[String]) -> String {
    let argv = quote_remote_argv(argv);
    format!(
        r#"sh -c '# coperceive-check:coperceive-version
{ASK_COPERCEIVE}
if command -v "$1" >/dev/null 2>&1; then ask "$@" --version
else printf "\nCOPERCEIVE_ANSWER=missing\n"; fi
exit 0' sh {argv}"#
    )
}

/// Remote script: asks the copies of coperceive a login node may have for their version, for
/// [`coperceive_answer`] to read.
///
/// A per-user install often has no `coperceive` on PATH: it is only importable by
/// the configured interpreter (or as a script next to it). Probe those first,
/// then PATH, then what the system python3 lists as installed.
pub fn coperceive_probe_script(interpreter: Option<&str>) -> String {
    let python = shell_quote(interpreter.map(str::trim).unwrap_or(""));
    format!(
        r#"sh -c '# coperceive-check:coperceive-version
{ASK_COPERCEIVE}
if [ -n "$1" ]; then
  if command -v "$1" >/dev/null 2>&1; then ask "$1" -m coperceive --version && exit 0; fi
  cand="$(dirname "$1")/coperceive"
  if [ -x "$cand" ]; then ask "$cand" --version && exit 0; fi
fi
if command -v coperceive >/dev/null 2>&1; then ask coperceive --version && exit 0; fi
listed=$(python3 -c "import importlib.metadata as m; print(m.version(\"coperceive\"))" 2>/dev/null)
if [ -n "$listed" ]; then printf "\nCOPERCEIVE_RUNS\n%s\nCOPERCEIVE_ANSWER=listed\n" "$listed"
else printf "\nCOPERCEIVE_ANSWER=missing\n"; fi
exit 0' sh {python}"#
    )
}

/// Backwards-compatible constant for callers that only have PATH.
pub const COPERCEIVE_VERSION_SCRIPT: &str = r#"sh -c '# coperceive-check:coperceive-version
if command -v coperceive >/dev/null 2>&1; then
  coperceive --version 2>/dev/null | head -n 1
else
  python3 -c "import importlib.metadata as m; print(m.version(\"coperceive\"))" 2>/dev/null
fi'"#;

/// What a login node said when it was asked for coperceive's version.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) enum CoperceiveAnswer {
    Version(String),
    /// It ran, without a version the app can read; the first line it printed, or "".
    NoVersion(String),
    /// Nothing within this limit: whether it is installed is not known.
    NoAnswer(Duration),
    Missing,
    /// It is there but does not start; its first useful error line.
    Failing(String),
    /// SSH did not carry the question, so this says nothing about coperceive.
    Unreached(String),
}

/// Reads the result of [`coperceive_version_script`] or [`coperceive_probe_script`], run with
/// `timeout`. Names in `hide` are taken out of an error line.
pub(crate) fn coperceive_answer(
    result: Result<CommandResult, String>,
    timeout: Duration,
    hide: &[String],
) -> CoperceiveAnswer {
    let result = match result {
        Ok(result) => result,
        Err(error) if error == no_answer_within(timeout) => {
            return CoperceiveAnswer::NoAnswer(timeout)
        }
        Err(error) => return CoperceiveAnswer::Unreached(first_error_line(&error, hide)),
    };
    // Each command that ran: what it printed, its exit status and its errors.
    let mut runs: Vec<(Vec<&str>, &str, String)> = Vec::new();
    let mut printed: Vec<&str> = Vec::new();
    for line in result.stdout.lines() {
        if line == "COPERCEIVE_RUNS" {
            printed.clear();
        } else if let Some(status) = line.strip_prefix("COPERCEIVE_ANSWER=") {
            runs.push((std::mem::take(&mut printed), status, String::new()));
        } else if let Some(error) = line.strip_prefix("COPERCEIVE_ERR=") {
            if let Some((_, _, errors)) = runs.last_mut() {
                errors.push_str(error);
                errors.push('\n');
            }
        } else if !line.trim().is_empty() {
            printed.push(line);
        }
    }
    if runs.is_empty() {
        // The script did not run to its end.
        return CoperceiveAnswer::Unreached(ssh_error_line(&result.stderr, hide));
    }
    let mut answer = CoperceiveAnswer::Missing;
    for (printed, status, errors) in runs {
        let none_so_far = answer == CoperceiveAnswer::Missing;
        let this = match (status, parse_coperceive_version(&printed.join("\n"))) {
            ("0", Some(version)) => return CoperceiveAnswer::Version(version),
            // Only listed as installed: no proof that a copy which failed above starts.
            ("listed", Some(version)) if none_so_far => return CoperceiveAnswer::Version(version),
            ("0", None) => CoperceiveAnswer::NoVersion(
                printed.first().map(|line| shown_line(line, hide)).unwrap_or_default(),
            ),
            ("missing" | "listed", _) => CoperceiveAnswer::Missing,
            _ if says_no_coperceive(&errors) => CoperceiveAnswer::Missing,
            _ if errors.trim().is_empty() => {
                CoperceiveAnswer::Failing(first_error_line(&printed.join("\n"), hide))
            }
            _ => CoperceiveAnswer::Failing(first_error_line(&errors, hide)),
        };
        if none_so_far {
            answer = this;
        }
    }
    answer
}

/// True for the last words of `<python> -m coperceive` where that Python has no coperceive: it
/// ends with status 1, like a copy that fails. Another missing module is such a failure.
pub(crate) fn says_no_coperceive(errors: &str) -> bool {
    errors.trim_end().ends_with("No module named coperceive")
}

/// The line of a failed command's errors that says what went wrong, without its full stop: the
/// exception of a Python traceback, else the first line that names an error, else the first.
pub(crate) fn first_error_line(text: &str, hide: &[String]) -> String {
    let lines: Vec<&str> = text.lines().filter(|line| !line.trim().is_empty()).collect();
    let traceback = lines.iter().position(|line| line.starts_with("Traceback (most recent call"));
    // A traceback's own lines are indented; the exception stands at the margin below them.
    let at_margin: Vec<&str> = lines[traceback.map_or(0, |at| at + 1)..]
        .iter()
        .copied()
        .filter(|line| !line.starts_with(char::is_whitespace))
        .collect();
    let named = at_margin.iter().find(|line| line.to_lowercase().contains("error"));
    let line = match traceback {
        Some(_) => at_margin.first(),
        None => named.or(at_margin.first()),
    };
    let shown = shown_line(line.or(lines.first()).copied().unwrap_or(""), hide);
    if shown.is_empty() {
        "it stopped without a message".to_string()
    } else {
        shown
    }
}

/// What ssh said when it did not carry a question: its words come after any login banner.
pub(crate) fn ssh_error_line(stderr: &str, hide: &[String]) -> String {
    let last = stderr.lines().rev().find(|line| !line.trim().is_empty());
    first_error_line(last.unwrap_or(""), hide)
}

/// One line of a cluster's output as the app shows it: no control characters, no secret, home
/// folder or name in `hide`, and at most 200 characters, cut last so that no half secret stays.
fn shown_line(line: &str, hide: &[String]) -> String {
    let plain: String = line.chars().map(|c| if c.is_control() { ' ' } else { c }).collect();
    let safe = crate::diagnostics::redact(&plain, hide);
    safe.trim().trim_end_matches('.').chars().take(200).collect()
}

/// The names of a server and its account that an error line shown in the app leaves out.
pub(crate) fn names_to_hide(
    profile: &ServerProfile,
    ssh: Option<&SshHostSettings>,
) -> Vec<String> {
    let mut names = vec![profile.name.clone()];
    names.extend([&profile.ssh_alias, &profile.host, &profile.user].into_iter().flatten().cloned());
    if let Some(ssh) = ssh {
        names.extend([&ssh.hostname, &ssh.user].into_iter().flatten().cloned());
        // ProxyJump is `[user@]host[:port]`, and may list several.
        let jumps = ssh.proxy_jump.as_deref().unwrap_or("").split([',', '@']);
        names.extend(jumps.filter_map(|part| part.split(':').next()).map(str::to_string));
    }
    names
}

/// Runs `ssh -G <alias>` and returns effective settings, for the add-server form.
pub fn probe_ssh_alias(alias: &str, ssh_bin: &str) -> Result<SshHostSettings, String> {
    let alias = alias.trim();
    if alias.is_empty() {
        return Err("Choose an SSH host first.".to_string());
    }
    let result = run_ssh_g(ssh_bin, alias, SSH_G_TIMEOUT)
        .map_err(|e| format!("Could not read ~/.ssh/config for {alias}: {e}"))?;
    if !result.success {
        return Err(format!(
            "SSH could not read the settings for {alias} from ~/.ssh/config. Check the Host entry \
             in that file and try again."
        ));
    }
    Ok(crate::server_profiles::parse_ssh_g_output(alias, &result.stdout))
}

/// Convenience: builds a profile from an ssh config alias using `ssh -G`.
pub fn profile_for_alias(alias: &str, ssh_bin: &str) -> Result<(ServerProfile, SshHostSettings), String> {
    let settings = probe_ssh_alias(alias, ssh_bin)?;
    Ok((
        crate::server_profiles::profile_from_ssh_alias(alias, &settings),
        settings,
    ))
}

fn host_settings(entry: &ServerEntry, ssh_bin: &str) -> SshHostSettings {
    if let Some(settings) = &entry.ssh {
        return settings.clone();
    }
    match entry.raw_alias() {
        Some(alias) => match run_ssh_g(ssh_bin, alias, SSH_G_TIMEOUT) {
            Ok(result) if result.success => {
                crate::server_profiles::parse_ssh_g_output(alias, &result.stdout)
            }
            _ => SshHostSettings {
                alias: alias.to_string(),
                ..Default::default()
            },
        },
        None => SshHostSettings::default(),
    }
}

fn skipped_check(name: &str, label: &str, reason: impl Into<String>) -> CheckReport {
    CheckReport {
        name: name.to_string(),
        label: label.to_string(),
        ok: false,
        not_checked: false,
        duration_ms: 0,
        detail: reason.into(),
        hint: Some("When sign-in works, run Test connection again.".to_string()),
    }
}

/// Parses `KEY=VALUE` output of [`ENVIRONMENT_SCRIPT`].
pub fn parse_environment_output(output: &str) -> DiscoveredEnvironment {
    let mut values: std::collections::BTreeMap<String, String> = std::collections::BTreeMap::new();
    for line in output.lines() {
        if let Some((key, value)) = line.split_once('=') {
            values.insert(key.trim().to_string(), value.trim().to_string());
        }
    }
    let get = |key: &str| values.get(key).filter(|v| !v.is_empty()).cloned();
    let module_system = get("MODULE").is_some() || get("LMOD").is_some();
    let mut scratch_candidates = Vec::new();
    for key in ["SCRATCH", "WORK", "TMPDIR"] {
        if let Some(value) = get(key) {
            scratch_candidates.push(value);
        }
    }
    DiscoveredEnvironment {
        module_system,
        conda: get("CONDA"),
        virtualenv: get("VIRTUAL_ENV"),
        python: get("PYTHON"),
        container_runtime: get("APPTAINER").or_else(|| get("SINGULARITY")),
        coperceive_path: get("COPERCEIVE"),
        coperceive_version: None,
        scratch_candidates,
    }
}

/// Expands `$USER`, `${USER}`, `$HOME` and `${HOME}` from facts we already read,
/// instead of asking a remote shell to expand user text (which would execute it).
pub fn expand_path_template(template: &str, user: Option<&str>, home: Option<&str>) -> String {
    let mut expanded = template.to_string();
    for (name, value) in [("USER", user), ("HOME", home)] {
        if let Some(value) = value {
            expanded = expanded
                .replace(&format!("${{{name}}}"), value)
                .replace(&format!("${name}"), value);
        }
    }
    expanded
}

fn infer_user(entry: &ServerEntry, settings: &SshHostSettings, home: Option<&str>) -> Option<String> {
    entry
        .profile
        .user
        .clone()
        .or_else(|| settings.user.clone())
        .or_else(|| {
            home.and_then(|h| h.rsplit('/').next().map(str::to_string))
                .filter(|u| !u.is_empty())
        })
}

/// Parses the output of [`scratch_check_script`] for the template `path`.
pub fn parse_scratch_output(path: &str, output: &str) -> ScratchReport {
    let mut lines = output.lines().map(str::trim).filter(|l| !l.is_empty()).peekable();
    let first = lines.next().unwrap_or("");
    // The folder that was looked at: the deepest one of the path that exists.
    let at = lines
        .next_if(|line| line.starts_with("AT="))
        .map_or(path, |line| &line["AT=".len()..]);
    if first == "NOT_CHECKED" {
        return ScratchReport {
            path: Some(path.to_string()),
            not_checked: true,
            detail: not_checked_detail(path),
            ..Default::default()
        };
    }
    if first != "WRITABLE" {
        return ScratchReport {
            path: Some(path.to_string()),
            detail: format!(
                "Coperceive could not write to {at}. It may not exist for your account, or it \
                 may be full or read-only."
            ),
            ..Default::default()
        };
    }
    let mut free_bytes = None;
    let mut quota_lines = Vec::new();
    for line in lines {
        if free_bytes.is_none() && line.split_whitespace().count() >= 4 {
            let tokens: Vec<&str> = line.split_whitespace().collect();
            // df -Pk: Filesystem 1024-blocks Used Available Capacity Mounted-on
            if let Ok(available_kb) = tokens[3].parse::<u64>() {
                free_bytes = Some(available_kb.saturating_mul(1024));
                continue;
            }
        }
        quota_lines.push(line.to_string());
    }
    let quota = if quota_lines.is_empty() {
        None
    } else {
        Some(quota_lines.join("\n"))
    };
    let detail = match free_bytes {
        Some(bytes) => format!(
            "Scratch folder is writable, with about {:.1} GB free.",
            bytes as f64 / 1_073_741_824.0
        ),
        None => "Scratch folder is writable.".to_string(),
    };
    let detail = if at == path {
        detail
    } else {
        format!("{detail} That is {at} on the login node; each job makes its own folder from {path}.")
    };
    ScratchReport {
        path: Some(path.to_string()),
        writable: true,
        not_checked: false,
        free_bytes,
        quota,
        detail,
    }
}

fn record(
    checks: &mut Vec<CheckReport>,
    name: &str,
    label: &str,
    started: Instant,
    ok: bool,
    detail: impl Into<String>,
    hint: Option<String>,
) {
    checks.push(CheckReport {
        name: name.to_string(),
        label: label.to_string(),
        ok,
        not_checked: false,
        duration_ms: started.elapsed().as_millis() as u64,
        detail: detail.into(),
        hint,
    });
}

/// The row of the scratch folder. A path the login node does not have is no failure.
fn scratch_row(scratch: &ScratchReport, started: Instant) -> CheckReport {
    let hint = if scratch.writable {
        None
    } else if scratch.not_checked {
        Some("Compare the scratch folder in the server's settings with your cluster's guide.")
    } else {
        Some("Choose a scratch folder your account can write to in the server's settings.")
    };
    CheckReport {
        name: "scratch".to_string(),
        label: "Scratch folder".to_string(),
        ok: scratch.writable || scratch.not_checked,
        not_checked: scratch.not_checked,
        duration_ms: started.elapsed().as_millis() as u64,
        detail: scratch.detail.clone(),
        hint: hint.map(str::to_string),
    }
}

/// What the coperceive row says, and what to do, when no version was read.
fn no_version_words(
    answer: &CoperceiveAnswer,
    interpreter: Option<&str>,
) -> (String, &'static str) {
    const SEE_IT: &str = "Run the server's coperceive command with --version in Terminal on the \
                          login node to see the whole message. Then repair that install, or \
                          correct the command in the server's environment settings.";
    match answer {
        CoperceiveAnswer::NoAnswer(limit) => (
            format!(
                "coperceive did not answer within {} seconds, so the app does not know whether \
                 it is installed here or which version it is.",
                limit.as_secs()
            ),
            "The login node may be busy. Run Test connection again in a minute. If it stays like \
             this, run the server's coperceive command with --version in Terminal on the login \
             node and see how long it takes.",
        ),
        CoperceiveAnswer::Failing(line) => {
            (format!("coperceive is on this server but does not start: {line}."), SEE_IT)
        }
        CoperceiveAnswer::Unreached(line) => (
            format!("The app could not ask this server for coperceive: {line}."),
            "Run Test connection again.",
        ),
        CoperceiveAnswer::Version(_) | CoperceiveAnswer::NoVersion(_) => (
            "coperceive ran on this server, but printed no version the app can read.".to_string(),
            SEE_IT,
        ),
        CoperceiveAnswer::Missing => (
            match interpreter {
                Some(interpreter) => format!(
                    "coperceive was not found through the saved command, PATH or the interpreter \
                     {interpreter} (-m coperceive). You can install it yourself, or ask your \
                     cluster administrators for a preinstalled copy."
                ),
                None => "coperceive was not found on this server. You can install it yourself, or \
                         ask your cluster administrators for a preinstalled copy."
                    .to_string(),
            },
            "Coperceive never installs anything on compute nodes. Add its location in the \
             server's environment settings once it is available.",
        ),
    }
}

/// Runs the full read-only connection test for one server entry.
pub fn detect_server(entry: &ServerEntry, opts: &DetectOptions) -> DetectionReport {
    detect_server_with_versions(entry, opts, None)
}

/// [`detect_server`], also keeping the version probe in the session's
/// `versions` cache under the entry's id: Test connection always refreshes it.
pub fn detect_server_with_versions(
    entry: &ServerEntry,
    opts: &DetectOptions,
    versions: Option<&VersionCache>,
) -> DetectionReport {
    detect_within(entry, opts, versions, COPERCEIVE_TIMEOUT)
}

/// [`detect_server_with_versions`], with the limit of each question for coperceive's version.
fn detect_within(
    entry: &ServerEntry,
    opts: &DetectOptions,
    versions: Option<&VersionCache>,
    coperceive_timeout: Duration,
) -> DetectionReport {
    let started = Instant::now();
    let settings = host_settings(entry, &opts.ssh_bin);
    let mut checks: Vec<CheckReport> = Vec::new();
    let mut report = DetectionReport {
        reachable: false,
        signed_in: false,
        scheduler: SchedulerKind::None,
        scheduler_note: None,
        partitions: Vec::new(),
        gpu_types: Vec::new(),
        environment: EnvironmentSetup::default(),
        discovered: DiscoveredServer::default(),
        scratch: ScratchReport::default(),
        checks: Vec::new(),
        ssh: settings.clone(),
        total_ms: 0,
        cluster_version: None,
    };

    let target: SshTarget = match entry.ssh_target() {
        Ok(target) => target,
        Err(error) => {
            record(
                &mut checks,
                "target",
                "Server address",
                Instant::now(),
                false,
                error,
                Some("Add or fix the SSH host for this server.".to_string()),
            );
            report.checks = checks;
            report.total_ms = started.elapsed().as_millis() as u64;
            return report;
        }
    };

    // 1. Reachable and signed in: one BatchMode ssh command.
    let reach_started = Instant::now();
    let reach = crate::ssh::run_ssh_command(
        &opts.ssh_bin,
        &target,
        "true",
        REACHABLE_TIMEOUT,
        None,
    );
    let mut environment: Option<DiscoveredEnvironment> = None;
    let mut env_home: Option<String> = None;
    match reach {
        Ok(CommandResult { success: true, .. }) => {
            report.reachable = true;
            report.signed_in = true;
            record(
                &mut checks,
                "reachable",
                "Reachable and signed in",
                reach_started,
                true,
                "The cluster answered and your SSH key was accepted.",
                None,
            );
        }
        Ok(result) => {
            match classify_ssh_error(&result.stderr) {
                SshErrorKind::PublicKeyAuthRequired(detail) => {
                    report.reachable = true;
                    record(
                        &mut checks,
                        "reachable",
                        "Reachable and signed in",
                        reach_started,
                        false,
                        format!("The cluster is reachable, but it did not accept your SSH key. {detail}"),
                        Some(
                            "Run `ssh-add` in Terminal to load your key, then try again. If your \
                             cluster uses two-factor sign-in, SSH keys are still needed; ask your \
                             administrators which key to use."
                                .to_string(),
                        ),
                    );
                }
                SshErrorKind::EduVpnOrNetworkUnreachable(detail) => {
                    record(
                        &mut checks,
                        "reachable",
                        "Reachable",
                        reach_started,
                        false,
                        format!("We could not reach the cluster. {detail}"),
                        Some(
                            "Check that you are online and connected to the campus VPN (for \
                             example eduVPN), then try again."
                                .to_string(),
                        ),
                    );
                }
                other => {
                    record(
                        &mut checks,
                        "reachable",
                        "Reachable and signed in",
                        reach_started,
                        false,
                        other.to_string(),
                        Some(
                            "Check that SSH to this host works in Terminal, and that the host \
                             entry in ~/.ssh/config is correct."
                                .to_string(),
                        ),
                    );
                }
            }
        }
        Err(error) => {
            record(
                &mut checks,
                "reachable",
                "Reachable",
                reach_started,
                false,
                error.to_string(),
                Some(
                    "The cluster did not answer in time. Check your connection and the VPN, then \
                     try again."
                        .to_string(),
                ),
            );
        }
    }

    if !report.signed_in {
        checks.push(skipped_check(
            "scheduler",
            "Scheduler",
            "Skipped because sign-in did not succeed.",
        ));
        checks.push(skipped_check(
            "partitions",
            "Partitions and GPUs",
            "Skipped because sign-in did not succeed.",
        ));
        checks.push(skipped_check(
            "environment",
            "Environment",
            "Skipped because sign-in did not succeed.",
        ));
        checks.push(skipped_check(
            "scratch",
            "Scratch folder",
            "Skipped because sign-in did not succeed.",
        ));
        report.checks = checks;
        report.total_ms = started.elapsed().as_millis() as u64;
        return report;
    }

    // 2. Scheduler.
    let scheduler_started = Instant::now();
    let mut scheduler_kind = SchedulerKind::None;
    let mut scheduler_note: Option<String> = None;
    let mut partitions: Vec<DiscoveredPartition> = Vec::new();
    match crate::ssh::run_ssh_command(
        &opts.ssh_bin,
        &target,
        SCHEDULER_DETECT_SCRIPT,
        SCHEDULER_TIMEOUT,
        None,
    ) {
        Ok(result) if result.success => {
            let detected = result.stdout.lines().find(|l| !l.trim().is_empty());
            match detected.map(|l| l.trim().to_lowercase()) {
                Some(kind) if kind == "slurm" => {
                    scheduler_kind = SchedulerKind::Slurm;
                    record(
                        &mut checks,
                        "scheduler",
                        "Scheduler",
                        scheduler_started,
                        true,
                        "Slurm was detected.",
                        None,
                    );
                }
                Some(kind) if kind == "pbs" || kind == "lsf" => {
                    scheduler_note = Some(format!(
                        "This cluster runs {} job scheduling. Coperceive can open files today but \
                         only Slurm job submission is supported so far.",
                        kind.to_uppercase()
                    ));
                    record(
                        &mut checks,
                        "scheduler",
                        "Scheduler",
                        scheduler_started,
                        false,
                        scheduler_note.clone().unwrap_or_default(),
                        Some(
                            "You can still use this server for files. Job submission needs a \
                             Slurm cluster for now."
                                .to_string(),
                        ),
                    );
                }
                _ => {
                    scheduler_note = Some(
                        "No scheduler was found on this server. Coperceive can open files over \
                         SSH, but cannot submit jobs here."
                            .to_string(),
                    );
                    record(
                        &mut checks,
                        "scheduler",
                        "Scheduler",
                        scheduler_started,
                        true,
                        scheduler_note.clone().unwrap_or_default(),
                        None,
                    );
                }
            }
        }
        Ok(result) => {
            record(
                &mut checks,
                "scheduler",
                "Scheduler",
                scheduler_started,
                false,
                format!(
                    "Could not ask the cluster which scheduler it runs. {}",
                    result.stderr.trim()
                ),
                Some(
                    "Check that Slurm commands such as `sinfo` work in Terminal on the login node."
                        .to_string(),
                ),
            );
        }
        Err(error) => {
            record(
                &mut checks,
                "scheduler",
                "Scheduler",
                scheduler_started,
                false,
                error.to_string(),
                None,
            );
        }
    }

    // 3. Partitions and GPU types (read-only Slurm discovery).
    if scheduler_kind == SchedulerKind::Slurm {
        let partitions_started = Instant::now();
        let runner = SshRunner::new(opts.ssh_bin.clone(), target.clone());
        let adapter = SlurmAdapter::new(Box::new(runner));
        match adapter.discover() {
            Ok(discovery) => {
                partitions = discovery.partitions;
                if partitions.is_empty() {
                    scheduler_note = Some(
                        "The cluster did not report any partitions. You can still type one in the \
                         server's resources if you know it."
                            .to_string(),
                    );
                }
                if !partitions.is_empty() {
                    let total_gpu_types: BTreeSet<String> = partitions
                        .iter()
                        .flat_map(|p| p.gpu_types.iter().cloned())
                        .collect();
                    let summary = if total_gpu_types.is_empty() {
                        format!("Found {} partition(s).", partitions.len())
                    } else {
                        format!(
                            "Found {} partition(s) and GPU types: {}.",
                            partitions.len(),
                            total_gpu_types.into_iter().collect::<Vec<_>>().join(", ")
                        )
                    };
                    record(
                        &mut checks,
                        "partitions",
                        "Partitions and GPUs",
                        partitions_started,
                        true,
                        summary,
                        None,
                    );
                } else {
                    record(
                        &mut checks,
                        "partitions",
                        "Partitions and GPUs",
                        partitions_started,
                        false,
                        "The cluster did not report any partitions. You can type one in the \
                         server's resources if you know it.",
                        None,
                    );
                }
            }
            Err(error) => {
                record(
                    &mut checks,
                    "partitions",
                    "Partitions and GPUs",
                    partitions_started,
                    false,
                    error,
                    Some(
                        "Check that `sinfo` works in Terminal on the login node.".to_string(),
                    ),
                );
            }
        }
        // The adapter's discover runs `sinfo`; a successful first run already
        // proved the read-only path. Keep a single partitions check entry.
        checks.retain(|c| c.name != "sinfo-probe");
    } else {
        checks.push(skipped_check(
            "partitions",
            "Partitions and GPUs",
            match &scheduler_note {
                Some(note) => note.clone(),
                None => "This server has no scheduler, so there are no partitions to list."
                    .to_string(),
            },
        ));
    }

    // 4. Environment and coperceive install.
    let env_started = Instant::now();
    match crate::ssh::run_ssh_command(
        &opts.ssh_bin,
        &target,
        ENVIRONMENT_SCRIPT,
        ENVIRONMENT_TIMEOUT,
        None,
    ) {
        Ok(result) if result.success => {
            let parsed = parse_environment_output(&result.stdout);
            env_home = result
                .stdout
                .lines()
                .rev()
                .find_map(|l| l.strip_prefix("HOME="))
                .map(str::trim)
                .filter(|v| !v.is_empty())
                .map(str::to_string);
            let mut found: Vec<&str> = Vec::new();
            if parsed.module_system {
                found.push("module system");
            }
            if parsed.conda.is_some() {
                found.push("conda");
            }
            if parsed.virtualenv.is_some() {
                found.push("virtualenv");
            }
            if parsed.container_runtime.is_some() {
                found.push("container runtime");
            }
            if parsed.python.is_some() {
                found.push("python3");
            }
            let detail = if found.is_empty() {
                "No module system, conda, virtualenv or container runtime was found. You can \
                 still open files; set the environment manually in the server's settings."
                    .to_string()
            } else {
                format!("Found: {}.", found.join(", "))
            };
            record(
                &mut checks,
                "environment",
                "Environment",
                env_started,
                true,
                detail,
                None,
            );
            environment = Some(parsed);
        }
        Ok(result) => record(
            &mut checks,
            "environment",
            "Environment",
            env_started,
            false,
            format!("Could not inspect the environment. {}", result.stderr.trim()),
            None,
        ),
        Err(error) => record(
            &mut checks,
            "environment",
            "Environment",
            env_started,
            false,
            error.to_string(),
            None,
        ),
    }

    let mut discovered = DiscoveredServer {
        partitions: partitions.clone(),
        environment: environment.clone().unwrap_or_default(),
        checked_unix: now_unix(),
        gpu_types: partitions
            .iter()
            .flat_map(|p| p.gpu_types.iter().cloned())
            .collect::<BTreeSet<_>>()
            .into_iter()
            .collect(),
    };

    if let Some(env) = environment.as_mut() {
        let version_started = Instant::now();
        let configured_interpreter = entry
            .profile
            .environment
            .interpreter
            .as_deref()
            .map(str::trim)
            .filter(|value| !value.is_empty())
            .or(env.python.as_deref());
        let hide = names_to_hide(&entry.profile, Some(&settings));
        let ask = |script: &str| {
            let result = crate::ssh::run_ssh_command(
                &opts.ssh_bin,
                &target,
                script,
                coperceive_timeout,
                None,
            );
            coperceive_answer(result.map_err(|e| e.to_string()), coperceive_timeout, &hide)
        };
        // First try the exact saved argv. This is what every remote call will
        // use, so a venv install that is not on PATH reports the right version.
        let saved_command = &entry.profile.environment.coperceive_command;
        let mut answer = if saved_command.is_empty() {
            CoperceiveAnswer::Missing
        } else {
            ask(&coperceive_version_script(saved_command))
        };
        // Fallback for drafts that do not have a saved command yet, and for one that is not
        // there. A saved command that is slow or fails keeps its answer: the version of
        // another copy would hide it, and jobs do not use that copy.
        if answer == CoperceiveAnswer::Missing {
            answer = ask(&coperceive_probe_script(configured_interpreter));
        }
        if let CoperceiveAnswer::Version(version) = &answer {
            env.coperceive_version = Some(version.clone());
            // One probe answers the version check and the cluster-datasets
            // check: `capabilities`, how the copy is installed, `--version`.
            let probe_started = Instant::now();
            let runner = crate::slurm_adapter::SshRunner::new(opts.ssh_bin.clone(), target.clone());
            let mut probe =
                crate::cluster_datasets::probe_cluster(&runner, &entry.profile, &opts.app_version);
            // A probe that read no version is compared with the version found above.
            if probe.status.found.is_none() {
                probe.status = crate::cluster_datasets::version_status(
                    &entry.profile,
                    &opts.app_version,
                    Some(version.clone()),
                    probe.status.install.clone(),
                );
            }
            if let Some(versions) = versions {
                versions.remember(&entry.id, &probe);
            }
            let status = probe.status.clone();
            let found = status.found.clone().unwrap_or_else(|| version.clone());
            match (&status.message, status.verdict) {
                (Some(warning), _) => record(
                    &mut checks,
                    "coperceive",
                    "Coperceive on the cluster",
                    version_started,
                    false,
                    warning.clone(),
                    Some(NOTHING_BLOCKED_HINT.to_string()),
                ),
                (None, VersionVerdict::Newer) => record(
                    &mut checks,
                    "coperceive",
                    "Coperceive on the cluster",
                    version_started,
                    true,
                    format!(
                        "coperceive {found} is installed, newer than this app ({}).",
                        status.app_version
                    ),
                    None,
                ),
                (None, _) => record(
                    &mut checks,
                    "coperceive",
                    "Coperceive on the cluster",
                    version_started,
                    true,
                    format!("coperceive {found} is installed, the same version as this app."),
                    None,
                ),
            }
            report.cluster_version = Some(status);
            // Cluster datasets need a newer build than plain job submission does.
            let support = &probe.support;
            match support {
                crate::cluster_datasets::RemoteSupport::Supported { .. } => record(
                    &mut checks,
                    "cluster-datasets",
                    "Cluster datasets",
                    probe_started,
                    true,
                    "This coperceive can detect, index and prepare cluster datasets.",
                    None,
                ),
                crate::cluster_datasets::RemoteSupport::TooOld { .. } => record(
                    &mut checks,
                    "cluster-datasets",
                    "Cluster datasets",
                    probe_started,
                    false,
                    support.too_old_message().unwrap_or_default(),
                    Some(
                        "Run jobs still works; update coperceive on the server to use \
                         cluster datasets."
                            .to_string(),
                    ),
                ),
                // No answer: nothing to report beyond the version row above.
                crate::cluster_datasets::RemoteSupport::Unknown => {}
            }
        } else {
            // No version was read: an earlier verdict for this server is stale.
            if let Some(versions) = versions {
                versions.forget(&entry.id);
            }
            let (detail, hint) = no_version_words(&answer, configured_interpreter);
            record(
                &mut checks,
                "coperceive",
                "Coperceive on the cluster",
                version_started,
                false,
                detail,
                Some(hint.to_string()),
            );
        }
    }

    // 5. Per-user scratch, writable check plus space/quota if available.
    let scratch_started = Instant::now();
    let settings = host_settings(entry, &opts.ssh_bin);
    let configured_scratch = entry.profile.scratch_template.trim().to_string();
    let scratch_template = if configured_scratch.is_empty() {
        discovered
            .environment
            .scratch_candidates
            .first()
            .cloned()
    } else {
        Some(configured_scratch)
    };
    if let Some(template) = scratch_template {
        let user = infer_user(entry, &settings, env_home.as_deref());
        let path = expand_path_template(&template, user.as_deref(), env_home.as_deref());
        match crate::ssh::run_ssh_command(
            &opts.ssh_bin,
            &target,
            &scratch_check_script(&path),
            SCRATCH_TIMEOUT,
            None,
        ) {
            Ok(result) if result.success => {
                let scratch = parse_scratch_output(&path, &result.stdout);
                checks.push(scratch_row(&scratch, scratch_started));
                report.scratch = scratch;
            }
            Ok(result) => {
                report.scratch = ScratchReport {
                    path: Some(path.clone()),
                    writable: false,
                    detail: format!(
                        "Could not check the scratch folder {path}. {}",
                        result.stderr.trim()
                    ),
                    ..Default::default()
                };
                record(
                    &mut checks,
                    "scratch",
                    "Scratch folder",
                    scratch_started,
                    false,
                    report.scratch.detail.clone(),
                    Some("Choose a scratch folder in the server's settings.".to_string()),
                );
            }
            Err(error) => {
                report.scratch = ScratchReport {
                    path: Some(path.clone()),
                    writable: false,
                    detail: error.to_string(),
                    ..Default::default()
                };
                record(
                    &mut checks,
                    "scratch",
                    "Scratch folder",
                    scratch_started,
                    false,
                    error.to_string(),
                    None,
                );
            }
        }
    } else {
        report.scratch = ScratchReport {
            path: None,
            writable: false,
            detail: "No per-user scratch folder was found. You can type one in the server's \
                     settings; Coperceive never assumes a shared location."
                .to_string(),
            ..Default::default()
        };
        record(
            &mut checks,
            "scratch",
            "Scratch folder",
            scratch_started,
            false,
            report.scratch.detail.clone(),
            Some("Type the scratch folder for your account in the server's settings.".to_string()),
        );
    }

    if let Some(env) = &environment {
        discovered.environment = env.clone();
    }
    let mut proposed = proposed_environment(&discovered.environment);
    // If the version probe succeeded through the interpreter the user chose
    // (and coperceive is not a separate PATH executable), the exact argv is
    // `<interpreter> -m coperceive`. The UI takes this detected argv instead
    // of rebuilding it from whatever python the environment probe found.
    if !entry.profile.environment.coperceive_command.is_empty() {
        proposed.coperceive_command = entry.profile.environment.coperceive_command.clone();
    } else if proposed.coperceive_command == vec!["coperceive".to_string()] {
        if let Some(interpreter) = entry
            .profile
            .environment
            .interpreter
            .as_deref()
            .map(str::trim)
            .filter(|value| !value.is_empty())
        {
            if discovered.environment.coperceive_version.is_some() {
                proposed.coperceive_command =
                    vec![interpreter.to_string(), "-m".to_string(), "coperceive".to_string()];
            }
        }
    }
    report.environment = proposed;
    if scheduler_kind == SchedulerKind::Slurm && report.environment.interpreter.is_none() {
        // SINFO discovery succeeded but no interpreter: leave it to the user.
    }
    report.scheduler = scheduler_kind;
    report.scheduler_note = scheduler_note;
    report.partitions = partitions;
    report.discovered = discovered;
    report.checks = checks;
    report.total_ms = started.elapsed().as_millis() as u64;
    report
}

/// Accept `0.0.0`, `coperceive 0.0.0`, a PEP 440 public or local version
/// (`0.1.2rc1`, `0.1.2.dev0`, `0+unknown`), and the same with trailing punctuation.
/// The returned text is the version as printed. The version check compares it
/// with this app's version, so a pre-release or local part is kept.
pub(crate) fn parse_coperceive_version(stdout: &str) -> Option<String> {
    for line in stdout.lines() {
        for raw in line.split_whitespace() {
            if let Some(token) = pep440_token(raw) {
                return Some(token.to_string());
            }
        }
    }
    None
}

/// One whitespace token, with wrapping punctuation removed, when it is a PEP 440 version.
/// A bare integer is refused: a warning's `0` or `1` is not an installed version.
fn pep440_token(raw: &str) -> Option<&str> {
    let trimmed = raw.trim_matches(|ch: char| {
        matches!(ch, ',' | ';' | ':' | '(' | ')' | '[' | ']' | '{' | '}' | '"' | '\'')
    });
    if is_pep440_version(trimmed) {
        return Some(trimmed);
    }
    // A sentence period after the version (`0.1.2.`).
    let without_period = trimmed.strip_suffix('.').unwrap_or(trimmed);
    if without_period != trimmed && is_pep440_version(without_period) {
        return Some(without_period);
    }
    None
}

fn is_pep440_version(input: &str) -> bool {
    let s = input
        .strip_prefix('v')
        .or_else(|| input.strip_prefix('V'))
        .unwrap_or(input);
    if s.is_empty() || s.bytes().all(|byte| byte.is_ascii_digit()) {
        return false;
    }
    let bytes = s.as_bytes();
    let mut i = 0;
    if let Some(bang) = bytes.iter().position(|byte| *byte == b'!') {
        if bang > 0 && bytes[..bang].iter().all(|byte| byte.is_ascii_digit()) {
            i = bang + 1;
        }
    }
    if !consume_digits(bytes, &mut i) {
        return false;
    }
    while i < bytes.len() && bytes[i] == b'.' {
        let dot = i;
        i += 1;
        if !consume_digits(bytes, &mut i) {
            i = dot;
            break;
        }
    }
    let _ = consume_tagged(bytes, &mut i, &["preview", "alpha", "beta", "rc", "pre", "a", "b", "c"]);
    let _ = consume_tagged(bytes, &mut i, &["post", "rev", "r"]);
    let _ = consume_tagged(bytes, &mut i, &["dev"]);
    if i < bytes.len() && bytes[i] == b'+' {
        i += 1;
        if !consume_local(bytes, &mut i) {
            return false;
        }
    }
    i == bytes.len()
}

fn consume_digits(bytes: &[u8], i: &mut usize) -> bool {
    let start = *i;
    while *i < bytes.len() && bytes[*i].is_ascii_digit() {
        *i += 1;
    }
    *i > start
}

fn consume_sep(bytes: &[u8], i: &mut usize) {
    if *i < bytes.len() && matches!(bytes[*i], b'.' | b'_' | b'-') {
        *i += 1;
    }
}

/// Optional separator, a label, an optional separator, and a number. Labels are
/// tried longest first so `rc` is not read as post-release `r`.
fn consume_tagged(bytes: &[u8], i: &mut usize, labels: &[&str]) -> bool {
    let start = *i;
    consume_sep(bytes, i);
    for label in labels {
        let label_bytes = label.as_bytes();
        let end = *i + label_bytes.len();
        let matched = bytes
            .get(*i..end)
            .is_some_and(|window| window.eq_ignore_ascii_case(label_bytes));
        if matched {
            let mut next = end;
            consume_sep(bytes, &mut next);
            if consume_digits(bytes, &mut next) {
                *i = next;
                return true;
            }
        }
    }
    *i = start;
    false
}

fn consume_local(bytes: &[u8], i: &mut usize) -> bool {
    if !consume_alnum(bytes, i) {
        return false;
    }
    while *i < bytes.len() && matches!(bytes[*i], b'.' | b'_' | b'-') {
        let sep = *i;
        *i += 1;
        if !consume_alnum(bytes, i) {
            *i = sep;
            return false;
        }
    }
    true
}

fn consume_alnum(bytes: &[u8], i: &mut usize) -> bool {
    let start = *i;
    while *i < bytes.len() && bytes[*i].is_ascii_alphanumeric() {
        *i += 1;
    }
    *i > start
}

fn now_unix() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;

    const CLUSTER_A: &str = include_str!(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/tests/fixtures/hpc/cluster-a.json"
    ));
    const CLUSTER_B: &str = include_str!(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/tests/fixtures/hpc/cluster-b.json"
    ));
    const CLUSTER_NONE: &str = include_str!(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/tests/fixtures/hpc/cluster-none.json"
    ));
    const CLUSTER_SAVE: &str = include_str!(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/tests/fixtures/hpc/cluster-save.json"
    ));

    struct FakeSsh {
        bin: String,
        _guard: std::sync::MutexGuard<'static, ()>,
    }

    impl FakeSsh {
        fn create() -> Self {
            let guard = crate::test_seams::FAKE_SSH_LOCK
                .lock()
                .unwrap_or_else(|p| p.into_inner());
            let path = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/hpc/fake_ssh.sh");
            Self {
                bin: path.to_string(),
                _guard: guard,
            }
        }
    }

    fn entry_from_fixture(json: &str) -> ServerEntry {
        serde_json::from_str(json).expect("fixture parses as ServerEntry")
    }

    /// This app's version in the tests: the fixture clusters report 0.4.x
    /// (newer), 0.0.0 (cluster-save) and, for the `cluster-a-*` aliases, the
    /// same version, an older one and an unreadable one.
    const APP: &str = "0.1.3";

    fn options(fake: &FakeSsh) -> DetectOptions {
        DetectOptions {
            ssh_bin: fake.bin.clone(),
            app_version: APP.to_string(),
        }
    }

    fn check<'a>(report: &'a DetectionReport, name: &str) -> &'a CheckReport {
        report
            .checks
            .iter()
            .find(|check| check.name == name)
            .unwrap_or_else(|| panic!("no {name} check in {:?}", report.checks))
    }

    #[test]
    fn version_parser_accepts_warnings_and_a_bare_version() {
        assert_eq!(
            parse_coperceive_version("some warning\n0.0.0\n"),
            Some("0.0.0".to_string())
        );
        assert_eq!(
            parse_coperceive_version("coperceive 0.4.1\n"),
            Some("0.4.1".to_string())
        );
        assert_eq!(parse_coperceive_version("not a version"), None);
    }

    #[test]
    fn version_parser_accepts_pep440_public_and_local_versions() {
        // importlib.metadata and `coperceive --version` print PEP 440, including
        // a pre-release, a dev release, and a local version. Each must stay the
        // whole version: the "versions differ" hint compares that text with the
        // desktop app's version, so trimming to digits and dots would hide it.
        assert_eq!(
            parse_coperceive_version("coperceive 0.1.2rc1\n"),
            Some("0.1.2rc1".to_string())
        );
        assert_eq!(
            parse_coperceive_version("0.1.2.dev0\n"),
            Some("0.1.2.dev0".to_string())
        );
        assert_eq!(
            parse_coperceive_version("0+unknown\n"),
            Some("0+unknown".to_string())
        );
        assert_eq!(
            parse_coperceive_version("1!2.0a1.post2.dev3+ubuntu.1\n"),
            Some("1!2.0a1.post2.dev3+ubuntu.1".to_string())
        );
        let release = "0.1.2";
        for form in ["0.1.2rc1", "0.1.2.dev0", "0+unknown"] {
            let parsed = parse_coperceive_version(form).expect(form);
            assert_ne!(
                parsed, release,
                "{form} must stay different from {release} so the differ hint still shows"
            );
        }
        assert_eq!(parse_coperceive_version("0.1.2").as_deref(), Some("0.1.2"));
    }

    #[test]
    fn version_parser_does_not_panic_on_non_ascii() {
        assert_eq!(parse_coperceive_version("0.1é\n"), None);
        assert_eq!(parse_coperceive_version("coperceive 0.1.2é"), None);
        assert_eq!(
            parse_coperceive_version("版本 0.1.2"),
            Some("0.1.2".to_string())
        );
        assert_eq!(parse_coperceive_version("只是警告\n"), None);
    }

    #[test]
    fn coperceive_probe_uses_the_configured_interpreter_before_path() {
        let script = coperceive_probe_script(Some("/home/alice/coperceive-app/.venv/bin/python"));
        assert!(script.contains("coperceive-check:coperceive-version"));
        assert!(script.contains("-m coperceive --version"), "{script}");
        assert!(script.contains("dirname"), "{script}");
        assert!(
            script.contains("/home/alice/coperceive-app/.venv/bin/python"),
            "{script}"
        );
        assert!(script.contains("command -v coperceive"), "{script}");
        // With no configured interpreter the script still tries PATH and python3.
        let fallback = coperceive_probe_script(None);
        assert!(fallback.contains("command -v coperceive"), "{fallback}");
        assert!(fallback.contains("importlib.metadata"), "{fallback}");
    }

    #[test]
    fn no_answer_missing_and_failing_are_three_answers() {
        let read = |stdout: &str, stderr: &str| {
            let result = CommandResult {
                success: false,
                stdout: stdout.to_string(),
                stderr: stderr.to_string(),
            };
            coperceive_answer(Ok(result), COPERCEIVE_TIMEOUT, &[])
        };
        let failed = |errors: &str| {
            read(&format!("\nCOPERCEIVE_RUNS\n\nCOPERCEIVE_ANSWER=1\n{errors}"), "")
        };
        assert_eq!(
            coperceive_answer(Err(no_answer_within(COPERCEIVE_TIMEOUT)), COPERCEIVE_TIMEOUT, &[]),
            CoperceiveAnswer::NoAnswer(COPERCEIVE_TIMEOUT)
        );
        assert_eq!(read("\nCOPERCEIVE_ANSWER=missing\n", ""), CoperceiveAnswer::Missing);
        assert_eq!(
            failed("COPERCEIVE_ERR=/usr/bin/python3: No module named coperceive\n"),
            CoperceiveAnswer::Missing,
            "python -m ends with status 1 here, as a crash does"
        );
        // Another missing module is a copy that is there and fails.
        for (errors, line) in [
            (
                "COPERCEIVE_ERR=Traceback (most recent call last):\n\
                 COPERCEIVE_ERR=  File \"/opt/app/cli.py\", line 3, in <module>\n\
                 COPERCEIVE_ERR=ModuleNotFoundError: No module named 'numpy'\n",
                "ModuleNotFoundError: No module named 'numpy'",
            ),
            ("", "it stopped without a message"),
        ] {
            assert_eq!(failed(errors), CoperceiveAnswer::Failing(line.to_string()));
        }
        // ssh that does not start, or loses the connection, says nothing about coperceive.
        let no_ssh = "No such file or directory (os error 2)";
        assert_eq!(
            coperceive_answer(Err(no_ssh.to_string()), COPERCEIVE_TIMEOUT, &[]),
            CoperceiveAnswer::Unreached(no_ssh.to_string())
        );
        assert_eq!(
            read("Welcome to Example Linux 24.04.1\n", "A banner.\nConnection closed.\n"),
            CoperceiveAnswer::Unreached("Connection closed".to_string())
        );
    }

    #[test]
    fn the_shown_error_line_is_the_useful_one_and_holds_no_secret() {
        let long = "x".repeat(190);
        let (token_at_the_cut, cut) = (format!("{long} token=abcdef"), format!("{long} token=[re"));
        for (text, line) in [
            ("first\nsecond\n", "first"),
            ("usage: coperceive [-h]\ncoperceive: error: bad config.\n", "coperceive: error: bad config"),
            (
                "a warning about an error\nTraceback (most recent call last):\n  File \"a.py\", \
                 line 1\n    raise Stop\nexample.Stop: no licence\n",
                "example.Stop: no licence",
            ),
            ("\u{1b}bad\tthing\u{7}\n", "bad thing"),
            (token_at_the_cut.as_str(), cut.as_str()),
            ("\n \n", "it stopped without a message"),
        ] {
            assert_eq!(first_error_line(text, &[]), line);
        }
    }

    #[test]
    fn the_version_scripts_report_each_case_under_sh() {
        let root = std::env::temp_dir().join(format!("cp-version-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let bin = root.join("my bin");
        std::fs::create_dir_all(&bin).unwrap();
        let put = |name: &str, body: &str| {
            let path = bin.join(name);
            crate::test_seams::write_executable_atomically(&path, &format!("#!/bin/sh\n{body}\n"))
                .expect("write the fake");
            path.to_string_lossy().to_string()
        };
        let run = |script: &str| {
            let output = std::process::Command::new("/bin/sh")
                // A login shell's own words, with a number that looks like a version.
                .args(["-c", &format!("echo Example Linux 24.04.1; {script}")])
                .env("PATH", format!("{}:/usr/bin:/bin", bin.display()))
                .output()
                .expect("run sh");
            let result = CommandResult {
                success: output.status.success(),
                stdout: String::from_utf8_lossy(&output.stdout).to_string(),
                stderr: String::from_utf8_lossy(&output.stderr).to_string(),
            };
            coperceive_answer(Ok(result), COPERCEIVE_TIMEOUT, &[])
        };
        let version = CoperceiveAnswer::Version("0.1.4".to_string());
        let failing = |line: &str| CoperceiveAnswer::Failing(line.to_string());

        // The saved command.
        let absent = bin.join("absent").to_string_lossy().to_string();
        assert_eq!(run(&coperceive_version_script(&[absent.clone()])), CoperceiveAnswer::Missing);
        let long_traceback = "echo \"Traceback (most recent call last):\" >&2\ni=0\n\
                              while [ $i -lt 80 ]; do echo \"  File $i\" >&2; i=$((i+1)); done\n\
                              echo \"ValueError: boom\" >&2\nexit 1";
        for (body, answer) in [
            // A warning's number on stderr is not coperceive's version.
            ("echo \"urllib3 (1.26.5) warns\" >&2\necho \"coperceive 0.1.4\"", version.clone()),
            ("echo hello", CoperceiveAnswer::NoVersion("hello".to_string())),
            ("echo \"example: error: bad config\" >&2\nexit 3", failing("example: error: bad config")),
            (long_traceback, failing("ValueError: boom")),
            ("echo \"python3: No module named coperceive\" >&2\nexit 1", CoperceiveAnswer::Missing),
        ] {
            let command = put("saved command", body);
            let argv = [command, "-m".to_string(), "coperceive".to_string()];
            assert_eq!(run(&coperceive_version_script(&argv)), answer, "{body}");
        }

        // The copies a login node may have.
        put("python3", "exit 1");
        assert_eq!(run(&coperceive_probe_script(None)), CoperceiveAnswer::Missing);
        assert_eq!(run(&coperceive_probe_script(Some(&absent))), CoperceiveAnswer::Missing);
        put(
            "python3",
            "[ \"$2\" = 'import importlib.metadata as m; print(m.version(\"coperceive\"))' ] \
             && echo 0.1.4",
        );
        assert_eq!(run(&coperceive_probe_script(None)), version, "python3 lists it");
        put("coperceive", "echo \"ImportError: no numpy\" >&2\nexit 1");
        assert_eq!(
            run(&coperceive_probe_script(None)),
            failing("ImportError: no numpy"),
            "a listed version does not hide a copy that fails"
        );
        put("coperceive", "echo \"coperceive 0.1.4\"");
        let python = put("python", "echo \"$0: No module named coperceive\" >&2\nexit 1");
        assert_eq!(run(&coperceive_probe_script(Some(&python))), version);
        let _ = std::fs::remove_dir_all(&root);
    }

    /// The fixture's ssh, except that `answer` (shell text) answers each question for
    /// coperceive's version; each one adds a line to the returned file.
    fn answering_ssh(
        fake: &FakeSsh,
        name: &str,
        answer: &str,
    ) -> (DetectOptions, std::path::PathBuf) {
        let root = std::env::temp_dir().join(format!("cp-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap();
        let (ssh, asked) = (root.join("ssh"), root.join("asked"));
        let script = format!(
            "#!/bin/sh\nfor remote; do :; done\ncase \"$remote\" in\n\
             *coperceive-check:coperceive-version*)\necho asked >> '{}'\n{answer}\n;;\nesac\n\
             exec '{}' \"$@\"\n",
            asked.display(),
            fake.bin
        );
        crate::test_seams::write_executable_atomically(&ssh, &script).expect("write the ssh");
        let options = DetectOptions {
            ssh_bin: ssh.to_string_lossy().to_string(),
            app_version: APP.to_string(),
        };
        (options, asked)
    }

    #[test]
    fn a_probe_without_an_answer_in_time_is_not_called_not_found() {
        let fake = FakeSsh::create();
        let (options, asked) = answering_ssh(&fake, "silent", "exec sleep 600");
        let entry = entry_from_fixture(CLUSTER_B);
        let report = detect_within(&entry, &options, None, Duration::from_secs(1));
        let coperceive = check(&report, "coperceive");
        assert!(!coperceive.ok);
        assert_eq!(
            coperceive.detail,
            "coperceive did not answer within 1 seconds, so the app does not know whether it is \
             installed here or which version it is."
        );
        let hint = coperceive.hint.as_deref().unwrap_or("");
        assert!(hint.contains("Run Test connection again in a minute"), "{hint}");
        // Asked once: a second question would only wait as long again.
        assert_eq!(std::fs::read_to_string(&asked).unwrap(), "asked\n");
        assert!(report.cluster_version.is_none());
        let _ = std::fs::remove_dir_all(asked.parent().unwrap());
    }

    #[test]
    fn a_coperceive_that_crashes_shows_its_error_without_host_or_secret() {
        let fake = FakeSsh::create();
        // The saved command fails; the copies the second question looks for would answer.
        let answer = "case \"$remote\" in *importlib*)\n\
                      printf '\\nCOPERCEIVE_RUNS\\n0.1.3\\nCOPERCEIVE_ANSWER=0\\n'; exit 0;;\nesac\n\
                      cat <<'EOF'\n\nCOPERCEIVE_RUNS\n\nCOPERCEIVE_ANSWER=1\n\
                      COPERCEIVE_ERR=Traceback (most recent call last):\n\
                      COPERCEIVE_ERR=  File \"/home/bob/app/cli.py\", line 1, in <module>\n\
                      COPERCEIVE_ERR=RuntimeError: cluster-b.internal.example.org refused \
                      /home/bob/app with token=abc123\nEOF\nexit 0";
        let (options, asked) = answering_ssh(&fake, "crash", answer);
        let report = detect_server(&entry_from_fixture(CLUSTER_B), &options);
        let coperceive = check(&report, "coperceive");
        assert!(!coperceive.ok);
        assert_eq!(
            coperceive.detail,
            "coperceive is on this server but does not start: RuntimeError: <server-3> refused \
             ~/app with token=[redacted]."
        );
        let hint = coperceive.hint.as_deref().unwrap_or("");
        assert!(hint.contains("repair that install"), "{hint}");
        assert_eq!(std::fs::read_to_string(&asked).unwrap(), "asked\n", "no other copy is asked");
        let _ = std::fs::remove_dir_all(asked.parent().unwrap());
    }

    #[test]
    fn portability_cluster_a_module_and_venv_profile() {
        let fake = FakeSsh::create();
        let entry = entry_from_fixture(CLUSTER_A);
        let report = detect_server(&entry, &options(&fake));
        assert!(report.reachable && report.signed_in, "fixture must sign in");
        assert_eq!(report.scheduler, SchedulerKind::Slurm);
        assert!(report
            .partitions
            .iter()
            .any(|p| p.name == "gpu-a100" && p.gpu_types == vec!["a100"]));
        assert!(report
            .partitions
            .iter()
            .any(|p| p.name == "main-cpu" && p.gpu_types.is_empty()));
        assert!(report.partitions[0].max_time.is_some());
        assert_eq!(
            report.ssh.proxy_jump.as_deref(),
            None,
            "cluster-a has no jump host"
        );
        assert!(report.environment.kind == crate::hpc::EnvironmentKind::Venv);
        assert_eq!(
            report.environment.interpreter.as_deref(),
            Some("/home/alice/venvs/coperceive/bin/python")
        );
        assert_eq!(
            report.discovered.environment.coperceive_version.as_deref(),
            Some("0.4.0")
        );
        assert!(report.scratch.writable);
        assert_eq!(report.scratch.path.as_deref(), Some("/scratch/alice"));
        assert!(report.scratch.free_bytes.unwrap() > 0);
        // 0.4.0 is newer than the app: reported, not warned.
        let coperceive = check(&report, "coperceive");
        assert!(coperceive.ok, "{}", coperceive.detail);
        assert_eq!(
            coperceive.detail,
            "coperceive 0.4.0 is installed, newer than this app (0.1.3)."
        );
        let status = report.cluster_version.as_ref().expect("version status");
        assert_eq!(status.verdict, VersionVerdict::Newer);
        assert_eq!(status.message, None);
        assert!(report.total_ms < 60_000);
    }

    #[test]
    fn cluster_save_typed_interpreter_finds_coperceive_and_infinite_walltime() {
        let fake = FakeSsh::create();
        let mut entry = entry_from_fixture(CLUSTER_SAVE);
        let interpreter = "/home/dana/coperceive-app/.venv/bin/python";
        entry.profile.environment.interpreter = Some(interpreter.to_string());
        let report = detect_server(&entry, &options(&fake));
        assert!(report.reachable && report.signed_in);
        assert_eq!(report.scheduler, SchedulerKind::Slurm);
        assert!(report.partitions.iter().all(|p| p.max_time.as_deref() == Some("infinite")));
        assert_eq!(report.environment.kind, crate::hpc::EnvironmentKind::None);
        assert_eq!(
            report.discovered.environment.coperceive_version.as_deref(),
            Some("0.0.0")
        );
        assert!(report.discovered.environment.coperceive_path.is_none());
        assert_eq!(
            report.environment.coperceive_command,
            vec![interpreter.to_string(), "-m".to_string(), "coperceive".to_string()]
        );
        // Changed on purpose: 0.0.0 is a placeholder version, so the row now
        // fails (it was ok with a "versions differ" note) and blocks nothing.
        let coperceive = check(&report, "coperceive");
        assert!(!coperceive.ok);
        assert!(
            coperceive.detail.starts_with(
                "The cluster's coperceive reports the placeholder version 0.0.0, so it may be \
                 older than this app (0.1.3)."
            ),
            "{}",
            coperceive.detail
        );
        assert_eq!(coperceive.hint.as_deref(), Some(NOTHING_BLOCKED_HINT));
        let status = report.cluster_version.as_ref().expect("version status");
        assert_eq!(status.verdict, VersionVerdict::Unversioned);
        assert_eq!(status.found.as_deref(), Some("0.0.0"));
        assert_eq!(status.message.as_deref(), Some(coperceive.detail.as_str()));
        // The saved argv is empty, so the probe ran bare `coperceive`.
        // The command is runnable as copied; the environment note is separate.
        assert_eq!(
            status.update,
            "pip install --upgrade git+https://github.com/adarsh-nl/coperceive@v0.1.3"
        );
        assert_eq!(
            status.update_note.as_deref(),
            Some("in the environment that provides coperceive")
        );
        // Running jobs and cluster datasets still work with it.
        assert!(check(&report, "cluster-datasets").ok);
    }

    #[test]
    fn portability_cluster_b_proxyjump_module_profile() {
        let fake = FakeSsh::create();
        let entry = entry_from_fixture(CLUSTER_B);
        let report = detect_server(&entry, &options(&fake));
        assert!(report.signed_in);
        assert_eq!(report.scheduler, SchedulerKind::Slurm);
        assert_eq!(report.ssh.proxy_jump.as_deref(), Some("jump.example.org"));
        assert!(report
            .partitions
            .iter()
            .any(|p| p.name == "main-cpu" && p.gpu_types.is_empty()));
        assert!(report
            .partitions
            .iter()
            .any(|p| p.name == "gpu-h100" && p.gpu_types == vec!["h100"]));
        assert_eq!(
            report.environment.kind,
            crate::hpc::EnvironmentKind::Modules
        );
        assert_eq!(
            report.discovered.environment.coperceive_version.as_deref(),
            Some("0.4.1")
        );
        assert_eq!(
            report.environment.coperceive_command,
            entry.profile.environment.coperceive_command
        );
        assert!(report.scratch.writable);
        assert_eq!(report.scratch.path.as_deref(), Some("/work/alice"));
        let datasets = report
            .checks
            .iter()
            .find(|check| check.name == "cluster-datasets")
            .expect("Test connection reports cluster-dataset support");
        assert!(datasets.ok, "{}", datasets.detail);
        assert!(check(&report, "coperceive").ok);
        assert_eq!(
            report.cluster_version.as_ref().map(|status| status.verdict),
            Some(VersionVerdict::Newer)
        );
        assert!(report.total_ms < 60_000);
    }

    #[test]
    fn the_coperceive_row_warns_only_for_an_older_or_unreadable_copy() {
        let fake = FakeSsh::create();
        let cases = [
            ("cluster-a-same", true, VersionVerdict::Same, "coperceive 0.1.3 is installed, the same version as this app."),
            (
                "cluster-a-older",
                false,
                VersionVerdict::Older,
                "The cluster's coperceive is 0.1.1, older than this app (0.1.3).",
            ),
            (
                "cluster-a-garbled",
                false,
                VersionVerdict::Unreadable,
                "The cluster's coperceive did not report a version this app can read, so it may \
                 be older than this app (0.1.3).",
            ),
        ];
        for (alias, ok, verdict, detail) in cases {
            let mut entry = entry_from_fixture(CLUSTER_A);
            entry.profile.ssh_alias = Some(alias.to_string());
            let report = detect_server(&entry, &options(&fake));
            assert!(report.signed_in, "{alias}: {:?}", report.checks);
            let coperceive = check(&report, "coperceive");
            assert_eq!(coperceive.ok, ok, "{alias}: {}", coperceive.detail);
            assert!(coperceive.detail.starts_with(detail), "{alias}: {}", coperceive.detail);
            let status = report.cluster_version.as_ref().expect("version status");
            assert_eq!(status.verdict, verdict, "{alias}");
            assert_eq!(status.app_version, APP);
            if ok {
                assert_eq!(coperceive.hint, None, "{alias}");
                assert_eq!(status.message, None, "{alias}");
            } else {
                assert_eq!(coperceive.hint.as_deref(), Some(NOTHING_BLOCKED_HINT), "{alias}");
                assert_eq!(status.message.as_deref(), Some(coperceive.detail.as_str()), "{alias}");
                // cluster-a runs a bare command from its venv.
                assert_eq!(
                    status.update,
                    "pip install --upgrade git+https://github.com/adarsh-nl/coperceive@v0.1.3",
                    "{alias}"
                );
                assert_eq!(
                    status.update_note.as_deref(),
                    Some("in the environment that provides /home/alice/venvs/coperceive/bin/coperceive"),
                    "{alias}"
                );
            }
            // A version warning never fails the cluster-datasets check.
            assert!(check(&report, "cluster-datasets").ok, "{alias}");
        }
    }

    #[test]
    fn test_connection_keeps_the_probe_for_the_session() {
        let fake = FakeSsh::create();
        let cache = VersionCache::default();
        let entry = entry_from_fixture(CLUSTER_SAVE);
        let report = detect_server_with_versions(&entry, &options(&fake), Some(&cache));
        let kept = cache.cached(&entry.id).expect("kept under the entry's id");
        assert_eq!(Some(&kept.status), report.cluster_version.as_ref());
        assert_eq!(kept.status.verdict, VersionVerdict::Unversioned);
        // cluster-none's --version prints 0.0.0 but its capability probe gets no
        // answer (exit 127): the row compares the --version text, and nothing
        // is kept, so a later dataset error probes again.
        let none = entry_from_fixture(CLUSTER_NONE);
        let report = detect_server_with_versions(&none, &options(&fake), Some(&cache));
        let status = report.cluster_version.as_ref().expect("compared with --version");
        assert_eq!(status.verdict, VersionVerdict::Unversioned);
        assert_eq!(status.found.as_deref(), Some("0.0.0"));
        assert!(!check(&report, "coperceive").ok);
        assert!(report.checks.iter().all(|row| row.name != "cluster-datasets"), "{:?}", report.checks);
        assert!(cache.cached(&none.id).is_none());
        assert!(cache.cached(&entry.id).is_some());
    }

    #[test]
    fn test_connection_that_finds_no_coperceive_forgets_the_kept_verdict() {
        let fake = FakeSsh::create();
        let cache = VersionCache::default();
        let mut entry = entry_from_fixture(CLUSTER_SAVE);
        detect_server_with_versions(&entry, &options(&fake), Some(&cache));
        assert!(cache.cached(&entry.id).is_some());
        // The same server after its coperceive was removed: Test finds none,
        // so the earlier "0.0.0" verdict no longer describes it.
        entry.profile.ssh_alias = Some("cluster-save-gone".to_string());
        let report = detect_server_with_versions(&entry, &options(&fake), Some(&cache));
        let coperceive = check(&report, "coperceive");
        assert!(!coperceive.ok);
        assert!(coperceive.detail.contains("was not found"), "{}", coperceive.detail);
        assert!(report.cluster_version.is_none());
        assert!(cache.cached(&entry.id).is_none());
    }

    #[test]
    fn portability_none_scheduler_profile_reports_no_jobs_without_guessing() {
        let fake = FakeSsh::create();
        let entry = entry_from_fixture(CLUSTER_NONE);
        let report = detect_server(&entry, &options(&fake));
        assert!(report.reachable && report.signed_in);
        assert_eq!(report.scheduler, SchedulerKind::None);
        assert!(report.partitions.is_empty());
        assert!(report
            .scheduler_note
            .as_deref()
            .unwrap_or("")
            .contains("No scheduler"));
        assert!(!entry.profile.defaults.partition.is_some());
    }

    #[test]
    fn unreachable_server_explains_vpn_and_skips_remote_checks() {
        let fake = FakeSsh::create();
        let mut entry = entry_from_fixture(CLUSTER_A);
        entry.profile.ssh_alias = Some("unreachable".to_string());
        let report = detect_server(&entry, &options(&fake));
        assert!(!report.reachable);
        assert!(!report.signed_in);
        assert!(report.partitions.is_empty());
        let reachable = report.checks.iter().find(|c| c.name == "reachable").unwrap();
        assert!(!reachable.ok);
        assert!(
            reachable.hint.as_deref().unwrap_or("").contains("VPN"),
            "unreachable hint must mention the VPN: {:?}",
            reachable.hint
        );
        assert!(report
            .checks
            .iter()
            .filter(|c| c.name != "reachable")
            .all(|c| !c.ok));
    }

    #[test]
    fn unsigned_in_server_explains_agent_and_skips_remote_checks() {
        let fake = FakeSsh::create();
        let mut entry = entry_from_fixture(CLUSTER_A);
        entry.profile.ssh_alias = Some("locked".to_string());
        let report = detect_server(&entry, &options(&fake));
        assert!(report.reachable);
        assert!(!report.signed_in);
        let reachable = report.checks.iter().find(|c| c.name == "reachable").unwrap();
        assert!(!reachable.ok);
        assert!(reachable.hint.as_deref().unwrap_or("").contains("ssh-add"));
        assert!(report.checks.iter().any(|c| c.name == "scheduler" && !c.ok));
    }

    #[test]
    fn scratch_check_quotes_path_with_spaces_quotes_and_semicolon() {
        let path = "/scratch/alice dir/it's; touch /tmp/x";
        let script = scratch_check_script(path);
        assert!(
            script.ends_with("' sh '/scratch/alice dir/it'\\''s; touch /tmp/x'"),
            "the path must be one quoted word after the script, not part of it: {script}"
        );
        assert!(!script.contains("\n; touch /tmp/x"));
    }

    #[test]
    fn expand_path_template_only_expands_known_values() {
        assert_eq!(
            expand_path_template("/scratch/$USER", Some("alice"), Some("/home/alice")),
            "/scratch/alice"
        );
        assert_eq!(
            expand_path_template("$SCRATCH", None, None),
            "$SCRATCH",
            "unknown variables stay literal and are quoted later"
        );
        assert_eq!(
            expand_path_template("$HOME/work", None, Some("/home/alice")),
            "/home/alice/work"
        );
    }

    #[test]
    fn scratch_output_parses_space_and_quota() {
        let report = parse_scratch_output(
            "/scratch/alice",
            "WRITABLE\n/dev/sdb1 1024 10 500000 1% /scratch\nDisk quotas for user alice: none\n",
        );
        assert!(report.writable);
        assert_eq!(report.free_bytes, Some(500_000 * 1024));
        assert!(report.quota.as_deref().unwrap_or("").contains("Disk quotas"));
    }

    #[test]
    fn scratch_output_names_the_folder_looked_at_and_what_was_not_checked() {
        let template = "/scratch/alice/$SLURM_JOB_ID";
        let good = parse_scratch_output(
            template,
            "WRITABLE\nAT=/scratch/alice\n/dev/sdb1 1024 10 500000 1% /scratch\n",
        );
        assert!(good.writable && !good.not_checked);
        assert_eq!(good.path.as_deref(), Some(template));
        assert_eq!((good.free_bytes, good.quota.clone()), (Some(500_000 * 1024), None));
        assert!(good.detail.contains("That is /scratch/alice on the login node"), "{}", good.detail);
        let bad = parse_scratch_output(template, "NOT_WRITABLE\nAT=/scratch\n");
        assert!(!bad.writable && !bad.not_checked);
        assert!(
            bad.detail.starts_with("Coperceive could not write to /scratch."),
            "{}",
            bad.detail
        );
        let unknown = parse_scratch_output("/local/$SLURM_JOB_ID", "NOT_CHECKED\n");
        assert!(!unknown.writable && unknown.not_checked);
        assert!(
            unknown.detail.contains("nothing of /local exists there"),
            "{}",
            unknown.detail
        );
        // The checklist's row: not checked is no failure, and only a real one is.
        let row = |scratch: &ScratchReport| {
            let row = scratch_row(scratch, Instant::now());
            (row.ok, row.not_checked, row.hint.is_some())
        };
        assert_eq!(row(&good), (true, false, false));
        assert_eq!(row(&bad), (false, false, true));
        assert_eq!(row(&unknown), (true, true, true));
    }

    #[test]
    fn an_option_like_destination_is_never_handed_to_ssh() {
        // Test connection can receive an entry that was never saved (so never
        // validated); the destination check must still stop it before ssh runs.
        let options = DetectOptions {
            ssh_bin: "/nonexistent/coperceive-test-ssh".to_string(),
            app_version: APP.to_string(),
        };
        let mut alias = entry_from_fixture(CLUSTER_A);
        alias.profile.ssh_alias = Some("-oProxyCommand=touch /tmp/coperceive-marker".to_string());
        let mut host = entry_from_fixture(CLUSTER_A);
        host.profile.ssh_alias = None;
        host.profile.host = Some("-oProxyCommand=touch /tmp/coperceive-marker".to_string());
        let mut user = entry_from_fixture(CLUSTER_A);
        user.profile.ssh_alias = None;
        user.profile.host = Some("login.example".to_string());
        user.profile.user = Some("-oProxyJump=x@evil.example,y".to_string());
        for entry in [alias, host, user] {
            let report = detect_server(&entry, &options);
            assert!(!report.reachable, "{:?}", report.checks);
            assert_eq!(report.checks.len(), 1, "{:?}", report.checks);
            assert_eq!(report.checks[0].name, "target", "{:?}", report.checks);
            assert!(!report.checks[0].ok);
            assert!(report.checks[0].detail.contains("'-'"), "{:?}", report.checks);
        }
    }

    #[test]
    fn detection_report_json_never_contains_token_or_password() {
        let fake = FakeSsh::create();
        let entry = entry_from_fixture(CLUSTER_A);
        let report = detect_server(&entry, &options(&fake));
        let json = serde_json::to_string(&report).expect("serialize").to_lowercase();
        for forbidden in ["token", "password", "private_key", "secret"] {
            assert!(!json.contains(forbidden), "report leaked {forbidden}: {json}");
        }
    }

    #[test]
    fn environment_script_uses_shared_bash_or_sh_module_probe() {
        assert!(ENVIRONMENT_SCRIPT.starts_with("bash -c '# coperceive-check:environment\n"));
        assert!(ENVIRONMENT_SCRIPT.contains("|| sh -c '# coperceive-check:environment\n"));
        assert!(ENVIRONMENT_SCRIPT.contains(crate::ssh::MODULE_PROBE_BASH));
        assert!(ENVIRONMENT_SCRIPT.contains(crate::ssh::MODULE_PROBE_SH));
        assert!(ENVIRONMENT_SCRIPT.contains(r#"printf "\nMODULE=%s\n" "$MOD""#));
        assert!(!ENVIRONMENT_SCRIPT.contains("-lc"));
        assert!(!ENVIRONMENT_SCRIPT.contains("MODULESHOME"));

        for (output, expected) in [
            ("Welcome\nMODULE=module\nLMOD=\n", true),
            ("MODULE=/usr/bin/module\nLMOD=\n", true),
            ("MODULE=/fake/module\nMODULE=\nLMOD=\n", false),
            ("MODULE=\nLMOD=\n", false),
        ] {
            let parsed = parse_environment_output(output);
            assert_eq!(parsed.module_system, expected, "output={output:?}");
        }
    }

    #[test]
    #[cfg(unix)]
    fn environment_script_detects_module_bash_function_binary_and_sh_fallback() {
        use std::os::unix::fs::PermissionsExt;

        let root = std::env::temp_dir().join(format!("cp-detect-env-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let empty_home = root.join("empty_home");
        std::fs::create_dir_all(&empty_home).unwrap();

        let run_probe = |mut cmd: std::process::Command,
                         prelude: &str,
                         path: &str,
                         extra: &[(&str, &str)]| {
            let shell = cmd.get_program().to_string_lossy().into_owned();
            if prelude.is_empty() {
                cmd.args(["-c", ENVIRONMENT_SCRIPT]);
            } else {
                let script = format!("{prelude}; eval \"$1\"");
                cmd.args(["-c", script.as_str(), shell.as_str(), ENVIRONMENT_SCRIPT]);
            }
            cmd.env_clear().env("HOME", &empty_home).env("PATH", path);
            for (k, v) in extra {
                cmd.env(k, v);
            }
            let out = cmd.output().expect("run ENVIRONMENT_SCRIPT");
            assert!(
                out.status.success(),
                "status={} stderr={}",
                out.status,
                String::from_utf8_lossy(&out.stderr)
            );
            String::from_utf8(out.stdout).unwrap()
        };

        // 1. Exported bash function under bash and when /bin/sh invokes ENVIRONMENT_SCRIPT.
        let out = run_probe(
            std::process::Command::new("bash"),
            "module() { :; }; export -f module",
            "/usr/bin:/bin",
            &[],
        );
        assert!(parse_environment_output(&out).module_system, "{out}");

        // 2. BASH_ENV defines module function (also tested through /bin/sh, dash on Debian/Ubuntu).
        let bash_env = root.join("modules_env.sh");
        std::fs::write(&bash_env, "module() { :; }\n").unwrap();
        let out = run_probe(
            std::process::Command::new("/bin/sh"),
            "",
            "/usr/bin:/bin",
            &[("BASH_ENV", bash_env.to_str().unwrap())],
        );
        assert!(parse_environment_output(&out).module_system, "{out}");

        // 3. Executable module binary on PATH (skipping a preceding mode-0644 file).
        let bad_dir = root.join("bad_bin");
        let good_dir = root.join("good_bin");
        std::fs::create_dir_all(&bad_dir).unwrap();
        std::fs::create_dir_all(&good_dir).unwrap();
        let bad_mod = bad_dir.join("module");
        std::fs::write(&bad_mod, "#!/bin/sh\n").unwrap();
        std::fs::set_permissions(&bad_mod, std::fs::Permissions::from_mode(0o644)).unwrap();
        let good_mod = good_dir.join("module");
        std::fs::write(&good_mod, "#!/bin/sh\nexit 0\n").unwrap();
        std::fs::set_permissions(&good_mod, std::fs::Permissions::from_mode(0o755)).unwrap();
        let mod_path = format!("{}:{}:/usr/bin:/bin", bad_dir.display(), good_dir.display());
        let out = run_probe(std::process::Command::new("/bin/sh"), "", &mod_path, &[]);
        assert!(parse_environment_output(&out).module_system, "{out}");

        // 4. sh fallback when bash is absent from PATH (with and without module binary).
        let no_bash_dir = root.join("no_bash");
        std::fs::create_dir_all(&no_bash_dir).unwrap();
        std::os::unix::fs::symlink("/bin/sh", no_bash_dir.join("sh")).unwrap();
        let out = run_probe(
            std::process::Command::new("/bin/sh"),
            "",
            no_bash_dir.to_str().unwrap(),
            &[],
        );
        assert!(!parse_environment_output(&out).module_system, "{out}");

        let mod_only_dir = root.join("no_bash_with_mod");
        std::fs::create_dir_all(&mod_only_dir).unwrap();
        std::os::unix::fs::symlink("/bin/sh", mod_only_dir.join("sh")).unwrap();
        std::os::unix::fs::symlink(&good_mod, mod_only_dir.join("module")).unwrap();
        let out = run_probe(
            std::process::Command::new("/bin/sh"),
            "",
            mod_only_dir.to_str().unwrap(),
            &[],
        );
        assert!(parse_environment_output(&out).module_system, "{out}");

        // 5. Noisy BASH_ENV printing fake MODULE=/HOME= without a trailing newline.
        let noisy_env = root.join("noisy_env.sh");
        std::fs::write(
            &noisy_env,
            "printf 'Welcome!'\necho 'MODULE=/fake/module'\necho 'HOME=/fake/home'\nprintf 'trailing'",
        )
        .unwrap();
        let out = run_probe(
            std::process::Command::new("/bin/sh"),
            "",
            "/usr/bin:/bin",
            &[("BASH_ENV", noisy_env.to_str().unwrap())],
        );
        assert!(!parse_environment_output(&out).module_system, "{out}");
        let real_home = out.lines().rev().find_map(|l| l.strip_prefix("HOME="));
        assert_eq!(real_home, Some(empty_home.to_str().unwrap()), "{out}");

        let _ = std::fs::remove_dir_all(&root);
    }
}

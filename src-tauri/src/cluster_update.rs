// SPDX-License-Identifier: Apache-2.0
//! "Update on the cluster…": move the server's git checkout of coperceive to
//! this app's release, only after the user confirmed the exact command.
//!
//! The command is the version warning's own `update` string
//! ([`crate::cluster_datasets::update_command`]); nothing here builds another
//! one, so the text the dialog shows is the text that runs. Before it runs, a
//! fixed read-only script ([`PRECHECK_SCRIPT`]) checks the checkout: a git
//! checkout with no changed or untracked files, on a branch or exactly at a
//! tag, whose `origin` has the release tag. Any other answer refuses with what
//! to do, and nothing runs. Nothing is stashed, reset or removed, nothing uses
//! `sudo`, and the profile is not changed.
//!
//! The CLI's `coperceive cluster update` (`coperceive/cluster_update.py`) builds
//! the same two commands and reads the check the same way;
//! `tests/fixtures/cluster_update/vectors.json` holds both to the same text.

use std::collections::HashSet;
use std::sync::atomic::AtomicBool;
use std::sync::{Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

use serde::Serialize;

use crate::cluster_datasets::{ClusterProbe, VersionCache};
use crate::cluster_version::{target_ref, ClusterVersionStatus, InstallKind, VersionVerdict};
use crate::hpc::{coperceive_argv, ServerProfile};
use crate::slurm_adapter::RemoteRunner;
use crate::ssh::{shell_quote, StreamError, StreamLimits};

/// The read-only check; its arguments are the checkout folder and the tag. It
/// prints `KEY=value` lines ([`read_precheck`]) and always exits 0. `git
/// status` runs with `GIT_OPTIONAL_LOCKS=0`, so with git 2.15 or later it does
/// not refresh the index; `git config --get` (which every git version has)
/// looks for `origin`, and `git ls-remote` asks the remote without writing
/// anything.
pub const PRECHECK_SCRIPT: &str = r#"sh -c '# coperceive-check:update
dir=$1
tag=$2
export GIT_OPTIONAL_LOCKS=0 GIT_TERMINAL_PROMPT=0
if [ -e "$dir/.git" ] && [ "$(git -C "$dir" rev-parse --is-inside-work-tree 2>/dev/null)" = true ]; then echo REPO=1; else echo REPO=0; exit 0; fi
printf "HEAD=%s\n" "$(git -C "$dir" rev-parse --verify -q HEAD 2>/dev/null)"
printf "BRANCH=%s\n" "$(git -C "$dir" symbolic-ref -q --short HEAD 2>/dev/null)"
printf "AT_TAG=%s\n" "$(git -C "$dir" describe --exact-match --tags HEAD 2>/dev/null)"
if changes=$(git -C "$dir" status --porcelain 2>/dev/null); then printf "CHANGED=%s\n" "$(printf "%s" "$changes" | grep -c .)"; else echo CHANGED=unknown; fi
if git -C "$dir" config --get remote.origin.url >/dev/null 2>&1; then echo ORIGIN=1; git -C "$dir" ls-remote --exit-code --tags origin "refs/tags/$tag" >/dev/null 2>&1; printf "REMOTE_TAG=%s\n" "$?"; else echo ORIGIN=0; fi
exit 0'"#;

/// The check is one wall clock, the same 45 s as the other one-shot cluster
/// reads (`git ls-remote` is the only step that leaves the login node).
pub const PRECHECK_LIMITS: StreamLimits = StreamLimits::wall(Duration::from_secs(45));

/// The update's limits, counting every line on stdout and stderr:
/// - first line, 120 s: `git fetch` prints nothing when no tag is new, and a
///   slow remote can keep it quiet for a while (the index's start-up allowance);
/// - idle, 180 s: `pip install -e` can be quiet while it builds or resolves;
/// - total, 600 s: ten minutes, the most the update may hold a login node.
///
/// The idle value is not measured on a real cluster yet (see the design note).
pub const UPDATE_LIMITS: StreamLimits = StreamLimits::new(
    Duration::from_secs(120),
    Duration::from_secs(180),
    Duration::from_secs(600),
);

/// The longest output line passed to the web; the rest is cut.
const OUTPUT_LINE_CHARS: usize = 2000;

/// What one update moves, and the exact command that moves it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct UpdateTarget {
    pub location: String,
    pub tag: String,
    pub command: String,
}

/// The update for `status` (the profile's kept version status): its own
/// `update` command, refused unless the copy is an older, unversioned or
/// unreadable git checkout with a full path, run as `<python> -m coperceive`
/// with a Python that does not start with `-`. The last three refusals are
/// worded as in the CLI.
pub fn update_target(
    profile: &ServerProfile,
    status: &ClusterVersionStatus,
) -> Result<UpdateTarget, String> {
    if !status.verdict.warns() {
        return Err(
            "The cluster's coperceive is not older than this app, so there is nothing to update."
                .to_string(),
        );
    }
    let location = match (status.install.kind, status.install.location.as_deref()) {
        (InstallKind::GitCheckout, Some(location)) if !location.is_empty() && !status.update.is_empty() => location,
        _ => {
            return Err(
                "Only a git checkout of coperceive can be updated from the app, and this copy is installed \
                 another way. Update it with the command in the warning."
                    .to_string(),
            )
        }
    };
    let argv = coperceive_argv(profile, &[]);
    if !location.starts_with('/') {
        return Err(format!(
            "The checkout folder {location} is not a full path, so it is not updated from here. Update \
             that copy by hand."
        ));
    }
    if argv.len() < 3 || argv[1] != "-m" {
        return Err(format!(
            "The profile starts coperceive with {}, not with <python> -m coperceive, so it is not known \
             which Python to install into. Run the update by hand in the environment that provides {}.",
            argv[0], argv[0]
        ));
    }
    if argv[0].starts_with('-') {
        return Err(format!(
            "The Python {} starts with '-', so it is not run from here. Put the Python's full path first \
             in the profile's coperceive command.",
            argv[0]
        ));
    }
    Ok(UpdateTarget {
        location: location.to_string(),
        tag: target_ref(&status.app_version),
        command: status.update.clone(),
    })
}

/// The read-only check of the checkout at `location` for `tag`.
pub fn precheck_command(location: &str, tag: &str) -> String {
    format!(
        "{PRECHECK_SCRIPT} sh {} {}",
        shell_quote(location),
        shell_quote(tag)
    )
}

/// What the check found: ready, or why nothing may run.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum PrecheckOutcome {
    Ready,
    NoAnswer,
    NotACheckout,
    StatusUnreadable,
    Changes,
    UnknownCommit,
    NoOrigin,
    TagMissing,
    RemoteUnreachable,
}

/// [`read_precheck`]'s reading: the outcome, the refusal in words (empty when
/// ready), and where the checkout is now (empty when not known).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Precheck {
    pub outcome: PrecheckOutcome,
    pub message: String,
    pub current: String,
}

/// The value after `key` on the first line that starts with it, trimmed.
fn precheck_field<'a>(lines: &[&'a str], key: &str) -> Option<&'a str> {
    lines
        .iter()
        .copied()
        .find_map(|line| line.strip_prefix(key))
        .map(str::trim)
}

/// Read [`precheck_command`]'s output; lines it does not print are ignored.
pub fn read_precheck(stdout: &str, location: &str, tag: &str) -> Precheck {
    let lines: Vec<&str> = stdout
        .lines()
        .map(str::trim)
        .filter(|line| !line.is_empty())
        .collect();
    let field = |key: &str| precheck_field(&lines, key);
    let folder = shell_quote(location);
    let answer = |outcome, message: String, current: &str| Precheck {
        outcome,
        message,
        current: current.to_string(),
    };
    let no_answer = || {
        "The update check printed nothing Coperceive can read, so nothing was run. Check that sh and \
         git run in a shell on the cluster, then try again."
            .to_string()
    };
    match field("REPO=") {
        None => return answer(PrecheckOutcome::NoAnswer, no_answer(), ""),
        Some("1") => {}
        Some(_) => {
            let message = format!(
                "The folder {location} is not a git checkout, so it cannot be updated from here. \
                 Update that copy by hand."
            );
            return answer(PrecheckOutcome::NotACheckout, message, "");
        }
    }
    let head: String = field("HEAD=").unwrap_or("").chars().take(7).collect();
    let branch = field("BRANCH=").unwrap_or("");
    let at_tag = field("AT_TAG=").unwrap_or("");
    let current = match (branch.is_empty(), at_tag.is_empty(), head.is_empty()) {
        (false, _, false) => format!("on branch {branch} at {head}"),
        (false, _, true) => format!("on branch {branch}"),
        (true, false, false) => format!("at tag {at_tag} ({head})"),
        (true, false, true) => format!("at tag {at_tag}"),
        (true, true, false) => format!("at commit {head}"),
        (true, true, true) => String::new(),
    };
    let changed = match field("CHANGED=") {
        None => return answer(PrecheckOutcome::NoAnswer, no_answer(), &current),
        Some(count) if !count.is_empty() && count.bytes().all(|byte| byte.is_ascii_digit()) => {
            count.parse::<u64>().unwrap_or(u64::MAX)
        }
        Some(_) => {
            return answer(
                PrecheckOutcome::StatusUnreadable,
                format!(
                    "Git could not read the state of {location}, so nothing was run. Run git -C {folder} \
                     status on the cluster to see why, then try again."
                ),
                &current,
            )
        }
    };
    if changed > 0 {
        let files = if changed == 1 { "file" } else { "files" };
        return answer(
            PrecheckOutcome::Changes,
            format!(
                "The checkout {location} has {changed} changed or untracked {files}, so nothing was run. \
                 The update never stashes, resets or removes anything: commit, move or remove the changes \
                 yourself (git -C {folder} status lists them), then try again."
            ),
            &current,
        );
    }
    if branch.is_empty() && at_tag.is_empty() {
        return answer(
            PrecheckOutcome::UnknownCommit,
            format!(
                "The checkout {location} is at a commit with no branch or tag, so the update would leave \
                 that commit behind. Check out a branch or a release tag there, then try again."
            ),
            &current,
        );
    }
    if field("ORIGIN=") == Some("0") {
        return answer(
            PrecheckOutcome::NoOrigin,
            format!(
                "The checkout {location} has no remote called origin, so the release cannot be fetched. \
                 Add the project's repository as origin there, then try again."
            ),
            &current,
        );
    }
    match field("REMOTE_TAG=") {
        None => answer(PrecheckOutcome::NoAnswer, no_answer(), &current),
        Some("0") => answer(PrecheckOutcome::Ready, String::new(), &current),
        Some("2") => answer(
            PrecheckOutcome::TagMissing,
            format!(
                "Release {tag} is not published in the origin repository of {location} yet, so there is \
                 nothing to update to. Try again once it is published."
            ),
            &current,
        ),
        Some(_) => answer(
            PrecheckOutcome::RemoteUnreachable,
            format!(
                "The cluster could not reach the origin repository of {location} to look for {tag}, so \
                 nothing was run. Check that git -C {folder} ls-remote origin works on the cluster, then \
                 try again."
            ),
            &current,
        ),
    }
}

/// What the dialog shows: the install, where it is now, the release and the
/// exact command, or why nothing may run (`outcome` is not `ready`).
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct UpdateCheck {
    pub outcome: PrecheckOutcome,
    pub message: String,
    pub install_kind: InstallKind,
    pub location: String,
    pub current: String,
    pub found: Option<String>,
    pub app_version: String,
    pub tag: String,
    pub command: String,
}

/// The last line of `text` that is not blank.
fn last_line(text: &str) -> Option<&str> {
    text.lines()
        .map(str::trim)
        .filter(|line| !line.is_empty())
        .last()
}

/// Run the read-only check for `status` (nothing else runs).
pub fn check_update(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    status: &ClusterVersionStatus,
    cancel: &AtomicBool,
) -> Result<UpdateCheck, String> {
    let target = update_target(profile, status)?;
    let command = precheck_command(&target.location, &target.tag);
    let result = runner
        .run_streaming(&command, PRECHECK_LIMITS, cancel, &mut |_| true)
        .map_err(|error| {
            format!("{error} The update check did not finish, so nothing was run. Try again.")
        })?;
    if !result.success {
        let detail = last_line(&result.stderr).unwrap_or("no message");
        return Err(format!(
            "The update check could not run on the cluster ({detail}), so nothing was run. Check the \
             connection with Test connection under Servers, then try again."
        ));
    }
    let precheck = read_precheck(&result.stdout, &target.location, &target.tag);
    Ok(UpdateCheck {
        outcome: precheck.outcome,
        message: precheck.message,
        install_kind: status.install.kind,
        location: target.location,
        current: precheck.current,
        found: status.found.clone(),
        app_version: status.app_version.clone(),
        tag: target.tag,
        command: target.command,
    })
}

/// How an update ended: the version status read again afterwards (None when
/// that check did not answer) and the sentence to show.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct UpdateDone {
    pub status: Option<ClusterVersionStatus>,
    pub message: String,
}

/// The profiles with an update running from this app. A second update of the
/// same server while one runs (the screen was left and opened again) would run
/// `git checkout` and `pip install` twice at once in one folder and one
/// environment, so the check and the run refuse it until the first one ends.
#[derive(Debug, Default)]
pub struct RunningUpdates(Mutex<HashSet<String>>);

/// One running update ([`RunningUpdates::start`]); dropping it ends it.
struct RunningUpdate<'a> {
    runs: &'a RunningUpdates,
    profile_id: String,
}

impl RunningUpdates {
    /// The refusal while an update of `profile_id` runs, else `Ok`.
    pub fn refuse_while_running(
        &self,
        profile_id: &str,
        profile: &ServerProfile,
    ) -> Result<(), String> {
        if self.lock().contains(profile_id) {
            return Err(already_running(profile));
        }
        Ok(())
    }

    /// Mark the profile's update as running until the result is dropped, or
    /// refuse when one already runs.
    fn start(
        &self,
        profile_id: &str,
        profile: &ServerProfile,
    ) -> Result<RunningUpdate<'_>, String> {
        if !self.lock().insert(profile_id.to_string()) {
            return Err(already_running(profile));
        }
        Ok(RunningUpdate {
            runs: self,
            profile_id: profile_id.to_string(),
        })
    }

    fn lock(&self) -> MutexGuard<'_, HashSet<String>> {
        self.0.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

impl Drop for RunningUpdate<'_> {
    fn drop(&mut self) {
        self.runs.lock().remove(&self.profile_id);
    }
}

fn already_running(profile: &ServerProfile) -> String {
    format!(
        "An update of coperceive on {} is already running from this app, so nothing more was run. \
         Wait for it to end (up to 10 minutes), then open the dialog again.",
        profile.name
    )
}

/// The update the user confirmed: `shown` is the command the dialog showed.
///
/// Refused while another update of the same profile runs ([`RunningUpdates`]).
/// The profile's kept version status gives the command again; when it is not
/// byte for byte `shown`, nothing runs. The check runs again first (the
/// checkout may have changed since the dialog opened), then the command, with
/// each output line handed to `on_line`, under [`UPDATE_LIMITS`] and `cancel`.
/// Afterwards the version is probed again (refreshing the session's entry),
/// by a probe that begins after the update ended
/// ([`VersionCache::probe_since`]).
#[allow(clippy::too_many_arguments)]
pub fn run_update(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    profile_id: &str,
    app_version: &str,
    cache: &VersionCache,
    runs: &RunningUpdates,
    shown: &str,
    cancel: &AtomicBool,
    on_line: &mut dyn FnMut(&str),
) -> Result<UpdateDone, String> {
    let versions = (profile_id, app_version, cache, runs);
    run_update_with(
        runner,
        profile,
        versions,
        shown,
        UPDATE_LIMITS,
        cancel,
        on_line,
    )
}

fn run_update_with(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    (profile_id, app_version, cache, runs): (&str, &str, &VersionCache, &RunningUpdates),
    shown: &str,
    limits: StreamLimits,
    cancel: &AtomicBool,
    on_line: &mut dyn FnMut(&str),
) -> Result<UpdateDone, String> {
    let _running = runs.start(profile_id, profile)?;
    let status = cache
        .probe(runner, profile, profile_id, app_version, false)
        .known_status()?;
    let check = check_update(runner, profile, &status, cancel)?;
    if check.command != shown {
        return Err("The update command changed since the dialog opened (the cluster's copy was checked \
                    again meanwhile), so nothing was run. Open the dialog again to see the new command."
            .to_string());
    }
    if check.outcome != PrecheckOutcome::Ready {
        return Err(check.message);
    }
    let half = |what: String| {
        format!(
            "{what} The folder {} may be half-updated. To finish, run this on the cluster: {}",
            check.location, check.command
        )
    };
    let outcome = runner.run_streaming_pipes(&check.command, limits, cancel, &mut |_, line| {
        match line.char_indices().nth(OUTPUT_LINE_CHARS) {
            Some((cut, _)) => on_line(&format!("{}…", &line[..cut])),
            None => on_line(line),
        }
        true
    });
    match outcome {
        Ok(result) if result.success => {}
        Ok(result) => {
            let detail = last_line(&result.stderr)
                .map(|line| format!(": {line}"))
                .unwrap_or_default();
            return Err(half(format!(
                "The update command failed on the cluster{detail}."
            )));
        }
        Err(StreamError::Cancelled) => return Err(half("Stopped.".to_string())),
        Err(error) => return Err(half(error.to_string())),
    }
    // Not an answer from a probe that began before the update ended (a
    // card's or dataset view's status read while it ran): that one may still
    // see the old copy.
    let ended = Instant::now();
    let probe = cache.probe_since(runner, profile, profile_id, app_version, ended);
    Ok(finished(&probe, &check))
}

/// The sentence after a successful run, from the version probed again.
fn finished(probe: &ClusterProbe, check: &UpdateCheck) -> UpdateDone {
    match probe.known_status() {
        Ok(status) if status.verdict == VersionVerdict::Same => UpdateDone {
            message: format!(
                "coperceive on the cluster is now {}, the same as this app.",
                status.found.as_deref().unwrap_or(&check.app_version)
            ),
            status: Some(status),
        },
        Ok(status) => UpdateDone {
            message: format!(
                "The update finished, but the cluster's coperceive now reports {}, not {}. Read the output \
                 above, then check the copy in {} on the cluster.",
                status.found.as_deref().unwrap_or("no version"),
                check.app_version,
                check.location
            ),
            status: Some(status),
        },
        Err(unanswered) => UpdateDone {
            message: format!("The update finished, but {unanswered} Use Test connection to check it again."),
            status: None,
        },
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::cluster_datasets::version_status;
    use crate::cluster_version::ClusterInstall;
    use crate::ssh::{CommandResult, Pipe};
    use serde_json::Value;
    use std::sync::atomic::Ordering;
    use std::sync::Mutex;

    const VECTORS: &str = include_str!(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../tests/fixtures/cluster_update/vectors.json"
    ));
    const APP: &str = "0.2.0";
    const DIR: &str = "/home/u/my copy";
    const UPDATE: &str =
        "git -C '/home/u/my copy' fetch --tags origin && git -C '/home/u/my copy' checkout \
                          v0.2.0 && /home/u/venv/bin/python -m pip install -e '/home/u/my copy'";
    const READY: &str =
        "REPO=1\nHEAD=0123456789abcdef\nBRANCH=main\nAT_TAG=\nCHANGED=0\nORIGIN=1\nREMOTE_TAG=0\n";

    fn vectors() -> Value {
        serde_json::from_str(VECTORS).expect("vectors.json")
    }

    fn text(value: &Value) -> &str {
        value.as_str().expect("a string")
    }

    fn profile_with(command: &[&str]) -> ServerProfile {
        let mut profile: ServerProfile = serde_json::from_str(include_str!(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/tests/fixtures/hpc/cluster-b.json"
        )))
        .map(|entry: crate::server_profiles::ServerEntry| entry.profile)
        .expect("fixture");
        profile.environment.coperceive_command =
            command.iter().map(|part| part.to_string()).collect();
        profile
    }

    fn profile() -> ServerProfile {
        profile_with(&["/home/u/venv/bin/python", "-m", "coperceive"])
    }

    fn checkout_status(
        profile: &ServerProfile,
        location: &str,
        version: &str,
    ) -> ClusterVersionStatus {
        let install = ClusterInstall {
            kind: InstallKind::GitCheckout,
            location: Some(location.to_string()),
            git_commit: Some("0123456789abcdef".to_string()),
            git_ref: Some("main".to_string()),
        };
        version_status(profile, version, Some("0.1.0".to_string()), install)
    }

    fn command_of(case: &Value) -> Vec<&str> {
        case["coperceive_command"]
            .as_array()
            .expect("argv")
            .iter()
            .map(text)
            .collect()
    }

    #[test]
    fn the_update_and_the_check_are_the_shared_text() {
        let vectors = vectors();
        assert_eq!(PRECHECK_SCRIPT, text(&vectors["precheck_script"]));
        for case in vectors["commands"].as_array().expect("commands") {
            let name = text(&case["name"]);
            let profile = profile_with(&command_of(case));
            let status = checkout_status(&profile, text(&case["location"]), text(&case["version"]));
            let target =
                update_target(&profile, &status).unwrap_or_else(|error| panic!("{name}: {error}"));
            assert_eq!(target.command, text(&case["update"]), "{name}");
            assert_eq!(
                target.command, status.update,
                "{name}: the warning's own command"
            );
            assert_eq!(target.tag, text(&case["tag"]), "{name}");
            assert_eq!(
                precheck_command(&target.location, &target.tag),
                format!(
                    "{} sh {}",
                    text(&vectors["precheck_script"]),
                    text(&case["precheck_args"])
                ),
                "{name}"
            );
        }
    }

    #[test]
    fn a_refused_profile_or_folder_gets_the_shared_message() {
        for case in vectors()["refusals"].as_array().expect("refusals") {
            let profile = profile_with(&command_of(case));
            let status = checkout_status(&profile, text(&case["location"]), text(&case["version"]));
            assert_eq!(
                update_target(&profile, &status),
                Err(text(&case["message"]).to_string()),
                "{}",
                case["name"]
            );
        }
    }

    #[test]
    fn the_check_output_reads_to_the_shared_outcome() {
        let vectors = vectors();
        let checks = &vectors["prechecks"];
        for case in checks["cases"].as_array().expect("cases") {
            let read = read_precheck(
                text(&case["stdout"]),
                text(&checks["location"]),
                text(&checks["tag"]),
            );
            let outcome = serde_json::to_value(read.outcome).expect("outcome");
            assert_eq!(outcome, case["outcome"], "{}", case["name"]);
            assert_eq!(read.message, text(&case["message"]), "{}", case["name"]);
            assert_eq!(read.current, text(&case["current"]), "{}", case["name"]);
        }
    }

    #[test]
    fn only_an_older_git_checkout_is_offered() {
        let profile = profile();
        let mut same = checkout_status(&profile, DIR, APP);
        same.verdict = VersionVerdict::Same;
        assert!(update_target(&profile, &same)
            .unwrap_err()
            .contains("nothing to update"));
        for kind in [
            InstallKind::Editable,
            InstallKind::PipGit,
            InstallKind::Wheel,
            InstallKind::Container,
        ] {
            let mut other = checkout_status(&profile, DIR, APP);
            other.install.kind = kind;
            assert!(
                update_target(&profile, &other)
                    .unwrap_err()
                    .starts_with("Only a git checkout"),
                "{kind:?}"
            );
        }
        let mut nowhere = checkout_status(&profile, DIR, APP);
        nowhere.install.location = None;
        assert!(update_target(&profile, &nowhere).is_err());
    }

    /// A fake cluster: answers the version probe, the check and the update,
    /// and records every command it was sent. The update can block until it
    /// is cancelled.
    struct FakeCluster {
        calls: Mutex<Vec<String>>,
        precheck: String,
        update: Result<CommandResult, ()>,
        after: String,
        block: bool,
    }

    fn probe_answer(version: &str) -> String {
        format!(
            "{{\"schema\":\"coperceive-capabilities-1\",\"version\":\"{version}\",\"capabilities\":[],\
             \"install\":{{\"location\":\"{DIR}\",\"editable\":true,\"git\":{{\"commit\":\"0123456789abcdef\",\
             \"ref\":\"main\"}},\"direct_url\":null}}}}\n"
        )
    }

    impl FakeCluster {
        fn new(precheck: &str, after: &str) -> Self {
            Self {
                calls: Mutex::new(Vec::new()),
                precheck: precheck.to_string(),
                update: Ok(CommandResult {
                    success: true,
                    stdout: "Obtaining file:///home/u/my%20copy\n".to_string(),
                    stderr: "HEAD is now at 89abcde v0.2.0\n".to_string(),
                }),
                after: after.to_string(),
                block: false,
            }
        }

        fn calls(&self) -> Vec<String> {
            self.calls.lock().unwrap().clone()
        }

        fn updates(&self) -> usize {
            self.calls()
                .iter()
                .filter(|call| call.as_str() == UPDATE)
                .count()
        }
    }

    impl RemoteRunner for FakeCluster {
        fn run(
            &self,
            remote_cmd: &str,
            _timeout: Duration,
            _stdin: Option<&str>,
        ) -> Result<CommandResult, String> {
            let ran_update = self.updates() > 0;
            self.calls.lock().unwrap().push(remote_cmd.to_string());
            let stdout = if remote_cmd.contains("coperceive-check:capabilities") {
                probe_answer(if ran_update {
                    self.after.as_str()
                } else {
                    "0.1.0"
                })
            } else if remote_cmd.contains("coperceive-check:update") {
                self.precheck.clone()
            } else {
                panic!("the fake cluster runs nothing else: {remote_cmd}");
            };
            Ok(CommandResult {
                success: true,
                stdout,
                stderr: String::new(),
            })
        }

        fn run_streaming_pipes(
            &self,
            remote_cmd: &str,
            _limits: StreamLimits,
            cancel: &AtomicBool,
            on_line: &mut dyn FnMut(Pipe, &str) -> bool,
        ) -> Result<CommandResult, StreamError> {
            self.calls.lock().unwrap().push(remote_cmd.to_string());
            let _ = on_line(Pipe::Stderr, "From /srv/origin");
            if self.block {
                while !cancel.load(Ordering::SeqCst) {
                    std::thread::sleep(Duration::from_millis(5));
                }
                return Err(StreamError::Cancelled);
            }
            let result = self
                .update
                .clone()
                .map_err(|()| StreamError::Idle(Duration::from_millis(300)))?;
            for line in result.stdout.lines() {
                let _ = on_line(Pipe::Stdout, line);
            }
            Ok(result)
        }
    }

    fn run(
        cluster: &FakeCluster,
        cache: &VersionCache,
        shown: &str,
        cancel: &AtomicBool,
    ) -> (Result<UpdateDone, String>, Vec<String>) {
        run_beside(cluster, cache, &RunningUpdates::default(), shown, cancel)
    }

    /// [`run`], with the app's set of running updates.
    fn run_beside(
        cluster: &FakeCluster,
        cache: &VersionCache,
        runs: &RunningUpdates,
        shown: &str,
        cancel: &AtomicBool,
    ) -> (Result<UpdateDone, String>, Vec<String>) {
        let mut lines = Vec::new();
        let result = run_update(
            cluster,
            &profile(),
            "p1",
            APP,
            cache,
            runs,
            shown,
            cancel,
            &mut |line| lines.push(line.to_string()),
        );
        (result, lines)
    }

    #[test]
    fn a_clean_checkout_runs_the_shown_command_streams_it_and_probes_again() {
        let cluster = FakeCluster::new(READY, APP);
        let cache = VersionCache::default();
        let never = AtomicBool::new(false);
        let status = cache
            .probe(&cluster, &profile(), "p1", APP, false)
            .known_status()
            .expect("status");
        assert_eq!(status.update, UPDATE);
        let check = check_update(&cluster, &profile(), &status, &never).expect("check");
        assert_eq!(
            (check.outcome, check.current.as_str()),
            (PrecheckOutcome::Ready, "on branch main at 0123456")
        );
        assert_eq!(
            check.command, status.update,
            "the dialog shows the warning's own command"
        );
        let (done, lines) = run(&cluster, &cache, &check.command, &never);
        let done = done.expect("updated");
        assert_eq!(
            done.message,
            "coperceive on the cluster is now 0.2.0, the same as this app."
        );
        assert_eq!(done.status.expect("status").verdict, VersionVerdict::Same);
        assert_eq!(
            lines,
            ["From /srv/origin", "Obtaining file:///home/u/my%20copy"]
        );
        assert_eq!(cluster.updates(), 1, "{:?}", cluster.calls());
        let calls = cluster.calls();
        assert!(
            calls
                .last()
                .unwrap()
                .contains("coperceive-check:capabilities"),
            "probed again: {calls:?}"
        );
        assert!(cache.cached("p1").expect("kept").status.verdict == VersionVerdict::Same);
    }

    #[test]
    fn a_version_other_than_the_app_after_the_update_is_reported() {
        let cluster = FakeCluster::new(READY, "0.1.9");
        let cache = VersionCache::default();
        let (done, _) = run(&cluster, &cache, UPDATE, &AtomicBool::new(false));
        let done = done.expect("ran");
        assert!(done.message.starts_with(
            "The update finished, but the cluster's coperceive now reports 0.1.9, not 0.2.0."
        ));
        assert_eq!(done.status.expect("status").verdict, VersionVerdict::Older);
    }

    #[test]
    fn the_probe_after_the_update_never_takes_an_answer_begun_during_it() {
        use std::sync::mpsc::{channel, Receiver, Sender};
        const WAIT: Duration = Duration::from_secs(10);

        /// The fake cluster with a card's status probe that
        /// begins while the update runs and, having seen the old copy,
        /// answers 0.1.0 only once released.
        struct CardDuringUpdate {
            cluster: FakeCluster,
            updating: AtomicBool,
            update_started: Mutex<Sender<()>>,
            card_entered: Mutex<Sender<()>>,
            card_in: Mutex<Receiver<()>>,
            release: Mutex<Receiver<()>>,
        }
        impl RemoteRunner for CardDuringUpdate {
            fn run(
                &self,
                remote_cmd: &str,
                timeout: Duration,
                stdin: Option<&str>,
            ) -> Result<CommandResult, String> {
                if self.updating.load(Ordering::SeqCst)
                    && remote_cmd.contains("coperceive-check:capabilities")
                {
                    self.card_entered
                        .lock()
                        .unwrap()
                        .send(())
                        .expect("the update waits");
                    // Still held here only when the update's probe joined this one.
                    let _ = self.release.lock().unwrap().recv_timeout(WAIT);
                    return Ok(CommandResult {
                        success: true,
                        stdout: probe_answer("0.1.0"),
                        stderr: String::new(),
                    });
                }
                self.cluster.run(remote_cmd, timeout, stdin)
            }
            fn run_streaming_pipes(
                &self,
                remote_cmd: &str,
                limits: StreamLimits,
                cancel: &AtomicBool,
                on_line: &mut dyn FnMut(Pipe, &str) -> bool,
            ) -> Result<CommandResult, StreamError> {
                self.updating.store(true, Ordering::SeqCst);
                self.update_started
                    .lock()
                    .unwrap()
                    .send(())
                    .expect("the card waits");
                self.card_in
                    .lock()
                    .unwrap()
                    .recv_timeout(WAIT)
                    .expect("the card's probe began during the update");
                self.updating.store(false, Ordering::SeqCst);
                self.cluster
                    .run_streaming_pipes(remote_cmd, limits, cancel, on_line)
            }
        }

        let (update_started, on_update_started) = channel();
        let (card_entered, card_in) = channel();
        let (release, on_release) = channel();
        let runner = CardDuringUpdate {
            cluster: FakeCluster::new(READY, APP),
            updating: AtomicBool::new(false),
            update_started: Mutex::new(update_started),
            card_entered: Mutex::new(card_entered),
            card_in: Mutex::new(card_in),
            release: Mutex::new(on_release),
        };
        let cache = VersionCache::default();
        let never = AtomicBool::new(false);
        std::thread::scope(|scope| {
            let (runner, cache) = (&runner, &cache);
            let card = scope.spawn(move || {
                on_update_started
                    .recv_timeout(WAIT)
                    .expect("the update started");
                cache.probe(runner, &profile(), "p1", APP, true)
            });
            let mut lines = Vec::new();
            let done = run_update(
                runner,
                &profile(),
                "p1",
                APP,
                cache,
                &RunningUpdates::default(),
                UPDATE,
                &never,
                &mut |line| lines.push(line.to_string()),
            )
            .expect("updated");
            release.send(()).expect("release the card");
            assert_eq!(
                done.message,
                "coperceive on the cluster is now 0.2.0, the same as this app."
            );
            assert_eq!(done.status.expect("status").verdict, VersionVerdict::Same);
            // The card's older answer neither replaces the newer one nor is returned.
            let card = card.join().expect("card thread");
            assert_eq!(card.status.verdict, VersionVerdict::Same);
        });
        let kept = cache.cached("p1").expect("kept");
        assert_eq!(kept.status.verdict, VersionVerdict::Same);
        assert_eq!(runner.cluster.updates(), 1);
    }

    #[test]
    fn a_dirty_checkout_or_a_missing_tag_is_refused_and_nothing_runs() {
        for (stdout, start) in [
            (
                READY.replace("CHANGED=0", "CHANGED=2"),
                "The checkout /home/u/my copy has 2 changed or untracked files",
            ),
            (
                READY.replace("REMOTE_TAG=0", "REMOTE_TAG=2"),
                "Release v0.2.0 is not published",
            ),
            (
                READY.replace("BRANCH=main", "BRANCH="),
                "The checkout /home/u/my copy is at a commit with no branch",
            ),
            (
                "REPO=0\n".to_string(),
                "The folder /home/u/my copy is not a git checkout",
            ),
        ] {
            let cluster = FakeCluster::new(&stdout, APP);
            let (done, lines) = run(
                &cluster,
                &VersionCache::default(),
                UPDATE,
                &AtomicBool::new(false),
            );
            assert!(done.unwrap_err().starts_with(start), "{start}");
            assert!(lines.is_empty());
            assert_eq!(cluster.updates(), 0, "{:?}", cluster.calls());
        }
    }

    #[test]
    fn a_command_other_than_the_one_shown_never_runs() {
        let cluster = FakeCluster::new(READY, APP);
        let edited = format!("{UPDATE}; rm -rf ~");
        let (done, _) = run(
            &cluster,
            &VersionCache::default(),
            &edited,
            &AtomicBool::new(false),
        );
        assert!(done
            .unwrap_err()
            .contains("changed since the dialog opened"));
        assert_eq!(cluster.updates(), 0);
        assert!(!cluster.calls().iter().any(|call| call.contains("rm -rf")));
    }

    #[test]
    fn cancel_mid_run_stops_and_says_how_to_finish() {
        let mut cluster = FakeCluster::new(READY, APP);
        cluster.block = true;
        let cluster = std::sync::Arc::new(cluster);
        let cancel = std::sync::Arc::new(AtomicBool::new(false));
        let worker = {
            let (cluster, cancel) = (
                std::sync::Arc::clone(&cluster),
                std::sync::Arc::clone(&cancel),
            );
            std::thread::spawn(move || run(&cluster, &VersionCache::default(), UPDATE, &cancel))
        };
        while cluster.updates() == 0 {
            std::thread::sleep(Duration::from_millis(5));
        }
        cancel.store(true, Ordering::SeqCst);
        let (done, lines) = worker.join().expect("joined");
        let error = done.unwrap_err();
        assert_eq!(error, format!("Stopped. The folder {DIR} may be half-updated. To finish, run this on the cluster: {UPDATE}"));
        assert_eq!(lines, ["From /srv/origin"]);
        assert!(
            !cluster.calls().last().unwrap().contains("capabilities"),
            "no probe after a stop"
        );
    }

    #[test]
    fn a_second_update_of_the_same_server_is_refused_while_one_runs() {
        let mut cluster = FakeCluster::new(READY, APP);
        cluster.block = true;
        let cluster = std::sync::Arc::new(cluster);
        let runs = std::sync::Arc::new(RunningUpdates::default());
        let cancel = std::sync::Arc::new(AtomicBool::new(false));
        let worker = {
            let (cluster, runs, cancel) = (
                std::sync::Arc::clone(&cluster),
                std::sync::Arc::clone(&runs),
                std::sync::Arc::clone(&cancel),
            );
            std::thread::spawn(move || {
                run_beside(&cluster, &VersionCache::default(), &runs, UPDATE, &cancel)
            })
        };
        while cluster.updates() == 0 {
            std::thread::sleep(Duration::from_millis(5));
        }
        let refusal =
            "An update of coperceive on Cluster B (through a jump host) is already running \
                       from this app, so nothing more was run. Wait for it to end (up to 10 \
                       minutes), then open the dialog again.";
        let sent = cluster.calls().len();
        let (second, lines) = run_beside(
            &cluster,
            &VersionCache::default(),
            &runs,
            UPDATE,
            &AtomicBool::new(false),
        );
        assert_eq!(second.unwrap_err(), refusal);
        assert!(lines.is_empty());
        assert_eq!(cluster.calls().len(), sent, "the second one sent nothing");
        assert_eq!(
            runs.refuse_while_running("p1", &profile()),
            Err(refusal.to_string()),
            "the dialog's check refuses too"
        );
        assert_eq!(runs.refuse_while_running("p2", &profile()), Ok(()));
        cancel.store(true, Ordering::SeqCst);
        let (first, _) = worker.join().expect("joined");
        assert!(first.unwrap_err().starts_with("Stopped."));
        assert_eq!(cluster.updates(), 1, "{:?}", cluster.calls());
        assert_eq!(
            runs.refuse_while_running("p1", &profile()),
            Ok(()),
            "the first update no longer counts once it ended"
        );
    }

    #[test]
    fn a_limit_or_a_failed_command_says_the_folder_may_be_half_updated() {
        let mut silent = FakeCluster::new(READY, APP);
        silent.update = Err(());
        let (done, _) = run(
            &silent,
            &VersionCache::default(),
            UPDATE,
            &AtomicBool::new(false),
        );
        assert_eq!(
            done.unwrap_err(),
            format!("The cluster stopped answering for 0.3 s. The folder {DIR} may be half-updated. To finish, run this on the cluster: {UPDATE}")
        );
        let mut failing = FakeCluster::new(READY, APP);
        failing.update = Ok(CommandResult {
            success: false,
            stdout: String::new(),
            stderr: "ERROR: Could not install packages\nerror: permission denied\n".to_string(),
        });
        let (done, _) = run(
            &failing,
            &VersionCache::default(),
            UPDATE,
            &AtomicBool::new(false),
        );
        assert!(done.unwrap_err().starts_with(
            "The update command failed on the cluster: error: permission denied. The folder"
        ));
    }

    #[test]
    #[cfg(unix)]
    fn the_real_streaming_path_stops_a_silent_update_at_its_idle_limit() {
        /// Runs the update command as a local `sh` script that prints one line
        /// on stderr and then stays silent; everything else as the fake cluster.
        struct SilentShell(FakeCluster);
        impl RemoteRunner for SilentShell {
            fn run(
                &self,
                remote_cmd: &str,
                timeout: Duration,
                stdin: Option<&str>,
            ) -> Result<CommandResult, String> {
                self.0.run(remote_cmd, timeout, stdin)
            }
            fn run_streaming_pipes(
                &self,
                _remote_cmd: &str,
                limits: StreamLimits,
                cancel: &AtomicBool,
                on_line: &mut dyn FnMut(Pipe, &str) -> bool,
            ) -> Result<CommandResult, StreamError> {
                let script = "echo 'Fetching origin' >&2; sleep 30".to_string();
                crate::ssh::run_local_streaming_pipes(
                    "/bin/sh",
                    &["-c".to_string(), script],
                    limits,
                    cancel,
                    on_line,
                )
            }
        }
        let shell = SilentShell(FakeCluster::new(READY, APP));
        let cache = VersionCache::default();
        let limits = StreamLimits::new(
            Duration::from_secs(10),
            Duration::from_millis(300),
            Duration::from_secs(20),
        );
        let mut lines = Vec::new();
        let started = std::time::Instant::now();
        let error = run_update_with(
            &shell,
            &profile(),
            ("p1", APP, &cache, &RunningUpdates::default()),
            UPDATE,
            limits,
            &AtomicBool::new(false),
            &mut |line| lines.push(line.to_string()),
        )
        .unwrap_err();
        assert!(
            error.starts_with("The cluster stopped answering for 0.3 s. The folder"),
            "{error}"
        );
        assert_eq!(lines, ["Fetching origin"]);
        assert!(started.elapsed() < Duration::from_secs(10));
    }

    #[test]
    #[cfg(unix)]
    fn the_real_check_script_reads_a_real_checkout_and_changes_nothing() {
        use crate::cluster_update::PrecheckOutcome::*;
        use std::path::Path;
        use std::process::Command;

        /// Runs each command as `/bin/sh -c <command>` on this machine, as the
        /// cluster's login shell runs the command ssh hands it, under
        /// `/usr/bin/env` with the test's own git settings.
        struct LocalShell {
            env: Vec<String>,
            calls: Mutex<Vec<String>>,
        }
        impl RemoteRunner for LocalShell {
            fn run(
                &self,
                remote_cmd: &str,
                _timeout: Duration,
                _stdin: Option<&str>,
            ) -> Result<CommandResult, String> {
                panic!("only the check runs here, not {remote_cmd}")
            }
            fn run_streaming(
                &self,
                remote_cmd: &str,
                limits: StreamLimits,
                cancel: &AtomicBool,
                on_line: &mut dyn FnMut(&str) -> bool,
            ) -> Result<CommandResult, StreamError> {
                self.calls.lock().unwrap().push(remote_cmd.to_string());
                let mut args = self.env.clone();
                args.extend(["/bin/sh", "-c", remote_cmd].map(str::to_string));
                crate::ssh::run_local_streaming("/usr/bin/env", &args, limits, cancel, on_line)
            }
        }
        /// Removes the test's folder when the test ends, passed or failed.
        struct Cleanup(std::path::PathBuf);
        impl Drop for Cleanup {
            fn drop(&mut self) {
                let _ = std::fs::remove_dir_all(&self.0);
            }
        }

        // git is required, not optional: without it this test fails with this
        // message instead of passing without having checked anything (the
        // machines that run the tests have git).
        let found = Command::new("git").arg("--version").output();
        assert!(
            found.as_ref().is_ok_and(|out| out.status.success()),
            "this test makes a real checkout with git, but `git --version` did not run \
             or did not succeed ({found:?}). Install git, or put it on PATH, and run the \
             test again."
        );
        let name = format!("coperceive-update-check-{}", std::process::id());
        let root = std::env::temp_dir().join(name);
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).expect("temp dir");
        let _cleanup = Cleanup(root.clone());
        let write = |file: &Path, text: &str| std::fs::write(file, text).expect("write");
        let path = |p: &Path| p.to_str().expect("UTF-8 path").to_string();
        // git reads no configuration of the user's: HOME, XDG_CONFIG_HOME and
        // the global file are the test's own, the system file is skipped.
        let config = root.join("gitconfig");
        write(&config, "");
        let env: Vec<(&str, String)> = vec![
            ("HOME", path(&root)),
            ("XDG_CONFIG_HOME", path(&root)),
            ("GIT_CONFIG_GLOBAL", path(&config)),
            ("GIT_CONFIG_NOSYSTEM", "1".to_string()),
            ("GIT_AUTHOR_NAME", "Test".to_string()),
            ("GIT_AUTHOR_EMAIL", "test@example.invalid".to_string()),
            ("GIT_COMMITTER_NAME", "Test".to_string()),
            ("GIT_COMMITTER_EMAIL", "test@example.invalid".to_string()),
        ];
        // Under a git hook, variables such as GIT_DIR and GIT_INDEX_FILE would
        // point the git commands below at the repository being committed, so
        // none of this process's GIT_ variables is passed on.
        let inherited: Vec<String> = std::env::vars_os()
            .filter_map(|(key, _)| key.into_string().ok())
            .filter(|key| key.starts_with("GIT_"))
            .collect();
        let git = |dir: &str, words: &str, paths: &[&str]| {
            let mut command = Command::new("git");
            for key in &inherited {
                command.env_remove(key);
            }
            let out = command
                .arg("-C")
                .arg(dir)
                .args(words.split(' '))
                .args(paths)
                .envs(env.clone())
                .output()
                .expect("git runs");
            let error = String::from_utf8_lossy(&out.stderr);
            assert!(out.status.success(), "git {words}: {error}");
            String::from_utf8_lossy(&out.stdout).trim().to_string()
        };

        // An origin with the tags v9.9.8 and v9.9.9, and a checkout of it at
        // v9.9.8 in a folder whose name has a leading -, a space, quotes, $,
        // backticks and non-ASCII letters.
        let base = path(&root);
        git(&base, "init -q source", &[]);
        let source = path(&root.join("source"));
        let version_file = root.join("source").join("VERSION");
        for version in ["9.9.8", "9.9.9"] {
            write(&version_file, &format!("{version}\n"));
            git(&source, "add VERSION", &[]);
            git(&source, &format!("commit -q -m {version}"), &[]);
            git(&source, &format!("tag v{version}"), &[]);
        }
        git(&base, "clone -q --bare source origin.git", &[]);
        let parent = root.join("home ü");
        std::fs::create_dir(&parent).expect("parent folder");
        let checkout = parent.join("-x it's \"q\" $HOME `id` données");
        let (dir, outer) = (path(&checkout), path(&parent));
        git(&base, "clone -q origin.git", &[&dir]);
        git(&dir, "checkout -q v9.9.8", &[]);
        let head = git(&dir, "rev-parse HEAD", &[]);
        let at_tag = format!("at tag v9.9.8 ({})", &head[..7]);

        let mut pairs: Vec<String> = Vec::new();
        for key in &inherited {
            pairs.extend(["-u".to_string(), key.clone()]);
        }
        pairs.extend(env.iter().map(|(k, v)| format!("{k}={v}")));
        let shell = LocalShell {
            env: pairs,
            calls: Mutex::new(Vec::new()),
        };
        let profile = profile();
        // The app's own check of `location` for the release `version`: the
        // command sent is precheck_command's text, read by read_precheck, and
        // HEAD is where it was.
        let check = |location: &str, version: &str, want: (PrecheckOutcome, &str, &str)| {
            let before = git(&dir, "rev-parse HEAD", &[]);
            let status = checkout_status(&profile, location, version);
            let cancel = AtomicBool::new(false);
            let found = check_update(&shell, &profile, &status, &cancel);
            let found = found.expect("the check runs");
            let sent = shell.calls.lock().unwrap().pop();
            let command = precheck_command(location, &target_ref(version));
            assert_eq!(sent, Some(command));
            assert_eq!(found.outcome, want.0, "{location} {version}");
            assert_eq!(found.message, want.1, "{location} {version}");
            assert_eq!(found.current, want.2, "{location} {version}");
            let after = git(&dir, "rev-parse HEAD", &[]);
            assert_eq!(after, before, "the check moved HEAD");
        };
        let folder = shell_quote(&dir);

        check(&dir, "9.9.9", (Ready, "", &at_tag));
        let missing = format!(
            "Release v9.9.10 is not published in the origin repository of {dir} yet, so there is \
             nothing to update to. Try again once it is published."
        );
        check(&dir, "9.9.10", (TagMissing, &missing, &at_tag));

        let changes = format!(
            "The checkout {dir} has 1 changed or untracked file, so nothing was run. The update \
             never stashes, resets or removes anything: commit, move or remove the changes \
             yourself (git -C {folder} status lists them), then try again."
        );
        let notes = checkout.join("notes.txt");
        write(&notes, "mine\n");
        check(&dir, "9.9.9", (Changes, &changes, &at_tag));
        assert!(notes.exists(), "the check removed the file");
        std::fs::remove_file(&notes).expect("remove");
        write(&checkout.join("VERSION"), "edited\n");
        check(&dir, "9.9.9", (Changes, &changes, &at_tag));
        git(&dir, "checkout -q -- VERSION", &[]);

        git(&dir, "commit -q --allow-empty -m local", &[]);
        let local = git(&dir, "rev-parse HEAD", &[]);
        let untagged = format!(
            "The checkout {dir} is at a commit with no branch or tag, so the update would leave \
             that commit behind. Check out a branch or a release tag there, then try again."
        );
        let at_commit = format!("at commit {}", &local[..7]);
        check(&dir, "9.9.9", (UnknownCommit, &untagged, &at_commit));
        git(&dir, "checkout -q v9.9.8", &[]);

        let gone = path(&root.join("gone.git"));
        git(&dir, "remote set-url origin", &[&gone]);
        let unreachable = format!(
            "The cluster could not reach the origin repository of {dir} to look for v9.9.9, so \
             nothing was run. Check that git -C {folder} ls-remote origin works on the cluster, \
             then try again."
        );
        check(&dir, "9.9.9", (RemoteUnreachable, &unreachable, &at_tag));
        git(&dir, "remote remove origin", &[]);
        let no_origin = format!(
            "The checkout {dir} has no remote called origin, so the release cannot be fetched. \
             Add the project's repository as origin there, then try again."
        );
        check(&dir, "9.9.9", (NoOrigin, &no_origin, &at_tag));

        let not_checkout = format!(
            "The folder {outer} is not a git checkout, so it cannot be updated from here. Update \
             that copy by hand."
        );
        check(&outer, "9.9.9", (NotACheckout, &not_checkout, ""));
        assert_eq!(git(&dir, "rev-parse HEAD", &[]), head);
        assert_eq!(git(&dir, "status --porcelain", &[]), "");
    }

    #[test]
    fn the_limits_are_ten_minutes_with_a_three_minute_silence() {
        assert_eq!(UPDATE_LIMITS.total, Duration::from_secs(600));
        assert_eq!(UPDATE_LIMITS.idle, Duration::from_secs(180));
        assert_eq!(UPDATE_LIMITS.first_line, Duration::from_secs(120));
        assert_eq!(PRECHECK_LIMITS.total, Duration::from_secs(45));
    }
}

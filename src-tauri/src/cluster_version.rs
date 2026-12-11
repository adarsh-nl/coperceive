// SPDX-License-Identifier: Apache-2.0
//! Is the cluster's coperceive older than this app?
//!
//! A stale copy on the cluster fails in ways that look like data problems: a
//! checkout of release/v0.1.1 that reports `coperceive 0.0.0` indexed V2V4Real
//! with "no key starts with 'camera'" and nothing said the copy was old. This
//! module holds the pure parts of the check: [`compare_cluster_version`] orders
//! the two versions (PEP 440), [`ClusterVersionStatus`] carries the verdict, how
//! the copy is installed and the command that updates it, and
//! [`with_version_hint`] appends the warning to an error that came from the
//! cluster. The probe that reads these facts and the session cache live in
//! `cluster_datasets`. Nothing here blocks anything: a warning only explains.
//!
//! The app's side of the comparison is always the bundle version
//! (`updater::app_version(&app.package_info().version)`), passed in by the
//! caller; this module never reads Cargo's own version.

use std::cmp::Ordering;

use serde::{Deserialize, Serialize};

/// The fixed start of the paragraph appended to an error from the cluster's
/// copy. The web shows that paragraph visibly, and the funnel never appends it
/// twice.
pub const CLUSTER_VERSION_HINT_MARKER: &str = "This may come from the cluster's coperceive";

/// The hint of Test connection's "coperceive" row when the verdict warns.
pub const NOTHING_BLOCKED_HINT: &str =
    "Nothing is blocked; update it to avoid errors from the old copy.";

/// Where an update installs coperceive from, without the ref.
pub const COPERCEIVE_REPOSITORY: &str = "git+https://github.com/adarsh-nl/coperceive";

/// The cluster's coperceive compared with this app.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum VersionVerdict {
    Same,
    Newer,
    Older,
    /// A placeholder version (`0.0.0`, `0+unknown`, any all-zero release): a
    /// checkout that was never installed, or a build from before versions
    /// were read from the package (release/v0.1.1 hard-codes `0.0.0`).
    Unversioned,
    /// No version, or one that is not PEP 440.
    Unreadable,
}

impl VersionVerdict {
    /// True for the verdicts that get a warning: older, unversioned, unreadable.
    pub fn warns(self) -> bool {
        matches!(
            self,
            VersionVerdict::Older | VersionVerdict::Unversioned | VersionVerdict::Unreadable
        )
    }
}

/// How the cluster's copy is installed, which decides the update command.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum InstallKind {
    /// The package directory is a git checkout (`.git` is a directory, or a
    /// worktree's file).
    GitCheckout,
    /// `pip install -e` of a directory that is not a git checkout.
    Editable,
    /// `pip install git+…` (PEP 610 `vcs_info`).
    PipGit,
    /// A regular install (a wheel or sdist from an index or a file).
    Wheel,
    /// The profile runs a bare command, so the interpreter is not known.
    BareCommand,
    /// The profile's environment is a container image.
    Container,
    /// Nothing said how it is installed.
    Unknown,
}

/// The install facts the app shows and builds the update command from.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ClusterInstall {
    pub kind: InstallKind,
    /// The directory that holds the `coperceive` package (a checkout's root,
    /// or site-packages).
    pub location: Option<String>,
    pub git_commit: Option<String>,
    /// The branch, as `git rev-parse --abbrev-ref HEAD` prints it (`HEAD` when
    /// detached).
    pub git_ref: Option<String>,
}

impl ClusterInstall {
    pub fn unknown() -> Self {
        Self {
            kind: InstallKind::Unknown,
            location: None,
            git_commit: None,
            git_ref: None,
        }
    }

    /// "a git checkout of release/v0.1.1 at 0123abc in /home/u/coperceive-app",
    /// or None when nothing is known.
    fn describe(&self) -> Option<String> {
        let place = self
            .location
            .as_deref()
            .map(|dir| format!(" in {dir}"))
            .unwrap_or_default();
        match self.kind {
            InstallKind::GitCheckout => {
                let mut text = "a git checkout".to_string();
                if let Some(reference) = self
                    .git_ref
                    .as_deref()
                    .map(str::trim)
                    .filter(|reference| !reference.is_empty() && *reference != "HEAD")
                {
                    text.push_str(&format!(" of {reference}"));
                }
                if let Some(commit) = self
                    .git_commit
                    .as_deref()
                    .map(str::trim)
                    .filter(|commit| !commit.is_empty())
                {
                    text.push_str(&format!(" at {}", short_commit(commit)));
                }
                Some(text + &place)
            }
            InstallKind::Editable => Some(format!("an editable install{place}")),
            InstallKind::PipGit => Some(format!("installed with pip from git{place}")),
            InstallKind::Container => Some("inside the container image".to_string()),
            InstallKind::Wheel | InstallKind::BareCommand | InstallKind::Unknown => {
                self.location.as_deref().map(|dir| format!("in {dir}"))
            }
        }
    }
}

/// The first seven characters of a commit, as `git log --oneline` shows it.
fn short_commit(commit: &str) -> &str {
    commit.get(..7).unwrap_or(commit)
}

/// What `cluster_coperceive_status` returns and Test connection reports.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ClusterVersionStatus {
    pub verdict: VersionVerdict,
    /// The version the cluster's copy reported, as printed.
    pub found: Option<String>,
    pub app_version: String,
    pub install: ClusterInstall,
    /// The exact command that updates the cluster's copy to this app's release,
    /// runnable as it is (the web offers to copy it). Empty when there is no
    /// command to run: a container image is rebuilt (see `update_note`).
    pub update: String,
    /// What the user must know besides `update`, in words; None when nothing.
    /// For a bare command, where to run it ("in the environment that provides
    /// <cmd>"); for a container, the whole instruction as a sentence ("Rebuild
    /// the image … with coperceive X."), with `update` empty. Serialised as
    /// `updateNote`.
    #[serde(default)]
    pub update_note: Option<String>,
    /// The whole warning sentence, or None when nothing is wrong. It leaves
    /// out the update command, which the web shows from `update`; the hint
    /// appended to errors ([`ClusterVersionStatus::hint`]) carries it.
    pub message: Option<String>,
    /// Exactly the paragraph appended to an error from the cluster's copy
    /// ([`with_version_hint`]): it starts with [`CLUSTER_VERSION_HINT_MARKER`]
    /// and ends with the update command. None for Same and Newer. The web
    /// shows this text rather than wording its own.
    #[serde(default)]
    pub hint: Option<String>,
}

impl ClusterVersionStatus {
    /// Compare `found` with `app_version` and word the warning, if any.
    pub fn new(
        found: Option<String>,
        app_version: &str,
        install: ClusterInstall,
        update: String,
        update_note: Option<String>,
    ) -> Self {
        let update_note = update_note
            .map(|note| note.trim().to_string())
            .filter(|note| !note.is_empty());
        let found = found
            .map(|text| text.trim().to_string())
            .filter(|text| !text.is_empty());
        let verdict = compare_cluster_version(app_version, found.as_deref());
        let mut status = Self {
            verdict,
            found,
            app_version: app_version.trim().to_string(),
            install,
            update,
            update_note,
            message: None,
            hint: None,
        };
        let message = status.summary().map(|summary| {
            format!(
                "The cluster's coperceive {summary}. Errors from the cluster may come from the old \
                 copy."
            )
        });
        status.message = message;
        status.hint = status.hint();
        status
    }

    /// What is wrong, to follow "The cluster's coperceive" or "…, which"; None
    /// for Same and Newer.
    fn summary(&self) -> Option<String> {
        let place = self
            .install
            .describe()
            .map(|text| format!(" ({text})"))
            .unwrap_or_default();
        let app = &self.app_version;
        let found = self.found.as_deref().unwrap_or("");
        match self.verdict {
            VersionVerdict::Same | VersionVerdict::Newer => None,
            VersionVerdict::Older => Some(format!("is {found}{place}, older than this app ({app})")),
            VersionVerdict::Unversioned => Some(format!(
                "reports the placeholder version {found}{place}, so it may be older than this app \
                 ({app})"
            )),
            VersionVerdict::Unreadable => Some(format!(
                "did not report a version this app can read{place}, so it may be older than this \
                 app ({app})"
            )),
        }
    }

    /// The paragraph appended to an error from the cluster's copy: it starts
    /// with [`CLUSTER_VERSION_HINT_MARKER`]. None for Same and Newer. Worded
    /// from the verdict, the install, `update` and `update_note`
    /// ([`ClusterVersionStatus::update_instruction`]);
    /// [`ClusterVersionStatus::new`] stores it in the `hint` field.
    pub fn hint(&self) -> Option<String> {
        self.summary().map(|summary| {
            format!(
                "{CLUSTER_VERSION_HINT_MARKER}, which {summary}. {}",
                self.update_instruction()
            )
        })
    }

    /// How to update the copy, in one sentence that ends with the command when
    /// there is one:
    /// - "Update it with: <update>";
    /// - with a note on where to run it: "Update it <note> with: <update>";
    /// - without a command (a container), the note is the instruction:
    ///   "To update it: <note>".
    pub fn update_instruction(&self) -> String {
        let update = self.update.trim();
        match (update.is_empty(), self.update_note.as_deref()) {
            (false, None) => format!("Update it with: {update}"),
            (false, Some(note)) => format!("Update it {note} with: {update}"),
            (true, Some(note)) => format!("To update it: {note}"),
            (true, None) => "Update it to this app's release.".to_string(),
        }
    }
}

/// `error` with the version hint as its final paragraph when `status` warns.
/// Idempotent: an error that already carries the hint is returned unchanged,
/// and so is every error when the copy is the same as the app or newer.
pub fn with_version_hint(error: String, status: &ClusterVersionStatus) -> String {
    if error.contains(CLUSTER_VERSION_HINT_MARKER) {
        return error;
    }
    match status.hint() {
        Some(hint) => format!("{}\n\n{hint}", error.trim_end()),
        None => error,
    }
}

/// The git ref an update moves the cluster's copy to: the release tag
/// `v{app_version}`.
///
/// OPEN DECISION for the PM: the release tag (only v0.1.0 and v0.1.1 are
/// pushed so far, so each release must push its tag), a `release/vX.Y.Z`
/// branch, or `main`. Every update command is built through this one function.
pub fn target_ref(app_version: &str) -> String {
    format!("v{}", app_version.trim())
}

/// Order the cluster's coperceive version against this app's (PEP 440: epoch,
/// release, pre, post and dev; the local segment is ignored).
///
/// `0.0.0`, `0`, `0+unknown` and any other all-zero release are
/// [`VersionVerdict::Unversioned`]; None, an empty text or anything that is
/// not PEP 440 is [`VersionVerdict::Unreadable`]. The app's bundle version is
/// always PEP 440 (a semver pre-release such as `0.1.3-rc.1` reads as
/// `0.1.3rc1`); if it ever is not, the two cannot be ordered and the verdict is
/// Unreadable.
pub fn compare_cluster_version(app: &str, cluster: Option<&str>) -> VersionVerdict {
    let Some(cluster) = cluster.map(str::trim).filter(|text| !text.is_empty()) else {
        return VersionVerdict::Unreadable;
    };
    let Some(theirs) = Pep440::parse(cluster) else {
        return VersionVerdict::Unreadable;
    };
    if theirs.is_unversioned() {
        return VersionVerdict::Unversioned;
    }
    let Some(ours) = Pep440::parse(app) else {
        return VersionVerdict::Unreadable;
    };
    match theirs.key().cmp(&ours.key()) {
        Ordering::Less => VersionVerdict::Older,
        Ordering::Equal => VersionVerdict::Same,
        Ordering::Greater => VersionVerdict::Newer,
    }
}

/// One parsed PEP 440 version (the local segment is checked, then dropped).
#[derive(Debug, Clone, PartialEq, Eq)]
struct Pep440 {
    epoch: u64,
    release: Vec<u64>,
    /// (0 = a, 1 = b, 2 = rc, number).
    pre: Option<(u8, u64)>,
    post: Option<u64>,
    dev: Option<u64>,
}

/// Where a pre-release sorts: a dev release without a pre-release comes before
/// every pre-release; a final release after them.
#[derive(Debug, PartialEq, Eq, PartialOrd, Ord)]
enum PreKey {
    DevOnly,
    Pre(u8, u64),
    Final,
}

/// A dev release sorts before the same version without one.
#[derive(Debug, PartialEq, Eq, PartialOrd, Ord)]
enum DevKey {
    Dev(u64),
    Final,
}

impl Pep440 {
    fn parse(text: &str) -> Option<Self> {
        let lower = text.trim().to_ascii_lowercase();
        let text = lower.strip_prefix('v').unwrap_or(&lower);
        let (public, local) = match text.split_once('+') {
            Some((public, local)) => (public, Some(local)),
            None => (text, None),
        };
        if let Some(local) = local {
            let valid = local
                .split(|ch: char| matches!(ch, '.' | '_' | '-'))
                .all(|part| !part.is_empty() && part.bytes().all(|byte| byte.is_ascii_alphanumeric()));
            if !valid {
                return None;
            }
        }
        let (epoch, rest) = match public.split_once('!') {
            Some((epoch, rest)) => (whole_number(epoch)?, rest),
            None => (0, public),
        };
        let mut cursor = Cursor { bytes: rest.as_bytes(), at: 0 };
        let mut release = vec![cursor.digits()?];
        while let Some(part) = cursor.dotted_number() {
            release.push(part);
        }
        let pre = cursor.tagged(&[
            ("preview", 2),
            ("alpha", 0),
            ("beta", 1),
            ("pre", 2),
            ("rc", 2),
            ("a", 0),
            ("b", 1),
            ("c", 2),
        ]);
        let post = match cursor.implicit_post() {
            Some(number) => Some(number),
            None => cursor
                .tagged(&[("post", 0), ("rev", 0), ("r", 0)])
                .map(|(_, number)| number),
        };
        let dev = cursor.tagged(&[("dev", 0)]).map(|(_, number)| number);
        cursor.done().then_some(Pep440 {
            epoch,
            release,
            pre,
            post,
            dev,
        })
    }

    fn is_unversioned(&self) -> bool {
        self.release.iter().all(|part| *part == 0)
    }

    /// The PEP 440 sort key: epoch, release without trailing zeros, pre, post
    /// (none sorts first), dev.
    fn key(&self) -> (u64, Vec<u64>, PreKey, Option<u64>, DevKey) {
        let mut release = self.release.clone();
        while release.last() == Some(&0) {
            release.pop();
        }
        let pre = match (self.pre, self.post, self.dev) {
            (Some((kind, number)), _, _) => PreKey::Pre(kind, number),
            (None, None, Some(_)) => PreKey::DevOnly,
            (None, _, _) => PreKey::Final,
        };
        let dev = self.dev.map_or(DevKey::Final, DevKey::Dev);
        (self.epoch, release, pre, self.post, dev)
    }
}

fn whole_number(text: &str) -> Option<u64> {
    let mut cursor = Cursor { bytes: text.as_bytes(), at: 0 };
    let number = cursor.digits()?;
    cursor.done().then_some(number)
}

/// A position in an ASCII-lowercased version text.
struct Cursor<'a> {
    bytes: &'a [u8],
    at: usize,
}

impl Cursor<'_> {
    fn done(&self) -> bool {
        self.at == self.bytes.len()
    }

    /// One run of digits (saturating: an absurdly long number still orders).
    fn digits(&mut self) -> Option<u64> {
        let start = self.at;
        let mut value: u64 = 0;
        while let Some(byte) = self.bytes.get(self.at).copied().filter(u8::is_ascii_digit) {
            value = value.saturating_mul(10).saturating_add(u64::from(byte - b'0'));
            self.at += 1;
        }
        (self.at > start).then_some(value)
    }

    /// `.N` after a release part.
    fn dotted_number(&mut self) -> Option<u64> {
        if self.bytes.get(self.at) != Some(&b'.') {
            return None;
        }
        let start = self.at;
        self.at += 1;
        let number = self.digits();
        if number.is_none() {
            self.at = start;
        }
        number
    }

    fn separator(&mut self) {
        if matches!(self.bytes.get(self.at), Some(b'.' | b'_' | b'-')) {
            self.at += 1;
        }
    }

    /// An optional separator, one of `labels` (longest first), an optional
    /// separator and an optional number (0 when left out).
    fn tagged(&mut self, labels: &[(&str, u8)]) -> Option<(u8, u64)> {
        let start = self.at;
        self.separator();
        for (label, kind) in labels {
            if self.bytes[self.at..].starts_with(label.as_bytes()) {
                self.at += label.len();
                let before_number = self.at;
                self.separator();
                let number = match self.digits() {
                    Some(number) => number,
                    None => {
                        self.at = before_number;
                        0
                    }
                };
                return Some((*kind, number));
            }
        }
        self.at = start;
        None
    }

    /// The implicit post-release `-N` (`1.0-1` is `1.0.post1`).
    fn implicit_post(&mut self) -> Option<u64> {
        if self.bytes.get(self.at) != Some(&b'-') {
            return None;
        }
        let start = self.at;
        self.at += 1;
        let number = self.digits();
        if number.is_none() {
            self.at = start;
        }
        number
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const APP: &str = "0.1.3";

    fn verdict(cluster: &str) -> VersionVerdict {
        compare_cluster_version(APP, Some(cluster))
    }

    fn checkout() -> ClusterInstall {
        ClusterInstall {
            kind: InstallKind::GitCheckout,
            location: Some("/home/u/coperceive-app".to_string()),
            git_commit: Some("0123456789abcdef0123456789abcdef01234567".to_string()),
            git_ref: Some("release/v0.1.1".to_string()),
        }
    }

    const UPDATE: &str = "git -C /home/u/coperceive-app fetch --tags origin && git -C \
                          /home/u/coperceive-app checkout v0.1.3 && /home/u/venv/bin/python -m pip \
                          install -e /home/u/coperceive-app";

    fn status(found: Option<&str>) -> ClusterVersionStatus {
        ClusterVersionStatus::new(found.map(str::to_string), APP, checkout(), UPDATE.to_string(), None)
    }

    #[test]
    fn the_same_version_is_same_whatever_its_spelling() {
        assert_eq!(verdict("0.1.3"), VersionVerdict::Same);
        assert_eq!(verdict("v0.1.3"), VersionVerdict::Same);
        assert_eq!(verdict("0.1.3.0"), VersionVerdict::Same);
        assert_eq!(verdict(" 0.1.3\n"), VersionVerdict::Same);
        // The local segment is ignored.
        assert_eq!(verdict("0.1.3+local.7"), VersionVerdict::Same);
        // The app's semver pre-release reads as PEP 440.
        assert_eq!(compare_cluster_version("0.1.3-rc.1", Some("0.1.3rc1")), VersionVerdict::Same);
    }

    #[test]
    fn an_older_release_or_a_pre_release_of_this_one_is_older() {
        assert_eq!(verdict("0.1.1"), VersionVerdict::Older);
        assert_eq!(verdict("0.1.2"), VersionVerdict::Older);
        assert_eq!(verdict("0.1.3rc1"), VersionVerdict::Older);
        assert_eq!(verdict("0.1.3.dev0"), VersionVerdict::Older);
        assert_eq!(verdict("0.1.3a1.post2"), VersionVerdict::Older);
        assert_eq!(verdict("0.1.2.post9"), VersionVerdict::Older);
        // An epoch outranks the release.
        assert_eq!(compare_cluster_version("1!0.1", Some("0.9")), VersionVerdict::Older);
    }

    #[test]
    fn a_placeholder_version_is_unversioned() {
        for placeholder in ["0.0.0", "0", "0+unknown", "0.0", "0.0.0.dev0", "v0.0.0"] {
            assert_eq!(verdict(placeholder), VersionVerdict::Unversioned, "{placeholder}");
        }
    }

    #[test]
    fn no_version_or_not_pep440_is_unreadable() {
        assert_eq!(compare_cluster_version(APP, None), VersionVerdict::Unreadable);
        for garbage in ["", "   ", "unknown", "usage: coperceive [-h]", "只是警告", "0.1.3+", "0.1.3+a..b", "1.2.x"] {
            assert_eq!(verdict(garbage), VersionVerdict::Unreadable, "{garbage:?}");
        }
    }

    #[test]
    fn a_newer_release_or_a_post_release_is_newer() {
        assert_eq!(compare_cluster_version("0.1.2", Some("0.4.1")), VersionVerdict::Newer);
        assert_eq!(verdict("0.1.3.post1"), VersionVerdict::Newer);
        assert_eq!(verdict("0.1.4.dev0"), VersionVerdict::Newer);
        assert_eq!(verdict("0.10.0"), VersionVerdict::Newer);
        assert_eq!(verdict("1!0.0.1"), VersionVerdict::Newer);
    }

    #[test]
    fn pre_post_and_dev_releases_follow_pep440_order() {
        // Each version is older than the next one.
        let ordered = [
            "1.0.dev0",
            "1.0a1.dev0",
            "1.0a1",
            "1.0alpha2",
            "1.0b1",
            "1.0rc1",
            "1.0c2",
            "1.0",
            "1.0.post1.dev0",
            "1.0-1",
            "1.0.post2",
            "1.0.1.dev0",
            "1.0.1",
        ];
        for pair in ordered.windows(2) {
            assert_eq!(compare_cluster_version(pair[1], Some(pair[0])), VersionVerdict::Older, "{pair:?}");
            assert_eq!(compare_cluster_version(pair[0], Some(pair[1])), VersionVerdict::Newer, "{pair:?}");
        }
        // Alternate spellings and the local segment compare equal.
        assert_eq!(compare_cluster_version("1.0rc1", Some("1.0-RC.1")), VersionVerdict::Same);
        assert_eq!(compare_cluster_version("1.0.post0", Some("1.0.rev")), VersionVerdict::Same);
        assert_eq!(compare_cluster_version("1.0", Some("1.0+ubuntu.1")), VersionVerdict::Same);
    }

    #[test]
    fn only_older_unversioned_and_unreadable_warn() {
        let older = status(Some("0.1.1"));
        assert_eq!(older.verdict, VersionVerdict::Older);
        // The stored field is the same paragraph the method words.
        assert_eq!(older.hint, older.hint());
        assert_eq!(
            older.message.as_deref(),
            Some(
                "The cluster's coperceive is 0.1.1 (a git checkout of release/v0.1.1 at 0123456 in \
                 /home/u/coperceive-app), older than this app (0.1.3). Errors from the cluster may \
                 come from the old copy."
            )
        );
        // The command travels in `update` (the web shows it apart) and in the hint.
        assert_eq!(older.update, UPDATE);
        assert_eq!(
            older.hint().as_deref(),
            Some(
                "This may come from the cluster's coperceive, which is 0.1.1 (a git checkout of \
                 release/v0.1.1 at 0123456 in /home/u/coperceive-app), older than this app (0.1.3). \
                 Update it with: git -C /home/u/coperceive-app fetch --tags origin && git -C \
                 /home/u/coperceive-app checkout v0.1.3 && /home/u/venv/bin/python -m pip install \
                 -e /home/u/coperceive-app"
            )
        );
        let unversioned = status(Some("0.0.0"));
        assert_eq!(unversioned.verdict, VersionVerdict::Unversioned);
        let message = unversioned.message.clone().expect("a warning");
        assert_eq!(
            message,
            "The cluster's coperceive reports the placeholder version 0.0.0 (a git checkout of \
             release/v0.1.1 at 0123456 in /home/u/coperceive-app), so it may be older than this app \
             (0.1.3). Errors from the cluster may come from the old copy."
        );
        assert!(unversioned.hint().expect("a hint").ends_with(UPDATE));
        let unreadable = status(None);
        assert_eq!(unreadable.verdict, VersionVerdict::Unreadable);
        let message = unreadable.message.clone().expect("a warning");
        assert!(message.contains("did not report a version this app can read"), "{message}");
        assert!(!message.contains("Update it with"), "{message}");
        assert!(unreadable.hint().expect("a hint").ends_with(UPDATE));
        assert_eq!(unreadable.hint, unreadable.hint());
        for quiet in [status(Some("0.1.3")), status(Some("0.4.0"))] {
            assert!(!quiet.verdict.warns());
            assert_eq!(quiet.message, None);
            assert_eq!(quiet.hint(), None);
            assert_eq!(quiet.hint, None);
        }
    }

    #[test]
    fn the_hint_is_appended_once_and_only_when_the_copy_warns() {
        let older = status(Some("0.1.1"));
        let error = "raw root holds several splits; choose one".to_string();
        let annotated = with_version_hint(error.clone(), &older);
        assert!(
            annotated.starts_with(&format!("{error}\n\n{CLUSTER_VERSION_HINT_MARKER}, which is 0.1.1")),
            "{annotated}"
        );
        assert!(annotated.ends_with(UPDATE), "{annotated}");
        assert_eq!(with_version_hint(annotated.clone(), &older), annotated);
        assert_eq!(with_version_hint(annotated.clone(), &status(Some("0.0.0"))), annotated);
        assert_eq!(annotated.matches(CLUSTER_VERSION_HINT_MARKER).count(), 1);
        // Same and Newer leave the error exactly as it was.
        assert_eq!(with_version_hint(error.clone(), &status(Some("0.1.3"))), error);
        assert_eq!(with_version_hint(error.clone(), &status(Some("0.4.0"))), error);
    }

    #[test]
    fn the_update_note_stays_out_of_the_command_and_is_worded_in_the_hint() {
        // A bare command: the command alone is runnable; where to run it is a note.
        let pip = "pip install --upgrade git+https://github.com/adarsh-nl/coperceive@v0.1.3";
        let bare = ClusterInstall { kind: InstallKind::BareCommand, ..ClusterInstall::unknown() };
        let note = "in the environment that provides /apps/bin/coperceive";
        let status = ClusterVersionStatus::new(
            Some("0.1.1".to_string()),
            APP,
            bare,
            pip.to_string(),
            Some(format!(" {note} ")),
        );
        assert_eq!(status.update, pip);
        assert_eq!(status.update_note.as_deref(), Some(note));
        let hint = status.hint.clone().expect("a hint");
        assert!(
            hint.ends_with(&format!(". Update it in the environment that provides /apps/bin/coperceive with: {pip}")),
            "{hint}"
        );
        let value = serde_json::to_value(&status).expect("serialise");
        assert_eq!(value["update"], pip);
        assert_eq!(value["updateNote"], note);
        let read: ClusterVersionStatus = serde_json::from_value(value).expect("deserialise");
        assert_eq!(read, status);

        // A container: nothing to run, the instruction is the note.
        let container = ClusterInstall { kind: InstallKind::Container, ..ClusterInstall::unknown() };
        let rebuild = "Rebuild the image /images/coperceive.sif with coperceive 0.1.3.";
        let status = ClusterVersionStatus::new(
            Some("0.1.1".to_string()),
            APP,
            container,
            String::new(),
            Some(rebuild.to_string()),
        );
        assert_eq!(status.update, "");
        let hint = status.hint.clone().expect("a hint");
        assert!(hint.ends_with(&format!(". To update it: {rebuild}")), "{hint}");
        assert!(!hint.contains("Update it with"), "{hint}");
        assert_eq!(serde_json::to_value(&status).expect("serialise")["updateNote"], rebuild);

        // No note: the sentence is the one the hint always had; an empty note is none.
        let plain = ClusterVersionStatus::new(None, APP, checkout(), UPDATE.to_string(), Some("  ".to_string()));
        assert_eq!(plain.update_note, None);
        assert_eq!(plain.update_instruction(), format!("Update it with: {UPDATE}"));
    }

    #[test]
    fn install_descriptions_name_what_is_known() {
        let mut install = checkout();
        install.git_ref = Some("HEAD".to_string());
        assert_eq!(
            install.describe().as_deref(),
            Some("a git checkout at 0123456 in /home/u/coperceive-app")
        );
        install.git_commit = None;
        install.git_ref = None;
        install.location = None;
        assert_eq!(install.describe().as_deref(), Some("a git checkout"));
        assert_eq!(ClusterInstall::unknown().describe(), None);
        let wheel = ClusterInstall {
            kind: InstallKind::Wheel,
            location: Some("/env/lib/python3.12/site-packages".to_string()),
            git_commit: None,
            git_ref: None,
        };
        assert_eq!(wheel.describe().as_deref(), Some("in /env/lib/python3.12/site-packages"));
        assert_eq!(target_ref(" 0.1.3 "), "v0.1.3");
    }

    #[test]
    fn the_status_serialises_with_the_names_the_web_reads() {
        let value = serde_json::to_value(status(Some("0.0.0"))).expect("serialise");
        assert_eq!(value["verdict"], "unversioned");
        assert_eq!(value["found"], "0.0.0");
        assert_eq!(value["appVersion"], "0.1.3");
        assert_eq!(value["install"]["kind"], "git_checkout");
        assert_eq!(value["install"]["location"], "/home/u/coperceive-app");
        assert_eq!(value["install"]["gitCommit"], "0123456789abcdef0123456789abcdef01234567");
        assert_eq!(value["install"]["gitRef"], "release/v0.1.1");
        assert_eq!(value["update"], UPDATE);
        assert!(value["updateNote"].is_null());
        assert!(value["message"].is_string());
        // `hint` is exactly the paragraph appended to errors.
        let hint = value["hint"].as_str().expect("a hint");
        assert!(hint.starts_with(&format!("{CLUSTER_VERSION_HINT_MARKER}, which reports")), "{hint}");
        assert!(hint.ends_with(UPDATE), "{hint}");
        let error = "boom".to_string();
        assert_eq!(with_version_hint(error.clone(), &status(Some("0.0.0"))), format!("{error}\n\n{hint}"));
        let same = serde_json::to_value(status(Some("0.1.3"))).expect("serialise");
        assert_eq!(same["verdict"], "same");
        assert!(same["message"].is_null());
        assert!(same["hint"].is_null());
        let newer = serde_json::to_value(status(Some("0.4.0"))).expect("serialise");
        assert!(newer["hint"].is_null());
        // A payload without `hint` (an older app's) still reads.
        let mut old = value.clone();
        old.as_object_mut().expect("an object").remove("hint");
        old.as_object_mut().expect("an object").remove("updateNote");
        let read: ClusterVersionStatus = serde_json::from_value(old).expect("deserialise");
        assert_eq!(read.hint, None);
        assert_eq!(read.update_note, None);
        let names: Vec<serde_json::Value> = [
            InstallKind::GitCheckout,
            InstallKind::Editable,
            InstallKind::PipGit,
            InstallKind::Wheel,
            InstallKind::BareCommand,
            InstallKind::Container,
            InstallKind::Unknown,
        ]
        .iter()
        .map(|kind| serde_json::to_value(kind).expect("serialise"))
        .collect();
        assert_eq!(
            names,
            ["git_checkout", "editable", "pip_git", "wheel", "bare_command", "container", "unknown"]
        );
        let verdicts: Vec<serde_json::Value> = [
            VersionVerdict::Same,
            VersionVerdict::Newer,
            VersionVerdict::Older,
            VersionVerdict::Unversioned,
            VersionVerdict::Unreadable,
        ]
        .iter()
        .map(|verdict| serde_json::to_value(verdict).expect("serialise"))
        .collect();
        assert_eq!(verdicts, ["same", "newer", "older", "unversioned", "unreadable"]);
    }

    /// `source` without its comments: `//` to the end of the line (so `///` and `//!`
    /// too) and `/* ... */`, which nests. String, raw-string and character literals are
    /// copied whole, so a `//` inside a literal is not taken for a comment and a token
    /// inside a literal, as in `env!("...")`, is still found. Panics on an unterminated
    /// literal or comment, so a file this cannot follow fails the test, not passes unread.
    fn without_comments(source: &str) -> String {
        let s: Vec<char> = source.chars().collect();
        let at = |i: usize| s.get(i).copied();
        let mut out = String::with_capacity(source.len());
        let mut i = 0;
        while i < s.len() {
            let start = i;
            match s[i] {
                '/' if at(i + 1) == Some('/') => {
                    while i < s.len() && s[i] != '\n' {
                        i += 1;
                    }
                    continue; // dropped; the newline is copied on the next turn
                }
                '/' if at(i + 1) == Some('*') => {
                    let mut depth = 1;
                    i += 2;
                    while depth > 0 {
                        match (at(i), at(i + 1)) {
                            (Some('/'), Some('*')) => {
                                depth += 1;
                                i += 2;
                            }
                            (Some('*'), Some('/')) => {
                                depth -= 1;
                                i += 2;
                            }
                            (Some(_), _) => i += 1,
                            (None, _) => panic!("unterminated block comment"),
                        }
                    }
                    continue; // dropped
                }
                '"' => {
                    i += 1;
                    loop {
                        match at(i) {
                            Some('\\') => i += 2,
                            Some('"') => {
                                i += 1;
                                break;
                            }
                            Some(_) => i += 1,
                            None => panic!("unterminated string literal"),
                        }
                    }
                }
                'r' => {
                    // A raw string is `r`, any number of `#`, then `"`; it ends at `"`
                    // followed by as many `#`. Anything else is an identifier's `r`.
                    let mut j = i + 1;
                    while at(j) == Some('#') {
                        j += 1;
                    }
                    let hashes = j - (i + 1);
                    if at(j) == Some('"') {
                        j += 1;
                        loop {
                            match at(j) {
                                Some('"') if (1..=hashes).all(|k| at(j + k) == Some('#')) => break,
                                Some(_) => j += 1,
                                None => panic!("unterminated raw string literal"),
                            }
                        }
                        i = j + 1 + hashes;
                    } else {
                        i += 1;
                    }
                }
                '\'' => {
                    if at(i + 1) == Some('\\') {
                        i += 3; // past the escaped character, as in '\'' or '\u{..}'
                        while at(i).expect("unterminated character literal") != '\'' {
                            i += 1;
                        }
                        i += 1;
                    } else if at(i + 2) == Some('\'') {
                        i += 3; // 'x'
                    } else {
                        i += 1; // a lifetime or a loop label
                    }
                }
                _ => i += 1,
            }
            out.extend(&s[start..i]);
        }
        out
    }

    #[test]
    fn the_app_side_is_the_bundle_version_never_cargo() {
        // Cargo.toml keeps its committed version, so the comparison must use
        // updater::app_version(package_info().version) (see updater.rs).
        let forbidden = concat!("CARGO_", "PKG_VERSION");
        // The rule is about code. A comment that names the token is prose, not a read.
        for (name, source) in [
            ("detect.rs", include_str!("detect.rs")),
            ("cluster_datasets.rs", include_str!("cluster_datasets.rs")),
            ("main.rs", include_str!("main.rs")),
        ] {
            assert!(!without_comments(source).contains(forbidden), "{name} reads Cargo's version");
        }
        // The rule itself: a read in code is caught, the same token in a comment is not.
        let read = format!("let v = env!(\"{forbidden}\");\n");
        assert!(without_comments(&read).contains(forbidden), "a read in code must be caught");
        let doc = format!("/// The bundle version (never {forbidden})\nfn about() {{}}\n");
        assert_eq!(without_comments(&doc), "\nfn about() {}\n", "a doc comment is not a read");
        // Comment markers inside literals do not hide a read later on the same line.
        let after_literals = format!(
            "let u = \"a//b\"; let q = '\"'; let e = '\\''; let w = r#\"a \" /* b\"#; let v: &'static str = env!(\"{forbidden}\");\n"
        );
        assert_eq!(without_comments(&after_literals), after_literals, "literals are kept whole");
        // The other comment forms are prose too.
        let prose = format!(
            "//! {forbidden}\nlet a = 1; // {forbidden}\n/* {forbidden} /* nested */ {forbidden} */ let b = 2;\n"
        );
        assert_eq!(without_comments(&prose), "\nlet a = 1; \n let b = 2;\n");
        let main = include_str!("main.rs");
        for anchor in ["async fn test_server_connection(", "fn cluster_versions("] {
            let start = main.find(anchor).unwrap_or_else(|| panic!("{anchor} not found"));
            let body: String = main[start..].chars().take(900).collect();
            assert!(
                body.contains("updater::app_version(&app.package_info().version)"),
                "{anchor} must compare with the bundle version"
            );
        }
    }
}

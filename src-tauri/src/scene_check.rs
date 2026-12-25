// SPDX-License-Identifier: Apache-2.0
//! The dataset check of one local scene: run it, report progress, stop it, keep its result.
//!
//! [`check`] runs `coperceive validate <scene> --progress-json` with the bundled Python
//! (through `platform::python_command`) under the streaming runner. Its progress lines
//! go to the caller; a set cancel flag kills the child. A run that ends well leaves a
//! folder of its own under the app's data folder, `scene-checks/<SHA-1 of the scene
//! path>/`, never inside the scene folder and not in `state.json`:
//!
//! - `report.json` and `report.md`: the CLI's two report files, byte for byte;
//! - `check.json`: a [`StoredCheck`], which holds the findings document of the CLI's
//!   `result` line unchanged, the manifest's modification time and the valid flag.
//!
//! The same call writes the scene's record into the validation cache of `state.json`
//! (the valid flag, and the frame count and pose time range the Library shows, read from
//! `report.json`), through the caller's [`SaveState`]: in the app, the coalesced state
//! writer ([`save_app_state`]). So the Library's flag and the kept report come from one
//! run. [`read`] returns a kept check only while the manifest is unchanged and the cache
//! holds the same answer. A run that was stopped or failed keeps nothing, and leaves an
//! earlier kept check as it was. [`save_report`] copies a kept check's two report files
//! into a folder the user picked ("Save report"), and [`forget`] removes the kept check
//! of a scene the Library removed.

use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Mutex, PoisonError};
use std::time::Duration;

use serde::{Deserialize, Serialize};
use serde_json::Value;
use sha1::{Digest, Sha1};

use crate::library::manifest_mtime_ms;
use crate::slurm_adapter::progress_event;
use crate::ssh::{run_command_streaming, seconds_text, StreamError, StreamLimits};
use crate::state::{self, AppPersistentState, ValidationRecord};

pub const STORED_SCHEMA: &str = "coperceive-scene-check-1";

/// The folder of kept checks, inside the app's data folder.
pub const STORE_DIR: &str = "scene-checks";

/// Start-up, silence and whole-run limits of one check. The CLI prints a line at least
/// every five seconds while it works, so only a frozen process reaches the first two.
pub const CHECK_LIMITS: StreamLimits = StreamLimits::new(
    Duration::from_secs(120),
    Duration::from_secs(120),
    Duration::from_secs(30 * 60),
);

/// The error of a check the user stopped.
pub const STOPPED: &str = "The check was stopped. Nothing was saved.";

const UNREADABLE: &str = "The check finished but its result could not be read, so nothing was \
    saved. Check the scene again; if this repeats, update or reinstall the app.";

const CHANGED: &str = "The scene changed on disk while it was being checked, so the result was \
    not kept. Check the scene again.";

/// One kept check: what `check_scene` returns and `check.json` holds.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct StoredCheck {
    pub schema: String,
    pub scene_path: String,
    /// `manifest.json` modification time (ms since the epoch) of the scene that was checked.
    pub manifest_mtime_ms: u64,
    /// The Library's flag: one scene read, none failed, no hard failure.
    pub valid: bool,
    /// The CLI's findings document (`coperceive-validate-findings-1`), unchanged.
    pub document: Value,
}

/// A finished check: the kept result and what the child printed.
#[derive(Debug, Clone)]
pub struct Checked {
    pub stored: StoredCheck,
    pub stdout: String,
    pub stderr: String,
}

/// How [`check`] saves the scene's cache record: apply one change to the app's state and
/// return when it is written (or could not be).
pub type SaveState<'a> = &'a dyn Fn(&mut dyn FnMut(&mut AppPersistentState)) -> Result<(), String>;

/// The app's [`SaveState`]: its one coalesced state writer, which every other save of
/// `state.json` also goes through, so no save overwrites the record with an older copy of
/// the state. It waits (at most `state::CHECKED_SAVE_TIMEOUT`) for the write, so it is
/// called off the UI thread only, as the Library's background validation and
/// `check_scene` call [`check`].
pub fn save_app_state(change: &mut dyn FnMut(&mut AppPersistentState)) -> Result<(), String> {
    state::mutate_state_checked(|persistent| {
        change(persistent);
        Ok(())
    })
}

/// Where kept checks live: `scene-checks` beside `state.json`.
pub fn default_store() -> PathBuf {
    crate::platform::get_state_file_path().with_file_name(STORE_DIR)
}

/// The folder name of a scene's kept check: the SHA-1 of its path, in hex.
pub fn store_key(scene_path: &str) -> String {
    Sha1::digest(scene_path.as_bytes())
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect()
}

/// The kept check of `scene_path`, or `None` when there is none for the scene as it is
/// now: the manifest changed since, or the validation cache (`state.json`) does not hold
/// the same answer for the same manifest, so the two can never be shown disagreeing.
pub fn read(
    store: &Path,
    scene_path: &str,
    cache: &HashMap<String, ValidationRecord>,
) -> Option<StoredCheck> {
    let text = fs::read_to_string(store.join(store_key(scene_path)).join("check.json")).ok()?;
    let stored: StoredCheck = serde_json::from_str(&text).ok()?;
    let mtime = manifest_mtime_ms(Path::new(scene_path))?;
    let record = cache.get(scene_path)?;
    let current = stored.schema == STORED_SCHEMA
        && stored.scene_path == scene_path
        && stored.manifest_mtime_ms == mtime
        && record.manifest_mtime_ms == mtime
        && record.valid == stored.valid;
    current.then_some(stored)
}

/// The names "Save report" gives the two files: the CLI's own defaults, the names
/// `coperceive validate` writes without `--json` and `--markdown`.
pub const SAVED_JSON: &str = "coperceive-validate.json";
pub const SAVED_MARKDOWN: &str = "coperceive-validate.md";

const NOT_KEPT: &str = "This scene has no kept check result: it was not checked yet, or it \
    changed on disk since. Check the scene, then save the report.";

/// Where "Save report" wrote the kept report of a scene.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct SavedReport {
    pub folder: String,
    pub json: String,
    pub markdown: String,
}

/// "Save report": copies the two report files of the scene's kept check, byte for byte,
/// into `folder` (one the user picked) as [`SAVED_JSON`] and [`SAVED_MARKDOWN`].
///
/// The folder must be a full path to a folder that exists, outside the scene folder and
/// outside the store, as written and with links resolved. Neither file may exist there
/// yet: nothing is overwritten, and a link in a file's place is refused as well. Both
/// files are written or neither is. Only a kept check that [`read`] returns (the scene is
/// unchanged since it was checked) is saved.
pub fn save_report(
    store: &Path,
    scene_path: &str,
    cache: &HashMap<String, ValidationRecord>,
    folder: &Path,
) -> Result<SavedReport, String> {
    let shown = folder.display();
    if !folder.is_absolute() {
        return Err(format!(
            "{shown} is not a full path, so nothing was saved. Choose the folder again."
        ));
    }
    if !fs::metadata(folder).is_ok_and(|meta| meta.is_dir()) {
        return Err(format!(
            "{shown} is not a folder that exists, so nothing was saved. Choose another folder."
        ));
    }
    if is_within(folder, Path::new(scene_path)) {
        return Err(format!(
            "{shown} is this scene's folder or inside it, so nothing was saved: the app does \
             not write into the scene it checked. Choose a folder outside the scene."
        ));
    }
    if is_within(folder, store) {
        return Err(format!(
            "{shown} is where the app keeps its check results, so nothing was saved. Choose \
             another folder."
        ));
    }
    // Read under the lock, so a check of the scene that ends now cannot swap the folder
    // between the two reads: both files come from one run.
    let (json, markdown) = {
        let _keeping = KEEP.lock().unwrap_or_else(PoisonError::into_inner);
        read(store, scene_path, cache).ok_or_else(|| NOT_KEPT.to_string())?;
        let entry = store.join(store_key(scene_path));
        let kept = |name: &str| {
            fs::read(entry.join(name)).map_err(|error| {
                format!(
                    "The kept report could not be read: {error}. Check the scene again, then \
                     save the report."
                )
            })
        };
        (kept("report.json")?, kept("report.md")?)
    };
    let json_path = folder.join(SAVED_JSON);
    let markdown_path = folder.join(SAVED_MARKDOWN);
    for (path, name) in [(&json_path, SAVED_JSON), (&markdown_path, SAVED_MARKDOWN)] {
        if fs::symlink_metadata(path).is_ok() {
            return Err(already_there(folder, name));
        }
    }
    write_new(&json_path, SAVED_JSON, &json)?;
    if let Err(error) = write_new(&markdown_path, SAVED_MARKDOWN, &markdown) {
        let _ = fs::remove_file(&json_path);
        return Err(error);
    }
    let text = |path: &Path| path.to_string_lossy().into_owned();
    Ok(SavedReport {
        folder: text(folder),
        json: text(&json_path),
        markdown: text(&markdown_path),
    })
}

fn already_there(folder: &Path, name: &str) -> String {
    format!(
        "{} already holds {name}, so nothing was saved. Choose another folder, or move that \
         file away and save again.",
        folder.display()
    )
}

/// Writes a file that must not exist yet, so a file or link that appeared since the check
/// is never written through. A partly written file is removed.
fn write_new(path: &Path, name: &str, bytes: &[u8]) -> Result<(), String> {
    use std::io::Write;
    let parent = path.parent().unwrap_or(path);
    let failed = |error: std::io::Error| {
        format!(
            "{name} could not be written in {}: {error}, so the report was not saved. Make \
             sure the folder is writable and the disk is not full, then save again.",
            parent.display()
        )
    };
    let mut file = match fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(path)
    {
        Ok(file) => file,
        Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => {
            return Err(already_there(parent, name));
        }
        Err(error) => return Err(failed(error)),
    };
    let written = file.write_all(bytes).and_then(|()| file.sync_all());
    drop(file);
    written.map_err(|error| {
        let _ = fs::remove_file(path);
        failed(error)
    })
}

/// Removes the kept check of a scene the Library removed. A scene without one is not an
/// error. Held under the same lock as a check that ends, so a half-removed folder is never
/// read; a check of the removed scene that ends later keeps nothing (its manifest is gone).
pub fn forget(store: &Path, scene_path: &str) -> Result<(), String> {
    let _keeping = KEEP.lock().unwrap_or_else(PoisonError::into_inner);
    match fs::remove_dir_all(store.join(store_key(scene_path))) {
        Ok(()) => Ok(()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(format!(
            "The kept check of {scene_path} could not be removed from the app's data folder: \
             {error}."
        )),
    }
}

/// Numbers the working folders of this process's runs.
static RUN_COUNTER: AtomicU64 = AtomicU64::new(0);

/// Held while a finished run's report folder and its record in `state.json` are written, so
/// two checks of one scene that end together each leave a matching pair.
static KEEP: Mutex<()> = Mutex::new(());

/// A run's working folder in the store, removed when the run ends without being kept;
/// also the place an earlier kept check waits in while the new one moves in.
struct WorkDir(PathBuf);

impl Drop for WorkDir {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

/// Check the scene at `scene_path` and keep the result (see the module text).
///
/// `on_event` receives every progress event except `written` (its two paths are inside
/// this run's working folder, which is gone when the call returns) and the last, `result`.
/// `cancel` stops the run within the runner's poll interval; the error is then [`STOPPED`].
pub fn check(
    python: &Path,
    scene_path: &str,
    store: &Path,
    save_state: SaveState<'_>,
    limits: StreamLimits,
    cancel: &AtomicBool,
    on_event: &mut dyn FnMut(&Value),
) -> Result<Checked, String> {
    let scene_dir = Path::new(scene_path);
    if !scene_dir.is_absolute() {
        return Err(format!(
            "A scene is checked by its full path, and {scene_path:?} is not one. Choose the \
             scene from the Library."
        ));
    }
    let mtime = manifest_mtime_ms(scene_dir).ok_or_else(|| {
        format!(
            "{scene_path} has no readable manifest.json, so it cannot be checked. Choose a \
             scene folder from the Library."
        )
    })?;
    if is_within(store, scene_dir) {
        return Err(format!(
            "The app keeps check results in {}, which is inside this scene folder, and it \
             never writes into a scene. Move the scene to another folder, then check it again.",
            store.display()
        ));
    }
    let run = format!(
        "{}-{}",
        std::process::id(),
        RUN_COUNTER.fetch_add(1, Ordering::SeqCst)
    );
    let work = WorkDir(store.join(format!(".run-{run}")));
    // When this is the first thing the app writes, the data folder itself is made
    // private too, as the state writer makes it.
    if let Some(data) = store.parent().filter(|data| !data.exists()) {
        create_private_dir(data)?;
    }
    create_private_dir(store)?;
    create_private_dir(&work.0)?;
    let json_path = work.0.join("report.json");
    let markdown_path = work.0.join("report.md");
    let mut command = crate::platform::python_command(python);
    command
        .args([
            "-m",
            "coperceive.cli",
            "validate",
            scene_path,
            "--progress-json",
            "--json",
        ])
        .arg(&json_path)
        .arg("--markdown")
        .arg(&markdown_path);

    let mut document: Option<Value> = None;
    let outcome = run_command_streaming(command, limits, cancel, &mut |line| {
        let Some(event) = progress_event(line) else {
            return false;
        };
        match event.get("event").and_then(Value::as_str) {
            Some("result") => document = event.get("document").cloned(),
            Some("written") => {}
            _ => on_event(&event),
        }
        true
    });
    let output = outcome.map_err(|error| stream_error_text(&error))?;
    if !output.success {
        return Err(format!(
            "The check did not finish: {}. Make sure the scene folder is complete, then check \
             it again.",
            last_line(&output.stderr)
        ));
    }
    let document = document.ok_or_else(|| UNREADABLE.to_string())?;
    if !markdown_path.is_file() {
        return Err(UNREADABLE.to_string());
    }
    let report = fs::read_to_string(&json_path).map_err(|_| UNREADABLE.to_string())?;
    // The CLI writes a non-finite number (two samples with one time give an infinite
    // speed) in a way this reader refuses. Only the Library's frame count and time
    // range come from the report, so such a check is kept without them.
    let parsed: Value = serde_json::from_str(&report).unwrap_or_default();
    let (frames, time_range_us) = report_timing(&parsed);
    let stored = StoredCheck {
        schema: STORED_SCHEMA.to_string(),
        scene_path: scene_path.to_string(),
        manifest_mtime_ms: mtime,
        valid: document_is_valid(&document),
        document,
    };
    let text = serde_json::to_string_pretty(&stored).map_err(save_error)?;
    fs::write(work.0.join("check.json"), text).map_err(save_error)?;

    let _keeping = KEEP.lock().unwrap_or_else(PoisonError::into_inner);
    if manifest_mtime_ms(scene_dir) != Some(mtime) {
        return Err(CHANGED.to_string());
    }
    // Folders change places by rename only, so the scene's folder always holds the three
    // files of one run: the earlier kept check moves aside, the new one moves in, and the
    // earlier one is deleted when `aside` drops. If the new one cannot be moved in, or its
    // record cannot be written, the earlier check is put back.
    let entry = store.join(store_key(scene_path));
    let aside = WorkDir(store.join(format!(".old-{run}")));
    let had_earlier = fs::rename(&entry, &aside.0).is_ok();
    let mut kept = fs::rename(&work.0, &entry).map_err(save_error);
    if kept.is_ok() {
        let record = ValidationRecord {
            valid: stored.valid,
            manifest_mtime_ms: mtime,
            frames,
            time_range_us,
        };
        let mut earlier: Option<Option<ValidationRecord>> = None;
        kept = save_state(&mut |saved: &mut AppPersistentState| {
            let cache = saved.validation_cache.get_or_insert_with(HashMap::new);
            earlier = Some(cache.insert(scene_path.to_string(), record.clone()));
        })
        .map_err(save_error);
        if kept.is_err() {
            // The state writer keeps a change in memory when the disk refuses it, so the
            // earlier record goes back there too: the app's state then matches the folder.
            if let Some(earlier) = earlier {
                let _ = save_state(&mut |saved: &mut AppPersistentState| {
                    let cache = saved.validation_cache.get_or_insert_with(HashMap::new);
                    match earlier.clone() {
                        Some(record) => cache.insert(scene_path.to_string(), record),
                        None => cache.remove(scene_path),
                    };
                });
            }
            let _ = fs::rename(&entry, &work.0);
        }
    }
    if let Err(error) = kept {
        if had_earlier {
            let _ = fs::rename(&aside.0, &entry);
        }
        return Err(error);
    }
    Ok(Checked {
        stored,
        stdout: output.stdout,
        stderr: output.stderr,
    })
}

/// True when `path` is `dir` or inside it, as the paths are written or with links
/// resolved. `path` may not exist yet (the store before the first check): then its parent
/// is resolved.
fn is_within(path: &Path, dir: &Path) -> bool {
    let real = |path: &Path| fs::canonicalize(path).unwrap_or_else(|_| path.to_path_buf());
    let real_path = match (path.exists(), path.parent(), path.file_name()) {
        (false, Some(parent), Some(name)) => real(parent).join(name),
        _ => real(path),
    };
    path.starts_with(dir) || real_path.starts_with(real(dir))
}

/// A folder only this user can read (the reports hold full paths).
fn create_private_dir(path: &Path) -> Result<(), String> {
    fs::create_dir_all(path).map_err(save_error)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(path, fs::Permissions::from_mode(0o700));
    }
    Ok(())
}

fn save_error(error: impl std::fmt::Display) -> String {
    format!(
        "The check's result could not be saved in the app's data folder: {error}. Make sure \
         that folder is writable and the disk is not full, then check the scene again."
    )
}

/// What a stopped run tells the user: what happened and what to do next.
fn stream_error_text(error: &StreamError) -> String {
    match error {
        StreamError::Cancelled => STOPPED.to_string(),
        StreamError::FirstLine(limit) => format!(
            "The check did not start within {}, so it was stopped. Nothing was saved. Check \
             the scene again; if this repeats, restart the app.",
            seconds_text(*limit)
        ),
        StreamError::Idle(limit) => format!(
            "The check gave no sign of life for {}, so it was stopped. Nothing was saved. \
             Check the scene again.",
            seconds_text(*limit)
        ),
        StreamError::Total(limit) => format!(
            "The check ran longer than {} and was stopped. Nothing was saved. For a scene \
             this long, run `coperceive validate` on it in a terminal.",
            seconds_text(*limit)
        ),
        StreamError::TooLarge(_) => "The check printed more than the app accepts, so it was \
            stopped. Nothing was saved. Run `coperceive validate` on the scene in a terminal."
            .to_string(),
        StreamError::Failed(message) => format!(
            "The check could not start: {message}. Restart the app; if this repeats, \
             reinstall it."
        ),
    }
}

fn last_line(text: &str) -> &str {
    text.lines()
        .rev()
        .map(str::trim)
        .find(|line| !line.is_empty())
        .unwrap_or("it printed no error")
}

/// The Library's valid flag, from the counts the findings document copies out of the
/// report: one scene read, none failed, no hard failure. A missing count counts against it.
fn document_is_valid(document: &Value) -> bool {
    let count = |key: &str, missing: u64| {
        document
            .pointer(&format!("/summary/{key}"))
            .and_then(Value::as_u64)
            .unwrap_or(missing)
    };
    count("scenes_read", 0) == 1
        && count("scenes_failed", 1) == 0
        && count("hard_failure_count", 1) == 0
}

/// The most samples any agent has and the pose time range (µs) of the report's one scene:
/// the `frames` and `time_range_us` of its cache record, from which the Library shows the
/// scene's sample count and duration (`library::validated_timing`).
fn report_timing(report: &Value) -> (Option<usize>, Option<(i64, i64)>) {
    let scene = report.pointer("/scenes/0");
    let frames = scene
        .and_then(|scene| scene.get("frames"))
        .and_then(Value::as_object)
        .and_then(|frames| frames.values().filter_map(Value::as_u64).max())
        .map(|count| count as usize);
    let time_range_us = scene
        .and_then(|scene| scene.get("time_range_us"))
        .and_then(Value::as_array)
        .and_then(|range| Some((range.first()?.as_i64()?, range.get(1)?.as_i64()?)));
    (frames, time_range_us)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_store_key_is_the_sha1_of_the_path_in_hex() {
        assert_eq!(store_key(""), "da39a3ee5e6b4b0d3255bfef95601890afd80709");
        let key = store_key("/data/scenes/Town03-000");
        assert_eq!(key.len(), 40);
        assert!(key.bytes().all(|byte| byte.is_ascii_hexdigit()));
        assert_ne!(key, store_key("/data/scenes/Town03-001"));
        // No part of the path reaches the folder name.
        assert!(!store_key("../../outside").contains(['.', '/', '\\']));
    }

    #[test]
    fn the_valid_flag_needs_one_scene_read_none_failed_and_no_hard_failure() {
        let document = |read: u64, failed: u64, hard: u64| {
            serde_json::json!({"summary": {
                "scenes_read": read, "scenes_failed": failed, "hard_failure_count": hard,
            }})
        };
        assert!(document_is_valid(&document(1, 0, 0)));
        assert!(!document_is_valid(&document(1, 0, 2)));
        assert!(!document_is_valid(&document(0, 1, 1)));
        assert!(!document_is_valid(&document(2, 0, 0)));
        assert!(!document_is_valid(
            &serde_json::json!({"summary": {"scenes_read": 1}})
        ));
        assert!(!document_is_valid(&serde_json::json!({})));
    }

    #[test]
    fn every_stop_says_what_happened_and_what_to_do() {
        let limit = Duration::from_secs(120);
        let stops = [
            StreamError::Cancelled,
            StreamError::FirstLine(limit),
            StreamError::Idle(limit),
            StreamError::Total(limit),
            StreamError::TooLarge(1),
            StreamError::Failed("No such file or directory".to_string()),
        ];
        for stop in stops {
            let text = stream_error_text(&stop);
            assert!(text.starts_with("The check "), "{text}");
            assert!(
                text.matches(". ").count() >= 1 && text.ends_with('.'),
                "{text}"
            );
        }
        assert_eq!(stream_error_text(&StreamError::Cancelled), STOPPED);
        assert!(stream_error_text(&StreamError::Total(limit)).contains("120 s"));
    }
}

/// The run itself, with a shell script standing in for the bundled Python.
#[cfg(all(test, unix))]
mod child_tests {
    use super::*;
    use std::time::{Instant, SystemTime};

    /// Finds the two report paths among the arguments, as the real CLI would.
    const FAKE_HEAD: &str = r#"#!/bin/sh
here=$(dirname "$0")
printf '%s\n' "$@" > "$here/argv"
while [ $# -gt 0 ]; do
  case "$1" in
    --json) json="$2" ;;
    --markdown) markdown="$2" ;;
  esac
  shift
done
"#;

    /// Prints the committed lines, then writes both reports.
    const FAKE_GOOD: &str = r##"cat "$here/lines"
cp "$here/report.json" "$json"
echo '# report' > "$markdown"
"##;

    const REPORT: &str = r#"{"aggregate":{"scenes_read":1,"scenes_failed":0,"hard_failure_count":0},
"scenes":[{"frames":{"vehicle":3},"time_range_us":[0,200000]}]}"#;

    /// Long enough that only a child that was not killed reaches it.
    const WALL: StreamLimits = StreamLimits::wall(Duration::from_secs(60));

    struct Fixture {
        root: PathBuf,
        scene: String,
        store: PathBuf,
        state_file: PathBuf,
        python: PathBuf,
        /// The test's own state writer of `state_file`, as the app has its one writer.
        writer: state::StateWriter,
    }

    impl Drop for Fixture {
        /// A writer whose write keeps failing never finishes dropping (it writes again
        /// until the write succeeds), so a test that fails while `state.json` is a folder
        /// (test 20) would hang instead of failing. The folder goes first: this runs
        /// before the fields, the writer included, are dropped.
        fn drop(&mut self) {
            if self.state_file.is_dir() {
                let _ = fs::remove_dir_all(&self.state_file);
            }
        }
    }

    /// The lines `tests/test_validate_findings.py` holds the real CLI to.
    fn shared_lines() -> String {
        let path = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../tests/fixtures/scene_check/pose_jump.ndjson");
        fs::read_to_string(path).expect("the shared fixture")
    }

    fn fixture(name: &str, body: &str) -> Fixture {
        fixture_at(name, "scene", body)
    }

    /// A fixture whose scene folder has the given name.
    fn fixture_at(name: &str, scene_name: &str, body: &str) -> Fixture {
        let root = std::env::temp_dir().join(format!(
            "coperceive-scene-check-{}-{name}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&root);
        let scene = root.join(scene_name);
        fs::create_dir_all(&scene).expect("scene folder");
        fs::write(scene.join("manifest.json"), "{}").expect("manifest");
        fs::write(root.join("lines"), shared_lines()).expect("lines");
        fs::write(root.join("report.json"), REPORT).expect("report");
        let python = root.join("fake-python");
        crate::test_seams::write_executable_atomically(&python, &format!("{FAKE_HEAD}{body}"))
            .expect("fake python");
        let state_file = root.join("data").join("state.json");
        Fixture {
            scene: scene.to_string_lossy().into_owned(),
            store: root.join("data").join(STORE_DIR),
            writer: state::StateWriter::new(state_file.clone(), state::COALESCE_INTERVAL),
            state_file,
            python,
            root,
        }
    }

    impl Fixture {
        fn check(&self, on_event: &mut dyn FnMut(&Value)) -> Result<Checked, String> {
            self.check_with(WALL, &AtomicBool::new(false), on_event)
        }

        fn check_with(
            &self,
            limits: StreamLimits,
            cancel: &AtomicBool,
            on_event: &mut dyn FnMut(&Value),
        ) -> Result<Checked, String> {
            let Fixture {
                python,
                scene,
                store,
                ..
            } = self;
            check(
                python,
                scene,
                store,
                &|change| self.save(change),
                limits,
                cancel,
                on_event,
            )
        }

        /// Saves through the fixture's writer and waits, as `save_app_state` does with the
        /// app's.
        fn save(&self, change: &mut dyn FnMut(&mut AppPersistentState)) -> Result<(), String> {
            self.writer.mutate_and_save_checked(
                |persistent| {
                    change(persistent);
                    Ok(())
                },
                state::CHECKED_SAVE_TIMEOUT,
            )
        }

        /// The validation cache in `state.json` on disk.
        fn cache(&self) -> HashMap<String, ValidationRecord> {
            state::load_state_from_path(&self.state_file)
                .validation_cache
                .unwrap_or_default()
        }

        /// The validation cache in the writer's state, which is what the app reads
        /// (`state::load_state`).
        fn memory(&self) -> HashMap<String, ValidationRecord> {
            self.writer
                .current_snapshot()
                .validation_cache
                .unwrap_or_default()
        }

        /// Names in the store: one folder per kept check, and no working folder.
        fn kept(&self) -> Vec<String> {
            names(&self.store)
        }
    }

    fn names(dir: &Path) -> Vec<String> {
        let Ok(entries) = fs::read_dir(dir) else {
            return Vec::new();
        };
        let mut found: Vec<String> = entries
            .flatten()
            .map(|entry| entry.file_name().to_string_lossy().into_owned())
            .collect();
        found.sort();
        found
    }

    /// Every file of a folder with its size and modification time.
    fn listing(dir: &Path) -> Vec<(String, u64, SystemTime)> {
        names(dir)
            .into_iter()
            .map(|name| {
                let meta = fs::metadata(dir.join(&name)).expect("metadata");
                (name, meta.len(), meta.modified().expect("modified"))
            })
            .collect()
    }

    fn set_manifest_time(scene: &str, seconds: u64) {
        let manifest = fs::File::options()
            .append(true)
            .open(Path::new(scene).join("manifest.json"))
            .expect("open the manifest");
        manifest
            .set_modified(SystemTime::UNIX_EPOCH + Duration::from_secs(seconds))
            .expect("set the manifest time");
    }

    #[test]
    fn the_kept_check_is_the_clis_document_and_reports_from_one_run() {
        let fixture = fixture("kept", FAKE_GOOD);
        let before = listing(Path::new(&fixture.scene));
        let mut events = Vec::new();
        let checked = fixture
            .check(&mut |event| events.push(event.clone()))
            .expect("checked");

        // Parity with the CLI: the document is the `result` line's, value for value, and
        // every other line reached the caller in order, except `written`: its two paths
        // are inside the working folder, which no longer exists.
        let lines: Vec<Value> = shared_lines()
            .lines()
            .map(|line| serde_json::from_str(line).expect("a JSON line"))
            .collect();
        let (result, progress) = lines.split_last().expect("lines");
        assert_eq!(checked.stored.document, result["document"]);
        let forwarded: Vec<&Value> = progress
            .iter()
            .filter(|line| line["event"] != "written")
            .collect();
        assert_eq!(forwarded.len(), progress.len() - 1);
        assert_eq!(events.iter().collect::<Vec<_>>(), forwarded);
        assert_eq!(checked.stored.schema, STORED_SCHEMA);
        assert_eq!(checked.stored.scene_path, fixture.scene);
        assert!(checked.stored.valid);
        assert_eq!(checked.stdout, shared_lines());

        // One folder for the scene, keyed by its path, holding the CLI's own files.
        let key = store_key(&fixture.scene);
        assert_eq!(fixture.kept(), [key.clone()]);
        let entry = fixture.store.join(&key);
        assert_eq!(names(&entry), ["check.json", "report.json", "report.md"]);
        // Private folders (the reports hold full paths): the data folder this run had to
        // create, the store and the scene's folder in it.
        {
            use std::os::unix::fs::PermissionsExt;
            let data = fixture.store.parent().expect("the data folder");
            for dir in [data, fixture.store.as_path(), entry.as_path()] {
                let mode = fs::metadata(dir).expect("metadata").permissions().mode();
                assert_eq!(mode & 0o777, 0o700, "{}", dir.display());
            }
        }
        assert_eq!(
            fs::read_to_string(entry.join("report.json")).expect("report"),
            REPORT
        );
        assert_eq!(
            fs::read_to_string(entry.join("report.md")).expect("markdown"),
            "# report\n"
        );
        let on_disk: StoredCheck =
            serde_json::from_str(&fs::read_to_string(entry.join("check.json")).expect("check"))
                .expect("a stored check");
        assert_eq!(on_disk, checked.stored);

        // The flag in state.json is this run's, with the same manifest time.
        let mtime = manifest_mtime_ms(Path::new(&fixture.scene)).expect("mtime");
        assert_eq!(checked.stored.manifest_mtime_ms, mtime);
        let cache = fixture.cache();
        assert_eq!(
            cache.get(&fixture.scene),
            Some(&ValidationRecord {
                valid: true,
                manifest_mtime_ms: mtime,
                frames: Some(3),
                time_range_us: Some((0, 200_000)),
            })
        );
        assert_eq!(fixture.memory(), cache);
        assert_eq!(
            read(&fixture.store, &fixture.scene, &cache),
            Some(checked.stored)
        );

        // The child was told to write under the store, and the scene folder is untouched.
        let argv = fs::read_to_string(fixture.root.join("argv")).expect("argv");
        let argv: Vec<&str> = argv.lines().collect();
        let scene = fixture.scene.as_str();
        let head = [
            "-m",
            "coperceive.cli",
            "validate",
            scene,
            "--progress-json",
            "--json",
        ];
        assert_eq!(argv[..6], head);
        assert_eq!(argv[7], "--markdown");
        for path in [argv[6], argv[8]] {
            assert!(Path::new(path).starts_with(&fixture.store), "{path}");
            assert!(!Path::new(path).starts_with(&fixture.scene), "{path}");
        }
        assert_eq!(listing(Path::new(&fixture.scene)), before);
        let _ = fs::remove_dir_all(&fixture.root);
    }

    #[test]
    fn cancel_kills_the_child_and_keeps_nothing() {
        // The child says it is reading, leaves a partial report, and would run for ten
        // minutes. The test cancels when it sees the `reading` event: no timing involved.
        let fixture = fixture(
            "cancel",
            r#"echo '{"schema":"coperceive-progress-1","event":"started"}'
echo $$ > "$here/pid"
echo partial > "$json"
echo '{"schema":"coperceive-progress-1","event":"reading","folder":"scene","done":0,"total":1}'
exec sleep 600
"#,
        );
        let cancel = AtomicBool::new(false);
        let mut seen = Vec::new();
        let started = Instant::now();
        let result = fixture.check_with(WALL, &cancel, &mut |event| {
            seen.push(event["event"].as_str().unwrap_or_default().to_string());
            if event["event"] == "reading" {
                cancel.store(true, Ordering::SeqCst);
            }
        });
        assert_eq!(result.expect_err("stopped"), STOPPED);
        assert_eq!(seen, ["started", "reading"]);
        assert!(
            started.elapsed() < Duration::from_secs(30),
            "{:?}",
            started.elapsed()
        );

        // The child is gone: its process id no longer names a process.
        let pid = fs::read_to_string(fixture.root.join("pid")).expect("pid");
        let alive = std::process::Command::new("/bin/sh")
            .args(["-c", &format!("kill -0 {} 2>/dev/null", pid.trim())])
            .status()
            .expect("kill -0")
            .success();
        assert!(!alive, "the child {} is still running", pid.trim());

        // Nothing is kept: no report folder, no working folder, no flag.
        assert!(fixture.kept().is_empty(), "{:?}", fixture.kept());
        assert!(!fixture.state_file.exists());
        assert_eq!(read(&fixture.store, &fixture.scene, &fixture.cache()), None);
        let _ = fs::remove_dir_all(&fixture.root);
    }

    #[test]
    fn a_stopped_run_leaves_the_earlier_kept_check_as_it_was() {
        let fixture = fixture("earlier", FAKE_GOOD);
        let first = fixture.check(&mut |_| {}).expect("checked").stored;
        let again = fixture.check_with(WALL, &AtomicBool::new(true), &mut |_| {});
        assert_eq!(again.expect_err("stopped before it started"), STOPPED);
        assert_eq!(fixture.kept(), [store_key(&fixture.scene)]);
        assert_eq!(
            read(&fixture.store, &fixture.scene, &fixture.cache()),
            Some(first)
        );
        let _ = fs::remove_dir_all(&fixture.root);
    }

    #[test]
    fn a_run_that_fails_or_gives_no_readable_result_keeps_nothing() {
        let failed = fixture("failed", "echo 'ValueError: no such table' >&2\nexit 3\n");
        let error = failed.check(&mut |_| {}).expect_err("exit 3");
        let start = "The check did not finish: ValueError: no such table.";
        assert!(error.starts_with(start), "{error}");
        assert!(failed.kept().is_empty());
        assert!(!failed.state_file.exists());

        // Exit 0 without a `result` line, and then without the report files.
        let silent = fixture("silent", "cp \"$here/report.json\" \"$json\"\n");
        assert_eq!(
            silent.check(&mut |_| {}).expect_err("no result line"),
            UNREADABLE
        );
        let empty = fixture("empty", "cat \"$here/lines\"\n");
        assert_eq!(empty.check(&mut |_| {}).expect_err("no report"), UNREADABLE);
        for fixture in [&silent, &empty] {
            assert!(fixture.kept().is_empty());
            assert!(!fixture.state_file.exists());
        }
        for fixture in [failed, silent, empty] {
            let _ = fs::remove_dir_all(&fixture.root);
        }
    }

    #[test]
    fn a_report_with_a_non_finite_number_is_kept_as_the_cli_wrote_it() {
        // Python writes an infinite speed as `Infinity`, which is not JSON to serde.
        let report = r#"{"aggregate": {"max_speed_m_s": Infinity}}"#;
        let body =
            format!("cat \"$here/lines\"\necho '{report}' > \"$json\"\necho x > \"$markdown\"\n");
        let fixture = fixture("infinite", &body);
        let stored = fixture.check(&mut |_| {}).expect("checked").stored;
        assert!(stored.valid, "the flag comes from the findings document");
        let entry = fixture.store.join(store_key(&fixture.scene));
        let kept = fs::read_to_string(entry.join("report.json")).expect("report");
        assert_eq!(kept, format!("{report}\n"));
        // The Library's frame count and time range are simply not known for it.
        let record = fixture.cache().remove(&fixture.scene).expect("record");
        assert_eq!(
            (record.valid, record.frames, record.time_range_us),
            (true, None, None)
        );
        let _ = fs::remove_dir_all(&fixture.root);
    }

    #[test]
    fn a_child_that_never_prints_is_stopped_at_the_start_limit() {
        let fixture = fixture("mute", "exec sleep 600\n");
        let limits = StreamLimits::new(
            Duration::from_millis(300),
            Duration::from_secs(60),
            Duration::from_secs(60),
        );
        let error = fixture
            .check_with(limits, &AtomicBool::new(false), &mut |_| {})
            .expect_err("no first line");
        assert!(
            error.starts_with("The check did not start within 0.3 s"),
            "{error}"
        );
        assert!(fixture.kept().is_empty());
        let _ = fs::remove_dir_all(&fixture.root);
    }

    #[test]
    fn a_kept_check_is_read_only_while_the_manifest_and_the_cache_agree() {
        let fixture = fixture("keyed", FAKE_GOOD);
        set_manifest_time(&fixture.scene, 1_000_000);
        let stored = fixture.check(&mut |_| {}).expect("checked").stored;
        assert_eq!(stored.manifest_mtime_ms, 1_000_000_000);
        let cache = fixture.cache();
        assert_eq!(
            read(&fixture.store, &fixture.scene, &cache),
            Some(stored.clone())
        );

        // Another scene, no cache record, or a cache record from another run: nothing.
        let other = format!("{}-other", fixture.scene);
        assert_eq!(read(&fixture.store, &other, &cache), None);
        assert_eq!(read(&fixture.store, &fixture.scene, &HashMap::new()), None);
        let mut disagreeing = cache.clone();
        disagreeing.get_mut(&fixture.scene).expect("record").valid = false;
        assert_eq!(read(&fixture.store, &fixture.scene, &disagreeing), None);
        let mut older = cache.clone();
        older
            .get_mut(&fixture.scene)
            .expect("record")
            .manifest_mtime_ms -= 1;
        assert_eq!(read(&fixture.store, &fixture.scene, &older), None);

        // The scene changes on disk: the kept check no longer answers for it.
        set_manifest_time(&fixture.scene, 2_000_000);
        assert_eq!(read(&fixture.store, &fixture.scene, &cache), None);

        // The next check replaces it: still one folder, with the new manifest time.
        let again = fixture.check(&mut |_| {}).expect("checked again").stored;
        assert_eq!(again.manifest_mtime_ms, 2_000_000_000);
        let key = store_key(&fixture.scene);
        assert_eq!(fixture.kept(), [key.clone()]);
        assert_eq!(
            names(&fixture.store.join(&key)),
            ["check.json", "report.json", "report.md"]
        );
        assert_eq!(
            read(&fixture.store, &fixture.scene, &fixture.cache()),
            Some(again)
        );
        let _ = fs::remove_dir_all(&fixture.root);
    }

    #[test]
    fn a_scene_that_changes_during_the_check_keeps_nothing() {
        // The child rewrites the manifest (as an import would) before it reports.
        let body = format!("echo '{{}}' > \"$here/scene/manifest.json\"\n{FAKE_GOOD}");
        let fixture = fixture("changed", &body);
        set_manifest_time(&fixture.scene, 1_000_000);
        assert_eq!(fixture.check(&mut |_| {}).expect_err("changed"), CHANGED);
        assert!(fixture.kept().is_empty());
        assert!(!fixture.state_file.exists());
        let _ = fs::remove_dir_all(&fixture.root);
    }

    #[test]
    fn a_check_that_cannot_be_saved_puts_the_earlier_kept_check_back() {
        let fixture = fixture("unsaved", FAKE_GOOD);
        set_manifest_time(&fixture.scene, 1_000_000);
        let first = fixture.check(&mut |_| {}).expect("checked").stored;
        let first_record = fixture.cache().remove(&fixture.scene).expect("record 1");
        // state.json becomes a folder, so the record of the next run cannot be written.
        fs::remove_file(&fixture.state_file).expect("remove state.json");
        fs::create_dir(&fixture.state_file).expect("a folder in its place");
        set_manifest_time(&fixture.scene, 2_000_000);
        let error = fixture.check(&mut |_| {}).expect_err("not saved");
        assert!(error.contains("could not be saved"), "{error}");

        // One whole folder, and it is the first run's: no half of each, nothing left over.
        let key = store_key(&fixture.scene);
        assert_eq!(fixture.kept(), [key.clone()]);
        let entry = fixture.store.join(&key);
        assert_eq!(names(&entry), ["check.json", "report.json", "report.md"]);
        let on_disk: StoredCheck =
            serde_json::from_str(&fs::read_to_string(entry.join("check.json")).expect("check"))
                .expect("a stored check");
        assert_eq!(on_disk, first);

        // The writer kept the refused change in memory; the first run's record is back
        // there, and it is what reaches the disk once state.json can be written again.
        assert_eq!(fixture.memory().get(&fixture.scene), Some(&first_record));
        fs::remove_dir(&fixture.state_file).expect("remove the folder");
        fixture
            .writer
            .flush_on_exit(state::CHECKED_SAVE_TIMEOUT)
            .expect("the state is written");
        assert_eq!(fixture.cache().get(&fixture.scene), Some(&first_record));
        assert_eq!(
            read(&fixture.store, &fixture.scene, &fixture.cache()),
            None,
            "the first run's check is for the old manifest time"
        );
        let _ = fs::remove_dir_all(&fixture.root);
    }

    #[test]
    fn the_record_goes_through_the_apps_state_writer_with_the_librarys_timing() {
        // The app has its state in memory before any check, as it has once it runs.
        let fixture = fixture("writer", FAKE_GOOD);
        fixture
            .save(&mut |persistent| persistent.last_scene_id = Some("earlier".to_string()))
            .expect("an earlier save");
        let stored = fixture.check(&mut |_| {}).expect("checked").stored;
        let expected = ValidationRecord {
            valid: true,
            manifest_mtime_ms: stored.manifest_mtime_ms,
            frames: Some(3),
            time_range_us: Some((0, 200_000)),
        };

        // The record is in what the app reads, and the writer's next save of something
        // else keeps it beside the earlier state (a write of the file past the writer
        // would be overwritten by that save).
        assert_eq!(fixture.memory().get(&fixture.scene), Some(&expected));
        fixture
            .save(&mut |persistent| persistent.auto_download_updates = false)
            .expect("a later save");
        let on_disk = state::load_state_from_path(&fixture.state_file);
        assert_eq!(on_disk.last_scene_id.as_deref(), Some("earlier"));
        let cache = on_disk.validation_cache.unwrap_or_default();
        assert_eq!(cache.get(&fixture.scene), Some(&expected));

        // The Library's sample count, duration and rate of the scene come from it: three
        // samples over 0.2 s are 0.1 s apart, so 0.3 s at 10 Hz.
        let (samples, duration_s, rate_hz) =
            crate::library::validated_timing(Path::new(&fixture.scene), &cache);
        assert_eq!(samples, Some(3));
        let duration_s = duration_s.expect("a duration");
        let rate_hz = rate_hz.expect("a rate");
        assert!((duration_s - 0.3).abs() < 1e-9, "{duration_s}");
        assert!((rate_hz - 10.0).abs() < 1e-9, "{rate_hz}");
        let _ = fs::remove_dir_all(&fixture.root);
    }

    #[test]
    fn a_scene_path_with_shell_characters_is_one_argument_and_one_key() {
        // A leading dash, a space, both quotes, a dollar name, a backtick pair and a
        // non-ASCII letter. No shell reads the path, so it must arrive exactly as it is.
        let fixture = fixture_at("odd", "-it's a \"scene\" $HOME `id` \u{e9}", FAKE_GOOD);
        let before = listing(Path::new(&fixture.scene));
        let stored = fixture.check(&mut |_| {}).expect("checked").stored;
        assert_eq!(stored.scene_path, fixture.scene);

        // The child got nine arguments, and the fourth is the path, byte for byte. It
        // cannot be read as an option: a path that is checked is a full path.
        let argv = fs::read_to_string(fixture.root.join("argv")).expect("argv");
        let argv: Vec<&str> = argv.lines().collect();
        assert_eq!(argv.len(), 9, "{argv:?}");
        assert_eq!(argv[3], fixture.scene);
        assert!(argv[3].starts_with('/'), "{}", argv[3]);

        // One folder, named by the key of that path; the cache record is under the path.
        assert_eq!(fixture.kept(), [store_key(&fixture.scene)]);
        let cache = fixture.cache();
        assert_eq!(cache.len(), 1);
        assert!(cache.contains_key(&fixture.scene), "{:?}", cache.keys());
        assert_eq!(read(&fixture.store, &fixture.scene, &cache), Some(stored));
        assert_eq!(listing(Path::new(&fixture.scene)), before);
        let _ = fs::remove_dir_all(&fixture.root);
    }

    #[test]
    fn a_check_refuses_a_store_inside_the_scene_and_a_path_that_is_not_a_scene() {
        let fixture = fixture("refused", FAKE_GOOD);
        let before = listing(Path::new(&fixture.scene));
        let cancel = AtomicBool::new(false);
        let run = |scene: &str, store: &Path| {
            check(
                &fixture.python,
                scene,
                store,
                &|change| fixture.save(change),
                WALL,
                &cancel,
                &mut |_| {},
            )
            .expect_err("refused")
        };

        let inside = Path::new(&fixture.scene).join("checks").join(STORE_DIR);
        let error = run(&fixture.scene, &inside);
        assert!(error.contains("never writes into a scene"), "{error}");
        // A relative word, and two that the CLI would read as options.
        for path in ["scene", "-x", "--strict"] {
            let error = run(path, &fixture.store);
            assert!(error.contains("full path"), "{path}: {error}");
        }
        let empty = fixture.root.join("empty");
        fs::create_dir_all(&empty).expect("empty folder");
        let error = run(&empty.to_string_lossy(), &fixture.store);
        assert!(error.contains("no readable manifest.json"), "{error}");

        // None of them ran the child or wrote anything.
        assert!(!fixture.root.join("argv").exists());
        assert_eq!(listing(Path::new(&fixture.scene)), before);
        assert!(fixture.kept().is_empty());
        let _ = fs::remove_dir_all(&fixture.root);
    }

    impl Fixture {
        fn save_to(&self, folder: &Path) -> Result<SavedReport, String> {
            save_report(&self.store, &self.scene, &self.cache(), folder)
        }
    }

    #[test]
    fn save_report_copies_both_kept_files_byte_for_byte_into_the_picked_folder() {
        let fixture = fixture("save", FAKE_GOOD);
        fixture.check(&mut |_| {}).expect("checked");
        let before = listing(Path::new(&fixture.scene));
        // A folder name a shell would mangle: no shell is involved, so it is used as it is.
        let out = fixture.root.join("-out 'x' \"y\" $HOME `id` \u{e9}");
        fs::create_dir_all(&out).expect("out folder");

        let saved = fixture.save_to(&out).expect("saved");
        assert_eq!(
            saved,
            SavedReport {
                folder: out.to_string_lossy().into_owned(),
                json: out.join(SAVED_JSON).to_string_lossy().into_owned(),
                markdown: out.join(SAVED_MARKDOWN).to_string_lossy().into_owned(),
            }
        );
        assert_eq!(names(&out), [SAVED_JSON, SAVED_MARKDOWN]);
        // The bytes the CLI wrote, which the store kept.
        let entry = fixture.store.join(store_key(&fixture.scene));
        for (saved, kept) in [(SAVED_JSON, "report.json"), (SAVED_MARKDOWN, "report.md")] {
            assert_eq!(
                fs::read(out.join(saved)).expect("saved file"),
                fs::read(entry.join(kept)).expect("kept file"),
                "{saved}"
            );
        }
        assert_eq!(
            fs::read_to_string(out.join(SAVED_JSON)).expect("json"),
            REPORT
        );
        // The scene folder and the kept check are as they were.
        assert_eq!(listing(Path::new(&fixture.scene)), before);
        assert_eq!(names(&entry), ["check.json", "report.json", "report.md"]);
        let _ = fs::remove_dir_all(&fixture.root);
    }

    #[test]
    fn save_report_refuses_the_scene_folder_the_store_and_a_link_into_either() {
        let fixture = fixture("save-refused", FAKE_GOOD);
        fixture.check(&mut |_| {}).expect("checked");
        let scene = PathBuf::from(&fixture.scene);
        fs::create_dir_all(scene.join("reports")).expect("a folder inside the scene");
        let into_scene = fixture.root.join("link-to-scene");
        std::os::unix::fs::symlink(&scene, &into_scene).expect("link");
        let into_store = fixture.root.join("link-to-store");
        std::os::unix::fs::symlink(&fixture.store, &into_store).expect("link");
        let scene_before = listing(&scene);
        let store_before = fixture.kept();

        let inside_scene = [scene.clone(), scene.join("reports"), into_scene.clone()];
        for folder in &inside_scene {
            let error = fixture.save_to(folder).expect_err("inside the scene");
            assert!(error.contains("not write into the scene it checked"), "{error}");
        }
        let entry = fixture.store.join(store_key(&fixture.scene));
        for folder in [fixture.store.clone(), entry.clone(), into_store.clone()] {
            let error = fixture.save_to(&folder).expect_err("the store");
            assert!(error.contains("keeps its check results"), "{error}");
        }
        let error = fixture.save_to(Path::new("reports")).expect_err("relative");
        assert!(error.contains("not a full path"), "{error}");
        let error = fixture
            .save_to(&fixture.root.join("nowhere"))
            .expect_err("missing folder");
        assert!(error.contains("not a folder that exists"), "{error}");
        // Every error says what happened and what to do next.
        assert!(error.ends_with("Choose another folder."), "{error}");

        // Nothing was written anywhere.
        assert_eq!(listing(&scene), scene_before);
        assert!(names(&scene.join("reports")).is_empty());
        assert_eq!(fixture.kept(), store_before);
        assert_eq!(names(&entry), ["check.json", "report.json", "report.md"]);
        assert!(!fixture.root.join("nowhere").exists());
        let _ = fs::remove_dir_all(&fixture.root);
    }

    #[test]
    fn save_report_never_overwrites_a_file_or_writes_through_a_link() {
        let fixture = fixture("save-there", FAKE_GOOD);
        fixture.check(&mut |_| {}).expect("checked");
        let out = fixture.root.join("out");
        fs::create_dir_all(&out).expect("out");

        // An earlier Markdown report: the JSON file is not written either.
        fs::write(out.join(SAVED_MARKDOWN), "earlier").expect("earlier report");
        let error = fixture.save_to(&out).expect_err("already there");
        assert!(
            error.contains(&format!("already holds {SAVED_MARKDOWN}")),
            "{error}"
        );
        assert_eq!(names(&out), [SAVED_MARKDOWN]);
        assert_eq!(
            fs::read_to_string(out.join(SAVED_MARKDOWN)).expect("kept"),
            "earlier"
        );

        // A link in the JSON file's place, even one that points nowhere, is not followed.
        fs::remove_file(out.join(SAVED_MARKDOWN)).expect("remove");
        let target = fixture.root.join("target.json");
        std::os::unix::fs::symlink(&target, out.join(SAVED_JSON)).expect("link");
        let error = fixture.save_to(&out).expect_err("a link");
        assert!(
            error.contains(&format!("already holds {SAVED_JSON}")),
            "{error}"
        );
        assert!(!target.exists());
        assert_eq!(names(&out), [SAVED_JSON]);

        // With the folder clear, both are written.
        fs::remove_file(out.join(SAVED_JSON)).expect("remove the link");
        fixture.save_to(&out).expect("saved");
        assert_eq!(names(&out), [SAVED_JSON, SAVED_MARKDOWN]);
        let _ = fs::remove_dir_all(&fixture.root);
    }

    #[test]
    fn save_report_needs_a_kept_check_of_the_scene_as_it_is_now() {
        let fixture = fixture("save-stale", FAKE_GOOD);
        let out = fixture.root.join("out");
        fs::create_dir_all(&out).expect("out");
        assert_eq!(fixture.save_to(&out).expect_err("never checked"), NOT_KEPT);

        set_manifest_time(&fixture.scene, 1_000_000);
        fixture.check(&mut |_| {}).expect("checked");
        set_manifest_time(&fixture.scene, 2_000_000);
        assert_eq!(fixture.save_to(&out).expect_err("changed since"), NOT_KEPT);
        assert!(names(&out).is_empty());
        let _ = fs::remove_dir_all(&fixture.root);
    }

    #[test]
    fn forget_removes_the_kept_check_of_that_scene_only() {
        let fixture = fixture("forget", FAKE_GOOD);
        fixture.check(&mut |_| {}).expect("checked");
        let other = fixture.store.join(store_key("/data/scenes/other"));
        fs::create_dir_all(&other).expect("another scene's kept check");
        fs::write(other.join("check.json"), "{}").expect("check.json");

        forget(&fixture.store, &fixture.scene).expect("forgotten");
        assert_eq!(fixture.kept(), [store_key("/data/scenes/other")]);
        assert_eq!(read(&fixture.store, &fixture.scene, &fixture.cache()), None);
        // Nothing left to remove is not an error, and the scene folder is not touched.
        forget(&fixture.store, &fixture.scene).expect("nothing to remove");
        assert!(Path::new(&fixture.scene).join("manifest.json").is_file());
        let _ = fs::remove_dir_all(&fixture.root);
    }
}

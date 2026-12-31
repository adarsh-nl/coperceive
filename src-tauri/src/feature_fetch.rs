// SPDX-License-Identifier: Apache-2.0
//! "Fetch feature maps…": one scene's `features` folder of one run, copied from the run's
//! prediction store on the cluster into the app's copy of that run.
//!
//! Open predictions copies a run without its feature maps ([`crate::run_predictions`]). The
//! viewer then offers the maps of the scene on screen; the user confirms the command in the
//! main window. The rules of the copy:
//!
//! - **Checked whole before anything is written.** The cluster's `run.json` must be byte for
//!   byte the local copy's; it gives the scene index's size and SHA-256, and that index gives
//!   the names, sizes and SHA-256 of every other file (`docs/spec/feature-capture.md`).
//! - **A closed list of names**: `index.json`, `<time_us>.features.json` and
//!   `<time_us>.features.bin`, each listed in the index, and nothing else.
//! - **Bounded** by the bytes `run.json` lists, [`FETCH_LIMIT_BYTES`], [`MAX_FRAMES`] and
//!   [`FETCH_TIMEOUT`].
//! - **No link followed**, on the cluster or here.
//! - **In place at once**: written beside the run and renamed, so a reader sees the earlier
//!   folder, none, or the whole new one.

use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::time::Duration;

use serde_json::Value;

use crate::job_spec::sha256_hex;
use crate::run_predictions::{
    local_runs, read_stream, valid_scene_dir, validate_run_folder, BulkOutput, BulkStop, COPY_TIMEOUT, RUN_FILE,
};
use crate::ssh::shell_quote;

/// `coperceive/models/capture.py`: `FEATURES_DIR`, `SCENE_INDEX`, `MAX_SCENE_INDEX_BYTES`.
pub const FEATURES_DIR: &str = "features";
pub const SCENE_INDEX: &str = "index.json";
const MAX_SCENE_INDEX_BYTES: u64 = 1 << 26;

/// The most one fetch copies (512 MiB, the limit of Open predictions). A run's capture keeps
/// at most 256 MiB over all its scenes unless `--capture-max-bytes` says more, so only a
/// scene of such a run can be larger; it is refused before anything runs.
pub const FETCH_LIMIT_BYTES: u64 = 512 * 1024 * 1024;
/// The most samples (two files each) one fetch copies.
pub const MAX_FRAMES: u64 = 20_000;
pub const FETCH_TIMEOUT: Duration = COPY_TIMEOUT;
/// Room for the header lines of the answer: one for each file, two files for each sample.
const HEADER_BYTES: u64 = 512;

/// The marker the fetch script starts with, so fixtures and logs can tell it apart.
pub const FETCH_MARKER: &str = "# coperceive-features-copy";

const BY_HAND: &str = "To see them without a fetch, copy the scene and the run to this computer by hand: the \
                       viewer guide gives the commands under Copy the maps by hand.";
const AGAIN: &str = "Choose Open predictions for the run again, then fetch the maps.";

/// Prints, for `<store>` (`$1`), `<run>` (`$2`) and `<scene>` (`$3`), `run.json`, the scene
/// index and each file whose name the index lists, framed as the predictions copy frames
/// them. Exit 3: no such run; 4: no features folder; 5: a link; 6: a file cannot be read.
/// The names come from the index, so what else lies in the folder (a planes file whose index
/// was never written, a `.part` file) is not sent. Reads only.
const FETCH_SCRIPT: &str = r#"# coperceive-features-copy
cd -- "$1" 2>/dev/null || { echo "no folder $1" >&2; exit 3; }
[ -f "$2/run.json" ] || { echo "no $1/$2/run.json" >&2; exit 3; }
dir="$2/$3/features"
for path in "$2" "$2/$3" "$dir"; do
  if [ -L "$path" ]; then echo "$path" >&2; exit 5; fi
done
[ -d "$dir" ] || { echo "no folder $1/$dir" >&2; exit 4; }
send() {
  if [ -L "$1" ]; then echo "$1" >&2; exit 5; fi
  if [ ! -f "$1" ] || [ ! -r "$1" ]; then echo "$1" >&2; exit 6; fi
  size=$(wc -c < "$1" | tr -d " ")
  printf "F %s %s\n" "$size" "$1"
  cat -- "$1" || { echo "$1" >&2; exit 6; }
}
send "$2/run.json"
send "$dir/index.json"
for name in $(tr "{}," "\n\n\n" < "$dir/index.json" | sed -n "s/.*\"\([0-9][0-9]*\.features\.[a-z]*\)\".*/\1/p"); do
  send "$dir/$name"
done
printf "END\n"
"#;

/// The remote command of a fetch: the script with its three arguments, each quoted.
pub fn fetch_command(store: &str, run_id: &str, scene_id: &str) -> String {
    format!(
        "sh -c {} sh {} {} {}",
        shell_quote(FETCH_SCRIPT),
        shell_quote(store),
        shell_quote(run_id),
        shell_quote(scene_id)
    )
}

// -- what is asked for -----------------------------------------------------------------------

/// What the user confirms: the exact command, and what `run.json` lists for the scene.
#[derive(Debug, Clone, PartialEq, Eq, serde::Serialize)]
pub struct FetchPlan {
    pub run_id: String,
    pub scene_id: String,
    pub command: String,
    pub frames: u64,
    pub bytes: u64,
}

/// The scene's entry in `run.json` (`provenance.feature_capture.scenes`), and that file.
struct Recorded {
    run_json: Vec<u8>,
    frames: u64,
    bytes: u64,
    index_bytes: u64,
    index_sha256: String,
}

fn recorded(local_root: &Path, run_id: &str, scene_id: &str) -> Result<Recorded, String> {
    let unreadable = || format!("The copy of run {run_id} on this computer has no readable run.json. {AGAIN}");
    let path = local_root.join(run_id).join(RUN_FILE);
    if !fs::symlink_metadata(&path).is_ok_and(|meta| meta.is_file()) {
        return Err(unreadable());
    }
    let run_json = fs::read(&path).map_err(|_| unreadable())?;
    let document: Value = serde_json::from_slice(&run_json).map_err(|_| unreadable())?;
    let entry = &document["provenance"]["feature_capture"]["scenes"][scene_id];
    let count = |key: &str| entry[key].as_u64().unwrap_or(0);
    let index_sha256 = entry["index_sha256"].as_str().unwrap_or_default().to_string();
    let recorded = Recorded {
        frames: count("frames"),
        bytes: count("bytes"),
        index_bytes: count("index_bytes"),
        index_sha256,
        run_json,
    };
    if recorded.frames == 0 || recorded.index_sha256.is_empty() {
        return Err(format!("Run {run_id} saved no feature maps for scene {scene_id}, so there is nothing to fetch."));
    }
    let size = recorded.bytes.saturating_add(recorded.index_bytes);
    if size > FETCH_LIMIT_BYTES || recorded.index_bytes > MAX_SCENE_INDEX_BYTES || recorded.frames > MAX_FRAMES {
        return Err(format!(
            "The feature maps of this scene are {} for {} samples; the app fetches at most {} and {MAX_FRAMES} \
             samples. {BY_HAND}",
            mib(size),
            recorded.frames,
            mib(FETCH_LIMIT_BYTES),
        ));
    }
    Ok(recorded)
}

fn mib(bytes: u64) -> String {
    format!("{:.1} MiB", bytes as f64 / (1024.0 * 1024.0))
}

/// The plan of one fetch. Reads only the copy of the run on this computer.
pub fn plan(local_root: &Path, store: &str, run_id: &str, scene_id: &str) -> Result<FetchPlan, String> {
    validate_run_folder(run_id)?;
    if !valid_scene_dir(scene_id) {
        return Err("This scene's name cannot be a folder name, so its maps cannot be fetched.".to_string());
    }
    let recorded = recorded(local_root, run_id, scene_id)?;
    Ok(FetchPlan {
        run_id: run_id.to_string(),
        scene_id: scene_id.to_string(),
        command: fetch_command(store, run_id, scene_id),
        frames: recorded.frames,
        bytes: recorded.bytes + recorded.index_bytes,
    })
}

// -- the fetch -------------------------------------------------------------------------------

/// Runs one remote command for at most the given time and bytes.
pub type Run<'a> = &'a dyn Fn(&str, Duration, usize) -> Result<BulkOutput, BulkStop>;

/// Copies the scene's feature maps: runs the command the user confirmed (refused when it is
/// not exactly the plan's), checks everything it sent, then puts the folder in place. An
/// error leaves the local copy as it was.
pub fn fetch(
    run: Run,
    local_root: &Path,
    store: &str,
    run_id: &str,
    scene_id: &str,
    confirmed: &str,
) -> Result<FetchPlan, String> {
    let plan = plan(local_root, store, run_id, scene_id)?;
    if plan.command != confirmed {
        return Err("The command changed after it was shown, so nothing ran. Fetch the maps again.".to_string());
    }
    let recorded = recorded(local_root, run_id, scene_id)?;
    let headers = (recorded.frames * 2 + 3) * HEADER_BYTES;
    let limit = recorded.run_json.len() as u64 + recorded.index_bytes + recorded.bytes + headers;
    let output = run(&plan.command, FETCH_TIMEOUT, limit as usize).map_err(|stop| match stop {
        BulkStop::Over => format!("The cluster sent more than run.json lists for this scene. Nothing was kept. {AGAIN}"),
        BulkStop::Late => format!(
            "The feature maps did not arrive within {} minutes. Nothing was kept. Try again on a faster \
             connection. {BY_HAND}",
            FETCH_TIMEOUT.as_secs() / 60
        ),
        BulkStop::Failed(why) => format!("{why}. Nothing was kept. Try again."),
    })?;
    answered(&output, run_id, scene_id)?;
    let files = checked(&output.stdout, &recorded, run_id, scene_id)?;
    install(local_root, run_id, scene_id, &recorded.run_json, &files)?;
    Ok(plan)
}

/// The script's exit code, in words.
fn answered(output: &BulkOutput, run_id: &str, scene_id: &str) -> Result<(), String> {
    let said = output.stderr.trim();
    // The script's own line; a login banner may stand before it.
    let detail = said.lines().last().unwrap_or_default();
    Err(match output.code {
        Some(0) => return Ok(()),
        Some(3) => format!("Run {run_id} is no longer in its folder on the cluster ({detail}). The maps cannot be fetched."),
        Some(4) => format!(
            "Run {run_id} has no features folder for scene {scene_id} on the cluster any more ({detail}). Run the \
             scene again with --capture-features and --force to save the maps again."
        ),
        Some(5) => format!(
            "{detail} on the cluster is a link, and links are not followed. Nothing was kept. Put the file or \
             folder itself in the link's place there, then fetch the maps again."
        ),
        Some(6) => format!(
            "{detail} could not be read on the cluster (it is missing, you may not read it, or reading it failed). \
             Nothing was kept. Try again; if it fails again, run the scene again with --capture-features and --force \
             to save the maps again."
        ),
        _ if said.is_empty() => {
            "The connection to the cluster ended before the maps were here. Nothing was kept. Try again.".to_string()
        }
        _ => format!("Nothing was kept. {}", crate::ssh::classify_ssh_error(said)),
    })
}

/// The files of the answer by name, once every one of them is what `run.json` and the scene
/// index list, each listed file is there once, and nothing else is.
fn checked<'a>(
    data: &'a [u8],
    recorded: &Recorded,
    run_id: &str,
    scene_id: &str,
) -> Result<Vec<(&'a str, &'a [u8])>, String> {
    let broken = |why: &str| format!("The feature maps did not arrive whole ({why}). Nothing was kept. Try again.");
    let wrong = |why: String| {
        format!(
            "The feature maps on the cluster are not the ones the run recorded ({why}). Nothing was kept. Run the \
             scene again with --capture-features and --force to save them again."
        )
    };
    let folder = format!("{run_id}/{scene_id}/{FEATURES_DIR}/");
    let mut sent = read_stream(data, &broken)?.into_iter();
    match sent.next() {
        Some((path, bytes)) if path == format!("{run_id}/{RUN_FILE}") => {
            if bytes != recorded.run_json {
                return Err(format!(
                    "Run {run_id} changed on the cluster after it was opened here, so its maps may not belong to the \
                     boxes on screen. Nothing was kept. {AGAIN}"
                ));
            }
        }
        _ => return Err(broken("run.json did not come first")),
    }
    let index = match sent.next() {
        Some((path, bytes)) if path.strip_prefix(&folder) == Some(SCENE_INDEX) => bytes,
        _ => return Err(broken("the scene index did not come second")),
    };
    if index.len() as u64 != recorded.index_bytes || sha256_hex(index) != recorded.index_sha256 {
        return Err(wrong("the scene index is not the file run.json lists".to_string()));
    }
    let mut listed = listed_files(index, recorded, scene_id).map_err(wrong)?;
    let mut files = vec![(SCENE_INDEX, index)];
    let mut total = 0;
    for (path, bytes) in sent {
        let name = path.strip_prefix(&folder).unwrap_or(path);
        let Some(digest) = listed.remove(name) else {
            return Err(wrong(format!("{name:?} is not a file the scene index lists once")));
        };
        if sha256_hex(bytes) != digest {
            return Err(wrong(format!("{name} is not the file the scene index lists")));
        }
        total += bytes.len() as u64;
        files.push((name, bytes));
    }
    if !listed.is_empty() {
        return Err(broken("a listed file was not sent"));
    }
    if total != recorded.bytes {
        return Err(wrong("the files are not as large as run.json says".to_string()));
    }
    Ok(files)
}

/// The file names of a scene index with their SHA-256. Only the two names of a frame's own
/// time are taken, so no name can lead out of the folder. The format's version and the
/// frames' contents are for the server's reader, which checks them on every read.
fn listed_files(index: &[u8], recorded: &Recorded, scene_id: &str) -> Result<HashMap<String, String>, String> {
    let document: Value = serde_json::from_slice(index).map_err(|_| "the scene index is not JSON".to_string())?;
    if document["scene_id"].as_str() != Some(scene_id) {
        return Err("the scene index names another scene".to_string());
    }
    let frames = document["frames"].as_array().map(Vec::as_slice).unwrap_or_default();
    if frames.len() as u64 != recorded.frames {
        return Err("the scene index does not hold the frames run.json counts".to_string());
    }
    let mut listed = HashMap::new();
    for frame in frames {
        let time_us = frame["time_us"].as_u64().ok_or("a frame of the scene index has no time")?;
        for (key, digest, suffix) in [("index", "index_sha256", "json"), ("planes", "planes_sha256", "bin")] {
            let name = format!("{time_us}.features.{suffix}");
            if frame[key].as_str() != Some(name.as_str()) {
                return Err(format!("the frame at {time_us} does not name {name}"));
            }
            let digest = frame[digest].as_str().unwrap_or_default().to_string();
            if listed.insert(name, digest).is_some() {
                return Err(format!("the scene index lists the time {time_us} twice"));
            }
        }
    }
    Ok(listed)
}

/// Whether `path` is a folder of its own, not a link to one.
fn real_folder(path: &Path) -> bool {
    fs::symlink_metadata(path).is_ok_and(|meta| meta.is_dir())
}

/// Writes the files beside the run and renames the folder into place, over an earlier one.
fn install(
    local_root: &Path,
    run_id: &str,
    scene_id: &str,
    run_json: &[u8],
    files: &[(&str, &[u8])],
) -> Result<(), String> {
    let _held = local_runs();
    let run = local_root.join(run_id);
    let scene = run.join(scene_id);
    let target = scene.join(FEATURES_DIR);
    if !real_folder(&run) || !real_folder(&scene) || fs::read(run.join(RUN_FILE)).ok().as_deref() != Some(run_json) {
        return Err(format!("The copy of run {run_id} on this computer changed while its maps were on the way. {AGAIN}"));
    }
    let earlier = fs::symlink_metadata(&target).is_ok();
    if earlier && !real_folder(&target) {
        return Err(format!("The features folder of scene {scene_id} on this computer is a link or a file. {AGAIN}"));
    }
    let staging = local_root.join(format!(".{run_id}.features.partial"));
    let aside = local_root.join(format!(".{run_id}.features.old"));
    let unwritten = |error: std::io::Error| {
        let _ = fs::remove_dir_all(&staging);
        format!("The feature maps could not be written on this computer: {error}. Free some space, then try again.")
    };
    // Windows refuses to move a folder while a program, such as the viewer's server, reads a file in it.
    let unmoved = |error: std::io::Error| {
        let _ = fs::remove_dir_all(&staging);
        format!(
            "The feature maps could not be put in place on this computer, because a file there may be in use: \
             {error}. Turn Show feature maps off and on again, then fetch them again."
        )
    };
    // What a run of the app that ended early left behind.
    let _ = fs::remove_dir_all(&staging);
    let _ = fs::remove_dir_all(&aside);
    fs::create_dir(&staging).map_err(unwritten)?;
    for (name, bytes) in files {
        fs::write(staging.join(name), bytes).map_err(unwritten)?;
    }
    if earlier {
        fs::rename(&target, &aside).map_err(unmoved)?;
    }
    if let Err(error) = fs::rename(&staging, &target) {
        if earlier {
            let _ = fs::rename(&aside, &target);
        }
        return Err(unmoved(error));
    }
    let _ = fs::remove_dir_all(&aside);
    Ok(())
}

/// Moves a scene's fetched feature maps from the earlier copy of a run into the new one.
pub(crate) fn carry_over(earlier_scene: &Path, new_scene: &Path) {
    let maps = earlier_scene.join(FEATURES_DIR);
    if real_folder(earlier_scene) && real_folder(&maps) {
        // Without the move the scene only has to be fetched again.
        let _ = fs::rename(maps, new_scene.join(FEATURES_DIR));
    }
}

// -- where a copied run came from ------------------------------------------------------------

fn origin_file(local_root: &Path, run_id: &str) -> Result<PathBuf, String> {
    validate_run_folder(run_id)?;
    Ok(local_root.with_file_name(".run-stores").join(format!("{run_id}.json")))
}

/// Notes the prediction store a run was copied from, beside the predictions root.
pub fn remember_store(local_root: &Path, run_id: &str, store: &str) -> Result<(), String> {
    let path = origin_file(local_root, run_id)?;
    let folder = path.parent().unwrap_or(local_root);
    fs::create_dir_all(folder)
        .and_then(|()| fs::write(&path, serde_json::json!({ "store": store }).to_string()))
        .map_err(|error| format!("Could not note where run {run_id} is: {error}"))
}

/// The store [`remember_store`] noted; the caller checks it against the server's folders.
pub fn recalled_store(local_root: &Path, run_id: &str) -> Result<String, String> {
    // A run the user copied beside the app's by hand: Open predictions cannot open it.
    let noted = origin_file(local_root, run_id).map_err(|_| {
        format!(
            "Open predictions did not copy run {run_id}, so the app does not know where it is on the cluster. \
             To see its maps, copy the scene's features folder from the cluster into this copy of the run."
        )
    })?;
    fs::read(noted)
        .ok()
        .and_then(|bytes| serde_json::from_slice::<Value>(&bytes).ok())
        .and_then(|noted| noted["store"].as_str().map(str::to_string))
        .ok_or_else(|| format!("This computer does not know where run {run_id} is on the cluster. {AGAIN}"))
}

// -- the one fetch under way -----------------------------------------------------------------

#[derive(Debug, Clone, Copy, PartialEq, Eq, serde::Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Phase {
    Idle,
    /// The question waits in the main window.
    Asked,
    Copying,
    Done,
    Failed,
}

/// What the viewer's block shows about a scene's fetch.
#[derive(Debug, Clone, PartialEq, Eq, serde::Serialize)]
pub struct FetchState {
    pub phase: Phase,
    /// Why it failed and what to do; empty otherwise.
    pub message: String,
}

/// [`FetchState`] with whether a fetch is possible. When a cluster run is open and it is not,
/// `message` says why and what to do; it is empty for a run that did not come from a cluster.
#[derive(Debug, Clone, PartialEq, Eq, serde::Serialize)]
pub struct Standing {
    pub available: bool,
    #[serde(flatten)]
    pub state: FetchState,
}

struct Current {
    run_id: String,
    scene_id: String,
    state: FetchState,
}

/// The last fetch the viewer asked for. One at a time: a question replaces an earlier
/// question, and is refused while a copy runs.
#[derive(Default)]
pub struct FetchDesk {
    current: Mutex<Option<Current>>,
    /// The main window was hidden before the question brought it forward.
    main_was_hidden: AtomicBool,
}

impl Current {
    fn new(run_id: &str, scene_id: &str, phase: Phase, message: String) -> Self {
        let state = FetchState { phase, message };
        Self { run_id: run_id.to_string(), scene_id: scene_id.to_string(), state }
    }

    fn is(&self, run_id: &str, scene_id: &str) -> bool {
        self.run_id == run_id && self.scene_id == scene_id
    }
}

impl FetchDesk {
    fn held(&self) -> std::sync::MutexGuard<'_, Option<Current>> {
        self.current.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    pub fn of(&self, run_id: &str, scene_id: &str) -> FetchState {
        self.held()
            .as_ref()
            .filter(|current| current.is(run_id, scene_id))
            .map(|current| current.state.clone())
            .unwrap_or(FetchState { phase: Phase::Idle, message: String::new() })
    }

    /// `origin`: whether the open run's place on the cluster is known, with the reason when it
    /// is not; `None` when the open run did not come from a cluster.
    pub fn standing(&self, run_id: &str, scene_id: &str, origin: Option<Result<(), String>>) -> Standing {
        let mut state = self.of(run_id, scene_id);
        let available = matches!(origin, Some(Ok(())));
        // A copy under way knew its origin when it started and goes on.
        if state.phase != Phase::Copying {
            if let Some(Err(why)) = origin {
                state.message = why;
            }
        }
        Standing { available, state }
    }

    pub fn ask(&self, run_id: &str, scene_id: &str) -> Result<(), String> {
        let mut held = self.held();
        if let Some(current) = held.as_ref().filter(|current| current.state.phase == Phase::Copying) {
            return Err(format!(
                "The feature maps of scene {} are being fetched. Wait for them, then ask again.",
                current.scene_id
            ));
        }
        *held = Some(Current::new(run_id, scene_id, Phase::Asked, String::new()));
        Ok(())
    }

    /// The user confirmed: only the fetch that was asked for starts, and only once.
    pub fn start(&self, run_id: &str, scene_id: &str) -> Result<(), String> {
        let mut held = self.held();
        match held.as_mut() {
            Some(current) if current.is(run_id, scene_id) && current.state.phase == Phase::Asked => {
                current.state.phase = Phase::Copying;
                Ok(())
            }
            _ => Err("The viewer did not ask for these feature maps. Choose Fetch feature maps there.".to_string()),
        }
    }

    pub fn end(&self, run_id: &str, scene_id: &str, result: Result<(), String>) {
        let (phase, message) = match result {
            Ok(()) => (Phase::Done, String::new()),
            Err(message) => (Phase::Failed, message),
        };
        *self.held() = Some(Current::new(run_id, scene_id, phase, message));
    }

    /// The question was not answered with yes: cancelled (no `message`), or it could not be
    /// put. Changes nothing once the copy runs or has ended.
    pub fn dismiss(&self, run_id: &str, scene_id: &str, message: &str) {
        let mut held = self.held();
        if held.as_ref().is_some_and(|current| current.is(run_id, scene_id) && current.state.phase == Phase::Asked) {
            let phase = if message.is_empty() { Phase::Idle } else { Phase::Failed };
            *held = Some(Current::new(run_id, scene_id, phase, message.to_string()));
        }
    }

    /// The run was opened again, which is what most failures ask for: an earlier failure goes.
    pub fn reopened(&self, run_id: &str) {
        let mut held = self.held();
        if held.as_ref().is_some_and(|current| current.run_id == run_id && current.state.phase == Phase::Failed) {
            *held = None;
        }
    }

    /// The question brings the main window forward. Kept until the answer, also when a second
    /// question finds the window already shown by the first.
    pub fn main_comes_forward(&self, was_hidden: bool) {
        self.main_was_hidden.fetch_or(was_hidden, Ordering::SeqCst);
    }

    /// Takes the note: whether the main window goes back to being hidden. True once. Called for
    /// the answer, and by whatever else shows the window, which then stays.
    pub fn main_goes_back(&self) -> bool {
        self.main_was_hidden.swap(false, Ordering::SeqCst)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::run_predictions::{parse_copy, write_run, CopiedFile};
    use std::cell::RefCell;

    const RUN: &str = "plan-1790000000-aabbccddeeff";
    const SCENE: &str = "Town03-000";

    fn scratch(label: &str) -> PathBuf {
        let folder = std::env::temp_dir().join(format!("coperceive-feature-fetch-{label}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&folder);
        fs::create_dir_all(&folder).unwrap();
        folder
    }

    /// A run with `frames` samples of made-up maps for `scene`, as the capture store lays it
    /// out, in `<base>/store`, and the copy Open predictions makes of it, in `<base>/local`.
    fn stored(base: &Path, scene: &str, frames: u64) -> (String, PathBuf) {
        let run = base.join("store").join(RUN);
        let folder = run.join(scene).join(FEATURES_DIR);
        fs::create_dir_all(&folder).unwrap();
        let (mut listed, mut total) = (Vec::new(), 0);
        for step in 0..frames {
            let time_us = step * 100_000;
            let index = format!("{{\"time_us\": {time_us}}}").into_bytes();
            let planes: Vec<u8> = (0..200u32).map(|at| (at * 7 + step as u32) as u8).collect();
            fs::write(folder.join(format!("{time_us}.features.json")), &index).unwrap();
            fs::write(folder.join(format!("{time_us}.features.bin")), &planes).unwrap();
            total += index.len() + planes.len();
            listed.push(serde_json::json!({
                "time_us": time_us,
                "index": format!("{time_us}.features.json"),
                "index_sha256": sha256_hex(&index),
                "planes": format!("{time_us}.features.bin"),
                "planes_sha256": sha256_hex(&planes),
                "bytes": index.len() + planes.len(),
            }));
        }
        let index = serde_json::to_vec_pretty(&serde_json::json!({
            "format": "coperceive-feature-index", "format_version": 1, "scene_id": scene, "frames": listed,
        }))
        .unwrap();
        fs::write(folder.join(SCENE_INDEX), &index).unwrap();
        let run_json = serde_json::to_vec(&serde_json::json!({
            "run_id": RUN,
            "provenance": {"feature_capture": {"scenes": {scene: {
                "index": format!("{scene}/features/index.json"),
                "index_bytes": index.len(),
                "index_sha256": sha256_hex(&index),
                "frames": frames,
                "bytes": total,
                "status": "complete",
                "reason": null,
            }}}},
        }))
        .unwrap();
        fs::write(run.join(RUN_FILE), &run_json).unwrap();
        let local = base.join("mirror").join("local");
        write_run(&local, RUN, &opened(scene, &run_json)).unwrap();
        (base.join("store").to_string_lossy().into_owned(), local)
    }

    fn opened(scene: &str, run_json: &[u8]) -> Vec<CopiedFile> {
        vec![
            CopiedFile { path: RUN_FILE.to_string(), bytes: run_json.to_vec() },
            CopiedFile { path: format!("{scene}/boxes.parquet"), bytes: b"PAR1".to_vec() },
        ]
    }

    /// The remote command run by a shell of this computer, as the login shell would.
    #[cfg(unix)]
    fn shell(command: &str, timeout: Duration, limit: usize) -> Result<BulkOutput, BulkStop> {
        let args = vec!["-c".to_string(), command.to_string()];
        crate::run_predictions::run_bytes_bounded("sh", &args, timeout, limit)
    }

    #[cfg(unix)]
    fn fetched(store: &str, local: &Path, scene: &str) -> Result<FetchPlan, String> {
        fetch(&shell, local, store, RUN, scene, &fetch_command(store, RUN, scene))
    }

    /// Every file under `folder` by its relative path.
    fn tree(folder: &Path) -> Vec<(String, Vec<u8>)> {
        let mut found = Vec::new();
        let mut open = vec![folder.to_path_buf()];
        while let Some(next) = open.pop() {
            for entry in fs::read_dir(&next).unwrap() {
                let path = entry.unwrap().path();
                if real_folder(&path) {
                    open.push(path);
                } else {
                    let name = path.strip_prefix(folder).unwrap().to_string_lossy().into_owned();
                    found.push((name, fs::read(&path).unwrap()));
                }
            }
        }
        found.sort();
        found
    }

    #[test]
    #[cfg(unix)]
    fn a_fetch_copies_every_listed_file_byte_for_byte_and_nothing_else() {
        // Scene names the shell could misread are data to the script.
        for scene in [SCENE, "it's a \"scene\" $(touch pwned) `id` *", "-rf", "straße 1"] {
            let base = scratch("copies");
            let (store, local) = stored(&base, scene, 3);
            let source = base.join("store").join(RUN).join(scene).join(FEATURES_DIR);
            let wanted = tree(&source);
            // Left by an earlier job: not listed, so not sent.
            fs::write(source.join("900000.features.bin"), b"orphan").unwrap();
            fs::write(source.join("0.features.bin.part"), b"half").unwrap();
            let done = fetched(&store, &local, scene).unwrap();
            assert_eq!(done.frames, 3);
            assert_eq!(done.bytes, wanted.iter().map(|(_, bytes)| bytes.len() as u64).sum::<u64>());
            assert_eq!(tree(&local.join(RUN).join(scene).join(FEATURES_DIR)), wanted, "{scene}");
            // Nothing is left beside the run, and a second fetch replaces the first.
            fs::write(local.join(RUN).join(scene).join(FEATURES_DIR).join("stale"), b"x").unwrap();
            fetched(&store, &local, scene).unwrap();
            assert_eq!(tree(&local.join(RUN).join(scene).join(FEATURES_DIR)), wanted);
            assert_eq!(fs::read_dir(&local).unwrap().count(), 1);
            let _ = fs::remove_dir_all(&base);
        }
    }

    #[test]
    #[cfg(unix)]
    fn what_is_not_what_the_run_recorded_is_refused_and_the_local_copy_stays() {
        fn link(from: &Path, to: &Path) {
            std::os::unix::fs::symlink(from, to).unwrap();
        }
        /// Changes the run on the cluster, given the run's folder and the features folder.
        type Change = Box<dyn Fn(&Path, &Path)>;
        fn case(wanted: &'static str, change: impl Fn(&Path, &Path) + 'static) -> (&'static str, Change) {
            (wanted, Box::new(change))
        }
        let cases = [
            case("is not the file the scene index lists", |_, maps| {
                fs::write(maps.join("0.features.bin"), [1u8; 200]).unwrap();
            }),
            case("not the file run.json lists", |_, maps| {
                let index = fs::read_to_string(maps.join(SCENE_INDEX)).unwrap();
                fs::write(maps.join(SCENE_INDEX), index.replace("coperceive", "Coperceive")).unwrap();
            }),
            case("changed on the cluster after it was opened", |run, _| {
                fs::write(run.join(RUN_FILE), b"{}").unwrap();
            }),
            case("0/features/100000.features.json could not be read on the cluster", |_, maps| {
                fs::remove_file(maps.join("100000.features.json")).unwrap();
            }),
            case("no features folder", |_, maps| fs::remove_dir_all(maps).unwrap()),
            case("no longer in its folder", |run, _| fs::remove_dir_all(run).unwrap()),
            case("is a link, and links are not followed", |run, maps| {
                let real = run.join("real.bin");
                fs::rename(maps.join("0.features.bin"), &real).unwrap();
                link(&real, &maps.join("0.features.bin"));
            }),
            case("is a link, and links are not followed", |run, maps| {
                fs::rename(maps, run.join("real")).unwrap();
                link(&run.join("real"), maps);
            }),
            case("more than run.json lists", |_, maps| {
                fs::write(maps.join("0.features.bin"), vec![0u8; 100_000]).unwrap();
            }),
        ];
        for (wanted, change) in cases {
            let base = scratch("refused");
            let (store, local) = stored(&base, SCENE, 2);
            fetched(&store, &local, SCENE).unwrap();
            let before = tree(&local);
            let run = base.join("store").join(RUN);
            change(&run, &run.join(SCENE).join(FEATURES_DIR));
            let error = fetched(&store, &local, SCENE).unwrap_err();
            assert!(error.contains(wanted), "{wanted}: {error}");
            assert_eq!(tree(&local), before, "{wanted}");
            let _ = fs::remove_dir_all(&base);
        }
    }

    #[test]
    #[cfg(unix)]
    fn an_answer_with_another_name_or_cut_at_any_point_is_refused() {
        let base = scratch("answers");
        let (store, local) = stored(&base, SCENE, 2);
        let command = fetch_command(&store, RUN, SCENE);
        let whole = shell(&command, FETCH_TIMEOUT, 1 << 20).unwrap();
        assert_eq!(whole.code, Some(0), "{}", whole.stderr);
        let before = tree(&local);
        let answer = |stdout: Vec<u8>, code: Option<i32>| {
            let output = BulkOutput { code, stdout, stderr: String::new() };
            fetch(&|_: &str, _: Duration, _: usize| Ok(output.clone()), &local, &store, RUN, SCENE, &command)
        };
        // The connection ended early, with and without an exit code that says so.
        for cut in (0..whole.stdout.len()).step_by(97) {
            for code in [Some(0), None, Some(255)] {
                let error = answer(whole.stdout[..cut].to_vec(), code).unwrap_err();
                assert!(error.contains("Nothing was kept"), "{cut}: {error}");
            }
        }
        let body = &whole.stdout[..whole.stdout.len() - "END\n".len()];
        for name in ["notes.txt", "../../../run.json", "900000.features.bin", "0.features.bin", "/etc/hosts", ""] {
            let extra = format!("F 1 {RUN}/{SCENE}/features/{name}\nxEND\n");
            let error = answer([body, extra.as_bytes()].concat(), Some(0)).unwrap_err();
            assert!(error.contains("is not a file the scene index lists once"), "{name:?}: {error}");
        }
        let huge = format!("F {} {RUN}/x\nEND\n", usize::MAX);
        assert!(answer([body, huge.as_bytes()].concat(), Some(0)).unwrap_err().contains("shorter than"));
        for (stop, wanted) in [
            (BulkStop::Over, "more than run.json lists"),
            (BulkStop::Late, "within 5 minutes"),
            (BulkStop::Failed("Could not run ssh: no such file".to_string()), "Could not run ssh"),
        ] {
            let error = fetch(&|_: &str, _: Duration, _: usize| Err(stop.clone()), &local, &store, RUN, SCENE, &command)
                .unwrap_err();
            assert!(error.contains(wanted) && error.contains("Nothing was kept"), "{error}");
        }
        assert_eq!(tree(&local), before);
        answer(whole.stdout.clone(), Some(0)).unwrap();
        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    #[cfg(unix)]
    fn a_file_the_cluster_stops_reading_part_way_is_named_with_what_to_do() {
        use std::os::unix::fs::PermissionsExt;
        let base = scratch("read-error");
        let (store, local) = stored(&base, SCENE, 1);
        let before = tree(&local);
        // A `cat` that sends a part, then fails with a message of its own.
        let tools = base.join("tools");
        fs::create_dir_all(&tools).unwrap();
        fs::write(tools.join("cat"), "#!/bin/sh\nprintf half\necho 'cat: Input/output error' >&2\nexit 1\n").unwrap();
        fs::set_permissions(tools.join("cat"), fs::Permissions::from_mode(0o700)).unwrap();
        let run = |command: &str, timeout: Duration, limit: usize| {
            let tools = shell_quote(&tools.to_string_lossy());
            shell(&format!("PATH={tools}:\"$PATH\"; export PATH; {command}"), timeout, limit)
        };
        let error = fetch(&run, &local, &store, RUN, SCENE, &fetch_command(&store, RUN, SCENE)).unwrap_err();
        assert!(error.starts_with(&format!("{RUN}/run.json could not be read on the cluster (")), "{error}");
        assert!(error.contains("Nothing was kept. Try again"), "{error}");
        assert_eq!(tree(&local), before);
        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    #[cfg(unix)]
    fn maps_that_cannot_be_replaced_are_not_blamed_on_a_full_disk() {
        let base = scratch("unmoved");
        let (store, local) = stored(&base, SCENE, 1);
        fetched(&store, &local, SCENE).unwrap();
        let before = tree(&local.join(RUN));
        // A file where the earlier folder has to go: the rename fails, as it does for a folder in use.
        let blocker = local.join(format!(".{RUN}.features.old"));
        fs::write(&blocker, b"x").unwrap();
        let error = fetched(&store, &local, SCENE).unwrap_err();
        assert!(error.contains("a file there may be in use") && error.contains("off and on again"), "{error}");
        assert!(!error.contains("space"), "{error}");
        assert_eq!(tree(&local.join(RUN)), before);
        assert_eq!(fs::read_dir(&local).unwrap().count(), 2, "the run and the blocking file");
        // A folder that cannot be written is another matter.
        fs::remove_file(&blocker).unwrap();
        fs::write(local.join(format!(".{RUN}.features.partial")), b"x").unwrap();
        assert!(fetched(&store, &local, SCENE).unwrap_err().contains("Free some space"));
        assert_eq!(tree(&local.join(RUN)), before);
        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn an_index_can_only_name_the_two_files_of_each_time() {
        let recorded = |frames| Recorded {
            run_json: Vec::new(),
            frames,
            bytes: 0,
            index_bytes: 0,
            index_sha256: String::new(),
        };
        let frame = |time: u64, index: &str| {
            serde_json::json!({"time_us": time, "index": index, "index_sha256": "a", "planes": format!("{time}.features.bin"), "planes_sha256": "b"})
        };
        let listed = |scene: &str, frames: Vec<Value>| {
            let count = frames.len() as u64;
            let index = serde_json::json!({"scene_id": scene, "frames": frames}).to_string();
            listed_files(index.as_bytes(), &recorded(count), SCENE)
        };
        assert_eq!(listed(SCENE, vec![frame(5, "5.features.json")]).unwrap().len(), 2);
        for name in ["../5.features.json", "5.features.json/x", "05.features.json", "6.features.json", "index.json"] {
            assert!(listed(SCENE, vec![frame(5, name)]).unwrap_err().contains("does not name"), "{name}");
        }
        assert!(listed("other", vec![]).unwrap_err().contains("another scene"));
        let twice = vec![frame(5, "5.features.json"), frame(5, "5.features.json")];
        assert!(listed(SCENE, twice).unwrap_err().contains("twice"));
    }

    #[test]
    fn a_plan_runs_nothing_and_refuses_what_is_too_large_or_not_there() {
        let base = scratch("plan");
        let (store, local) = stored(&base, SCENE, 2);
        let ready = plan(&local, &store, RUN, SCENE).unwrap();
        assert_eq!(ready.frames, 2);
        assert_eq!(ready.command, fetch_command(&store, RUN, SCENE));
        assert!(ready.command.starts_with(&format!("sh -c '{FETCH_MARKER}\n")));
        assert!(plan(&local, &store, RUN, "Town03-001").unwrap_err().contains("saved no feature maps"));
        for scene in ["", "..", "a/b", "a\nb"] {
            assert!(plan(&local, &store, RUN, scene).is_err(), "{scene:?}");
        }
        assert!(plan(&local, &store, "../run", SCENE).is_err());
        // Another command than the one shown: refused, and nothing runs.
        let ran = RefCell::new(0);
        let run = |_: &str, _: Duration, _: usize| -> Result<BulkOutput, BulkStop> {
            *ran.borrow_mut() += 1;
            Err(BulkStop::Late)
        };
        let error = fetch(&run, &local, &store, RUN, SCENE, "sh -c true").unwrap_err();
        assert!(error.contains("changed after it was shown"), "{error}");
        let path = local.join(RUN).join(RUN_FILE);
        let listed: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
        for (key, value) in [("bytes", FETCH_LIMIT_BYTES), ("frames", MAX_FRAMES + 1), ("index_bytes", 1 << 27)] {
            let mut larger = listed.clone();
            larger["provenance"]["feature_capture"]["scenes"][SCENE][key] = value.into();
            fs::write(&path, larger.to_string()).unwrap();
            let error = fetch(&run, &local, &store, RUN, SCENE, &ready.command).unwrap_err();
            assert!(error.contains("the app fetches at most 512.0 MiB") && error.contains("by hand"), "{error}");
        }
        assert_eq!(*ran.borrow(), 0);
        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    #[cfg(unix)]
    fn nothing_is_written_through_a_link_on_this_computer() {
        let base = scratch("local-links");
        let (store, local) = stored(&base, SCENE, 1);
        let outside = base.join("outside");
        fs::create_dir_all(&outside).unwrap();
        let scene = local.join(RUN).join(SCENE);
        std::os::unix::fs::symlink(&outside, scene.join(FEATURES_DIR)).unwrap();
        assert!(fetched(&store, &local, SCENE).unwrap_err().contains("is a link or a file"));
        fs::remove_file(scene.join(FEATURES_DIR)).unwrap();
        fs::remove_dir_all(&scene).unwrap();
        std::os::unix::fs::symlink(&outside, &scene).unwrap();
        assert!(fetched(&store, &local, SCENE).unwrap_err().contains("on this computer changed"));
        assert_eq!(fs::read_dir(&outside).unwrap().count(), 0);
        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    #[cfg(unix)]
    fn opening_the_same_run_again_keeps_its_maps_and_a_changed_run_drops_them() {
        let base = scratch("carry");
        let (store, local) = stored(&base, SCENE, 1);
        fetched(&store, &local, SCENE).unwrap();
        let maps = local.join(RUN).join(SCENE).join(FEATURES_DIR);
        let before = tree(&maps);
        let run_json = fs::read(local.join(RUN).join(RUN_FILE)).unwrap();
        write_run(&local, RUN, &opened(SCENE, &run_json)).unwrap();
        assert_eq!(tree(&maps), before);
        // The report and the capsule can change while run.json stays the same: each copy has the
        // cluster's, or none, and the maps stay.
        let documents = ["contribution.json", "capsule.json"];
        for written in [Some("first"), Some("second"), None] {
            let mut files = opened(SCENE, &run_json);
            for name in documents.iter().filter(|_| written.is_some()) {
                files.push(CopiedFile { path: name.to_string(), bytes: written.unwrap_or_default().into() });
            }
            write_run(&local, RUN, &files).unwrap();
            for name in documents {
                let here = fs::read_to_string(local.join(RUN).join(name)).ok();
                assert_eq!(here.as_deref(), written, "{name}");
            }
            assert_eq!(tree(&maps), before, "{written:?}");
        }
        write_run(&local, RUN, &opened(SCENE, b"{}")).unwrap();
        assert!(!maps.exists());
        // The predictions copy itself still takes no feature file.
        let sent = format!("F 2 {RUN}/run.json\n{{}}F 1 {RUN}/{SCENE}/features/index.json\nxEND\n");
        assert!(parse_copy(sent.as_bytes(), RUN).unwrap_err().contains("does not read"));
        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn a_copied_runs_store_is_noted_beside_the_runs() {
        let base = scratch("origin");
        let local = base.join("predictions");
        assert!(recalled_store(&local, RUN).unwrap_err().contains("Open predictions"));
        remember_store(&local, RUN, "/data/results/runs/x").unwrap();
        assert_eq!(recalled_store(&local, RUN).unwrap(), "/data/results/runs/x");
        assert!(!local.exists(), "nothing among the runs the viewer lists");
        assert!(remember_store(&local, "../x", "/s").is_err());
        // Not a run the app opens: no advice to open it, and nothing about plan ids.
        let by_hand = recalled_store(&local, &format!("{RUN}-without-car-2")).unwrap_err();
        assert!(by_hand.contains("copy the scene's features folder"), "{by_hand}");
        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn one_fetch_at_a_time_and_only_the_one_that_was_asked_for() {
        let desk = FetchDesk::default();
        let phase = |scene: &str| desk.of(RUN, scene).phase;
        assert!(desk.start(RUN, SCENE).is_err(), "nobody asked");
        desk.ask(RUN, SCENE).unwrap();
        desk.dismiss(RUN, SCENE, "");
        assert_eq!(phase(SCENE), Phase::Idle);
        assert!(desk.start(RUN, SCENE).is_err(), "cancelled");
        desk.ask(RUN, SCENE).unwrap();
        assert!(desk.start(RUN, "other").is_err());
        desk.start(RUN, SCENE).unwrap();
        assert!(desk.start(RUN, SCENE).is_err(), "confirmed twice");
        assert!(desk.ask(RUN, "other").unwrap_err().contains(SCENE));
        desk.dismiss(RUN, SCENE, "too late");
        desk.reopened(RUN);
        assert_eq!((phase(SCENE), phase("other")), (Phase::Copying, Phase::Idle));
        desk.end(RUN, SCENE, Err("no".to_string()));
        desk.reopened("another run");
        assert_eq!(desk.of(RUN, SCENE), FetchState { phase: Phase::Failed, message: "no".to_string() });
        desk.reopened(RUN);
        assert_eq!(desk.of(RUN, SCENE), FetchState { phase: Phase::Idle, message: String::new() });
        desk.ask(RUN, SCENE).unwrap();
        desk.start(RUN, SCENE).unwrap();
        desk.end(RUN, SCENE, Ok(()));
        let done = serde_json::to_value(desk.of(RUN, SCENE)).unwrap();
        assert_eq!(done, serde_json::json!({"phase": "done", "message": ""}));
    }

    #[test]
    fn a_question_or_a_cancel_from_another_thread_never_replaces_a_running_copy() {
        let desk = FetchDesk::default();
        let over = AtomicBool::new(false);
        let mut replaced = 0;
        std::thread::scope(|threads| {
            threads.spawn(|| {
                while !over.load(Ordering::SeqCst) {
                    for _ in 0..8 {
                        let _ = desk.ask(RUN, SCENE);
                    }
                    desk.dismiss(RUN, SCENE, "");
                }
            });
            for _ in 0..2_000 {
                while desk.start(RUN, SCENE).is_err() {
                    std::thread::yield_now();
                }
                for _ in 0..20 {
                    replaced += usize::from(desk.of(RUN, SCENE).phase != Phase::Copying);
                }
                desk.end(RUN, SCENE, Ok(()));
            }
            over.store(true, Ordering::SeqCst);
        });
        assert_eq!(replaced, 0);
    }

    #[test]
    fn a_cluster_run_that_cannot_be_fetched_says_why() {
        let desk = FetchDesk::default();
        let why = || Some(Err("Add the server again.".to_string()));
        let shown = |origin| serde_json::to_value(desk.standing(RUN, SCENE, origin)).unwrap();
        let answer = |available: bool, phase: &str, message: &str| {
            serde_json::json!({"available": available, "phase": phase, "message": message})
        };
        assert_eq!(shown(Some(Ok(()))), answer(true, "idle", ""));
        assert_eq!(shown(None), answer(false, "idle", ""), "not a cluster's run");
        assert_eq!(shown(why()), answer(false, "idle", "Add the server again."));
        desk.ask(RUN, SCENE).unwrap();
        desk.start(RUN, SCENE).unwrap();
        assert_eq!(shown(why()), answer(false, "copying", ""), "the copy goes on");
        desk.end(RUN, SCENE, Err("no".to_string()));
        assert_eq!(shown(Some(Ok(()))), answer(true, "failed", "no"));
        assert_eq!(shown(why()), answer(false, "failed", "Add the server again."));
    }

    #[test]
    fn the_main_window_is_hidden_again_only_when_the_question_showed_it() {
        let desk = FetchDesk::default();
        desk.main_comes_forward(false);
        assert!(!desk.main_goes_back(), "it was there before");
        desk.main_comes_forward(true);
        desk.main_comes_forward(false); // asked again: the first question had shown it
        assert!(desk.main_goes_back());
        assert!(!desk.main_goes_back(), "once");
    }

    /// A unit test has no windows, so this reads how the shell calls the desk: whatever else
    /// shows the main window (the menu, the Library, a Fault studio job, a shared link, a notification) keeps it.
    #[test]
    fn a_main_window_shown_for_another_reason_is_not_hidden_by_the_answer() {
        let part = |source: &str, start: &str| {
            let source = source.replace("\r\n", "\n");
            let from = source.split_once(start).unwrap_or_else(|| panic!("{start}")).1.to_string();
            from.split_once("\n}\n").unwrap().0.to_string()
        };
        let at = |body: &str, what: &str| body.find(what).unwrap_or_else(|| panic!("{what}"));
        let shell = include_str!("main.rs");
        assert!(part(shell, "fn main_window_stays(").contains("feature_fetch.main_goes_back()"));
        let show = part(shell, "fn show_main_window(");
        assert!(at(&show, "main_window_stays(main)") < at(&show, "main.show()"));
        let present = part(shell, "fn present_main_window(");
        assert!(at(&present, "main_window_stays(main)") < at(&present, "raise_main_window(main)"));
        // Nothing shows it past these: one call in each of the two functions that show it, and
        // the only user of the one that does not keep it is the question.
        assert!(part(shell, "fn raise_main_window(").contains("main.show()"));
        assert_eq!(shell.matches("main.show()").count(), 2);
        assert_eq!(shell.matches("raise_main_window(").count(), 2);
        let ask = part(include_str!("feature_fetch_commands.rs"), "planned(state, run_id, scene_id)?;");
        assert!(at(&ask, "main_comes_forward(!shown)") < at(&ask, "raise_main_window(&main)"));
        assert!(ask.contains("feature_fetch.main_goes_back(); // no question"));
        let commands = include_str!("feature_fetch_commands.rs");
        let answer = part(commands, "fn show_viewer(");
        assert!(answer.contains("let hide_main = state.feature_fetch.main_goes_back();"));
        assert!(answer.contains("filter(|_| shown && hide_main)"));
        assert_eq!(commands.matches("raise_main_window(").count(), 1);
        assert_eq!(commands.matches(".show()").count(), 1, "the viewer's");
        assert!(!shell.contains("main_window.show()"));
    }
}

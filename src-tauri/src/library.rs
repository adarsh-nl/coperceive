// SPDX-License-Identifier: Apache-2.0
//! Library management and dataset storage.
//!
//! Provides volume free-space querying, scene metadata discovery,
//! and library relocation functions for the Coperceive desktop app.

use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::Path;
#[cfg(target_os = "macos")]
use std::path::PathBuf;
use serde::{Deserialize, Serialize};

use crate::state::ValidationRecord;

/// Storage metrics for the dataset library location.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct StorageStats {
    pub library_root: String,
    pub is_configured: bool,
    pub free_bytes: u64,
    pub used_bytes: u64,
    pub total_bytes: u64,
    pub volume_name: String,
    pub scene_count: usize,
}

/// One agent of a library scene, from its manifest.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct LibraryAgent {
    pub agent_id: String,
    pub agent_type: String,
    pub display_name: Option<String>,
    pub cameras: usize,
    pub lidars: usize,
}

/// Samples, start and end time recorded in `COMPLETE.json`: duration (one
/// sample gap past the last start, as the viewer counts it) and the rate.
/// Ingest writes `sample_count`; older files have `samples` (a count, or the
/// list of sample ids) or `frames` (a list).
fn recorded_timing(complete: &serde_json::Value) -> (Option<usize>, Option<f64>, Option<f64>) {
    let samples = match complete
        .get("sample_count")
        .or_else(|| complete.get("samples"))
        .or_else(|| complete.get("frames"))
    {
        Some(serde_json::Value::Number(n)) => n.as_u64().map(|n| n as usize),
        Some(serde_json::Value::Array(items)) => Some(items.len()),
        _ => None,
    };
    let start = complete.get("start_time_us").and_then(serde_json::Value::as_i64);
    let end = complete.get("end_time_us").and_then(serde_json::Value::as_i64);
    match (samples, start, end) {
        (Some(n), Some(start), Some(end)) if n >= 2 && end > start => {
            let span_s = (end - start) as f64 / 1e6;
            let gap_s = span_s / (n - 1) as f64;
            (Some(n), Some(span_s + gap_s), Some(1.0 / gap_s))
        }
        (samples, _, _) => (samples, None, None),
    }
}

/// The same from a fresh validation record (frames per agent and the time
/// range of the `coperceive validate` report), when `COMPLETE.json` has none.
pub fn validated_timing(
    scene_dir: &Path,
    cache: &HashMap<String, ValidationRecord>,
) -> (Option<usize>, Option<f64>, Option<f64>) {
    let key = scene_dir.to_string_lossy();
    let Some(record) = cache.get(key.as_ref()) else {
        return (None, None, None);
    };
    if Some(record.manifest_mtime_ms) != manifest_mtime_ms(scene_dir) {
        return (None, None, None);
    }
    let complete = serde_json::json!({
        "sample_count": record.frames,
        "start_time_us": record.time_range_us.map(|range| range.0),
        "end_time_us": record.time_range_us.map(|range| range.1),
    });
    recorded_timing(&complete)
}

/// Metadata and validation state of a scene stored in the library.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct LibrarySceneInfo {
    pub scene_id: String,
    pub path: String,
    pub dataset: String,
    pub town: Option<String>,
    /// From `COMPLETE.json` when it records the time range; never a default.
    pub duration_s: Option<f64>,
    /// Samples per agent, from `COMPLETE.json`; None when it does not say.
    pub sample_count: Option<usize>,
    /// Sample rate, when `COMPLETE.json` records the range and the count.
    #[serde(default)]
    pub rate_hz: Option<f64>,
    pub agent_count: usize,
    /// Each agent with its type and how many cameras and LiDARs it carries.
    #[serde(default)]
    pub agents: Vec<LibraryAgent>,
    pub sensor_modalities: Vec<String>,
    pub size_bytes: u64,
    /// "full" (original images), "preview" (compressed 640px JPEG), or "none" (no camera data)
    pub has_images: String,
    /// A 640 px preview was written at import time (`thumbnail.jpg`).
    #[serde(default)]
    pub has_thumbnail: bool,
    /// The scene's agreed `map_name` (e.g. `Carla/Maps/Town03`), if any.
    #[serde(default)]
    pub map_name: Option<String>,
    pub has_map: bool,
    pub is_valid: Option<bool>,
}

#[cfg(unix)]
pub fn get_disk_space(path: &Path) -> (u64, u64) {
    use std::ffi::CString;
    use std::os::unix::ffi::OsStrExt;

    // Use path if exists, or its closest existing ancestor
    let mut check = path.to_path_buf();
    while !check.exists() {
        if let Some(parent) = check.parent() {
            check = parent.to_path_buf();
        } else {
            break;
        }
    }

    let c_path = match CString::new(check.as_os_str().as_bytes()) {
        Ok(p) => p,
        Err(_) => return (0, 0),
    };

    unsafe {
        let mut stat: libc::statvfs = std::mem::zeroed();
        if libc::statvfs(c_path.as_ptr(), &mut stat) == 0 {
            let free = (stat.f_bavail as u64).saturating_mul(stat.f_frsize as u64);
            let total = (stat.f_blocks as u64).saturating_mul(stat.f_frsize as u64);
            (free, total)
        } else {
            (0, 0)
        }
    }
}

#[cfg(not(unix))]
pub fn get_disk_space(_path: &Path) -> (u64, u64) {
    (0, 0)
}

/// Recursively sums the byte size of all files under a directory.
pub fn calculate_directory_size(path: &Path) -> u64 {
    let mut total: u64 = 0;
    if let Ok(entries) = fs::read_dir(path) {
        for entry in entries.flatten() {
            let p = entry.path();
            if p.is_symlink() {
                // Do not follow symlinks outside scene directory
                continue;
            }
            if p.is_dir() {
                total = total.saturating_add(calculate_directory_size(&p));
            } else if let Ok(meta) = p.metadata() {
                total = total.saturating_add(meta.len());
            }
        }
    }
    total
}

/// Discovers volume name (e.g. "Macintosh HD" or mount point).
pub fn get_volume_name(path: &Path) -> String {
    let path_str = path.to_string_lossy();
    if path_str.starts_with("/Volumes/") {
        let parts: Vec<&str> = path_str.split('/').collect();
        if parts.len() >= 3 && !parts[2].is_empty() {
            return parts[2].to_string();
        }
    }
    if cfg!(target_os = "macos") {
        "Macintosh HD".to_string()
    } else {
        "System Volume".to_string()
    }
}

/// Queries storage metrics for the library.
pub fn get_storage_stats(library_root: &Path, is_configured: bool) -> StorageStats {
    let (free_bytes, total_bytes) = get_disk_space(library_root);
    let used_bytes = if library_root.exists() {
        calculate_directory_size(library_root)
    } else {
        0
    };
    let volume_name = get_volume_name(library_root);

    StorageStats {
        library_root: library_root.to_string_lossy().into_owned(),
        is_configured,
        free_bytes,
        used_bytes,
        total_bytes,
        volume_name,
        scene_count: scan_library_scenes(library_root).len(),
    }
}

/// Scans the library root for valid scenes, without a validation cache.
/// Skips any `.partial` folders (which are in-progress downloads or imports).
pub fn scan_library_scenes(library_root: &Path) -> Vec<LibrarySceneInfo> {
    scan_library_scenes_with_cache(library_root, &HashMap::new())
}

/// Scans the library root and fills `is_valid` from a fresh validation cache.
pub fn scan_library_scenes_with_cache(
    library_root: &Path,
    cache: &HashMap<String, ValidationRecord>,
) -> Vec<LibrarySceneInfo> {
    let mut scenes = Vec::new();
    if !library_root.exists() || !library_root.is_dir() {
        return scenes;
    }

    let entries = match fs::read_dir(library_root) {
        Ok(e) => e,
        Err(_) => return scenes,
    };

    for entry in entries.flatten() {
        let p = entry.path();
        let file_name = match p.file_name().and_then(|n| n.to_str()) {
            Some(name) => name,
            None => continue,
        };

        // Skip in-progress downloads and imports (.partial)
        if file_name.ends_with(".partial") || file_name.starts_with('.') {
            continue;
        }

        if p.is_dir() {
            // Check if this directory directly is a scene (contains manifest.json and COMPLETE.json)
            if p.join("manifest.json").exists() && p.join("COMPLETE.json").exists() {
                if let Some(info) = parse_scene_info_with_cache(&p, cache, library_root) {
                    scenes.push(info);
                }
            } else {
                // Check if it's a dataset subfolder containing scenes
                if let Ok(sub_entries) = fs::read_dir(&p) {
                    for sub in sub_entries.flatten() {
                        let sub_p = sub.path();
                        let sub_name = sub_p.file_name().and_then(|n| n.to_str()).unwrap_or("");
                        if sub_name.ends_with(".partial") || sub_name.starts_with('.') {
                            continue;
                        }
                        if sub_p.is_dir() && sub_p.join("manifest.json").exists() && sub_p.join("COMPLETE.json").exists() {
                            if let Some(info) = parse_scene_info_with_cache(&sub_p, cache, library_root) {
                                scenes.push(info);
                            }
                        }
                    }
                }
            }
        }
    }

    scenes.sort_by(|a, b| a.scene_id.cmp(&b.scene_id));
    scenes
}

pub fn parse_scene_info_with_cache(
    scene_dir: &Path,
    cache: &HashMap<String, ValidationRecord>,
    library_root: &Path,
) -> Option<LibrarySceneInfo> {
    let manifest_path = scene_dir.join("manifest.json");
    let content = fs::read_to_string(&manifest_path).ok()?;
    let manifest: serde_json::Value = serde_json::from_str(&content).ok()?;

    let scene_id = manifest
        .get("scene_id")
        .and_then(|s| s.as_str())
        .map(|s| s.to_string())
        .unwrap_or_else(|| {
            scene_dir.file_name().and_then(|n| n.to_str()).unwrap_or("scene").to_string()
        });

    // Infer dataset from manifest, COMPLETE.json, or parent folder
    let dataset = scene_dir
        .parent()
        .and_then(|p| p.file_name())
        .and_then(|n| n.to_str())
        .filter(|&name| name != "coperceive-data" && !name.is_empty())
        .map(|s| s.to_string())
        .unwrap_or_else(|| "Griffin".to_string());

    let mut town = None;
    let mut map_name: Option<String> = None;
    let mut agent_count = 0;
    let mut disagreeing_map = false;
    if let Some(agents) = manifest.get("agents").and_then(|a| a.as_array()) {
        agent_count = agents.len();
        for agent in agents {
            if let Some(name) = agent.pointer("/platform/map_name").and_then(|m| m.as_str()) {
                if name.is_empty() {
                    continue;
                }
                if let Some(existing) = &map_name {
                    if existing != name {
                        disagreeing_map = true;
                    }
                } else {
                    map_name = Some(name.to_string());
                    town = name.split('/').last().map(str::to_string);
                }
            }
        }
    }
    if disagreeing_map {
        map_name = None;
        town = None;
    }

    let mut modalities = HashSet::new();
    let mut agents: Vec<LibraryAgent> = manifest
        .get("agents")
        .and_then(|a| a.as_array())
        .map(|list| {
            list.iter()
                .filter_map(|agent| {
                    Some(LibraryAgent {
                        agent_id: agent.get("agent_id")?.as_str()?.to_string(),
                        agent_type: agent
                            .get("agent_type")
                            .and_then(|v| v.as_str())
                            .unwrap_or("agent")
                            .to_string(),
                        display_name: agent
                            .get("display_name")
                            .and_then(|v| v.as_str())
                            .map(str::to_string),
                        cameras: 0,
                        lidars: 0,
                    })
                })
                .collect()
        })
        .unwrap_or_default();
    if let Some(sensors) = manifest.get("sensors").and_then(|s| s.as_array()) {
        for sensor in sensors {
            let modality = sensor.get("modality").and_then(|m| m.as_str());
            if let Some(m) = modality {
                modalities.insert(m.to_string());
            }
            let owner = sensor.get("agent_id").and_then(|a| a.as_str());
            if let Some(agent) = agents.iter_mut().find(|agent| Some(agent.agent_id.as_str()) == owner) {
                match modality {
                    Some("camera") => agent.cameras += 1,
                    Some("lidar") => agent.lidars += 1,
                    _ => {}
                }
            }
        }
    }
    let complete: serde_json::Value = fs::read_to_string(scene_dir.join("COMPLETE.json"))
        .ok()
        .and_then(|text| serde_json::from_str(&text).ok())
        .unwrap_or(serde_json::Value::Null);
    let (sample_count, duration_s, rate_hz) = match recorded_timing(&complete) {
        (_, None, _) => {
            let validated = validated_timing(scene_dir, cache);
            if validated.1.is_some() { validated } else { recorded_timing(&complete) }
        }
        recorded => recorded,
    };
    let mut sensor_modalities: Vec<String> = modalities.into_iter().collect();
    sensor_modalities.sort();

    let has_map = scene_dir.join("map.geojson").exists()
        || scene_dir.join("map_lines.json").exists()
        || scene_dir.join("map").exists()
        || map_name
            .as_deref()
            .and_then(map_slug)
            .map(|slug| library_root.join("maps").join(slug).join("manifest.json").is_file())
            .unwrap_or(false);

    // Check images
    let has_images = if scene_dir.join("images.parquet").exists() || scene_dir.join("images").is_dir() {
        // Inspect if preview or full
        if let Ok(meta_str) = fs::read_to_string(scene_dir.join("IMPORT.json")) {
            if meta_str.contains("\"preview\"") {
                "preview".to_string()
            } else {
                "full".to_string()
            }
        } else {
            "full".to_string()
        }
    } else {
        "none".to_string()
    };

    let size_bytes = calculate_directory_size(scene_dir);
    let has_thumbnail = scene_dir.join("thumbnail.jpg").is_file();

    Some(LibrarySceneInfo {
        scene_id,
        path: scene_dir.to_string_lossy().into_owned(),
        dataset,
        town,
        duration_s,
        sample_count,
        rate_hz,
        agent_count,
        agents,
        sensor_modalities,
        size_bytes,
        has_images,
        has_thumbnail,
        map_name,
        has_map,
        is_valid: cached_validation(scene_dir, cache),
    })
}

/// What Open Folder shows about a folder before opening it ("Folder check").
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct FolderCheck {
    pub path: String,
    /// "scene" (the folder is a scene), "library" (the app's library root),
    /// "folder" (holds scenes), or "none" (missing, not a folder, no scenes).
    pub kind: String,
    pub scene_ids: Vec<String>,
    pub modalities: Vec<String>,
    pub has_map: bool,
    pub size_bytes: u64,
    /// The folder is the library or inside it.
    pub in_library: bool,
    /// Why it cannot be opened, when it cannot.
    pub problem: Option<String>,
}

/// Inspect a folder the way Open Folder would open it, reading only manifests.
pub fn inspect_folder(path: &Path, library_root: Option<&Path>) -> FolderCheck {
    let display = path.to_string_lossy().into_owned();
    let in_library = library_root
        .and_then(|root| {
            let root = fs::canonicalize(root).ok()?;
            Some(fs::canonicalize(path).ok()?.starts_with(root))
        })
        .unwrap_or(false);
    let none = |problem: String| FolderCheck {
        path: display.clone(),
        kind: "none".to_string(),
        scene_ids: Vec::new(),
        modalities: Vec::new(),
        has_map: false,
        size_bytes: 0,
        in_library,
        problem: Some(problem),
    };
    if let Err(problem) = crate::state::validate_dataset_root(path) {
        return none(problem);
    }
    let root = library_root.unwrap_or(path);
    let is_scene = path.join("manifest.json").is_file() && path.join("COMPLETE.json").is_file();
    let scenes = if is_scene {
        parse_scene_info_with_cache(path, &HashMap::new(), root).into_iter().collect()
    } else {
        scan_library_scenes(path)
    };
    let mut modalities: Vec<String> = scenes
        .iter()
        .flat_map(|scene| scene.sensor_modalities.iter().cloned())
        .collect::<HashSet<_>>()
        .into_iter()
        .collect();
    modalities.sort();
    let is_library = library_root
        .and_then(|root| Some(fs::canonicalize(root).ok()? == fs::canonicalize(path).ok()?))
        .unwrap_or(false);
    FolderCheck {
        path: display,
        kind: if is_scene { "scene" } else if is_library { "library" } else { "folder" }.to_string(),
        scene_ids: scenes.iter().map(|scene| scene.scene_id.clone()).collect(),
        has_map: scenes.iter().any(|scene| scene.has_map),
        size_bytes: scenes.iter().map(|scene| scene.size_bytes).sum(),
        modalities,
        in_library,
        problem: None,
    }
}

/// The scene's agreed `platform.map_name`, if every agent that sets one agrees.
pub fn scene_map_name(scene_dir: &Path) -> Option<String> {
    let manifest: serde_json::Value =
        serde_json::from_str(&fs::read_to_string(scene_dir.join("manifest.json")).ok()?).ok()?;
    let mut found: Option<String> = None;
    for agent in manifest.get("agents")?.as_array()? {
        let Some(name) = agent.pointer("/platform/map_name").and_then(|value| value.as_str()) else {
            continue;
        };
        if name.is_empty() {
            continue;
        }
        match &found {
            Some(existing) if existing != name => return None,
            None => found = Some(name.to_string()),
            _ => {}
        }
    }
    found
}

/// The last path segment of a map name, with the same rules as the Python store.
pub fn map_slug(map_name: &str) -> Option<String> {
    let slug = map_name.trim().split('/').last().unwrap_or("");
    if slug.is_empty()
        || slug == "."
        || slug == ".."
        || slug.contains('\\')
        || slug.starts_with('.')
    {
        return None;
    }
    Some(slug.to_string())
}

/// Modification time of `manifest.json` in milliseconds since the epoch.
pub fn manifest_mtime_ms(scene_dir: &Path) -> Option<u64> {
    let modified = fs::metadata(scene_dir.join("manifest.json")).ok()?.modified().ok()?;
    let elapsed = modified.duration_since(std::time::UNIX_EPOCH).ok()?;
    Some(elapsed.as_millis() as u64)
}

/// A cached validation result, only while `manifest.json` is unchanged.
pub fn cached_validation(
    scene_dir: &Path,
    cache: &HashMap<String, ValidationRecord>,
) -> Option<bool> {
    let key = scene_dir.to_string_lossy();
    let record = cache.get(key.as_ref())?;
    if Some(record.manifest_mtime_ms) == manifest_mtime_ms(scene_dir) {
        Some(record.valid)
    } else {
        None
    }
}

/// Moves scenes from an old library directory to a new library directory.
/// Largest preview the UI will load; the import writes a small 640 px JPEG.
const MAX_THUMBNAIL_BYTES: u64 = 2 * 1024 * 1024;

/// Reads `thumbnail.jpg` for a scene inside the current library root.
///
/// The path must resolve inside the library root (no symlink escape); a missing
/// thumbnail is `Ok(None)` so cards fall back to a placeholder.
pub fn read_thumbnail_bytes(library_root: &Path, scene_path: &str) -> Result<Option<Vec<u8>>, String> {
    let root = library_root
        .canonicalize()
        .map_err(|error| format!("The library folder is not readable: {error}"))?;
    let scene = Path::new(scene_path)
        .canonicalize()
        .map_err(|error| format!("The scene folder is not readable: {error}"))?;
    if !scene.starts_with(&root) {
        return Err("The scene is outside the library folder.".to_string());
    }
    let thumbnail = scene.join("thumbnail.jpg");
    let bytes = match fs::read(&thumbnail) {
        Ok(bytes) => bytes,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(format!("Could not read the thumbnail: {error}")),
    };
    if bytes.len() as u64 > MAX_THUMBNAIL_BYTES {
        return Err("The thumbnail is larger than the preview limit.".to_string());
    }
    Ok(Some(bytes))
}

pub fn move_library_scenes(from_root: &Path, to_root: &Path) -> Result<(), String> {
    if !from_root.exists() {
        return Ok(());
    }
    fs::create_dir_all(to_root).map_err(|e| format!("Failed to create destination directory: {e}"))?;

    let entries = fs::read_dir(from_root).map_err(|e| format!("Failed to read source directory: {e}"))?;
    for entry in entries.flatten() {
        let p = entry.path();
        let name = match p.file_name() {
            Some(n) => n,
            None => continue,
        };
        let dest = to_root.join(name);
        if let Err(_e) = fs::rename(&p, &dest) {
            // Fallback to copy + remove if across filesystem boundaries
            copy_dir_recursive(&p, &dest).map_err(|err| format!("Failed to move {name:?}: {err}"))?;
            let _ = fs::remove_dir_all(&p);
        }
    }
    Ok(())
}

fn copy_dir_recursive(src: &Path, dst: &Path) -> std::io::Result<()> {
    if src.is_dir() {
        fs::create_dir_all(dst)?;
        for entry in fs::read_dir(src)? {
            let entry = entry?;
            copy_dir_recursive(&entry.path(), &dst.join(entry.file_name()))?;
        }
    } else {
        fs::copy(src, dst)?;
    }
    Ok(())
}

/// Deletes a scene folder, moving it to Trash when possible.
pub fn delete_scene_to_trash(scene_dir: &Path) -> Result<(), String> {
    if !scene_dir.exists() {
        return Ok(());
    }

    #[cfg(target_os = "macos")]
    {
        if let Ok(home) = std::env::var("HOME") {
            let trash = PathBuf::from(home).join(".Trash");
            if trash.exists() {
                if let Some(name) = scene_dir.file_name() {
                    let dest = trash.join(format!("{}-{}", name.to_string_lossy(), std::process::id()));
                    if fs::rename(scene_dir, &dest).is_ok() {
                        return Ok(());
                    }
                }
            }
        }
    }

    fs::remove_dir_all(scene_dir).map_err(|e| format!("Failed to remove scene directory: {e}"))
}

/// The arguments, after the interpreter, that answer one request of the Library's search box:
/// `coperceive scenes app LIBRARY_ROOT REQUEST [--query=QUERY]` (docs/guides/search-scenes.md).
///
/// `request` is `state`, `build` or `search`. The query travels as one argument joined to its
/// option with `=`, so a query that starts with `-` is still the option's value, and no shell
/// reads it. The library folder must be an absolute path, which cannot start with `-` either.
pub fn scene_search_args(
    library_root: &str,
    request: &str,
    query: Option<&str>,
) -> Result<Vec<String>, String> {
    if !matches!(request, "state" | "build" | "search") {
        return Err(format!(
            "Scene search has no request named {request:?}. Update the app and try again."
        ));
    }
    if !Path::new(library_root).is_absolute() {
        return Err(
            "The library folder is not a full path, so it cannot be searched. Choose the folder \
             again with Change location in the Library."
                .to_string(),
        );
    }
    let query = query.unwrap_or("");
    if query.contains('\0') {
        return Err(
            "The query holds a character that cannot be sent (a NUL). Remove it and search again."
                .to_string(),
        );
    }
    let mut args: Vec<String> = [
        "-m",
        "coperceive.cli",
        "scenes",
        "app",
        library_root,
        request,
    ]
    .iter()
    .map(|part| part.to_string())
    .collect();
    if request == "search" {
        args.push(format!("--query={query}"));
    }
    Ok(args)
}

/// The arguments, after the interpreter, of the optional plain-English part of the search
/// box: `coperceive scenes translate --endpoint=URL [--model=NAME] --json -- SENTENCE`
/// (docs/guides/search-scenes.md). The command asks the user's language model server on
/// this computer for a query and prints it; nothing is searched.
///
/// Each value is joined to its option with `=` and the sentence comes after `--`, so a value
/// that starts with `-` is never read as an option, and no shell reads any of them. The
/// command checks that the address is exactly `http://127.0.0.1:PORT`, where it sends the
/// request.
pub fn query_translate_args(
    endpoint: &str,
    model: Option<&str>,
    sentence: &str,
) -> Result<Vec<String>, String> {
    let model = model.unwrap_or("");
    if [endpoint, model, sentence]
        .iter()
        .any(|value| value.contains('\0'))
    {
        return Err(
            "The sentence, the model server address or the model name holds a character that \
             cannot be sent (a NUL). Remove it and try again."
                .to_string(),
        );
    }
    let mut args: Vec<String> = ["-m", "coperceive.cli", "scenes", "translate"]
        .iter()
        .map(|part| part.to_string())
        .collect();
    args.push(format!("--endpoint={endpoint}"));
    if !model.is_empty() {
        args.push(format!("--model={model}"));
    }
    args.extend(["--json".to_string(), "--".to_string(), sentence.to_string()]);
    Ok(args)
}

/// Runs one prepared `coperceive scenes translate` command (the interpreter and
/// [`query_translate_args`]) within `limit`, and reads its answer with
/// [`query_translate_answer`]. Each step of the command's exchange with the model server
/// waits at most 60 seconds; the limit bounds the whole command.
pub fn query_translate_run(
    command: &mut std::process::Command,
    limit: std::time::Duration,
) -> Result<serde_json::Value, String> {
    match run_with_time_limit(command, limit) {
        Ok(output) => query_translate_answer(output.success, &output.stdout, &output.stderr),
        Err(LimitedRunError::Spawn(error)) => Err(format!(
            "The translation could not start ({error}). Restart the app and try again."
        )),
        Err(LimitedRunError::Wait(error)) => Err(format!(
            "The translation was stopped because the app could not wait for it ({error}). Try \
             again; if it keeps happening, restart the app."
        )),
        Err(LimitedRunError::TimedOut) => {
            let seconds = limit.as_secs();
            let unit = if seconds == 1 { "second" } else { "seconds" };
            Err(format!(
                "The translation did not finish within {seconds} {unit}, so it was stopped. \
                 Check that the model server answers, or try a smaller model; you can always \
                 write the query yourself."
            ))
        }
    }
}

/// The answer `coperceive scenes translate --json` printed, as JSON. A command that failed,
/// or printed something else, is an error about the translation that says what to do; the
/// last line of its error output is kept.
pub fn query_translate_answer(
    succeeded: bool,
    stdout: &[u8],
    stderr: &[u8],
) -> Result<serde_json::Value, String> {
    let advice = "Try again; if it keeps happening, run `coperceive scenes translate` in a \
                  terminal to see the full message.";
    if !succeeded {
        let text = String::from_utf8_lossy(stderr);
        let last: String = text
            .lines()
            .rev()
            .find(|line| !line.trim().is_empty())
            .unwrap_or("no message")
            .trim()
            .chars()
            .take(300)
            .collect();
        return Err(format!("The translation stopped: {last}. {advice}"));
    }
    serde_json::from_slice(stdout)
        .map_err(|error| format!("The translation printed no readable answer ({error}). {advice}"))
}

/// The answer the command printed, as JSON. A command that failed, or printed something
/// else, is an error that says what to do; the last line of its error output is kept.
pub fn scene_search_answer(
    succeeded: bool,
    stdout: &[u8],
    stderr: &[u8],
) -> Result<serde_json::Value, String> {
    let advice = "Try again. If it keeps happening, run `coperceive scenes search` on the \
                  library folder in a terminal to see the full message.";
    if !succeeded {
        let text = String::from_utf8_lossy(stderr);
        let last: String = text
            .lines()
            .rev()
            .find(|line| !line.trim().is_empty())
            .unwrap_or("no message")
            .trim()
            .chars()
            .take(300)
            .collect();
        return Err(format!("Scene search stopped: {last}. {advice}"));
    }
    serde_json::from_slice(stdout)
        .map_err(|error| format!("Scene search printed no readable answer ({error}). {advice}"))
}

/// The label of the window that shows the Library. Only it asks the scene search.
pub const SCENE_SEARCH_WINDOW: &str = "main";

/// Refuses a scene-search call from any window but the one that shows the Library.
pub fn scene_search_caller(window_label: &str) -> Result<(), String> {
    if window_label != SCENE_SEARCH_WINDOW {
        return Err(format!(
            "Scene search answers the Library in the main window only, and this call came from \
             the window {window_label:?}. Search from the Library in the main window."
        ));
    }
    Ok(())
}

/// The longest the app waits for one answer of `coperceive scenes app`. A build step stops
/// reading scenes about 10 seconds after it began (once it has indexed one scene); listing
/// the library folder, comparing every scene with the index, loading the index for a search
/// and starting Python come on top and grow with the library and the disk. Two minutes leaves
/// room for that on a large library or a slow disk, and a command that hangs (a disk or a
/// network folder that stopped answering) frees the search box after two minutes instead of
/// never.
pub const SCENE_SEARCH_TIME_LIMIT: std::time::Duration = std::time::Duration::from_secs(120);

/// What a command run by [`run_with_time_limit`] printed, and whether it succeeded.
#[derive(Debug)]
pub struct LimitedOutput {
    pub success: bool,
    pub stdout: Vec<u8>,
    pub stderr: Vec<u8>,
}

/// Why [`run_with_time_limit`] has no output.
#[derive(Debug)]
pub enum LimitedRunError {
    /// The command could not be started.
    Spawn(std::io::Error),
    /// Waiting for the command failed; it was stopped.
    Wait(std::io::Error),
    /// The command did not end within the limit; it was stopped.
    TimedOut,
}

/// Reads all of `pipe` on a thread of its own, so a command never blocks on a full pipe.
fn read_in_background<R: std::io::Read + Send + 'static>(
    pipe: Option<R>,
) -> std::sync::mpsc::Receiver<Vec<u8>> {
    let (sender, receiver) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        let mut bytes = Vec::new();
        if let Some(mut pipe) = pipe {
            let _ = std::io::Read::read_to_end(&mut pipe, &mut bytes);
        }
        let _ = sender.send(bytes);
    });
    receiver
}

/// Runs `command` with no input and waits at most `limit` for it to end. A command that is
/// still running then is killed and reaped, and the call returns at once: the threads that
/// read its output are left to end when its pipes close, never waited for.
pub fn run_with_time_limit(
    command: &mut std::process::Command,
    limit: std::time::Duration,
) -> Result<LimitedOutput, LimitedRunError> {
    use std::process::Stdio;
    let mut child = command
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(LimitedRunError::Spawn)?;
    let deadline = std::time::Instant::now() + limit;
    let stdout = read_in_background(child.stdout.take());
    let stderr = read_in_background(child.stderr.take());
    let status = loop {
        match child.try_wait() {
            Ok(Some(status)) => break status,
            Ok(None) if std::time::Instant::now() >= deadline => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(LimitedRunError::TimedOut);
            }
            Ok(None) => std::thread::sleep(std::time::Duration::from_millis(25)),
            Err(error) => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(LimitedRunError::Wait(error));
            }
        }
    };
    // The pipes close when the command ends, unless a process it started still holds them
    // open: the rest of the limit (at least one second) bounds that wait as well.
    let rest = deadline
        .saturating_duration_since(std::time::Instant::now())
        .max(std::time::Duration::from_secs(1));
    let stdout = stdout.recv_timeout(rest).map_err(|_| LimitedRunError::TimedOut)?;
    let stderr = stderr.recv_timeout(rest).map_err(|_| LimitedRunError::TimedOut)?;
    Ok(LimitedOutput {
        success: status.success(),
        stdout,
        stderr,
    })
}

/// Runs one prepared `coperceive scenes app` command (the interpreter and
/// [`scene_search_args`]) within `limit`, and reads its answer with [`scene_search_answer`].
pub fn scene_search_run(
    command: &mut std::process::Command,
    limit: std::time::Duration,
) -> Result<serde_json::Value, String> {
    match run_with_time_limit(command, limit) {
        Ok(output) => scene_search_answer(output.success, &output.stdout, &output.stderr),
        Err(LimitedRunError::Spawn(error)) => Err(format!(
            "Scene search could not start ({error}). Restart the app and try again."
        )),
        Err(LimitedRunError::Wait(error)) => Err(format!(
            "Scene search was stopped because the app could not wait for it ({error}). Try \
             again; if it keeps happening, restart the app."
        )),
        Err(LimitedRunError::TimedOut) => {
            let seconds = limit.as_secs();
            let unit = if seconds == 1 { "second" } else { "seconds" };
            Err(format!(
                "Scene search did not answer within {seconds} {unit}, so it was stopped. The \
                 library folder may be on a disk or a network folder that is slow or not \
                 answering: check that the folder opens, then try again. To build a large index \
                 without a time limit, run `coperceive scenes index` on the library folder in a \
                 terminal."
            ))
        }
    }
}

/// The arguments, after the interpreter, of one request of the Library's dataset report
/// (docs/guides/compare-datasets.md): `coperceive dataset app LIBRARY_ROOT list`, or with
/// `folders` `... report --folder=NAME ...`, one argument per statistics document in the
/// order chosen (the first is the reference). A name travels joined to its option with `=`,
/// so a name that starts with `-` is still the option's value, and no shell reads it. The
/// command only compares a name with the folders it lists; it never joins one into a path.
pub fn dataset_report_args(
    library_root: &str,
    folders: Option<&[String]>,
) -> Result<Vec<String>, String> {
    if !Path::new(library_root).is_absolute() {
        return Err(
            "The library folder is not a full path, so its dataset statistics cannot be read. \
             Choose the folder again with Change location in the Library."
                .to_string(),
        );
    }
    if folders.is_some_and(|names| names.iter().any(|name| name.contains('\0'))) {
        return Err(
            "A folder name holds a character that cannot be sent (a NUL). Choose the \
             statistics documents again."
                .to_string(),
        );
    }
    let mut args: Vec<String> = ["-m", "coperceive.cli", "dataset", "app", library_root]
        .iter()
        .map(|part| part.to_string())
        .collect();
    match folders {
        None => args.push("list".to_string()),
        Some(names) => {
            args.push("report".to_string());
            args.extend(names.iter().map(|name| format!("--folder={name}")));
        }
    }
    Ok(args)
}

/// The answer `coperceive dataset app` printed, as JSON. A command that failed, or printed
/// something else, is an error that says what to do, with the last line of its error output.
pub fn dataset_report_answer(
    succeeded: bool,
    stdout: &[u8],
    stderr: &[u8],
) -> Result<serde_json::Value, String> {
    let advice = "Try again. If it keeps happening, run `coperceive dataset app` on the library \
                  folder in a terminal to see the full message.";
    if !succeeded {
        let text = String::from_utf8_lossy(stderr);
        let last: String = text
            .lines()
            .rev()
            .find(|line| !line.trim().is_empty())
            .unwrap_or("no message")
            .trim()
            .trim_start_matches("coperceive dataset app: ")
            .trim_end_matches('.')
            .chars()
            .take(300)
            .collect();
        return Err(format!("The dataset report stopped: {last}. {advice}"));
    }
    serde_json::from_slice(stdout).map_err(|error| {
        format!("The dataset report printed no readable answer ({error}). {advice}")
    })
}

/// The longest the app waits for one answer of `coperceive dataset app`. It reads only the
/// statistics documents, so starting Python takes most of the time; a minute leaves room for
/// a slow disk, and a folder that stopped answering frees the Library after a minute.
pub const DATASET_REPORT_TIME_LIMIT: std::time::Duration = std::time::Duration::from_secs(60);

/// Runs one prepared `coperceive dataset app` command (the interpreter and
/// [`dataset_report_args`]) within `limit`, and reads its answer with [`dataset_report_answer`].
pub fn dataset_report_run(
    command: &mut std::process::Command,
    limit: std::time::Duration,
) -> Result<serde_json::Value, String> {
    match run_with_time_limit(command, limit) {
        Ok(output) => dataset_report_answer(output.success, &output.stdout, &output.stderr),
        Err(LimitedRunError::Spawn(error)) => Err(format!(
            "The dataset report could not start ({error}). Restart the app and try again."
        )),
        Err(LimitedRunError::Wait(error)) => Err(format!(
            "The dataset report was stopped because the app could not wait for it ({error}). \
             Try again; if it keeps happening, restart the app."
        )),
        Err(LimitedRunError::TimedOut) => {
            let seconds = limit.as_secs();
            let unit = if seconds == 1 { "second" } else { "seconds" };
            Err(format!(
                "The dataset report did not answer within {seconds} {unit}, so it was stopped. \
                 The library folder may be on a disk or a network folder that is slow or not \
                 answering: check that the folder opens, then try again."
            ))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dataset_report_args_keep_each_folder_name_as_one_argument() {
        let root = if cfg!(windows) {
            r"C:\Users\a user\library $HOME"
        } else {
            "/data/a user/library $HOME"
        };
        let head = ["-m", "coperceive.cli", "dataset", "app", root];
        let listed = dataset_report_args(root, None).unwrap();
        assert_eq!(listed, [&head[..], &["list"]].concat());
        let names: Vec<String> = [
            ".",
            "a set",
            "it's \"quoted\"",
            "$HOME",
            "`date`",
            "-x",
            "--folder=y",
            "données",
            "a;b|c&d",
        ]
        .iter()
        .map(|name| name.to_string())
        .collect();
        let report = dataset_report_args(root, Some(&names)).unwrap();
        assert_eq!(report[..5], head);
        assert_eq!(report[5], "report");
        let expected: Vec<String> = names
            .iter()
            .map(|name| format!("--folder={name}"))
            .collect();
        assert_eq!(report[6..], expected[..]);
        assert_eq!(dataset_report_args(root, Some(&[])).unwrap().len(), 6);
    }

    #[test]
    fn dataset_report_args_refuse_what_the_command_could_misread() {
        for root in ["library", "-library", "", "./library"] {
            let error = dataset_report_args(root, None).unwrap_err();
            assert!(
                error.starts_with("The library folder is not a full path"),
                "{error}"
            );
        }
        let root = if cfg!(windows) {
            r"C:\library"
        } else {
            "/library"
        };
        let names = vec!["a".to_string(), "b\0c".to_string()];
        let error = dataset_report_args(root, Some(&names)).unwrap_err();
        assert!(error.contains("cannot be sent (a NUL)"), "{error}");
    }

    #[test]
    fn dataset_report_answer_is_the_printed_json_or_an_error_with_advice() {
        let printed: &[u8] = br#"{"documents": [{"folder": ".", "label": "a"}]}"#;
        let answer = dataset_report_answer(true, printed, b"").unwrap();
        assert_eq!(answer["documents"][0]["label"], "a");
        let error = dataset_report_answer(true, b"not json", b"").unwrap_err();
        assert!(
            error.starts_with("The dataset report printed no readable answer ("),
            "{error}"
        );
        assert!(
            error.ends_with("in a terminal to see the full message."),
            "{error}"
        );
        let refused = b"coperceive dataset app: The folder /x cannot be read (gone). Choose.\n";
        let error = dataset_report_answer(false, printed, refused).unwrap_err();
        assert!(
            error.starts_with(
                "The dataset report stopped: The folder /x cannot be read (gone). Choose. Try again."
            ),
            "{error}"
        );
        let silent = dataset_report_answer(false, b"", b"").unwrap_err();
        assert!(
            silent.starts_with("The dataset report stopped: no message. "),
            "{silent}"
        );
        let long = "x".repeat(5000);
        let capped = dataset_report_answer(false, b"", long.as_bytes()).unwrap_err();
        assert!(capped.len() < 600, "{}", capped.len());
    }

    #[test]
    fn the_dataset_report_command_checks_its_window_and_waits_with_a_limit() {
        // The command lives in the app's binary, whose tests cargo does not run: its source is
        // read here so that the window check and the bounded wait cannot be dropped unnoticed.
        let main = include_str!("main.rs").replace("\r\n", "\n");
        let start = main
            .find("async fn library_dataset_report(")
            .expect("the library_dataset_report command");
        let body = &main[start..];
        let body = &body[..body.find("\n}\n").expect("the end of the command")];
        assert!(body.contains("window: tauri::WebviewWindow,"), "{body}");
        let check = body.find("SCENE_SEARCH_WINDOW").expect("the window check");
        let work = body.find("spawn_blocking").expect("the blocking work");
        assert!(check < work, "the window is checked first: {body}");
        assert!(body.contains("dataset_report_args("), "{body}");
        assert!(body.contains("dataset_report_run("), "{body}");
        assert!(body.contains("DATASET_REPORT_TIME_LIMIT"), "{body}");
        assert!(!body.contains(".output()"), "an unbounded wait: {body}");
        assert!(
            main.contains("            library_dataset_report,\n"),
            "not registered"
        );
    }

    #[test]
    fn dataset_report_run_says_so_when_the_command_cannot_start() {
        let mut command =
            crate::platform::console_command("/nonexistent/coperceive-no-such-program");
        let limit = std::time::Duration::from_secs(10);
        let error = dataset_report_run(&mut command, limit).unwrap_err();
        assert!(
            error.starts_with("The dataset report could not start ("),
            "{error}"
        );
        assert!(error.contains("Restart the app"), "{error}");
    }

    #[test]
    #[cfg(unix)]
    fn dataset_report_run_reads_the_answer_and_keeps_its_limit() {
        let limit = std::time::Duration::from_secs(60);
        let mut command = crate::platform::console_command("/bin/sh");
        command.args(["-c", "printf '%s' '{\"documents\": []}'"]);
        let answer = dataset_report_run(&mut command, limit).unwrap();
        assert_eq!(answer["documents"], serde_json::json!([]));

        let mut command = crate::platform::console_command("/bin/sh");
        command.args(["-c", "exec sleep 600"]);
        let error =
            dataset_report_run(&mut command, std::time::Duration::from_secs(1)).unwrap_err();
        assert!(
            error.starts_with(
                "The dataset report did not answer within 1 second, so it was stopped."
            ),
            "{error}"
        );
    }

    #[test]
    fn scene_search_args_keep_any_query_as_one_argument() {
        let root = if cfg!(windows) {
            r"C:\Users\a user\scenes $HOME"
        } else {
            "/data/a user/scenes $HOME"
        };
        let expected = |request: &str| -> Vec<String> {
            ["-m", "coperceive.cli", "scenes", "app", root, request]
                .iter()
                .map(|part| part.to_string())
                .collect()
        };
        assert_eq!(
            scene_search_args(root, "state", None).unwrap(),
            expected("state")
        );
        // A query is not part of a state or build request, even when one is passed.
        assert_eq!(
            scene_search_args(root, "build", Some("agents >= 3")).unwrap(),
            expected("build")
        );
        for query in [
            "agents >= 3 and sample.boxes[pedestrian] >= 2",
            "-agents >= 3",
            "--index /somewhere/else",
            r#"id contains "a b" and town != "Town 03""#,
            "id = $HOME or id = `id` or id = $(id); rm -rf x",
            "town = \"Stra\u{df}e \u{65e5}\u{672c}\"",
            "",
        ] {
            let args = scene_search_args(root, "search", Some(query)).unwrap();
            assert_eq!(args.len(), 7, "{query}");
            assert_eq!(args[..6], expected("search")[..], "{query}");
            assert_eq!(args[6], format!("--query={query}"));
        }
        assert_eq!(
            scene_search_args(root, "search", None).unwrap()[6],
            "--query="
        );
    }

    #[test]
    fn scene_search_args_refuse_what_the_command_could_misread() {
        let root = if cfg!(windows) {
            r"C:\scenes"
        } else {
            "/scenes"
        };
        for request in ["", "index", "search --rebuild", "-h", "State"] {
            let error = scene_search_args(root, request, None).unwrap_err();
            assert!(error.contains("has no request named"), "{error}");
        }
        for relative in ["", "scenes", "--index", "-x/scenes", "./scenes"] {
            let error = scene_search_args(relative, "state", None).unwrap_err();
            assert!(
                error.starts_with("The library folder is not a full path"),
                "{error}"
            );
        }
        let error = scene_search_args(root, "search", Some("agents >= 3\0")).unwrap_err();
        assert!(error.contains("cannot be sent"), "{error}");
    }

    #[test]
    fn query_translate_args_keep_every_value_as_one_argument() {
        let expected = |values: &[&str]| -> Vec<String> {
            ["-m", "coperceive.cli", "scenes", "translate"]
                .iter()
                .chain(values.iter())
                .map(|part| part.to_string())
                .collect()
        };
        let endpoint = "http://127.0.0.1:8080";
        for sentence in [
            "scenes with three agents",
            "-3 cars --json",
            "--endpoint=http://model.example.edu:80",
            r#"say "two" $HOME `id` $(id); rm -rf x"#,
            "Stra\u{df}e \u{65e5}\u{672c}",
            "",
        ] {
            assert_eq!(
                query_translate_args(endpoint, Some("a-model:7b"), sentence).unwrap(),
                expected(&[
                    "--endpoint=http://127.0.0.1:8080",
                    "--model=a-model:7b",
                    "--json",
                    "--",
                    sentence,
                ]),
                "{sentence}"
            );
        }
        // Without a model name there is no --model. The address is the command's to check,
        // and a value that starts with "-" stays joined to its option.
        for model in [None, Some("")] {
            assert_eq!(
                query_translate_args("-h", model, "x").unwrap(),
                expected(&["--endpoint=-h", "--json", "--", "x"])
            );
        }
        assert_eq!(
            query_translate_args(endpoint, Some("--json"), "x").unwrap()[5],
            "--model=--json"
        );
    }

    #[test]
    fn query_translate_args_refuse_a_nul() {
        let endpoint = "http://127.0.0.1:8080";
        for (address, model, sentence) in [
            ("http://127.0.0.1:8080\0", None, "x"),
            (endpoint, Some("model\0"), "x"),
            (endpoint, None, "three\0agents"),
        ] {
            let error = query_translate_args(address, model, sentence).unwrap_err();
            assert!(error.contains("cannot be sent (a NUL)"), "{error}");
        }
    }

    #[test]
    fn query_translate_run_reads_the_answer_and_says_what_stopped_it() {
        let mut command =
            crate::platform::console_command("/nonexistent/coperceive-no-such-program");
        let limit = std::time::Duration::from_secs(10);
        let error = query_translate_run(&mut command, limit).unwrap_err();
        assert!(
            error.starts_with("The translation could not start ("),
            "{error}"
        );
        assert!(error.ends_with("Restart the app and try again."), "{error}");
        if cfg!(unix) {
            let mut command = crate::platform::console_command("/bin/sh");
            command.args(["-c", "printf '%s' '{\"query\": \"agents >= 3\"}'"]);
            let answer = query_translate_run(&mut command, limit).unwrap();
            assert_eq!(answer["query"], "agents >= 3");

            // A command that failed, or printed no JSON, is said as a translation, with the
            // translate command to run in a terminal.
            let advice = "Try again; if it keeps happening, run `coperceive scenes translate` \
                          in a terminal to see the full message.";
            let mut command = crate::platform::console_command("/bin/sh");
            command.args(["-c", "echo boom >&2; exit 1"]);
            let error = query_translate_run(&mut command, limit).unwrap_err();
            assert_eq!(error, format!("The translation stopped: boom. {advice}"));
            let mut command = crate::platform::console_command("/bin/sh");
            command.args(["-c", "printf 'not json'"]);
            let error = query_translate_run(&mut command, limit).unwrap_err();
            assert!(
                error.starts_with("The translation printed no readable answer ("),
                "{error}"
            );
            assert!(error.ends_with(advice), "{error}");
            assert!(!error.contains("scenes search"), "{error}");

            let mut command = crate::platform::console_command("/bin/sh");
            command.args(["-c", "exec sleep 600"]);
            let started = std::time::Instant::now();
            let limit = std::time::Duration::from_secs(1);
            let error = query_translate_run(&mut command, limit).unwrap_err();
            assert!(
                error.starts_with("The translation did not finish within 1 second, so it was"),
                "{error}"
            );
            assert!(error.ends_with("write the query yourself."), "{error}");
            assert!(started.elapsed() < std::time::Duration::from_secs(30));
        }
    }

    #[test]
    fn the_query_translate_command_checks_its_window_and_waits_with_a_limit() {
        // As for library_scene_search: the command is in the app's binary, so its source is
        // read here. It answers the main window only and never waits without a limit.
        let main = include_str!("main.rs").replace("\r\n", "\n");
        let start = main
            .find("async fn library_query_translate(")
            .expect("the library_query_translate command");
        let body = &main[start..];
        let body = &body[..body.find("\n}\n").expect("the end of the command")];
        assert!(body.contains("window: tauri::WebviewWindow,"), "{body}");
        let check = body
            .find("scene_search_caller(window.label())?;")
            .expect("the window check");
        let work = body.find("spawn_blocking").expect("the blocking work");
        assert!(check < work, "the window is checked first: {body}");
        assert!(body.contains("query_translate_args("), "{body}");
        assert!(body.contains("query_translate_run("), "{body}");
        assert!(body.contains("SCENE_SEARCH_TIME_LIMIT"), "{body}");
        assert!(!body.contains(".output()"), "an unbounded wait: {body}");
        assert!(
            main.contains("            library_query_translate,\n"),
            "the command is registered"
        );
    }

    #[test]
    fn scene_search_answer_is_the_printed_json_or_an_error_with_advice() {
        let printed: &[u8] =
            br#"{"index": {"state": "missing"}, "build": null, "result": null, "notes": []}"#;
        let answer = scene_search_answer(true, printed, b"").unwrap();
        assert_eq!(answer["index"]["state"], "missing");
        assert!(answer["result"].is_null());

        let error = scene_search_answer(true, b"not json", b"").unwrap_err();
        assert!(
            error.starts_with("Scene search printed no readable answer ("),
            "{error}"
        );
        assert!(
            error.ends_with("in a terminal to see the full message."),
            "{error}"
        );

        let trace = b"Traceback (most recent call last):\n  File \"x\"\nValueError: broken\n\n";
        let error = scene_search_answer(false, printed, trace).unwrap_err();
        assert!(
            error.starts_with("Scene search stopped: ValueError: broken. Try again."),
            "{error}"
        );
        let silent = scene_search_answer(false, b"", b"").unwrap_err();
        assert!(
            silent.starts_with("Scene search stopped: no message. "),
            "{silent}"
        );
        let long = "x".repeat(5000);
        let capped = scene_search_answer(false, b"", long.as_bytes()).unwrap_err();
        assert!(capped.len() < 600, "{}", capped.len());
    }

    #[test]
    fn scene_search_caller_refuses_every_window_but_the_main_one() {
        assert_eq!(scene_search_caller("main"), Ok(()));
        for label in ["viewer", "Main", "main ", "", "connect"] {
            let error = scene_search_caller(label).unwrap_err();
            assert!(
                error.starts_with("Scene search answers the Library in the main window only"),
                "{error}"
            );
            assert!(error.contains(&format!("{label:?}")), "{error}");
            assert!(
                error.ends_with("Search from the Library in the main window."),
                "{error}"
            );
        }
    }

    #[test]
    fn the_scene_search_command_checks_its_window_and_waits_with_a_limit() {
        // The command lives in the app's binary, whose tests cargo does not run: its source is
        // read here so that the window check and the bounded wait cannot be dropped unnoticed.
        let main = include_str!("main.rs").replace("\r\n", "\n");
        let start = main
            .find("async fn library_scene_search(")
            .expect("the library_scene_search command");
        let body = &main[start..];
        let body = &body[..body.find("\n}\n").expect("the end of the command")];
        assert!(body.contains("window: tauri::WebviewWindow,"), "{body}");
        let check = body
            .find("scene_search_caller(window.label())?;")
            .expect("the window check");
        let work = body.find("spawn_blocking").expect("the blocking work");
        assert!(check < work, "the window is checked first: {body}");
        assert!(body.contains("scene_search_run("), "{body}");
        assert!(body.contains("SCENE_SEARCH_TIME_LIMIT"), "{body}");
        assert!(!body.contains(".output()"), "an unbounded wait: {body}");
    }

    #[test]
    fn scene_search_run_says_so_when_the_command_cannot_start() {
        let mut command = crate::platform::console_command("/nonexistent/coperceive-no-such-program");
        let limit = std::time::Duration::from_secs(10);
        let error = scene_search_run(&mut command, limit).unwrap_err();
        assert!(
            error.starts_with("Scene search could not start ("),
            "{error}"
        );
        assert!(error.contains("Restart the app"), "{error}");
    }

    #[test]
    #[cfg(unix)]
    fn run_with_time_limit_kills_a_command_that_never_ends() {
        let dir = std::env::temp_dir().join(format!(
            "coperceive-scene-search-limit-{}",
            std::process::id()
        ));
        fs::create_dir_all(&dir).unwrap();
        let pid_file = dir.join("pid");
        // A stand-in for a command that hangs: it writes its process id, then sleeps as that
        // same process for ten minutes.
        let mut command = crate::platform::console_command("/bin/sh");
        command
            .args(["-c", "echo $$ > \"$1\"; exec sleep 600", "sh"])
            .arg(&pid_file);
        let limit = std::time::Duration::from_secs(1);
        let started = std::time::Instant::now();
        let error = scene_search_run(&mut command, limit).unwrap_err();
        let waited = started.elapsed();
        assert!(
            error.starts_with("Scene search did not answer within 1 second, so it was stopped."),
            "{error}"
        );
        assert!(
            error.contains("check that the folder opens, then try again."),
            "{error}"
        );
        assert!(error.contains("run `coperceive scenes index`"), "{error}");
        assert!(
            waited < std::time::Duration::from_secs(30),
            "the limit was not kept: {waited:?}"
        );
        let pid: i32 = fs::read_to_string(&pid_file)
            .unwrap()
            .trim()
            .parse()
            .unwrap();
        // Killed and reaped, so no process has that id any more.
        assert_eq!(
            unsafe { libc::kill(pid, 0) },
            -1,
            "the stand-in command {pid} is still running"
        );
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    #[cfg(unix)]
    fn run_with_time_limit_returns_what_an_ended_command_printed() {
        // 4 MiB of output, far past a pipe's buffer, then a message and a failing exit.
        let mut command = crate::platform::console_command("/bin/sh");
        command.args([
            "-c",
            "head -c 4194304 /dev/zero; printf 'broken\\n' >&2; exit 3",
        ]);
        let limit = std::time::Duration::from_secs(60);
        let output = run_with_time_limit(&mut command, limit).unwrap();
        assert!(!output.success);
        assert_eq!(output.stdout.len(), 4 * 1024 * 1024);
        assert_eq!(output.stderr, b"broken\n");

        let mut command = crate::platform::console_command("/bin/sh");
        command.args(["-c", "printf '%s' '{\"index\": {\"state\": \"missing\"}}'"]);
        let answer = scene_search_run(&mut command, limit).unwrap();
        assert_eq!(answer["index"]["state"], "missing");
    }

    #[test]
    fn test_library_thumbnail_scan_and_bounded_read() {
        let tmp = std::env::temp_dir().join(format!(
            "coperceive-test-thumb-{}-{}",
            std::process::id(),
            line!()
        ));
        let _ = fs::remove_dir_all(&tmp);
        let scene = tmp.join("Town03-000");
        fs::create_dir_all(&scene).expect("scene dir");
        let manifest = r#"{"schema_version": 1, "scene_id": "Town03-000", "agents": [], "sensors": []}"#;
        fs::write(scene.join("manifest.json"), manifest).expect("manifest");
        fs::write(scene.join("COMPLETE.json"), "{}").expect("complete");
        fs::write(scene.join("images.parquet"), "data").expect("images");
        fs::write(scene.join("thumbnail.jpg"), [0xff, 0xd8, 0xff, 0xd9]).expect("thumbnail");

        let scenes = scan_library_scenes(&tmp);
        assert_eq!(scenes.len(), 1);
        assert!(scenes[0].has_thumbnail, "scan should report the preview");

        let bytes = read_thumbnail_bytes(&tmp, &scene.to_string_lossy())
            .expect("read")
            .expect("thumbnail present");
        assert_eq!(bytes, vec![0xff, 0xd8, 0xff, 0xd9]);

        // A scene outside the library root is refused.
        let outside = std::env::temp_dir().join(format!("coperceive-outside-{}", std::process::id()));
        fs::create_dir_all(&outside).expect("outside dir");
        fs::write(outside.join("thumbnail.jpg"), b"x").expect("outside thumbnail");
        assert!(read_thumbnail_bytes(&tmp, &outside.to_string_lossy()).is_err());

        // Missing preview falls back to None.
        let empty = tmp.join("empty-scene");
        fs::create_dir_all(&empty).expect("empty scene");
        fs::write(empty.join("manifest.json"), manifest).expect("manifest");
        fs::write(empty.join("COMPLETE.json"), "{}").expect("complete");
        assert_eq!(
            read_thumbnail_bytes(&tmp, &empty.to_string_lossy()).expect("read missing"),
            None
        );

        // An oversized file is refused, not loaded into the UI.
        let big = scene.join("thumbnail.jpg");
        fs::write(&big, vec![0u8; (MAX_THUMBNAIL_BYTES as usize) + 1]).expect("big thumb");
        assert!(read_thumbnail_bytes(&tmp, &scene.to_string_lossy()).is_err());

        let _ = fs::remove_dir_all(&tmp);
        let _ = fs::remove_dir_all(&outside);
    }

    #[test]
    fn test_scan_library_scenes_skips_partial_and_reads_metadata() {
        let tmp = std::env::temp_dir().join(format!("coperceive-test-lib-{}", std::process::id()));
        let _ = fs::create_dir_all(&tmp);

        // Valid scene: Town03-000
        let scene_0 = tmp.join("Town03-000");
        let _ = fs::create_dir_all(&scene_0);
        let manifest = r#"{
            "schema_version": 1,
            "scene_id": "Town03-000",
            "agents": [
                { "agent_id": "veh1", "agent_type": "vehicle", "platform": { "map_name": "Carla/Maps/Town03" } },
                { "agent_id": "uav1", "agent_type": "uav", "platform": { "map_name": "Carla/Maps/Town03" } }
            ],
            "sensors": [
                { "sensor_id": "lidar_top", "modality": "lidar" },
                { "sensor_id": "cam_front", "modality": "camera" }
            ]
        }"#;
        fs::write(scene_0.join("manifest.json"), manifest).expect("write manifest");
        fs::write(scene_0.join("COMPLETE.json"), "{}").expect("write complete");
        fs::write(scene_0.join("map.geojson"), "{}").expect("write map");
        fs::write(scene_0.join("images.parquet"), "data").expect("write images");

        // Partial scene: Town03-001.partial (MUST BE SKIPPED)
        let partial_scene = tmp.join("Town03-001.partial");
        let _ = fs::create_dir_all(&partial_scene);
        fs::write(partial_scene.join("manifest.json"), manifest).expect("write manifest");
        fs::write(partial_scene.join("IMPORT.json"), "{}").expect("write import");

        // Corrupt folder: missing COMPLETE.json (MUST BE SKIPPED)
        let corrupt = tmp.join("CorruptScene");
        let _ = fs::create_dir_all(&corrupt);
        fs::write(corrupt.join("manifest.json"), manifest).expect("write manifest");

        let scenes = scan_library_scenes(&tmp);
        assert_eq!(scenes.len(), 1, "Expected exactly 1 complete scene, ignoring .partial and corrupt");
        let s = &scenes[0];
        assert_eq!(s.scene_id, "Town03-000");
        assert_eq!(s.town.as_deref(), Some("Town03"));
        assert_eq!(s.agent_count, 2);
        assert_eq!(s.sensor_modalities, vec!["camera".to_string(), "lidar".to_string()]);
        assert_eq!(s.has_map, true);
        assert_eq!(s.has_images, "full");
        assert!(!s.has_thumbnail, "no thumbnail file was written");

        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn duration_samples_and_sensors_come_from_the_scene_never_a_default() {
        let tmp = std::env::temp_dir().join(format!("coperceive-test-lib-timing-{}", std::process::id()));
        let _ = fs::remove_dir_all(&tmp);
        let manifest = r#"{
            "schema_version": 1, "scene_id": "S",
            "agents": [
                { "agent_id": "veh1", "agent_type": "vehicle", "display_name": "Vehicle 1" },
                { "agent_id": "uav1", "agent_type": "uav" }
            ],
            "sensors": [
                { "sensor_id": "lidar_top", "agent_id": "veh1", "modality": "lidar" },
                { "sensor_id": "cam_front", "agent_id": "veh1", "modality": "camera" },
                { "sensor_id": "cam_rear", "agent_id": "veh1", "modality": "camera" },
                { "sensor_id": "cam_down", "agent_id": "uav1", "modality": "camera" }
            ]
        }"#;
        for (name, complete) in [
            ("timed", r#"{"samples": 150, "start_time_us": 0, "end_time_us": 14900000}"#),
            ("frames", r#"{"frames": [1, 2, 3, 4]}"#),
            ("bare", "{}"),
        ] {
            let scene = tmp.join(name);
            fs::create_dir_all(&scene).expect("scene dir");
            fs::write(scene.join("manifest.json"), manifest).expect("manifest");
            fs::write(scene.join("COMPLETE.json"), complete).expect("complete");
        }
        let scenes = scan_library_scenes(&tmp);
        let by_dir = |name: &str| scenes.iter().find(|s| s.path.ends_with(name)).expect(name);
        let timed = by_dir("timed");
        assert_eq!(timed.sample_count, Some(150));
        assert!((timed.duration_s.unwrap() - 15.0).abs() < 1e-9, "{:?}", timed.duration_s);
        assert!((timed.rate_hz.unwrap() - 10.0).abs() < 1e-9, "{:?}", timed.rate_hz);
        let frames = by_dir("frames");
        assert_eq!((frames.sample_count, frames.duration_s, frames.rate_hz), (Some(4), None, None));
        let bare = by_dir("bare");
        assert_eq!((bare.sample_count, bare.duration_s, bare.rate_hz), (None, None, None));
        // A fresh validation record fills in what COMPLETE.json does not say.
        let bare_dir = tmp.join("bare");
        let mtime = manifest_mtime_ms(&bare_dir).expect("mtime");
        let mut cache = HashMap::new();
        cache.insert(
            bare_dir.to_string_lossy().into_owned(),
            ValidationRecord { valid: true, manifest_mtime_ms: mtime, frames: Some(6), time_range_us: Some((0, 500_000)) },
        );
        let (samples, duration, rate) = validated_timing(&bare_dir, &cache);
        assert_eq!(samples, Some(6));
        assert!((duration.unwrap() - 0.6).abs() < 1e-9 && (rate.unwrap() - 10.0).abs() < 1e-9);
        let rescanned = scan_library_scenes_with_cache(&tmp, &cache);
        let bare = rescanned.iter().find(|s| s.path.ends_with("bare")).expect("bare");
        assert_eq!(bare.sample_count, Some(6));
        // A record for an older manifest is ignored.
        cache.get_mut(bare_dir.to_string_lossy().as_ref()).expect("record").manifest_mtime_ms = mtime + 1;
        assert_eq!(validated_timing(&bare_dir, &cache), (None, None, None));
        let agents: Vec<(&str, usize, usize)> = bare
            .agents
            .iter()
            .map(|a| (a.agent_id.as_str(), a.cameras, a.lidars))
            .collect();
        assert_eq!(agents, vec![("veh1", 2, 1), ("uav1", 1, 0)]);
        assert_eq!(bare.agents[0].display_name.as_deref(), Some("Vehicle 1"));
        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn a_folder_check_reads_only_what_the_scenes_record() {
        let tmp = std::env::temp_dir().join(format!("coperceive-test-folder-check-{}", std::process::id()));
        let _ = fs::remove_dir_all(&tmp);
        let library = tmp.join("library");
        let manifest = |id: &str, modality: &str| {
            format!(
                r#"{{"schema_version": 1, "scene_id": "{id}", "agents": [{{"agent_id": "a", "agent_type": "vehicle"}}],
                "sensors": [{{"sensor_id": "s", "agent_id": "a", "modality": "{modality}"}}]}}"#
            )
        };
        for (dir, id, modality) in [("library/A", "A", "lidar"), ("library/B", "B", "camera"), ("loose/C", "C", "lidar")] {
            let scene = tmp.join(dir);
            fs::create_dir_all(&scene).expect("scene");
            fs::write(scene.join("manifest.json"), manifest(id, modality)).expect("manifest");
            fs::write(scene.join("COMPLETE.json"), "{}").expect("complete");
        }
        let whole = inspect_folder(&library, Some(&library));
        assert_eq!(whole.kind, "library");
        assert_eq!(whole.scene_ids, vec!["A".to_string(), "B".to_string()]);
        assert_eq!(whole.modalities, vec!["camera".to_string(), "lidar".to_string()]);
        assert!(whole.in_library && whole.problem.is_none());
        let one = inspect_folder(&tmp.join("loose/C"), Some(&library));
        assert_eq!((one.kind.as_str(), one.scene_ids.len(), one.in_library), ("scene", 1, false));
        let loose = inspect_folder(&tmp.join("loose"), Some(&library));
        assert_eq!((loose.kind.as_str(), loose.scene_ids.clone()), ("folder", vec!["C".to_string()]));
        let missing = inspect_folder(&tmp.join("nope"), Some(&library));
        assert_eq!(missing.kind, "none");
        assert!(missing.problem.unwrap().contains("does not exist"));
        let empty = tmp.join("empty");
        fs::create_dir_all(&empty).expect("empty");
        assert!(inspect_folder(&empty, None).problem.unwrap().contains("No coperceive scenes"));
        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn test_move_library_scenes() {
        let tmp = std::env::temp_dir().join(format!("coperceive-test-move-{}", std::process::id()));
        let src = tmp.join("src_lib");
        let dst = tmp.join("dst_lib");
        let _ = fs::create_dir_all(&src);

        let scene = src.join("scene_1");
        let _ = fs::create_dir_all(&scene);
        fs::write(scene.join("manifest.json"), "{}").expect("write");
        fs::write(scene.join("COMPLETE.json"), "{}").expect("write");

        move_library_scenes(&src, &dst).expect("move scenes");

        assert!(!scene.exists());
        assert!(dst.join("scene_1").join("COMPLETE.json").exists());

        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn a_shared_library_map_marks_the_scene_as_mapped() {
        let tmp = std::env::temp_dir().join(format!(
            "coperceive-test-lib-map-{}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&tmp);
        let scene = tmp.join("Town03-000");
        fs::create_dir_all(&scene).expect("scene");
        fs::write(
            scene.join("manifest.json"),
            r#"{"schema_version":1,"scene_id":"Town03-000","agents":[{"agent_id":"veh1","agent_type":"vehicle","platform":{"map_name":"Carla/Maps/Town03"}}],"sensors":[]}"#,
        )
        .expect("manifest");
        fs::write(scene.join("COMPLETE.json"), "{}").expect("complete");
        // No scene-local map yet: the library maps root decides.
        let maps = tmp.join("maps").join("Town03");
        fs::create_dir_all(&maps).expect("maps");
        fs::write(maps.join("manifest.json"), r#"{"map_name":"Carla/Maps/Town03"}"#)
            .expect("map manifest");
        let scenes = scan_library_scenes(&tmp);
        assert_eq!(scenes.len(), 1);
        assert_eq!(scenes[0].map_name.as_deref(), Some("Carla/Maps/Town03"));
        assert!(scenes[0].has_map);
        assert_eq!(map_slug("Carla/Maps/Town03").as_deref(), Some("Town03"));
        assert_eq!(map_slug("Carla/../Town03"), Some("Town03".to_string()));
        assert_eq!(map_slug("Carla/.hidden"), None);
        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn test_cached_validation_is_fresh_only_while_manifest_is_unchanged() {
        let tmp = std::env::temp_dir().join(format!(
            "coperceive-test-valid-cache-{}",
            std::process::id()
        ));
        let scene = tmp.join("Town03-000");
        let _ = fs::create_dir_all(&scene);
        fs::write(scene.join("manifest.json"), "{}").expect("write manifest");
        fs::write(scene.join("COMPLETE.json"), "{}").expect("write complete");

        let mtime = manifest_mtime_ms(&scene).expect("mtime");
        let mut cache = HashMap::new();
        assert_eq!(cached_validation(&scene, &cache), None);
        cache.insert(
            scene.to_string_lossy().into_owned(),
            ValidationRecord { valid: true, manifest_mtime_ms: mtime, frames: None, time_range_us: None },
        );
        assert_eq!(cached_validation(&scene, &cache), Some(true));

        // A different manifest invalidates the cached answer.
        cache.insert(
            scene.to_string_lossy().into_owned(),
            ValidationRecord { valid: true, manifest_mtime_ms: mtime + 1, frames: None, time_range_us: None },
        );
        assert_eq!(cached_validation(&scene, &cache), None);

        // The scan carries the cached answer into the scene list.
        cache.insert(
            scene.to_string_lossy().into_owned(),
            ValidationRecord { valid: false, manifest_mtime_ms: mtime, frames: None, time_range_us: None },
        );
        let scenes = scan_library_scenes_with_cache(&tmp, &cache);
        assert_eq!(scenes.len(), 1);
        assert_eq!(scenes[0].is_valid, Some(false));

        let _ = fs::remove_dir_all(&tmp);
    }
}

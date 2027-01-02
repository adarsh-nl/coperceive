// SPDX-License-Identifier: Apache-2.0
//! Persistent application state management for Coperceive Desktop.
//!
//! Stores session resume parameters (last dataset, scene, sample, viewpoint, theme)
//! and recent dataset roots in `~/Library/Application Support/nl.adarsh.coperceive/state.json`
//! with strict permissions (directory 0700, file 0600).

use std::collections::HashMap;
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::{mpsc, Arc, Condvar, Mutex, OnceLock};
use std::time::{Duration, Instant};
use serde::{Deserialize, Serialize};

#[cfg(unix)]
use std::os::unix::fs::OpenOptionsExt;
#[cfg(unix)]
use std::os::unix::fs::PermissionsExt;

/// Maximum number of recent dataset roots remembered.
pub const MAX_RECENT_ROOTS: usize = 5;

fn default_true() -> bool {
    true
}

/// Window dimensions and positioning on screen.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct WindowState {
    pub width: f64,
    pub height: f64,
    pub x: f64,
    pub y: f64,
    #[serde(default)]
    pub is_maximized: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub monitor: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub scale_factor: Option<f64>,
}

/// Monitor descriptor representing a display's visible work frame in logical points.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct MonitorInfo {
    pub name: Option<String>,
    pub x: f64,
    pub y: f64,
    pub width: f64,
    pub height: f64,
    pub scale_factor: f64,
    pub is_primary: bool,
}

impl WindowState {
    /// Constructs a WindowState from physical pixel position and size and scale factor.
    pub fn from_physical(
        physical_x: i32,
        physical_y: i32,
        physical_width: u32,
        physical_height: u32,
        scale_factor: f64,
        monitor: Option<String>,
        is_maximized: bool,
    ) -> Self {
        let scale = if scale_factor > 0.0 { scale_factor } else { 1.0 };
        Self {
            x: physical_x as f64 / scale,
            y: physical_y as f64 / scale,
            width: physical_width as f64 / scale,
            height: physical_height as f64 / scale,
            is_maximized,
            monitor,
            scale_factor: Some(scale),
        }
    }

    /// Converts logical coordinates to physical pixels given a scale factor.
    pub fn to_physical(&self, scale_factor: f64) -> (i32, i32, u32, u32) {
        let scale = if scale_factor > 0.0 { scale_factor } else { 1.0 };
        let px = (self.x * scale).round() as i32;
        let py = (self.y * scale).round() as i32;
        let pw = (self.width * scale).round().max(1.0) as u32;
        let ph = (self.height * scale).round().max(1.0) as u32;
        (px, py, pw, ph)
    }
}

/// Clamps and validates the window state against available monitors.
/// If the saved monitor is missing, or the rect would end up mostly off-screen (<50% overlap),
/// centres the window on the primary monitor.
/// Clamps the window fully inside the visible frame of the resolved monitor.
pub fn resolve_window_geometry(
    saved: &WindowState,
    monitors: &[MonitorInfo],
) -> WindowState {
    if monitors.is_empty() {
        return saved.clone();
    }

    let primary = monitors
        .iter()
        .find(|m| m.is_primary)
        .or_else(|| monitors.first())
        .expect("monitors not empty");

    let candidate = if let Some(saved_name) = &saved.monitor {
        monitors.iter().find(|m| m.name.as_deref() == Some(saved_name.as_str()))
    } else {
        // Fallback for legacy state: find monitor with >= 50% overlap
        monitors.iter().find(|m| {
            let w = if saved.width > 0.0 { saved.width } else { 1400.0 };
            let h = if saved.height > 0.0 { saved.height } else { 900.0 };
            let win_area = w * h;
            let overlap_w = (f64::min(saved.x + w, m.x + m.width) - f64::max(saved.x, m.x)).max(0.0);
            let overlap_h = (f64::min(saved.y + h, m.y + m.height) - f64::max(saved.y, m.y)).max(0.0);
            let overlap_area = overlap_w * overlap_h;
            win_area > 0.0 && overlap_area >= 0.5 * win_area
        })
    };

    let (target_mon, should_center) = match candidate {
        Some(mon) => {
            let w = if saved.width > 0.0 { saved.width } else { 1400.0 };
            let h = if saved.height > 0.0 { saved.height } else { 900.0 };
            let win_area = w * h;

            let overlap_w = (f64::min(saved.x + w, mon.x + mon.width) - f64::max(saved.x, mon.x)).max(0.0);
            let overlap_h = (f64::min(saved.y + h, mon.y + mon.height) - f64::max(saved.y, mon.y)).max(0.0);
            let overlap_area = overlap_w * overlap_h;

            if win_area <= 0.0 || overlap_area < 0.5 * win_area {
                // Mostly off-screen: centre on primary
                (primary, true)
            } else {
                (mon, false)
            }
        }
        None => {
            // Monitor gone or no match: centre on primary
            (primary, true)
        }
    };

    let mut w = if saved.width > 0.0 { saved.width } else { 1400.0 };
    let mut h = if saved.height > 0.0 { saved.height } else { 900.0 };

    if w > target_mon.width {
        w = target_mon.width;
    }
    if h > target_mon.height {
        h = target_mon.height;
    }

    let (x, y) = if should_center {
        let cx = target_mon.x + (target_mon.width - w) / 2.0;
        let cy = target_mon.y + (target_mon.height - h) / 2.0;
        (cx, cy)
    } else {
        let mut cx = saved.x;
        let mut cy = saved.y;

        if cx < target_mon.x {
            cx = target_mon.x;
        } else if cx + w > target_mon.x + target_mon.width {
            cx = target_mon.x + target_mon.width - w;
        }

        if cy < target_mon.y {
            cy = target_mon.y;
        } else if cy + h > target_mon.y + target_mon.height {
            cy = target_mon.y + target_mon.height - h;
        }

        (cx, cy)
    };

    WindowState {
        width: w,
        height: h,
        x,
        y,
        is_maximized: saved.is_maximized,
        monitor: target_mon.name.clone(),
        scale_factor: Some(target_mon.scale_factor),
    }
}

fn default_frustum_opacity() -> f64 {
    0.85
}

/// Toggles for sensor, prediction, map, and reference layers.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct LayerToggles {
    #[serde(default = "default_true")]
    pub points: bool,
    #[serde(default = "default_true")]
    pub boxes: bool,
    #[serde(default = "default_true")]
    pub frustums: bool,
    #[serde(default = "default_true")]
    pub map: bool,
    #[serde(default = "default_true")]
    pub axes: bool,
    #[serde(default)]
    pub frustum_images: bool,
    #[serde(default = "default_frustum_opacity")]
    pub frustum_opacity: f64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub frustum_image_cameras: Option<Vec<String>>,
}

impl Default for LayerToggles {
    fn default() -> Self {
        Self {
            points: true,
            boxes: true,
            frustums: true,
            map: true,
            axes: true,
            frustum_images: false,
            frustum_opacity: 0.85,
            frustum_image_cameras: None,
        }
    }
}

/// Side panel and camera strip collapse state.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PanelCollapseState {
    #[serde(default)]
    pub left_collapsed: bool,
    #[serde(default)]
    pub right_collapsed: bool,
    #[serde(default = "default_true")]
    pub camera_strip_open: bool,
}

impl Default for PanelCollapseState {
    fn default() -> Self {
        Self {
            left_collapsed: false,
            right_collapsed: false,
            camera_strip_open: true,
        }
    }
}

pub const DEFAULT_LEFT_PX: f64 = 248.0;
pub const DEFAULT_RIGHT_PX: f64 = 268.0;
pub const DEFAULT_STRIP_PX: f64 = 96.0;

pub const MIN_LEFT_PX: f64 = 180.0;
pub const MAX_LEFT_PX: f64 = 480.0;

pub const MIN_RIGHT_PX: f64 = 200.0;
pub const MAX_RIGHT_PX: f64 = 480.0;

pub const MIN_STRIP_PX: f64 = 64.0;
pub const MAX_STRIP_PX: f64 = 240.0;

fn default_left_px() -> f64 {
    DEFAULT_LEFT_PX
}

fn default_right_px() -> f64 {
    DEFAULT_RIGHT_PX
}

fn default_strip_px() -> f64 {
    DEFAULT_STRIP_PX
}

/// Panel and camera strip layout sizes in pixels.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct LayoutSizes {
    #[serde(default = "default_left_px")]
    pub left_px: f64,
    #[serde(default = "default_right_px")]
    pub right_px: f64,
    #[serde(default = "default_strip_px")]
    pub strip_px: f64,
}

impl Default for LayoutSizes {
    fn default() -> Self {
        Self {
            left_px: DEFAULT_LEFT_PX,
            right_px: DEFAULT_RIGHT_PX,
            strip_px: DEFAULT_STRIP_PX,
        }
    }
}

impl LayoutSizes {
    pub fn clamp(&mut self) {
        self.left_px = self.left_px.clamp(MIN_LEFT_PX, MAX_LEFT_PX);
        self.right_px = self.right_px.clamp(MIN_RIGHT_PX, MAX_RIGHT_PX);
        self.strip_px = self.strip_px.clamp(MIN_STRIP_PX, MAX_STRIP_PX);
    }
}

/// A Griffin download that stopped before it finished.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct PendingDownload {
    pub dataset_id: String,
    pub preset_id: String,
}

/// One cached `coperceive validate` result for a scene directory.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ValidationRecord {
    /// True when the report read one scene, failed none, and had no hard failures.
    pub valid: bool,
    /// `manifest.json` modification time in milliseconds since the epoch when checked.
    pub manifest_mtime_ms: u64,
    /// The most samples any agent has, from the validate report.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub frames: Option<usize>,
    /// First and last pose time (µs), from the validate report.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub time_range_us: Option<(i64, i64)>,
}

/// Persistent desktop application state.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct AppPersistentState {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub last_data_root: Option<String>,

    /// Dedicated storage location for imported and downloaded datasets (default ~/coperceive-data).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub library_root: Option<String>,

    /// Background `coperceive validate` results for library scenes, keyed by scene directory.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub validation_cache: Option<HashMap<String, ValidationRecord>>,

    /// Download updates in the background. Default on.
    #[serde(default = "default_true")]
    pub auto_download_updates: bool,

    /// Set while a catalog download is unfinished so the next launch can resume it.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub pending_download: Option<PendingDownload>,

    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub last_scene_id: Option<String>,

    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub last_sample_index: Option<i64>,

    /// Timestamp of current frame in microseconds (µs).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub last_timestamp_us: Option<i64>,

    /// Legacy field for backwards compatibility with earlier state versions.
    #[serde(default, skip_serializing_if = "Option::is_none", rename = "last_timestamp_ns")]
    pub _legacy_timestamp_ns: Option<i64>,

    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub last_viewpoint: Option<String>,

    /// User's loop choice. Absent until they toggle it; the viewer then
    /// defaults loop on for scenes shorter than 60 s.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub last_loop: Option<bool>,

    /// Explicit user theme override ("light" or "dark"). None means follow system appearance.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub theme_override: Option<String>,

    /// Legacy field from older versions: `last_theme: "dark"`.
    /// Deserialized for backwards compatibility, but ignored and never sets `theme_override`.
    #[serde(default, skip_serializing, rename = "last_theme")]
    pub _legacy_last_theme: Option<String>,

    /// Reopen last session on launch (default true).
    #[serde(default = "default_true")]
    pub reopen_last_session: bool,

    /// Agent visibility mapping (agent_id -> is_visible).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub agent_visibility: Option<HashMap<String, bool>>,

    /// Layer visibility toggles.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub layer_toggles: Option<LayerToggles>,

    /// Selected camera sensor ID (e.g. "vehicle1/cam_front").
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub selected_camera: Option<String>,

    /// Split view enabled state.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub split_view: Option<bool>,

    /// Panel collapse state.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub panel_collapse: Option<PanelCollapseState>,

    /// Resizable panel and camera strip layout sizes in pixels.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub layout: Option<LayoutSizes>,

    /// Window geometry and state.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub window_state: Option<WindowState>,

    #[serde(default)]
    pub recent_roots: Vec<String>,

    /// Camera images when preparing a cluster dataset, app-wide: "originals"
    /// (read the dataset's files, no extra disk) or "previews". None = originals.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub camera_images_default: Option<String>,

    /// The same choice per server profile id; it wins over the app-wide default.
    #[serde(default, skip_serializing_if = "HashMap::is_empty")]
    pub camera_images_by_profile: HashMap<String, String>,

    /// Settings → Model runs: the plugin interpreter (`--plugin-python`) New evaluation
    /// starts with for a built-in model, per server profile id. Absent = the manifest's
    /// `environment`. There is no app-wide value: an interpreter path is a cluster's.
    #[serde(default, skip_serializing_if = "HashMap::is_empty")]
    pub plugin_python_by_profile: HashMap<String, String>,

    /// The model codebases registered per server profile id: each server's list as
    /// `model_code_run::SavedCode` documents, kept as plain JSON so that a list this version
    /// cannot read never costs the rest of the state.
    #[serde(default, skip_serializing_if = "HashMap::is_empty")]
    pub model_code_by_profile: HashMap<String, serde_json::Value>,

    /// At the end of a scene, move on to the next prepared one. Off by default.
    #[serde(default)]
    pub auto_next_scene: bool,

    /// The cluster dataset last open per server profile (its detect document),
    /// reopened in the HPC workspace after a restart.
    #[serde(default, skip_serializing_if = "HashMap::is_empty")]
    pub last_cluster_datasets: HashMap<String, serde_json::Value>,

    /// The server whose dataset was open last.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub last_cluster_profile: Option<String>,

    /// After a prepare, open the viewer when the first scene is ready. On by default.
    #[serde(default = "default_true")]
    pub open_first_ready_scene: bool,

    /// Settings → General → "Notify me when a cluster job finishes": a native
    /// notification when a job the app is watching ends. Off by default.
    #[serde(default)]
    pub notify_job_finished: bool,

    /// Settings → Viewer → "Edit boxes": the viewer's edit mode for annotation
    /// patches (v0.2). On by default, also for a file without the key; changed
    /// only from the main window, read by the viewer.
    #[serde(default = "default_true")]
    pub annotation_editing: bool,

    /// Settings → Viewer → "Fault studio": the viewer's fault studio panel (v0.2). On by
    /// default, also for a file without the key; changed only from the main window, read
    /// by the viewer.
    #[serde(default = "default_true")]
    pub fault_studio: bool,

    /// Cap of the local cache of sweeps and images read over SSH (Settings →
    /// "Viewing cache"). 2 GB by default.
    #[serde(default = "default_remote_view_cache_bytes")]
    pub remote_view_cache_bytes: u64,

    /// How the dataset view groups its scenes (Settings → Datasets → "Group
    /// scenes"): "none" (a flat list by scene name), "state" or "day" (the
    /// recording day read from the scene name). "none" by default.
    #[serde(default = "default_dataset_grouping")]
    pub dataset_grouping: String,

    /// The viewer's camera strip (Settings → Viewer → "Camera strip", and the
    /// strip's own toggle): "all" (every camera in one horizontally scrolling
    /// filmstrip) or "agent" (one agent's cameras with Switch agent). "all" by default.
    #[serde(default = "default_camera_strip")]
    pub camera_strip: String,

    /// Seconds of playback the viewer buffers ahead (Settings → Viewer →
    /// "Streaming buffer"): 1, 3 or 5. 3 by default.
    #[serde(default = "default_buffer_target_seconds")]
    pub buffer_target_seconds: u64,

    /// Cap of the viewer's in-memory frame and point cache in bytes (Settings →
    /// Viewer → "Client memory limit"): 256, 512 or 1024 MB. 512 MB by default.
    #[serde(default = "default_client_memory_limit_bytes")]
    pub client_memory_limit_bytes: u64,

    /// Show the small streaming stats line under the viewer's status line. Off
    /// by default: the line is a diagnostic, not part of the normal view.
    #[serde(default)]
    pub show_stream_stats: bool,
    /// Settings → Viewer → Style. "classic" is today's layout and the default.
    #[serde(default = "default_viewer_style")]
    pub viewer_style: String,

    /// Cinema's slow camera drift while playing. On by default; the page turns
    /// it off while the OS asks for reduced motion.
    #[serde(default = "default_true")]
    pub cinema_drift: bool,

    /// Whether the first-run welcome card was dismissed. Off (false) by default.
    #[serde(default)]
    pub welcome_card_dismissed: bool,

    /// Settings → Viewer → "Point size": the lidar point size in CSS pixels a
    /// view starts with, 1–4. 2 by default. The viewer toolbar's Point size
    /// slider keeps a per-view override (`coperceive-view` in localStorage).
    /// Display only: it never changes a stored result.
    #[serde(default = "default_viewer_point_size")]
    pub viewer_point_size: u8,

    /// Settings → Viewer → "Camera view": the viewpoint a viewer starts in, one
    /// of [`VIEWPOINTS`]. None ("Last used", the default) starts in
    /// `last_viewpoint`, as before. A view the scene cannot show still falls
    /// back to orbit. Its own field because the viewer rewrites `last_viewpoint`
    /// on every save.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub default_viewpoint: Option<String>,
}

/// The values "Group scenes" may hold; anything else is ignored.
pub const DATASET_GROUPINGS: [&str; 3] = ["none", "state", "day"];

/// The values "Camera strip" may hold; anything else is ignored.
pub const CAMERA_STRIP_MODES: [&str; 2] = ["all", "agent"];

/// The values "Style" may hold; anything else is ignored.
pub const VIEWER_STYLES: [&str; 4] = ["classic", "studio", "instrument", "cinema"];

fn default_camera_strip() -> String {
    "all".to_string()
}

/// The point sizes "Point size" may hold, in CSS pixels (the toolbar slider's range).
pub const VIEWER_POINT_SIZES: [u8; 4] = [1, 2, 3, 4];

/// The viewpoints "Camera view" may name; anything else is ignored.
pub const VIEWPOINTS: [&str; 5] = ["orbit", "bird", "chase", "drone", "camera"];

fn default_viewer_point_size() -> u8 {
    2
}

/// A point size from a settings update, when it is one of [`VIEWER_POINT_SIZES`].
pub fn viewer_point_size_from(value: &serde_json::Value) -> Option<u8> {
    let size = u8::try_from(value.as_u64()?).ok()?;
    VIEWER_POINT_SIZES.contains(&size).then_some(size)
}

/// A "Camera view" from a settings update: `Some(None)` for null ("Last used"),
/// `Some(Some(view))` for one of [`VIEWPOINTS`], `None` (ignored) otherwise.
pub fn default_viewpoint_from(value: &serde_json::Value) -> Option<Option<String>> {
    if value.is_null() {
        return Some(None);
    }
    let text = value.as_str()?;
    VIEWPOINTS.contains(&text).then(|| Some(text.to_string()))
}

/// A camera strip mode from a settings update, when it is one of [`CAMERA_STRIP_MODES`].
pub fn camera_strip_from(value: &serde_json::Value) -> Option<String> {
    let text = value.as_str()?;
    CAMERA_STRIP_MODES.contains(&text).then(|| text.to_string())
}

/// The buffer targets "Streaming buffer" may hold, in seconds.
pub const BUFFER_TARGET_SECONDS_CHOICES: [u64; 3] = [1, 3, 5];

/// The client memory limits "Client memory limit" may hold, in bytes.
pub const CLIENT_MEMORY_LIMIT_CHOICES_BYTES: [u64; 3] =
    [256 * 1024 * 1024, 512 * 1024 * 1024, 1024 * 1024 * 1024];

fn default_buffer_target_seconds() -> u64 {
    3
}

fn default_client_memory_limit_bytes() -> u64 {
    512 * 1024 * 1024
}

/// A buffer target from a settings update, when it is one of [`BUFFER_TARGET_SECONDS_CHOICES`].
pub fn buffer_target_seconds_from(value: &serde_json::Value) -> Option<u64> {
    let seconds = value.as_u64()?;
    BUFFER_TARGET_SECONDS_CHOICES
        .contains(&seconds)
        .then_some(seconds)
}

/// A client memory limit from a settings update, when it is one of
/// [`CLIENT_MEMORY_LIMIT_CHOICES_BYTES`].
pub fn client_memory_limit_bytes_from(value: &serde_json::Value) -> Option<u64> {
    let bytes = value.as_u64()?;
    CLIENT_MEMORY_LIMIT_CHOICES_BYTES
        .contains(&bytes)
        .then_some(bytes)
}

fn default_viewer_style() -> String {
    "classic".to_string()
}

/// A viewer style from a settings update, when it is one of [`VIEWER_STYLES`].
pub fn viewer_style_from(value: &serde_json::Value) -> Option<String> {
    let text = value.as_str()?;
    VIEWER_STYLES.contains(&text).then(|| text.to_string())
}

fn default_dataset_grouping() -> String {
    "none".to_string()
}

/// A grouping from a settings update, when it is one of [`DATASET_GROUPINGS`].
pub fn dataset_grouping_from(value: &serde_json::Value) -> Option<String> {
    let text = value.as_str()?;
    DATASET_GROUPINGS.contains(&text).then(|| text.to_string())
}

/// Scope controlling which [`AppPersistentState`] keys a JSON patch may mutate.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum StatePatchScope {
    /// Main desktop window and test controller: all supported persistent keys.
    Full,
    /// Viewer webview (`http://127.0.0.1:*`): bounded viewer UI preferences only.
    ViewerOnly,
}

const VIEWER_ALLOWED_PATCH_KEYS: &[&str] = &[
    "scene_id",
    "sample_index",
    "timestamp_us",
    "timestamp_ns",
    "viewpoint",
    "loop",
    "theme_override",
    "theme",
    "dataset_grouping",
    "camera_strip",
    "viewer_style",
    "cinema_drift",
    "viewer_point_size",
    "default_viewpoint",
    "agent_visibility",
    "layer_toggles",
    "selected_camera",
    "split_view",
    "panel_collapse",
    "layout",
];

/// Bounded subset of [`AppPersistentState`] readable by the viewer webview.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ViewerPreferences {
    pub dataset_grouping: String,
    pub camera_strip: String,
    pub viewer_style: String,
    pub cinema_drift: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub theme_override: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub last_loop: Option<bool>,
    /// Streaming settings chosen in the main window's Settings; the viewer only reads them.
    pub buffer_target_seconds: u64,
    pub client_memory_limit_bytes: u64,
    pub show_stream_stats: bool,
    /// Settings → Viewer display defaults; the viewer reads them and Settings in
    /// the viewer window may write them (they are bounded display preferences).
    #[serde(default = "default_viewer_point_size")]
    pub viewer_point_size: u8,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub default_viewpoint: Option<String>,
    /// Settings → Viewer → "Edit boxes"; the viewer window only reads it.
    #[serde(default = "default_true")]
    pub annotation_editing: bool,
    /// Settings → Viewer → "Fault studio"; the viewer window only reads it.
    #[serde(default = "default_true")]
    pub fault_studio: bool,
}

/// Projects only viewer UI preferences out of [`AppPersistentState`].
pub fn viewer_preferences(persistent: &AppPersistentState) -> ViewerPreferences {
    ViewerPreferences {
        dataset_grouping: persistent.dataset_grouping.clone(),
        camera_strip: persistent.camera_strip.clone(),
        viewer_style: persistent.viewer_style.clone(),
        cinema_drift: persistent.cinema_drift,
        theme_override: persistent.theme_override.clone(),
        last_loop: persistent.last_loop,
        buffer_target_seconds: persistent.buffer_target_seconds,
        client_memory_limit_bytes: persistent.client_memory_limit_bytes,
        show_stream_stats: persistent.show_stream_stats,
        viewer_point_size: persistent.viewer_point_size,
        default_viewpoint: persistent.default_viewpoint.clone(),
        annotation_editing: persistent.annotation_editing,
        fault_studio: persistent.fault_studio,
    }
}

/// Applies a validated JSON patch to `persistent` under `scope`.
pub fn apply_state_patch(
    persistent: &mut AppPersistentState,
    val: &serde_json::Value,
    scope: StatePatchScope,
) -> Result<(), String> {
    let obj = val
        .as_object()
        .ok_or_else(|| "State patch must be a JSON object".to_string())?;
    if scope == StatePatchScope::ViewerOnly {
        for key in obj.keys() {
            if !VIEWER_ALLOWED_PATCH_KEYS.contains(&key.as_str()) {
                return Err(format!("Key '{key}' cannot be modified from the viewer window"));
            }
        }
    }

    if let Some(sc) = val.get("scene_id").and_then(|v| v.as_str()) {
        persistent.last_scene_id = Some(sc.to_string());
    }
    if let Some(idx) = val.get("sample_index").and_then(|v| v.as_i64()) {
        persistent.last_sample_index = Some(idx);
    }
    if let Some(ts) = val.get("timestamp_us").and_then(|v| v.as_i64()) {
        persistent.last_timestamp_us = Some(ts);
    } else if let Some(ts) = val.get("timestamp_ns").and_then(|v| v.as_i64()) {
        persistent.last_timestamp_us = Some(ts / 1000);
    }
    if let Some(vp) = val.get("viewpoint").and_then(|v| v.as_str()) {
        persistent.last_viewpoint = Some(vp.to_string());
    }
    if let Some(looping) = val.get("loop").and_then(|v| v.as_bool()) {
        persistent.last_loop = Some(looping);
    }
    if let Some(th) = val.get("theme_override") {
        if th.is_null() {
            persistent.theme_override = None;
        } else if let Some(s) = th.as_str() {
            if s == "light" || s == "dark" {
                persistent.theme_override = Some(s.to_string());
            }
        }
    } else if let Some(th) = val.get("theme").and_then(|v| v.as_str()) {
        if th == "light" || th == "dark" {
            persistent.theme_override = Some(th.to_string());
        }
    }
    if let Some(grouping) = val.get("dataset_grouping").and_then(dataset_grouping_from) {
        persistent.dataset_grouping = grouping;
    }
    if let Some(strip) = val.get("camera_strip").and_then(camera_strip_from) {
        persistent.camera_strip = strip;
    }
    if let Some(style) = val.get("viewer_style").and_then(viewer_style_from) {
        persistent.viewer_style = style;
    }
    if let Some(drift) = val.get("cinema_drift").and_then(|v| v.as_bool()) {
        persistent.cinema_drift = drift;
    }
    if let Some(size) = val.get("viewer_point_size").and_then(viewer_point_size_from) {
        persistent.viewer_point_size = size;
    }
    if let Some(view) = val.get("default_viewpoint").and_then(default_viewpoint_from) {
        persistent.default_viewpoint = view;
    }
    if let Some(vis) = val.get("agent_visibility") {
        if let Ok(map) = serde_json::from_value::<HashMap<String, bool>>(vis.clone()) {
            persistent.agent_visibility = Some(map);
        }
    }
    if let Some(layers) = val.get("layer_toggles") {
        if let Ok(lt) = serde_json::from_value::<LayerToggles>(layers.clone()) {
            persistent.layer_toggles = Some(lt);
        }
    }
    if let Some(cam) = val.get("selected_camera").and_then(|v| v.as_str()) {
        persistent.selected_camera = Some(cam.to_string());
    }
    if let Some(split) = val.get("split_view").and_then(|v| v.as_bool()) {
        persistent.split_view = Some(split);
    }
    if let Some(panels) = val.get("panel_collapse") {
        if let Ok(pcs) = serde_json::from_value::<PanelCollapseState>(panels.clone()) {
            persistent.panel_collapse = Some(pcs);
        }
    }
    if let Some(l) = val.get("layout") {
        if let Ok(mut layout) = serde_json::from_value::<LayoutSizes>(l.clone()) {
            layout.clamp();
            persistent.layout = Some(layout);
        }
    }

    if scope == StatePatchScope::Full {
        if let Some(reopen) = val.get("reopen_last_session").and_then(|v| v.as_bool()) {
            persistent.reopen_last_session = reopen;
        }
        if let Some(auto_next) = val.get("auto_next_scene").and_then(|v| v.as_bool()) {
            persistent.auto_next_scene = auto_next;
        }
        if let Some(open_first) = val.get("open_first_ready_scene").and_then(|v| v.as_bool()) {
            persistent.open_first_ready_scene = open_first;
        }
        if let Some(notify) = val.get("notify_job_finished").and_then(|v| v.as_bool()) {
            persistent.notify_job_finished = notify;
        }
        if let Some(on) = val.get("annotation_editing").and_then(|v| v.as_bool()) {
            persistent.annotation_editing = on;
        }
        if let Some(on) = val.get("fault_studio").and_then(|v| v.as_bool()) {
            persistent.fault_studio = on;
        }
        if let Some(win) = val.get("window_state") {
            if let Ok(ws) = serde_json::from_value::<WindowState>(win.clone()) {
                persistent.window_state = Some(ws);
            }
        }
        if let Some(seconds) = val.get("buffer_target_seconds").and_then(buffer_target_seconds_from) {
            persistent.buffer_target_seconds = seconds;
        }
        if let Some(bytes) = val
            .get("client_memory_limit_bytes")
            .and_then(client_memory_limit_bytes_from)
        {
            persistent.client_memory_limit_bytes = bytes;
        }
        if let Some(show) = val.get("show_stream_stats").and_then(|v| v.as_bool()) {
            persistent.show_stream_stats = show;
        }
    }

    Ok(())
}

pub const DEFAULT_REMOTE_VIEW_CACHE_BYTES: u64 = 2 * 1024 * 1024 * 1024;
pub const MIN_REMOTE_VIEW_CACHE_BYTES: u64 = 256 * 1024 * 1024;

fn default_remote_view_cache_bytes() -> u64 {
    DEFAULT_REMOTE_VIEW_CACHE_BYTES
}

/// Camera-image modes for cluster dataset preparation.
pub const CAMERA_IMAGE_MODES: [&str; 2] = ["originals", "previews"];

/// What the next prepare preview starts with, and where that came from.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct CameraImagesSetting {
    pub default: String,
    pub profile: Option<String>,
    pub effective: String,
}

impl AppPersistentState {
    /// A server's default plugin interpreter for New evaluation, if one is set.
    pub fn plugin_python(&self, profile_id: &str) -> Option<String> {
        self.plugin_python_by_profile.get(profile_id).cloned()
    }

    /// Set (or, with `None` or an empty path, clear) a server's default plugin
    /// interpreter. Checked as a run's is: a full path, no line break.
    pub fn set_plugin_python(&mut self, profile_id: &str, path: Option<&str>) -> Result<(), String> {
        match path.filter(|path| !path.trim().is_empty()) {
            Some(path) => {
                crate::run_plan::validate_plugin_python(path)?;
                self.plugin_python_by_profile
                    .insert(profile_id.to_string(), path.to_string());
            }
            None => {
                self.plugin_python_by_profile.remove(profile_id);
            }
        }
        Ok(())
    }

    pub fn camera_images(&self, profile_id: Option<&str>) -> CameraImagesSetting {
        let valid = |mode: &String| CAMERA_IMAGE_MODES.contains(&mode.as_str());
        let default = self
            .camera_images_default
            .clone()
            .filter(valid)
            .unwrap_or_else(|| "originals".to_string());
        let profile = profile_id
            .and_then(|id| self.camera_images_by_profile.get(id))
            .cloned()
            .filter(valid);
        let effective = profile.clone().unwrap_or_else(|| default.clone());
        CameraImagesSetting {
            default,
            profile,
            effective,
        }
    }

    /// Set the per-profile choice (or the app-wide one without a profile);
    /// `None` clears it so the fallback applies.
    pub fn set_camera_images(
        &mut self,
        profile_id: Option<&str>,
        mode: Option<&str>,
    ) -> Result<(), String> {
        if let Some(mode) = mode {
            if !CAMERA_IMAGE_MODES.contains(&mode) {
                return Err(format!(
                    "Camera images must be \"originals\" or \"previews\", not {mode:?}."
                ));
            }
        }
        match (profile_id, mode) {
            (Some(id), Some(mode)) => {
                self.camera_images_by_profile
                    .insert(id.to_string(), mode.to_string());
            }
            (Some(id), None) => {
                self.camera_images_by_profile.remove(id);
            }
            (None, mode) => self.camera_images_default = mode.map(str::to_string),
        }
        Ok(())
    }
}

/// Returns the default library location: ~/coperceive-data.
pub fn default_library_root() -> PathBuf {
    crate::platform::default_library_root()
}

impl Default for AppPersistentState {
    fn default() -> Self {
        Self {
            last_data_root: None,
            library_root: None,
            validation_cache: None,
            auto_download_updates: true,
            pending_download: None,
            last_scene_id: None,
            last_sample_index: None,
            last_timestamp_us: None,
            _legacy_timestamp_ns: None,
            last_viewpoint: Some("orbit".into()),
            last_loop: None,
            theme_override: None,
            _legacy_last_theme: None,
            reopen_last_session: true,
            agent_visibility: None,
            layer_toggles: Some(LayerToggles::default()),
            selected_camera: None,
            split_view: None,
            panel_collapse: Some(PanelCollapseState::default()),
            layout: None,
            window_state: None,
            recent_roots: Vec::new(),
            camera_images_default: None,
            camera_images_by_profile: HashMap::new(),
            plugin_python_by_profile: HashMap::new(),
            model_code_by_profile: HashMap::new(),
            auto_next_scene: false,
            last_cluster_datasets: HashMap::new(),
            last_cluster_profile: None,
            open_first_ready_scene: true,
            notify_job_finished: false,
            annotation_editing: true,
            fault_studio: true,
            remote_view_cache_bytes: DEFAULT_REMOTE_VIEW_CACHE_BYTES,
            dataset_grouping: default_dataset_grouping(),
            camera_strip: default_camera_strip(),
            buffer_target_seconds: default_buffer_target_seconds(),
            client_memory_limit_bytes: default_client_memory_limit_bytes(),
            show_stream_stats: false,
            viewer_style: default_viewer_style(),
            cinema_drift: true,
            welcome_card_dismissed: false,
            viewer_point_size: default_viewer_point_size(),
            default_viewpoint: None,
        }
    }
}

/// Resolves the default persistent state file path for Coperceive desktop.
///
/// macOS: `~/Library/Application Support/nl.adarsh.coperceive/state.json`
/// Other Unix: `$XDG_DATA_HOME/nl.adarsh.coperceive/state.json` or `~/.local/share/nl.adarsh.coperceive/state.json`
///
/// `COPERCEIVE_STATE_DIR` overrides the directory, as for `servers.json` (the
/// e2e harnesses set it so the real store is untouched).
pub fn get_state_file_path() -> PathBuf {
    crate::platform::get_state_file_path()
}

/// Adds a dataset root path to the front of `recent_roots`, deduplicating and
/// capping to `MAX_RECENT_ROOTS`.
pub fn add_recent_root(state: &mut AppPersistentState, root: &str) {
    let trimmed = root.trim();
    if trimmed.is_empty() {
        return;
    }
    state.recent_roots.retain(|r| r != trimmed);
    state.recent_roots.insert(0, trimmed.to_string());
    if state.recent_roots.len() > MAX_RECENT_ROOTS {
        state.recent_roots.truncate(MAX_RECENT_ROOTS);
    }
}

/// Returns true when the remembered recent-roots menu items need updating.
pub fn recent_roots_changed(previous: &[String], updated: &[String]) -> bool {
    previous != updated
}

fn name_ends_with_partial(path: &Path) -> bool {
    path.file_name()
        .and_then(|name| name.to_str())
        .is_some_and(|name| name.ends_with(".partial"))
}

/// A working folder of a preparation (`.old-<scene>`), which no scene list shows.
fn name_is_hidden(path: &Path) -> bool {
    path.file_name()
        .and_then(|name| name.to_str())
        .is_some_and(|name| name.starts_with('.'))
}

/// Validates whether a directory is a valid Coperceive dataset root.
///
/// A valid dataset root is an existing directory that either:
/// 1. Directly contains `manifest.json` and `COMPLETE.json` (single scene root), or
/// 2. Contains at least one direct subdirectory containing `manifest.json` and `COMPLETE.json` (multi-scene root).
/// A restored scene id is usable only when it is a plain name and that scene is
/// still present under the current library/data root.
pub fn restored_scene_exists(root: &Path, scene_id: &str) -> bool {
    let trimmed = scene_id.trim();
    if trimmed.is_empty()
        || trimmed == "."
        || trimmed == ".."
        || trimmed.contains('/')
        || trimmed.contains('\\')
        || trimmed.starts_with('.')
    {
        return false;
    }
    root.join(trimmed).is_dir()
}

pub fn validate_dataset_root(path: &Path) -> Result<(), String> {
    if !path.exists() {
        return Err(format!("Dataset directory does not exist: {}", path.display()));
    }
    if !path.is_dir() {
        return Err(format!("Path is not a directory: {}", path.display()));
    }

    if !name_ends_with_partial(path)
        && path.join("manifest.json").is_file()
        && path.join("COMPLETE.json").is_file()
    {
        return Ok(());
    }

    let entries = fs::read_dir(path).map_err(|e| format!("Cannot read directory: {}", e))?;
    for entry in entries.flatten() {
        let child_path = entry.path();
        if child_path.is_dir()
            && !name_ends_with_partial(&child_path)
            && !name_is_hidden(&child_path)
            && child_path.join("manifest.json").is_file()
            && child_path.join("COMPLETE.json").is_file()
        {
            return Ok(());
        }
    }

    Err(format!(
        "No coperceive scenes in {}. A scene folder contains manifest.json and COMPLETE.json.",
        path.display()
    ))
}

/// Coalescing window for fire-and-forget state writes (at most 1 write per 500 ms).
pub const COALESCE_INTERVAL: Duration = Duration::from_millis(500);

/// Maximum time an error-returning command waits for a checked state save.
pub const CHECKED_SAVE_TIMEOUT: Duration = Duration::from_secs(2);

/// Maximum time a quit path waits for the final synchronous state flush.
pub const EXIT_FLUSH_TIMEOUT: Duration = Duration::from_secs(2);

static TEMP_FILE_SEQ: AtomicU64 = AtomicU64::new(0);
static DEFAULT_WRITER: OnceLock<StateWriter> = OnceLock::new();

fn default_writer() -> &'static StateWriter {
    DEFAULT_WRITER.get_or_init(|| StateWriter::new(get_state_file_path(), COALESCE_INTERVAL))
}

/// Removes stale `state.json.tmp.*` files left behind by a prior crash between
/// temporary write and atomic rename. Never follows symlinks or removes directories.
pub fn cleanup_stale_temp_files(state_path: &Path) -> usize {
    let Some(parent) = state_path.parent() else {
        return 0;
    };
    let Some(file_name) = state_path.file_name().and_then(|n| n.to_str()) else {
        return 0;
    };
    let prefix = format!("{file_name}.tmp.");
    let Ok(entries) = fs::read_dir(parent) else {
        return 0;
    };
    let mut removed = 0usize;
    for entry in entries.flatten() {
        let name = entry.file_name();
        let Some(name_str) = name.to_str() else {
            continue;
        };
        if !name_str.starts_with(&prefix) {
            continue;
        }
        let path = entry.path();
        if let Ok(meta) = fs::symlink_metadata(&path) {
            if meta.file_type().is_file() && fs::remove_file(&path).is_ok() {
                removed += 1;
            }
        }
    }
    if removed > 0 {
        eprintln!("[state] cleaned up {removed} stale temporary state file(s)");
    }
    removed
}

fn write_state_atomic_inner(
    state: &AppPersistentState,
    path: &Path,
    dir_acl_verified: &AtomicBool,
    icacls_calls: &AtomicUsize,
    crash_before_rename: Option<&AtomicBool>,
) -> Result<(), String> {
    if let Some(parent) = path.parent() {
        if !parent.exists() {
            fs::create_dir_all(parent).map_err(|e| {
                format!("Failed to create state directory {}: {}", parent.display(), e)
            })?;
            #[cfg(unix)]
            {
                let _ = fs::set_permissions(parent, fs::Permissions::from_mode(0o700));
            }
        }

        #[cfg(target_os = "windows")]
        {
            if !dir_acl_verified.load(Ordering::Acquire) {
                icacls_calls.fetch_add(1, Ordering::Relaxed);
                match crate::platform::protect_dir_current_user(parent) {
                    Ok(()) => {
                        dir_acl_verified.store(true, Ordering::Release);
                    }
                    Err(err) => {
                        eprintln!(
                            "[state] warning: failed to protect state directory {}: {err}",
                            parent.display()
                        );
                    }
                }
            }
        }
    }
    #[cfg(not(target_os = "windows"))]
    let _ = icacls_calls;

    let serialized = serde_json::to_string_pretty(state)
        .map_err(|e| format!("Failed to serialize application state: {}", e))?;

    let parent = path.parent().unwrap_or_else(|| Path::new("."));
    let file_name = path
        .file_name()
        .and_then(|n| n.to_str())
        .unwrap_or("state.json");
    let seq = TEMP_FILE_SEQ.fetch_add(1, Ordering::Relaxed);
    let tmp_path = parent.join(format!("{file_name}.tmp.{}.{seq}", std::process::id()));

    {
        let mut opts = fs::OpenOptions::new();
        opts.create_new(true).write(true);
        #[cfg(unix)]
        opts.mode(0o600);

        let mut file = opts.open(&tmp_path).map_err(|e| {
            format!(
                "Failed to open temporary state file {}: {}",
                tmp_path.display(),
                e
            )
        })?;

        #[cfg(unix)]
        {
            let _ = fs::set_permissions(&tmp_path, fs::Permissions::from_mode(0o600));
        }

        if let Err(e) = file
            .write_all(serialized.as_bytes())
            .and_then(|()| file.flush())
            .and_then(|()| file.sync_all())
        {
            drop(file);
            let _ = fs::remove_file(&tmp_path);
            return Err(format!("Failed to write temporary state file: {e}"));
        }
    }

    if let Some(flag) = crash_before_rename {
        if flag.load(Ordering::SeqCst) {
            return Err("simulated crash before rename".to_string());
        }
    }

    if let Err(e) = fs::rename(&tmp_path, path) {
        let _ = fs::remove_file(&tmp_path);
        return Err(format!(
            "Failed to rename state file {} -> {}: {}",
            tmp_path.display(),
            path.display(),
            e
        ));
    }

    Ok(())
}

struct WriterInner {
    cached: Option<AppPersistentState>,
    pending: Option<AppPersistentState>,
    first_pending_at: Option<Instant>,
    waiters: Vec<mpsc::SyncSender<Result<(), String>>>,
    immediate: bool,
    /// The writer has taken a snapshot and is still writing it.
    writing: bool,
    wait_for_new_request: bool,
    shutdown: bool,
}

/// Single background state writer that coalesces fire-and-forget writes,
/// serializes full-state snapshots, performs atomic temp-file + rename writes,
/// and flushes synchronously on quit within a bounded timeout.
pub struct StateWriter {
    path: PathBuf,
    inner: Arc<(Mutex<WriterInner>, Condvar)>,
    write_count: Arc<AtomicUsize>,
    icacls_calls: Arc<AtomicUsize>,
    crash_before_rename: Arc<AtomicBool>,
    worker: Option<std::thread::JoinHandle<()>>,
}

impl StateWriter {
    pub fn new(path: PathBuf, coalesce_interval: Duration) -> Self {
        let _ = cleanup_stale_temp_files(&path);
        let inner = Arc::new((
            Mutex::new(WriterInner {
                cached: None,
                pending: None,
                first_pending_at: None,
                waiters: Vec::new(),
                immediate: false,
                writing: false,
                wait_for_new_request: false,
                shutdown: false,
            }),
            Condvar::new(),
        ));
        let write_count = Arc::new(AtomicUsize::new(0));
        let icacls_calls = Arc::new(AtomicUsize::new(0));
        let crash_before_rename = Arc::new(AtomicBool::new(false));

        let inner_bg = Arc::clone(&inner);
        let path_bg = path.clone();
        let write_count_bg = Arc::clone(&write_count);
        let icacls_bg = Arc::clone(&icacls_calls);
        let crash_bg = Arc::clone(&crash_before_rename);

        let worker = std::thread::Builder::new()
            .name("state-writer".to_string())
            .spawn(move || {
                let mut last_write: Option<Instant> = None;
                let dir_acl_verified = AtomicBool::new(false);
                loop {
                    let (snapshot, waiters) = {
                        let (lock, cvar) = &*inner_bg;
                        let mut guard = match lock.lock() {
                            Ok(g) => g,
                            Err(poisoned) => poisoned.into_inner(),
                        };
                        loop {
                            if guard.shutdown && guard.pending.is_none() {
                                for tx in guard.waiters.drain(..) {
                                    let _ = tx.try_send(Ok(()));
                                }
                                return;
                            }
                            if guard.pending.is_none() {
                                // A flush that waited for the write just finished is answered here.
                                guard.immediate = false;
                                for tx in guard.waiters.drain(..) {
                                    let _ = tx.try_send(Ok(()));
                                }
                                guard = match cvar.wait(guard) {
                                    Ok(g) => g,
                                    Err(poisoned) => poisoned.into_inner(),
                                };
                                continue;
                            }
                            if guard.wait_for_new_request && !guard.immediate && !guard.shutdown {
                                guard = match cvar.wait(guard) {
                                    Ok(g) => g,
                                    Err(poisoned) => poisoned.into_inner(),
                                };
                                continue;
                            }
                            if !guard.immediate && !guard.shutdown {
                                let now = Instant::now();
                                let mut wait_for = Duration::ZERO;
                                if let Some(first) = guard.first_pending_at {
                                    let target = first + coalesce_interval;
                                    if target > now {
                                        wait_for = wait_for.max(target - now);
                                    }
                                }
                                if let Some(prev) = last_write {
                                    let target = prev + coalesce_interval;
                                    if target > now {
                                        wait_for = wait_for.max(target - now);
                                    }
                                }
                                if !wait_for.is_zero() {
                                    let (g, _) = match cvar.wait_timeout(guard, wait_for) {
                                        Ok(res) => res,
                                        Err(poisoned) => poisoned.into_inner(),
                                    };
                                    guard = g;
                                    continue;
                                }
                            }
                            let snap = guard.pending.take().expect("pending checked above");
                            guard.first_pending_at = None;
                            let ws: Vec<_> = guard.waiters.drain(..).collect();
                            guard.immediate = false;
                            guard.writing = true;
                            guard.wait_for_new_request = false;
                            break (snap, ws);
                        }
                    };

                    let res = write_state_atomic_inner(
                        &snapshot,
                        &path_bg,
                        &dir_acl_verified,
                        &icacls_bg,
                        Some(&crash_bg),
                    );
                    last_write = Some(Instant::now());
                    if let Err(err) = &res {
                        eprintln!("[state] save failed: {err}"); // before the lock: this can block
                    }
                    {
                        let (lock, _) = &*inner_bg;
                        let mut guard = match lock.lock() {
                            Ok(g) => g,
                            Err(poisoned) => poisoned.into_inner(),
                        };
                        guard.writing = false;
                        if res.is_ok() {
                            write_count_bg.fetch_add(1, Ordering::Relaxed);
                        } else if guard.pending.is_none() {
                            guard.pending = Some(snapshot);
                            guard.first_pending_at = Some(Instant::now());
                            guard.wait_for_new_request = true;
                        }
                    }
                    for tx in waiters {
                        let _ = tx.try_send(res.clone());
                    }
                }
            })
            .expect("spawn state-writer thread");

        Self {
            path,
            inner,
            write_count,
            icacls_calls,
            crash_before_rename,
            worker: Some(worker),
        }
    }

    /// Returns the newest in-memory full state snapshot, loading from disk on first access.
    pub fn current_snapshot(&self) -> AppPersistentState {
        let (lock, _) = &*self.inner;
        let mut guard = match lock.lock() {
            Ok(g) => g,
            Err(poisoned) => poisoned.into_inner(),
        };
        if let Some(ref cached) = guard.cached {
            return cached.clone();
        }
        let loaded = load_state_from_path(&self.path);
        guard.cached = Some(loaded.clone());
        loaded
    }

    /// Enqueues a full-state snapshot for coalesced fire-and-forget writing.
    pub fn request_save(&self, state: AppPersistentState) {
        let (lock, cvar) = &*self.inner;
        let mut guard = match lock.lock() {
            Ok(g) => g,
            Err(poisoned) => poisoned.into_inner(),
        };
        guard.cached = Some(state.clone());
        if guard.pending.is_none() {
            guard.first_pending_at = Some(Instant::now());
        }
        guard.pending = Some(state);
        guard.wait_for_new_request = false;
        cvar.notify_one();
    }

    /// Applies `f` to the canonical in-memory state under lock and enqueues the
    /// full updated snapshot for coalesced fire-and-forget writing.
    pub fn mutate_and_save<F, R>(&self, f: F) -> R
    where
        F: FnOnce(&mut AppPersistentState) -> R,
    {
        let (lock, cvar) = &*self.inner;
        let mut guard = match lock.lock() {
            Ok(g) => g,
            Err(poisoned) => poisoned.into_inner(),
        };
        if guard.cached.is_none() {
            guard.cached = Some(load_state_from_path(&self.path));
        }
        let state = guard.cached.as_mut().expect("cached initialized");
        let out = f(state);
        let snapshot = state.clone();
        if guard.pending.is_none() {
            guard.first_pending_at = Some(Instant::now());
        }
        guard.pending = Some(snapshot);
        guard.wait_for_new_request = false;
        cvar.notify_one();
        out
    }

    /// Enqueues `state`, wakes the writer immediately, and waits up to `timeout`
    /// for the write result. Must not be called synchronously on the UI event loop.
    pub fn save_state_checked(
        &self,
        state: AppPersistentState,
        timeout: Duration,
    ) -> Result<(), String> {
        let (tx, rx) = mpsc::sync_channel(1);
        {
            let (lock, cvar) = &*self.inner;
            let mut guard = match lock.lock() {
                Ok(g) => g,
                Err(poisoned) => poisoned.into_inner(),
            };
            guard.cached = Some(state.clone());
            if guard.pending.is_none() {
                guard.first_pending_at = Some(Instant::now());
            }
            guard.pending = Some(state);
            guard.immediate = true;
            guard.wait_for_new_request = false;
            guard.waiters.push(tx);
            cvar.notify_one();
        }
        match rx.recv_timeout(timeout) {
            Ok(res) => res,
            Err(_) => Err(format!(
                "Timed out waiting {} ms for state save",
                timeout.as_millis()
            )),
        }
    }

    /// Applies `f` to a draft copy of the canonical state; if `f` returns `Ok(val)`,
    /// commits the updated full snapshot, triggers an immediate write, and waits up to `timeout`.
    pub fn mutate_and_save_checked<F, R>(&self, f: F, timeout: Duration) -> Result<R, String>
    where
        F: FnOnce(&mut AppPersistentState) -> Result<R, String>,
    {
        let (tx, rx) = mpsc::sync_channel(1);
        let result_val = {
            let (lock, cvar) = &*self.inner;
            let mut guard = match lock.lock() {
                Ok(g) => g,
                Err(poisoned) => poisoned.into_inner(),
            };
            if guard.cached.is_none() {
                guard.cached = Some(load_state_from_path(&self.path));
            }
            let mut draft = guard.cached.as_ref().expect("cached initialized").clone();
            let val = f(&mut draft)?;
            guard.cached = Some(draft.clone());
            if guard.pending.is_none() {
                guard.first_pending_at = Some(Instant::now());
            }
            guard.pending = Some(draft);
            guard.immediate = true;
            guard.wait_for_new_request = false;
            guard.waiters.push(tx);
            cvar.notify_one();
            val
        };
        match rx.recv_timeout(timeout) {
            Ok(Ok(())) => Ok(result_val),
            Ok(Err(e)) => Err(e),
            Err(_) => Err(format!(
                "Timed out waiting {} ms for state save",
                timeout.as_millis()
            )),
        }
    }

    /// Flushes any pending state synchronously on exit, bounded by `timeout`. Waits for a write
    /// that is already running too; when that one fails, it is tried once more.
    pub fn flush_on_exit(&self, timeout: Duration) -> Result<(), String> {
        let (tx, rx) = mpsc::sync_channel(1);
        {
            let (lock, cvar) = &*self.inner;
            let mut guard = match lock.lock() {
                Ok(g) => g,
                Err(poisoned) => poisoned.into_inner(),
            };
            if guard.pending.is_none() && !guard.writing {
                return Ok(());
            }
            guard.immediate = true;
            guard.wait_for_new_request = false;
            guard.waiters.push(tx);
            cvar.notify_one();
        }
        match rx.recv_timeout(timeout) {
            Ok(res) => res,
            Err(_) => {
                let msg = format!(
                    "flush on exit timed out after {} ms",
                    timeout.as_millis()
                );
                eprintln!("[state] {msg}");
                Err(msg)
            }
        }
    }

    pub fn write_count(&self) -> usize {
        self.write_count.load(Ordering::Relaxed)
    }

    pub fn icacls_call_count(&self) -> usize {
        self.icacls_calls.load(Ordering::Relaxed)
    }

    #[cfg(test)]
    pub fn set_crash_before_rename(&self, crash: bool) {
        self.crash_before_rename.store(crash, Ordering::SeqCst);
    }
}

impl Drop for StateWriter {
    fn drop(&mut self) {
        {
            let (lock, cvar) = &*self.inner;
            let mut guard = match lock.lock() {
                Ok(g) => g,
                Err(poisoned) => poisoned.into_inner(),
            };
            guard.shutdown = true;
            guard.immediate = true;
            cvar.notify_one();
        }
        if let Some(handle) = self.worker.take() {
            let _ = handle.join();
        }
    }
}

/// Loads persistent application state from the default state path (returning the
/// latest in-memory snapshot if the background writer has already cached one).
///
/// If the file does not exist or contains invalid/corrupt JSON, falls back to
/// `AppPersistentState::default()` safely without crashing.
pub fn load_state() -> AppPersistentState {
    if let Some(writer) = DEFAULT_WRITER.get() {
        return writer.current_snapshot();
    }
    let path = get_state_file_path();
    load_state_from_path(&path)
}

/// Loads persistent application state from a specific path.
pub fn load_state_from_path(path: &Path) -> AppPersistentState {
    if !path.exists() {
        return AppPersistentState::default();
    }

    let contents = match fs::read_to_string(path) {
        Ok(c) => c,
        Err(e) => {
            eprintln!("[state] Warning: failed to read state file {}: {}", path.display(), e);
            return AppPersistentState::default();
        }
    };

    match serde_json::from_str::<AppPersistentState>(&contents) {
        Ok(mut s) => {
            if s.last_timestamp_us.is_none() && s._legacy_timestamp_ns.is_some() {
                s.last_timestamp_us = s._legacy_timestamp_ns.map(|ns| ns / 1000);
            }
            s
        }
        Err(e) => {
            eprintln!(
                "[state] Warning: corrupt state file {}: {}. Falling back to default state.",
                path.display(),
                e
            );
            AppPersistentState::default()
        }
    }
}

/// Enqueues a fire-and-forget mutation on the canonical in-memory state and schedules
/// a coalesced background write (at most 1 write per 500 ms). Never blocks on disk I/O.
pub fn mutate_state<F, R>(f: F) -> R
where
    F: FnOnce(&mut AppPersistentState) -> R,
{
    default_writer().mutate_and_save(f)
}

/// Applies `f` to the canonical state and waits up to [`CHECKED_SAVE_TIMEOUT`] (2 s)
/// for the background writer to persist it. Call from an `async` command via `spawn_blocking`.
pub fn mutate_state_checked<F, R>(f: F) -> Result<R, String>
where
    F: FnOnce(&mut AppPersistentState) -> Result<R, String>,
{
    default_writer().mutate_and_save_checked(f, CHECKED_SAVE_TIMEOUT)
}

/// Flushes any pending state synchronously on app exit, bounded by `timeout`.
pub fn flush_on_exit(timeout: Duration) {
    if let Some(writer) = DEFAULT_WRITER.get() {
        let _ = writer.flush_on_exit(timeout);
    }
}

/// Saves persistent state atomically to a specified path with strict permissions
/// (dir 0700, file 0600 on Unix; current-user directory ACL on Windows).
/// Used by unit tests and custom-path test controllers; app code must use
/// [`mutate_state`] / [`mutate_state_checked`] instead.
pub fn save_state_to_path(state: &AppPersistentState, path: &Path) -> Result<(), String> {
    let acl_verified = AtomicBool::new(false);
    let icacls_calls = AtomicUsize::new(0);
    write_state_atomic_inner(state, path, &acl_verified, &icacls_calls, None)
}

#[cfg(test)]
mod camera_images_tests {
    use super::*;

    #[test]
    fn the_profile_choice_wins_over_the_app_default_which_wins_over_originals() {
        let mut state = AppPersistentState::default();
        assert_eq!(state.camera_images(Some("a")).effective, "originals");
        state.set_camera_images(None, Some("previews")).unwrap();
        assert_eq!(state.camera_images(Some("a")).effective, "previews");
        state.set_camera_images(Some("a"), Some("originals")).unwrap();
        let setting = state.camera_images(Some("a"));
        assert_eq!(
            (setting.default.as_str(), setting.profile.as_deref(), setting.effective.as_str()),
            ("previews", Some("originals"), "originals")
        );
        assert_eq!(state.camera_images(Some("b")).effective, "previews");
        state.set_camera_images(Some("a"), None).unwrap();
        assert_eq!(state.camera_images(Some("a")).effective, "previews");
        assert!(state.set_camera_images(None, Some("all")).is_err());
        let json = serde_json::to_string(&state).unwrap();
        let back: AppPersistentState = serde_json::from_str(&json).unwrap();
        assert_eq!(back.camera_images(Some("b")).effective, "previews");
    }
}

#[cfg(test)]
pub mod tests {
    #[test]
    fn viewer_style_defaults_to_classic_and_accepts_only_known_values() {
        assert_eq!(AppPersistentState::default().viewer_style, "classic");
        assert!(AppPersistentState::default().cinema_drift);
        let old: AppPersistentState = serde_json::from_str("{}").expect("old state");
        assert_eq!(old.viewer_style, "classic");
        assert!(old.cinema_drift);
        for value in VIEWER_STYLES {
            assert_eq!(viewer_style_from(&serde_json::json!(value)).as_deref(), Some(value));
        }
        for value in [serde_json::json!("neon"), serde_json::json!(""), serde_json::json!(1), serde_json::Value::Null] {
            assert_eq!(viewer_style_from(&value), None, "{value}");
        }
    }

    #[test]
    fn camera_strip_defaults_to_all_and_accepts_only_known_values() {
        assert_eq!(AppPersistentState::default().camera_strip, "all");
        // A state.json written before the setting existed reads as the filmstrip.
        let old: AppPersistentState = serde_json::from_str("{}").expect("old state");
        assert_eq!(old.camera_strip, "all");
        for value in CAMERA_STRIP_MODES {
            assert_eq!(camera_strip_from(&serde_json::json!(value)).as_deref(), Some(value));
        }
        for value in [serde_json::json!("one"), serde_json::json!(""), serde_json::json!(2), serde_json::Value::Null] {
            assert_eq!(camera_strip_from(&value), None, "{value}");
        }
    }

    #[test]
    fn streaming_settings_default_to_3s_512mb_and_no_stats_line() {
        let defaults = AppPersistentState::default();
        assert_eq!(defaults.buffer_target_seconds, 3);
        assert_eq!(defaults.client_memory_limit_bytes, 512 * 1024 * 1024);
        assert!(!defaults.show_stream_stats);
        // A state.json written before the settings existed reads as the defaults.
        let old: AppPersistentState = serde_json::from_str("{}").expect("old state");
        assert_eq!(old.buffer_target_seconds, 3);
        assert_eq!(old.client_memory_limit_bytes, 512 * 1024 * 1024);
        assert!(!old.show_stream_stats);
        for seconds in BUFFER_TARGET_SECONDS_CHOICES {
            assert_eq!(
                buffer_target_seconds_from(&serde_json::json!(seconds)),
                Some(seconds)
            );
        }
        for value in [
            serde_json::json!(0),
            serde_json::json!(2),
            serde_json::json!(60),
            serde_json::json!("3"),
            serde_json::Value::Null,
        ] {
            assert_eq!(buffer_target_seconds_from(&value), None, "{value}");
        }
        for bytes in CLIENT_MEMORY_LIMIT_CHOICES_BYTES {
            assert_eq!(
                client_memory_limit_bytes_from(&serde_json::json!(bytes)),
                Some(bytes)
            );
        }
        for value in [
            serde_json::json!(0),
            serde_json::json!(100 * 1024 * 1024),
            serde_json::json!(2u64 * 1024 * 1024 * 1024),
            serde_json::json!("512"),
            serde_json::Value::Null,
        ] {
            assert_eq!(client_memory_limit_bytes_from(&value), None, "{value}");
        }
    }

    #[test]
    fn dataset_grouping_defaults_to_none_and_accepts_only_known_values() {
        assert_eq!(AppPersistentState::default().dataset_grouping, "none");
        // A state.json written before the setting existed reads as "none".
        let old: AppPersistentState = serde_json::from_str("{}").expect("old state");
        assert_eq!(old.dataset_grouping, "none");
        for value in DATASET_GROUPINGS {
            assert_eq!(dataset_grouping_from(&serde_json::json!(value)).as_deref(), Some(value));
        }
        for value in [serde_json::json!("date"), serde_json::json!(""), serde_json::json!(1), serde_json::Value::Null] {
            assert_eq!(dataset_grouping_from(&value), None, "{value}");
        }
    }

    use super::*;

    #[test]
    fn restored_scene_must_still_be_under_the_library_root() {
        let root = std::env::temp_dir().join(format!(
            "coperceive-restore-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .expect("time")
                .as_nanos()
        ));
        std::fs::create_dir_all(root.join("Town03-000")).expect("scene dir");
        assert!(restored_scene_exists(&root, "Town03-000"));
        assert!(!restored_scene_exists(&root, "synth_001"));
        assert!(!restored_scene_exists(&root, "../Town03-000"));
        assert!(!restored_scene_exists(&root, "Town03-000/.."));
        assert!(!restored_scene_exists(&root, "../Town03-000"));
        assert!(!restored_scene_exists(&root, ".hidden"));
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn layer_defaults_keep_points_and_boxes_on() {
        let defaults = LayerToggles::default();
        assert!(defaults.points);
        assert!(defaults.boxes);
        let parsed: LayerToggles = serde_json::from_str("{}").expect("empty layer toggles");
        assert!(parsed.points);
        assert!(parsed.boxes);
        let explicit: LayerToggles =
            serde_json::from_str(r#"{"points":false,"boxes":false}"#).expect("explicit");
        assert!(!explicit.points && !explicit.boxes);
    }

    #[test]
    fn test_state_serialize_deserialize() {
        let mut visibility = HashMap::new();
        visibility.insert("vehicle1".into(), true);
        visibility.insert("drone1".into(), false);

        let state = AppPersistentState {
            last_data_root: Some("/path/to/data".into()),
            library_root: Some("/path/to/coperceive-data".into()),
            validation_cache: None,
            auto_download_updates: true,
            pending_download: None,
            last_scene_id: Some("Town03-000".into()),
            last_sample_index: Some(42),
            last_timestamp_us: Some(4200000),
            _legacy_timestamp_ns: None,
            last_viewpoint: Some("chase".into()),
            last_loop: Some(false),
            theme_override: Some("light".into()),
            _legacy_last_theme: None,
            reopen_last_session: true,
            agent_visibility: Some(visibility),
            layer_toggles: Some(LayerToggles {
                points: true,
                boxes: false,
                frustums: true,
                map: true,
                axes: false,
                frustum_images: false,
                frustum_opacity: 0.75,
                frustum_image_cameras: Some(vec!["veh_01/cam_front".into()]),
            }),
            selected_camera: Some("vehicle1/cam_front".into()),
            split_view: Some(true),
            panel_collapse: Some(PanelCollapseState {
                left_collapsed: true,
                right_collapsed: false,
                camera_strip_open: false,
            }),
            layout: Some(LayoutSizes {
                left_px: 300.0,
                right_px: 320.0,
                strip_px: 110.0,
            }),
            window_state: Some(WindowState {
                width: 1400.0,
                height: 900.0,
                x: 100.0,
                y: 50.0,
                is_maximized: false,
                monitor: Some("Display 1".into()),
                scale_factor: Some(2.0),
            }),
            recent_roots: vec!["/path/to/data".into(), "/path/to/prev".into()],
            camera_images_default: Some("previews".into()),
            camera_images_by_profile: HashMap::from([("cluster-a".into(), "originals".into())]),
            plugin_python_by_profile: HashMap::from([(
                "cluster-a".into(),
                "/opt/envs/opencood-official/bin/python".into(),
            )]),
            model_code_by_profile: HashMap::from([("cluster-a".into(), serde_json::json!([]))]),
            auto_next_scene: true,
            last_cluster_datasets: HashMap::from([("p".into(), serde_json::json!({"path": "/d/opv2v/test"}))]),
            last_cluster_profile: Some("p".into()),
            open_first_ready_scene: false,
            notify_job_finished: true,
            annotation_editing: true,
            fault_studio: true,
            remote_view_cache_bytes: 512 * 1024 * 1024,
            dataset_grouping: "day".into(),
            camera_strip: "agent".into(),
            buffer_target_seconds: 5,
            client_memory_limit_bytes: 1024 * 1024 * 1024,
            show_stream_stats: true,
            viewer_style: "cinema".into(),
            cinema_drift: false,
            welcome_card_dismissed: true,
            viewer_point_size: 3,
            default_viewpoint: Some("bird".into()),
        };

        let json = serde_json::to_string(&state).expect("serialize");
        let deserialized: AppPersistentState = serde_json::from_str(&json).expect("deserialize");
        assert_eq!(state, deserialized);
    }

    #[test]
    fn a_servers_plugin_interpreter_default_is_set_checked_and_cleared() {
        let mut state = AppPersistentState::default();
        assert_eq!(state.plugin_python("cluster-a"), None);
        state
            .set_plugin_python("cluster-a", Some("/opt/envs/opencood official/bin/python"))
            .expect("a full path");
        assert_eq!(
            state.plugin_python("cluster-a").as_deref(),
            Some("/opt/envs/opencood official/bin/python")
        );
        // Another server has its own (none here); an interpreter path is a cluster's.
        assert_eq!(state.plugin_python("cluster-b"), None);
        for bad in ["envs/opencood/bin/python", "/opt/envs/x\n/bin/python"] {
            let error = state.set_plugin_python("cluster-a", Some(bad)).expect_err(bad);
            assert!(error.starts_with("--plugin-python: "), "{error}");
        }
        // A refused value leaves the saved one as it was.
        assert_eq!(
            state.plugin_python("cluster-a").as_deref(),
            Some("/opt/envs/opencood official/bin/python")
        );
        state.set_plugin_python("cluster-a", Some("  ")).expect("blank clears");
        assert_eq!(state.plugin_python("cluster-a"), None);
        state.set_plugin_python("cluster-a", Some("/usr/bin/python3")).expect("set");
        state.set_plugin_python("cluster-a", None).expect("clear");
        assert!(state.plugin_python_by_profile.is_empty());
    }

    #[test]
    fn test_legacy_timestamp_ns_migration() {
        let legacy_json = r#"{
            "last_data_root": "/path/to/data",
            "last_timestamp_ns": 5500000000
        }"#;
        let tmp = std::env::temp_dir().join(format!("coperceive-test-state-legacy-{}", std::process::id()));
        let _ = fs::create_dir_all(&tmp);
        let state_path = tmp.join("state.json");
        fs::write(&state_path, legacy_json).expect("write legacy");

        let loaded = load_state_from_path(&state_path);
        assert_eq!(loaded.last_timestamp_us, Some(5500000));
        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn test_corrupt_state_fallback() {
        let tmp = std::env::temp_dir().join(format!("coperceive-test-state-corrupt-{}", std::process::id()));
        let _ = fs::create_dir_all(&tmp);
        let state_path = tmp.join("state.json");

        fs::write(&state_path, "{ broken json ... ").expect("write corrupt");

        let loaded = load_state_from_path(&state_path);
        assert_eq!(loaded, AppPersistentState::default());
        assert_eq!(loaded.last_viewpoint, Some("orbit".into()));
        assert_eq!(loaded.theme_override, None);

        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn test_legacy_last_theme_does_not_set_theme_override() {
        let tmp = std::env::temp_dir().join(format!("coperceive-test-theme-migration-{}", std::process::id()));
        let _ = fs::create_dir_all(&tmp);
        let state_path = tmp.join("state.json");

        // Old state.json with `last_theme: "dark"`
        fs::write(
            &state_path,
            r#"{"last_data_root":"/tmp","last_theme":"dark","last_scene_id":"synth_001"}"#,
        )
        .expect("write old state");

        let loaded = load_state_from_path(&state_path);
        // Migration rule: an old last_theme alone does not set an override!
        assert_eq!(loaded.theme_override, None);

        // When saved back, last_theme is dropped and theme_override is omitted
        save_state_to_path(&loaded, &state_path).expect("save state");
        let raw = fs::read_to_string(&state_path).expect("read migrated state");
        assert!(!raw.contains("last_theme"), "legacy last_theme should not be re-serialized");
        assert!(!raw.contains("theme_override"), "unset theme_override should not be serialized");

        // An explicit theme_override IS loaded and preserved
        fs::write(
            &state_path,
            r#"{"last_data_root":"/tmp","theme_override":"dark","last_scene_id":"synth_001"}"#,
        )
        .expect("write explicit override state");
        let loaded_override = load_state_from_path(&state_path);
        assert_eq!(loaded_override.theme_override, Some("dark".to_string()));

        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn test_recent_roots_dedup_and_max_5() {
        let mut state = AppPersistentState::default();
        add_recent_root(&mut state, "/data/1");
        add_recent_root(&mut state, "/data/2");
        add_recent_root(&mut state, "/data/3");
        add_recent_root(&mut state, "/data/4");
        add_recent_root(&mut state, "/data/5");
        add_recent_root(&mut state, "/data/6");

        assert_eq!(state.recent_roots.len(), 5);
        assert_eq!(state.recent_roots[0], "/data/6");
        assert_eq!(state.recent_roots[4], "/data/2");

        // Re-adding existing moves it to the front without duplicating
        add_recent_root(&mut state, "/data/3");
        assert_eq!(state.recent_roots.len(), 5);
        assert_eq!(state.recent_roots[0], "/data/3");
        assert_eq!(state.recent_roots[1], "/data/6");
    }

    #[test]
    #[cfg(unix)]
    fn test_permissions_dir_0700_file_0600() {
        let tmp = std::env::temp_dir().join(format!("coperceive-test-perms-{}", std::process::id()));
        let sub = tmp.join("app_support_dir");
        let state_path = sub.join("state.json");

        let mut state = AppPersistentState::default();
        state.last_data_root = Some("/tmp/synth".into());

        save_state_to_path(&state, &state_path).expect("save state");

        let dir_meta = fs::metadata(&sub).expect("dir meta");
        let dir_mode = dir_meta.permissions().mode() & 0o777;
        assert_eq!(dir_mode, 0o700, "Directory mode should be 0700");

        let file_meta = fs::metadata(&state_path).expect("file meta");
        let file_mode = file_meta.permissions().mode() & 0o777;
        assert_eq!(file_mode, 0o600, "State file mode should be 0600");

        let loaded = load_state_from_path(&state_path);
        assert_eq!(loaded.last_data_root, Some("/tmp/synth".into()));

        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn test_validate_dataset_root() {
        let tmp = std::env::temp_dir().join(format!("coperceive-test-validate-{}", std::process::id()));
        let _ = fs::create_dir_all(&tmp);

        // Non-existent path
        assert!(validate_dataset_root(&tmp.join("nonexistent")).is_err());

        // Empty directory: invalid (missing manifest.json and COMPLETE.json)
        let empty_dir = tmp.join("empty");
        let _ = fs::create_dir_all(&empty_dir);
        let err = validate_dataset_root(&empty_dir).unwrap_err();
        assert!(err.contains("No coperceive scenes in"));
        assert!(err.contains("A scene folder contains manifest.json and COMPLETE.json."));

        // Single scene directory with manifest.json only: invalid without COMPLETE.json
        let single_scene = tmp.join("single_scene");
        let _ = fs::create_dir_all(&single_scene);
        fs::write(single_scene.join("manifest.json"), "{}").expect("write manifest");
        assert!(validate_dataset_root(&single_scene).is_err());
        fs::write(single_scene.join("COMPLETE.json"), "{}").expect("write complete");
        assert!(validate_dataset_root(&single_scene).is_ok());

        // Multi-scene root with child containing manifest.json and COMPLETE.json: valid
        let multi_root = tmp.join("multi_root");
        let child_scene = multi_root.join("scene_001");
        let _ = fs::create_dir_all(&child_scene);
        fs::write(child_scene.join("manifest.json"), "{}").expect("write manifest");
        assert!(validate_dataset_root(&multi_root).is_err());
        fs::write(child_scene.join("COMPLETE.json"), "{}").expect("write complete");
        assert!(validate_dataset_root(&multi_root).is_ok());

        // An import still in <scene>.partial/ is not a scene, even with both markers.
        let partial = multi_root.join("scene_002.partial");
        let _ = fs::create_dir_all(&partial);
        fs::write(partial.join("manifest.json"), "{}").expect("write partial manifest");
        fs::write(partial.join("COMPLETE.json"), "{}").expect("write partial complete");
        assert!(validate_dataset_root(&partial).is_err());
        assert!(validate_dataset_root(&multi_root).is_ok());

        let only_partial = tmp.join("only_partial");
        let only_child = only_partial.join("scene_003.partial");
        let _ = fs::create_dir_all(&only_child);
        fs::write(only_child.join("manifest.json"), "{}").expect("write only manifest");
        fs::write(only_child.join("COMPLETE.json"), "{}").expect("write only complete");
        assert!(validate_dataset_root(&only_partial).is_err());

        // Nor is an old scene that a preparation set aside (.old-<scene>).
        let only_set_aside = tmp.join("only_set_aside");
        let set_aside = only_set_aside.join(".old-scene_004");
        let _ = fs::create_dir_all(&set_aside);
        fs::write(set_aside.join("manifest.json"), "{}").expect("write set-aside manifest");
        fs::write(set_aside.join("COMPLETE.json"), "{}").expect("write set-aside complete");
        assert!(validate_dataset_root(&only_set_aside).is_err());

        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn test_frustum_images_layer_toggle_persistence() {
        let json = r#"{
            "layer_toggles": {
                "points": true,
                "boxes": true,
                "frustums": true,
                "map": true,
                "axes": true,
                "frustum_images": false,
                "frustum_opacity": 0.65,
                "frustum_image_cameras": ["veh_01/cam_front", "uav_01/cam_down"]
            }
        }"#;
        let parsed: AppPersistentState = serde_json::from_str(json).expect("parse layer toggles");
        let toggles = parsed.layer_toggles.expect("layer toggles present");
        assert_eq!(toggles.frustum_images, false);
        assert_eq!(toggles.frustum_opacity, 0.65);
        assert_eq!(
            toggles.frustum_image_cameras,
            Some(vec!["veh_01/cam_front".into(), "uav_01/cam_down".into()])
        );
    }

    #[test]
    fn test_window_geometry_round_trip_scale_1_and_2() {
        let initial_logical_x = 132.0;
        let initial_logical_y = 132.0;
        let initial_logical_w = 1400.0;
        let initial_logical_h = 900.0;

        // Test scale 1.0 round trip across multiple simulated launches
        {
            let scale_1 = 1.0;
            let monitor_1 = MonitorInfo {
                name: Some("Standard 1080p Display".into()),
                x: 0.0,
                y: 0.0,
                width: 1920.0,
                height: 1080.0,
                scale_factor: scale_1,
                is_primary: true,
            };
            let monitors_1 = vec![monitor_1.clone()];

            let mut current_state = WindowState {
                x: initial_logical_x,
                y: initial_logical_y,
                width: initial_logical_w,
                height: initial_logical_h,
                is_maximized: false,
                monitor: monitor_1.name.clone(),
                scale_factor: Some(scale_1),
            };

            for relaunch in 1..=5 {
                let (phys_x, phys_y, phys_w, phys_h) = current_state.to_physical(scale_1);
                assert_eq!(phys_x, 132);
                assert_eq!(phys_y, 132);
                assert_eq!(phys_w, 1400);
                assert_eq!(phys_h, 900);

                let saved = WindowState::from_physical(
                    phys_x,
                    phys_y,
                    phys_w,
                    phys_h,
                    scale_1,
                    monitor_1.name.clone(),
                    false,
                );

                let restored = resolve_window_geometry(&saved, &monitors_1);
                assert_eq!(restored.x, initial_logical_x, "scale 1.0 x drifted on relaunch {}", relaunch);
                assert_eq!(restored.y, initial_logical_y, "scale 1.0 y drifted on relaunch {}", relaunch);
                assert_eq!(restored.width, initial_logical_w, "scale 1.0 w drifted on relaunch {}", relaunch);
                assert_eq!(restored.height, initial_logical_h, "scale 1.0 h drifted on relaunch {}", relaunch);
                assert_eq!(restored.scale_factor, Some(scale_1));
                current_state = restored;
            }
        }

        // Test scale 2.0 round trip across multiple simulated launches (prevents y = 132 -> 264 -> 528 drift)
        {
            let scale_2 = 2.0;
            let monitor_2 = MonitorInfo {
                name: Some("Built-in Retina Display".into()),
                x: 0.0,
                y: 0.0,
                width: 1728.0,
                height: 1117.0,
                scale_factor: scale_2,
                is_primary: true,
            };
            let monitors_2 = vec![monitor_2.clone()];

            let mut current_state = WindowState {
                x: initial_logical_x,
                y: initial_logical_y,
                width: initial_logical_w,
                height: initial_logical_h,
                is_maximized: false,
                monitor: monitor_2.name.clone(),
                scale_factor: Some(scale_2),
            };

            for relaunch in 1..=5 {
                let (phys_x, phys_y, phys_w, phys_h) = current_state.to_physical(scale_2);
                assert_eq!(phys_x, 264);
                assert_eq!(phys_y, 264);
                assert_eq!(phys_w, 2800);
                assert_eq!(phys_h, 1800);

                let saved = WindowState::from_physical(
                    phys_x,
                    phys_y,
                    phys_w,
                    phys_h,
                    scale_2,
                    monitor_2.name.clone(),
                    false,
                );

                // Logical coordinates must remain exact: 132, 132, 1400, 900
                assert_eq!(saved.x, initial_logical_x);
                assert_eq!(saved.y, initial_logical_y);
                assert_eq!(saved.width, initial_logical_w);
                assert_eq!(saved.height, initial_logical_h);

                let restored = resolve_window_geometry(&saved, &monitors_2);
                assert_eq!(restored.x, initial_logical_x, "scale 2.0 x drifted on relaunch {}", relaunch);
                assert_eq!(restored.y, initial_logical_y, "scale 2.0 y drifted on relaunch {}", relaunch);
                assert_eq!(restored.width, initial_logical_w, "scale 2.0 w drifted on relaunch {}", relaunch);
                assert_eq!(restored.height, initial_logical_h, "scale 2.0 h drifted on relaunch {}", relaunch);
                assert_eq!(restored.scale_factor, Some(scale_2));
                current_state = restored;
            }
        }
    }

    #[test]
    fn test_window_geometry_clamping() {
        let primary = MonitorInfo {
            name: Some("Primary Display".into()),
            x: 0.0,
            y: 0.0,
            width: 1920.0,
            height: 1080.0,
            scale_factor: 1.0,
            is_primary: true,
        };
        let external = MonitorInfo {
            name: Some("External 4K".into()),
            x: 1920.0,
            y: 0.0,
            width: 2560.0,
            height: 1440.0,
            scale_factor: 2.0,
            is_primary: false,
        };
        let monitors = vec![primary.clone(), external.clone()];

        // Case 1: Partial overflow on existing monitor (>50% overlap) clamps fully inside visible frame
        {
            let saved = WindowState {
                x: 1100.0,
                y: 100.0,
                width: 1000.0,
                height: 800.0,
                is_maximized: false,
                monitor: primary.name.clone(),
                scale_factor: Some(1.0),
            };
            let resolved = resolve_window_geometry(&saved, &monitors);
            // 1100 + 1000 = 2100 > 1920 -> clamped to 1920 - 1000 = 920.0
            assert_eq!(resolved.x, 920.0);
            assert_eq!(resolved.y, 100.0);
            assert_eq!(resolved.width, 1000.0);
            assert_eq!(resolved.height, 800.0);
            assert_eq!(resolved.monitor, primary.name);
        }

        // Case 2: Negative coordinates (overflow top-left, >50% overlap) clamped to 0.0
        {
            let saved = WindowState {
                x: -100.0,
                y: -50.0,
                width: 1000.0,
                height: 800.0,
                is_maximized: false,
                monitor: primary.name.clone(),
                scale_factor: Some(1.0),
            };
            let resolved = resolve_window_geometry(&saved, &monitors);
            assert_eq!(resolved.x, 0.0);
            assert_eq!(resolved.y, 0.0);
            assert_eq!(resolved.width, 1000.0);
            assert_eq!(resolved.height, 800.0);
        }

        // Case 3: Mostly off-screen (<50% overlap) centres on primary monitor
        {
            let saved = WindowState {
                x: 1800.0,
                y: 200.0,
                width: 1000.0,
                height: 800.0,
                is_maximized: false,
                monitor: primary.name.clone(),
                scale_factor: Some(1.0),
            };
            let resolved = resolve_window_geometry(&saved, &monitors);
            // Centred on primary (1920x1080):
            // x = (1920 - 1000) / 2 = 460.0
            // y = (1080 - 800) / 2 = 140.0
            assert_eq!(resolved.x, 460.0);
            assert_eq!(resolved.y, 140.0);
            assert_eq!(resolved.width, 1000.0);
            assert_eq!(resolved.height, 800.0);
        }

        // Case 4: Saved monitor is gone (disconnected) centres on primary monitor
        {
            let saved = WindowState {
                x: 2100.0,
                y: 200.0,
                width: 1200.0,
                height: 800.0,
                is_maximized: false,
                monitor: Some("Disconnected Display".into()),
                scale_factor: Some(2.0),
            };
            let resolved = resolve_window_geometry(&saved, &monitors);
            // Centred on primary:
            // x = (1920 - 1200) / 2 = 360.0
            // y = (1080 - 800) / 2 = 140.0
            assert_eq!(resolved.x, 360.0);
            assert_eq!(resolved.y, 140.0);
            assert_eq!(resolved.width, 1200.0);
            assert_eq!(resolved.height, 800.0);
            assert_eq!(resolved.monitor, primary.name);
        }
    }

    #[test]
    fn test_layout_sizes_default_and_clamp() {
        let mut layout = LayoutSizes::default();
        assert_eq!(layout.left_px, DEFAULT_LEFT_PX);
        assert_eq!(layout.right_px, DEFAULT_RIGHT_PX);
        assert_eq!(layout.strip_px, DEFAULT_STRIP_PX);

        // Clamping lower bounds
        layout.left_px = 50.0;
        layout.right_px = 100.0;
        layout.strip_px = 20.0;
        layout.clamp();
        assert_eq!(layout.left_px, MIN_LEFT_PX);
        assert_eq!(layout.right_px, MIN_RIGHT_PX);
        assert_eq!(layout.strip_px, MIN_STRIP_PX);

        // Clamping upper bounds
        layout.left_px = 999.0;
        layout.right_px = 999.0;
        layout.strip_px = 999.0;
        layout.clamp();
        assert_eq!(layout.left_px, MAX_LEFT_PX);
        assert_eq!(layout.right_px, MAX_RIGHT_PX);
        assert_eq!(layout.strip_px, MAX_STRIP_PX);
    }

    #[test]
    fn test_layout_sizes_state_round_trip() {
        let json_data = serde_json::json!({
            "layout": {
                "left_px": 310.0,
                "right_px": 350.0,
                "strip_px": 120.0
            }
        });
        let state: AppPersistentState = serde_json::from_value(json_data).unwrap();
        assert!(state.layout.is_some());
        let layout = state.layout.unwrap();
        assert_eq!(layout.left_px, 310.0);
        assert_eq!(layout.right_px, 350.0);
        assert_eq!(layout.strip_px, 120.0);

        let serialized = serde_json::to_string(&layout).unwrap();
        let deserialized: LayoutSizes = serde_json::from_str(&serialized).unwrap();
        assert_eq!(deserialized, layout);
    }

    #[test]
    fn test_welcome_card_dismissed_persistence() {
        assert!(!AppPersistentState::default().welcome_card_dismissed);
        let old: AppPersistentState = serde_json::from_str("{}").expect("old state");
        assert!(!old.welcome_card_dismissed, "missing field falls back to false");

        let dismissed: AppPersistentState =
            serde_json::from_str(r#"{"welcome_card_dismissed": true}"#).expect("parse dismissed");
        assert!(dismissed.welcome_card_dismissed);

        let json = serde_json::to_string(&dismissed).expect("serialize");
        let round_trip: AppPersistentState = serde_json::from_str(&json).expect("deserialize");
        assert!(round_trip.welcome_card_dismissed);
    }

    #[test]
    fn test_viewer_scope_patch_allows_ui_prefs_and_rejects_privileged_keys() {
        let mut s = AppPersistentState::default();
        apply_state_patch(
            &mut s,
            &serde_json::json!({
                "camera_strip": "agent",
                "viewer_style": "studio",
                "cinema_drift": false,
                "dataset_grouping": "day",
                "scene_id": "scene_001",
                "sample_index": 12,
                "loop": false,
            }),
            StatePatchScope::ViewerOnly,
        )
        .expect("viewer prefs should apply");
        assert_eq!(s.camera_strip, "agent");
        assert_eq!(s.viewer_style, "studio");
        assert!(!s.cinema_drift);
        assert_eq!(s.dataset_grouping, "day");
        assert_eq!(s.last_scene_id.as_deref(), Some("scene_001"));
        assert_eq!(s.last_sample_index, Some(12));
        assert_eq!(s.last_loop, Some(false));

        for forbidden in [
            serde_json::json!({ "reopen_last_session": false }),
            serde_json::json!({ "library_root": "/tmp/evil" }),
            serde_json::json!({ "last_data_root": "/tmp/evil" }),
            serde_json::json!({ "auto_next_scene": true }),
            serde_json::json!({ "open_first_ready_scene": false }),
            serde_json::json!({ "notify_job_finished": true }),
        ] {
            assert!(
                apply_state_patch(&mut s, &forbidden, StatePatchScope::ViewerOnly).is_err(),
                "viewer scope must reject {forbidden}"
            );
        }

        // Full scope applies main-window settings cleanly.
        apply_state_patch(
            &mut s,
            &serde_json::json!({ "reopen_last_session": false, "auto_next_scene": true }),
            StatePatchScope::Full,
        )
        .expect("full scope should apply");
        assert!(!s.reopen_last_session);
        assert!(s.auto_next_scene);
    }

    /// Feature maps had a preview setting while the feature landed in parts. A state file that
    /// still holds its key is read like any other, whatever the value, and the key is gone
    /// after the next save; no window can set it any more.
    #[test]
    fn a_state_file_with_the_former_feature_maps_setting_is_read_and_the_key_dropped() {
        for value in ["true", "false", "\"later\""] {
            let text = format!("{{\"feature_maps\": {value}, \"show_stream_stats\": true}}");
            let mut s: AppPersistentState = serde_json::from_str(&text).expect("an older state file");
            assert!(s.show_stream_stats, "the other settings are kept");
            let on = serde_json::json!({ "feature_maps": true });
            assert!(apply_state_patch(&mut s, &on, StatePatchScope::ViewerOnly).is_err());
            let saved = serde_json::to_value(&s).expect("serialize");
            assert!(saved.get("feature_maps").is_none());
            let viewer = serde_json::to_value(viewer_preferences(&s)).expect("serialize");
            assert!(viewer.get("feature_maps").is_none());
        }
    }

    /// The job notification setting is opt-in: off in `Default`, off for a state file
    /// written before the setting existed, and changed only by a boolean from the main
    /// window.
    #[test]
    fn job_notifications_are_off_until_the_main_window_turns_them_on() {
        let mut s = AppPersistentState::default();
        assert!(!s.notify_job_finished, "opt-in: off by default");

        let mut json = serde_json::to_value(&s).expect("serialize");
        assert_eq!(json["notify_job_finished"], false);
        json.as_object_mut()
            .expect("the state is a JSON object")
            .remove("notify_job_finished");
        let older: AppPersistentState = serde_json::from_value(json).expect("deserialize");
        assert!(
            !older.notify_job_finished,
            "a file without the key loads with it off"
        );

        let on = serde_json::json!({ "notify_job_finished": true });
        assert!(apply_state_patch(&mut s, &on, StatePatchScope::ViewerOnly).is_err());
        assert!(
            !s.notify_job_finished,
            "the viewer window cannot turn it on"
        );
        apply_state_patch(
            &mut s,
            &serde_json::json!({ "notify_job_finished": "yes" }),
            StatePatchScope::Full,
        )
        .expect("a value of the wrong type is ignored");
        assert!(!s.notify_job_finished);
        apply_state_patch(&mut s, &on, StatePatchScope::Full).expect("full scope applies");
        assert!(s.notify_job_finished);
    }

    /// The experiment builder had a preview setting while it landed in parts. A state file that
    /// still holds its key is read like any other, whatever the value, and the key is gone
    /// after the next save; no window can set it any more.
    #[test]
    fn a_state_file_with_the_former_experiment_builder_setting_is_read_and_the_key_dropped() {
        for value in ["true", "false", "\"later\""] {
            let text =
                format!("{{\"experiment_builder\": {value}, \"notify_job_finished\": true}}");
            let mut s: AppPersistentState = serde_json::from_str(&text).expect("an older file");
            assert!(s.notify_job_finished, "the other settings are kept");
            let on = serde_json::json!({ "experiment_builder": true });
            assert!(apply_state_patch(&mut s, &on, StatePatchScope::ViewerOnly).is_err());
            apply_state_patch(&mut s, &on, StatePatchScope::Full).expect("ignored");
            let saved = serde_json::to_value(&s).expect("serialize");
            assert!(saved.get("experiment_builder").is_none(), "{value}");
        }
    }

    /// Box editing in the viewer is on in `Default` and for a state file written before the
    /// setting existed; only the main window can turn it off, the viewer reads it, and a
    /// saved off stays off.
    #[test]
    fn box_editing_is_on_until_the_main_window_turns_it_off_and_the_viewer_reads_it() {
        let mut s = AppPersistentState::default();
        assert!(s.annotation_editing, "on by default");
        assert!(viewer_preferences(&s).annotation_editing);
        let mut json = serde_json::to_value(&s).expect("serialize");
        json.as_object_mut()
            .expect("an object")
            .remove("annotation_editing");
        let older: AppPersistentState = serde_json::from_value(json).expect("deserialize");
        assert!(
            older.annotation_editing,
            "a file without the key loads with it on"
        );
        let off = serde_json::json!({ "annotation_editing": false });
        assert!(apply_state_patch(&mut s, &off, StatePatchScope::ViewerOnly).is_err());
        assert!(s.annotation_editing, "the viewer window cannot turn it off");
        apply_state_patch(&mut s, &off, StatePatchScope::Full).expect("full scope applies");
        assert!(!s.annotation_editing);
        assert!(
            !viewer_preferences(&s).annotation_editing,
            "the viewer reads it"
        );
        let text = serde_json::to_value(viewer_preferences(&s)).expect("serialize");
        assert_eq!(text["annotation_editing"], serde_json::json!(false));
        let file = serde_json::to_value(&s).expect("serialize");
        let saved: AppPersistentState = serde_json::from_value(file).expect("deserialize");
        assert!(!saved.annotation_editing, "a saved off stays off");
    }

    /// The fault studio is on in `Default` and for a state file written before the setting
    /// existed; only the main window can turn it off, the viewer reads it, and a saved off
    /// stays off.
    #[test]
    fn the_fault_studio_is_on_until_the_main_window_turns_it_off_and_the_viewer_reads_it() {
        let mut s = AppPersistentState::default();
        assert!(s.fault_studio, "on by default");
        assert!(viewer_preferences(&s).fault_studio);
        let mut json = serde_json::to_value(&s).expect("serialize");
        json.as_object_mut()
            .expect("an object")
            .remove("fault_studio");
        let older: AppPersistentState = serde_json::from_value(json).expect("deserialize");
        assert!(
            older.fault_studio,
            "a file without the key loads with it on"
        );
        let off = serde_json::json!({ "fault_studio": false });
        assert!(apply_state_patch(&mut s, &off, StatePatchScope::ViewerOnly).is_err());
        assert!(s.fault_studio, "the viewer window cannot turn it off");
        apply_state_patch(&mut s, &off, StatePatchScope::Full).expect("full scope applies");
        assert!(!s.fault_studio);
        assert!(!viewer_preferences(&s).fault_studio, "the viewer reads it");
        let text = serde_json::to_value(viewer_preferences(&s)).expect("serialize");
        assert_eq!(text["fault_studio"], serde_json::json!(false));
        let file = serde_json::to_value(&s).expect("serialize");
        let saved: AppPersistentState = serde_json::from_value(file).expect("deserialize");
        assert!(!saved.fault_studio, "a saved off stays off");
    }

    /// These two settings of the viewer are separate: turning one on or off leaves
    /// the other as it was, in the state and in what the viewer reads.
    #[test]
    fn box_editing_and_the_fault_studio_are_turned_on_and_off_apart() {
        let mut s = AppPersistentState::default();
        for (patch, editing, studio) in [
            (serde_json::json!({ "fault_studio": false }), true, false),
            (
                serde_json::json!({ "annotation_editing": true }),
                true,
                false,
            ),
            (serde_json::json!({ "fault_studio": true }), true, true),
            (
                serde_json::json!({ "annotation_editing": false }),
                false,
                true,
            ),
            (serde_json::json!({ "fault_studio": false }), false, false),
        ] {
            apply_state_patch(&mut s, &patch, StatePatchScope::Full).expect("full scope applies");
            assert_eq!((s.annotation_editing, s.fault_studio), (editing, studio));
            let read = viewer_preferences(&s);
            assert_eq!(
                (read.annotation_editing, read.fault_studio),
                (editing, studio)
            );
        }
    }

    /// Release-sync guard: the v0.1.2 streaming settings are written from the main
    /// window through the Full scope, refused from the viewer window, and readable
    /// by the viewer through its preferences projection.
    #[test]
    fn test_streaming_settings_patch_scopes_and_viewer_projection() {
        let mut s = AppPersistentState::default();
        apply_state_patch(
            &mut s,
            &serde_json::json!({
                "buffer_target_seconds": 5,
                "client_memory_limit_bytes": 268435456u64,
                "show_stream_stats": true,
            }),
            StatePatchScope::Full,
        )
        .expect("full scope should apply streaming settings");
        assert_eq!(s.buffer_target_seconds, 5);
        assert_eq!(s.client_memory_limit_bytes, 268435456);
        assert!(s.show_stream_stats);

        // Invalid values are ignored, as the controller did before.
        apply_state_patch(
            &mut s,
            &serde_json::json!({ "buffer_target_seconds": 60, "client_memory_limit_bytes": 8192 }),
            StatePatchScope::Full,
        )
        .expect("invalid values are dropped, not errors");
        assert_eq!(s.buffer_target_seconds, 5);
        assert_eq!(s.client_memory_limit_bytes, 268435456);

        assert!(
            apply_state_patch(
                &mut s,
                &serde_json::json!({ "show_stream_stats": false }),
                StatePatchScope::ViewerOnly,
            )
            .is_err(),
            "viewer scope must not write streaming settings"
        );

        let prefs = viewer_preferences(&s);
        assert_eq!(prefs.buffer_target_seconds, 5);
        assert_eq!(prefs.client_memory_limit_bytes, 268435456);
        assert!(prefs.show_stream_stats);
    }

    /// Settings phase 1 (inventory L87 "Point size", L91 "Default camera view"):
    /// the serde default and the hand-written `Default` agree, so a state.json
    /// written before the fields existed reads exactly as a fresh install.
    #[test]
    fn viewer_display_defaults_agree_between_serde_and_default() {
        let fresh = AppPersistentState::default();
        let old: AppPersistentState = serde_json::from_str("{}").expect("old state");
        assert_eq!(fresh.viewer_point_size, 2);
        assert_eq!(old.viewer_point_size, 2);
        assert_eq!(fresh.default_viewpoint, None);
        assert_eq!(old.default_viewpoint, None);
        assert_eq!(fresh.theme_override, None);
        // "Last used" is not serialized, so an unchanged setting leaves state.json as it was.
        let raw = serde_json::to_string(&fresh).expect("serialize");
        assert!(!raw.contains("default_viewpoint"), "{raw}");
        assert!(raw.contains("\"viewer_point_size\":2"), "{raw}");
    }

    #[test]
    fn viewer_display_settings_accept_only_known_values() {
        for size in VIEWER_POINT_SIZES {
            assert_eq!(viewer_point_size_from(&serde_json::json!(size)), Some(size));
        }
        for value in [
            serde_json::json!(0),
            serde_json::json!(5),
            serde_json::json!(256 + 2),
            serde_json::json!(-1),
            serde_json::json!(2.5),
            serde_json::json!("2"),
            serde_json::Value::Null,
        ] {
            assert_eq!(viewer_point_size_from(&value), None, "{value}");
        }
        for view in VIEWPOINTS {
            assert_eq!(
                default_viewpoint_from(&serde_json::json!(view)),
                Some(Some(view.to_string()))
            );
        }
        assert_eq!(default_viewpoint_from(&serde_json::Value::Null), Some(None));
        for value in [serde_json::json!("top"), serde_json::json!(""), serde_json::json!(1), serde_json::json!(true)] {
            assert_eq!(default_viewpoint_from(&value), None, "{value}");
        }

        let mut s = AppPersistentState::default();
        apply_state_patch(
            &mut s,
            &serde_json::json!({ "viewer_point_size": 4, "default_viewpoint": "bird", "theme_override": "dark" }),
            StatePatchScope::Full,
        )
        .expect("full scope applies");
        assert_eq!((s.viewer_point_size, s.default_viewpoint.as_deref(), s.theme_override.as_deref()), (4, Some("bird"), Some("dark")));

        // Bad values are dropped, not errors, and keep the saved value.
        apply_state_patch(
            &mut s,
            &serde_json::json!({ "viewer_point_size": 9, "default_viewpoint": "top", "theme_override": "sepia" }),
            StatePatchScope::Full,
        )
        .expect("invalid values are ignored");
        assert_eq!((s.viewer_point_size, s.default_viewpoint.as_deref(), s.theme_override.as_deref()), (4, Some("bird"), Some("dark")));

        // null is "Last used" / "System".
        apply_state_patch(
            &mut s,
            &serde_json::json!({ "default_viewpoint": null, "theme_override": null }),
            StatePatchScope::Full,
        )
        .expect("null clears");
        assert_eq!((s.default_viewpoint.as_deref(), s.theme_override.as_deref()), (None, None));

        // A patch without the keys leaves them alone (the viewer's frequent saves).
        s.default_viewpoint = Some("chase".into());
        s.theme_override = Some("light".into());
        apply_state_patch(
            &mut s,
            &serde_json::json!({ "viewpoint": "drone", "sample_index": 3 }),
            StatePatchScope::ViewerOnly,
        )
        .expect("viewer save applies");
        assert_eq!(s.last_viewpoint.as_deref(), Some("drone"));
        assert_eq!(s.default_viewpoint.as_deref(), Some("chase"), "last used must not overwrite the setting");
        assert_eq!(s.theme_override.as_deref(), Some("light"), "a viewer save must not wipe the theme");
    }

    /// Settings can render inside the viewer window, whose writes use the
    /// ViewerOnly scope; the three display settings are allowed there and are
    /// readable through the viewer's preferences projection.
    #[test]
    fn viewer_display_settings_patch_from_the_viewer_window_and_project() {
        let mut s = AppPersistentState::default();
        apply_state_patch(
            &mut s,
            &serde_json::json!({ "viewer_point_size": 1, "default_viewpoint": "camera", "theme_override": "light" }),
            StatePatchScope::ViewerOnly,
        )
        .expect("viewer scope allows the display settings");
        assert_eq!(s.viewer_point_size, 1);
        assert_eq!(s.default_viewpoint.as_deref(), Some("camera"));
        assert_eq!(s.theme_override.as_deref(), Some("light"));

        let prefs = viewer_preferences(&s);
        assert_eq!(prefs.viewer_point_size, 1);
        assert_eq!(prefs.default_viewpoint.as_deref(), Some("camera"));
        assert_eq!(prefs.theme_override.as_deref(), Some("light"));
        let json = serde_json::to_value(&prefs).expect("serialize prefs");
        assert_eq!(json["viewer_point_size"], 1);
        assert_eq!(json["default_viewpoint"], "camera");

        let defaults = viewer_preferences(&AppPersistentState::default());
        let json = serde_json::to_value(&defaults).expect("serialize prefs");
        assert_eq!(json["viewer_point_size"], 2);
        assert!(json.get("default_viewpoint").is_none(), "Last used is omitted: {json}");
    }

    /// A state.json as release/v0.1.2 wrote it: none of the Settings phase 1
    /// fields, plus a key this build does not know. It must load with the new
    /// defaults and keep every other value (not fall back to `Default`).
    #[test]
    fn a_v012_state_file_without_the_new_fields_loads_with_their_defaults() {
        let v012 = r#"{
            "last_data_root": "/Users/a/coperceive-data/opv2v",
            "library_root": "/Users/a/coperceive-data",
            "auto_download_updates": false,
            "last_scene_id": "Town03-000",
            "last_sample_index": 42,
            "last_timestamp_us": 4200000,
            "last_viewpoint": "chase",
            "last_loop": false,
            "theme_override": "dark",
            "reopen_last_session": false,
            "agent_visibility": {"vehicle1": true, "drone1": false},
            "layer_toggles": {"points": true, "boxes": false, "frustums": true, "map": true, "axes": false, "frustum_images": false, "frustum_opacity": 0.75},
            "selected_camera": "vehicle1/cam_front",
            "split_view": true,
            "panel_collapse": {"left_collapsed": true, "right_collapsed": false, "camera_strip_open": false},
            "layout": {"left_px": 300.0, "right_px": 320.0, "strip_px": 110.0},
            "recent_roots": ["/Users/a/coperceive-data/opv2v"],
            "camera_images_default": "previews",
            "camera_images_by_profile": {"cluster-a": "originals"},
            "viewer_sessions": {"alias|p|/r|": "abc123"},
            "auto_next_scene": true,
            "open_first_ready_scene": false,
            "remote_view_cache_bytes": 536870912,
            "dataset_grouping": "day",
            "camera_strip": "agent",
            "buffer_target_seconds": 5,
            "client_memory_limit_bytes": 1073741824,
            "show_stream_stats": true,
            "viewer_style": "cinema",
            "cinema_drift": false,
            "welcome_card_dismissed": true,
            "a_field_from_a_newer_build": {"anything": [1, 2, 3]}
        }"#;
        let tmp = std::env::temp_dir().join(format!("coperceive-test-state-v012-{}", std::process::id()));
        let _ = fs::create_dir_all(&tmp);
        let state_path = tmp.join("state.json");
        fs::write(&state_path, v012).expect("write v0.1.2 state");

        let loaded = load_state_from_path(&state_path);
        let _ = fs::remove_dir_all(&tmp);

        assert_ne!(loaded, AppPersistentState::default(), "the file must parse, not fall back");
        // The new fields take their defaults.
        assert_eq!(loaded.viewer_point_size, 2);
        assert_eq!(loaded.default_viewpoint, None);
        // Everything else is kept.
        assert_eq!(loaded.last_viewpoint.as_deref(), Some("chase"));
        assert_eq!(loaded.theme_override.as_deref(), Some("dark"));
        assert!(!loaded.auto_download_updates);
        assert!(!loaded.reopen_last_session);
        assert_eq!(loaded.last_sample_index, Some(42));
        assert_eq!(loaded.dataset_grouping, "day");
        assert_eq!(loaded.camera_strip, "agent");
        assert_eq!(loaded.buffer_target_seconds, 5);
        assert_eq!(loaded.client_memory_limit_bytes, 1024 * 1024 * 1024);
        assert!(loaded.show_stream_stats);
        assert_eq!(loaded.viewer_style, "cinema");
        assert!(!loaded.cinema_drift);
        assert!(loaded.auto_next_scene);
        assert!(!loaded.open_first_ready_scene);
        assert!(loaded.welcome_card_dismissed);
        assert_eq!(loaded.remote_view_cache_bytes, 512 * 1024 * 1024);
        assert_eq!(loaded.camera_images(Some("cluster-a")).effective, "originals");
        assert_eq!(loaded.layout.as_ref().map(|l| l.left_px), Some(300.0));
    }

    /// The app no longer reattaches to viewer jobs, so `viewer_sessions` is gone
    /// from the struct. A state.json written before that still has the key: it
    /// must load with every other value kept, and the next save drops the key.
    #[test]
    fn a_state_file_with_viewer_sessions_still_loads_and_the_next_save_drops_them() {
        let old = r#"{
            "last_data_root": "/Users/a/coperceive-data/opv2v",
            "last_scene_id": "Town03-000",
            "last_viewpoint": "chase",
            "theme_override": "dark",
            "viewer_sessions": {"alias|p|/r|": "abc123", "alias|q|/s|": "def456"},
            "auto_next_scene": true,
            "dataset_grouping": "day"
        }"#;
        let tmp = std::env::temp_dir().join(format!("coperceive-test-state-viewer-sessions-{}", std::process::id()));
        let _ = fs::create_dir_all(&tmp);
        let state_path = tmp.join("state.json");
        fs::write(&state_path, old).expect("write old state");

        let loaded = load_state_from_path(&state_path);
        assert_ne!(loaded, AppPersistentState::default(), "the file must parse, not fall back");
        assert_eq!(loaded.last_data_root.as_deref(), Some("/Users/a/coperceive-data/opv2v"));
        assert_eq!(loaded.last_scene_id.as_deref(), Some("Town03-000"));
        assert_eq!(loaded.last_viewpoint.as_deref(), Some("chase"));
        assert_eq!(loaded.theme_override.as_deref(), Some("dark"));
        assert!(loaded.auto_next_scene);
        assert_eq!(loaded.dataset_grouping, "day");

        save_state_to_path(&loaded, &state_path).expect("save");
        let saved = fs::read_to_string(&state_path).expect("read saved state");
        let _ = fs::remove_dir_all(&tmp);
        let saved: serde_json::Value = serde_json::from_str(&saved).expect("saved state is JSON");
        assert!(saved.get("viewer_sessions").is_none(), "the next save drops viewer_sessions: {saved}");
        assert_eq!(saved.get("last_scene_id").and_then(|v| v.as_str()), Some("Town03-000"));
    }

    #[test]
    fn recent_roots_changed_skips_identical_order() {
        let initial = vec!["/data/scene_a".to_string(), "/data/scene_b".to_string()];
        assert!(!super::recent_roots_changed(&initial, &initial));

        let reordered = vec!["/data/scene_b".to_string(), "/data/scene_a".to_string()];
        assert!(super::recent_roots_changed(&initial, &reordered));
        assert!(super::recent_roots_changed(&[], &initial));
    }
}

#[cfg(test)]
mod f2_coalesced_state_writer_tests {
    use super::*;

    fn unique_test_dir(tag: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "coperceive-f2-{tag}-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .expect("time")
                .as_nanos()
        ));
        let _ = fs::remove_dir_all(&dir);
        dir
    }

    #[test]
    fn r1_no_direct_synchronous_state_saves_in_main() {
        let main_src = include_str!("main.rs");
        assert!(
            !main_src.contains("state::save_state("),
            "main.rs must not call synchronous state::save_state"
        );
        assert!(
            !main_src.contains("state::save_state_to_path("),
            "main.rs must not call synchronous state::save_state_to_path"
        );
        let checked_occurrences: Vec<_> = main_src.match_indices("state::mutate_state_checked").collect();
        assert_eq!(
            checked_occurrences.len(),
            1,
            "state::mutate_state_checked must only be called inside mutate_state_checked_async"
        );
        assert!(
            main_src.contains("async fn mutate_state_checked_async")
                && main_src.contains("spawn_blocking(move || state::mutate_state_checked(f))"),
            "mutate_state_checked_async must run on spawn_blocking"
        );
        let flush_occurrences: Vec<_> = main_src.match_indices("state::flush_on_exit(").collect();
        assert!(
            flush_occurrences.len() >= 3,
            "all 3 quit paths must call state::flush_on_exit, found {}",
            flush_occurrences.len()
        );
    }

    #[test]
    fn t1_seventy_requests_in_1s_coalesce_to_at_most_3_writes() {
        let dir = unique_test_dir("t1");
        let state_path = dir.join("state.json");
        let writer = StateWriter::new(state_path.clone(), COALESCE_INTERVAL);

        let start = Instant::now();
        for i in 1..=70u64 {
            let mut s = AppPersistentState::default();
            s.last_scene_id = Some(format!("scene-{i}"));
            writer.request_save(s);
            if i < 70 {
                let target = Duration::from_millis(i * 980 / 70);
                if let Some(remaining) = target.checked_sub(start.elapsed()) {
                    std::thread::sleep(remaining);
                }
            }
        }
        // Flush any remaining pending write after the 1 s burst.
        writer.flush_on_exit(Duration::from_secs(2)).expect("flush");
        let writes = writer.write_count();
        assert!(
            writes <= 3,
            "70 requests over ~1 s should produce <= 3 disk writes, got {writes}"
        );
        assert!(writes >= 1, "at least 1 disk write must have occurred");

        let loaded = load_state_from_path(&state_path);
        assert_eq!(loaded.last_scene_id.as_deref(), Some("scene-70"));

        #[cfg(target_os = "windows")]
        {
            assert!(
                writer.icacls_call_count() <= 1,
                "icacls must run at most once per app start in T1, got {}",
                writer.icacls_call_count()
            );
            crate::platform::verify_file_current_user(&state_path)
                .expect("Windows state.json ACL must restrict to current user");
        }

        drop(writer);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn t2_flush_on_exit_within_100ms_persists_state() {
        let dir = unique_test_dir("t2");
        let state_path = dir.join("state.json");
        let writer = StateWriter::new(state_path.clone(), COALESCE_INTERVAL);

        let mut s = AppPersistentState::default();
        s.last_scene_id = Some("before-quit".to_string());
        writer.request_save(s);
        std::thread::sleep(Duration::from_millis(30));
        writer.flush_on_exit(Duration::from_secs(2)).expect("flush on exit");

        let loaded = load_state_from_path(&state_path);
        assert_eq!(loaded.last_scene_id.as_deref(), Some("before-quit"));

        drop(writer);
        let _ = fs::remove_dir_all(&dir);
    }

    /// The app quits while the writer is still writing: the flush waits for that write.
    #[test]
    fn flush_on_exit_waits_for_a_write_that_is_already_running() {
        let dir = unique_test_dir("in-flight");
        let state_path = dir.join("state.json");
        let writer = StateWriter::new(state_path.clone(), Duration::ZERO);

        for i in 1..=20usize {
            let mut s = AppPersistentState::default();
            s.last_scene_id = Some(format!("scene-{i}"));
            writer.request_save(s);
            // From the moment the writer has taken the request, nothing is pending any more.
            let deadline = Instant::now() + Duration::from_secs(10);
            while writer.inner.0.lock().expect("lock").pending.is_some() {
                assert!(Instant::now() < deadline, "the writer did not take the request");
                std::hint::spin_loop();
            }
            writer.flush_on_exit(Duration::from_secs(10)).expect("flush");
            assert_eq!(writer.write_count(), i, "the flush returned before the write was done");
            assert_eq!(
                load_state_from_path(&state_path).last_scene_id,
                Some(format!("scene-{i}"))
            );
        }

        drop(writer);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn t3_readonly_or_unwritable_dir_logs_without_loop_and_recovers() {
        let dir = unique_test_dir("t3");
        fs::create_dir_all(&dir).expect("create dir");
        let state_path = dir.join("state.json");
        let writer = StateWriter::new(state_path.clone(), Duration::from_millis(40));

        #[cfg(unix)]
        {
            fs::set_permissions(&dir, fs::Permissions::from_mode(0o500)).expect("chmod 0500");
        }
        #[cfg(not(unix))]
        {
            // On Windows, a directory at the target path causes atomic rename to fail.
            fs::create_dir_all(&state_path).expect("blocking dir at state_path");
        }

        let mut s1 = AppPersistentState::default();
        s1.last_scene_id = Some("during-readonly".to_string());
        let err = writer.save_state_checked(s1, Duration::from_secs(2));
        assert!(err.is_err(), "write to unwritable target must return Err");
        assert_eq!(writer.write_count(), 0);

        // Wait briefly to confirm no background retry spin-loop occurs.
        std::thread::sleep(Duration::from_millis(120));
        assert_eq!(writer.write_count(), 0);

        // Restore writability and send the next request.
        #[cfg(unix)]
        {
            fs::set_permissions(&dir, fs::Permissions::from_mode(0o700)).expect("chmod 0700");
        }
        #[cfg(not(unix))]
        {
            fs::remove_dir_all(&state_path).expect("remove blocking dir");
        }

        let mut s2 = AppPersistentState::default();
        s2.last_scene_id = Some("after-recovery".to_string());
        writer
            .save_state_checked(s2, Duration::from_secs(2))
            .expect("write after recovery must succeed");

        let loaded = load_state_from_path(&state_path);
        assert_eq!(loaded.last_scene_id.as_deref(), Some("after-recovery"));

        drop(writer);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn t4_crash_before_rename_leaves_old_file_intact_and_cleans_stale_tmp() {
        let dir = unique_test_dir("t4");
        let state_path = dir.join("state.json");
        let writer = StateWriter::new(state_path.clone(), Duration::from_millis(40));

        let mut s1 = AppPersistentState::default();
        s1.last_scene_id = Some("intact-v1".to_string());
        writer
            .save_state_checked(s1, Duration::from_secs(2))
            .expect("initial save");

        writer.set_crash_before_rename(true);
        let mut s2 = AppPersistentState::default();
        s2.last_scene_id = Some("crashed-v2".to_string());
        let res = writer.save_state_checked(s2, Duration::from_secs(2));
        assert!(res.is_err(), "simulated crash must fail before rename");

        // Old state.json must be completely intact.
        let loaded = load_state_from_path(&state_path);
        assert_eq!(loaded.last_scene_id.as_deref(), Some("intact-v1"));

        // Startup cleanup must find and remove exactly 1 stale temp file.
        assert_eq!(cleanup_stale_temp_files(&state_path), 1);
        assert_eq!(cleanup_stale_temp_files(&state_path), 0);

        writer.set_crash_before_rename(false);
        let mut s3 = AppPersistentState::default();
        s3.last_scene_id = Some("recovered-v3".to_string());
        writer
            .save_state_checked(s3, Duration::from_secs(2))
            .expect("save after crash seam disabled");
        assert_eq!(
            load_state_from_path(&state_path).last_scene_id.as_deref(),
            Some("recovered-v3")
        );

        drop(writer);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn t5_permissions_and_acl_preserved_across_multiple_coalesced_writes() {
        let dir = unique_test_dir("t5");
        let state_path = dir.join("state.json");
        let writer = StateWriter::new(state_path.clone(), Duration::from_millis(40));

        // Perform at least two separate coalesced writes (PM condition 2).
        let mut s1 = AppPersistentState::default();
        s1.last_scene_id = Some("write-1".to_string());
        writer.request_save(s1);
        // Wait for the first write itself: on a busy machine the writer thread can start so late
        // that a fixed pause ends before it, and both requests then rightly become one write.
        let deadline = Instant::now() + Duration::from_secs(10);
        while writer.write_count() == 0 {
            assert!(Instant::now() < deadline, "the first save was not written within 10 s");
            std::thread::sleep(Duration::from_millis(5));
        }

        let mut s2 = AppPersistentState::default();
        s2.last_scene_id = Some("write-2".to_string());
        writer.request_save(s2);
        writer.flush_on_exit(Duration::from_secs(2)).expect("flush");

        assert!(
            writer.write_count() >= 2,
            "expected at least 2 distinct writes, got {}",
            writer.write_count()
        );
        assert_eq!(
            load_state_from_path(&state_path).last_scene_id.as_deref(),
            Some("write-2")
        );

        #[cfg(unix)]
        {
            let dir_mode = fs::metadata(&dir).expect("dir meta").permissions().mode() & 0o777;
            let file_mode = fs::metadata(&state_path)
                .expect("file meta")
                .permissions()
                .mode()
                & 0o777;
            assert_eq!(dir_mode, 0o700, "state dir must be 0700, got {:o}", dir_mode);
            assert_eq!(file_mode, 0o600, "state file must be 0600, got {:o}", file_mode);
        }

        #[cfg(target_os = "windows")]
        {
            crate::platform::verify_file_current_user(&state_path)
                .expect("state.json ACL after >=2 coalesced writes must restrict to current user");
            assert!(
                writer.icacls_call_count() <= 1,
                "icacls must run at most once across multiple writes, got {}",
                writer.icacls_call_count()
            );
        }

        drop(writer);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn concurrent_field_mutations_never_clobber_each_other() {
        let dir = unique_test_dir("merge");
        let state_path = dir.join("state.json");
        let writer = StateWriter::new(state_path.clone(), COALESCE_INTERVAL);

        writer.mutate_and_save(|s| {
            s.last_scene_id = Some("scene-A".to_string());
        });
        writer.mutate_and_save(|s| {
            s.theme_override = Some("dark".to_string());
        });
        writer.flush_on_exit(Duration::from_secs(2)).expect("flush");

        let loaded = load_state_from_path(&state_path);
        assert_eq!(loaded.last_scene_id.as_deref(), Some("scene-A"));
        assert_eq!(loaded.theme_override.as_deref(), Some("dark"));

        drop(writer);
        let _ = fs::remove_dir_all(&dir);
    }
}

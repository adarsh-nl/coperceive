// SPDX-License-Identifier: Apache-2.0
//! Coperceive Desktop Application Entrypoint (Tauri v2)

#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};

use tauri::Manager;

use coperceive_desktop::platform;
use coperceive_desktop::controller::{self, ControllerConfig};
use coperceive_desktop::detect::{self, DetectOptions, DetectionReport};
use coperceive_desktop::experiment_plan;
use coperceive_desktop::model_code_plan::still_registered;
use coperceive_desktop::overrides_check;
use coperceive_desktop::run_plan::{self, PipelineEntry, RunPlan, RunPlanRequest};
use coperceive_desktop::job_submit::{
    self as job_submit, JobSubmitOutcome, SubmissionPreview, SubmitOptions,
};
use coperceive_desktop::job_watch::{
    self as job_watch, JobCancelResult, JobLogTail, JobWatchStatus, LiveJob,
};
use coperceive_desktop::job_report::{
    self as job_report, ImportedPredictions, MetricsReport, PredictionTail,
};
use coperceive_desktop::job_history::{self as job_history, RunHistoryEntry};
use coperceive_desktop::remote_static;
use coperceive_desktop::server_profiles::{self, ServerEntry, SshHostSettings};
use coperceive_desktop::sidecar::SidecarSession;
use coperceive_desktop::slurm_adapter::SshRunner;
use coperceive_desktop::state::{self, AppPersistentState};
use coperceive_desktop::studio_job;
use coperceive_desktop::sweep_array;
use coperceive_desktop::{training, training_curves, training_package};

mod feature_fetch_commands;
mod model_code_commands;
mod sweep_score_commands;

pub struct AppState {
    pub sidecar: Mutex<Option<SidecarSession>>,
    pub ctrl_port: Mutex<Option<u16>>,
    pub ctrl_secret: Mutex<Option<String>>,
    pub controller_config: Mutex<Option<ControllerConfig>>,
    pub viewer_origin: Mutex<Option<String>>,
    /// The open cluster dataset's scenes and states, for the viewer's scene list.
    pub dataset_scenes: Arc<Mutex<serde_json::Value>>,
    /// What the local sidecar serves when it reads a cluster dataset over SSH
    /// (see `dataset_open`); None for a local folder.
    pub stream_key: Mutex<Option<String>>,
    /// The profile, prepared scenes and raw root the stream session reads, so Open
    /// predictions can import a custom pipeline's run against the open dataset.
    pub stream_dataset: Mutex<Option<(String, String, String)>>,
    pub current_root: Mutex<Option<String>>,
    pub startup_instant: Instant,
    /// One viewer window. A second open focuses the existing window.
    pub viewer_build: Mutex<()>,
    pub replacing_viewer: AtomicBool,
    pub pending_export: coperceive_desktop::export::PendingExportDestination,
    pub pending_update: Mutex<Option<tauri_plugin_updater::Update>>,
    pub pending_dataset_prepare:
        Mutex<Option<coperceive_desktop::dataset_jobs::PendingPrepare>>,
    pub startup_crash: Mutex<Option<serde_json::Value>>,
    pub validated_scenes_this_run: Mutex<std::collections::HashSet<String>>,
    pub auto_connect_state: Mutex<serde_json::Value>,
    pub last_open_dialog: Mutex<Option<Instant>>,
    /// Cancel flags of the cluster commands that are running (`remote_scan`,
    /// `dataset_index`, `dataset_detect`) by the web's request id, and the ids
    /// cancelled before their command registered; see `cancel_cluster_command`.
    pub cluster_commands: coperceive_desktop::cluster_datasets::CancelRegistry,
    /// Profiles whose cluster coperceive refused `--progress-json` this app
    /// session, so their scans and indexes go straight to the plain command
    /// until a kept probe answers that the copy has the flags (an update; see
    /// `ClusterCommand::no_progress`).
    pub no_progress_profiles: Mutex<std::collections::HashSet<String>>,
    /// Each profile's cluster coperceive probe (capabilities and version) for
    /// this app session; see `cluster_coperceive_status`.
    pub cluster_versions: coperceive_desktop::cluster_datasets::VersionCache,
    /// The profiles with "Update on the cluster…" running; a second update of
    /// the same server is refused until it ends (`cluster_update_run`).
    pub cluster_updates: coperceive_desktop::cluster_update::RunningUpdates,
    /// The last check of config overrides that passed on each server; see
    /// `overrides_check_run`.
    pub overrides_checks: coperceive_desktop::overrides_check::PassedChecks,
    /// The servers with a clone of registered model code running.
    pub model_code_steps: coperceive_desktop::model_code_run::RunningSteps,
    /// The fetch of a scene's feature maps the viewer asked for; see `feature_fetch_commands`.
    pub feature_fetch: coperceive_desktop::feature_fetch::FetchDesk,
    /// The shared link (`coperceive://open?…`) the main window has not taken yet; see
    /// `receive_view_links`.
    pub view_link: coperceive_desktop::view_link::Pending,
    /// The job the viewer's fault studio asks New experiment for (or the sweep it asks Sweeps
    /// for), and the jobs submitted from such a request; see `studio_job_in_main_window`.
    pub studio_jobs: studio_job::StudioJobs,
}

impl Default for AppState {
    fn default() -> Self {
        Self {
            sidecar: Mutex::new(None),
            ctrl_port: Mutex::new(None),
            ctrl_secret: Mutex::new(None),
            controller_config: Mutex::new(None),
            viewer_origin: Mutex::new(None),
            dataset_scenes: Arc::new(Mutex::new(serde_json::Value::Null)),
            stream_key: Mutex::new(None),
            stream_dataset: Mutex::new(None),
            current_root: Mutex::new(None),
            startup_instant: Instant::now(),
            viewer_build: Mutex::new(()),
            replacing_viewer: AtomicBool::new(false),
            pending_export: coperceive_desktop::export::PendingExportDestination::new(),
            pending_update: Mutex::new(None),
            pending_dataset_prepare: Mutex::new(None),
            startup_crash: Mutex::new(None),
            validated_scenes_this_run: Mutex::new(std::collections::HashSet::new()),
            auto_connect_state: Mutex::new(serde_json::json!({ "phase": "idle" })),
            last_open_dialog: Mutex::new(None),
            cluster_commands: coperceive_desktop::cluster_datasets::CancelRegistry::default(),
            no_progress_profiles: Mutex::new(std::collections::HashSet::new()),
            cluster_versions: coperceive_desktop::cluster_datasets::VersionCache::default(),
            cluster_updates: coperceive_desktop::cluster_update::RunningUpdates::default(),
            overrides_checks: coperceive_desktop::overrides_check::PassedChecks::default(),
            model_code_steps: coperceive_desktop::model_code_run::RunningSteps::default(),
            feature_fetch: coperceive_desktop::feature_fetch::FetchDesk::default(),
            view_link: coperceive_desktop::view_link::Pending::default(),
            studio_jobs: studio_job::StudioJobs::default(),
        }
    }
}

fn set_auto_connect_state(
    app: &tauri::AppHandle,
    state: &AppState,
    phase: &str,
    detail: serde_json::Value,
) {
    let payload = serde_json::json!({
        "phase": phase,
        "elapsed_ms": state.startup_instant.elapsed().as_millis() as u64,
        "detail": detail,
    });
    if let Ok(mut lock) = state.auto_connect_state.lock() {
        *lock = payload.clone();
    }
    println!("[auto-connect] state={}", payload);
    let _ = std::io::Write::flush(&mut std::io::stdout());
    if let Some(main) = app.get_webview_window("main") {
        let json = serde_json::to_string(&payload).unwrap_or_else(|_| "null".to_string());
        let _ = main.eval(&format!("window.__COPERCEIVE_AUTOCONNECT_STATE__ = {json};"));
    }
}

#[derive(Debug, Serialize, Deserialize)]
pub struct SessionPayload {
    pub origin: String,
    pub token: String,
    pub server_version: String,
    pub data_root: String,
    pub target_type: String,
}

#[derive(Debug, Serialize, Deserialize)]
pub struct HealthPayload {
    pub healthy: bool,
    pub latency_ms: u64,
    pub server_version: Option<String>,
}

/// Resolves the bundled python-build-standalone interpreter from the Tauri resource directory
/// or, when Tauri's `resource_dir()` fails (e.g. macOS symlinked app paths), from `current_exe()`.
/// Falls back to `COPERCEIVE_PYTHON` or dev python if running unbundled.
fn resolve_python_binary(app: &tauri::AppHandle) -> PathBuf {
    use tauri::Manager;

    let tauri_res_dir = app.path().resource_dir().ok();
    let current_exe = std::env::current_exe().ok();
    if let Some((python_bin, matched_res_dir)) = platform::resolve_bundled_python(
        tauri_res_dir.as_deref(),
        current_exe.as_deref(),
    ) {
        remote_static::set_resource_dir(matched_res_dir);
        return python_bin;
    }
    if let Some(res_dir) = tauri_res_dir {
        remote_static::set_resource_dir(res_dir);
    }

    if let Ok(env_py) = std::env::var("COPERCEIVE_PYTHON") {
        return PathBuf::from(env_py);
    }

    #[cfg(target_os = "windows")]
    {
        PathBuf::from("python")
    }
    #[cfg(not(target_os = "windows"))]
    {
        PathBuf::from("python3")
    }
}

#[tauri::command]
async fn get_persistent_state() -> Result<AppPersistentState, String> {
    Ok(state::load_state())
}

#[tauri::command]
async fn pick_data_root(app: tauri::AppHandle) -> Result<Option<String>, String> {
    // Test-only: e2e writes the answer into COPERCEIVE_MOCK_DIALOG_FILE so the
    // Move library flow can pick a temp folder without a native dialog. Inert
    // unless the app was launched with COPERCEIVE_TEST_ENV / MARKER_FILE.
    if let Some(path) = coperceive_desktop::test_seams::take_mock_dialog_path() {
        return Ok(Some(path));
    }

    use tauri_plugin_dialog::DialogExt;

    let folder = app.dialog().file().blocking_pick_folder();
    Ok(folder.and_then(|fp| fp.into_path().ok()).map(|p| p.to_string_lossy().into_owned()))
}

#[tauri::command]
async fn pick_bundle_file(app: tauri::AppHandle) -> Result<Option<String>, String> {
    if let Some(path) = coperceive_desktop::test_seams::take_mock_dialog_path() {
        return Ok(Some(path));
    }
    use tauri_plugin_dialog::DialogExt;

    let choice = app
        .dialog()
        .file()
        .add_filter("Coperceive result bundle", &["cpbundle"])
        .blocking_pick_file();
    Ok(choice
        .and_then(|fp| fp.into_path().ok())
        .map(|p| p.to_string_lossy().into_owned()))
}

fn bundle_python_args(app: &tauri::AppHandle) -> (std::path::PathBuf,) {
    (resolve_python_binary(app),)
}

fn run_bundle_python(app: &tauri::AppHandle, args: &[String]) -> Result<String, String> {
    let (python,) = bundle_python_args(app);
    let output = platform::python_command(&python)
        .args(["-m", "coperceive.cli", "bundle"])
        .args(args)
        .output()
        .map_err(|err| format!("could not start bundle command: {err}"))?;
    if !output.status.success() {
        let text = String::from_utf8_lossy(&output.stderr).trim().to_string();
        return Err(if text.is_empty() {
            "bundle command failed".to_string()
        } else {
            text
        });
    }
    Ok(String::from_utf8_lossy(&output.stdout).into_owned())
}

#[tauri::command]
async fn bundle_preview(
    app: tauri::AppHandle,
    run_id: String,
    scenes_root: String,
    predictions_root: String,
    frames: String,
    title: String,
    dataset_id: Option<String>,
    include_sensor_data: bool,
    sensor_max_bytes: Option<u64>,
    include_full_predictions: bool,
    markers: Vec<String>,
) -> Result<serde_json::Value, String> {
    let mut args = vec![
        "preview".to_string(), run_id,
        "--root".to_string(), scenes_root,
        "--predictions".to_string(), predictions_root,
        "--frames".to_string(), frames,
        "--title".to_string(), title,
    ];
    if let Some(dataset_id) = dataset_id {
        args.push("--dataset-id".to_string());
        args.push(dataset_id);
    }
    if include_sensor_data {
        args.push("--include-sensor-data".to_string());
    }
    if let Some(cap) = sensor_max_bytes {
        args.push("--sensor-max-bytes".to_string());
        args.push(cap.to_string());
    }
    if include_full_predictions {
        args.push("--include-full-predictions".to_string());
    }
    for marker in markers {
        args.push("--marker".to_string());
        args.push(marker);
    }
    let stdout = run_bundle_python(&app, &args)?;
    serde_json::from_str(&stdout).map_err(|err| format!("bundle preview is not JSON: {err}"))
}

#[tauri::command]
async fn bundle_export(
    app: tauri::AppHandle,
    run_id: String,
    scenes_root: String,
    predictions_root: String,
    out: String,
    frames: String,
    title: String,
    dataset_id: Option<String>,
    include_sensor_data: bool,
    sensor_max_bytes: Option<u64>,
    include_full_predictions: bool,
    markers: Vec<String>,
) -> Result<String, String> {
    let mut args = vec![
        "export".to_string(), run_id,
        "--root".to_string(), scenes_root,
        "--predictions".to_string(), predictions_root,
        "-o".to_string(), out.clone(),
        "--frames".to_string(), frames,
        "--title".to_string(), title,
    ];
    if let Some(dataset_id) = dataset_id {
        args.push("--dataset-id".to_string());
        args.push(dataset_id);
    }
    if include_sensor_data {
        args.push("--include-sensor-data".to_string());
    }
    if let Some(cap) = sensor_max_bytes {
        args.push("--sensor-max-bytes".to_string());
        args.push(cap.to_string());
    }
    if include_full_predictions {
        args.push("--include-full-predictions".to_string());
    }
    for marker in markers {
        args.push("--marker".to_string());
        args.push(marker);
    }
    run_bundle_python(&app, &args)?;
    Ok(out)
}

#[tauri::command]
async fn bundle_open(
    app: tauri::AppHandle,
    _state: tauri::State<'_, Arc<AppState>>,
    file: String,
) -> Result<serde_json::Value, String> {
    use tauri::Manager;
    let data_root = app
        .path()
        .app_data_dir()
        .map_err(|err| format!("no app data folder: {err}"))?;
    let mut args = vec![
        "open".to_string(),
        file,
        "--data-root".to_string(),
        data_root.to_string_lossy().into_owned(),
    ];
    // The recipient's local copy of an omitted scene is looked up in the
    // library (the configured root, else the default one when it exists).
    let library = state::load_state()
        .library_root
        .map(PathBuf::from)
        .unwrap_or_else(state::default_library_root);
    if library.is_dir() {
        args.push("--library-root".to_string());
        args.push(library.to_string_lossy().into_owned());
    }
    let stdout = run_bundle_python(&app, &args)?;
    let opened = stdout
        .lines()
        .find_map(|line| line.strip_prefix("opened "))
        .ok_or_else(|| "bundle open printed no path".to_string())?;
    let manifest = std::fs::read_to_string(std::path::Path::new(opened).join("bundle.json"))
        .map_err(|err| format!("bundle manifest cannot be read: {err}"))?;
    let value: serde_json::Value = serde_json::from_str(&manifest)
        .map_err(|err| format!("bundle manifest is not JSON: {err}"))?;
    Ok(serde_json::json!({"root": opened, "manifest": value}))
}

#[tauri::command]
async fn bundle_open_viewer(
    app: tauri::AppHandle,
    state: tauri::State<'_, Arc<AppState>>,
    file: String,
) -> Result<serde_json::Value, String> {
    let opened = bundle_open(app.clone(), state.clone(), file).await?;
    let root = opened
        .get("root")
        .and_then(|value| value.as_str())
        .ok_or_else(|| "bundle open returned no root".to_string())?;
    // The viewer serves the bundle's scenes folder; switch_data_root adds the
    // bundle's predictions and open.json (see opened_bundle_dir).
    let scenes = PathBuf::from(root).join("scenes");
    switch_data_root(&app, state.inner(), scenes.clone()).await?;
    // switch_data_root only re-points a viewer window that is already open;
    // Open bundle… is started from Run history, often with none, so open one.
    use tauri::Manager;
    if app.get_webview_window("viewer").is_none() {
        let (origin, token) = {
            let lock = state.sidecar.lock().map_err(|e| e.to_string())?;
            let session = lock
                .as_ref()
                .ok_or_else(|| "the bundle's viewer server is not running".to_string())?;
            let origin = session
                .origin()
                .ok_or_else(|| "the bundle's viewer server is not running".to_string())?;
            (origin, session.token.clone())
        };
        let ctrl_port = state.ctrl_port.lock().ok().and_then(|p| *p).unwrap_or(0);
        open_viewer_window(
            &app,
            &origin,
            &token,
            &scenes.to_string_lossy(),
            ctrl_port,
            state.inner(),
            None,
        )?;
    }
    Ok(opened)
}

/// The opened result bundle that `scenes_root` (`<bundles>/<sha>/scenes`) belongs
/// to, when it is one: its folder holds the bundle's `predictions` and `open.json`.
fn opened_bundle_dir(scenes_root: &Path, bundles_dir: &Path) -> Option<PathBuf> {
    if scenes_root.file_name()? != "scenes" {
        return None;
    }
    let bundle = scenes_root.parent()?;
    if bundle.parent()? != bundles_dir {
        return None;
    }
    bundle.join("open.json").is_file().then(|| bundle.to_path_buf())
}

fn pick_save_path_inner(
    app: &tauri::AppHandle,
    state: &AppState,
    default_name: &str,
    extension: &str,
) -> Result<Option<String>, String> {
    if let Some(path) = coperceive_desktop::test_seams::take_mock_dialog_path() {
        state.pending_export.set(Some(PathBuf::from(&path)));
        return Ok(Some(path));
    }
    if coperceive_desktop::test_seams::test_env_active() {
        state.pending_export.set(None);
        return Err("No mock dialog file path provided in test environment (seed COPERCEIVE_MOCK_DIALOG_FILE)".into());
    }

    use tauri_plugin_dialog::DialogExt;

    let mut builder = app.dialog().file().set_file_name(default_name);
    if !extension.is_empty() {
        builder = builder.add_filter("Export File", &[extension]);
    }
    let choice = builder.blocking_save_file();
    let chosen_path = choice.and_then(|fp| fp.into_path().ok()).map(|p| p.to_string_lossy().into_owned());

    state.pending_export.set(chosen_path.as_deref().map(PathBuf::from));

    Ok(chosen_path)
}

fn save_exported_file_inner(
    state: &AppState,
    source_relative: Option<&str>,
    bytes: Option<&[u8]>,
) -> Result<String, String> {
    if let Some(b) = bytes {
        if b.len() > coperceive_desktop::export::MAX_EXPORT_BYTES {
            return Err(format!(
                "Export payload exceeds maximum allowed size of {} bytes",
                coperceive_desktop::export::MAX_EXPORT_BYTES
            ));
        }
    }
    let dest_path = state.pending_export.take()?;
    let root_lock = state.current_root.lock().map_err(|e| e.to_string())?;
    let root_ref = root_lock.as_deref().map(Path::new);
    coperceive_desktop::export::write_export_file(root_ref, source_relative, &dest_path, bytes)?;
    let path_str = dest_path.to_string_lossy().into_owned();
    state.pending_export.set_last_saved(dest_path);
    Ok(path_str)
}

#[tauri::command]
async fn pick_save_path(
    app: tauri::AppHandle,
    state: tauri::State<'_, Arc<AppState>>,
    default_name: String,
    extension: String,
) -> Result<Option<String>, String> {
    let st = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        pick_save_path_inner(&app, &st, &default_name, &extension)
    })
    .await
    .map_err(|e| format!("Failed to join export picker task: {e}"))?
}

#[tauri::command]
async fn save_exported_file(
    source_relative: Option<String>,
    bytes: Option<Vec<u8>>,
    state: tauri::State<'_, Arc<AppState>>,
) -> Result<String, String> {
    let st = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        save_exported_file_inner(&st, source_relative.as_deref(), bytes.as_deref())
    })
    .await
    .map_err(|e| format!("Failed to join export save task: {e}"))?
}

/// Poll until no window has `label`, up to `limit`. Never call on the main
/// thread: closing a window needs the main event loop.
fn wait_for_window_gone(app: &tauri::AppHandle, label: &str, limit: Duration) -> bool {
    use tauri::Manager;
    let deadline = Instant::now() + limit;
    while app.get_webview_window(label).is_some() {
        if Instant::now() >= deadline {
            return false;
        }
        std::thread::sleep(Duration::from_millis(20));
    }
    true
}

fn open_viewer_window(
    app: &tauri::AppHandle,
    origin: &str,
    token: &str,
    data_root: &str,
    ctrl_port: u16,
    state: &AppState,
    query: Option<&str>,
) -> Result<(), String> {
    use tauri::Manager;

    if let Some(existing_viewer) = app.get_webview_window("viewer") {
        let _ = existing_viewer.close();
        // close() only asks the window to close. Until it is gone, the lookup
        // below finds it, "reuses" it and returns, and then it closes: no
        // viewer at all, and the hidden main window is left showing the scene.
        // Every caller runs off the main thread, so waiting here is safe.
        if !wait_for_window_gone(app, "viewer", Duration::from_secs(5)) {
            if let Some(stuck) = app.get_webview_window("viewer") {
                let _ = stuck.destroy();
            }
            if !wait_for_window_gone(app, "viewer", Duration::from_secs(2)) {
                return Err(
                    "The previous viewer window did not close. Close it and open the scene again."
                        .to_string(),
                );
            }
        }
    }

    coperceive_desktop::controller::sync_viewer_origin(
        &state.viewer_origin,
        &state.controller_config,
        origin,
    );

    let hash = match query {
        Some(query) if !query.is_empty() => format!("{}/#/viewer?{}", origin, query),
        _ => format!("{}/#/viewer", origin),
    };
    let viewer_url_str = hash;
    let parsed_url: tauri::Url = viewer_url_str
        .parse()
        .map_err(|e| format!("Failed to parse viewer URL '{}': {}", viewer_url_str, e))?;

    let ctrl_secret = state
        .ctrl_secret
        .lock()
        .ok()
        .and_then(|s| s.clone())
        .unwrap_or_default();
    let persistent = state::load_state();
    let initial_state_json = serde_json::to_string(&persistent).unwrap_or_else(|_| "{}".into());

    let _viewer_guard = state.viewer_build.lock().map_err(|err| err.to_string())?;
    if let Some(existing) = app.get_webview_window("viewer") {
        eprintln!("[viewer] reusing existing viewer window");
        let _ = existing.show();
        let _ = existing.set_focus();
        if let Some(main_window) = app.get_webview_window("main") {
            let _ = main_window.hide();
        }
        return Ok(());
    }

    let is_demo = coperceive_desktop::demo::is_demo_path(Path::new(data_root));
    let (basename, window_title) = if is_demo {
        ("Demo (synthetic)".to_string(), "coperceive — Demo (synthetic) — demo-junction".to_string())
    } else {
        let base = Path::new(data_root)
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or(data_root)
            .to_string();
        let title = format!("coperceive — {base}");
        (base, title)
    };

    let test_env = coperceive_desktop::test_seams::test_env_active();
    let test_repro = coperceive_desktop::repro::test_repro_dir().is_some();
    let force_motion =
        test_env && std::env::var("COPERCEIVE_FORCE_MOTION").ok().as_deref() == Some("1");
    let update_url = std::env::var("COPERCEIVE_UPDATE_URL").unwrap_or_default();

    let titlebar_mode = if cfg!(target_os = "macos") { "overlay" } else { "native" };
    let os_name = if cfg!(target_os = "windows") {
        "windows"
    } else if cfg!(target_os = "linux") {
        "linux"
    } else {
        "macos"
    };

    let init_script = coperceive_desktop::controller::build_viewer_init_script(
        &coperceive_desktop::controller::ViewerInitScriptParams {
            os_name,
            titlebar_mode,
            test_env,
            test_repro,
            force_motion,
            update_url: &update_url,
            origin,
            token,
            data_root,
            data_basename: &basename,
            initial_state_json: &initial_state_json,
            ctrl_port: (ctrl_port > 0).then_some(ctrl_port),
            ctrl_secret: (!ctrl_secret.is_empty()).then_some(ctrl_secret.as_str()),
        },
    );

    let nav_origin = origin.to_string();
    let mut win_builder = tauri::WebviewWindowBuilder::new(
        app,
        "viewer",
        tauri::WebviewUrl::External(parsed_url),
    )
    .title(&window_title)
    .min_inner_size(900.0, 600.0)
    .resizable(true)
    .on_navigation(move |url| {
        coperceive_desktop::controller::is_allowed_viewer_navigation(url.as_str(), &nav_origin)
    })
    .initialization_script(&init_script);

    win_builder = platform::apply_viewer_window_chrome(win_builder);

    let monitors_info: Vec<state::MonitorInfo> = {
        let primary = app.primary_monitor().ok().flatten();
        let primary_name = primary.as_ref().and_then(|m| m.name().cloned());
        let primary_pos = primary.as_ref().map(|m| *m.position());

        let avail = app.available_monitors().unwrap_or_default();
        avail.into_iter().map(|m| {
            let scale = if m.scale_factor() > 0.0 { m.scale_factor() } else { 1.0 };
            let work = m.work_area();
            let (px, py, pw, ph) = if work.size.width > 0 && work.size.height > 0 {
                (work.position.x, work.position.y, work.size.width, work.size.height)
            } else {
                (m.position().x, m.position().y, m.size().width, m.size().height)
            };
            let is_primary = primary_name.as_ref() == m.name() && primary_pos == Some(*m.position());
            state::MonitorInfo {
                name: m.name().cloned(),
                x: px as f64 / scale,
                y: py as f64 / scale,
                width: pw as f64 / scale,
                height: ph as f64 / scale,
                scale_factor: scale,
                is_primary,
            }
        }).collect()
    };

    let resolved_ws = persistent.window_state.as_ref().map(|ws| {
        state::resolve_window_geometry(ws, &monitors_info)
    });

    if let Some(ref ws) = resolved_ws {
        win_builder = win_builder
            .inner_size(ws.width, ws.height)
            .position(ws.x, ws.y);
    } else {
        win_builder = win_builder.inner_size(1400.0, 900.0);
    }

    eprintln!("[viewer] opened viewer window");
    let viewer_window = win_builder
        .build()
        .map_err(|e| format!("Failed to create viewer window: {}", e))?;

    if let Some(ref ws) = resolved_ws {
        if ws.is_maximized {
            let _ = viewer_window.maximize();
        }
        if persistent.window_state.as_ref() != Some(ws) {
            let ws_clone = ws.clone();
            state::mutate_state(|p| {
                p.window_state = Some(ws_clone);
            });
        }
    } else {
        let scale = viewer_window.scale_factor().unwrap_or(1.0).max(0.1);
        let mon = viewer_window.current_monitor().ok().flatten();
        let mon_name = mon.as_ref().and_then(|m| m.name().cloned());
        let (pos_x, pos_y) = match viewer_window.outer_position() {
            Ok(pos) => {
                let logical: tauri::LogicalPosition<f64> = pos.to_logical(scale);
                (logical.x, logical.y)
            }
            Err(_) => (0.0, 0.0),
        };
        let (size_w, size_h) = match viewer_window.inner_size() {
            Ok(size) => {
                let logical: tauri::LogicalSize<f64> = size.to_logical(scale);
                (logical.width, logical.height)
            }
            Err(_) => (1400.0, 900.0),
        };

        let initial_ws = state::WindowState {
            width: size_w,
            height: size_h,
            x: pos_x,
            y: pos_y,
            is_maximized: false,
            monitor: mon_name,
            scale_factor: Some(scale),
        };
        state::mutate_state(|p| {
            p.window_state = Some(initial_ws);
        });
    }

    if let Some(main_window) = app.get_webview_window("main") {
        let _ = main_window.hide();
    }

    Ok(())
}

async fn switch_data_root(
    app: &tauri::AppHandle,
    state: &AppState,
    new_path: PathBuf,
) -> Result<(), String> {
    use tauri::Manager;

    // 1. Inline validation: must contain manifest.json directly or in subdirectories
    if let Err(msg) = state::validate_dataset_root(&new_path) {
        if let Some(viewer) = app.get_webview_window("viewer") {
            let escaped = msg.replace('\\', "\\\\").replace('"', "\\\"");
            let _ = viewer.eval(&format!(
                "if (window.__COPERCEIVE_DATASET_ERROR__) window.__COPERCEIVE_DATASET_ERROR__(\"{escaped}\"); else if (window.__COPERCEIVE_SHOW_TOAST__) window.__COPERCEIVE_SHOW_TOAST__(\"{escaped}\", \"error\");"
            ));
        }
        return Err(msg);
    }

    let new_path_str = new_path.to_string_lossy().into_owned();
    let basename = new_path
        .file_name()
        .and_then(|n| n.to_str())
        .unwrap_or(&new_path_str)
        .to_string();

    let current_viewer_origin = {
        let lock = state.viewer_origin.lock().map_err(|e| e.to_string())?;
        lock.as_ref().cloned().or_else(|| {
            state.sidecar.lock().ok().and_then(|s| s.as_ref().and_then(|sess| sess.origin()))
        })
    };

    let python_bin = resolve_python_binary(app);
    let mut extra_args = Vec::new();
    if let Some(pred_dir) = coperceive_desktop::demo::demo_predictions_for_path(&new_path) {
        extra_args.push("--predictions".to_string());
        extra_args.push(pred_dir.to_string_lossy().into_owned());
    }
    let opened_bundle = app
        .path()
        .app_data_dir()
        .ok()
        .and_then(|dir| opened_bundle_dir(&new_path, &dir.join("bundles")));
    if let Some(bundle) = &opened_bundle {
        extra_args.push("--predictions".to_string());
        extra_args.push(bundle.join("predictions").to_string_lossy().into_owned());
        extra_args.push("--bundle-info".to_string());
        extra_args.push(bundle.join("open.json").to_string_lossy().into_owned());
    }

    let mut new_session = SidecarSession::spawn_with_args(
        &python_bin,
        &new_path,
        library_maps_root().as_deref(),
        current_viewer_origin.as_deref(),
        &extra_args,
    )
        .map_err(|e| format!("Failed to spawn new sidecar: {}", e))?;

    let new_token = new_session.token.clone();

    // Wait for the server's port report, then poll until healthy
    if let Err(e) = new_session.wait_until_healthy(Duration::from_secs(60)) {
        new_session.preserve_log = true;
        let _ = new_session.stop();
        let err_msg = format!("Failed to start sidecar for new dataset: {}", e);
        if let Some(viewer) = app.get_webview_window("viewer") {
            let escaped = err_msg.replace('\\', "\\\\").replace('"', "\\\"");
            let _ = viewer.eval(&format!(
                "if (window.__COPERCEIVE_SHOW_TOAST__) window.__COPERCEIVE_SHOW_TOAST__(\"{escaped}\", \"error\");"
            ));
        }
        return Err(err_msg);
    }
    let Some(new_origin) = new_session.origin() else {
        return Err("Failed to start sidecar for new dataset: no port was reported".to_string());
    };

    // Stop old session
    {
        let mut lock = state.sidecar.lock().map_err(|e| e.to_string())?;
        if let Some(mut old) = lock.take() {
            let _ = old.stop();
        }
        *lock = Some(new_session);
        if let Ok(mut current) = state.stream_key.lock() {
            *current = None;
        }
        if let Ok(mut scenes) = state.dataset_scenes.lock() {
            *scenes = serde_json::Value::Null;
        }
    }

    if let Ok(lock) = state.controller_config.lock() {
        if let Some(ref cfg) = *lock {
            cfg.set_allowed_origin(new_origin.clone());
        }
    }

    // Update state.json with new root and prepend to recent_roots. A shared
    // bundle is not a library root and must not appear in Recent.
    if opened_bundle.is_none() {
        let (previous_recent, updated_recent) = state::mutate_state(|persistent| {
            let previous_recent = persistent.recent_roots.clone();
            persistent.last_data_root = Some(new_path_str.clone());
            persistent.last_scene_id = None;
            persistent.last_sample_index = None;
            persistent.last_timestamp_us = None;
            persistent._legacy_timestamp_ns = None;
            persistent.agent_visibility = None;
            state::add_recent_root(persistent, &new_path_str);
            (previous_recent, persistent.recent_roots.clone())
        });

        schedule_app_menu_refresh(app, &previous_recent, &updated_recent);
    }

    // Update window title and notify viewer
    if let Some(viewer) = app.get_webview_window("viewer") {
        let _ = viewer.set_title(&format!("coperceive — {}", basename));
        let escaped_origin = new_origin.replace('\\', "\\\\").replace('"', "\\\"");
        let escaped_token = new_token.replace('\\', "\\\\").replace('"', "\\\"");
        let escaped_basename = basename.replace('\\', "\\\\").replace('"', "\\\"");
        let escaped_root = new_path_str.replace('\\', "\\\\").replace('"', "\\\"");

        let update_script = format!(
            r#"
            (function() {{
                try {{
                    sessionStorage.setItem("coperceive-origin", "{escaped_origin}");
                    sessionStorage.setItem("coperceive-token", "{escaped_token}");
                    if (window.__COPERCEIVE_DATASET_CHANGED__) {{
                        window.__COPERCEIVE_DATASET_CHANGED__("{escaped_origin}", "{escaped_token}", "{escaped_basename}", "{escaped_root}");
                    }} else {{
                        window.location.href = "{escaped_origin}/#/viewer";
                    }}
                }} catch (e) {{
                    console.error("Failed to update viewer after dataset switch", e);
                }}
            }})();
            "#
        );
        let _ = viewer.eval(&update_script);
    }

    Ok(())
}

pub async fn trigger_open_dataset_dialog(app: &tauri::AppHandle, state: &AppState) {
    // Test-only: e2e answers the folder picker through COPERCEIVE_MOCK_DIALOG_FILE.
    // Inert unless the app was launched with COPERCEIVE_TEST_ENV / MARKER_FILE.
    if let Some(path_str) = coperceive_desktop::test_seams::take_mock_dialog_path() {
        let path = PathBuf::from(path_str);
        let _ = switch_data_root(app, state, path).await;
        return;
    }

    use tauri_plugin_dialog::DialogExt;
    let folder = app.dialog().file().blocking_pick_folder();
    if let Some(path) = folder.and_then(|fp| fp.into_path().ok()) {
        let _ = switch_data_root(app, state, path).await;
    }
}

fn copy_diagnostics_to_clipboard(app: &tauri::AppHandle, state: &AppState) {
    let version = coperceive_desktop::updater::app_version(&app.package_info().version);
    let commit = option_env!("GIT_COMMIT").unwrap_or("580691a");
    let macos_ver = coperceive_desktop::platform::console_command("sw_vers")
        .arg("-productVersion")
        .output()
        .ok()
        .and_then(|o| String::from_utf8(o.stdout).ok())
        .map(|s| s.trim().to_string())
        .unwrap_or_else(|| "unknown".into());

    let data_root = state
        .current_root
        .lock()
        .ok()
        .and_then(|r| r.clone())
        .or_else(|| state::load_state().last_data_root)
        .unwrap_or_else(|| "none".into());

    let startup_ms = Instant::now()
        .duration_since(state.startup_instant)
        .as_millis();

    let log_path = {
        let lock = state.sidecar.lock().ok();
        lock.and_then(|s| s.as_ref().map(|sess| sess.log_path.clone()))
    };

    let mut log_lines = String::new();
    if let Some(ref path) = log_path {
        if let Ok(content) = std::fs::read_to_string(path) {
            let lines: Vec<&str> = content.lines().collect();
            let start = lines.len().saturating_sub(200);
            for l in &lines[start..] {
                let mut line_str = l.to_string();
                if let Some(idx) = line_str.find("Bearer ") {
                    line_str.replace_range(idx + 7.., "[REDACTED]");
                }
                log_lines.push_str(&line_str);
                log_lines.push('\n');
            }
        }
    }

    let diagnostics = format!(
        "Coperceive Diagnostics\n\
         =====================\n\
         Version: {}\n\
         Commit: {}\n\
         macOS: {}\n\
         Data Root: {}\n\
         Startup Duration: {} ms\n\
         Sidecar Log: {}\n\n\
         Recent Logs (Redacted):\n\
         {}\n",
        version,
        commit,
        macos_ver,
        data_root,
        startup_ms,
        log_path.map(|p| p.display().to_string()).unwrap_or_else(|| "none".into()),
        if log_lines.is_empty() { "No logs recorded." } else { &log_lines }
    );

    let copied = platform::copy_to_clipboard(&diagnostics);

    if let Some(viewer) = app.get_webview_window("viewer") {
        let msg = if copied {
            "Diagnostics copied to clipboard"
        } else {
            "Failed to copy diagnostics"
        };
        let _ = viewer.eval(&format!(
            "if (window.__COPERCEIVE_SHOW_TOAST__) window.__COPERCEIVE_SHOW_TOAST__(\"{msg}\", \"info\");"
        ));
    }
}

#[tauri::command]
fn diagnostics_build_report(
    state: tauri::State<'_, Arc<AppState>>,
    context: serde_json::Value,
) -> serde_json::Value {
    if let Ok(mut lock) = state.sidecar.lock() {
        if let Some(session) = lock.as_mut() {
            if let Some(code) = session.unexpected_exit() {
                coperceive_desktop::diagnostics::record_sidecar_exit(code, &session.log_path);
            }
        }
    }
    coperceive_desktop::diagnostics::report(&context)
}

#[tauri::command]
fn diagnostics_copy_text(context: serde_json::Value, note: String) -> Result<(), String> {
    coperceive_desktop::diagnostics::copy(&context, &note)
}

#[tauri::command]
fn diagnostics_startup_crash(
    state: tauri::State<'_, Arc<AppState>>,
) -> Option<serde_json::Value> {
    state
        .startup_crash
        .lock()
        .ok()
        .and_then(|lock| lock.clone())
}

#[tauri::command]
async fn diagnostics_save_zip(
    app: tauri::AppHandle,
    note: String,
    context: serde_json::Value,
) -> Result<Option<String>, String> {
    use tauri_plugin_dialog::DialogExt;
    let destination = if let Some(path) = coperceive_desktop::diagnostics::test_save_path() {
        path
    } else {
        let choice = app
            .dialog()
            .file()
            .set_file_name("coperceive-diagnostics.zip")
            .add_filter("Zip archive", &["zip"])
            .blocking_save_file();
        let Some(destination) = choice.and_then(|path| path.into_path().ok()) else {
            return Ok(None);
        };
        destination
    };
    coperceive_desktop::diagnostics::save_zip(&destination, &context, &note)
        .map(|path| Some(path.display().to_string()))
}

/// Bring the main window forward on its Library. The viewer window stays the
/// Poll briefly until a window reports visible after `show()`. On Linux/GTK (`tao`),
/// `show()` queues `WindowRequest::Visible(true)` asynchronously, so an immediate
/// `set_focus()` / `is_visible()` sees stale `false` until the main loop drains it.
fn wait_until_window_visible<F>(mut is_visible: F, max_attempts: usize, delay: Duration) -> bool
where
    F: FnMut() -> bool,
{
    if is_visible() {
        return true;
    }
    for _ in 0..max_attempts {
        std::thread::sleep(delay);
        if is_visible() {
            return true;
        }
    }
    false
}

/// The main window is wanted for itself: a question about feature maps that was to hide it
/// again after the answer no longer does.
fn main_window_stays(main: &tauri::WebviewWindow) {
    use tauri::Manager;
    if let Some(state) = main.try_state::<Arc<AppState>>() {
        state.feature_fetch.main_goes_back();
    }
}

/// Shows the main window, to stay. Every place that shows it goes through here or through
/// `present_main_window`; only the question about feature maps uses `raise_main_window`.
fn show_main_window(main: &tauri::WebviewWindow) {
    main_window_stays(main);
    let _ = main.show();
}

/// Shows the main window, to stay, and puts it in front. False: it is not on screen.
fn present_main_window(main: &tauri::WebviewWindow) -> bool {
    main_window_stays(main);
    raise_main_window(main)
}

fn raise_main_window(main: &tauri::WebviewWindow) -> bool {
    let _ = main.unminimize();
    let _ = main.show();
    let visible = wait_until_window_visible(
        || main.is_visible().unwrap_or(false),
        25,
        Duration::from_millis(20),
    );
    let _ = main.set_focus();
    visible
}

/// Shows and focuses the main Connect/Library window and tells it to switch to
/// its Library tab. Called from the viewer window's wordmark button (and from the
/// controller's `/show-library` endpoint in E2E tests). The viewer itself stays
/// open because desktop only permits one viewer (opening a scene from the Library
/// replaces it); it never renders the Library itself, because it has no Tauri IPC.
fn show_library_window(app: &tauri::AppHandle) -> bool {
    use tauri::{Emitter, Manager};
    let Some(main) = app.get_webview_window("main") else {
        return false;
    };
    let shown = present_main_window(&main);
    let _ = main.emit("navigate-library", ());
    shown
}

fn sanitize_viewer_scene_title(scene: &str) -> Option<String> {
    let cleaned: String = scene.chars().filter(|c| !c.is_control()).take(200).collect();
    (!cleaned.trim().is_empty()).then_some(cleaned)
}

fn apply_viewer_window_title(app: &tauri::AppHandle, scene: &str) {
    use tauri::Manager;
    let Some(cleaned) = sanitize_viewer_scene_title(scene) else {
        return;
    };
    if let Some(viewer) = app.get_webview_window("viewer") {
        let title = if cleaned == "demo-junction" {
            "coperceive — Demo (synthetic) — demo-junction".to_string()
        } else {
            format!("coperceive — {cleaned}")
        };
        let _ = viewer.set_title(&title);
    }
}

fn prepare_scene_in_main_window(app: &tauri::AppHandle, scene_id: &str) -> Result<bool, String> {
    if scene_id.is_empty() || scene_id.len() > 256 {
        return Err("scene_id is required".to_string());
    }
    use tauri::{Emitter, Manager};
    // The main window shows the dataset view's prepare preview for this scene;
    // the user confirms there (nothing is submitted from the viewer).
    let Some(main) = app.get_webview_window("main") else {
        return Ok(false);
    };
    let shown = present_main_window(&main);
    let _ = main.emit("prepare-scene", serde_json::json!({ "scene_id": scene_id }));
    Ok(shown)
}

/// Hands a job of the viewer's fault studio to the main window (docs/viewer.md, "Fault
/// studio"): the request is checked, the window comes forward, and only then the request is
/// kept (it counts as planned) and the window told that one waits. False: no main window, and
/// nothing kept. New experiment fills itself in from it, or Sweeps from a request for a sweep;
/// the user completes and confirms it there. Without a request only New experiment is shown,
/// where the submitted jobs are followed. Nothing is planned or submitted here.
fn studio_job_in_main_window(
    app: &tauri::AppHandle,
    state: &AppState,
    request: Option<studio_job::StudioRequest>,
) -> Result<bool, String> {
    use tauri::{Emitter, Manager};
    studio_job::allowed(state::load_state().fault_studio)?;
    let request = request
        .map(studio_job::StudioRequest::checked)
        .transpose()?;
    let main = app.get_webview_window("main");
    if !main.is_some_and(|main| present_main_window(&main)) {
        return Ok(false);
    }
    state.studio_jobs.ask(request, open_studio_dataset(state))?;
    let _ = app.emit_to("main", "studio-job", ());
    Ok(true)
}

/// What `take_studio_request` answers: the request (None: only show the screen) and the
/// cluster dataset the viewer reads now, to find the scene's dataset and server by.
#[derive(serde::Serialize)]
struct TakenStudioRequest {
    request: Option<studio_job::StudioRequest>,
    dataset: Option<serde_json::Value>,
}

/// The fault studio's request that waits for the main window, once. An app command, as
/// `take_view_link`: the viewer window cannot call it.
#[tauri::command]
fn take_studio_request(state: tauri::State<'_, Arc<AppState>>) -> Option<TakenStudioRequest> {
    let request = state.studio_jobs.take()?;
    let dataset = open_stream_dataset(&state).map(|(profile_id, cache, raw_root)| {
        serde_json::json!({ "profile_id": profile_id, "cache": cache, "raw_root": raw_root })
    });
    Some(TakenStudioRequest { request, dataset })
}

/// Notes what New experiment's job watch read of a job submitted from a fault studio
/// request, and tells an open viewer to read the notes again (a fixed line of script).
#[tauri::command]
fn record_studio_job(
    app: tauri::AppHandle,
    state: tauri::State<'_, Arc<AppState>>,
    job: studio_job::StudioJob,
) -> Result<(), String> {
    use tauri::Manager;
    state.studio_jobs.record(job)?;
    if let Some(viewer) = app.get_webview_window("viewer") {
        let _ = viewer.eval("window.dispatchEvent(new Event('coperceive-studio-jobs'))");
    }
    Ok(())
}

/// The cluster dataset (profile, prepared scenes, raw root) the live stream server reads:
/// only while that server is alive and still serves it (a local folder or another dataset
/// may have replaced it since).
fn open_stream_dataset(state: &AppState) -> Option<(String, String, String)> {
    let current_key = state.stream_key.lock().ok().and_then(|key| key.clone());
    let alive = state
        .sidecar
        .lock()
        .ok()
        .map(|mut lock| {
            lock.as_mut()
                .map(|session| session.is_alive())
                .unwrap_or(false)
        })
        .unwrap_or(false);
    state
        .stream_dataset
        .lock()
        .ok()
        .and_then(|current| current.clone())
        .filter(|(profile, cache, raw)| {
            alive
                && current_key.as_deref() == Some(stream_session_key(profile, cache, raw).as_str())
        })
}

/// That dataset for Open predictions, when it is on this server.
fn open_run_dataset(
    state: &AppState,
    profile_id: &str,
) -> Option<coperceive_desktop::run_predictions::RunDataset> {
    open_stream_dataset(state)
        .filter(|(profile, _, _)| profile == profile_id)
        .map(|(_, scenes, raw_root)| coperceive_desktop::run_predictions::RunDataset {
            scenes,
            raw_root,
        })
}

/// That dataset for the fault studio's notes: Open predictions may give it another raw root.
fn open_studio_dataset(state: &AppState) -> Option<studio_job::StudioDataset> {
    open_stream_dataset(state)
        .map(|(profile_id, cache, _)| studio_job::StudioDataset { profile_id, cache })
}

fn reveal_last_export_inner(state: &AppState) -> Result<(), String> {
    let dest_path = state.pending_export.last_saved()?;
    platform::reveal_path(Path::new(&dest_path))
}

fn run_updater_check(
    handle: &tauri::AppHandle,
    state: &AppState,
    is_manual: bool,
    override_url_opt: Option<String>,
) -> Result<serde_json::Value, String> {
    #[cfg(target_os = "linux")]
    {
        if let Some(outcome) = coperceive_desktop::updater::linux_deb_check_outcome(
            is_manual,
            std::env::var_os("APPIMAGE").as_deref(),
            coperceive_desktop::test_seams::test_env_active(),
            &handle.package_info().version,
        ) {
            return Ok(serde_json::to_value(&outcome).unwrap_or_default());
        }
    }
    #[cfg(not(target_os = "linux"))]
    let _ = is_manual;

    use tauri_plugin_updater::UpdaterExt;
    let effective_url =
        coperceive_desktop::updater::resolve_update_endpoint_override(override_url_opt.as_deref());
    let builder = if let Some(ref override_url) = effective_url {
        if let Ok(parsed) = tauri::Url::parse(override_url) {
            handle
                .updater_builder()
                .endpoints(vec![parsed])
                .unwrap_or_else(|_| handle.updater_builder())
        } else {
            handle.updater_builder()
        }
    } else {
        handle.updater_builder()
    };
    let updater = match builder.build() {
        Ok(u) => u,
        Err(err) => {
            let outcome = coperceive_desktop::updater::UpdateCheckOutcome::Error {
                error: err.to_string(),
                is_network: false,
            };
            return Ok(serde_json::to_value(&outcome).unwrap_or_default());
        }
    };
    match tauri::async_runtime::block_on(updater.check()) {
        Ok(Some(update)) => {
            let date_str = update.date.map(|d| d.to_string());
            let outcome = coperceive_desktop::updater::UpdateCheckOutcome::Available {
                version: update.version.clone(),
                current_version: update.current_version.clone(),
                notes: update.body.clone(),
                pub_date: date_str,
            };
            if let Ok(mut lock) = state.pending_update.lock() {
                *lock = Some(update);
            }
            Ok(serde_json::to_value(&outcome).unwrap_or_default())
        }
        Ok(None) => {
            let outcome = coperceive_desktop::updater::UpdateCheckOutcome::UpToDate {
                current_version: coperceive_desktop::updater::app_version(&handle.package_info().version),
            };
            Ok(serde_json::to_value(&outcome).unwrap_or_default())
        }
        Err(err) => match &err {
            tauri_plugin_updater::Error::ReleaseNotFound => {
                let outcome = coperceive_desktop::updater::UpdateCheckOutcome::UpToDate {
                    current_version: coperceive_desktop::updater::app_version(&handle.package_info().version),
                };
                Ok(serde_json::to_value(&outcome).unwrap_or_default())
            }
            tauri_plugin_updater::Error::TargetNotFound(_)
            | tauri_plugin_updater::Error::TargetsNotFound(_) => {
                let outcome = coperceive_desktop::updater::missing_target_check_outcome(
                    cfg!(all(target_os = "macos", target_arch = "x86_64")),
                )
                .unwrap_or_else(|| coperceive_desktop::updater::UpdateCheckOutcome::Error {
                    error: err.to_string(),
                    is_network: false,
                });
                Ok(serde_json::to_value(&outcome).unwrap_or_default())
            }
            _ => {
                let is_network = matches!(
                    err,
                    tauri_plugin_updater::Error::Reqwest(_) | tauri_plugin_updater::Error::Network(_)
                );
                let outcome = coperceive_desktop::updater::UpdateCheckOutcome::Error {
                    error: err.to_string(),
                    is_network,
                };
                Ok(serde_json::to_value(&outcome).unwrap_or_default())
            }
        },
    }
}

fn run_updater_install(
    handle: &tauri::AppHandle,
    state: &AppState,
    override_url_opt: Option<String>,
) -> Result<(), String> {
    #[cfg(target_os = "linux")]
    {
        if coperceive_desktop::updater::linux_deb_install_prevented(
            std::env::var_os("APPIMAGE").as_deref(),
            coperceive_desktop::test_seams::test_env_active(),
        ) {
            return Err(coperceive_desktop::updater::DEB_UPDATE_NOTICE.to_string());
        }
    }

    let update_opt = {
        let lock = state.pending_update.lock().map_err(|e| e.to_string())?;
        lock.clone()
    };
    let update = match update_opt {
        Some(u) => u,
        None => {
            use tauri_plugin_updater::UpdaterExt;
            let effective_url = coperceive_desktop::updater::resolve_update_endpoint_override(
                override_url_opt.as_deref(),
            );
            let builder = if let Some(ref override_url) = effective_url {
                if let Ok(parsed) = tauri::Url::parse(override_url) {
                    handle
                        .updater_builder()
                        .endpoints(vec![parsed])
                        .unwrap_or_else(|_| handle.updater_builder())
                } else {
                    handle.updater_builder()
                }
            } else {
                handle.updater_builder()
            };
            let updater = builder.build().map_err(|e| e.to_string())?;
            let u = tauri::async_runtime::block_on(updater.check()).map_err(|e| e.to_string())?;
            u.ok_or_else(|| "No update available to install".to_string())?
        }
    };

    if coperceive_desktop::test_seams::test_env_active() && update.signature.is_empty() {
        return Ok(());
    }

    let download_result = tauri::async_runtime::block_on(async {
        update.download(|_chunk, _total| {}, || {}).await
    });

    match download_result {
        Ok(bytes) => {
            if coperceive_desktop::test_seams::test_env_active() {
                return Ok(());
            }
            update.install(&bytes).map_err(|e| format!("Installation failed: {e}"))?;
            handle.restart();
            #[allow(unreachable_code)]
            Ok(())
        }
        Err(err) => Err(format!("Update rejected: {err}")),
    }
}

/// Runs a checked state mutation + bounded save off the UI event-loop thread.
async fn mutate_state_checked_async<F, R>(f: F) -> Result<R, String>
where
    F: FnOnce(&mut state::AppPersistentState) -> Result<R, String> + Send + 'static,
    R: Send + 'static,
{
    tauri::async_runtime::spawn_blocking(move || state::mutate_state_checked(f))
        .await
        .map_err(|e| format!("State save task failed: {e}"))?
}

#[tauri::command]
async fn update_persistent_state(patch: serde_json::Value) -> Result<(), String> {
    mutate_state_checked_async(move |persistent| {
        state::apply_state_patch(persistent, &patch, state::StatePatchScope::Full)
    })
    .await
}

#[tauri::command]
async fn check_desktop_update(
    app: tauri::AppHandle,
    state: tauri::State<'_, Arc<AppState>>,
    is_manual: bool,
    update_url: Option<String>,
) -> Result<serde_json::Value, String> {
    let st = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || run_updater_check(&app, &st, is_manual, update_url))
        .await
        .map_err(|e| format!("Update check task failed: {e}"))?
}

#[tauri::command]
async fn install_desktop_update(
    app: tauri::AppHandle,
    state: tauri::State<'_, Arc<AppState>>,
    update_url: Option<String>,
) -> Result<(), String> {
    let st = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || run_updater_install(&app, &st, update_url))
        .await
        .map_err(|e| format!("Update install task failed: {e}"))?
}

mod viewer_bridge {
    use super::*;

    fn ensure_viewer_window(window: &tauri::WebviewWindow) -> Result<(), String> {
        if window.label() != "viewer" {
            return Err("viewer-bridge commands are restricted to the viewer window".to_string());
        }
        Ok(())
    }

    #[tauri::command]
    pub fn viewer_get_dataset_scenes(
        window: tauri::WebviewWindow,
        state: tauri::State<'_, Arc<AppState>>,
    ) -> Result<serde_json::Value, String> {
        ensure_viewer_window(&window)?;
        let scenes = state
            .dataset_scenes
            .lock()
            .map(|s| s.clone())
            .unwrap_or(serde_json::Value::Null);
        Ok(serde_json::json!({ "dataset": scenes }))
    }

    #[tauri::command]
    pub fn viewer_set_title(
        window: tauri::WebviewWindow,
        app: tauri::AppHandle,
        scene: String,
    ) -> Result<(), String> {
        ensure_viewer_window(&window)?;
        apply_viewer_window_title(&app, &scene);
        Ok(())
    }

    #[tauri::command]
    pub async fn viewer_prepare_scene(
        window: tauri::WebviewWindow,
        app: tauri::AppHandle,
        scene_id: String,
    ) -> Result<bool, String> {
        ensure_viewer_window(&window)?;
        tauri::async_runtime::spawn_blocking(move || prepare_scene_in_main_window(&app, &scene_id))
            .await
            .map_err(|e| e.to_string())?
    }

    #[tauri::command]
    pub async fn viewer_request_feature_fetch(
        window: tauri::WebviewWindow,
        app: tauri::AppHandle,
        state: tauri::State<'_, Arc<AppState>>,
        run_id: String,
        scene_id: String,
    ) -> Result<(), String> {
        ensure_viewer_window(&window)?;
        let st = state.inner().clone();
        tauri::async_runtime::spawn_blocking(move || {
            feature_fetch_commands::ask_in_main_window(&app, &st, &run_id, &scene_id)
        })
        .await
        .map_err(|e| format!("The request could not finish: {e}. Try again."))?
    }

    #[tauri::command]
    pub async fn viewer_feature_fetch_state(
        window: tauri::WebviewWindow,
        state: tauri::State<'_, Arc<AppState>>,
        run_id: String,
        scene_id: String,
    ) -> Result<coperceive_desktop::feature_fetch::Standing, String> {
        ensure_viewer_window(&window)?;
        Ok(feature_fetch_commands::standing(&state, &run_id, &scene_id))
    }

    #[tauri::command]
    pub async fn viewer_show_library(
        window: tauri::WebviewWindow,
        app: tauri::AppHandle,
    ) -> Result<bool, String> {
        ensure_viewer_window(&window)?;
        let shown = tauri::async_runtime::spawn_blocking(move || show_library_window(&app))
            .await
            .map_err(|e| e.to_string())?;
        eprintln!("[viewer] show-library -> shown={shown} (ipc)");
        Ok(shown)
    }

    #[tauri::command]
    pub fn viewer_open_folder_dialog(
        window: tauri::WebviewWindow,
        app: tauri::AppHandle,
        state: tauri::State<'_, Arc<AppState>>,
    ) -> Result<(), String> {
        ensure_viewer_window(&window)?;
        let now = Instant::now();
        {
            let mut lock = state.last_open_dialog.lock().map_err(|e| e.to_string())?;
            if let Some(last) = *lock {
                if now.duration_since(last) < controller::OPEN_DIALOG_RATE_LIMIT {
                    return Ok(());
                }
            }
            *lock = Some(now);
        }
        let st = state.inner().clone();
        tauri::async_runtime::spawn(async move {
            trigger_open_dataset_dialog(&app, &st).await;
        });
        Ok(())
    }

    #[tauri::command]
    pub async fn viewer_pick_save_path(
        window: tauri::WebviewWindow,
        app: tauri::AppHandle,
        state: tauri::State<'_, Arc<AppState>>,
        default_name: String,
        extension: String,
    ) -> Result<Option<String>, String> {
        ensure_viewer_window(&window)?;
        let st = state.inner().clone();
        tauri::async_runtime::spawn_blocking(move || {
            pick_save_path_inner(&app, &st, &default_name, &extension)
        })
        .await
        .map_err(|e| format!("Failed to join export picker task: {e}"))?
    }

    #[tauri::command]
    pub async fn viewer_save_exported_file(
        window: tauri::WebviewWindow,
        state: tauri::State<'_, Arc<AppState>>,
        source_relative: Option<String>,
        bytes: Option<Vec<u8>>,
    ) -> Result<String, String> {
        ensure_viewer_window(&window)?;
        let st = state.inner().clone();
        tauri::async_runtime::spawn_blocking(move || {
            save_exported_file_inner(&st, source_relative.as_deref(), bytes.as_deref())
        })
        .await
        .map_err(|e| format!("Failed to join export save task: {e}"))?
    }

    #[tauri::command]
    pub fn viewer_reveal_last_export(
        window: tauri::WebviewWindow,
        state: tauri::State<'_, Arc<AppState>>,
    ) -> Result<(), String> {
        ensure_viewer_window(&window)?;
        reveal_last_export_inner(&state)
    }

    #[tauri::command]
    pub fn viewer_get_preferences(
        window: tauri::WebviewWindow,
    ) -> Result<state::ViewerPreferences, String> {
        ensure_viewer_window(&window)?;
        Ok(state::viewer_preferences(&state::load_state()))
    }

    #[tauri::command]
    pub async fn viewer_update_preferences(
        window: tauri::WebviewWindow,
        patch: serde_json::Value,
    ) -> Result<(), String> {
        ensure_viewer_window(&window)?;
        super::mutate_state_checked_async(move |persistent| {
            state::apply_state_patch(persistent, &patch, state::StatePatchScope::ViewerOnly)
        })
        .await
    }

    #[tauri::command]
    pub async fn viewer_check_update(
        window: tauri::WebviewWindow,
        app: tauri::AppHandle,
        state: tauri::State<'_, Arc<AppState>>,
        is_manual: bool,
        update_url: Option<String>,
    ) -> Result<serde_json::Value, String> {
        ensure_viewer_window(&window)?;
        let st = state.inner().clone();
        tauri::async_runtime::spawn_blocking(move || {
            run_updater_check(&app, &st, is_manual, update_url)
        })
        .await
        .map_err(|e| format!("Update check task failed: {e}"))?
    }

    #[tauri::command]
    pub async fn viewer_install_update(
        window: tauri::WebviewWindow,
        app: tauri::AppHandle,
        state: tauri::State<'_, Arc<AppState>>,
        update_url: Option<String>,
    ) -> Result<(), String> {
        ensure_viewer_window(&window)?;
        let st = state.inner().clone();
        tauri::async_runtime::spawn_blocking(move || run_updater_install(&app, &st, update_url))
            .await
            .map_err(|e| format!("Update install task failed: {e}"))?
    }

    /// The fault studio asks for a job or a sweep, or (without a request) for the screen that
    /// follows its jobs. The main window plans and submits, after the user confirms there.
    #[tauri::command]
    pub async fn viewer_studio_job(
        window: tauri::WebviewWindow,
        app: tauri::AppHandle,
        state: tauri::State<'_, Arc<AppState>>,
        request: Option<studio_job::StudioRequest>,
    ) -> Result<bool, String> {
        ensure_viewer_window(&window)?;
        let st = state.inner().clone();
        tauri::async_runtime::spawn_blocking(move || studio_job_in_main_window(&app, &st, request))
            .await
            .map_err(|e| e.to_string())?
    }

    #[tauri::command]
    pub fn viewer_studio_jobs(
        window: tauri::WebviewWindow,
        state: tauri::State<'_, Arc<AppState>>,
    ) -> Result<studio_job::Listed, String> {
        ensure_viewer_window(&window)?;
        let open = open_studio_dataset(&state);
        Ok(state.studio_jobs.listed(open.as_ref()))
    }
}

fn build_viewer_bridge_plugin() -> tauri::plugin::TauriPlugin<tauri::Wry> {
    tauri::plugin::Builder::new("viewer-bridge")
        .invoke_handler(tauri::generate_handler![
            viewer_bridge::viewer_get_dataset_scenes,
            viewer_bridge::viewer_set_title,
            viewer_bridge::viewer_prepare_scene,
            viewer_bridge::viewer_request_feature_fetch,
            viewer_bridge::viewer_feature_fetch_state,
            viewer_bridge::viewer_show_library,
            viewer_bridge::viewer_open_folder_dialog,
            viewer_bridge::viewer_pick_save_path,
            viewer_bridge::viewer_save_exported_file,
            viewer_bridge::viewer_reveal_last_export,
            viewer_bridge::viewer_get_preferences,
            viewer_bridge::viewer_update_preferences,
            viewer_bridge::viewer_check_update,
            viewer_bridge::viewer_install_update,
            viewer_bridge::viewer_studio_job,
            viewer_bridge::viewer_studio_jobs,
        ])
        .build()
}

fn start_desktop_controller(app_handle: tauri::AppHandle, app_state: Arc<AppState>) -> Result<u16, String> {
    let test_env = coperceive_desktop::test_seams::test_env_active();
    if !coperceive_desktop::controller::controller_enabled(test_env) {
        return Err("Loopback controller is disabled outside test mode".to_string());
    }
    let secret = coperceive_desktop::token::generate_secure_token().map_err(|e| e.to_string())?;
    let mut cfg = ControllerConfig::new(0, secret.clone(), None);
    let handle_eval = app_handle.clone();
    cfg.eval_dispatcher = Some(Arc::new(move |script: String, target: Option<String>| {
        use tauri::Manager;
        let window = match target.as_deref() {
            Some(label) => handle_eval.get_webview_window(label),
            None => handle_eval
                .get_webview_window("viewer")
                .or_else(|| handle_eval.get_webview_window("main")),
        };
        if let Some(w) = window {
            w.eval(&script).map_err(|e| format!("w.eval failed: {e}"))
        } else {
            Err("No webview window found (neither 'viewer' nor 'main')".into())
        }
    }));
    let handle_library = app_handle.clone();
    cfg.library_shower = Some(Arc::new(move || show_library_window(&handle_library)));
    cfg.dataset_scenes = app_state.dataset_scenes.clone();
    let handle_title = app_handle.clone();
    cfg.viewer_titler = Some(Arc::new(move |scene: String| {
        apply_viewer_window_title(&handle_title, &scene);
    }));
    let handle_prepare = app_handle.clone();
    cfg.scene_preparer = Some(Arc::new(move |scene_id: String| {
        prepare_scene_in_main_window(&handle_prepare, &scene_id).unwrap_or(false)
    }));
    let handle_close = app_handle.clone();
    cfg.window_closer = Some(Arc::new(move |label: &str| {
        use tauri::Manager;
        if let Some(w) = handle_close.get_webview_window(label) {
            let _ = w.close();
        }
    }));
    let handle_viewer_state = app_handle.clone();
    let state_viewer_state = app_state.clone();
    cfg.viewer_state = Some(Arc::new(move || {
        use tauri::Manager;
        let viewer_open = handle_viewer_state.get_webview_window("viewer").is_some();
        let server_running = match state_viewer_state.sidecar.try_lock() {
            Ok(guard) => guard.is_some(),
            // Lock held while sidecar is starting or stopping.
            Err(_) => true,
        };
        (viewer_open, server_running)
    }));
    let handle_quit = app_handle.clone();
    cfg.app_quitter = Some(Arc::new(move || {
        state::flush_on_exit(state::EXIT_FLUSH_TIMEOUT);
        handle_quit.exit(0);
    }));

    let picker_handle = app_handle.clone();
    let picker_state = app_state.clone();
    cfg.export_picker = Some(Arc::new(move |default_name: &str, extension: &str| {
        pick_save_path_inner(&picker_handle, &picker_state, default_name, extension)
    }));

    let saver_state = app_state.clone();
    cfg.export_saver = Some(Arc::new(move |source_relative: Option<&str>, bytes: Option<&[u8]>| {
        save_exported_file_inner(&saver_state, source_relative, bytes)
    }));

    let revealer_state = app_state.clone();
    cfg.finder_revealer = Some(Arc::new(move || reveal_last_export_inner(&revealer_state)));

    let check_handle = app_handle.clone();
    let check_state = app_state.clone();
    cfg.updater_checker = Some(Arc::new(move |is_manual: bool, override_url_opt: Option<String>| {
        run_updater_check(&check_handle, &check_state, is_manual, override_url_opt)
    }));

    let install_handle = app_handle.clone();
    let install_state = app_state.clone();
    cfg.updater_installer = Some(Arc::new(move |override_url_opt: Option<String>| {
        run_updater_install(&install_handle, &install_state, override_url_opt)
    }));

    let cfg_clone = cfg.clone();
    let handle = app_handle.clone();
    let st = app_state.clone();

    let Some((port, _)) = controller::spawn_controller_if_enabled(test_env, cfg, move || {
        let h = handle.clone();
        let s = st.clone();
        tauri::async_runtime::spawn(async move {
            trigger_open_dataset_dialog(&h, &s).await;
        });
    })? else {
        return Err("Loopback controller is disabled outside test mode".to_string());
    };

    if let Ok(mut lock) = app_state.ctrl_port.lock() {
        *lock = Some(port);
    }
    if let Ok(path) = std::env::var("COPERCEIVE_CTRL_INFO_FILE") {
        // Test hook only. The file holds the loopback secret; the measurement
        // script reads it and must not print it.
        if let Some(parent) = Path::new(&path).parent() {
            let _ = fs::create_dir_all(parent);
        }
        let _ = fs::write(&path, format!("{port}\n{secret}\n"));
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let _ = fs::set_permissions(&path, fs::Permissions::from_mode(0o600));
        }
    }
    if let Ok(mut lock) = app_state.ctrl_secret.lock() {
        *lock = Some(secret);
    }
    if let Ok(mut lock) = app_state.controller_config.lock() {
        *lock = Some(cfg_clone);
    }

    Ok(port)
}

/// The About panel's contents: the bundle version (never CARGO_PKG_VERSION)
/// and the build's `git describe`, from `updater::about_fields`.
fn about_metadata(app: &tauri::AppHandle) -> tauri::menu::AboutMetadata<'static> {
    let about = coperceive_desktop::updater::about_fields(&app.package_info().name, &app.package_info().version, option_env!("GIT_DESCRIBE"), option_env!("BUILD_DATE"));
    tauri::menu::AboutMetadata {
        name: Some(about.name),
        version: Some(about.version),
        short_version: about.short_version,
        comments: Some(about.comments),
        credits: Some(about.credits),
        license: Some(about.license),
        ..Default::default()
    }
}

fn build_app_menu(
    app: &tauri::AppHandle,
    recent_roots: &[String],
) -> Result<tauri::menu::Menu<tauri::Wry>, tauri::Error> {
    use tauri::menu::*;

    let is_macos = cfg!(target_os = "macos");

    // About: muda's predefined item opens the native panel itself (macOS
    // standard About panel; Windows message box; GTK About dialog) and sends
    // no menu event. Coperceive -> About Coperceive on macOS, Help elsewhere.
    let about_item = PredefinedMenuItem::about(app, Some("About Coperceive"), Some(about_metadata(app)))?;

    // File Submenu
    let mut file_builder = SubmenuBuilder::new(app, "File")
        .item(&MenuItem::with_id(app, "open_dataset", "Open Dataset…", true, Some("CmdOrControl+O"))?)
        .item(&MenuItem::with_id(app, "open_hpc_dataset", "Open HPC Dataset…", true, None::<&str>)?)
        .item(&MenuItem::with_id(app, "get_data", "Get Data…", true, Some("CmdOrControl+G"))?)
        .item(&MenuItem::with_id(
            app,
            "import_folder",
            "Import from folder…",
            true,
            None::<&str>,
        )?);

    // Open Recent Submenu
    let mut recent_builder = SubmenuBuilder::new(app, "Open Recent");
    if recent_roots.is_empty() {
        recent_builder = recent_builder.item(&MenuItem::with_id(app, "no_recent", "No Recent Datasets", false, None::<&str>)?);
    } else {
        for (idx, r) in recent_roots.iter().enumerate() {
            let label = Path::new(r).file_name().and_then(|n| n.to_str()).unwrap_or(r);
            recent_builder = recent_builder.item(&MenuItem::with_id(app, format!("recent_{idx}"), label, true, None::<&str>)?);
        }
    }
    let recent_submenu = recent_builder.build()?;
    file_builder = file_builder.item(&recent_submenu);

    if !is_macos {
        file_builder = file_builder
            .separator()
            .item(&MenuItem::with_id(app, "settings", "Settings…", true, Some("CmdOrControl+,"))?)
            .separator()
            .item(&MenuItem::with_id(app, "quit", "Exit", true, Some("CmdOrControl+Q"))?);
    } else {
        file_builder = file_builder
            .separator()
            .close_window();
    }
    let file_submenu = file_builder.build()?;

    // Edit Submenu
    let edit_submenu = SubmenuBuilder::new(app, "Edit")
        .item(&PredefinedMenuItem::undo(app, None::<&str>)?)
        .item(&PredefinedMenuItem::redo(app, None::<&str>)?)
        .separator()
        .item(&PredefinedMenuItem::cut(app, None::<&str>)?)
        .item(&PredefinedMenuItem::copy(app, None::<&str>)?)
        .item(&PredefinedMenuItem::paste(app, None::<&str>)?)
        .item(&PredefinedMenuItem::select_all(app, None::<&str>)?)
        .build()?;

    // View Submenu
    let view_submenu = SubmenuBuilder::new(app, "View")
        .item(&MenuItem::with_id(app, "view_library", "Library", true, None::<&str>)?)
        .item(&MenuItem::with_id(app, "view_get_data", "Get Data", true, None::<&str>)?)
        .item(&MenuItem::with_id(app, "view_open_folder", "Open Folder", true, None::<&str>)?)
        .item(&MenuItem::with_id(app, "view_hpc_workspace", "HPC Workspace", true, None::<&str>)?)
        .separator()
        .item(&MenuItem::with_id(app, "toggle_sidebar", "Toggle Sidebar", true, Some("CmdOrControl+\\"))?)
        .separator()
        .item(&MenuItem::with_id(app, "viewpoint_orbit", "Orbit", true, Some("1"))?)
        .item(&MenuItem::with_id(app, "viewpoint_chase", "Chase", true, Some("2"))?)
        .item(&MenuItem::with_id(app, "viewpoint_drone", "Drone", true, Some("3"))?)
        .item(&MenuItem::with_id(app, "viewpoint_bird", "Bird", true, Some("4"))?)
        .separator()
        .item(&MenuItem::with_id(app, "toggle_fullscreen", "Enter Full Screen", true, Some("F"))?)
        .separator()
        .item(&MenuItem::with_id(app, "toggle_theme", "Toggle Theme", true, Some("CmdOrControl+T"))?)
        .separator()
        .item(&MenuItem::with_id(app, "zoom_reset", "Actual Size", true, Some("CmdOrControl+0"))?)
        .item(&MenuItem::with_id(app, "zoom_in", "Zoom In", true, Some("CmdOrControl+="))?)
        .item(&MenuItem::with_id(app, "zoom_out", "Zoom Out", true, Some("CmdOrControl+-"))?)
        .build()?;

    // Playback Submenu
    let playback_submenu = SubmenuBuilder::new(app, "Playback")
        .item(&MenuItem::with_id(app, "playback_toggle", "Play / Pause", true, Some("Space"))?)
        .item(&MenuItem::with_id(app, "playback_step_forward", "Step Forward", true, Some("]"))?)
        .item(&MenuItem::with_id(app, "playback_step_backward", "Step Backward", true, Some("["))?)
        .separator()
        .item(&MenuItem::with_id(app, "playback_speed_05", "0.5x Speed", true, None::<&str>)?)
        .item(&MenuItem::with_id(app, "playback_speed_10", "1.0x Speed", true, None::<&str>)?)
        .item(&MenuItem::with_id(app, "playback_speed_20", "2.0x Speed", true, None::<&str>)?)
        .build()?;

    // Help Submenu
    let mut help_builder = SubmenuBuilder::new(app, "Help");
    if !is_macos {
        help_builder = help_builder
            .item(&about_item)
            .separator();
    }
    let help_submenu = help_builder
        .item(&MenuItem::with_id(app, "open_demo", "Open the Demo", true, None::<&str>)?)
        .separator()
        .item(&MenuItem::with_id(app, "check_updates", "Check for Updates…", true, None::<&str>)?)
        .separator()
        .item(&MenuItem::with_id(app, "help_logs", "Show Logs", true, None::<&str>)?)
        .item(&MenuItem::with_id(app, "help_diagnostics", "Copy Diagnostics", true, None::<&str>)?)
        .item(&MenuItem::with_id(app, "help_share_diagnostics", "Share Diagnostics…", true, None::<&str>)?)
        .separator()
        .item(&MenuItem::with_id(app, "help_docs", "Documentation", true, None::<&str>)?)
        .item(&MenuItem::with_id(app, "help_repo", "GitHub Repository", true, None::<&str>)?)
        .item(&MenuItem::with_id(app, "help_issue", "Report Issue", true, None::<&str>)?)
        .build()?;

    let menu_builder = MenuBuilder::new(app);
    if is_macos {
        let app_submenu = SubmenuBuilder::new(app, "Coperceive")
            .item(&about_item)
            .separator()
            .item(&MenuItem::with_id(app, "settings", "Settings…", true, Some("CmdOrControl+,"))?)
            .separator()
            .hide()
            .hide_others()
            .show_all()
            .separator()
            .quit()
            .build()?;
        menu_builder
            .items(&[
                &app_submenu,
                &file_submenu,
                &edit_submenu,
                &view_submenu,
                &playback_submenu,
                &help_submenu,
            ])
            .build()
    } else {
        menu_builder
            .items(&[
                &file_submenu,
                &edit_submenu,
                &view_submenu,
                &playback_submenu,
                &help_submenu,
            ])
            .build()
    }
}

fn schedule_app_menu_refresh(
    app: &tauri::AppHandle,
    previous_recent: &[String],
    updated_recent: &[String],
) {
    if !state::recent_roots_changed(previous_recent, updated_recent) {
        return;
    }
    let handle = app.clone();
    let recent_roots = updated_recent.to_vec();
    let _ = app.run_on_main_thread(move || {
        if let Ok(menu) = build_app_menu(&handle, &recent_roots) {
            let _ = handle.set_menu(menu);
        }
    });
}

fn write_test_marker_file(state: &AppState, session: Option<(&str, &str)>) {
    let Ok(marker_path) = std::env::var("COPERCEIVE_TEST_MARKER_FILE") else {
        return;
    };
    let (origin, token, log_path_str) = match session {
        Some((orig, tok)) => {
            let log_path = state
                .sidecar
                .lock()
                .ok()
                .and_then(|s| s.as_ref().map(|sess| sess.log_path.display().to_string()))
                .unwrap_or_default();
            (orig, tok, log_path)
        }
        None => ("", "", String::new()),
    };
    let ctrl_port = state.ctrl_port.lock().ok().and_then(|p| *p).unwrap_or(0);
    let ctrl_secret = state
        .ctrl_secret
        .lock()
        .ok()
        .and_then(|s| s.clone())
        .unwrap_or_default();
    let _ = coperceive_desktop::test_seams::write_test_marker_atomic(
        Path::new(&marker_path),
        origin,
        token,
        &log_path_str,
        ctrl_port,
        &ctrl_secret,
    );
}

/// The library's shared maps root, passed to the local server so maps installed
/// from the Library card (library_root/maps) are found even when the server root
/// is a single scene directory.
fn library_maps_root() -> Option<PathBuf> {
    let persistent = state::load_state();
    let root = persistent
        .library_root
        .map(PathBuf::from)
        .or_else(|| {
            let default = state::default_library_root();
            default.is_dir().then_some(default)
        })?;
    // Pass it even before the directory exists: the server resolves it lazily,
    // and an install during this session must be visible without a restart.
    Some(root.join("maps"))
}

async fn start_local_session(
    app: &tauri::AppHandle,
    state: &AppState,
    data_root: String,
    view_query: Option<&str>,
) -> Result<SessionPayload, String> {
    start_local_session_inner(app, state, data_root, false, view_query).await
}

async fn start_local_session_inner(
    app: &tauri::AppHandle,
    state: &AppState,
    data_root: String,
    is_restore: bool,
    view_query: Option<&str>,
) -> Result<SessionPayload, String> {
    let root_path = PathBuf::from(&data_root);
    if let Err(msg) = state::validate_dataset_root(&root_path) {
        return Err(msg);
    }

    // Stop existing session if one was running
    {
        let mut lock = state.sidecar.lock().map_err(|e| e.to_string())?;
        if let Some(mut existing) = lock.take() {
            let _ = existing.stop();
        }
        if let Ok(mut current) = state.stream_key.lock() {
            *current = None;
        }
        if let Ok(mut scenes) = state.dataset_scenes.lock() {
            *scenes = serde_json::Value::Null;
        }
    }

    let python_bin = resolve_python_binary(app);
    let maps_root = library_maps_root();
    let cwd = std::env::current_dir().ok();
    let path_len = std::env::var_os("PATH").map(|p| p.len()).unwrap_or(0);
    set_auto_connect_state(
        app,
        state,
        "spawning_sidecar",
        serde_json::json!({
            "python_bin": python_bin.display().to_string(),
            "python_exists": python_bin.is_file(),
            "data_root": data_root,
            "maps_root": maps_root.as_ref().map(|p| p.display().to_string()),
            "cwd": cwd.as_ref().map(|p| p.display().to_string()),
            "path_len": path_len,
        }),
    );
    let mut extra_args = Vec::new();
    if let Some(pred_dir) = coperceive_desktop::demo::demo_predictions_for_path(&root_path) {
        extra_args.push("--predictions".to_string());
        extra_args.push(pred_dir.to_string_lossy().into_owned());
    }

    let mut session =
        SidecarSession::spawn_with_args(&python_bin, &root_path, maps_root.as_deref(), None, &extra_args)
        .map_err(|e| format!("Failed to spawn local sidecar: {}", e))?;

    let token = session.token.clone();

    // Wait for the server's port report, then poll until healthy (up to 60 seconds together)
    let start_time = Instant::now();
    set_auto_connect_state(
        app,
        state,
        "polling_health",
        serde_json::json!({
            "port": session.port(),
            "alive": session.is_alive(),
        }),
    );
    if let Err(e) = session.wait_until_healthy(Duration::from_secs(60)) {
        let alive_after_timeout = session.is_alive();
        set_auto_connect_state(
            app,
            state,
            "error",
            serde_json::json!({
                "stage": "polling_health",
                "port": session.port(),
                "alive": alive_after_timeout,
                "poll_elapsed_ms": start_time.elapsed().as_millis() as u64,
                "error": e,
            }),
        );
        // Prevent deletion of log on failed start
        session.preserve_log = true;
        let mut log_tail = String::new();
        if let Ok(content) = fs::read_to_string(&session.log_path) {
            let lines: Vec<&str> = content.lines().collect();
            let start = lines.len().saturating_sub(20);
            log_tail = lines[start..].join("\n");
        }
        // Copy the server log (serve-<id>.log) to the log dir under its own name
        if let Some(name) = session.log_path.file_name() {
            let log_dir = platform::get_log_dir();
            let _ = fs::create_dir_all(&log_dir);
            let _ = fs::copy(&session.log_path, log_dir.join(name));
        }
        let tail_msg = if log_tail.trim().is_empty() {
            format!("(Log file {} was empty or could not be read)", session.log_path.display())
        } else {
            format!("Last 20 lines of server log ({}):\n{}", session.log_path.display(), log_tail)
        };
        let _ = session.stop();
        return Err(format!("Timed out waiting for local serve (alive={}): {}\n\n{}", alive_after_timeout, e, tail_msg));
    }
    let Some(origin) = session.origin() else {
        return Err("Local serve became healthy without a reported port".to_string());
    };
    if let Ok(lock) = state.controller_config.lock() {
        if let Some(ref cfg) = *lock {
            cfg.set_allowed_origin(origin.clone());
        }
    }

    let elapsed = start_time.elapsed();
    set_auto_connect_state(
        app,
        state,
        "health_ready",
        serde_json::json!({
            "port": session.port(),
            "poll_elapsed_ms": elapsed.as_millis() as u64,
        }),
    );
    println!("[local-serve] Local server started and became healthy in {:.2?}", elapsed);
    let _ = std::io::Write::flush(&mut std::io::stdout());
    {
        let log_dir = platform::get_log_dir();
        let _ = fs::create_dir_all(&log_dir);
        let log_file = log_dir.join("desktop.log");
        if let Ok(mut f) = fs::OpenOptions::new().create(true).append(true).open(&log_file) {
            use std::io::Write;
            let _ = writeln!(f, "[startup] Local server at {} became healthy in {:.2?}", origin, elapsed);
        }
    }

    // Persist new root to state.json and update recent_roots
    {
        let (previous_recent, updated_recent) = state::mutate_state(|persistent| {
            let previous_recent = persistent.recent_roots.clone();
            if !is_restore || persistent.last_data_root.as_deref() != Some(data_root.as_str()) {
                persistent.last_scene_id = None;
                persistent.last_sample_index = None;
                persistent.last_timestamp_us = None;
                persistent._legacy_timestamp_ns = None;
                persistent.agent_visibility = None;
            }
            persistent.last_data_root = Some(data_root.clone());
            state::add_recent_root(persistent, &data_root);
            (previous_recent, persistent.recent_roots.clone())
        });

        schedule_app_menu_refresh(app, &previous_recent, &updated_recent);
    }

    let ctrl_port = state.ctrl_port.lock().ok().and_then(|p| *p).unwrap_or(0);
    set_auto_connect_state(
        app,
        state,
        "state_saved",
        serde_json::json!({ "origin": origin }),
    );

    // Open viewer window at session.origin with initialization_script
    set_auto_connect_state(
        app,
        state,
        "opening_viewer",
        serde_json::json!({ "origin": origin }),
    );
    if let Err(e) = open_viewer_window(
        app, &origin, &token, &data_root, ctrl_port, state, view_query,
    ) {
        set_auto_connect_state(
            app,
            state,
            "error",
            serde_json::json!({ "stage": "opening_viewer", "error": e }),
        );
        session.preserve_log = true;
        let _ = session.stop();
        return Err(e);
    }
    set_auto_connect_state(
        app,
        state,
        "connected",
        serde_json::json!({ "origin": origin }),
    );

    let payload = SessionPayload {
        origin,
        token,
        server_version: "0.0.0".to_string(),
        data_root: data_root.clone(),
        target_type: "local".to_string(),
    };

    {
        let mut lock = state.sidecar.lock().map_err(|e| e.to_string())?;
        *lock = Some(session);
    }
    {
        let mut lock = state.current_root.lock().map_err(|e| e.to_string())?;
        *lock = Some(data_root);
    }

    write_test_marker_file(state, Some((&payload.origin, &payload.token)));

    Ok(payload)
}

#[tauri::command]
async fn start_local(
    app: tauri::AppHandle,
    state: tauri::State<'_, Arc<AppState>>,
    data_root: String,
    start_fresh: Option<bool>,
    view_query: Option<String>,
) -> Result<SessionPayload, String> {
    if start_fresh.unwrap_or(false) {
        state::mutate_state(|persistent| {
            persistent.last_scene_id = None;
            persistent.last_sample_index = None;
            persistent.last_timestamp_us = None;
            persistent.agent_visibility = None;
            persistent.layer_toggles = Some(state::LayerToggles::default());
            persistent.selected_camera = None;
            persistent.split_view = None;
            persistent.panel_collapse = Some(state::PanelCollapseState::default());
        });
    }
    let view_query = checked_view_query(view_query);
    start_local_session(&app, state.inner(), data_root, view_query.as_deref()).await
}

#[tauri::command]
async fn stop_local(state: tauri::State<'_, Arc<AppState>>) -> Result<(), String> {
    let mut lock = state.sidecar.lock().map_err(|e| e.to_string())?;
    if let Some(mut session) = lock.take() {
        session.stop().map_err(|e| format!("Failed to stop sidecar: {}", e))?;
    }
    Ok(())
}

static IMPORT_PID: Mutex<Option<u32>> = Mutex::new(None);

/// One background library validation at a time.
static VALIDATION_RUNNING: AtomicBool = AtomicBool::new(false);

#[tauri::command]
fn import_from_folder(
    app: tauri::AppHandle,
    source: String,
    dest: String,
    images: String,
    media_roots: Vec<String>,
    griffin_root: Option<String>,
) -> Result<(), String> {
    use coperceive_desktop::pack::scene_pack_args;
    use std::io::{BufRead, BufReader};
    use std::process::Stdio;
    use tauri::Emitter;

    {
        let slot = IMPORT_PID.lock().map_err(|err| err.to_string())?;
        if slot.is_some() {
            return Err("an import is already running".into());
        }
    }
    let effective_dest = if dest.trim().is_empty() {
        let p = state::load_state();
        p.library_root
            .unwrap_or_else(|| state::default_library_root().to_string_lossy().into_owned())
    } else {
        dest
    };
    let args = scene_pack_args(
        &source,
        &effective_dest,
        &images,
        &media_roots,
        griffin_root.as_deref(),
    )?;
    let python = resolve_python_binary(&app);
    let mut child = platform::python_command(&python)
        .args(&args)
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|err| format!("failed to start scene pack: {err}"))?;
    let pid = child.id();
    {
        let mut slot = IMPORT_PID.lock().map_err(|err| err.to_string())?;
        *slot = Some(pid);
    }
    let stdout = child.stdout.take();
    let stderr = child.stderr.take();
    std::thread::spawn(move || {
        let app_out = app.clone();
        let stdout_thread = std::thread::spawn(move || {
            if let Some(pipe) = stdout {
                for line in BufReader::new(pipe).lines().map_while(Result::ok) {
                    let payload = serde_json::from_str::<serde_json::Value>(&line)
                        .unwrap_or_else(|_| serde_json::json!({"event": "log", "line": line}));
                    let _ = app_out.emit("import-progress", payload);
                }
            }
        });
        let app_err = app.clone();
        let stderr_thread = std::thread::spawn(move || {
            if let Some(pipe) = stderr {
                for line in BufReader::new(pipe).lines().map_while(Result::ok) {
                    let _ = app_err.emit(
                        "import-progress",
                        serde_json::json!({"event": "log", "line": line}),
                    );
                }
            }
        });
        let status = child.wait();
        let _ = stdout_thread.join();
        let _ = stderr_thread.join();
        if let Ok(mut slot) = IMPORT_PID.lock() {
            if *slot == Some(pid) {
                *slot = None;
            }
        }
        let code = status.ok().and_then(|value| value.code()).unwrap_or(1);
        let _ = app.emit("import-progress", serde_json::json!({"event": "exit", "code": code}));
    });
    Ok(())
}

#[tauri::command]
fn cancel_import() -> Result<(), String> {
    let pid = {
        let mut slot = IMPORT_PID.lock().map_err(|err| err.to_string())?;
        slot.take()
    };
    if let Some(pid) = pid {
        let _ = platform::terminate_process(pid);
    }
    Ok(())
}

static DATASET_JOB_PID: Mutex<Option<u32>> = Mutex::new(None);

#[tauri::command]
fn library_thumbnail(scene_path: String) -> Result<Option<Vec<u8>>, String> {
    let p = state::load_state();
    let root = p
        .library_root
        .unwrap_or_else(|| state::default_library_root().to_string_lossy().into_owned());
    coperceive_desktop::library::read_thumbnail_bytes(Path::new(&root), &scene_path)
}

/// Open Folder's "Folder check": what a folder holds, read from its manifests.
#[tauri::command]
fn inspect_folder(path: String) -> coperceive_desktop::library::FolderCheck {
    let library_root = state::load_state().library_root.map(PathBuf::from);
    coperceive_desktop::library::inspect_folder(Path::new(&path), library_root.as_deref())
}

#[tauri::command]
fn get_storage_info() -> Result<coperceive_desktop::library::StorageStats, String> {
    let p = state::load_state();
    let is_configured = p.library_root.is_some();
    let root = p
        .library_root
        .unwrap_or_else(|| state::default_library_root().to_string_lossy().into_owned());
    Ok(coperceive_desktop::library::get_storage_stats(Path::new(&root), is_configured))
}

#[tauri::command]
async fn set_library_root(
    new_root: String,
) -> Result<coperceive_desktop::library::StorageStats, String> {
    let new_root_clone = new_root.clone();
    mutate_state_checked_async(move |p| {
        p.library_root = Some(new_root_clone);
        Ok(())
    })
    .await?;
    Ok(coperceive_desktop::library::get_storage_stats(Path::new(&new_root), true))
}

#[tauri::command]
async fn move_library_root(
    new_root: String,
) -> Result<coperceive_desktop::library::StorageStats, String> {
    let p = state::load_state();
    let old_root = p
        .library_root
        .clone()
        .unwrap_or_else(|| state::default_library_root().to_string_lossy().into_owned());
    coperceive_desktop::library::move_library_scenes(Path::new(&old_root), Path::new(&new_root))
        .map_err(|e| format!("Failed to move library: {e}"))?;
    let new_root_clone = new_root.clone();
    mutate_state_checked_async(move |p| {
        p.library_root = Some(new_root_clone);
        Ok(())
    })
    .await?;
    Ok(coperceive_desktop::library::get_storage_stats(Path::new(&new_root), true))
}

/// The verified CARLA town table plus installed maps under <library_root>/maps.
#[tauri::command]
async fn list_carla_maps(app: tauri::AppHandle) -> Result<serde_json::Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let persistent = state::load_state();
        let library_root = persistent
            .library_root
            .unwrap_or_else(|| state::default_library_root().to_string_lossy().into_owned());
        let maps_root = PathBuf::from(library_root).join("maps");
        let python = resolve_python_binary(&app);
        let output = platform::python_command(&python)
            .args([
                "-m", "coperceive.cli", "maps", "list",
                "--maps", &maps_root.to_string_lossy(),
            ])
            .output()
            .map_err(|error| format!("Could not list CARLA maps: {error}"))?;
        if !output.status.success() {
            return Err(String::from_utf8_lossy(&output.stderr).trim().to_string());
        }
        serde_json::from_slice(&output.stdout)
            .map_err(|error| format!("Could not read CARLA map list: {error}"))
    })
    .await
    .map_err(|error| format!("CARLA map list failed: {error}"))?
}

/// One answer for the Library's search box: the state of the scene index of the library
/// folder, one step of building it, or a search. It is what `coperceive scenes app` prints,
/// the same document the local server's scene-search routes return. Only the main window,
/// which shows the Library, may call it, and one answer is waited for at most
/// `SCENE_SEARCH_TIME_LIMIT` (the command is then stopped).
#[tauri::command]
async fn library_scene_search(
    app: tauri::AppHandle,
    window: tauri::WebviewWindow,
    request: String,
    query: Option<String>,
) -> Result<serde_json::Value, String> {
    coperceive_desktop::library::scene_search_caller(window.label())?;
    tauri::async_runtime::spawn_blocking(move || {
        let persistent = state::load_state();
        let library_root = persistent
            .library_root
            .unwrap_or_else(|| state::default_library_root().to_string_lossy().into_owned());
        let args = coperceive_desktop::library::scene_search_args(
            &library_root,
            &request,
            query.as_deref(),
        )?;
        let python = resolve_python_binary(&app);
        let mut command = platform::python_command(&python);
        command.args(&args);
        coperceive_desktop::library::scene_search_run(
            &mut command,
            coperceive_desktop::library::SCENE_SEARCH_TIME_LIMIT,
        )
    })
    .await
    .map_err(|error| format!("Scene search failed: {error}"))?
}

/// The optional plain-English part of the Library's search box: the query that the user's
/// language model server on this computer writes for `sentence`, as `coperceive scenes
/// translate --json` prints it. The query is shown, never run. The command checks that
/// `endpoint` is exactly `http://127.0.0.1:PORT`, where it sends the request. Only the main
/// window may call it, and one answer is waited for at most `SCENE_SEARCH_TIME_LIMIT`.
#[tauri::command]
async fn library_query_translate(
    app: tauri::AppHandle,
    window: tauri::WebviewWindow,
    sentence: String,
    endpoint: String,
    model: Option<String>,
) -> Result<serde_json::Value, String> {
    coperceive_desktop::library::scene_search_caller(window.label())?;
    tauri::async_runtime::spawn_blocking(move || {
        let args = coperceive_desktop::library::query_translate_args(
            &endpoint,
            model.as_deref(),
            &sentence,
        )?;
        let python = resolve_python_binary(&app);
        let mut command = platform::python_command(&python);
        command.args(&args);
        coperceive_desktop::library::query_translate_run(
            &mut command,
            coperceive_desktop::library::SCENE_SEARCH_TIME_LIMIT,
        )
    })
    .await
    .map_err(|error| format!("The translation failed: {error}"))?
}

/// One answer for the Library's dataset report: the statistics documents of the library
/// folder and of each folder directly in it (`folders` absent), or the HTML report of the
/// documents of `folders`, in that order. It is what `coperceive dataset app` prints, the same
/// document the local server's dataset-stats routes return. Only the main window, which shows
/// the Library, may call it, and one answer is waited for at most `DATASET_REPORT_TIME_LIMIT`.
#[tauri::command]
async fn library_dataset_report(
    app: tauri::AppHandle,
    window: tauri::WebviewWindow,
    folders: Option<Vec<String>>,
) -> Result<serde_json::Value, String> {
    if window.label() != coperceive_desktop::library::SCENE_SEARCH_WINDOW {
        return Err(format!(
            "The dataset report answers the Library in the main window only, and this call \
             came from the window {:?}. Compare datasets from the Library in the main window.",
            window.label()
        ));
    }
    tauri::async_runtime::spawn_blocking(move || {
        let persistent = state::load_state();
        let library_root = persistent
            .library_root
            .unwrap_or_else(|| state::default_library_root().to_string_lossy().into_owned());
        let args =
            coperceive_desktop::library::dataset_report_args(&library_root, folders.as_deref())?;
        let python = resolve_python_binary(&app);
        let mut command = platform::python_command(&python);
        command.args(&args);
        coperceive_desktop::library::dataset_report_run(
            &mut command,
            coperceive_desktop::library::DATASET_REPORT_TIME_LIMIT,
        )
    })
    .await
    .map_err(|error| format!("The dataset report failed: {error}"))?
}

/// Install one town whose SHA-256 is pinned in ADR 0008.
#[tauri::command]
async fn install_carla_map(
    app: tauri::AppHandle,
    town: String,
) -> Result<serde_json::Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        use std::io::{BufRead, BufReader, Read};
        use std::process::Stdio;
        use tauri::Emitter;
        let persistent = state::load_state();
        let library_root = persistent
            .library_root
            .unwrap_or_else(|| state::default_library_root().to_string_lossy().into_owned());
        let library_root = PathBuf::from(library_root)
            .canonicalize()
            .map_err(|error| format!("Could not open the library root: {error}"))?;
        let maps_root = library_root.join("maps");
        let python = resolve_python_binary(&app);
        let mut child = platform::python_command(&python)
            .args([
                "-m", "coperceive.cli", "maps", "install",
                "--town", &town,
                "--maps", &maps_root.to_string_lossy(),
                "--scenes", &library_root.to_string_lossy(),
                "--progress-json",
            ])
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .map_err(|error| format!("Could not start the CARLA map installer: {error}"))?;
        let stderr = child.stderr.take().map(|stderr| {
            std::thread::spawn(move || {
                let mut text = String::new();
                let _ = BufReader::new(stderr).read_to_string(&mut text);
                text
            })
        });
        let stdout = child
            .stdout
            .take()
            .ok_or_else(|| "Could not read CARLA map progress.".to_string())?;
        let mut report: Option<serde_json::Value> = None;
        for line in BufReader::new(stdout).lines() {
            let line = line.map_err(|error| format!("Could not read CARLA map progress: {error}"))?;
            if line.trim().is_empty() { continue; }
            match serde_json::from_str::<serde_json::Value>(&line) {
                Ok(event) if event.get("event").and_then(|v| v.as_str()) == Some("result") => {
                    report = event.get("report").cloned();
                }
                Ok(event) => { let _ = app.emit("carla-map-progress", event); }
                Err(_) => {
                    let _ = app.emit(
                        "carla-map-progress",
                        serde_json::json!({"event": "log", "message": line}),
                    );
                }
            }
        }
        let status = child
            .wait()
            .map_err(|error| format!("The CARLA map installer did not finish: {error}"))?;
        let stderr = stderr.and_then(|handle| handle.join().ok()).unwrap_or_default();
        if !status.success() {
            return Err(format!(
                "CARLA map install failed: {}",
                stderr.trim().lines().last().unwrap_or("unknown error")
            ));
        }
        report.ok_or_else(|| "The CARLA map installer returned no result.".to_string())
    })
    .await
    .map_err(|error| format!("CARLA map install failed: {error}"))?
}

#[tauri::command]
async fn remove_carla_map(app: tauri::AppHandle, town: String) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || {
        let persistent = state::load_state();
        let library_root = persistent
            .library_root
            .unwrap_or_else(|| state::default_library_root().to_string_lossy().into_owned());
        let maps_root = PathBuf::from(library_root).join("maps");
        let python = resolve_python_binary(&app);
        let output = platform::python_command(&python)
            .args([
                "-m", "coperceive.cli", "maps", "remove",
                "--town", &town,
                "--maps", &maps_root.to_string_lossy(),
            ])
            .output()
            .map_err(|error| format!("Could not remove the CARLA map: {error}"))?;
        if output.status.success() { Ok(()) }
        else { Err(String::from_utf8_lossy(&output.stderr).trim().to_string()) }
    })
    .await
    .map_err(|error| format!("CARLA map removal failed: {error}"))?
}

/// One-click install of the official Town03 OpenDRIVE for a library scene:
/// download (pinned mirror + SHA), ingest as a shared map, align to the scene
/// poses, store under library_root/maps. Progress events are streamed as
/// `town-map-progress` payloads.
#[tauri::command]
async fn download_town_map(
    app: tauri::AppHandle,
    scene_path: String,
) -> Result<serde_json::Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        use std::io::{BufRead, BufReader, Read};
        use std::process::Stdio;
        use tauri::Emitter;

        let persistent = state::load_state();
        let library_root = persistent
            .library_root
            .unwrap_or_else(|| state::default_library_root().to_string_lossy().into_owned());
        let library_root = PathBuf::from(library_root)
            .canonicalize()
            .map_err(|error| format!("Could not open the library root: {error}"))?;
        let scene = PathBuf::from(&scene_path)
            .canonicalize()
            .map_err(|error| format!("Could not open the scene: {error}"))?;
        if !scene.starts_with(&library_root) {
            return Err("The scene is not inside the library root.".to_string());
        }
        let map_name = coperceive_desktop::library::scene_map_name(&scene)
            .ok_or_else(|| "This scene does not declare a CARLA map name.".to_string())?;
        if map_name != "Carla/Maps/Town03" {
            return Err(format!(
                "One-click download is implemented for Town03 only; this scene names {map_name}."
            ));
        }
        let maps_root = library_root.join("maps");
        let python = resolve_python_binary(&app);
        let mut child = platform::python_command(&python)
            .args([
                "-m",
                "coperceive.cli",
                "maps",
                "install-town03",
                "--maps",
                &maps_root.to_string_lossy(),
                "--scenes",
                &library_root.to_string_lossy(),
                "--progress-json",
            ])
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .map_err(|error| format!("Could not start the map installer: {error}"))?;
        let stderr = child.stderr.take().map(|stderr| {
            std::thread::spawn(move || {
                let mut text = String::new();
                let mut reader = BufReader::new(stderr);
                let _ = reader.read_to_string(&mut text);
                text
            })
        });
        let stdout = child
            .stdout
            .take()
            .ok_or_else(|| "Could not read the map installer output.".to_string())?;
        let mut report: Option<serde_json::Value> = None;
        for line in BufReader::new(stdout).lines() {
            let line = line.map_err(|error| format!("Could not read map progress: {error}"))?;
            if line.trim().is_empty() {
                continue;
            }
            let event: serde_json::Value = match serde_json::from_str(&line) {
                Ok(value) => value,
                Err(_) => {
                    let _ = app.emit(
                        "town-map-progress",
                        serde_json::json!({"event": "log", "message": line}),
                    );
                    continue;
                }
            };
            if event.get("event").and_then(|value| value.as_str()) == Some("result") {
                report = event.get("report").cloned();
            } else {
                let _ = app.emit("town-map-progress", event);
            }
        }
        let status = child
            .wait()
            .map_err(|error| format!("The map installer did not finish: {error}"))?;
        let stderr = stderr
            .and_then(|handle| handle.join().ok())
            .unwrap_or_default();
        if !status.success() {
            return Err(format!(
                "Town03 map install failed: {}",
                stderr.trim().lines().last().unwrap_or("unknown error")
            ));
        }
        report.ok_or_else(|| "The map installer returned no result.".to_string())
    })
    .await
    .map_err(|error| format!("Town03 map install failed: {error}"))?
}

#[tauri::command]
fn get_library_scenes(
    app: tauri::AppHandle,
) -> Result<Vec<coperceive_desktop::library::LibrarySceneInfo>, String> {
    let p = state::load_state();
    let root = p
        .library_root
        .unwrap_or_else(|| state::default_library_root().to_string_lossy().into_owned());
    let cache = p.validation_cache.unwrap_or_default();
    let mut scenes = coperceive_desktop::library::scan_library_scenes_with_cache(Path::new(&root), &cache);
    if coperceive_desktop::demo::is_demo_valid() {
        if let Ok(demo_scene) = coperceive_desktop::demo::demo_scene_path() {
            if let Some(mut info) = coperceive_desktop::library::parse_scene_info_with_cache(
                &demo_scene,
                &cache,
                demo_scene.parent().unwrap_or(Path::new("")),
            ) {
                info.dataset = "Demo (synthetic)".to_string();
                info.is_valid = Some(true);
                scenes.push(info);
            }
        }
    }
    scenes.sort_by(|a, b| a.scene_id.cmp(&b.scene_id));
    let pending = {
        use tauri::Manager;
        let app_state = app.state::<Arc<AppState>>();
        let mut seen = app_state
            .validated_scenes_this_run
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        scenes
            .iter()
            .filter(|scene| {
                !coperceive_desktop::demo::is_demo_path(Path::new(&scene.path))
                    || scene.duration_s.is_none()
            })
            .map(|scene| {
                let needs_duration_backfill =
                    scene.is_valid.is_some() && scene.duration_s.is_none();
                let already_tried = needs_duration_backfill && !seen.insert(scene.path.clone());
                let cached =
                    scene.is_valid.is_some() && (scene.duration_s.is_some() || already_tried);
                (scene.path.clone(), cached)
            })
            .collect()
    };
    spawn_library_validation(app, pending);
    Ok(scenes)
}

#[tauri::command]
async fn delete_library_scene(scene_path: String) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || {
        let path = Path::new(&scene_path);
        if coperceive_desktop::demo::is_demo_path(path) {
            coperceive_desktop::demo::delete_demo()?;
        } else {
            coperceive_desktop::library::delete_scene_to_trash(path)
                .map_err(|e| format!("Failed to delete scene: {e}"))?;
        }
        // The scene is gone, so its kept check goes too. If that fails, only a small
        // folder in the app's data stays behind, which nothing reads again.
        use coperceive_desktop::scene_check;
        let _ = scene_check::forget(&scene_check::default_store(), &scene_path);
        Ok(())
    })
    .await
    .map_err(|e| format!("Task execution failed: {e}"))?
}

#[tauri::command]
async fn ensure_demo_scene(app: tauri::AppHandle) -> Result<coperceive_desktop::demo::DemoOutcome, String> {
    use tauri::Emitter;
    let python = resolve_python_binary(&app);
    let app_for_progress = app.clone();
    let outcome = tauri::async_runtime::spawn_blocking(move || {
        coperceive_desktop::demo::ensure_demo_with_progress(&python, |stage, elapsed_seconds| {
            let _ = app_for_progress.emit(
                "coperceive-demo-progress",
                serde_json::json!({
                    "stage": stage,
                    "elapsed_seconds": elapsed_seconds,
                }),
            );
        })
    })
    .await
    .map_err(|e| format!("Task execution failed: {e}"))??;

    println!(
        "COPERCEIVE_DEMO_OUTCOME: python={} elapsed_s={:.2} bytes={} cached={} path={}",
        outcome.python_path,
        outcome.elapsed_seconds,
        outcome.bytes,
        outcome.cached,
        outcome.path
    );
    let _ = std::io::Write::flush(&mut std::io::stdout());
    Ok(outcome)
}

#[tauri::command]
fn cancel_demo_scene() -> Result<(), String> {
    coperceive_desktop::demo::cancel_demo()
}

#[tauri::command]
async fn dismiss_welcome_card() -> Result<(), String> {
    mutate_state_checked_async(|p| {
        p.welcome_card_dismissed = true;
        Ok(())
    })
    .await
}

#[tauri::command]
fn reveal_in_finder(path: String) -> Result<(), String> {
    platform::reveal_path(Path::new(&path))
}

#[tauri::command]
fn dataset_dry_run(
    app: tauri::AppHandle,
    dataset_id: String,
    preset_id: String,
) -> Result<serde_json::Value, String> {
    // Test-only: the e2e cannot wait for the Hugging Face tree listing, so the
    // deterministic fake job returns the same JSON shape without network access.
    // Inert unless COPERCEIVE_TEST_FAKE_DATASET_JOB is set in test mode.
    if coperceive_desktop::test_seams::fake_dataset_job_enabled() {
        return Ok(coperceive_desktop::test_seams::fake_dry_run_result(
            &dataset_id, &preset_id,
        ));
    }

    let p = state::load_state();
    let root = p
        .library_root
        .unwrap_or_else(|| state::default_library_root().to_string_lossy().into_owned());
    let python = resolve_python_binary(&app);
    let output = platform::python_command(&python)
        .args([
            "-m",
            "coperceive.cli",
            "dataset",
            "dry-run",
            &dataset_id,
            &preset_id,
            "--dest",
            &root,
        ])
        .output()
        .map_err(|e| format!("Failed to execute dry-run: {e}"))?;

    let stdout_str = String::from_utf8_lossy(&output.stdout);
    if let Some(start_idx) = stdout_str.find('{') {
        let json_part = &stdout_str[start_idx..];
        if let Ok(val) = serde_json::from_str::<serde_json::Value>(json_part) {
            return Ok(val);
        }
    }
    Err(format!(
        "Dry-run failed: {}",
        String::from_utf8_lossy(&output.stderr)
    ))
}

#[tauri::command]
fn start_dataset_job(
    app: tauri::AppHandle,
    dataset_id: String,
    preset_id: String,
    accept_terms: bool,
) -> Result<(), String> {
    use std::io::{BufRead, BufReader};
    use std::process::{Command, Stdio};
    use tauri::Emitter;

    {
        let slot = DATASET_JOB_PID.lock().map_err(|err| err.to_string())?;
        if slot.is_some() {
            return Err("a dataset job is already running".into());
        }
    }
    let fake_job = coperceive_desktop::test_seams::fake_dataset_job_enabled();
    let p = state::load_state();
    let root = p
        .library_root
        .unwrap_or_else(|| state::default_library_root().to_string_lossy().into_owned());
    if !fake_job {
        let dataset_id_clone = dataset_id.clone();
        let preset_id_clone = preset_id.clone();
        state::mutate_state(|persistent| {
            persistent.pending_download = Some(state::PendingDownload {
                dataset_id: dataset_id_clone,
                preset_id: preset_id_clone,
            });
        });
    }
    let mut command = if fake_job {
        // Test-only: the e2e pauses, resumes and cancels a real child process,
        // but that child emits NDJSON locally instead of downloading Griffin.
        // Inert unless COPERCEIVE_TEST_FAKE_DATASET_JOB is set in test mode.
        let mut command = coperceive_desktop::platform::console_command("/bin/sh");
        command
            .arg("-c")
            .arg(coperceive_desktop::test_seams::FAKE_DATASET_JOB_SCRIPT);
        command
    } else {
        let python = resolve_python_binary(&app);
        let mut cmd_args = vec![
            "-m".to_string(),
            "coperceive.cli".to_string(),
            "dataset".to_string(),
            "download".to_string(),
            dataset_id,
            preset_id,
            "--dest".to_string(),
            root,
        ];
        if accept_terms {
            cmd_args.push("--accept-terms".to_string());
        }
        let mut command = platform::python_command(&python);
        command.args(&cmd_args);
        command
    };

    let mut child = command
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|err| format!("failed to start dataset job: {err}"))?;
    let pid = child.id();
    {
        let mut slot = DATASET_JOB_PID.lock().map_err(|err| err.to_string())?;
        *slot = Some(pid);
    }
    let stdout = child.stdout.take();
    let stderr = child.stderr.take();
    std::thread::spawn(move || {
        let app_out = app.clone();
        let stdout_thread = std::thread::spawn(move || {
            if let Some(pipe) = stdout {
                for line in BufReader::new(pipe).lines().map_while(Result::ok) {
                    let payload = serde_json::from_str::<serde_json::Value>(&line)
                        .unwrap_or_else(|_| serde_json::json!({"event": "log", "line": line}));
                    if payload.get("event").and_then(|value| value.as_str()) == Some("complete") {
                        state::mutate_state(|persistent| {
                            persistent.pending_download = None;
                        });
                    }
                    let _ = app_out.emit("dataset-progress", payload);
                }
            }
        });
        let app_err = app.clone();
        let stderr_thread = std::thread::spawn(move || {
            if let Some(pipe) = stderr {
                for line in BufReader::new(pipe).lines().map_while(Result::ok) {
                    let _ = app_err.emit(
                        "dataset-progress",
                        serde_json::json!({"event": "log", "line": line}),
                    );
                }
            }
        });
        let status = child.wait();
        let _ = stdout_thread.join();
        let _ = stderr_thread.join();
        if let Ok(mut slot) = DATASET_JOB_PID.lock() {
            if *slot == Some(pid) {
                *slot = None;
            }
        }
        let code = status.ok().and_then(|value| value.code()).unwrap_or(1);
        let _ = app.emit("dataset-progress", serde_json::json!({"event": "exit", "code": code}));
    });
    Ok(())
}

#[tauri::command]
fn cancel_dataset_job() -> Result<(), String> {
    let pid = {
        let mut slot = DATASET_JOB_PID.lock().map_err(|err| err.to_string())?;
        slot.take()
    };
    if let Some(pid) = pid {
        let _ = platform::terminate_process(pid);
    }
    Ok(())
}

#[tauri::command]
fn pause_dataset_job() -> Result<(), String> {
    let slot = DATASET_JOB_PID.lock().map_err(|err| err.to_string())?;
    if let Some(pid) = *slot {
        platform::pause_process(pid)
    } else {
        Err("No download is running.".into())
    }
}

#[tauri::command]
fn resume_dataset_job() -> Result<(), String> {
    let slot = DATASET_JOB_PID.lock().map_err(|err| err.to_string())?;
    if let Some(pid) = *slot {
        platform::resume_process(pid)
    } else {
        Err("No download is running.".into())
    }
}

#[tauri::command]
fn dataset_catalog(app: tauri::AppHandle) -> Result<serde_json::Value, String> {
    let python = resolve_python_binary(&app);
    let output = platform::python_command(&python)
        .args(["-m", "coperceive.cli", "dataset", "catalog"])
        .output()
        .map_err(|err| format!("Could not read the dataset list. Try again. {err}"))?;
    if !output.status.success() {
        return Err(format!(
            "Could not read the dataset list. {}",
            String::from_utf8_lossy(&output.stderr)
        ));
    }
    serde_json::from_slice(&output.stdout)
        .map_err(|err| format!("Could not read the dataset list. {err}"))
}

#[tauri::command]
async fn set_auto_download_updates(enabled: bool) -> Result<(), String> {
    mutate_state_checked_async(move |persistent| {
        persistent.auto_download_updates = enabled;
        Ok(())
    })
    .await
}

/// Check one scene and keep the answer: the full report in the app's data folder and the
/// cache record in `state.json` (valid flag, frame count, time range), both from this run
/// (`scene_check::check`), the record saved through the app's state writer. The Library's
/// background validation and `check_scene` ("Check this scene") come through here, never on
/// the UI thread: the save waits for the write.
fn check_local_scene(
    python: &Path,
    scene_path: &str,
    cancel: &AtomicBool,
    on_event: &mut dyn FnMut(&serde_json::Value),
) -> Result<coperceive_desktop::scene_check::Checked, String> {
    use coperceive_desktop::scene_check;
    scene_check::check(
        python,
        scene_path,
        &scene_check::default_store(),
        &scene_check::save_app_state,
        scene_check::CHECK_LIMITS,
        cancel,
        on_event,
    )
}

/// Validate a scene in the background and remember the answer (through `check_local_scene`).
fn store_scene_validation(python: &Path, scene_path: &str) -> Result<bool, String> {
    check_local_scene(python, scene_path, &AtomicBool::new(false), &mut |_| {})
        .map(|checked| checked.stored.valid)
}

/// Validate stale library scenes in the background. One run at a time.
fn spawn_library_validation(app: tauri::AppHandle, scenes: Vec<(String, bool)>) {
    if scenes.iter().all(|(_, fresh)| *fresh) {
        return;
    }
    if VALIDATION_RUNNING.swap(true, Ordering::SeqCst) {
        return;
    }
    std::thread::spawn(move || {
        let python = resolve_python_binary(&app);
        for (scene_path, fresh) in scenes {
            if fresh {
                continue;
            }
            let _ = store_scene_validation(&python, &scene_path);
        }
        VALIDATION_RUNNING.store(false, Ordering::SeqCst);
    });
}

/// Check one local scene off the UI thread, with progress and Cancel ("Check this scene"
/// in the Library).
///
/// Emits `scene-check-progress` for each progress line of `validate --progress-json`
/// except `written` and `result` (the line's fields plus `requestId`, `kind`
/// "scene-check" and `elapsedMs`), and stops on `cancel_cluster_command` with the same
/// `request_id`: the child is killed and nothing is kept. Request ids of scene checks
/// and of cluster commands share that one registry. Returns the kept check, which
/// `read_scene_check` returns again later.
#[tauri::command]
async fn check_scene(
    app: tauri::AppHandle,
    state: tauri::State<'_, Arc<AppState>>,
    scene_path: String,
    request_id: String,
) -> Result<coperceive_desktop::scene_check::StoredCheck, String> {
    use tauri::Emitter;
    let command = ClusterCommand::register(state.inner(), Some(request_id));
    let started = Instant::now();
    tauri::async_runtime::spawn_blocking(move || {
        let python = resolve_python_binary(&app);
        let event_id = command.event_id();
        check_local_scene(&python, &scene_path, &command.cancel, &mut |event| {
            let _ = app.emit(
                "scene-check-progress",
                cluster_progress_payload(&event_id, "scene-check", started, event),
            );
        })
        .map(|checked| checked.stored)
    })
    .await
    .map_err(|error| format!("The check could not finish: {error}. Check the scene again."))?
}

/// The kept check of a scene, or nothing when the scene changed since or was never
/// checked (`scene_check::read`).
#[tauri::command]
async fn read_scene_check(
    scene_path: String,
) -> Result<Option<coperceive_desktop::scene_check::StoredCheck>, String> {
    use coperceive_desktop::scene_check;
    tauri::async_runtime::spawn_blocking(move || {
        let cache = state::load_state().validation_cache.unwrap_or_default();
        scene_check::read(&scene_check::default_store(), &scene_path, &cache)
    })
    .await
    .map_err(|error| format!("The kept check could not be read: {error}. Try again."))
}

/// "Save report": the user picks a folder, and the kept check's two report files are
/// copied there under the CLI's default names (`scene_check::save_report`, which refuses
/// a folder inside the scene or the app's store and never overwrites). The folder comes
/// from the native dialog only, never from the page. `None` when the user closed the
/// dialog without choosing.
#[tauri::command]
async fn save_scene_check_report(
    app: tauri::AppHandle,
    scene_path: String,
) -> Result<Option<coperceive_desktop::scene_check::SavedReport>, String> {
    // Test-only: e2e answers the folder picker through COPERCEIVE_MOCK_DIALOG_FILE.
    // Inert unless the app was launched with COPERCEIVE_TEST_ENV / MARKER_FILE.
    let folder = match coperceive_desktop::test_seams::take_mock_dialog_path() {
        Some(path) => Some(PathBuf::from(path)),
        None => {
            use tauri_plugin_dialog::DialogExt;
            app.dialog()
                .file()
                .set_title("Choose a folder for the check report")
                .set_can_create_directories(true)
                .blocking_pick_folder()
                .and_then(|picked| picked.into_path().ok())
        }
    };
    let Some(folder) = folder else {
        return Ok(None);
    };
    tauri::async_runtime::spawn_blocking(move || {
        use coperceive_desktop::scene_check;
        let cache = state::load_state().validation_cache.unwrap_or_default();
        scene_check::save_report(&scene_check::default_store(), &scene_path, &cache, &folder)
            .map(Some)
    })
    .await
    .map_err(|error| format!("The report could not be saved: {error}. Save it again."))?
}

#[tauri::command]
async fn health(state: tauri::State<'_, Arc<AppState>>) -> Result<HealthPayload, String> {
    let mut lock = state.sidecar.lock().map_err(|e| e.to_string())?;
    if let Some(session) = lock.as_mut() {
        if session.is_alive() {
            return Ok(HealthPayload {
                healthy: true,
                latency_ms: 1,
                server_version: Some("0.0.0".to_string()),
            });
        }
    }
    Ok(HealthPayload {
        healthy: false,
        latency_ms: 0,
        server_version: None,
    })
}

/// Local ssh binary. `COPERCEIVE_SSH_BIN` is used by tests and the CI
/// packaged-app e2e harness; production uses the system ssh.
fn ssh_bin() -> String {
    std::env::var("COPERCEIVE_SSH_BIN").unwrap_or_else(|_| "ssh".to_string())
}

fn ssh_config_path() -> PathBuf {
    let base = std::env::var_os("HOME")
        .or_else(|| std::env::var_os("USERPROFILE"))
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("."));
    base.join(".ssh").join("config")
}

/// Lists hosts from the user's `~/.ssh/config` so "Add server" can offer them.
/// Only Host aliases are read; no key material or options are returned.
#[tauri::command]
async fn list_ssh_config_hosts() -> Result<Vec<String>, String> {
    let path = ssh_config_path();
    let contents = match fs::read_to_string(&path) {
        Ok(contents) => contents,
        Err(_) => return Ok(Vec::new()),
    };
    Ok(server_profiles::parse_ssh_config_hosts(&contents))
}

/// Reads effective settings for a `~/.ssh/config` alias with `ssh -G`.
#[tauri::command]
async fn read_ssh_host_settings(alias: String) -> Result<SshHostSettings, String> {
    detect::probe_ssh_alias(&alias, &ssh_bin())
}

#[tauri::command]
async fn list_server_profiles() -> Result<Vec<ServerEntry>, String> {
    Ok(server_profiles::load_servers())
}

/// Saves a server profile locally. Rejects secret-like fields and unsafe paths.
#[tauri::command]
async fn save_server_profile(entry: ServerEntry) -> Result<ServerEntry, String> {
    let mut servers = server_profiles::load_servers();
    server_profiles::upsert_server(&mut servers, entry)
}

#[tauri::command]
async fn delete_server_profile(id: String) -> Result<(), String> {
    let mut servers = server_profiles::load_servers();
    server_profiles::remove_server(&mut servers, &id)
}

/// Exports a server profile as a secret-free lab file. The returned text is the
/// JSON to save; placeholders stand in for one person's home, user and scratch.
#[tauri::command]
async fn export_lab_profile(
    entry: ServerEntry,
    pipelines: Vec<coperceive_desktop::hpc::PipelineSpec>,
) -> Result<String, String> {
    server_profiles::export_lab_profile(&entry, &pipelines)
}

/// Fills a lab profile with this person's SSH alias and paths. Nothing is saved
/// until the user saves the returned entry.
#[tauri::command]
async fn prepare_lab_import(
    document: String,
    identity: server_profiles::LabImportIdentity,
) -> Result<ServerEntry, String> {
    server_profiles::prepare_lab_import(&document, &identity)
}

/// Runs the read-only "Test connection" checks off the async runtime, bounded by
/// per-check timeouts. The result can be applied to the draft profile in the UI.
fn validate_ssh_token(label: &str, raw: Option<&str>) -> Result<(), String> {
    let Some(val) = raw.map(str::trim).filter(|s| !s.is_empty()) else {
        return Ok(());
    };
    if val.starts_with('-') {
        return Err(format!("The {label} may not start with '-'."));
    }
    if val.chars().any(|ch| ch.is_whitespace() || ch.is_control()) {
        return Err(format!("The {label} cannot contain spaces or control characters."));
    }
    Ok(())
}

/// "Test connection". The cluster's coperceive is compared with this app's
/// bundle version, and the probe replaces the profile's entry in
/// `AppState::cluster_versions` (Test always refreshes it).
#[tauri::command]
async fn test_server_connection(
    app: tauri::AppHandle,
    entry: ServerEntry,
) -> Result<DetectionReport, String> {
    validate_ssh_token("SSH alias", entry.profile.ssh_alias.as_deref())?;
    validate_ssh_token("host name", entry.profile.host.as_deref())?;
    validate_ssh_token("user name", entry.profile.user.as_deref())?;
    validate_ssh_token(
        "proxy jump",
        entry.ssh.as_ref().and_then(|s| s.proxy_jump.as_deref()),
    )?;
    let options = DetectOptions {
        ssh_bin: ssh_bin(),
        app_version: coperceive_desktop::updater::app_version(&app.package_info().version),
    };
    let state = Arc::clone(app.state::<Arc<AppState>>().inner());
    tauri::async_runtime::spawn_blocking(move || {
        detect::detect_server_with_versions(&entry, &options, Some(&state.cluster_versions))
    })
    .await
    .map_err(|e| format!("The connection test could not finish: {e}"))
}

/// This app's version and the shared state holding `cluster_versions`, for a
/// cluster command's version check (`cluster_datasets::VersionCheck`). The
/// version is the bundle version, as everywhere the app names its own version.
fn cluster_versions(app: &tauri::AppHandle) -> (String, Arc<AppState>) {
    (
        coperceive_desktop::updater::app_version(&app.package_info().version),
        Arc::clone(app.state::<Arc<AppState>>().inner()),
    )
}

/// A cluster command's error with the version hint appended when this
/// profile's kept probe says the cluster's copy is older than the app,
/// unversioned or unreadable (`cluster_version::with_version_hint`). Only the
/// session's kept probe is read: probing here would add up to 90 s
/// (`cluster_datasets::PROBE_LIMITS`) after an error that may be a timeout.
fn with_kept_version_hint(state: &AppState, profile_id: &str, error: String) -> String {
    match state.cluster_versions.cached(profile_id) {
        Some(probe) if probe.answered => {
            coperceive_desktop::cluster_version::with_version_hint(error, &probe.status)
        }
        _ => error,
    }
}

/// The cluster's coperceive compared with this app: verdict, install facts and
/// the exact update command. Probed once per profile for the app session (the
/// Browse and dataset views ask on mount) and again with `refresh`; never
/// blocks anything. Test connection refreshes the same entry.
///
/// A probe without an answer (SSH trouble, or the probe's limit before
/// `capabilities` answered on a busy login node) is an error with a plain
/// sentence (`cluster_datasets::PROBE_UNANSWERED_MESSAGE`), not a status: its
/// verdict would compare nothing the cluster said and show a false "old copy"
/// banner. It is not kept (`VersionCache::remember`).
#[tauri::command]
async fn cluster_coperceive_status(
    app: tauri::AppHandle,
    profile_id: String,
    refresh: Option<bool>,
) -> Result<coperceive_desktop::cluster_version::ClusterVersionStatus, String> {
    let (app_version, state) = cluster_versions(&app);
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        let probe = state.cluster_versions.probe(
            &runner,
            &entry.profile,
            &profile_id,
            &app_version,
            refresh.unwrap_or(false),
        );
        probe.known_status()
    })
    .await
    .map_err(|error| format!("Could not check the cluster's coperceive: {error}"))?
}

/// The saved server profile a plan/command belongs to.
fn find_server_entry(profile_id: &str) -> Result<ServerEntry, String> {
    server_profiles::load_servers()
        .into_iter()
        .find(|entry| entry.id == profile_id)
        .ok_or_else(|| "This server is no longer saved. Add it again, then retry.".to_string())
}

/// SSH runner for a saved profile, using the user's own ssh config and agent.
fn plan_runner(entry: &ServerEntry) -> Result<SshRunner, String> {
    Ok(SshRunner::new(ssh_bin(), entry.ssh_target()?))
}

/// Read-only dataset detection for a raw path on the cluster.
///
/// With a `request_id`, `cancel_cluster_command` stops it (the Browse view
/// does when the user moves to another row): its local ssh is killed and the
/// error is "Stopped.". Without one it runs to its end or its 45 s limit.
#[tauri::command]
async fn dataset_detect(
    app: tauri::AppHandle,
    state: tauri::State<'_, Arc<AppState>>,
    profile_id: String,
    path: String,
    request_id: Option<String>,
) -> Result<serde_json::Value, String> {
    let command = ClusterCommand::register(state.inner(), request_id);
    let (app_version, _) = cluster_versions(&app);
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        let versions = coperceive_desktop::cluster_datasets::VersionCheck {
            app_version: &app_version,
            profile_id: &profile_id,
            cache: &command.state.cluster_versions,
        };
        coperceive_desktop::cluster_datasets::detect_with_cancel(
            &runner,
            &entry.profile,
            &versions,
            &path,
            &command.cancel,
        )
    })
    .await
    .map_err(|error| format!("Dataset detection could not finish: {error}"))?
}

/// One running cluster command's cancel flag, listed in
/// `AppState::cluster_commands` under the web's request id while it runs and
/// removed when it ends (also when it panics). A cancel for the id that came
/// before the command registered is kept there, and the flag starts set
/// (`cluster_datasets::CancelRegistry`). Without a request id the flag is not
/// listed, so nothing can cancel the command.
struct ClusterCommand {
    state: Arc<AppState>,
    request_id: Option<String>,
    cancel: Arc<AtomicBool>,
}

impl ClusterCommand {
    fn register(state: &Arc<AppState>, request_id: Option<String>) -> Self {
        let request_id = request_id.filter(|id| !id.trim().is_empty());
        let cancel = match &request_id {
            Some(id) => state.cluster_commands.register(id),
            None => Arc::new(AtomicBool::new(false)),
        };
        Self {
            state: Arc::clone(state),
            request_id,
            cancel,
        }
    }

    /// The request id the progress events carry ("" without one).
    fn event_id(&self) -> String {
        self.request_id.clone().unwrap_or_default()
    }

    /// The command's "no progress" flag and whether it was set up front.
    ///
    /// Set when the session's kept probe answered without one of `needs`, or,
    /// without a kept answer, when this profile's cluster coperceive refused
    /// `--progress-json` earlier this session
    /// (`cluster_datasets::VersionCache::starts_plain`; only the kept probe is
    /// read, nothing is probed here). A kept answer that lists `needs` wins
    /// over the earlier refusal: the copy was updated and Test connection (or
    /// a refresh) kept the new answer. A slow old build, such as a v0.1.2 that
    /// takes 45-90 s to start on a loaded login node, would otherwise use up
    /// the first-line limit before argparse refuses the new flags, and the
    /// plain command would never run.
    fn no_progress(&self, profile_id: &str, needs: &[&str]) -> (AtomicBool, bool) {
        let refused_before = self
            .state
            .no_progress_profiles
            .lock()
            .map(|profiles| profiles.contains(profile_id))
            .unwrap_or(false);
        let known = self
            .state
            .cluster_versions
            .starts_plain(profile_id, needs, refused_before);
        (AtomicBool::new(known), known)
    }

    /// Remember for the session when the command itself found an old build.
    /// A flag set up front is not written back: the kept probe may be
    /// refreshed after an update (Test connection), and scan and index need
    /// different capabilities. A kept answer that lists `needs` is dropped
    /// then: it did not describe the build that refused (the command line
    /// changed since it answered), and it would otherwise win over the refusal
    /// and send the refused flags first every time.
    fn remember_no_progress(
        &self,
        profile_id: &str,
        needs: &[&str],
        no_progress: &AtomicBool,
        preset: bool,
    ) {
        if !preset && no_progress.load(Ordering::SeqCst) {
            if let Ok(mut profiles) = self.state.no_progress_profiles.lock() {
                profiles.insert(profile_id.to_string());
            }
            self.state.cluster_versions.forget_contradicted(profile_id, needs);
        }
    }
}

impl Drop for ClusterCommand {
    fn drop(&mut self) {
        let Some(id) = &self.request_id else {
            return;
        };
        // A later command may have reused the id; only our own flag goes.
        self.state.cluster_commands.release(id, &self.cancel);
    }
}

/// The `cluster-command-progress` event for one progress line: the line's own
/// fields (`event` and the event's numbers) plus `requestId`, `kind` ("scan" or
/// "index") and `elapsedMs` since the command started. The final `result` line
/// is not sent: its document is the command's return value. `check_scene` sends
/// the same payload, with kind "scene-check", as its `scene-check-progress` event.
fn cluster_progress_payload(
    request_id: &str,
    kind: &str,
    started: Instant,
    event: &serde_json::Value,
) -> serde_json::Value {
    let mut payload = match event {
        serde_json::Value::Object(fields) => fields.clone(),
        _ => serde_json::Map::new(),
    };
    payload.insert("requestId".to_string(), serde_json::Value::from(request_id));
    payload.insert("kind".to_string(), serde_json::Value::from(kind));
    payload.insert(
        "elapsedMs".to_string(),
        serde_json::Value::from(started.elapsed().as_millis() as u64),
    );
    serde_json::Value::Object(payload)
}

/// Stops a running `remote_scan`, `dataset_index`, `dataset_detect`,
/// `model_code_clone`, `model_code_build` or `check_scene` started with this
/// request id: its local ssh (for a scene check, the bundled Python) is killed
/// within 25 ms and the command returns its "Stopped …" message (`check_scene`: "The check was
/// stopped. Nothing was saved."). An id whose command has not registered yet
/// (the async command had not started running) is kept, so that command starts
/// cancelled; the last `cluster_datasets::EARLY_CANCELS_KEPT` such ids are
/// kept. An unknown or finished id is otherwise harmless, and so is a second
/// call.
#[tauri::command]
fn cancel_cluster_command(
    state: tauri::State<'_, Arc<AppState>>,
    request_id: String,
) -> Result<(), String> {
    state.cluster_commands.cancel(&request_id);
    Ok(())
}

/// "Update on the cluster…", step 1: the read-only check of the profile's git
/// checkout and the exact update command, for the confirmation dialog
/// (`cluster_update::check_update`). Nothing is changed on the cluster.
/// Refused while an update of this server runs. `cancel_cluster_command` with
/// the same `request_id` stops it.
#[tauri::command]
async fn cluster_update_check(
    app: tauri::AppHandle,
    state: tauri::State<'_, Arc<AppState>>,
    profile_id: String,
    request_id: Option<String>,
) -> Result<coperceive_desktop::cluster_update::UpdateCheck, String> {
    let command = ClusterCommand::register(state.inner(), request_id);
    let (app_version, _) = cluster_versions(&app);
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        command
            .state
            .cluster_updates
            .refuse_while_running(&profile_id, &entry.profile)?;
        let runner = plan_runner(&entry)?;
        let status = command
            .state
            .cluster_versions
            .probe(&runner, &entry.profile, &profile_id, &app_version, false)
            .known_status()?;
        coperceive_desktop::cluster_update::check_update(
            &runner,
            &entry.profile,
            &status,
            &command.cancel,
        )
    })
    .await
    .map_err(|error| format!("The update check could not finish: {error}"))?
}

/// "Update on the cluster…", step 2, called only by the dialog's Update
/// button: runs `command` (the text the dialog showed) after the check passes
/// again, refusing when it is not exactly the profile's update command
/// (`cluster_update::run_update`). Each output line is a
/// `cluster-command-progress` event (kind "update", event "output", `line`);
/// `cancel_cluster_command` with the same `request_id` stops it. Afterwards the
/// version is probed again and the profile's kept answer refreshed.
#[tauri::command]
async fn cluster_update_run(
    app: tauri::AppHandle,
    state: tauri::State<'_, Arc<AppState>>,
    profile_id: String,
    command: String,
    request_id: Option<String>,
) -> Result<coperceive_desktop::cluster_update::UpdateDone, String> {
    use tauri::Emitter;
    let registered = ClusterCommand::register(state.inner(), request_id);
    let started = Instant::now();
    let (app_version, _) = cluster_versions(&app);
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        let event_id = registered.event_id();
        coperceive_desktop::cluster_update::run_update(
            &runner,
            &entry.profile,
            &profile_id,
            &app_version,
            &registered.state.cluster_versions,
            &registered.state.cluster_updates,
            &command,
            &registered.cancel,
            &mut |line| {
                let event = serde_json::json!({ "event": "output", "line": line });
                let _ = app.emit(
                    "cluster-command-progress",
                    cluster_progress_payload(&event_id, "update", started, &event),
                );
            },
        )
    })
    .await
    .map_err(|error| format!("The update could not finish: {error}"))?
}

/// Read-only scene index for a detected raw dataset, with progress.
///
/// Emits `cluster-command-progress` (kind "index") for each progress line of
/// `dataset index --progress-json`, and stops on `cancel_cluster_command` with
/// the same `request_id`. Limits: `cluster_datasets::INDEX_STREAM_LIMITS`.
#[tauri::command]
async fn dataset_index(
    app: tauri::AppHandle,
    state: tauri::State<'_, Arc<AppState>>,
    profile_id: String,
    adapter: String,
    raw_root: String,
    split: Option<String>,
    request_id: Option<String>,
) -> Result<serde_json::Value, String> {
    use tauri::Emitter;
    let command = ClusterCommand::register(state.inner(), request_id);
    let started = Instant::now();
    let (app_version, _) = cluster_versions(&app);
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        let event_id = command.event_id();
        let (no_progress, preset) = command.no_progress(
            &profile_id,
            coperceive_desktop::cluster_datasets::INDEX_PROGRESS_CAPABILITIES,
        );
        let control = coperceive_desktop::slurm_adapter::ProgressControl {
            limits: coperceive_desktop::cluster_datasets::INDEX_STREAM_LIMITS,
            cancel: &*command.cancel,
            no_progress: &no_progress,
        };
        let versions = coperceive_desktop::cluster_datasets::VersionCheck {
            app_version: &app_version,
            profile_id: &profile_id,
            cache: &command.state.cluster_versions,
        };
        let result = coperceive_desktop::cluster_datasets::index_with_progress(
            &runner,
            &entry.profile,
            &versions,
            &adapter,
            &raw_root,
            split.as_deref(),
            &control,
            &mut |event| {
                let _ = app.emit(
                    "cluster-command-progress",
                    cluster_progress_payload(&event_id, "index", started, event),
                );
            },
        );
        command.remember_no_progress(
            &profile_id,
            coperceive_desktop::cluster_datasets::INDEX_PROGRESS_CAPABILITIES,
            &no_progress,
            preset,
        );
        result
    })
    .await
    .map_err(|error| format!("Dataset indexing could not finish: {error}"))?
}

/// Installed model plugins on the cluster, offered as built-in pipelines. A
/// cluster without plugins returns an empty list, and a list that could not be
/// read is an error; the UI also accepts a custom `coperceive-pipeline.json`
/// script path.
#[tauri::command]
async fn list_pipeline_options(profile_id: String) -> Result<Vec<PipelineEntry>, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        run_plan::list_builtin_pipelines(&runner, &entry)
    })
    .await
    .map_err(|error| format!("Could not list pipelines: {error}"))?
}

/// The cluster's built-in evaluation presets (`coperceive eval presets list --json`,
/// read-only over SSH) for New evaluation's chooser. A coperceive too old to list them
/// answers with no presets and the reason.
#[tauri::command]
async fn list_eval_presets(profile_id: String) -> Result<run_plan::EvalPresetChoices, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        run_plan::read_eval_presets(&runner, &entry.profile)
    })
    .await
    .map_err(|error| format!("Could not list the evaluation presets: {error}"))?
}

/// The run plan request for an experiment, given as an experiment block with its recorded
/// fault spec text or as a capsule (the experiment builder, v0.2): the cluster's built-in
/// plugin the experiment names and, when it names a preset, the cluster's evaluation
/// presets, both read-only over SSH; nothing is planned, saved or submitted. Config
/// overrides need the check `overrides_check_run` kept; for a run of registered code the
/// clone and its recorded interpreter are read again, so a check from before they changed
/// does not count.
#[tauri::command]
async fn experiment_plan_request(
    app_state: tauri::State<'_, Arc<AppState>>,
    profile_id: String,
    mut input: experiment_plan::ExperimentInput,
) -> Result<experiment_plan::ExperimentPlan, String> {
    let app_state = app_state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let (experiment, _) = input.resolved()?;
        let entry = find_server_entry(&profile_id)?;
        input.overrides_check = app_state.overrides_checks.of(&profile_id, &entry.profile);
        let runner = plan_runner(&entry)?;
        if input.overrides_check.is_some() {
            overrides_check::read_code(&runner, &entry.profile, &mut input)?;
        }
        let plugin = experiment["model"]["plugin"]
            .as_str()
            .unwrap_or("")
            .to_string();
        let pipeline = run_plan::list_builtin_pipelines(&runner, &entry)?
            .into_iter()
            .find(|item| item.source == "builtin" && item.name == plugin)
            .ok_or_else(|| {
                format!(
                    "The cluster lists no installed model plugin {plugin:?}, which the \
                     experiment runs. Install it on the cluster, or choose another experiment."
                )
            })?;
        let presets = if experiment["eval"]["preset"].is_object() {
            run_plan::read_eval_presets(&runner, &entry.profile)?.presets
        } else {
            Vec::new()
        };
        experiment_plan::experiment_plan_request(&profile_id, &pipeline, &presets, &input)
    })
    .await
    .map_err(|error| format!("Could not map the experiment to a run plan: {error}"))?
}

/// The command that checks an experiment's config overrides against its checkpoint's own
/// config, as the confirmation dialog shows it. It does not run the command; for a run of
/// registered code it reads the clone's state on the login node, because the command names
/// the interpreter recorded there.
#[tauri::command]
async fn overrides_check_command(
    profile_id: String,
    mut input: experiment_plan::ExperimentInput,
    manifest: String,
) -> Result<String, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        read_listed_code(&profile_id, &entry, &mut input)?;
        overrides_check::check_command(&entry.profile, &input, &manifest)
    })
    .await
    .map_err(|error| format!("Could not write the check of the config overrides: {error}"))?
}

/// The registered code of a check, read on the server and held to the server's list, as a
/// plan's is. Asks the server nothing for a run of the plugin's own code.
fn read_listed_code(
    profile_id: &str,
    entry: &ServerEntry,
    input: &mut experiment_plan::ExperimentInput,
) -> Result<(), String> {
    overrides_check::read_code(&plan_runner(entry)?, &entry.profile, input)?;
    let code = input.code_run.as_ref().map(|run| &run.code);
    still_registered(&registered_code(profile_id), code)
}

/// Runs the confirmed check on the login node (read only) and keeps it when it passed, for
/// `experiment_plan_request`.
#[tauri::command]
async fn overrides_check_run(
    app_state: tauri::State<'_, Arc<AppState>>,
    profile_id: String,
    mut input: experiment_plan::ExperimentInput,
    manifest: String,
    command: String,
) -> Result<overrides_check::Passed, String> {
    let app_state = app_state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        read_listed_code(&profile_id, &entry, &mut input)?;
        let runner = plan_runner(&entry)?;
        let passed =
            overrides_check::run_check(&runner, &entry.profile, &input, &manifest, &command)?;
        app_state.overrides_checks.keep(&profile_id, passed.clone());
        Ok(passed)
    })
    .await
    .map_err(|error| format!("Could not check the config overrides: {error}. Try again."))?
}

/// Reads a custom pipeline registration (`coperceive-pipeline.json` next to the
/// script) read-only over SSH.
#[tauri::command]
async fn read_custom_pipeline(
    profile_id: String,
    script_path: String,
) -> Result<PipelineEntry, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        run_plan::load_pipeline_registration(&runner, &entry.profile, &script_path)
    })
    .await
    .map_err(|error| format!("Could not read the pipeline registration: {error}"))?
}

/// The model code in the server's list now, which a plan made from it is held to.
fn registered_code(profile_id: &str) -> Vec<coperceive_desktop::model_code_run::SavedCode> {
    coperceive_desktop::model_code_run::saved(&state::load_state(), profile_id)
}

/// Builds and checks a run plan. Nothing is submitted: the plan only renders the
/// argv, environment, checks and the contract-check script for the user to see.
#[tauri::command]
async fn build_run_plan(
    profile_id: String,
    request: RunPlanRequest,
) -> Result<RunPlan, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        let plan = run_plan::build_run_plan(&runner, &entry, &request)?;
        still_registered(&registered_code(&profile_id), plan.code.as_ref())?;
        Ok(plan)
    })
    .await
    .map_err(|error| format!("Could not build the run plan: {error}"))?
}

/// Saves a checked plan under the profile's `results_root/plans/<id>.json`.
/// Nothing is submitted.
#[tauri::command]
async fn save_run_plan(
    profile_id: String,
    plan: RunPlan,
    request: RunPlanRequest,
) -> Result<RunPlan, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        still_registered(&registered_code(&profile_id), plan.code.as_ref())?;
        run_plan::save_run_plan(&runner, &entry, &plan, &request)
    })
    .await
    .map_err(|error| format!("Could not save the run plan: {error}"))?
}

/// Renders the complete job script for a saved plan without submitting anything.
/// The UI shows this text and sends its `preview_hash` back on confirm.
#[tauri::command]
async fn preview_submission(
    profile_id: String,
    plan_id: String,
    options: SubmitOptions,
) -> Result<SubmissionPreview, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        let plan = job_submit::load_saved_plan(&runner, &entry.profile, &plan_id)?;
        still_registered(&registered_code(&profile_id), plan.code.as_ref())?;
        job_submit::render_run_script(&entry.profile, &plan, &options)
    })
    .await
    .map_err(|error| format!("Could not render the submission script: {error}"))?
}

/// Submits a saved plan after the user explicitly confirmed the previewed
/// script. Unconfirmed calls and preview-hash mismatches submit nothing.
#[tauri::command]
async fn submit_run_plan(
    profile_id: String,
    plan_id: String,
    options: SubmitOptions,
    preview_hash: String,
    confirmed: bool,
) -> Result<JobSubmitOutcome, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        job_submit::submit_listed_plan(
            &runner,
            &entry.profile,
            &registered_code(&profile_id),
            &plan_id,
            &options,
            &preview_hash,
            confirmed,
        )
    })
    .await
    .map_err(|error| format!("Could not submit the run plan: {error}"))?
}

/// The user's queued and running jobs with exactly this name, read only (`squeue`). The
/// confirmation of a submission asks it each time it opens: a job of the same run is named there.
#[tauri::command]
async fn jobs_of_same_run(profile_id: String, job_name: String) -> Result<Vec<LiveJob>, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        job_watch::live_jobs_named(&runner, &job_name)
    })
    .await
    .map_err(|error| format!("Could not look for a job of the same run: {error}"))?
}

/// Live state, elapsed and remaining wall time for a run submitted by this app.
#[tauri::command]
async fn job_watch_status(
    profile_id: String,
    plan_id: String,
    job_id: String,
) -> Result<JobWatchStatus, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        job_watch::watch_status(&runner, &entry.profile, &plan_id, &job_id)
    })
    .await
    .map_err(|error| format!("Could not read the job state: {error}"))?
}

/// State of a dataset prepare job this app submitted (Queued -> Preparing ->
/// Ready in the dataset view); it must still carry the name the preview gave it.
#[tauri::command]
async fn dataset_prepare_job_status(
    profile_id: String,
    plan_id: String,
    job_id: String,
    job_name: String,
) -> Result<JobWatchStatus, String> {
    if !job_name.starts_with("coperceive-dataset-") {
        return Err("Not a dataset preparation job.".to_string());
    }
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        job_watch::watch_named(&runner, &entry.profile, &plan_id, &job_id, &job_name)
    })
    .await
    .map_err(|error| format!("Could not read the job state: {error}"))?
}

/// A bounded tail (10..=200 lines) of the run's stdout or stderr log.
#[tauri::command]
async fn job_watch_logs(
    profile_id: String,
    plan_id: String,
    job_id: String,
    stream: String,
    lines: u32,
) -> Result<JobLogTail, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        job_watch::tail_log(&runner, &entry.profile, &plan_id, &job_id, &stream, lines)
    })
    .await
    .map_err(|error| format!("Could not read the job log: {error}"))?
}

/// The command that cancels a job, as the confirmation dialog shows it. Contacts nothing.
#[tauri::command]
fn cancel_run_job_command(job_id: String) -> Result<String, String> {
    job_watch::cancel_command(&job_id)
}

/// Cancels a running/pending job this app submitted; `command` is the confirmed text of
/// `cancel_run_job_command`.
#[tauri::command]
async fn cancel_run_job(
    profile_id: String,
    plan_id: String,
    job_id: String,
    command: String,
) -> Result<JobCancelResult, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        job_watch::cancel_job(&runner, &entry.profile, &plan_id, &job_id, &command)
    })
    .await
    .map_err(|error| format!("Could not cancel the job: {error}"))?
}

/// One bounded read of the streamed predictions file for a saved run plan.
#[tauri::command]
async fn prediction_stream(
    profile_id: String,
    plan_id: String,
    offset: u64,
    max_bytes: Option<u64>,
) -> Result<PredictionTail, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        let plan = job_submit::load_saved_plan(&runner, &entry.profile, &plan_id)?;
        job_report::tail_predictions(
            &runner,
            &entry.profile,
            &plan.output_dir,
            offset,
            max_bytes.unwrap_or(65536),
        )
    })
    .await
    .map_err(|error| format!("Could not read the prediction stream: {error}"))?
}

/// The pipeline's own final metrics report, once it exists.
#[tauri::command]
async fn run_metrics(
    profile_id: String,
    plan_id: String,
) -> Result<Option<MetricsReport>, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        let plan = job_submit::load_saved_plan(&runner, &entry.profile, &plan_id)?;
        job_report::read_metrics(&runner, &entry.profile, &plan.output_dir)
    })
    .await
    .map_err(|error| format!("Could not read the metrics report: {error}"))?
}

/// A scored built-in run's `evaluation.json` (None when it was not scored, or not yet).
#[tauri::command]
async fn run_evaluation(
    profile_id: String,
    plan_id: String,
) -> Result<Option<job_report::EvaluationRecord>, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        let plan = job_submit::load_saved_plan(&runner, &entry.profile, &plan_id)?;
        job_report::read_evaluation(&runner, &entry.profile, &plan.output_dir, &plan.id)
    })
    .await
    .map_err(|error| format!("Could not read the scoring record: {error}"))?
}

/// The command "Open predictions" runs on the server for this run, as the confirmation
/// dialog shows it: the import of a custom pipeline's predictions. None for a built-in
/// model's run, which is only read. Reads the saved plan and the run's output, nothing else.
#[tauri::command]
async fn open_predictions_command(
    state: tauri::State<'_, Arc<AppState>>,
    profile_id: String,
    plan_id: String,
) -> Result<Option<String>, String> {
    use coperceive_desktop::run_predictions::find_run;
    let entry = find_server_entry(&profile_id)?;
    let open_dataset = open_run_dataset(&state, &profile_id);
    tauri::async_runtime::spawn_blocking(move || {
        let runner = plan_runner(&entry)?;
        let run = find_run(&runner, &entry.profile, &plan_id, open_dataset)?;
        let Some(output_dir) = &run.import_from else {
            return Ok(None);
        };
        job_report::import_command(
            &runner,
            &entry.profile,
            &plan_id,
            output_dir,
            &run.dataset.scenes,
            &run.store,
        )
        .map(|import| Some(import.command))
    })
    .await
    .map_err(|error| format!("Could not read the run: {error}"))?
}

/// Job watch's and Run history's "Open predictions": opens the run's predictions in
/// the app's stream viewer, the server `dataset_open` uses (same reuse, same token,
/// no remote viewer session). A built-in model's run is already a prediction store
/// (`<output_dir>/<plan>`) on the scenes its run line read. A custom pipeline's
/// `predictions.jsonl` is first imported on the cluster against the open dataset into
/// `<output_dir>/viewer-predictions`; `command` is that import's confirmed text
/// (`open_predictions_command`), without which a custom run is refused. The run's viewer
/// files are then copied into the server's local predictions root and the viewer opens on
/// the run's first scene.
#[tauri::command]
async fn open_predictions(
    app: tauri::AppHandle,
    state: tauri::State<'_, Arc<AppState>>,
    profile_id: String,
    plan_id: String,
    command: Option<String>,
) -> Result<ImportedPredictions, String> {
    use coperceive_desktop::run_predictions::find_run;
    let entry = find_server_entry(&profile_id)?;
    // The dataset the live stream server reads, for a custom pipeline's run.
    let open_dataset = open_run_dataset(&state, &profile_id);
    // Read the saved plan; for a custom pipeline, import against the open dataset.
    let (cache, raw_root, store) = {
        let entry = entry.clone();
        let plan_id = plan_id.clone();
        tauri::async_runtime::spawn_blocking(move || -> Result<(String, String, String), String> {
            let runner = plan_runner(&entry)?;
            let run = find_run(&runner, &entry.profile, &plan_id, open_dataset)?;
            if let Some(output_dir) = &run.import_from {
                job_report::import_predictions_into(
                    &runner,
                    &entry.profile,
                    &plan_id,
                    output_dir,
                    &run.dataset.scenes,
                    &run.store,
                    command.as_deref(),
                )?;
            }
            Ok((run.dataset.scenes, run.dataset.raw_root, run.store))
        })
        .await
        .map_err(|error| format!("Could not read the run: {error}"))??
    };
    show_cluster_run(
        &app,
        state.inner(),
        &profile_id,
        &entry,
        &cache,
        &raw_root,
        &store,
        &plan_id,
    )
    .await
    .map(|(imported, _)| imported)
}

/// Copies `<store>/<run_id>` from the cluster into the stream server's predictions root of
/// the dataset (`cache`, `raw_root`), then shows that run in the viewer. The copy comes
/// before any running viewer is touched, so a run without predictions changes nothing.
/// Also says whether the copied run is scored (a scene with `metrics.json`).
#[allow(clippy::too_many_arguments)]
async fn show_cluster_run(
    app: &tauri::AppHandle,
    state: &Arc<AppState>,
    profile_id: &str,
    entry: &ServerEntry,
    cache: &str,
    raw_root: &str,
    store: &str,
    run_id: &str,
) -> Result<(ImportedPredictions, bool), String> {
    use coperceive_desktop::run_predictions;
    let local_root = stream_predictions_dir(&stream_session_key(profile_id, cache, raw_root));
    let copied = {
        let runner = run_predictions::SshBulkRunner {
            ssh_bin: ssh_bin(),
            target: entry.ssh_target()?,
        };
        let store = store.to_string();
        let run_id = run_id.to_string();
        let local_root = local_root.clone();
        tauri::async_runtime::spawn_blocking(move || {
            let copied = run_predictions::copy_run_scored(&runner, &store, &run_id, &local_root)?;
            // Without the note the run opens as well; only its feature maps cannot be fetched.
            if let Err(why) = coperceive_desktop::feature_fetch::remember_store(&local_root, &run_id, &store) {
                eprintln!("[viewer] {why}");
            }
            Ok::<_, String>(copied)
        })
        .await
        .map_err(|error| format!("Could not copy the predictions: {error}"))??
    };
    state.feature_fetch.reopened(run_id);
    let scored = !copied.scored.is_empty();
    let scenes = copied.scenes;
    let scene = scenes.first().cloned().ok_or_else(|| {
        format!(
            "Run {run_id} at {}/{run_id} has no scene with predictions (no boxes.parquet).",
            store.trim_end_matches('/')
        )
    })?;
    let mut session = ensure_stream_session(app, state, profile_id, entry, cache, raw_root)?;
    let ctrl_port = state
        .ctrl_port
        .lock()
        .ok()
        .and_then(|port| *port)
        .unwrap_or(0);
    let query = format!(
        "predictions={}&scene={}",
        urlencoding_component(run_id),
        urlencoding_component(&scene)
    );
    if session.started.is_some() || !show_predictions_in_viewer(app, state, &session.origin, &query)
    {
        finish_stream_session(app, state, &mut session, cache, ctrl_port, Some(&query))?;
    }
    let imported = ImportedPredictions {
        run_id: run_id.to_string(),
        scenes,
        predictions_root: session.predictions.to_string_lossy().into_owned(),
        url: format!("{}/#/viewer?{query}", session.origin),
    };
    Ok((imported, scored))
}

/// The command line of a sweep's job array, as the confirmation dialog shows it: without
/// `--submit` it writes the array's files, with it it submits the array. Runs nothing.
#[tauri::command]
async fn sweep_array_command(
    profile_id: String,
    request: sweep_array::SweepArrayRequest,
    submit: bool,
) -> Result<String, String> {
    let entry = find_server_entry(&profile_id)?;
    sweep_array::sweep_command(&entry.profile, &request, submit)
}

/// Runs the confirmed command that writes the sweep's job array on the login node and
/// returns what the cluster's coperceive wrote. Nothing is submitted.
#[tauri::command]
async fn sweep_array_write(
    profile_id: String,
    request: sweep_array::SweepArrayRequest,
    command: String,
) -> Result<sweep_array::SweepArrayPlan, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        sweep_array::write_array(&runner, &entry.profile, &request, &command)
    })
    .await
    .map_err(|error| format!("Could not write the job array: {error}. Try again."))?
}

/// Runs the confirmed command that submits the sweep's job array once.
#[tauri::command]
async fn sweep_array_submit(
    profile_id: String,
    request: sweep_array::SweepArrayRequest,
    command: String,
) -> Result<sweep_array::SweepArrayPlan, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        sweep_array::submit_array(&runner, &entry.profile, &request, &command)
    })
    .await
    .map_err(|error| format!("Could not submit the job array: {error}. Try again."))?
}

/// The state of each task of a sweep's job array, read only (`sacct`, then `squeue`), as
/// `coperceive robustness status` reads it.
#[tauri::command]
async fn sweep_array_status(
    profile_id: String,
    job_id: String,
    job_name: String,
    tasks: u32,
) -> Result<coperceive_desktop::job_watch::ArrayTasksWatch, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        coperceive_desktop::job_watch::watch_array_tasks(
            &runner,
            &entry.profile,
            &job_id,
            &job_name,
            tasks as usize,
        )
    })
    .await
    .map_err(|error| format!("Could not read the job array's state: {error}. Try again."))?
}

/// A sweep cell opened in the viewer, and whether its run is scored. An array task runs the
/// model only, so a cell has failure groups once the sweep's scoring run has scored it; a task
/// of a sweep over models also scores its run.
#[derive(Debug, Serialize)]
struct OpenedSweepCell {
    run: ImportedPredictions,
    scored: bool,
}

/// Opens one finished cell of a sweep in the viewer: the run `<sweep's --out>/<cell run id>`
/// on the sweep's scenes, copied into the app's own predictions folder as Open predictions
/// copies a run. A name that is not a cell of this sweep is refused before anything runs.
#[tauri::command]
async fn open_sweep_cell(
    app: tauri::AppHandle,
    state: tauri::State<'_, Arc<AppState>>,
    profile_id: String,
    request: sweep_array::SweepArrayRequest,
    run_id: String,
) -> Result<OpenedSweepCell, String> {
    let entry = find_server_entry(&profile_id)?;
    let paths = sweep_array::cell_paths(&entry.profile, &request, &run_id)?;
    let (run, scored) = show_cluster_run(
        &app,
        state.inner(),
        &profile_id,
        &entry,
        &paths.scenes,
        &paths.raw_root,
        &paths.store,
        &run_id,
    )
    .await?;
    Ok(OpenedSweepCell { run, scored })
}

/// Runs `action` with a server's profile and connection, off the window's thread; `what`
/// names it in the error of an action that stopped.
async fn on_server<T: Send + 'static>(
    profile_id: String,
    what: &'static str,
    action: impl FnOnce(
            &dyn coperceive_desktop::slurm_adapter::RemoteRunner,
            &coperceive_desktop::hpc::ServerProfile,
        ) -> Result<T, String>
        + Send
        + 'static,
) -> Result<T, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        action(&runner, &entry.profile)
    })
    .await
    .map_err(|error| format!("Could not {what}: {error}. Try again."))?
}

/// The command line of a training, as the confirmation dialog shows it: without
/// `script_sha256` it writes the job script, with it it submits that script. Runs nothing.
#[tauri::command]
async fn training_command(
    profile_id: String,
    request: training::TrainingRequest,
    script_sha256: Option<String>,
) -> Result<String, String> {
    let entry = find_server_entry(&profile_id)?;
    training::training_command(&entry.profile, &request, script_sha256.as_deref())
}

/// Runs the confirmed command that writes a training's job script. Nothing is submitted.
#[tauri::command]
async fn training_write(
    profile_id: String,
    request: training::TrainingRequest,
    command: String,
) -> Result<training::TrainingPlan, String> {
    on_server(
        profile_id,
        "write the job script",
        move |runner, profile| training::write_training(runner, profile, &request, &command),
    )
    .await
}

/// Runs the confirmed command that submits a training once and returns its job id.
#[tauri::command]
async fn training_submit(
    profile_id: String,
    request: training::TrainingRequest,
    script_sha256: String,
    command: String,
) -> Result<String, String> {
    on_server(profile_id, "submit the training", move |runner, profile| {
        training::submit_training(runner, profile, &request, &script_sha256, &command)
    })
    .await
}

/// The request that continues a training from one of its checkpoints. Runs nothing.
#[tauri::command]
async fn training_resume_request(
    profile_id: String,
    request: training::TrainingRequest,
    checkpoint: training::TrainingCheckpoint,
    epochs: u64,
    run_id: String,
) -> Result<training::TrainingRequest, String> {
    let entry = find_server_entry(&profile_id)?;
    training::resume_request(&entry.profile, &request, &checkpoint, epochs, &run_id)
}

/// A training's checkpoints, read only; null while it has not made its run folder.
#[tauri::command]
async fn training_checkpoints(
    profile_id: String,
    request: training::TrainingRequest,
    out: String,
) -> Result<Option<training::CheckpointListing>, String> {
    on_server(
        profile_id,
        "read the checkpoints",
        move |runner, profile| training::list_checkpoints(runner, profile, &request, &out),
    )
    .await
}

/// A training's curve, read once; null while it has not made its run folder.
#[tauri::command]
async fn training_curve(
    profile_id: String,
    request: training::TrainingRequest,
    out: String,
) -> Result<Option<training_curves::TrainingCurve>, String> {
    on_server(
        profile_id,
        "read the training's curve",
        move |runner, profile| training_curves::read_curve(runner, profile, &request, &out),
    )
    .await
}

/// The command that packages a checkpoint for an evaluation, as the dialog shows it.
#[tauri::command]
async fn training_package_command(
    profile_id: String,
    request: training::TrainingRequest,
    out: String,
    checkpoint: training::TrainingCheckpoint,
) -> Result<String, String> {
    let entry = find_server_entry(&profile_id)?;
    training_package::package_command(&entry.profile, &request, &out, &checkpoint)
}

/// Runs the confirmed command that packages a checkpoint. No job is submitted.
#[tauri::command]
async fn training_package_checkpoint(
    profile_id: String,
    request: training::TrainingRequest,
    out: String,
    checkpoint: training::TrainingCheckpoint,
    command: String,
) -> Result<training_package::PackagedCheckpoint, String> {
    on_server(profile_id, "package the checkpoint", move |runner, profile| {
        training_package::package_checkpoint(runner, profile, &request, &out, &checkpoint, &command)
    })
    .await
}

/// The state of a training's job, read only (`squeue`, then `sacct`).
#[tauri::command]
async fn training_status(
    profile_id: String,
    run_id: String,
    job_id: String,
    job_name: String,
) -> Result<JobWatchStatus, String> {
    if !job_name.starts_with("train-") || !job_name.ends_with(&format!("-{run_id}")) {
        return Err("This is not the job of a training the app started. Nothing was asked.".into());
    }
    on_server(
        profile_id,
        "read the job's state",
        move |runner, profile| training::job_state(runner, profile, &run_id, &job_id, &job_name),
    )
    .await
}

/// Build a repro card for one finished run. The card is the same JSON
/// `coperceive repro export` writes.
#[tauri::command]
async fn preview_repro_card(
    app: tauri::AppHandle,
    profile_id: String,
    plan_id: String,
    time_limit: Option<String>,
    gpus: Option<String>,
    memory: Option<String>,
) -> Result<serde_json::Value, String> {
    let python = resolve_python_binary(&app);
    tauri::async_runtime::spawn_blocking(move || {
        let profile = if plan_id == coperceive_desktop::repro::TEST_PLAN_ID {
            if let Some(dir) = coperceive_desktop::repro::test_repro_dir() {
                dir.join("profile.json")
            } else {
                return Err(
                    "The sample repro card is not available. Export a finished run instead."
                        .to_string(),
                );
            }
        } else {
            let entry = find_server_entry(&profile_id)?;
            let runner = plan_runner(&entry)?;
            let staging = std::env::temp_dir().join(format!(
                "coperceive-repro-{}-{}",
                std::process::id(),
                &plan_id
            ));
            let _ = std::fs::remove_dir_all(&staging);
            std::fs::create_dir_all(&staging)
                .map_err(|error| format!("Could not prepare the repro card: {error}"))?;
            coperceive_desktop::repro::stage_remote_run(
                &runner,
                &entry.profile,
                &plan_id,
                &staging,
            )?
        };
        coperceive_desktop::repro::card_from_profile(
            &python,
            &plan_id,
            &profile,
            time_limit.as_deref(),
            gpus.as_deref(),
            memory.as_deref(),
        )
    })
    .await
    .map_err(|error| format!("Could not build the repro card: {error}"))?
}

/// What "Show capsule" will do for one finished run: for a built-in model run, the exact
/// command it runs on the cluster once the user confirms it; for a custom pipeline, nothing
/// on the cluster (its version 1 card comes from `preview_repro_card`). Runs nothing.
#[tauri::command]
async fn capsule_command(
    profile_id: String,
    plan_id: String,
    time_limit: Option<String>,
) -> Result<coperceive_desktop::repro::CapsuleCommand, String> {
    tauri::async_runtime::spawn_blocking(move || {
        // The e2e sample run is a custom pipeline on a local fixture, read without SSH.
        if plan_id == coperceive_desktop::repro::TEST_PLAN_ID
            && coperceive_desktop::repro::test_repro_dir().is_some()
        {
            return Ok(coperceive_desktop::repro::CapsuleCommand {
                builtin: false,
                command: None,
            });
        }
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        coperceive_desktop::repro::capsule_command(
            &runner,
            &entry.profile,
            &plan_id,
            time_limit.as_deref(),
        )
    })
    .await
    .map_err(|error| format!("Could not read the run's plan: {error}"))?
}

/// Builds a built-in run's capsule on the cluster with the cluster's own
/// `coperceive repro export --capsule`. `command` is the text the user confirmed; it must
/// be the command built again now, or nothing runs.
#[tauri::command]
async fn preview_capsule(
    profile_id: String,
    plan_id: String,
    time_limit: Option<String>,
    command: String,
) -> Result<coperceive_desktop::repro::CapsulePreview, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        coperceive_desktop::repro::capsule_from_cluster(
            &runner,
            &entry.profile,
            &plan_id,
            time_limit.as_deref(),
            &command,
        )
    })
    .await
    .map_err(|error| format!("Could not build the capsule: {error}"))?
}

/// The file picker for a capsule on this computer, filtered to JSON files.
#[tauri::command]
async fn pick_capsule_file(app: tauri::AppHandle) -> Result<Option<String>, String> {
    if let Some(path) = coperceive_desktop::test_seams::take_mock_dialog_path() {
        return Ok(Some(path));
    }
    use tauri_plugin_dialog::DialogExt;

    let choice = app
        .dialog()
        .file()
        .add_filter("Capsule (repro card version 2)", &["json"])
        .blocking_pick_file();
    Ok(choice
        .and_then(|fp| fp.into_path().ok())
        .map(|p| p.to_string_lossy().into_owned()))
}

/// Reads a capsule file on this computer, checks it with the app's own coperceive
/// (`repro check`), and lists each name of its job with where a rerun in the app takes its
/// path from. Nothing runs on a server.
#[tauri::command]
async fn import_capsule(
    app: tauri::AppHandle,
    path: String,
) -> Result<coperceive_desktop::repro::CapsuleImport, String> {
    let python = resolve_python_binary(&app);
    tauri::async_runtime::spawn_blocking(move || {
        let (text, card) =
            coperceive_desktop::repro::read_checked_capsule(&python, Path::new(&path))?;
        let rerun = experiment_plan::rerun_capsule(&card)?;
        Ok(coperceive_desktop::repro::CapsuleImport { path, text, rerun })
    })
    .await
    .map_err(|error| format!("Could not open the capsule: {error}"))?
}

/// Plans a capsule's job again under a new plan id with the paths the user gave, after
/// checking the file again: read-only checks on the cluster, then the plan is saved and its
/// script rendered. Nothing is submitted: the script is confirmed in the dialog and submitted
/// with `submit_run_plan` and the returned options.
#[tauri::command]
async fn plan_capsule_rerun(
    app: tauri::AppHandle,
    profile_id: String,
    path: String,
    bindings: std::collections::BTreeMap<String, String>,
) -> Result<experiment_plan::CapsuleRerun, String> {
    let python = resolve_python_binary(&app);
    tauri::async_runtime::spawn_blocking(move || {
        let (_, card) = coperceive_desktop::repro::read_checked_capsule(&python, Path::new(&path))?;
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        experiment_plan::plan_capsule_rerun(&runner, &entry, &card, &bindings)
    })
    .await
    .map_err(|error| format!("Could not plan the rerun: {error}"))?
}

/// The app's submitted runs from Slurm accounting, newest first.
#[tauri::command]
async fn list_run_history(
    profile_id: String,
    limit: Option<u32>,
) -> Result<Vec<RunHistoryEntry>, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        job_history::list_run_history(
            &runner,
            &entry.profile,
            limit.unwrap_or(job_history::DEFAULT_HISTORY_LIMIT),
        )
    })
    .await
    .map_err(|error| format!("Could not read the run history: {error}"))?
}

/// Render the CPU-only Slurm script that prepares selected dataset scenes.
#[tauri::command]
#[allow(clippy::too_many_arguments)]
async fn dataset_prepare(
    app: tauri::AppHandle,
    state: tauri::State<'_, Arc<AppState>>,
    profile_id: String,
    adapter: String,
    raw_root: String,
    split: Option<String>,
    scenes: Option<serde_json::Value>,
    workers: Option<u32>,
    images: Option<String>,
) -> Result<serde_json::Value, String> {
    // Without an explicit choice the preview starts from the user's setting for
    // this server (else the app-wide one, else originals).
    let images = images
        .filter(|mode| !mode.trim().is_empty())
        .unwrap_or_else(|| state::load_state().camera_images(Some(&profile_id)).effective);
    // "all": every indexed scene. "remaining": resolved below from the cache's
    // status, at preview time. A list: exactly those scenes.
    let remaining = matches!(&scenes, Some(serde_json::Value::String(text)) if text == "remaining");
    let scenes: Option<Vec<String>> = match scenes {
        None => None,
        Some(serde_json::Value::String(text)) if text == "all" || text == "remaining" => None,
        Some(serde_json::Value::Array(items)) => Some(
            items
                .iter()
                .filter_map(serde_json::Value::as_str)
                .map(str::to_string)
                .collect(),
        ),
        Some(_) => {
            return Err("scenes must be a list of scene ids, \"all\" or \"remaining\".".to_string())
        }
    };
    let (app_version, shared) = cluster_versions(&app);
    let (preview, pending) = tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        let versions = coperceive_desktop::cluster_datasets::VersionCheck {
            app_version: &app_version,
            profile_id: &profile_id,
            cache: &shared.cluster_versions,
        };
        let index = coperceive_desktop::cluster_datasets::index(
            &runner,
            &entry.profile,
            &versions,
            &adapter,
            &raw_root,
            split.as_deref(),
        )?;
        if let Some(split) = split.as_deref() {
            if index.get("split").and_then(serde_json::Value::as_str) != Some(split) {
                return Err("The dataset split does not match the raw root.".to_string());
            }
        }
        let cache_relative = index
            .get("cache")
            .and_then(|cache| cache.get("relative_path"))
            .and_then(serde_json::Value::as_str)
            .ok_or_else(|| "The dataset index did not return a cache path.".to_string())?
            .to_string();
        let estimated = index
            .get("estimated_cache_bytes")
            .and_then(serde_json::Value::as_u64)
            .unwrap_or(0);
        // "Prepare remaining": the scenes not prepared, failed or stale, minus the
        // ones a running job still holds, read from the cache now.
        let scenes = if remaining {
            let ids = coperceive_desktop::cluster_datasets::remaining_scenes(
                &runner,
                &entry.profile,
                &cache_relative,
                &index,
            )
            .map_err(|error| {
                coperceive_desktop::cluster_datasets::explain_failure(
                    &runner,
                    &entry.profile,
                    &versions,
                    format!("Could not read which scenes are already prepared: {error}"),
                )
            })?;
            if ids.is_empty() {
                return Err(
                    "Every scene is prepared or being prepared. Nothing to submit.".to_string()
                );
            }
            Some(ids)
        } else {
            scenes
        };
        // One array task per selected scene; "all" is every scene the index lists.
        let scene_ids: Vec<String> = scenes.clone().unwrap_or_else(|| {
            index
                .get("scenes")
                .and_then(serde_json::Value::as_array)
                .map(|rows| {
                    rows.iter()
                        .filter_map(|row| row.get("scene_id").and_then(serde_json::Value::as_str))
                        .map(str::to_string)
                        .collect()
                })
                .unwrap_or_default()
        });
        let workers = coperceive_desktop::dataset_jobs::resolve_workers(workers, scene_ids.len());
        let request = coperceive_desktop::dataset_jobs::DatasetPrepareRequest {
            adapter: adapter.clone(),
            raw_root: raw_root.clone(),
            split: index
                .get("split")
                .and_then(serde_json::Value::as_str)
                .map(str::to_string),
            scenes: scenes.clone(),
            workers,
            images,
        };
        let preview_bytes =
            coperceive_desktop::dataset_jobs::preview_bytes_estimate(&index, scenes.as_deref());
        let timing =
            coperceive_desktop::dataset_jobs::read_timing_log(&runner, &entry.profile, &cache_relative);
        let estimate = coperceive_desktop::dataset_jobs::estimate_seconds(
            &index,
            &scene_ids,
            &request.images,
            request.workers.min(scene_ids.len().max(1) as u32),
            &timing,
        );
        let preview = coperceive_desktop::dataset_jobs::render_prepare_script_with_estimate(
            &entry.profile,
            &request,
            &scene_ids,
            &cache_relative,
            estimated,
            preview_bytes,
            estimate,
        )?;
        let pending = coperceive_desktop::dataset_jobs::PendingPrepare {
            profile_id: entry.id.clone(),
            runner,
            request,
            preview: preview.clone(),
            script: preview.script.clone(),
        };
        Ok((preview, pending))
    })
    .await
    .map_err(|error| format!("Dataset preparation preview could not finish: {error}"))??;
    if let Ok(mut lock) = state.pending_dataset_prepare.lock() {
        *lock = Some(pending);
    }
    Ok(serde_json::json!({
        "plan_id": preview.plan_id,
        "job_name": preview.job_name,
        "partition": preview.partition,
        "walltime": preview.walltime,
        "cpus_per_task": preview.cpus_per_task,
        "array_tasks": preview.array_tasks,
        "throttle": preview.throttle,
        "estimated_seconds": preview.estimated_seconds,
        "estimate_note": preview.estimate_note,
        "gres": preview.gres,
        "estimated_cache_bytes": preview.estimated_cache_bytes,
        "images": preview.images,
        "estimated_preview_bytes": preview.estimated_preview_bytes,
        "cache_root": preview.cache_root,
        "script": preview.script,
        "preview_hash": preview.preview_hash,
    }))
}

#[tauri::command]
async fn dataset_prepare_submit(
    state: tauri::State<'_, Arc<AppState>>,
    profile_id: String,
    preview_hash: String,
    confirmed: bool,
) -> Result<serde_json::Value, String> {
    let pending = state
        .pending_dataset_prepare
        .lock()
        .ok()
        .and_then(|mut lock| lock.take());
    let pending = pending.ok_or_else(|| {
        "Generate the dataset preparation preview first. Nothing was submitted.".to_string()
    })?;
    if pending.profile_id != profile_id {
        return Err("The preparation preview belongs to a different server profile.".to_string());
    }
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        coperceive_desktop::dataset_jobs::submit_prepared(
            &pending.runner,
            &entry,
            &pending,
            &preview_hash,
            confirmed,
        )
    })
    .await
    .map_err(|error| format!("Dataset preparation submit could not finish: {error}"))?
}

#[tauri::command]
async fn dataset_status(
    app: tauri::AppHandle,
    profile_id: String,
    adapter: String,
    raw_root: String,
    split: Option<String>,
    cache_relative: String,
) -> Result<serde_json::Value, String> {
    // The cache split is the one the index named (`cache.relative_path`), as the
    // prepare job writes it; `raw_root` no longer decides the path.
    let _ = raw_root;
    let (app_version, state) = cluster_versions(&app);
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        let versions = coperceive_desktop::cluster_datasets::VersionCheck {
            app_version: &app_version,
            profile_id: &profile_id,
            cache: &state.cluster_versions,
        };
        let cache = coperceive_desktop::dataset_jobs::cache_dir(
            &entry.profile,
            &adapter,
            split.as_deref(),
            &cache_relative,
        )?;
        coperceive_desktop::cluster_datasets::status_once(&runner, &entry.profile, &cache, false)
            .map_err(|failure| {
                coperceive_desktop::cluster_datasets::explain_failure(
                    &runner,
                    &entry.profile,
                    &versions,
                    failure,
                )
            })
    })
    .await
    .map_err(|error| format!("Dataset status could not finish: {error}"))?
}

/// The open cluster dataset's scenes (id, state) from the dataset view, so the
/// viewer's scene list can show the ones that are not prepared yet.
#[tauri::command]
fn set_viewer_dataset_scenes(state: tauri::State<'_, Arc<AppState>>, dataset: serde_json::Value) {
    let has_remote = state.stream_key.lock().ok().and_then(|k| k.clone()).is_some();
    if let Ok(mut scenes) = state.dataset_scenes.lock() {
        *scenes = coperceive_desktop::remote::resolve_viewer_dataset_scenes(has_remote, dataset);
    }
}

/// Remember the cluster dataset open in the HPC workspace (or forget it on
/// Close), so the workspace reopens it after a restart.
#[tauri::command]
async fn remember_cluster_dataset(
    profile_id: String,
    dataset: Option<serde_json::Value>,
) -> Result<(), String> {
    mutate_state_checked_async(move |persistent| {
        match dataset {
            Some(dataset) => {
                persistent.last_cluster_datasets.insert(profile_id.clone(), dataset);
                persistent.last_cluster_profile = Some(profile_id);
            }
            None => {
                persistent.last_cluster_datasets.remove(&profile_id);
                if persistent.last_cluster_profile.as_deref() == Some(profile_id.as_str()) {
                    persistent.last_cluster_profile = None;
                }
            }
        }
        Ok(())
    })
    .await
}

/// The dataset last open in the HPC workspace: `{ profile_id, dataset }`, or null.
#[tauri::command]
fn last_cluster_dataset() -> serde_json::Value {
    let persistent = state::load_state();
    persistent
        .last_cluster_profile
        .as_ref()
        .and_then(|id| {
            persistent
                .last_cluster_datasets
                .get(id)
                .map(|dataset| serde_json::json!({ "profile_id": id, "dataset": dataset }))
        })
        .unwrap_or(serde_json::Value::Null)
}

/// Settings → Model runs → "Plugin interpreter": the server's default for New
/// evaluation's field (null when the manifest's environment decides).
#[tauri::command]
fn get_plugin_python_setting(profile_id: String) -> Option<String> {
    state::load_state().plugin_python(&profile_id)
}

/// Sets (or, with `path: null` or an empty path, clears) a server's default plugin
/// interpreter. Plans already saved keep the interpreter they record.
#[tauri::command]
async fn set_plugin_python_setting(
    profile_id: String,
    path: Option<String>,
) -> Result<Option<String>, String> {
    mutate_state_checked_async(move |persistent| {
        persistent.set_plugin_python(&profile_id, path.as_deref())?;
        Ok(persistent.plugin_python(&profile_id))
    })
    .await
    .map_err(|error| format!("Could not save the setting: {error}"))
}

/// Settings → Cluster datasets → "Camera images when preparing".
#[tauri::command]
fn get_camera_images_setting(profile_id: Option<String>) -> state::CameraImagesSetting {
    state::load_state().camera_images(profile_id.as_deref())
}

/// Changes only what the next prepare preview starts with; prepared scenes keep
/// their mode. `mode: null` clears the per-profile (or app-wide) choice.
#[tauri::command]
async fn set_camera_images_setting(
    profile_id: Option<String>,
    mode: Option<String>,
) -> Result<state::CameraImagesSetting, String> {
    mutate_state_checked_async(move |persistent| {
        persistent.set_camera_images(profile_id.as_deref(), mode.as_deref())?;
        Ok(persistent.camera_images(profile_id.as_deref()))
    })
    .await
    .map_err(|error| format!("Could not save the setting: {error}"))
}

/// The command that deletes a profile's camera previews, as the confirmation dialog shows
/// it. Contacts nothing.
#[tauri::command]
async fn dataset_previews_command(profile_id: String) -> Result<String, String> {
    let entry = find_server_entry(&profile_id)?;
    coperceive_desktop::cluster_datasets::remove_previews_command(&entry.profile)
}

/// Disk used by camera previews in a profile's cache; with `remove_command`, the confirmed
/// text of `dataset_previews_command`, delete the previews (only them). Without it this
/// only reads.
#[tauri::command]
async fn dataset_previews(
    app: tauri::AppHandle,
    profile_id: String,
    remove_command: Option<String>,
) -> Result<serde_json::Value, String> {
    let (app_version, state) = cluster_versions(&app);
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        let versions = coperceive_desktop::cluster_datasets::VersionCheck {
            app_version: &app_version,
            profile_id: &profile_id,
            cache: &state.cluster_versions,
        };
        let remove = remove_command.as_deref();
        coperceive_desktop::cluster_datasets::previews(&runner, &entry.profile, &versions, remove)
    })
    .await
    .map_err(|error| format!("Could not read the camera previews: {error}"))?
}

/// Where viewing over SSH keeps its local files: per-dataset mirrors of the
/// scenes' small files and the size-capped cache of sweeps and images. This is
/// the app's own cache directory; nothing is written on the cluster.
fn remote_view_cache_dir() -> PathBuf {
    if let Some(dir) = std::env::var_os("COPERCEIVE_REMOTE_VIEW_CACHE") {
        return PathBuf::from(dir);
    }
    std::env::var_os("HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("."))
        .join("Library/Caches/nl.adarsh.coperceive/remote-view")
}

fn directory_bytes(dir: &Path) -> u64 {
    fs::read_dir(dir)
        .map(|entries| {
            entries
                .flatten()
                .map(|entry| match entry.metadata() {
                    Ok(meta) if meta.is_dir() => directory_bytes(&entry.path()),
                    Ok(meta) => meta.len(),
                    Err(_) => 0,
                })
                .sum()
        })
        .unwrap_or(0)
}

/// Settings → Cluster datasets → "Viewing cache": its cap, what it uses, and
/// `clear` to empty it (sweeps and images only; they are fetched again).
#[tauri::command]
async fn remote_view_cache(
    cap_bytes: Option<u64>,
    clear: Option<bool>,
) -> Result<serde_json::Value, String> {
    let cap_bytes_effective = if let Some(cap) = cap_bytes {
        let clamped = cap.max(state::MIN_REMOTE_VIEW_CACHE_BYTES);
        mutate_state_checked_async(move |persistent| {
            persistent.remote_view_cache_bytes = clamped;
            Ok(persistent.remote_view_cache_bytes)
        })
        .await
        .map_err(|error| format!("Could not save the setting: {error}"))?
    } else {
        state::load_state().remote_view_cache_bytes
    };
    let blocks = remote_view_cache_dir().join("blocks");
    if clear.unwrap_or(false) {
        if let Ok(entries) = fs::read_dir(&blocks) {
            for entry in entries.flatten() {
                let _ = fs::remove_file(entry.path());
            }
        }
    }
    Ok(serde_json::json!({
        "cap_bytes": cap_bytes_effective,
        "used_bytes": directory_bytes(&blocks),
    }))
}

/// Opens a prepared cluster dataset in the viewer with no Slurm job: a local
/// `coperceive serve` reads the scenes over one long-lived SSH connection to a
/// read-only streamer confined to this dataset's cache split and raw root
/// (docs/datasets/cluster-datasets.md, "Viewing"). Opening another scene of
/// the same dataset reuses the server and its connection.
#[tauri::command]
async fn dataset_open(
    app: tauri::AppHandle,
    state: tauri::State<'_, Arc<AppState>>,
    profile_id: String,
    adapter: String,
    raw_root: String,
    split: Option<String>,
    cache_relative: String,
    scene_id: Option<String>,
) -> Result<SessionPayload, String> {
    let entry = find_server_entry(&profile_id)?;
    // The cache split the index named, as for `dataset_status`.
    let cache = coperceive_desktop::dataset_jobs::cache_dir(
        &entry.profile,
        &adapter,
        split.as_deref(),
        &cache_relative,
    )?;
    let ctrl_port = state.ctrl_port.lock().ok().and_then(|p| *p).unwrap_or(0);
    let query = scene_id.as_deref().map(|scene| format!("scene={}", urlencoding_component(scene)));
    {
        let scene_clone = scene_id.clone();
        state::mutate_state(|persistent| {
            persistent.last_scene_id = scene_clone;
            persistent.last_sample_index = None;
            persistent.last_timestamp_us = None;
            persistent._legacy_timestamp_ns = None;
            persistent.agent_visibility = None;
        });
    }
    let mut session = ensure_stream_session(&app, state.inner(), &profile_id, &entry, &cache, &raw_root)?;
    if session.started.is_some()
        || !show_scene_in_viewer(&app, state.inner(), &session.origin, scene_id.as_deref())
    {
        finish_stream_session(&app, state.inner(), &mut session, &cache, ctrl_port, query.as_deref())?;
    }
    Ok(SessionPayload {
        origin: session.origin,
        token: session.token,
        server_version: "0.0.0".to_string(),
        data_root: cache,
        target_type: "stream".to_string(),
    })
}

/// What `ensure_stream_session` serves: the local server's origin and token, and the
/// local predictions root it was started with.
struct StreamSession {
    origin: String,
    token: String,
    predictions: PathBuf,
    /// A server this call started, not yet kept in AppState: it is kept only once
    /// its viewer window is open (`finish_stream_session`), because closing an
    /// earlier viewer window stops whatever server AppState holds.
    started: Option<StartedServer>,
}

struct StartedServer {
    session: SidecarSession,
    key: String,
    dataset: (String, String, String),
}

/// Opens the viewer window for a server `ensure_stream_session` just started and
/// keeps that server; on failure the new server is stopped. A reused server needs
/// neither: the caller points its open viewer at the scene.
fn finish_stream_session(
    app: &tauri::AppHandle,
    state: &AppState,
    session: &mut StreamSession,
    cache: &str,
    ctrl_port: u16,
    query: Option<&str>,
) -> Result<(), String> {
    let Some(started) = session.started.take() else {
        return open_viewer_window(app, &session.origin, &session.token, cache, ctrl_port, state, query);
    };
    if let Err(error) = open_viewer_window(app, &session.origin, &session.token, cache, ctrl_port, state, query) {
        let mut server = started.session;
        let _ = server.stop();
        return Err(error);
    }
    if let Ok(mut lock) = state.sidecar.lock() {
        *lock = Some(started.session);
    }
    if let Ok(mut current) = state.stream_key.lock() {
        *current = Some(started.key);
    }
    if let Ok(mut current) = state.stream_dataset.lock() {
        *current = Some(started.dataset);
    }
    Ok(())
}

/// Points an open viewer of `origin` at `query` (`predictions=…&scene=…`) and reloads
/// it, as `show_scene_in_viewer` does for a scene: the window, and so its server,
/// stay. The viewer reads `predictions=` when the page loads. False when no viewer
/// of that origin is open.
fn show_predictions_in_viewer(app: &tauri::AppHandle, state: &AppState, origin: &str, query: &str) -> bool {
    use tauri::Manager;
    let same_origin = state
        .viewer_origin
        .lock()
        .ok()
        .and_then(|lock| lock.clone())
        .is_some_and(|current| current == origin);
    let Some(viewer) = app.get_webview_window("viewer").filter(|_| same_origin) else {
        return false;
    };
    let hash = serde_json::to_string(&format!("#/viewer?{query}")).unwrap_or_else(|_| "\"#/viewer\"".to_string());
    let _ = viewer.eval(&format!("window.location.hash = {hash}; window.location.reload();"));
    let _ = viewer.show();
    let _ = viewer.set_focus();
    if let Some(main) = app.get_webview_window("main") {
        let _ = main.hide();
    }
    true
}

fn stream_session_key(profile_id: &str, cache: &str, raw_root: &str) -> String {
    format!("stream|{profile_id}|{cache}|{raw_root}")
}

/// The local mirror of one streamed dataset (per session key), and its predictions
/// root: the server is always started with `--predictions <mirror>/predictions`, so
/// Open predictions adds runs there without a restart (the server lists runs per
/// request, `coperceive/evalview.py` `runs_for_scene`).
fn stream_mirror_dir(key: &str) -> PathBuf {
    remote_view_cache_dir().join("mirror").join(format!("{:016x}", {
        use std::hash::{Hash, Hasher};
        let mut hasher = std::collections::hash_map::DefaultHasher::new();
        key.hash(&mut hasher);
        hasher.finish()
    }))
}

fn stream_predictions_dir(key: &str) -> PathBuf {
    stream_mirror_dir(key).join("predictions")
}

/// Stops the stream session's local server and forgets what it served.
fn stop_stream_session(state: &AppState) {
    if let Ok(mut lock) = state.sidecar.lock() {
        if let Some(mut existing) = lock.take() {
            let _ = existing.stop();
        }
    }
    if let Ok(mut current) = state.stream_key.lock() {
        *current = None;
    }
    if let Ok(mut current) = state.stream_dataset.lock() {
        *current = None;
    }
}

/// The app's local viewer server reading `cache` (and `raw_root`) of a cluster over
/// SSH (`coperceive dataset stream`, no Slurm job): the running one when it already
/// serves this profile and dataset, else a new one. The dataset view's Open and Open
/// predictions share it, its token and its SSH connection settings.
fn ensure_stream_session(
    app: &tauri::AppHandle,
    state: &AppState,
    profile_id: &str,
    entry: &ServerEntry,
    cache: &str,
    raw_root: &str,
) -> Result<StreamSession, String> {
    let target = entry.ssh_target()?;
    let key = stream_session_key(profile_id, cache, raw_root);
    let predictions = stream_predictions_dir(&key);
    let reusable = {
        let mut lock = state.sidecar.lock().map_err(|e| e.to_string())?;
        let current = state.stream_key.lock().ok().and_then(|lock| lock.clone());
        match lock.as_mut() {
            Some(session) if current.as_deref() == Some(key.as_str()) => session
                .is_alive()
                .then(|| session.origin().map(|origin| (origin, session.token.clone())))
                .flatten(),
            _ => None,
        }
    };
    if let Some((origin, token)) = reusable {
        return Ok(StreamSession { origin, token, predictions, started: None });
    }

    // Anything else stops the previous local server.
    stop_stream_session(state);

    let stream = coperceive_desktop::cluster_datasets::stream_argv(
        &ssh_bin(),
        &target,
        &entry.profile,
        cache,
        raw_root,
    );
    let cache_dir = remote_view_cache_dir();
    let mirror = stream_mirror_dir(&key);
    fs::create_dir_all(&predictions).map_err(|error| format!("Could not create the viewing cache: {error}"))?;
    let extra = vec![
        "--remote-stream-argv".to_string(),
        serde_json::to_string(&stream).map_err(|error| error.to_string())?,
        "--remote-cache-dir".to_string(),
        cache_dir.join("blocks").to_string_lossy().into_owned(),
        "--remote-cache-bytes".to_string(),
        state::load_state().remote_view_cache_bytes.to_string(),
        "--predictions".to_string(),
        predictions.to_string_lossy().into_owned(),
    ];
    let python_bin = resolve_python_binary(app);
    let mut session = SidecarSession::spawn_with_args(&python_bin, &mirror, None, None, &extra)
        .map_err(|e| format!("Could not start the viewer: {e}"))?;
    let token = session.token.clone();
    if let Err(error) = session.wait_until_healthy(Duration::from_secs(60)) {
        session.preserve_log = true;
        let tail = fs::read_to_string(&session.log_path)
            .map(|content| {
                let lines: Vec<&str> = content.lines().collect();
                lines[lines.len().saturating_sub(20)..].join("\n")
            })
            .unwrap_or_default();
        let _ = session.stop();
        return Err(format!("The viewer did not start: {error}\n\n{tail}"));
    }
    let Some(origin) = session.origin() else {
        return Err("The viewer did not start: no port was reported".to_string());
    };
    if let Ok(lock) = state.controller_config.lock() {
        if let Some(ref cfg) = *lock {
            cfg.set_allowed_origin(origin.clone());
        }
    }
    eprintln!("[viewer] reading {cache} over SSH, no Slurm job");
    let dataset = (profile_id.to_string(), cache.to_string(), raw_root.to_string());
    Ok(StreamSession {
        origin,
        token,
        predictions,
        started: Some(StartedServer { session, key, dataset }),
    })
}

/// Runs the test-only dataset flow (see `test_seams::DatasetFlowProbe`): saves
/// the fixture server, then calls the real `dataset_*` commands in order and
/// records each response or error. A failing step does not stop the flow; the
/// e2e asserts on every recorded outcome.
fn run_dataset_flow_probe(
    app: &tauri::AppHandle,
    request_path: &Path,
) -> Result<serde_json::Value, String> {
    use tauri::Manager;
    let request_text = fs::read_to_string(request_path)
        .map_err(|error| format!("Could not read the dataset flow request: {error}"))?;
    let payload: serde_json::Value = serde_json::from_str(&request_text)
        .map_err(|error| format!("Dataset flow request is not JSON: {error}"))?;
    let server_path = payload
        .get("server")
        .and_then(serde_json::Value::as_str)
        .ok_or_else(|| "Dataset flow request needs a server fixture path.".to_string())?;
    let server_text = fs::read_to_string(server_path)
        .map_err(|error| format!("Could not read the server fixture: {error}"))?;
    let entry: ServerEntry = serde_json::from_str(&server_text)
        .map_err(|error| format!("Server fixture is not valid: {error}"))?;
    let connection_entry = entry.clone();
    let mut servers = server_profiles::load_servers();
    server_profiles::upsert_server(&mut servers, entry)?;
    let steps = payload
        .get("steps")
        .and_then(serde_json::Value::as_array)
        .cloned()
        .ok_or_else(|| "Dataset flow request needs a steps list.".to_string())?;

    fn arg_text(args: &serde_json::Value, key: &str) -> Result<String, String> {
        args.get(key)
            .and_then(serde_json::Value::as_str)
            .map(str::to_string)
            .ok_or_else(|| format!("Step argument {key} is missing."))
    }
    fn optional_text(args: &serde_json::Value, key: &str) -> Option<String> {
        args.get(key).and_then(serde_json::Value::as_str).map(str::to_string)
    }

    let mut last_preview_hash: Option<String> = None;
    let mut records = Vec::new();
    for step in steps {
        let command = step
            .get("command")
            .and_then(serde_json::Value::as_str)
            .unwrap_or_default()
            .to_string();
        let args = step.get("args").cloned().unwrap_or(serde_json::json!({}));
        let state = app.state::<Arc<AppState>>();
        let outcome: Result<serde_json::Value, String> = (|| {
            match command.as_str() {
                "test_server_connection" => {
                    tauri::async_runtime::block_on(test_server_connection(
                        app.clone(),
                        connection_entry.clone(),
                    ))
                        .and_then(|report| {
                            serde_json::to_value(report).map_err(|error| error.to_string())
                        })
                }
                "dataset_detect" => tauri::async_runtime::block_on(dataset_detect(
                    app.clone(),
                    state,
                    arg_text(&args, "profileId")?,
                    arg_text(&args, "path")?,
                    optional_text(&args, "requestId"),
                )),
                "dataset_index" => tauri::async_runtime::block_on(dataset_index(
                    app.clone(),
                    state,
                    arg_text(&args, "profileId")?,
                    arg_text(&args, "adapter")?,
                    arg_text(&args, "rawRoot")?,
                    optional_text(&args, "split"),
                    optional_text(&args, "requestId"),
                )),
                "dataset_prepare" => tauri::async_runtime::block_on(dataset_prepare(
                    app.clone(),
                    state,
                    arg_text(&args, "profileId")?,
                    arg_text(&args, "adapter")?,
                    arg_text(&args, "rawRoot")?,
                    optional_text(&args, "split"),
                    args.get("scenes").cloned(),
                    args.get("workers")
                        .and_then(serde_json::Value::as_u64)
                        .map(|workers| workers as u32),
                    optional_text(&args, "images"),
                )),
                "dataset_prepare_submit" => {
                    let mut hash = arg_text(&args, "previewHash")?;
                    if hash == coperceive_desktop::test_seams::LAST_PREVIEW_HASH {
                        hash = last_preview_hash.clone().unwrap_or_default();
                    }
                    tauri::async_runtime::block_on(dataset_prepare_submit(
                        state,
                        arg_text(&args, "profileId")?,
                        hash,
                        args.get("confirmed")
                            .and_then(serde_json::Value::as_bool)
                            .unwrap_or(false),
                    ))
                }
                "dataset_status" => tauri::async_runtime::block_on(dataset_status(
                    app.clone(),
                    arg_text(&args, "profileId")?,
                    arg_text(&args, "adapter")?,
                    arg_text(&args, "rawRoot")?,
                    optional_text(&args, "split"),
                    arg_text(&args, "cacheRelative")?,
                )),
                "get_plugin_python_setting" => serde_json::to_value(get_plugin_python_setting(
                    arg_text(&args, "profileId")?,
                ))
                .map_err(|error| error.to_string()),
                "set_plugin_python_setting" => tauri::async_runtime::block_on(
                    set_plugin_python_setting(
                        arg_text(&args, "profileId")?,
                        optional_text(&args, "path"),
                    ),
                )
                .and_then(|value| serde_json::to_value(value).map_err(|error| error.to_string())),
                "get_camera_images_setting" => serde_json::to_value(get_camera_images_setting(
                    optional_text(&args, "profileId"),
                ))
                .map_err(|error| error.to_string()),
                "set_camera_images_setting" => tauri::async_runtime::block_on(
                    set_camera_images_setting(
                        optional_text(&args, "profileId"),
                        optional_text(&args, "mode"),
                    ),
                )
                .and_then(|value| serde_json::to_value(value).map_err(|error| error.to_string())),
                // A step's `remove: true` confirms the command the UI would show.
                "dataset_previews" => {
                    let profile_id = arg_text(&args, "profileId")?;
                    let remove = args.get("remove").and_then(serde_json::Value::as_bool);
                    let command = if remove == Some(true) {
                        let shown = dataset_previews_command(profile_id.clone());
                        Some(tauri::async_runtime::block_on(shown)?)
                    } else {
                        None
                    };
                    tauri::async_runtime::block_on(dataset_previews(
                        app.clone(),
                        profile_id,
                        command,
                    ))
                }
                "dataset_open" => tauri::async_runtime::block_on(dataset_open(
                    app.clone(),
                    state,
                    arg_text(&args, "profileId")?,
                    arg_text(&args, "adapter")?,
                    arg_text(&args, "rawRoot")?,
                    optional_text(&args, "split"),
                    arg_text(&args, "cacheRelative")?,
                    optional_text(&args, "sceneId"),
                ))
                .and_then(|payload| {
                    serde_json::to_value(payload).map_err(|error| error.to_string())
                }),
                // Job watch's and Run history's "Open predictions" (the same commands: the
                // import's text first, which the step confirms when there is one).
                "open_predictions" => {
                    let profile_id = arg_text(&args, "profileId")?;
                    let plan_id = arg_text(&args, "planId")?;
                    let shown = tauri::async_runtime::block_on(open_predictions_command(
                        app.state::<Arc<AppState>>(),
                        profile_id.clone(),
                        plan_id.clone(),
                    ))?;
                    tauri::async_runtime::block_on(open_predictions(
                        app.clone(),
                        state,
                        profile_id,
                        plan_id,
                        shown,
                    ))
                    .and_then(|payload| {
                        serde_json::to_value(payload).map_err(|error| error.to_string())
                    })
                }
                other => Err(format!("{other:?} is not a dataset command.")),
            }
        })();
        if command == "dataset_prepare" {
            if let Ok(preview) = &outcome {
                last_preview_hash = preview
                    .get("preview_hash")
                    .and_then(serde_json::Value::as_str)
                    .map(str::to_string);
            }
        }
        records.push(match outcome {
            Ok(value) => serde_json::json!({"command": command, "ok": true, "value": value}),
            Err(error) => serde_json::json!({"command": command, "ok": false, "error": error}),
        });
    }
    Ok(serde_json::json!({"ok": true, "steps": records}))
}

/// Point the open viewer at another scene of the same session, without a new
/// window: the viewer reads `scene=` from its hash.
fn show_scene_in_viewer(app: &tauri::AppHandle, state: &AppState, origin: &str, scene_id: Option<&str>) -> bool {
    use tauri::Manager;
    let same_origin = state
        .viewer_origin
        .lock()
        .ok()
        .and_then(|lock| lock.clone())
        .is_some_and(|current| current == origin);
    let Some(viewer) = app.get_webview_window("viewer").filter(|_| same_origin) else {
        return false;
    };
    coperceive_desktop::controller::sync_viewer_origin(
        &state.viewer_origin,
        &state.controller_config,
        origin,
    );
    if let Some(scene) = scene_id {
        let hash = serde_json::to_string(&format!("#/viewer?scene={}", urlencoding_component(scene)))
            .unwrap_or_else(|_| "\"#/viewer\"".to_string());
        let _ = viewer.eval(&format!("window.location.hash = {hash};"));
    }
    let _ = viewer.show();
    let _ = viewer.set_focus();
    if let Some(main) = app.get_webview_window("main") {
        let _ = main.hide();
    }
    true
}

/// One hand-over of shared links from the operating system (`coperceive://open?…`): at
/// start as the program's argument (Windows, Linux), while running as an open-URL event
/// (macOS). `view_link::receive` reads the text, and only its result goes on: the query of
/// the place, or the bare fact that a link was refused, with a line for the log that holds
/// the reason and never the link. The result waits in `AppState::view_link` until the main
/// window takes it (`take_view_link`), which looks the scene up in the library. Nothing
/// else happens here: no state file is touched and no session started or stopped. The event
/// tells the window only the kind of delivery (`open` or `refused`).
fn receive_view_links(app: &tauri::AppHandle, urls: &[&str]) {
    use tauri::{Emitter, Manager};
    let (delivery, refusal) = coperceive_desktop::view_link::receive(urls);
    if let Some(line) = refusal {
        eprintln!("{line}");
        let log_dir = platform::get_log_dir();
        let _ = fs::create_dir_all(&log_dir);
        let log_file = log_dir.join("desktop.log");
        if let Ok(mut file) = fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(log_file)
        {
            use std::io::Write;
            let _ = writeln!(file, "{line}");
        }
    }
    let forward = delivery.brings_main_window_forward();
    let kind = delivery.kind();
    app.state::<Arc<AppState>>().view_link.put(delivery);
    // The main window shows what happens next. For a link that was read it comes to the
    // front, also while the viewer is in front; a refused link is said in it as it is, with
    // no window shown or focused. No waiting here: on macOS this runs on the main thread.
    if let Some(main) = app.get_webview_window("main") {
        if forward {
            let _ = main.unminimize();
            show_main_window(&main);
            let _ = main.set_focus();
        }
        let _ = app.emit_to("main", "view-link", kind);
    }
}

/// The shared link that waits for the main window, once, with whether a viewer window is
/// open now (the window then asks before it opens another scene over it). Called when the
/// window starts and on every `view-link` event. An app command: only the app's own page
/// can call it, the viewer window (a page of the local server) cannot.
#[tauri::command]
fn take_view_link(
    app: tauri::AppHandle,
    state: tauri::State<'_, Arc<AppState>>,
) -> Option<coperceive_desktop::view_link::Taken> {
    use tauri::Manager;
    let delivery = state.view_link.take()?;
    Some(coperceive_desktop::view_link::Taken {
        delivery,
        scene_open: app.get_webview_window("viewer").is_some(),
    })
}

/// The place a new viewer window opens at (`time_us=…&predictions=…`), as the web side's
/// `formatViewLocation` writes it for `start_local`. Only percent-encoded pairs pass, so the
/// text cannot end the hash or start another part of the URL; anything else is ignored and
/// the viewer opens as it does without a place. The viewer checks every value itself.
fn checked_view_query(query: Option<String>) -> Option<String> {
    let query = query?;
    let allowed = |byte: u8| byte.is_ascii_alphanumeric() || b"-_.~%&=".contains(&byte);
    if query.is_empty() || query.len() > VIEW_QUERY_MAX_BYTES || !query.bytes().all(allowed) {
        return None;
    }
    Some(query)
}

/// The longest place fits inside this: three ids of 255 and two keys of 511 characters,
/// each character up to three UTF-8 bytes, each byte written as %XX (9 bytes a character:
/// 16,083 bytes), with the eight names and the short values.
const VIEW_QUERY_MAX_BYTES: usize = 16 * 1024;

/// A click on a job notification brings the main window forward on the HPC workspace
/// and hands the page the identifier of that notification; the page holds what it
/// opens. The handler is registered once at start-up, because the plugin reports clicks
/// only for notifications shown while a handler exists. The identifier is addressed to
/// the main window's label, so a listener another window registered for itself does not
/// match it.
fn register_job_notification_clicks(app: &tauri::AppHandle) {
    use coperceive_desktop::job_notifications::{clicked_notification, CLICKED_EVENT};
    use tauri::Emitter;
    use tauri_plugin_notification::NotificationExt;

    let handle = app.clone();
    let _ = app.notification().on_action(move |performed| {
        let shown = performed
            .notification()
            .map(|notification| notification.id());
        let Some(id) = clicked_notification(performed.action_id(), shown) else {
            return;
        };
        if let Some(main) = handle.get_webview_window("main") {
            present_main_window(&main);
            let _ = main.emit("navigate-hpc-workspace", ());
            let _ = main.emit_to("main", CLICKED_EVENT, id);
        }
    });
}

fn urlencoding_component(value: &str) -> String {
    value
        .bytes()
        .map(|byte| match byte {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => (byte as char).to_string(),
            other => format!("%{other:02X}"),
        })
        .collect()
}

/// Lists one folder level inside a server's chosen data folder, over the same
/// reused SSH connection as the rest of the HPC workspace.
///
/// Metadata only: the remote `coperceive remote scan --shallow` reads the
/// folder's entries, never scene data, and bounds entries and time so the login
/// node stays light. `path` is relative to `root`, or an absolute path inside
/// one of the profile's data folders. Emits `cluster-command-progress` (kind
/// "scan") per progress line and stops on `cancel_cluster_command` with the
/// same `request_id`. `depth` and `max_total` apply only to the full scan; a
/// listing is always one level. The result is the command's own JSON.
#[tauri::command]
#[allow(clippy::too_many_arguments)]
async fn remote_scan(
    app: tauri::AppHandle,
    state: tauri::State<'_, Arc<AppState>>,
    profile_id: String,
    root: String,
    path: String,
    request_id: Option<String>,
    depth: Option<u32>,
    timeout_s: Option<f64>,
    max_entries: Option<u32>,
    max_total: Option<u32>,
) -> Result<coperceive_desktop::remote_scan::ScanDocument, String> {
    use tauri::Emitter;
    let command = ClusterCommand::register(state.inner(), request_id);
    let started = Instant::now();
    tauri::async_runtime::spawn_blocking(move || {
        let entry = server_profiles::load_servers()
            .into_iter()
            .find(|entry| entry.id == profile_id)
            .ok_or_else(|| "Choose a server before browsing its folders.".to_string())?;
        let target = coperceive_desktop::remote_scan::validate_target(&entry.profile, &root, &path)?;
        let runner = plan_runner(&entry)?;
        let limits =
            coperceive_desktop::remote_scan::ScanLimits::resolve(depth, timeout_s, max_entries, max_total);
        let event_id = command.event_id();
        let (no_progress, preset) = command.no_progress(
            &profile_id,
            coperceive_desktop::remote_scan::LISTING_CAPABILITIES,
        );
        let control = coperceive_desktop::slurm_adapter::ProgressControl {
            limits: coperceive_desktop::remote_scan::SCAN_STREAM_LIMITS,
            cancel: &*command.cancel,
            no_progress: &no_progress,
        };
        let result = coperceive_desktop::remote_scan::list_folder(
            &runner,
            &entry.profile.environment.coperceive_command,
            &target,
            limits,
            &control,
            &mut |event| {
                let _ = app.emit(
                    "cluster-command-progress",
                    cluster_progress_payload(&event_id, "scan", started, event),
                );
            },
        );
        command.remember_no_progress(
            &profile_id,
            coperceive_desktop::remote_scan::LISTING_CAPABILITIES,
            &no_progress,
            preset,
        );
        // A listing the user stopped needs no version hint; any other error
        // may come from an old copy (its start-up alone can outlast the limits).
        if command.cancel.load(Ordering::SeqCst) {
            return result;
        }
        result.map_err(|error| with_kept_version_hint(&command.state, &profile_id, error))
    })
    .await
    .map_err(|e| format!("The folder scan could not finish: {e}"))?
}

fn handle_fatal_error(err_msg: &str) {
    platform::handle_fatal_error(err_msg);
}

fn main() {
    // First, while the process is still single-threaded (no Tauri, tokio or helper thread
    // exists yet): drop the PYTHONHOME/PYTHONPATH the AppImage launcher exports, so no child
    // inherits them (ssh/scp and a ProxyCommand's Python, xdg-open, clipboard tools, WebKit).
    // See platform::clear_appimage_python_env for why removing them here is sound.
    // python_command still strips both for the bundled interpreter, as a second layer.
    let cleared = platform::clear_appimage_python_env();
    if !cleared.is_empty() {
        eprintln!("[appimage] cleared inherited {} from the environment", cleared.join(", "));
    }
    let test_mode = coperceive_desktop::test_seams::test_env_active();
    std::panic::set_hook(Box::new(move |info| {
        let msg = format!("Panic occurred: {info}");
        if test_mode {
            // The e2e harness must not block on a native alert while testing a
            // real panic; the diagnostics hook below still writes the crash.
            eprintln!("{msg}");
        } else {
            handle_fatal_error(&msg);
        }
    }));
    // Keep the fatal-error hook above as the previous hook, and also write a
    // crash file. A marker left by a previous run means an unclean exit.
    coperceive_desktop::diagnostics::install_panic_hook();
    let startup_crash = coperceive_desktop::diagnostics::start_run().map(|record| {
        serde_json::to_value(record).unwrap_or_default()
    });
    // L2: clean up leftover per-sidecar folders from killed app instances on a
    // background thread so startup latency is unaffected and I/O errors never panic.
    let _ = std::thread::Builder::new()
        .name("sidecar-cleanup".to_string())
        .spawn(|| {
            for outcome in coperceive_desktop::sidecar::remove_leftover_dirs(
                &std::env::temp_dir(),
                &coperceive_desktop::platform::process_start,
            ) {
                eprintln!("{}", outcome.line);
            }
        });
    // Test-only forced crash: the real hook writes the real crash file, and the
    // running marker is left behind so the next launch shows the notice.
    if coperceive_desktop::test_seams::test_env_active()
        && std::env::var("COPERCEIVE_TEST_CRASH").ok().as_deref() == Some("1")
    {
        panic!("COPERCEIVE_TEST_CRASH: intentional test crash");
    }

    let app_state = Arc::new(AppState::default());
    if let Some(crash) = startup_crash {
        if let Ok(mut lock) = app_state.startup_crash.lock() {
            *lock = Some(crash);
        }
    }
    let state_for_menu = Arc::clone(&app_state);
    let state_for_dnd = Arc::clone(&app_state);
    let state_for_window = Arc::clone(&app_state);
    let state_for_exit = Arc::clone(&app_state);

    let builder = tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .plugin(tauri_plugin_deep_link::init())
        .plugin(tauri_plugin_notification::init())
        .plugin(build_viewer_bridge_plugin())
        .manage(app_state)
        .invoke_handler(tauri::generate_handler![
            get_persistent_state,
            update_persistent_state,
            check_desktop_update,
            install_desktop_update,
            pick_data_root,
            start_local,
            stop_local,
            take_view_link,
            take_studio_request,
            record_studio_job,
            import_from_folder,
            cancel_import,
            get_storage_info,
            inspect_folder,
            set_library_root,
            move_library_root,
            get_library_scenes,
            ensure_demo_scene,
            cancel_demo_scene,
            dismiss_welcome_card,
            download_town_map,
            list_carla_maps,
            library_scene_search,
            library_query_translate,
            library_dataset_report,
            install_carla_map,
            remove_carla_map,
            library_thumbnail,
            delete_library_scene,
            reveal_in_finder,
            dataset_dry_run,
            start_dataset_job,
            cancel_dataset_job,
            pause_dataset_job,
            resume_dataset_job,
            dataset_catalog,
            set_auto_download_updates,
            check_scene,
            read_scene_check,
            save_scene_check_report,
            health,
            list_ssh_config_hosts,
            read_ssh_host_settings,
            list_server_profiles,
            save_server_profile,
            delete_server_profile,
            export_lab_profile,
            prepare_lab_import,
            test_server_connection,
            list_pipeline_options,
            list_eval_presets,
            experiment_plan_request,
            overrides_check_command,
            overrides_check_run,
            read_custom_pipeline,
            dataset_detect,
            dataset_index,
            cancel_cluster_command,
            cluster_coperceive_status,
            cluster_update_check,
            cluster_update_run,
            feature_fetch_commands::feature_fetch_plan,
            feature_fetch_commands::feature_fetch_run,
            feature_fetch_commands::feature_fetch_dismiss,
            model_code_commands::model_code_list,
            model_code_commands::model_code_register,
            model_code_commands::model_code_remove,
            model_code_commands::model_code_clone,
            model_code_commands::model_code_build,
            dataset_prepare,
            dataset_prepare_submit,
            dataset_status,
            dataset_open,
            get_camera_images_setting,
            set_camera_images_setting,
            get_plugin_python_setting,
            set_plugin_python_setting,
            set_viewer_dataset_scenes,
            remember_cluster_dataset,
            last_cluster_dataset,
            dataset_prepare_job_status,
            dataset_previews_command,
            dataset_previews,
            build_run_plan,
            save_run_plan,
            preview_submission,
            submit_run_plan,
            jobs_of_same_run,
            job_watch_status,
            job_watch_logs,
            diagnostics_build_report,
            diagnostics_copy_text,
            diagnostics_startup_crash,
            diagnostics_save_zip,
            cancel_run_job_command,
            cancel_run_job,
            prediction_stream,
            run_metrics,
            run_evaluation,
            open_predictions_command,
            open_predictions,
            list_run_history,
            preview_repro_card,
            capsule_command,
            preview_capsule,
            pick_capsule_file,
            import_capsule,
            plan_capsule_rerun,
            training_command,
            training_write,
            training_submit,
            training_resume_request,
            training_checkpoints,
            training_curve,
            training_package_command,
            training_package_checkpoint,
            training_status,
            sweep_array_command,
            sweep_array_write,
            sweep_array_submit,
            sweep_array_status,
            open_sweep_cell,
            sweep_score_commands::sweep_scores,
            sweep_score_commands::sweep_score_command,
            sweep_score_commands::sweep_score_submit,
            remote_view_cache,
            remote_scan,
            pick_save_path,
            pick_bundle_file,
            bundle_preview,
            bundle_export,
            bundle_open,
            bundle_open_viewer,
            save_exported_file,
        ])
        .on_page_load(|webview, payload| {
            // The Connect window is declared in tauri.conf.json, so it does not
            // get the viewer initialization_script. This hook gives it the
            // loopback controller and the test-only import path.
            if webview.label() != "main" {
                return;
            }
            if payload.event() != tauri::webview::PageLoadEvent::Finished {
                return;
            }
            let test_env = coperceive_desktop::test_seams::test_env_active();
            let test_repro = coperceive_desktop::repro::test_repro_dir().is_some();
            let force = test_env
                && std::env::var("COPERCEIVE_FORCE_MOTION").ok().as_deref() == Some("1");
            let import_source = std::env::var("COPERCEIVE_TEST_IMPORT_SOURCE").unwrap_or_default();
            let update_url = std::env::var("COPERCEIVE_UPDATE_URL").unwrap_or_default();
            let app = webview.app_handle();
            let state = app.state::<Arc<AppState>>();
            let port = state.ctrl_port.lock().ok().and_then(|slot| *slot);
            let secret = state.ctrl_secret.lock().ok().and_then(|slot| slot.clone());
            let ctrl_snippet = coperceive_desktop::controller::ctrl_window_init_snippet(
                test_env,
                port,
                secret.as_deref(),
            );
            let import_js = import_source.replace('\\', "\\\\").replace('"', "\\\"");
            let update_js = update_url.replace('\\', "\\\\").replace('"', "\\\"");
            let auto_connect_js = state
                .auto_connect_state
                .lock()
                .ok()
                .and_then(|v| serde_json::to_string(&*v).ok())
                .unwrap_or_else(|| "null".to_string());
            let titlebar_mode = if cfg!(target_os = "macos") { "overlay" } else { "native" };
            let os_name = if cfg!(target_os = "windows") {
                "windows"
            } else if cfg!(target_os = "linux") {
                "linux"
            } else {
                "macos"
            };
            let _ = webview.eval(&format!(
                r#"window.__COPERCEIVE_OS__ = "{os_name}";
                window.__COPERCEIVE_TITLEBAR__ = "{titlebar_mode}";
                window.dispatchEvent(new Event("coperceive-titlebar"));
                {ctrl_snippet}
                window.__COPERCEIVE_TEST_ENV__ = {test_env};
                window.__COPERCEIVE_TEST_REPRO__ = {test_repro};
                window.__COPERCEIVE_FORCE_MOTION__ = {force};
                window.__COPERCEIVE_TEST_IMPORT_SOURCE__ = "{import_js}";
                window.__COPERCEIVE_UPDATE_URL__ = "{update_js}";
                window.__COPERCEIVE_AUTOCONNECT_STATE__ = {auto_connect_js};
                window.dispatchEvent(new Event("coperceive-test-import"));
                if ({force}) window.dispatchEvent(new Event("coperceive-force-motion"));"#,
            ));
        })
        .setup(|app| {
            use tauri::Manager;
            let state = app.state::<Arc<AppState>>().inner().clone();
            let handle = app.handle().clone();
            register_job_notification_clicks(&handle);

            // Test-only seam for the CI packaged-app HPC check: run the real
            // "Test connection" code against a committed fake-ssh profile and
            // write the report for `scripts/desktop/e2e_hpc_fake_ssh.sh`.
            if let Some((request_path, result_path)) =
                coperceive_desktop::test_seams::run_plan_probe_request()
            {
                std::thread::spawn(move || {
                    let result = (|| -> Result<serde_json::Value, String> {
                        let text = fs::read_to_string(&request_path)
                            .map_err(|error| format!("Could not read the plan request: {error}"))?;
                        let payload: serde_json::Value = serde_json::from_str(&text)
                            .map_err(|error| format!("Plan request is not JSON: {error}"))?;
                        let server_path = payload
                            .get("server")
                            .and_then(serde_json::Value::as_str)
                            .ok_or_else(|| "Plan request needs a server fixture path.".to_string())?;
                        let server_text = fs::read_to_string(server_path).map_err(|error| {
                            format!("Could not read the server fixture: {error}")
                        })?;
                        let entry: ServerEntry = serde_json::from_str(&server_text)
                            .map_err(|error| format!("Server fixture is not valid: {error}"))?;
                        let request: RunPlanRequest = serde_json::from_value(
                            payload
                                .get("request")
                                .cloned()
                                .ok_or_else(|| "Plan request needs a request object.".to_string())?,
                        )
                        .map_err(|error| format!("Plan request is not valid: {error}"))?;
                        let runner = plan_runner(&entry)?;
                        let built = run_plan::build_run_plan(&runner, &entry, &request)?;
                        let save = payload
                            .get("save")
                            .and_then(serde_json::Value::as_bool)
                            .unwrap_or(false);
                        let plan = if save {
                            run_plan::save_run_plan(&runner, &entry, &built, &request)?
                        } else {
                            built
                        };
                        Ok(serde_json::json!({"ok": true, "plan": plan}))
                    })();
                    let document = match result {
                        Ok(value) => value,
                        Err(error) => serde_json::json!({"ok": false, "error": error}),
                    };
                    let _ = fs::write(
                        &result_path,
                        serde_json::to_string_pretty(&document).unwrap_or_default(),
                    );
                });
            }

            // Test-only seam for the submit step: preview and (only when the
            // payload says confirmed) submit a saved plan against the fake ssh.
            if let Some(probe) = coperceive_desktop::test_seams::hpc_submit_probe_request() {
                std::thread::spawn(move || {
                    let result = (|| -> Result<serde_json::Value, String> {
                        let text = fs::read_to_string(&probe.request)
                            .map_err(|error| format!("Could not read the submit request: {error}"))?;
                        let payload: serde_json::Value = serde_json::from_str(&text)
                            .map_err(|error| format!("Submit request is not JSON: {error}"))?;
                        let server_path = payload
                            .get("server")
                            .and_then(serde_json::Value::as_str)
                            .ok_or_else(|| "Submit request needs a server fixture path.".to_string())?;
                        let server_text = fs::read_to_string(server_path)
                            .map_err(|error| format!("Could not read the server fixture: {error}"))?;
                        let entry: ServerEntry = serde_json::from_str(&server_text)
                            .map_err(|error| format!("Server fixture is not valid: {error}"))?;
                        let plan_id = payload
                            .get("plan_id")
                            .and_then(serde_json::Value::as_str)
                            .ok_or_else(|| "Submit request needs a plan_id.".to_string())?
                            .to_string();
                        let options: SubmitOptions = payload
                            .get("options")
                            .cloned()
                            .map(serde_json::from_value)
                            .transpose()
                            .map_err(|error| format!("Submit options are not valid: {error}"))?
                            .unwrap_or_default();
                        let confirmed = payload
                            .get("confirmed")
                            .and_then(serde_json::Value::as_bool)
                            .unwrap_or(false);
                        let runner = plan_runner(&entry)?;
                        let plan = job_submit::load_saved_plan(&runner, &entry.profile, &plan_id)?;
                        let preview =
                            job_submit::render_run_script(&entry.profile, &plan, &options)?;
                        let submitted = job_submit::submit_saved_plan(
                            &runner,
                            &entry.profile,
                            &plan_id,
                            &options,
                            &preview.preview_hash,
                            confirmed,
                        );
                        Ok(match submitted {
                            Ok(outcome) => serde_json::json!({
                                "ok": true,
                                "confirmed": confirmed,
                                "preview_hash": preview.preview_hash,
                                "gres": preview.gres,
                                "script": preview.script,
                                "outcome": outcome,
                            }),
                            Err(error) => serde_json::json!({
                                "ok": false,
                                "confirmed": confirmed,
                                "preview_hash": preview.preview_hash,
                                "gres": preview.gres,
                                "script": preview.script,
                                "error": error,
                            }),
                        })
                    })();
                    let document = match result {
                        Ok(value) => value,
                        Err(error) => serde_json::json!({"ok": false, "error": error}),
                    };
                    let _ = fs::write(
                        &probe.result,
                        serde_json::to_string_pretty(&document).unwrap_or_default(),
                    );
                });
            }

            // Test-only seam for the watch step: run the real status/log/cancel
            // functions against the fake ssh and write the result for the e2e.
            if let Some(probe) = coperceive_desktop::test_seams::hpc_watch_probe_request() {
                std::thread::spawn(move || {
                    let result = (|| -> Result<serde_json::Value, String> {
                        let text = fs::read_to_string(&probe.request)
                            .map_err(|error| format!("Could not read the watch request: {error}"))?;
                        let payload: serde_json::Value = serde_json::from_str(&text)
                            .map_err(|error| format!("Watch request is not JSON: {error}"))?;
                        let server_path = payload
                            .get("server")
                            .and_then(serde_json::Value::as_str)
                            .ok_or_else(|| "Watch request needs a server fixture path.".to_string())?;
                        let server_text = fs::read_to_string(server_path)
                            .map_err(|error| format!("Could not read the server fixture: {error}"))?;
                        let entry: ServerEntry = serde_json::from_str(&server_text)
                            .map_err(|error| format!("Server fixture is not valid: {error}"))?;
                        let plan_id = payload
                            .get("plan_id")
                            .and_then(serde_json::Value::as_str)
                            .ok_or_else(|| "Watch request needs a plan_id.".to_string())?
                            .to_string();
                        let job_id = payload
                            .get("job_id")
                            .and_then(serde_json::Value::as_str)
                            .ok_or_else(|| "Watch request needs a job_id.".to_string())?
                            .to_string();
                        let action = payload
                            .get("action")
                            .and_then(serde_json::Value::as_str)
                            .unwrap_or("status");
                        let runner = plan_runner(&entry)?;
                        match action {
                            "status" => {
                                let status = job_watch::watch_status(
                                    &runner,
                                    &entry.profile,
                                    &plan_id,
                                    &job_id,
                                )?;
                                Ok(serde_json::json!({"ok": true, "status": status}))
                            }
                            "logs" => {
                                let stream = payload
                                    .get("stream")
                                    .and_then(serde_json::Value::as_str)
                                    .unwrap_or("stdout");
                                let lines = payload
                                    .get("lines")
                                    .and_then(serde_json::Value::as_u64)
                                    .unwrap_or(50)
                                    as u32;
                                let tail = job_watch::tail_log(
                                    &runner,
                                    &entry.profile,
                                    &plan_id,
                                    &job_id,
                                    stream,
                                    lines,
                                )?;
                                Ok(serde_json::json!({"ok": true, "logs": tail}))
                            }
                            "cancel" => {
                                // `confirmed: true` confirms the command the UI would show.
                                let confirmed = payload
                                    .get("confirmed")
                                    .and_then(serde_json::Value::as_bool)
                                    .unwrap_or(false);
                                let command = if confirmed {
                                    job_watch::cancel_command(&job_id)?
                                } else {
                                    String::new()
                                };
                                let cancelled = job_watch::cancel_job(
                                    &runner,
                                    &entry.profile,
                                    &plan_id,
                                    &job_id,
                                    &command,
                                )?;
                                Ok(serde_json::json!({"ok": true, "cancel": cancelled}))
                            }
                            "tail" => {
                                let plan =
                                    job_submit::load_saved_plan(&runner, &entry.profile, &plan_id)?;
                                let offset = payload
                                    .get("offset")
                                    .and_then(serde_json::Value::as_u64)
                                    .unwrap_or(0);
                                let tail = job_report::tail_predictions(
                                    &runner,
                                    &entry.profile,
                                    &plan.output_dir,
                                    offset,
                                    payload
                                        .get("max_bytes")
                                        .and_then(serde_json::Value::as_u64)
                                        .unwrap_or(65536),
                                )?;
                                Ok(serde_json::json!({"ok": true, "tail": tail}))
                            }
                            "metrics" => {
                                let plan =
                                    job_submit::load_saved_plan(&runner, &entry.profile, &plan_id)?;
                                let metrics = job_report::read_metrics(
                                    &runner,
                                    &entry.profile,
                                    &plan.output_dir,
                                )?;
                                Ok(serde_json::json!({"ok": true, "metrics": metrics}))
                            }
                            "history" => {
                                let limit = payload
                                    .get("limit")
                                    .and_then(serde_json::Value::as_u64)
                                    .unwrap_or(50) as u32;
                                let entries =
                                    job_history::list_run_history(&runner, &entry.profile, limit)?;
                                Ok(serde_json::json!({"ok": true, "history": entries}))
                            }
                            "import" => {
                                let plan =
                                    job_submit::load_saved_plan(&runner, &entry.profile, &plan_id)?;
                                let data_root = payload
                                    .get("data_root")
                                    .and_then(serde_json::Value::as_str)
                                    .map(str::to_string)
                                    .or_else(|| entry.profile.data_roots.first().cloned())
                                    .ok_or_else(|| {
                                        "The profile has no data root to import into.".to_string()
                                    })?;
                                let (root, store) =
                                    job_report::data_root_store(&entry.profile, &data_root)?;
                                let shown = job_report::import_command(
                                    &runner,
                                    &entry.profile,
                                    &plan_id,
                                    &plan.output_dir,
                                    &root,
                                    &store,
                                )?;
                                let imported = job_report::import_predictions_into(
                                    &runner,
                                    &entry.profile,
                                    &plan_id,
                                    &plan.output_dir,
                                    &root,
                                    &store,
                                    Some(&shown.command),
                                )?;
                                Ok(serde_json::json!({"ok": true, "imported": imported}))
                            }
                            other => Err(format!("Unknown watch action {other:?}.")),
                        }
                    })();
                    let document = match result {
                        Ok(value) => value,
                        Err(error) => serde_json::json!({"ok": false, "error": error}),
                    };
                    let _ = fs::write(
                        &probe.result,
                        serde_json::to_string_pretty(&document).unwrap_or_default(),
                    );
                });
            }

            // The same seam also runs one real folder scan for the Browse step.
            if let Some(request) = coperceive_desktop::test_seams::hpc_scan_probe_request() {
                std::thread::spawn(move || {
                    let result = (|| -> serde_json::Value {
                        let json = match fs::read_to_string(&request.profile) {
                            Ok(json) => json,
                            Err(error) => {
                                return serde_json::json!({"ok": false, "error": error.to_string()});
                            }
                        };
                        let entry: ServerEntry = match serde_json::from_str(&json) {
                            Ok(entry) => entry,
                            Err(error) => {
                                return serde_json::json!({"ok": false, "error": error.to_string()});
                            }
                        };
                        let target = match entry.ssh_target() {
                            Ok(target) => target,
                            Err(error) => {
                                return serde_json::json!({"ok": false, "error": error});
                            }
                        };
                        let scan_target = match coperceive_desktop::remote_scan::validate_target(
                            &entry.profile,
                            &request.root,
                            &request.path,
                        ) {
                            Ok(scan_target) => scan_target,
                            Err(error) => return serde_json::json!({"ok": false, "error": error}),
                        };
                        // The full depth-2 scan the e2e checks (see run_scan).
                        let limits = coperceive_desktop::remote_scan::ScanLimits::default();
                        match coperceive_desktop::remote_scan::run_scan(
                            &ssh_bin(),
                            &target,
                            &entry.profile.environment.coperceive_command,
                            &scan_target.root,
                            &scan_target.path,
                            limits,
                        ) {
                            Ok(document) => serde_json::json!({"ok": true, "scan": document}),
                            Err(error) => serde_json::json!({"ok": false, "error": error}),
                        }
                    })();
                    let _ = fs::write(
                        &request.result,
                        serde_json::to_string_pretty(&result).unwrap_or_default(),
                    );
                });
            }

            if let Some((profile_path, result_path)) =
                coperceive_desktop::test_seams::hpc_probe_request()
            {
                let app_version = coperceive_desktop::updater::app_version(&handle.package_info().version);
                std::thread::spawn(move || {
                    let result = match fs::read_to_string(&profile_path) {
                        Ok(json) => match serde_json::from_str::<ServerEntry>(&json) {
                            Ok(entry) => {
                                let report = detect::detect_server(
                                    &entry,
                                    &DetectOptions {
                                        ssh_bin: ssh_bin(),
                                        app_version: app_version.clone(),
                                    },
                                );
                                serde_json::json!({"ok": true, "report": report})
                            }
                            Err(error) => {
                                serde_json::json!({"ok": false, "error": error.to_string()})
                            }
                        },
                        Err(error) => serde_json::json!({"ok": false, "error": error.to_string()}),
                    };
                    let _ = fs::write(
                        &result_path,
                        serde_json::to_string_pretty(&result).unwrap_or_default(),
                    );
                });
            }

            if let Some((server_path, result_path)) =
                coperceive_desktop::test_seams::hpc_share_probe_request()
            {
                std::thread::spawn(move || {
                    let result = (|| -> Result<serde_json::Value, String> {
                        let json = fs::read_to_string(&server_path).map_err(|error| {
                            format!("Could not read the server fixture: {error}")
                        })?;
                        let entry: ServerEntry = serde_json::from_str(&json)
                            .map_err(|error| format!("Server fixture is not valid: {error}"))?;
                        let exported = server_profiles::export_lab_profile(&entry, &[])?;
                        let identity = server_profiles::LabImportIdentity {
                            ssh_alias: "student-cluster".to_string(),
                            user: "sam".to_string(),
                            home: "/home/sam".to_string(),
                            scratch: "/scratch/$USER/$SLURM_JOB_ID".to_string(),
                        };
                        let imported =
                            server_profiles::prepare_lab_import(&exported, &identity)?;
                        let rendered = serde_json::to_string(&imported).unwrap_or_default();
                        if rendered.contains("alice") || rendered.contains("bob") {
                            return Err(
                                "The imported profile still contains the shared file's user name."
                                    .to_string(),
                            );
                        }
                        Ok(serde_json::json!({
                            "ok": true,
                            "ssh_alias": imported.profile.ssh_alias,
                            "scratch_template": imported.profile.scratch_template,
                            "command": imported.profile.environment.coperceive_command,
                            "data_roots": imported.profile.data_roots,
                            "has_admin_name": false,
                        }))
                    })();
                    let payload = match result {
                        Ok(value) => value,
                        Err(error) => serde_json::json!({"ok": false, "error": error}),
                    };
                    let _ = fs::write(
                        &result_path,
                        serde_json::to_string_pretty(&payload).unwrap_or_default(),
                    );
                });
            }

            // Test-only cluster-dataset flow: call the same Tauri commands the
            // Dataset view invokes, in the listed order, against the fake cluster.
            if let Some(probe) = coperceive_desktop::test_seams::dataset_flow_probe_request() {
                let handle = handle.clone();
                std::thread::spawn(move || {
                    let document = match run_dataset_flow_probe(&handle, &probe.request) {
                        Ok(value) => value,
                        Err(error) => serde_json::json!({"ok": false, "error": error}),
                    };
                    let _ = fs::write(
                        &probe.result,
                        serde_json::to_string_pretty(&document).unwrap_or_default(),
                    );
                });
            }

            // Test-only server save/reload/edit round trip for the HPC e2e. Uses
            // COPERCEIVE_STATE_DIR (set by the harness) so the real store is untouched.
            if let Some(probe) =
                coperceive_desktop::test_seams::hpc_server_save_probe_request()
            {
                let app_version = coperceive_desktop::updater::app_version(&handle.package_info().version);
                std::thread::spawn(move || {
                    let result = (|| -> Result<serde_json::Value, String> {
                        let json = fs::read_to_string(&probe.server)
                            .map_err(|error| format!("Could not read the server fixture: {error}"))?;
                        let mut entry: ServerEntry = serde_json::from_str(&json)
                            .map_err(|error| format!("Server fixture is not valid: {error}"))?;
                        entry.id = String::new();
                        let mut typed_interpreter = None;
                        let mut detected_scheduler = None;
                        let mut detected_time_limit = None;
                        let mut detected_command: Vec<String> = Vec::new();
                        if let Some(interpreter) = &probe.typed_interpreter {
                            // E2E-only minimal projection of the web's
                            // applyDiscovery (the source of truth). It reproduces
                            // the order "type interpreter, then detected
                            // settings" for this fixture: detection now supplies
                            // the exact coperceive argv when it succeeded through
                            // that interpreter, so the seam only applies the
                            // detected scheduler/partition/walltime and command.
                            entry.profile.environment.interpreter = Some(interpreter.clone());
                            typed_interpreter = Some(interpreter.clone());
                            let report = detect::detect_server(
                                &entry,
                                &DetectOptions {
                                    ssh_bin: ssh_bin(),
                                    app_version: app_version.clone(),
                                },
                            );
                            detected_scheduler = Some(report.scheduler);
                            entry.profile.scheduler = report.scheduler;
                            let up = report
                                .partitions
                                .iter()
                                .find(|partition| partition.state.as_deref() != Some("down"))
                                .or_else(|| report.partitions.first());
                            if entry.profile.defaults.partition.is_none() {
                                entry.profile.defaults.partition =
                                    up.map(|partition| partition.name.clone());
                            }
                            if entry.profile.defaults.time_limit.is_none() {
                                detected_time_limit = up
                                    .and_then(|partition| partition.max_time.as_deref())
                                    .map(str::trim)
                                    .filter(|text| {
                                        !text.is_empty()
                                            && !["infinite", "unlimited", "unknown", "n/a"]
                                                .iter()
                                                .any(|word| text.eq_ignore_ascii_case(word))
                                    })
                                    .map(str::to_string);
                                entry.profile.defaults.time_limit = detected_time_limit.clone();
                            }
                            entry.profile.environment.coperceive_command =
                                report.environment.coperceive_command.clone();
                            detected_command =
                                entry.profile.environment.coperceive_command.clone();
                        }
                        let mut servers = server_profiles::load_servers();
                        let saved = server_profiles::upsert_server(&mut servers, entry)?;
                        let listed = server_profiles::load_servers();
                        let listed_ids: Vec<String> =
                            listed.iter().map(|item| item.id.clone()).collect();
                        let mut edited = listed
                            .iter()
                            .find(|item| item.id == saved.id)
                            .cloned()
                            .ok_or_else(|| "Saved server is missing after reload.".to_string())?;
                        edited.profile.name = format!("{} (edited)", edited.profile.name);
                        edited.profile.defaults.cpus_per_task = Some(8);
                        let mut servers = server_profiles::load_servers();
                        let edited_saved = server_profiles::upsert_server(&mut servers, edited)?;
                        let after = server_profiles::load_servers();
                        let persisted = after
                            .iter()
                            .find(|item| item.id == saved.id)
                            .cloned()
                            .ok_or_else(|| "Edited server is missing after reload.".to_string())?;
                        Ok(serde_json::json!({
                            "ok": true,
                            "saved_id": saved.id,
                            "listed_ids": listed_ids,
                            "listed_before_edit": listed.iter().any(|item| item.id == saved.id),
                            "edited_name": edited_saved.profile.name,
                            "persisted_name": persisted.profile.name,
                            "persisted_cpus": persisted.profile.defaults.cpus_per_task,
                            "typed_interpreter": typed_interpreter,
                            "detected_scheduler": detected_scheduler,
                            "detected_time_limit": detected_time_limit,
                            "detected_command": detected_command,
                            "persisted_time_limit": persisted.profile.defaults.time_limit,
                            "persisted_command": persisted.profile.environment.coperceive_command,
                            "store_path": server_profiles::servers_file_path().display().to_string(),
                        }))
                    })();
                    let document = match result {
                        Ok(value) => value,
                        Err(error) => serde_json::json!({"ok": false, "error": error}),
                    };
                    let _ = fs::write(
                        &probe.result,
                        serde_json::to_string_pretty(&document).unwrap_or_default(),
                    );
                });
            }

            // 1. Start loopback desktop controller in test mode only
            if coperceive_desktop::controller::controller_enabled(
                coperceive_desktop::test_seams::test_env_active(),
            ) {
                match start_desktop_controller(handle.clone(), state.clone()) {
                    Ok(port) => {
                        if let Ok(mut lock) = state.ctrl_port.lock() {
                            *lock = Some(port);
                        }
                        println!("[desktop-ctrl] Loopback controller listening on port {}", port);
                        let _ = std::io::Write::flush(&mut std::io::stdout());
                    }
                    Err(e) => {
                        eprintln!("[desktop-ctrl] Failed to start loopback controller: {}", e);
                        let _ = std::io::Write::flush(&mut std::io::stderr());
                    }
                }
            }

            // Shared links. The plugin has read the program's argument by now (Windows and
            // Linux start the app with the link); macOS sends an event, also for the link
            // that started the app. Both end in `receive_view_links`.
            {
                use tauri_plugin_deep_link::DeepLinkExt;
                let links = app.deep_link();
                if let Ok(Some(urls)) = links.get_current() {
                    let texts: Vec<&str> = urls.iter().map(|url| url.as_str()).collect();
                    receive_view_links(&handle, &texts);
                }
                let link_handle = handle.clone();
                links.on_open_url(move |event| {
                    let urls = event.urls();
                    let texts: Vec<&str> = urls.iter().map(|url| url.as_str()).collect();
                    receive_view_links(&link_handle, &texts);
                });
            }

            let persistent = state::load_state();

            // 2. Set native application menu
            if let Ok(menu) = build_app_menu(&handle, &persistent.recent_roots) {
                let _ = app.set_menu(menu);
            }

            #[cfg(not(target_os = "macos"))]
            if let Some(main) = app.get_webview_window("main") {
                let _ = main.set_decorations(true);
                let _ = main.set_title("Coperceive");
            }

            // 3. Auto-connect on launch if data root exists and is valid.
            // A restored session must also name a scene that is still in this
            // library; otherwise fall back to the Library window instead of
            // opening a viewer that would show "scene not found".
            let env_auto_root = std::env::var("COPERCEIVE_AUTOCONNECT_ROOT")
                .or_else(|_| std::env::var("COPERCEIVE_DESKTOP_AUTOCONNECT_ROOT"))
                .ok();
            // A shared link decides what opens: the last session is not reopened over it,
            // and the Library stays in front for what the link's scene needs.
            let (auto_root, from_saved_state) = match env_auto_root {
                Some(root) => (Some(root), false),
                None if persistent.reopen_last_session && !state.view_link.arrived() => {
                    (persistent.last_data_root.clone(), true)
                }
                None => (None, false),
            };

            if let Some(root_str) = auto_root {
                let root_path = PathBuf::from(&root_str);
                let restored_scene_ok = !from_saved_state
                    || persistent
                        .last_scene_id
                        .as_deref()
                        .map_or(true, |scene| state::restored_scene_exists(&root_path, scene));
                if !restored_scene_ok {
                    eprintln!(
                        "[auto-connect] the last scene is gone from {}; opening the Library",
                        root_path.display()
                    );
                    state::mutate_state(|cleared| {
                        cleared.last_scene_id = None;
                        cleared.last_sample_index = None;
                        cleared.last_timestamp_us = None;
                        cleared._legacy_timestamp_ns = None;
                    });
                    if let Some(main) = app.get_webview_window("main") {
                        show_main_window(&main);
                    }
                } else if state::validate_dataset_root(&root_path).is_ok() {
                    let h = handle.clone();
                    let st = state.clone();
                    set_auto_connect_state(
                        &handle,
                        &state,
                        "validating_root_ok",
                        serde_json::json!({
                            "root": root_str,
                            "from_saved_state": from_saved_state,
                        }),
                    );
                    std::thread::spawn(move || {
                        std::thread::sleep(Duration::from_millis(300));
                        // macOS hands the link that started the app over after setup.
                        if from_saved_state && st.view_link.arrived() {
                            set_auto_connect_state(&h, &st, "idle", serde_json::json!({}));
                            return;
                        }
                        tauri::async_runtime::block_on(async move {
                            match start_local_session_inner(&h, &st, root_str, true, None).await {
                                Ok(payload) => {
                                    println!("[auto-connect] Successfully connected: origin={}", payload.origin);
                                    let _ = std::io::Write::flush(&mut std::io::stdout());
                                }
                                Err(err) => {
                                    set_auto_connect_state(
                                        &h,
                                        &st,
                                        "error",
                                        serde_json::json!({ "stage": "start_local_session_inner", "error": err }),
                                    );
                                    eprintln!("[auto-connect] Error connecting to last root: {err}");
                                    let _ = std::io::Write::flush(&mut std::io::stderr());
                                    if let Some(main) = h.get_webview_window("main") {
                                        show_main_window(&main);
                                    }
                                }
                            }
                        });
                    });
                } else {
                    set_auto_connect_state(
                        &handle,
                        &state,
                        "invalid_root",
                        serde_json::json!({ "root": root_str }),
                    );
                    if let Some(main) = app.get_webview_window("main") {
                        show_main_window(&main);
                    }
                    write_test_marker_file(&state, None);
                }
            } else {
                if let Some(main) = app.get_webview_window("main") {
                    show_main_window(&main);
                }
                write_test_marker_file(&state, None);
            }

            Ok(())
        })
        .on_menu_event(move |app, event| {
            let id = event.id().as_ref();
            match id {
                "quit" => {
                    app.exit(0);
                }
                "settings" => {
                    if let Some(v) = app.get_webview_window("viewer") {
                        let _ = v.eval("const s = document.querySelector('details.settings'); if (s) s.open = !s.open;");
                    }
                }
                "open_dataset" => {
                    let handle = app.clone();
                    let st = state_for_menu.clone();
                    tauri::async_runtime::spawn(async move {
                        trigger_open_dataset_dialog(&handle, &st).await;
                    });
                }
                "open_hpc_dataset" => {
                    use tauri::Emitter;
                    if let Some(main) = app.get_webview_window("main") {
                        let _ = main.emit("navigate-hpc-workspace", ());
                        show_main_window(&main);
                        let _ = main.set_focus();
                    }
                }
                "view_library" => {
                    use tauri::Emitter;
                    if let Some(main) = app.get_webview_window("main") {
                        let _ = main.emit("navigate-library", ());
                        show_main_window(&main);
                        let _ = main.set_focus();
                    }
                }
                "view_get_data" => {
                    use tauri::Emitter;
                    if let Some(main) = app.get_webview_window("main") {
                        let _ = main.emit("navigate-get-data", ());
                        show_main_window(&main);
                        let _ = main.set_focus();
                    }
                }
                "view_open_folder" => {
                    use tauri::Emitter;
                    if let Some(main) = app.get_webview_window("main") {
                        let _ = main.emit("navigate-open-folder", ());
                        show_main_window(&main);
                        let _ = main.set_focus();
                    }
                }
                "view_hpc_workspace" => {
                    use tauri::Emitter;
                    if let Some(main) = app.get_webview_window("main") {
                        let _ = main.emit("navigate-hpc-workspace", ());
                        show_main_window(&main);
                        let _ = main.set_focus();
                    }
                }
                "toggle_sidebar" => {
                    use tauri::Emitter;
                    if let Some(main) = app.get_webview_window("main") {
                        let _ = main.emit("toggle-sidebar", ());
                    }
                }
                "import_folder" => {
                    use tauri::Emitter;
                    if let Some(main) = app.get_webview_window("main") {
                        let _ = main.emit("import-request", ());
                    }
                }
                "get_data" => {
                    use tauri::Emitter;
                    if let Some(main) = app.get_webview_window("main") {
                        let _ = main.emit("navigate-get-data", ());
                        // The main window is hidden while a viewer is open.
                        show_main_window(&main);
                        let _ = main.set_focus();
                    }
                }
                "check_updates" => {
                    use tauri::Emitter;
                    if let Some(main) = app.get_webview_window("main") {
                        let _ = main.emit("check-updates", ());
                    }
                    if let Some(v) = app.get_webview_window("viewer") {
                        let _ = v.emit("check-updates", ());
                    }
                }
                id if id.starts_with("recent_") => {
                    if let Ok(idx) = id.trim_start_matches("recent_").parse::<usize>() {
                        let persistent = state::load_state();
                        if let Some(path_str) = persistent.recent_roots.get(idx) {
                            let path = PathBuf::from(path_str);
                            let handle = app.clone();
                            let st = state_for_menu.clone();
                            tauri::async_runtime::spawn(async move {
                                let _ = switch_data_root(&handle, &st, path).await;
                            });
                        }
                    }
                }
                "viewpoint_orbit" => {
                    if let Some(v) = app.get_webview_window("viewer") {
                        let _ = v.eval("if (window.__COPERCEIVE_SET_VIEWPOINT__) window.__COPERCEIVE_SET_VIEWPOINT__('orbit');");
                    }
                }
                "viewpoint_chase" => {
                    if let Some(v) = app.get_webview_window("viewer") {
                        let _ = v.eval("if (window.__COPERCEIVE_SET_VIEWPOINT__) window.__COPERCEIVE_SET_VIEWPOINT__('chase');");
                    }
                }
                "viewpoint_drone" => {
                    if let Some(v) = app.get_webview_window("viewer") {
                        let _ = v.eval("if (window.__COPERCEIVE_SET_VIEWPOINT__) window.__COPERCEIVE_SET_VIEWPOINT__('drone');");
                    }
                }
                "viewpoint_bird" => {
                    if let Some(v) = app.get_webview_window("viewer") {
                        let _ = v.eval("if (window.__COPERCEIVE_SET_VIEWPOINT__) window.__COPERCEIVE_SET_VIEWPOINT__('bird');");
                    }
                }
                "toggle_fullscreen" => {
                    if let Some(v) = app.get_webview_window("viewer") {
                        let _ = v.eval("if (window.__COPERCEIVE_TOGGLE_FULLSCREEN__) window.__COPERCEIVE_TOGGLE_FULLSCREEN__();");
                    }
                }
                "toggle_theme" => {
                    if let Some(v) = app.get_webview_window("viewer") {
                        let _ = v.eval("if (window.__COPERCEIVE_TOGGLE_THEME__) window.__COPERCEIVE_TOGGLE_THEME__();");
                    }
                }
                "playback_toggle" => {
                    if let Some(v) = app.get_webview_window("viewer") {
                        let _ = v.eval("if (window.__COPERCEIVE_PLAYBACK__) window.__COPERCEIVE_PLAYBACK__('toggle');");
                    }
                }
                "playback_step_forward" => {
                    if let Some(v) = app.get_webview_window("viewer") {
                        let _ = v.eval("if (window.__COPERCEIVE_PLAYBACK__) window.__COPERCEIVE_PLAYBACK__('step_forward');");
                    }
                }
                "playback_step_backward" => {
                    if let Some(v) = app.get_webview_window("viewer") {
                        let _ = v.eval("if (window.__COPERCEIVE_PLAYBACK__) window.__COPERCEIVE_PLAYBACK__('step_backward');");
                    }
                }
                "playback_speed_05" => {
                    if let Some(v) = app.get_webview_window("viewer") {
                        let _ = v.eval("if (window.__COPERCEIVE_PLAYBACK__) window.__COPERCEIVE_PLAYBACK__('speed', 0.5);");
                    }
                }
                "playback_speed_10" => {
                    if let Some(v) = app.get_webview_window("viewer") {
                        let _ = v.eval("if (window.__COPERCEIVE_PLAYBACK__) window.__COPERCEIVE_PLAYBACK__('speed', 1.0);");
                    }
                }
                "playback_speed_20" => {
                    if let Some(v) = app.get_webview_window("viewer") {
                        let _ = v.eval("if (window.__COPERCEIVE_PLAYBACK__) window.__COPERCEIVE_PLAYBACK__('speed', 2.0);");
                    }
                }
                "help_logs" => {
                    if let Some(home) = std::env::var_os("HOME") {
                        let log_dir = PathBuf::from(home).join("Library").join("Logs").join("Coperceive");
                        let _ = std::fs::create_dir_all(&log_dir);
                        let _ = coperceive_desktop::platform::console_command("open").arg(&log_dir).spawn();
                    }
                }
                "help_share_diagnostics" => {
                    if let Some(viewer) = app.get_webview_window("viewer") {
                        let _ = viewer.eval("window.dispatchEvent(new CustomEvent('coperceive-open-diagnostics'))");
                    }
                }
                "open_demo" => {
                    use tauri::Emitter;
                    if let Some(main) = app.get_webview_window("main") {
                        let _ = main.unminimize();
                        show_main_window(&main);
                        let _ = main.set_focus();
                        let _ = main.emit("coperceive-open-demo", ());
                    }
                }
                "help_diagnostics" => {
                    copy_diagnostics_to_clipboard(app, &state_for_menu);
                }
                "help_docs" => {
                    let _ = coperceive_desktop::platform::console_command("open")
                        .arg("https://github.com/adarsh-nl/coperceive#readme")
                        .spawn();
                }
                "help_repo" => {
                    let _ = coperceive_desktop::platform::console_command("open")
                        .arg("https://github.com/adarsh-nl/coperceive")
                        .spawn();
                }
                "help_issue" => {
                    let _ = coperceive_desktop::platform::console_command("open")
                        .arg("https://github.com/adarsh-nl/coperceive/issues")
                        .spawn();
                }
                _ => {}
            }
        })
        .on_window_event(move |window, event| {
            match event {
                tauri::WindowEvent::DragDrop(tauri::DragDropEvent::Drop { paths, .. }) => {
                    if let Some(path) = paths.first() {
                        let handle = window.app_handle().clone();
                        let st = state_for_dnd.clone();
                        let p = path.clone();
                        tauri::async_runtime::spawn(async move {
                            let _ = switch_data_root(&handle, &st, p).await;
                        });
                    }
                }
                tauri::WindowEvent::Resized(size) => {
                    if window.label() == "viewer" {
                        let scale = window.scale_factor().unwrap_or(1.0).max(0.1);
                        let logical_size: tauri::LogicalSize<f64> = size.to_logical(scale);
                        let mon = window.current_monitor().ok().flatten();
                        let mon_name = mon.as_ref().and_then(|m| m.name().cloned());
                        let is_max = window.is_maximized().unwrap_or(false);

                        state::mutate_state(|persistent| {
                            let ws = persistent.window_state.get_or_insert_with(|| state::WindowState {
                                width: logical_size.width,
                                height: logical_size.height,
                                x: 0.0,
                                y: 0.0,
                                is_maximized: is_max,
                                monitor: mon_name.clone(),
                                scale_factor: Some(scale),
                            });
                            if !is_max {
                                ws.width = logical_size.width;
                                ws.height = logical_size.height;
                            }
                            ws.is_maximized = is_max;
                            if mon_name.is_some() {
                                ws.monitor = mon_name;
                            }
                            ws.scale_factor = Some(scale);
                        });
                    }
                }
                tauri::WindowEvent::Moved(pos) => {
                    if window.label() == "viewer" {
                        let scale = window.scale_factor().unwrap_or(1.0).max(0.1);
                        let logical_pos: tauri::LogicalPosition<f64> = pos.to_logical(scale);
                        let mon = window.current_monitor().ok().flatten();
                        let mon_name = mon.as_ref().and_then(|m| m.name().cloned());
                        let is_max = window.is_maximized().unwrap_or(false);

                        state::mutate_state(|persistent| {
                            let ws = persistent.window_state.get_or_insert_with(|| state::WindowState {
                                width: 1400.0,
                                height: 900.0,
                                x: logical_pos.x,
                                y: logical_pos.y,
                                is_maximized: is_max,
                                monitor: mon_name.clone(),
                                scale_factor: Some(scale),
                            });
                            if !is_max {
                                ws.x = logical_pos.x;
                                ws.y = logical_pos.y;
                            }
                            ws.is_maximized = is_max;
                            if mon_name.is_some() {
                                ws.monitor = mon_name;
                            }
                            ws.scale_factor = Some(scale);
                        });
                    }
                }
                tauri::WindowEvent::ScaleFactorChanged { scale_factor, new_inner_size, .. } => {
                    if window.label() == "viewer" {
                        let scale = if *scale_factor > 0.0 { *scale_factor } else { 1.0 };
                        let logical_size: tauri::LogicalSize<f64> = new_inner_size.to_logical(scale);
                        let mon = window.current_monitor().ok().flatten();
                        let mon_name = mon.as_ref().and_then(|m| m.name().cloned());
                        let is_max = window.is_maximized().unwrap_or(false);

                        state::mutate_state(|persistent| {
                            if let Some(ref mut ws) = persistent.window_state {
                                if !is_max {
                                    ws.width = logical_size.width;
                                    ws.height = logical_size.height;
                                }
                                ws.scale_factor = Some(scale);
                                if mon_name.is_some() {
                                    ws.monitor = mon_name;
                                }
                            }
                        });
                    }
                }
                tauri::WindowEvent::CloseRequested { .. } => {
                    use tauri::Manager;
                    let label = window.label().to_string();
                    if label == "viewer" {
                        if state_for_window.replacing_viewer.load(Ordering::SeqCst) {
                            let _ = window.destroy();
                        } else {
                            if let Some(delay) =
                                coperceive_desktop::test_seams::viewer_close_delay()
                            {
                                std::thread::sleep(delay);
                            }
                            if let Ok(mut lock) = state_for_window.sidecar.lock() {
                                if let Some(mut s) = lock.take() {
                                    let _ = s.stop();
                                }
                            }
                            let _ = window.destroy();
                        }
                    } else if label == "main" {
                        state::flush_on_exit(state::EXIT_FLUSH_TIMEOUT);
                        if let Ok(mut lock) = state_for_window.sidecar.lock() {
                            if let Some(mut s) = lock.take() {
                                let _ = s.stop();
                            }
                        }
                        window.app_handle().exit(0);
                    }
                }
                tauri::WindowEvent::Destroyed => {
                    use tauri::{Emitter, Manager};
                    let label = window.label().to_string();
                    if label == "viewer" {
                        // The jobs indicator shows whether a dataset's viewer is open.
                        let _ = window.app_handle().emit("viewer-closed", ());
                        if !state_for_window.replacing_viewer.load(Ordering::SeqCst) {
                            if let Ok(mut lock) = state_for_window.sidecar.lock() {
                                if let Some(mut s) = lock.take() {
                                    let _ = s.stop();
                                }
                            }
                            if window.app_handle().get_webview_window("viewer").is_none() {
                                if let Some(main) = window.app_handle().get_webview_window("main") {
                                    show_main_window(&main);
                                    let _ = main.set_focus();
                                }
                            }
                        }
                    } else if label == "main" {
                        if let Ok(mut lock) = state_for_window.sidecar.lock() {
                            if let Some(mut s) = lock.take() {
                                let _ = s.stop();
                            }
                        }
                    }
                }
                _ => {}
            }
        });

    let mut context = tauri::generate_context!();
    if coperceive_desktop::test_seams::test_env_active() {
        if let Some(updater_cfg) = context.config_mut().plugins.0.get_mut("updater") {
            if let Some(map) = updater_cfg.as_object_mut() {
                map.insert(
                    "dangerousInsecureTransportProtocol".to_string(),
                    serde_json::Value::Bool(true),
                );
            }
        }
    }

    let app = match builder.build(context) {
        Ok(app) => app,
        Err(err) => {
            let msg = format!("Failed to initialize Coperceive application: {err}");
            handle_fatal_error(&msg);
            std::process::exit(101);
        }
    };

    app.run(move |_app_handle, event| {
        match event {
            tauri::RunEvent::ExitRequested { .. } | tauri::RunEvent::Exit => {
                state::flush_on_exit(state::EXIT_FLUSH_TIMEOUT);
                coperceive_desktop::diagnostics::clean_exit();
                if let Ok(mut lock) = state_for_exit.sidecar.lock() {
                    if let Some(mut s) = lock.take() {
                        let _ = s.stop();
                    }
                }
            }
            _ => {}
        }
    });
}

#[cfg(test)]
mod view_query_tests {
    use super::{checked_view_query, VIEW_QUERY_MAX_BYTES};

    fn checked(query: &str) -> Option<String> {
        checked_view_query(Some(query.to_string()))
    }

    #[test]
    fn a_percent_encoded_place_passes_unchanged() {
        let place = "scene=Town03-000&time_us=200000&predictions=run-a&output=vehicle%7Cfused&compare=run_b.2~x";
        assert_eq!(checked(place).as_deref(), Some(place));
        assert_eq!(checked("time_us=0").as_deref(), Some("time_us=0"));
        assert_eq!(
            checked("scene=%E5%9C%BA%E6%99%AF").as_deref(),
            Some("scene=%E5%9C%BA%E6%99%AF")
        );
    }

    #[test]
    fn nothing_and_anything_that_could_leave_the_query_is_ignored() {
        assert_eq!(checked_view_query(None), None);
        assert_eq!(checked(""), None);
        for query in [
            "time_us=5#/connect",
            "time_us=5?x=1",
            "scene=a/b",
            "scene=a\\b",
            "scene=a b",
            "scene=a+b",
            "scene=\"a\"",
            "scene='a'",
            "scene=a;b",
            "scene=<script>",
            "scene=$(id)",
            "scene=`id`",
            "scene=-x,y",
            "scene=a\nb",
            "scene=a\0b",
            "scene=sc\u{e8}ne",
            "scene=\u{573a}",
            "javascript:alert(1)",
            "time_us=5&next=http://example.invalid/",
        ] {
            assert_eq!(checked(query), None, "{query:?}");
        }
    }

    #[test]
    fn a_leading_dash_is_plain_text_and_an_over_long_query_is_ignored() {
        assert_eq!(
            checked("scene=-rf&predictions=--help").as_deref(),
            Some("scene=-rf&predictions=--help")
        );
        let fits = format!("scene={}", "a".repeat(VIEW_QUERY_MAX_BYTES - 6));
        assert_eq!(checked(&fits).as_deref(), Some(fits.as_str()));
        let over = format!("scene={}", "a".repeat(VIEW_QUERY_MAX_BYTES - 5));
        assert_eq!(checked(&over), None);
    }
}

#[cfg(test)]
mod show_window_tests {
    use super::wait_until_window_visible;
    use std::time::Duration;

    #[test]
    fn wait_until_window_visible_succeeds_after_async_show() {
        let mut checks = 0usize;
        let visible = wait_until_window_visible(
            || {
                checks += 1;
                checks >= 3
            },
            5,
            Duration::from_millis(1),
        );
        assert!(visible);
        assert_eq!(checks, 3);
    }

    #[test]
    fn wait_until_window_visible_returns_false_when_never_shown() {
        let mut checks = 0usize;
        let visible = wait_until_window_visible(
            || {
                checks += 1;
                false
            },
            3,
            Duration::from_millis(1),
        );
        assert!(!visible);
        assert_eq!(checks, 4);
    }
}


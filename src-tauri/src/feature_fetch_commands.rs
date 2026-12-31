// SPDX-License-Identifier: Apache-2.0
//! "Fetch feature maps…" between the two windows. The viewer window may ask for a scene's
//! maps and read how its request stands (`viewer_bridge`); the plan, the confirmed copy and
//! the way back are commands of the main window. `coperceive_desktop::feature_fetch` decides
//! and checks everything.

use std::path::PathBuf;
use std::sync::Arc;

use tauri::{Emitter, Manager};

use coperceive_desktop::feature_fetch::{self, FetchPlan, Standing};
use coperceive_desktop::run_predictions::{check_stream_root, run_bytes_bounded};
use coperceive_desktop::server_profiles::ServerEntry;
use coperceive_desktop::ssh::build_ssh_command_for;

use crate::{find_server_entry, raise_main_window, ssh_bin, stream_predictions_dir, stream_session_key, AppState};

/// Where the open run came from: its server, its store there and the runs' folder here.
struct Origin {
    entry: ServerEntry,
    store: String,
    local_root: PathBuf,
}

/// The run's origin; `None` when the viewer does not show a cluster dataset now.
fn known_origin(state: &AppState, run_id: &str) -> Option<Result<Origin, String>> {
    let open = state.stream_dataset.lock().ok().and_then(|held| held.clone());
    let served = state.stream_key.lock().ok().and_then(|held| held.clone());
    open.filter(|(profile, cache, raw)| served == Some(stream_session_key(profile, cache, raw)))
        .map(|dataset| origin_in(dataset, run_id))
}

fn origin(state: &AppState, run_id: &str) -> Result<Origin, String> {
    known_origin(state, run_id).unwrap_or_else(|| {
        Err("No run of a cluster is open. Choose Open predictions for the run, then fetch the maps.".to_string())
    })
}

fn origin_in(
    (profile_id, cache, raw_root): (String, String, String),
    run_id: &str,
) -> Result<Origin, String> {
    let entry = find_server_entry(&profile_id)?;
    let local_root = stream_predictions_dir(&stream_session_key(&profile_id, &cache, &raw_root));
    let store = feature_fetch::recalled_store(&local_root, run_id)?;
    let store = check_stream_root(&entry.profile, &store, "prediction store")
        .map_err(|why| format!("{why} Check the folders of this server's profile, then try again."))?;
    Ok(Origin { entry, store, local_root })
}

fn planned(state: &AppState, run_id: &str, scene_id: &str) -> Result<(Origin, FetchPlan), String> {
    let origin = origin(state, run_id)?;
    let plan = feature_fetch::plan(&origin.local_root, &origin.store, run_id, scene_id)?;
    Ok((origin, plan))
}

async fn blocking<R: Send + 'static>(
    work: impl FnOnce() -> Result<R, String> + Send + 'static,
) -> Result<R, String> {
    tauri::async_runtime::spawn_blocking(work)
        .await
        .map_err(|error| format!("The feature maps task could not finish: {error}. Try again."))?
}

/// What the viewer's block shows: how the scene's fetch stands, and whether one is possible.
pub fn standing(state: &AppState, run_id: &str, scene_id: &str) -> Standing {
    let origin = known_origin(state, run_id).map(|origin| origin.map(|_| ()));
    state.feature_fetch.standing(run_id, scene_id, origin)
}

/// The viewer's request: shows the main window, where the question is put. Runs nothing on
/// the cluster, and a scene that cannot be fetched is refused here, in the viewer.
pub fn ask_in_main_window(
    app: &tauri::AppHandle,
    state: &AppState,
    run_id: &str,
    scene_id: &str,
) -> Result<(), String> {
    planned(state, run_id, scene_id)?;
    let main = app
        .get_webview_window("main")
        .ok_or("The main window is not open, so the fetch cannot be confirmed. Restart Coperceive.")?;
    state.feature_fetch.ask(run_id, scene_id)?;
    // Opening a run hides the main window. On macOS a minimized window does not count as
    // visible either; it is not hidden.
    let minimized = cfg!(target_os = "macos") && main.is_minimized().unwrap_or(false);
    let shown = main.is_visible().unwrap_or(true) || minimized;
    // Noted before the window is shown, so that whatever else shows it meanwhile can undo it.
    state.feature_fetch.main_comes_forward(!shown);
    raise_main_window(&main);
    let asked = serde_json::json!({ "run_id": run_id, "scene_id": scene_id });
    main.emit_to("main", "fetch-feature-maps", asked).map_err(|error| {
        state.feature_fetch.main_goes_back(); // no question, so no answer that hides it
        format!("The main window could not be asked: {error}. Try again.")
    })
}

/// The question is answered: the viewer comes back to the front, and the main window is hidden
/// again when it was before and nothing else has shown it since. Without a viewer the main
/// window stays: it is the only one left.
fn show_viewer(app: &tauri::AppHandle, state: &AppState) {
    let hide_main = state.feature_fetch.main_goes_back();
    if let Some(viewer) = app.get_webview_window("viewer") {
        let shown = viewer.show().is_ok();
        let _ = viewer.set_focus();
        if let Some(main) = app.get_webview_window("main").filter(|_| shown && hide_main) {
            let _ = main.hide();
        }
    }
}

/// The plan the dialog shows, with the server's name. Contacts nothing.
#[derive(serde::Serialize)]
pub struct ShownPlan {
    server_name: String,
    #[serde(flatten)]
    plan: FetchPlan,
}

#[tauri::command]
pub async fn feature_fetch_plan(
    state: tauri::State<'_, Arc<AppState>>,
    run_id: String,
    scene_id: String,
) -> Result<ShownPlan, String> {
    let app_state = Arc::clone(state.inner());
    blocking(move || {
        let (origin, plan) = planned(&app_state, &run_id, &scene_id)?;
        Ok(ShownPlan { server_name: origin.entry.profile.name, plan })
    })
    .await
}

/// Runs the confirmed command once. How it ended is kept for the viewer's block, which is
/// where the user is by then.
#[tauri::command]
pub async fn feature_fetch_run(
    app: tauri::AppHandle,
    state: tauri::State<'_, Arc<AppState>>,
    run_id: String,
    scene_id: String,
    command: String,
) -> Result<(), String> {
    let app_state = Arc::clone(state.inner());
    app_state.feature_fetch.start(&run_id, &scene_id)?;
    show_viewer(&app, &app_state);
    let copy = {
        let (app_state, run_id, scene_id) = (Arc::clone(&app_state), run_id.clone(), scene_id.clone());
        blocking(move || {
            let origin = origin(&app_state, &run_id)?;
            let target = origin.entry.ssh_target()?;
            let ssh = ssh_bin();
            let run = |remote: &str, timeout, limit| {
                run_bytes_bounded(&ssh, &build_ssh_command_for(&target, remote), timeout, limit)
            };
            feature_fetch::fetch(&run, &origin.local_root, &origin.store, &run_id, &scene_id, &command)
        })
        .await
    };
    app_state.feature_fetch.end(&run_id, &scene_id, copy.map(|_| ()));
    Ok(())
}

/// The dialog was cancelled (no message), or could not be shown (why).
#[tauri::command]
pub fn feature_fetch_dismiss(
    app: tauri::AppHandle,
    state: tauri::State<'_, Arc<AppState>>,
    run_id: String,
    scene_id: String,
    message: String,
) {
    state.feature_fetch.dismiss(&run_id, &scene_id, &message);
    if message.is_empty() {
        show_viewer(&app, &state);
    } else {
        // The question could not be put: the user goes on in the main window, which stays.
        state.feature_fetch.main_goes_back();
    }
}

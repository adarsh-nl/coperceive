// SPDX-License-Identifier: Apache-2.0
//! The "Bring your own model" commands of the run screen: the registrations of a server and the
//! clone and the build the user confirmed. `coperceive_desktop::model_code_run` decides and
//! checks everything; these read the server and the saved list, and pass lines on.

use std::sync::Arc;
use std::time::Instant;

use tauri::Emitter;

use coperceive_desktop::model_code_run::{self, CodeView, Problem, SavedCode, Step};
use coperceive_desktop::state;

use crate::{cluster_progress_payload, find_server_entry, plan_runner, AppState, ClusterCommand};

/// The list after a change, and the problems of a refused registration form.
#[derive(serde::Serialize)]
pub struct Listed {
    codes: Vec<CodeView>,
    problems: Vec<Problem>,
}

fn listed(app_state: &AppState, profile_id: &str) -> Result<Vec<CodeView>, String> {
    let root = find_server_entry(profile_id)?.profile.results_root;
    let codes = model_code_run::saved(&state::load_state(), profile_id);
    let view = |code: &SavedCode| {
        let running = app_state.model_code_steps.of(profile_id, &code.key());
        model_code_run::view(code, &root, running)
    };
    Ok(codes.iter().map(view).collect())
}

async fn blocking<R: Send + 'static>(
    work: impl FnOnce() -> Result<R, String> + Send + 'static,
) -> Result<R, String> {
    tauri::async_runtime::spawn_blocking(work)
        .await
        .map_err(|error| format!("The model code task could not finish: {error}"))?
}

/// The model code registered for a server, as saved: the cluster is not asked.
#[tauri::command]
pub async fn model_code_list(
    state: tauri::State<'_, Arc<AppState>>,
    profile_id: String,
) -> Result<Vec<CodeView>, String> {
    let app_state = Arc::clone(state.inner());
    blocking(move || listed(&app_state, &profile_id)).await
}

/// Adds a registration to the app's list, or returns the problems of its fields. Nothing runs.
#[tauri::command]
pub async fn model_code_register(
    state: tauri::State<'_, Arc<AppState>>,
    profile_id: String,
    code: SavedCode,
) -> Result<Listed, String> {
    let app_state = Arc::clone(state.inner());
    blocking(move || {
        find_server_entry(&profile_id)?;
        let problems =
            state::mutate_state_checked(|saved| model_code_run::add(saved, &profile_id, code))?;
        Ok(Listed {
            codes: listed(&app_state, &profile_id)?,
            problems,
        })
    })
    .await
}

/// Takes a registration off the app's list; the cluster is not touched. Refused while its own
/// clone or build runs.
#[tauri::command]
pub async fn model_code_remove(
    state: tauri::State<'_, Arc<AppState>>,
    profile_id: String,
    key: String,
) -> Result<Vec<CodeView>, String> {
    let app_state = Arc::clone(state.inner());
    blocking(move || {
        app_state
            .model_code_steps
            .refuse_while_running(&profile_id, &key)?;
        state::mutate_state_checked(|saved| {
            model_code_run::remove(saved, &profile_id, &key);
            Ok(())
        })?;
        listed(&app_state, &profile_id)
    })
    .await
}

/// Called only by the dialog's Clone button; `command` is the text the dialog showed.
#[tauri::command]
pub async fn model_code_clone(
    app: tauri::AppHandle,
    state: tauri::State<'_, Arc<AppState>>,
    profile_id: String,
    key: String,
    command: String,
    request_id: Option<String>,
) -> Result<Vec<CodeView>, String> {
    let running = ClusterCommand::register(state.inner(), request_id);
    blocking(move || run(&app, &running, &profile_id, &key, Step::Clone, &command)).await
}

/// Called only by the dialog's Build button; `command` is the text the dialog showed.
#[tauri::command]
pub async fn model_code_build(
    app: tauri::AppHandle,
    state: tauri::State<'_, Arc<AppState>>,
    profile_id: String,
    key: String,
    command: String,
    request_id: Option<String>,
) -> Result<Vec<CodeView>, String> {
    let running = ClusterCommand::register(state.inner(), request_id);
    blocking(move || run(&app, &running, &profile_id, &key, Step::Build, &command)).await
}

/// Each output line is a `cluster-command-progress` event (kind "model-code", event "output",
/// `line`), and the end one more (event "ended"), for a screen that was opened again meanwhile.
/// `cancel_cluster_command` with the same request id stops the app's side of it.
fn run(
    app: &tauri::AppHandle,
    running: &ClusterCommand,
    profile_id: &str,
    key: &str,
    step: Step,
    shown: &str,
) -> Result<Vec<CodeView>, String> {
    let entry = find_server_entry(profile_id)?;
    let runner = plan_runner(&entry)?;
    let event_id = running.event_id();
    let turn = running
        .state
        .model_code_steps
        .start(profile_id, key, step, &event_id)?;
    // Read after the turn is taken, so the report of an earlier command is in it.
    let code = model_code_run::saved(&state::load_state(), profile_id)
        .into_iter()
        .find(|code| code.key() == key)
        .ok_or_else(model_code_run::not_listed)?;
    let started = Instant::now();
    let send = |event: serde_json::Value| {
        let payload = cluster_progress_payload(&event_id, "model-code", started, &event);
        let _ = app.emit("cluster-command-progress", payload);
    };
    let ended = model_code_run::run_step(
        &runner,
        &entry.profile.results_root,
        &code,
        step,
        shown,
        &running.cancel,
        &mut |line| send(serde_json::json!({ "event": "output", "line": line })),
        &mut |report| {
            state::mutate_state_checked(|saved| {
                model_code_run::set_report(saved, profile_id, key, report)
            })
        },
    );
    drop(turn);
    send(serde_json::json!({ "event": "ended" }));
    ended?;
    listed(&running.state, profile_id)
}

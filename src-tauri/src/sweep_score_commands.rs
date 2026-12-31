// SPDX-License-Identifier: Apache-2.0
//! The desktop commands of a sweep's scores: read them, show the scoring command, run the
//! confirmed one. `coperceive_desktop::sweep_scores` checks and does everything.

use coperceive_desktop::sweep_array::SweepArrayRequest;
use coperceive_desktop::sweep_scores::{self, ScoreCommand, SweepScoresAnswer};

use crate::{find_server_entry, plan_runner};

/// The scores of a sweep's cells (`cells`: their run ids in task order), read only; without
/// scores, the state of the scoring job last submitted.
#[tauri::command]
pub async fn sweep_scores(
    profile_id: String,
    run_id: String,
    cells: Vec<String>,
) -> Result<SweepScoresAnswer, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        sweep_scores::read_sweep_scores(&runner, &entry.profile, &run_id, &cells)
    })
    .await
    .map_err(|error| format!("Could not read the sweep's scores: {error}. Try again."))?
}

/// The command that scores a finished sweep, as the confirmation dialog shows it. Runs nothing.
#[tauri::command]
pub async fn sweep_score_command(
    profile_id: String,
    request: SweepArrayRequest,
) -> Result<ScoreCommand, String> {
    sweep_scores::score_command(&find_server_entry(&profile_id)?.profile, &request)
}

/// Runs the confirmed scoring command once; returns the scoring job's id, which is empty for a
/// sweep over models.
#[tauri::command]
pub async fn sweep_score_submit(
    profile_id: String,
    request: SweepArrayRequest,
    command: String,
) -> Result<String, String> {
    let step = if request.is_grid() {
        "collect the scores"
    } else {
        "submit the scoring job"
    };
    tauri::async_runtime::spawn_blocking(move || {
        let entry = find_server_entry(&profile_id)?;
        let runner = plan_runner(&entry)?;
        sweep_scores::submit_scoring(&runner, &entry.profile, &request, &command)
    })
    .await
    .map_err(|error| format!("Could not {step}: {error}. Refresh, then retry."))?
}

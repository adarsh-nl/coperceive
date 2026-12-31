// SPDX-License-Identifier: Apache-2.0
//! A sweep over several models, from the app: a grid of experiments (ADR 0030).
//!
//! A [`SweepArrayRequest`] with `models` renders `coperceive experiment grid <grid> ...` in
//! place of `coperceive robustness sweep`. The grid is one JSON word of the command (its base
//! experiment, then the axes: the models, the fault fields, the seed), so the app writes no
//! file. Everything after the command is the same as for a sweep (`crate::sweep_array`), and a
//! submission also names the SHA-256 of the files that were shown.
//!
//! The scores come from `coperceive experiment grid-scores`, because each task of a grid
//! scores its own run (`crate::sweep_scores` reads the file that command writes).
//!
//! Faults of single agents are axes of the grid too, except LiDAR calibration, which
//! `experiment grid` has no axis for; it has no option for a repair either. Both are refused
//! here with what to do instead.

use crate::hpc::{coperceive_argv, normalise_path, ServerProfile};
use crate::ssh::CommandResult;
use crate::sweep_array::{
    agent_axes, axis_lists, check_model, check_scene_ids, cluster_folder, interpreter, is_grid_id,
    json_text, manifest_file, option_key, pattern, scenes_folder, seed_list, slurm_words,
    sweep_out, SweepArrayRequest, LIDAR_CALIBRATION,
};

const TOO_OLD: &str = "The cluster's coperceive is too old for a sweep over several models: it has \
     no `experiment grid` that takes the grid on the command line, or no `experiment \
     grid-scores`. Update coperceive on the cluster (the profile's coperceive command) to 0.2.0 \
     or later, then try again.";

/// The message for a coperceive without the command or without a flag the app passes; None for
/// any other failure. An older one takes the grid's text for a file name.
pub(crate) fn too_old(result: &CommandResult) -> Option<String> {
    let old = [
        "invalid choice: 'experiment'",
        "invalid choice: 'grid", // also 'grid-scores'
        "unrecognized arguments",
        "The grid file cannot be read",
    ];
    let found = old.iter().any(|text| result.stderr.contains(text));
    found.then(|| TOO_OLD.to_string())
}

fn json_list(items: impl Iterator<Item = String>) -> String {
    format!("[{}]", items.collect::<Vec<_>>().join(","))
}

/// The grid as one line of JSON (`docs/spec/experiment-grid.md`). The base experiment is the
/// first model on the chosen scenes; every fact the app has not read is null.
fn grid_text(request: &SweepArrayRequest) -> Result<String, String> {
    let scene_ids = match &request.scene_ids[..] {
        [] => "null".to_string(),
        ids => json_list(ids.iter().map(|id| json_text(id))),
    };
    let experiment = format!(
        "{{\"dataset\":{{\"id\":null,\"version\":null,\"manifest_sha256\":null,\"adapter\":null}},\
         \"split\":{{\"name\":null,\"scene_count\":null,\"scene_ids\":{scene_ids},\
         \"scene_ids_sha256\":null,\"listing_sha256\":null}},\
         \"model\":{{\"plugin\":{},\"plugin_version\":null,\"key\":{},\"manifest_sha256\":null,\
         \"code\":null}},\
         \"checkpoint\":{{\"file_name\":null,\"sha256\":null,\"md5\":null,\"size_bytes\":null}},\
         \"config\":{{\"base_sha256\":null,\"overrides\":[]}},\
         \"eval\":{{\"preset\":null,\"protocol\":null,\"config_sha256\":null}},\
         \"fault\":null,\"seeds\":{{\"fault\":null,\"model\":null}}}}",
        json_text(&request.plugin),
        json_text(&request.model),
    );
    let axis = |(name, values): (&str, String)| {
        format!("{{\"name\":\"{name}\",\"values\":{values}}}")
    };
    let models = json_list(request.models.iter().map(|model| json_text(&model.key)));
    let mut axes = vec![axis(("model", models))];
    axes.extend(axis_lists(request)?.into_iter().map(axis));
    axes.extend(agent_axes(request)?.iter().map(|(fault, values)| {
        let sensor = fault.path.get(1);
        let sensor = sensor.map(|id| format!("\"sensor\":{},", json_text(id)));
        format!(
            "{{\"name\":{},\"agent\":{},{}\"values\":{values}}}",
            json_text(&fault.path[0]),
            json_text(&fault.agent),
            sensor.unwrap_or_default(),
        )
    }));
    if axes.len() > 1 {
        axes.push(axis(("seed", seed_list(request)?)));
    }
    let axes = json_list(axes.into_iter());
    Ok(format!(
        "{{\"format\":\"coperceive-experiment-grid\",\"format_version\":1,\
         \"experiment\":{experiment},\"axes\":{axes}}}"
    ))
}

fn check_models(request: &SweepArrayRequest) -> Result<(), String> {
    if !is_grid_id(&request.run_id) {
        return Err(format!(
            "{} is not the run id of a sweep over models (grid-<digits>). Start the sweep again \
             from the Sweeps page.",
            request.run_id
        ));
    }
    if !pattern(r"^[a-z0-9_][a-z0-9_-]{0,127}$").is_match(&request.plugin) {
        return Err(format!(
            "The plugin name {:?} is not one a manifest declares. Choose the plugin again from \
             the cluster's list.",
            request.plugin
        ));
    }
    for (index, model) in request.models.iter().enumerate() {
        check_model(&model.key)?;
        if request.models[..index].iter().any(|known| known.key == model.key) {
            return Err(format!("Model {} is chosen twice. Choose each model once.", model.key));
        }
    }
    if request.models[0].key != request.model {
        return Err(format!(
            "The sweep's model is {}, and the first of its models is {}. Start the sweep again \
             from the Sweeps page.",
            request.model, request.models[0].key
        ));
    }
    let mut fields = request.agents.iter().filter_map(|axis| axis.path.first());
    if fields.any(|name| name == LIDAR_CALIBRATION) {
        return Err(
            "A comparison of models has no LiDAR calibration faults: experiment grid has no such \
             axis. Remove those fields, or make one sweep per model."
                .to_string(),
        );
    }
    if request.repair.is_some() {
        return Err(
            "A comparison of models has no repair: experiment grid has no option for one. Remove \
             the repair, or make one sweep per model."
                .to_string(),
        );
    }
    Ok(())
}

/// The argv of the grid's command. With `submit` it submits exactly the files `files_sha256`
/// names, and has `--yes`, because the user has confirmed it in the app. Runs nothing.
pub(crate) fn grid_argv(
    profile: &ServerProfile,
    request: &SweepArrayRequest,
    submit: bool,
) -> Result<Vec<String>, String> {
    let out = sweep_out(profile, &request.run_id)?;
    check_models(request)?;
    check_scene_ids(request)?;
    let grid = grid_text(request)?;
    let folder = |path: &str, what: &str| cluster_folder(profile, path.trim(), what);
    let mut binds = vec![
        ("manifest", manifest_file(request)?.to_string()),
        ("scenes", scenes_folder(profile, request.scenes.trim())?),
        ("out", out),
    ];
    if !request.raw_root.trim().is_empty() {
        binds.push(("raw", folder(&request.raw_root, "raw data folder")?));
    }
    if let Some(python) = interpreter(request)? {
        binds.push(("plugin_python", python.to_string()));
    }
    binds.push(("results", normalise_path(&profile.results_root, "results_root")?));
    let mut args = ["experiment", "grid", grid.as_str()].map(str::to_string).to_vec();
    for (name, path) in binds {
        args.extend(["--bind".to_string(), format!("{name}={path}")]);
    }
    for model in &request.models {
        if !model.checkpoint.trim().is_empty() {
            let what = format!("checkpoint of model {}", model.key);
            let path = folder(&model.checkpoint, &what)?;
            args.extend(["--checkpoint".to_string(), format!("{}={path}", model.key)]);
        }
    }
    // Without one, a model may have a plain option of that name: coperceive says what it needs.
    let named = request.models.iter().any(|model| !model.checkpoint.trim().is_empty());
    for option in &request.options {
        if option_key(option)? == "checkpoint" && named {
            return Err(
                "One checkpoint option cannot be every model's file. Give each model its own \
                 checkpoint in the list of models, and remove the checkpoint line from the model \
                 options."
                    .to_string(),
            );
        }
        args.extend(["--option".to_string(), option.clone()]);
    }
    let slurm = slurm_words(profile, request)?;
    args.extend(["--run-id".to_string(), request.run_id.clone()]);
    args.extend(["--slurm-array-limit".to_string(), request.limit.to_string()]);
    for (flag, value) in slurm {
        args.extend([flag.to_string(), value]);
    }
    if submit {
        if !pattern(r"^[0-9a-f]{64}$").is_match(&request.files_sha256) {
            return Err(
                "The files of this sweep were not written and shown yet. Write the job array, \
                 read it, then submit it."
                    .to_string(),
            );
        }
        args.extend(["--submit", "--yes", "--files-sha256"].map(str::to_string));
        args.push(request.files_sha256.clone());
    }
    Ok(coperceive_argv(profile, &args))
}

/// The argv that collects the finished cells' scores in one file, without a job.
pub(crate) fn grid_scores_argv(
    profile: &ServerProfile,
    request: &SweepArrayRequest,
) -> Result<Vec<String>, String> {
    let out = sweep_out(profile, &request.run_id)?;
    check_models(request)?;
    let run_id = request.run_id.as_str();
    let words = ["experiment", "grid-scores", "--out", out.as_str(), "--run-id", run_id];
    Ok(coperceive_argv(profile, &words.map(str::to_string)))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::run_plan::RepairChoice;
    use crate::run_predictions::is_sweep_cell;
    use crate::slurm_adapter::RemoteRunner;
    use crate::ssh::quote_remote_argv;
    use crate::sweep_array::{
        cell_paths, parse_limits, parse_task_map, submit_array, sweep_argv, sweep_command,
        write_array, AgentAxis, GridModel,
    };
    use crate::sweep_scores::{read_sweep_scores, score_command, submit_scoring};
    use serde_json::{json, Value};
    use std::sync::Mutex;
    use std::time::Duration;

    const RUN: &str = "grid-1790000000";
    const OUT: &str = "/data/results/sweeps/grid-1790000000";
    const TASKS: &str = "coperceive-array-tasks 2\n\
        task\t0\tgrid-1790000000-0123456789ab\t1\n--model=default\n/data/code/ckpt/d ü.zip\n\
        task\t1\tgrid-1790000000-abcdef012345\t1\n--model=a\n/data/code/ckpt/a/a.zip\n";

    fn fixture(name: &str) -> Value {
        let folder = concat!(env!("CARGO_MANIFEST_DIR"), "/../tests/fixtures/plan_parity/");
        let text = std::fs::read_to_string(format!("{folder}{name}")).expect(name);
        serde_json::from_str(&text).expect(name)
    }

    fn profile() -> ServerProfile {
        serde_json::from_value(fixture("sweep_array_cases.json")["profile"].clone()).unwrap()
    }

    fn request(case: usize) -> SweepArrayRequest {
        let cases = fixture("grid_array_cases.json");
        serde_json::from_value(cases["cases"][case]["request"].clone()).unwrap()
    }

    fn done(success: bool, stdout: &str, stderr: &str) -> CommandResult {
        CommandResult {
            success,
            stdout: stdout.to_string(),
            stderr: stderr.to_string(),
        }
    }

    /// Answers a command by a word it contains, and keeps what ran.
    struct Fake(Vec<(&'static str, CommandResult)>, Mutex<Vec<String>>);

    impl RemoteRunner for Fake {
        fn run(&self, c: &str, _: Duration, _: Option<&str>) -> Result<CommandResult, String> {
            self.1.lock().unwrap().push(c.to_string());
            let found = self.0.iter().find(|(word, _)| c.contains(word));
            found.map(|(_, answer)| answer.clone()).ok_or(format!("no fake answer for {c}"))
        }
    }

    fn fake(answers: Vec<(&'static str, CommandResult)>) -> Fake {
        Fake(answers, Mutex::default())
    }

    #[test]
    fn every_parity_case_renders_the_committed_command() {
        let profile = profile();
        for case in fixture("grid_array_cases.json")["cases"].as_array().unwrap() {
            let mut request: SweepArrayRequest =
                serde_json::from_value(case["request"].clone()).unwrap();
            let mut committed: Vec<String> =
                serde_json::from_value(case["app_argv"].clone()).unwrap();
            assert_eq!(sweep_argv(&profile, &request, false).unwrap(), committed);
            let shown = sweep_command(&profile, &request, false).unwrap();
            assert_eq!(shown, quote_remote_argv(&committed));
            // A submission names the files that were shown; without them there is none.
            let error = sweep_argv(&profile, &request, true).unwrap_err();
            assert!(error.contains("not written and shown yet"), "{error}");
            request.files_sha256 = "0f".repeat(32);
            committed.extend(["--submit", "--yes", "--files-sha256"].map(str::to_string));
            committed.push("0f".repeat(32));
            assert_eq!(sweep_argv(&profile, &request, true).unwrap(), committed);
            let printed: Vec<String> =
                serde_json::from_value(case["limits_lines"].clone()).unwrap();
            let limits = parse_limits(&printed.join("\n"), &request.run_id).unwrap();
            assert_eq!(limits.at_once, request.limit);
        }
    }

    #[test]
    fn a_request_the_grid_cannot_carry_is_refused_with_what_to_do() {
        let profile = profile();
        let refused = |change: &dyn Fn(&mut SweepArrayRequest), needle: &str| {
            let mut request = request(0);
            change(&mut request);
            let error = sweep_argv(&profile, &request, false).unwrap_err();
            assert!(error.contains(needle), "{needle:?} not in {error:?}");
            assert!(error.ends_with('.'), "{error}");
        };
        refused(&|r| r.run_id = "sweep-1790000000".into(), "not the run id of a sweep over models");
        refused(&|r| r.models.clear(), "this one names none");
        refused(&|r| r.plugin = "-x".into(), "plugin name");
        refused(&|r| r.plugin = String::new(), "plugin name");
        refused(&|r| r.models[1].key = "default".into(), "chosen twice");
        refused(&|r| r.models[1].key = "a=b".into(), "model name");
        refused(&|r| r.model = "a".into(), "the first of its models is default");
        refused(&|r| r.models[1].checkpoint = "~/a.zip".into(), "checkpoint of model a");
        refused(&|r| r.models[1].checkpoint = "/etc/a.zip".into(), "outside this server's");
        refused(&|r| r.models[1].checkpoint = "/data/code/a\nb".into(), "control character");
        refused(&|r| r.options = vec!["checkpoint=/data/code/a.zip".into()], "its own checkpoint");
        // A plain option of that name, of models that declare no checkpoint, is passed on.
        let mut plain = request(0);
        plain.models.iter_mut().for_each(|model| model.checkpoint.clear());
        plain.options = vec!["checkpoint=/data/code/a.zip".into()];
        let argv = sweep_argv(&profile, &plain, false).unwrap();
        assert!(argv.windows(2).any(|two| two == ["--option", "checkpoint=/data/code/a.zip"]));
        refused(&|r| r.scene_ids = vec!["a,b".into()], "no comma");
        refused(&|r| r.limit = 9, "outside 1 to 8");
        // Prepared scenes may be in the results folder, a checkpoint may not.
        let mut prepared = request(0);
        prepared.scenes = "/data/results/coperceive-cache/v2xset/0123456789ab/test".into();
        let argv = sweep_argv(&profile, &prepared, false).unwrap();
        assert!(argv.contains(&format!("scenes={}", prepared.scenes)));
        let results = "outside this server's data, code and results folders";
        refused(&|r| r.scenes = "/etc/scenes".into(), results);
        let outside = "outside this server's data and code folders";
        refused(
            &|r| r.models[1].checkpoint = "/data/results/a.zip".into(),
            outside,
        );
        let fault = |path: &[&str]| AgentAxis {
            agent: "uav".into(),
            path: path.iter().map(|word| word.to_string()).collect(),
            values: vec!["1".into()],
        };
        let calibration = ["lidar_calibration", "lidar", "offset", "yaw"];
        refused(
            &|r| r.agents = vec![fault(&calibration)],
            "no LiDAR calibration faults",
        );
        refused(
            &|r| r.agents = vec![fault(&["drop"])],
            "not a fault of one agent",
        );
        refused(
            &|r| {
                r.agents = vec![fault(&["pose_offset_x"])];
                r.seeds.clear();
            },
            "at least one seed",
        );
        let repair = RepairChoice {
            name: "bev-grid-search".into(),
            options: Vec::new(),
        };
        refused(
            &|r| r.repair = Some(repair.clone()),
            "A comparison of models has no repair",
        );
        let axis = |r: &mut SweepArrayRequest, name: &str, value: &str| {
            r.axes.insert(name.to_string(), vec![value.to_string()]);
        };
        refused(&|r| axis(r, "pose_offset_x", "1"), "not a field a sweep can vary");
        refused(&|r| axis(r, "pose_noise_xy", "1]"), "not a plain number");
        refused(
            &|r| {
                axis(r, "pose_noise_xy", "1");
                r.seeds.clear();
            },
            "at least one seed",
        );
        // A quote or a backslash of a scene id stays inside its JSON string.
        let mut odd = request(0);
        odd.scene_ids = vec!["it's \"x\\ ü".into()];
        let argv = sweep_argv(&profile, &odd, false).unwrap();
        let grid: Value = serde_json::from_str(&argv[5]).unwrap();
        assert_eq!(grid["experiment"]["split"]["scene_ids"], json!(["it's \"x\\ ü"]));
        // A robustness sweep never carries the new fields, so its saved request is unchanged.
        let sweep = fixture("sweep_array_cases.json")["cases"][0]["request"].clone();
        let sweep: SweepArrayRequest = serde_json::from_value(sweep).unwrap();
        let kept = serde_json::to_value(&sweep).unwrap();
        for key in ["models", "plugin", "files_sha256"] {
            assert!(kept.get(key).is_none(), "{key}");
        }
    }

    #[test]
    fn a_grids_task_map_and_cells_have_their_own_ids_and_checkpoints() {
        let cells = parse_task_map(TASKS, RUN).unwrap();
        assert_eq!(cells[1].run_id, "grid-1790000000-abcdef012345");
        assert_eq!(cells[1].argv, vec!["--model=a"]);
        // Models without a checkpoint: version 1, as a sweep's.
        let plain = "coperceive-array-tasks 1\n\
            task\t0\tgrid-1790000000-0123456789ab\t1\n--model=a\n";
        assert_eq!(parse_task_map(plain, RUN).unwrap().len(), 1);
        for (from, to) in [
            ("/data/code/ckpt/a/a.zip\n", ""),
            ("/data/code/ckpt/a/a.zip", "a.zip"),
            ("/a.zip", "/"),
            ("abcdef012345", "abcdef0123"),
            ("tasks 2", "tasks 3"),
        ] {
            let error = parse_task_map(&TASKS.replacen(from, to, 1), RUN);
            assert!(error.is_err(), "{from:?} to {to:?}");
        }
        let (profile, request) = (profile(), request(0));
        let cell = "grid-1790000000-abcdef012345";
        assert_eq!(cell_paths(&profile, &request, cell).unwrap().store, OUT);
        assert!(is_sweep_cell(cell));
        for name in [
            "grid-1790000000-abcdef0123",
            "sweep-1790000000-abcdef012345",
            "grid-1790000000-ABCDEF012345",
            "grid-1790000001-abcdef012345",
            "grid-1790000000-abcdef012345/x",
        ] {
            assert!(cell_paths(&profile, &request, name).is_err(), "{name}");
        }
        for name in ["grid-1-abcdef0123", "sweep-1-abcdef012345", "grid--abcdef012345"] {
            assert!(!is_sweep_cell(name), "{name}");
        }
    }

    #[test]
    fn the_grid_is_written_first_and_only_the_shown_files_are_submitted() {
        let (profile, mut request) = (profile(), request(0));
        let limits = "array job model-fake-grid-1790000000: 2 cells, at most 1 running at once\n\
            time limit per task: 00:20:00\n\
            upper bound: 0.67 CPU hours (2 tasks x 00:20:00 x 1 CPU); a task that ends earlier \
            uses less\n";
        let answers = |stdout: &str| {
            vec![
                ("array.sbatch", done(true, "#!/bin/bash\n", "")),
                ("array.tasks.txt", done(true, TASKS, "")),
                (" experiment grid ", done(true, stdout, "")),
            ]
        };
        let runner = fake(answers(limits));
        let command = sweep_command(&profile, &request, false).unwrap();
        let plan = write_array(&runner, &profile, &request, &command).unwrap();
        assert_eq!((plan.out.as_str(), plan.cells.len(), &plan.job_id), (OUT, 2, &None));
        let shown = format!("#!/bin/bash\n{TASKS}");
        assert_eq!(plan.files_sha256, crate::job_spec::sha256_hex(shown.as_bytes()));
        request.files_sha256 = plan.files_sha256;
        let submit = sweep_command(&profile, &request, true).unwrap();
        // The command without the hash of the shown files is not the confirmed one.
        assert!(submit_array(&runner, &profile, &request, &command).is_err());
        assert_eq!(runner.1.lock().unwrap().len(), 3);
        let runner = fake(answers(&format!("{limits}job 4242\n")));
        let done_plan = submit_array(&runner, &profile, &request, &submit).unwrap();
        assert_eq!(done_plan.job_id.as_deref(), Some("4242"));
        assert_eq!(runner.1.lock().unwrap()[0], submit);
        // The answer to that submission was lost, and the user submits again.
        let again = "This grid was already submitted as job array 4242; a second submission would \
            run every cell again. See it with coperceive experiment grid-status, or plan the grid \
            under another --run-id.";
        let sent = fake(vec![(" experiment grid ", done(false, "", again))]);
        assert_eq!(
            submit_array(&sent, &profile, &request, &submit).unwrap_err(),
            "Job array 4242 was already submitted for this sweep, and nothing was submitted again. \
             Choose Write job array… once more: the page then follows that array."
        );
        let kept = format!("{limits}already submitted as job array 4242; see it with x\n");
        let written = write_array(&fake(answers(&kept)), &profile, &request, &command).unwrap();
        assert_eq!(written.job_id.as_deref(), Some("4242"));
        for stderr in [
            "error: argument experiment_command: invalid choice: 'grid' (choose from plan)",
            "The grid file cannot be read: [Errno 36] File name too long",
            "error: unrecognized arguments: --files-sha256",
        ] {
            let old = fake(vec![(" experiment grid ", done(false, "", stderr))]);
            let error = write_array(&old, &profile, &request, &command).unwrap_err();
            assert!(error.contains("Update coperceive on the cluster"), "{error}");
        }
    }

    #[test]
    fn a_grids_scores_are_collected_by_its_own_command_and_an_unscored_cell_says_why() {
        let (profile, request) = (profile(), request(0));
        let shown = score_command(&profile, &request).unwrap();
        let words = ["experiment", "grid-scores", "--out", OUT, "--run-id", RUN];
        let argv = coperceive_argv(&profile, &words.map(str::to_string));
        assert_eq!(shown.command, quote_remote_argv(&argv));
        assert_eq!((shown.partition.as_str(), shown.time_limit.as_str()), ("", ""));
        let runner = fake(vec![("grid-scores", done(true, "wrote it\n", ""))]);
        assert!(submit_scoring(&runner, &profile, &request, "rm -rf x").is_err());
        assert_eq!(submit_scoring(&runner, &profile, &request, &shown.command).unwrap(), "");
        assert_eq!(*runner.1.lock().unwrap(), vec![shown.command.clone()]);
        for (stderr, needle) in [
            ("No cell of the grid has scores yet", "not collected: No cell of the grid"),
            ("invalid choice: 'grid-scores'", "Update coperceive on the cluster"),
        ] {
            let failed = fake(vec![("grid-scores", done(false, "", stderr))]);
            let error = submit_scoring(&failed, &profile, &request, &shown.command).unwrap_err();
            assert!(error.contains(needle), "{error}");
        }
        // Nothing here speaks of a scoring job, which a grid does not have.
        let lost = submit_scoring(&fake(vec![]), &profile, &request, &shown.command).unwrap_err();
        let next = "collect the scores again; the command changes no run and submits no job.";
        assert!(lost.contains("Check the connection, then") && lost.ends_with(next), "{lost}");

        let ids = ["0123456789ab", "abcdef012345"].map(|digits| format!("{RUN}-{digits}"));
        // The form scores_document writes; tests/test_experiment_grid_scores.py holds it to
        // this file.
        let text = std::fs::read_to_string(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../tests/fixtures/sweep_scores/grid_scores.json"
        ))
        .unwrap();
        let read = |text: &str| {
            let file = done(true, &format!("coperceive-file file\n{text}"), "");
            let runner = fake(vec![("/grid-1790000000.scores.json", file)]);
            let answer = read_sweep_scores(&runner, &profile, RUN, &ids).unwrap();
            // One read: a grid has no scoring job to ask the scheduler about.
            assert_eq!(runner.1.lock().unwrap().len(), 1);
            assert!(answer.job.is_none());
            answer
        };
        let scores = read(&text).scores.expect("the scores");
        assert_eq!(scores.cells, vec![vec![Some(0.7123456789012345), None], vec![None, None]]);
        let reason = "it has no run yet".to_string();
        assert_eq!(scores.unscored, vec![None, Some(reason)]);
        let refused = |change: &dyn Fn(&mut Value), needle: &str| {
            let mut changed: Value = serde_json::from_str(&text).unwrap();
            change(&mut changed);
            let answer = read(&changed.to_string());
            assert!(answer.scores.is_none());
            let problem = answer.problem.unwrap();
            assert!(problem.contains(needle), "{needle:?} not in {problem:?}");
            assert!(problem.contains("grid-1790000000.scores.json"), "{problem}");
            assert!(!problem.contains("Score the sweep"), "{problem}");
        };
        let half = read(&text[..text.len() / 2]).problem.unwrap();
        let anew = "the file ends in the middle. Collect the scores again to write the file anew.";
        assert!(half.ends_with(anew), "{half}");
        let other = read(&text.replace("mAP@0.7", "mAP@0.9")).problem.unwrap();
        assert!(other.ends_with("Collect the scores again to write the file anew."), "{other}");
        refused(&|d| d["format"] = json!("coperceive-robustness-sweep"), "not a coperceive sweep");
        refused(&|d| d["format_version"] = json!(2), "format version 2");
        refused(&|d| d["cells"][1]["reason"] = json!("a\nb"), "without scores is not in");
        refused(&|d| d["cells"][0]["reason"] = json!("late"), "without scores is not in");
        // No reason and no number is a damaged file, never an empty score.
        refused(&|d| d["cells"][1]["reason"] = Value::Null, "a number missing");
        refused(&|d| d["cells"][0]["run_id"] = json!("grid-1-0123456789ab"), "not the cells");
    }

    #[test]
    fn one_model_is_a_grid_too() {
        // The request type allows it, for a caller that varies only a fault of an experiment.
        let mut request = request(0);
        request.models = vec![GridModel { key: "default".into(), checkpoint: String::new() }];
        let argv = sweep_argv(&profile(), &request, false).unwrap();
        assert!(!argv.contains(&"--checkpoint".to_string()));
    }
}

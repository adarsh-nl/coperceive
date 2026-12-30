// SPDX-License-Identifier: Apache-2.0
//! The curve of a training: its loss per step and its validation value per epoch.
//!
//! The app asks the cluster's own coperceive (`coperceive model curve --json`), which reads
//! the run's curve file once and thins it to [`CURVE_POINTS`] points of each kind. One call is
//! one closed read: nothing keeps the file open or follows it, and a line the training is
//! still writing is left out by the cluster. The answer is data: its size, its format and the
//! names in it are checked before the page draws it.

use std::collections::{BTreeMap, BTreeSet};

use serde::{Deserialize, Serialize};

use crate::hpc::ServerProfile;
use crate::slurm_adapter::RemoteRunner;
use crate::sweep_array::no_control;
use crate::training::{read_run_folder, run_folder_command, unusable, TrainingRequest};

/// At most this many training points and this many validation points are asked for.
const CURVE_POINTS: usize = 400;
/// The longest name of a value (`coperceive.models.curve` writes at most 48 characters).
const MAX_NAME: usize = 64;
/// The most names all steps together have (`MAX_TERMS` in coperceive/models/curve.py): each is
/// a column of the page's table.
const MAX_NAMES: usize = 16;

/// One training step. `position` is in epochs: 1.5 is the middle of the second one.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct CurveStep {
    pub position: f64,
    pub epoch: u64,
    pub iteration: u64,
    /// By name; null for a value the training printed that is not a finite number.
    pub values: BTreeMap<String, Option<f64>>,
}

/// The validation value of one epoch.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct CurveScore {
    pub epoch: u64,
    pub value: Option<f64>,
}

/// A training's curve, as `coperceive model curve --json` prints it.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct TrainingCurve {
    pub format: String,
    pub format_version: u32,
    pub run_id: String,
    /// False while the training has written no curve.
    pub curve_file: bool,
    /// The training value to draw (`loss` where there is one); null without a point.
    pub value: Option<String>,
    pub metric: String,
    pub better: String,
    /// Whether the plugin's log has a validation line at all.
    pub has_validation: bool,
    /// How many points the file holds; `train` and `validation` may hold fewer.
    pub train_points: u64,
    pub validation_points: u64,
    pub train: Vec<CurveStep>,
    pub validation: Vec<CurveScore>,
    pub best_epoch: Option<u64>,
    /// How many steps, and how many epochs, have the drawn value as one that is not finite.
    pub train_not_finite: u64,
    pub validation_not_finite: u64,
    /// How many more names of training values the file has than the answer holds.
    pub names_left_out: u64,
    pub skipped: u64,
    /// The file stopped at its size limit, so later points are missing.
    pub truncated: bool,
}

/// The command that reads the curve of a training submitted into `out`.
fn curve_command(
    profile: &ServerProfile,
    request: &TrainingRequest,
    out: &str,
) -> Result<String, String> {
    let more = [format!("--points={CURVE_POINTS}"), "--json".to_string()];
    run_folder_command(profile, request, out, "curve", &more)
}

/// The curve of a training submitted into `out`, read once; `None` while the job has not made
/// its run folder.
pub fn read_curve(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    request: &TrainingRequest,
    out: &str,
) -> Result<Option<TrainingCurve>, String> {
    let command = curve_command(profile, request, out)?;
    let Some(document) = read_run_folder(runner, &command, "training curve")? else {
        return Ok(None);
    };
    let unusable = |why: &str| unusable("training curve", why);
    let curve: TrainingCurve =
        serde_json::from_str(&document).map_err(|error| unusable(&error.to_string()))?;
    if curve.format != "coperceive-training-curve-view" || curve.format_version != 1 {
        return Err(unusable("it has another format"));
    }
    let name_ok = |name: &str| !name.is_empty() && name.len() <= MAX_NAME && no_control(name);
    let steps = curve.train.iter();
    let names: BTreeSet<&String> = steps.flat_map(|step| step.values.keys()).collect();
    let mut all_names = names
        .iter()
        .copied()
        .chain(&curve.value)
        .chain([&curve.metric]);
    if curve.run_id != request.run_id
        || curve.train.len() > CURVE_POINTS
        || curve.validation.len() > CURVE_POINTS
        || !matches!(curve.better.as_str(), "lower" | "higher")
        || names.len() > MAX_NAMES
        || !all_names.all(|name| name_ok(name))
    {
        return Err(unusable("it is not the curve of this training"));
    }
    Ok(Some(curve))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::training::tests::{cases, profile, request, Fake};
    use serde_json::{json, Value};

    const OUT: &str = "/results/training";

    fn document() -> Value {
        json!({
            "format": "coperceive-training-curve-view", "format_version": 1,
            "run_id": "train-1790000001", "plugin": "faketrain", "model": "default",
            "curve_file": true, "value": "loss", "metric": "score", "better": "higher",
            "has_validation": true, "train_points": 900, "validation_points": 1,
            "train": [{"position": 0.5, "epoch": 1, "iteration": 2, "of": 4, "elapsed_s": 1.5,
                       "values": {"loss": 0.25, "aux_term": null}}],
            "validation": [{"epoch": 1, "elapsed_s": 2.0, "value": 0.9}],
            "best_epoch": 1, "train_not_finite": 3, "validation_not_finite": 2,
            "names_left_out": 0, "skipped": 0, "truncated": false
        })
    }

    fn read(stdout: &str) -> Result<Option<TrainingCurve>, String> {
        let runner = Fake::default().answer("model curve", true, stdout, "");
        read_curve(&runner, &profile(), &request("plain"), OUT)
    }

    #[test]
    fn the_curve_command_is_the_committed_one() {
        let argv: Vec<String> =
            serde_json::from_value(cases()["app"]["curve"]["argv"].clone()).unwrap();
        assert_eq!(
            curve_command(&profile(), &request("plain"), OUT).unwrap(),
            crate::ssh::quote_remote_argv(&argv)
        );
    }

    /// A results folder with a space and an apostrophe is one word of the command.
    #[test]
    fn a_results_folder_the_shell_would_split_stays_one_word() {
        let (mut profile, out) = (profile(), "/data/Bob's results é/training");
        profile.results_root = "/data/Bob's results é".to_string();
        let mut argv: Vec<String> =
            serde_json::from_value(cases()["app"]["curve"]["argv"].clone()).unwrap();
        for word in argv.iter_mut().filter(|word| word.starts_with("--out=")) {
            *word = format!("--out={out}");
        }
        let command = curve_command(&profile, &request("plain"), out).unwrap();
        assert_eq!(command, crate::ssh::quote_remote_argv(&argv));
        #[cfg(unix)]
        assert_eq!(crate::training::tests::shell_words(&command), argv);
    }

    #[test]
    fn a_curve_is_read_with_one_call_and_its_numbers_stay() {
        let answer = format!("Welcome\n{}", document());
        let runner = Fake::default().answer("model curve", true, &answer, "");
        let curve = read_curve(&runner, &profile(), &request("plain"), OUT)
            .unwrap()
            .unwrap();
        assert_eq!(runner.calls().len(), 1);
        assert_eq!((curve.train_points, curve.train.len()), (900, 1));
        assert_eq!(curve.train[0].values["loss"], Some(0.25));
        assert_eq!(curve.train[0].values["aux_term"], None);
        assert_eq!(curve.validation[0].value, Some(0.9));
        let not_finite = (curve.train_not_finite, curve.validation_not_finite);
        assert_eq!((curve.best_epoch, not_finite), (Some(1), (3, 2)));
    }

    #[test]
    fn a_strange_answer_is_refused_whole() {
        let changed = |key: &str, value: Value| {
            let mut all = document();
            all[key] = value;
            all.to_string()
        };
        let step = document()["train"][0].clone();
        let mut named = document();
        named["train"][0]["values"] = json!({"a\u{1b}[2J": 1.0});
        // `count` value names, all in one step or one in each step.
        let many = |count: usize, in_one_step: bool| {
            let name = |index: usize| (format!("term_{index}"), json!(1.0));
            let steps: Vec<Value> = (0..if in_one_step { 1 } else { count })
                .map(|at| {
                    let mut next = step.clone();
                    let range = if in_one_step { 0..count } else { at..at + 1 };
                    next["values"] = Value::Object(range.map(name).collect());
                    next
                })
                .collect();
            changed("train", json!(steps))
        };
        assert!(read(&many(MAX_NAMES, true)).is_ok() && read(&many(MAX_NAMES, false)).is_ok());
        for strange in [
            many(MAX_NAMES + 1, true),
            many(MAX_NAMES + 1, false),
            changed("run_id", json!("train-2")),
            changed("format_version", json!(2)),
            changed("train", json!(vec![step; CURVE_POINTS + 1])),
            changed("metric", json!("x".repeat(MAX_NAME + 1))),
            changed("better", json!("larger")),
            named.to_string(),
            " ".repeat(1024 * 1024 + 1),
            "not json".to_string(),
        ] {
            let error = read(&strange).unwrap_err();
            assert!(error.contains("training curve from the cluster cannot be used"), "{error}");
        }
    }

    #[test]
    fn a_missing_run_an_old_coperceive_and_a_lost_connection_say_what_they_are() {
        let missing = "/results/training/train-1790000001 is not a folder, so it holds no \
                       training run. Check --out.\n";
        let old = "x: error: argument model_command: invalid choice: 'curve' (choose from x)\n";
        let answer = |stderr: &str| {
            let runner = Fake::default().answer("model curve", false, "", stderr);
            read_curve(&runner, &profile(), &request("plain"), OUT)
        };
        assert_eq!(answer(missing).unwrap(), None);
        let error = answer(old).unwrap_err();
        assert!(error.contains("Update coperceive on the cluster"), "{error}");
        let error = answer("x is not a training curve file.\n").unwrap_err();
        assert!(error.contains("x is not a training curve file."), "{error}");
        let runner = Fake::default().lost("model curve");
        let error = read_curve(&runner, &profile(), &request("plain"), OUT).unwrap_err();
        assert!(error.contains("The training itself is not affected"), "{error}");
        // The profile's results folder is not the one the training went to: nothing is asked.
        let runner = Fake::default();
        let error = read_curve(&runner, &profile(), &request("plain"), "/old/training");
        assert!(error.unwrap_err().contains("submitted into /old/training"));
        assert!(runner.calls().is_empty());
    }
}

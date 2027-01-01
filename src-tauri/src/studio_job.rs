// SPDX-License-Identifier: Apache-2.0
//! From the viewer's fault studio to New experiment or Sweeps, and the way back.
//!
//! The viewer window can plan and submit nothing. It may hand over a small request: which
//! scene, which model, which fault spec and which repair method the panel holds. This module
//! checks it, keeps it until the main window takes it ([`StudioJobs::take`]), and the main
//! window fills New experiment in from it. The user completes, checks and confirms the job
//! there, as every experiment. The main window then records what its job watch reads
//! ([`StudioJobs::record`]), and the viewer reads those notes ([`StudioJobs::listed`]).
//! A request for a sweep fills in Sweeps instead, the same way; that page follows its jobs,
//! so no note of a sweep is kept here.
//!
//! Every value of a request is data: it fills a field of that page, whose own checks and
//! quoting apply again before anything runs. The notes live as long as the app does.

use std::sync::{Mutex, MutexGuard};

use serde::{Deserialize, Serialize};

use crate::experiment_plan::is_fault_text;
use crate::view_link::{is_run_id, is_scene_id};

/// The longest fault spec text a request may hold, in bytes.
pub const MAX_SPEC_BYTES: usize = 65_536;
/// The job notes kept; the oldest goes first.
const MAX_JOBS: usize = 50;
/// The states of the job watch (`hpc::JobState`).
const STATES: [&str; 6] = [
    "pending",
    "running",
    "completed",
    "failed",
    "cancelled",
    "unknown",
];

/// What the panel shows, for one job or one sweep: `spec` is coperceive's own text for the
/// faults, None for the clean run beside them. Without `plugin` and `model` the user chooses
/// the model in the main window.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct StudioRequest {
    pub scene_id: String,
    pub plugin: Option<String>,
    pub model: Option<String>,
    pub spec: Option<String>,
    pub repair: Option<String>,
    /// For the Sweeps page: a sweep that starts from these faults, not one job.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub sweep: bool,
}

impl StudioRequest {
    /// The request as it is, or why it is refused. A refusal never repeats the value.
    pub fn checked(self) -> Result<Self, String> {
        if !is_scene_id(&self.scene_id) {
            return Err(
                "No job was set up: the request names no scene this app can look up. Open the \
                 scene again and repeat the step."
                    .to_string(),
            );
        }
        let named = match (&self.plugin, &self.model) {
            (None, None) => true,
            (Some(plugin), Some(model)) => is_run_id(plugin) && is_run_id(model),
            _ => false,
        };
        if !named {
            return Err(
                "No job was set up: the model's name could not be read. Choose the model again, \
                 or choose No model and pick it in the main window."
                    .to_string(),
            );
        }
        if self.sweep && self.spec.is_none() {
            return Err(
                "No job was set up: a sweep needs a fault. Set at least one, wait for its \
                 preview, then try again."
                    .to_string(),
            );
        }
        if let Some(spec) = &self.spec {
            if spec.len() > MAX_SPEC_BYTES {
                return Err(format!(
                    "No job was set up: the fault spec is longer than {MAX_SPEC_BYTES} bytes. \
                     Fault fewer agents, or run it with coperceive model run on the cluster."
                ));
            }
            if !is_fault_text(spec) {
                return Err(
                    "No job was set up: the fault spec is not the text coperceive writes. Wait \
                     for the preview of these faults, then try again."
                        .to_string(),
                );
            }
        }
        if let Some(repair) = &self.repair {
            if self.spec.is_none() || !is_method_name(repair) {
                return Err(
                    "No job was set up: a repair needs a method's name and a fault spec. Choose \
                     the repair again, or choose No repair."
                        .to_string(),
                );
            }
        }
        Ok(self)
    }
}

fn is_method_name(name: &str) -> bool {
    !name.trim().is_empty() && name.len() <= 255 && !name.chars().any(char::is_control)
}

/// Whether the settings let the fault studio hand a job over, or a sweep. The experiment
/// builder plans a job; Sweeps does not need it.
pub fn allowed(fault_studio: bool, experiment_builder: bool, sweep: bool) -> Result<(), String> {
    if !fault_studio {
        return Err(
            "No job was set up: the fault studio is turned off. Turn on Settings → Viewer → \
             Fault studio."
                .to_string(),
        );
    }
    if !experiment_builder && !sweep {
        return Err(
            "No job was set up: the experiment builder, which plans it, is turned off. Turn on \
             Settings → General → Experiment builder (preview) in the main window, then try \
             again."
                .to_string(),
        );
    }
    Ok(())
}

/// A cluster dataset, by its server and its folder of prepared scenes there.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct StudioDataset {
    pub profile_id: String,
    pub cache: String,
}

/// A job submitted from New experiment after a hand-over: what was submitted (which may
/// differ from what was asked), and the state the job watch last read.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct StudioJob {
    pub request: StudioRequest,
    /// Where the job reads its scenes. Only this module compares it; the viewer is not sent it.
    #[serde(skip_serializing)]
    pub dataset: StudioDataset,
    /// The repair's options as `K=V`; empty for the method's defaults.
    pub repair_options: Vec<String>,
    pub job_id: String,
    /// The saved plan, which is also the id of the run the job writes.
    pub plan_id: String,
    pub server_name: String,
    pub state: String,
    pub queue_reason: Option<String>,
    pub exit_code: Option<i64>,
    /// When that state was read, in milliseconds since 1970.
    pub read_at: u64,
    /// False once the job watch that read it was closed, or its last read failed.
    pub followed: bool,
}

/// What the viewer reads: the request that waits in New experiment and the jobs, newest first.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize)]
pub struct Listed {
    pub planned: Option<StudioRequest>,
    pub jobs: Vec<StudioJob>,
}

#[derive(Debug, Default)]
struct Notes {
    /// What the main window has not taken yet. `Some(None)`: only show New experiment.
    waiting: Option<Option<StudioRequest>>,
    listed: Listed,
    /// The dataset the viewer read when it asked for the planned job; None for a local folder.
    planned_in: Option<StudioDataset>,
}

#[derive(Debug, Default)]
pub struct StudioJobs {
    notes: Mutex<Notes>,
}

impl StudioJobs {
    fn notes(&self) -> MutexGuard<'_, Notes> {
        self.notes.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// Keep a request for the main window, made while the viewer read the dataset `open`; None
    /// asks only for its New experiment screen, and never replaces a request that still waits.
    /// A sweep is never listed as planned: no job that this module hears of comes from it.
    pub fn ask(
        &self,
        request: Option<StudioRequest>,
        open: Option<StudioDataset>,
    ) -> Result<(), String> {
        let request = request.map(StudioRequest::checked).transpose()?;
        let mut notes = self.notes();
        let Some(request) = request else {
            notes.waiting.get_or_insert(None);
            return Ok(());
        };
        if !request.sweep {
            notes.listed.planned = Some(request.clone());
            notes.planned_in = open;
        } else if matches!(&notes.waiting, Some(Some(waiting)) if !waiting.sweep) {
            // The job that waited was not taken, and now never will be.
            notes.listed.planned = None;
            notes.planned_in = None;
        }
        notes.waiting = Some(Some(request));
        Ok(())
    }

    /// What waits, once.
    pub fn take(&self) -> Option<Option<StudioRequest>> {
        self.notes().waiting.take()
    }

    /// Keep the state of a submitted job. The first note of a job for the planned scene ends
    /// that plan: it is now this job.
    pub fn record(&self, job: StudioJob) -> Result<(), String> {
        let job = StudioJob {
            request: job.request.checked()?,
            ..job
        };
        if job.job_id.is_empty() || !STATES.contains(&job.state.as_str()) {
            return Err(
                "The job's state was not noted for the fault studio: it has no job id or an \
                 unknown state. Follow the job in New experiment."
                    .to_string(),
            );
        }
        let mut notes = self.notes();
        let jobs = &mut notes.listed.jobs;
        let known = jobs
            .iter_mut()
            .find(|known| known.job_id == job.job_id && known.plan_id == job.plan_id);
        if let Some(known) = known {
            *known = job;
            return Ok(());
        }
        let scene = job.request.scene_id.clone();
        jobs.insert(0, job);
        jobs.truncate(MAX_JOBS);
        let planned = notes.listed.planned.as_ref();
        if planned.is_some_and(|planned| planned.scene_id == scene) {
            notes.listed.planned = None;
        }
        Ok(())
    }

    /// The notes without those of another dataset than `open`, which can have a scene of the
    /// same id. A local folder (None) names no dataset, so nothing is left out for it.
    pub fn listed(&self, open: Option<&StudioDataset>) -> Listed {
        let notes = self.notes();
        let here = |noted: Option<&StudioDataset>| {
            noted.is_none() || open.is_none() || noted == open
        };
        let mut listed = notes.listed.clone();
        listed.jobs.retain(|job| here(Some(&job.dataset)));
        if !here(notes.planned_in.as_ref()) {
            listed.planned = None;
        }
        listed
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const V2: &str = r#"{"agents":{"car-2 \"$(id)\"":{"pose_offset_x":1.5}},"format":"coperceive-fault-spec","format_version":2,"seed":7}"#;

    fn request() -> StudioRequest {
        StudioRequest {
            scene_id: "scene '$(id)' é".to_string(),
            plugin: Some("opencood".to_string()),
            model: Some("cobevt-lidar-v2xset".to_string()),
            spec: Some(V2.to_string()),
            repair: Some("bev-grid-search".to_string()),
            sweep: false,
        }
    }

    fn with(change: impl FnOnce(&mut StudioRequest)) -> StudioRequest {
        let mut changed = request();
        change(&mut changed);
        changed
    }

    fn dataset(split: &str) -> StudioDataset {
        StudioDataset {
            profile_id: "one".to_string(),
            cache: format!("/home/tester/results/coperceive-cache/v2xset/{split}"),
        }
    }

    fn job(id: &str, state: &str) -> StudioJob {
        StudioJob {
            request: request(),
            dataset: dataset("test"),
            repair_options: vec!["cell_m=0.5".to_string()],
            job_id: id.to_string(),
            plan_id: format!("plan-{id}"),
            server_name: "Cluster A".to_string(),
            state: state.to_string(),
            queue_reason: None,
            exit_code: None,
            read_at: 1_700_000_000_000,
            followed: true,
        }
    }

    #[test]
    fn a_request_the_panel_makes_passes_unchanged_hostile_names_included() {
        let clean = with(|asked| (asked.spec, asked.repair) = (None, None));
        let bare = with(|asked| {
            (asked.plugin, asked.model, asked.repair) = (None, None, None);
            asked.spec = Some("latency_ms=100,seed=3".to_string());
        });
        let sweep = with(|asked| asked.sweep = true);
        for asked in [request(), clean, bare, sweep] {
            assert_eq!(asked.clone().checked(), Ok(asked));
        }
    }

    #[test]
    fn only_a_request_for_a_sweep_carries_the_word_and_it_needs_a_fault() {
        let written = serde_json::json!({"scene_id": "s", "plugin": null, "model": null,
            "spec": "latency_ms=100,seed=3", "repair": null});
        let read: StudioRequest = serde_json::from_value(written.clone()).unwrap();
        assert!(!read.sweep);
        assert_eq!(serde_json::to_value(&read).unwrap(), written);
        let mut sweep = written;
        sweep["sweep"] = true.into();
        let read: StudioRequest = serde_json::from_value(sweep.clone()).unwrap();
        assert!(read.sweep);
        assert_eq!(serde_json::to_value(&read).unwrap(), sweep);
        let faultless = StudioRequest { spec: None, ..read };
        let refused = faultless.checked().unwrap_err();
        assert!(
            refused.starts_with("No job was set up: a sweep needs a fault."),
            "{refused}"
        );
    }

    #[test]
    fn a_request_with_anything_else_is_refused_without_repeating_it() {
        let mut cases = vec![
            with(|asked| asked.model = None),
            with(|asked| asked.plugin = None),
            with(|asked| asked.spec = None),
            with(|asked| asked.scene_id = "s".repeat(256)),
            with(|asked| asked.repair = Some("r".repeat(256))),
            with(|asked| asked.spec = Some(format!("seed={}1", "0".repeat(MAX_SPEC_BYTES)))),
        ];
        let scenes = "|../up|a/b|a\\b|.hidden|a\nb|s..t|s.partial";
        for scene in scenes.split('|') {
            cases.push(with(|asked| asked.scene_id = scene.to_string()));
        }
        for name in ["", "a/b", "line\nbreak"] {
            cases.push(with(|asked| asked.plugin = Some(name.to_string())));
            cases.push(with(|asked| asked.model = Some(name.to_string())));
        }
        for repair in ["", "  ", "a\nb"] {
            cases.push(with(|asked| asked.repair = Some(repair.to_string())));
        }
        for spec in [
            "",
            "seed=0; rm -rf ~",
            "latency_ms=100",
            "seed=0,latency_ms=100",
            r#"{"seed": 0}"#,
            r#"{"seed":0}"#,
            r#"{"agents":{},"format":"other","format_version":2,"seed":0}"#,
        ] {
            cases.push(with(|asked| asked.spec = Some(spec.to_string())));
        }
        for case in cases {
            let refused = case.clone().checked().expect_err(&format!("{case:?}"));
            assert!(refused.starts_with("No job was set up: "), "{refused}");
            assert!(!refused.contains("rm -rf"), "{refused}");
            let jobs = StudioJobs::default();
            assert_eq!(jobs.ask(Some(case), None), Err(refused));
            assert_eq!((jobs.take(), jobs.listed(None)), (None, Listed::default()));
        }
        let extra = serde_json::json!({"scene_id": "s", "plugin": null, "model": null,
            "spec": null, "repair": null, "command": "rm -rf ~"});
        assert!(serde_json::from_value::<StudioRequest>(extra).is_err());
    }

    #[test]
    fn both_settings_are_needed_and_each_refusal_names_its_own() {
        assert_eq!(allowed(true, true, false), Ok(()));
        // A sweep is not planned by the experiment builder.
        assert_eq!(allowed(true, false, true), Ok(()));
        for sweep in [false, true] {
            let studio = allowed(false, true, sweep).unwrap_err();
            assert!(
                studio.ends_with("Turn on Settings → Viewer → Fault studio."),
                "{studio}"
            );
        }
        let builder = allowed(true, false, false).unwrap_err();
        assert!(
            builder.contains("Experiment builder (preview)"),
            "{builder}"
        );
    }

    #[test]
    fn a_request_is_taken_once_and_asking_to_look_never_replaces_it() {
        let jobs = StudioJobs::default();
        assert_eq!(jobs.take(), None);
        jobs.ask(None, None).unwrap();
        assert_eq!(jobs.take(), Some(None));
        jobs.ask(Some(request()), None).unwrap();
        jobs.ask(None, None).unwrap();
        assert_eq!(jobs.take(), Some(Some(request())));
        assert_eq!(jobs.take(), None);
        // Taken by the main window, it is still planned for the viewer until a job is submitted.
        assert_eq!(jobs.listed(None).planned, Some(request()));
    }

    #[test]
    fn a_sweep_is_handed_over_and_never_planned() {
        let jobs = StudioJobs::default();
        let planned = || jobs.listed(None).planned;
        let sweep = with(|asked| asked.sweep = true);
        jobs.ask(Some(sweep.clone()), Some(dataset("test")))
            .unwrap();
        assert_eq!(planned(), None);
        jobs.ask(None, None).unwrap();
        assert_eq!(jobs.take(), Some(Some(sweep.clone())));
        // A job in New experiment stays planned while a sweep is set up beside it.
        jobs.ask(Some(request()), None).unwrap();
        jobs.take();
        jobs.ask(Some(sweep.clone()), None).unwrap();
        assert_eq!(planned(), Some(request()));
        // One that was never taken is not: the sweep took its place.
        jobs.ask(Some(request()), None).unwrap();
        jobs.ask(Some(sweep.clone()), None).unwrap();
        assert_eq!(planned(), None);
        assert_eq!(jobs.take(), Some(Some(sweep)));
    }

    #[test]
    fn a_job_is_noted_once_and_follows_its_state_until_the_app_ends() {
        let jobs = StudioJobs::default();
        let planned = || jobs.listed(None).planned;
        jobs.ask(Some(request()), None).unwrap();
        jobs.record(job("41", "pending")).unwrap();
        assert_eq!(planned(), None);
        assert_eq!(jobs.listed(None).jobs, [job("41", "pending")]);
        jobs.ask(Some(request()), None).unwrap();
        // News of the first job is not the second one.
        jobs.record(job("41", "running")).unwrap();
        assert_eq!(planned(), Some(request()));
        jobs.record(job("42", "pending")).unwrap();
        let mut failed = job("41", "failed");
        failed.exit_code = Some(5);
        (failed.read_at, failed.followed) = (1_700_000_010_000, false);
        jobs.record(failed.clone()).unwrap();
        assert_eq!(planned(), None);
        assert_eq!(jobs.listed(None).jobs, [job("42", "pending"), failed]);
        assert!(jobs.record(job("43", "planned")).is_err());
        assert!(jobs.record(job("", "running")).is_err());
        for id in 100..200 {
            jobs.record(job(&id.to_string(), "completed")).unwrap();
        }
        assert_eq!(jobs.listed(None).jobs.len(), MAX_JOBS);
        assert_eq!(jobs.listed(None).jobs[0].job_id, "199");
    }

    #[test]
    fn a_scene_of_another_dataset_with_the_same_id_lists_neither_the_plan_nor_the_job() {
        let jobs = StudioJobs::default();
        let (here, split) = (dataset("test"), dataset("train"));
        let server = StudioDataset {
            profile_id: "two".to_string(),
            ..here.clone()
        };
        let seen = |open: Option<&StudioDataset>| {
            let listed = jobs.listed(open);
            (listed.planned.is_some(), listed.jobs.len())
        };
        jobs.record(job("41", "completed")).unwrap();
        jobs.ask(Some(request()), Some(here.clone())).unwrap();
        assert_eq!(seen(Some(&here)), (true, 1));
        assert_eq!(seen(Some(&split)), (false, 0));
        assert_eq!(seen(Some(&server)), (false, 0));
        // A local folder says nothing about its dataset, on either side.
        assert_eq!(seen(None), (true, 1));
        jobs.ask(Some(request()), None).unwrap();
        assert_eq!(seen(Some(&split)), (true, 0));
        // What the viewer reads names no server id and no folder of the cluster.
        let sent = serde_json::to_string(&jobs.listed(Some(&here))).unwrap();
        assert!(sent.contains("\"job_id\":\"41\""), "{sent}");
        for part in ["dataset", "profile_id", "/home/tester"] {
            assert!(!sent.contains(part), "{part}: {sent}");
        }
    }

    /// Only the viewer window hands a request over, only through the checked way in; only the
    /// app's own page takes it and notes jobs; and nothing the viewer calls submits.
    #[test]
    fn the_shell_wires_the_two_sides_apart() {
        // A checkout on Windows can have CRLF line ends.
        let main_rs = include_str!("main.rs").replace("\r\n", "\n");
        let part = |from: &str, to: &str| {
            let at = main_rs.find(from).unwrap_or_else(|| panic!("{from}"));
            main_rs[at..at + main_rs[at..].find(to).unwrap()].to_string()
        };
        let bridge = part("mod viewer_bridge {", "fn build_viewer_bridge_plugin(");
        for command in ["viewer_studio_job(", "viewer_studio_jobs("] {
            let at = bridge.find(command).unwrap_or_else(|| panic!("{command}"));
            let body = &bridge[at..at + bridge[at..].find("\n    }\n").unwrap()];
            assert!(
                body.contains("ensure_viewer_window(&window)?;"),
                "{command}"
            );
        }
        assert!(bridge.contains("let open = open_studio_dataset(&state);"));
        assert!(bridge.contains("studio_jobs.listed(open.as_ref())"));
        assert!(!bridge.contains("submit_run_plan") && !bridge.contains("sbatch"));
        assert!(!bridge.contains("take_studio_request") && !bridge.contains("record_studio_job"));
        let ask = part("fn studio_job_in_main_window(", "\n}\n");
        assert!(ask.contains("studio_job::allowed("));
        assert!(ask.contains("request.as_ref().is_some_and(|asked| asked.sweep)"));
        // A request is kept, and so planned, only once the main window is on screen.
        let at = |part: &str| ask.find(part).unwrap_or_else(|| panic!("{part}"));
        assert!(at("StudioRequest::checked") < at("present_main_window("));
        assert!(at("present_main_window(") < at("return Ok(false);"));
        assert!(at("return Ok(false);") < at(".studio_jobs.ask("));
        // The event carries nothing, and the viewer is told by a fixed line of script.
        assert!(ask.contains("emit_to(\"main\", \"studio-job\", ())"));
        let build = include_str!("../build.rs");
        assert!(build.contains("\"viewer_studio_job\""));
        assert!(build.contains("\"viewer_studio_jobs\""));
        let viewer = include_str!("../capabilities/viewer-window.json");
        assert!(!viewer.contains("studio"));
    }
}

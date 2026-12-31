// SPDX-License-Identifier: Apache-2.0
//! Coperceive Desktop Rust Core
//!
//! Provides native process, port discovery, token generation, SSH tunneling,
//! and Slurm session management for the Coperceive Tauri desktop application.

pub mod cluster_datasets;
pub mod cluster_update;
pub mod cluster_version;
pub mod controller;
pub mod diagnostics;
pub mod dataset_jobs;
pub mod demo;
pub mod detect;
pub mod experiment_plan;
pub mod export;
pub mod feature_fetch;
pub mod hpc;
pub mod job_submit;
pub mod job_history;
pub mod job_notifications;
pub mod job_report;
pub mod job_spec;
pub mod job_watch;
pub mod library;
pub mod model_code;
pub mod model_code_plan;
pub mod model_code_run;
pub mod overrides_check;
pub mod pack;
pub mod platform;
pub mod remote;
pub mod remote_scan;
pub mod remote_static;
pub mod repro;
pub mod run_plan;
pub mod run_predictions;
pub mod scene_check;
pub mod scratch_check;
pub mod server_profiles;
pub mod sidecar;
pub mod slurm;
pub mod slurm_adapter;
pub mod ssh;
pub mod state;
pub mod studio_job;
pub mod sweep_array;
pub mod sweep_grid;
pub mod sweep_scores;
pub mod test_seams;
pub mod token;
pub mod training;
pub mod training_curves;
pub mod training_package;
pub mod updater;
pub mod view_link;

// SPDX-License-Identifier: Apache-2.0
//! A checkpoint of a training as the archive an evaluation loads.
//!
//! The cluster's own coperceive writes it (`coperceive model package --reuse`), with the
//! command the user confirmed. It copies the checkpoint and a few small files and hashes both;
//! it imports and unpickles nothing. That is work for a login node only while it is short, so
//! the app packages a checkpoint of at most [`MAX_CHECKPOINT_BYTES`] there and names the
//! command to run in a job for a larger one. An archive that is already there is used only
//! when coperceive finds in it, byte for byte, the files the run folder has now.
//!
//! The archives lie in `<results folder>/training-packages`, the only folder outside a
//! server's data and code folders from which a checkpoint can be evaluated (`run_plan`).

use serde::{Deserialize, Serialize};

use crate::hpc::ServerProfile;
use crate::slurm_adapter::RemoteRunner;
use crate::sweep_array::sentence;
use crate::training::{
    is_unknown_command, plain_name, refusal, run_folder_command, training_out, TrainingCheckpoint,
    TrainingRequest, CHANGED, COMMAND_TIMEOUT,
};

/// The largest checkpoint the app packages on the login node (1 GiB). Coperceive reads it
/// three times and writes it once. Using an archive again writes nothing and reads both files
/// twice.
pub const MAX_CHECKPOINT_BYTES: u64 = 1024 * 1024 * 1024;

/// The archive a packaged checkpoint became.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PackagedCheckpoint {
    /// `<results folder>/training-packages/<run id>-<checkpoint>.zip`.
    pub archive: String,
    /// It was there already and holds exactly this checkpoint.
    pub reused: bool,
}

/// The server's folder of packaged checkpoints, `<results_root>/training-packages`.
pub fn packages_folder(profile: &ServerProfile) -> Result<String, String> {
    Ok(format!("{}-packages", training_out(profile)?))
}

/// The command that packages `checkpoint` of a training submitted into `out`, as the dialog
/// shows it and the app runs it. Runs nothing.
pub fn package_command(
    profile: &ServerProfile,
    request: &TrainingRequest,
    out: &str,
    checkpoint: &TrainingCheckpoint,
) -> Result<String, String> {
    if !plain_name(&checkpoint.name) {
        return Err(format!(
            "The checkpoint name {:?} is not a file name the app accepts. Refresh the \
             checkpoints, then choose Evaluate again.",
            checkpoint.name
        ));
    }
    let folder = packages_folder(profile)?;
    let more = [
        format!("--checkpoint={}", checkpoint.name),
        format!("--to={folder}"),
        "--reuse".to_string(),
    ];
    let command = run_folder_command(profile, request, out, "package", &more)?;
    if checkpoint.size_bytes > MAX_CHECKPOINT_BYTES {
        return Err(format!(
            "{} has {} bytes, and the app packages at most 1 GiB on the login node, because the \
             file is read and copied there. Run this command in a job on the cluster, then give \
             the archive it names as the checkpoint of a new evaluation: {command}",
            checkpoint.name, checkpoint.size_bytes
        ));
    }
    Ok(command)
}

/// Runs the confirmed [`package_command`] and returns the archive it wrote or found.
pub fn package_checkpoint(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    request: &TrainingRequest,
    out: &str,
    checkpoint: &TrainingCheckpoint,
    confirmed: &str,
) -> Result<PackagedCheckpoint, String> {
    let command = package_command(profile, request, out, checkpoint)?;
    if command != confirmed {
        return Err(CHANGED.to_string());
    }
    let result = runner
        .run(&command, COMMAND_TIMEOUT, None)
        .map_err(|error| {
            format!(
                "The connection to the cluster was lost or gave no answer: {} The checkpoint may \
                 be packaged. Check the connection, then package it again: a finished package of \
                 this checkpoint is used as it is.",
                sentence(&error)
            )
        })?;
    if !result.success {
        if is_unknown_command(&result) {
            return Err(
                "The cluster's coperceive does not know this `model package` command. Update \
                 coperceive on the cluster (the profile's coperceive command) to 0.2.0 or later, \
                 then try again."
                    .to_string(),
            );
        }
        return Err(format!(
            "The cluster's coperceive did not package the checkpoint: {}",
            refusal(&result)
        ));
    }
    let start = format!("{}/", packages_folder(profile)?);
    let archive = |line: &str, word: &str| {
        let path = line.trim_end().strip_prefix(word)?;
        let name = path.strip_prefix(&start)?;
        let ours = name.starts_with(&format!("{}-", request.run_id)) && name.ends_with(".zip");
        (ours && plain_name(name)).then(|| path.to_string())
    };
    for line in result.stdout.lines() {
        for (word, reused) in [("wrote ", false), ("reused ", true)] {
            if let Some(archive) = archive(line, word) {
                return Ok(PackagedCheckpoint { archive, reused });
            }
        }
    }
    Err(format!(
        "The cluster's coperceive ended without naming the archive. Look in {start} on the \
         cluster, and check that the cluster runs coperceive 0.2.0 or later."
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::training::tests::{cases, checkpoint, profile, request, Fake};

    const OUT: &str = "/results/training";
    const ARCHIVE: &str = "/results/training-packages/train-1790000001-ckpt-2.zip";

    fn command() -> String {
        let checkpoint = checkpoint("ckpt-2.bin");
        package_command(&profile(), &request("plain"), OUT, &checkpoint).unwrap()
    }

    fn package(runner: &Fake, confirmed: &str) -> Result<PackagedCheckpoint, String> {
        let checkpoint = checkpoint("ckpt-2.bin");
        package_checkpoint(
            runner,
            &profile(),
            &request("plain"),
            OUT,
            &checkpoint,
            confirmed,
        )
    }

    #[test]
    fn the_package_command_is_the_committed_one() {
        let argv: Vec<String> =
            serde_json::from_value(cases()["app"]["package"]["argv"].clone()).unwrap();
        assert_eq!(command(), crate::ssh::quote_remote_argv(&argv));
        assert_eq!(
            packages_folder(&profile()).unwrap(),
            cases()["app"]["package"]["to"]
        );
    }

    #[test]
    fn only_the_confirmed_command_runs_and_the_archive_it_names_is_returned() {
        for (word, reused) in [("wrote", false), ("reused", true)] {
            let printed = format!("Welcome\n{word} {ARCHIVE}\n{word} /results/x.json\n");
            let runner = Fake::default().answer("model package", true, &printed, "");
            let packaged = package(&runner, &command()).unwrap();
            assert_eq!(packaged.archive, ARCHIVE);
            assert_eq!(packaged.reused, reused);
            assert_eq!(runner.calls(), [command()]);
        }
        let runner = Fake::default();
        let error = package(&runner, &format!("{} --x", command())).unwrap_err();
        assert_eq!(error, CHANGED);
        assert!(runner.calls().is_empty());
    }

    /// The checkpoint's name comes from the cluster, and the results folder is the user's: the
    /// shell reads each as one word, whatever is in it, and the archive's name is still known.
    #[test]
    fn hostile_names_and_folders_stay_one_word_and_their_archive_is_recognised() {
        let mut profile = profile();
        profile.results_root = "/data/Bob's results é".to_string();
        let out = "/data/Bob's results é/training";
        let to = "/data/Bob's results é/training-packages";
        for name in [
            "-x.bin",
            "--to=x.bin",
            "a b$(id).bin",
            "`id` \"q\" 'x'.bin",
            "$HOME;id&&x|y>z*?.bin",
            "a\\b#c!.bin",
            "é.bin",
        ] {
            let mut argv: Vec<String> =
                serde_json::from_value(cases()["app"]["package"]["argv"].clone()).unwrap();
            for word in &mut argv {
                if word.starts_with("--out=") {
                    *word = format!("--out={out}");
                } else if word.starts_with("--checkpoint=") {
                    *word = format!("--checkpoint={name}");
                } else if word.starts_with("--to=") {
                    *word = format!("--to={to}");
                }
            }
            let (request, checkpoint) = (request("plain"), checkpoint(name));
            let command = package_command(&profile, &request, out, &checkpoint).unwrap();
            assert_eq!(command, crate::ssh::quote_remote_argv(&argv), "{name}");
            #[cfg(unix)]
            assert_eq!(
                crate::training::tests::shell_words(&command),
                argv,
                "{name}"
            );

            let stem = name.strip_suffix(".bin").unwrap();
            let archive = format!("{to}/{}-{stem}.zip", request.run_id);
            let runner =
                Fake::default().answer("model package", true, &format!("wrote {archive}\n"), "");
            let packaged =
                package_checkpoint(&runner, &profile, &request, out, &checkpoint, &command);
            assert_eq!(packaged.unwrap().archive, archive);
            assert_eq!(runner.calls(), [command]);
        }
    }

    #[test]
    fn an_archive_of_another_place_or_run_is_not_taken() {
        for line in [
            "wrote /elsewhere/train-1790000001-ckpt-2.zip",
            "wrote /results/training-packages/../x/train-1790000001-ckpt-2.zip",
            "wrote /results/training-packages/train-2-ckpt-2.zip",
            "",
        ] {
            let runner = Fake::default().answer("model package", true, line, "");
            let error = package(&runner, &command()).unwrap_err();
            assert!(error.contains("without naming the archive"), "{error}");
        }
    }

    #[test]
    fn a_large_checkpoint_and_a_strange_name_are_refused_before_any_command() {
        let mut large = checkpoint("ckpt-2.bin");
        large.size_bytes = MAX_CHECKPOINT_BYTES;
        let allowed = package_command(&profile(), &request("plain"), OUT, &large);
        assert_eq!(allowed.unwrap(), command());
        large.size_bytes += 1;
        let error = package_command(&profile(), &request("plain"), OUT, &large).unwrap_err();
        assert!(
            error.contains("at most 1 GiB") && error.ends_with(&command()),
            "{error}"
        );
        for name in ["../x", "", "a\nb"] {
            let strange = checkpoint(name);
            let error = package_command(&profile(), &request("plain"), OUT, &strange).unwrap_err();
            assert!(error.contains("not a file name the app accepts"), "{error}");
        }
    }

    #[test]
    fn a_refusal_an_old_coperceive_and_a_lost_connection_say_what_to_do() {
        for (stderr, needle) in [
            (
                "/x exists, but it does not hold the files.\n",
                "/x exists, but it does not hold",
            ),
            (
                "x: error: unrecognized arguments: --reuse\n",
                "0.2.0 or later",
            ),
        ] {
            let runner = Fake::default().answer("model package", false, "", stderr);
            let error = package(&runner, &command()).unwrap_err();
            assert!(error.contains(needle), "{error}");
        }
        let error = package(&Fake::default().lost("model package"), &command()).unwrap_err();
        assert!(error.contains("package it again"), "{error}");
    }
}

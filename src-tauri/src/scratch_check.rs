// SPDX-License-Identifier: Apache-2.0
//! Whether a server profile's scratch folder can work, asked on the login node (read-only).
//!
//! The template (`/scratch/$USER/$SLURM_JOB_ID`) is expanded inside the job, so the login node
//! has no folder of that name: a folder literally called `$SLURM_JOB_ID` there is somebody's
//! mistake and says nothing. What is known before a job has its number is the part of the path
//! above it, with `$USER` as the login node knows it. The job makes what is missing with
//! `mkdir -p`, so the deepest folder of that part which exists has to be one the account can
//! write to. When nothing of the path exists on the login node, it may be a disk of the compute
//! nodes or a misspelt path; the login node cannot tell which, and the check says so instead
//! of passing or failing it.
//!
//! No shell ever expands the template: it is one quoted word of the command, and the script
//! only cuts that text and compares it.
//!
//! The plan checks (`run_plan.rs`) and Test connection (`detect.rs`) share this script.

use std::collections::BTreeMap;

use crate::run_plan::PlanCheck;
use crate::ssh::shell_quote;

const JOB_ID: &str = "$SLURM_JOB_ID";

/// The part of a scratch template that is known before the job has its number: the whole
/// template when it does not name `$SLURM_JOB_ID`, else the folder above the first part that
/// does. `$USER` stays as it is; the script replaces it.
pub fn folder_before_the_job(template: &str) -> String {
    let text = template
        .trim()
        .replace("${USER}", "$USER")
        .replace("${SLURM_JOB_ID}", JOB_ID);
    let known = match text.find(JOB_ID) {
        Some(at) => &text[..text[..at].rfind('/').unwrap_or(0)],
        None => text.as_str(),
    };
    match known.trim_end_matches('/') {
        "" => "/".to_string(),
        known => known.to_string(),
    }
}

/// Shell lines that look at `$1`, the text [`folder_before_the_job`] gives. They set `AT`, the
/// deepest existing folder of that path (empty when the login node does not say who `$USER`
/// is), and `OK`: `1` for a folder the account can write to, `0` for one it cannot or for
/// something that is no folder, `unknown` when nothing of the path exists here. They stand
/// inside `sh -c '...'`, so they hold no single quote.
const LOOK: &str = r#"S=$1
D=
U=${USER:-$(id -un 2>/dev/null)}
while :; do
  case $S in
    *"\$USER"*)
      if [ -z "$U" ]; then D=; break; fi
      D=$D${S%%"\$USER"*}$U
      S=${S#*"\$USER"} ;;
    *) D=$D$S; break ;;
  esac
done
AT=$D
case $D in
  /*) while [ ! -e "$AT" ] && [ ! -L "$AT" ]; do AT=${AT%/*}; AT=${AT:-/}; done ;;
esac
if [ -z "$D" ] || { [ "$AT" = / ] && [ "$D" != / ]; }; then OK=unknown
elif [ -d "$AT" ] && [ -w "$AT" ] && [ -x "$AT" ]; then OK=1
else OK=0; fi"#;

/// The plan's check of the scratch template and the results folder. Prints `SCRATCH_OK`,
/// `SCRATCH_AT` and `RESULTS_OK`.
pub fn plan_folders_script(scratch: &str, results: &str) -> String {
    format!(
        "sh -c '# coperceive-check:plan-folders\nset -u\n{LOOK}\n\
         printf \"SCRATCH_OK=%s\\nSCRATCH_AT=%s\\n\" \"$OK\" \"$AT\"\n\
         if [ -d \"$2\" ] && [ -w \"$2\" ]; then echo RESULTS_OK=1; else echo RESULTS_OK=0; fi' \
         sh {} {}",
        shell_quote(&folder_before_the_job(scratch)),
        shell_quote(results)
    )
}

/// Test connection's check of one scratch folder: `WRITABLE`, `NOT_WRITABLE` or `NOT_CHECKED`,
/// then `AT=<folder>`, and for a writable one its free space and the account's quota.
pub fn scratch_check_script(path: &str) -> String {
    format!(
        "sh -c '# coperceive-check:scratch\nset -u\n{LOOK}\n\
         case $OK in\n\
         1) printf \"WRITABLE\\nAT=%s\\n\" \"$AT\"\n\
         df -Pk \"$AT\" 2>/dev/null | tail -n 1\n\
         quota -s 2>/dev/null | head -n 4 ;;\n\
         0) printf \"NOT_WRITABLE\\nAT=%s\\n\" \"$AT\" ;;\n\
         *) echo NOT_CHECKED ;;\n\
         esac' sh {}",
        shell_quote(&folder_before_the_job(path))
    )
}

/// Why a scratch path was not checked, and what that means for a job.
pub fn not_checked_detail(template: &str) -> String {
    format!(
        "The login node cannot check {}: nothing of {} exists there. If it is a disk of the \
         compute nodes, that is expected. If it is misspelt, the job stops at its first step, \
         before the model runs, because its node cannot make the folder.",
        template.trim(),
        folder_before_the_job(template)
    )
}

/// The plan's scratch line from [`plan_folders_script`]'s answer. A path the login node cannot
/// check does not stop the plan, and says that it was not checked.
pub fn scratch_plan_check(template: &str, values: &BTreeMap<String, String>) -> PlanCheck {
    let template = template.trim();
    let at = values.get("SCRATCH_AT").map_or("", String::as_str);
    let state = values.get("SCRATCH_OK").map_or("", String::as_str);
    let detail = match state {
        "1" if at.is_empty() => format!("Template {template} (expanded inside the job)."),
        "1" => format!(
            "Your account can write to {at} on the login node; each job makes its own folder from \
             the template {template}."
        ),
        "unknown" if at.is_empty() => format!(
            "{template} was not checked: the login node does not say which account $USER is."
        ),
        "unknown" => not_checked_detail(template),
        _ if at.is_empty() => format!("Your account cannot write to {template}."),
        _ => format!(
            "{at} is not a folder your account can write to on the login node. A job that has to \
             make its own folder there, from the template {template}, would stop at its first step."
        ),
    };
    let ok = matches!(state, "1" | "unknown");
    PlanCheck {
        name: "scratch".to_string(),
        label: "Scratch folder".to_string(),
        ok,
        not_checked: state == "unknown",
        detail,
        hint: (!ok).then(|| {
            "Correct the scratch folder in the server profile. Ask your administrators which \
             folder your jobs can write to."
                .to_string()
        }),
        duration_ms: 0,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_part_before_the_job_number_is_what_can_be_looked_at() {
        for (template, known) in [
            ("/scratch/$USER/$SLURM_JOB_ID", "/scratch/$USER"),
            ("/scratch/${USER}/${SLURM_JOB_ID}/", "/scratch/$USER"),
            ("/scratch/$USER-$SLURM_JOB_ID/work", "/scratch"),
            ("/scratch/job-${SLURM_JOB_ID}", "/scratch"),
            (" /local/$SLURM_JOB_ID ", "/local"),
            ("/scratch/$USER/", "/scratch/$USER"),
            ("/scratch/fixed", "/scratch/fixed"),
            ("/$SLURM_JOB_ID", "/"),
            ("/", "/"),
        ] {
            assert_eq!(folder_before_the_job(template), known, "{template}");
        }
    }

    #[test]
    fn the_plan_line_says_what_was_looked_at_and_never_passes_what_was_not() {
        let answer = |ok: &str, at: &str| {
            let values = [("SCRATCH_OK", ok), ("SCRATCH_AT", at)]
                .map(|(key, value)| (key.to_string(), value.to_string()));
            scratch_plan_check("/scratch/$USER/$SLURM_JOB_ID", &BTreeMap::from(values))
        };
        let good = answer("1", "/scratch/tester");
        assert!(good.ok && !good.not_checked && good.hint.is_none());
        assert!(good
            .detail
            .starts_with("Your account can write to /scratch/tester on the login node"));
        // A plan saved before this field reads the same, and is written the same.
        let saved = serde_json::to_value(&good).unwrap();
        assert!(saved.get("not_checked").is_none(), "{saved}");
        assert_eq!(serde_json::from_value::<PlanCheck>(saved).unwrap(), good);
        let unknown = answer("unknown", "/");
        assert!(unknown.ok && unknown.not_checked && unknown.hint.is_none());
        assert!(unknown.detail.starts_with(
            "The login node cannot check /scratch/$USER/$SLURM_JOB_ID: nothing of /scratch/$USER exists"
        ));
        let nobody = answer("unknown", "");
        assert!(nobody.not_checked && nobody.detail.contains("which account $USER is"));
        let bad = answer("0", "/scratch");
        assert!(!bad.ok && !bad.not_checked);
        assert!(bad.detail.starts_with("/scratch is not a folder your account can write to"));
        // The login node cannot know whether the cluster makes the job's folder itself.
        assert!(bad.detail.contains("A job that has to make its own folder there"));
        assert!(bad.hint.unwrap().contains("server profile"));
        // An answer without the line is no pass.
        assert!(!scratch_plan_check("/scratch", &BTreeMap::new()).ok);
    }

    /// The scripts as a login shell runs them, in a folder of its own that is removed after.
    #[cfg(unix)]
    mod in_a_shell {
        use super::*;
        use std::fs;
        use std::os::unix::fs::PermissionsExt;
        use std::path::{Path, PathBuf};
        use std::process::Command;

        struct Folder(PathBuf);

        impl Folder {
            fn new(name: &str) -> Self {
                let path = std::env::temp_dir()
                    .join(format!("coperceive-scratch-{name}-{}", std::process::id()));
                let _ = fs::remove_dir_all(&path);
                fs::create_dir_all(&path).unwrap();
                Self(path)
            }

            fn text(&self) -> &str {
                self.0.to_str().unwrap()
            }

            fn make(&self, name: &str, mode: u32) {
                let path = self.0.join(name);
                fs::create_dir_all(&path).unwrap();
                fs::set_permissions(&path, fs::Permissions::from_mode(mode)).unwrap();
            }
        }

        impl Drop for Folder {
            fn drop(&mut self) {
                for entry in fs::read_dir(&self.0).into_iter().flatten().flatten() {
                    if entry.file_type().is_ok_and(|kind| kind.is_dir()) {
                        let _ = fs::set_permissions(entry.path(), fs::Permissions::from_mode(0o700));
                    }
                }
                let _ = fs::remove_dir_all(&self.0);
            }
        }

        fn run(script: &str, folder: &Path) -> String {
            let done = Command::new("sh")
                .args(["-c", script])
                .current_dir(folder)
                .env("USER", "tester")
                .output()
                .unwrap();
            assert!(done.status.success(), "{}", String::from_utf8_lossy(&done.stderr));
            String::from_utf8(done.stdout).unwrap()
        }

        /// `SCRATCH_OK` and `SCRATCH_AT` of the plan's check, which Test connection's first
        /// line must agree with.
        fn look(folder: &Folder, template: &str) -> (String, String) {
            let out = run(&plan_folders_script(template, folder.text()), &folder.0);
            let lines: Vec<&str> = out.lines().collect();
            assert_eq!(lines.len(), 3, "{out}");
            assert_eq!(lines[2], "RESULTS_OK=1");
            let ok = lines[0].strip_prefix("SCRATCH_OK=").unwrap();
            let at = lines[1].strip_prefix("SCRATCH_AT=").unwrap();
            let other = run(&scratch_check_script(template), &folder.0);
            let word = match ok {
                "1" => format!("WRITABLE\nAT={at}\n"),
                "0" => format!("NOT_WRITABLE\nAT={at}\n"),
                _ => "NOT_CHECKED\n".to_string(),
            };
            assert!(other.starts_with(&word), "{template}: {other}");
            (ok.to_string(), at.to_string())
        }

        #[test]
        fn a_stray_folder_with_the_variables_literal_name_says_nothing() {
            let folder = Folder::new("stray");
            let root = folder.text();
            // Somebody else's, as far as this account can tell: it may not even be entered.
            folder.make("$SLURM_JOB_ID", 0o000);
            folder.make("$USER", 0o000);
            folder.make("tester", 0o700);
            let here = root.to_string();
            assert_eq!(look(&folder, &format!("{root}/$SLURM_JOB_ID")), ("1".into(), here.clone()));
            assert_eq!(look(&folder, &format!("{root}/${{SLURM_JOB_ID}}/x")), ("1".into(), here));
            let mine = format!("{root}/tester");
            for template in ["$USER/$SLURM_JOB_ID", "${USER}/run-$SLURM_JOB_ID", "$USER"] {
                assert_eq!(look(&folder, &format!("{root}/{template}")), ("1".into(), mine.clone()));
            }
        }

        #[test]
        fn a_folder_the_job_can_make_passes_and_one_it_cannot_is_found() {
            let folder = Folder::new("parents");
            let root = folder.text();
            // The job makes both levels: `mkdir -p`.
            let missing = format!("{root}/$USER/deep/$SLURM_JOB_ID");
            assert_eq!(look(&folder, &missing), ("1".into(), root.to_string()));
            // A file, and a link to nothing, where a folder has to be.
            fs::write(folder.0.join("tester"), "").unwrap();
            assert_eq!(look(&folder, &missing), ("0".into(), format!("{root}/tester")));
            std::os::unix::fs::symlink(folder.0.join("gone"), folder.0.join("link")).unwrap();
            let link = format!("{root}/link");
            assert_eq!(look(&folder, &format!("{link}/$SLURM_JOB_ID")), ("0".into(), link));
            // A parent the account may not write to, itself and for a folder missing in it. An
            // administrator's account can write anywhere, so the shell says what it can do here.
            folder.make("closed", 0o555);
            let closed = format!("{root}/closed");
            let probe = format!("if [ -w {} ]; then echo 1; else echo 0; fi", shell_quote(&closed));
            let expected = (run(&probe, &folder.0).trim().to_string(), closed.clone());
            assert_eq!(look(&folder, &format!("{closed}/$SLURM_JOB_ID")), expected);
            assert_eq!(look(&folder, &format!("{closed}/$USER/$SLURM_JOB_ID")), expected);
        }

        #[test]
        fn a_path_the_login_node_does_not_have_is_not_checked() {
            let folder = Folder::new("absent");
            let template = "/coperceive-no-such-disk/$USER/$SLURM_JOB_ID";
            assert_eq!(look(&folder, template), ("unknown".into(), "/".into()));
        }

        #[test]
        fn no_text_of_the_template_is_ever_run_or_expanded() {
            let folder = Folder::new("hostile");
            let root = folder.text();
            for text in [
                "it's; touch marker; '",
                "$(touch marker)",
                "`touch marker`",
                "a b \"$HOME\" * ${IFS}",
                "-n",
            ] {
                let (ok, at) = look(&folder, &format!("{root}/{text}"));
                assert_eq!((ok.as_str(), at.as_str()), ("1", root), "{text}");
                folder.make(text, 0o700);
                assert_eq!(look(&folder, &format!("{root}/{text}")).1, format!("{root}/{text}"));
                assert!(!folder.0.join("marker").exists(), "{text}");
            }
        }
    }
}

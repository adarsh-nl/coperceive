// SPDX-License-Identifier: Apache-2.0
//! A model codebase registered by git address and full commit, and the command that clones
//! it into the profile's results folder.
//!
//! Registering and cloning run no code from the repository; running a model from the clone
//! later does, under the user's own account. The command is a fixed script plus four
//! positional values quoted with [`crate::ssh::quote_remote_argv`], the same shape as
//! `logs_dir_script` in `job_submit.rs`. The CLI builds the same text in
//! `coperceive/models/codebase.py`; `tests/fixtures/model_code/vectors.json` holds both to
//! it, and to the same refusal messages.

use crate::ssh::quote_remote_argv;

/// The forges a repository can be registered on: host and the short name a capsule stores
/// (a capsule never holds a host name). The clone address is rebuilt from this table.
pub const FORGES: [(&str, &str); 1] = [("github.com", "github")];
/// The folder under the results root that holds every clone.
pub const WORK_FOLDER: &str = "coperceive-models";
const MAX_URL: usize = 300;
/// Unicode's White_Space characters outside the control range, as a fixed list so the app
/// and the CLI refuse the same text whatever Unicode version each runtime knows.
const WHITE_SPACE: &str = concat!(
    "\u{20}\u{a0}\u{1680}\u{2000}\u{2001}\u{2002}\u{2003}\u{2004}\u{2005}\u{2006}",
    "\u{2007}\u{2008}\u{2009}\u{200a}\u{2028}\u{2029}\u{202f}\u{205f}\u{3000}",
);

/// One line of POSIX sh with no single quote and no '!' (a csh login shell expands it even
/// inside single quotes). `$1` is the clone folder, `$2` the address, `$3` the commit, `$4` the
/// registered interpreter (empty for the plugin manifest's own), which a checked clone gets
/// recorded beside it in `<clone folder>.python`. git sees none of the user's git configuration
/// or askpass program and none of the variables that pick another repository; files are created
/// writable by the user only, and each is at most 4194304 blocks of 512 bytes (2 GiB).
pub const CLONE_SCRIPT: &str = concat!(
    r#"set -eu; umask 022; t=$1; u=$2; c=$3; p=$4; unset GIT_DIR GIT_WORK_TREE "#,
    r#"GIT_INDEX_FILE GIT_OBJECT_DIRECTORY GIT_ALTERNATE_OBJECT_DIRECTORIES GIT_COMMON_DIR "#,
    r#"GIT_CONFIG_PARAMETERS GIT_CONFIG_COUNT; export GIT_TERMINAL_PROMPT=0 GIT_ASKPASS= "#,
    r#"GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null GIT_LFS_SKIP_SMUDGE=1; ulimit -f "#,
    r#"4194304 2>/dev/null || :; set -- git -c core.hooksPath=/dev/null -c core.fsmonitor=false "#,
    r#"-c core.askPass= -c credential.helper= -c http.extraHeader= -c protocol.allow=never -c "#,
    r#"protocol.https.allow=always -c submodule.recurse=false -c http.lowSpeedLimit=1000 -c "#,
    r#"http.lowSpeedTime=60; if command -v timeout >/dev/null 2>&1; then set -- timeout 600 "#,
    r#""$@"; fi; if [ -e "$t" ] || [ -L "$t" ]; then [ -d "$t/.git" ] || { echo "coperceive: $t "#,
    r#"exists and is not a git clone. Move it away, then run this command again." >&2; exit 3; "#,
    r#"}; echo "coperceive: checking the clone that is already in $t"; else mkdir -p -- "#,
    r#""${t%/*}"; "$@" clone --quiet --no-checkout --no-recurse-submodules --filter=blob:none -- "#,
    r#""$u" "$t" || { echo "coperceive: cloning $u failed, took longer than 600 seconds or "#,
    r#"reached the file size limit (see the message above). Nothing was run; check the address "#,
    r#"and the network of this machine, then run this command again." >&2; exit 7; }; "$@" -C "#,
    r#""$t" checkout --quiet --detach "$c" || { echo "coperceive: commit $c could not be checked "#,
    r#"out from $u (it is not in the repository, or downloading or writing its files failed). "#,
    r#"Nothing was run; remove the folder $t, check the commit and the network, then run this "#,
    r#"command again." >&2; exit 4; }; fi; i=$(id -u); w=$(find "${t%/*/*/*/*}" "${t%/*/*/*}" "#,
    r#""${t%/*/*}" "${t%/*}" -prune -type l -print -o -perm -020 -print -o -perm -002 -print -o "#,
    r#"-user "$i" -o -print && find -H "$t" -type l -user "$i" -o -perm -020 -print -o -perm "#,
    r#"-002 -print -o -user "$i" -o -print) || w=unreadable; [ -z "$w" ] || { echo "coperceive: "#,
    r#"$t, or a folder above it up to coperceive-models, can be changed by another account "#,
    r#"(writable by the group or by others, or owned by another account), or a folder above it "#,
    r#"is a symbolic link. Nothing in it was run; remove that folder, make the folders above it "#,
    r#"real folders (not symbolic links) writable by you only (chmod go-w), then run this "#,
    r#"command again." >&2; exit 8; }; h=$("$@" -C "$t" rev-parse --verify HEAD) || h=unknown; "#,
    r#"[ "$h" = "$c" ] "#,
    r#"|| { echo "coperceive: $t is at commit $h, not at the registered commit $c. Remove that "#,
    r#"folder and run this command again; nothing in it was run." >&2; exit 5; }; s=$("$@" -C "#,
    r#""$t" status --porcelain --untracked-files=all --ignored) || s=unreadable; [ -z "$s" ] || "#,
    r#"{ echo "coperceive: $t has changed, added, deleted or ignored files, so it is not exactly "#,
    r#"the registered commit. Remove that folder and run this command again; nothing in it was "#,
    r#"run." >&2; exit 6; }; echo "$p" > "$t.python" || { echo "coperceive: the interpreter "#,
    r#"could not be recorded in $t.python. Make that path a file you can write, then run this "#,
    r#"command again; nothing in the clone was run." >&2; exit 9; }; echo "coperceive: $t is at "#,
    r#"commit $c with no changes.""#,
);

/// Every refusal, by key. The texts never repeat the refused value.
pub const MESSAGES: [(&str, &str); 16] = [
    (
        "url_empty",
        "No repository address was given. Give the repository's https address, for example \
         https://github.com/<owner>/<repository>.",
    ),
    (
        "url_long",
        "The repository address is longer than 300 characters. Give the repository's https \
         address, for example https://github.com/<owner>/<repository>.",
    ),
    (
        "url_space",
        "The repository address contains a space, a line break or another control character. \
         Type the address without them.",
    ),
    (
        "url_ascii",
        "The repository address contains a character outside ASCII. Type the address with plain \
         ASCII characters, as the forge shows it.",
    ),
    (
        "url_option",
        "The repository address starts with '-', which git would read as an option. Give the \
         repository's https address, for example https://github.com/<owner>/<repository>.",
    ),
    (
        "url_scheme",
        "Only https addresses can be registered, for example \
         https://github.com/<owner>/<repository>. SSH, git, http, file and ext:: addresses are \
         refused: cloning must not ask for a key, run a command or use a connection without \
         encryption.",
    ),
    (
        "url_credentials",
        "The repository address has an '@' before the host, which is how a user name or a token \
         is put into an address. Remove it: only public repositories can be registered, and no \
         credential is ever stored.",
    ),
    (
        "url_port",
        "The repository address names a port. Give the address without one, for example \
         https://github.com/<owner>/<repository>.",
    ),
    (
        "url_host",
        "Only repositories on github.com can be registered in this version. Give the github.com \
         address of the repository, or of a mirror of it there.",
    ),
    (
        "url_path",
        "The repository address must have the form https://github.com/<owner>/<repository>, \
         optionally ending in .git, with nothing after the repository name (no branch, folder, \
         query or fragment).",
    ),
    (
        "url_name",
        "The owner and the repository name may hold only ASCII letters, digits, '_' and '-', \
         start with a letter or a digit (the repository name may also start with '_') and be at \
         most 100 characters long. A name with a dot cannot be recorded in an experiment, so \
         such a repository cannot be registered.",
    ),
    (
        "commit",
        "The commit must be the full 40-character commit id in lowercase hexadecimal, as git \
         rev-parse HEAD prints it. A branch, a tag or a short id is refused, because it can \
         point to another commit later.",
    ),
    (
        "package",
        "The package must be the top-level Python package to import from the repository, for \
         example opencood: ASCII letters, digits and '_', not starting with a digit, at most 100 \
         characters, without a dot.",
    ),
    (
        "python",
        "The interpreter must be a full path on the cluster that starts with '/' and has no \
         space, line break, control character, '$', backtick, double quote, backslash or '!'. \
         Leave it empty to use the plugin's own interpreter.",
    ),
    (
        "results_root",
        "The results folder must be a full path on the cluster that starts with '/', with no \
         '..' segment and no space, control character, quote, '!', '#', '$', backtick or \
         backslash. The clone goes into its coperceive-models folder.",
    ),
    (
        "target",
        "The clone folder would not be inside the results folder's coperceive-models folder, so \
         no command was built. Register the repository again.",
    ),
];

fn refuse(key: &str) -> String {
    MESSAGES
        .iter()
        .find(|(name, _)| *name == key)
        .map_or_else(|| key.to_string(), |(_, text)| (*text).to_string())
}

/// A codebase to clone and import: where it is, the pinned commit, what to import.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CodeRegistration {
    pub forge: String,
    pub host: String,
    pub owner: String,
    pub name: String,
    pub commit: String,
    pub package: String,
    /// The interpreter to run the model with; `None` is the plugin's own.
    pub python: Option<String>,
}

impl CodeRegistration {
    /// The address git is given, rebuilt from the checked parts (never the typed text).
    pub fn clone_url(&self) -> String {
        format!("https://{}/{}/{}.git", self.host, self.owner, self.name)
    }
}

/// A checked registration, its clone folder and the exact command, which nothing runs yet.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ClonePlan {
    pub registration: CodeRegistration,
    pub target: String,
    pub command: String,
}

/// Checks a registration. `python` empty or `None` means the plugin's own interpreter.
pub fn register(
    url: &str,
    commit: &str,
    package: &str,
    python: Option<&str>,
) -> Result<CodeRegistration, String> {
    let (forge, host, owner, name) = address(url)?;
    check_commit(commit)?;
    check_package(package)?;
    Ok(CodeRegistration {
        forge,
        host,
        owner,
        name,
        commit: commit.to_string(),
        package: package.to_string(),
        python: interpreter(python)?,
    })
}

/// Every refusal of a registration, with the field it belongs to (`url`, `commit`, `package`,
/// `python`), so that a form can show them all at once. [`register`] stops at the first.
pub fn problems(
    url: &str,
    commit: &str,
    package: &str,
    python: Option<&str>,
) -> Vec<(&'static str, String)> {
    [
        ("url", address(url).map(|_| ())),
        ("commit", check_commit(commit)),
        ("package", check_package(package)),
        ("python", interpreter(python).map(|_| ())),
    ]
    .into_iter()
    .filter_map(|(field, checked)| checked.err().map(|message| (field, message)))
    .collect()
}

fn check_commit(commit: &str) -> Result<(), String> {
    let hex = |b: u8| b.is_ascii_digit() || (b'a'..=b'f').contains(&b);
    if commit.len() != 40 || !commit.bytes().all(hex) {
        return Err(refuse("commit"));
    }
    Ok(())
}

fn check_package(package: &str) -> Result<(), String> {
    let start = |c: char| c.is_ascii_alphabetic() || c == '_';
    let rest = |c: char| c.is_ascii_alphanumeric() || c == '_';
    if !token(package, start, rest) {
        return Err(refuse("package"));
    }
    Ok(())
}

/// `<results_root>/coperceive-models`, after the same checks the CLI applies.
pub fn work_area(results_root: &str) -> Result<String, String> {
    let forbidden = |c: char| unsafe_char(c) || "$`\"\\'#!".contains(c);
    let up = results_root.split('/').any(|part| part == "..");
    if !results_root.starts_with('/') || results_root.chars().any(forbidden) || up {
        return Err(refuse("results_root"));
    }
    let mut parts: Vec<&str> = results_root
        .split('/')
        .filter(|part| !part.is_empty() && *part != ".")
        .collect();
    parts.push(WORK_FOLDER);
    Ok(format!("/{}", parts.join("/")))
}

/// The clone folder: only the host, owner, name and commit, under the work area.
pub fn clone_target(code: &CodeRegistration, results_root: &str) -> Result<String, String> {
    let parts = [
        code.host.as_str(),
        code.owner.as_str(),
        code.name.as_str(),
        code.commit.as_str(),
    ];
    inside(&work_area(results_root)?, &parts)
}

/// Checks everything, then builds the command. Nothing runs.
pub fn plan_clone(
    url: &str,
    commit: &str,
    package: &str,
    python: Option<&str>,
    results_root: &str,
) -> Result<ClonePlan, String> {
    let registration = register(url, commit, package, python)?;
    let target = clone_target(&registration, results_root)?;
    let argv = [
        "sh".to_string(),
        "-c".to_string(),
        CLONE_SCRIPT.to_string(),
        "sh".to_string(),
        target.clone(),
        registration.clone_url(),
        registration.commit.clone(),
        registration.python.clone().unwrap_or_default(),
    ];
    Ok(ClonePlan {
        command: quote_remote_argv(&argv),
        registration,
        target,
    })
}

fn address(url: &str) -> Result<(String, String, String, String), String> {
    if url.is_empty() {
        return Err(refuse("url_empty"));
    }
    if url.chars().count() > MAX_URL {
        return Err(refuse("url_long"));
    }
    if url.chars().any(|c| (c as u32) <= 0x20 || c as u32 == 0x7f) {
        return Err(refuse("url_space"));
    }
    if !url.is_ascii() {
        return Err(refuse("url_ascii"));
    }
    if url.starts_with('-') {
        return Err(refuse("url_option"));
    }
    if !url
        .get(..8)
        .is_some_and(|scheme| scheme.eq_ignore_ascii_case("https://"))
    {
        return Err(refuse("url_scheme"));
    }
    let rest = &url[8..];
    let (authority, path) = rest.split_once('/').unwrap_or((rest, ""));
    if authority.contains('@') {
        return Err(refuse("url_credentials"));
    }
    if authority.contains(':') {
        return Err(refuse("url_port"));
    }
    let host = authority.to_ascii_lowercase();
    let Some((_, forge)) = FORGES.iter().find(|(known, _)| *known == host) else {
        return Err(refuse("url_host"));
    };
    let path = path.strip_suffix('/').unwrap_or(path);
    let path = path.strip_suffix(".git").unwrap_or(path);
    let parts: Vec<&str> = path.split('/').collect();
    if parts.len() != 2 || path.contains('?') || path.contains('#') {
        return Err(refuse("url_path"));
    }
    let word = |c: char| c.is_ascii_alphanumeric() || c == '_' || c == '-';
    let owner_ok = token(parts[0], |c| c.is_ascii_alphanumeric(), word);
    let name_ok = token(parts[1], |c| c.is_ascii_alphanumeric() || c == '_', word);
    if !owner_ok || !name_ok {
        return Err(refuse("url_name"));
    }
    Ok((
        (*forge).to_string(),
        host,
        parts[0].to_string(),
        parts[1].to_string(),
    ))
}

/// One to 100 characters: a first one that `first` allows, then ones `rest` allows.
fn token(text: &str, first: impl Fn(char) -> bool, rest: impl Fn(char) -> bool) -> bool {
    let mut chars = text.chars();
    chars.next().is_some_and(first) && text.chars().count() <= 100 && chars.all(rest)
}

fn interpreter(python: Option<&str>) -> Result<Option<String>, String> {
    let Some(python) = python.filter(|python| !python.is_empty()) else {
        return Ok(None);
    };
    // '!' too: the interpreter is a value of the clone command, which a csh login shell would
    // expand even inside single quotes.
    let forbidden = |c: char| unsafe_char(c) || "$`\"\\!".contains(c);
    if !python.starts_with('/') || python.chars().any(forbidden) {
        return Err(refuse("python"));
    }
    Ok(Some(python.to_string()))
}

/// A control character (C0, DEL, C1) or a white-space character.
fn unsafe_char(c: char) -> bool {
    let code = c as u32;
    code < 0x20 || (0x7f..=0x9f).contains(&code) || WHITE_SPACE.contains(c)
}

/// `work` joined with `parts`, refused unless every part is one plain segment.
fn inside(work: &str, parts: &[&str]) -> Result<String, String> {
    if parts
        .iter()
        .any(|part| matches!(*part, "" | "." | "..") || part.contains('/'))
    {
        return Err(refuse("target"));
    }
    let target = format!("{work}/{}", parts.join("/"));
    if !target.starts_with(&format!("{work}/")) {
        return Err(refuse("target"));
    }
    Ok(target)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::Value;

    /// The cases tests/test_model_codebase.py reads too.
    const VECTORS: &str = include_str!(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../tests/fixtures/model_code/vectors.json"
    ));

    fn vectors() -> Value {
        serde_json::from_str(VECTORS).expect("vectors.json")
    }

    fn text(case: &Value, key: &str) -> String {
        case[key]
            .as_str()
            .unwrap_or_else(|| panic!("{key}"))
            .to_string()
    }

    fn plan(case: &Value) -> Result<ClonePlan, String> {
        plan_clone(
            &text(case, "url"),
            &text(case, "commit"),
            &text(case, "package"),
            case["python"].as_str(),
            &text(case, "results_root"),
        )
    }

    #[test]
    fn the_script_and_the_messages_are_the_shared_ones() {
        let vectors = vectors();
        assert_eq!(vectors["script"], CLONE_SCRIPT);
        let messages = vectors["messages"].as_object().expect("messages");
        assert_eq!(messages.len(), MESSAGES.len());
        for (key, message) in MESSAGES {
            assert_eq!(messages[key], message, "{key}");
        }
        for unwanted in ['\'', '!', '\n'] {
            assert!(!CLONE_SCRIPT.contains(unwanted), "{unwanted:?}");
        }
    }

    #[test]
    fn accepted_vectors_build_the_shared_folder_and_command() {
        let vectors = vectors();
        let accepted = vectors["accepted"].as_array().expect("accepted");
        assert!(accepted.len() >= 4);
        for case in accepted {
            let plan = match plan(case) {
                Ok(plan) => plan,
                Err(error) => panic!("{}: {error}", case["name"]),
            };
            assert_eq!(plan.target, text(case, "target"), "{}", case["name"]);
            assert_eq!(plan.registration.clone_url(), text(case, "clone_url"));
            let expected = format!("sh -c '{CLONE_SCRIPT}' sh {}", text(case, "args"));
            assert_eq!(plan.command, expected, "{}", case["name"]);
            let code = &case["code"];
            let registration = &plan.registration;
            assert_eq!(registration.forge, text(code, "forge"));
            assert_eq!(registration.owner, text(code, "owner"));
            assert_eq!(registration.name, text(code, "name"));
            assert_eq!(registration.commit, text(code, "commit"));
            assert_eq!(registration.package, text(code, "package"));
            let python = case["python"].as_str().filter(|python| !python.is_empty());
            assert_eq!(registration.python.as_deref(), python);
        }
    }

    #[test]
    fn refused_vectors_give_the_shared_message() {
        let vectors = vectors();
        for case in vectors["refused"].as_array().expect("refused") {
            let key = text(case, "message");
            let message = vectors["messages"][&key].as_str().expect("a message key");
            match plan(case) {
                Ok(plan) => panic!("{} was accepted: {}", case["name"], plan.command),
                Err(error) => assert_eq!(error, message, "{}", case["name"]),
            }
        }
    }

    #[test]
    fn a_form_gets_every_problem_with_its_field_and_the_shared_text() {
        let named = |field, key| (field, refuse(key));
        assert_eq!(
            problems("git@github.com:o/r", "main", "a.b", Some("python3")),
            [
                named("url", "url_scheme"),
                named("commit", "commit"),
                named("package", "package"),
                named("python", "python"),
            ]
        );
        let url = "https://github.com/o/r";
        let commit = "0123456789abcdef0123456789abcdef01234567";
        assert!(problems(url, commit, "pkg", Some("")).is_empty());
        // The registration refuses a value exactly when the form names its problem.
        for case in vectors()["refused"].as_array().expect("refused") {
            let key = text(case, "message");
            let (url, commit) = (text(case, "url"), text(case, "commit"));
            let found = problems(
                &url,
                &commit,
                &text(case, "package"),
                case["python"].as_str(),
            );
            if key != "results_root" {
                assert!(
                    found.iter().any(|(_, message)| *message == refuse(&key)),
                    "{key}: {found:?}"
                );
            }
        }
    }

    #[test]
    fn a_long_address_is_refused() {
        let url = format!("https://github.com/o/{}", "r".repeat(290));
        let commit = "0123456789abcdef0123456789abcdef01234567";
        assert_eq!(register(&url, commit, "pkg", None), Err(refuse("url_long")));
    }

    #[test]
    fn the_folder_cannot_leave_the_work_area() {
        let work = "/data/runs/coperceive-models";
        for parts in [
            ["github.com", "..", "r", "c"],
            ["github.com", "o/../..", "r", "c"],
            ["", "o", "r", "c"],
            ["github.com", "o", ".", "c"],
        ] {
            assert_eq!(inside(work, &parts), Err(refuse("target")), "{parts:?}");
        }
        assert_eq!(
            inside(work, &["github.com", "o", "r", "c"]).as_deref(),
            Ok("/data/runs/coperceive-models/github.com/o/r/c")
        );
    }
}

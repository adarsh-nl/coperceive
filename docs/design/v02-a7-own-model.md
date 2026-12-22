# v0.2 A7: bring your own model

Design note for item A7. It ships in A7's first part (a7a) and is kept up to date by the later parts. The user-facing page is `docs/guides/own-model.md`. Code is cited as `path` and symbol. **Unverified** means read but not run or measured.

## 1. What A7 asks

Register a git address and a commit of a codebase that implements the OpenCOOD model interface. The app records them in the experiment. The cluster clones that exact commit into the work area. Weights load strictly, pickle only with explicit trust. The confirmation dialog shows the commit and the trust settings. Running such a model runs that repository's code: this note says how that is scoped to the user's own cluster account, pinned and visible (section 6).

## 2. What exists

| Piece | Where | What it gives A7 |
|---|---|---|
| Manifest from a file | `coperceive/models/registry.py` `resolve_manifest` (`--manifest`) | The CLI can run a plugin that is not installed. The app takes manifests only from the cluster's `model list --json`. |
| Custom pipelines | `coperceive/hpc/pipeline.py`, ADR 0015 section 3c | A script plus an argument schema inside the profile's code or data roots. A registered codebase is a different thing: pinned code behind the OpenCOOD plugin's seam, scored by coperceive. The app should list both under one "bring your own" entry (a7c decides the wording). |
| Strict weights, pickle trust | `plugins/opencood/coperceive_opencood_model/opencood_engine.py`, `model.yaml` options `allow_partial_weights`, `trust_checkpoint_pickle` | Both default to off. They do not limit what an imported package does. |
| Foreign codebases at a pinned commit | `scripts/hpc/zoo_strict_load.py` `--codebase NAME=SRC:PACKAGE[:PYTHON]` | The precedent for a source root, a package name and an interpreter per codebase, and for refusing a package imported from elsewhere. |
| No downloads in job scripts | `src-tauri/src/run_plan.rs` (contract-check script refuses `git clone` when `compute_has_internet` is false), ADR 0015 | Unchanged. The clone is a login-node step, not a job step. |
| Where code came from | capsule `experiment.model.code` (`coperceive/repro/experiment.py` `Repository`) | `{forge, owner, name, commit}`, no address. |
| Confirm-command dialog | `web/src/desktop/components/ConfirmCommandDialog.tsx`, `docs/design/v02-a3c-confirm-dialog.md` | Shows the exact command, focus on Cancel; `details` is where the commit and the trust settings go. |
| Quoting | `src-tauri/src/ssh.rs` `shell_quote`, `quote_remote_argv`; `job_submit.rs` `logs_dir_script` | A fixed `sh -c` script with positional values. |

## 3. The parts

| Part | Content |
|---|---|
| **a7a** (this PR) | This note with the Security section. The registration (address, full commit, package, optional interpreter) with its checks in Python and Rust. `model.code.package` in the capsule. The clone command, built by both sides from one set of shared cases. `coperceive model clone` (prints; runs only with `--run`). The guide page. |
| **a7b** | The OpenCOOD plugin's options for a code folder and a package name, applied by the worker before it imports, with a check that the package was imported from that folder; the clone check of a7a repeated just before the import, and nothing written into the clone (no bytecode cache, no build products), since that check refuses any file the commit does not have; the commit the worker imported reported in `hello` and recorded in `run.json` provenance; the safe config reader and `OrderedDict` configs. The run's interpreter from the registration. Whether a build step (compiled extensions) runs in the job. |
| **a7c** | The app: a register form, the clone as a confirmed SSH action on the login node through the shared dialog (command, commit, package, interpreter), the run dialog's details with the commit and both trust settings, the experiment wiring, the app's half of the docs. The Rust module of a7a (`src-tauri/src/model_code.rs`) is its builder. |

## 4. The registration (a7a)

- **Address.** https only, on a known forge (a table: `github.com` is the only row). Refused: empty, longer than 300 characters, any space or ASCII control character, anything outside ASCII (so no look-alike host), a leading `-`, any other scheme (`ssh://`, `git@host:`, `git://`, `http://`, `file://`, `ext::`), an `@` before the host (a user name or token), a port, another host, a path that is not `<owner>/<repository>` with an optional `.git` and final `/`, a query or fragment, and an owner or name outside the capsule's patterns (letters, digits, `_`, `-`; no dot). The address git gets is rebuilt from the checked parts: `https://<host>/<owner>/<name>.git`. The typed text never reaches a shell.
- **SSH addresses are refused.** An SSH clone would ask for or use a key, and `ext::` and SSH options can run commands. Private repositories are therefore not supported in this version: a mirror on the forge, or a public fork, works.
- **Commit.** Exactly 40 lowercase hexadecimal characters. A branch, a tag, `HEAD` or a short id is refused, because it can name another commit later.
- **Package.** The top-level Python package to import (`opencood`, `v2xvit`): letters, digits and `_`, not starting with a digit, no dot (a dotted name is host-shaped to the capsule's leak scan).
- **Interpreter** (optional). A full path without spaces, control characters, `$`, backtick, double quote or backslash. Checked and printed only; nothing stores it. It is a path on one site, so the experiment does not hold it: a run sets it with its own interpreter option, which the job spec records as its `plugin_python` binding (a7b).
- **In the experiment.** `experiment.model.code` is `{forge, owner, name, commit, package}`. `package` is new and **optional** (format change, version 2, both schema copies): it is left out while unknown, so every capsule written before keeps its JSON and its experiment id. The capsule format's rule is "every key required, unknown is null"; this is the one exception inside the experiment block, for that reason. `coperceive.models.codebase.from_repository` turns the record back into a checked registration.
- **Messages** say what happened and what to do, and never repeat the refused value (a control character would be printed to a terminal).

## 5. The clone command

`sh -c '<script>' sh <folder> <address> <commit>`: a fixed one-line script, the three values as positional parameters, each quoted by the app's `shell_quote` rule (the CLI has a byte-identical copy, `codebase.shell_quote`). The script holds no single quote and no `!`, so it is one word for any POSIX login shell and safe from csh history expansion.

- **Folder**: `<results_root>/coperceive-models/<host>/<owner>/<name>/<commit>`. Only the four checked tokens, each one plain path segment, are joined to the work area, and the result is checked to stay under it. The results folder passes the character rules of the app's `validate_results_root` (full path, no `..`, no space, quote, `#`, `$`, backtick, backslash or control character) and, in addition, has no `!`, because the app (a7c) sends this command through the login shell and a csh shell expands `!` even inside single quotes. It is normalised.
- **Environment**: `umask 022`, so everything the command creates is writable by the user only. `GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE`, `GIT_OBJECT_DIRECTORY`, `GIT_ALTERNATE_OBJECT_DIRECTORIES`, `GIT_COMMON_DIR`, `GIT_CONFIG_PARAMETERS` and `GIT_CONFIG_COUNT` are unset, so no variable of the user's shell picks another repository or adds configuration. Exported: `GIT_TERMINAL_PROMPT=0`, `GIT_ASKPASS=` (set and empty: git then runs no askpass program, neither this one nor `core.askPass` nor `SSH_ASKPASS`), `GIT_CONFIG_NOSYSTEM=1` and `GIT_CONFIG_GLOBAL=/dev/null` (the system and the user's own git configuration files are not read), `GIT_LFS_SKIP_SMUDGE=1`.
- **git**: every call gets `-c core.hooksPath=/dev/null -c core.fsmonitor=false -c core.askPass= -c credential.helper= -c http.extraHeader= -c protocol.allow=never -c protocol.https.allow=always -c submodule.recurse=false -c http.lowSpeedLimit=1000 -c http.lowSpeedTime=60`. The clone is `clone --quiet --no-checkout --no-recurse-submodules --filter=blob:none -- <address> <folder>`, then `checkout --quiet --detach <commit>`. What each switch and variable does is taken from git's documentation and source, not tried against a real git yet (unverified until the real verification).
- **Bounds**: each git step runs under `timeout 600` where the `timeout` program exists; git aborts a transfer slower than 1,000 bytes a second for 60 seconds; `ulimit -f 4194304` limits every file the command writes to 4,194,304 blocks of 512 bytes (2 GiB) in a POSIX shell (a shell that counted 1,024-byte blocks would make it 4 GiB; unverified on csh-family and old shells), which bounds the pack files git downloads. The total size of a clone has no bound: no client-side size limit of git for a clone is known to us (unverified), and a per-file limit is the bound a POSIX shell offers. `--filter=blob:none` fetches file contents only for the checked-out commit when the server supports partial clone; otherwise git falls back to a full clone (unverified on a real server). The CLI starts the command in its own process group and stops that group if the whole command passes 2,460 seconds or on Ctrl-C; a git step that runs under `timeout` sits in `timeout`'s own process group (coreutils' documented behaviour, not tried) and then ends at its own 600-second limit.
- **Check, every time**: first, every path from the `coperceive-models` folder down to the clone and everything in the clone must be owned by the user and not writable by the group or by others, else exit 8, and no git runs in that folder. A symbolic link inside the clone is judged by its owner only; a symbolic link in place of `coperceive-models` or of a folder between it and the clone is refused on Linux, where a link's mode bits read as writable by all (as `find` documents it; not tried), and a clone folder that is itself your own symbolic link is not followed, so the files behind it are not checked (only you can put one there, since its parent must be yours alone). Then `rev-parse --verify HEAD` must equal the commit and `status --porcelain --untracked-files=all --ignored` must be empty, so a changed, deleted, untracked or ignored file is refused. Exit codes: 3 the folder exists and is not a clone, 4 the commit could not be checked out (not in the repository, or downloading or writing its files failed), 5 another commit (or `HEAD` unreadable), 6 changed, added, deleted or ignored files (or the status unreadable), 7 the clone failed, 8 another account could change the folder. Each comes with a line that says what to do. It never deletes anything. An existing correct clone is reused without a new clone; that the reuse makes no network request at all is unverified until the real verification measures it.
- **Where it runs.** On the machine where the command is run: the CLI runs it only with `--run`; the app (a7c) sends the same text over the user's SSH connection to the login node, after the dialog. Compute nodes are not used, so the job-script refusal of `git clone` on a profile without internet on compute nodes stays as it is.

## 6. Security

Running a model from a registered codebase **runs that repository's code, by design.** The plugin imports the registered package, so its Python runs with all the rights of your cluster account: it can read and change whatever your account can read and change (home, results, datasets, other projects), use the network where the node has one, and start processes or jobs. Strict weight loading and the pickle trust switch do not limit this; they decide how a checkpoint is read, after the package is already imported. Pinning makes what runs fixed and visible; it does not make it safe. Register only code you would run by hand.

How it is scoped:

1. **Your account only.** The clone and every later run happen under your own cluster account, through your own SSH login or your own shell on the cluster. coperceive adds no service, port, token or shared account. Other users are affected only as far as your account can affect them.
2. **Nothing automatic.** The CLI prints the exact command and runs nothing without `--run`. The app (a7c) shows the exact command in the confirm-command dialog, with the focus on Cancel, and runs it only on the confirm button; the run dialog shows the commit, the package, the interpreter and both trust settings. No step clones, builds or imports in the background.
3. **Cloning runs no repository code.** Hooks are switched off (the remote cannot send hooks, and `core.hooksPath=/dev/null` also ignores any your own git template would install), submodules are not fetched, LFS content is not downloaded, file-system monitor programs are off, and only the https transport is allowed (also for any fetch git makes inside the command). Nothing is built or imported by a7a.
4. **Your own git set-up is left out.** git reads neither the system nor your own git configuration files, no configuration passed in the environment (`GIT_CONFIG_PARAMETERS`, `GIT_CONFIG_COUNT`), and no variable that points it at another repository; no askpass program runs, the terminal prompt is off and no credential helper is asked. So an address rewrite (`url.<base>.insteadOf`), an extra HTTP header or a stored token in your git configuration is not used, and an editor's sign-in helper (some editors' terminals set `GIT_ASKPASS`) is not called. The cost: a proxy or certificate authority set only in a git configuration file is ignored too; set it in the environment (`https_proxy`, `GIT_SSL_CAINFO`) for this command. git's other own environment variables (for example proxy and certificate settings, `GIT_SSL_NO_VERIFY`, `GIT_TEMPLATE_DIR`) still apply: they are your shell's, as for a `git clone` typed by hand.
5. **Pinned.** Only a full commit id is accepted. After the clone, and on every reuse, `HEAD` must equal it and the folder must hold exactly the commit's files: no changed, deleted, untracked or ignored file. A commit id is a SHA-1 hash of the commit's content: the pin is as strong as git's own content addressing.
6. **Only you can change the clone.** The command creates its folders and files writable by you only and refuses, before running any git there, a clone in which any path from `coperceive-models` down is writable by the group or by others or owned by another account. So in a lab results folder that others can write, they can neither change the clone nor put in a folder of their own: a folder they made is owned by them and refused. The check holds at the moment it runs; a7b repeats it just before the import.
7. **No injection.** Every value is checked against a small character set before anything is built; the address is rebuilt from the checked owner and name and comes after `--`; the script is fixed text and the values are positional parameters, quoted with one rule on both sides; the clone folder is derived from the checked tokens only and checked to stay under the work area. The app and the CLI build byte-identical text, held by shared cases with spaces, quotes, `$`, backticks, `!`, a leading `-` and non-ASCII values.
8. **Visible and recorded.** The command, the folder, the commit and the package are printed before anything runs. The experiment records forge, owner, name, commit and package (no address, no path), so a shared capsule says exactly which code produced a result.
9. **Credentials.** None is accepted or stored, and none of yours is offered: an address with `@` is refused, SSH is refused, and point 4 keeps your git configuration, credential helpers and askpass programs out. Only public repositories can be registered.

What this does not protect against, and why that is accepted:

- **The repository's own code**, once a model from it runs (point above). The user's decision, made visible.
- **Your own account and the administrators.** Anything running as you, and root, can change the clone (for example its `.git/config`, which git reads when the check runs `git status`); the command overrides hooks and file-system monitors on its command line, but not every setting such a file can hold. That is the same trust you place in your shell's start-up files.
- **A swap after the check.** In a results folder others can write, someone could rename `coperceive-models` and put their own in its place between the check and a later use. The next check refuses it (they own it); a7b's check right before the import narrows the window but cannot close it. A results folder writable by you only closes it.
- **Access control lists.** The check reads the mode bits. A POSIX access list that grants write shows as group write in the mode bits and is refused (as such lists are specified; not tried); other kinds of access lists (for example NFSv4) are not read (unverified).
- **The repository's dependencies.** Packages it needs are installed by you, in an environment you choose; coperceive installs nothing.
- **Older git versions.** git ignores configuration keys and variables it does not know; on an old git some of the switches above have no effect (for example `GIT_CONFIG_GLOBAL` is a recent addition; the first git version that knows it is unverified here). The remote cannot send hooks in any version.
- **Login-node use.** A clone is network and disk use on a shared login node, bounded as in section 5 and confirmed by you each time, like a `git clone` typed by hand.

## 7. Risks and open points

- Only `github.com` is in the forge table: a lab's own forge, or GitLab, cannot be registered yet. Adding a row is a one-line change in both languages plus cases; the capsule stores the forge's short name, never a host.
- A repository whose owner or name has a dot cannot be registered (the capsule cannot record it).
- `--filter=blob:none` needs a git and a server that support partial clone; the real verification shows whether the cluster's git does (unverified).
- `timeout` may be missing on some systems; then only git's stall limit and the CLI's own limit bound a step.
- A site whose git needs a proxy or certificate authority from a git configuration file must set it in the environment for this command (section 6, point 4).
- On a csh or tcsh login shell the app's SSH command is parsed by that shell; the script avoids `!` and line breaks for it, but no csh shell was tried (unverified).

## 8. Real verification (a7a)

In one CPU job, with the work area in job scratch: read the licence of the codebase at its commit; register v2x-vit at the commit the zoo design note lists; run `coperceive model clone --run` from GitHub; check `HEAD`, that no hook ran and no submodule was fetched, that a second run reuses the clone without a network request, and that a changed file, an ignored file, a moved `HEAD` and a group-writable folder are refused. A real evaluation with the cloned code needs a7b.

## 9. Decisions

| Part | Decision |
|---|---|
| a7a | https only; SSH refused (a key, `ext::` and SSH options can run commands); private repositories not supported. |
| a7a | A forge table with `github.com` only: the capsule stores a forge's short name, never a host, and the clone address is rebuilt from the table. |
| a7a | `model.code.package` added as an optional key, left out while unknown, so existing capsules and ids do not change. |
| a7a | The interpreter is checked and printed only, not stored: it is a site path, and a run sets it with its own interpreter option. |
| a7a | git reads none of the user's git configuration files, no configuration passed in the environment and no askpass program; a proxy or certificate authority set only there must come from the environment. |
| a7a | Before any git runs in it, a clone that another account could change is refused; everything the command creates is writable by the user only. |
| a7a | Ignored files count as changes: the folder must hold exactly the commit's files. |
| a7a | Each file the command writes is limited to 2 GiB (`ulimit -f`); the total size is not bounded. |
| a7a | The clone folder is `<results_root>/coperceive-models/<host>/<owner>/<name>/<commit>`; the profile has no other work area that the login node can read. |
| a7a | The clone runs on the login node (CLI `--run`, app over SSH after the dialog); never inside a job on a profile without internet on compute nodes. |
| a7a | The command never deletes: a wrong folder is refused with what to do. |
| a7a | `coperceive model clone` with `--run`, after `model run --slurm`'s print-first rule (`--submit` means Slurm there). |
| a7a | Refusal messages are the same text on both sides and never repeat the refused value. |

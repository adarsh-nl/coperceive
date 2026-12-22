# v0.2 A3b: a run's own Slurm resources, and the job's module guard

Status: design note for one part of the experiment builder (A3).

## What exists

- **CLI** (`coperceive model run --slurm`, `coperceive/models/slurm.py` `plan_sbatch`): writes
  `#SBATCH --gres=gpu:1` when the manifest says `gpu: true`, and `--constraint` only from the
  manifest's `resources.slurm_constraint`. No flag changes either.
- **App** (`src-tauri/src/job_submit.rs` `render_run_script`): Advanced holds walltime, CPUs
  and a GPU choice (`SubmitOptions`). The constraint comes only from the manifest. A typed GPU
  choice is refused unless the manifest's constraint names that type.
- **Parity** (ADR 0018 and ADR 0021): the CLI is the reference; every one-sided line is a row
  of `tests/fixtures/plan_parity/allowed_differences.json`.
- Module lines are unguarded. The CLI always writes `module purge`; the app only in a job that
  loads modules. The app's generic profile job (`slurm_adapter.rs`) already guards its own.

Two problems follow. A model whose environment runs on one GPU class only (an old torch build)
cannot be pinned without editing a shipped manifest, where a site's feature names do not belong.
A job submitted from a shell that does not export the `module` function dies with exit 127.

## What this part adds

1. `--slurm-gres` and `--slurm-constraint` on `model run`, with `COPERCEIVE_SLURM_GRES` and
   `COPERCEIVE_SLURM_CONSTRAINT`, following `--slurm-partition` and its variable.
2. A **Node features** field beside the GPU choice under Advanced (`SubmitOptions.constraint`).
3. One grammar for both values, in Python and Rust, with one vector file both test suites read
   (`tests/fixtures/slurm_resources/vectors.json`).
4. A guard before the module lines of a job that loads modules, identical on both sides.

## Grammar

Both values go into `#SBATCH` lines, which honour no quoting: refuse, never quote. ASCII only.

| Value | Allowed | Examples |
| --- | --- | --- |
| GPU request | `gpu:<count>` or `gpu:<type>:<count>`; type: 1 to 64 of letters, digits, `_`, `.`, `-`, starting with a letter or digit; count: 1 to 999, no leading zero | `gpu:1`, `gpu:typea:2` |
| Node features | 1 to 16 names joined by `&` (all) or by `\|` (any), never both; name: as a type | `feata`, `feata\|featb`, `feata&featb` |

Refused, each with a message that states the allowed forms: empty text, spaces, quotes, `$`,
backticks, a leading `-`, line breaks, non-ASCII, other resource names, lists, a type without
a count, node counts (`*2`), brackets, parentheses, `!`, and `&` mixed with `|` (easy to
misread without parentheses). The manifest's own `slurm_constraint` keeps its wider syntax.

## Precedence

For each value on its own: the run's own value, then the manifest, then the default.

| | Run's own | Manifest | Default |
| --- | --- | --- | --- |
| GPU request | CLI flag, then the variable; app: the Advanced GPU choice | `gpu: true` gives `gpu:1` | none |
| Node features | CLI flag, then the variable; app: the Node features field | `slurm_constraint` | none |

- Where the text is read (CLI flags and variables, the app's form) outer spaces are dropped and
  a blank is "not given"; the renderers never trim. A manifest's constraint can only be replaced.
- The CLI prints `--gres from <source>` and `--constraint from <source>` for a value the run
  set, as for `--time`; its script has a comment per value, the app's for the node features.
- Without the new options the header is what it was before.

**One rule about the pair.** A typed request beside the *manifest's* constraint must be a type
that constraint names (the app's existing check, now also in the CLI). When the run sets its
own node features the pair is not checked: a site may name GPU types and node features
differently, the user stated both, and the scheduler judges them. The refusal says so.

## Module guard

- **Option (a): guard the call.** A job that loads modules checks `command -v module` first
  and stops with exit 1 and a message (what happened, what to do); a CLI job that loads none
  purges only when `module` exists.
- **Option (b): source the standard initialisation files first.** Their paths differ per site
  and per modules implementation, they may fail under `set -euo pipefail`, and the app's plan
  check deliberately tests `module` in a plain non-login bash without guessing such paths.

Chosen: (a). It is the smallest change, needs no site knowledge, is the same six lines on both
sides, and is what the generic profile job already does. Such a job still fails, but in a
second, with the fix in its log. One message serves a script submitted by hand, by the CLI and
by the app: submit from a login shell; if that has no `module` either, or the app submitted
it, ask the administrators. The plan's contract-check script gets the same guard.

## Parity

- Header lines stay identical by rule. Three new cases in `cases.json`: a typed request with
  an either-of constraint on a model without a pin; the run's features replacing a manifest
  pin; a job that loads no modules on either side.
- The guard lines are identical, so they are no ledger rows. The comment that says a value is
  the run's own differs in wording per side and falls under the existing comments row.
- One new ledger row: in a job that loads no modules the CLI still clears what its submitting
  shell had loaded (`if command -v module ...; then module purge; fi`) and the app writes no
  module line. The difference is older than the guard (a bare `module purge`); ADR 0027 records it.
- Refusals are the same on both sides (the vector file), so none is a listed difference.

## Risks and limits

- The app's GPU choice is now held to the grammar. A value the old character check let
  through is refused: `gpu:typea` (no count), a list, or a discovered type name longer than 64
  characters or starting with `_`, `.` or `-` (the form then cannot offer that type).
- A variable set in the shell changes the header of every run from it; the CLI says so each time.
- Re-run from Run history uses fixed options and does not carry Advanced values (as before).
- `robustness sweep --slurm` calls `plan_sbatch` directly and takes neither flags nor variables.
- The Python generic profile job (`coperceive/hpc/scheduler.py`, called by no command) has no guard.

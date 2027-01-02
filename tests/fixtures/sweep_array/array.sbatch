#!/bin/bash
# model-fake-job: emitted by coperceive model run in Slurm mode; --time from the manifest's resources (no earlier run with a timing split under --out):
#   0 s staging + 0 s conversion + 0.01 s/sample x 7 samples, rounded up to 10 min, doubled.
# One job array of 4 tasks, at most 1 running at once. Every task has the --time of the slowest one, 00:20:00.
# Compute nodes install nothing and reach no index; the plugin is already in the .venv.
#SBATCH --job-name=model-fake-job
#SBATCH --array=0-3%1
#SBATCH --partition=test-partition
#SBATCH --cpus-per-task=1
#SBATCH --mem=2G
#SBATCH --time=00:20:00
#SBATCH --signal=B:TERM@120
#SBATCH --output=/TMP/logs/%x-%A_%a.out
#SBATCH --error=/TMP/logs/%x-%A_%a.err
#SBATCH --mail-type=END,FAIL

set -euo pipefail
SCRATCH="/TMP/scratch/$SLURM_JOB_ID"
# One task of a job array. Its run id and the arguments only its run takes come from
# the task map beside this script, read line by line with `read -r`: a line is kept
# as one word and is never evaluated, expanded or split.
TASK_MAP=/TMP/out/.slurm/job.array.tasks.txt
TASK_RECORD=/TMP/out/.slurm/job.array.json
TASK="${SLURM_ARRAY_TASK_ID:-}"
RUN_ID=""
CELL_ARGV=()
cell_stop() {
  printf 'coperceive: %s Nothing was run.\n' "$1" >&2
  exit 1
}
AGAIN="Once no task of this job array is waiting or running, delete its record $TASK_RECORD and emit the job again."
MAP_DAMAGED="the task map $TASK_MAP is not what coperceive wrote; do not edit it by hand. $AGAIN"
case "$TASK" in
  '' | *[!0-9]*)
    cell_stop "this script is one task of a job array, but SLURM_ARRAY_TASK_ID is not a task number. Submit it with sbatch, which reads its --array line."
    ;;
esac
[ -r "$TASK_MAP" ] || cell_stop "the task map $TASK_MAP cannot be read. $AGAIN"
{
  IFS= read -r LINE || LINE=""
  [ "$LINE" = "coperceive-array-tasks 1" ] || cell_stop "$MAP_DAMAGED"
  while IFS=$'\t' read -r WORD INDEX NAME COUNT; do
    [ "$WORD" = task ] || cell_stop "$MAP_DAMAGED"
    case "$INDEX" in '' | *[!0-9]*) cell_stop "$MAP_DAMAGED" ;; esac
    case "$COUNT" in '' | *[!0-9]*) cell_stop "$MAP_DAMAGED" ;; esac
    ARGS=()
    N=0
    while [ "$N" -lt "$COUNT" ]; do
      IFS= read -r LINE || cell_stop "$MAP_DAMAGED"
      ARGS+=("$LINE")
      N=$((N + 1))
    done
    [ "${#ARGS[@]}" -ge 1 ] || cell_stop "$MAP_DAMAGED"
    if [ "$INDEX" = "$TASK" ]; then
      RUN_ID="$NAME"
      CELL_ARGV=("${ARGS[@]}")
      break
    fi
  done
} < "$TASK_MAP"
case "$RUN_ID" in
  '')
    cell_stop "array task $TASK is not in the task map $TASK_MAP, which lists tasks 0 to 3. Submit the script as it was written; if it was, the map belongs to another array. $AGAIN"
    ;;
  . | .. | *[!A-Za-z0-9._-]*) cell_stop "$MAP_DAMAGED" ;;
esac
mkdir -p "$SCRATCH"
trap 'rm -rf "$SCRATCH"' EXIT
export TMPDIR="$SCRATCH/tmp"
mkdir -p "$TMPDIR" "$SCRATCH/scenes" "$SCRATCH/out" "$SCRATCH/work"

# No modules to load: 'module purge' only clears what the submitting shell had loaded,
# so a batch shell without the 'module' function skips it.
if command -v module >/dev/null 2>&1; then module purge; fi

export PYTHONPATH=/REPO  # the coperceive that emitted this job, not the venv's editable target

STAGE_START=$SECONDS
rsync -a --files-from=/TMP/out/.slurm/job.array.scenes.txt /TMP/scenes/ "$SCRATCH/scenes/"
STAGING=$((SECONDS - STAGE_START))  # rsync wall time -> timings.staging_s
# What this run has already: its finished scenes are kept and not run again. Its
# scores stay there.
if [ -d /TMP/out/"$RUN_ID" ]; then
  mkdir -p "$SCRATCH/out/$RUN_ID"
  rsync -a --exclude='/evaluation.json' --exclude='/evaluation.failed.json' --exclude='/*/metrics.json' --exclude='/*/matches.parquet' --exclude='/*/outcomes.json' /TMP/out/"$RUN_ID"/ "$SCRATCH/out/$RUN_ID/"
fi

# Before its time limit or after a cancel the job gets a signal. It is passed on to the step
# that runs, which then ends early. Every finished scene is kept.
STOPPED=
STEP=
on_stop() {
  STOPPED=1
  WAITING=1
  [ -z "$STEP" ] || kill -TERM "$STEP" 2>/dev/null || true
  echo "stop requested: this job ends early, its finished scenes are kept" >&2
}
run_step() {
  "$@" &
  STEP=$!
  [ -z "$STOPPED" ] || kill -TERM "$STEP" 2>/dev/null || true
  WAITING=1
  while [ -n "$WAITING" ]; do
    WAITING=
    wait "$STEP"
    STEP_RC=$?
  done
  STEP=
  return "$STEP_RC"
}
# A signal ends rsync with 20 even when this shell ignores it: that copy is started again.
rsync() {
  local rc=20
  while [ "$rc" -eq 20 ]; do
    rc=0
    command rsync "$@" || rc=$?
  done
  return "$rc"
}
trap on_stop TERM INT
# The run's exit status is kept: a partial run (3 or 4) still comes home below.
set +e
run_step \
/opt/venv/bin/python -m coperceive model run --manifest /REPO/tests/fake_model_plugin/model.yaml --scenes "$SCRATCH/scenes" --out "$SCRATCH/out" --run-id "$RUN_ID" --work "$SCRATCH/work" --staging-seconds "$STAGING" --model default "${CELL_ARGV[@]}"
RC=$?
set -e
echo "model run exit $RC"

(  # A second signal ends no copy: only this job's shell notes it.
trap '' TERM INT
mkdir -p "$SCRATCH/out/$RUN_ID"
mkdir -p /TMP/out/"$RUN_ID"
# The finished scenes first and then run.json, which names them, in case the job is
# ended before all the rest is copied.
rsync -a --include='/*/' --include='/*/boxes.parquet' --exclude='*' --prune-empty-dirs "$SCRATCH/out/$RUN_ID/" /TMP/out/"$RUN_ID"/
[ ! -f "$SCRATCH/out/$RUN_ID/run.json" ] || rsync -a "$SCRATCH/out/$RUN_ID/run.json" /TMP/out/"$RUN_ID"/
rsync -a "$SCRATCH/out/$RUN_ID/" /TMP/out/"$RUN_ID"/
/opt/venv/bin/python - "$SCRATCH/out/$RUN_ID/environment.json" <<'PY' || true
import hashlib
import json
import os
import platform
import subprocess
import sys
from importlib import metadata

out = sys.argv[1]
wanted = ("numpy", "pyarrow", "torch", "pillow", "pyyaml")
packages = {}
for name in wanted:
    try:
        packages[name] = metadata.version(name)
    except metadata.PackageNotFoundError:
        continue
freeze = None
try:
    done = subprocess.run(
        [sys.executable, "-m", "pip", "freeze"],
        capture_output=True,
        timeout=20,
        check=False,
    )
    if done.returncode == 0:
        freeze = hashlib.sha256(done.stdout).hexdigest()
except (OSError, subprocess.TimeoutExpired):
    freeze = None
loaded = os.environ.get("LOADEDMODULES", "")
modules = [part for part in loaded.split(":") if part]
cuda = None
driver = None
try:
    smi = subprocess.run(
        ["nvidia-smi"],
        capture_output=True,
        text=True,
        timeout=8,
        check=False,
    )
    if smi.returncode == 0:
        marker = "CUDA Version:"
        for line in smi.stdout.splitlines():
            if marker in line:
                tail = line.split(marker, 1)[1].strip()
                cuda = tail.split()[0] if tail else None
                break
    query = subprocess.run(
        ["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"],
        capture_output=True,
        text=True,
        timeout=8,
        check=False,
    )
    if query.returncode == 0:
        rows = [row.strip() for row in query.stdout.splitlines() if row.strip()]
        if rows:
            driver = rows[0].split(",")[0].strip() or None
except (OSError, subprocess.TimeoutExpired):
    pass
digest = None
for key in ("APPTAINER_IMAGE", "SINGULARITY_IMAGE"):
    value = os.environ.get(key, "")
    if value.startswith("sha256:"):
        digest = value
        break
payload = {
    "schema": "coperceive-environment",
    "schema_version": 1,
    "python": platform.python_version(),
    "key_packages": packages,
    "pip_freeze_sha256": freeze,
    "modules": modules,
    "container_image_digest": digest,
    "cuda": cuda,
    "driver": driver,
}
with open(out, "w", encoding="utf-8") as handle:
    json.dump(payload, handle, sort_keys=True)
    handle.write("\n")
PY

mkdir -p /TMP/results/"$SLURM_JOB_ID"
rsync -a "$SCRATCH/out/" /TMP/results/"$SLURM_JOB_ID"/
# The work directory's logs and artefacts, not its inputs or any toolkit copy.
rsync -a --include='*/' --include='*.log' --include='artifacts/***' --exclude='*' --prune-empty-dirs "$SCRATCH/work/" /TMP/results/"$SLURM_JOB_ID"/work/
[ ! -f "$SCRATCH/out/$RUN_ID/environment.json" ] || rsync -a "$SCRATCH/out/$RUN_ID/environment.json" /TMP/out/"$RUN_ID"/
)
echo "done:" /TMP/out/"$RUN_ID" "(exit $RC)"
exit "$RC"

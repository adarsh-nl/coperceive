#!/bin/bash
# model-griffin-griffin25m-vehicle-plugin: emitted by coperceive model run in Slurm mode; --time from the manifest's resources (no earlier run with a timing split under --out):
#   700 s staging + 100 s conversion + 0.394 s/sample x 1490 samples, rounded up to 10 min, doubled.
# Compute nodes install nothing and reach no index; the plugin is already in the .venv.
#SBATCH --job-name=model-griffin-griffin25m-vehicle-plugin
#SBATCH --partition=gpu-a40
#SBATCH --gres=gpu:1
#SBATCH --cpus-per-task=8
#SBATCH --mem=64G
#SBATCH --time=01:00:00
#SBATCH --signal=B:TERM@300
#SBATCH --constraint="a40"
#SBATCH --output=<HOME>/logs/%x-%j.out
#SBATCH --error=<HOME>/logs/%x-%j.err
#SBATCH --mail-type=END,FAIL

set -euo pipefail
SCRATCH="/scratch/$USER/$SLURM_JOB_ID"
RUN_ID=griffin25m-vehicle-plugin
mkdir -p "$SCRATCH"
trap 'rm -rf "$SCRATCH"' EXIT
export TMPDIR="$SCRATCH/tmp"
mkdir -p "$TMPDIR" "$SCRATCH/scenes" "$SCRATCH/out" "$SCRATCH/work"

# 'module' is a shell function: a batch shell has it only when the submitting shell
# exported it or a start-up file defines it. Without it the loads below cannot work.
if ! command -v module >/dev/null 2>&1; then
  echo "coperceive: this script loads environment modules, but its shell has no 'module' command. Nothing was run. Submit it again from a login shell (bash -l), by hand or by running coperceive there. If the desktop app submitted it, or the login shell has no 'module' either, ask the cluster's administrators how batch shells get 'module'." >&2
  exit 1
fi
module purge
module load nvidia/cuda-11.8
module load nvidia/cuda-11.x_cudnn-8.6

export PYTHONPATH=<REPO>  # the coperceive that emitted this job, not the venv's editable target

STAGE_START=$SECONDS
rsync -a --files-from=<FIXTURE>/predictions/.slurm/griffin25m-vehicle-plugin.scenes.txt <FIXTURE>/scenes/ "$SCRATCH/scenes/"
mkdir -p "$SCRATCH/raw"
rsync -a --files-from=<FIXTURE>/predictions/.slurm/griffin25m-vehicle-plugin.raw.txt <FIXTURE>/raw/ "$SCRATCH/raw/"
STAGING=$((SECONDS - STAGE_START))  # rsync wall time -> timings.staging_s
# What this run has already: its finished scenes are kept and not run again. Its
# scores stay there.
if [ -d <FIXTURE>/predictions/griffin25m-vehicle-plugin ]; then
  mkdir -p "$SCRATCH/out/$RUN_ID"
  rsync -a --exclude='/evaluation.json' --exclude='/evaluation.failed.json' --exclude='/*/metrics.json' --exclude='/*/matches.parquet' --exclude='/*/outcomes.json' <FIXTURE>/predictions/griffin25m-vehicle-plugin/ "$SCRATCH/out/$RUN_ID/"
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
/opt/venv/bin/python -m coperceive model run --manifest <REPO>/plugins/griffin/coperceive_griffin_model/model.yaml --scenes "$SCRATCH/scenes" --out "$SCRATCH/out" --run-id griffin25m-vehicle-plugin --work "$SCRATCH/work" --staging-seconds "$STAGING" --model vehicle-side --raw-root "$SCRATCH/raw" --media-root <FIXTURE>/raw --option ckpt_root=<FIXTURE>/ckpts
RC=$?
set -e
echo "model run exit $RC"

(  # A second signal ends no copy: only this job's shell notes it.
trap '' TERM INT
mkdir -p "$SCRATCH/out/$RUN_ID"
mkdir -p <FIXTURE>/predictions/griffin25m-vehicle-plugin
# The finished scenes first and then run.json, which names them, in case the job is
# ended before all the rest is copied.
rsync -a --include='/*/' --include='/*/boxes.parquet' --exclude='*' --prune-empty-dirs "$SCRATCH/out/$RUN_ID/" <FIXTURE>/predictions/griffin25m-vehicle-plugin/
[ ! -f "$SCRATCH/out/$RUN_ID/run.json" ] || rsync -a "$SCRATCH/out/$RUN_ID/run.json" <FIXTURE>/predictions/griffin25m-vehicle-plugin/
rsync -a "$SCRATCH/out/$RUN_ID/" <FIXTURE>/predictions/griffin25m-vehicle-plugin/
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

mkdir -p <HOME>/results/"$SLURM_JOB_ID"
rsync -a "$SCRATCH/out/" <HOME>/results/"$SLURM_JOB_ID"/
# The work directory's logs and artefacts, not its inputs or any toolkit copy.
rsync -a --include='*/' --include='*.log' --include='artifacts/***' --exclude='*' --prune-empty-dirs "$SCRATCH/work/" <HOME>/results/"$SLURM_JOB_ID"/work/
[ ! -f "$SCRATCH/out/$RUN_ID/environment.json" ] || rsync -a "$SCRATCH/out/$RUN_ID/environment.json" <FIXTURE>/predictions/griffin25m-vehicle-plugin/
)
echo "done:" <FIXTURE>/predictions/griffin25m-vehicle-plugin "(exit $RC)"
exit "$RC"

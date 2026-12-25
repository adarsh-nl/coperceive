#!/bin/bash
# model-fake-job-CELL0: emitted by coperceive model run in Slurm mode; --time from the manifest's resources (no earlier run with a timing split under --out):
#   0 s staging + 0 s conversion + 0.01 s/sample x 7 samples, rounded up to 10 min, doubled.
# Compute nodes install nothing and reach no index; the plugin is already in the .venv.
#SBATCH --job-name=model-fake-job-CELL0
#SBATCH --partition=test-partition
#SBATCH --cpus-per-task=1
#SBATCH --mem=2G
#SBATCH --time=00:20:00
#SBATCH --output=/TMP/logs/%x-%j.out
#SBATCH --error=/TMP/logs/%x-%j.err
#SBATCH --mail-type=END,FAIL

set -euo pipefail
SCRATCH="/TMP/scratch/$SLURM_JOB_ID"
RUN_ID=job-CELL0
mkdir -p "$SCRATCH"
trap 'rm -rf "$SCRATCH"' EXIT
export TMPDIR="$SCRATCH/tmp"
mkdir -p "$TMPDIR" "$SCRATCH/scenes" "$SCRATCH/out" "$SCRATCH/work"

# No modules to load: 'module purge' only clears what the submitting shell had loaded,
# so a batch shell without the 'module' function skips it.
if command -v module >/dev/null 2>&1; then module purge; fi

export PYTHONPATH=/REPO  # the coperceive that emitted this job, not the venv's editable target

STAGE_START=$SECONDS
rsync -a --files-from=/TMP/out/.slurm/job-CELL0.scenes.txt /TMP/scenes/ "$SCRATCH/scenes/"
STAGING=$((SECONDS - STAGE_START))  # rsync wall time -> timings.staging_s

# The run's exit status is kept: a partial run (3 or 4) still comes home below.
set +e
/opt/venv/bin/python -m coperceive model run --manifest /REPO/tests/fake_model_plugin/model.yaml --scenes "$SCRATCH/scenes" --out "$SCRATCH/out" --run-id job-CELL0 --work "$SCRATCH/work" --staging-seconds "$STAGING" --model default --perturb latency_frames=0,pose_noise_xy=0,seed=0
RC=$?
set -e
echo "model run exit $RC"

mkdir -p "$SCRATCH/out/$RUN_ID"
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
mkdir -p /TMP/out/job-CELL0
rsync -a "$SCRATCH/out/$RUN_ID/" /TMP/out/job-CELL0/
echo "done:" /TMP/out/job-CELL0 "(exit $RC)"
exit "$RC"

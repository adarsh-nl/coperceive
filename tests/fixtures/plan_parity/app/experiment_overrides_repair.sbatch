#!/bin/bash
# Full evaluation run for plan plan-1790000000-aabbccddeeff.
# Pipeline: opencood.
# Rendered by Coperceive from the saved plan and the server profile.
# The user reviewed this exact script before confirming the submission.
# --constraint is this run's own request, set under Advanced.
#SBATCH --job-name=coperceive-run-plan-1790000000-aabbccddeeff
#SBATCH --partition=gpu-typea
#SBATCH --gres=gpu:typea:1
#SBATCH --cpus-per-task=8
#SBATCH --mem=16G
#SBATCH --time=00:20:00
#SBATCH --signal=B:TERM@120
#SBATCH --constraint="feata|featb"
#SBATCH --output=/home/tester/logs/%x-%j.out
#SBATCH --error=/home/tester/logs/%x-%j.err
#SBATCH --mail-type=END,FAIL

set -euo pipefail
SCRATCH_DIR="/scratch/$USER/$SLURM_JOB_ID"
mkdir -p -m 0700 -- "$SCRATCH_DIR"
trap 'rm -rf -- "$SCRATCH_DIR"' EXIT
export TMPDIR="$SCRATCH_DIR/tmp"
mkdir -p -m 0700 -- "$TMPDIR"
mkdir -p -m 0700 -- "$SCRATCH_DIR/work"
OUT_DIR="/home/tester/results/runs/plan-1790000000-aabbccddeeff"
mkdir -p -m 0700 -- "$OUT_DIR"

# 'module' is a shell function: a batch shell has it only when the submitting shell
# exported it or a start-up file defines it. Without it the loads below cannot work.
if ! command -v module >/dev/null 2>&1; then
  echo "coperceive: this script loads environment modules, but its shell has no 'module' command. Nothing was run. Submit it again from a login shell (bash -l), by hand or by running coperceive there. If the desktop app submitted it, or the login shell has no 'module' either, ask the cluster's administrators how batch shells get 'module'." >&2
  exit 1
fi
module purge
module load python/3.9.18
export PYTHONPATH=/opt/coperceive  # the coperceive the run's python imports, as plan_sbatch exports its own
echo "Starting run for plan plan-1790000000-aabbccddeeff on $(hostname)"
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
# The run's exit status is kept: its logs and artefacts come home below either way.
set +e
run_step \
/opt/venv/bin/python -m coperceive model run --manifest /opt/coperceive/plugins/opencood/coperceive_opencood_model/model.yaml --scenes /data/v2xset/scenes --out /home/tester/results/runs/plan-1790000000-aabbccddeeff --run-id plan-1790000000-aabbccddeeff --option checkpoint=/data/v2xset/checkpoints/cobevt.zip --model cobevt-lidar-v2xset --work "$SCRATCH_DIR/work" --option 'config_overrides=[{"path":["name"],"value":"-x it'\''s $HOME `id` é"},{"path":["postprocess","target_args","score_threshold"],"value":0.3}]' --scene-ids val00,val01 --perturb '{"agents":{"-rsu '\''a'\'' $HOME `id`":{"pose_offset_x":0.5,"pose_offset_yaw":10.0}},"format":"coperceive-fault-spec","format_version":2,"seed":7}' --repair=fixture-repair '--repair-option=space=a b' '--repair-option=quotes=it'\''s "q"' '--repair-option=dollar=$HOME' '--repair-option=tick=`id`' --repair-option=dash=-5 '--repair-option=accent=naïve'
RC=$?
set -e
echo "model run exit $RC"
(  # A second signal ends no copy: only this job's shell notes it.
trap '' TERM INT
mkdir -p -m 0700 -- "$OUT_DIR/plan-1790000000-aabbccddeeff"
/opt/venv/bin/python - "$OUT_DIR/plan-1790000000-aabbccddeeff/environment.json" <<'PY' || true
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
# The work directory's logs and artefacts, not its inputs or any toolkit copy.
rsync -a --include='*/' --include='*.log' --include='artifacts/***' --exclude='*' --prune-empty-dirs "$SCRATCH_DIR/work/" "$OUT_DIR/work/"
)

# Score the run after it finishes: as 'eval run' does, on the run's scenes.
EVAL_RC=0
if [ -n "$STOPPED" ]; then
  echo "eval run skipped: the job was asked to stop; submit it again to go on" >&2
  EVAL_RC=1
elif [ -f "$OUT_DIR/plan-1790000000-aabbccddeeff/run.json" ]; then
  set +e
  run_step \
  /opt/venv/bin/python -m coperceive eval run plan-1790000000-aabbccddeeff --root /data/v2xset/scenes --predictions "$OUT_DIR" --scenes val00,val01
  EVAL_RC=$?
  set -e
  echo "eval run exit $EVAL_RC"
else
  # No run.json means nothing to score: a failure, never a silent skip.
  echo "eval run skipped: no run.json for plan-1790000000-aabbccddeeff" >&2
  EVAL_RC=1
fi
# The model's own failure wins; a complete run whose scoring failed exits 5.
if [ "$RC" -eq 0 ] && [ "$EVAL_RC" -ne 0 ]; then RC=5; fi
if [ "$RC" -ne 0 ]; then exit "$RC"; fi

test -s "$OUT_DIR/plan-1790000000-aabbccddeeff/run.json" || { echo "coperceive model run wrote no run.json in $OUT_DIR/plan-1790000000-aabbccddeeff." >&2; exit 1; }
if grep -Eq '"boxes_written": *[1-9]' "$OUT_DIR/plan-1790000000-aabbccddeeff/run.json"; then compgen -G "$OUT_DIR/plan-1790000000-aabbccddeeff/*/boxes.parquet" >/dev/null || { echo "coperceive model run wrote boxes but no boxes.parquet for any scene in $OUT_DIR/plan-1790000000-aabbccddeeff." >&2; exit 1; }; fi
echo "Run finished for plan plan-1790000000-aabbccddeeff: $OUT_DIR"

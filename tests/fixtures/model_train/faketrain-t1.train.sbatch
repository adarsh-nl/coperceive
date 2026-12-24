#!/bin/bash
# train-faketrain-t1: emitted by coperceive model train in Slurm mode; --time is the limit
#   given for this run: training has no estimate (it depends on the data, the model
#   and the number of epochs).
# Checkpoints and the log go straight into the run folder, so a job stopped at its
# limit keeps every finished epoch. Compute nodes install nothing and reach no index;
# the plugin is already in the .venv.
#SBATCH --job-name=train-faketrain-t1
#SBATCH --partition=test-partition
#SBATCH --gres=gpu:1
#SBATCH --cpus-per-task=2
#SBATCH --mem=3G
#SBATCH --time=02:00:00
#SBATCH --output=<TMP>/logs/%x-%j.out
#SBATCH --error=<TMP>/logs/%x-%j.err
#SBATCH --mail-type=END,FAIL

set -euo pipefail
SCRATCH="/scratch/$USER/$SLURM_JOB_ID"
mkdir -p "$SCRATCH"
trap 'rm -rf "$SCRATCH"' EXIT
export TMPDIR="$SCRATCH/tmp"
mkdir -p "$TMPDIR"

# No modules to load: 'module purge' only clears what the submitting shell had loaded,
# so a batch shell without the 'module' function skips it.
if command -v module >/dev/null 2>&1; then module purge; fi

export PYTHONPATH=/repo  # the coperceive that emitted this job, not the venv's editable target

# The exit status is kept: 3 means the training process failed, 4 that it was stopped.
# At the time limit the scheduler sends TERM to this shell as well as to model train.
# The trap keeps the shell waiting until model train has stopped the training and
# ended with 4; without it the shell would end first, with the scheduler's status.
trap 'echo "stop requested: waiting for model train to end" >&2' TERM
set +e
/opt/venv/bin/python -m coperceive model train --manifest <REPO>/tests/fake_trainer/model.yaml --model default --out <TMP>/runs --run-id t1 --config <TMP>/train.cfg --train-root <TMP>/data-train --validate-root <TMP>/data-validate --epochs 3 --seed 7 --override schedule.rate=0.5
RC=$?
set -e
echo "model train exit $RC"
exit "$RC"

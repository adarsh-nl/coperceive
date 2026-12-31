# coperceive-opencood-model

The Coperceive model plugin for an OpenCOOD checkpoint. It makes
`coperceive model run opencood …` run an OpenCOOD detection model — first model:
CoBEVT LiDAR intermediate fusion on V2XSet — over Coperceive schema-1 scenes, locally
or through `--slurm`, and writes an ordinary predictions format 1 run.

Full setup, cluster checks and the unverified list: [`docs/models/opencood.md`](../../docs/models/opencood.md).
The plugin contract itself is [`docs/spec/model-plugin.md`](../../docs/spec/model-plugin.md).

## What it is

- `model.yaml` — the manifest: plugin `opencood`, one entry per registered model (the
  first, `cobevt-lidar-v2xset`, and twelve more LiDAR models; `coperceive model list`
  prints them, `docs/models/opencood.md` has the table), lidar input
  from every CAV, fused world-frame boxes attributed to the ego vehicle, `gpu: true`, the
  `checkpoint` option that names the archive (there is **no** default checkpoint path).
  Each entry's `zoo` block states its dataset, fusion kind, method and noise record.
- `worker.py` — the protocol-1 child, run by the OpenCOOD conda environment's interpreter.
  It serves every model key of the `model.yaml` beside it, so a new model is a manifest
  entry and no code change. It reads the file of that name only: a manifest under another
  file name is not read by the worker. Its standard output carries protocol lines only; what
  OpenCOOD or a model prints goes to standard error, and so to `plugin.log`.
- `opencood_convert.py` / `opencood_batch.py` — pure schema-1 ↔ OpenCOOD conversions: the inverse of the
  ADR 0012 `diag(1, -1, 1)` reflection, OpenCOOD's `x_to_world` pose convention, both box
  formats, and the per-CAV `base_data_dict` OpenCOOD's datasets take.
- `opencood_checkpoint.py` — archive hashing, safe extraction, discovery of `config.yaml` and the
  weights file inside the archive.
- `opencood_config.py` — the safe reader for the archive's `config.yaml`: OpenCOOD's float
  resolver, tuples, numpy values and `OrderedDict`s rebuilt as data, `yaml_parser` only as a
  `load_<name>_params` name; anything that would run code is refused.
- `opencood_engine.py` — the thin OpenCOOD seam: loads the checkpoint's own config and weights and
  runs OpenCOOD's own dataset/preprocessing model-forward/postprocessing calls. OpenCOOD is
  imported from the user's environment at runtime; no OpenCOOD code is vendored.
- `opencood_faults.py` — what the worker does when a run applies a fault spec (`--perturb`):
  it checks that the parent left the worker's own ego untouched, passes each agent's applied
  delay to OpenCOOD's per-CAV `time_delay` in whole 100 ms steps, and reports the run's
  evaluation noise as the fault spec. The faults themselves are applied by coperceive
  before a frame is sent.
- `opencood_features.py` and `opencood_weights.py` — `--capture-features`: forward hooks that
  save each agent's map before fusion, the fused map, and each agent's share in the fusion for
  the fusion modules whose weights can be read.
- `opencood_transmit.py` — `--option transmit_bits`: measures the bytes of the features each
  agent transmits, and quantises them to 16, 8, 4 or 2 bits when asked, with forward hooks on
  the loaded model.

## Runtime dependency and licence

The plugin's own code is Apache-2.0. **OpenCOOD is a runtime dependency and is not
installed, vendored or redistributed by this package**: the worker imports `opencood` from
the user's own OpenCOOD conda environment.

OpenCOOD is **not Apache-2.0**. Its repository `LICENSE`
(<https://github.com/DerrickXuNu/OpenCOOD/blob/main/LICENSE>, fetched 2026-11-06) is the
"Academic Software License: © 2021 UCLA Mobility Lab": academic or nonprofit researchers may
use it free of charge for educational or academic research only; transferring the software
(including derivatives) to any other person or entity is prohibited; commercial entities
must contact <jiaqima@ucla.edu>. Individual source files also carry a
`License: TDG-Attribution-NonCommercial-NoDistrib` header. **Check the licence of your own
OpenCOOD checkout and of the checkpoint archive before use; any commercial or redistributed
use needs a licence review.** The checkpoint archive is user-supplied; its contents, licence
and performance are **unverified** from this repository (the cluster checks are in the docs).

## Setup (HPC, no internet on compute nodes)

Build the wheel on the login node and install it into the Coperceive `.venv` from a local
wheelhouse, as for any plugin (compute nodes install nothing):

```bash
.venv/bin/pip wheel plugins/opencood --no-deps --no-build-isolation -w ~/wheelhouse
.venv/bin/pip install --no-index --find-links ~/wheelhouse coperceive-opencood-model
```

The OpenCOOD environment (default conda name `opencood`) is built once on the login node,
as `docs/models/opencood.md` describes; `coperceive model inspect opencood` prints the
resolved interpreter.
The worker runs under that environment's interpreter; the plugin's code supports
Python 3.7 or newer (`requires-python >=3.7`).

## Run

```bash
coperceive model run opencood \
  --scenes /path/to/staged-scenes --out /path/to/predictions --run-id opencood-cobevt \
  --model cobevt-lidar-v2xset \
  --option checkpoint=/path/to/cobevt_lidar.zip
```

`--model` is required: the plugin registers several models. A key is a label; the
architecture always comes from the archive's own `config.yaml`, so pass the archive that
matches the key. The `loaded:` line of the run's `plugin.log` names the model and fusion
class of the config that was loaded.

Add `--slurm` (and `--slurm-partition`, `--slurm-scratch-template`, …) to get the job
script; the checkpoint archive is staged into the job's scratch and the inner `--option`
is rewritten to the staged copy.

By default nothing from the archive runs as code. The archive's `config.yaml` is read with
the plugin's own safe reader (`opencood_config.py`), not OpenCOOD's `load_yaml`. Weights are
loaded strictly with torch's safe `weights_only` loader, and only on torch 2.6.0 or newer
(older torch is affected by CVE-2025-32434).

The manifest options `allow_partial_weights` and `trust_checkpoint_pickle` are explicit
opt-ins. `trust_checkpoint_pickle` trusts the checkpoint to run code, and each use is logged:

- a config the safe reader refuses is read with OpenCOOD's own `load_yaml`;
- on torch older than 2.6.0 it is required for any weights load;
- weights that `weights_only` cannot read fall back to the legacy pickle loader.

`max_checkpoint_bytes` (default 20 GiB, declared uncompressed size) caps the archive before
extraction. See `docs/models/opencood.md` → "Weights loading and archive limits".

## Unverified from this repository

- the checkpoint archive's contents and names (config file name, epoch, fusion method,
  voxel size, weight file name);
- the OpenCOOD commit in the user's conda environment (the seam follows the public
  OpenCOOD `main` API: `yaml_utils.load_yaml`, `train_utils.create_model`,
  `IntermediateFusionDataset`/`EarlyFusionDataset`, `collate_batch_test`, `post_process`);
- every AP/mAP number — **to be measured** on the cluster.

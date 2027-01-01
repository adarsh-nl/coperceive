# Cluster datasets — backend contract

Status: **frozen for the UI** (2026-10-31). These JSON shapes are the contract
between the Coperceive CLI/desktop backend and the Dataset view. They are
versioned by the `schema` string; additive fields may appear, existing fields do
not change meaning.

A **cluster dataset** is a raw dataset tree on the server plus a per-dataset
cache under the profile's `results_root`. The raw tree is only read, never
written. Detection and indexing are metadata-only and bounded; preparation is a
CPU Slurm job that writes schema-1 scenes into the cache.

## Commands

```text
coperceive dataset detect --path P
coperceive dataset index  --adapter A --raw-root R [--split S]
coperceive dataset prepare --adapter A --raw-root R [--split S] --cache C [--scenes ids | --all] --workers N [--images originals|previews]
coperceive dataset status --cache C
coperceive dataset previews --cache-root <results_root>/coperceive-cache [--remove]
```

`detect` and `index` print one JSON document and write nothing. `prepare` and
`status` are PR 2; their schemas are declared here now so the UI can be built
against them.

### Choosing the split

OPV2V and V2XSet have splits (`train`, `validate`, `test`, and OPV2V's
`test_culver_city`). `index` and `prepare` work on exactly one split:

- `--split S` names it. `R` may be the dataset root (`…/opv2v`) or the split
  directory itself (`…/opv2v/test`); with the split directory, `S` must match
  its name.
- Without `--split`, `R` must be a split directory, or a dataset root with only
  one split present. A root with several splits is refused with a plain error
  that lists them, e.g. `/datasets/…/opv2v holds several splits (train,
  validate, test); choose one`. The command never picks one silently.
- `--split` with an adapter that has no splits (Griffin) is refused.

The desktop passes the `split` that `detect` returned. `index` returns the
split it used, and the Dataset view shows that one.

## Cache layout

```text
<results_root>/coperceive-cache/<adapter>/<sha1(realpath(raw_root))[:12]>/<split>/<scene_id>/
<results_root>/coperceive-cache/<adapter>/<sha1(realpath(raw_root))[:12]>/<split>/dataset.json
```

- `raw_root` is the **dataset root** (for OPV2V/V2XSet that is the parent of the
  split directory, e.g. `/datasets/.../opv2v`, with `split=test`; for Griffin it
  is the release root).
- `<split>` is the adapter split parameter, or `all` when the adapter has none.
- A scene directory is exactly what `coperceive adapters ingest` writes
  (`manifest.json`, `COMPLETE.json`, …), moved into place after it is complete.
  An earlier version of the scene is set aside as `.old-<scene_id>/` for that
  moment and then removed. If the move fails it gets its name back at once, and
  if the job is killed there, at the start of the scene's next preparation. If
  `.old-<scene_id>/` cannot be removed, the next time the scene is replaced fails
  with the folder's path and keeps the scene: delete that folder by hand first.
- The cache path must not resolve inside `raw_root`; preparation refuses that.

## Camera images — `--images originals|previews`

Camera frames are never copied into the cache at full size, and nothing is ever
written under `raw_root`. Every prepared scene gets a link `raw` → `raw_root`
inside its cache directory, and its `images.parquet` paths go through it. The
user chooses per prepare, before confirming:

| mode | what prepare writes | what the viewer reads |
| --- | --- | --- |
| `originals` (default) | nothing extra | `raw/<image path>`: the dataset's own PNG, through the server's allow-listed media root |
| `previews` | a 640 px wide JPEG per camera frame at `previews/<image path>.jpg` (about 40 KB each) | the preview; the full-resolution original from `raw/` when the user opens one camera |

```text
<cache scene>/raw -> <raw_root>
<cache scene>/previews/<split>/<scene>/<agent>/<frame>_<camera>.png.jpg   (previews mode only)
```

- `images.parquet` paths are `raw/<path>` (originals) or `previews/<path>.jpg`
  (previews). A preview that is missing (removed, or the original had none)
  falls back to `raw/<path>`; an original that is missing is reported as no
  image, as before.
- The viewer server for a cluster dataset is started with
  `--media-root <raw_root>`: exactly this dataset's root, nothing above it. A
  path is served only if it resolves inside the scene directory or that root;
  a recorded path with `..` or an absolute path is refused, and so is any link
  inside the raw tree that resolves outside it.
- `dataset.json` records each scene's mode as `"images": "originals" |
  "previews"`. Preparing a ready scene again with the other mode only rewrites
  its image paths (and writes or keeps its previews); it is not re-ingested.
- `dataset previews --cache-root C` prints `{"schema":
  "coperceive-cluster-previews-1", "bytes": N, "files": N, "scenes": N}` for
  every `previews/` directory below `C` (the profile's whole cache).
  `--remove` deletes exactly those directories, never a scene file, never the
  `raw` link and never anything it points to, and marks those scenes
  `originals`. The scenes stay viewable.
- The estimate shown before confirming is `camera_samples` of the selected
  scenes (from the index) × 40 KB.

## `dataset detect` — `coperceive-cluster-detect-1`

```json
{
  "schema": "coperceive-cluster-detect-1",
  "path": "/data/opv2v/test",
  "adapter": "opv2v",
  "raw_root": "/data/opv2v",
  "split": "test",
  "params": {"split": "test"},
  "licence": {
    "status": "unknown",
    "spdx": null,
    "notice": "No licence is published. …",
    "links": ["https://mobility-lab.seas.ucla.edu/opv2v/"]
  },
  "scene_count": 16,
  "splits": [
    {"name": "test", "scene_count": 16, "adapter": "opv2v"}
  ],
  "status": "ok",
  "reason": null
}
```

- `adapter` is `"griffin"`, `"opv2v"`, `"v2xset"`, or `null` (`status:"none"`).
- `split` is `null` for Griffin.
- `licence` is `null` when the adapter has no licence block. Its fields are the
  adapter manifest's licence: `status` (`known`/`unknown`), `spdx`, `notice`,
  `links`.
- The CLI exits 0 for `status:"ok"` and `"none"`. An unreadable/nonexistent path
  returns `status:"error"` and exits 1.
- `splits` lists **every** split directory the folder holds, in the adapters'
  split order, each with its scene-directory count (one listing per split,
  bounded by `--max-scenes`) and the adapter that recognises it. The Dataset
  view's sidebar shows all of them, not only the `split` detect chose; opening
  another split uses its `adapter` and name. It is `[]` for an adapter without
  split directories (Griffin, DAIR-V2X-C) and in a `status:"none"` document;
  an older coperceive build omits the field, so clients fall back to the one
  split detect returned.
- Detection reads directory entries and the adapter's small scene index only;
  it never reads images, point clouds, parquet, or pose contents. For
  OPV2V/V2XSet it lists the split directory and one scene's agent folders; it
  does not list frames. `scene_count` is the number of scene directories in the
  split (at most `--max-scenes`); `index` may later list fewer if a scene turns
  out to be unreadable (it is then in `errors`).
- When `path` is a dataset root with several splits, `split` is the first
  present one in the adapter's order; the UI should let the user choose, and
  `index`/`prepare` must be given it explicitly.

## `dataset index` — `coperceive-cluster-index-1`

```json
{
  "schema": "coperceive-cluster-index-1",
  "adapter": "opv2v",
  "raw_root": "/data/opv2v",
  "split": "test",
  "params": {"split": "test"},
  "licence": {"status": "unknown", "spdx": null, "notice": "…", "links": ["…"]},
  "fingerprint": {
    "algorithm": "sha1-mtime-size-v1",
    "digest": "9f1c…",
    "entries": 18432,
    "truncated": false
  },
  "cache": {"relative_path": "coperceive-cache/opv2v/3b1e2f0a9c77/test"},
  "estimated_cache_bytes": 2147483648,
  "estimated_cache_bytes_method": "sum of file sizes under each scene directory, metadata only",
  "scene_count": 16,
  "scenes": [
    {
      "scene_id": "2021_09_09_20_09_24",
      "sample_count": 60,
      "duration_s": 3.0,
      "agent_count": 3,
      "sensors": {
        "sensors": 2,
        "camera_samples": 240,
        "lidar_samples": 60
      }
    }
  ],
  "errors": [],
  "truncated": false,
  "elapsed_ms": 321.4
}
```

- `fingerprint` is a bounded digest over file/directory **metadata only** below
  the split directory (or the raw root when there is no split): relative path,
  type, size and `mtime_ns`, sorted, SHA-1. `entries` counts metadata entries
  visited; `truncated` is true when `--max-entries`/`--timeout` stopped it.
- `split` is the split that was indexed: the `--split` given, or the one the
  raw root names.
- `estimated_cache_bytes` is additive: cached scene files are approximately the
  raw scene files, so it is the sum of file sizes under each scene directory
  (metadata only, no file contents). `estimated_cache_bytes_method` records that
  rule. It is an estimate, not a promise. When `fingerprint.truncated` is true,
  scenes the walk did not finish are sized by a further walk that stops at the
  same `--timeout`; the estimate is then a lower bound.
- `cache.relative_path` is relative to `results_root` and is exactly the layout
  above; the full cache is `<results_root>/<relative_path>`.
- `duration_s` is cheap: `sample_count × adapter clock scale`, not measured from
  media. It is `null` when the adapter has no scale.
- `agent_count`, `sample_count` and `sensors` are read cheaply: agents and
  their samples from directory listings, the sensors from each agent's first
  calibration record (one file per agent), `lidar_samples` from the listing of
  the point-cloud folders. `sensors` = declared sensors, `camera_samples` =
  image records (cameras × samples, for every sample), `lidar_samples` =
  point-cloud files present. No pose, box or point data is read.
- `errors` are per-scene errors, one line each, e.g.
  `"scene_0001: vehicle-side/pose/000000.json: missing"`; they do not abort the
  index, and a scene with an error is not listed in `scenes`.
- OPV2V/V2XSet records may hold numpy-tagged scalars
  (`!!python/object/apply:numpy.core.multiarray.scalar`, `numpy.dtype`,
  `numpy.core.multiarray._reconstruct`); they are read as plain numbers by a
  `SafeLoader` subclass that rebuilds them from the dtype descriptor and bytes.
  Every other `python/*` tag is refused.
- `truncated` means `--max-scenes` was hit; `scene_count` is the returned count.

## `dataset.json` cache index — `coperceive-cluster-dataset-cache-1`

Written inside every cache split directory. Atomically replaced (temp + rename).

```json
{
  "schema": "coperceive-cluster-dataset-cache-1",
  "adapter": "opv2v",
  "raw_root": "/data/opv2v",
  "split": "test",
  "params": {"split": "test"},
  "cache_root": "/scratch/alice/.../coperceive-cache/opv2v/3b1e2f0a9c77/test",
  "raw_fingerprint": {
    "algorithm": "sha1-mtime-size-v1",
    "digest": "9f1c…",
    "entries": 18432,
    "truncated": false
  },
  "created_unix": 1793461000,
  "updated_unix": 1793462000,
  "scenes": {
    "2021_09_09_20_09_24": {
      "state": "ready",
      "reason": null,
      "job_id": "651911",
      "prepared_unix": 1793461500,
      "scene_dir": "2021_09_09_20_09_24"
    },
    "2021_09_09_20_09_40": {
      "state": "failed",
      "reason": "vehicle-side/pose/000000.json: missing",
      "job_id": "651911",
      "prepared_unix": null,
      "scene_dir": "2021_09_09_20_09_40"
    }
  }
}
```

`state` is one of:

| state | meaning |
| --- | --- |
| `not_prepared` | index knows the scene; no completed cache directory. |
| `preparing` | a prepare job is running (or was started) for it. |
| `ready` | complete schema-1 scene is in the cache. |
| `failed` | the last preparation failed; `reason` is the plain error. If the scene was prepared before, that version is still in the cache. |
| `stale` | the raw fingerprint or the adapter manifest changed since `ready`; it must be re-prepared. |

A scene is `ready` only when the cache directory contains both `manifest.json`
and `COMPLETE.json`. A scene whose `raw_fingerprint` no longer matches the
dataset's current fingerprint is `stale` even if it was ready (`reason`:
`raw dataset fingerprint changed`). So is a scene whose `COMPLETE.json` records
another `manifest_sha256` than the adapter's current manifest (`reason`:
`adapter manifest changed`): Coperceive's conversion rules for the dataset changed,
as for scenes prepared with v0.1.1 before the v0.1.2 adapter fixes, and for OPV2V,
V2XSet and V2V4Real scenes prepared before v0.2.0, which have LiDAR intensity 0
([what to do](opv2v.md#scenes-prepared-before-v020)). A prepare
builds a stale scene again; local `coperceive ingest` does the same instead of
skipping it. `job_id` is the
Slurm id that last prepared it; `null` otherwise.

## Per-scene status — `coperceive-cluster-scene-status-1`

`dataset status --cache C` returns one document with a list of these records,
plus the cache-level fields:

```json
{
  "schema": "coperceive-cluster-scene-status-1",
  "cache_root": "/scratch/alice/.../coperceive-cache/opv2v/3b1e2f0a9c77/test",
  "adapter": "opv2v",
  "raw_root": "/datasets/.../opv2v",
  "split": "test",
  "updated_unix": 1793462000,
  "raw_check": {"state": "complete", "reason": null},
  "scenes": [
    {
      "scene_id": "2021_09_09_20_09_24",
      "state": "ready",
      "reason": null,
      "job_id": "651911",
      "prepared_unix": 1793461500,
      "scene_dir": "2021_09_09_20_09_24"
    }
  ]
}
```

The same record is used inside `dataset.json.scenes`; `scene_id` is implied by
the map key there.

`raw_check` says whether status could check the raw split for changes:

| state | meaning |
| --- | --- |
| `complete` | the walk of the raw split and the stored fingerprint are both complete, so they were compared. |
| `incomplete` | one of the walks hit its entry or time bound (`reason`: `raw check incomplete`). Nothing was marked stale, and a raw change may not show. The app shows a note. |
| `not_run` | the raw files were not checked. |

A walk cut off by its bound covers a different part of the tree each run, so
its digest can change with no raw change. Only two complete walks mark ready
scenes stale (`raw dataset fingerprint changed`), in status and in a prepare. A
prepare keeps a complete stored fingerprint rather than replace it with a
truncated one. Clusters running an older Coperceive send no `raw_check`. The UI polls this command; `state`/`reason` are the only
fields it needs to render progress and failures, and `job_id` links a preparing
scene to its Slurm job.

`dataset status --cache C --live-claims` adds `live_claims`: the `preparing`
scenes whose claim is younger than four hours and whose job is still in this
user's queue (one `squeue -h -r -u <user>`). Without squeue every such claim
counts as live. The app reads it only when it previews "Prepare remaining", not
on every poll.

## Bounds and safety

- Detection/index accept `--max-scenes` (default 5000), `--max-entries`
  (200000) and `--timeout` (30 s) for index; they never write.
- Preparation is scheduled as a job array: one task per scene, CPU only (no
  GRES), `--cpus-per-task=1`, at most `%N` tasks at once (the preview's
  "Scenes at once", editable), a per-task scratch subdirectory, the existing
  preview/confirm hash, and a per-scene temporary directory moved into the
  cache when it is complete (see [Cache layout](#cache-layout)). Tasks on
  different nodes update `dataset.json` under
  `flock` plus an atomic `mkdir` lock (`flock` can be node-local on Lustre); a
  scene's claim records `<array job>_<task>`. See
  [prepare-profile.md](prepare-profile.md) for where the time goes.
- One failed scene does not stop the rest; its `reason` is kept. The claim takeover threshold is a fixed four hours, so the prepare
  job walltime must stay at or below four hours (the default is four hours).
- Nothing derived from licensed/unknown raw data is written to this repository;
  fixtures are synthetic.
- A failed `dataset detect|index|prepare|status` prints its JSON document with a
  one-line `error`/`reason` (e.g. `could not read <file>: <reason>`) and the same
  line on stderr; `--verbose` adds the traceback.

## Server support check — `coperceive capabilities`

`coperceive capabilities` prints
`{"schema": "coperceive-capabilities-1", "version": "0.1.0", "capabilities": ["cluster-datasets-2", …, "cluster-datasets-5"]}`.
`cluster-datasets-2` means: these commands, numpy-tagged records and
per-scene index errors; `cluster-datasets-3` adds `--split` on `index` and
`prepare`; `cluster-datasets-4` adds `prepare --images` and `dataset
previews`; `cluster-datasets-5` adds `dataset stream` (viewing over SSH). The
desktop needs `cluster-datasets-5`. When a desktop dataset command fails, and on Test
connection (row `cluster-datasets`), the app runs this command through the
saved argv. A build without it, or without `cluster-datasets-5`, gets one
message: `coperceive on this server is too old for cluster datasets (found X,
need a build with cluster-datasets-5). Update it with: <command>`, where the
command is `git -C <checkout> fetch --tags origin && git -C <checkout>
checkout v<app version> && <python> -m pip install -e <checkout>` for a git
checkout, else `<python> -m pip install --upgrade
git+<repository>@v<app version>`. Both move the cluster's copy to the app's
release tag; a development build whose tag is not published yet is internal.

## Desktop command names

The Rust commands call the saved server command over SSH and return the JSON
documents above unchanged (they do not re-shape them):

| Tauri command | arguments | returns |
| --- | --- | --- |
| `dataset_detect` | `{ profileId: string, path: string }` | detect document |
| `dataset_index` | `{ profileId: string, adapter: string, rawRoot: string }` | index document |

Both are read-only and use the profile's saved `coperceive_command` argv. A
failed remote command returns a plain error string; a successful `detect` with
no match returns `status:"none"` (not an error).


## Viewing: over SSH, no job

Preparing is once per scene: a prepared scene stays in the cache and is reused
until the raw data changes. Viewing runs **no Slurm job**. The app starts its
own viewer server on this Mac (`coperceive serve --remote-stream-argv …`), and
that server reads the prepared files over one long-lived SSH connection to a
read-only streamer on the login node:

    ssh <the profile's options and host> <coperceive argv> dataset stream \
        --root <cache split directory> --root <dataset raw root>

- **One connection, pipelined; concurrency is protocol 2.** Requests are JSON
  lines on the streamer's stdin, each with an id; replies are a JSON header
  line and the bytes, and every header carries its request's id. A request
  that opts into protocol 2 is answered on a small bounded pool (four workers,
  at most 32 accepted-but-unanswered requests), so a large point-sweep read
  does not hold up the small manifest/stat replies queued behind it; its replies
  may arrive out of order. A request without the field keeps the old behaviour
  exactly: it is answered one at a time, in request order, so raw legacy
  consumers that read one reply per request (the cluster-dataset app e2e) keep
  working byte for byte. A slot is held until the writer has written that
  request's reply — for protocol-1 replies too — so on a slow link finished
  replies are bounded by the same 32-request cap and the reader is backpressured
  instead of buffering sweeps in memory on the (shared) login node. If stdout
  breaks (a dropped SSH session), the streamer releases the queued slots and
  exits instead of blocking forever on a slot nobody would free, so there is no
  orphaned streamer left behind. A second concurrent protocol-2 request reusing
  an id that is still in flight is refused with a `duplicate_of` error whose
  `id` is `null` (so a client cannot mistake it for the original request's
  reply), and an id is retired only after its reply is written, so it cannot be
  reused in the gap. The SSH options are the
  app's usual ones (`BatchMode`, `ControlMaster=auto`, `ControlPersist`). Every
  remote argument is shell-quoted; file paths only travel on stdin, never
  through a shell.
- **Read-only and confined.** The streamer reads only below its `--root`s:
  the dataset's cache split and its raw root (for "Read originals" camera
  images). It refuses absolute paths, `..`, NUL, and anything whose `realpath`
  leaves the roots, symlinks included. It never writes. Requires
  `cluster-datasets-5`.
- **Cancellation.** A client may send `{"op":"cancel","id":N}` (no reply of its
  own; unknown ids are harmless). A request still queued is skipped; an
  in-flight read may finish on the cluster, but its reply — header and bytes —
  is dropped, so the link is not spent on data the viewer no longer waits for.
  The viewer cancels a point-sweep read when the browser disconnects mid-read,
  and the player can cancel prefetched point clouds on a seek.
- **Protocol 2 is additive; protocol 1 clients are unchanged.** A request may
  carry `"protocol": 2`; its reply then adds `protocol`, `queue_ms` (time from
  the streamer reading the line to a worker handling it), `read_ms` (handler
  time) and `bytes` (payload length). A request without the field gets exactly
  the old reply, field for field. The new client also works against a streamer
  too old to know the field — the timing fields are then absent. The aggregate
  `{"op":"stats","id":N}` op returns the streamer's counters and p50/p95 queue
  and read times.
- **What crosses the link.** Each scene's small files (manifest and tables) are
  mirrored on first open; point sweeps and camera images are read as byte
  ranges on demand, prefetched ahead of playback (as in "Buffering…"), and kept
  in a local cache capped at 2 GB (Settings → Cluster datasets → "Viewing
  cache", with "Clear cache"). The cache lives in
  `~/Library/Caches/nl.adarsh.coperceive/remote-view/`.
- **While a prepare job runs**, scenes with `COMPLETE.json` are listed and
  viewable; the others join the viewer's list as they finish. Viewing still
  works when no job can be submitted (no free nodes).
- Every further **Open** of a scene of the same dataset reuses the viewer
  server and its connection, and points the open viewer at the scene
  (`#/viewer?scene=…`). Opening another dataset or a local folder stops it.

### Open predictions (Job watch, Run history)

**Open predictions** shows a finished run's predictions in this same viewer
server, with no Slurm job and no remote viewer session:

- **Which dataset.** A built-in model's saved plan names the prepared scenes its
  run line read (`model run … --scenes <dir>`) and its raw root. The app streams
  exactly those, reusing the server when that dataset is already open. Both paths
  must lie inside the profile's data, code or results folders. A custom pipeline's
  plan names no dataset: open the dataset first. Its `predictions.jsonl` is then
  imported on the cluster against the open dataset into
  `<run output>/viewer-predictions` (never into a dataset root). The import
  command is shown in the confirmation dialog first and runs only as shown;
  nothing is imported without that confirmation.
- **What crosses the link.** The run is a prediction store at `<run output>/<plan>`
  (`model run --out <run output> --run-id <plan>`). One SSH command
  (`# coperceive-predictions-copy`, the paths as arguments) sends the files the
  viewer reads, and nothing else: `run.json` and the run's `perturbation.json`,
  `contribution.json` and `capsule.json` when it has them, and
  per scene `boxes.parquet`, `metrics.json`, `matches.parquet`, `outcomes.json` and
  `transmitted.json`.
  `outcomes.json` (each object's distance) and `perturbation.json` (the run's fault,
  when `run.json` records none) are what the viewer's Failures section needs to give
  the same failure groups as `coperceive eval failures --from-scores` on the cluster.
  `contribution.json` (the [agent contribution](../guides/agent-contribution.md#a-run-on-a-cluster)
  report) and `capsule.json` (the [capsule](../eval.md#capsule-in-the-viewer)) are there only when
  you wrote them into the run's folder on the cluster. The viewer checks each before it shows it.
  **Every Open predictions replaces both on this computer with the cluster's, or removes them when
  the cluster has none**, so a report or a capsule written only on this computer is lost: write it
  on the cluster, or keep it in another folder.
  `transmitted.json` (the bytes of features each agent sent, when the run measured them) is
  read by **What agents send** and **Accuracy against bytes**, and only when its hash is the
  one in `run.json`. A run copied before the app fetched it: choose **Open predictions** again.
  A run's saved feature maps (its scenes' `features` folders, from
  `coperceive model run --capture-features`) are left out: the viewer's
  [Feature maps](../viewer.md#fetch-the-maps-of-a-cluster-run) block offers to fetch those
  of the scene on screen. Opening the run again keeps them while its `run.json` is the same,
  also when a report or a capsule was written beside it since.
  The copy is byte-exact, capped at 512 MiB (a larger run is refused, not cut; in a
  scored run `outcomes.json` can be the largest of these files, so a scored run with
  many scenes reaches the cap sooner), and lands in the server's predictions root
  `<viewing cache>/mirror/<dataset>/predictions/<plan>`. That root is passed to
  every streamed server (`--predictions`), so a new run appears without a restart.
- **Then** the viewer opens on the run's first scene (`#/viewer?predictions=<plan>&scene=<scene>`).
- **A run with no predictions folder yet** (`<run output>/<plan>` missing, or no
  `run.json` in it) is a plain error naming the folder. Nothing is started and
  nothing is changed.

### Per-request timing and `GET /api/stream-stats`

Timing is measured in Python on both ends of the SSH pipe: the streamer reports
its own queue wait and read time, the viewer's `StreamClient` records the local
write→reply transfer time and bytes, and the app's viewer server times each
`/api/scenes/{id}/frame|points|image` request around its remote work. The Rust
side (`src-tauri`) only spawns and manages the sidecar that runs this Python
viewer server — there is no Rust data path, so there is nothing to time there
beyond sidecar startup and health.

`GET /api/stream-stats` is additive to the HTTP contract and returns a
versioned document with exact counters and the last 512 samples of each
statistic (bounded memory, built under a lock, safe for a long session):

```json
{
  "schema": "coperceive-stream-stats-1",
  "requests": 120,
  "bytes": 81920000,
  "queue_ms": {"count": 512, "p50": 0.4, "p95": 2.1, "max": 9.0},
  "read_ms": {"count": 512, "p50": 0.8, "p95": 5.3, "max": 32.0},
  "transfer_ms": {"count": 512, "p50": 19.8, "p95": 61.2, "max": 240.0},
  "active": 1,
  "queued": 4,
  "samples": 512,
  "cancelled": 3,
  "http_ms": {"count": 512, "p50": 12.0, "p95": 90.0, "max": 300.0},
  "by_endpoint": {"frame": {}, "points": {}, "image": {}},
  "remote": {"requests": 120, "bytes": 81920000, "cancelled": 3, "outstanding": 4}
}
```

`active` is stream-backed requests being served now, `queued` is the client's
outstanding stream requests, and `remote` is the `StreamClient`'s own snapshot.
`by_endpoint` and `remote` are additive and safe for the viewer to ignore. The
points endpoint is an `async` route that runs the remote read in a worker
thread and polls `request.is_disconnected()`; when the browser has gone it
cancels the read and answers 499 with no body, so the request never waits for
bytes with no reader. That polling needs the raw receive channel, so the API
auth guard is plain ASGI middleware rather than Starlette's
`BaseHTTPMiddleware` (which wraps `receive` and makes `is_disconnected()`
always false). The HTTP contract of the other routes is unchanged.

### Benchmarks

`scripts/bench/remote_view_bench.py` (unchanged) measures playback;
`scripts/bench/stream_bench.py` replays the same synthetic 2-agent
OPV2V-sized scene through the real viewer server and streamer over
`scripts/bench/link.py` (half the round trip each way, bandwidth cap; no
`tc`, no real SSH). It reports playback (fps, frame p50/p95, "Buffering…"
stalls, buffered-ahead seconds) plus the per-request queue/read/transfer
statistics from `/api/stream-stats`, head-of-line blocking (small `stat`
replies submitted behind a 16 MB sweep read) and the bytes a cancelled
prefetch avoids:

    .venv/bin/python scripts/bench/stream_bench.py --rtt 20 --mbps 12 --frames 40
    .venv/bin/python scripts/bench/stream_bench.py --smoke   # tiny fixed case, runs in CI

The JSON document is printed on stdout (the schema is
`coperceive-stream-bench-1`) and a small table on stderr. `--hol-only` runs
just the head-of-line probe; it only uses streamer/client calls that already
existed before protocol 2, so a before/after pair can be taken on the same
machine: unpack the previous release with
`git archive <sha> | tar -x -C /tmp/base`, copy `scripts/bench/stream_bench.py`
there, and run it with `PYTHONPATH=/tmp/base`.

### Measured (synthetic data, fake link, local Mac)

These are not cluster numbers: the scene is synthetic (2 agents, 56 000
points per sweep, 10 Hz), the "network" is `scripts/bench/link.py`, and the
runs were on a shared, heavily loaded Mac (load average 40–55 during some
runs). Wall-clock playback is noisy under that load; the head-of-line and
cancellation comparisons do not depend on absolute speed and are the durable
result.

Playback through the release's serial streamer (before this branch), measured
with `scripts/bench/remote_view_bench.py`:

| link | playback (first time) | median frame | "Buffering…" frames | from the local cache |
| --- | --- | --- | --- | --- |
| 20 ms, 25 MB/s | 9.7 fps | 160 ms | 0 of 60 | 10 fps, ~18 ms |
| 20 ms, 50 MB/s | 9.9 fps | 112 ms | 0 of 60 | 10 fps, ~18 ms |
| 40 ms, 25 MB/s | 9.7 fps | 223 ms | 0 of 60 | 10 fps, ~18 ms |
| 40 ms, 50 MB/s | 9.8 fps | 156 ms | 0 of 60 | 10 fps, ~18 ms |
| 40 ms, 10 MB/s | 5.7 fps | 841 ms | 35 of 60 | 10 fps, ~21 ms |

Opening the scene took 0.6–1.9 s; 60 frames moved about 102 MB (1.7 MB per
frame), so below about 18 MB/s the first pass is bandwidth-bound and buffers;
once cached it plays at full rate.

Playback through this branch's concurrent streamer, same synthetic scene and
fake link, measured with `scripts/bench/stream_bench.py` (40 frames per run;
"before" is `remote_view_bench.py` on the release commit):

| link | playback before → after | median frame before → after | "Buffering…" before → after |
| --- | --- | --- | --- |
| 20 ms, 25 MB/s | 9.3 → 9.3 fps | 169 → 273 ms | 0 → 1 of 40 |
| 20 ms, 12 MB/s | 6.8 → 6.3 fps | 689 → 705 ms | 21 → 22 of 40 |
| 40 ms, 10 MB/s | 5.0 → 5.5 fps | 866 → 821 ms (p95 1136 → 989) | 18 → 13 of 40 |

Playback is unchanged within the noise: above about 18 MB/s both play at
10 Hz, and below it both sit at the bandwidth ceiling (1.7 MB per frame is
~7 fps at 12 MB/s and ~5.9 fps at 10 MB/s). That is expected: one request at a
time or concurrent, the same bytes cross the link. An interleaved A/B on the
same machine and load (20-frame runs, base and branch alternating) showed no
regression either; e.g. 20 ms / 50 MB/s first-pass playback was 9.37 fps
(base) and 9.40 fps (branch) in the first pair.

When the shared machine became quieter (load average 7–11), a same-load paired
run (20 frames, base commit then branch, `remote_view_bench.py`) showed
playback parity: at 20 ms / 50 MB/s, first pass 9.71 fps (127 ms median) before
and 9.28 fps (122 ms) after, and from the local cache 10.2 vs 10.2 fps (20.6 vs
13.0 ms median); at 20 ms / 12 MB/s, first pass 6.75 fps (621 ms) before and
6.54 fps (627 ms) after, both at the ~7 fps bandwidth ceiling, with stalls
varying between runs (9 vs 5). No playback regression.

What does change, under the same benchmark:

| measurement (synthetic, fake link) | before | after |
| --- | --- | --- |
| three `stat` replies submitted behind a 16 MB sweep read, 20 ms / 12 MB/s | 1385, 1367, 5364 ms — the read's own time, one run each | 27, 28, 27 ms — one one-way RTT, independent of read size |
| seek: 8 prefetched sweeps (7.2 MB) fetched vs cancelled, 20 ms / 12–25 MB/s | no cancel op, so 7.2 MB always crosses | 0.9 MB crosses; 87.5% of the prefetch does not |
| seek: the same at 40 ms / 10 MB/s | 7.2 MB | 1.8 MB; 75% does not cross |
| per-request visibility (`GET /api/stream-stats`, 40 frames, 20 ms / 25 MB/s) | none | queue p95 0.8 ms, read p95 2.7 ms, transfer p95 165 ms, HTTP p95 171 ms |

An in-flight read (up to the four workers) may finish on the cluster before a
cancel arrives, which is why one or two of the eight prefetched sweeps still
cross the link; the reply is dropped either way. The runs were at load average
40–55 on the shared Mac, so treat absolute playback milliseconds as noise and
the paired comparisons as the result. No real-cluster measurement is claimed.

## Camera-image settings and previews (desktop)

| Tauri command | arguments | returns |
| --- | --- | --- |
| `get_camera_images_setting` | `{ "profileId"?: string }` | `{ "default": "originals"\|"previews", "profile": "originals"\|"previews" \| null, "effective": "originals"\|"previews" }` |
| `set_camera_images_setting` | `{ "profileId"?: string, "mode": "originals"\|"previews"\|null }` | the same document |
| `dataset_previews_command` | `{ "profileId": string }` | `string`: the command that removes the previews, as the confirmation dialog shows it; contacts nothing |
| `dataset_previews` | `{ "profileId": string, "removeCommand"?: string }` | the `coperceive-cluster-previews-1` document (after removal when `removeCommand` is given) |

The setting is stored in `state.json` (`camera_images_default`, and
`camera_images_by_profile` keyed by profile id). Changing it never touches
prepared scenes; it only sets what the next prepare preview starts with.
Without `removeCommand`, `dataset_previews` only reads. It removes the previews
only when `removeCommand` is exactly the text `dataset_previews_command` gives
for the profile as it is now, so the command that runs is the one the user
confirmed. After an edit of the profile that changes the command (the results
folder, the coperceive command) it is refused and nothing is removed. An edit of
only the SSH destination does not change the text, so it is not noticed.

## Desktop prepare/status/open commands (frozen)

These names and argument shapes are the second half of the UI contract. All
return JSON and use the saved server profile and `coperceive_command`.

| Tauri command | arguments | returns |
| --- | --- | --- |
| `dataset_prepare` | `{ "profileId": string, "adapter": "griffin"\|"opv2v"\|"v2xset", "rawRoot": string, "split": string \| null, "scenes"?: string[] \| "all" \| "remaining", "workers"?: number, "images"?: "originals"\|"previews" }` | **submission preview**: `{ "plan_id": string, "job_name": string, "partition": string, "walltime": string, "cpus_per_task": 1, "array_tasks": number, "throttle": number, "gres": null, "estimated_cache_bytes": number, "images": "originals"\|"previews", "estimated_preview_bytes": number, "cache_root": string, "script": string, "preview_hash": string }` |
| `dataset_prepare_submit` | `{ "profileId": string, "previewHash": string, "confirmed": boolean }` | `{ "job_id": string, "state": "pending"\|"running"\|"completed"\|"failed"\|"cancelled"\|"unknown", "queue_reason": string \| null, "plan_id": string }` |
| `dataset_status` | `{ "profileId": string, "adapter": string, "rawRoot": string, "split": string \| null, "cacheRelative": string }` | `coperceive-cluster-scene-status-1` document |
| `dataset_open` | `{ "profileId": string, "adapter": string, "rawRoot": string, "split": string \| null, "cacheRelative": string, "sceneId"?: string }` | `{ "origin": string, "token": string, "server_version": string, "data_root": string, "target_type": "remote" }` |

`cacheRelative` is the index's `cache.relative_path`. `dataset_status` and
`dataset_open` read `<results_root>/<cacheRelative>`, the split the index named
and the prepare job writes. The app never computes the path from `rawRoot`,
because the hash is taken from the raw root's real path on the server. The path
must be `coperceive-cache/<adapter>/<12 hex>/<split>` (`all` without a split),
or the command is refused. The dataset view reads status only once it has an
index, cached or fresh.

The prepare job is named `coperceive-dataset-<hash>-<split>` after that path,
so jobs for two datasets that each have a `test` split never share a name. Each
array task runs `dataset prepare --scenes <one scene>`, which exits 2 when that
scene failed, and not when another scene in the cache did.

`images` omitted means the user's default for this server profile (Settings →
Cluster datasets → "Camera images when preparing"; else the app-wide default;
else `originals`). The preview echoes the mode it used, and the script passes
`--images` explicitly, so a different mode is a different script and a
different `preview_hash`. `estimated_preview_bytes` is the extra disk the
previews mode would use for the selected scenes, whichever mode is chosen, so
the UI can show the cost next to that option.

`scenes` omitted means all scenes, same as `"all"`. `"remaining"` ("Prepare remaining") is resolved when the preview is made, from `dataset status --cache C --live-claims`: the indexed scenes the cache does not know, or knows as `not_prepared`, `failed` or `stale`. A `preparing` scene is left out while its claim is live: younger than four hours, and its job still in this user's `squeue`. Ready scenes are never submitted again. When nothing is left, the preview is refused with "Every scene is prepared or being prepared." An older coperceive without `--live-claims` (capability `cluster-datasets-6`) gets a plain `dataset status`, and every preparing scene counts as live. A prepare task still checks each claim itself, so a scene claimed by another user's live job is skipped, not prepared twice. `workers` is the array throttle (scenes at once), optional: when omitted the backend uses `min(selected_scene_count, 8)`; it is clamped to 1–16 either way. The preview has `cpus_per_task: 1`, `array_tasks` (one per selected scene; "all" is every scene the index lists) and `throttle`; the script lists the scenes in a shell-quoted `SCENES=(…)` array, and each task runs `dataset prepare --workers 1 --scenes "${SCENES[$SLURM_ARRAY_TASK_ID]}"`. `cache_root` is the absolute cache split directory (`results_root` + `cache.relative_path`) so the UI never computes it. `split` is `null` only for
Griffin. `dataset_prepare` renders the full script but submits nothing.
`dataset_prepare_submit` requires the exact `preview_hash`; a changed preview or
an unconfirmed call submits nothing and returns a plain error. The preview is
the existing job-submit preview shape plus the additive
`estimated_cache_bytes`, and its script contains a `# No GPU requested
(CPU-only job).` line, the job-owned scratch subdirectory trap,
`#SBATCH --array=0-<n-1>%<throttle>` and `--cpus-per-task=1`. Following the
job, the app treats the array as running while any task runs or waits, and as
failed when any task did not complete.

`dataset_open` serves the **cache split directory**, not the raw root, so the
viewer's scene list is exactly the ready cache scenes. It passes
`--media-root <raw_root>` so camera images resolve through each scene's `raw`
link (see Camera images). It reuses an existing
remote session for the same cache directory when one is running; `sceneId` is
the requested first scene and does not prepare anything by itself (the UI calls
`dataset_prepare` for a priority scene first).

# v0.2 B8: scene search

Written on 2026-12-21 for `release/v0.2.0`. Existing code is cited as `path:line` at the base commit `fb530b8`; files this work adds are cited by name. **Unverified** means not checked here; what would settle it is stated next to it.

Scene search answers "which of my prepared scenes, and which moments in them, look like this?" with a small deterministic query language over an index of scene facts. It ships in three parts. This document covers all three; the first part is the index, the language and the CLI.

## 1. What exists

| What | Where |
| --- | --- |
| Time lookups: `TimeMode`, `query_time`, `query_agents`. No scene filter, no grammar | `coperceive/query.py:17-117` |
| Which datasets record who observed an object: OPV2V and Griffin only, and only when the boxes have track ids | `coperceive/seen_by.py:36-62`, `:88-104` |
| A scene read without its points | `coperceive/store.py:136-223` (`read_scene(path, points=False)`) |
| The adapter that prepared a scene, in `COMPLETE.json` (a marker beside the tables, not part of schema 1) | `coperceive/seen_by.py:73-85`; `coperceive/adapters/ingest.py:4-8` |
| Scene folders under a root: hidden names and `.partial` skipped | `coperceive/viewdata.py:51-86` (one level); `src-tauri/src/library.rs:213-272` (one or two levels, the desktop library) |
| The library's per-scene record: agent count and types, town from an agreed `platform.map_name`, sample count, duration. No classes, boxes, distances or visibility | `src-tauri/src/library.rs:87-115`, `:300-325` |
| The library's filter: a substring of scene id, dataset name or town | `web/src/desktop/LibraryScreen.tsx:608-617` |
| `coperceive dataset index`: a listing of a *raw* dataset tree. A different thing from the index here | `coperceive/cluster_datasets.py:1053` |
| The viewer reads `scene=` from its address and no time | `web/src/viewer/Viewer.tsx:1189-1198` |
| Weather: no prepared scene stores it. Griffin's raw scene index has a weather string that the adapter does not read | `docs/geometry/conventions.md:155`; `coperceive/adapters/builtin/griffin.yaml:29-32` |

Nothing parses a query today, and no per-scene statistics are stored anywhere.

## 2. The scene index

**What it is.** One JSON file, format `coperceive-scene-index` version 1, with the schema `docs/spec/scene-index.schema.json`. Per scene: its path relative to the indexed folder, scene id, a digest, the duration, one `facts` object for the whole scene and one per sample. A sample is a distinct pose time, which is a step of the viewer's scrubber (`coperceive/viewdata.py:136-138`). `facts` holds: agents and agents per type; boxes and boxes per class; the horizontal distance from each box to the agent that recorded it (min, median, max; the same distance the evaluator's range uses, `coperceive/evaluation/geometry.py:166-168`); the horizontal distance between agents (min, max); and, only where the scene records them, tracked objects seen by one agent or by more than one (`seen_by`) and the smallest stored visibility value.

**Never guessed.** `dataset` is the adapter in `COMPLETE.json`; `town`, `weather` and `time_of_day` are the agents' `platform` values `map_name`, `weather` and `time_of_day` when every agent that states one agrees (the library's rule for `map_name`). A fact that is not recorded is absent from the file. No built-in adapter writes `weather` or `time_of_day` today, and the generic bring-your-own adapter writes only `role` (`coperceive/adapters/generic.py:438`), so those two are absent for every scene those adapters prepare. A scene has them when a custom adapter manifest sets them in its `platform` block or when it was written directly with them; the guide and `docs/spec/format.md` name the two keys. Reading Griffin's weather would change the Griffin adapter manifest, and with it the digest that makes every prepared Griffin scene rebuild; that is left out of v0.2 and the form of the real values is **unverified** (read one raw `scene_infos.json`).

**Which agents are "at" a sample.** Those with a pose at exactly that time. This is the rule the viewer draws by (`coperceive/viewdata.py:8-9`), so what a hit shows is what the query counted, and it is what `coperceive.query.query_agents(scene, t, TimeMode.EXACT, tolerance_us=0)` answers. The builder does not call that function once per sample: each call checks and scans every agent's whole time list (`coperceive/query.py:62`, `:120-130`), which made indexing quadratic in the number of samples. It looks the time up in the pose table it has already read, and a test holds the two answers equal on every fixture scene. `coperceive/query.py` stays the time-lookup module and is not changed.

**Which folders.** A folder with `manifest.json` directly under the root (what the viewer's server lists), or a folder one level below with `manifest.json` and `COMPLETE.json` (what the desktop library lists). The second marker matters there: the library keeps shared maps as `maps/<name>/manifest.json` (`src-tauri/src/library.rs:385-389`), which is not a scene. Hidden names and `.partial` imports are skipped, and so is a folder that cannot be listed (another user's folder, `lost+found`), as the library scan skips it (`src-tauri/src/library.rs:252`).

**Where it lives.** `ROOT/.coperceive-index/scenes.json` by default, or the path given with `--index`. The builder refuses a path inside any scene folder (a folder with `manifest.json` and either `COMPLETE.json` or one of the scene tables; a `manifest.json` alone, as web projects have, is not a scene), and it never writes anywhere else. Before it reads a scene it proves that the file can be written, so a read-only folder is an error at once, with the advice to pass `--index`, and not after the whole build. A dot-folder at the root is skipped by the Python scene listing and by the library scan (cited above); the library's per-scene size and the bundle exporter walk scene folders only (`src-tauri/src/library.rs:155-172`, `coperceive/bundle/export.py:797-806`), and moving a library moves the folder with it (`src-tauri/src/library.rs:584-605`). Paths in the file are relative, so it carries no machine path.

**Cost and rebuild.** Indexing a scene reads `manifest.json`, `COMPLETE.json` and the pose, box and object tables once (plus the small image table that `read_scene` always reads); points are never opened. Time grows with poses + boxes (one pass over each, plus the pairs of agents at each sample), memory with the scene's poses and boxes. Each entry stores `source_digest`: SHA-256 over a builder revision, the bytes of `manifest.json` and `COMPLETE.json`, and the size and modification time of the three tables. A scene whose digest is unchanged is kept without being read. The same folder, unchanged, gives the same bytes (sorted keys, no timestamp in the file); a copy or a restore that changes the tables' modification times gives other digests, so another file with the same facts. A scene that cannot be read is reported and left out; the rest are written. Such a scene is not in the index, so a later search counts it as "new or unreadable" until its folder is repaired or removed. `coperceive scenes search` compares the digests first and says when the index is out of date; `--no-check` skips that.

## 3. The language

The grammar and every field are in the user guide, `docs/guides/search-scenes.md`. In short: tests such as `agents >= 3`, `duration in 10s..20s`, `classes has any (pedestrian, cyclist)`, `range.min < 10m`, `dataset in (opv2v, griffin)`, `recorded(weather)`, joined with `and`, `or`, `not` and parentheses. A field written as `sample.<field>` is tested per sample; a query with such a field returns the matching sample times.

- **Implementation.** `coperceive/search/language.py`: a hand-written tokenizer and recursive-descent parser, standard library only. There is no `eval`, and no regular expression is built from user text: text is compared by equality or as a plain substring. Limits: 2,000 characters, 24 nested `not` or `(` levels.
- **Errors.** One `QueryError` type with a code, the position, and a message that says what was found and what is allowed there. All 22 codes and messages are one table (`ERRORS`); a test requires a case for each.
- **Units are exact.** A value such as `700ms` is read as the decimal number 0.7, the same number as 700000 microseconds divided by 1e6, so `=`, `<` and `>=` agree with sample times at the boundary. Durations stay floating-point seconds; a time beyond 2^53 microseconds (about 285 years) would lose that guarantee.
- **Not recorded is not "no".** A test on a fact without a value is *unknown*; `not` keeps it unknown, `and` and `or` follow three-valued logic, and only a true query is a hit. The result counts, per field, the scenes where that happened, and names class names that occur in no indexed scene (a likely typo).
- **Results.** Ordered by scene id, then path. Each hit carries the scene id, the path, and the time and index of the first matching sample (the scene's first sample for a query without a per-sample test): what a viewer needs to open there.
- **Where the v0.2 mission brief's wording was not followed.** The brief describes the language as "extending `coperceive/query.py`". That module is the core time lookup, imported by the model, the validator and the dataset code. The language is its own package, `coperceive/search/`, and `query.py` is left unchanged. The one time rule the index needs is `query.py`'s exact lookup with no tolerance; section 2 says why the builder answers it from the pose table and how a test ties the two together.

## 4. The three parts

1. **Index, language, CLI** (this part): `coperceive scenes index ROOT` and `coperceive scenes search ROOT 'QUERY'`, plain text and `--json`. The command is `scenes` (plural, a folder of scenes) beside the existing `scene pack` (one scene); the help of each says which is which. The module is loaded only for this command, and a search imports neither numpy nor pyarrow, so the desktop app can run it the way it runs `validate` (`src-tauri/src/main.rs:2825-2831`).
2. **Search in the app**: a search field in the Library, the result list, and opening the viewer at the hit. The Library's list comes from a Tauri command, not from the Python server, so this part adds a command that runs `scenes search --json`. It also has to reconcile three facts that the Library record and the index both carry and define differently: `dataset` (the library uses the parent folder name, `src-tauri/src/library.rs:291-298`; the index the adapter), `duration` (the library adds one sample step to the span, `src-tauri/src/library.rs:38-58`; the index keeps the span from the first to the last sample, so that `sample.time <= duration` holds and a value in `ms` or `s` compares exactly) and `samples` (the library reads the count in `COMPLETE.json`; the index counts distinct pose times). The guide states the difference; part 2 either shows the index's values in its results or bumps the builder revision to change them. Opening the viewer at a time needs the shared "open at scene and time" action, which does not exist yet.
3. **Optional local language model**: plain English is translated into a query. Rules, fixed here so the first two parts cannot grow a dependency on it:
   - it is **off by default**;
   - it talks only to an endpoint the user configured, of the form `http://127.0.0.1:<port>`: scheme `http`, host exactly `127.0.0.1`, an explicit port, no user info; no redirect is followed and no proxy is used, and the check is made where the request is sent, because the webview has no content-security policy to rely on (`src-tauri/tauri.conf.json:31`);
   - the request carries the grammar and the user's sentence, and nothing about the scenes;
   - **the translated query is always shown and can be edited before it runs**; it is never run automatically, and it goes through the same parser as a typed query, so a wrong translation is a visible `QueryError`;
   - **the language works without it**: nothing in parts 1 and 2 calls it.

## 5. Risks and open points

- **Size and time on real folders are unmeasured** until the verification job in the pull request has run. Per-sample facts make the file grow with the number of samples; the file is compact JSON and is read whole by a search.
- **Modification times are part of the digest.** Copying a library without keeping them makes the next `scenes index` read every scene again. That costs time, not correctness. The opposite choice (sizes only) could keep a stale entry.
- **`seen_by` follows track ids**, as the viewer's colouring does: a track id two agents use under different classes counts as seen by both, although it is not a shared object of the scene (`coperceive/diagnostics.py:23-51`).
- **V2V4Real pairs boxes across cars by a per-file key** (`docs/geometry/conventions.md:92`); that dataset has no `seen_by` in the index, by the same policy as the viewer.
- **Two scenes with one id** in different folders are both listed; the path tells them apart.
- **The search result has no JSON Schema yet.** Its keys are listed in the guide; part 2, its first machine reader, adds the schema.

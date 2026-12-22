# B2a: open the viewer at a scene, time, run and output

Design note for the first part of v0.2 item B2 (failure miner), against `release/v0.2.0` at
`11c31a0`, with the code. User documentation: [Viewer, "Link to a place"](../viewer.md#link-to-a-place).

**Why.** The failure list, the agent-disagreement list, scene search results, the dataset
check's "Go to", shared links and job notifications all open the viewer at a given place. The
hash carried only the scene, and a run only at page load. This part builds the one way to do it.

## What exists

| What | Where | Used how |
| --- | --- | --- |
| `scene=` in the hash | `hashScene` in `Viewer.tsx`, on open and on `hashchange` | Now read by the new parser. |
| `predictions=` in the hash | read once at page load; the desktop shell sets it and reloads | Replaced by the wanted place. |
| First sample of a scene | `initialSampleIndex` in `sceneNav.ts`: exact saved time, else nearest | The rule is now `nearestSampleIndex`, shared. |
| Server id rules | scene routes (`_scene_dir` in `app/server.py`), `check_run_id` | Followed by the parser; one fixture holds both sides to the same rows. |
| Desktop open path | Library `onOpenScene(path)`, `start_local`, a new viewer window at `#/viewer` | One optional argument more. |

## The location and its parameters

`web/src/viewer/viewLocation.ts`, a pure module: `ViewLocation { scene?, timeUs?, predictions?, output?, compare? }`.

| Field | Hash parameter | Why this name |
| --- | --- | --- |
| `scene`, `predictions` | `scene`, `predictions` | Existing. |
| `timeUs` | `time_us` | The frame route's name for a sample time. The unit is in the name, so a later link format in seconds cannot be confused with it. |
| `output` | `output` | The viewer's own word (the Output menu); the value is the existing output key. |
| `compare` | `compare` | The name of the same value on the prediction routes. |

`parseViewLocation(hash)` never throws: a value that fails its rule is dropped and the rest
kept, a repeated key is dropped, unknown keys are ignored. `formatViewLocation(location)`
writes the valid values in a fixed order, strictly percent-encoded; `format(parse(x))` is a
fixed point. `scene` is optional (existing `predictions=` links carry none): the scene shown.

## How the viewer applies and keeps a place

- On open and on `hashchange` the place is held as "wanted". Its time is applied when the
  scene's samples are known (exact, else nearest with a note in the status line), ahead of
  the saved playhead; it is a seek, so it also ends a "Buffering…" pause. Its run, output and
  compared run are applied once, when the scene's run list is known; what is missing is said
  in the status line until the user chooses in the menus, and the viewer's choice stays.
- A place for a scene that is not listed yet waits whole (time and run) until the scene is
  listed, on open as while open; the status line says so. The landing page's poster ignores
  the hash. The hash is kept current with `history.replaceState`, 400 ms after the last change,
  never over a place whose `hashchange` is still on its way, and with no time while playing.

## Contract for later callers

- **Same window** (failure list, disagreement list, scene search results in the viewer):
  call `goToViewLocation({ scene, timeUs, predictions, output, compare })` with only what
  the entry knows; absent fields leave the viewer's state alone, so a place cannot switch a
  comparison off. Never write the hash directly, and add no parameter outside this module.
- **Desktop main window** (dataset check "Go to", notifications): `onOpenScene(path,
  location)`. The location travels as `viewQuery` on the existing `start_local` command into
  the new viewer window's hash: no new command or permission. Leave `scene` out unless it is
  the id the library lists (a place for an unlisted scene waits). Cluster datasets and "Open
  predictions" build their query in the shell and pass the same checked query for a time.
- **Shared links**: the external format keeps its own strict parser, whose result maps onto
  a `ViewLocation` and these calls. A new field is added here, with its rule and a docs row.

## Risks

- The viewer rewrites the hash, so code that compared the whole hash with `#/viewer` must
  compare the route only (one desktop end-to-end expectation changed for this).
- `onOpenScene` restarts the local session and re-creates the viewer window on every call:
  seconds, even for the scene already open. A part that needs fast jumps from the main window
  should set the open viewer window's hash, as the shell's scene switch does (checked query).
- The status-line note is the only signal of an inexact landing. A list that must know can
  compare its time with the scene's sample times before it calls.

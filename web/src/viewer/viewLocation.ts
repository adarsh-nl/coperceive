// SPDX-License-Identifier: Apache-2.0

/**
 * One way to name a place in the viewer and to go there: a scene, a sample time, a
 * prediction run with one of its outputs, and a compared run. The viewer's hash carries it,
 * `#/viewer?scene=…&time_us=…&predictions=…&output=…&compare=…`, for a link, a reload, the
 * desktop shell and every list that opens the viewer. The five names are documented in
 * docs/viewer.md ("Link to a place") and must not change.
 *
 * Parsing is strict and never throws: a value that fails its rule is dropped and the rest
 * is kept. Keys this module does not know are ignored.
 */

import { sameEvalProtocol } from "../desktop/runPlan";
import { outputKey, type RunInfo } from "./predictionTypes";
import { nearestSampleIndex } from "./sceneNav";

export interface ViewLocation {
  /** Scene id. Absent: the scene the viewer shows, or opens first. */
  scene?: string;
  /** Sample time in microseconds, as in the scene's `times_us`. */
  timeUs?: number;
  /** Prediction run id. */
  predictions?: string;
  /** Output of that run, `agent_id|source` (`outputKey` in predictionTypes.ts). */
  output?: string;
  /** Run id of the compared run (run B). */
  compare?: string;
}

const VIEW_ROUTE = "#/viewer";
/** Dispatched on `window` to apply the place the hash already names once more. */
export const VIEW_LOCATION_EVENT = "coperceive-view-location";

/** Scene and run ids are directory names; none can be longer than this. */
const MAX_ID_LENGTH = 255;
// A control character, or half of a surrogate pair (which cannot be percent-encoded).
const UNSAFE = /[\p{Cc}\p{Cs}]/u;
// Digits only: no sign, leading zero, fraction or exponent.
const TIME_US = /^(0|[1-9][0-9]{0,15})$/;

/** The server's rule for a run id (`check_run_id`): a directory name without control characters. */
export function isRunId(value: string): boolean {
  const separator = value.includes("/") || value.includes("\\");
  return value !== "" && value.length <= MAX_ID_LENGTH && !value.startsWith(".") && !separator && !UNSAFE.test(value);
}

/**
 * The server's rule for a scene id on the scene routes (no path separator, no `..`, no
 * `.partial` ending), and never looser: hidden names, which the scene list skips, control
 * characters and over-long names are refused too. tests/fixtures/view_location/ids.json
 * holds these two functions and the server to the same rows.
 */
export function isSceneId(value: string): boolean {
  return isRunId(value) && !value.includes("..") && !value.endsWith(".partial");
}

/** `agent_id|source`, as `outputKey` builds it; either part may be empty. */
export function isOutputKey(value: string): boolean {
  return value.includes("|") && value.length <= 2 * MAX_ID_LENGTH + 1 && !UNSAFE.test(value);
}

/** The same place with every value that fails its rule left out. */
export function cleanViewLocation(location: ViewLocation): ViewLocation {
  const { scene, timeUs, predictions, output, compare } = location;
  const clean: ViewLocation = {};
  if (typeof scene === "string" && isSceneId(scene)) clean.scene = scene;
  if (typeof timeUs === "number" && Number.isSafeInteger(timeUs) && timeUs >= 0) clean.timeUs = timeUs;
  if (typeof predictions === "string" && isRunId(predictions)) clean.predictions = predictions;
  if (typeof output === "string" && isOutputKey(output)) clean.output = output;
  if (typeof compare === "string" && isRunId(compare)) clean.compare = compare;
  return clean;
}

/**
 * The place a hash names (`#/viewer?scene=…`, or any text with a `?`). A key given more
 * than once is dropped, because which value was meant is unknown.
 */
export function parseViewLocation(hash: string): ViewLocation {
  const queryAt = hash.indexOf("?");
  if (queryAt < 0) {
    return {};
  }
  const params = new URLSearchParams(hash.slice(queryAt + 1));
  const one = (key: string): string | undefined => {
    const values = params.getAll(key);
    return values.length === 1 ? values[0] : undefined;
  };
  const time = one("time_us");
  return cleanViewLocation({
    scene: one("scene"),
    timeUs: time !== undefined && TIME_US.test(time) ? Number(time) : undefined,
    predictions: one("predictions"),
    output: one("output"),
    compare: one("compare"),
  });
}

/** Percent-encode everything but letters, digits and `-_.~`, as the desktop shell does. */
function encode(value: string): string {
  return encodeURIComponent(value).replace(/[!'()*]/g, (char) => `%${char.charCodeAt(0).toString(16).toUpperCase()}`);
}

/**
 * The query for a place: its valid values in a fixed order, `""` for none. Parsing the
 * result gives the same place back, and formatting that gives the same text.
 */
export function formatViewLocation(location: ViewLocation): string {
  const clean = cleanViewLocation(location);
  const pairs: string[] = [];
  if (clean.scene !== undefined) pairs.push(`scene=${encode(clean.scene)}`);
  if (clean.timeUs !== undefined) pairs.push(`time_us=${clean.timeUs}`);
  if (clean.predictions !== undefined) pairs.push(`predictions=${encode(clean.predictions)}`);
  if (clean.output !== undefined) pairs.push(`output=${encode(clean.output)}`);
  if (clean.compare !== undefined) pairs.push(`compare=${encode(clean.compare)}`);
  return pairs.join("&");
}

/**
 * Show a place in the viewer of this window: the call for every list and button that opens
 * the viewer somewhere. It changes the hash, which the viewer follows (one history entry,
 * so Back returns to the place before). When the hash already names the place, for example
 * after playback moved on, the viewer is asked to apply it once more.
 */
export function goToViewLocation(location: ViewLocation): void {
  const query = formatViewLocation(location);
  const hash = query ? `${VIEW_ROUTE}?${query}` : VIEW_ROUTE;
  if (window.location.hash === hash) {
    window.dispatchEvent(new Event(VIEW_LOCATION_EVENT));
  } else {
    window.location.hash = hash;
  }
}

/**
 * Put the place shown into the hash without a history entry and without a `hashchange`
 * event, and return the hash the viewer knows afterwards. It writes only over `known`, the
 * hash the viewer last read or wrote, and over the bare route: any other hash is a place
 * someone has just asked for, whose `hashchange` is still on its way and will apply it.
 * Does nothing while the window is on another route.
 */
export function replaceViewLocationHash(query: string, known: string): string {
  const current = window.location.hash;
  const next = query ? `${VIEW_ROUTE}?${query}` : VIEW_ROUTE;
  if (current === next) {
    return next;
  }
  const unread = current.startsWith(`${VIEW_ROUTE}?`) && current !== known;
  if (unread || (current !== VIEW_ROUTE && !current.startsWith(`${VIEW_ROUTE}?`))) {
    return known;
  }
  try {
    window.history.replaceState(window.history.state, "", next);
  } catch {
    return known; // A browser that refuses the call (some limit history calls): the next change writes it.
  }
  return next;
}

/** The sample to show (null: the place names no time), what to say, and what the run list still decides. */
export type PlaceLanding = { index: number | null; notes: string[]; rest: ViewLocation };

/**
 * What a wanted place means for the scene that is shown: the sample at its time, else the
 * nearest one with a note. A place for another scene (one the user has moved on from) is
 * dropped; a place for a scene that is not listed yet never comes here, it waits.
 */
export function landInScene(wanted: ViewLocation, sceneId: string, timesUs: readonly number[]): PlaceLanding {
  if (wanted.scene !== undefined && wanted.scene !== sceneId) {
    return { index: null, notes: [], rest: {} };
  }
  const { timeUs, ...rest } = wanted;
  if (timeUs === undefined || timesUs.length === 0) {
    return { index: null, notes: [], rest };
  }
  const index = nearestSampleIndex(timesUs, timeUs);
  const landed = timesUs[index];
  const notes = landed === timeUs ? [] : [`No sample at ${timeUs} µs: showing the nearest one, ${landed} µs.`];
  return { index, notes, rest };
}

/** What the status line says while a place waits for a scene the library does not list. */
export function awaitedSceneNote(scene: string): string {
  return `Scene ${scene} is not in this library. If it is being prepared, it opens here when it is ready.`;
}

/**
 * What a place could not show as asked, for the status line of `scene`; each text is empty
 * or starts with a space. `sample` ("no sample at that time") shows on sample `index` only.
 * `place` (a scene that is not listed yet) and `runs` (a run, output or compared run the
 * scene does not have) show on every sample, until another place is asked for or another
 * scene opens; `runs` also ends when the user chooses in the Predictions menus.
 */
export type PlaceNote = { scene: string; index: number; sample: string; place: string; runs: string };

/** The run to select; the output and compared run to select (`""`: the default, none; absent: leave alone). */
export type RunChoice = { runId: string; outputKey?: string; compareId?: string; notes: string[] };

/**
 * The run, output and compared run to select for a wanted place, given the scene's runs and
 * the run selected now; null when the place names none of them. What the scene does not
 * have is said in `notes`, and the viewer's own choice stands in for it.
 */
export function chooseRuns(wanted: ViewLocation, runs: readonly RunInfo[], currentRunId: string): RunChoice | null {
  if (wanted.predictions === undefined && wanted.output === undefined && wanted.compare === undefined) {
    return null;
  }
  if (runs.length === 0) {
    return { runId: "", notes: ["The link names a prediction run or output, but this scene has no prediction runs."] };
  }
  const asked = runs.find((item) => item.run_id === wanted.predictions) ?? null;
  // Without the asked run: the selected run when the scene has it, else the viewer's default.
  const shown = asked ?? runs.find((item) => item.run_id === currentRunId) ?? runs.find((item) => item.evaluated) ?? runs[0];
  const choice: RunChoice = { runId: shown.run_id, notes: [] };
  if (wanted.predictions !== undefined && !asked) {
    choice.notes.push(`Run ${wanted.predictions} has no predictions for this scene; showing ${shown.run_id}.`);
  }
  if (wanted.output !== undefined) {
    const has = shown.outputs.some((item) => outputKey(item.agent_id, item.source) === wanted.output);
    choice.outputKey = has ? wanted.output : "";
    if (!has) choice.notes.push(`Run ${shown.run_id} has no output ${wanted.output} for this scene.`);
  } else if (asked) {
    choice.outputKey = ""; // a run chosen by a place starts on its default output, as in the menu
  }
  if (wanted.compare !== undefined) {
    const other = runs.find((item) => item.run_id === wanted.compare) ?? null;
    const comparable =
      other !== null && other !== shown && other.evaluated && shown.evaluated && sameEvalProtocol(shown.config, other.config);
    choice.compareId = comparable ? wanted.compare : "";
    if (!other) {
      choice.notes.push(`Run ${wanted.compare} has no predictions for this scene, so nothing is compared.`);
    } else if (!comparable) {
      choice.notes.push(
        `Run ${wanted.compare} cannot be compared with ${shown.run_id}: they must be two runs evaluated under the same protocol.`,
      );
    }
  }
  return choice;
}

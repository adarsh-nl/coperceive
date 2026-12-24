// SPDX-License-Identifier: Apache-2.0
/**
 * Scene search in the Library: the words and the decisions of the search box, apart from
 * its component (SceneSearch.tsx) so that they are plain functions. The file name differs
 * from the component's by more than letter case: on macOS and Windows the file system
 * ignores case, and "./SceneSearch" would then name both. The answers come from
 * `askSceneSearch` in local.ts; the query language is described in
 * docs/guides/search-scenes.md.
 */
import type { components } from "../api/schema";
import { isSceneId, type ViewLocation } from "../viewer/viewLocation";
import type { LibrarySceneInfo } from "./types";

export type SceneIndexState = components["schemas"]["SceneIndexState"];
export type SceneSearchHit = components["schemas"]["SceneSearchHit"];
export type SceneSearchResult = components["schemas"]["SceneSearchResult"];

/** The user guide of the query language, on the documentation site. */
export const QUERY_GUIDE_URL = "https://adarsh-nl.github.io/coperceive/docs/guides/search-scenes/";
/** The two examples under the box. tests/test_scene_search_app.py holds them to the parser. */
export const QUERY_EXAMPLES = ["agents >= 3", "sample.boxes[pedestrian] >= 2 and sample.range.min < 10m"] as const;
/** Room to type past the parser's 2,000 characters, so that the parser is what says so. */
export const MAX_QUERY_INPUT = 4000;
/** Hits listed at once; the line above the list says when there are more. */
export const MAX_HITS_SHOWN = 200;
/**
 * On a hit that has no row in the Library's list. Updating the index helps only when the
 * scene was removed: the index also holds scene folders the list never shows (see hitTarget).
 */
export const NOT_LISTED =
  "This scene is not in the Library's list, so it cannot be opened from here. If it was removed, update the index.";

const plural = (count: number, one: string, many: string) => `${count} ${count === 1 ? one : many}`;

export interface IndexNotice {
  text: string;
  /** The button beside the text: build or update the index, or ask for its state again. */
  button: { label: string; request: "build" | "state" } | null;
}

/** What to say about the index in words; null when it is current. */
export function indexNotice(index: SceneIndexState): IndexNotice | null {
  switch (index.state) {
    case "current":
      return null;
    case "missing":
      return {
        text:
          "The scene index has not been built yet. Building it reads each scene's tables once; " +
          "point clouds and images are not read.",
        button: { label: "Build index", request: "build" },
      };
    case "unreadable":
      return {
        text:
          "The scene index cannot be read. It may come from another version of the app. " +
          "Build it again to search.",
        button: { label: "Build index", request: "build" },
      };
    case "out_of_date":
      return {
        text:
          `The scene index is out of date (changed: ${index.changed}, new or unreadable: ${index.new}, ` +
          `removed: ${index.removed}). Results come from the index as it is.`,
        button: { label: "Update index", request: "build" },
      };
    case "building":
      return {
        text: "The scene index is being built. Until that has finished, results come from the index as it is.",
        button: { label: "Check again", request: "state" },
      };
    default:
      return {
        text: index.detail ?? "Scene search is not available for this folder. Open a folder of prepared scenes.",
        button: null,
      };
  }
}

/** How far a build is: scenes in the index and up to date, of the scenes in the folder. */
export function buildProgress(index: SceneIndexState, failed: number): { done: number; total: number } {
  const left = Math.max(0, index.changed + index.new - failed);
  return { done: Math.max(0, index.scenes_found - left), total: index.scenes_found };
}

/** The line above the hits. An empty result says so. */
export function summaryLine(result: SceneSearchResult): string {
  const searched = plural(result.scenes_searched, "scene", "scenes");
  if (result.hits.length === 0) {
    return `No scene matches this query. ${searched} searched.`;
  }
  const shown =
    result.hits.length > MAX_HITS_SHOWN ? ` The first ${MAX_HITS_SHOWN} are listed; narrow the query to see the rest.` : "";
  return `${result.hits.length} of ${searched} ${result.hits.length === 1 ? "matches" : "match"}.${shown}`;
}

/** How much of a scene matches: its samples, or the scene as a whole. */
export function matchLabel(hit: SceneSearchHit): string {
  if (hit.samples_matched === null) return "Whole scene";
  return plural(hit.samples_matched, "matching sample", "matching samples");
}

/** Where the hit opens: sample numbers start at 0 and the time is the scene's own, as in the viewer. */
export function firstMatchLabel(hit: SceneSearchHit): string {
  if (hit.time_us === null || hit.sample_index === null) return "No samples";
  if (hit.samples_matched === null) return `Opens at the first sample, ${hit.time_us} µs`;
  return `First match at sample ${hit.sample_index}, ${hit.time_us} µs`;
}

const slashes = (path: string) => path.replace(/\\/g, "/").replace(/\/+/g, "/").replace(/\/$/, "");

/**
 * The library row a hit names and the place to open in it, for `onOpenScene`; null when the
 * list has no such scene. That happens when the index still holds a scene that was removed,
 * when the folder has a manifest but no COMPLETE.json (the index reads it, the Library lists
 * finished scenes only), and on a served page for a scene one folder below the served folder
 * (that page lists the folders directly in it). A hit's path is relative to the library
 * folder. It is only ever compared with the rows the Library lists, never joined into a path
 * that is opened, because the index file is data from disk.
 */
export function hitTarget(
  hit: SceneSearchHit,
  scenes: readonly LibrarySceneInfo[],
  libraryRoot: string,
): { path: string; location: ViewLocation | undefined } | null {
  const timeUs = hit.time_us ?? undefined;
  const wanted = slashes(`${libraryRoot}/${hit.path}`);
  const listed = scenes.find((scene) => slashes(scene.path) === wanted);
  if (listed) {
    // The viewer window opens on this one scene: the place needs no scene id.
    return { path: listed.path, location: timeUs === undefined ? undefined : { timeUs } };
  }
  // A page served by `coperceive serve` lists its scenes by folder name, and its viewer is
  // this window: there the place names the scene too.
  const named = isSceneId(hit.path) ? scenes.find((scene) => scene.path === hit.path) : undefined;
  return named ? { path: named.path, location: { scene: hit.path, timeUs } } : null;
}

// SPDX-License-Identifier: Apache-2.0
/**
 * The viewer's place in the hash: strict parsing that never throws, stable formatting, the
 * id rules held to the server through tests/fixtures/view_location/ids.json
 * (tests/test_view_location_fixture.py holds the same file to the server), landing on a
 * sample, choosing a run, and the two functions that touch the window.
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import type { RunInfo } from "./predictionTypes.ts";
import { nearestSampleIndex } from "./sceneNav.ts";
import {
  COLOR_BY_VALUES,
  VIEWPOINT_IDS,
  VIEWPOINT_LABELS,
  VIEW_LOCATION_EVENT,
  awaitedSceneNote,
  chooseRuns,
  chooseView,
  cleanViewLocation,
  formatViewLocation,
  goToViewLocation,
  isCameraKey,
  isOutputKey,
  isRunId,
  isSceneId,
  landInScene,
  parseViewLocation,
  replaceViewLocationHash,
  splitView,
  type SceneViews,
} from "./viewLocation.ts";

type IdRow = { value: string; link_scene: boolean; link_run: boolean };
const ID_ROWS = (
  JSON.parse(
    readFileSync(new URL("../../../tests/fixtures/view_location/ids.json", import.meta.url), "utf8"),
  ) as { rows: IdRow[] }
).rows;

const FULL = "#/viewer?scene=Town03-000&time_us=200000&predictions=run-a&output=vehicle%7Cfused&compare=run-b";

test("a full hash gives every part of the place", () => {
  assert.deepEqual(parseViewLocation(FULL), {
    scene: "Town03-000",
    timeUs: 200_000,
    predictions: "run-a",
    output: "vehicle|fused",
    compare: "run-b",
  });
});

test("a hash without a query, and keys this module does not know, give nothing", () => {
  assert.deepEqual(parseViewLocation(""), {});
  assert.deepEqual(parseViewLocation("#/viewer"), {});
  assert.deepEqual(parseViewLocation("#/viewer?"), {});
  assert.deepEqual(parseViewLocation("#/viewer?view=chase&t=3.7&Scene=a&time=5&TIME_US=5"), {});
  assert.deepEqual(parseViewLocation("#/viewer?view=chase&scene=a&cam=x"), { scene: "a" });
  // Names every object inherits are keys like any other: unknown, so ignored.
  const inherited = parseViewLocation("#/viewer?__proto__=x&constructor=y&toString=z&hasOwnProperty=1&scene=a");
  assert.deepEqual(inherited, { scene: "a" });
  assert.equal(Object.getPrototypeOf(inherited), Object.prototype);
});

test("the time is digits only: every other form is dropped and the rest is kept", () => {
  const refused = [
    "1.5", "1.0", "1e3", "1E3", "0x10", "0b11", "0o7", "-5", "-0", "+5", " 5", "5 ", "5%20", "007", "00",
    "", "１２", "1_000", "1,000", "Infinity", "NaN", "null", "true", "5us", "9007199254740992",
    "9007199254740993", "99999999999999999999", "1".repeat(400),
  ];
  for (const text of refused) {
    assert.deepEqual(parseViewLocation(`#/viewer?scene=a&time_us=${text}&predictions=r`), {
      scene: "a",
      predictions: "r",
    }, `time_us=${text}`);
  }
  assert.deepEqual(parseViewLocation("#/viewer?time_us=0"), { timeUs: 0 });
  assert.deepEqual(parseViewLocation("#/viewer?time_us=1700000000000000"), { timeUs: 1_700_000_000_000_000 });
  assert.deepEqual(parseViewLocation("#/viewer?time_us=9007199254740991"), { timeUs: Number.MAX_SAFE_INTEGER });
});

test("percent-encoding is decoded before the rules, and a broken escape never throws", () => {
  assert.deepEqual(parseViewLocation("#/viewer?scene=Town%2003"), { scene: "Town 03" });
  assert.deepEqual(parseViewLocation("#/viewer?scene=a+b"), { scene: "a b" });
  assert.deepEqual(parseViewLocation("#/viewer?scene=a%2Bb"), { scene: "a+b" });
  assert.deepEqual(parseViewLocation("#/viewer?scene=a%2Fb&time_us=5"), { timeUs: 5 });
  assert.deepEqual(parseViewLocation("#/viewer?scene=a%5Cb&time_us=5"), { timeUs: 5 });
  assert.deepEqual(parseViewLocation("#/viewer?scene=%2E%2E&time_us=5"), { timeUs: 5 });
  assert.deepEqual(parseViewLocation("#/viewer?scene=a%00b&time_us=5"), { timeUs: 5 });
  assert.deepEqual(parseViewLocation("#/viewer?predictions=r%0Ax&time_us=5"), { timeUs: 5 });
  assert.deepEqual(parseViewLocation("#/viewer?scene=100%zz"), { scene: "100%zz" });
  assert.deepEqual(parseViewLocation("#/viewer?scene=a%"), { scene: "a%" });
  assert.deepEqual(parseViewLocation("#/viewer?scene=%E5%9C%BA%E6%99%AF"), { scene: "场景" });
  // Half of a UTF-8 sequence decodes to the replacement character: an id no library has.
  assert.deepEqual(parseViewLocation("#/viewer?scene=%E5%9C"), { scene: "\uFFFD" });
  assert.deepEqual(parseViewLocation("#/viewer?%73cene=a"), { scene: "a" });
});

test("a repeated key is dropped, an empty value is dropped, the rest is kept", () => {
  assert.deepEqual(parseViewLocation("#/viewer?scene=a&scene=b&time_us=5"), { timeUs: 5 });
  assert.deepEqual(parseViewLocation("#/viewer?scene=a&time_us=5&time_us=5"), { scene: "a" });
  assert.deepEqual(parseViewLocation("#/viewer?scene=a&scene=a"), {});
  assert.deepEqual(parseViewLocation("#/viewer?scene=&time_us=&predictions=&output=&compare="), {});
  assert.deepEqual(parseViewLocation("#/viewer?scene&time_us=7"), { timeUs: 7 });
  assert.deepEqual(parseViewLocation("#/viewer?&&=x&scene=a&"), { scene: "a" });
  assert.deepEqual(parseViewLocation("#/viewer?scene=a?scene=b"), { scene: "a?scene=b" });
});

test("a leading dash and non-ASCII text are ordinary in ids, never in the time", () => {
  assert.deepEqual(parseViewLocation("#/viewer?scene=-rf&predictions=--help&compare=-"), {
    scene: "-rf",
    predictions: "--help",
    compare: "-",
  });
  assert.deepEqual(parseViewLocation("#/viewer?scene=场景一&predictions=évaluation&output=véhicule|fusionné"), {
    scene: "场景一",
    predictions: "évaluation",
    output: "véhicule|fusionné",
  });
  assert.deepEqual(parseViewLocation("#/viewer?scene=a&time_us=-1"), { scene: "a" });
});

test("very long input is handled without throwing: an over-long value is dropped", () => {
  const long = "a".repeat(100_000);
  assert.deepEqual(parseViewLocation(`#/viewer?scene=${long}&time_us=5`), { timeUs: 5 });
  assert.deepEqual(parseViewLocation(`#/viewer?output=${long}|${long}&time_us=5`), { timeUs: 5 });
  const many = Array.from({ length: 5000 }, (_, index) => `k${index}=v`).join("&");
  assert.deepEqual(parseViewLocation(`#/viewer?${many}&scene=a`), { scene: "a" });
  assert.deepEqual(parseViewLocation(`#/viewer?${"scene=a&".repeat(5000)}time_us=5`), { timeUs: 5 });
  assert.equal(isSceneId("a".repeat(255)), true);
  assert.equal(isSceneId("a".repeat(256)), false);
  assert.equal(isRunId("a".repeat(255)), true);
  assert.equal(isRunId("a".repeat(256)), false);
});

test("scene and run ids follow the rows the server is held to", () => {
  assert.ok(ID_ROWS.length >= 20);
  for (const row of ID_ROWS) {
    assert.equal(isSceneId(row.value), row.link_scene, `isSceneId(${JSON.stringify(row.value)})`);
    assert.equal(isRunId(row.value), row.link_run, `isRunId(${JSON.stringify(row.value)})`);
  }
  // Half of a surrogate pair cannot be percent-encoded, so it is not an id here.
  assert.equal(isSceneId("a\uD800"), false);
  assert.equal(isRunId("\uDC00a"), false);
  assert.equal(isSceneId("a😀"), true);
});

test("an output key is agent_id|source, as the viewer builds it", () => {
  assert.equal(isOutputKey("vehicle|fused"), true);
  assert.equal(isOutputKey("|fused"), true);
  assert.equal(isOutputKey("cav/1|single"), true);
  assert.equal(isOutputKey("vehicle"), false);
  assert.equal(isOutputKey(""), false);
  assert.equal(isOutputKey("vehicle|fu\nsed"), false);
  assert.equal(isOutputKey(`${"a".repeat(255)}|${"b".repeat(255)}`), true);
  assert.equal(isOutputKey(`${"a".repeat(256)}|${"b".repeat(255)}`), false);
});

test("formatting writes the valid values in a fixed order, strictly percent-encoded", () => {
  assert.equal(formatViewLocation({}), "");
  assert.equal(
    formatViewLocation({ compare: "run-b", output: "vehicle|fused", predictions: "run-a", timeUs: 200_000, scene: "Town03-000" }),
    "scene=Town03-000&time_us=200000&predictions=run-a&output=vehicle%7Cfused&compare=run-b",
  );
  assert.equal(formatViewLocation({ scene: "a b&c=d#e?f+g" }), "scene=a%20b%26c%3Dd%23e%3Ff%2Bg");
  assert.equal(formatViewLocation({ scene: "it's (a) *!~" }), "scene=it%27s%20%28a%29%20%2A%21~");
  assert.equal(formatViewLocation({ scene: "场景" }), "scene=%E5%9C%BA%E6%99%AF");
  assert.equal(formatViewLocation({ timeUs: Number.MAX_SAFE_INTEGER }), "time_us=9007199254740991");
  // Invalid values are left out, never thrown: the same rules as parsing.
  assert.equal(
    formatViewLocation({ scene: "a/b", timeUs: -1, predictions: ".hidden", output: "none", compare: "x\uD800" }),
    "",
  );
  for (const timeUs of [1.5, Number.NaN, Number.POSITIVE_INFINITY, 2 ** 53, -0.5]) {
    assert.equal(formatViewLocation({ scene: "a", timeUs }), "scene=a", String(timeUs));
  }
  assert.deepEqual(cleanViewLocation({ scene: "a", timeUs: 5, predictions: "..", output: "x|y" }), {
    scene: "a",
    timeUs: 5,
    output: "x|y",
  });
  const untyped = { scene: 7, timeUs: "5", predictions: null, output: {}, compare: ["x"] } as unknown;
  assert.deepEqual(cleanViewLocation(untyped as Parameters<typeof cleanViewLocation>[0]), {});
});

/** The property every caller relies on: format(parse(x)) is a fixed point and names the same place. */
function assertStable(hash: string): void {
  const place = parseViewLocation(hash);
  const text = formatViewLocation(place);
  assert.match(text, /^[A-Za-z0-9._~%&=-]*$/, hash);
  assert.deepEqual(parseViewLocation(`#/viewer?${text}`), place, hash);
  assert.equal(formatViewLocation(parseViewLocation(`#/viewer?${text}`)), text, hash);
}

test("format(parse(x)) is stable for hand-written and for generated input", () => {
  const written = [
    FULL,
    "",
    "#/viewer",
    "#/viewer?scene=a+b&time_us=5",
    "#/viewer?scene=a%20b&output=x%7Cy&compare=c",
    "#/viewer?compare=c&scene=场景一&unknown=1&time_us=0",
    "#/viewer?scene=%E5%9C&time_us=007&predictions=r",
    "#/connect?scene=a",
    "?scene=a&scene=b",
    "#/viewer?scene=it's (a) *!~",
  ];
  for (const hash of written) {
    assertStable(hash);
  }
  // A fixed pseudo-random sequence over the characters that matter to a query.
  const alphabet = ["scene", "time_us", "predictions", "output", "compare", "=", "&", "?", "#", "%", "+", "|", "/",
    "\\", ".", "..", "-", "0", "7", "9", "e", "x", "a", "Z", " ", "\n", "\u0000", "é", "场", "😀", "%2F", "%00", "%E5", "%zz"];
  let seed = 20261222;
  const next = (bound: number): number => {
    seed = (seed * 1103515245 + 12345) % 2147483648;
    return seed % bound;
  };
  for (let round = 0; round < 3000; round += 1) {
    let hash = "#/viewer?";
    const parts = 1 + next(14);
    for (let part = 0; part < parts; part += 1) {
      hash += alphabet[next(alphabet.length)];
    }
    assertStable(hash);
  }
});

test("the nearest sample is the exact one, else the closest, else the first of two", () => {
  const times = [0, 50_000, 100_000, 160_000, 200_000, 300_000, 400_000];
  assert.equal(nearestSampleIndex(times, 160_000), 3);
  assert.equal(nearestSampleIndex(times, 170_000), 3);
  assert.equal(nearestSampleIndex(times, 185_000), 4);
  assert.equal(nearestSampleIndex(times, 180_000), 3, "a tie goes to the sample listed first");
  assert.equal(nearestSampleIndex(times, 25_000), 0);
  assert.equal(nearestSampleIndex(times, 0), 0);
  assert.equal(nearestSampleIndex(times, 9_000_000), 6);
  assert.equal(nearestSampleIndex(times, Number.MAX_SAFE_INTEGER), 6);
  assert.equal(nearestSampleIndex([1_700_000_000_000_000, 1_700_000_000_100_000], 0), 0);
  assert.equal(nearestSampleIndex([7], 3), 0);
  assert.equal(nearestSampleIndex([], 3), 0);
});

test("landing in a scene gives the sample, says when it is not exact, and keeps the run part", () => {
  const times = [0, 50_000, 100_000, 160_000, 200_000];
  assert.deepEqual(landInScene({ scene: "s", timeUs: 160_000, predictions: "r" }, "s", times), {
    index: 3,
    notes: [],
    rest: { scene: "s", predictions: "r" },
  });
  assert.deepEqual(landInScene({ timeUs: 170_000, output: "a|b" }, "s", times), {
    index: 3,
    notes: ["No sample at 170000 µs: showing the nearest one, 160000 µs."],
    rest: { output: "a|b" },
  });
  assert.deepEqual(landInScene({ scene: "s", compare: "c" }, "s", times), {
    index: null,
    notes: [],
    rest: { scene: "s", compare: "c" },
  });
  assert.deepEqual(landInScene({ timeUs: 5 }, "s", []), { index: null, notes: [], rest: {} });
  assert.deepEqual(landInScene({}, "s", times), { index: null, notes: [], rest: {} });
  // Another scene (the user has moved on from the place): nothing of it applies to the scene
  // shown, neither its time nor its run, and nothing is said.
  assert.deepEqual(landInScene({ scene: "t", timeUs: 160_000, predictions: "r" }, "s", times), {
    index: null,
    notes: [],
    rest: {},
  });
});

test("the sentence for a scene that is not listed yet names the scene and what happens next", () => {
  assert.equal(
    awaitedSceneNote("Town09-001"),
    "Scene Town09-001 is not in this library. If it is being prepared, it opens here when it is ready.",
  );
});

function run(runId: string, outputs: [string, string][], evaluated = true, config: RunInfo["config"] = null): RunInfo {
  return {
    run_id: runId,
    run: {} as RunInfo["run"],
    evaluated,
    config,
    outputs: outputs.map(([agent_id, source]) => ({ agent_id, source, totals: {}, ap: {}, cooperative: {} })),
  };
}

test("choosing runs selects what the scene has and says what it lacks", () => {
  const outputs: [string, string][] = [["vehicle", "single"], ["vehicle", "fused"]];
  const runs = [run("run-a", outputs), run("run-b", outputs), run("raw", [], false)];
  assert.equal(chooseRuns({}, runs, "run-a"), null);
  assert.equal(chooseRuns({ scene: "s", timeUs: 5 }, runs, "run-a"), null);
  // The run alone: its default output, like choosing it in the menu.
  assert.deepEqual(chooseRuns({ predictions: "run-b" }, runs, "run-a"), { runId: "run-b", outputKey: "", notes: [] });
  assert.deepEqual(chooseRuns({ predictions: "run-b", output: "vehicle|fused", compare: "run-a" }, runs, ""), {
    runId: "run-b",
    outputKey: "vehicle|fused",
    compareId: "run-a",
    notes: [],
  });
  // An output or a compared run alone applies to the run that stays selected.
  assert.deepEqual(chooseRuns({ output: "vehicle|fused" }, runs, "run-b"), {
    runId: "run-b",
    outputKey: "vehicle|fused",
    notes: [],
  });
  assert.deepEqual(chooseRuns({ compare: "run-b" }, runs, "gone"), { runId: "run-a", compareId: "run-b", notes: [] });
  // What the scene does not have.
  assert.deepEqual(chooseRuns({ predictions: "nope" }, runs, "run-b"), {
    runId: "run-b",
    notes: ["Run nope has no predictions for this scene; showing run-b."],
  });
  assert.deepEqual(chooseRuns({ predictions: "run-b", output: "uav|fused" }, runs, "run-a"), {
    runId: "run-b",
    outputKey: "",
    notes: ["Run run-b has no output uav|fused for this scene."],
  });
  assert.deepEqual(chooseRuns({ predictions: "run-a", compare: "nope" }, runs, "run-a"), {
    runId: "run-a",
    outputKey: "",
    compareId: "",
    notes: ["Run nope has no predictions for this scene, so nothing is compared."],
  });
  const unequal = "they must be two runs evaluated under the same protocol.";
  assert.deepEqual(chooseRuns({ predictions: "run-a", compare: "raw" }, runs, ""), {
    runId: "run-a",
    outputKey: "",
    compareId: "",
    notes: [`Run raw cannot be compared with run-a: ${unequal}`],
  });
  assert.deepEqual(chooseRuns({ compare: "run-a" }, runs, "run-a")?.notes, [
    `Run run-a cannot be compared with run-a: ${unequal}`,
  ]);
  const other = run("union", outputs, true, {
    criterion: "bev_iou",
    thresholds: [0.5],
    display_threshold: 0.5,
    class_thresholds: {},
    ignore_gt_visibility_below: null,
    max_range_m: null,
    score_threshold: 0.3,
    ranking_scope: "per_agent",
    gt_scope: "connected_union",
    comm_range_m: 70,
  });
  assert.deepEqual(chooseRuns({ predictions: "run-a", compare: "union" }, [...runs, other], "")?.compareId, "");
  assert.deepEqual(chooseRuns({ predictions: "r", output: "a|b", compare: "c" }, [], "r"), {
    runId: "",
    notes: ["The link names a prediction run or output, but this scene has no prediction runs."],
  });
  // No evaluated run: the first run is the one kept.
  assert.equal(chooseRuns({ predictions: "nope" }, [run("raw", [], false)], "")?.runId, "raw");
});

type FakeWindow = {
  location: { hash: string };
  history: { state: unknown; replaceState: (state: unknown, unused: string, url: string) => void };
  dispatchEvent: (event: Event) => boolean;
};

function withWindow(hash: string, body: (fake: FakeWindow, log: string[]) => void): void {
  const scope = globalThis as unknown as { window?: unknown };
  const before = scope.window;
  const log: string[] = [];
  const fake: FakeWindow = {
    location: { hash },
    history: {
      state: { kept: true },
      replaceState: (state, _unused, url) => {
        log.push(`replace ${JSON.stringify(state)} ${url}`);
        fake.location.hash = url;
      },
    },
    dispatchEvent: (event) => {
      log.push(`event ${event.type}`);
      return true;
    },
  };
  scope.window = fake;
  try {
    body(fake, log);
  } finally {
    scope.window = before;
  }
}

test("going to a place sets the hash, or asks again when the hash already names it", () => {
  withWindow("#/connect", (fake, log) => {
    goToViewLocation({ scene: "Town03-000", timeUs: 200_000, output: "vehicle|fused" });
    assert.equal(fake.location.hash, "#/viewer?scene=Town03-000&time_us=200000&output=vehicle%7Cfused");
    assert.deepEqual(log, []);
    goToViewLocation({ scene: "Town03-000", timeUs: 200_000, output: "vehicle|fused" });
    assert.deepEqual(log, [`event ${VIEW_LOCATION_EVENT}`]);
  });
  withWindow("#/viewer?scene=a", (fake, log) => {
    goToViewLocation({ scene: "a/b", timeUs: -1 });
    assert.equal(fake.location.hash, "#/viewer", "invalid values are dropped, not sent");
    assert.deepEqual(log, []);
  });
});

test("the hash is replaced only on the viewer route, only when it differs, and never throws", () => {
  withWindow("#/viewer", (fake, log) => {
    const first = replaceViewLocationHash("scene=a&time_us=5", "#/viewer");
    assert.equal(first, "#/viewer?scene=a&time_us=5");
    assert.equal(fake.location.hash, first);
    assert.equal(replaceViewLocationHash("scene=a&time_us=5", first), first);
    assert.equal(replaceViewLocationHash("", first), "#/viewer");
    assert.deepEqual(log, ['replace {"kept":true} #/viewer?scene=a&time_us=5', 'replace {"kept":true} #/viewer']);
  });
  for (const elsewhere of ["", "#/", "#/connect", "#/connect?tab=hpc", "#/viewerx", "#/viewer/more"]) {
    for (const known of [elsewhere, "#/viewer?scene=b"]) {
      withWindow(elsewhere, (fake, log) => {
        assert.equal(replaceViewLocationHash("scene=a", known), known);
        assert.equal(fake.location.hash, elsewhere);
        assert.deepEqual(log, []);
      });
    }
  }
  withWindow("#/viewer?scene=a", (fake) => {
    fake.history.replaceState = () => {
      throw new Error("too many calls to the history API");
    };
    assert.equal(replaceViewLocationHash("scene=b", "#/viewer?scene=a"), "#/viewer?scene=a");
    assert.equal(fake.location.hash, "#/viewer?scene=a");
  });
});

test("a hash someone else has just set is never written over: its hashchange applies it", () => {
  // The viewer last wrote scene=a; a link, the shell or a list then set a place whose
  // hashchange event has not been delivered yet when the keeper's timer fires.
  withWindow("#/viewer?scene=b&time_us=700000", (fake, log) => {
    const known = "#/viewer?scene=a&time_us=5";
    assert.equal(replaceViewLocationHash("scene=a&time_us=5", known), known);
    assert.equal(replaceViewLocationHash("", known), known);
    assert.equal(fake.location.hash, "#/viewer?scene=b&time_us=700000");
    assert.deepEqual(log, []);
    // Once the viewer has read it (the hashchange came), the keeper writes over it again.
    const read = fake.location.hash;
    assert.equal(replaceViewLocationHash("scene=b&time_us=800000", read), "#/viewer?scene=b&time_us=800000");
    assert.deepEqual(log, ['replace {"kept":true} #/viewer?scene=b&time_us=800000']);
  });
  // The hash already names the place shown: known, whoever wrote it, and nothing is written.
  withWindow("#/viewer?scene=a", (_fake, log) => {
    assert.equal(replaceViewLocationHash("scene=a", "#/viewer?scene=zzz"), "#/viewer?scene=a");
    assert.deepEqual(log, []);
  });
  // The bare route names no place, so nothing can be lost: the viewer window's shell resets
  // the hash to it without a hashchange event, and the keeper must still write afterwards.
  withWindow("#/viewer", (fake, log) => {
    assert.equal(replaceViewLocationHash("scene=a", "#/connect"), "#/viewer?scene=a");
    assert.equal(fake.location.hash, "#/viewer?scene=a");
    assert.deepEqual(log, ['replace {"kept":true} #/viewer?scene=a']);
  });
});

test("a place also names its viewpoint, box colouring and the camera of the Camera viewpoint", () => {
  const hash = `${FULL}&viewpoint=camera&color_by=class&camera=vehicle%2Fcam_front`;
  assert.deepEqual(parseViewLocation(hash), {
    scene: "Town03-000",
    timeUs: 200_000,
    predictions: "run-a",
    output: "vehicle|fused",
    compare: "run-b",
    viewpoint: "camera",
    colorBy: "class",
    camera: "vehicle/cam_front",
  });
  assert.equal(formatViewLocation(parseViewLocation(hash)), hash.slice("#/viewer?".length));
  // The address is lenient: values off their lists are dropped and the rest is kept.
  assert.deepEqual(parseViewLocation("#/viewer?scene=a&viewpoint=birdseye&color_by=type"), { scene: "a" });
  assert.deepEqual(parseViewLocation("#/viewer?viewpoint=Orbit&color_by=AGENT&time_us=5"), { timeUs: 5 });
  assert.deepEqual(parseViewLocation("#/viewer?viewpoint=bird&viewpoint=chase&color_by=seen"), { colorBy: "seen" });
  assert.deepEqual(parseViewLocation("#/viewer?viewpoint=%62ird"), { viewpoint: "bird" });
  // A camera is part of a place only with the Camera viewpoint, and only as agent/sensor.
  assert.deepEqual(parseViewLocation("#/viewer?camera=vehicle%2Fcam_front"), {});
  assert.deepEqual(parseViewLocation("#/viewer?viewpoint=orbit&camera=vehicle%2Fcam_front"), { viewpoint: "orbit" });
  assert.deepEqual(parseViewLocation("#/viewer?viewpoint=camera&camera=cam_front"), { viewpoint: "camera" });
  assert.deepEqual(parseViewLocation("#/viewer?viewpoint=camera&camera=-rf/--help"), {
    viewpoint: "camera",
    camera: "-rf/--help",
  });
  assert.equal(formatViewLocation({ viewpoint: "orbit", camera: "vehicle/cam_front" }), "viewpoint=orbit");
  assert.equal(formatViewLocation({ scene: "a", colorBy: "seen", viewpoint: "drone" }), "scene=a&viewpoint=drone&color_by=seen");
  assert.equal(
    formatViewLocation({ viewpoint: "camera", camera: "车/前 1" }),
    "viewpoint=camera&camera=%E8%BD%A6%2F%E5%89%8D%201",
  );
  const untyped = { viewpoint: "sky", colorBy: 3, camera: "a/b" } as unknown;
  assert.deepEqual(cleanViewLocation(untyped as Parameters<typeof cleanViewLocation>[0]), {});
  // The lists are the toolbar's.
  assert.deepEqual([...VIEWPOINT_IDS], ["orbit", "bird", "chase", "drone", "camera"]);
  assert.deepEqual([...COLOR_BY_VALUES], ["agent", "class", "seen"]);
  assert.deepEqual(VIEWPOINT_IDS.map((id) => VIEWPOINT_LABELS[id]), ["Orbit", "Bird's-eye", "Chase", "Drone", "Camera"]);
});

test("a camera key is agent_id/sensor_id, as the viewer builds it", () => {
  for (const key of ["vehicle/cam_front", "a/b", "cav/1/front", "车/前", "-/-", "a|b/c d"]) {
    assert.equal(isCameraKey(key), true, key);
  }
  for (const key of ["", "/", "front", "/front", "vehicle/", "vehicle/fr\nont", "a\u0000/b", `${"a".repeat(256)}/${"b".repeat(255)}`]) {
    assert.equal(isCameraKey(key), false, JSON.stringify(key));
  }
  assert.equal(isCameraKey(`${"a".repeat(255)}/${"b".repeat(255)}`), true);
});

const VIEWS: SceneViews = {
  viewpoints: new Set(["orbit", "bird", "chase", "camera"]),
  cameras: ["vehicle/cam_front", "vehicle/cam_rear"],
  seenBy: false,
};

test("choosing a view takes what the scene has and says what it lacks; the viewer keeps its own for that", () => {
  assert.deepEqual(chooseView({}, VIEWS), { notes: [] });
  assert.deepEqual(chooseView({ viewpoint: "bird", colorBy: "class" }, VIEWS), { viewpoint: "bird", colorBy: "class", notes: [] });
  assert.deepEqual(chooseView({ viewpoint: "camera", camera: "vehicle/cam_rear" }, VIEWS), {
    viewpoint: "camera",
    camera: "vehicle/cam_rear",
    notes: [],
  });
  assert.deepEqual(chooseView({ viewpoint: "drone", colorBy: "seen" }, VIEWS), {
    notes: [
      "This scene has no Drone viewpoint, so the viewer keeps its own.",
      "This scene has no Seen by data, so the boxes keep the viewer's colouring.",
    ],
  });
  assert.deepEqual(chooseView({ viewpoint: "camera", camera: "uav/down" }, VIEWS), {
    viewpoint: "camera",
    notes: ["This scene does not have the camera that was asked for, so the Camera viewpoint shows the camera chosen in the viewer."],
  });
  // Without cameras there is no Camera viewpoint, and then nothing to say about its camera.
  const noCameras: SceneViews = { viewpoints: new Set(["orbit", "bird"]), cameras: [], seenBy: true };
  assert.deepEqual(chooseView({ viewpoint: "camera", camera: "vehicle/cam_front", colorBy: "seen" }, noCameras), {
    colorBy: "seen",
    notes: ["This scene has no Camera viewpoint, so the viewer keeps its own."],
  });
  // A camera without the Camera viewpoint chooses nothing.
  assert.deepEqual(chooseView({ camera: "vehicle/cam_front" }, VIEWS), { notes: [] });
});

test("a place splits into its view and the rest, which the samples and the run list decide", () => {
  const place = parseViewLocation(`${FULL}&viewpoint=camera&color_by=agent&camera=vehicle%2Fcam_front`);
  assert.deepEqual(splitView(place), {
    view: { viewpoint: "camera", colorBy: "agent", camera: "vehicle/cam_front" },
    rest: parseViewLocation(FULL),
  });
  assert.deepEqual(splitView({ scene: "a" }), { view: {}, rest: { scene: "a" } });
  // Landing on a sample leaves the view in the rest, for the caller to split off.
  const landing = landInScene({ scene: "a", timeUs: 5, viewpoint: "bird" }, "a", [0, 5]);
  assert.deepEqual(landing.rest, { scene: "a", viewpoint: "bird" });
});

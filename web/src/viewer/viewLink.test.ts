// SPDX-License-Identifier: Apache-2.0
/**
 * Shared links: the builder and the reader on the vectors of
 * tests/fixtures/view_location/links.json, which the desktop shell
 * (src-tauri/tests/view_links.rs) and a reference reader in Python
 * (tests/test_view_link_fixture.py) are held to as well; the round trip from a place to a
 * link and back; and text that is no link, which is refused and never thrown on.
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { VIEW_LINK_MAX_LENGTH, VIEW_LINK_PREFIX, buildViewLink, parseViewLink } from "./viewLink.ts";
import { COLOR_BY_VALUES, VIEWPOINT_IDS, formatViewLocation, parseViewLocation, type ViewLocation } from "./viewLocation.ts";

type Place = {
  scene: string;
  time_us?: number;
  predictions?: string;
  output?: string;
  compare?: string;
  viewpoint?: ViewLocation["viewpoint"];
  color_by?: ViewLocation["colorBy"];
  camera?: string;
};
type Vectors = {
  counts: { accepted: number; refused: Record<string, number> };
  accepted: { link: string; place: Place }[];
  refused: { link: string; reason: string; why: string }[];
};
const VECTORS = JSON.parse(
  readFileSync(new URL("../../../tests/fixtures/view_location/links.json", import.meta.url), "utf8"),
) as Vectors;

/** The fixture names the keys as the link does; the viewer's place calls two of them `timeUs` and `colorBy`. */
function placeOf(row: Place): ViewLocation {
  const { time_us: timeUs, color_by: colorBy, ...rest } = row;
  const place: ViewLocation = timeUs === undefined ? rest : { ...rest, timeUs };
  return colorBy === undefined ? place : { ...place, colorBy };
}

/** The rows of each list, counted: in all, and the refused ones for each word of the log. */
const ACCEPTED_ROWS = 32;
const REFUSED_ROWS: Record<string, number> = {
  characters: 25,
  key_order: 6,
  no_scene: 3,
  not_a_link: 17,
  repeated_key: 5,
  shape: 6,
  too_long: 3,
  unknown_key: 18,
  value: 72,
};

test("no row of the vectors is missing", () => {
  // A row that is removed from the file fails here, in the desktop shell's test and in the
  // Python test: each holds its own numbers, and all three hold the file's counts table.
  assert.equal(VECTORS.accepted.length, ACCEPTED_ROWS);
  assert.equal(VECTORS.refused.length, 155);
  const found: Record<string, number> = {};
  for (const row of VECTORS.refused) {
    found[row.reason] = (found[row.reason] ?? 0) + 1;
  }
  assert.deepEqual(found, REFUSED_ROWS);
  assert.deepEqual(VECTORS.counts, { accepted: ACCEPTED_ROWS, refused: REFUSED_ROWS });
});

test("every accepted link is read as its place, and the builder writes exactly that link", () => {
  for (const row of VECTORS.accepted) {
    const place = placeOf(row.place);
    assert.deepEqual(parseViewLink(row.link), place, row.link);
    assert.equal(buildViewLink(place), row.link);
  }
});

test("every refused link is refused as a whole", () => {
  for (const row of VECTORS.refused) {
    assert.equal(parseViewLink(row.link), null, `${JSON.stringify(row.link)} (${row.why})`);
  }
  // Every kind of refusal the desktop shell names has rows here.
  const reasons = new Set(VECTORS.refused.map((row) => row.reason));
  assert.deepEqual(
    [...reasons].sort(),
    ["characters", "key_order", "no_scene", "not_a_link", "repeated_key", "shape", "too_long", "unknown_key", "value"],
  );
});

test("the link is the viewer's own place query behind the scheme", () => {
  const place: ViewLocation = {
    compare: "run-b",
    output: "vehicle|fused",
    predictions: "run-a",
    timeUs: 200_000,
    scene: "Town03-000",
  };
  assert.equal(VIEW_LINK_PREFIX, "coperceive://open?");
  assert.equal(buildViewLink(place), `coperceive://open?${formatViewLocation(place)}`);
  // What a link names is what the same query names in the viewer's address.
  const link = buildViewLink(place);
  assert.ok(link);
  assert.deepEqual(parseViewLink(link), parseViewLocation(`#/viewer?${link.slice(VIEW_LINK_PREFIX.length)}`));
});

test("a place without a scene, or with names too long for a link, has no link", () => {
  assert.equal(buildViewLink({}), null);
  assert.equal(buildViewLink({ timeUs: 5, predictions: "run-a" }), null);
  assert.equal(buildViewLink({ scene: "a/b", timeUs: 5 }), null, "an invalid scene is no scene");
  // Invalid parts other than the scene are left out, as in the viewer's address.
  assert.equal(buildViewLink({ scene: "a", timeUs: -1, predictions: ".hidden", output: "none" }), "coperceive://open?scene=a");
  // 18 for the scheme and host, 7 for the scene, 13 + 255 for the run, 9 + 210 for the compared run.
  assert.equal(VIEW_LINK_MAX_LENGTH, 512);
  const run = "b".repeat(255);
  assert.equal(buildViewLink({ scene: "a", predictions: run, compare: "c".repeat(210) })?.length, 512);
  assert.equal(buildViewLink({ scene: "a", predictions: run, compare: "c".repeat(211) }), null);
  // 60 characters of three bytes each are 540 characters once percent-encoded.
  assert.equal(buildViewLink({ scene: "场".repeat(60) }), null);
  assert.equal(parseViewLink(`coperceive://open?scene=${"%E5%9C%BA".repeat(60)}`), null);
});

test("anything but a string is refused, never thrown on", () => {
  for (const value of [undefined, null, 7, {}, [], ["coperceive://open?scene=a"], Symbol("link"), () => "x"]) {
    assert.equal(parseViewLink(value), null);
  }
  assert.equal(parseViewLink(new String("coperceive://open?scene=a")), null);
});

test("a round trip gives the same place for hand-written and for generated places", () => {
  const written: ViewLocation[] = [
    { scene: "Town03-000" },
    { scene: "Town03-000", timeUs: 0 },
    { scene: "2021_08_18_19_48_05", timeUs: 1_700_000_000_000_000, predictions: "run-a" },
    { scene: "a b&c=d#e?f+g", output: "cav/1|single", compare: "it's (a) *!~" },
    { scene: "场景一", predictions: "évaluation", output: "véhicule|fusionné" },
    { scene: "-rf", predictions: "--help", compare: "-" },
  ];
  for (const place of written) {
    const link = buildViewLink(place);
    assert.ok(link, JSON.stringify(place));
    assert.match(link, /^coperceive:\/\/open\?[A-Za-z0-9._~%&=-]+$/);
    assert.deepEqual(parseViewLink(link), place);
  }
  // A fixed pseudo-random sequence over the characters that matter to a query. What the
  // reader takes, the builder writes back as the same text; what it refuses stays refused
  // with a prefix in front, with a suffix behind and in another case.
  const alphabet = ["scene", "time_us", "predictions", "output", "compare", "view", "=", "&", "?", "#", "%", "+",
    "|", "/", "\\", ".", "..", "-", "_", "~", "0", "7", "9", "e", "x", "a", "Z", " ", "\n", "\u0000", "é", "场",
    "😀", "%2F", "%00", "%E5", "%9C", "%BA", "%7C", "%7c", "%zz", "%4", "9007199254740991", "9007199254740992"];
  let seed = 20261222;
  const next = (bound: number): number => {
    seed = (seed * 1103515245 + 12345) % 2147483648;
    return seed % bound;
  };
  let read = 0;
  for (let round = 0; round < 20_000; round += 1) {
    // Three rounds in four start as a link does, and a third of those with a scene, so that
    // the reader gets past its first checks and some of the text is a link that is read.
    let link = round % 4 === 0 ? "" : VIEW_LINK_PREFIX + (round % 3 === 0 ? "scene=a" : "");
    const parts = 1 + next(12);
    for (let part = 0; part < parts; part += 1) {
      link += alphabet[next(alphabet.length)];
    }
    const place = parseViewLink(link);
    if (place === null) {
      continue;
    }
    read += 1;
    assert.equal(buildViewLink(place), link);
    assert.equal(parseViewLink(` ${link}`), null);
    assert.equal(parseViewLink(`${link}#x`), null);
    assert.equal(parseViewLink(link.toUpperCase()), null);
  }
  assert.ok(read >= 20, `the sequence built only ${read} links that are read`);
});

test("every viewpoint and colouring, with and without a camera, goes into a link and back", () => {
  let links = 0;
  for (const viewpoint of VIEWPOINT_IDS) {
    for (const colorBy of [undefined, ...COLOR_BY_VALUES]) {
      for (const camera of [undefined, "vehicle/cam_front", "车/前 1", "-rf/--help"]) {
        const place: ViewLocation = { scene: "Town03-000", timeUs: 200_000, viewpoint, colorBy, camera };
        const link = buildViewLink(place);
        assert.ok(link, JSON.stringify(place));
        links += 1;
        // The camera belongs to the Camera viewpoint: with any other it is left out.
        const named: ViewLocation = { scene: "Town03-000", timeUs: 200_000, viewpoint };
        if (colorBy !== undefined) named.colorBy = colorBy;
        if (camera !== undefined && viewpoint === "camera") named.camera = camera;
        assert.deepEqual(parseViewLink(link), named, link);
        assert.ok(link.endsWith(formatViewLocation(named).slice(`scene=Town03-000&time_us=200000`.length)), link);
      }
    }
  }
  assert.equal(links, 5 * 4 * 4);
  // A link of part one, without these keys, still names its place and leaves them alone.
  assert.deepEqual(parseViewLink("coperceive://open?scene=a&time_us=5"), { scene: "a", timeUs: 5 });
  // The specification's first spellings are no keys of a link.
  for (const other of ["view=chase", "color=agent", "cam=vehicle%3Afront", "viewpoint=birdseye", "color_by=type"]) {
    assert.equal(parseViewLink(`coperceive://open?scene=a&${other}`), null, other);
  }
});

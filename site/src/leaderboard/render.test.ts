// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import { test } from "node:test";
import {
  atThreshold,
  capsuleFileProblems,
  escapeHtml,
  parseBoard,
  renderBoard,
  type Board,
  type BoardTable,
} from "./render.ts";

/** Synthetic tables: no name, hash or score in them comes from a real run. */
function table(
  presetId: string,
  thresholds: number[],
  rows: BoardTable["rows"],
  criterion = "iou_bev",
): BoardTable {
  return {
    dataset: { id: "synthetic-town", version: "1" },
    split: { name: null, scene_count: 2, scene_ids_sha256: "ab".repeat(32) },
    preset: {
      id: presetId,
      sha256: "cd".repeat(32),
      title: `Title of ${presetId}`,
      criterion,
      thresholds,
      display_threshold: thresholds[0],
    },
    rows,
  };
}

function row(rank: number, model: string, map: (number | null)[]): BoardTable["rows"][number] {
  return {
    rank,
    file: `card-${String(rank).repeat(12)}.json`,
    file_sha256: "ef".repeat(32),
    card_id: `card-${String(rank).repeat(12)}`,
    maintainers_run: false,
    plugin: "synthetic-plugin",
    model,
    map,
    scenes_evaluated: 2,
    gpu: rank === 1 ? "Example GPU" : null,
  };
}

const BOARD: Board = {
  format: "coperceive-leaderboard",
  format_version: 1,
  tables: [
    table("preset-a-v1", [0.5, 0.7], [row(1, "fusion-a", [0.71, 0.52]), row(2, "fusion-b", [0.6, null])]),
    table("preset-b-v1", [0.3, 0.5, 0.7], [row(1, "fusion-a", [0.8, 0.7, 0.5])]),
  ],
};

test("one table per board table, each naming its preset, every value labelled measured", () => {
  const html = renderBoard(BOARD);
  assert.equal(html.match(/<table>/g)?.length, 2);
  assert.match(html, /<caption>Results scored under the evaluation preset preset-a-v1 only<\/caption>/);
  assert.match(html, /<caption>Results scored under the evaluation preset preset-b-v1 only<\/caption>/);
  assert.equal(html.match(/<td>Measured<\/td>/g)?.length, 3);
  assert.match(html, /<th scope="col">mAP at IoU 0.3<\/th>/);
  assert.match(html, /Ranked by the pooled mean AP over all classes at IoU 0.5\./);
  assert.match(html, /<td>0\.7100<\/td><td>0\.5200<\/td>/);
  assert.match(html, /<td>0\.6000<\/td><td>none<\/td>/);
  assert.match(html, /<a href="capsules\/card-111111111111\.json">card-111111111111<\/a>/);
  assert.match(html, /<td>not recorded<\/td>/);
  assert.match(html, /split not recorded, 2 scenes, scene list sha256\s*<code>abababababab<\/code>/);
});

test("the page has no script, loads nothing and fetches nothing", () => {
  const html = renderBoard(BOARD);
  assert.doesNotMatch(html, /<script/i);
  assert.doesNotMatch(html, /https?:\/\//);
  assert.match(html, /content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"/);
});

test("text from a capsule is escaped", () => {
  const html = renderBoard({ ...BOARD, tables: [table("p-v1", [0.5], [row(1, "<img src=x>&\"'", [0.5])])] });
  assert.match(html, /<code>&lt;img src=x&gt;&amp;&quot;&#39;<\/code>/);
  assert.doesNotMatch(html, /<img/);
  assert.equal(escapeHtml("a<b"), "a&lt;b");
  const quoted = { ...row(1, "fusion-a", [0.5]), file: "card-'a'.json" };
  const linked = renderBoard({ ...BOARD, tables: [table("p-v1", [0.5], [quoted])] });
  assert.match(linked, /<a href="capsules\/card-&#39;a&#39;\.json">/);
});

test("an empty board says so and why", () => {
  const html = renderBoard({ ...BOARD, tables: [] });
  assert.match(html, /<h2 id="empty">No results yet<\/h2>/);
  assert.doesNotMatch(html, /<table>/);
});

test("a maintainers' run is labelled in words, and no other row is", () => {
  const label = /<span class="ours">Maintainers' run<\/span>/g;
  assert.equal(renderBoard(BOARD).match(label), null);
  const ours = { ...row(1, "fusion-a", [0.71]), maintainers_run: true };
  const html = renderBoard({ ...BOARD, tables: [table("p-v1", [0.5], [ours, row(2, "fusion-b", [0.6])])] });
  assert.equal(html.match(label)?.length, 1);
  assert.match(html, /<code>fusion-a<\/code><span class="ours">Maintainers' run<\/span><\/td>/);
  assert.match(html, /<code>fusion-b<\/code><\/td>/);
  assert.match(html, /A row marked <strong>Maintainers' run<\/strong>/);
});

test("the page says which runs are not listed with and without results; the empty text goes by itself", () => {
  const empty = renderBoard({ ...BOARD, tables: [] });
  const filled = renderBoard(BOARD);
  for (const html of [empty, filled]) {
    assert.match(html, /<h2 id="not-listed">Which runs are not listed<\/h2>/);
    assert.match(html, /V2XSet are not listed: the project's dataset catalog records the\s+licence of that dataset's data as unknown/);
    assert.match(html, /<code>drone-side<\/code> model is not ranked: its boxes\s+come from the drone's cameras/);
  }
  assert.doesNotMatch(filled, /No results yet|No result has been submitted/);
  assert.doesNotMatch(empty, /A row marked/);
});

test("the page claims of a capsule only what every capsule on the board holds", () => {
  for (const html of [renderBoard({ ...BOARD, tables: [] }), renderBoard(BOARD)]) {
    assert.match(html, /Each capsule names the model and records the checkpoint and the list of scenes by\s+hash\./);
    assert.match(html, /Versions, the commit of the model's code and the hash of the plugin manifest are there only\s+when the run recorded them\./);
    assert.doesNotMatch(html, /code\s+and environment of its run/);
  }
});

test("a table of one scene says so in the singular", () => {
  const one = table("p-v1", [0.5], [row(1, "fusion-a", [0.5])]);
  one.split.scene_count = 1;
  const html = renderBoard({ ...BOARD, tables: [one] });
  assert.match(html, /<h2 id="table-1">synthetic-town 1, 1 scene, Title of p-v1<\/h2>/);
  assert.match(html, /split not recorded, 1 scene, scene list sha256/);
  assert.doesNotMatch(html, /1 scenes/);
});

test("the same board gives the same page", () => {
  assert.equal(renderBoard(BOARD), renderBoard(JSON.parse(JSON.stringify(BOARD)) as Board));
});

test("a document of another kind or version is refused with what to run", () => {
  assert.throws(() => parseBoard(null), /not a coperceive-leaderboard document/);
  assert.throws(() => parseBoard({ format: "x", tables: [] }), /coperceive repro leaderboard build/);
  assert.throws(() => parseBoard({ ...BOARD, format_version: 2 }), /format_version 2; this site build reads version 1/);
  assert.equal(parseBoard(BOARD), BOARD);
});

test("a centre-distance preset names its thresholds in metres", () => {
  const centre = table("centre-v1", [4, 2, 1, 0.5], [row(1, "fusion-a", [0.9, 0.8, 0.6, 0.4])], "centre");
  centre.preset.display_threshold = 2;
  const html = renderBoard({ ...BOARD, tables: [centre] });
  assert.match(html, /<th scope="col">mAP within 2 m \(centre\)<\/th>/);
  assert.match(html, /<th scope="col">mAP within 0.5 m \(centre\)<\/th>/);
  assert.match(html, /Ranked by the pooled mean AP over all classes within 2 m \(centre\)\./);
  assert.doesNotMatch(html, /mAP at /);
  assert.equal(atThreshold("iou_bev", 0.7), "at IoU 0.7");
  assert.equal(atThreshold("other", 1), "at 1 (other)");
});

/** The entries of a capsules folder exactly as BOARD lists them. */
function listedEntries(): Map<string, string | null> {
  const entries = new Map<string, string | null>();
  for (const t of BOARD.tables) {
    for (const r of t.rows) {
      entries.set(r.file, r.file_sha256);
    }
  }
  return entries;
}

test("the capsules folder as the board lists it may be built; README.md and hidden files are skipped", () => {
  const entries = listedEntries();
  entries.set("README.md", "00".repeat(32));
  entries.set(".DS_Store", null);
  entries.set(".json", "11".repeat(32));
  assert.deepEqual(capsuleFileProblems(BOARD, entries), []);
  assert.deepEqual(capsuleFileProblems({ ...BOARD, tables: [] }, new Map()), []);
});

test("a capsule changed after the board was built is refused", () => {
  const entries = listedEntries();
  entries.set("card-111111111111.json", "99".repeat(32));
  assert.deepEqual(capsuleFileProblems(BOARD, entries), [
    "site/leaderboard/capsules/card-111111111111.json is not on the board as it is. " +
      "Run `coperceive repro leaderboard build site/leaderboard` and commit board.json with the capsules.",
  ]);
});

test("a file the board does not list, and an entry that is not a file, are refused", () => {
  const entries = listedEntries();
  entries.set("card-333333333333.json", "ef".repeat(32));
  entries.set("notes.txt", "ab".repeat(32));
  entries.set("extra", null);
  const problems = capsuleFileProblems(BOARD, entries);
  assert.equal(problems.length, 3);
  assert.match(problems[0], /^site\/leaderboard\/capsules\/card-333333333333\.json is not on the board as it is\./);
  assert.match(problems[1], /^site\/leaderboard\/capsules\/extra is not a file\. Move it out of the capsules folder\.$/);
  assert.match(problems[2], /^site\/leaderboard\/capsules\/notes\.txt is not on the board as it is\./);
});

test("a file the board lists that is missing is refused", () => {
  const entries = listedEntries();
  entries.delete("card-222222222222.json");
  assert.deepEqual(capsuleFileProblems(BOARD, entries), [
    "site/leaderboard/board.json lists card-222222222222.json, which is not in capsules/. " +
      "Run `coperceive repro leaderboard build site/leaderboard` and commit board.json with the capsules.",
  ]);
});

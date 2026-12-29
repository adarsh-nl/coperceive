// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import test from "node:test";
import type { Answer } from "./annotationApi.ts";
import {
  byName,
  changedBasis,
  rankedRows,
  rankingText,
  SceneRanking,
  sceneLine,
  sceneText,
  startLabel,
  wantedFrom,
  type LibraryBasis,
  type LibraryScene,
  type RankedScene,
} from "./libraryRanking.ts";

// Every number here is made up for the test.
const BASIS: LibraryBasis = { scene: "s1", patch: "p1", thresholds: "t1" };
const row = (directory: string, score: number, more: Partial<LibraryScene> = {}): LibraryScene => ({
  directory,
  asked_patch_id: "review-1",
  error: null,
  patch_id: "review-1",
  log_entries: 2,
  agents_with_boxes: 2,
  score,
  stored_score: score,
  progress: { entries: 5, reviewed: 1, stale: 0, resolved: 0, replaced: 0, unused_marks: 0 },
  thresholds: {},
  basis: BASIS,
  ...more,
});
const refused = (status: number, message: string) => ({ ok: false as const, status, message });
const ranked = (scene: LibraryScene, more: Partial<RankedScene> = {}): RankedScene => ({
  sceneId: scene.directory,
  row: scene,
  problem: scene.error,
  outOfDate: null,
  ...more,
});

type Script = Record<string, () => Answer<LibraryScene> | Promise<Answer<LibraryScene>>>;
type Basis = Answer<LibraryBasis> | (() => Answer<LibraryBasis> | Promise<Answer<LibraryBasis>>);
function library(script: Script, bases: Record<string, Basis> = {}) {
  const asked: string[] = [];
  const checked: string[] = [];
  const ranking = new SceneRanking({
    scene: async (sceneId, patchId) => {
      asked.push(`${sceneId}/${patchId}`);
      const answer = script[sceneId];
      assert.ok(answer, `no answer for ${sceneId}`);
      return answer();
    },
    basis: async (sceneId) => {
      checked.push(sceneId);
      const basis = bases[sceneId] ?? { ok: true, body: BASIS };
      return typeof basis === "function" ? basis() : basis;
    },
  });
  const names = () => rankedRows(Object.keys(script), ranking.snapshot().rows).map((item) => item.sceneId);
  return { ranking, asked, checked, names };
}
const answers = (scene: LibraryScene) => () => ({ ok: true as const, body: scene });
/** Every step that does not wait for a held answer is done. */
const settled = () => new Promise((resolve) => setImmediate(resolve));
/** An answer that comes when the test says so. */
function held<T>(body: T) {
  let release: () => void = () => undefined;
  const answer = new Promise<Answer<T>>((resolve) => (release = () => resolve({ ok: true, body })));
  return { answer: () => answer, release: () => release() };
}

test("scenes come by score, then by name as Python sorts, and those without numbers last", async () => {
  // U+FF5E sorts before U+1F600 by code point, but after it by UTF-16 unit.
  assert.ok(byName("\uff5e", "\u{1f600}") < 0 && byName("B", "a") < 0 && byName("a", "a-1") < 0);
  const { ranking, names, asked } = library({
    b: answers(row("b", 2)),
    a: answers(row("a", 2)),
    broken: answers(row("broken", 0, { error: "not a scene", score: null, progress: null, patch_id: null })),
    top: answers(row("top", 4)),
  });
  await ranking.start(["b", "a", "broken", "top"], "review-1", "");
  assert.deepEqual(names(), ["top", "a", "b", "broken"]);
  assert.deepEqual(asked, ["b/review-1", "a/review-1", "broken/review-1", "top/review-1"]);
  assert.equal(ranking.snapshot().ended, "Finished: 4 scenes read, 1 of them could not be compared.");
  assert.match(rankingText(["b", "a", "broken", "top"], ranking.snapshot()), /^3 of 4 scenes ranked, 1 could not be compared\. 3 scenes are counted/);
});

test("Stop keeps what is ranked, drops the scene on its way, and the next start goes on", async () => {
  let release: (answer: Answer<LibraryScene>) => void = () => undefined;
  let hold = true;
  const script: Script = {
    a: answers(row("a", 1)),
    b: () => (hold ? new Promise((resolve) => (release = resolve)) : { ok: true, body: row("b", 3) }),
    c: answers(row("c", 2)),
  };
  const { ranking, asked, names } = library(script);
  const scenes = Object.keys(script);
  const run = ranking.start(scenes, "review-1", "");
  // Before the first answer nothing is known about the patch, so nothing is said about it.
  assert.equal(rankingText(scenes, ranking.snapshot()), "0 of 3 scenes ranked.");
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(ranking.snapshot().running, { sceneId: "b", done: 1, total: 3 });
  await ranking.start(scenes, "review-1", ""); // one run at a time
  ranking.stop();
  assert.equal(ranking.snapshot().ended, "Stopped: 1 of 3 scenes read. What was ranked is kept.");
  release({ ok: true, body: row("b", 9) });
  await run;
  assert.deepEqual([names(), asked.length], [["a"], 2]);
  assert.equal(startLabel(scenes, ranking.snapshot(), "review-1"), "Rank 2 of 3 scenes");
  hold = false;
  await ranking.start(scenes, "review-1", "");
  assert.deepEqual(names(), ["b", "c", "a"]);
  assert.deepEqual(asked.slice(2), ["b/review-1", "c/review-1"]);
  assert.equal(startLabel(scenes, ranking.snapshot(), "review-1"), "Rank 3 scenes again");
  // Numbers for another patch are other numbers: none is kept.
  assert.equal(startLabel(scenes, ranking.snapshot(), ""), "Rank 3 scenes");
  await ranking.start(scenes, "", "");
  assert.deepEqual(asked.slice(4), ["a/", "b/", "c/"]);
});

test("a refused scene does not stop the others, but a lost server ends the run", async () => {
  const { ranking, names } = library({
    a: () => refused(404, "Scene a is gone."),
    b: answers(row("b", 1)),
    c: () => refused(0, "The app's server did not answer."),
    d: answers(row("d", 1)),
  });
  await ranking.start(["a", "b", "c", "d"], "review-1", "");
  assert.deepEqual(names(), ["b", "a"]);
  assert.equal(ranking.snapshot().rows.get("a")?.problem, "Scene a is gone.");
  assert.equal(ranking.snapshot().ended, "Stopped at scene 3 of 4: The app's server did not answer. What was ranked is kept.");
  assert.equal(ranking.snapshot().running, null);
});

test("numbers made for another state of the patch are out of date", async () => {
  const late = held(row("late", 1));
  const started = held(row("started", 1, { patch_id: null, log_entries: 0 }));
  const { ranking } = library({
    a: answers(row("a", 1)),
    b: answers(row("b", 1)),
    late: late.answer,
    started: started.answer,
  });
  const old = (sceneId: string) => ranking.snapshot().rows.get(sceneId)?.outOfDate;
  const run = ranking.start(["a", "b", "late", "started"], "review-1", "");
  await settled();
  ranking.noteHistory("late", "review-1", 3); // changed while the server was counting 2 entries
  late.release();
  await settled();
  ranking.noteHistory("started", "review-1", 0);
  started.release();
  await run;
  assert.deepEqual([old("a"), old("b"), old("late"), old("started")], [null, null, "patch", "patch"]);
  ranking.noteHistory("a", "review-1", 2);
  ranking.noteHistory("a", "other", 7);
  assert.equal(old("a"), null);
  ranking.noteHistory("a", "review-1", 3);
  assert.equal(old("a"), "patch");
});

test("a patch that was deleted or cut short outside the app is counted as it is now", async () => {
  const patch = { patch_id: "review-1" as string | null, log_entries: 2 };
  const { ranking } = library({ a: () => ({ ok: true, body: row("a", 1, patch) }) });
  const old = () => ranking.snapshot().rows.get("a")?.outOfDate;
  await ranking.start(["a"], "review-1", "");
  ranking.noteHistory("a", "review-1", 5);
  assert.equal(old(), "patch");
  patch.log_entries = 1;
  await ranking.start(["a"], "review-1", "");
  assert.equal(old(), null);
  ranking.noteHistory("a", "review-1", 5);
  Object.assign(patch, { patch_id: null, log_entries: 0 });
  await ranking.start(["a"], "review-1", "");
  assert.equal(old(), null);
});

test("a check asked for during a run follows it, whether it finishes or is stopped", async () => {
  for (const stopped of [false, true]) {
    const b = held(row("b", 1));
    const changed: Basis = { ok: true, body: { ...BASIS, patch: "p2" } };
    const { ranking, checked } = library({ a: answers(row("a", 1)), b: b.answer }, { a: changed });
    const run = ranking.start(["a", "b"], "review-1", "");
    await settled();
    await ranking.check("");
    assert.deepEqual(checked, []); // one request at a time
    if (stopped) ranking.stop();
    b.release();
    await run;
    await settled();
    assert.deepEqual(checked, stopped ? ["a"] : ["a", "b"]);
    assert.equal(ranking.snapshot().rows.get("a")?.outOfDate, "patch");
  }
});

test("a run that cuts a check off lets it start again afterwards", async () => {
  const first = held(BASIS);
  let calls = 0;
  const { ranking, checked } = library(
    { a: answers(row("a", 1)), b: answers(row("b", 1)), c: answers(row("c", 1)) },
    { a: () => ((calls += 1) === 1 ? first.answer() : { ok: true, body: BASIS }), b: { ok: true, body: { ...BASIS, patch: "p2" } } },
  );
  await ranking.start(["a", "b"], "review-1", "");
  const check = ranking.check("");
  await ranking.start(["a", "b", "c"], "review-1", "");
  first.release();
  await check;
  assert.deepEqual(checked, ["a", "a", "b", "c"]);
  assert.deepEqual([...ranking.snapshot().rows.values()].map((item) => item.outOfDate), [null, "patch", null]);
});

test("a check asked for during another looks again at the rows that one has passed", async () => {
  const b = held(BASIS);
  let basis = BASIS;
  const { ranking, checked } = library(
    { a: answers(row("a", 1)), b: answers(row("b", 1)) },
    { a: () => ({ ok: true, body: basis }), b: b.answer },
  );
  await ranking.start(["a", "b"], "review-1", "");
  const check = ranking.check("");
  await settled();
  basis = { ...BASIS, patch: "p2" };
  await ranking.check("");
  b.release();
  await check;
  assert.deepEqual(checked, ["a", "b", "a", "b"]);
  assert.equal(ranking.snapshot().rows.get("a")?.outOfDate, "patch");
});

test("the check compares what the numbers were made from, and asks once per scene", async () => {
  const { ranking, checked } = library(
    { a: answers(row("a", 1)), b: answers(row("b", 1)), c: answers(row("c", 1)), d: answers(row("d", 1)) },
    {
      b: { ok: true, body: { ...BASIS, scene: "s2" } },
      c: { ok: true, body: { ...BASIS, thresholds: "t2" } },
      d: refused(404, "gone"),
    },
  );
  await ranking.check(""); // nothing is ranked, so nothing is asked
  assert.deepEqual(checked, []);
  await ranking.start(["a", "b", "c", "d"], "review-1", "");
  await ranking.check("");
  const found = [...ranking.snapshot().rows.values()].map((item) => item.outOfDate);
  assert.deepEqual(found, [null, "scene", "thresholds", "scene"]);
  await ranking.check("");
  assert.deepEqual(checked, ["a", "b", "c", "d", "a"]);
  assert.equal(changedBasis(BASIS, { ...BASIS, patch: null }), "patch");
});

test("when the card goes away the run ends, its rows stay, and nothing more is asked", async () => {
  const b = held(row("b", 1));
  const { ranking, names, checked } = library({ a: answers(row("a", 1)), b: b.answer });
  ranking.show(true);
  const run = ranking.start(["a", "b"], "review-1", "");
  await settled();
  await ranking.check("");
  ranking.pause();
  b.release();
  await run;
  await settled();
  assert.deepEqual([names(), checked, ranking.snapshot().running, ranking.snapshot().shown], [["a"], [], null, true]);
  assert.equal(ranking.snapshot().ended, "Stopped: 1 of 2 scenes read. What was ranked is kept.");
});

test("a line and its text say the patch, what is out of date, and when there is nothing to compare", () => {
  assert.equal(sceneLine(ranked(row("a", 2.5)), 0), "1. a · score 2.5 · 1 of 5 reviewed · patch review-1");
  const old = ranked(row("a", 2), { outOfDate: "scene" });
  assert.equal(sceneLine(old, 2), "3. Out of date: a · score 2 · 1 of 5 reviewed · patch review-1");
  assert.match(sceneText(old), /out of date: the scene was prepared again.*Rank the scene again/);
  const stored = ranked(row("a", 2, { patch_id: null }));
  assert.match(sceneLine(stored, 0), /· as stored$/);
  assert.match(sceneText(stored), /Counted for the boxes as stored, because it has no patch review-1\./);
  const started = ranked(row("a", 2, { patch_id: null }), { outOfDate: "patch" });
  assert.match(sceneText(started), /as stored, because it had no patch review-1 then\. These numbers are out of date: its patch changed/);
  const alone = ranked(row("a", 0, { agents_with_boxes: 1 }));
  assert.match(sceneLine(alone, 0), /nothing to compare/);
  assert.match(sceneText(alone), /^Nothing to compare: fewer than two agents have boxes/);
  const failed = ranked(row("a", 0, { error: "no poses", progress: null, score: null }));
  assert.equal(sceneLine(failed, 0), "a · could not be compared");
  assert.equal(sceneLine({ ...failed, outOfDate: "scene" }, 0), "Out of date: a · could not be compared");
  assert.equal(sceneText(failed), "This scene could not be compared: no poses");
  assert.match(sceneText({ ...failed, outOfDate: "scene" }), /: no poses \(Out of date: it changed after that\. Rank the scene again\.\)$/);
  const without = { shown: true, typedId: null, patchId: "review-1", rows: new Map([["a", stored]]), running: null, ended: null };
  assert.match(rankingText(["a", "b"], without), /^1 of 2 scenes ranked\. None of them had a patch review-1 when it was counted/);
});

test("opening a scene opens the patch its numbers are for, and never starts one", () => {
  assert.equal(wantedFrom(ranked(row("a", 1))).patchId, "review-1");
  const without = wantedFrom(ranked(row("a", 1, { patch_id: null })));
  assert.deepEqual([without.patchId, without.suggestedId], [null, "review-1"]);
  assert.match(without.said, /It has no patch review-1, so none was opened/);
  // The patch can have been started after the scene was counted: it is asked for by its id.
  const since = wantedFrom(ranked(row("a", 1, { patch_id: null }), { outOfDate: "patch" }));
  assert.deepEqual([since.patchId, since.suggestedId], ["review-1", "review-1"]);
  assert.match(since.said, /^Opened scene a with patch review-1\./);
  const stored = wantedFrom(ranked(row("a", 1, { patch_id: null, asked_patch_id: null })));
  assert.deepEqual([stored.patchId, stored.suggestedId], [null, ""]);
  assert.match(wantedFrom(ranked(row("a", 0, { error: "no poses" }))).said, /could not compare it: no poses/);
});

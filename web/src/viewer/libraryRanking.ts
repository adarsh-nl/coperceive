// SPDX-License-Identifier: Apache-2.0
/**
 * "Scenes to review" in Edit boxes: the scenes of the library in the order of
 * `coperceive patches queue`, analysed one request at a time after the person asks. No React
 * and no DOM. The numbers are the server's (coperceive/patches/library.py); this module only
 * orders them, keeps them while the page is open, and says which are out of date.
 */
import type { components } from "../api/schema";
import type { Answer } from "./annotationApi";
import { plural } from "./annotationEdit";
import { progressText } from "./annotationQueue";
import type { Wanted } from "./cardHandover";

export type LibraryScene = components["schemas"]["LibraryScene"];
export type LibraryBasis = components["schemas"]["LibraryBasis"];
/** What changed since a scene's numbers were made. */
export type OutOfDate = "patch" | "scene" | "thresholds";
/** A scene that was asked for: its numbers, or the `problem` that it has none. */
export type RankedScene = { sceneId: string; row: LibraryScene | null; problem: string | null; outOfDate: OutOfDate | null };

export type RankingState = {
  /** Whether the list is unfolded in the card. */
  shown: boolean;
  /** The patch id typed for the next start (null: nothing typed). */
  typedId: string | null;
  /** The patch id the rows were asked with ("": none), or null before the first start. */
  patchId: string | null;
  rows: ReadonlyMap<string, RankedScene>;
  running: { sceneId: string; done: number; total: number } | null;
  /** How the last run ended. */
  ended: string | null;
};

type Read<T> = (sceneId: string, patchId: string, token: string, signal: AbortSignal) => Promise<Answer<T>>;
export type RankingRequests = { scene: Read<LibraryScene>; basis: Read<LibraryBasis> };

const OUT_OF_DATE_WORDS: Record<OutOfDate, string> = {
  patch: "its patch changed after they were counted",
  scene: "the scene was prepared again, or its files changed, after they were counted",
  thresholds: "the app now compares with other limits",
};

/** Answers after which no other scene would be answered either: no server, or no access. */
const stopsTheRun = (status: number) => status === 0 || status === 401 || status === 403;

/** Names in the order of their characters' code points, as Python sorts them. */
export function byName(a: string, b: string): number {
  const [left, right] = [[...a], [...b]];
  for (let at = 0; at < Math.min(left.length, right.length); at += 1) {
    const step = (left[at]?.codePointAt(0) ?? 0) - (right[at]?.codePointAt(0) ?? 0);
    if (step !== 0) return step;
  }
  return left.length - right.length;
}

/** The scenes of `scenes` that were asked for: the highest score first, equal scores by name,
 *  and after them, by name, those that could not be compared. */
export function rankedRows(scenes: readonly string[], rows: RankingState["rows"]): RankedScene[] {
  const known = scenes.flatMap((sceneId) => rows.get(sceneId) ?? []);
  const score = (item: RankedScene) => (item.problem === null ? (item.row?.score ?? 0) : -1);
  return known.sort((a, b) => score(b) - score(a) || byName(a.sceneId, b.sceneId));
}

/** The scenes without numbers that hold now: not asked for yet, out of date, or with a problem. */
export function toRank(scenes: readonly string[], rows: RankingState["rows"]): string[] {
  return scenes.filter((sceneId) => {
    const item = rows.get(sceneId);
    return !item || item.outOfDate !== null || item.problem !== null;
  });
}

/** What the start button does for `patchId` now. */
export function startLabel(scenes: readonly string[], state: RankingState, patchId: string): string {
  const all = plural(scenes.length, "scene", "scenes");
  if (state.patchId !== patchId || state.rows.size === 0) return `Rank ${all}`;
  const left = toRank(scenes, state.rows).length;
  if (left === 0) return `Rank ${all} again`;
  return left === scenes.length ? `Rank ${all}` : `Rank ${left} of ${all}`;
}

/** Six digits, as the command prints a score. */
const scoreText = (score: number) => String(Number(score.toPrecision(6)));

/** One line of the list. The card is narrow and cuts a long line off at its end, so what must be seen comes first. */
export function sceneLine({ sceneId, row, problem, outOfDate }: RankedScene, at: number): string {
  const old = outOfDate === null ? "" : "Out of date: ";
  if (problem !== null || !row?.progress) return `${old}${sceneId} · could not be compared`;
  const { reviewed, entries } = row.progress;
  const done = row.agents_with_boxes < 2 ? "nothing to compare" : `${reviewed} of ${entries} reviewed`;
  const counted = row.patch_id === null ? "as stored" : `patch ${row.patch_id}`;
  return `${at + 1}. ${old}${sceneId} · score ${scoreText(row.score ?? 0)} · ${done} · ${counted}`;
}

/** What the chosen scene of the list says. */
export function sceneText({ row, problem, outOfDate }: RankedScene): string {
  if (problem !== null || !row?.progress) {
    const since = outOfDate === null ? "" : " (Out of date: it changed after that. Rank the scene again.)";
    return `This scene could not be compared: ${problem ?? "the answer was incomplete"}${since}`;
  }
  const old = outOfDate === null ? "" : ` These numbers are out of date: ${OUT_OF_DATE_WORDS[outOfDate]}. Rank the scene again for new ones.`;
  const asked = row.asked_patch_id;
  const none = asked === null ? "" : outOfDate === null ? `, because it has no patch ${asked}` : `, because it had no patch ${asked} then`;
  const counted = row.patch_id === null ? ` Counted for the boxes as stored${none}.` : ` Counted with patch ${row.patch_id}.`;
  if (row.agents_with_boxes < 2) return `Nothing to compare: fewer than two agents have boxes in this scene.${counted}${old}`;
  return `${progressText({ progress: row.progress })}${counted}${old}`;
}

/** What the card says when the scene has no patch `asked`, the one the list counts with. */
export function noPatchText(sceneId: string, asked: string): string {
  return `Opened scene ${sceneId}. It has no patch ${asked}, so none was opened: open one of its patches below, or start one, to see its review queue.`;
}

/** What opening a scene of the list opens: the patch its numbers are for, or none. An old row
 *  does not know whether the scene has the patch by now, so it is asked for. */
export function wantedFrom({ sceneId, row, problem, outOfDate }: RankedScene): Wanted {
  const none = { sceneId, patchId: null, suggestedId: "" };
  if (problem !== null || !row) {
    return { ...none, said: `Opened scene ${sceneId} without a patch, because the list could not compare it: ${problem ?? "the answer was incomplete"}` };
  }
  const asked = row.asked_patch_id;
  if (asked === null) {
    return { ...none, said: `Opened scene ${sceneId} with its boxes as stored: open one of its patches below, or start one, to see its review queue.` };
  }
  if (row.patch_id === null && outOfDate === null) return { ...none, suggestedId: asked, said: noPatchText(sceneId, asked) };
  return { ...none, patchId: asked, suggestedId: asked, said: `Opened scene ${sceneId} with patch ${asked}. Its review queue is below.` };
}

/** How far the list is, and what its numbers are for. */
export function rankingText(scenes: readonly string[], { patchId, rows }: RankingState): string {
  if (patchId === null) return "No scene is ranked yet.";
  const known = rankedRows(scenes, rows);
  const failed = known.filter((item) => item.problem !== null).length;
  const old = known.filter((item) => item.outOfDate !== null).length;
  const having = known.filter((item) => item.row !== null && item.row.patch_id !== null).length;
  const parts = [`${known.length - failed} of ${plural(scenes.length, "scene", "scenes")} ranked`];
  if (old > 0) parts.push(`${old} out of date`);
  if (failed > 0) parts.push(`${failed} could not be compared`);
  let counted = " Counted for the boxes as stored, without a patch and its marks.";
  if (known.length === failed) {
    counted = ""; // nothing is counted yet, so nothing is known about the patch
  } else if (patchId !== "" && having > 0) {
    counted = ` ${plural(having, "scene is", "scenes are")} counted with ${having === 1 ? "its" : "their"} patch ${patchId}, any other as stored.`;
  } else if (patchId !== "") {
    counted = ` None of them had a patch ${patchId} when it was counted, so they are counted as stored. Check the id if you expected one.`;
  }
  return `${parts.join(", ")}.${counted}`;
}

/** What changed between the basis of a scene's numbers and the one it has now. */
export function changedBasis(then: LibraryBasis, now: LibraryBasis): OutOfDate | null {
  if (then.scene !== now.scene) return "scene";
  if (then.patch !== now.patch) return "patch";
  return then.thresholds === now.thresholds ? null : "thresholds";
}

/** The list while the page is open: one run at a time, one request at a time. */
export class SceneRanking {
  private state: RankingState = { shown: false, typedId: null, patchId: null, rows: new Map(), running: null, ended: null };
  private readonly listeners = new Set<() => void>();
  private run: AbortController | null = null;
  private checking: AbortController | null = null;
  /** The token of a check that was asked for while a run or another check was on. */
  private due: string | null = null;
  /** The log entries of the patch as the card read it while the server counts its scene. */
  private noted: number | null = null;
  private readonly ask: RankingRequests;

  constructor(ask: RankingRequests) {
    this.ask = ask;
  }

  readonly subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  readonly snapshot = (): RankingState => this.state;

  private set(change: Partial<RankingState>): void {
    this.state = { ...this.state, ...change };
    for (const listener of this.listeners) listener();
  }

  private put(item: RankedScene): void {
    this.set({ rows: new Map(this.state.rows).set(item.sceneId, item) });
  }

  show(shown: boolean): void {
    this.set({ shown });
  }

  type(typedId: string): void {
    this.set({ typedId });
  }

  /** Analyse the scenes without numbers that hold now, or every scene again when all have
   *  them. Numbers of another patch id are dropped first. */
  async start(scenes: readonly string[], patchId: string, token: string): Promise<void> {
    if (this.run) return;
    const rows = this.state.patchId === patchId ? this.state.rows : new Map<string, RankedScene>();
    const left = toRank(scenes, rows);
    const todo = left.length > 0 ? left : [...scenes];
    if (this.checking) {
      this.due = token; // the check goes on after the run
      this.checking.abort();
      this.checking = null;
    }
    const run = new AbortController();
    this.run = run;
    this.set({ patchId, rows, ended: null });
    const total = todo.length;
    let failed = 0;
    for (const [done, sceneId] of todo.entries()) {
      this.set({ running: { sceneId, done, total } });
      this.noted = null; // the server reads the patch after everything the card knows by now
      const answer = await this.ask.scene(sceneId, patchId, token, run.signal);
      if (run.signal.aborted) return; // `stop` has said so
      if (!answer.ok && stopsTheRun(answer.status)) {
        this.run = null;
        this.set({ running: null, ended: `Stopped at scene ${done + 1} of ${total}: ${answer.message} What was ranked is kept.` });
        await this.checkDue();
        return;
      }
      const item = this.item(sceneId, answer);
      if (item.problem !== null) failed += 1;
      this.put(item);
    }
    this.run = null;
    const problems = failed > 0 ? `, ${failed} of them could not be compared` : "";
    this.set({ running: null, ended: `Finished: ${plural(total, "scene", "scenes")} read${problems}.` });
    await this.checkDue();
  }

  private item(sceneId: string, answer: Answer<LibraryScene>): RankedScene {
    if (!answer.ok) return { sceneId, row: null, problem: answer.message, outOfDate: null };
    const row = answer.body;
    // The card changed or started the patch while the server was counting.
    const behind = row.error === null && this.noted !== null && (row.patch_id === null || row.log_entries < this.noted);
    return { sceneId, row, problem: row.error, outOfDate: behind ? "patch" : null };
  }

  /** Let go of the scene on its way; what is ranked stays. */
  stop(): void {
    const { running } = this.state;
    if (!this.run) return;
    this.run.abort();
    this.run = null;
    const done = running ? `${running.done} of ${plural(running.total, "scene", "scenes")} read` : "nothing read";
    this.set({ running: null, ended: `Stopped: ${done}. What was ranked is kept.` });
    void this.checkDue();
  }

  /** The list is not on offer any more: let go of the run and the check. What is ranked stays. */
  pause(): void {
    this.due = null;
    this.stop();
    this.checking?.abort();
    this.checking = null;
  }

  /** The card read or changed a patch: numbers made for another state of it are out of date. */
  noteHistory(sceneId: string, patchId: string, entries: number): void {
    if (this.state.patchId !== patchId) return;
    if (this.state.running?.sceneId === sceneId) this.noted = entries;
    const item = this.state.rows.get(sceneId);
    if (!item?.row || item.problem !== null || item.outOfDate !== null) return;
    if (item.row.patch_id === null || item.row.log_entries !== entries) this.put({ ...item, outOfDate: "patch" });
  }

  /** Ask, scene by scene, whether the numbers still belong to the files as they are. During a
   *  run or another check it waits for its end: a row already passed can have changed since. */
  async check(token: string): Promise<void> {
    if (this.run || this.checking) {
      this.due = token;
      return;
    }
    const { patchId, rows } = this.state;
    if (patchId === null) return;
    const check = new AbortController();
    this.checking = check;
    for (const item of rows.values()) {
      if (!item.row || item.outOfDate !== null) continue;
      const answer = await this.ask.basis(item.sceneId, patchId, token, check.signal);
      if (check.signal.aborted) return;
      if (!answer.ok && stopsTheRun(answer.status)) break;
      // Any other refusal is about this scene: its folder is gone or is no scene any more.
      const outOfDate = answer.ok ? changedBasis(item.row.basis, answer.body) : "scene";
      if (outOfDate !== null && this.state.rows.get(item.sceneId) === item) this.put({ ...item, outOfDate });
    }
    this.checking = null;
    await this.checkDue();
  }

  private async checkDue(): Promise<void> {
    const token = this.due;
    this.due = null;
    if (token !== null) await this.check(token);
  }
}

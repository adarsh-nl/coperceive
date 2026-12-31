// SPDX-License-Identifier: Apache-2.0
import test from "node:test";
import assert from "node:assert";
import { readFileSync } from "node:fs";
import type { ArrayCell, SweepArrayPlan, SweepArrayRequest } from "./sweepArrayPlan";
import {
  SAVED_SWEEPS_KEY,
  SAVED_SWEEPS_MAX,
  TASK_STATE_ORDER,
  canOpenCell,
  axisLabel,
  cellValues,
  matrixKey,
  openedCellNote,
  rememberSweep,
  savedSweeps,
  sweepMatrix,
  sweepValues,
  taskCountLine,
  taskStateText,
  unansweredNotes,
  type SavedSweep,
} from "./sweepResults";

const { createElement } = await import("react");
const { renderToStaticMarkup } = await import("react-dom/server");
const { OpenRunButton, SweepMatrixTable } = await import("./SweepResultsView.tsx");

/** A cell as coperceive writes it in the task map. */
function cell(index: number, perturb: string): ArrayCell {
  return { index, run_id: `sweep-1790000000-${String(index).padStart(10, "0")}`, argv: [`--perturb=${perturb}`] };
}

const CELLS_2X2 = [
  cell(0, "latency_frames=0,pose_noise_xy=0,seed=0"),
  cell(1, "latency_frames=0,pose_noise_xy=1.5,seed=0"),
  cell(2, "latency_frames=1,pose_noise_xy=0,seed=0"),
  cell(3, "latency_frames=1,pose_noise_xy=1.5,seed=0"),
];

test("a cell's values are read from coperceive's fault text, never made up", () => {
  assert.deepStrictEqual(cellValues(CELLS_2X2[1]), { latency_frames: "0", pose_noise_xy: "1.5", seed: "0" });
  assert.strictEqual(cellValues({ index: 0, run_id: "x", argv: ["--other=1"] }), null);
  // JSON that is not coperceive's own form, a repeated field and two fault words are not laid out.
  assert.strictEqual(cellValues(cell(0, '{"seed":0,"agents":{"car-2":{"pose_offset_x":0.5}}}')), null);
  assert.strictEqual(cellValues(cell(0, "seed=0,seed=1")), null);
  assert.strictEqual(cellValues({ index: 0, run_id: "x", argv: ["--perturb=seed=0", "--perturb=seed=1"] }), null);
});

/** A cell with faults of single agents, as coperceive writes it: JSON with sorted keys. */
function agentCell(index: number, agents: Record<string, unknown>, shared: Record<string, number> = {}): ArrayCell {
  const spec = { agents, format: "coperceive-fault-spec", format_version: 2, ...shared, seed: 0 };
  return cell(index, JSON.stringify(spec));
}

test("faults of single agents are values of their own, named by agent and field", () => {
  const drift = { lidar_calibration: { "to\"p": { drift_per_s: { yaw: 0.1 } } } };
  const values = cellValues(agentCell(0, { uav: { pose_offset_x: 1.5, ...drift } }, { pose_noise_xy: 0.2 }));
  const offset = '["uav","pose_offset_x"]';
  const yaw = JSON.stringify(["uav", "lidar_calibration", 'to"p', "drift_per_s", "yaw"]);
  assert.deepStrictEqual(values, { pose_noise_xy: "0.2", seed: "0", [offset]: "1.5", [yaw]: "0.1" });
  assert.strictEqual(axisLabel(offset), "uav: Pose offset x (m, world x)");
  assert.strictEqual(axisLabel(yaw), 'uav: Drift yaw of to"p (deg/s, body yaw)');
  // Leaving an agent out is no number, and no sweep has it.
  assert.strictEqual(cellValues(agentCell(0, { uav: { drop: true } })), null);
});

test("a sweep over a fault of one agent is laid out, its cell without the fault as 0", () => {
  // coperceive drops a 0 of one agent, so the first cell of each noise is in the pairs form.
  const matrix = sweepMatrix([
    cell(0, "pose_noise_xy=1e-05,seed=0"),
    agentCell(1, { uav: { pose_offset_x: 1.5 } }, { pose_noise_xy: 0.00001 }),
    cell(2, "pose_noise_xy=0.123457,seed=0"),
    agentCell(3, { uav: { pose_offset_x: 1.5 } }, { pose_noise_xy: 0.1234567 }),
  ]);
  assert.ok(matrix);
  assert.deepStrictEqual([matrix.rowAxis, matrix.columnAxis], ["pose_noise_xy", '["uav","pose_offset_x"]']);
  // One row per noise, though the two forms spell its number in two ways.
  assert.deepStrictEqual(matrix.rows, ["0.00001", "0.123457"]);
  assert.deepStrictEqual(matrix.columns, ["0", "1.5"]);
  assert.deepStrictEqual(
    (matrix.at.get(matrixKey("0.123457", "1.5")) ?? []).map((item) => [item.cell.index, item.others]),
    [[3, "seed 0"]],
  );
  const table = { states: new Map(), submitted: false, busy: "", onOpen: () => undefined };
  const cells = [cell(0, "seed=0"), agentCell(1, { uav: { pose_offset_x: 1.5 } })];
  const html = renderToStaticMarkup(createElement(SweepMatrixTable, { ...table, cells }));
  assert.match(html, /Rows: uav: Pose offset x \(m, world x\)\./);
});

test("a shared fault that a cell lacks is not taken for its 0, and whole numbers keep every digit", () => {
  const values = sweepValues([
    cell(0, "latency_ms=0,seed=123456789"),
    agentCell(1, { uav: { time_offset_ms: 100 } }),
  ]);
  const time = '["uav","time_offset_ms"]';
  assert.deepStrictEqual(values, [
    { latency_ms: "0", seed: "123456789", [time]: "0" },
    { seed: "0", [time]: "100" },
  ]);
  // Without a fault of one agent the texts stay as coperceive wrote them.
  assert.deepStrictEqual(sweepValues([cell(0, "pose_noise_xy=1e-05,seed=0")]), [{ pose_noise_xy: "1e-05", seed: "0" }]);
});

test("a 2 x 2 grid is a matrix of rows by the first field and columns by the second", () => {
  const matrix = sweepMatrix(CELLS_2X2);
  assert.ok(matrix);
  assert.strictEqual(matrix.rowAxis, "latency_frames");
  assert.strictEqual(matrix.columnAxis, "pose_noise_xy");
  assert.deepStrictEqual(matrix.rows, ["0", "1"]);
  assert.deepStrictEqual(matrix.columns, ["0", "1.5"]);
  const corner = matrix.at.get(matrixKey("1", "1.5")) ?? [];
  assert.deepStrictEqual(
    corner.map((item) => [item.cell.index, item.cell.run_id, item.others]),
    [[3, "sweep-1790000000-0000000003", "seed 0"]],
  );
  // Every cell is in exactly one place.
  const placed = [...matrix.at.values()].flat().map((item) => item.cell.index).sort();
  assert.deepStrictEqual(placed, [0, 1, 2, 3]);
});

test("one field with two seeds puts the seeds in the columns; a third field is written in the cell", () => {
  const seeds = sweepMatrix([
    cell(0, "max_agents=2,seed=0"),
    cell(1, "max_agents=2,seed=1"),
    cell(2, "max_agents=3,seed=0"),
    cell(3, "max_agents=3,seed=1"),
  ]);
  assert.deepStrictEqual([seeds?.rowAxis, seeds?.columnAxis], ["max_agents", "seed"]);
  const three = sweepMatrix([
    cell(0, "latency_frames=0,max_agents=2,pose_noise_xy=0,seed=0"),
    cell(1, "latency_frames=0,max_agents=3,pose_noise_xy=0,seed=0"),
    cell(2, "latency_frames=1,max_agents=2,pose_noise_xy=0.5,seed=0"),
  ]);
  assert.deepStrictEqual([three?.rowAxis, three?.columnAxis], ["latency_frames", "pose_noise_xy"]);
  assert.deepStrictEqual(
    (three?.at.get(matrixKey("0", "0")) ?? []).map((item) => item.others),
    ["Agents at most (agents) 2, seed 0", "Agents at most (agents) 3, seed 0"],
  );
  const single = sweepMatrix([cell(0, "pose_noise_xy=0,seed=0")]);
  assert.deepStrictEqual([single?.rowAxis, single?.columnAxis, single?.rows, single?.columns], [null, null, [""], [""]]);
  assert.strictEqual(sweepMatrix([CELLS_2X2[0], cell(1, '{"seed":1}')]), null);
});

test("each task's state is said in the command line's words", () => {
  assert.strictEqual(taskStateText(undefined, false), "Not submitted");
  assert.strictEqual(taskStateText(undefined, true), "Not asked yet");
  assert.strictEqual(taskStateText({ index: 0, state: "running", reported: "RUNNING" }, true), "Running");
  assert.strictEqual(
    taskStateText({ index: 0, state: "running", reported: "COMPLETING" }, true),
    "Running (the scheduler says COMPLETING)",
  );
  assert.strictEqual(
    taskStateText({ index: 0, state: "failed", reported: "OUT_OF_MEMORY" }, true),
    "Failed (the scheduler says OUT_OF_MEMORY)",
  );
  assert.strictEqual(
    taskStateText({ index: 0, state: "unknown", reported: null }, true),
    "Unknown (the scheduler lists no such task)",
  );
  // The notes of `coperceive robustness status` (coperceive/robustness/array.py), word for word.
  const cli = readFileSync(new URL("../../../coperceive/robustness/array.py", import.meta.url), "utf8").replace(
    /"\s*\n\s*"/g,
    "",
  );
  assert.ok(cli.includes('note = " (the scheduler lists no such task)"'));
  assert.ok(cli.includes('note = f" (the scheduler says {cell.reported})"'));
  assert.ok(cli.includes('"sacct gave no answer: a task that has left the queue shows as unknown, whatever its result"'));
  assert.deepStrictEqual(unansweredNotes({ job_id: "4242", tasks: [], unanswered: ["sacct"] }), [
    "sacct gave no answer: a task that has left the queue shows as unknown, whatever its result.",
  ]);
  // The command line prints no note when only the queue fails, as it does for every ended array.
  assert.deepStrictEqual(unansweredNotes({ job_id: "4242", tasks: [], unanswered: ["squeue"] }), []);
  assert.deepStrictEqual(unansweredNotes({ job_id: "4242", tasks: [], unanswered: [] }), []);
});

test("the page's notes are the ones `robustness status` prints for the same answers", () => {
  // The answers file both readers are held to (tests/test_slurm_array_task_vectors.py and
  // job_watch.rs): an ended array's queue fails with "Invalid job id specified".
  const vectors = JSON.parse(
    readFileSync(new URL("../../../tests/fixtures/slurm_array_task_states.json", import.meta.url), "utf8"),
  ) as { answers: { name: string; job_id: string; unanswered: string[]; notes: string[] }[] };
  assert.ok(vectors.answers.length >= 3);
  for (const answer of vectors.answers) {
    const watch = { job_id: answer.job_id, tasks: [], unanswered: answer.unanswered };
    assert.deepStrictEqual(unansweredNotes(watch), answer.notes.map((note) => `${note}.`), answer.name);
  }
});

test("a refresh says the count line of `robustness status`, in its order", () => {
  // JobState's members in coperceive/hpc/scheduler.py, the order the command line counts in.
  const cli = readFileSync(new URL("../../../coperceive/hpc/scheduler.py", import.meta.url), "utf8");
  const members = /class JobState\(str, Enum\):\n((?: {4}[A-Z]+ = "[a-z]+"\n)+)/.exec(cli);
  assert.ok(members, "JobState in scheduler.py");
  assert.deepStrictEqual([...members[1].matchAll(/"([a-z]+)"/g)].map((found) => found[1]), TASK_STATE_ORDER);
  const array = readFileSync(new URL("../../../coperceive/robustness/array.py", import.meta.url), "utf8");
  assert.ok(array.includes('out.append(", ".join(f"{name} {counts[name]}" for name in names))'));
  const watch = {
    job_id: "4242",
    tasks: [
      { index: 0, state: "failed" as const, reported: "OUT_OF_MEMORY" },
      { index: 1, state: "completed" as const, reported: "COMPLETED" },
      { index: 2, state: "pending" as const, reported: "PENDING" },
      { index: 3, state: "completed" as const, reported: "COMPLETED" },
    ],
    unanswered: [],
  };
  assert.strictEqual(taskCountLine(watch), "Task states read for job array 4242: pending 1, completed 2, failed 1.");
});

test("an opened cell says where its failure groups are, or that it is not scored yet", () => {
  const run = { run_id: "sweep-1790000000-0000000000", scenes: ["coop"], predictions_root: "/p", url: "http://x/" };
  assert.strictEqual(
    openedCellNote({ run, scored: true }),
    "Opened run sweep-1790000000-0000000000 in the viewer. Its failure groups are in the viewer's Failures section.",
  );
  const unscored = openedCellNote({ run, scored: false });
  assert.match(unscored, /^Opened run sweep-1790000000-0000000000 in the viewer\. This run is not scored yet/);
  assert.match(unscored, /run the sweep command once more without the Slurm flags on the cluster, then open the run again\.$/);
});

test("Open run is enabled for a completed task only, and the task table has it when no matrix is drawn", () => {
  const props = { cell: CELLS_2X2[0], busy: "", onOpen: () => undefined };
  const done = renderToStaticMarkup(
    createElement(OpenRunButton, { ...props, task: { index: 0, state: "completed", reported: "COMPLETED" } }),
  );
  assert.match(done, /aria-label="Open run sweep-1790000000-0000000000 in the viewer"/);
  assert.doesNotMatch(done, /disabled/);
  const running = renderToStaticMarkup(
    createElement(OpenRunButton, { ...props, task: { index: 0, state: "running", reported: "RUNNING" } }),
  );
  assert.match(running, /disabled=""/);
  const busy = renderToStaticMarkup(
    createElement(OpenRunButton, { ...props, busy: "status", task: { index: 0, state: "completed", reported: null } }),
  );
  assert.match(busy, /disabled=""/);
  // JSON that is not coperceive's own form: no matrix, and the page says where Open run is.
  const perAgent = [cell(0, '{"seed":0,"agents":{"car-2":{"pose_offset_x":0.5}}}')];
  const table = { cells: perAgent, states: new Map(), busy: "", onOpen: () => undefined };
  const submitted = renderToStaticMarkup(createElement(SweepMatrixTable, { ...table, submitted: true }));
  assert.match(submitted, /the task table below lists each one, with Open run on a completed one\./);
  assert.doesNotMatch(submitted, /<table/);
  const written = renderToStaticMarkup(createElement(SweepMatrixTable, { ...table, submitted: false }));
  assert.match(written, /the task table below lists each one\./);
});

test("only a completed cell opens", () => {
  assert.strictEqual(canOpenCell({ index: 0, state: "completed", reported: "COMPLETED" }), true);
  assert.strictEqual(canOpenCell({ index: 0, state: "failed", reported: "FAILED" }), false);
  assert.strictEqual(canOpenCell({ index: 0, state: "running", reported: "COMPLETING" }), false);
  assert.strictEqual(canOpenCell(undefined), false);
});

class MemoryStorage {
  values = new Map<string, string>();
  maxChars = Number.POSITIVE_INFINITY;
  get length(): number {
    return this.values.size;
  }
  key(index: number): string | null {
    return [...this.values.keys()][index] ?? null;
  }
  getItem(key: string): string | null {
    return this.values.get(key) ?? null;
  }
  setItem(key: string, value: string): void {
    if (value.length > this.maxChars) throw new Error("QuotaExceededError");
    this.values.set(key, value);
  }
  removeItem(key: string): void {
    this.values.delete(key);
  }
  clear(): void {
    this.values.clear();
  }
}

function useStorage(maxChars = Number.POSITIVE_INFINITY): MemoryStorage {
  const storage = new MemoryStorage();
  storage.maxChars = maxChars;
  (globalThis as unknown as { localStorage: MemoryStorage }).localStorage = storage;
  return storage;
}

function entry(profileId: string, runId: string, savedAt: number, jobId = "4242"): SavedSweep {
  const plan: SweepArrayPlan = {
    command: "coperceive robustness sweep '{}' --submit",
    out: `/data/results/sweeps/${runId}`,
    limits: { lines: [], job_name: `model-fake-${runId}`, tasks: 4, at_once: 1, time_limit: "00:20:00", bound: "1.34 CPU hours" },
    script: "#!/bin/bash\n",
    task_map: "coperceive-array-tasks 1\n",
    cells: CELLS_2X2,
    job_id: jobId,
    warnings: [],
  };
  const request = { run_id: runId } as SweepArrayRequest;
  return { profileId, serverName: "Cluster A", request, plan, savedAt };
}

test("submitted sweeps are kept on this computer, one per server and run id, newest first, at most 20", () => {
  const storage = useStorage();
  assert.deepStrictEqual(savedSweeps(), []);
  rememberSweep(entry("a", "sweep-1", 1));
  rememberSweep(entry("b", "sweep-1", 2));
  const again = rememberSweep(entry("a", "sweep-1", 3, "4343"));
  assert.strictEqual(again.kept, true);
  assert.deepStrictEqual(
    savedSweeps().map((item) => [item.profileId, item.request.run_id, item.plan.job_id]),
    [
      ["a", "sweep-1", "4343"],
      ["b", "sweep-1", "4242"],
    ],
  );
  for (let index = 0; index < 25; index += 1) rememberSweep(entry("a", `sweep-${100 + index}`, 10 + index));
  const kept = savedSweeps();
  assert.strictEqual(kept.length, SAVED_SWEEPS_MAX);
  assert.strictEqual(kept[0].request.run_id, "sweep-124");
  assert.ok(storage.getItem(SAVED_SWEEPS_KEY));
});

test("a damaged entry is left out, and a full storage drops the oldest sweeps first", () => {
  const storage = useStorage();
  storage.setItem(SAVED_SWEEPS_KEY, "{not json");
  assert.deepStrictEqual(savedSweeps(), []);
  storage.setItem(SAVED_SWEEPS_KEY, JSON.stringify([{ profileId: "a" }, entry("a", "sweep-2", 2), 7]));
  assert.deepStrictEqual(savedSweeps().map((item) => item.request.run_id), ["sweep-2"]);
  // An entry the page could not draw (a cell without its argv, no command) is left out too.
  const noArgv = entry("a", "sweep-5", 5);
  noArgv.plan.cells = [{ index: 0, run_id: "sweep-5-0000000000" } as ArrayCell];
  const noCommand = entry("a", "sweep-6", 6) as unknown as { plan: Record<string, unknown> };
  delete noCommand.plan.command;
  storage.setItem(SAVED_SWEEPS_KEY, JSON.stringify([noArgv, noCommand, entry("a", "sweep-2", 2)]));
  assert.deepStrictEqual(savedSweeps().map((item) => item.request.run_id), ["sweep-2"]);
  const one = JSON.stringify([entry("a", "sweep-3", 3)]).length;
  storage.maxChars = Math.floor(one * 1.5);
  const full = rememberSweep(entry("a", "sweep-3", 3));
  assert.strictEqual(full.kept, true);
  assert.deepStrictEqual(full.saved.map((item) => item.request.run_id), ["sweep-3"]);
  storage.maxChars = 10;
  const none = rememberSweep(entry("a", "sweep-4", 4));
  assert.strictEqual(none.kept, false);
  assert.deepStrictEqual(none.saved.map((item) => item.request.run_id), ["sweep-3"]);
});

test("the page calls the app's two commands with the names of their arguments", () => {
  // Tauri passes camelCase arguments to the Rust command's snake_case parameters.
  const rust = readFileSync(new URL("../../../src-tauri/src/main.rs", import.meta.url), "utf8");
  const page = readFileSync(new URL("./sweepResults.ts", import.meta.url), "utf8");
  const camel = (name: string) => name.replace(/_([a-z])/g, (_, letter: string) => letter.toUpperCase());
  for (const [command, sent] of [
    ["sweep_array_status", "{ profileId, jobId, jobName, tasks }"],
    ["open_sweep_cell", "{ profileId, request, runId }"],
  ]) {
    const found = new RegExp(`async fn ${command}\\(([^)]*)\\)`).exec(rust);
    assert.ok(found, `${command} is a command of the app`);
    const names = [...found[1].matchAll(/(\w+):\s/g)]
      .map((match) => match[1])
      .filter((name) => name !== "app" && name !== "state");
    assert.strictEqual(`{ ${names.map(camel).join(", ")} }`, sent, command);
    assert.ok(page.includes(`invoke<`) && page.includes(`("${command}", ${sent})`), command);
    assert.match(rust, new RegExp(`generate_handler!\\[[^\\]]*\\b${command},`));
  }
});

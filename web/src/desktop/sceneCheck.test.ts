// SPDX-License-Identifier: Apache-2.0
/**
 * The scene check wrappers of local.ts: start, cancel, read the kept result, progress.
 *
 * `check_scene`, `read_scene_check` and `cancel_cluster_command` (the one cancel command,
 * shared with the cluster commands) are answered by the invoke seam of clusterDatasets.ts,
 * and the progress event by its listen seam. Paths are placeholders.
 */
import test from "node:test";
import assert from "node:assert";
import { _setInvokeForTesting, _setListenForTesting } from "./clusterDatasets.ts";
import {
  SCENE_CHECK_PROGRESS_EVENT,
  cancelSceneCheck,
  checkScene,
  onSceneCheckProgress,
  readSceneCheck,
  saveSceneCheckReport,
  sceneCheckProgressText,
  type SavedSceneReport,
  type SceneCheck,
  type SceneCheckProgress,
} from "./local.ts";

const SCENE = "/data/scenes/demo-junction";
const STOPPED = "The check was stopped. Nothing was saved.";

const KEPT: SceneCheck = {
  schema: "coperceive-scene-check-1",
  scene_path: SCENE,
  manifest_mtime_ms: 1_700_000_000_000,
  valid: true,
  document: {
    schema: "coperceive-validate-findings-1",
    checks: ["time_sync", "cross_sync", "pose", "altitude", "agreement", "coverage"],
    summary: {
      scenes_read: 1,
      scenes_failed: 0,
      missing_frames: 0,
      warning_count: 1,
      warnings_listed: 1,
      hard_failure_count: 0,
    },
    findings: [
      {
        check: "pose",
        level: "warning",
        kind: "speed",
        scene_id: "demo-junction",
        message: "Speed of 1000.0 m/s is above the limit of 40.0 m/s.",
        agent_id: "vehicle",
        time_us: 200_000,
      },
    ],
  },
};

type Call = { cmd: string; args: Record<string, unknown> | undefined };

/** Runs `run` as the desktop app would, with `answer` standing in for the backend. */
async function inDesktopApp(answer: (cmd: string) => unknown, run: () => Promise<void>): Promise<Call[]> {
  const globals = globalThis as unknown as { window?: unknown };
  const previous = globals.window;
  globals.window = { __TAURI_INTERNALS__: {} };
  const calls: Call[] = [];
  _setInvokeForTesting(async <T,>(cmd: string, args?: Record<string, unknown>) => {
    calls.push({ cmd, args });
    return answer(cmd) as T;
  });
  try {
    await run();
  } finally {
    _setInvokeForTesting(null);
    globals.window = previous;
  }
  return calls;
}

test("checkScene starts the check with the scene path and its request id, and returns the kept check", async () => {
  let kept: SceneCheck | null = null;
  const calls = await inDesktopApp(
    () => KEPT,
    async () => {
      kept = await checkScene(SCENE, "request-1");
    },
  );
  assert.deepStrictEqual(kept, KEPT);
  assert.deepStrictEqual(calls, [{ cmd: "check_scene", args: { scenePath: SCENE, requestId: "request-1" } }]);
});

test("checkScene makes a request id of its own when the caller gives none", async () => {
  const calls = await inDesktopApp(
    () => KEPT,
    async () => {
      await checkScene(SCENE);
      await checkScene(SCENE);
    },
  );
  const ids = calls.map((call) => call.args?.requestId);
  assert.ok(ids.every((id) => typeof id === "string" && id.length > 0), JSON.stringify(ids));
  assert.notStrictEqual(ids[0], ids[1]);
});

test("cancelSceneCheck names the request to the shared cancel command, and the stopped check rejects with the backend's words", async () => {
  let error: unknown = null;
  const calls = await inDesktopApp(
    (cmd) => (cmd === "check_scene" ? Promise.reject(STOPPED) : undefined),
    async () => {
      const running = checkScene(SCENE, "request-2").catch((reason: unknown) => {
        error = reason;
      });
      await cancelSceneCheck("request-2");
      await running;
    },
  );
  assert.strictEqual(error, STOPPED);
  assert.deepStrictEqual(calls, [
    { cmd: "check_scene", args: { scenePath: SCENE, requestId: "request-2" } },
    { cmd: "cancel_cluster_command", args: { requestId: "request-2" } },
  ]);
});

test("readSceneCheck returns the kept check, or null when the backend has none", async () => {
  const answers: Array<SceneCheck | null> = [KEPT, null];
  const read: Array<SceneCheck | null> = [];
  const calls = await inDesktopApp(
    () => answers.shift(),
    async () => {
      read.push(await readSceneCheck(SCENE));
      read.push(await readSceneCheck(SCENE));
    },
  );
  assert.deepStrictEqual(read, [KEPT, null]);
  assert.deepStrictEqual(calls[0], { cmd: "read_scene_check", args: { scenePath: SCENE } });
  assert.strictEqual(calls.length, 2);
});

test("saveSceneCheckReport names only the scene: the app asks for the folder itself", async () => {
  const saved: SavedSceneReport = {
    folder: "/home/user/reports",
    json: "/home/user/reports/coperceive-validate.json",
    markdown: "/home/user/reports/coperceive-validate.md",
  };
  const answers: Array<SavedSceneReport | null> = [saved, null];
  const results: Array<SavedSceneReport | null> = [];
  const calls = await inDesktopApp(
    () => answers.shift(),
    async () => {
      results.push(await saveSceneCheckReport(SCENE));
      // The dialog was closed without a choice.
      results.push(await saveSceneCheckReport(SCENE));
    },
  );
  assert.deepStrictEqual(results, [saved, null]);
  assert.deepStrictEqual(calls, [
    { cmd: "save_scene_check_report", args: { scenePath: SCENE } },
    { cmd: "save_scene_check_report", args: { scenePath: SCENE } },
  ]);
});

test("a refused save rejects with the app's words", async () => {
  const refused = "/data/scenes/demo-junction is this scene's folder or inside it, so nothing was saved: the app does not write into the scene it checked. Choose a folder outside the scene.";
  await inDesktopApp(
    () => Promise.reject(refused),
    async () => {
      await assert.rejects(saveSceneCheckReport(SCENE), (reason: unknown) => reason === refused);
    },
  );
});

test("outside the desktop app a check says so, and there is nothing to read or cancel", async () => {
  const globals = globalThis as unknown as { window?: unknown };
  const previous = globals.window;
  delete globals.window;
  const calls: string[] = [];
  _setInvokeForTesting(async <T,>(cmd: string) => {
    calls.push(cmd);
    return undefined as T;
  });
  try {
    await assert.rejects(checkScene(SCENE), /only available in the desktop app/);
    await assert.rejects(saveSceneCheckReport(SCENE), /only available in the desktop app/);
    assert.strictEqual(await readSceneCheck(SCENE), null);
    await cancelSceneCheck("request-3");
  } finally {
    _setInvokeForTesting(null);
    globals.window = previous;
  }
  assert.deepStrictEqual(calls, []);
});

test("progress reaches only the check it belongs to, until the caller unsubscribes", async () => {
  const handlers = new Map<string, (payload: unknown) => void>();
  let stopped = 0;
  _setListenForTesting(async <T,>(event: string, handler: (payload: T) => void) => {
    handlers.set(event, handler as (payload: unknown) => void);
    return () => {
      stopped += 1;
    };
  });
  const seen: SceneCheckProgress[] = [];
  try {
    const stop = await onSceneCheckProgress("request-1", (progress) => seen.push(progress));
    const emit = handlers.get(SCENE_CHECK_PROGRESS_EVENT);
    assert.ok(emit, "listens on the scene check event");
    emit({ requestId: "request-1", event: "reading", folder: "demo-junction" });
    emit({ requestId: "request-2", event: "check", check: "pose", index: 3, total: 6 });
    emit({ requestId: "request-1" });
    emit(null);
    emit("reading");
    emit({ requestId: "request-1", event: "check", check: "pose", index: 3, total: 6 });
    stop();
  } finally {
    _setListenForTesting(null);
  }
  assert.deepStrictEqual(seen, [
    { requestId: "request-1", event: "reading", folder: "demo-junction" },
    { requestId: "request-1", event: "check", check: "pose", index: 3, total: 6 },
  ]);
  assert.strictEqual(stopped, 1);
});

test("the status line counts the six checks and names the two steps outside them", () => {
  const line = (fields: Partial<SceneCheckProgress>): string | null =>
    sceneCheckProgressText({ requestId: "request-1", event: "check", ...fields });
  assert.strictEqual(line({ check: "pose", index: 3, total: 6 }), "Checking 3 of 6 checks…");
  assert.strictEqual(line({ check: "coverage", index: 6, total: 6 }), "Checking 6 of 6 checks…");
  assert.strictEqual(line({ event: "reading" }), "Reading the scene…");
  assert.strictEqual(line({ event: "started" }), "Starting the check…");
  assert.strictEqual(line({ event: "loading" }), "Starting the check…");
  // Heartbeats, counts, the end of a scene and an event the app does not send leave the
  // line as it is.
  for (const event of ["working", "scenes", "scene", "written"]) {
    assert.strictEqual(line({ event }), null, event);
  }
  // A check event without its count says nothing rather than "undefined of undefined".
  assert.strictEqual(line({}), null);
});

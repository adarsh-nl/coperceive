// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import test from "node:test";
import {
  appendEdit,
  appendPlan,
  appendStep,
  changeHeaders,
  listPatches,
  patchesPath,
  readCopyPlan,
  readFillPlan,
  readHistory,
  startPatch,
} from "./annotationApi.ts";

const scope = globalThis as unknown as { document?: { baseURI: string }; fetch?: typeof fetch };
scope.document = { baseURI: "http://127.0.0.1:8000/" };

type Call = { url: string; init: RequestInit | undefined };

async function withAnswer(answer: () => Promise<Response>, run: (calls: Call[]) => Promise<void>): Promise<void> {
  const before = scope.fetch;
  const calls: Call[] = [];
  scope.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
    calls.push({ url: String(input), init });
    return answer();
  }) as typeof fetch;
  try {
    await run(calls);
  } finally {
    scope.fetch = before;
  }
}

const HISTORY = {
  scene_id: "s 1",
  patch_id: "review-1",
  entries: 1,
  edits_in_effect: 1,
  undone: 0,
  undo_target: "e1",
  redo_target: null,
  history: [],
};

test("each route is under the scene, with the ids quoted", () => {
  assert.equal(patchesPath("s/1"), "/api/scenes/s%2F1/patches");
  assert.equal(patchesPath("s", "p.1", "history"), "/api/scenes/s/patches/p.1/history");
  assert.equal(patchesPath("s", "p"), "/api/scenes/s/patches/p");
  assert.deepEqual(changeHeaders("made-up-token"), {
    Authorization: "Bearer made-up-token",
    "X-Coperceive-Request": "1",
    "Content-Type": "application/json",
  });
  assert.deepEqual(changeHeaders(""), { "X-Coperceive-Request": "1", "Content-Type": "application/json" });
});

test("changes are POSTs that carry the log length the viewer read", async () => {
  await withAnswer(
    async () => new Response(JSON.stringify(HISTORY), { status: 200 }),
    async (calls) => {
      const edit = { op: "delete" as const, agent_id: "a", time_us: 0, box: { row: "f".repeat(64) } };
      const answer = await appendEdit("s 1", "review-1", edit, 3, "t");
      assert.deepEqual(answer, { ok: true, body: HISTORY });
      assert.equal(calls[0]?.url, "http://127.0.0.1:8000/api/scenes/s%201/patches/review-1/entries");
      assert.equal(calls[0]?.init?.method, "POST");
      assert.deepEqual(JSON.parse(String(calls[0]?.init?.body)), { expected_entries: 3, ...edit });
      await appendStep("s 1", "review-1", "redo", 4, "t");
      assert.equal(calls[1]?.url, "http://127.0.0.1:8000/api/scenes/s%201/patches/review-1/redo");
      assert.deepEqual(JSON.parse(String(calls[1]?.init?.body)), { expected_entries: 4 });
      await startPatch("s 1", "review-2", "t");
      assert.equal(calls[2]?.url, "http://127.0.0.1:8000/api/scenes/s%201/patches");
      assert.deepEqual(JSON.parse(String(calls[2]?.init?.body)), { patch_id: "review-2" });
      await readHistory("s 1", "review-1", "t");
      assert.equal(calls[3]?.init?.method, undefined, "a read is a GET");
      for (const call of calls.slice(0, 3)) {
        const headers = (call.init?.headers ?? {}) as Record<string, string>;
        assert.equal(headers["X-Coperceive-Request"], "1");
      }
    },
  );
});

test("a plan is read with a GET, and written with the choices it showed", async () => {
  const plan = { entries: 1, category: "car", places: [] };
  const pair = { agent_id: "cav a", track_id: "7&8", start_us: 0, end_us: 400_000 };
  const source = { agent_id: "cav a", time_us: 5, box: { added_by: "e3" } };
  const at = "http://127.0.0.1:8000/api/scenes/s/patches/p";
  await withAnswer(
    async () => new Response(JSON.stringify(plan), { status: 200 }),
    async (calls) => {
      assert.deepEqual(await readCopyPlan("s", "p", source, null, "t"), { ok: true, body: plan });
      await readCopyPlan("s", "p", source, false, "t");
      await readFillPlan("s", "p", pair, "t");
      assert.deepEqual(
        calls.map((call) => [call.url, call.init?.method]),
        [
          [`${at}/copies?agent_id=cav+a&time_us=5&added_by=e3`, undefined],
          [`${at}/copies?agent_id=cav+a&time_us=5&added_by=e3&keep_track_id=false`, undefined],
          [`${at}/fills?agent_id=cav+a&track_id=7%268&start_us=0&end_us=400000`, undefined],
        ],
      );
    },
  );
  await withAnswer(
    async () => new Response(JSON.stringify(HISTORY), { status: 200 }),
    async (calls) => {
      const copies = { ...source, agents: ["b"], keep_track_id: true };
      await appendPlan("s", "p", { copies }, "seen by both", 4, "t");
      await appendPlan("s", "p", { fills: pair }, " ", 5, "t");
      assert.deepEqual(
        calls.map((call) => [call.url, call.init?.method, JSON.parse(String(call.init?.body))]),
        [
          [`${at}/copies`, "POST", { expected_entries: 4, ...copies, note: "seen by both" }],
          [`${at}/fills`, "POST", { expected_entries: 5, ...pair }],
        ],
      );
    },
  );
});

test("a 409 keeps its status and the server's reason, so the panel can read the patch again", async () => {
  const detail = "patch review-1 changed after it was read: its log has 2 entries, and this change was made for a log of 1.";
  await withAnswer(
    async () => new Response(JSON.stringify({ detail }), { status: 409 }),
    async () => {
      assert.deepEqual(await appendStep("s", "review-1", "undo", 1, ""), { ok: false, status: 409, message: detail });
    },
  );
});

test("an unreachable server and an incomplete answer say what to do", async () => {
  await withAnswer(
    () => Promise.reject(new TypeError("Failed to fetch")),
    async () => {
      const answer = await listPatches("s", "");
      assert.equal(answer.ok, false);
      assert.equal(!answer.ok && answer.status, 0);
      assert.match(!answer.ok ? answer.message : "", /could not reach the app's server \(Failed to fetch\)\. Check that Coperceive/);
    },
  );
  await withAnswer(
    async () => new Response(JSON.stringify({ patches: "none" }), { status: 200 }),
    async () => {
      const answer = await listPatches("s", "");
      assert.match(!answer.ok ? answer.message : "", /incomplete\. Reload the viewer/);
    },
  );
});

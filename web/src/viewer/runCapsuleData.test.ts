// SPDX-License-Identifier: Apache-2.0
/**
 * The run's capsule in the viewer's predictions panel: the route's body, and what the
 * panel shows for each answer. The capsule is synthetic; no name, hash or score in it
 * comes from a real run.
 */
import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";
import { capsuleSummary } from "../desktop/capsule.ts";
import {
  capsuleOrigin,
  capsulePath,
  documentWords,
  isRunCapsule,
  missingWords,
  type CapsuleLoad,
  type RunCapsuleBody,
} from "./runCapsuleData.ts";

const dom = new JSDOM("<!doctype html><html><body></body></html>");
const globals = globalThis as unknown as Record<string, unknown>;
globals.window = dom.window;
globals.document = dom.window.document;
globals.Element = dom.window.Element;
globals.HTMLElement = dom.window.HTMLElement;

const { createElement } = await import("react");
const { renderToStaticMarkup } = await import("react-dom/server");
const { RunCapsuleView } = await import("./RunCapsule.tsx");

const HEX = (digit: string, length = 64) => digit.repeat(length);

function capsule(): Record<string, unknown> {
  return {
    schema: "coperceive-repro-card",
    schema_version: 2,
    id: "card-0123456789ab",
    coperceive: { version: "0.2.0", git_commit: HEX("a", 40) },
    metrics: { source: "coperceive eval run", authoritative: true },
    predictions_sha256: null,
    experiment: {
      dataset: { id: "synthetic-town", version: "1" },
      split: { name: "test", scene_count: 2, listing_sha256: HEX("c") },
      model: { plugin: "synthetic-plugin", plugin_version: "1.0.0", key: "fusion-a" },
      checkpoint: { file_name: "fusion-a.pth", sha256: HEX("f"), size_bytes: 2048 },
      eval: { preset: { id: "preset-a", sha256: HEX("2") }, protocol: "default" },
      fault: null,
      seeds: { fault: null },
    },
    run: {
      run_id: "fusion-run",
      status: "complete",
      counts: { scenes: 2, frames_run: 40 },
      scheduler: { kind: "slurm", job_id: "1000001" },
      hardware: { gpu: "Example GPU" },
      code: { plugin_commit: HEX("b", 40) },
      outputs: { boxes: [{ scene_id: "scene_a" }, { scene_id: "scene_b" }] },
    },
    job: null,
    results: {
      summary: {
        criterion: "iou_bev",
        run_status: "complete",
        scenes_evaluated: 2,
        rows: [{ agent_id: null, source: null, scores: [{ threshold: 0.5, map_all: 0.71 }] }],
      },
    },
    unknown: ["job", "run.started_utc"],
  };
}

function body(fields: Partial<RunCapsuleBody>): RunCapsuleBody {
  return {
    run_id: "fusion-run",
    state: "present",
    source: "run",
    schema_version: 2,
    sha256: HEX("9"),
    size_bytes: 1234,
    capsule: capsule(),
    problem: null,
    command: null,
    missing_reason: null,
    ...fields,
  };
}

function view(load: CapsuleLoad): HTMLElement {
  const markup = renderToStaticMarkup(createElement(RunCapsuleView, { load, onRetry: () => undefined }));
  const host = dom.window.document.createElement("div");
  host.innerHTML = markup;
  return host;
}

function texts(host: HTMLElement, selector: string): string[] {
  return Array.from(host.querySelectorAll(selector), (node) => node.textContent ?? "");
}

test("the route's path quotes any run id", () => {
  assert.equal(capsulePath("fusion-run"), "/api/predictions/fusion-run/capsule");
  assert.equal(capsulePath("it's $HOME `x` è/?#"), "/api/predictions/it's%20%24HOME%20%60x%60%20%C3%A8%2F%3F%23/capsule");
});

test("a body of each state is accepted and an incomplete one is not", () => {
  assert.ok(isRunCapsule(body({})));
  assert.ok(
    isRunCapsule(
      body({ state: "missing", capsule: null, sha256: null, command: "coperceive repro export x", missing_reason: "job_spec" }),
    ),
  );
  for (const reason of ["no_job_spec", "no_provenance", "bundle"] as const) {
    assert.ok(isRunCapsule(body({ state: "missing", capsule: null, command: "c", missing_reason: reason })), reason);
  }
  assert.equal(isRunCapsule(body({ state: "missing", capsule: null, command: "c" })), false, "missing needs its reason");
  assert.equal(isRunCapsule(body({ state: "missing", capsule: null, missing_reason: "job_spec" })), false, "and its command");
  assert.equal(isRunCapsule({ ...body({}), missing_reason: "other" }), false);
  assert.equal(isRunCapsule({ ...body({}), missing_reason: undefined }), false);
  assert.ok(isRunCapsule(body({ state: "refused", capsule: null, sha256: null, problem: "p" })));
  assert.ok(isRunCapsule(body({ source: "bundle" })));
  assert.equal(isRunCapsule(body({ capsule: null })), false, "present needs the document");
  assert.equal(isRunCapsule({ ...body({}), state: "maybe" }), false);
  assert.equal(isRunCapsule({ ...body({}), source: "elsewhere" }), false);
  assert.equal(isRunCapsule({ ...body({}), problem: 3 }), false);
  assert.equal(isRunCapsule({ ...body({}), capsule: [1] }), false);
  assert.equal(isRunCapsule(null), false);
  assert.equal(isRunCapsule([]), false);
});

test("a capsule is shown with the same summary as Show capsule, and where it was read", () => {
  const host = view({ state: "answer", body: body({}) });
  const summary = capsuleSummary(capsule());
  assert.deepEqual(texts(host, "h4"), [
    ...summary.sections.map((section) => section.title),
    "Not recorded, and left blank in the file",
  ]);
  assert.deepEqual(texts(host, "li"), [...summary.sections.flatMap((section) => section.lines), ...summary.unknown]);
  const text = host.textContent ?? "";
  assert.ok(text.includes(summary.rerun), text);
  assert.ok(text.includes("Model fusion-a of the synthetic-plugin plugin, version 1.0.0."), text);
  assert.ok(text.includes("Mean AP over all classes and outputs: 0.710 at BEV IoU 0.5."), text);
  assert.ok(text.includes(`From capsule.json in the run's folder, sha256 ${HEX("9").slice(0, 12)}.`), text);
  assert.ok(text.includes("The scores shown are the file's own and are not compared with the run's current scores"), text);
  assert.ok(text.includes("It holds no data, weights, paths or account names."), text);
  assert.equal(host.querySelectorAll('[role="alert"]').length, 0);
});

test("a bundle's version 1 card is shown as a repro card, and says where it was read", () => {
  const card = { schema: "coperceive-repro-card", schema_version: 1, dataset: { id: "synthetic-town" }, unknown: [] };
  const answer = body({ source: "bundle", schema_version: 1, capsule: card });
  assert.equal(
    capsuleOrigin(answer),
    `From the bundle's repro card (repro/card.json, sha256 ${HEX("9").slice(0, 12)}). The scores shown are the card's own, for the run the sender exported.`,
  );
  const host = view({ state: "answer", body: answer });
  const text = host.textContent ?? "";
  assert.ok(text.includes("This is a version 1 repro card: it describes the run, and the bundle was exported without its capsule."), text);
  assert.deepEqual(texts(host, "h4"), capsuleSummary(card).sections.map((section) => section.title));
  assert.ok(text.includes(capsuleSummary(card).rerun), text);
});

test("a version 1 card from the run's own folder is not said to come from a bundle", () => {
  const card = { schema: "coperceive-repro-card", schema_version: 1, dataset: { id: "synthetic-town" }, unknown: [] };
  const answer = body({ source: "run", schema_version: 1, capsule: card });
  const host = view({ state: "answer", body: answer });
  const text = host.textContent ?? "";
  assert.ok(text.includes("This is a version 1 repro card: it describes the run but holds no job."), text);
  assert.equal(text.includes("bundle"), false, text);
  assert.ok(text.includes(`From capsule.json in the run's folder, sha256 ${HEX("9").slice(0, 12)}.`), text);
  assert.equal(documentWords(answer, 2), documentWords(body({ source: "bundle" }), 2), "a capsule is described alike");
});

const MISSING: ReadonlyArray<{ reason: RunCapsuleBody["missing_reason"]; command: string; says: string[]; not: string[] }> = [
  {
    reason: "job_spec",
    command: "coperceive repro export fusion-run --capsule --root SCENES --predictions PREDICTIONS --out PREDICTIONS/fusion-run/capsule.json",
    says: ["This run has no capsule. To make one, run this command where the run's files are:"],
    not: ["--allow-no-job-spec", "version 1"],
  },
  {
    reason: "no_job_spec",
    command:
      "coperceive repro export fusion-run --capsule --root SCENES --predictions PREDICTIONS --allow-no-job-spec --out PREDICTIONS/fusion-run/capsule.json",
    says: ["no job spec where planning writes one", "Its capsule can describe the run but not its job.", "pass --job-spec with its path"],
    not: ["version 1"],
  },
  {
    reason: "no_provenance",
    command: "coperceive repro export fusion-run --root SCENES --predictions PREDICTIONS --out PREDICTIONS/fusion-run/capsule.json",
    says: ["it cannot have one", "not made by coperceive model run", "A version 1 repro card describes it instead."],
    not: ["--allow-no-job-spec"],
  },
];

for (const { reason, command, says, not } of MISSING) {
  test(`a run without a capsule (${reason}) says so and shows the command that makes one, not an error`, () => {
    const answer = body({ state: "missing", capsule: null, sha256: null, size_bytes: null, schema_version: null, command, missing_reason: reason });
    assert.ok(isRunCapsule(answer));
    const host = view({ state: "answer", body: answer });
    assert.deepEqual(texts(host, "pre code"), [command]);
    const text = host.textContent ?? "";
    const words = missingWords(answer);
    assert.ok(text.startsWith(words.lead), text);
    assert.ok(text.includes("SCENES is the folder of scenes this viewer shows"), text);
    const prose = `${words.lead} ${words.help}`;
    for (const phrase of says) assert.ok(prose.includes(phrase), `${reason}: ${phrase}`);
    for (const phrase of not) assert.equal(prose.includes(phrase), false, `${reason}: ${phrase}`);
    assert.equal(host.querySelectorAll('[role="alert"]').length, 0, "a missing capsule is not an error");
  });
}

test("an opened bundle without a card names the sender's export, with or without a capsule", () => {
  const missing = { state: "missing", capsule: null, sha256: null, size_bytes: null, schema_version: null } as const;
  const sender = view({
    state: "answer",
    body: body({ ...missing, source: "bundle", missing_reason: "bundle", command: "coperceive bundle export x --capsule" }),
  });
  const text = sender.textContent ?? "";
  assert.ok(text.startsWith("This bundle carries no repro card for the run. Whoever sent it can export it again with the run's capsule:"), text);
  assert.ok(text.includes("leave out --capsule and the bundle carries a version 1 repro card"), text);
  const plain = view({
    state: "answer",
    body: body({ ...missing, source: "bundle", missing_reason: "no_provenance", command: "coperceive bundle export x" }),
  });
  assert.ok((plain.textContent ?? "").includes("cannot have a capsule"), plain.textContent ?? "");
  assert.equal(plain.querySelectorAll('[role="alert"]').length, 0);
});

test("a refused file and a failed request are alerts in words, the failure with Try again", () => {
  const problem = "capsule.json in the run folder is a link. The viewer reads only a file that is itself there.";
  const refused = view({ state: "answer", body: body({ state: "refused", capsule: null, sha256: null, problem }) });
  assert.deepEqual(texts(refused, '[role="alert"]'), [`The capsule cannot be shown. ${problem}`]);
  assert.equal(refused.querySelectorAll("li").length, 0, "nothing of the file is shown");

  const failed = view({ state: "error", message: "no predictions root" });
  assert.deepEqual(texts(failed, '[role="alert"] p'), ["Could not read the run's capsule: no predictions root"]);
  assert.deepEqual(texts(failed, "button"), ["Try again"]);

  const loading = view({ state: "loading" });
  assert.deepEqual(texts(loading, '[role="status"]'), ["Reading the run's capsule…"]);
});

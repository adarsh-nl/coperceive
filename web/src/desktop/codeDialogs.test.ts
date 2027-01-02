// SPDX-License-Identifier: Apache-2.0
/**
 * The two dialogs that submit a saved job again, "Submit this rerun?" of a capsule and "Submit
 * this plan again?" of the run history: when the script runs a registered model codebase, each
 * names the commit, the package, the interpreter and both trust settings, as the desktop shell
 * returned them with the script. The other two dialogs are in the tests of New evaluation and
 * New experiment. Both components are rendered in jsdom and every desktop command is answered
 * here. Names and paths are made up.
 */
import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "http://127.0.0.1/",
  pretendToBeVisual: true,
});
const globals = globalThis as unknown as Record<string, unknown>;
globals.window = dom.window;
globals.document = dom.window.document;
globals.localStorage = dom.window.localStorage;
Object.defineProperty(globals, "navigator", { value: dom.window.navigator, configurable: true });
globals.HTMLElement = dom.window.HTMLElement;
globals.Node = dom.window.Node;
globals.Event = dom.window.Event;
globals.CustomEvent = dom.window.CustomEvent;
globals.MouseEvent = dom.window.MouseEvent;
globals.KeyboardEvent = dom.window.KeyboardEvent;
globals.getComputedStyle = dom.window.getComputedStyle;
globals.requestAnimationFrame = (callback: FrameRequestCallback) => dom.window.setTimeout(() => callback(0), 0);
globals.cancelAnimationFrame = (handle: number) => dom.window.clearTimeout(handle);
globals.IS_REACT_ACT_ENVIRONMENT = true;

const React = await import("react");
const { act } = React;
const { createRoot } = await import("react-dom/client");
const { default: CapsuleRerunPanel } = await import("./CapsuleRerunPanel.tsx");
const { default: RunHistory } = await import("./RunHistory.tsx");
const { emptyProfile } = await import("./hpc.ts");
import type { ServerEntry } from "./hpc.ts";
import type { CapsuleImport, CapsuleRerun, LiveJob } from "./local.ts";
import type { CodeFacts, RunHistoryEntry, SubmissionPreview } from "./runPlan.ts";

const COMMIT = "0123456789abcdef0123456789abcdef01234567";
const CODE_URL = "https://github.com/example-lab/example-model.git";
const SCRIPT = "#!/bin/bash\n#SBATCH --job-name=coperceive-run-plan-9\n";

const server = {
  id: "server-1",
  schema_version: 1,
  profile: { ...emptyProfile("Cluster A"), results_root: "/data/results", scheduler: "slurm" },
  discovered: null,
  ssh: null,
} as ServerEntry;

const facts: CodeFacts = {
  url: CODE_URL,
  commit: COMMIT,
  package: "example_pkg",
  folder: `/data/results/coperceive-models/github.com/example-lab/example-model/${COMMIT}`,
  build: false,
  interpreter: "given",
  plugin_python: "/opt/envs/model/bin/python",
  allow_partial_weights: false,
  trust_checkpoint_pickle: true,
};
const preview: SubmissionPreview = {
  plan_id: "plan-9",
  job_name: "coperceive-run-plan-9",
  partition: "gpu-a",
  walltime: "00:20:00",
  cpus_per_task: 4,
  gres: "",
  script: SCRIPT,
  preview_hash: "hash-of-render-9",
};
// What the shell returns with the script: the code it runs, or none for the plugin's own.
let code: CodeFacts | null = facts;

const entry: RunHistoryEntry = {
  job_id: "1002",
  plan_id: "plan-9",
  state: "failed",
  active: false,
  elapsed: "00:03:00",
  time_limit: "00:20:00",
  partition: "gpu-a",
  started: null,
  ended: null,
  plan_available: true,
};
const imported: CapsuleImport = {
  path: "/home/tester/capsule.json",
  text: JSON.stringify({ schema_version: 2 }),
  rerun: { capsule_id: "abc", rerun_of: "plan-1", plugin: "opencood", model: "example", bindings: [] },
};

// A job of the run that was submitted after the list on the page was read.
const liveJob: LiveJob = { job_id: "1003", job_name: "coperceive-run-plan-9", state: "pending" };
const calls: string[] = [];
const questions: unknown[] = [];
/** What the last dialog said about a job of the same run, once the scheduler had answered. */
let saidOfSameRun = "";
(dom.window as unknown as { __TAURI_INTERNALS__: unknown }).__TAURI_INTERNALS__ = {
  invoke: async (command: string, args?: unknown) => {
    calls.push(command);
    const rendered = code ? { ...preview, code } : preview;
    switch (command) {
      case "list_server_profiles":
        return [server];
      case "list_run_history":
        return [entry];
      case "pick_capsule_file":
        return imported.path;
      case "import_capsule":
        return imported;
      case "plan_capsule_rerun": {
        const options = { walltime: "", cpus_per_task: null, account: null, qos: null };
        const planned: CapsuleRerun = {
          capsule_id: "abc",
          rerun_of: "plan-1",
          plan_id: "plan-9",
          options,
          preview: rendered,
          notes: [],
        };
        return planned;
      }
      case "preview_submission":
        return rendered;
      case "jobs_of_same_run":
        questions.push(args);
        return [liveJob];
      default:
        throw new Error(`unexpected command ${command}`);
    }
  },
};

function buttons(label: string): HTMLButtonElement[] {
  return Array.from(document.querySelectorAll("button")).filter((item) => item.textContent === label);
}

const dialog = () => document.querySelector<HTMLElement>('[role="alertdialog"]');

async function until(what: string, ready: () => boolean): Promise<void> {
  for (let waited = 0; waited < 3000; waited += 10) {
    if (ready()) return;
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
  }
  assert.fail(`timed out waiting for ${what}`);
}

async function press(label: string): Promise<void> {
  await until(`one usable button labelled ${label}`, () => {
    const found = buttons(label);
    return found.length === 1 && !found[0].disabled;
  });
  await act(async () => {
    buttons(label)[0].click();
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

/** The lines of the dialog that the buttons of `screen`, pressed in turn, open. */
async function dialogLines(screen: React.ReactElement, title: string, presses: string[]): Promise<string[]> {
  calls.length = 0;
  questions.length = 0;
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  await act(async () => {
    root.render(screen);
  });
  try {
    for (const label of presses) await press(label);
    await until("the dialog", () => dialog() !== null);
    const shown = dialog();
    assert.ok(shown?.textContent?.includes(title), title);
    assert.equal(shown.querySelector("pre")?.textContent, SCRIPT);
    assert.equal(document.activeElement?.textContent, "Cancel");
    await until("a usable confirm button", () => buttons("Submit job")[0]?.disabled === false);
    saidOfSameRun = shown.querySelector(".c-confirm-same-run")?.textContent ?? "";
    assert.ok(!calls.includes("submit_run_plan"), "opening the dialog submits nothing");
    return Array.from(shown.querySelectorAll("li")).map((item) => item.textContent ?? "");
  } finally {
    await act(async () => {
      root.unmount();
    });
    host.remove();
  }
}

const capsulePanel = () =>
  React.createElement(CapsuleRerunPanel, {
    profileId: "server-1",
    serverName: "Cluster A",
    onSubmitted: () => undefined,
    onClose: () => undefined,
  });
const rerunLines = () =>
  dialogLines(capsulePanel(), "Submit this rerun?", ["Choose capsule…", "Plan the rerun", "Submit rerun…"]);
const againLines = () =>
  dialogLines(React.createElement(RunHistory), "Submit this plan again?", ["Re-run with same plan"]);

function assertCodeFacts(lines: string[]): void {
  assert.equal(
    lines[1],
    `Model code: ${CODE_URL} at commit ${COMMIT}. The job runs this repository's code under your account.`,
  );
  assert.equal(lines[2], "Package: example_pkg.");
  assert.equal(lines[3], "Interpreter: /opt/envs/model/bin/python, given for this run.");
  assert.match(lines[4], /^Compiled modules: not used/);
  assert.match(lines[5], /^Weights: strict/);
  assert.match(lines[6], /^Pickle: allowed \(trust_checkpoint_pickle=true\)/);
}

test.after(() => {
  dom.window.close();
});

test("the dialog of a capsule's rerun names the registered code and its trust settings", async () => {
  code = facts;
  assertCodeFacts(await rerunLines());
});

test("the dialog of Re-run with same plan names the registered code and its trust settings", async () => {
  code = facts;
  assertCodeFacts(await againLines());
});

test("both dialogs ask once for a job of the same run and name it, also when the list is older", async () => {
  for (const openDialog of [rerunLines, againLines]) {
    await openDialog();
    assert.deepEqual(questions, [{ profileId: "server-1", jobName: "coperceive-run-plan-9" }]);
    assert.match(saidOfSameRun, /^Job 1003 \(coperceive-run-plan-9\) of this same run is already queued on Cluster A\./);
  }
});

test("a rerun of the plugin's own code says nothing about registered code", async () => {
  code = null;
  for (const lines of [await rerunLines(), await againLines()]) {
    assert.ok(lines.length > 0);
    assert.ok(!lines.some((line) => /^(Model code|Pickle):/.test(line)), lines.join("\n"));
  }
});

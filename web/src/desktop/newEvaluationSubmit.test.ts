// SPDX-License-Identifier: Apache-2.0
/**
 * New evaluation: a model-run job is submitted only from the confirmation
 * dialog, and for the script that dialog showed.
 *
 * The panel is rendered in jsdom and every desktop command is answered here,
 * so each call and its arguments are on record. The backend refuses a
 * submission whose `confirmed` flag is false or whose preview hash is not the
 * hash of the script it renders again; these tests hold the page to sending
 * `confirmed: true` only on the dialog's confirm, with the hash that came with
 * the text on screen. Names, paths and script text are made up.
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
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
const { default: NewEvaluation } = await import("./NewEvaluation.tsx");
const { handOver } = await import("./evaluationHandover.ts");
const { emptyProfile } = await import("./hpc.ts");
const { emptyEnvironmentOverride, submissionSummary } = await import("./runPlan.ts");
import type { ServerEntry } from "./hpc.ts";
import type { LiveJob } from "./local.ts";
import type { CodeFacts, JobSubmitOutcome, PipelineEntry, RunPlan, RunPlanRequest, SubmissionPreview } from "./runPlan.ts";

const server: ServerEntry = {
  id: "server-1",
  schema_version: 1,
  profile: { ...emptyProfile("Cluster A"), results_root: "/data/results", scheduler: "slurm" },
  discovered: null,
  ssh: null,
} as ServerEntry;

const pipeline: PipelineEntry = {
  id: "contract-check",
  name: "contract-check",
  description: "A script with a typed argument schema.",
  source: "custom",
  spec: {
    name: "contract-check",
    script: "/data/code/pipelines/contract_pipeline.py",
    interpreter: ["/usr/bin/python3"],
    environment: emptyEnvironmentOverride(),
    arguments: [],
    output_contract: "coperceive-pipeline-1",
    description: "",
  },
  registration_path: "/data/code/pipelines/coperceive-pipeline.json",
  plugin_manifest: null,
};

const NO_ARTIFACT = { path: "", sha256: null, kind: "", real_path: null };

const checkedPlan: RunPlan = {
  schema: "coperceive-run-plan-1",
  id: "plan-1",
  created_unix: 1,
  profile_id: "server-1",
  profile_name: "Cluster A",
  pipeline: { id: "contract-check", name: "contract-check", version: "", source: "custom" },
  argv: ["/usr/bin/python3", "/data/code/pipelines/contract_pipeline.py", "--output-dir", "/data/results/runs/plan-1"],
  environment: emptyEnvironmentOverride(),
  environment_from_override: false,
  environment_note: "Environment from the server profile.",
  checkpoint: NO_ARTIFACT,
  split: NO_ARTIFACT,
  model: "",
  raw_root: NO_ARTIFACT,
  media_root: NO_ARTIFACT,
  ckpt_root: NO_ARTIFACT,
  model_options: [],
  eval_protocol: "default",
  evaluate: false,
  work_dir: "/data/results/runs/plan-1/work",
  staging_seconds: null,
  output_dir: "/data/results/runs/plan-1",
  scratch_dir: "/scratch/job",
  gres: null,
  time_estimate: "00:20:00",
  partition_max_time: null,
  checks: [{ name: "script", label: "Pipeline script", ok: true, detail: "found", hint: null, duration_ms: 1 }],
  contract_check_script: "#!/bin/bash\n",
  nothing_submitted: true,
  saved_path: null,
};

/** A different script and hash for every render, as a changed plan or option would give. */
function previewNumber(n: number): SubmissionPreview {
  return {
    plan_id: "plan-1",
    job_name: "coperceive-run-plan-1",
    partition: "gpu-a",
    walltime: "00:20:00",
    cpus_per_task: 4,
    gres: "",
    script: `#!/bin/bash\n#SBATCH --job-name=coperceive-run-plan-1\n# render ${n}\necho '<b>render ${n}</b>'\n`,
    preview_hash: `hash-of-render-${n}`,
  };
}

const COMMIT = "0123456789abcdef0123456789abcdef01234567";
const CODE_URL = "https://github.com/example-lab/example-model.git";
const CODE_FOLDER = `/data/results/coperceive-models/github.com/example-lab/example-model/${COMMIT}`;
const RECORDED = "/opt/envs/model/bin/python";
/** The registered code "Bring your own model" lists, cloned and built. */
const ownModel = {
  key: `github.com/example-lab/example-model/${COMMIT}`,
  url: CODE_URL,
  commit: COMMIT,
  package: "example_pkg",
  python: RECORDED,
  setup: "example_pkg/setup.py",
  state: "built",
  report: null,
  folder: CODE_FOLDER,
  cloneCommand: "clone",
  buildCommand: "build",
  problem: null,
  running: null,
};
/** What the desktop shell plans for it: the run line and the code it read on the server. */
const ownCodePlan: Partial<RunPlan> = {
  argv: ["model", "run", "--option", `code_dir=${CODE_FOLDER}`, "--option", "code_package=example_pkg", "--no-recorded-python"],
  plugin_python: "",
  code: { url: CODE_URL, commit: COMMIT, package: "example_pkg", folder: CODE_FOLDER, build: false, interpreter: "manifest" },
};
/**
 * What it returns with the job script. The plan file on the server was changed after the page
 * read it: the script is of that file, so the dialog must say this and not what the page holds.
 */
const ownCodeFacts: CodeFacts = {
  url: CODE_URL,
  commit: COMMIT,
  package: "example_pkg",
  folder: CODE_FOLDER,
  build: true,
  interpreter: "recorded",
  plugin_python: RECORDED,
  allow_partial_weights: false,
  trust_checkpoint_pickle: true,
};
/** An installed plugin whose model takes its code from a clone folder, and one that does not. */
const plugin: PipelineEntry = {
  ...pipeline,
  id: "opencood",
  name: "opencood",
  source: "builtin",
  registration_path: null,
  plugin_manifest: "/opt/plugins/opencood/model.yaml",
  builtin: {
    name: "opencood",
    manifest: "/opt/plugins/opencood/model.yaml",
    error: null,
    modules: [],
    models: {
      "vehicle-side": { gpu: true, raw_inputs: false, options: ["code_dir", "code_package", "code_build"] },
      plain: { gpu: true, raw_inputs: false, options: [] },
    },
  },
};
// What the cluster lists and what is planned for it: the custom pipeline unless a test says so.
let listed = pipeline;
let alsoListed: PipelineEntry[] = [];
let planned = checkedPlan;
let pythonSetting: string | null = null;
// While set, these commands wait for it: a choice can change before their answer is in.
let holdPlan: Promise<void> | null = null;
let holdPython: Promise<void> | null = null;

interface Call {
  command: string;
  args: Record<string, unknown>;
}
const calls: Call[] = [];
/** The job spec part of the next previews; none, as for a custom pipeline, by default. */
let jobSpec: Partial<SubmissionPreview> = {};
let renders = 0;
let submitAnswer: () => Promise<JobSubmitOutcome> = async () => {
  throw new Error("no submit answer set");
};
/** The scheduler's answer about a job of the same run; none is queued or running by default. */
const noLiveJob = async (): Promise<LiveJob[]> => [];
let sameRunAnswer = noLiveJob;

(dom.window as unknown as { __TAURI_INTERNALS__: unknown }).__TAURI_INTERNALS__ = {
  invoke: async (command: string, args: Record<string, unknown> = {}) => {
    calls.push({ command, args });
    switch (command) {
      case "list_server_profiles":
        return [server];
      case "get_plugin_python_setting":
        if (holdPython) await holdPython;
        return pythonSetting;
      case "list_pipeline_options":
        return [listed, ...alsoListed];
      case "list_eval_presets":
        return { presets: [], unavailable: null };
      case "model_code_list":
        return [ownModel];
      case "build_run_plan":
        if (holdPlan) await holdPlan;
        return planned;
      case "save_run_plan":
        return { ...planned, saved_path: "/data/results/plans/plan-1.json" };
      case "preview_submission": {
        renders += 1;
        // As the backend does, the preview names the node features the form asked for.
        const options = args.options as { constraint?: string | null } | undefined;
        const code = planned.code ? { code: ownCodeFacts } : {};
        return { ...previewNumber(renders), ...jobSpec, constraint: options?.constraint ?? null, ...code };
      }
      case "submit_run_plan":
        return await submitAnswer();
      case "jobs_of_same_run":
        return await sameRunAnswer();
      case "job_watch_status":
        return {
          job_id: "4242",
          plan_id: "plan-1",
          job_name: "coperceive-run-plan-1",
          state: "pending",
          queue_reason: "Priority",
          elapsed: null,
          time_left: null,
          node: null,
        };
      case "prediction_stream":
        return { offset: 0, size: 0, boxes: 0, sources: [], progress: null, idle: true, latest: null };
      default:
        throw new Error(`unexpected command ${command}`);
    }
  },
};

function submits(): Call[] {
  return calls.filter((call) => call.command === "submit_run_plan");
}

function buttons(label: string): HTMLButtonElement[] {
  return Array.from(document.querySelectorAll("button")).filter((button) => button.textContent === label);
}

function button(label: string): HTMLButtonElement {
  const found = buttons(label);
  assert.equal(found.length, 1, `one button labelled ${label}`);
  return found[0];
}

function dialog(): HTMLElement | null {
  return document.querySelector<HTMLElement>('[role="alertdialog"]');
}

async function until(what: string, ready: () => boolean): Promise<void> {
  for (let waited = 0; waited < 3000; waited += 10) {
    if (ready()) return;
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
  }
  assert.fail(`timed out waiting for ${what}`);
}

async function click(target: HTMLButtonElement, times = 1): Promise<void> {
  await act(async () => {
    for (let index = 0; index < times; index += 1) target.click();
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

const confirmButton = () =>
  Array.from(dialog()?.querySelectorAll("button") ?? []).find((item) => item.textContent === "Submit job");

/** Opens the dialog and waits for the answer about a job of the same run, which Confirm waits for. */
async function openDialog(): Promise<void> {
  await click(button("Submit job…"));
  await until("the answer about a job of the same run", () => confirmButton()?.disabled === false);
}

/** Mounts the panel and walks it to a rendered job script: check, save, generate. */
async function panelWithJobScript(): Promise<() => Promise<void>> {
  calls.length = 0;
  renders = 0;
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  await act(async () => {
    root.render(React.createElement(NewEvaluation));
  });
  await until("the Check plan button", () => buttons("Check plan").length === 1);
  await click(button("Check plan"));
  await until("the checked plan", () => !button("Save plan to cluster").disabled);
  await click(button("Save plan to cluster"));
  await until("the submit card", () => buttons("Generate submission script").length === 1);
  await click(button("Generate submission script"));
  await until("the job script", () => buttons("Submit job…").length === 1);
  return async () => {
    await act(async () => {
      root.unmount();
    });
    host.remove();
  };
}

test.after(() => {
  dom.window.close();
});

test("the job is submitted only from the dialog, with the hash of the script the dialog showed", async () => {
  submitAnswer = async () => ({ job_id: "4242", state: "pending", queue_reason: "Priority", plan_id: "plan-1" });
  const unmount = await panelWithJobScript();
  try {
    const first = previewNumber(1);
    assert.equal(document.querySelector('pre[aria-label="Submission job script"]')?.textContent, first.script);
    assert.equal(dialog(), null, "rendering the script opens no dialog");
    assert.deepEqual(submits(), [], "and submits nothing");
    assert.equal(
      Array.from(document.querySelectorAll('input[type="checkbox"]')).some((box) =>
        /confirm this submission/.test(box.parentElement?.textContent ?? ""),
      ),
      false,
      "the dialog is the confirmation; there is no second one in the page",
    );

    // Open the dialog: it shows that script, on that server, with the focus on Cancel.
    const opener = button("Submit job…");
    opener.focus();
    await click(opener);
    let shown = dialog();
    assert.ok(shown, "Submit job… opens the confirmation dialog");
    assert.equal(shown.querySelector("pre")?.textContent, first.script);
    assert.equal(shown.querySelector("b"), null, "markup in the script is text");
    assert.equal(
      document.getElementById(shown.getAttribute("aria-describedby") ?? "")?.textContent,
      "On Cluster A, this sends the script below to the scheduler as one batch job named coperceive-run-plan-1.",
    );
    assert.match(shown.textContent ?? "", /Partition gpu-a · walltime 00:20:00 · GPU: no GPU requested/);
    // The dialog shows the same line as the preview above the script: one helper writes both.
    assert.ok((shown.textContent ?? "").includes(submissionSummary(first)), "the dialog's line is the preview's summary line");
    assert.equal(document.activeElement?.textContent, "Cancel");
    assert.deepEqual(submits(), [], "opening the dialog submits nothing");

    // Esc: nothing is submitted and the focus is back on the button that opened it.
    await act(async () => {
      document.activeElement?.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }),
      );
    });
    assert.equal(dialog(), null);
    assert.deepEqual(submits(), []);
    assert.equal(document.activeElement, opener);

    // A new render gives a new script and a new hash; the dialog and the submission follow it.
    await click(button("Generate submission script"));
    const second = previewNumber(2);
    await until("the second render", () =>
      document.querySelector('pre[aria-label="Submission job script"]')?.textContent === second.script,
    );
    await openDialog();
    shown = dialog();
    assert.ok(shown);
    assert.equal(shown.querySelector("pre")?.textContent, second.script, "the dialog shows the current render");
    const confirm = Array.from(shown.querySelectorAll("button")).find((item) => item.textContent === "Submit job");
    assert.ok(confirm, "the confirm button names the action");
    await click(confirm, 2);
    await until("the dialog to close", () => dialog() === null);
    // The opener was disabled while the job was on its way; the focus still goes back to it.
    assert.equal(document.activeElement, button("Submit job…"), "the focus is back on the opener, not lost");

    assert.equal(submits().length, 1, "a double click submits one job");
    assert.deepEqual(submits()[0].args, {
      profileId: "server-1",
      planId: "plan-1",
      options: { walltime: "00:20:00", cpus_per_task: null, account: null, qos: null, gres: "", constraint: null },
      previewHash: second.preview_hash,
      confirmed: true,
    });
    const rendered = calls.filter((call) => call.command === "preview_submission").at(-1);
    assert.deepEqual(
      submits()[0].args.options,
      rendered?.args.options,
      "submitted with the options the script on screen was rendered with",
    );
    assert.match(document.body.textContent ?? "", /Submitted as job 4242/);
  } finally {
    await unmount();
  }
});

test("the dialog shows the job spec that is written with the job, as text, or why there is none", async () => {
  const note = "no plan-1.job.json written: this run uses <b>--repair</b>.";
  const cases: Partial<SubmissionPreview>[] = [
    {
      job_spec: '{\n  "run_id": "plan-1",\n  "model": "<b>m</b>"\n}\n',
      job_spec_path: "/data/results/runs/plan-1/.slurm/plan-1.job.json",
      job_spec_note: "The job spec leaves out --account.",
    },
    { job_spec: null, job_spec_path: null, job_spec_note: note },
    {},
  ];
  for (const given of cases) {
    jobSpec = given;
    const unmount = await panelWithJobScript();
    try {
      const page = document.body.textContent ?? "";
      assert.ok(page.includes(given.job_spec_note ?? ""), "the line is beside the script already");
      await openDialog();
      const shown = dialog();
      assert.ok(shown);
      const details = shown.querySelector('[aria-label="Details"]');
      const spec = details?.querySelector('pre[aria-label="Job spec"]')?.textContent ?? null;
      assert.equal(spec, given.job_spec ?? null);
      const words = details?.textContent ?? "";
      assert.equal(words.includes("the job spec below is written to"), Boolean(given.job_spec));
      assert.ok(words.includes(given.job_spec_path ?? ""));
      assert.ok(words.includes(given.job_spec_note ?? ""));
      assert.equal(shown.querySelector("b"), null, "markup in the spec or the note is text");
      const script = shown.querySelector(".c-confirm-text pre")?.textContent;
      assert.equal(script, previewNumber(1).script, "the script is still the text to confirm");
      assert.deepEqual(submits(), []);
    } finally {
      jobSpec = {};
      await unmount();
    }
  }
});

test("the run's own node features are on the dialog's line and in the confirmed submission", async () => {
  submitAnswer = async () => ({ job_id: "4242", state: "pending", queue_reason: "Priority", plan_id: "plan-1" });
  const unmount = await panelWithJobScript();
  try {
    await click(button("Advanced"));
    const field = document.querySelector<HTMLInputElement>("#submit-constraint");
    assert.ok(field, "the Node features field is under Advanced");
    const setter = Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")?.set;
    assert.ok(setter);
    await act(async () => {
      setter.call(field, "feata|featb");
      field.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    });
    assert.equal(buttons("Submit job…").length, 0, "the script rendered without the value is withdrawn");
    await click(button("Generate submission script"));
    await until("the job script for the new value", () => buttons("Submit job…").length === 1);
    await openDialog();
    const shown = dialog();
    assert.ok(shown, "Submit job… opens the confirmation dialog");
    assert.match(
      shown.textContent ?? "",
      /GPU: no GPU requested · node features: feata\|featb · coperceive-run-plan-1/,
    );
    assert.equal(document.activeElement?.textContent, "Cancel");
    const confirm = Array.from(shown.querySelectorAll("button")).find((item) => item.textContent === "Submit job");
    assert.ok(confirm, "the confirm button names the action");
    await click(confirm);
    await until("the dialog to close", () => dialog() === null);

    assert.equal(submits().length, 1);
    const rendered = calls.filter((call) => call.command === "preview_submission").at(-1);
    assert.deepEqual(
      submits()[0].args.options,
      { walltime: "00:20:00", cpus_per_task: null, account: null, qos: null, gres: "", constraint: "feata|featb" },
      "the node features go with the confirmed submission",
    );
    assert.deepEqual(submits()[0].args.options, rendered?.args.options, "as the script on screen was rendered");
    assert.equal(submits()[0].args.previewHash, previewNumber(2).preview_hash);
  } finally {
    await unmount();
  }
});

test("a checkpoint handed over from Training closes the plan here and says what becomes of its job", async () => {
  submitAnswer = async () => ({ job_id: "4242", state: "pending", queue_reason: "Priority", plan_id: "plan-1" });
  alsoListed = [plugin];
  const unmount = await panelWithJobScript();
  try {
    const wanted = {
      profileId: "server-1", plugin: "opencood", model: "plain", checkpoint: "/data/results/training-packages/train-1-ckpt-2.zip",
      pluginPython: "", source: "epoch 2 of training train-1", ownCode: false,
    };
    const note = () => document.querySelector('[aria-label="Checkpoint from a training"]')?.textContent ?? "";
    await openDialog();
    const confirm = Array.from(dialog()?.querySelectorAll("button") ?? []).find((item) => item.textContent === "Submit job");
    assert.ok(confirm, "the confirm button names the action");
    await click(confirm);
    await until("the watched job", () => /Submitted as job 4242/.test(document.body.textContent ?? ""));
    await act(async () => handOver("evaluation", wanted));
    await until("the form is filled in", () => note().includes("are filled in."));
    assert.doesNotMatch(document.body.textContent ?? "", /Submitted as job 4242/);
    assert.match(note(), /The plan that was open here is closed\. Its job 4242 is not affected and is in Run history; this page no longer watches it/);
    assert.equal(submits().length, 1, "nothing more was submitted");

    // Handed over again with no plan open: there is nothing to say about one.
    await act(async () => handOver("evaluation", wanted));
    await until("the form is filled in again", () => note().includes("are filled in."));
    assert.doesNotMatch(note(), /The plan that was open here/);
  } finally {
    alsoListed = [];
    await unmount();
  }
});

test("while the submission is on its way the dialog stays open and cannot submit again", async () => {
  let answer: (outcome: JobSubmitOutcome) => void = () => undefined;
  submitAnswer = () =>
    new Promise<JobSubmitOutcome>((resolve) => {
      answer = resolve;
    });
  const unmount = await panelWithJobScript();
  try {
    await openDialog();
    const shown = dialog();
    assert.ok(shown);
    const confirm = Array.from(shown.querySelectorAll("button")).find((item) => item.textContent === "Submit job");
    assert.ok(confirm);
    await click(confirm);
    await until("the submit call", () => submits().length === 1);
    assert.ok(dialog(), "the dialog waits for the scheduler's answer");
    const opener = buttons("Submitting…").filter((item) => !shown.contains(item));
    assert.equal(opener.length, 1, "the page's button shows that a submission is on its way");
    assert.equal(opener[0].disabled, true, "and cannot be used meanwhile");
    const busy = Array.from(shown.querySelectorAll("button")).filter((item) => item.textContent === "Submitting…");
    assert.equal(busy.length, 1);
    assert.equal(busy[0].disabled, true);
    await click(busy[0]);
    assert.equal(submits().length, 1);
    await act(async () => {
      answer({ job_id: "4243", state: "pending", queue_reason: null, plan_id: "plan-1" });
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    await until("the dialog to close", () => dialog() === null);
    assert.match(document.body.textContent ?? "", /Submitted as job 4243/);
    assert.equal(document.activeElement, button("Submit job…"), "the focus is back on the opener");
  } finally {
    await unmount();
  }
});

test("a refused submission keeps the dialog open with the reason, and Cancel leaves it in the page", async () => {
  const reason =
    "The rendered script changed since you reviewed it. Preview it again before submitting. Nothing was submitted.";
  submitAnswer = async () => {
    throw new Error(reason);
  };
  const unmount = await panelWithJobScript();
  try {
    await openDialog();
    const shown = dialog();
    assert.ok(shown);
    const confirm = Array.from(shown.querySelectorAll("button")).find((item) => item.textContent === "Submit job");
    assert.ok(confirm);
    await click(confirm);
    await until("the refusal", () => shown.querySelector('[role="alert"]') !== null);
    assert.equal(dialog(), shown, "the dialog stays open: the refusal is not missed behind it");
    assert.equal(
      shown.querySelector('[role="alert"]')?.textContent,
      `${reason} Nothing more runs from this dialog. Choose Cancel, then try again.`,
    );
    assert.equal(submits().length, 1);
    assert.equal(submits()[0].args.previewHash, previewNumber(1).preview_hash);
    assert.equal(confirm.disabled, true, "this dialog cannot submit again");
    await click(confirm);
    assert.equal(submits().length, 1);
    assert.equal(document.activeElement?.textContent, "Cancel", "the focus is on Cancel");
    assert.equal((document.activeElement as HTMLButtonElement).disabled, false);

    // Enter on Cancel closes the dialog; the reason stays in the page and the focus is on the opener.
    await act(async () => {
      document.activeElement?.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }),
      );
    });
    assert.equal(dialog(), null);
    assert.equal(document.activeElement, button("Submit job…"));
    assert.match(document.body.textContent ?? "", /The rendered script changed since you reviewed it\. Preview it again/);
    assert.doesNotMatch(document.body.textContent ?? "", /Submitted as job/);
    assert.equal(submits().length, 1, "closing the dialog submits nothing");

    // Trying again is a new dialog and a new confirmation.
    submitAnswer = async () => ({ job_id: "4244", state: "pending", queue_reason: null, plan_id: "plan-1" });
    await openDialog();
    const again = dialog();
    assert.ok(again && again !== shown);
    assert.equal(again.querySelector('[role="alert"]'), null, "the earlier refusal is not carried over");
    const confirmAgain = Array.from(again.querySelectorAll("button")).find((item) => item.textContent === "Submit job");
    assert.ok(confirmAgain);
    await click(confirmAgain);
    await until("the dialog to close", () => dialog() === null);
    assert.equal(submits().length, 2);
    assert.match(document.body.textContent ?? "", /Submitted as job 4244/);
    assert.doesNotMatch(document.body.textContent ?? "", /The rendered script changed/, "the old reason is cleared");
  } finally {
    await unmount();
  }
});

const liveJob = (state: LiveJob["state"]): LiveJob => ({ job_id: "4242", job_name: "coperceive-run-plan-1", state });
const sameRunLine = () => dialog()?.querySelector(".c-confirm-same-run")?.textContent;
const questions = () => calls.filter((call) => call.command === "jobs_of_same_run").map((call) => call.args);
const QUESTION = { profileId: "server-1", jobName: "coperceive-run-plan-1" };

test("a second submission of the same plan names the job already queued and can still be sent", async () => {
  submitAnswer = async () => ({ job_id: "4242", state: "pending", queue_reason: "Priority", plan_id: "plan-1" });
  const unmount = await panelWithJobScript();
  try {
    await openDialog();
    assert.deepEqual(questions(), [QUESTION]);
    assert.equal(sameRunLine(), "", "no job of this run: nothing to say");
    await click(confirmButton()!);
    await until("the dialog to close", () => dialog() === null);

    sameRunAnswer = async () => [liveJob("pending")];
    await openDialog();
    assert.deepEqual(questions(), [QUESTION, QUESTION], "asked again at each opening");
    assert.equal(
      sameRunLine(),
      "Job 4242 (coperceive-run-plan-1) of this same run is already queued on Cluster A. " +
        "If you submit again, a second job writes into the same run folder. " +
        "Choose Cancel to keep the one job, or Submit job to submit a second one.",
    );
    assert.equal(document.activeElement?.textContent, "Cancel");
    assert.equal(submits().length, 1, "the answer submits nothing");
    await click(confirmButton()!);
    await until("the dialog to close", () => dialog() === null);
    assert.equal(submits().length, 2, "the user can go on");
  } finally {
    sameRunAnswer = noLiveJob;
    await unmount();
  }
});

test("when the scheduler does not answer the dialog says so and the job can still be submitted", async () => {
  submitAnswer = async () => ({ job_id: "4242", state: "pending", queue_reason: "Priority", plan_id: "plan-1" });
  sameRunAnswer = async () => {
    throw "The cluster did not answer within 10 seconds.";
  };
  const unmount = await panelWithJobScript();
  try {
    await openDialog();
    assert.match(sameRunLine() ?? "", /^The app could not find out whether a job of this run is already queued or running\. You can still submit\./);
    await click(confirmButton()!);
    await until("the dialog to close", () => dialog() === null);
    assert.equal(submits().length, 1);
    // The page knows the job it submitted from this script, and says so.
    await openDialog();
    assert.match(sameRunLine() ?? "", /^You submitted this run before as job 4242, and the app could not find out whether it has ended\./);
  } finally {
    sameRunAnswer = noLiveJob;
    await unmount();
  }
});

test("after a lost answer the reopened dialog asks again and names the job", async () => {
  const lost =
    "The cluster did not answer within 30 seconds, so the job may or may not have been submitted. Choose Cancel " +
    "if this confirmation is still open, wait a minute, then open it again: it names job coperceive-run-plan-1 " +
    "if that job is queued or running.";
  submitAnswer = async () => {
    throw lost;
  };
  const unmount = await panelWithJobScript();
  try {
    await openDialog();
    await click(confirmButton()!);
    await until("the message", () => dialog()?.querySelector('[role="alert"]') !== null);
    assert.equal(
      dialog()?.querySelector('[role="alert"]')?.textContent,
      `${lost} Nothing more runs from this dialog.`,
      "no advice to try again beside it",
    );
    await click(document.activeElement as HTMLButtonElement);
    assert.equal(dialog(), null);
    sameRunAnswer = async () => [liveJob("running")];
    await openDialog();
    assert.match(sameRunLine() ?? "", /^Job 4242 \(coperceive-run-plan-1\) of this same run is already running on Cluster A\./);
    assert.equal(submits().length, 1);
  } finally {
    sameRunAnswer = noLiveJob;
    await unmount();
  }
});

test("a dialog whose page has lost its server submits nothing and says what to do", async () => {
  submitAnswer = async () => ({ job_id: "4245", state: "pending", queue_reason: null, plan_id: "plan-1" });
  const unmount = await panelWithJobScript();
  try {
    await openDialog();
    const shown = dialog();
    assert.ok(shown);
    // The page's server list is replaced by an empty one while the dialog is open (the
    // page's test-only seed event): the plan and the dialog stay, the server is gone.
    await act(async () => {
      dom.window.dispatchEvent(
        new dom.window.CustomEvent("coperceive-test-evaluation-seed", { detail: { profiles: [] } }),
      );
    });
    assert.equal(dialog(), shown, "the dialog is still open");
    const confirm = Array.from(shown.querySelectorAll("button")).find((item) => item.textContent === "Submit job");
    assert.ok(confirm);
    await click(confirm);
    await until("the message", () => shown.querySelector('[role="alert"]') !== null);
    const said =
      "Nothing was submitted: this page no longer holds the server or the saved plan this script was made for. " +
      "Check and save the plan again, then generate the script again.";
    assert.equal(
      shown.querySelector('[role="alert"]')?.textContent,
      `${said} Nothing more runs from this dialog. Choose Cancel, then try again.`,
    );
    assert.deepEqual(submits(), [], "no submit command was sent");
    assert.equal(document.activeElement?.textContent, "Cancel", "the focus is on Cancel");
    assert.equal(confirm.disabled, true);
    await click(document.activeElement as HTMLButtonElement);
    assert.equal(dialog(), null);
    assert.ok((document.body.textContent ?? "").includes(said), "the page keeps the message");
    assert.deepEqual(submits(), []);
  } finally {
    await unmount();
  }
});

/** Mounts the panel for the plugin whose model takes registered code. */
async function panelForOwnCode() {
  listed = plugin;
  planned = { ...checkedPlan, ...ownCodePlan };
  pythonSetting = "/opt/envs/default/bin/python";
  calls.length = 0;
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  await act(async () => {
    root.render(React.createElement(NewEvaluation));
  });
  await until("the panel's button", () => buttons("Bring your own model…").length === 1);
  return {
    type: async (selector: string, value: string) => {
      const field = document.querySelector<HTMLInputElement>(selector);
      assert.ok(field, selector);
      await act(async () => {
        Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")?.set?.call(field, value);
        field.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
      });
    },
    interpreter: () => document.querySelector<HTMLInputElement>("#plan-plugin-python")?.value,
    request: () => calls.filter((call) => call.command === "build_run_plan").at(-1)?.args.request as RunPlanRequest,
    unmount: async () => {
      listed = pipeline;
      planned = checkedPlan;
      pythonSetting = null;
      holdPlan = null;
      holdPython = null;
      await act(async () => {
        root.unmount();
      });
      host.remove();
    },
  };
}

test("a run of registered code: chosen by hand, checked on the server, and said in the dialog from its script", async () => {
  const { type, interpreter, request, unmount } = await panelForOwnCode();
  try {
    assert.deepEqual(calls.filter((call) => call.command === "model_code_list"), [], "closed, it asks nothing");
    await type("#plan-split", "/data/scenes");
    await click(button("Check plan"));
    await until("the first plan", () => calls.some((call) => call.command === "build_run_plan"));
    assert.equal(request().code, undefined, "no code unless the user chooses it");
    assert.equal(request().plugin_python, pythonSetting);

    await click(button("Bring your own model…"));
    await until("the registered code", () => buttons("Use this code").length === 1);
    await click(button("Use this code"));
    assert.equal(interpreter(), "", "the recorded interpreter runs it, not the server's default");
    assert.equal(button("Save plan to cluster").disabled, true, "the plan of the other code is gone");
    await click(button("Check plan"));
    await until("the plan", () => !button("Save plan to cluster").disabled);
    assert.deepEqual(request().code, {
      url: CODE_URL,
      commit: COMMIT,
      package: "example_pkg",
      python: RECORDED,
      build: false,
    });
    assert.equal(request().plugin_python, "");
    await click(button("Save plan to cluster"));
    await until("the submit card", () => buttons("Generate submission script").length === 1);
    const saved = calls.filter((call) => call.command === "save_run_plan").at(-1)?.args.request as RunPlanRequest;
    assert.deepEqual(saved, request(), "saved from the request that was checked");
    await click(button("Generate submission script"));
    await until("the job script", () => buttons("Submit job…").length === 1);
    await openDialog();
    const facts = Array.from(dialog()?.querySelectorAll("li") ?? []).map((item) => item.textContent ?? "");
    assert.equal(facts.length, 7);
    assert.ok(facts[1].startsWith(`Model code: ${CODE_URL} at commit ${COMMIT}.`), facts[1]);
    assert.equal(facts[3], `Interpreter: ${RECORDED}, recorded with the clone.`);
    // The page's plan has no compiled modules and no pickle trust; the file the job is made of
    // says yes to both, and that is what is shown.
    assert.match(facts[4], /^Compiled modules: used/);
    assert.match(facts[5], /^Weights: strict/);
    assert.match(facts[6], /^Pickle: allowed/);
    assert.equal(document.activeElement?.textContent, "Cancel");
    await click(document.activeElement as HTMLButtonElement);
    assert.deepEqual(submits(), []);

    // Another model that takes no registered code: the choice and its interpreter go with it.
    await type("#plan-model", "plain");
    await until("the panel to go", () => buttons("Bring your own model…").length === 0);
    assert.equal(interpreter(), pythonSetting);
    await click(button("Check plan"));
    await until("the plain plan", () => request().model === "plain");
    assert.equal(request().code, undefined);
  } finally {
    await unmount();
  }
});

test("a run of registered code can also save feature maps, and the page says when it has none", async () => {
  const { type, request, unmount } = await panelForOwnCode();
  const page = () => document.body.textContent ?? "";
  try {
    await type("#plan-split", "/data/scenes");
    assert.doesNotMatch(page(), /Registered code saves them only when/);
    await click(button("Bring your own model…"));
    await until("the registered code", () => buttons("Use this code").length === 1);
    await click(button("Use this code"));
    assert.match(page(), /do not change\. Registered code saves them only when its model class has the name of an OpenCOOD class/);
    await act(async () => {
      document.querySelector<HTMLInputElement>("#plan-capture-features")?.click();
    });
    await type("#plan-capture-budget", "64");
    await click(button("Check plan"));
    await until("the plan", () => !button("Save plan to cluster").disabled);
    assert.equal(request().code?.commit, COMMIT);
    assert.equal(request().capture_features, true);
    assert.equal(request().capture_max_bytes, 64 * 1024 * 1024);
    // The review has a row for each.
    assert.match(page(), /Feature mapsSaved, at most 64 MiB/);
    assert.ok(page().includes(`Model code${CODE_URL} at ${COMMIT}`));
  } finally {
    await unmount();
  }
});

test("a check that ends after other code was chosen does not bring its plan back", async () => {
  const { type, request, unmount } = await panelForOwnCode();
  try {
    await type("#plan-split", "/data/scenes");
    await click(button("Bring your own model…"));
    await until("the registered code", () => buttons("Use this code").length === 1);
    let release = () => {};
    holdPlan = new Promise<void>((resolve) => {
      release = resolve;
    });
    await click(button("Check plan"));
    await until("the check to be asked", () => calls.some((call) => call.command === "build_run_plan"));
    assert.equal(request().code, undefined, "the check on its way is of a run without the code");
    await click(button("Use this code"));
    holdPlan = null;
    release();
    await until("Check plan to be free again", () => buttons("Check plan").some((item) => !item.disabled));
    assert.equal(button("Save plan to cluster").disabled, true, "no plan of the earlier choice");
    assert.doesNotMatch(document.body.textContent ?? "", /Plan checked\. Nothing was submitted\./);

    // Checked again, the plan is the current choice's.
    await click(button("Check plan"));
    await until("the plan", () => !button("Save plan to cluster").disabled);
    assert.equal(request().code?.commit, COMMIT);
  } finally {
    await unmount();
  }
});

test("a server default that arrives after the code was chosen does not take the recorded interpreter's place", async () => {
  let release = () => {};
  holdPython = new Promise<void>((resolve) => {
    release = resolve;
  });
  const { type, interpreter, request, unmount } = await panelForOwnCode();
  try {
    await type("#plan-split", "/data/scenes");
    await click(button("Bring your own model…"));
    await until("the registered code", () => buttons("Use this code").length === 1);
    await click(button("Use this code"));
    await act(async () => {
      release();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    assert.equal(interpreter(), "", "still the interpreter recorded with the clone");
    await click(button("Check plan"));
    await until("the plan", () => !button("Save plan to cluster").disabled);
    assert.equal(request().plugin_python, "");
    // The default was kept for a run without the code.
    await click(button("Use this code"));
    assert.equal(interpreter(), pythonSetting);
  } finally {
    await unmount();
  }
});

test("the chosen code stays while the model's key is typed over", async () => {
  const { type, interpreter, request, unmount } = await panelForOwnCode();
  try {
    await type("#plan-split", "/data/scenes");
    await click(button("Bring your own model…"));
    await until("the registered code", () => buttons("Use this code").length === 1);
    await click(button("Use this code"));
    const key = document.querySelector<HTMLInputElement>("#plan-model")?.value ?? "";
    assert.equal(key, "vehicle-side");
    await type("#plan-model", "vehicle-sid");
    assert.equal(buttons("Use this code").length, 1, "the panel and its choice stay");
    await type("#plan-model", key);
    assert.equal(interpreter(), "");
    await click(button("Check plan"));
    await until("the plan", () => !button("Save plan to cluster").disabled);
    assert.equal(request().code?.commit, COMMIT);
  } finally {
    await unmount();
  }
});

test("the page's only submit call sits behind the dialog's confirm button", () => {
  const source = readFileSync(new URL("./NewEvaluation.tsx", import.meta.url), "utf8");
  assert.equal(source.match(/\bsubmitRunPlan\(/g)?.length, 1, "one call to the submit command");
  assert.deepEqual(
    source.match(/.*\bsubmitConfirmedPlan\(.*/g)?.map((line) => line.trim()),
    ["onConfirm={() => submitConfirmedPlan(confirming)}"],
    "reached only from the dialog's confirm",
  );
  // Layout of the source may change; what is held is which values meet.
  assert.match(
    source,
    /\bsubmitRunPlan\([^;]*?,\s*preview\.preview_hash,\s*true,?\s*\);/,
    "the hash sent belongs to the confirmed preview, with the confirmed flag",
  );
  assert.match(
    source,
    /command=\{\{\s*state:\s*"ready",\s*text:\s*confirming\.script,?\s*\}\}/,
    "the dialog shows that preview",
  );
  assert.ok(!source.includes("confirm this submission"), "the inline checkbox is gone");
});

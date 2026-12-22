// SPDX-License-Identifier: Apache-2.0
/**
 * The "Pose over time" section, rendered in jsdom: closed until asked for, four
 * charts that are sliders with a text alternative, keys and pointer that seek,
 * the missing-pose count, and "Load all poses" with progress, cancel and a
 * failure message. Synthetic poses; the frame cache is a stand-in that records
 * what it was asked for. (jsdom has no layout, so the plot's box is given.)
 */
import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";

const dom = new JSDOM('<!doctype html><html><body><div id="root"></div></body></html>', {
  url: "http://127.0.0.1/",
  pretendToBeVisual: true,
});
const globals = globalThis as unknown as Record<string, unknown>;
globals.window = dom.window;
globals.document = dom.window.document;
Object.defineProperty(globals, "navigator", { value: dom.window.navigator, configurable: true });
globals.HTMLElement = dom.window.HTMLElement;
globals.Node = dom.window.Node;
globals.Event = dom.window.Event;
globals.MouseEvent = dom.window.MouseEvent;
globals.KeyboardEvent = dom.window.KeyboardEvent;
globals.getComputedStyle = dom.window.getComputedStyle;
globals.IS_REACT_ACT_ENVIRONMENT = true;
// jsdom has no pointer capture and no layout: every plot is 200 px wide and starts at x = 100.
const elementProto = dom.window.HTMLElement.prototype as unknown as Record<string, unknown>;
elementProto.setPointerCapture = () => undefined;
elementProto.hasPointerCapture = () => true;
elementProto.getBoundingClientRect = () => ({ left: 100, top: 0, width: 200, height: 44, right: 300, bottom: 44, x: 100, y: 0 });

const React = await import("react");
const { act } = React;
const { createRoot } = await import("react-dom/client");
const { default: PoseInspector } = await import("./PoseInspector.tsx");
const { PoseLog } = await import("./viewGoals.ts");
import type { FrameCache, LoadOptions } from "./cache.ts";
import type { FrameDocument, Pose, SceneSummary } from "./types.ts";

const TIMES = [0, 100_000, 200_000, 300_000, 400_000, 500_000];
const SUMMARY: SceneSummary = {
  scene_id: "s",
  world_frame: "ENU",
  agents: [
    { agent_id: "1", agent_type: "vehicle", display_name: "Vehicle 1" },
    { agent_id: "9", agent_type: "uav", display_name: "Drone 1" },
  ],
  sensors: [],
  times_us: TIMES,
};

function pose(x: number, yawDeg: number): Pose {
  const half = (yawDeg * Math.PI) / 360;
  return { qw: Math.cos(half), qx: 0, qy: 0, qz: Math.sin(half), tx: x, ty: 0, tz: 0 };
}

/** Vehicle 1 has no pose at sample 2; Drone 1 has none at samples 0 and 1. */
function frame(item: number): FrameDocument {
  return {
    scene_id: "s",
    time_us: item * 100_000,
    agents: [
      { agent_id: "1", pose: item === 2 ? null : pose(item, item * 20) },
      { agent_id: "9", pose: item < 2 ? null : pose(item, 0) },
    ],
    boxes: [],
    frustums: [],
    point_sensors: [],
  };
}

type Call = {
  timeUs: number;
  options: LoadOptions | undefined;
  /** The frame arrives from the server: the cache tells the log, then resolves. */
  finish: () => void;
  /** The frame was still in the cache: it resolves and the log is not told. */
  hit: () => void;
  fail: (error: Error) => void;
};

/** Samples 0 to 3 are loaded; the cache stand-in records each request and lets the test end it. */
async function mount(first: SceneSummary | null = SUMMARY) {
  let summary = first;
  const log = new PoseLog();
  for (let item = 0; item <= 3; item += 1) log.record(frame(item));
  const calls: Call[] = [];
  const cache = {
    loadFrame: (_scene: string, timeUs: number, _token: string, options?: LoadOptions) =>
      new Promise<FrameDocument>((resolve, reject) => {
        const body = frame(timeUs / 100_000);
        calls.push({
          timeUs,
          options,
          finish: () => {
            log.record(body); // as the real cache does before it resolves
            resolve(body);
          },
          hit: () => resolve(body),
          fail: reject,
        });
      }),
  } as unknown as FrameCache;
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  const seeks: number[] = [];
  let index = 0;
  const draw = () =>
    root.render(
      React.createElement(PoseInspector, {
        summary,
        index,
        log,
        cache: { current: cache },
        token: "",
        onIndex: (next: number) => {
          seeks.push(next);
          index = next;
          draw();
        },
      }),
    );
  await act(async () => draw());
  const button = (name: string) =>
    Array.from(host.querySelectorAll("button")).find((item) => item.textContent?.trim() === name);
  const click = async (name: string) => {
    const target = button(name);
    assert.ok(target, `a "${name}" button`);
    await act(async () => target.click());
  };
  /** Longer than the charts' 100 ms update gate. */
  const redraw = () => act(async () => void (await new Promise((resolve) => setTimeout(resolve, 130))));
  const slider = (name: string) => {
    const found = host.querySelector(`[role=slider][aria-label="${name}"]`);
    assert.ok(found, `the ${name} chart`);
    return found as HTMLElement;
  };
  const text = (selector: string) => host.querySelector(selector)?.textContent?.replace(/\s+/g, " ").trim() ?? null;
  const unmount = async () => {
    await act(async () => root.unmount());
    host.remove();
  };
  /** The viewer moves to another scene, or (null) is between scenes while the next one loads. */
  const show = (next: SceneSummary | null) =>
    act(async () => {
      summary = next;
      draw();
    });
  return { host, log, calls, seeks, button, click, redraw, slider, text, show, unmount };
}

test("the section is closed until asked for, then shows four charts with their text alternatives", async () => {
  const view = await mount();
  try {
    assert.equal(view.host.querySelectorAll("[role=slider]").length, 0, "closed: no chart, no work");
    assert.equal(view.button("Show")?.getAttribute("aria-expanded"), "false");
    await view.click("Show");
    assert.equal(view.button("Hide")?.getAttribute("aria-expanded"), "true");
    const names = Array.from(view.host.querySelectorAll("[role=slider]")).map((item) => item.getAttribute("aria-label"));
    assert.deepEqual(names, ["Roll over time", "Pitch over time", "Yaw over time", "Speed over time"]);
    assert.equal(view.text("#pose-agent"), "Vehicle 1", "the agent chase follows is the default");
    const yaw = view.slider("Yaw over time");
    assert.equal(yaw.tabIndex, 0, "reachable with Tab");
    assert.deepEqual([yaw.getAttribute("aria-valuemin"), yaw.getAttribute("aria-valuenow"), yaw.getAttribute("aria-valuemax")], ["0", "0", "5"]);
    assert.equal(yaw.getAttribute("aria-valuetext"), "Yaw: now 0.0°. Minimum 0.0°, maximum 60.0°. At 0.0 s, sample 1 of 6.");
    assert.match(view.host.querySelector(".linechart-head")?.textContent ?? "", /^Rollnow 0\.0° · min 0\.0° · max 0\.0°$/);
    const pitchTip = view.host.querySelector('[title^="Pitch:"]')?.getAttribute("title") ?? "";
    assert.match(
      pitchTip,
      /y axis \(left\) after yaw and before roll, in degrees\. Positive pitch is nose down\./,
      "R2: unit, axis and sign",
    );
    assert.match(pitchTip, /R = Rz\(yaw\) · Ry\(pitch\) · Rx\(roll\): roll is applied first, then pitch, then yaw/, "R2: order");
    assert.match(pitchTip, /Body axes are x forward, y left, z up, right-handed/, "R2: axes");
    assert.doesNotMatch(view.host.querySelector('[title^="Speed:"]')?.getAttribute("title") ?? "Rz", /Rz/);
    assert.equal(view.text(".pose-missing"), "1 sample without a pose");
    assert.equal(view.text(".pose-loaded"), "Loaded 4 of 6 samples.");
    assert.match(view.text(".pose-legend") ?? "", /not loaded yet/);
    assert.equal(view.host.querySelectorAll(".linechart-shade").length, 4, "the unloaded tail is hatched on each chart");
    assert.match(view.text(".pose-help") ?? "", /R = Rz\(yaw\) · Ry\(pitch\) · Rx\(roll\)/);
    await view.click("Hide");
    assert.equal(view.host.querySelectorAll("[role=slider]").length, 0);
  } finally {
    await view.unmount();
  }
});

test("without a loaded scene (none open, or one still loading) the open section says so in words true of both", async () => {
  const view = await mount(null);
  try {
    await view.click("Show");
    assert.equal(view.text(".pose-card p"), "No scene is loaded yet. The charts appear once a scene has loaded.");
  } finally {
    await view.unmount();
  }
});

test("arrow keys step exactly one sample and do not reach the viewer's own key handler", async () => {
  const view = await mount();
  let reachedWindow = 0;
  const onWindowKey = () => {
    reachedWindow += 1;
  };
  dom.window.addEventListener("keydown", onWindowKey);
  try {
    await view.click("Show");
    const press = async (key: string) => {
      const event = new dom.window.KeyboardEvent("keydown", { key, bubbles: true, cancelable: true });
      await act(async () => void view.slider("Pitch over time").dispatchEvent(event));
      return event.defaultPrevented;
    };
    assert.equal(await press("ArrowRight"), true);
    assert.deepEqual(view.seeks, [1]);
    await press("ArrowRight");
    await press("ArrowRight");
    await press("ArrowLeft");
    assert.deepEqual(view.seeks, [1, 2, 3, 2], "one sample per key press");
    await press("End");
    await press("ArrowRight");
    assert.deepEqual(view.seeks.slice(4), [5, 5], "the last sample is the end, not a wrap to the first");
    await press("Home");
    await press("ArrowLeft");
    assert.deepEqual(view.seeks.slice(6), [0, 0]);
    assert.equal(reachedWindow, 0, "the viewer would otherwise step a second time");
    assert.equal(await press("l"), false, "other keys are left alone");
    assert.equal(reachedWindow, 1);
    await view.redraw();
    assert.equal(view.slider("Pitch over time").getAttribute("aria-valuenow"), "0");
  } finally {
    dom.window.removeEventListener("keydown", onWindowKey);
    await view.unmount();
  }
});

test("a click or drag on a chart seeks to the nearest sample, and the cursor and read-out follow", async () => {
  const view = await mount();
  try {
    await view.click("Show");
    const point = async (type: string, clientX: number) => {
      const event = new dom.window.MouseEvent(type, { clientX, button: 0, bubbles: true, cancelable: true });
      await act(async () => void view.slider("Speed over time").dispatchEvent(event));
    };
    await point("pointerdown", 224); // 62 % across 0 to 0.5 s is 0.31 s: sample 3 (0.3 s)
    assert.deepEqual(view.seeks, [3]);
    await point("pointermove", 300);
    await point("pointermove", 20);
    assert.deepEqual(view.seeks, [3, 5, 0], "a drag follows the pointer and stops at the ends");
    await point("pointerdown", 224);
    await view.redraw();
    const yaw = view.slider("Yaw over time");
    assert.equal(yaw.getAttribute("aria-valuenow"), "3");
    assert.equal(yaw.getAttribute("aria-valuetext"), "Yaw: now 60.0°. Minimum 0.0°, maximum 60.0°. At 0.3 s, sample 4 of 6.");
    assert.equal((yaw.querySelector(".linechart-cursor") as HTMLElement).style.left, "60%");
    assert.match(view.slider("Speed over time").getAttribute("aria-valuetext") ?? "", /^Speed: now 10\.0 m\/s\. /);
  } finally {
    await view.unmount();
  }
});

test("another agent can be chosen, and its own missing samples are counted", async () => {
  const view = await mount();
  try {
    await view.click("Show");
    await view.click("Vehicle 1");
    await view.click("Drone 1");
    assert.equal(view.text("#pose-agent"), "Drone 1");
    assert.equal(view.text(".pose-missing"), "2 samples without a pose");
    assert.match(view.slider("Yaw over time").getAttribute("aria-valuetext") ?? "", /^Yaw: no pose at this sample\. /);
  } finally {
    await view.unmount();
  }
});

test("T5: Load all poses asks only for the samples that are not loaded, shows progress, and ends", async () => {
  const view = await mount();
  try {
    await view.click("Show");
    await view.click("Load all poses");
    assert.deepEqual(view.calls.map((call) => call.timeUs), [400_000, 500_000]);
    assert.ok(view.calls.every((call) => call.options?.needed === false && call.options.signal instanceof AbortSignal));
    assert.equal(view.text(".pose-loaded"), "Loading poses: 4 of 6 samples.");
    const bar = view.host.querySelector("progress");
    assert.deepEqual([bar?.getAttribute("aria-label"), bar?.max, bar?.value], ["Poses loaded", 6, 4]);
    assert.ok(view.button("Cancel"));
    assert.equal(view.button("Load all poses"), undefined);
    await act(async () => view.calls[0]?.finish());
    await view.redraw();
    assert.equal(view.text(".pose-loaded"), "Loading poses: 5 of 6 samples.");
    await act(async () => view.calls[1]?.finish());
    await view.redraw();
    assert.equal(view.text(".pose-loaded"), "All 6 samples loaded.");
    assert.equal(view.button("Load all poses"), undefined, "nothing left to load");
    assert.equal(view.host.querySelector("progress"), null);
    assert.equal(view.host.querySelectorAll(".linechart-shade").length, 0);
    assert.doesNotMatch(view.text(".pose-legend") ?? "", /not loaded yet/);
    assert.equal(view.calls.length, 2, "no duplicate request");
  } finally {
    await view.unmount();
  }
});

test("T5: Cancel lets the requests go and offers Load all poses again", async () => {
  const view = await mount();
  try {
    await view.click("Show");
    await view.click("Load all poses");
    await act(async () => view.calls[0]?.finish());
    await view.click("Cancel");
    await view.redraw();
    assert.equal(view.calls[1]?.options?.signal?.aborted, true);
    assert.equal(view.text(".pose-loaded"), "Stopped. Loaded 5 of 6 samples.");
    assert.ok(view.button("Load all poses"));
    await view.click("Load all poses");
    assert.deepEqual(view.calls.map((call) => call.timeUs), [400_000, 500_000, 500_000], "only the one still missing");
  } finally {
    await view.unmount();
  }
});

test("a sample that cannot be loaded is reported with what to do", async () => {
  const view = await mount();
  try {
    await view.click("Show");
    await view.click("Load all poses");
    await act(async () => view.calls[0]?.fail(new Error("The scene file could not be read.")));
    await act(async () => view.calls[1]?.finish());
    await view.redraw();
    assert.equal(
      view.text("[role=alert]"),
      "Could not load 1 of 6 samples: The scene file could not be read. Check that the server is still running, " +
        "then choose Load all poses again.",
    );
    assert.equal(view.text(".pose-loaded"), "Loaded 5 of 6 samples.");
    assert.ok(view.button("Load all poses"));
  } finally {
    await view.unmount();
  }
});

test("a frame the cache still holds is charted, although the cache announces only the frames it fetches", async () => {
  const view = await mount();
  try {
    await view.click("Show");
    // A late frame of another scene empties the pose log; the cache still holds this scene's frames.
    await act(async () => view.log.record({ ...frame(0), scene_id: "other" }));
    await view.redraw();
    assert.equal(view.text(".pose-loaded"), "Loaded 0 of 6 samples.");
    await view.click("Load all poses");
    assert.deepEqual(view.calls.map((call) => call.timeUs), [0, 100_000, 200_000], "three at a time");
    await act(async () => view.calls[0]?.hit());
    await view.redraw();
    assert.equal(view.text(".pose-loaded"), "Loading poses: 1 of 6 samples.", "the count follows a cache hit");
    for (let item = 1; item < TIMES.length; item += 1) {
      await act(async () => view.calls[item]?.hit());
      await view.redraw();
    }
    assert.deepEqual(view.calls.map((call) => call.timeUs), TIMES, "each sample asked for once");
    assert.equal(view.text(".pose-loaded"), "All 6 samples loaded.");
    assert.equal(view.button("Load all poses"), undefined, "nothing left to load");
    assert.equal(view.host.querySelectorAll(".linechart-shade").length, 0);
    assert.equal(view.text(".pose-missing"), "1 sample without a pose");
  } finally {
    await view.unmount();
  }
});

test("closing the section or leaving the scene lets a running load go", async () => {
  type View = Awaited<ReturnType<typeof mount>>;
  const other: SceneSummary = { ...SUMMARY, scene_id: "t" };
  const ways: [how: string, leave: (view: View) => Promise<void>, after: (view: View) => void][] = [
    ["Hide", (view) => view.click("Hide"), (view) => assert.equal(view.host.querySelectorAll("[role=slider]").length, 0)],
    [
      "the next scene is still loading",
      (view) => view.show(null),
      (view) => assert.equal(view.text(".pose-card p"), "No scene is loaded yet. The charts appear once a scene has loaded."),
    ],
    [
      "another scene replaces this one",
      (view) => view.show(other),
      (view) => {
        assert.equal(view.text(".pose-loaded"), "Loaded 0 of 6 samples.", "the new scene starts from nothing");
        assert.ok(view.button("Load all poses"), "and its own run has not started");
        assert.equal(view.host.querySelector("progress"), null);
      },
    ],
  ];
  for (const [how, leave, after] of ways) {
    const view = await mount();
    try {
      await view.click("Show");
      await view.click("Load all poses");
      assert.deepEqual(view.calls.map((call) => call.options?.signal?.aborted), [false, false], how);
      await leave(view);
      assert.deepEqual(view.calls.map((call) => call.options?.signal?.aborted), [true, true], how);
      after(view);
      // A frame of the scene that was left still comes out of the cache: the run no longer records it.
      await act(async () => view.calls[0]?.hit());
      await view.redraw();
      assert.equal(view.log.loadedTimes("s").has(400_000), false, how);
      assert.equal(view.calls.length, 2, `${how}: nothing more is asked for`);
    } finally {
      await view.unmount();
    }
  }
});

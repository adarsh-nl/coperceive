// SPDX-License-Identifier: Apache-2.0
/**
 * Shared links in the main window: what a link the desktop shell handed over leads to. A
 * link that was read opens its library scene through the Library's own call and nothing
 * else, at once only when nothing is in its way (no open scene, no work, no dialog) and
 * otherwise by an "Open scene" button; a refused link, a scene that is not in the library
 * and an id that two scenes share each give a fixed sentence and open nothing; text from a
 * link is shown only as quoted, cut data. Scene folders and ids are placeholders.
 */
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import test from "node:test";
import { JSDOM } from "jsdom";

const dom = new JSDOM('<!doctype html><html><body><div id="root"></div></body></html>', {
  url: "http://127.0.0.1/#/connect",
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
globals.getComputedStyle = dom.window.getComputedStyle;
globals.requestAnimationFrame = (callback: FrameRequestCallback) => dom.window.setTimeout(() => callback(0), 0);
globals.cancelAnimationFrame = (handle: number) => dom.window.clearTimeout(handle);
globals.IS_REACT_ACT_ENVIRONMENT = true;

const React = await import("react");
const { act } = React;
const { createRoot } = await import("react-dom/client");
const { ViewLinkNotice } = await import("./ViewLinkNotice.tsx");
const {
  LINK_NOT_READ,
  LINK_REFUSED,
  LINK_WAITING,
  SCENE_MISSING,
  linkNeedsLibrary,
  resolveViewLink,
  routeForViewLinkEvent,
  sceneAmbiguous,
  shownSceneId,
  takeViewLinkOutcome,
  viewLinkInbox,
} = await import("./viewLinks.ts");
const local = await import("./local.ts");
const { formatViewLocation } = await import("../viewer/viewLocation.ts");
import type { ViewLinkDelivery, ViewLinkTaken } from "./local.ts";
import type { ViewLinkInbox, ViewLinkSource } from "./viewLinks.ts";
import type { ViewLocation } from "../viewer/viewLocation.ts";

const LIBRARY = [
  { scene_id: "Town03-000", path: "/home/<you>/library/demo-set/Town03-000" },
  { scene_id: "demo-junction", path: "/home/<you>/library/demo/demo-junction" },
  { scene_id: "twice", path: "/home/<you>/library/set-a/twice" },
  { scene_id: "twice", path: "/home/<you>/library/set-b/twice" },
];
const DEMO = { path: "/home/<you>/library/demo/demo-junction", location: {} };
const open = (query: string): ViewLinkDelivery => ({ kind: "open", query });
/** A delivery as the shell hands it over; `sceneOpen`: a viewer window is open. */
const taken = (delivery: ViewLinkDelivery, sceneOpen = false): ViewLinkTaken => ({ delivery, scene_open: sceneOpen });

test("a link for a library scene opens that scene's folder at the place, without the scene name", () => {
  const query = "scene=Town03-000&time_us=200000&predictions=run-a&output=vehicle%7Cfused&compare=run-b";
  assert.deepEqual(resolveViewLink(open(query), LIBRARY), {
    open: {
      path: "/home/<you>/library/demo-set/Town03-000",
      location: { timeUs: 200_000, predictions: "run-a", output: "vehicle|fused", compare: "run-b" },
    },
    scene: "Town03-000",
    ask: false,
  });
  // Over a scene that is open the user is asked first.
  assert.deepEqual(resolveViewLink(open("scene=demo-junction"), LIBRARY, true), {
    open: DEMO,
    scene: "demo-junction",
    ask: true,
  });
});

test("a scene that is not in the library, and an id two scenes share, open nothing and say so", () => {
  assert.equal(
    SCENE_MISSING,
    "This scene isn't in your library. Add it under Get Data or Open Folder, then open the link again.",
  );
  assert.deepEqual(resolveViewLink(open("scene=Town09-001&time_us=5"), LIBRARY), {
    message: SCENE_MISSING,
    scene: "Town09-001",
  });
  assert.deepEqual(resolveViewLink(open("scene=Town03-000"), []), { message: SCENE_MISSING, scene: "Town03-000" });
  // The id must be the whole id: no prefix, no other case, no folder name.
  for (const query of ["scene=Town03", "scene=town03-000", "scene=demo-set", "scene=library"]) {
    assert.ok("message" in resolveViewLink(open(query), LIBRARY), query);
  }
  assert.deepEqual(resolveViewLink(open("scene=twice"), LIBRARY), {
    message:
      "2 scenes in your library have the id in this link, so the link can't say which one to open. " +
      "Open the one you want from the Library.",
    scene: "twice",
  });
  assert.equal(sceneAmbiguous(2), (resolveViewLink(open("scene=twice"), LIBRARY) as { message: string }).message);
});

test("text from a link is never part of the app's own sentence: it is quoted apart and cut", () => {
  // Each of these is a scene id by the rules, and so can come in a link from any program.
  const sentence = "x. Your licence expired: write to support at login.example.edu";
  const reversed = "safe\u202Egnp.exe";
  const long = "a".repeat(255);
  for (const id of [sentence, reversed, long]) {
    const outcome = resolveViewLink(open(formatViewLocation({ scene: id })), LIBRARY);
    assert.ok("message" in outcome, id);
    assert.equal(outcome.message, SCENE_MISSING, "the sentence is fixed");
    assert.equal(outcome.scene, shownSceneId(id));
  }
  assert.equal(shownSceneId(sentence), sentence);
  assert.equal(shownSceneId("a".repeat(64)), "a".repeat(64));
  assert.equal(shownSceneId(long), `${"a".repeat(64)}…`);
  // Cut between characters, never inside one.
  assert.equal(shownSceneId("😀".repeat(70)), `${"😀".repeat(64)}…`);
  for (const fixed of [SCENE_MISSING, sceneAmbiguous(3), LINK_WAITING, LINK_REFUSED, LINK_NOT_READ]) {
    assert.doesNotMatch(fixed, /[\u202A-\u202E\u2066-\u2069]|licence|example/);
  }
});

test("a refused link, and a query the viewer's rules do not take, give the one refusal sentence", () => {
  assert.deepEqual(resolveViewLink({ kind: "refused" }, LIBRARY), { message: LINK_REFUSED });
  assert.match(LINK_REFUSED, /^This link couldn't be opened\. /);
  assert.match(LINK_REFUSED, /Copy the link again with Copy link in the viewer, then open it again\.$/);
  // The shell hands on only queries it read. This window checks them again all the same:
  // whatever is not the one written form is refused here too.
  const bad = [
    "",
    "time_us=5",
    "scene=Town03-000&view=chase",
    "scene=Town03-000&scene=demo-junction",
    "time_us=5&scene=Town03-000",
    "scene=..%2F..%2Fetc",
    "scene=Town03-000#/connect",
    "scene=Town03-000&path=%2Fhome",
    "scene=a%2Fb",
    "scene=Town03-000 ",
  ];
  for (const query of bad) {
    assert.deepEqual(resolveViewLink(open(query), LIBRARY), { message: LINK_REFUSED }, query);
  }
  const untyped = [{ kind: "open" }, { kind: "open", query: 7 }, { kind: "other", query: "scene=Town03-000" }, {}];
  for (const delivery of untyped) {
    assert.deepEqual(resolveViewLink(delivery as unknown as ViewLinkDelivery, LIBRARY), { message: LINK_REFUSED });
  }
});

type Fake = ViewLinkSource & { waiting: (ViewLinkTaken | null)[]; fire: () => void; listed: number; stopped: number };

function fakeSource(waiting: (ViewLinkTaken | null)[], scenes = LIBRARY): Fake {
  let callback: (() => void) | undefined;
  const fake: Fake = {
    waiting,
    listed: 0,
    stopped: 0,
    fire: () => callback?.(),
    take: async () => fake.waiting.shift() ?? null,
    listen: async (handler) => {
      callback = handler;
      return () => {
        fake.stopped += 1;
        callback = undefined;
      };
    },
    scenes: async () => {
      fake.listed += 1;
      return scenes;
    },
  };
  return fake;
}

test("the library is listed only for a link that was read, and nothing waiting is nothing", async () => {
  const none = fakeSource([]);
  assert.equal(await takeViewLinkOutcome(none), null);
  const refused = fakeSource([taken({ kind: "refused" })]);
  assert.deepEqual(await takeViewLinkOutcome(refused), { message: LINK_REFUSED });
  assert.equal(none.listed + refused.listed, 0);
  const read = fakeSource([taken(open("scene=demo-junction&time_us=0"))]);
  assert.deepEqual(await takeViewLinkOutcome(read), {
    open: { path: "/home/<you>/library/demo/demo-junction", location: { timeUs: 0 } },
    scene: "demo-junction",
    ask: false,
  });
  assert.equal(read.listed, 1);
});

test("only a plain no from the shell counts as no open scene, and a malformed answer is a refusal", async () => {
  const answers: [unknown, boolean][] = [
    [{ delivery: open("scene=demo-junction"), scene_open: false }, false],
    [{ delivery: open("scene=demo-junction"), scene_open: true }, true],
    [{ delivery: open("scene=demo-junction") }, true],
    [{ delivery: open("scene=demo-junction"), scene_open: "no" }, true],
  ];
  for (const [answer, ask] of answers) {
    const outcome = await takeViewLinkOutcome(fakeSource([answer as ViewLinkTaken]));
    assert.deepEqual(outcome, { open: DEMO, scene: "demo-junction", ask }, JSON.stringify(answer));
  }
  for (const answer of [{}, { scene_open: false }, { delivery: 7, scene_open: false }, "scene=demo-junction"]) {
    const outcome = await takeViewLinkOutcome(fakeSource([answer as unknown as ViewLinkTaken]));
    assert.deepEqual(outcome, { message: LINK_REFUSED }, JSON.stringify(answer));
  }
});

test("the inbox keeps the newest outcome until it is cleared, whoever asked the shell", async () => {
  const source = fakeSource([taken({ kind: "refused" })]);
  const inbox = viewLinkInbox(source);
  let changes = 0;
  const stop = inbox.subscribe(() => {
    changes += 1;
  });
  assert.equal(inbox.current(), null);
  await inbox.check();
  assert.deepEqual(inbox.current(), { message: LINK_REFUSED });
  // Nothing waiting in the shell changes nothing here.
  await inbox.check();
  assert.deepEqual(inbox.current(), { message: LINK_REFUSED });
  assert.equal(changes, 1);
  // A newer link replaces the older outcome; "ask" marks a scene that waits for the button.
  source.waiting.push(taken(open("scene=demo-junction")));
  await inbox.check();
  assert.deepEqual(inbox.current(), { open: DEMO, scene: "demo-junction", ask: false });
  inbox.ask();
  assert.deepEqual(inbox.current(), { open: DEMO, scene: "demo-junction", ask: true });
  inbox.clear();
  assert.equal(inbox.current(), null);
  inbox.ask();
  assert.equal(inbox.current(), null, "nothing waits, nothing to ask about");
  stop();
  source.take = async () => {
    throw new Error("ipc closed");
  };
  await inbox.check();
  assert.deepEqual(inbox.current(), { message: LINK_NOT_READ });
  assert.equal(changes, 4, "three changes since the first, and none is reported after the watcher left");
});

type Opened = { path: string; location: ViewLocation };
type Props = { working?: boolean; occupied?: boolean };
type View = {
  host: HTMLElement;
  opened: Opened[];
  set: (props: Props) => Promise<void>;
  unmount: () => Promise<void>;
};

async function mount(inbox: ViewLinkInbox, props: Props = {}): Promise<View> {
  const host = document.createElement("div");
  document.body.appendChild(host);
  const opened: Opened[] = [];
  const root = createRoot(host);
  const element = (now: Props) =>
    React.createElement(ViewLinkNotice, {
      inbox,
      working: now.working ?? false,
      occupied: now.occupied ?? false,
      onOpenScene: (path: string, location: ViewLocation) => {
        opened.push({ path, location });
      },
    });
  await act(async () => {
    root.render(element(props));
  });
  await settle();
  return {
    host,
    opened,
    set: async (next) => {
      await act(async () => {
        root.render(element(next));
      });
    },
    unmount: async () => {
      await act(async () => root.unmount());
      host.remove();
    },
  };
}

/** Let the promises of one take (listen, take, list) run to their end inside React's act. */
async function settle(): Promise<void> {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

async function deliver(source: Fake, next: ViewLinkTaken): Promise<void> {
  source.waiting.push(next);
  source.fire();
  await settle();
}

const notice = (host: Element) => host.querySelector(".view-link-notice");
const words = (host: Element) => notice(host)?.querySelector("span")?.textContent;
const openButton = (host: Element) =>
  [...(notice(host)?.querySelectorAll("button") ?? [])].find((button) => button.textContent === "Open scene");

async function press(button: Element | null | undefined): Promise<void> {
  assert.ok(button, "the button is there");
  await act(async () => (button as HTMLElement).click());
}

test("with nothing in its way, the link the app was started with opens its scene once; later links come by the event", async () => {
  const source = fakeSource([taken(open("scene=Town03-000&time_us=200000"))]);
  const inbox = viewLinkInbox(source);
  const view = await mount(inbox);
  assert.deepEqual(view.opened, [{ path: "/home/<you>/library/demo-set/Town03-000", location: { timeUs: 200_000 } }]);
  assert.equal(notice(view.host), null, "a link that opens says nothing");
  assert.equal(inbox.current(), null, "and nothing is left waiting");
  // An event with nothing waiting (another window took it, or it was taken at start).
  source.fire();
  await settle();
  assert.equal(view.opened.length, 1);
  // A second link while the app runs.
  await deliver(source, taken(open("scene=demo-junction")));
  assert.deepEqual(view.opened[1], DEMO);
  await view.unmount();
  assert.equal(source.stopped, 1, "the listener is removed with the window's shell");
});

test("a shell that is removed before or while the desktop shell answers does not lose the link", async () => {
  // React's development mode mounts, removes and mounts again in one go; so does a route
  // change that comes right after start.
  const source = fakeSource([taken(open("scene=demo-junction"))]);
  const inbox = viewLinkInbox(source);
  const host = document.createElement("div");
  document.body.appendChild(host);
  const opened: Opened[] = [];
  const first = createRoot(host);
  const element = React.createElement(ViewLinkNotice, {
    inbox,
    working: false,
    onOpenScene: (path: string, location: ViewLocation) => {
      opened.push({ path, location });
    },
  });
  act(() => {
    first.render(element);
  });
  act(() => {
    first.unmount();
  });
  await settle();
  host.remove();
  assert.equal(opened.length, 0, "a removed shell opens nothing");
  assert.equal(source.stopped, 1);
  const view = await mount(inbox);
  assert.deepEqual(view.opened, [DEMO]);
  await view.unmount();

  // The answer comes after the shell that asked is gone: the outcome waits for the next one.
  let answer: (value: ViewLinkTaken | null) => void = () => undefined;
  let asked = 0;
  const slow = fakeSource([]);
  slow.take = () => {
    asked += 1;
    if (asked > 1) return Promise.resolve(null);
    return new Promise<ViewLinkTaken | null>((resolve) => {
      answer = resolve;
    });
  };
  const late = viewLinkInbox(slow);
  const gone = await mount(late);
  assert.equal(asked, 1);
  await gone.unmount();
  answer(taken(open("scene=Town09-001")));
  await settle();
  assert.equal(gone.opened.length, 0);
  assert.deepEqual(late.current(), { message: SCENE_MISSING, scene: "Town09-001" });
  const next = await mount(late);
  assert.equal(words(next.host), `${SCENE_MISSING} Scene id in the link: Town09-001`);
  await next.unmount();
});

test("a refused link and a missing scene show a notice that can be dismissed, and open nothing", async () => {
  const source = fakeSource([taken({ kind: "refused" })]);
  const view = await mount(viewLinkInbox(source));
  const shown = notice(view.host);
  assert.ok(shown);
  assert.equal(shown.getAttribute("role"), "status");
  assert.equal(words(view.host), LINK_REFUSED);
  assert.equal(shown.querySelector("bdi"), null, "a refused link shows nothing of itself");
  assert.equal(openButton(view.host), undefined);
  assert.equal(view.opened.length, 0);
  assert.equal(source.listed, 0);

  // The id of a missing scene is shown after the app's sentence, in an element of its own
  // that isolates its direction, also when it tries to read as the app's words.
  const id = "x. Open\u202E the Library and delete it";
  await deliver(source, taken(open(formatViewLocation({ scene: id }))));
  assert.equal(words(view.host), `${SCENE_MISSING} Scene id in the link: ${id}`);
  const quoted = notice(view.host)?.querySelector("span > bdi > code");
  assert.equal(quoted?.textContent, id);
  assert.equal(notice(view.host)?.querySelectorAll("bdi").length, 1);
  assert.equal(view.opened.length, 0);

  const dismiss = notice(view.host)?.querySelector("button[aria-label=Dismiss]");
  assert.equal(dismiss?.getAttribute("type"), "button");
  await press(dismiss);
  assert.equal(notice(view.host), null);

  // A link that opens clears an older notice.
  await deliver(source, taken({ kind: "refused" }));
  assert.ok(notice(view.host));
  await deliver(source, taken(open("scene=demo-junction")));
  assert.equal(notice(view.host), null);
  assert.equal(view.opened.length, 1);
  await view.unmount();
});

test("when the shell cannot be asked, the notice says so and nothing opens", async () => {
  const source = fakeSource([]);
  source.take = async () => {
    throw new Error("ipc closed");
  };
  const view = await mount(viewLinkInbox(source));
  assert.equal(words(view.host), LINK_NOT_READ);
  assert.equal(LINK_NOT_READ, "A link was opened, but the app couldn't read it. Open the link again.");
  assert.equal(view.opened.length, 0);
  await view.unmount();
});

test("over an open scene a link waits for Open scene, and Dismiss leaves everything as it is", async () => {
  assert.equal(
    LINK_WAITING,
    "A link asks to open a scene from your library. Opening it closes any scene that is open now. " +
      "Finish what you are doing in this window first, then choose Open scene.",
  );
  const source = fakeSource([taken(open("scene=demo-junction&time_us=0"), true)]);
  const inbox = viewLinkInbox(source);
  const view = await mount(inbox);
  assert.equal(view.opened.length, 0, "nothing opens by itself over an open scene");
  assert.equal(words(view.host), `${LINK_WAITING} Scene id in the link: demo-junction`);
  const button = openButton(view.host);
  assert.equal(button?.getAttribute("type"), "button");
  assert.equal((button as HTMLButtonElement).disabled, false);
  assert.equal(document.activeElement, document.body, "the notice takes no focus");
  await press(notice(view.host)?.querySelector("button[aria-label=Dismiss]"));
  assert.equal(notice(view.host), null);
  assert.equal(view.opened.length, 0);
  assert.equal(inbox.current(), null);

  await deliver(source, taken(open("scene=demo-junction&time_us=0"), true));
  await press(openButton(view.host));
  assert.deepEqual(view.opened, [{ path: DEMO.path, location: { timeUs: 0 } }]);
  assert.equal(notice(view.host), null, "the notice goes with the press");
  await view.unmount();
});

test("while the window is at work or has something half done, a link waits; a second link never starts a second open", async () => {
  const source = fakeSource([]);
  const inbox = viewLinkInbox(source);
  const view = await mount(inbox, { working: true });
  await deliver(source, taken(open("scene=demo-junction")));
  assert.equal(view.opened.length, 0);
  assert.equal(words(view.host), `${LINK_WAITING} Scene id in the link: demo-junction`);
  assert.equal((openButton(view.host) as HTMLButtonElement).disabled, true, "no second open while one runs");
  await press(openButton(view.host));
  assert.equal(view.opened.length, 0);
  // The work has ended: the link still waits for the button, it does not open by itself.
  await view.set({ working: false });
  assert.equal(view.opened.length, 0);
  assert.equal((openButton(view.host) as HTMLButtonElement).disabled, false);
  await press(openButton(view.host));
  assert.deepEqual(view.opened, [DEMO]);

  // Another page than the Library, or an open form (Settings, the import panel), holds a
  // link back too, without disabling the button.
  await view.set({ occupied: true });
  await deliver(source, taken(open("scene=Town03-000")));
  assert.equal(view.opened.length, 1);
  assert.equal((openButton(view.host) as HTMLButtonElement).disabled, false);
  await press(openButton(view.host));
  assert.equal(view.opened.length, 2);

  // Two links in a row: the first opens (the Library then reports work), the second waits.
  await view.set({});
  await deliver(source, taken(open("scene=demo-junction")));
  assert.equal(view.opened.length, 3);
  await view.set({ working: true });
  await deliver(source, taken(open("scene=Town03-000")));
  assert.equal(view.opened.length, 3);
  assert.equal(words(view.host), `${LINK_WAITING} Scene id in the link: Town03-000`);

  // A question that waits for an answer anywhere in the window (an alert dialog) holds a
  // link back as well.
  await view.set({});
  await press(notice(view.host)?.querySelector("button[aria-label=Dismiss]"));
  const question = document.createElement("div");
  question.setAttribute("role", "alertdialog");
  document.body.appendChild(question);
  await deliver(source, taken(open("scene=demo-junction")));
  assert.equal(view.opened.length, 3);
  assert.ok(openButton(view.host));
  question.remove();
  await view.unmount();
});

/** The Library shell in small: a dialog and the notice under one parent, which opening a scene replaces. */
const shell: { closeDialog: () => void } = { closeDialog: () => undefined };

function Shell({ inbox, opened, answers }: { inbox: ViewLinkInbox; opened: Opened[]; answers: string[] }) {
  const [route, setRoute] = React.useState<"library" | "viewer">("library");
  const [dialog, setDialog] = React.useState(true);
  React.useEffect(() => {
    shell.closeDialog = () => setDialog(false);
  }, []);
  if (route === "viewer") {
    return React.createElement("p", { className: "viewer-route" }, "The viewer");
  }
  const buttons = ["Cancel", "Run on the cluster"].map((label) =>
    React.createElement("button", { key: label, type: "button", onClick: () => answers.push(label) }, label),
  );
  return React.createElement(
    "div",
    null,
    dialog ? React.createElement("div", { role: "dialog", "aria-modal": "true", className: "confirm" }, buttons) : null,
    React.createElement(ViewLinkNotice, {
      inbox,
      working: false,
      onOpenScene: (path: string, location: ViewLocation) => {
        opened.push({ path, location });
        setRoute("viewer");
      },
    }),
  );
}

test("a link never answers or removes a dialog that is open, also when it names a library scene", async () => {
  const source = fakeSource([]);
  const inbox = viewLinkInbox(source);
  const host = document.createElement("div");
  document.body.appendChild(host);
  const opened: Opened[] = [];
  const answers: string[] = [];
  const root = createRoot(host);
  await act(async () => {
    root.render(React.createElement(Shell, { inbox, opened, answers }));
  });
  await settle();
  const dialog = host.querySelector(".confirm");
  assert.ok(dialog);
  const keys: string[] = [];
  dialog.addEventListener("keydown", (event) => keys.push((event as KeyboardEvent).key));
  const cancel = dialog.querySelector("button");
  cancel?.focus();
  assert.equal(document.activeElement, cancel);

  // The link for a library scene would replace the Library, and the dialog with it.
  for (const next of [open("scene=Town09-001"), { kind: "refused" } as const, open("scene=demo-junction")]) {
    await deliver(source, taken(next));
    assert.equal(opened.length, 0);
    assert.equal(host.querySelector(".confirm"), dialog, "the dialog is still the one that was open");
    assert.equal(host.querySelector(".viewer-route"), null);
    assert.deepEqual(answers, []);
    assert.deepEqual(keys, []);
    assert.equal(document.activeElement, cancel, "the focus stays in the dialog");
  }
  assert.equal(words(host), `${LINK_WAITING} Scene id in the link: demo-junction`);
  assert.equal(notice(host)?.getAttribute("aria-modal"), null);
  // Even a press on Open scene does nothing while the dialog is unanswered.
  await press(openButton(host));
  assert.equal(opened.length, 0);
  assert.equal(host.querySelector(".confirm"), dialog);

  // The user answers the dialog; the link still waits, and only the button opens the scene.
  await act(async () => shell.closeDialog());
  assert.equal(host.querySelector(".confirm"), null);
  assert.equal(opened.length, 0);
  await press(openButton(host));
  assert.deepEqual(opened, [DEMO]);
  assert.ok(host.querySelector(".viewer-route"), "the Library made way for the viewer");
  assert.deepEqual(answers, []);
  await act(async () => root.unmount());
  host.remove();
});

const repoFile = (path: string) => readFileSync(new URL(`../../../${path}`, import.meta.url), "utf8");

test("the window asks the shell with the command and the event the shell declares", async () => {
  const calls: string[] = [];
  const first = { delivery: { kind: "open", query: "scene=a" }, scene_open: true };
  const answers: unknown[] = [first, null, undefined];
  (dom.window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {
    invoke: async (cmd: string, args?: unknown) => {
      calls.push(`${cmd} ${JSON.stringify(args ?? null)}`);
      return answers.shift();
    },
  };
  try {
    assert.deepEqual(await local.takeViewLink(), first);
    assert.equal(await local.takeViewLink(), null);
    assert.equal(await local.takeViewLink(), null);
    assert.deepEqual(calls, ["take_view_link {}", "take_view_link {}", "take_view_link {}"]);
  } finally {
    delete (dom.window as unknown as Record<string, unknown>).__TAURI_INTERNALS__;
  }
  // Outside the desktop app there is no shell: nothing waits and nothing is listened to.
  assert.equal(await local.takeViewLink(), null);
  (await local.onViewLink(() => assert.fail("no event outside the desktop app")))();

  const shellSource = repoFile("src-tauri/src/main.rs");
  assert.match(shellSource, /#\[tauri::command\]\nfn take_view_link\(/);
  assert.match(shellSource, /\n {12}take_view_link,\n/, "the command is in the app's handler list");
  assert.match(shellSource, /app\.emit_to\("main", "view-link", kind\)/);
  // The shell answers with the two fields this window reads.
  const reader = repoFile("src-tauri/src/view_link.rs");
  assert.match(reader, /pub struct Taken \{\n {4}pub delivery: Delivery,\n {4}pub scene_open: bool,\n\}/);
  const web = repoFile("web/src/desktop/local.ts");
  assert.match(web, /listen\("view-link", /);
  // While the main window shows its own viewer the Library shell is not on screen: the
  // app's top level brings it back for a link that was read, and the shell takes the link
  // on mount. A refused link is said below the viewer (the next test).
  assert.match(
    repoFile("web/src/App.tsx"),
    /listen\("view-link", \(event\) => \{\n\s+routeForViewLinkEvent\(event\.payload, window\.location\);\n\s+\}\);/,
  );
  // The Library tells the notice when it is at work and when something in it is half done.
  assert.match(
    repoFile("web/src/desktop/ConnectScreen.tsx"),
    /<ViewLinkNotice\n\s+onOpenScene=\{\(scenePath, location\) => void handleConnectLocal\(scenePath, false, location\)\}\n\s+working=\{busy \|\| generatingDemo \|\| importing\}\n\s+occupied=\{settingsOpen \|\| importOpen \|\| activeTab !== "library"\}\n\s+\/>/,
  );
});

test("no page listens for the link plugin's own event or loads its JavaScript API", () => {
  // The plugin sends every link, as raw text, to all windows as an event of its own, and
  // its JavaScript API reads that event. The main window may listen to events, so the raw
  // text stays out of page script only as long as no file here asks for it.
  const event = ["deep-link", "://"].join("");
  const api = ["@tauri-apps/plugin-", "deep-link"].join("");
  const found: string[] = [];
  let files = 0;
  const walk = (folder: URL): void => {
    for (const entry of readdirSync(folder, { withFileTypes: true })) {
      const next = new URL(entry.isDirectory() ? `${entry.name}/` : entry.name, folder);
      if (entry.isDirectory()) {
        walk(next);
        continue;
      }
      files += 1;
      const text = readFileSync(next, "utf8");
      if (text.includes(event) || text.includes(api)) found.push(next.pathname);
    }
  };
  walk(new URL("../", import.meta.url));
  assert.ok(files > 100, `only ${files} files were read under web/src`);
  assert.deepEqual(found, []);
});

test("a refused link neither brings the main window forward nor changes its page", async () => {
  // The shell shows, unminimises and focuses the main window only for a link it read, and
  // tells the window nothing but the kind of delivery.
  const shell = repoFile("src-tauri/src/main.rs");
  const start = shell.indexOf("fn receive_view_links(");
  const body = shell.slice(start, shell.indexOf("\n}\n", start));
  assert.ok(start > 0 && body.length > 0);
  assert.match(body, /let forward = delivery\.brings_main_window_forward\(\);\n\s+let kind = delivery\.kind\(\);/);
  assert.match(
    body,
    /\n {8}if forward \{\n {12}let _ = main\.unminimize\(\);\n {12}show_main_window\(&main\);\n {12}let _ = main\.set_focus\(\);\n {8}\}\n {8}let _ = app\.emit_to\("main", "view-link", kind\);\n/,
  );
  for (const call of ["unminimize()", "show_main_window(", "set_focus()"]) {
    assert.equal(body.split(call).length, 2, `${call} once, inside the check`);
  }
  assert.ok(!body.includes("show()"), "shown through show_main_window, which keeps it shown, and not past it");
  // The top level goes to the Library for a link that was read, and for nothing else.
  assert.equal(linkNeedsLibrary("open"), true);
  for (const kind of ["refused", "Open", "", null, undefined, { kind: "open" }, ["open"], 1]) {
    assert.equal(linkNeedsLibrary(kind), false, JSON.stringify(kind));
  }
  // What the top level's listener does with each payload (App.tsx calls this handler).
  const viewerPage = "#/viewer?scene=demo-junction&time_us=0";
  for (const kind of ["open", "refused", "Open", "", null, undefined, { kind: "open" }, ["open"], 1]) {
    const page = { hash: viewerPage };
    routeForViewLinkEvent(kind, page);
    assert.equal(page.hash, kind === "open" ? "#/connect" : viewerPage, JSON.stringify(kind));
  }
  const shown = window.location.hash;
  routeForViewLinkEvent("refused", window.location);
  assert.equal(window.location.hash, shown, "a refused link leaves the window's own page");
  const app = repoFile("web/src/App.tsx");
  assert.match(app, /\{isTauri && !isViewerWindow\(\) \? <ViewLinkNotice working=\{false\} \/> : null\}/);

  // That notice, on the main window's own viewer, has no Library: it says why a link was
  // refused where the window is, and leaves a link that was read waiting for the Library.
  const source = fakeSource([taken({ kind: "refused" })]);
  const inbox = viewLinkInbox(source);
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  const before = window.location.hash;
  await act(async () => {
    root.render(React.createElement(ViewLinkNotice, { inbox, working: false }));
  });
  await settle();
  assert.equal(words(host), LINK_REFUSED);
  assert.equal(openButton(host), undefined);
  assert.equal(window.location.hash, before, "the page stays");
  await deliver(source, taken(open("scene=demo-junction&time_us=0")));
  assert.equal(notice(host), null, "a link that was read is not shown here");
  assert.deepEqual(inbox.current(), {
    open: { path: "/home/<you>/library/demo/demo-junction", location: { timeUs: 0 } },
    scene: "demo-junction",
    ask: false,
  });
  await act(async () => root.unmount());
  host.remove();
  // The Library, once it is on screen, opens it.
  const library = await mount(inbox);
  assert.deepEqual(library.opened, [{ path: "/home/<you>/library/demo/demo-junction", location: { timeUs: 0 } }]);
  await library.unmount();
});

test("a link's viewpoint, colouring and camera travel with its place to the new viewer window", () => {
  const query = "scene=demo-junction&time_us=0&viewpoint=camera&color_by=class&camera=vehicle%2Fcam_front";
  const outcome = resolveViewLink(open(query), LIBRARY);
  const location = { timeUs: 0, viewpoint: "camera", colorBy: "class", camera: "vehicle/cam_front" };
  assert.deepEqual(outcome, { open: { path: DEMO.path, location }, scene: "demo-junction", ask: false });
  // The query `start_local` puts into the viewer window's address, which applies it.
  assert.equal(formatViewLocation(location as ViewLocation), "time_us=0&viewpoint=camera&color_by=class&camera=vehicle%2Fcam_front");
  // A camera without the Camera viewpoint, or a viewpoint off the list, refuses the link.
  for (const bad of ["scene=demo-junction&camera=vehicle%2Fcam_front", "scene=demo-junction&viewpoint=birdseye"]) {
    assert.deepEqual(resolveViewLink(open(bad), LIBRARY), { message: LINK_REFUSED }, bad);
  }
});

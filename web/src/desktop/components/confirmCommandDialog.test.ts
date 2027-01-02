// SPDX-License-Identifier: Apache-2.0
/**
 * The confirm-command dialog, rendered in jsdom: what it says, where the focus
 * is, which keys do what, that the text is shown and copied exactly, and that
 * nothing confirms twice or while there is no text. jsdom has no layout, so the
 * size and wrapping rules and the colour contrast are checked on the style
 * sheet itself. Names, paths and script text are made up.
 */
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import test from "node:test";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "http://127.0.0.1/",
  pretendToBeVisual: true,
});
type ClipboardMode = "works" | "refuses" | "missing";
let clipboardMode: ClipboardMode = "works";
const copied: string[] = [];
Object.defineProperty(dom.window.navigator, "clipboard", {
  get: () =>
    clipboardMode === "missing"
      ? undefined
      : {
          writeText: async (text: string) => {
            if (clipboardMode === "refuses") throw new Error("clipboard refused");
            copied.push(text);
          },
        },
  configurable: true,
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
globals.requestAnimationFrame = (callback: FrameRequestCallback) => dom.window.setTimeout(() => callback(0), 0);
globals.cancelAnimationFrame = (handle: number) => dom.window.clearTimeout(handle);
globals.IS_REACT_ACT_ENVIRONMENT = true;

const React = await import("react");
const { act } = React;
const { createRoot } = await import("react-dom/client");
const { ConfirmCommandDialog } = await import("./ConfirmCommandDialog.tsx");
import type { ConfirmCommandDialogProps } from "./ConfirmCommandDialog.tsx";

const SCRIPT = "#!/bin/bash\n#SBATCH --job-name=coperceive-run-plan-1\npython -m coperceive model run --run-id plan-1\n";

// Markup, entities, shell metacharacters, two terminal escape sequences, one
// right-to-left override and non-ASCII text: three characters take no space on screen.
const HOSTILE =
  '#!/bin/bash\n<img src=x onerror="window.__confirmProbe = 1">\n<script>window.__confirmProbe = 2</script>\n' +
  "&amp; &lt;b&gt; \"double\" 'single' $HOME `id` -leading\n" +
  "\u001b[31mred\u001b[0m \u202Ecod.sh\nna\u00efve \u2014 \u8def\u5f84\n";

interface Opened {
  opener: HTMLButtonElement;
  dialog: HTMLElement;
  button: (label: string) => HTMLButtonElement;
  cancels: () => number;
  confirmed: string[];
  rerender: (changes: Partial<ConfirmCommandDialogProps>) => Promise<void>;
  close: () => Promise<void>;
}

const WORDS = {
  title: "Submit this job?",
  serverName: "Cluster A",
  effect: "this sends the script below to the scheduler as one batch job",
  commandLabel: "Job script",
  confirmLabel: "Submit job",
  busyLabel: "Submitting…",
};

async function open(changes: Partial<ConfirmCommandDialogProps> = {}): Promise<Opened> {
  copied.length = 0;
  clipboardMode = "works";
  const host = document.createElement("div");
  const opener = document.createElement("button");
  opener.textContent = "Submit job…";
  document.body.append(opener, host);
  opener.focus();
  let cancelCount = 0;
  const confirmed: string[] = [];
  let props: ConfirmCommandDialogProps = {
    ...WORDS,
    command: { state: "ready", text: SCRIPT },
    onConfirm: (text) => {
      confirmed.push(text);
    },
    onCancel: () => {
      cancelCount += 1;
    },
    ...changes,
  };
  const root = createRoot(host);
  const render = async () => {
    await act(async () => {
      root.render(React.createElement(ConfirmCommandDialog, props));
    });
  };
  await render();
  const dialog = document.querySelector<HTMLElement>('[role="alertdialog"]');
  assert.ok(dialog, "the dialog is on the page");
  return {
    opener,
    dialog,
    button: (label) => {
      const found = Array.from(dialog.querySelectorAll("button")).find((item) => item.textContent === label);
      assert.ok(found, `a button labelled ${label}`);
      return found;
    },
    cancels: () => cancelCount,
    confirmed,
    rerender: async (next) => {
      props = { ...props, ...next };
      await render();
    },
    close: async () => {
      await act(async () => {
        root.unmount();
      });
      host.remove();
      opener.remove();
    },
  };
}

async function press(key: string, init: KeyboardEventInit = {}): Promise<KeyboardEvent> {
  const event = new dom.window.KeyboardEvent("keydown", { key, bubbles: true, cancelable: true, ...init });
  await act(async () => {
    (document.activeElement ?? document.body).dispatchEvent(event);
  });
  return event;
}

async function click(button: HTMLButtonElement, times = 1): Promise<void> {
  await act(async () => {
    for (let index = 0; index < times; index += 1) button.click();
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

function textById(dialog: HTMLElement, attribute: string): string {
  const id = dialog.getAttribute(attribute);
  assert.ok(id, `${attribute} is set`);
  return document.getElementById(id)?.textContent ?? "";
}

test("it is a modal dialog named by its question and described by where it runs and what happens", async () => {
  const opened = await open({ details: "Partition gpu-a · walltime 00:20:00" });
  try {
    const { dialog } = opened;
    assert.equal(dialog.getAttribute("aria-modal"), "true");
    assert.equal(textById(dialog, "aria-labelledby"), "Submit this job?");
    assert.equal(
      textById(dialog, "aria-describedby"),
      "On Cluster A, this sends the script below to the scheduler as one batch job.",
    );
    assert.match(dialog.textContent ?? "", /Partition gpu-a · walltime 00:20:00/);
    assert.equal(dialog.parentElement?.parentElement, document.body, "drawn over the whole window, not in the page");
    const region = dialog.querySelector('[role="region"]');
    assert.ok(region, "the text block is a named region");
    assert.equal(textById(region as HTMLElement, "aria-labelledby"), "Job script · 3 lines");
    assert.equal(region.getAttribute("tabindex"), "0", "the scrolling block can be reached and scrolled by keyboard");
    assert.equal(opened.button("Submit job").textContent, "Submit job", "the confirm button names the action");
  } finally {
    await opened.close();
  }
});

test("markup and terminal escape sequences in the text are shown as text, exactly", async () => {
  const opened = await open({ command: { state: "ready", text: HOSTILE } });
  try {
    const { dialog } = opened;
    assert.equal(dialog.querySelector("pre")?.textContent, HOSTILE, "character for character");
    assert.equal(dialog.querySelector("img"), null, "no element is made from the text");
    assert.equal(dialog.querySelector("script"), null);
    assert.equal(dialog.querySelector("pre")?.children.length, 0, "the block holds one text node");
    assert.equal((dom.window as unknown as Record<string, unknown>).__confirmProbe, undefined, "nothing ran");
    assert.match(
      dialog.textContent ?? "",
      /This text holds 3 characters that take no space on screen \(such as control, zero-width or text-direction characters\)\. Copy it into a plain-text editor to see them before you confirm\./,
    );
    await click(opened.button("Submit job"));
    assert.deepEqual(opened.confirmed, [HOSTILE], "the confirm handler gets the text that was on screen");
  } finally {
    await opened.close();
  }
});

test("plain script text gets no hidden-character note", async () => {
  // Tabs, line feeds, non-ASCII letters and an emoji all take space: none is counted.
  const text = `${SCRIPT}\techo "na\u00efve \u8def\u5f84 \u{1f600}"\n`;
  const opened = await open({ command: { state: "ready", text } });
  try {
    assert.doesNotMatch(opened.dialog.textContent ?? "", /no space on screen/);
    assert.equal(opened.dialog.querySelector('[role="note"]'), null);
  } finally {
    await opened.close();
  }
});

test("soft hyphens, separators, direction marks and tag characters are counted as taking no space", async () => {
  // One of each: soft hyphen, Arabic letter mark, zero-width space, line separator,
  // paragraph separator, a direction isolate, a byte order mark, a tag character, a
  // carriage return.
  const sneaky = "echo a\u00adb \u061c \u200b \u2028 \u2029 \u2066 \ufeff \u{e0041}\r\n";
  const opened = await open({ command: { state: "ready", text: sneaky } });
  try {
    assert.equal(opened.dialog.querySelector("pre")?.textContent, sneaky, "shown as it is, not cleaned");
    assert.match(
      opened.dialog.querySelector('[role="note"]')?.textContent ?? "",
      /^This text holds 9 characters that take no space on screen/,
    );
    await opened.rerender({ command: { state: "ready", text: "echo a\u200bb\n" } });
    assert.match(
      opened.dialog.querySelector('[role="note"]')?.textContent ?? "",
      /^This text holds 1 character that takes no space on screen .* to see it before you confirm\.$/,
    );
  } finally {
    await opened.close();
  }
});

test("Copy puts the exact text on the clipboard and says so", async () => {
  const opened = await open({ command: { state: "ready", text: HOSTILE } });
  try {
    await click(opened.button("Copy"));
    assert.deepEqual(copied, [HOSTILE]);
    assert.equal(opened.button("Copied").textContent, "Copied");
    assert.match(opened.dialog.textContent ?? "", /The job script is on the clipboard\./);
    assert.deepEqual(opened.confirmed, [], "copying confirms nothing");
    // A new text has not been copied: the button and the message start again.
    await opened.rerender({ command: { state: "ready", text: SCRIPT } });
    assert.equal(opened.button("Copy").textContent, "Copy");
    assert.doesNotMatch(opened.dialog.textContent ?? "", /on the clipboard/);
    await click(opened.button("Copy"));
    assert.deepEqual(copied, [HOSTILE, SCRIPT]);
  } finally {
    await opened.close();
  }
});

test("the Copy result is announced from a live region that is on the page before it has text", async () => {
  const opened = await open();
  try {
    const live = opened.dialog.querySelector<HTMLElement>(".c-confirm-live");
    assert.ok(live, "rendered while empty");
    assert.equal(live.textContent, "");
    assert.equal(live.getAttribute("role"), "status");
    assert.equal(live.getAttribute("aria-live"), "polite");
    await click(opened.button("Copy"));
    assert.equal(opened.dialog.querySelector(".c-confirm-live"), live, "the same element gets the text");
    assert.equal(live.textContent, "The job script is on the clipboard.");
  } finally {
    await opened.close();
  }
});

test("a refused or missing clipboard is reported with what to do instead", async () => {
  for (const mode of ["refuses", "missing"] as const) {
    const opened = await open();
    try {
      clipboardMode = mode;
      await click(opened.button("Copy"));
      assert.deepEqual(copied, []);
      assert.match(
        opened.dialog.textContent ?? "",
        /The job script could not be copied\. Select the text and copy it with the keyboard\./,
        mode,
      );
    } finally {
      await opened.close();
    }
  }
});

test("the dialog opens with the focus on Cancel", async () => {
  const opened = await open();
  try {
    assert.equal(document.activeElement, opened.button("Cancel"));
  } finally {
    await opened.close();
  }
});

test("Esc cancels and confirms nothing", async () => {
  const opened = await open();
  try {
    const event = await press("Escape");
    assert.equal(opened.cancels(), 1);
    assert.deepEqual(opened.confirmed, []);
    assert.equal(event.defaultPrevented, true);
  } finally {
    await opened.close();
  }
});

test("no key press reaches the page behind or a window shortcut while the dialog is open", async () => {
  const seen: string[] = [];
  const onWindow = (event: Event) => seen.push(`window ${event.type} ${(event as KeyboardEvent).key}`);
  const onDocument = (event: Event) => seen.push(`document ${event.type} ${(event as KeyboardEvent).key}`);
  for (const type of ["keydown", "keyup"]) {
    dom.window.addEventListener(type, onWindow);
    document.addEventListener(type, onDocument);
  }
  const opened = await open();
  try {
    const keys: Array<[string, KeyboardEventInit]> = [
      [",", { ctrlKey: true }],
      [",", { metaKey: true }],
      ["1", {}],
      ["b", { metaKey: true }],
      ["ArrowDown", {}],
      ["Tab", {}],
      ["Enter", { repeat: true }],
    ];
    for (const [key, init] of keys) {
      await press(key, init);
      const up = new dom.window.KeyboardEvent("keyup", { key, bubbles: true, cancelable: true, ...init });
      await act(async () => {
        (document.activeElement ?? document.body).dispatchEvent(up);
      });
    }
    // Also with the focus lost to the page body, where a shortcut would otherwise act.
    await act(async () => {
      (document.activeElement as HTMLElement).blur();
    });
    const comma = await press(",", { ctrlKey: true });
    assert.deepEqual(seen, [], "nothing behind the dialog saw a key");
    assert.equal(comma.defaultPrevented, false, "keys the dialog does not use keep what the webview does with them");
    assert.equal(opened.cancels(), 0);
    assert.deepEqual(opened.confirmed, []);
  } finally {
    await opened.close();
  }
  // The same key press with no dialog open does reach both listeners.
  await press(",", { ctrlKey: true });
  assert.deepEqual(seen, ["document keydown ,", "window keydown ,"]);
  for (const type of ["keydown", "keyup"]) {
    dom.window.removeEventListener(type, onWindow);
    document.removeEventListener(type, onDocument);
  }
});

test("Enter while Cancel has the focus cancels; a held Enter does nothing more", async () => {
  const opened = await open();
  try {
    assert.equal(document.activeElement, opened.button("Cancel"));
    const held = await press("Enter", { repeat: true });
    assert.equal(opened.cancels(), 0, "a key still held from opening the dialog is ignored");
    assert.equal(held.defaultPrevented, true);
    const event = await press("Enter");
    assert.equal(opened.cancels(), 1);
    assert.equal(event.defaultPrevented, true, "the key press does not also click the button");
    assert.deepEqual(opened.confirmed, [], "Enter never reaches the confirm button from Cancel");
  } finally {
    await opened.close();
  }
});

test("Enter on the text block or on Copy neither cancels nor confirms", async () => {
  const opened = await open();
  try {
    for (const target of [opened.dialog.querySelector<HTMLElement>('[role="region"]'), opened.button("Copy")]) {
      assert.ok(target);
      target.focus();
      const event = await press("Enter");
      assert.equal(event.defaultPrevented, false);
    }
    assert.equal(opened.cancels(), 0);
    assert.deepEqual(opened.confirmed, []);
  } finally {
    await opened.close();
  }
});

test("Tab and Shift+Tab go round inside the dialog, one stop at a time", async () => {
  const opened = await open();
  try {
    const copy = opened.button("Copy");
    const block = opened.dialog.querySelector<HTMLElement>('[role="region"]');
    const cancel = opened.button("Cancel");
    const confirm = opened.button("Submit job");
    // The dialog moves the focus itself, so the order does not depend on the webview.
    assert.equal(document.activeElement, cancel);
    for (const expected of [confirm, copy, block, cancel, confirm]) {
      const event = await press("Tab");
      assert.equal(document.activeElement, expected);
      assert.equal(event.defaultPrevented, true);
    }
    for (const expected of [cancel, block, copy, confirm, cancel]) {
      const event = await press("Tab", { shiftKey: true });
      assert.equal(document.activeElement, expected);
      assert.equal(event.defaultPrevented, true);
    }
    // Focus that lands outside (a shortcut of the page behind, a script) comes back to Cancel.
    confirm.focus();
    await act(async () => {
      opened.opener.focus();
    });
    assert.equal(document.activeElement, cancel);
    // With the focus lost to the page body, Tab brings it back to the first stop.
    await act(async () => {
      (document.activeElement as HTMLElement).blur();
    });
    assert.equal(document.activeElement, document.body);
    await press("Tab");
    assert.equal(document.activeElement, copy);
  } finally {
    await opened.close();
  }
});

test("closing gives the focus back to the control that opened the dialog", async () => {
  const opened = await open();
  const { opener } = opened;
  let focusedBeforeRemoval: Element | null = null;
  const original = opener.remove.bind(opener);
  opener.remove = () => {
    focusedBeforeRemoval = document.activeElement;
    original();
  };
  await opened.close();
  assert.equal(focusedBeforeRemoval, opener);
});

test("closing after the opener is gone does not fail", async () => {
  const opened = await open();
  opened.opener.remove();
  await opened.close();
  assert.equal(document.querySelector('[role="alertdialog"]'), null);
});

/**
 * A caller's page whose opener is disabled while the action runs. One render closes the
 * dialog and enables the opener again; with `focusResult` the page also moves the focus
 * to its result line in that render. Returns the focused element after the action ended.
 */
async function focusAfterActionWithDisabledOpener(focusResult: boolean): Promise<{
  focused: Element | null;
  opener: HTMLButtonElement;
  result: HTMLElement;
  disabledWhileRunning: boolean;
  clean: () => Promise<void>;
}> {
  let finish: () => void = () => undefined;
  function Page() {
    const [open, setOpen] = React.useState(false);
    const [busy, setBusy] = React.useState(false);
    const [done, setDone] = React.useState(false);
    React.useLayoutEffect(() => {
      if (done && focusResult) document.getElementById("page-result")?.focus();
    }, [done]);
    const run = async () => {
      setBusy(true);
      await new Promise<void>((resolve) => {
        finish = resolve;
      });
      setBusy(false);
      setOpen(false);
      setDone(true);
    };
    return React.createElement(
      React.Fragment,
      null,
      React.createElement("button", { type: "button", disabled: busy, onClick: () => setOpen(true) }, "Run it…"),
      React.createElement("p", { id: "page-result", tabIndex: -1 }, done ? "Done." : ""),
      open
        ? React.createElement(ConfirmCommandDialog, {
            ...WORDS,
            command: { state: "ready", text: SCRIPT },
            onConfirm: run,
            onCancel: () => setOpen(false),
          })
        : null,
    );
  }
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  await act(async () => {
    root.render(React.createElement(Page));
  });
  const opener = host.querySelector("button");
  const result = host.querySelector("p");
  assert.ok(opener && result);
  opener.focus();
  await click(opener);
  const dialog = document.querySelector<HTMLElement>('[role="alertdialog"]');
  assert.ok(dialog);
  const confirm = Array.from(dialog.querySelectorAll("button")).find((item) => item.textContent === "Submit job");
  assert.ok(confirm);
  await click(confirm);
  const disabledWhileRunning = opener.disabled;
  assert.ok(dialog.contains(document.activeElement), "the focus is in the dialog while the action runs");
  await act(async () => {
    finish();
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  assert.equal(document.querySelector('[role="alertdialog"]'), null, "the dialog is closed");
  assert.equal(opener.disabled, false, "the opener is enabled again");
  return {
    focused: document.activeElement,
    opener,
    result,
    disabledWhileRunning,
    clean: async () => {
      await act(async () => {
        root.unmount();
      });
      host.remove();
    },
  };
}

test("the focus goes back to an opener that was disabled while the action ran", async () => {
  const page = await focusAfterActionWithDisabledOpener(false);
  try {
    assert.equal(page.disabledWhileRunning, true);
    assert.equal(page.focused, page.opener, "not left on the page body");
  } finally {
    await page.clean();
  }
});

test("the focus is not taken back from a control the page focused while the dialog closed", async () => {
  const page = await focusAfterActionWithDisabledOpener(true);
  try {
    assert.equal(page.disabledWhileRunning, true);
    assert.equal(page.focused, page.result);
  } finally {
    await page.clean();
  }
});

test("a details or messages block that scrolls becomes a Tab stop, and stops being one when it fits", async () => {
  const opened = await open({ details: "Partition gpu-a · walltime 00:20:00" });
  try {
    const details = opened.dialog.querySelector<HTMLElement>(".c-confirm-details");
    const notes = opened.dialog.querySelector<HTMLElement>(".c-confirm-notes");
    assert.ok(details && notes);
    assert.equal(details.getAttribute("aria-label"), "Details");
    assert.equal(notes.getAttribute("aria-label"), "Messages");
    assert.equal(details.hasAttribute("tabindex"), false, "a block that fits is not a stop");
    assert.equal(notes.hasAttribute("tabindex"), false);
    // jsdom has no layout: give the messages block a content height above its own height.
    let content = 300;
    Object.defineProperty(notes, "scrollHeight", { get: () => content, configurable: true });
    Object.defineProperty(notes, "clientHeight", { get: () => 96, configurable: true });
    await opened.rerender({});
    assert.equal(notes.getAttribute("tabindex"), "0");
    assert.equal(details.hasAttribute("tabindex"), false);
    const block = opened.dialog.querySelector<HTMLElement>('[role="region"]');
    assert.equal(document.activeElement, opened.button("Cancel"));
    for (const expected of [opened.button("Submit job"), opened.button("Copy"), block, notes, opened.button("Cancel")]) {
      await press("Tab");
      assert.equal(document.activeElement, expected);
    }
    // The window grows and the block fits again.
    content = 60;
    await act(async () => {
      dom.window.dispatchEvent(new dom.window.Event("resize"));
    });
    assert.equal(notes.hasAttribute("tabindex"), false);
  } finally {
    await opened.close();
  }
});

test("while the text is loading there is nothing to confirm or copy, and the dialog says why", async () => {
  const opened = await open({ command: { state: "loading" } });
  try {
    const confirm = opened.button("Submit job");
    assert.equal(confirm.disabled, true);
    assert.equal(opened.button("Copy").disabled, true);
    assert.equal(opened.dialog.getAttribute("aria-busy"), "true");
    assert.match(opened.dialog.textContent ?? "", /Loading the job script…/);
    assert.equal(opened.dialog.querySelector("pre"), null);
    assert.equal(document.activeElement, opened.button("Cancel"));
    await click(confirm);
    assert.deepEqual(opened.confirmed, []);
    // The text arrives: now, and only now, it can be confirmed.
    await opened.rerender({ command: { state: "ready", text: SCRIPT } });
    assert.equal(opened.button("Submit job").disabled, false);
    assert.equal(opened.dialog.getAttribute("aria-busy"), "false");
    assert.equal(document.activeElement, opened.button("Cancel"), "the focus stays on Cancel when the text arrives");
    await click(opened.button("Submit job"));
    assert.deepEqual(opened.confirmed, [SCRIPT]);
  } finally {
    await opened.close();
  }
});

test("a label that starts with an initialism keeps its capitals inside a sentence", async () => {
  const opened = await open({ command: { state: "loading" }, commandLabel: "SSH command" });
  try {
    assert.match(opened.dialog.textContent ?? "", /Loading the SSH command…/);
    await opened.rerender({ command: { state: "failed", message: "The server did not answer." } });
    assert.match(opened.dialog.textContent ?? "", /The SSH command could not be loaded/);
    await opened.rerender({ commandLabel: "Command" });
    assert.match(opened.dialog.textContent ?? "", /The command could not be loaded/);
  } finally {
    await opened.close();
  }
});

test("when the text could not be loaded the confirm button stays disabled and the message says what to do", async () => {
  const opened = await open({
    command: { state: "failed", message: "The saved plan was not found on the server." },
  });
  try {
    const confirm = opened.button("Submit job");
    assert.equal(confirm.disabled, true);
    assert.equal(opened.button("Copy").disabled, true);
    const alert = opened.dialog.querySelector('[role="alert"]');
    assert.equal(
      alert?.textContent,
      "The job script could not be loaded, so there is nothing to confirm. The saved plan was not found on the server. Choose Cancel, fix the problem, then open this dialog again.",
    );
    await click(confirm);
    assert.deepEqual(opened.confirmed, []);
    await press("Escape");
    assert.equal(opened.cancels(), 1, "Cancel still works");
  } finally {
    await opened.close();
  }
});

test("the question about a job of the same run is asked once, holds Confirm back and never refuses", async () => {
  for (const said of ["Job 4242 of this same run is already queued.", ""]) {
    let answer: (text: string) => void = () => undefined;
    let asked = 0;
    const sameRun = () => {
      asked += 1;
      return new Promise<string>((resolve) => {
        answer = resolve;
      });
    };
    const opened = await open({ sameRun });
    try {
      const line = opened.dialog.querySelector<HTMLElement>(".c-confirm-same-run");
      assert.ok(line, "there from the opening, so that a screen reader reads the answer out");
      assert.equal(line.getAttribute("role"), "status");
      assert.equal(line.textContent, "Asking the scheduler whether a job of this run is already queued or running…");
      assert.equal(opened.button("Submit job").disabled, true);
      assert.equal(opened.dialog.getAttribute("aria-busy"), "false", "a busy dialog would keep the answer silent");
      assert.equal(document.activeElement, opened.button("Cancel"));
      await click(opened.button("Submit job"));
      assert.deepEqual(opened.confirmed, [], "nothing is confirmed before the answer");
      await opened.rerender({ sameRun: () => sameRun() });
      assert.equal(asked, 1, "one question for each opening");

      await act(async () => answer(said));
      assert.equal(opened.dialog.querySelector(".c-confirm-same-run"), line, "the same element gets the answer");
      assert.equal(line.textContent, said);
      assert.equal(document.activeElement, opened.button("Cancel"), "the focus stays on Cancel");
      await click(opened.button("Submit job"));
      assert.deepEqual(opened.confirmed, [SCRIPT], "the user can go on whatever the answer is");
    } finally {
      await opened.close();
    }
  }
  const plain = await open();
  try {
    assert.equal(plain.dialog.querySelector(".c-confirm-same-run"), null, "a dialog that is no submission asks nothing");
    assert.equal(plain.button("Submit job").disabled, false);
  } finally {
    await plain.close();
  }
});

test("a double click confirms once, and nothing can be pressed while the action runs", async () => {
  let finish: () => void = () => undefined;
  const calls: string[] = [];
  const opened = await open({
    onConfirm: (text) => {
      calls.push(text);
      return new Promise<void>((resolve) => {
        finish = resolve;
      });
    },
  });
  try {
    const confirm = opened.button("Submit job");
    await act(async () => {
      confirm.click();
      confirm.click();
      confirm.dispatchEvent(new dom.window.MouseEvent("dblclick", { bubbles: true }));
    });
    assert.deepEqual(calls, [SCRIPT], "one confirmation, with the text on screen");
    const busy = opened.button("Submitting…");
    assert.equal(busy.disabled, true);
    assert.equal(opened.button("Cancel").disabled, true);
    assert.ok(opened.dialog.contains(document.activeElement), "the focus stays in the dialog");
    await click(busy);
    await press("Escape");
    await press("Enter");
    assert.deepEqual(calls, [SCRIPT]);
    assert.equal(opened.cancels(), 0, "an action that has started cannot be cancelled from here");
    // Tab still cycles through what is left (Copy and the text block).
    await press("Tab");
    assert.equal(document.activeElement, opened.button("Copy"));
    await act(async () => {
      finish();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    assert.equal(opened.button("Cancel").disabled, false, "the dialog can always be left once the action ended");
    assert.equal(document.activeElement, opened.button("Cancel"), "and the way out has the focus");
    assert.equal(opened.button("Submit job").disabled, true, "one opening confirms at most once");
    await click(opened.button("Submit job"));
    assert.deepEqual(calls, [SCRIPT]);
  } finally {
    await opened.close();
  }
});

test("the second click of a double click that began before the dialog was up does not confirm", async () => {
  const opened = await open();
  try {
    const confirm = opened.button("Submit job");
    const pointerClick = (count: number) =>
      act(async () => {
        confirm.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true, cancelable: true, detail: count }));
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
    await pointerClick(2);
    await pointerClick(3);
    assert.deepEqual(opened.confirmed, [], "a click counted as the second or third of a row is ignored");
    assert.equal(confirm.disabled, false, "and uses nothing up");
    await pointerClick(1);
    assert.deepEqual(opened.confirmed, [SCRIPT], "a click of its own confirms");
  } finally {
    await opened.close();
  }
});

test("a key press on the confirm button confirms", async () => {
  // A button activated from the keyboard gets a click with a count of 0.
  const opened = await open();
  try {
    const byKey = new dom.window.MouseEvent("click", { bubbles: true, cancelable: true, detail: 0 });
    await act(async () => {
      opened.button("Submit job").dispatchEvent(byKey);
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    assert.deepEqual(opened.confirmed, [SCRIPT]);
  } finally {
    await opened.close();
  }
});

test("a confirm handler that returns at once still confirms only once", async () => {
  const opened = await open();
  try {
    await click(opened.button("Submit job"), 2);
    await click(opened.button("Submit job"));
    assert.deepEqual(opened.confirmed, [SCRIPT]);
  } finally {
    await opened.close();
  }
});

test("a failed action is reported in the dialog with what to do", async () => {
  const opened = await open({
    onConfirm: async () => {
      throw new Error("The scheduler refused the job.");
    },
  });
  try {
    await click(opened.button("Submit job"));
    const alert = opened.dialog.querySelector('[role="alert"]');
    assert.equal(
      alert?.textContent,
      "The scheduler refused the job. Nothing more runs from this dialog. Choose Cancel, then try again.",
    );
    assert.equal(opened.button("Submit job").disabled, true);
    assert.equal(opened.button("Cancel").disabled, false);
    assert.equal(document.activeElement, opened.button("Cancel"), "the focus is on Cancel, where it shows");
    assert.equal(opened.cancels(), 0, "the dialog stays open until the user leaves it");
    await press("Enter");
    assert.equal(opened.cancels(), 1, "Enter now cancels");
    await click(opened.button("Cancel"));
    assert.equal(opened.cancels(), 2);
  } finally {
    await opened.close();
  }
});

test("a failure that says how to go on gets no second instruction, and takes the same-run line's place", async () => {
  const reason = "The job may have been submitted. Choose Cancel, then open the confirmation again.";
  const opened = await open({
    sameRun: async () => "Job 4242 of this same run is already queued.",
    onConfirm: async () => {
      throw new Error(reason);
    },
  });
  try {
    await act(async () => undefined);
    assert.equal(opened.button("Submit job").disabled, false, "the answer is in");
    await click(opened.button("Submit job"));
    assert.equal(
      opened.dialog.querySelector('[role="alert"]')?.textContent,
      `${reason} Nothing more runs from this dialog.`,
    );
    assert.equal(opened.dialog.querySelector(".c-confirm-same-run")?.textContent, "", "the earlier answer is out of date");
  } finally {
    await opened.close();
  }
});

test("a very long script with a very long line is one text node and its length is stated", async () => {
  const longLine = `export LONG=${"x".repeat(20_000)}`;
  const text = `${Array.from({ length: 5000 }, (_, index) => `echo line ${index}`).join("\n")}\n${longLine}\n`;
  const opened = await open({ command: { state: "ready", text } });
  try {
    const pre = opened.dialog.querySelector("pre");
    assert.equal(pre?.textContent, text);
    assert.equal(pre?.childNodes.length, 1);
    assert.match(opened.dialog.textContent ?? "", /Job script · 5001 lines/);
    assert.ok(opened.button("Cancel") && opened.button("Submit job"), "the buttons are outside the scrolling block");
    assert.equal(pre?.closest(".c-confirm-text")?.contains(opened.button("Cancel")), false);
  } finally {
    await opened.close();
  }
});

// -- the style sheet: size, wrapping and contrast ------------------------------------

const css = readFileSync(new URL("../../index.css", import.meta.url), "utf8");

function rule(selector: string): string {
  const start = css.indexOf(`\n${selector} {`);
  assert.ok(start >= 0, `a rule for ${selector}`);
  return css.slice(start, css.indexOf("}", start));
}

test("the panel never grows past the window, the text block scrolls and long lines wrap", () => {
  const panel = rule(".c-confirm");
  assert.match(panel, /width: min\(760px, calc\(100vw - 48px\)\);/);
  assert.match(panel, /max-height: calc\(100vh - 48px\);/);
  assert.match(panel, /flex-direction: column;/);
  assert.match(rule(".c-confirm > *"), /flex: none;/, "title, notes and buttons keep their height");
  const block = rule(".c-confirm > .c-confirm-text");
  assert.match(block, /flex: 1 1 auto;/, "only the text block gives way");
  assert.match(block, /overflow: auto;/);
  const pre = rule(".c-confirm-text pre");
  assert.match(pre, /white-space: pre-wrap;/);
  assert.match(pre, /overflow-wrap: anywhere;/, "a line with no spaces wraps instead of widening the dialog");
  assert.match(pre, /ui-monospace/);
  assert.match(
    rule(".c-confirm button:focus,\n.c-confirm-text:focus,\n.c-confirm-details:focus,\n.c-confirm-notes:focus"),
    /outline: 2px solid var\(--accent\);/,
  );
  // Long details or a long message cannot push the buttons out: each scrolls in a limited height.
  const limited = rule(".c-confirm-details,\n.c-confirm-notes");
  assert.match(limited, /max-height: min\(96px, 16vh\);/);
  assert.match(limited, /overflow: auto;/);
});

test("the live regions are never taken off the page by the style sheet", () => {
  const own = css.slice(css.indexOf("\n.c-confirm-backdrop {"), css.indexOf("/* Run history: state labels"));
  assert.doesNotMatch(own, /display:\s*none/);
  assert.match(
    rule(".c-confirm-notes p.c-confirm-same-run:empty,\n.c-confirm-notes p.c-confirm-live:empty"),
    /margin: 0;/,
  );
});

test("the dialog is drawn over every other layer of the app except the toasts", () => {
  const own = Number(/z-index: (\d+);/.exec(rule(".c-confirm-backdrop"))?.[1]);
  const others: number[] = [];
  for (const match of css.matchAll(/z-index:\s*(\d+)/g)) others.push(Number(match[1]));
  const sources = new URL("../../", import.meta.url);
  for (const name of readdirSync(sources, { recursive: true, encoding: "utf8" })) {
    // Other style sheets, and inline styles in components.
    const pattern = name.endsWith(".tsx") ? /zIndex:\s*(\d+)/g : name.endsWith(".css") ? /z-index:\s*(\d+)/g : null;
    if (pattern === null || name === "index.css") continue;
    for (const match of readFileSync(new URL(name, sources), "utf8").matchAll(pattern)) {
      others.push(Number(match[1]));
    }
  }
  const TOASTS = 9999;
  assert.ok(others.length > 20, "the scan found the app's layers");
  assert.equal(others.filter((value) => value === own).length, 1, "the dialog's own rule");
  const above = others.filter((value) => value > own);
  assert.ok(above.every((value) => value === TOASTS), `only the toasts are above ${own}: ${above.join(", ")}`);
  assert.ok(others.includes(1100) && own > 1100, "above the highest other dialog");
});

function tokens(blockStart: string): Record<string, string> {
  const start = css.indexOf(blockStart);
  assert.ok(start >= 0, blockStart);
  const found: Record<string, string> = {};
  for (const match of css.slice(start, css.indexOf("\n}", start)).matchAll(/(--[a-z-]+):\s*(#[0-9a-fA-F]{6});/g)) {
    found[match[1]] = match[2];
  }
  return found;
}

/** WCAG 2 relative luminance of a #rrggbb colour. */
function luminance(hex: string): number {
  const channel = (offset: number) => {
    const value = parseInt(hex.slice(offset, offset + 2), 16) / 255;
    return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * channel(1) + 0.7152 * channel(3) + 0.0722 * channel(5);
}

function contrast(foreground: string, background: string): number {
  const [light, dark] = [luminance(foreground), luminance(background)].sort((a, b) => b - a);
  return (light + 0.05) / (dark + 0.05);
}

test("text, buttons and the focus ring meet WCAG AA contrast in the light and the dark theme", (t) => {
  // The dialog's own rules take every colour from a token (the dimming backdrop aside).
  const own = css.slice(css.indexOf("\n.c-confirm-backdrop {"), css.indexOf("/* Run history: state labels"));
  assert.deepEqual(own.match(/#[0-9a-fA-F]{3,8}\b/g), null, "no fixed colour in the dialog's rules");
  const light = tokens(":root {");
  const dark = { ...light, ...tokens(':root[data-theme="dark"], body.dark {') };
  for (const [theme, token] of [
    ["light", light],
    ["dark", dark],
  ] as const) {
    // [what, foreground token, background token, smallest ratio allowed]
    const pairs: Array<[string, string, string, number]> = [
      ["title and Cancel label on the panel", "--text", "--bg", 4.5],
      ["sentence, details and notes on the panel", "--text-secondary", "--bg", 4.5],
      ["script text on its block", "--text", "--panel", 4.5],
      ["confirm button label on its fill", "--primary-ink", "--primary", 4.5],
      ["error message on the panel", "--danger", "--bg", 4.5],
      ["confirm button fill against the panel", "--primary", "--bg", 3],
      ["focus ring against the panel", "--accent", "--bg", 3],
    ];
    for (const [what, foreground, background, least] of pairs) {
      const ratio = contrast(token[foreground], token[background]);
      t.diagnostic(`${theme}: ${what}: ${foreground} on ${background} = ${ratio.toFixed(2)}:1`);
      assert.ok(ratio >= least, `${theme}: ${what} is ${ratio.toFixed(2)}:1, below ${least}:1`);
    }
  }
});

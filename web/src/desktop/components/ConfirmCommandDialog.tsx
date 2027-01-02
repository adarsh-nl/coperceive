// SPDX-License-Identifier: Apache-2.0
/**
 * The one confirmation dialog for anything the app runs on a server.
 *
 * It shows the exact text that will run (a job script or a command) as plain
 * text, says where it runs and what happens, and opens with the focus on
 * Cancel. Nothing in it confirms by itself: only a click or key press on the
 * confirm button does, and only once for each time the dialog is opened.
 *
 * The caller mounts the dialog to open it and unmounts it to close it. The
 * text is whatever the caller passes; the dialog never builds or edits it.
 */
import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import type React from "react";
import { createPortal } from "react-dom";
import { Button } from "./Button";

/** The text to confirm: still being fetched, ready, or not available. */
export type ConfirmCommandText =
  | { state: "loading" }
  | { state: "ready"; text: string }
  | { state: "failed"; message: string };

export interface ConfirmCommandDialogProps {
  /** The question, in sentence case: "Submit this job?". */
  title: string;
  /** The server the text runs on, as the user named it. */
  serverName: string;
  /**
   * What confirming does, as a clause that completes "On <server>, ..." with no
   * final full stop: "this sends the script below to the scheduler as one batch job".
   */
  effect: string;
  /** The exact text that will run. Confirm stays disabled until it is ready. */
  command: ConfirmCommandText;
  /**
   * What the text is, in sentence case: "Job script", "Command". Inside a sentence the
   * dialog writes it with a small first letter ("the job script") unless it starts with
   * an initialism ("SSH command" stays as it is).
   */
  commandLabel: string;
  /** The confirm button names the action ("Submit job"), never "OK" or "Yes". */
  confirmLabel: string;
  /** The confirm button's label while `onConfirm` is running ("Submitting…"). */
  busyLabel?: string;
  /**
   * Short facts the user should check with the text (resources, a commit, trust settings):
   * text, not controls. More than a few lines scroll inside their own block.
   */
  details?: React.ReactNode;
  /**
   * For a job: asked once each time the dialog opens, whether a job of the same run is already
   * queued or running. Resolves with what to say, "" for nothing, and must not reject. Confirm
   * waits for the answer, and is then enabled whatever it says.
   */
  sameRun?: () => Promise<string>;
  /**
   * Called at most once for each time the dialog is opened, with the text that
   * was on screen. Return a promise to keep both buttons disabled until the
   * action has ended. Close the dialog when it succeeded; when it failed, throw:
   * the dialog stays open, shows the error's message and moves the focus to Cancel.
   * A message that says "Choose Cancel" itself gives the next step; otherwise the dialog adds it.
   */
  onConfirm: (text: string) => void | Promise<void>;
  /** Cancel, Esc, or Enter while Cancel has the focus. Never called while `onConfirm` runs. */
  onCancel: () => void;
}

const FOCUS_STOPS =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

function focusStops(panel: HTMLElement): HTMLElement[] {
  return Array.from(panel.querySelectorAll<HTMLElement>(FOCUS_STOPS));
}

/**
 * Code points that take no space on screen and so could hide what the text does. A fixed
 * list, not every such character in Unicode: [first, last] of each range.
 */
const NO_SPACE_ON_SCREEN: ReadonlyArray<readonly [number, number]> = [
  [0x00, 0x08], // control characters; tab (09) and line feed (0A) are ordinary script text
  [0x0b, 0x1f], // more control characters: a terminal escape sequence starts with 1B
  [0x7f, 0x9f], // delete and the second control block
  [0xad, 0xad], // soft hyphen
  [0x061c, 0x061c], // Arabic letter mark (text direction)
  [0x180e, 0x180e], // Mongolian vowel separator
  [0x200b, 0x200f], // zero-width space and joiners, left-to-right and right-to-left marks
  [0x2028, 0x202e], // line and paragraph separators, text-direction embeddings and overrides
  [0x2060, 0x206f], // word joiner, invisible operators, text-direction isolates
  [0xfeff, 0xfeff], // zero-width no-break space (byte order mark)
  [0xe0000, 0xe007f], // tag characters
];

function hiddenCharacterCount(text: string): number {
  let count = 0;
  for (const character of text) {
    const code = character.codePointAt(0) ?? 0;
    if (NO_SPACE_ON_SCREEN.some(([first, last]) => code >= first && code <= last)) count += 1;
  }
  return count;
}

function lineCount(text: string): number {
  const body = text.endsWith("\n") ? text.slice(0, -1) : text;
  return body.split("\n").length;
}

/** "Job script" reads "the job script" in a sentence; "SSH command" keeps its capitals. */
function inSentence(label: string): string {
  return /^[A-Z][a-z]/.test(label) ? label.charAt(0).toLowerCase() + label.slice(1) : label;
}

export function ConfirmCommandDialog({
  title,
  serverName,
  effect,
  command,
  commandLabel,
  confirmLabel,
  busyLabel,
  details,
  sameRun,
  onConfirm,
  onCancel,
}: ConfirmCommandDialogProps) {
  const titleId = useId();
  const whereId = useId();
  const labelId = useId();
  const panelRef = useRef<HTMLDivElement>(null);
  const detailsRef = useRef<HTMLDivElement>(null);
  const notesRef = useRef<HTMLDivElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  // "idle" until the user confirms; then never "idle" again while this dialog is mounted.
  const [phase, setPhase] = useState<"idle" | "running" | "done">("idle");
  const [failure, setFailure] = useState("");
  // What is known of a job of the same run; null while the scheduler is asked.
  const [sameRunNote, setSameRunNote] = useState<string | null>(sameRun ? null : "");
  const askSameRun = useRef(sameRun);
  // The result of the last Copy and the text it was for: a new text starts again at "Copy".
  const [lastCopy, setLastCopy] = useState<{ text: string; done: boolean } | null>(null);
  const confirmedOnce = useRef(false);
  const mounted = useRef(false);
  const latest = useRef({ running: false, onCancel });
  useEffect(() => {
    latest.current = { running: phase === "running", onCancel };
  });

  const text = command.state === "ready" ? command.text : null;
  const hidden = useMemo(() => (text === null ? 0 : hiddenCharacterCount(text)), [text]);
  const lines = useMemo(() => (text === null ? 0 : lineCount(text)), [text]);
  const label = inSentence(commandLabel);
  const copied = lastCopy === null || lastCopy.text !== text ? "no" : lastCopy.done ? "yes" : "failed";

  // Once for each opening; an answer that comes after the dialog was closed is dropped.
  useEffect(() => {
    let open = true;
    void askSameRun.current?.().then((note) => {
      if (open) setSameRunNote(note);
    });
    return () => {
      open = false;
    };
  }, []);

  // Focus: Cancel on open, kept inside while open, back to the opener on close. One
  // effect, so the listeners are gone before the focus returns to the opener.
  useLayoutEffect(() => {
    mounted.current = true;
    const opener = document.activeElement as HTMLElement | null;
    const cancelIfIdle = () => {
      if (!latest.current.running) latest.current.onCancel();
    };
    // No key press goes on to the page behind or to a window shortcut (Ctrl+, opens
    // Settings) while the dialog is open. What the webview itself does with a key (a
    // button's click on Enter or Space, scrolling, copying a selection) is not affected.
    const keepKeyInside = (event: KeyboardEvent) => event.stopPropagation();
    const onKeyDown = (event: KeyboardEvent) => {
      const panel = panelRef.current;
      if (!panel) return;
      keepKeyInside(event);
      if (event.key === "Escape") {
        event.preventDefault();
        cancelIfIdle();
        return;
      }
      if (event.key === "Enter" && document.activeElement === cancelRef.current) {
        // Handled here, not left to the button's own click, so a held key cannot
        // close the dialog and re-open it through the opener over and over.
        event.preventDefault();
        if (!event.repeat) cancelIfIdle();
        return;
      }
      if (event.key === "Tab") {
        // Every step is taken here, not by the webview: which controls Tab visits by
        // default differs between webviews and system settings.
        event.preventDefault();
        const stops = focusStops(panel);
        const index = stops.indexOf(document.activeElement as HTMLElement);
        const next = event.shiftKey ? (index <= 0 ? stops.length - 1 : index - 1) : (index + 1) % stops.length;
        (stops[next] ?? panel).focus();
      }
    };
    // Focus that lands outside (a menu action, a script of the page behind) comes back, to Cancel.
    const onFocusIn = (event: FocusEvent) => {
      const panel = panelRef.current;
      const target = event.target as Node | null;
      if (!panel || !target || panel.contains(target)) return;
      const cancel = cancelRef.current;
      (cancel && !cancel.disabled ? cancel : panel).focus();
    };
    document.addEventListener("keydown", onKeyDown, true);
    document.addEventListener("keyup", keepKeyInside, true);
    document.addEventListener("focusin", onFocusIn);
    cancelRef.current?.focus();
    return () => {
      mounted.current = false;
      document.removeEventListener("keydown", onKeyDown, true);
      document.removeEventListener("keyup", keepKeyInside, true);
      document.removeEventListener("focusin", onFocusIn);
      if (!opener || !opener.isConnected || typeof opener.focus !== "function") return;
      opener.focus();
      if (document.activeElement === opener) return;
      // The opener could not take the focus: a caller that disables it while the action
      // runs enables it again in the render that removes this dialog, and that change
      // reaches the page only after this clean-up. Try once more when the render is done,
      // unless something else has taken the focus by then.
      queueMicrotask(() => {
        const active = document.activeElement;
        if (opener.isConnected && (active === null || active === document.body)) opener.focus();
      });
    };
  }, []);

  // The action has ended and the dialog is still open (it failed, or the caller did not
  // close it): Cancel is the way out, so it gets the focus and shows its ring.
  useLayoutEffect(() => {
    if (phase === "done") cancelRef.current?.focus();
  }, [phase]);

  // Details and messages are limited in height. One that has grown past its limit scrolls,
  // and is then a Tab stop so that the keyboard can scroll it. Measured after every render
  // and when the window changes size.
  useLayoutEffect(() => {
    const mark = () => {
      for (const block of [detailsRef.current, notesRef.current]) {
        if (!block) continue;
        if (block.scrollHeight > block.clientHeight) block.setAttribute("tabindex", "0");
        else block.removeAttribute("tabindex");
      }
    };
    mark();
    window.addEventListener("resize", mark);
    return () => window.removeEventListener("resize", mark);
  });

  const confirm = (event: React.MouseEvent) => {
    // The second click of a double click is not a decision: it may have started on the
    // button that opened this dialog, before the confirm button was under the pointer.
    // The first click of a pointer has a count of 1, a key press on the button 0.
    if (event.detail > 1) return;
    if (text === null || sameRunNote === null || confirmedOnce.current) return;
    confirmedOnce.current = true;
    latest.current = { ...latest.current, running: true };
    setPhase("running");
    // Both buttons are about to be disabled; keep the focus inside the dialog.
    panelRef.current?.focus();
    void (async () => {
      try {
        await onConfirm(text);
      } catch (error) {
        if (mounted.current) setFailure(error instanceof Error ? error.message : String(error));
      } finally {
        if (mounted.current) setPhase("done");
      }
    })();
  };

  const copy = () => {
    if (text === null) return;
    const clipboard = navigator.clipboard;
    if (!clipboard) {
      setLastCopy({ text, done: false });
      return;
    }
    void clipboard.writeText(text).then(
      () => setLastCopy({ text, done: true }),
      () => setLastCopy({ text, done: false }),
    );
  };

  return createPortal(
    // The dialog is drawn outside the page, but React still passes its clicks to the
    // page's own handlers (a row's click): stop them here. Key presses never get as far
    // as React (see keepKeyInside).
    <div className="c-confirm-backdrop" onClick={(event) => event.stopPropagation()}>
      <div
        ref={panelRef}
        className="c-confirm"
        role="alertdialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={whereId}
        aria-busy={command.state === "loading" || phase === "running"}
        tabIndex={-1}
      >
        <h2 id={titleId} className="c-confirm-title">
          {title}
        </h2>
        <p id={whereId} className="c-confirm-where">
          On <strong>{serverName}</strong>, {effect}.
        </p>
        {details ? (
          <div ref={detailsRef} className="c-confirm-details" role="group" aria-label="Details">
            {details}
          </div>
        ) : null}
        <div className="c-confirm-head">
          <span id={labelId} className="c-confirm-label">
            {commandLabel}
            {text === null ? "" : ` · ${lines} ${lines === 1 ? "line" : "lines"}`}
          </span>
          <Button type="button" size="sm" disabled={text === null} onClick={copy}>
            {copied === "yes" ? "Copied" : "Copy"}
          </Button>
        </div>
        <div
          className="c-confirm-text"
          role="region"
          aria-labelledby={labelId}
          tabIndex={text === null ? undefined : 0}
        >
          {text === null ? null : <pre dir="ltr">{text}</pre>}
        </div>
        <div ref={notesRef} className="c-confirm-notes" role="group" aria-label="Messages">
          {sameRun ? (
            // On the page from the start, so that the answer is read out when it comes.
            <p className="c-confirm-same-run" role="status">
              {failure
                ? ""
                : (sameRunNote ?? "Asking the scheduler whether a job of this run is already queued or running…")}
            </p>
          ) : null}
          {command.state === "loading" ? <p role="status">Loading the {label}…</p> : null}
          {command.state === "failed" ? (
            <p role="alert" className="is-danger">
              The {label} could not be loaded, so there is nothing to confirm. {command.message} Choose Cancel,
              fix the problem, then open this dialog again.
            </p>
          ) : null}
          {hidden > 0 ? (
            <p role="note">
              This text holds {hidden} {hidden === 1 ? "character that takes" : "characters that take"} no space
              on screen (such as control, zero-width or text-direction characters). Copy it into a plain-text
              editor to see {hidden === 1 ? "it" : "them"} before you confirm.
            </p>
          ) : null}
          {failure ? (
            <p role="alert" className="is-danger">
              {failure} Nothing more runs from this dialog.
              {failure.includes("Choose Cancel") ? null : " Choose Cancel, then try again."}
            </p>
          ) : null}
          <p className="c-confirm-live" role="status" aria-live="polite">
            {copied === "yes"
              ? `The ${label} is on the clipboard.`
              : copied === "failed"
                ? `The ${label} could not be copied. Select the text and copy it with the keyboard.`
                : ""}
          </p>
        </div>
        <div className="c-confirm-actions">
          <Button ref={cancelRef} type="button" disabled={phase === "running"} onClick={() => onCancel()}>
            Cancel
          </Button>
          <Button type="button" variant="primary" disabled={text === null || sameRunNote === null || phase !== "idle"} onClick={confirm}>
            {phase === "running" ? (busyLabel ?? confirmLabel) : confirmLabel}
          </Button>
        </div>
      </div>
    </div>,
    document.body,
  );
}

// SPDX-License-Identifier: Apache-2.0
/**
 * Shared links in the main window: asks the desktop shell for the link it holds (at start,
 * and on every `view-link` event) and acts on the outcome (viewLinks.ts).
 *
 * A link for a library scene opens it through `onOpenScene`, the call a click in the
 * Library makes, at once only when nothing is in its way: no scene is open, this window is
 * not at work (`working`), shows the Library with no form open (`occupied` otherwise) and
 * has no dialog that waits for an answer. Otherwise the link waits in a notice with an
 * "Open scene" button, because opening a scene stops the one that is open and takes this
 * window's pages, with what is half done in them, away. Every other link ends in a
 * sentence. The notice is not a dialog: it takes no focus and answers nothing, so a dialog
 * that is open stays as it is.
 *
 * Without `onOpenScene` (the main window's own viewer, where there is no Library) it shows
 * only the sentences: a link that was read waits for the Library, which the window's top
 * level brings forward for it.
 */
import { useEffect, useRef, useSyncExternalStore } from "react";
import type { ViewLocation } from "../viewer/viewLocation";
import { DESKTOP_VIEW_LINKS, LINK_WAITING, type ViewLinkInbox } from "./viewLinks";

const ASKING = '[role="dialog"][aria-modal="true"], [role="alertdialog"]';
const modalOpen = () => document.querySelector(ASKING) !== null;

export function ViewLinkNotice({
  onOpenScene,
  working,
  occupied = false,
  inbox = DESKTOP_VIEW_LINKS,
}: {
  onOpenScene?: (scenePath: string, location: ViewLocation) => void;
  working: boolean;
  occupied?: boolean;
  inbox?: ViewLinkInbox;
}) {
  const outcome = useSyncExternalStore(inbox.subscribe, inbox.current);
  const latest = useRef({ onOpenScene, held: working || occupied });
  useEffect(() => {
    latest.current = { onOpenScene, held: working || occupied };
  });

  useEffect(() => {
    let disposed = false;
    let stop: (() => void) | undefined;
    // First listen, then ask: a link that came before the listener was ready is waiting.
    void inbox
      .listen(() => void inbox.check())
      .then((unlisten) => {
        if (disposed) unlisten();
        else stop = unlisten;
      })
      .catch(() => undefined)
      .then(() => inbox.check());
    return () => {
      disposed = true;
      stop?.();
    };
  }, [inbox]);

  // Decided once for each link: open now, or wait for the button.
  useEffect(() => {
    const open = latest.current.onOpenScene;
    if (outcome === null || !("open" in outcome) || outcome.ask || inbox.current() !== outcome || !open) {
      return;
    }
    if (latest.current.held || modalOpen()) {
      inbox.ask();
    } else {
      inbox.clear();
      open(outcome.open.path, outcome.open.location);
    }
  }, [outcome, inbox]);

  if (outcome === null || ("open" in outcome && (!outcome.ask || !onOpenScene))) {
    return null;
  }
  const opener = onOpenScene;
  const openScene =
    "open" in outcome && opener
      ? () => {
          if (working || modalOpen()) return;
          inbox.clear();
          opener(outcome.open.path, outcome.open.location);
        }
      : null;
  return (
    <div
      className="app-toast view-link-notice"
      role="status"
      style={{ right: "auto", left: "50%", transform: "translateX(-50%)", maxWidth: "min(560px, 90vw)" }}
    >
      <span style={{ overflowWrap: "anywhere" }}>
        {"open" in outcome ? LINK_WAITING : outcome.message}
        {outcome.scene !== undefined && (
          <>
            {" Scene id in the link: "}
            <bdi>
              <code>{outcome.scene}</code>
            </bdi>
          </>
        )}
      </span>
      {openScene && (
        <button type="button" className="ghost" disabled={working} onClick={openScene}>
          Open scene
        </button>
      )}
      <button type="button" className="icon ghost" aria-label="Dismiss" onClick={() => inbox.clear()}>
        ×
      </button>
    </div>
  );
}

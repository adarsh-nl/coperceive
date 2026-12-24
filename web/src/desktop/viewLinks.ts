// SPDX-License-Identifier: Apache-2.0
/**
 * Shared links (`coperceive://open?…`) in the main window: what a link the desktop shell
 * handed over means for this library.
 *
 * The shell reads a link and keeps the result until the main window takes it. Here the
 * result is read a second time with the viewer's own rules and the scene is looked up in
 * the library list. The outcome is one of two things: the folder of a library scene to
 * open, with the place in it, or a sentence to show. A link can do nothing else. The
 * outcome waits in an inbox that outlives the Library shell, so a link is not lost when
 * the shell is removed while it asks.
 */
import { VIEW_LINK_PREFIX, parseViewLink } from "../viewer/viewLink";
import type { ViewLocation } from "../viewer/viewLocation";
import { getLibraryScenes, onViewLink, takeViewLink, type ViewLinkDelivery, type ViewLinkTaken } from "./local";

export const LINK_REFUSED =
  "This link couldn't be opened. It isn't a link that Coperceive made, or it was changed on the way. " +
  "Copy the link again with Copy link in the viewer, then open it again.";

export const LINK_NOT_READ = "A link was opened, but the app couldn't read it. Open the link again.";

export const SCENE_MISSING =
  "This scene isn't in your library. Add it under Get Data or Open Folder, then open the link again.";

export function sceneAmbiguous(count: number): string {
  return (
    `${count} scenes in your library have the id in this link, so the link can't say which one to open. ` +
    "Open the one you want from the Library."
  );
}

/** Beside the "Open scene" button, when a link's scene is not opened at once. */
export const LINK_WAITING =
  "A link asks to open a scene from your library. Opening it closes any scene that is open now. " +
  "Finish what you are doing in this window first, then choose Open scene.";

/**
 * A scene id from a link, cut for display. It is text from another program, so it is shown
 * apart from the app's own sentences (the notice puts it in its own element) and never whole
 * when it is long.
 */
export function shownSceneId(scene: string): string {
  const characters = Array.from(scene);
  return characters.length > 64 ? `${characters.slice(0, 64).join("")}…` : scene;
}

type ListedScene = { readonly scene_id: string; readonly path: string };

/**
 * The scene folder to open and the place in it, or what to say. `scene` is the link's
 * scene id for display. `ask`: the scene is opened only when the user chooses "Open scene".
 */
export type ViewLinkOutcome =
  | { open: { path: string; location: ViewLocation }; scene: string; ask: boolean }
  | { message: string; scene?: string };

/**
 * Judge a delivery against the library list. The scene is opened by its folder, as from the
 * Library, and is then the one scene the viewer shows; so the place handed on names the
 * time and the runs, not the scene. `sceneOpen`: a viewer window is open, so the user is
 * asked first.
 */
export function resolveViewLink(
  delivery: ViewLinkDelivery,
  scenes: readonly ListedScene[],
  sceneOpen = false,
): ViewLinkOutcome {
  const place = delivery.kind === "open" ? parseViewLink(VIEW_LINK_PREFIX + delivery.query) : null;
  if (!place || place.scene === undefined) {
    return { message: LINK_REFUSED };
  }
  const { scene: id, ...location } = place;
  const scene = shownSceneId(id);
  const matches = scenes.filter((item) => item.scene_id === id);
  if (matches.length === 0) {
    return { message: SCENE_MISSING, scene };
  }
  if (matches.length > 1) {
    return { message: sceneAmbiguous(matches.length), scene };
  }
  return { open: { path: matches[0].path, location }, scene, ask: sceneOpen };
}

/**
 * Whether the main window's top level brings the Library forward for a `view-link` event,
 * whose payload is the kind of delivery that waits in the shell. Only a link that was read
 * does: the Library takes it and opens its scene or asks. A refused link changes no page;
 * its notice is shown on the page the window is on, and the shell does not bring the
 * window to the front for it.
 */
export function linkNeedsLibrary(kind: unknown): boolean {
  return kind === "open";
}

/** The main window's top level on a `view-link` event: to the Library for a link that was read, nowhere else. */
export function routeForViewLinkEvent(kind: unknown, location: { hash: string }): void {
  if (linkNeedsLibrary(kind)) location.hash = "#/connect";
}

/** Where deliveries and the library list come from; a test passes its own. */
export interface ViewLinkSource {
  take: () => Promise<ViewLinkTaken | null>;
  listen: (callback: () => void) => Promise<() => void>;
  scenes: () => Promise<readonly ListedScene[]>;
}

/**
 * Take the waiting delivery, if any, and judge it. Null: nothing was waiting. The library
 * is listed only for a link that was read. Anything but a plain "no viewer window is open"
 * from the shell counts as an open scene.
 */
export async function takeViewLinkOutcome(source: ViewLinkSource): Promise<ViewLinkOutcome | null> {
  const taken = await source.take();
  if (taken === null) {
    return null;
  }
  const delivery: ViewLinkDelivery = taken.delivery ?? { kind: "refused" };
  return resolveViewLink(delivery, delivery.kind === "open" ? await source.scenes() : [], taken.scene_open !== false);
}

/** The newest outcome the window has not dealt with; a newer link replaces it. */
export interface ViewLinkInbox {
  current: () => ViewLinkOutcome | null;
  subscribe: (changed: () => void) => () => void;
  /** Ask the shell. What waits there replaces what waits here; nothing there changes nothing. */
  check: () => Promise<void>;
  /** The scene that waits is opened only by the "Open scene" button from now on. */
  ask: () => void;
  clear: () => void;
  listen: ViewLinkSource["listen"];
}

export function viewLinkInbox(source: ViewLinkSource): ViewLinkInbox {
  let waiting: ViewLinkOutcome | null = null;
  const watchers = new Set<() => void>();
  const set = (next: ViewLinkOutcome | null) => {
    waiting = next;
    watchers.forEach((changed) => changed());
  };
  return {
    current: () => waiting,
    subscribe: (changed) => {
      watchers.add(changed);
      return () => void watchers.delete(changed);
    },
    check: async () => {
      try {
        const outcome = await takeViewLinkOutcome(source);
        if (outcome !== null) set(outcome);
      } catch {
        set({ message: LINK_NOT_READ });
      }
    },
    ask: () => {
      if (waiting !== null && "open" in waiting) set({ ...waiting, ask: true });
    },
    clear: () => set(null),
    listen: source.listen,
  };
}

export const DESKTOP_VIEW_LINKS = viewLinkInbox({ take: takeViewLink, listen: onViewLink, scenes: getLibraryScenes });

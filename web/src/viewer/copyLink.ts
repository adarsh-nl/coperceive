// SPDX-License-Identifier: Apache-2.0

/**
 * The viewer's "Copy link" action (Export dialog): the shared link (viewLink.ts) of the
 * place shown goes to the clipboard. Whatever happens is said in words beside the button:
 * that the link was copied, why there is no link, or the link itself when the clipboard
 * refused it.
 */

import { buildViewLink } from "./viewLink";
import { cleanViewLocation, type ViewLocation } from "./viewLocation";
import { copyWebglDiagnostics as copyText } from "./webglDiagnostics";

export const LINK_HINT =
  "A coperceive:// link opens the desktop app at this scene, sample and run, in this viewpoint and box colouring.";

export const LINK_COPIED = "Link copied.";

export const NO_SCENE_TO_LINK = "There is no link yet, because no scene is shown. Open a scene, then choose Copy link.";

/** Beside the button before it is pressed: what a link is, or why the button cannot be pressed. */
export function linkHint(place: ViewLocation | null): string {
  return place === null ? NO_SCENE_TO_LINK : LINK_HINT;
}

const INSTEAD = "Share the scene id and the time in the status line instead.";

export const SCENE_NOT_LINKABLE =
  "This scene has no link: a link takes a scene id that is a plain folder name of at most 255 characters (no slash or " +
  `backslash, no leading dot, no two dots in a row, no control characters, not ending in .partial). ${INSTEAD}`;

export const LINK_TOO_LONG =
  "This place has no link: the names of its scene, runs and camera are too long for one (a link holds at most 512 " +
  `characters). ${INSTEAD}`;

export function linkNotCopied(link: string): string {
  return `The link couldn't be put on the clipboard. Select it here and copy it yourself: ${link}`;
}

/** `copied`: the link is on the clipboard. Otherwise `note` says what happened and what to do. */
export type CopyLinkResult = { copied: true; link: string } | { copied: false; note: string };

/** Copy the link of `place` (null: nothing is shown yet) with `copy`, the clipboard write. */
export async function copyViewLink(
  place: ViewLocation | null,
  copy: (text: string) => Promise<boolean> = copyText,
): Promise<CopyLinkResult> {
  if (place === null) {
    return { copied: false, note: NO_SCENE_TO_LINK };
  }
  const link = buildViewLink(place);
  if (link === null) {
    const named = cleanViewLocation(place).scene !== undefined;
    return { copied: false, note: named ? LINK_TOO_LONG : SCENE_NOT_LINKABLE };
  }
  let copied = false;
  try {
    copied = await copy(link);
  } catch {
    copied = false;
  }
  return copied ? { copied: true, link } : { copied: false, note: linkNotCopied(link) };
}

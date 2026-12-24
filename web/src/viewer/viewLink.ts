// SPDX-License-Identifier: Apache-2.0

/**
 * Shared links: `coperceive://open?scene=…&time_us=…&predictions=…&output=…&compare=…`,
 * then `&viewpoint=…&color_by=…&camera=…` for what the place is shown in.
 *
 * A link names a place in the viewer for the desktop app on another screen or another day.
 * Its query is the viewer's own place query (viewLocation.ts), written by the same
 * function, and it is read back by the same parser: a link is taken only when it is,
 * character for character, what `buildViewLink` writes for the place it names. So a link
 * has the eight keys in their fixed order, each at most once, a scene, a camera only with
 * the Camera viewpoint, upper-case percent-encoding, and nothing else; every other text is
 * refused as a whole.
 *
 * The desktop shell reads links with the same rules (src-tauri/src/view_link.rs).
 * tests/fixtures/view_location/links.json holds both to the same accepted and refused links.
 */

import { cleanViewLocation, formatViewLocation, parseViewLocation, type ViewLocation } from "./viewLocation";

/** The scheme, the one host and the start of the query. */
export const VIEW_LINK_PREFIX = "coperceive://open?";
/** The longest link that is written or read. */
export const VIEW_LINK_MAX_LENGTH = 512;

// The characters formatViewLocation writes.
const WRITTEN = /^[A-Za-z0-9._~%&=-]+$/;

/**
 * The link for a place, or null when there is none: the place names no scene (a link must
 * say which scene), or its names are so long that the link would pass the length limit.
 */
export function buildViewLink(place: ViewLocation): string | null {
  const clean = cleanViewLocation(place);
  if (clean.scene === undefined) {
    return null;
  }
  const link = VIEW_LINK_PREFIX + formatViewLocation(clean);
  return link.length <= VIEW_LINK_MAX_LENGTH ? link : null;
}

/** The place a link names, or null when the text is not a link in the one form that is read. */
export function parseViewLink(text: unknown): ViewLocation | null {
  if (typeof text !== "string" || text.length > VIEW_LINK_MAX_LENGTH || !text.startsWith(VIEW_LINK_PREFIX)) {
    return null;
  }
  const query = text.slice(VIEW_LINK_PREFIX.length);
  if (!WRITTEN.test(query)) {
    return null;
  }
  // The viewer's parser drops what it does not know or accept; writing the result again
  // shows whether anything was dropped, reordered or spelled another way.
  const place = parseViewLocation(`?${query}`);
  return place.scene !== undefined && formatViewLocation(place) === query ? place : null;
}

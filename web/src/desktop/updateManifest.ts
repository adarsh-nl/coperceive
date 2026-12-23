// SPDX-License-Identifier: Apache-2.0
/** Compare dotted numeric versions. Positive when `remote` is newer than `current`. */

export function compareVersions(current: string, remote: string): number {
  const parse = (value: string): number[] =>
    value
      .trim()
      .replace(/^v/i, "")
      .split(".")
      .map((part) => {
        const match = /^(\d+)/.exec(part);
        return match ? Number(match[1]) : 0;
      });
  const left = parse(current);
  const right = parse(remote);
  const width = Math.max(left.length, right.length);
  for (let index = 0; index < width; index += 1) {
    const delta = (right[index] ?? 0) - (left[index] ?? 0);
    if (delta !== 0) return delta;
  }
  return 0;
}

export interface UpdateOffer {
  readonly version: string;
  readonly notes: string;
  readonly url: string;
  readonly signature?: string;
}

export function parseUpdateManifest(
  data: unknown,
  currentVersion: string | null | undefined,
): UpdateOffer | null {
  if (!currentVersion || currentVersion.trim().length === 0) return null;
  if (!data || typeof data !== "object") return null;
  const record = data as Record<string, unknown>;
  const version = record.version;
  if (typeof version !== "string" || compareVersions(currentVersion, version) <= 0) {
    return null;
  }
  const notes = typeof record.notes === "string" ? record.notes : "";
  const platforms = record.platforms;
  if (!platforms || typeof platforms !== "object") return null;
  const darwin = (platforms as Record<string, unknown>)["darwin-aarch64"];
  if (!darwin || typeof darwin !== "object") return null;
  const url = (darwin as Record<string, unknown>).url;
  if (typeof url !== "string" || url.length === 0) return null;
  const signature =
    typeof (darwin as Record<string, unknown>).signature === "string"
      ? ((darwin as Record<string, unknown>).signature as string)
      : undefined;
  return { version, notes, url, signature };
}

export type SafeNoteSegment =
  | { readonly kind: "text"; readonly text: string }
  | { readonly kind: "link"; readonly label: string; readonly href: string };

const ALLOWED_NOTES_URL_PREFIX = "https://github.com/adarsh-nl/coperceive/";

/** Only allow https://github.com/adarsh-nl/coperceive/... URLs in release notes (G19 R2). */
export function isAllowedNotesUrl(raw: string): boolean {
  try {
    const parsed = new URL(raw);
    return (
      parsed.protocol === "https:" &&
      parsed.hostname === "github.com" &&
      parsed.href.startsWith(ALLOWED_NOTES_URL_PREFIX)
    );
  } catch {
    return false;
  }
}

const NOTE_LINK_PATTERN = /\[([^\]]+)\]\(([^)\s]+)\)|(https:\/\/github\.com\/adarsh-nl\/coperceive\/[^\s)]+)/g;

/**
 * Split release-notes text into inert plain-text spans and verified
 * `https://github.com/adarsh-nl/coperceive/...` links. Never interprets HTML
 * and leaves `javascript:`, `data:`, or external URLs as inert plain text.
 */
export function parseSafeNoteSegments(notes: string): SafeNoteSegment[] {
  const segments: SafeNoteSegment[] = [];
  let cursor = 0;
  for (const match of notes.matchAll(NOTE_LINK_PATTERN)) {
    const index = match.index ?? 0;
    if (index > cursor) {
      segments.push({ kind: "text", text: notes.slice(cursor, index) });
    }
    const mdLabel = match[1];
    const mdHref = match[2];
    const bareHref = match[3];
    if (mdLabel !== undefined && mdHref !== undefined) {
      if (isAllowedNotesUrl(mdHref)) {
        segments.push({ kind: "link", label: mdLabel, href: mdHref });
      } else {
        segments.push({ kind: "text", text: match[0] });
      }
    } else if (bareHref !== undefined) {
      const trimmed = bareHref.replace(/[.,;:!?]+$/, "");
      const trailing = bareHref.slice(trimmed.length);
      if (isAllowedNotesUrl(trimmed)) {
        segments.push({ kind: "link", label: trimmed, href: trimmed });
        if (trailing) segments.push({ kind: "text", text: trailing });
      } else {
        segments.push({ kind: "text", text: match[0] });
      }
    }
    cursor = index + match[0].length;
  }
  if (cursor < notes.length) {
    segments.push({ kind: "text", text: notes.slice(cursor) });
  }
  return segments;
}

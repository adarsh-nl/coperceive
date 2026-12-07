// SPDX-License-Identifier: Apache-2.0
/**
 * Pure helpers for browsing a remote server's data folders.
 *
 * The remote scan is metadata only and bounded; these helpers turn its JSON
 * into rows, breadcrumbs and plain-language explanations. They never invent a
 * path and never start work on the cluster: the Open action stays blocked until
 * the confirmed job-submission step exists.
 */
import type { FolderInfo, ScanDocument } from "./hpc";

/** Shown whenever the user tries to open a scanned scene: nothing starts yet. */
export const OPEN_BLOCKED_REASON =
  "Remote playback needs the confirmed job-submission step, which comes in the next slice. " +
  "Nothing was started on the cluster.";

export type BrowseRowKind = "scene" | "dataset" | "folder";

export interface BrowseRow {
  /** Path relative to the data root ("" is the root itself). */
  path: string;
  name: string;
  kind: BrowseRowKind;
  /** Plain-language detail for the badge line. */
  detail: string;
}

/**
 * Relative path segments that a scan may show, with empty and `..` segments
 * dropped so a hostile or broken reply can never walk above the data root.
 */
function safeParts(relativePath: string): string[] {
  const parts = relativePath.split("/");
  if (parts.some((part) => part === "..")) {
    // A scan never reports ".."; treat a hostile or broken reply as the root.
    return [];
  }
  return parts.filter((part) => part.length > 0 && part !== ".");
}

function nameFor(path: string): string {
  const parts = path.split("/").filter((part) => part.length > 0);
  return parts.length > 0 ? (parts[parts.length - 1] as string) : ".";
}

/** The scanned folder's path as a relative path ("" for the root). */
export function relativeBrowsePath(document: ScanDocument | null): string {
  if (!document) return "";
  const path = document.relative_path;
  return path === "." || path === "" ? "" : path;
}

/** The folder rows to show for a scan result: scenes first, then datasets, then folders. */
export function browseRows(document: ScanDocument | null): BrowseRow[] {
  if (!document) return [];
  const current = relativeBrowsePath(document);
  const rows: BrowseRow[] = [];
  for (const folder of document.folders) {
    if (folder.path === current || folder.path === ".") continue;
    const kind: BrowseRowKind = folder.is_scene
      ? "scene"
      : folder.dataset
        ? "dataset"
        : "folder";
    rows.push({
      path: folder.path,
      name: nameFor(folder.path),
      kind,
      detail: rowDetail(kind, folder),
    });
  }
  const order: Record<BrowseRowKind, number> = { scene: 0, dataset: 1, folder: 2 };
  return rows.sort((left, right) => {
    if (order[left.kind] !== order[right.kind]) return order[left.kind] - order[right.kind];
    return left.name.localeCompare(right.name);
  });
}

function rowDetail(kind: BrowseRowKind, folder: FolderInfo): string {
  if (kind === "scene") {
    return folder.scene_id ? `scene ${folder.scene_id}` : "scene";
  }
  if (kind === "dataset") {
    return `${folder.scene_count} scene${folder.scene_count === 1 ? "" : "s"}`;
  }
  const folders = `${folder.subfolder_count} folder${folder.subfolder_count === 1 ? "" : "s"}`;
  const files = `${folder.file_count} file${folder.file_count === 1 ? "" : "s"}`;
  return `${folders} · ${files}`;
}

/** Breadcrumbs from the data root to the current folder; the last one is current. */
export function browseCrumbs(
  root: string,
  relativePath: string,
): { label: string; path: string }[] {
  const crumbs = [{ label: root, path: "" }];
  const parts = safeParts(relativePath);
  let current = "";
  for (const part of parts) {
    current = current === "" ? part : `${current}/${part}`;
    crumbs.push({ label: part, path: current });
  }
  return crumbs;
}

/**
 * Whether a finished folder check may be shown and opened for the selected
 * folder. A check that is still running has no path yet, and one that finished
 * for another folder is stale: opening either would show a dataset whose scene
 * list and raw root do not belong to the folder on screen.
 */
export function detectionIsCurrent(
  detectedFor: string | null,
  selectedPath: string | null,
): boolean {
  return detectedFor !== null && selectedPath !== null && detectedFor === selectedPath;
}

/**
 * What the selected-folder inspector shows about the folder check:
 * - detected: the check finished for this folder and identified a dataset
 * - checking: the check is running now
 * - error: the check finished with an error
 * - none: the check finished and the folder is not a dataset we recognise
 * - idle: no check applies (no selection, or the folder cannot be checked)
 */
export type FolderCheckState = "detected" | "checking" | "error" | "none" | "idle";

export function folderCheckState(input: {
  detectedIsCurrent: boolean;
  detecting: boolean;
  detectError: string;
  checkedFor: string | null;
  selectedPath: string | null;
}): FolderCheckState {
  if (input.detectedIsCurrent) return "detected";
  if (input.detecting) return "checking";
  if (input.detectError) return "error";
  if (input.checkedFor !== null && input.checkedFor === input.selectedPath) return "none";
  return "idle";
}

/** The parent folder's relative path ("" at the root). */
export function parentBrowsePath(relativePath: string): string {
  const parts = safeParts(relativePath);
  parts.pop();
  return parts.join("/");
}

/** The child folder's relative path, for a folder row. */
export function childBrowsePath(relativePath: string, child: string): string {
  const parts = safeParts(child);
  const safeChild = parts.join("/");
  if (!safeChild) return safeParts(relativePath).join("/");
  const parent = safeParts(relativePath).join("/");
  return parent ? `${parent}/${safeChild}` : safeChild;
}

/** Plain-language note when a bound stopped the scan, or null. */
export function truncatedMessage(document: ScanDocument | null): string | null {
  if (!document || !document.truncated) return null;
  const reason = (document.truncated_reason ?? "").toLowerCase();
  if (reason.includes("time")) {
    return (
      `The scan stopped after ${document.timeout_s} s so the cluster's login node stays free. ` +
      "Showing what it read so far."
    );
  }
  if (reason.includes("entry")) {
    return (
      `This folder has more entries than one scan reads at once (${document.max_entries} per ` +
      "folder). Showing what it read so far."
    );
  }
  if (reason.includes("total")) {
    return (
      `This tree has more folders than one scan describes at once (${document.max_total}). ` +
      "Showing what it read so far."
    );
  }
  return `The scan stopped early${document.truncated_reason ? ` (${document.truncated_reason})` : ""}. Showing what it read so far.`;
}

/** One plain sentence for each entry the scan did not follow. */
export function skippedMessages(document: ScanDocument | null): string[] {
  if (!document) return [];
  return document.skipped.map((entry) => `${entry.path}: ${entry.reason}.`);
}

/** The absolute path of a folder: the data root joined with its relative path. */
export function joinBrowsePath(root: string, relativePath: string): string {
  const relative = safeParts(relativePath).join("/");
  if (!relative) return root;
  const base = root.replace(/\/+$/, "");
  return `${base}/${relative}`;
}

/** A data root without trailing slashes ("/" stays "/"). */
function normaliseRoot(root: string): string {
  const trimmed = root.trim().replace(/\/+$/, "");
  return trimmed === "" && root.trim().startsWith("/") ? "/" : trimmed;
}

/**
 * Where a typed or pasted path points: a data root and a path relative to it,
 * or a plain-language error.
 *
 * - An absolute path is accepted under one of the server's data roots; the
 *   longest matching root wins, and a root matches only on a whole folder name
 *   (`/data/cv` does not claim `/data/cv2`).
 * - A relative path is read from the current data root.
 * - `..`, `~` and line breaks are refused, as the backend refuses them.
 */
export function resolveTypedPath(
  roots: string[],
  currentRoot: string,
  typed: string,
): { root: string; relative: string } | { error: string } {
  const text = typed.trim();
  const usable = roots.filter((root) => root.trim().length > 0);
  if (/[\r\n]/.test(text)) {
    return { error: "A folder path is one line. Paste only the path." };
  }
  if (!text) {
    return { root: currentRoot, relative: "" };
  }
  const outside = () => ({
    error:
      `${text} is not inside this server's data folders (${usable.join(", ") || "none yet"}). ` +
      "Type a path inside one of them, or change the data folder: in Servers, choose Edit on this server, " +
      "set \"Data folder on the cluster\" to a folder that contains this path (saving replaces this server's data folders with that one), " +
      "choose Save server, then browse again.",
  });
  if (text.startsWith("~")) {
    // "~" is never expanded, so changing the data folder cannot help.
    return {
      error:
        `${text} starts with "~", which is not expanded. Type the folder's full path, starting with "/", ` +
        `inside this server's data folders (${usable.join(", ") || "none yet"}).`,
    };
  }
  const parts = text.split("/");
  if (parts.some((part) => part === "..")) {
    return { error: `${text}: type the folder's full path without "..".` };
  }
  const clean = parts.filter((part) => part.length > 0 && part !== ".");
  if (!text.startsWith("/")) {
    return { root: currentRoot, relative: clean.join("/") };
  }
  const absolute = `/${clean.join("/")}`;
  let best: { root: string; length: number; relative: string } | null = null;
  for (const root of usable) {
    const base = normaliseRoot(root);
    if (!base.startsWith("/")) continue;
    let relative: string | null = null;
    if (base === "/") {
      relative = clean.join("/");
    } else if (absolute === base) {
      relative = "";
    } else if (absolute.startsWith(`${base}/`)) {
      relative = absolute.slice(base.length + 1);
    }
    if (relative !== null && (best === null || base.length > best.length)) {
      best = { root, length: base.length, relative };
    }
  }
  if (!best) return outside();
  return { root: best.root, relative: best.relative };
}

/** The toolbar line while a folder is read: "Reading /data/cv… 3 s". */
export function readingLabel(fullPath: string, elapsedMs: number): string {
  const seconds = Math.max(0, Math.floor(elapsedMs / 1000));
  return `Reading ${fullPath}… ${seconds} s`;
}

/** False for a one-level listing's child whose subfolders and files were not counted. */
export function folderCountsKnown(folder: FolderInfo): boolean {
  return folder.counted !== false;
}

/**
 * Whether selecting this folder should run `dataset detect` on it. A Checkpoints
 * folder is never a dataset. A counted listing (older builds) recognised each
 * child, so a folder it did not recognise is not checked; a one-level listing
 * recognises no child, so the user's selection is what asks for the check.
 */
export function shouldDetectFolder(folder: FolderInfo): boolean {
  const label = folder.recognised ?? null;
  if (label?.startsWith("Checkpoints")) return false;
  if (label) return true;
  return !folderCountsKnown(folder);
}

/**
 * How long a selection must stay on a row before its `dataset detect` starts,
 * in ms. Every row of a one-level listing is uncounted and so checked, and each
 * check is a full coperceive start-up on the login node: such a row waits
 * longer, so stepping through rows starts no check until the user stops.
 */
export function detectDelayMs(folder: FolderInfo): number {
  return folderCountsKnown(folder) ? 150 : 600;
}

/** One-line summary of what a scan found, including that it was metadata only. */
export function scanSummary(document: ScanDocument | null): string {
  if (!document) return "No folder scanned yet.";
  const parts = [
    `${document.folder_count} folder${document.folder_count === 1 ? "" : "s"}`,
    `${document.scene_count} scene${document.scene_count === 1 ? "" : "s"}`,
    `${document.dataset_count} dataset${document.dataset_count === 1 ? "" : "s"}`,
  ];
  return `${parts.join(" · ")} read in ${Math.max(0, Math.round(document.elapsed_ms))} ms.`;
}

/** What a selected row is, for the selection line and the blocked Open button. */
export function selectionLabel(document: ScanDocument | null, path: string | null): string | null {
  if (!document || path === null || path === "") return null;
  const row = browseRows(document).find((candidate) => candidate.path === path);
  if (!row) return null;
  if (row.kind === "scene") return `Scene ${row.name}`;
  if (row.kind === "dataset") return `Dataset ${row.name} (${row.detail})`;
  return `Folder ${row.name}`;
}

/** True when the selected path is a scene folder; Open is still blocked in this slice. */
export function selectionIsScene(document: ScanDocument | null, path: string | null): boolean {
  if (!document || path === null) return false;
  return browseRows(document).some((row) => row.path === path && row.kind === "scene");
}

// SPDX-License-Identifier: Apache-2.0
/** The words and choices of the Library's dataset report (DatasetReport.tsx). */
import type { DatasetReport, DatasetStatsList } from "./local";

export type DatasetStatsEntry = DatasetStatsList["documents"][number];

/** The guide page that says how to write statistics and how to read the report. */
export const REPORT_GUIDE_URL = "https://adarsh-nl.github.io/coperceive/docs/guides/compare-datasets/";
/** The name the export offers; the file is the page `coperceive dataset diff --html` writes. */
export const REPORT_FILE_NAME = "dataset-comparison.html";
/**
 * The report's frame grants nothing: no script, no form, no pop-up, no navigation of the app,
 * and an origin of its own, so the page cannot reach the app or its server. The page itself has
 * no script and carries a policy that loads nothing; the frame is the second wall.
 */
export const REPORT_SANDBOX = "";

/** What a link of the report to one of its own sections starts with, and what it starts with in the frame. */
const SECTION_LINK = 'href="#';
const FRAMED_SECTION_LINK = 'href="about:srcdoc#';

/**
 * The report as its frame shows it. A page given to a frame as `srcdoc` resolves a link such
 * as `#s3` against the app's own address, so a click would load the app into the frame in place
 * of the report. `about:srcdoc#s3` is the frame's own address with that section, so the click
 * scrolls the frame. Only the frame's copy changes: the export is the page as
 * `coperceive dataset diff --html` writes it. The report escapes every quote that comes from
 * the data, so `href="#` occurs only in the report's own links.
 */
export function framedPage(html: string): string {
  return html.replaceAll(SECTION_LINK, FRAMED_SECTION_LINK);
}

/** How a document's folder is named in the list: `.` is the library folder itself. */
export function folderName(folder: string): string {
  return folder === "." ? "The library folder" : folder;
}

const count = (value: number, one: string, many: string) => `${value.toLocaleString("en")} ${value === 1 ? one : many}`;

/** What a usable document describes, in one line. */
export function documentLine(entry: DatasetStatsEntry): string {
  const totals = entry.totals;
  if (!totals) return "";
  const parts = [
    count(totals.scenes, "scene", "scenes"),
    count(totals.samples, "sample", "samples"),
    count(totals.agents, "agent", "agents"),
    count(totals.boxes, "box", "boxes"),
  ];
  const unreadable = entry.unreadable ?? 0;
  if (unreadable > 0) parts.push(`${count(unreadable, "folder", "folders")} left out as unreadable`);
  return parts.join(", ");
}

/** The chosen folders after one tick or untick: a new tick goes last, so the first tick stays the reference. */
export function toggleFolder(chosen: readonly string[], folder: string): string[] {
  return chosen.includes(folder) ? chosen.filter((item) => item !== folder) : [...chosen, folder];
}

/** The place of a chosen document in the comparison, in words; null when it is not chosen. */
export function placeLabel(chosen: readonly string[], folder: string): string | null {
  const place = chosen.indexOf(folder);
  if (place < 0) return null;
  return place === 0 ? "Reference" : `Compared, ${place + 1} of ${chosen.length}`;
}

/** The line above a report: what it compares and how many parts differ. */
export function reportSummary(report: DatasetReport): string {
  const [first, ...others] = report.labels;
  const parts = report.differing.length;
  const differ = parts === 0 ? "No part differs." : `${count(parts, "part differs", "parts differ")}.`;
  return `${others.join(", ")} compared with ${first}, the reference. ${differ}`;
}

/** Why the Show report button cannot be used yet, or null when it can. */
export function chooseHint(entries: readonly DatasetStatsEntry[], chosen: readonly string[]): string | null {
  const usable = entries.filter((entry) => entry.problem === null).length;
  if (usable < 2) return "Two usable statistics documents are needed for a report.";
  if (chosen.length < 2) return "Tick two or more statistics documents. The first one you tick is the reference.";
  return null;
}

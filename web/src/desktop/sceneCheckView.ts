// SPDX-License-Identifier: Apache-2.0
/**
 * The Library's result view of a scene check, as plain data: the findings of the CLI's
 * findings document (`coperceive-validate-findings-1`) grouped by check, in the order the
 * checks run, with the words shown for them. Nothing here adds to what the document says:
 * a level is the report's own word, a time is the finding's own, and a check that listed
 * nothing is named as such.
 */
import { formatClock } from "../viewer/playback";
import type { ViewLocation } from "../viewer/viewLocation";
import type { SceneCheckDocument, SceneFinding } from "./local";

/** The check of a finding whose scene could not be read: it comes before the six checks. */
export const READ_CHECK = "read";

const CHECK_LABELS: Readonly<Record<string, string>> = {
  [READ_CHECK]: "Reading the scene",
  time_sync: "Time sync and gaps",
  cross_sync: "Cross-agent sync",
  pose: "Pose sanity",
  altitude: "Altitude",
  agreement: "Cross-agent boxes",
  coverage: "Coverage",
};

/** The name shown for a check; a check this version does not know shows its own name. */
export function checkLabel(check: string): string {
  return CHECK_LABELS[check] ?? check;
}

/** The report's word for a level, written as a label: "hard_failure" is "Hard failure". */
export function levelLabel(level: string): string {
  const words = level.replace(/_/g, " ").trim();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : "Finding";
}

export interface FindingGroup {
  check: string;
  label: string;
  findings: SceneFinding[];
}

export interface GroupedFindings {
  /** Checks with at least one finding, in the order they run ("read" first). */
  groups: FindingGroup[];
  /**
   * The labels of the document's checks that listed nothing, in the order they run. Empty
   * when the scene could not be read: then no check ran.
   */
  quiet: string[];
}

/** The text of the error `checkScene` rejects with when the user stopped the check. */
export const CHECK_STOPPED = "The check was stopped. Nothing was saved.";

/**
 * The findings grouped by check. Groups follow the document's `checks` (after "read");
 * a check the document does not name comes last, in the order it first appears. Within a
 * group the findings keep the document's order (for pose warnings: largest value first).
 */
export function groupFindings(document: SceneCheckDocument): GroupedFindings {
  const order = [READ_CHECK, ...document.checks.filter((check) => check !== READ_CHECK)];
  for (const finding of document.findings) {
    if (!order.includes(finding.check)) order.push(finding.check);
  }
  const groups = order
    .map((check) => ({
      check,
      label: checkLabel(check),
      findings: document.findings.filter((finding) => finding.check === check),
    }))
    .filter((group) => group.findings.length > 0);
  const ran = document.summary.scenes_read !== 0;
  const quiet = ran
    ? document.checks.filter((check) => !groups.some((group) => group.check === check)).map(checkLabel)
    : [];
  return { groups, quiet };
}

function counted(count: number, word: string): string {
  return `${count} ${word.toLowerCase()}${count === 1 ? "" : "s"}`;
}

/** One line for the whole result: how many findings of each level, or that there are none. */
export function summaryText(document: SceneCheckDocument): string {
  if (document.findings.length === 0) return "No findings.";
  const levels: string[] = [];
  for (const finding of document.findings) {
    if (!levels.includes(finding.level)) levels.push(finding.level);
  }
  // Hard failures first, as the report lists them first; then the others as they appear.
  levels.sort((a, b) => Number(b === "hard_failure") - Number(a === "hard_failure"));
  const parts = levels.map((level) =>
    counted(document.findings.filter((finding) => finding.level === level).length, levelLabel(level)),
  );
  const joined = parts.length > 1 ? `${parts.slice(0, -1).join(", ")} and ${parts[parts.length - 1]}` : parts[0];
  return `${joined.charAt(0).toUpperCase()}${joined.slice(1)}.`;
}

/**
 * For the pose group when the report lists fewer pose warnings than it counted (it lists
 * at most 20 per scene, the largest first): "20 of 57 pose warnings are listed, …".
 * Null when every warning is listed.
 */
export function cappedNote(document: SceneCheckDocument): string | null {
  const { warning_count: count, warnings_listed: listed } = document.summary;
  if (!(listed < count)) return null;
  return `${listed} of ${count} pose warnings are listed, the largest first. The report counts the others without listing them.`;
}

/** The button of a finding with a time: "Go to 3.7 s", in the viewer's own clock. */
export function goToLabel(timeUs: number): string {
  return `Go to ${formatClock(timeUs)}`;
}

/**
 * Where "Go to" opens the viewer: at the finding's sample time. The viewer window opens on
 * the one scene that was checked, so the place needs no scene id. Null for a finding
 * without a time (a gap, a sync miss, an unreadable scene): it has nothing to go to.
 */
export function findingLocation(finding: SceneFinding): ViewLocation | null {
  return typeof finding.time_us === "number" ? { timeUs: finding.time_us } : null;
}

/** What "Save report" says when it is done: which two files, in which folder. */
export function savedText(saved: { folder: string; json: string; markdown: string }): string {
  const name = (path: string) => path.split(/[\\/]/).pop() ?? path;
  return `Saved ${name(saved.json)} and ${name(saved.markdown)} in ${saved.folder}.`;
}

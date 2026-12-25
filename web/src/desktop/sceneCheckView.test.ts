// SPDX-License-Identifier: Apache-2.0
/**
 * The Library's result view of a scene check, on the documents the CLI prints for five
 * synthetic scenes (tests/fixtures/scene_check/t1_documents.json, which
 * tests/test_validate_findings.py holds the real CLI to): a clean scene, a planted gap, a
 * pose jump, a camera without images and a scene the reader refuses.
 */
import test from "node:test";
import assert from "node:assert";
import { readFileSync } from "node:fs";
import type { SceneCheckDocument, SceneFinding } from "./local.ts";
import {
  CHECK_STOPPED,
  cappedNote,
  checkLabel,
  findingLocation,
  goToLabel,
  groupFindings,
  levelLabel,
  savedText,
  summaryText,
} from "./sceneCheckView.ts";

const DOCUMENTS = JSON.parse(
  readFileSync(new URL("../../../tests/fixtures/scene_check/t1_documents.json", import.meta.url), "utf8"),
) as Record<string, SceneCheckDocument>;

const ALL_CHECKS = ["Time sync and gaps", "Cross-agent sync", "Pose sanity", "Altitude", "Cross-agent boxes", "Coverage"];

test("a clean scene has no groups, says so, and names every check as quiet", () => {
  const document = DOCUMENTS.clean;
  assert.deepStrictEqual(groupFindings(document), { groups: [], quiet: ALL_CHECKS });
  assert.strictEqual(summaryText(document), "No findings.");
  assert.strictEqual(cappedNote(document), null);
});

test("a planted gap is one hard failure of the time sync check, with nothing to go to", () => {
  const { groups, quiet } = groupFindings(DOCUMENTS.gap);
  assert.deepStrictEqual(
    groups.map((group) => [group.check, group.label, group.findings.map((finding) => finding.message)]),
    [["time_sync", "Time sync and gaps", ["Missing frames: 1 (vehicle 1)."]]],
  );
  assert.deepStrictEqual(quiet, ALL_CHECKS.filter((label) => label !== "Time sync and gaps"));
  const [gap] = groups[0].findings;
  assert.strictEqual(levelLabel(gap.level), "Hard failure");
  assert.strictEqual(findingLocation(gap), null);
  assert.strictEqual(summaryText(DOCUMENTS.gap), "1 hard failure.");
});

test("a pose jump lists its three warnings in the report's order, each with Go to its time", () => {
  const document = DOCUMENTS.pose_jump;
  const { groups } = groupFindings(document);
  assert.strictEqual(groups.length, 1);
  const [pose] = groups;
  assert.strictEqual(pose.label, "Pose sanity");
  assert.deepStrictEqual(
    pose.findings.map((finding) => finding.kind),
    ["acceleration", "smoothed_acceleration", "speed"],
  );
  for (const finding of pose.findings) {
    assert.strictEqual(levelLabel(finding.level), "Warning");
    assert.strictEqual(finding.agent_id, "vehicle");
    // The viewer window opens on the checked scene: the place is its sample time only.
    assert.deepStrictEqual(findingLocation(finding), { timeUs: 200_000 });
    assert.strictEqual(goToLabel(finding.time_us ?? -1), "Go to 0.2 s");
  }
  assert.strictEqual(summaryText(document), "3 warnings.");
  assert.strictEqual(cappedNote(document), null);
});

test("a camera without images gives no finding: no check looks at sensors", () => {
  assert.deepStrictEqual(groupFindings(DOCUMENTS.missing_sensor), { groups: [], quiet: ALL_CHECKS });
  assert.strictEqual(summaryText(DOCUMENTS.missing_sensor), "No findings.");
});

test("a scene that cannot be read shows the read error first and names no check as quiet", () => {
  const { groups, quiet } = groupFindings(DOCUMENTS.unreadable);
  assert.deepStrictEqual(
    groups.map((group) => [group.check, group.label]),
    [["read", "Reading the scene"]],
  );
  assert.strictEqual(groups[0].findings[0].message, "The scene could not be read: file schema 99 != reader schema 1");
  assert.deepStrictEqual(quiet, [], "no check ran, so none is said to have found nothing");
  assert.strictEqual(summaryText(DOCUMENTS.unreadable), "1 hard failure.");
});

function finding(check: string, level: string, extra: Partial<SceneFinding> = {}): SceneFinding {
  return { check, level, kind: "k", scene_id: "s", message: `${check} ${level}`, ...extra };
}

function documentOf(findings: SceneFinding[], warnings = 0, listed = 0): SceneCheckDocument {
  return {
    schema: "coperceive-validate-findings-1",
    checks: ["time_sync", "cross_sync", "pose", "altitude", "agreement", "coverage"],
    summary: {
      scenes_read: 1,
      scenes_failed: 0,
      missing_frames: 0,
      warning_count: warnings,
      warnings_listed: listed,
      hard_failure_count: findings.filter((row) => row.level === "hard_failure").length,
    },
    findings,
  };
}

test("groups follow the order the checks run, whatever the order of the findings", () => {
  const document = documentOf([
    finding("pose", "warning", { time_us: 5 }),
    finding("cross_sync", "hard_failure", { agent_id: "uav" }),
    finding("future_check", "notice"),
    finding("time_sync", "hard_failure"),
    finding("pose", "warning", { time_us: 3 }),
  ]);
  const { groups, quiet } = groupFindings(document);
  assert.deepStrictEqual(
    groups.map((group) => [group.check, group.findings.length]),
    [
      ["time_sync", 1],
      ["cross_sync", 1],
      ["pose", 2],
      ["future_check", 1],
    ],
  );
  // Within a group the document's order is kept.
  assert.deepStrictEqual(groups[2].findings.map((row) => row.time_us), [5, 3]);
  // A check this version does not know shows its own name; a level its own word.
  assert.strictEqual(groups[3].label, "future_check");
  assert.strictEqual(checkLabel("future_check"), "future_check");
  assert.strictEqual(levelLabel("notice"), "Notice");
  assert.strictEqual(levelLabel("very_high"), "Very high");
  assert.strictEqual(levelLabel(""), "Finding");
  assert.deepStrictEqual(quiet, ["Altitude", "Cross-agent boxes", "Coverage"]);
  // Hard failures are counted first, then the other levels as they appear.
  assert.strictEqual(summaryText(document), "2 hard failures, 2 warnings and 1 notice.");
});

test("capped pose warnings say how many of how many are listed", () => {
  const listed = Array.from({ length: 20 }, (_, index) => finding("pose", "warning", { time_us: index }));
  const document = documentOf(listed, 57, 20);
  assert.strictEqual(
    cappedNote(document),
    "20 of 57 pose warnings are listed, the largest first. The report counts the others without listing them.",
  );
  assert.strictEqual(cappedNote(documentOf(listed, 20, 20)), null);
  assert.strictEqual(groupFindings(document).groups[0].findings.length, 20);
});

test("Go to uses the viewer's clock and a finding at time 0 still has a place", () => {
  assert.strictEqual(goToLabel(3_700_000), "Go to 3.7 s");
  assert.strictEqual(goToLabel(0), "Go to 0.0 s");
  assert.deepStrictEqual(findingLocation(finding("pose", "warning", { time_us: 0 })), { timeUs: 0 });
  assert.strictEqual(findingLocation(finding("cross_sync", "hard_failure", { agent_id: "uav" })), null);
});

test("Save report names both files and the folder they went to", () => {
  assert.strictEqual(
    savedText({
      folder: "/home/user/reports",
      json: "/home/user/reports/coperceive-validate.json",
      markdown: "/home/user/reports/coperceive-validate.md",
    }),
    "Saved coperceive-validate.json and coperceive-validate.md in /home/user/reports.",
  );
  assert.strictEqual(
    savedText({
      folder: "C:\\Users\\user\\reports",
      json: "C:\\Users\\user\\reports\\coperceive-validate.json",
      markdown: "C:\\Users\\user\\reports\\coperceive-validate.md",
    }),
    "Saved coperceive-validate.json and coperceive-validate.md in C:\\Users\\user\\reports.",
  );
});

test("the stopped text is the app's own", () => {
  // The engine rejects a stopped check with its STOPPED text; the view tells it apart by it.
  const rust = readFileSync(new URL("../../../src-tauri/src/scene_check.rs", import.meta.url), "utf8");
  assert.ok(rust.includes(`pub const STOPPED: &str = "${CHECK_STOPPED}";`), "scene_check.rs STOPPED");
});

// SPDX-License-Identifier: Apache-2.0
import test from "node:test";
import assert from "node:assert";
import {
  browseCrumbs,
  browseRows,
  childBrowsePath,
  detectDelayMs,
  detectionIsCurrent,
  folderCountsKnown,
  joinBrowsePath,
  OPEN_BLOCKED_REASON,
  parentBrowsePath,
  readingLabel,
  relativeBrowsePath,
  resolveTypedPath,
  shouldDetectFolder,
  scanSummary,
  selectionIsScene,
  selectionLabel,
  skippedMessages,
  truncatedMessage,
} from "./browse.ts";
import type { FolderInfo, ScanDocument } from "./hpc.ts";

function document(overrides: Partial<ScanDocument> = {}): ScanDocument {
  return {
    status: "ok",
    root: "/data/scenes",
    path: "/data/scenes",
    relative_path: ".",
    depth: 2,
    timeout_s: 10,
    max_entries: 200,
    max_total: 2000,
    elapsed_ms: 6.4,
    truncated: false,
    truncated_reason: null,
    folder_count: 5,
    scene_count: 1,
    dataset_count: 1,
    folders: [
      {
        path: ".",
        depth: 0,
        is_scene: false,
        scene_id: null,
        dataset: true,
        scene_count: 1,
        has_manifest: false,
        has_complete: false,
        subfolder_count: 3,
        file_count: 0,
      },
      {
        path: "Town03-000",
        depth: 1,
        is_scene: true,
        scene_id: "Town03-000",
        dataset: false,
        scene_count: 0,
        has_manifest: true,
        has_complete: true,
        subfolder_count: 0,
        file_count: 7,
      },
      {
        path: "datasets",
        depth: 1,
        is_scene: false,
        scene_id: null,
        dataset: true,
        scene_count: 2,
        has_manifest: false,
        has_complete: false,
        subfolder_count: 3,
        file_count: 0,
      },
      {
        path: "loose-folder",
        depth: 1,
        is_scene: false,
        scene_id: null,
        dataset: false,
        scene_count: 0,
        has_manifest: false,
        has_complete: false,
        subfolder_count: 0,
        file_count: 2,
      },
    ],
    scenes: [
      { path: "Town03-000", scene_id: "Town03-000", folder_name: "Town03-000" },
    ],
    datasets: [{ path: "datasets", scene_count: 2 }],
    skipped: [],
    ...overrides,
  };
}

test("rows show scenes first, then datasets, then plain folders, never the current folder", () => {
  const rows = browseRows(document());
  assert.deepStrictEqual(
    rows.map((row) => [row.name, row.kind]),
    [
      ["Town03-000", "scene"],
      ["datasets", "dataset"],
      ["loose-folder", "folder"],
    ],
  );
  assert.strictEqual(rows[0]?.detail, "scene Town03-000");
  assert.strictEqual(rows[1]?.detail, "2 scenes");
  assert.strictEqual(rows[2]?.detail, "0 folders · 2 files");
  assert.deepStrictEqual(browseRows(null), []);
});

test("breadcrumbs, parent and child paths never climb above the data root", () => {
  assert.deepStrictEqual(browseCrumbs("/data/scenes", ""), [
    { label: "/data/scenes", path: "" },
  ]);
  assert.deepStrictEqual(browseCrumbs("/data/scenes", "datasets/Town03-007"), [
    { label: "/data/scenes", path: "" },
    { label: "datasets", path: "datasets" },
    { label: "Town03-007", path: "datasets/Town03-007" },
  ]);
  assert.deepStrictEqual(browseCrumbs("/data/scenes", "../etc"), [
    { label: "/data/scenes", path: "" },
  ]);
  assert.strictEqual(parentBrowsePath("datasets/Town03-007"), "datasets");
  assert.strictEqual(parentBrowsePath("datasets"), "");
  assert.strictEqual(parentBrowsePath("../etc"), "");
  assert.strictEqual(parentBrowsePath("a/../../etc"), "");
  const nested = browseRows({
    ...document(),
    relative_path: ".",
    folders: [
      { path: ".", depth: 0, is_scene: false, scene_id: null, dataset: false, scene_count: 0, has_manifest: false, has_complete: false, subfolder_count: 1, file_count: 0 },
      { path: "griffin", depth: 1, is_scene: false, scene_id: null, dataset: false, scene_count: 0, has_manifest: false, has_complete: false, subfolder_count: 1, file_count: 0 },
      { path: "griffin/child", depth: 2, is_scene: false, scene_id: null, dataset: false, scene_count: 0, has_manifest: false, has_complete: false, subfolder_count: 0, file_count: 1 },
    ],
  });
  assert.deepStrictEqual(
    nested.map((row) => row.path).sort(),
    ["griffin", "griffin/child"],
  );
  assert.strictEqual(childBrowsePath("datasets", "Town03-007"), "datasets/Town03-007");
  assert.strictEqual(childBrowsePath("", "datasets"), "datasets");
  assert.strictEqual(childBrowsePath("datasets", "../escape"), "datasets");
  assert.strictEqual(childBrowsePath("datasets", "a/../../etc"), "datasets");
  assert.strictEqual(relativeBrowsePath(document()), "");
  assert.strictEqual(relativeBrowsePath(document({ relative_path: "datasets" })), "datasets");
});

test("a bound that stopped the scan is explained in plain words", () => {
  assert.strictEqual(truncatedMessage(null), null);
  assert.strictEqual(truncatedMessage(document()), null);
  const timeout = truncatedMessage(document({ truncated: true, truncated_reason: "timeout" }));
  assert.ok(timeout?.includes("stopped after 10 s"), timeout ?? "");
  assert.ok(timeout?.includes("login node stays free"), timeout ?? "");
  const entries = truncatedMessage(document({ truncated: true, truncated_reason: "entry limit" }));
  assert.ok(entries?.includes("200"), entries ?? "");
  const total = truncatedMessage(document({ truncated: true, truncated_reason: "total limit" }));
  assert.ok(total?.includes("2000"), total ?? "");
  const other = truncatedMessage(document({ truncated: true, truncated_reason: "weird" }));
  assert.ok(other?.includes("weird"), other ?? "");
});

test("skipped entries and the summary stay factual", () => {
  const skipped = skippedMessages(
    document({
      skipped: [{ path: "datasets/camera-link", reason: "symlink target is outside the data root" }],
    }),
  );
  assert.deepStrictEqual(skipped, [
    "datasets/camera-link: symlink target is outside the data root.",
  ]);
  assert.deepStrictEqual(skippedMessages(null), []);
  assert.strictEqual(scanSummary(document()), "5 folders · 1 scene · 1 dataset read in 6 ms.");
  assert.strictEqual(scanSummary(null), "No folder scanned yet.");
});

test("selection works but opening a scene stays blocked and says why", () => {
  assert.strictEqual(selectionLabel(document(), "Town03-000"), "Scene Town03-000");
  assert.strictEqual(selectionLabel(document(), "datasets"), "Dataset datasets (2 scenes)");
  assert.strictEqual(selectionLabel(document(), "loose-folder"), "Folder loose-folder");
  assert.strictEqual(selectionLabel(document(), null), null);
  assert.strictEqual(selectionLabel(document(), "../etc"), null);
  assert.strictEqual(selectionIsScene(document(), "Town03-000"), true);
  assert.strictEqual(selectionIsScene(document(), "datasets"), false);
  assert.ok(OPEN_BLOCKED_REASON.includes("confirmed job-submission step"), OPEN_BLOCKED_REASON);
  assert.ok(OPEN_BLOCKED_REASON.includes("Nothing was started"), OPEN_BLOCKED_REASON);
});


test("a folder check only applies to the folder it finished for", () => {
  const root = "/datasets/opencood";
  // The selected folder's check finished: its result may open the dataset.
  assert.equal(detectionIsCurrent(`${root}/v2v4real`, `${root}/v2v4real`), true);
  // Still "Checking what this folder holds…": nothing to open yet.
  assert.equal(detectionIsCurrent(null, `${root}/v2v4real`), false);
  // The user moved to another folder while the check ran: the old result is stale.
  assert.equal(detectionIsCurrent(`${root}/opv2v`, `${root}/v2v4real`), false);
  // No folder is selected.
  assert.equal(detectionIsCurrent(`${root}/v2v4real`, null), false);
  assert.equal(detectionIsCurrent(null, null), false);
});

const ROOTS = ["/data", "/data/cv/", "/data/cv/opencood"];

test("a typed absolute path resolves under the longest matching data folder", () => {
  assert.deepStrictEqual(resolveTypedPath(ROOTS, "/data", "/data/cv/opencood/opv2v"), {
    root: "/data/cv/opencood",
    relative: "opv2v",
  });
  assert.deepStrictEqual(resolveTypedPath(ROOTS, "/data", "/data/cv/griffin/"), { root: "/data/cv/", relative: "griffin" });
  assert.deepStrictEqual(resolveTypedPath(ROOTS, "/data", "/data/other//raw/./x"), { root: "/data", relative: "other/raw/x" });
});

test("a typed data folder itself resolves to its root, trailing slashes or not", () => {
  assert.deepStrictEqual(resolveTypedPath(ROOTS, "/data", "/data/cv"), { root: "/data/cv/", relative: "" });
  assert.deepStrictEqual(resolveTypedPath(ROOTS, "/data", "/data/cv///"), { root: "/data/cv/", relative: "" });
  assert.deepStrictEqual(resolveTypedPath(ROOTS, "/data", "  /data  "), { root: "/data", relative: "" });
});

test("a data folder matches only on a whole folder name", () => {
  // /data/cv must not claim /data/cv2: that falls back to /data.
  assert.deepStrictEqual(resolveTypedPath(ROOTS, "/data", "/data/cv2/x"), { root: "/data", relative: "cv2/x" });
  const outside = resolveTypedPath(["/data/cv"], "/data/cv", "/data/cv2/x");
  assert.ok("error" in outside);
});

test("a relative typed path is read from the current data folder", () => {
  assert.deepStrictEqual(resolveTypedPath(ROOTS, "/data/cv/", "griffin/raw/"), { root: "/data/cv/", relative: "griffin/raw" });
  assert.deepStrictEqual(resolveTypedPath(ROOTS, "/data", ""), { root: "/data", relative: "" });
});

test("a typed path outside the data folders, with '..' or '~' is refused in plain words", () => {
  const outside = resolveTypedPath(ROOTS, "/data", "/elsewhere/raw");
  assert.ok("error" in outside);
  assert.match(outside.error, /\/elsewhere\/raw is not inside this server's data folders \(\/data, \/data\/cv\/, \/data\/cv\/opencood\)/);
  assert.match(outside.error, /change the data folder: in Servers, choose Edit on this server, set "Data folder on the cluster" to a folder that contains this path \(saving replaces this server's data folders with that one\)/);
  const dots = resolveTypedPath(ROOTS, "/data", "/data/cv/../../etc");
  assert.ok("error" in dots);
  assert.match(dots.error, /without "\.\."/);
  assert.ok("error" in resolveTypedPath(ROOTS, "/data", "cv/../.."));
  const home = resolveTypedPath(ROOTS, "/data", "~/data");
  assert.ok("error" in home);
  assert.match(home.error, /~\/data starts with "~", which is not expanded\. Type the folder's full path, starting with "\/"/);
  assert.doesNotMatch(home.error, /change the data folder/);
  assert.ok("error" in resolveTypedPath(ROOTS, "/data", "/data/cv\n/data"));
});

test("full paths join a data folder and a relative path", () => {
  assert.strictEqual(joinBrowsePath("/data", ""), "/data");
  assert.strictEqual(joinBrowsePath("/data/", "cv/griffin"), "/data/cv/griffin");
  assert.strictEqual(joinBrowsePath("/", "data"), "/data");
  assert.strictEqual(joinBrowsePath("/data", "../etc"), "/data");
});

test("a folder being read says which one and for how long", () => {
  assert.strictEqual(readingLabel("/data/cv", 0), "Reading /data/cv… 0 s");
  assert.strictEqual(readingLabel("/data/cv", 3_900), "Reading /data/cv… 3 s");
  assert.strictEqual(readingLabel("/data/cv", -50), "Reading /data/cv… 0 s");
});

function child(overrides: Partial<FolderInfo>): FolderInfo {
  return {
    path: "x",
    depth: 1,
    is_scene: false,
    scene_id: null,
    dataset: false,
    scene_count: 0,
    has_manifest: false,
    has_complete: false,
    subfolder_count: 0,
    file_count: 0,
    recognised: null,
    ...overrides,
  };
}

test("uncounted children have no counts and are checked only when selected", () => {
  assert.strictEqual(folderCountsKnown(child({})), true, "older builds always count");
  assert.strictEqual(folderCountsKnown(child({ counted: true })), true);
  assert.strictEqual(folderCountsKnown(child({ counted: false })), false);
  // A one-level listing recognises no child: selecting it asks for the check.
  assert.strictEqual(shouldDetectFolder(child({ counted: false })), true);
  // A counted listing that did not recognise the folder: no check.
  assert.strictEqual(shouldDetectFolder(child({})), false);
  assert.strictEqual(shouldDetectFolder(child({ recognised: "OPV2V · test" })), true);
  assert.strictEqual(shouldDetectFolder(child({ recognised: "Checkpoints · 2" })), false);
  assert.strictEqual(shouldDetectFolder(child({ counted: false, recognised: "Checkpoints · 2" })), false);
});

test("an uncounted row waits longer before its check starts than a counted one", () => {
  // Every uncounted row is checked, and each check is a coperceive start-up on the login node.
  assert.strictEqual(detectDelayMs(child({ counted: false })), 600);
  assert.strictEqual(detectDelayMs(child({})), 150);
  assert.strictEqual(detectDelayMs(child({ counted: true, recognised: "OPV2V · test" })), 150);
});

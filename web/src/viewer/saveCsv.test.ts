// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import test from "node:test";

// The viewer window of the desktop app, as far as saving needs it: the commands it calls and what they answer.
const calls: { cmd: string; args: unknown }[] = [];
let picked: string | null = "/exports/list.csv";
let refusal = "";
(globalThis as unknown as Record<string, unknown>).window = {
  __COPERCEIVE_VIEWER_WINDOW__: true,
  __TAURI_INTERNALS__: {
    invoke: async (cmd: string, args: unknown) => {
      calls.push({ cmd, args });
      if (cmd === "plugin:viewer-bridge|viewer_pick_save_path") return picked;
      if (cmd !== "plugin:viewer-bridge|viewer_save_exported_file") throw new Error(`unexpected command ${cmd}`);
      if (refusal) throw refusal; // a command's error reaches the page as a plain text
      return picked;
    },
  },
};
const { saveCsv } = await import("./saveCsv.ts");

test("in the desktop app a CSV is written where the save dialog says, byte for byte", async () => {
  calls.length = 0;
  assert.equal(await saveCsv("a,µ\r\n", "failures-r-ranking.csv", "failure list"), "Saved the failure list to /exports/list.csv.");
  assert.deepEqual(calls, [
    { cmd: "plugin:viewer-bridge|viewer_pick_save_path", args: { defaultName: "failures-r-ranking.csv", extension: "csv" } },
    { cmd: "plugin:viewer-bridge|viewer_save_exported_file", args: { sourceRelative: undefined, bytes: [97, 44, 194, 181, 13, 10] } },
  ]);
});

test("a closed dialog writes nothing, and a refused write says why and what to do", async () => {
  picked = null;
  calls.length = 0;
  assert.equal(await saveCsv("a", "n.csv", "failure list"), "The failure list was not saved: no file was chosen.");
  assert.equal(calls.length, 1);
  picked = "/exports/list.csv";
  refusal = "the folder is read-only.";
  assert.equal(
    await saveCsv("a", "n.csv", "failure list", "or ask for fewer rows if it is too large"),
    "The failure list was not saved: the folder is read-only. Export it again and choose another folder, or ask for fewer rows if it is too large.",
  );
  // The groups do not depend on the rows asked for, so nothing is said about them.
  assert.equal(
    await saveCsv("a", "n.csv", "table of groups"),
    "The table of groups was not saved: the folder is read-only. Export it again and choose another folder.",
  );
});

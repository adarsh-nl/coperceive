// SPDX-License-Identifier: Apache-2.0
import { createHash } from "node:crypto";
import { existsSync, readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import type { Plugin } from "vite";
import { capsuleFileProblems, parseBoard, renderBoard } from "./src/leaderboard/render.ts";

/**
 * Writes dist/leaderboard/index.html from leaderboard/board.json and copies each capsule to
 * dist/leaderboard/capsules/. The build stops when an entry of leaderboard/capsules is not on
 * the board with the sha256 of its bytes, or the board lists a file that is not there
 * (`capsuleFileProblems`): the page shows only what `coperceive repro leaderboard check`
 * accepted.
 */
export function leaderboardPage(): Plugin {
  let root = process.cwd();
  return {
    name: "leaderboard-page",
    apply: "build",
    configResolved(config) {
      root = config.root;
    },
    generateBundle() {
      const folder = join(root, "leaderboard");
      const board = parseBoard(JSON.parse(readFileSync(join(folder, "board.json"), "utf8")));
      const capsules = join(folder, "capsules");
      const entries = new Map<string, string | null>();
      const files = new Map<string, Uint8Array>();
      if (existsSync(capsules)) {
        for (const entry of readdirSync(capsules, { withFileTypes: true })) {
          if (!entry.isFile()) {
            entries.set(entry.name, null);
            continue;
          }
          const bytes = readFileSync(join(capsules, entry.name));
          entries.set(entry.name, createHash("sha256").update(bytes).digest("hex"));
          files.set(entry.name, bytes);
        }
      }
      const problems = capsuleFileProblems(board, entries);
      if (problems.length > 0) {
        throw new Error(problems.join("\n"));
      }
      for (const table of board.tables) {
        for (const row of table.rows) {
          const bytes = files.get(row.file);
          if (bytes !== undefined) {
            this.emitFile({ type: "asset", fileName: `leaderboard/capsules/${row.file}`, source: bytes });
          }
        }
      }
      this.emitFile({ type: "asset", fileName: "leaderboard/index.html", source: renderBoard(board) });
    },
  };
}

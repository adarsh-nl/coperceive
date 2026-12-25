// SPDX-License-Identifier: Apache-2.0
import { createHash } from "node:crypto";
import { existsSync, readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import type { Plugin } from "vite";
import { type Board, capsuleFileProblems, parseBoard, renderBoard } from "./src/leaderboard/render.ts";

interface CheckedBoard {
  board: Board;
  files: Map<string, Uint8Array>;
}

/** Reads the board and every entry of the capsules folder; throws every problem found. */
function checkedBoard(root: string): CheckedBoard {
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
  return { board, files };
}

/**
 * Writes dist/leaderboard/index.html from leaderboard/board.json and copies each capsule to
 * dist/leaderboard/capsules/. The build stops when an entry of leaderboard/capsules is not on
 * the board with the sha256 of its bytes, or the board lists a file that is not there
 * (`capsuleFileProblems`): the page shows only what `coperceive repro leaderboard check`
 * accepted.
 *
 * The check runs in `buildStart`, before anything is bundled and before dist/ is emptied. When
 * a `buildStart` hook throws, Rollup hands that error to the `closeBundle` hooks and ignores
 * their own failures, so the build reports the refusal itself. Thrown in `generateBundle`, the
 * refusal was lost: Vite then closes the bundle in a `finally` block whose `closeBundle` calls
 * get no error and are not caught, so a failing one replaced it. The bytes checked here are the
 * bytes emitted.
 */
export function leaderboardPage(): Plugin {
  let root = process.cwd();
  let checked: CheckedBoard | null = null;
  return {
    name: "leaderboard-page",
    apply: "build",
    configResolved(config) {
      root = config.root;
    },
    buildStart() {
      checked = null;
      checked = checkedBoard(root);
    },
    generateBundle() {
      const { board, files } = checked ?? checkedBoard(root);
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

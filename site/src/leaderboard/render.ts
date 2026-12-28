// SPDX-License-Identifier: Apache-2.0
/**
 * The leaderboard page: one static HTML document rendered from site/leaderboard/board.json
 * at build time (site/vite-leaderboard.ts). `coperceive repro leaderboard build` writes the
 * board after checking every capsule; this module only shows it. The page has no script and
 * loads nothing, and it imports nothing of the landing page.
 */

export const BOARD_FORMAT = "coperceive-leaderboard";
export const BOARD_VERSION = 1;

export interface BoardRow {
  rank: number;
  file: string;
  file_sha256: string;
  card_id: string;
  /** Listed in site/leaderboard/maintainers.json: one of the project's own verified runs. */
  maintainers_run: boolean;
  plugin: string;
  model: string;
  map: (number | null)[];
  scenes_evaluated: number;
  gpu: string | null;
}

export interface BoardTable {
  dataset: { id: string; version: string | null };
  split: { name: string | null; scene_count: number; scene_ids_sha256: string };
  preset: {
    id: string;
    sha256: string;
    title: string;
    criterion: string;
    thresholds: number[];
    display_threshold: number;
  };
  rows: BoardRow[];
}

export interface Board {
  format: string;
  format_version: number;
  tables: BoardTable[];
}

/** The board document, or an Error that says what is wrong and what to run. */
export function parseBoard(value: unknown): Board {
  const board = value as Partial<Board> | null;
  if (!board || board.format !== BOARD_FORMAT || !Array.isArray(board.tables)) {
    throw new Error(
      `site/leaderboard/board.json is not a ${BOARD_FORMAT} document. ` +
        "Run `coperceive repro leaderboard build site/leaderboard` and commit board.json.",
    );
  }
  if (board.format_version !== BOARD_VERSION) {
    throw new Error(
      `site/leaderboard/board.json has format_version ${String(board.format_version)}; this ` +
        `site build reads version ${BOARD_VERSION}. Write it with the coperceive of this checkout.`,
    );
  }
  return board as Board;
}

/** The capsules folder's own note; the build skips it and hidden entries. */
export const CAPSULES_README = "README.md";

const REBUILD =
  "Run `coperceive repro leaderboard build site/leaderboard` and commit board.json with the capsules.";

/**
 * Whether the capsules folder is the one the board was built from. `entries` maps each entry
 * of site/leaderboard/capsules to the sha256 of its bytes, or to null when it is not a file.
 * README.md and hidden entries (a name that starts with ".") are skipped, as
 * `coperceive repro leaderboard check` skips them. Every other entry must be listed on the
 * board with that sha256, and every listed file must be there. Empty means the page may be
 * built.
 */
export function capsuleFileProblems(board: Board, entries: ReadonlyMap<string, string | null>): string[] {
  const listed = new Map<string, string>();
  for (const table of board.tables) {
    for (const row of table.rows) {
      listed.set(row.file, row.file_sha256);
    }
  }
  const problems: string[] = [];
  for (const name of [...entries.keys()].sort()) {
    if (name === CAPSULES_README || name.startsWith(".")) {
      continue;
    }
    const digest = entries.get(name);
    if (digest === null || digest === undefined) {
      problems.push(`site/leaderboard/capsules/${name} is not a file. Move it out of the capsules folder.`);
    } else if (listed.get(name) !== digest) {
      problems.push(`site/leaderboard/capsules/${name} is not on the board as it is. ${REBUILD}`);
    }
  }
  for (const name of [...listed.keys()].sort()) {
    if (!entries.has(name)) {
      problems.push(`site/leaderboard/board.json lists ${name}, which is not in capsules/. ${REBUILD}`);
    }
  }
  return problems;
}

const ESCAPES: Record<string, string> = {
  "&": "&amp;",
  "<": "&lt;",
  ">": "&gt;",
  '"': "&quot;",
  "'": "&#39;",
};

export function escapeHtml(text: string): string {
  return text.replace(/[&<>"']/g, (char) => ESCAPES[char]);
}

const CSP =
  "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'";

const CSS = `
:root { color-scheme: light dark; --bg: #ffffff; --fg: #1b1f24; --muted: #57606a;
  --line: #d0d7de; --band: #f3f5f7; --bar: #0969da; }
@media (prefers-color-scheme: dark) {
  :root { --bg: #14171c; --fg: #e6e9ee; --muted: #9aa4b2; --line: #39414d;
    --band: #1c2027; --bar: #58a6ff; } }
body { margin: 0 auto; max-width: 64rem; padding: 1.5rem; background: var(--bg);
  color: var(--fg); font: 15px/1.5 system-ui, sans-serif; }
h1 { font-size: 1.6rem; }
h2 { font-size: 1.25rem; margin-top: 2.2rem; padding-top: 1rem; border-top: 1px solid var(--line); }
.note { border-left: 4px solid var(--bar); background: var(--band); padding: 0.6rem 0.9rem; }
.wide { overflow-x: auto; }
table { border-collapse: collapse; margin: 0.5rem 0; font-variant-numeric: tabular-nums; }
caption { text-align: left; color: var(--muted); padding-bottom: 0.3rem; }
th, td { border-bottom: 1px solid var(--line); padding: 0.25rem 0.6rem; text-align: right;
  vertical-align: top; }
th:nth-child(2), td:nth-child(2) { text-align: left; }
code { font-size: 0.9em; }
.ours { display: block; font-size: 0.9em; }
a { color: inherit; }
a:focus-visible { outline: 2px solid var(--bar); outline-offset: 2px; }
`;

function short(hash: string): string {
  return hash.slice(0, 12);
}

function score(value: number | null): string {
  return value === null ? "none" : value.toFixed(4);
}

/** "at IoU 0.5" for an IoU criterion, "within 2 m (centre)" for a centre distance. */
export function atThreshold(criterion: string, threshold: number): string {
  if (criterion === "iou_bev") {
    return `at IoU ${threshold}`;
  }
  if (criterion === "centre") {
    return `within ${threshold} m (centre)`;
  }
  return `at ${threshold} (${criterion})`;
}

function scenes(count: number): string {
  return count === 1 ? "1 scene" : `${count} scenes`;
}

function heading(table: BoardTable): string {
  const version = table.dataset.version === null ? "" : ` ${table.dataset.version}`;
  return `${table.dataset.id}${version}, ${scenes(table.split.scene_count)}, ${table.preset.title}`;
}

/** The label of a row whose run is the project's own. Always words, never a colour alone. */
const MAINTAINERS_RUN = "Maintainers' run";

function renderTable(table: BoardTable, index: number): string {
  const preset = table.preset;
  const id = `table-${index + 1}`;
  const split = table.split.name === null ? "not recorded" : table.split.name;
  const columns = preset.thresholds
    .map((t) => `<th scope="col">mAP ${escapeHtml(atThreshold(preset.criterion, t))}</th>`)
    .join("");
  const rows = table.rows
    .map((row) => {
      const values = row.map.map((value) => `<td>${score(value)}</td>`).join("");
      const file = encodeURIComponent(row.file);
      const ours = row.maintainers_run ? `<span class="ours">${MAINTAINERS_RUN}</span>` : "";
      return (
        `<tr><td>${row.rank}</td>` +
        `<td>${escapeHtml(row.plugin)} <code>${escapeHtml(row.model)}</code>${ours}</td>${values}` +
        `<td>Measured</td><td>${row.scenes_evaluated}</td>` +
        `<td>${escapeHtml(row.gpu ?? "not recorded")}</td>` +
        `<td><a href="capsules/${escapeHtml(file)}">${escapeHtml(row.card_id)}</a></td></tr>`
      );
    })
    .join("\n");
  return `<section aria-labelledby="${id}">
<h2 id="${id}">${escapeHtml(heading(table))}</h2>
<p>Evaluation preset <strong>${escapeHtml(preset.title)}</strong> (<code>${escapeHtml(preset.id)}</code>,
sha256 <code>${escapeHtml(short(preset.sha256))}</code>), criterion <code>${escapeHtml(preset.criterion)}</code>.
Ranked by the pooled mean AP over all classes ${escapeHtml(atThreshold(preset.criterion, preset.display_threshold))}.</p>
<p>Scenes: split ${escapeHtml(split)}, ${scenes(table.split.scene_count)}, scene list sha256
<code>${escapeHtml(short(table.split.scene_ids_sha256))}</code>.</p>
<div class="wide"><table>
<caption>Results scored under the evaluation preset ${escapeHtml(preset.id)} only</caption>
<thead><tr><th scope="col">Rank</th><th scope="col">Model</th>${columns}<th scope="col">Value</th><th scope="col">Scenes scored</th><th scope="col">GPU</th><th scope="col">Capsule</th></tr></thead>
<tbody>
${rows}
</tbody>
</table></div>
</section>`;
}

const EMPTY = `<section aria-labelledby="empty" class="note">
<h2 id="empty">No results yet</h2>
<p>No result has been submitted yet, and none of the project's own runs has been added.</p>
</section>`;

const LABELS = `<p>A row marked <strong>${MAINTAINERS_RUN}</strong> is one of the project's own runs, checked
against an earlier run before it was added. Every other row was submitted by pull request.</p>`;

/** Shown with and without results: which of the project's own runs are left out, and why. */
const NOT_LISTED = `<section aria-labelledby="not-listed">
<h2 id="not-listed">Which runs are not listed</h2>
<p>The project's own runs on V2XSet are not listed: the project's dataset catalog records the
licence of that dataset's data as unknown. A run without a capsule is not listed either, because
every row links to its capsule. The Griffin <code>drone-side</code> model is not ranked: its boxes
come from the drone's cameras, and the other Griffin models give the boxes of the vehicle.</p>
</section>`;

/** The whole page. The same board always gives the same text. */
export function renderBoard(board: Board): string {
  const results = [LABELS, ...board.tables.map(renderTable)].join("\n");
  const body = `${board.tables.length === 0 ? EMPTY : results}\n${NOT_LISTED}`;
  return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="${CSP}">
<meta name="color-scheme" content="light dark">
<title>Coperceive leaderboard</title>
<style>${CSS}</style>
</head>
<body>
<main>
<p><a href="../">Coperceive</a></p>
<h1>Leaderboard</h1>
<p>Each table ranks results of one dataset, on one set of scenes, scored under one evaluation
preset. Results scored under different presets are never ranked together.</p>
<p>Every value is <strong>measured</strong>: it is the pooled score that the result's capsule
records, checked by <code>coperceive repro leaderboard check</code>. No value on this page comes
from a paper. Each capsule names the model and records the checkpoint and the list of scenes by
hash. Versions, the commit of the model's code and the hash of the plugin manifest are there only
when the run recorded them.</p>
<p><a href="../docs/guides/leaderboard/">How to submit a result</a></p>
${body}
</main>
</body>
</html>
`;
}

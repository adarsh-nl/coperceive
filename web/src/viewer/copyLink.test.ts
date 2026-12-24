// SPDX-License-Identifier: Apache-2.0
/**
 * The viewer's "Copy link" action: what goes to the clipboard, and what is said beside the
 * button when there is no link or the clipboard refuses. The clipboard is a function the
 * test passes in.
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import {
  LINK_COPIED,
  LINK_HINT,
  LINK_TOO_LONG,
  NO_SCENE_TO_LINK,
  SCENE_NOT_LINKABLE,
  copyViewLink,
  linkHint,
  linkNotCopied,
} from "./copyLink.ts";
import { parseViewLink } from "./viewLink.ts";

const PLACE = { scene: "Town03-000", timeUs: 200_000, predictions: "run-a", output: "vehicle|fused", compare: "run-b" };
const LINK = "coperceive://open?scene=Town03-000&time_us=200000&predictions=run-a&output=vehicle%7Cfused&compare=run-b";

function clipboard(answer: boolean | Error): { copy: (text: string) => Promise<boolean>; written: string[] } {
  const written: string[] = [];
  return {
    written,
    copy: async (text) => {
      written.push(text);
      if (answer instanceof Error) throw answer;
      return answer;
    },
  };
}

test("the link of the place shown goes to the clipboard, and it reads back as that place", async () => {
  const { copy, written } = clipboard(true);
  assert.deepEqual(await copyViewLink(PLACE, copy), { copied: true, link: LINK });
  assert.deepEqual(written, [LINK]);
  assert.deepEqual(parseViewLink(written[0]), PLACE);
  // Parts the place does not have are not in the link.
  assert.deepEqual(await copyViewLink({ scene: "demo-junction", timeUs: 0, predictions: undefined }, copy), {
    copied: true,
    link: "coperceive://open?scene=demo-junction&time_us=0",
  });
});

test("the words beside the button, before and after a copy, are plain and fixed", () => {
  assert.equal(
    LINK_HINT,
    "A coperceive:// link opens the desktop app at this scene, sample and run, in this viewpoint and box colouring.",
  );
  assert.equal(LINK_COPIED, "Link copied.");
  assert.equal(linkHint(PLACE), LINK_HINT);
});

test("while no scene is shown the line beside the disabled button says why and what to do", () => {
  assert.equal(linkHint(null), NO_SCENE_TO_LINK);
  assert.equal(NO_SCENE_TO_LINK, "There is no link yet, because no scene is shown. Open a scene, then choose Copy link.");
  // The viewer shows these words in the button's own row and keeps the button disabled.
  const viewer = readFileSync(new URL("./Viewer.tsx", import.meta.url), "utf8");
  assert.match(viewer, /className="ghost copy-link" onClick=\{copyLink\} disabled=\{placeShown === null\}/);
  assert.match(viewer, /\{linkNote \?\? linkHint\(placeShown\)\}/);
});

test("without a scene on screen nothing is copied and the note says what to do", async () => {
  const { copy, written } = clipboard(true);
  assert.deepEqual(await copyViewLink(null, copy), { copied: false, note: NO_SCENE_TO_LINK });
  assert.deepEqual(written, []);
  assert.match(NO_SCENE_TO_LINK, /no scene is shown\. Open a scene/);
});

test("a scene id that cannot be in a link, and names too long for one, are said in words", async () => {
  const { copy, written } = clipboard(true);
  for (const scene of ["a/b", "..", ".hidden", "scene.partial", "a\nb", "a".repeat(256)]) {
    assert.deepEqual(await copyViewLink({ scene, timeUs: 5 }, copy), { copied: false, note: SCENE_NOT_LINKABLE }, scene);
  }
  const long = { scene: "a".repeat(255), predictions: "b".repeat(255) };
  assert.deepEqual(await copyViewLink(long, copy), { copied: false, note: LINK_TOO_LONG });
  assert.deepEqual(await copyViewLink({ scene: "场".repeat(60) }, copy), { copied: false, note: LINK_TOO_LONG });
  assert.deepEqual(written, []);
  for (const note of [SCENE_NOT_LINKABLE, LINK_TOO_LONG]) {
    assert.match(note, /Share the scene id and the time in the status line instead\.$/);
  }
});

test("when the clipboard refuses or fails, the note shows the link to copy by hand", async () => {
  for (const answer of [false, new Error("NotAllowedError")]) {
    const { copy, written } = clipboard(answer);
    const result = await copyViewLink(PLACE, copy);
    assert.deepEqual(result, { copied: false, note: linkNotCopied(LINK) });
    assert.deepEqual(written, [LINK]);
  }
  assert.equal(
    linkNotCopied(LINK),
    `The link couldn't be put on the clipboard. Select it here and copy it yourself: ${LINK}`,
  );
});

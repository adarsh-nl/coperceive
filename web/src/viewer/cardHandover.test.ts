// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import test from "node:test";
import type { AddFields, BoxFields } from "./annotationEdit.ts";
import { boxName, CardHandover, lateText, outdatedText, typedLeft, typedText, type Form } from "./cardHandover.ts";

const FIELDS: BoxFields = { cx: "1", cy: "2", cz: "3", length: "4", width: "2", height: "1", yaw: "0", category: "car" };
const BOX = boxName(100, "a", "row:1");
const form = (cx: string): Form => ({ box: BOX, signature: "as drawn", fields: { ...FIELDS, cx }, initial: FIELDS, errors: {} });
const ADDING: AddFields = { ...FIELDS, agent: "a", track: "" };

test("only what was typed and not applied is kept", () => {
  assert.equal(typedLeft(" ", form("1"), null), null);
  assert.equal(typedLeft("why", form("1"), null)?.form, null);
  const all = typedLeft("why", form("9"), ADDING);
  assert.ok(all);
  assert.equal(
    typedText(all),
    "What you typed here and did not apply is back: the fields of a box at 100 µs (choose that box again to see what you typed), the form of a new box, the note.",
  );
});

test("values typed for a box that changed since are told, not dropped without a word", () => {
  assert.equal(outdatedText(form("9"), BOX, "as drawn"), null);
  assert.equal(outdatedText(form("1"), BOX, "drawn with other values"), null); // nothing was typed
  assert.equal(outdatedText(form("9"), boxName(100, "b", "row:1"), "another box"), null);
  assert.equal(outdatedText(null, BOX, "as drawn"), null);
  assert.equal(
    outdatedText({ ...form("9"), fields: { ...FIELDS, cx: "9", category: "" } }, BOX, "drawn with other values"),
    "This box changed after you typed here, so the fields show it as it is now. You had typed: x 9, was 1; class (empty), was car. Type it again if it still holds.",
  );
});

test("only a refusal says that nothing was written", () => {
  for (const what of ["change", "start"] as const) {
    assert.match(lateText(what, "a", "p", { status: 409, message: "It changed." }), /was not (written|started)[^.]*: It changed\./);
    for (const status of [0, 200, 500]) {
      const said = lateText(what, "a", "p", { status, message: "No answer." });
      assert.match(said, /^The app could not confirm .* scene a.*: No answer\. Open that scene/);
      assert.doesNotMatch(said, /not (written|started)/);
    }
  }
});

test("typed values belong to one patch of one scene and are given back once", () => {
  const handover = new CardHandover();
  const typed = typedLeft("why", null, null);
  handover.keepTyped("a", "p", typed);
  assert.equal(handover.takeTyped("b", "p"), null);
  assert.equal(handover.takeTyped("a", "q"), null);
  assert.equal(handover.takeTyped("a", "p"), typed);
  assert.equal(handover.takeTyped("a", "p"), null);
});

test("a change written after its scene was left takes its values and its note away", () => {
  const handover = new CardHandover();
  handover.keepTyped("a", "p", typedLeft("why", form("9"), ADDING));
  handover.applied("a", "p", "form");
  assert.deepEqual(handover.takeTyped("a", "p"), { note: "", form: null, adding: ADDING });
  handover.keepTyped("a", "p", typedLeft("why", form("9"), null));
  handover.applied("a", "p", "form");
  assert.equal(handover.takeTyped("a", "p"), null);
});

test("a wish is for one scene, is taken once, and ends when another scene arrives", () => {
  const handover = new CardHandover();
  const wanted = { sceneId: "b", patchId: "p", said: "Opened.", suggestedId: "" };
  handover.want(wanted);
  assert.equal(handover.take("a"), null);
  handover.arrived("b");
  assert.equal(handover.take("b"), wanted);
  assert.equal(handover.take("b"), null);
  handover.want(wanted);
  handover.arrived("c");
  assert.equal(handover.take("b"), null);
});

test("notices are kept until they are dismissed, and listeners hear of both", () => {
  const handover = new CardHandover();
  let heard = 0;
  const leave = handover.subscribe(() => (heard += 1));
  handover.notice("first");
  handover.notice("second");
  assert.deepEqual(handover.notices(), ["first", "second"]);
  handover.clearNotices();
  assert.deepEqual([handover.notices(), heard], [[], 3]);
  leave();
  handover.notice("third");
  assert.equal(heard, 3);
});

test("the card is closed until it is shown, and stays as it was left", () => {
  const handover = new CardHandover();
  let heard = 0;
  handover.subscribe(() => (heard += 1));
  assert.equal(handover.isShown(), false);
  handover.show(true);
  handover.arrived("b"); // the card of the next scene
  assert.deepEqual([handover.isShown(), heard], [true, 1]);
  handover.show(false);
  assert.deepEqual([handover.isShown(), heard], [false, 2]);
});

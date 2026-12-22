// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import test from "node:test";
import {
  AGENT_COLOUR_NOTE,
  AGENT_COLOUR_OPTIONS,
  SEEN_BY_FIGURE_NOTE,
  VIEWER_AGENT_COLOURS,
  figureBoxColour,
  figureColourFields,
  isAgentColourMode,
} from "./exportColours.ts";

test("the export dialog starts in the viewer's mode: one colour per agent", () => {
  assert.equal(VIEWER_AGENT_COLOURS, "agent");
  assert.deepEqual(AGENT_COLOUR_OPTIONS, [
    { value: "agent", label: "Agent" },
    { value: "type", label: "Type" },
  ]);
  assert.equal(AGENT_COLOUR_OPTIONS[0]?.value, VIEWER_AGENT_COLOURS);
  for (const option of AGENT_COLOUR_OPTIONS) {
    assert.ok(AGENT_COLOUR_NOTE.includes(`${option.label} gives each agent`), option.label);
  }
});

test("only type and agent are colour modes", () => {
  assert.equal(isAgentColourMode("type"), true);
  assert.equal(isAgentColourMode("agent"), true);
  for (const other of ["class", "seen", "Agent", ""]) {
    assert.equal(isAgentColourMode(other), false);
  }
});

test("a figure request carries the box colouring and the agent colour mode separately", () => {
  assert.deepEqual(figureColourFields("agent", "agent"), { color_by: "agent", agent_colors: "agent" });
  assert.deepEqual(figureColourFields("class", "agent"), { color_by: "class", agent_colors: "agent" });
  assert.deepEqual(figureColourFields("class", "type"), { color_by: "class", agent_colors: "type" });
  assert.deepEqual(figureColourFields("agent", "type"), { color_by: "agent", agent_colors: "type" });
});

test("Seen by is never sent to the server, which only draws agent or class boxes", () => {
  assert.equal(figureBoxColour("seen"), "agent");
  assert.deepEqual(figureColourFields("seen", "agent"), { color_by: "agent", agent_colors: "agent" });
  assert.deepEqual(figureColourFields("seen", "type"), { color_by: "agent", agent_colors: "type" });
  assert.match(SEEN_BY_FIGURE_NOTE, /Seen by/);
  assert.match(SEEN_BY_FIGURE_NOTE, /agent's colour/);
});

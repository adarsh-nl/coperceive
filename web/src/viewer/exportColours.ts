// SPDX-License-Identifier: Apache-2.0
/**
 * How an exported figure colours agents, and what the export dialog sends for it.
 *
 * The 3D view gives every agent its own colour (agentPalette.ts). A figure can do the
 * same ("agent", from the same palette file), or give each agent the colour of its type
 * ("type", what figures did before the choice existed). This is separate from the
 * toolbar's "Colour by", which only decides what boxes take their colour from.
 */

export type AgentColourMode = "type" | "agent";

/** The choices of "Colour agents by" in the export dialog, the viewer's own mode first. */
export const AGENT_COLOUR_OPTIONS: readonly { value: AgentColourMode; label: string }[] = [
  { value: "agent", label: "Agent" },
  { value: "type", label: "Type" },
];

/** The dialog starts in the viewer's mode, and the viewer always colours agent by agent. */
export const VIEWER_AGENT_COLOURS: AgentColourMode = "agent";

export function isAgentColourMode(value: string): value is AgentColourMode {
  return value === "type" || value === "agent";
}

/** The line under the dialog's figure buttons that says what the two choices do. */
export const AGENT_COLOUR_NOTE =
  "Colour agents by: Agent gives each agent the colour it has in this view. Type gives each agent the colour of its type.";

/** Added to that line while the viewer colours boxes by who sees them. */
export const SEEN_BY_FIGURE_NOTE =
  "Figures cannot show Seen by colours, so their boxes take the agent's colour.";

/**
 * The box colouring a figure can draw for the toolbar's "Colour by" choice. A figure has
 * no "Seen by" colours, so that choice draws boxes in their agent's colour.
 */
export function figureBoxColour(colorBy: "agent" | "class" | "seen"): "agent" | "class" {
  return colorBy === "class" ? "class" : "agent";
}

/** The two colour fields of a bird's-eye or camera-overlay request. */
export function figureColourFields(
  colorBy: "agent" | "class" | "seen",
  agentColours: AgentColourMode,
): { color_by: "agent" | "class"; agent_colors: AgentColourMode } {
  return { color_by: figureBoxColour(colorBy), agent_colors: agentColours };
}

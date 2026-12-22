// SPDX-License-Identifier: Apache-2.0
import palette from "../../../coperceive/agent_palette.json";

/**
 * Agent colour. This is the one table every viewer site reads: lidar points, boxes
 * coloured by agent, frustums, trails, the drone leader line, the agent-list
 * swatches, the legend, the radar dots, the camera overlays and the telemetry dot.
 *
 * The colours themselves are written once, in `coperceive/agent_palette.json`, which
 * the Python exports read too (`coperceive/agent_palette.py`), so a figure exported
 * with "Colour agents by: Agent" matches this view. Do not spell a colour out here:
 * `tests/test_agent_palette.py` fails if this file contains one.
 *
 * The eight colours are Okabe-Ito / Wong (as in `coperceive/plot_style.py`) with
 * black swapped for a light neutral, because they are drawn on the always-dark 3D
 * canvas, radar and camera overlays. The slot order puts the best-separated
 * colours first, so scenes with 2, 3 or 4 agents get the most distinct subsets.
 *
 * A slot is a pure function of the scene's agent set (`summary.agents`, never a
 * frame's agents): agents sort by type (vehicle, uav, infrastructure, other) and
 * then by id the way `coperceive/adapters/naming.py` `_order_key` does (integer
 * ids numerically first, the rest after them by code point). The first eight get
 * slots 0..7; every agent after them shares `AGENT_FALLBACK`.
 *
 * Contrast (WCAG 1.4.11, 3:1 on the dark surfaces) and colour-vision distance
 * (Machado 2009 protan/deutan/tritan, OKLab) are checked in agentPalette.test.ts.
 */

/** Type order for slots and the legend (vehicle, uav, infrastructure, other); an unknown type sorts with the last. */
export const AGENT_TYPE_ORDER: readonly string[] = palette.type_order;

/** Slot order: yellow, blue, vermillion, sky blue, orange, bluish green, reddish purple, light neutral. */
export const AGENT_PALETTE: readonly string[] = palette.slots;

/** The ninth and later agents of a scene share this grey (distinct from all eight slots). */
export const AGENT_FALLBACK: string = palette.fallback;

export type AgentInk = {
  /** `#rrggbb`, for CSS and SVG. */
  readonly css: string;
  /** The same colour as a number, for THREE. */
  readonly hex: number;
  /** Palette slot 0..7, or null for the fallback grey. */
  readonly slot: number | null;
};

/** `agent_id -> ink` for one scene's agent set. */
export type AgentInks = ReadonlyMap<string, AgentInk>;

type AgentLike = { agent_id: string; agent_type: string };

function inkOf(css: string, slot: number | null): AgentInk {
  return { css, hex: Number.parseInt(css.slice(1), 16), slot };
}

const FALLBACK_INK: AgentInk = inkOf(AGENT_FALLBACK, null);

const INTEGER_ID = /^[+-]?\d+$/;

function typeRank(agentType: string): number {
  const rank = AGENT_TYPE_ORDER.indexOf(agentType);
  return rank >= 0 ? rank : AGENT_TYPE_ORDER.length - 1;
}

/** naming.py `_order_key`: integer ids numerically first, then the rest; ties by the raw id. */
export function compareAgentIds(a: string, b: string): number {
  const numericA = INTEGER_ID.test(a);
  const numericB = INTEGER_ID.test(b);
  if (numericA !== numericB) {
    return numericA ? -1 : 1;
  }
  if (numericA) {
    const delta = Number(a) - Number(b);
    if (delta !== 0) {
      return delta < 0 ? -1 : 1;
    }
  }
  return a < b ? -1 : a > b ? 1 : 0;
}

/** The scene's agents in slot order (type, then id), each id once. */
export function agentOrder<T extends AgentLike>(agents: readonly T[]): T[] {
  const sorted = [...agents].sort(
    (a, b) => typeRank(a.agent_type) - typeRank(b.agent_type) || compareAgentIds(a.agent_id, b.agent_id),
  );
  const seen = new Set<string>();
  return sorted.filter((agent) => {
    if (seen.has(agent.agent_id)) {
      return false;
    }
    seen.add(agent.agent_id);
    return true;
  });
}

/** One scene's colours. Pass `summary.agents`: the same agent set gives the same map in any order. */
export function agentColors(agents: readonly AgentLike[]): Map<string, AgentInk> {
  const inks = new Map<string, AgentInk>();
  agentOrder(agents).forEach((agent, index) => {
    const css = AGENT_PALETTE[index];
    inks.set(agent.agent_id, css === undefined ? FALLBACK_INK : inkOf(css, index));
  });
  return inks;
}

/** An agent's ink; an id outside the scene's agent set (a frame-only agent) gets the fallback grey. */
export function agentInk(inks: AgentInks, agentId: string): AgentInk {
  return inks.get(agentId) ?? FALLBACK_INK;
}

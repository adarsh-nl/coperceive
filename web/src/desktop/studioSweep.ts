// SPDX-License-Identifier: Apache-2.0
/**
 * The fault studio's faults as a sweep: every fault on screen becomes a field with one value,
 * and the user then adds values to the one to compare. The viewer asks here whether the faults
 * fit in a sweep, and Sweeps fills its form in with the same answer (`useStudioSweep.ts`).
 */
import { AGENT_FIELDS, ALL_AGENT_FIELDS, AXES } from "../viewer/faultStudio";
import { readFaultText } from "./experimentBuilder";
import type { AgentFault, AgentRow } from "./sweepArrayPlan";
import { agentFault, axisLabel, faultValues } from "./sweepResults";

const NOT_A_SWEEP = "These faults cannot be made a sweep.";

/** The largest number and the most digits after the point that a sweep's request takes. */
const WHOLE_LIMIT = 1e9;
const DECIMALS = 9;

/** The number without an exponent, as the app's request takes it; null when that would change it. */
export function plainNumber(value: number): string | null {
  if (Math.abs(value) >= WHOLE_LIMIT) return null;
  const text = value.toFixed(DECIMALS).replace(/\.?0+$/, "");
  return Number(text) === value ? text : null;
}

/** The fields of one agent in coperceive's order; a path starts with one of them. */
const AGENT_ORDER = [...AGENT_FIELDS.map((field) => field.key), "sensor_dropout", "lidar_calibration"];

/** Where a fault stands within its agent and sensor: its field, then the part, then the axis. */
function rank({ path: [field, , part, axis] }: AgentFault): number {
  const inner = part === undefined ? 0 : (part === "offset" ? 0 : AXES.length) + AXES.findIndex((name) => name === axis);
  return AGENT_ORDER.indexOf(field) * 100 + inner;
}

const byText = (a: string, b: string): number => (a < b ? -1 : a > b ? 1 : 0);
const inOrder = (a: AgentFault, b: AgentFault): number =>
  byText(a.agent, b.agent) ||
  (a.path[0] === b.path[0] ? byText(a.path[1] ?? "", b.path[1] ?? "") : 0) ||
  rank(a) - rank(b);

/** The fields of a sweep, each with the one value of the fault studio, as the form holds them. */
export interface SweepFaults {
  axes: Record<string, string>;
  agents: AgentRow[];
  seed: string;
}

/**
 * The form's fields for coperceive's own fault text, or why these faults are no sweep. A shared
 * field keeps its 0: a set field makes its random draws also at 0.
 */
export function sweepFaults(spec: string): SweepFaults | { error: string } {
  const read = readFaultText(spec);
  const values = faultValues(spec);
  if ("error" in read) return read;
  const blocks = Object.entries((read.fault.agents ?? {}) as Record<string, { drop?: unknown }>);
  const dropped = blocks.find(([, block]) => block.drop === true);
  if (dropped) {
    return {
      error:
        `${NOT_A_SWEEP} A sweep varies numbers, so it cannot leave an agent out: clear Leave the agent out for ` +
        `${dropped[0]}, or use Agent dropout or Most agents.`,
    };
  }
  if (values === null) return { error: `${NOT_A_SWEEP} The app could not read them. Change a fault, wait for its preview, then try again.` };
  if (read.seed >= WHOLE_LIMIT) {
    return {
      error: `${NOT_A_SWEEP} The seed is ${read.seed}: a sweep takes a whole number of at most 9 digits. Choose a smaller seed.`,
    };
  }
  const axes: Record<string, string> = {};
  const agents: AgentRow[] = [];
  for (const [name, text] of Object.entries(values)) {
    if (name === "seed") continue;
    const plain = plainNumber(Number(text));
    if (plain === null) {
      // As the fault studio calls the field; its unit tells the two fields called Latency apart.
      const shared = ALL_AGENT_FIELDS.find((field) => field.key === name);
      const label = shared ? `${shared.label} (${shared.unit})` : axisLabel(name);
      return {
        error: `${NOT_A_SWEEP} ${label} is ${text}: a sweep takes at most 9 digits before and 9 after the point. Round it.`,
      };
    }
    const single = agentFault(name);
    if (single) agents.push({ ...single, values: plain });
    else axes[name] = plain;
  }
  return { axes, agents: agents.sort(inOrder), seed: String(read.seed) };
}

/** Why a scene with this id cannot be in a sweep's list of scene ids; "" when it can. */
export function sweepScene(sceneId: string): string {
  if (sceneId.includes(",")) {
    return "This scene's id has a comma, which --scene-ids reads as two scenes. Prepare the scene under another id.";
  }
  if (sceneId.startsWith("-") || sceneId.trim() !== sceneId) {
    return (
      "This scene's id cannot be passed to a sweep: it starts with a dash or has a space at an end. Prepare the scene " +
      "under another id."
    );
  }
  return "";
}

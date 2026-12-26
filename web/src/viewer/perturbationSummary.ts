// SPDX-License-Identifier: Apache-2.0
import type { RunInfo } from "./predictionTypes";

const METRES = new Set(["x", "y", "z"]);
const SPEC_KEYS = new Set(["format", "format_version", "agents"]);

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isSet(value: unknown): boolean {
  return value !== null && value !== undefined;
}

/** `x 0.5 m, yaw 10°` for the six axes of a pose offset or a calibration; `per` is "" or "/s". */
function axes(values: Record<string, unknown>, per = ""): string {
  return Object.entries(values)
    .filter(([, value]) => isSet(value))
    .map(([axis, value]) => `${axis} ${String(value)}${METRES.has(axis) ? " m" : "°"}${per}`)
    .join(", ");
}

/** The faults of one agent in words, in the order the spec defines them. */
function agentFaults(faults: Record<string, unknown>): string[] {
  const phrases: string[] = [];
  const offset: Record<string, unknown> = {};
  for (const axis of ["x", "y", "z", "yaw"]) {
    if (isSet(faults[`pose_offset_${axis}`])) offset[axis] = faults[`pose_offset_${axis}`];
  }
  if (Object.keys(offset).length > 0) phrases.push(`pose offset (${axes(offset)})`);
  if (isSet(faults.time_offset_ms)) phrases.push(`time offset ${String(faults.time_offset_ms)} ms`);
  if (isObject(faults.sensor_dropout)) {
    for (const [sensor, share] of Object.entries(faults.sensor_dropout)) {
      const percent = typeof share === "number" ? `${Math.round(share * 1000) / 10}%` : String(share);
      phrases.push(`${sensor} dropout ${percent}`);
    }
  }
  if (isObject(faults.lidar_calibration)) {
    for (const [sensor, error] of Object.entries(faults.lidar_calibration)) {
      if (!isObject(error)) continue;
      if (isObject(error.offset)) phrases.push(`${sensor} calibration offset (${axes(error.offset)})`);
      if (isObject(error.drift_per_s)) {
        phrases.push(`${sensor} calibration drift (${axes(error.drift_per_s, "/s")})`);
      }
    }
  }
  const known = /^(pose_offset_(x|y|z|yaw)|time_offset_ms|sensor_dropout|lidar_calibration)$/;
  for (const [key, value] of Object.entries(faults)) {
    // A field this version does not know is named, never printed as raw JSON.
    if (!known.test(key) && isSet(value)) phrases.push(isObject(value) ? key : `${key}=${String(value)}`);
  }
  return phrases;
}

/**
 * One line for the perturbation (fault) spec of a run, from `run.json`
 * `provenance.perturbation`; "" when the run has none.
 *
 * A version 1 spec is the flat object of eight fields and reads `key=value, ...`, as it
 * always did. A version 2 spec also has `agents`, the faults of named agents: its flat
 * fields read the same way, and each agent follows in words, for example
 * `seed=7; agent car-2: pose offset (x 0.5 m, yaw 10°), lidar dropout 50%`.
 */
export function perturbationSummary(run: RunInfo | null | undefined): string {
  return faultSpecSummary(run?.run.provenance?.perturbation);
}

/** The same line for a fault spec object itself (the experiment builder reads one from its text). */
export function faultSpecSummary(spec: unknown): string {
  if (!isObject(spec)) return "";
  const blocks: unknown = spec.agents;
  const flat = Object.entries(spec)
    .filter(([key, value]) => isSet(value) && !(isObject(blocks) && SPEC_KEYS.has(key)))
    .map(([key, value]) => (isObject(value) ? key : `${key}=${String(value)}`))
    .join(", ");
  if (!isObject(blocks)) return flat;
  const parts = flat === "" ? [] : [flat];
  for (const [agent, faults] of Object.entries(blocks)) {
    if (isObject(faults)) parts.push(`agent ${agent}: ${agentFaults(faults).join(", ")}`);
  }
  return parts.join("; ");
}

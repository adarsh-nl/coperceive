// SPDX-License-Identifier: Apache-2.0
/**
 * Fusion weights among a run's feature maps (docs/viewer.md, "Fusion weights"): for each
 * agent, its share in the fusion at every cell, from 0 to 1. What the share is a share of
 * depends on how the model fuses, so the legend names it (docs/spec/feature-capture.md).
 */
import type { FeatureFrame, FeatureIndex, FeaturePlane, PlaneChoice } from "./featureMaps.ts";

export type FusionMeasure = "fused_share" | "attention_share" | "channel_share";

/** What a frame's weight planes hold, or why it has none (`measure` null, `reason` set). */
export type FusionWeights = { measure: FusionMeasure | null; layer: string | null; reason: string | null };

/** "weight:<id>" is the map choice for one agent's share in the fusion. */
export const WEIGHT_PREFIX = "weight:";
export const CONTRIBUTION_GUIDE_URL = "https://adarsh-nl.github.io/coperceive/docs/guides/agent-contribution/";

/** Under every weight legend, before the link to the guide: words that hold for all three
 * measures (an attention share does not say where the fused value comes from). */
export const WEIGHT_CAUTION = "It describes one step inside the model. It is not a proof that the agent helped:";

const MEASURE_TEXT: Record<FusionMeasure, string> = {
  fused_share: "Share of the fused value that comes from this agent",
  attention_share:
    "Share of each cell's attention that goes to this agent, in the window attention of the last fusion block (later steps also shape the fused value)",
  channel_share: "Share of the channels whose fused value is this agent's (the model keeps the largest value per channel)",
};

/** Whether `value` is a frame's `weights`; absent or null for maps saved without them. */
export function isFusionWeights(value: unknown): value is FusionWeights | null | undefined {
  if (value === null || value === undefined) return true;
  const weights = value as Partial<FusionWeights>;
  return weights.measure === null ? typeof weights.reason === "string" : typeof weights.measure === "string" && Object.hasOwn(MEASURE_TEXT, weights.measure);
}

/** The legend's line for a weight plane of `index`: what the number is, and its range. */
export function weightLegend(index: FeatureIndex, plane: FeaturePlane): string {
  const measure = index.frames.find((frame) => frame.planes.includes(plane))?.weights?.measure;
  const what = measure ? MEASURE_TEXT[measure] : "Share of the fusion that goes to this agent";
  return `${what}: 0 to 1 for every agent and sample; darker is lower and 0 is not drawn. The agents' shares at a cell add up to 1.`;
}

/** Why the scene's maps come without fusion weights; empty when some sample has them. */
export function weightsNote(index: FeatureIndex): string {
  if (index.frames.length === 0 || index.frames.some((frame) => frame.weights?.measure)) return "";
  const reason = index.frames.find((frame) => frame.weights?.reason)?.weights?.reason;
  if (reason) return `Fusion weights not available: ${reason.trim().replace(/[.\s]*$/, "")}.`;
  return "These maps were saved without fusion weights, by an earlier version of Coperceive or of the model plugin. To save them, update both and run this scene again with --capture-features and --force.";
}

/** The note for a sample that has maps, but not the chosen one. */
export function missingPlaneNote(frame: FeatureFrame, choice: PlaneChoice): string {
  const reason = choice.startsWith(WEIGHT_PREFIX) ? frame.weights?.reason : null;
  if (reason) return `No fusion weights at this sample: ${reason.trim().replace(/[.\s]*$/, "")}. Choose another map.`;
  return "This sample's map has no plane for the chosen agent: the run saved none for it at this time. Choose another map.";
}

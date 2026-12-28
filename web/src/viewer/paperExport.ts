import { VIEWER_AGENT_COLOURS, type AgentColourMode } from "./exportColours.ts";

export const PAPER_METRICS = [
  { id: "precision", label: "Precision" },
  { id: "recall", label: "Recall" },
  { id: "ap", label: "Average precision" },
] as const;

export type PaperMetricId = (typeof PAPER_METRICS)[number]["id"];

export type PaperOptions = {
  decimals: number;
  boldBest: boolean;
  includeCounts: boolean;
  metrics: PaperMetricId[];
  qualitative: boolean;
  allowGriffin: boolean;
  allowCarla: boolean;
  /** How the qualitative frames colour agents; starts in the viewer's mode. */
  agentColours: AgentColourMode;
  /** Also draw run A beside run B for the qualitative frame, when a run B is compared. */
  bothRuns: boolean;
  /** The radius field as it is typed: metres around the output's agent the two-run panels
   * show. Empty shows every judged box. */
  bothRunsRadius: string;
};

/** The compared run (run B) and the output the viewer shows, for the two-run figures. */
export type PaperComparison = { against: string; agentId: string; source: string };

export type PaperFrame = {
  scene_id: string;
  time_us: number;
  agent_id?: string;
  sensor_id?: string;
};

export type PaperRequest = {
  run_id: string | null;
  decimals: number;
  bold_best: boolean;
  include_counts: boolean;
  metrics: string[];
  qualitative: boolean;
  allow_datasets: string[];
  frames: PaperFrame[];
  agent_colors: AgentColourMode;
  /** Set only with two-run figures: run B, and the output they show. */
  against?: string;
  agent_id?: string;
  source?: string;
  /** Set only with two-run figures of a limited radius. */
  radius_m?: number;
};

export function defaultPaperOptions(): PaperOptions {
  return {
    decimals: 3,
    boldBest: true,
    includeCounts: true,
    metrics: ["precision", "recall", "ap"],
    qualitative: false,
    allowGriffin: false,
    allowCarla: false,
    agentColours: VIEWER_AGENT_COLOURS,
    bothRuns: false,
    bothRunsRadius: "",
  };
}

/** The radius that is typed: any number above 0, as the command takes it, or null for an
 * empty field. Otherwise what is wrong with it. */
export function checkRadius(text: string): { radiusM: number | null; error: string | null } {
  if (text.trim() === "") {
    return { radiusM: null, error: null };
  }
  const value = Number(text);
  if (Number.isFinite(value) && value > 0) {
    return { radiusM: value, error: null };
  }
  return {
    radiusM: null,
    error: "The radius must be a number above 0, for example 40 or 12.5. Leave it empty to show every judged box.",
  };
}

function radiusField(text: string): { radius_m?: number } {
  const { radiusM, error } = checkRadius(text);
  if (error !== null) {
    throw new Error(error);
  }
  return radiusM === null ? {} : { radius_m: radiusM };
}

export function clampDecimals(value: number): number {
  if (!Number.isInteger(value)) {
    return 3;
  }
  if (value < 0) {
    return 0;
  }
  if (value > 6) {
    return 6;
  }
  return value;
}

export function toggleMetric(options: PaperOptions, metric: PaperMetricId): PaperOptions {
  const has = options.metrics.includes(metric);
  const metrics = has
    ? options.metrics.filter((item) => item !== metric)
    : [...options.metrics, metric];
  const order = PAPER_METRICS.map((item) => item.id);
  metrics.sort((left, right) => order.indexOf(left) - order.indexOf(right));
  return { ...options, metrics };
}

export function paperRequestBody(
  options: PaperOptions,
  runId: string | null,
  frame: PaperFrame | null,
  comparison: PaperComparison | null = null,
): PaperRequest {
  const allowDatasets: string[] = [];
  if (options.allowGriffin) {
    allowDatasets.push("griffin");
  }
  if (options.allowCarla) {
    allowDatasets.push("carla");
  }
  return {
    run_id: runId,
    decimals: clampDecimals(options.decimals),
    bold_best: options.boldBest,
    include_counts: options.includeCounts,
    metrics: [...options.metrics],
    qualitative: options.qualitative,
    allow_datasets: allowDatasets,
    frames: options.qualitative && frame ? [frame] : [],
    agent_colors: options.agentColours,
    ...(options.qualitative && options.bothRuns && runId && frame && comparison
      ? {
          against: comparison.against,
          agent_id: comparison.agentId,
          source: comparison.source,
          ...radiusField(options.bothRunsRadius),
        }
      : {}),
  };
}

/** What the paper panel says under "Run A beside run B". */
export function bothRunsNote(runA: string, comparison: PaperComparison | null): string {
  if (!runA || !comparison) {
    return "Run A beside run B needs two evaluated runs: choose Run and Compare in the Predictions block.";
  }
  return (
    `Run A beside run B adds the AP of ${runA} and ${comparison.against} per range and occlusion bin, ` +
    `for the output ${comparison.agentId} ${comparison.source}. The figure of both at this sample follows ` +
    "the rule for the qualitative frames: it is added for fixtures, for Griffin and CARLA once allowed here, and for no other dataset. " +
    "A radius limits it to that many metres around the output's agent and counts the boxes farther away; " +
    "without one it shows every box the evaluations judged."
  );
}

export function paperSavedNote(fileName: string): string {
  return `Ready for Overleaf. Saved to ${fileName}.`;
}

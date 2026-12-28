import { Menu } from "./controls";
import { AGENT_COLOUR_OPTIONS, isAgentColourMode } from "./exportColours";
import {
  PAPER_METRICS,
  bothRunsNote,
  checkRadius,
  type PaperCapsuleReport,
  type PaperComparison,
  type PaperOptions,
  toggleMetric,
  type PaperMetricId,
} from "./paperExport";

type PaperExportPanelProps = {
  options: PaperOptions;
  disabled: boolean;
  /** Run A (the chosen evaluated run, or "") and run B with the output shown, or null. */
  runA: string;
  comparison: PaperComparison | null;
  /** Why the server refused the capsule address; empty when it did not. */
  addressProblem: string;
  /** What the last export said about its capsules. */
  capsuleReport: PaperCapsuleReport | null;
  onChange: (options: PaperOptions) => void;
  onExport: () => void;
};

export default function PaperExportPanel({
  options,
  disabled,
  runA,
  comparison,
  addressProblem,
  capsuleReport,
  onChange,
  onExport,
}: PaperExportPanelProps) {
  const asksRadius = options.qualitative && options.bothRuns && comparison !== null;
  const radiusError = asksRadius ? checkRadius(options.bothRunsRadius).error : null;
  return (
    <fieldset className="paper-export" disabled={disabled}>
      <legend>Paper</legend>
      <div className="paper-options">
        {PAPER_METRICS.map((metric) => (
          <label key={metric.id} htmlFor={`paper-metric-${metric.id}`}>
            <input
              id={`paper-metric-${metric.id}`}
              type="checkbox"
              checked={options.metrics.includes(metric.id)}
              onChange={() => onChange(toggleMetric(options, metric.id as PaperMetricId))}
            />
            {metric.label}
          </label>
        ))}
        <label htmlFor="paper-counts">
          <input
            id="paper-counts"
            type="checkbox"
            checked={options.includeCounts}
            onChange={() => onChange({ ...options, includeCounts: !options.includeCounts })}
          />
          Object counts
        </label>
        <label htmlFor="paper-bold">
          <input
            id="paper-bold"
            type="checkbox"
            checked={options.boldBest}
            onChange={() => onChange({ ...options, boldBest: !options.boldBest })}
          />
          Bold the best value
        </label>
        <label htmlFor="paper-decimals">
          Decimals
          <input
            id="paper-decimals"
            type="number"
            min={0}
            max={6}
            value={options.decimals}
            onChange={(event) => {
              const next = Number(event.target.value);
              if (Number.isInteger(next)) {
                onChange({ ...options, decimals: Math.min(6, Math.max(0, next)) });
              }
            }}
          />
        </label>
        <label htmlFor="paper-qualitative">
          <input
            id="paper-qualitative"
            type="checkbox"
            checked={options.qualitative}
            onChange={() => onChange({ ...options, qualitative: !options.qualitative })}
          />
          Qualitative frames
        </label>
        {options.qualitative ? (
          <Menu
            id="paper-colour-by"
            label="Colour agents by"
            value={options.agentColours}
            options={AGENT_COLOUR_OPTIONS}
            onChange={(value) => {
              if (isAgentColourMode(value)) {
                onChange({ ...options, agentColours: value });
              }
            }}
          />
        ) : null}
        {options.qualitative ? (
          <label htmlFor="paper-both-runs">
            <input
              id="paper-both-runs"
              type="checkbox"
              checked={options.bothRuns && comparison !== null}
              disabled={comparison === null}
              aria-describedby="paper-both-runs-note"
              onChange={() => onChange({ ...options, bothRuns: !options.bothRuns })}
            />
            Run A beside run B
          </label>
        ) : null}
        {asksRadius ? (
          <label htmlFor="paper-both-runs-radius">
            Radius around the agent (m)
            <input
              id="paper-both-runs-radius"
              type="text"
              inputMode="decimal"
              size={6}
              placeholder="all"
              value={options.bothRunsRadius}
              aria-invalid={radiusError ? "true" : undefined}
              aria-describedby={radiusError ? "paper-both-runs-radius-error" : "paper-both-runs-note"}
              onChange={(event) => onChange({ ...options, bothRunsRadius: event.target.value })}
            />
          </label>
        ) : null}
        {radiusError ? (
          <span id="paper-both-runs-radius-error" className="bad">
            {radiusError}
          </span>
        ) : null}
        <label htmlFor="paper-griffin">
          <input
            id="paper-griffin"
            type="checkbox"
            checked={options.allowGriffin}
            onChange={() => onChange({ ...options, allowGriffin: !options.allowGriffin })}
          />
          Allow Griffin
        </label>
        <label htmlFor="paper-carla">
          <input
            id="paper-carla"
            type="checkbox"
            checked={options.allowCarla}
            onChange={() => onChange({ ...options, allowCarla: !options.allowCarla })}
          />
          Allow CARLA
        </label>
      </div>
      <p className="paper-note">
        Fixtures are included. Griffin and CARLA stay off until you allow them. The dataset
        licence decision is still open.
        {options.qualitative ? " Colour agents by applies to the qualitative frames." : ""}
        {options.qualitative ? <span id="paper-both-runs-note"> {bothRunsNote(runA, comparison)}</span> : null}
      </p>
      <PaperCapsules options={options} problem={addressProblem} onChange={onChange} />
      <button
        id="export-paper"
        type="button"
        className="ghost"
        onClick={onExport}
        disabled={disabled || radiusError !== null}
        aria-describedby={radiusError ? "paper-both-runs-radius-error" : undefined}
      >
        Export for paper
      </button>
      {/* Always there: a screen reader announces a change inside a status region it knows. */}
      <div id="paper-capsule-report" className="paper-capsule-report" role="status">
        {capsuleReport ? <p>{capsuleReport.summary}</p> : null}
        {capsuleReport && capsuleReport.lines.length > 0 ? (
          <ul>
            {capsuleReport.lines.map((line) => (
              <li key={line.text}>
                {line.text}
                {line.command ? (
                  <>
                    {" "}
                    This writes one: <code>{line.command}</code>
                  </>
                ) : null}
              </li>
            ))}
          </ul>
        ) : null}
      </div>
    </fieldset>
  );
}

function PaperCapsules({
  options,
  problem,
  onChange,
}: {
  options: PaperOptions;
  problem: string;
  onChange: (options: PaperOptions) => void;
}) {
  const described = problem ? "paper-capsule-problem paper-capsule-help" : "paper-capsule-help";
  return (
    <div className="paper-capsules">
      <label htmlFor="paper-capsules">
        <input
          id="paper-capsules"
          type="checkbox"
          checked={options.capsules}
          onChange={() => onChange({ ...options, capsules: !options.capsules })}
        />
        Reproducibility capsules
      </label>
      {options.capsules ? (
        <>
          <label htmlFor="paper-capsule-address">
            Web address (optional)
            <input
              id="paper-capsule-address"
              type="url"
              autoComplete="off"
              spellCheck={false}
              placeholder="https://"
              value={options.capsuleAddress}
              aria-invalid={problem ? true : undefined}
              aria-describedby={described}
              onChange={(event) => onChange({ ...options, capsuleAddress: event.target.value })}
            />
          </label>
          {problem ? (
            <p id="paper-capsule-problem" className="alert" role="alert">
              {problem}
            </p>
          ) : null}
          <p id="paper-capsule-help" className="paper-note">
            The zip gets the capsule of each run in the tables, and the tables show its id. With the
            address where you will publish the zip&rsquo;s contents, each id is a link. The address is
            only written into the export. A capsule names the job&rsquo;s cluster settings, such as the
            partition: read it before you publish it.
          </p>
        </>
      ) : null}
    </div>
  );
}

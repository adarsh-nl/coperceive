// SPDX-License-Identifier: Apache-2.0
import { Field } from "./SweepArray";
import { agentAxisLabel, type AgentRow } from "./sweepArrayPlan";

/**
 * The faults of single agents, one field each. They come from the fault studio only: agent and
 * sensor ids belong to a scene, and there they can be picked.
 */
export function SweepAgentFaults({ rows, onChange }: { rows: readonly AgentRow[]; onChange: (rows: AgentRow[]) => void }) {
  return (
    <fieldset className="c-sweep-models" tabIndex={-1}>
      <legend style={{ fontWeight: 500 }}>Faults of single agents</legend>
      {rows.map((row, at) => {
        const label = agentAxisLabel(row.agent, row.path);
        return (
          <div key={label} className="c-sweep-model">
            <Field label={label} note="Values separated by commas; 0 is no fault.">
              {(id) => (
                <input
                  id={id}
                  className="c-path-input"
                  value={row.values}
                  onChange={(event) =>
                    onChange(rows.map((other, index) => (index === at ? { ...row, values: event.target.value } : other)))
                  }
                />
              )}
            </Field>
            <button
              type="button"
              className="c-secondary"
              style={{ alignSelf: "start" }}
              aria-label={`Remove ${label}`}
              onClick={(event) => {
                // The button goes with its field: the focus stays with the others.
                event.currentTarget.closest("fieldset")?.focus();
                onChange(rows.filter((_, index) => index !== at));
              }}
            >
              Remove
            </button>
          </div>
        );
      })}
      <p className="c-step-note" style={{ margin: 0 }}>
        {rows.length > 0
          ? "Every scene of the sweep must have these agents; coperceive refuses it otherwise."
          : "To vary a fault of one agent, set it in the viewer's Fault studio and choose Make this a sweep…."}
      </p>
    </fieldset>
  );
}

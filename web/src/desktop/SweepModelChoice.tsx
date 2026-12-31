// SPDX-License-Identifier: Apache-2.0
/**
 * The models a sweep compares, on the Sweeps page: a dataset filter, then one row per model,
 * which says why a model cannot be chosen. `sweepModels.ts` holds the rules.
 */
import { useId } from "react";
import type { BuiltinPlugin } from "./runPlan";
import type { ModelComparison } from "./sweepArrayPlan";
import { datasetWarning, editedComparison, modelRows, trainingDatasets } from "./sweepModels";

export function SweepModelChoice({
  plugin,
  comparison,
  onChange,
}: {
  plugin: BuiltinPlugin;
  comparison: ModelComparison;
  onChange: (next: ModelComparison) => void;
}) {
  const id = useId();
  const rows = modelRows(plugin, comparison);
  const edit = (patch: Partial<ModelComparison>) => onChange(editedComparison(plugin, comparison, patch));
  return (
    <fieldset className="c-sweep-models">
      <legend style={{ fontWeight: 500 }}>Models to compare</legend>
      <div className="c-sweep-model">
        <label htmlFor={`${id}-dataset`}>Trained on</label>
        <select
          id={`${id}-dataset`}
          className="c-select"
          value={comparison.dataset}
          aria-describedby={`${id}-dataset-note`}
          onChange={(event) => edit({ dataset: event.target.value })}
        >
          <option value="">Any dataset</option>
          {trainingDatasets(plugin).map((name) => (
            <option key={name} value={name}>
              {name}
            </option>
          ))}
        </select>
        <span id={`${id}-dataset-note`} className="c-step-note">
          Pick the dataset of your prepared scenes: the app does not know it.
        </span>
      </div>
      {rows.map((row) => (
        <div key={row.key} className="c-sweep-model">
          <label>
            <input
              type="checkbox"
              checked={comparison.chosen.includes(row.key)}
              disabled={row.reason !== ""}
              aria-describedby={`${id}-${row.key}-facts`}
              onChange={(event) =>
                edit({
                  chosen: event.target.checked
                    ? [...comparison.chosen, row.key]
                    : comparison.chosen.filter((key) => key !== row.key),
                })
              }
            />{" "}
            {row.title}
          </label>
          <span id={`${id}-${row.key}-facts`} className="c-step-note">
            {[row.facts, row.reason].filter(Boolean).join(" ")}
          </span>
          {row.takesCheckpoint ? (
            <>
              <label htmlFor={`${id}-${row.key}-file`}>Checkpoint of {row.key}</label>
              <input
                id={`${id}-${row.key}-file`}
                className="c-path-input"
                value={comparison.checkpoints[row.key] ?? ""}
                onChange={(event) =>
                  edit({ checkpoints: { ...comparison.checkpoints, [row.key]: event.target.value } })
                }
              />
            </>
          ) : null}
        </div>
      ))}
      {/* Always on the page, so it is announced when a choice makes it appear. */}
      <p role="status" aria-label="Training datasets" className="c-page-note" style={{ margin: 0 }}>
        {datasetWarning(plugin, comparison)}
      </p>
      <p className="c-step-note" style={{ margin: 0 }}>
        Each model is one more cell per fault value. Use values for at most one fault field, or none. Faults of single
        agents are not part of this page: write them in a grid file and run coperceive experiment grid on the cluster.
      </p>
    </fieldset>
  );
}

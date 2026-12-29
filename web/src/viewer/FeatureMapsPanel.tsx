// SPDX-License-Identifier: Apache-2.0
import { useId, type ReactNode } from "react";
import { EyeToggle } from "./controls";
import { FUSED, RAMP, legendText, planeChoices, type FeatureIndex, type FeaturePlane, type PlaneChoice } from "./featureMaps";

type Props = {
  on: boolean;
  onToggle: () => void;
  /** The run's feature index for this scene; null while it is read or when it failed. */
  index: FeatureIndex | null;
  /** What the sample on screen shows, or what went wrong. */
  note: string;
  /** How to get maps the run saved that are not on this computer; null when there are none. */
  missing: ReactNode;
  choice: PlaneChoice;
  onChoice: (choice: PlaneChoice) => void;
  /** The plane drawn now, for the legend; null when none is drawn. */
  plane: FeaturePlane | null;
  name: (agentId: string) => string;
};

/** The ramp as a strip, low to high, with words at both ends (the colours alone say nothing). */
function RampStrip() {
  const stops = RAMP.map(([r, g, b], i) => `rgb(${r} ${g} ${b}) ${(i / (RAMP.length - 1)) * 100}%`).join(", ");
  return (
    <div className="feature-ramp" aria-hidden="true">
      <span>low</span>
      <span className="feature-ramp-strip" style={{ background: `linear-gradient(to right, ${stops})` }} />
      <span>high</span>
    </div>
  );
}

export default function FeatureMapsPanel({ on, onToggle, index, note, missing, choice, onChoice, plane, name }: Props) {
  const selectId = useId();
  const choices = index ? planeChoices(index) : [];
  return (
    <details open>
      <summary>
        Feature maps
        {on && index && index.stop !== "not_here" ? <span className="summary-meta num">{index.frames.length} stored</span> : null}
      </summary>
      <div className="stack feature-maps">
        <EyeToggle on={on} label="Show feature maps" onChange={onToggle} />
        {!on ? (
          <p className="muted panel-note">
            Draws the bird's-eye-view feature maps the selected run saved (model run --capture-features) under the
            scene, for the sample on screen: each agent's map before fusion, or the fused map.
          </p>
        ) : (
          <>
            <p className="muted panel-note" role="status">
              {note || "Reading the run's feature maps…"}
            </p>
            {missing}
            {choices.length > 1 ? (
              <label className="feature-choice" htmlFor={selectId}>
                Map
                <select id={selectId} value={choice} onChange={(event) => onChoice(event.target.value)}>
                  {choices.map((item) => (
                    <option key={item.value} value={item.value}>
                      {item.value === FUSED ? "Fused (after fusion)" : `${name(item.agentId ?? "")} (before fusion)`}
                    </option>
                  ))}
                </select>
              </label>
            ) : null}
            {plane ? (
              <>
                <RampStrip />
                <p className="muted panel-note">{legendText(plane)}</p>
              </>
            ) : null}
            {index?.model_class ? (
              <p className="muted panel-note">
                Model {index.model_class}: agent maps from {index.agent_layer}, fused map from {index.fused_layer}.
              </p>
            ) : null}
          </>
        )}
      </div>
    </details>
  );
}

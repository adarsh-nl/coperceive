// SPDX-License-Identifier: Apache-2.0
import { EyeToggle } from "./controls";
import { FAR_LINK_DASH, KIND_WORDS, MARK_STYLES, recordText, type DisagreementView, type MarkStyle } from "./disagreement";

/**
 * A line in a mark's style on the 3D view's dark ground, so its colour reads in both themes.
 * `double` draws two lines, for the double outlines of the agent contribution marks.
 */
export function MarkSample({
  style,
  dash = style.dash,
  ring = false,
  double = false,
}: {
  style: MarkStyle;
  dash?: readonly [number, number] | null;
  ring?: boolean;
  double?: boolean;
}) {
  const pattern = dash ? `${dash[0] * 10} ${dash[1] * 10}` : undefined;
  return (
    <svg className="mark-sample" width="28" height="12" viewBox="0 0 28 12" aria-hidden="true">
      <rect width="28" height="12" rx="2" fill="#141414" />
      {ring ? (
        <circle cx="14" cy="6" r="4" fill="none" stroke={style.color} strokeWidth="1.5" strokeDasharray={pattern} />
      ) : (
        (double ? [3.5, 8.5] : [6]).map((y) => (
          <line key={y} x1="3" y1={y} x2="25" y2={y} stroke={style.color} strokeWidth="1.5" strokeDasharray={pattern} />
        ))
      )}
    </svg>
  );
}

type Props = {
  on: boolean;
  onToggle: () => void;
  /** The answer for the sample on screen; null while it is read or when it failed. */
  view: DisagreementView | null;
  /** What went wrong, or "" while the answer is on its way or shown. */
  note: string;
  name: (agentId: string) => string;
  previous: number | null;
  next: number | null;
  onJump: (timeUs: number) => void;
};

export default function DisagreementPanel({ on, onToggle, view, note, name, previous, next, onJump }: Props) {
  const limits = view?.thresholds;
  return (
    <details open>
      <summary>
        Agent disagreement
        {on && view ? <span className="summary-meta num">scene score {view.score}</span> : null}
      </summary>
      <div className="stack disagree">
        <EyeToggle on={on} label="Show disagreement" onChange={onToggle} />
        {!on ? (
          <p className="muted panel-note">
            Marks where the agents' own boxes disagree at the sample shown: an object only one agent has, a pose, size
            or class difference, and label times that do not line up.
          </p>
        ) : (
          <>
            <p className="muted panel-note" role="status">
              {note ||
                (view
                  ? `This sample: score ${view.sample?.score ?? 0}, ${view.records_total} ${view.records_total === 1 ? "record" : "records"}.`
                  : "Reading the records of this sample…")}
            </p>
            {limits ? (
              <p className="muted panel-note">
                Thresholds: centre {limits.center_m} m, yaw {limits.yaw_deg}°, size {limits.size_m} m, timing {limits.timing_ms} ms
                (the defaults of <code>coperceive disagreement</code>).
              </p>
            ) : null}
            {view && !view.seen_by.available ? (
              <p className="muted empty-state">
                This scene records no observer, so a box only one agent has is not looked up in the other agent's
                neighbouring lists and does not add to the score.
              </p>
            ) : null}
            <ul className="eval-legend" aria-label="Disagreement legend">
              <li><MarkSample style={MARK_STYLES.geometry} /><span>{KIND_WORDS.geometry}</span> solid outline on both boxes, joined by a line</li>
              <li><MarkSample style={MARK_STYLES.class} /><span>{KIND_WORDS.class}</span> long dashes on both boxes</li>
              <li><MarkSample style={MARK_STYLES.presence} /><span>{KIND_WORDS.presence}</span> dotted outline, and a dotted ring where the other agent has no box</li>
              <li><span className="mark-none" aria-hidden="true" /><span>{KIND_WORDS.timing}</span> listed here only, no mark</li>
              {view && view.id_pairs_beyond_gate > 0 ? (
                <li>
                  <MarkSample style={MARK_STYLES.geometry} dash={FAR_LINK_DASH} />
                  <span>Same id, far apart</span>
                  {view.id_pairs_beyond_gate === 1
                    ? "1 record in this scene pairs two boxes by a shared track id although they are further apart than the pairing gate"
                    : `${view.id_pairs_beyond_gate} records in this scene (one per pair and sample) pair two boxes by a shared track id although they are further apart than the pairing gate`}
                  : possibly two objects that share an id.
                </li>
              ) : null}
            </ul>
            <div className="disagree-nav">
              <button type="button" disabled={previous === null} onClick={() => previous !== null && onJump(previous)}>
                Previous scored sample
              </button>
              <button type="button" disabled={next === null} onClick={() => next !== null && onJump(next)}>
                Next scored sample
              </button>
            </div>
            {view && view.records.length > 0 ? (
              <ol className="disagree-list" aria-label="Disagreement records at this sample">
                {view.records.map((entry, index) => {
                  const row = recordText(entry, name);
                  const kind = entry.record.kind;
                  return (
                    <li key={index} className={`disagree-${kind}`} data-kind={kind} data-far={row.far ? "true" : undefined}>
                      <strong>{KIND_WORDS[kind]}</strong> {row.text}
                      {row.jumps.map((jump) => (
                        <button
                          key={`${jump.label}-${jump.timeUs}`}
                          type="button"
                          className="ghost"
                          aria-label={`Go to ${jump.timeUs} µs: ${jump.label}`}
                          onClick={() => onJump(jump.timeUs)}
                        >
                          Go to {jump.timeUs} µs
                        </button>
                      ))}
                    </li>
                  );
                })}
              </ol>
            ) : null}
            {view && view.records_omitted > 0 ? (
              <p className="muted panel-note">
                {view.records_omitted} more records at this sample are not listed: at most {view.max_records} are, scored ones
                first.
                Counts and scores cover them all.
              </p>
            ) : null}
          </>
        )}
      </div>
    </details>
  );
}

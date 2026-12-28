// SPDX-License-Identifier: Apache-2.0
import { useState } from "react";
import { apiBase, authHeaders, errorDetail } from "../api/client";
import { EyeToggle } from "./controls";
import { MarkSample } from "./DisagreementPanel";
import {
  CHANGE_STYLES,
  CHANGE_WORDS,
  changeText,
  contributionCsvName,
  contributionCsvPath,
  neighbourChange,
  shownNumber,
  type ChangeKind,
  type ContributionFrame,
  type ContributionView,
} from "./contribution";

const NOT_RUN: Record<string, string> = {
  ego: "it is the ego in this scene, so it is never left out here",
  "agent type": "the model does not take its type",
  "model ego": "the clean run's fused output here is not the planned ego's, so this scene was not compared",
};

type Props = {
  on: boolean;
  onToggle: () => void;
  /** The run the Predictions block shows; its document is the one read. "" when none. */
  runId: string;
  view: ContributionView | null;
  /** What went wrong, or "" while the answer is on its way or shown. */
  note: string;
  agentId: string;
  onAgent: (agentId: string) => void;
  /** The changes at the sample on screen, null while they are read. */
  frame: ContributionFrame | null;
  frameNote: string;
  focus: number | null;
  onFocus: (index: number) => void;
  name: (agentId: string) => string;
  timeUs: number | null;
  onJump: (timeUs: number) => void;
  token: string;
};

function Cell({ value }: { value: number | null }) {
  return <td data-value={value === null ? "" : String(value)}>{shownNumber(value)}</td>;
}

export default function ContributionPanel(props: Props) {
  const { on, onToggle, runId, view, note, agentId, frame, name } = props;
  const [saved, setSaved] = useState("");
  const agent = view?.agents.find((item) => item.agent_id === agentId) ?? null;
  const keys = Object.keys(view?.agents[0]?.difference.ap ?? {});
  const previous = agent ? neighbourChange(agent.change_times_us, props.timeUs, -1) : null;
  const next = agent ? neighbourChange(agent.change_times_us, props.timeUs, 1) : null;
  const download = () => {
    void (async () => {
      const response = await fetch(`${apiBase()}${contributionCsvPath(runId)}`, { headers: authHeaders(props.token) });
      if (!response.ok) {
        setSaved(`The table was not saved: ${(await errorDetail(response)).replace(/\.$/, "")}. Check that the document is still beside the run, then choose Export CSV again.`);
        return;
      }
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = contributionCsvName(runId);
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      setSaved("Saved the table: the columns of eval contribution report --csv.");
    })().catch((error: unknown) =>
      setSaved(`The table was not saved: ${error instanceof Error ? error.message : "the request failed"}. Choose Export CSV again.`),
    );
  };
  const status = !runId
    ? "Choose an evaluated run in Predictions: the document is read from beside it."
    : note ||
      (view
        ? `Run ${view.clean_run}: ${view.agents.length} ${view.agents.length === 1 ? "agent" : "agents"} left out in turn.`
        : "Reading the contribution document…");
  return (
    <details open>
      <summary>Agent contribution</summary>
      <div className="stack disagree contribution">
        <EyeToggle on={on} label="Show agent contribution" onChange={onToggle} />
        {!on ? (
          <p className="muted panel-note">
            What each cooperating agent adds to the ego's result, from the runs that leave one agent out (written by{" "}
            <code>coperceive eval contribution report</code> beside the run shown), and the boxes that change without it.
          </p>
        ) : (
          <>
            <p className="muted panel-note" role="status">{status}</p>
            {view ? (
              <>
                <p className="muted panel-note">
                  <strong>{view.measure.name}</strong> (V<sub>k</sub>, in {view.measure.unit}) = {view.measure.formula}. A measure
                  defined by Coperceive: not Shannon information and not the AP difference. Differences are {view.difference}.
                </p>
                <div className="payload-table-wrap" role="region" aria-label="Agent contribution per agent" tabIndex={0}>
                  <table className="payload-table contribution-table">
                    <caption>Per left-out agent, over the ego's result in every scene of the run.</caption>
                    <thead>
                      <tr>
                        <th scope="col">Agent</th>
                        <th scope="col">Frames left out</th>
                        <th scope="col">N<sub>k</sub></th>
                        <th scope="col">V<sub>k</sub></th>
                        {(["kept", "moved", "lost", "gained"] as const).map((kind) => (
                          <th scope="col" key={kind}>{kind}</th>
                        ))}
                        {keys.map((key) => (
                          <th scope="col" key={key}>mAP@{key} difference</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {view.agents.map((item) => (
                        <tr key={item.agent_id} data-agent={item.agent_id} aria-current={item.agent_id === agentId ? "true" : undefined}>
                          <th scope="row" title={item.agent_id}>{name(item.agent_id)}</th>
                          <Cell value={item.frames_with_agent} />
                          <Cell value={item.net_detections} />
                          <Cell value={item.measure} />
                          {(["kept", "moved", "lost", "gained"] as const).map((kind) => (
                            <Cell key={kind} value={item.counts[kind]} />
                          ))}
                          {keys.map((key) => (
                            <Cell key={key} value={item.difference.ap[key] ?? null} />
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <button type="button" className="ghost" aria-label="Export CSV of the agent contribution table" onClick={download}>
                  Export CSV
                </button>
                {saved ? <p className="muted panel-note">{saved}</p> : null}
                <label className="contribution-agent">
                  Boxes that change without
                  <select value={agentId} onChange={(event) => props.onAgent(event.target.value)}>
                    {view.agents.map((item) => (
                      <option key={item.agent_id} value={item.agent_id}>{name(item.agent_id)}</option>
                    ))}
                  </select>
                </label>
                {agent && !agent.scene ? (
                  <p className="muted empty-state">
                    {name(agent.agent_id)} is not compared in this scene: {NOT_RUN[agent.not_run ?? ""] ?? "it has no part in it"}.
                  </p>
                ) : null}
                {agent?.scene ? (
                  <ul className="contribution-outputs" aria-label="This scene">
                    {agent.scene.outputs.map((output) => (
                      <li key={`${output.agent_id}|${output.source}`} data-ego-result={String(output.ego_result)}>
                        {name(output.agent_id)} {output.source}
                        {output.ego_result ? " (the ego's result)" : ""}: {output.frames_with_agent} of {output.frames} frames left out,
                        N<sub>k</sub> {output.net_detections}, V<sub>k</sub> {shownNumber(output.measure)}
                        {keys.map((key) => `, mAP@${key} difference ${shownNumber(output.difference.ap[key] ?? null)}`).join("")}
                      </li>
                    ))}
                  </ul>
                ) : null}
                <ul className="eval-legend" aria-label="Contribution legend">
                  {(Object.keys(CHANGE_WORDS) as ChangeKind[]).map((kind) => (
                    <li key={kind}>
                      <MarkSample style={CHANGE_STYLES[kind]} double />
                      <span>{CHANGE_WORDS[kind]}</span>{" "}
                      {kind === "kept"
                        ? "double outline in even dashes: the same box with another status"
                        : kind === "moved"
                          ? `double solid outline on both boxes and an arrow from the box with every agent to the box without: more than ${view.moved_m} m apart`
                          : kind === "lost"
                            ? "double outline in long dashes on the box found with every agent"
                            : "double dotted outline on the box found only without the agent"}
                    </li>
                  ))}
                </ul>
                <div className="disagree-nav">
                  <button type="button" className="ghost" disabled={previous === null} onClick={() => previous !== null && props.onJump(previous)}>
                    Previous change
                  </button>
                  <button type="button" className="ghost" disabled={next === null} onClick={() => next !== null && props.onJump(next)}>
                    Next change
                  </button>
                </div>
                <p className="muted panel-note">
                  {props.frameNote ||
                    (frame
                      ? `${frame.changes.length} listed ${frame.changes.length === 1 ? "change" : "changes"} of the ego's result at this sample.`
                      : agent?.scene
                        ? "Reading the changes of this sample…"
                        : "")}
                </p>
                {frame && frame.changes.length > 0 ? (
                  <ol className="disagree-list contribution-list" aria-label="Box changes at this sample">
                    {frame.changes.map((change, index) => (
                      <li key={index} data-change={change.change} aria-current={index === props.focus ? "true" : undefined}>
                        <strong>{CHANGE_WORDS[change.change]}</strong> {changeText(change, name)}
                        <button
                          type="button"
                          className="ghost"
                          aria-label={`Go to box ${index + 1}: ${CHANGE_WORDS[change.change]}`}
                          onClick={() => props.onFocus(index)}
                        >
                          Go to box
                        </button>
                      </li>
                    ))}
                  </ol>
                ) : null}
              </>
            ) : null}
          </>
        )}
      </div>
    </details>
  );
}

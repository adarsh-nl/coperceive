// SPDX-License-Identifier: Apache-2.0
/**
 * The file chooser above New experiment's steps (v0.2,
 * docs/design/v02-a3-experiment-builder.md, part a3f3): an experiment file or a capsule from
 * this computer fills the config overrides, and every value of it that the form does not take
 * is listed, so that nobody takes this page's plan for the file's experiment. It stands above
 * the steps because the list names the dataset, the model and the checkpoint to choose there.
 *
 * The file is read in the page. Nothing runs and nothing is sent.
 */
import { useRef, useState } from "react";
import { openExperimentFile, type ExperimentFile } from "./experimentFile";

/** What the form took from the file, in one sentence or two. */
function taken(name: string, { rows, baseSha256 }: ExperimentFile): string {
  if (rows.length === 0) return `${name} has no config overrides: it runs the checkpoint's own config.`;
  const took = `Took ${rows.length} config override${rows.length === 1 ? "" : "s"} from ${name} into step 6.`;
  return baseSha256 === null ? `${took} The file does not say which config they were written for.` : took;
}

export default function OpenExperimentFile({ onFill }: { onFill: (found: ExperimentFile, name: string) => void }) {
  // The last file that filled the form. A refused file changes nothing in the form, so what this
  // one did not give stays on the page beside the refusal.
  const [filled, setFilled] = useState<{ name: string; found: ExperimentFile } | null>(null);
  const [refused, setRefused] = useState<{ name: string; error: string } | null>(null);
  // The file chosen last is the one that fills the form, however long an earlier one takes.
  const turn = useRef(0);

  const open = async (file: File | undefined) => {
    if (!file) return;
    turn.current += 1;
    const mine = turn.current;
    const found = await openExperimentFile(file);
    if (turn.current !== mine) return;
    if ("error" in found) {
      setRefused({ name: file.name, error: found.error });
      return;
    }
    setRefused(null);
    setFilled({ name: file.name, found });
    onFill(found, file.name);
  };

  return (
    <section aria-label="Open an experiment file" style={{ display: "grid", gap: "4px", margin: "0 0 12px" }}>
      <label htmlFor="experiment-file">Fill the config overrides from an experiment file (optional)</label>
      <input
        id="experiment-file"
        type="file"
        accept="application/json,.json"
        aria-describedby="experiment-file-help"
        style={{ color: "var(--text)", minWidth: 0, maxWidth: "100%" }}
        onChange={(event) => {
          void open(event.target.files?.[0]);
          // The same file can be chosen again after it was changed.
          event.target.value = "";
        }}
      />
      <span id="experiment-file-help" className="c-step-note">
        An experiment.json or a run&apos;s capsule on this computer. Its overrides replace the ones
        in step 6. The file is only read on this page: nothing runs and nothing is sent.
      </span>
      {refused ? (
        <span role="alert" className="c-step-note" style={{ color: "var(--danger)", overflowWrap: "anywhere" }}>
          {refused.name} was not used, and nothing on this page was changed. {refused.error}
        </span>
      ) : null}
      <span role="status" className="c-step-note" style={{ overflowWrap: "anywhere" }}>
        {filled ? taken(filled.name, filled.found) : ""}
      </span>
      {filled && filled.found.left.length > 0 ? (
        <>
          <span className="c-step-note">
            Not taken from the file {filled.name}: choose these in the steps yourself if you want the
            same experiment. The plan runs what this page shows, not what the file says. What is not
            listed is empty in the file: without fault it has no faults, without eval.preset no preset.
            {filled.found.capsule ? " The capsule's record of its own run (job, any repair of the poses, environment, scores) is not read." : ""}
          </span>
          <ul
            aria-label="Not taken from the file"
            className="c-mono"
            style={{ margin: 0, paddingLeft: "1.1rem", fontSize: "0.78rem", overflowWrap: "anywhere" }}
          >
            {filled.found.left.map(({ name, value }) => (
              <li key={name}>
                {name}: {value}
              </li>
            ))}
          </ul>
        </>
      ) : null}
    </section>
  );
}

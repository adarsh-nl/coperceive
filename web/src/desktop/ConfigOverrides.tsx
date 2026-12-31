// SPDX-License-Identifier: Apache-2.0
/**
 * The config overrides step of New experiment (v0.2,
 * docs/design/v02-a3-experiment-builder.md, part a3f2): one row per override, its path typed
 * key by key and its value with its kind.
 *
 * The rows become one text in overridesText.ts and are checked on the cluster against the
 * checkpoint's own config. That check starts the model plugin's Python on the login node, so
 * its exact command is shown first and runs only from the confirmation dialog.
 */
import { useRef, useState } from "react";
import IdentifierInput from "./IdentifierInput";
import { ConfirmCommandDialog, type ConfirmCommandText } from "./components/ConfirmCommandDialog";
import { type OverrideKind, type OverrideRow, type ReadOverrides } from "./overridesText";
import { errorText } from "./errors";

const KINDS: readonly (readonly [OverrideKind, string])[] = [
  ["number", "number"],
  ["text", "text"],
  ["boolean", "true or false"],
  ["null", "null"],
  ["list", "list (JSON)"],
];

const line = { display: "flex", flexWrap: "wrap", gap: "6px", alignItems: "center" } as const;
const short = { width: "11rem", flex: "0 1 auto" } as const;

export interface ConfigOverridesProps {
  rows: readonly OverrideRow[];
  /** The sha256 of the config an opened experiment file's overrides were written for. */
  baseSha256: string | null;
  /** That file's name. */
  fileName: string;
  read: ReadOverrides;
  /** Whether the chosen model's manifest declares the option. */
  takesOverrides: boolean;
  serverName: string;
  onChange: (rows: OverrideRow[]) => void;
  /** Lets the run take any config again. */
  onAnyConfig: () => void;
  /** Whether the run imports registered code, whose clone the check's command names. */
  ownCode: boolean;
  /** The passed check's diff of exactly these choices; null when there is none. */
  diff: readonly string[] | null;
  /** Whether that check found another config than `baseSha256`. */
  otherConfig: boolean;
  /** The check's exact command, and running that confirmed command. */
  askCommand: () => Promise<string>;
  runCheck: (command: string) => Promise<void>;
}

export default function ConfigOverrides(props: ConfigOverridesProps) {
  const { rows, baseSha256, read, takesOverrides, diff } = props;
  const [asked, setAsked] = useState<ConfirmCommandText | null>(null);
  const addRef = useRef<HTMLButtonElement>(null);
  const given = rows.length > 0 || baseSha256 !== null;

  const edit = (at: number, change: Partial<OverrideRow>) =>
    props.onChange(rows.map((row, index) => (index === at ? { ...row, ...change } : row)));

  const ask = () => {
    setAsked({ state: "loading" });
    // An answer that comes after Cancel does not open the dialog again.
    const settle = (answer: ConfirmCommandText) =>
      setAsked((current) => (current?.state === "loading" ? answer : current));
    props.askCommand().then(
      (text) => settle({ state: "ready", text }),
      (e: unknown) => settle({ state: "failed", message: errorText(e) }),
    );
  };

  return (
    <>
      <span className="c-step-note">
        {takesOverrides
          ? "Values of the checkpoint's own config that this run changes. They are checked against that config on the cluster before the plan."
          : "This model takes no config overrides: it runs the checkpoint's own config."}
      </span>
      {rows.map((row, at) => {
        const name = `Override ${at + 1}`;
        const problem = read.problems[at];
        // Only the field at fault says it is invalid; all of the row name its problem.
        const field = (invalid: boolean) => ({ "aria-invalid": invalid, "aria-describedby": `override-${at}-problem` });
        return (
          <div key={at} role="group" aria-label={name} style={{ display: "grid", gap: "4px" }}>
            <div style={line}>
              {row.path.map((key, depth) => (
                <IdentifierInput
                  key={depth}
                  className="c-path-input"
                  style={short}
                  aria-label={`${name}, key ${depth + 1} of the path`}
                  placeholder={depth === 0 ? "postprocess" : "next key"}
                  value={key}
                  {...field(problem?.at === "path" || problem?.at === depth)}
                  onChange={(event) =>
                    edit(at, { path: row.path.map((old, index) => (index === depth ? event.target.value : old)) })
                  }
                />
              ))}
              <button
                type="button"
                className="c-secondary"
                aria-label={`Add key to override ${at + 1}`}
                onClick={() => edit(at, { path: [...row.path, ""] })}
              >
                Add key
              </button>
              {row.path.length > 1 ? (
                <button
                  type="button"
                  className="c-secondary"
                  aria-label={`Remove key from the end of override ${at + 1}`}
                  onClick={(event) => {
                    // This button goes with the second key, so the focus moves to the last key left.
                    const keys = event.currentTarget.parentElement?.querySelectorAll("input");
                    edit(at, { path: row.path.slice(0, -1) });
                    keys?.[row.path.length - 2]?.focus();
                  }}
                >
                  Remove key
                </button>
              ) : null}
            </div>
            <div style={line}>
              <select
                className="c-select"
                style={short}
                aria-label={`${name}, kind of value`}
                value={row.kind}
                onChange={(event) => {
                  const kind = event.target.value as OverrideKind;
                  edit(at, { kind, text: kind === "boolean" ? "true" : kind === "null" ? "" : row.text });
                }}
              >
                {KINDS.map(([kind, words]) => (
                  <option key={kind} value={kind}>
                    {words}
                  </option>
                ))}
              </select>
              {row.kind === "boolean" ? (
                <select
                  className="c-select"
                  style={short}
                  aria-label={`${name}, value`}
                  value={row.text}
                  onChange={(event) => edit(at, { text: event.target.value })}
                >
                  <option value="true">true</option>
                  <option value="false">false</option>
                </select>
              ) : row.kind === "null" ? null : (
                <IdentifierInput
                  className="c-path-input"
                  style={{ flex: "1 1 11rem", minWidth: 0 }}
                  aria-label={`${name}, value`}
                  placeholder={{ number: "0.3", text: "text", list: "[0.4, 0.4, 4]" }[row.kind]}
                  value={row.text}
                  {...field(problem?.at === "value")}
                  onChange={(event) => edit(at, { text: event.target.value })}
                />
              )}
              <button
                type="button"
                className="c-secondary"
                aria-label={`Remove override ${at + 1}`}
                onClick={() => {
                  props.onChange(rows.filter((_, index) => index !== at));
                  addRef.current?.focus();
                }}
              >
                Remove
              </button>
            </div>
            <span id={`override-${at}-problem`} className="c-step-note" style={{ color: "var(--danger)" }}>
              {problem?.text ?? ""}
            </span>
          </div>
        );
      })}
      {baseSha256 !== null ? (
        <div role="group" aria-label="Config of the opened file" style={{ display: "grid", gap: "4px", justifyItems: "start" }}>
          <span className="c-step-note" style={{ overflowWrap: "anywhere" }}>
            Written for the config with sha256 <span className="c-mono">{baseSha256}</span>, as {props.fileName} says.
            {takesOverrides
              ? " Check plan refuses a checkpoint with another config. This stays when you edit an override or choose another model or checkpoint; it goes with the last override you remove."
              : " This model takes no config overrides, so nothing is held against it; the plan notes that."}
          </span>
          <button
            type="button"
            className="c-secondary"
            onClick={() => {
              props.onAnyConfig();
              addRef.current?.focus();
            }}
          >
            Allow any config
          </button>
        </div>
      ) : null}
      {read.problem ? (
        <span role="alert" className="c-step-note" style={{ color: "var(--danger)" }}>
          {read.problem}
        </span>
      ) : null}
      <div style={line}>
        <button
          ref={addRef}
          type="button"
          className="c-secondary"
          disabled={!takesOverrides}
          onClick={() => props.onChange([...rows, { path: [""], kind: "number", text: "" }])}
        >
          Add override
        </button>
        {given && takesOverrides ? (
          <button
            type="button"
            className="c-secondary"
            disabled={read.text === null}
            onClick={(event) => {
              event.currentTarget.focus();
              ask();
            }}
          >
            Check overrides on the cluster…
          </button>
        ) : null}
      </div>
      {given && takesOverrides ? (
        <div role="status">
          {diff ? (
            <ul aria-label="Checked config overrides" style={{ margin: 0, paddingLeft: "1.1rem", fontSize: "0.82rem", overflowWrap: "anywhere" }}>
              {diff.map((text) => (
                <li key={text}>{text.trim()}</li>
              ))}
            </ul>
          ) : null}
          {diff && props.otherConfig ? (
            <span className="c-step-note" style={{ color: "var(--danger)" }}>
              This is another config than the one the overrides were written for, so Check plan refuses it. Choose the
              checkpoint of the experiment in {props.fileName}, or allow any config.
            </span>
          ) : null}
          {diff ? null : (
            <span className="c-step-note">Not checked yet for these choices: the plan needs the check first.</span>
          )}
        </div>
      ) : null}
      {asked ? (
        <ConfirmCommandDialog
          title="Check these config overrides?"
          serverName={props.serverName}
          effect="this runs the command below once on the login node; it only reads the checkpoint"
          details={
            <p style={{ margin: 0 }}>
              coperceive starts the model plugin&apos;s own Python there, which reads the one config file inside the
              checkpoint&apos;s archive. It loads no weights, uses no GPU and submits no job. The app waits at
              most 120 s for the answer; coperceive itself ends the plugin&apos;s check after 120 s.
              {props.ownCode
                ? " The command names the code chosen for this run and the interpreter its job gets; the check imports none of that code."
                : null}
            </p>
          }
          command={asked}
          commandLabel="Command"
          confirmLabel="Check overrides"
          busyLabel="Checking…"
          onConfirm={async (text) => {
            await props.runCheck(text);
            setAsked(null);
          }}
          onCancel={() => setAsked(null)}
        />
      ) : null}
    </>
  );
}

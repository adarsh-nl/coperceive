// SPDX-License-Identifier: Apache-2.0
/**
 * "Bring your own model" beside the model step: register a codebase by address and commit,
 * then clone it and build its compiled extensions on the server's login node.
 *
 * Closed by default, and it asks the shell nothing until it is opened. Clone and Build open
 * the shared confirmation dialog with the exact command; only its confirm button sends it, and
 * the shell refuses any other text. The state is what the last command from this app
 * reported; the cluster is never asked in the background.
 */
import { useCallback, useEffect, useId, useRef, useState } from "react";
import type React from "react";
import { CLUSTER_PROGRESS_EVENT, cancelClusterCommand, listenTauri, newRequestId } from "./clusterDatasets";
import type { ClusterCommandProgress } from "./clusterDatasets";
import { ConfirmCommandDialog } from "./components/ConfirmCommandDialog";
import { StatusPill } from "./components/StatusPill";
import { errorText } from "./errors";
import IdentifierInput from "./IdentifierInput";
import {
  LIMIT_MINUTES,
  MODEL_CODE_KIND,
  buildBlocked,
  listOwnModels,
  modelName,
  registerOwnModel,
  removeOwnModel,
  runOwnModelStep,
  stateLabel,
  stateSource,
  type CodeStep,
  type FormField,
  type OwnModel,
  type OwnModelForm,
} from "./ownModelData";
import { codeChoice, isChosen } from "./runCode";
import type { CodeChoice } from "./runPlan";

/** The most output lines kept on screen; older ones are dropped. */
const KEPT_LINES = 500;
const EMPTY: OwnModelForm = { url: "", commit: "", package: "", python: "", setup: "" };
const FIELDS: { field: FormField; label: string; example: string }[] = [
  { field: "url", label: "Repository address", example: "https://github.com/<owner>/<repository>" },
  { field: "commit", label: "Full commit (40 characters)", example: "0123456789abcdef0123456789abcdef01234567" },
  { field: "package", label: "Python package of the model code", example: "example_pkg" },
  { field: "python", label: "Interpreter on the server (optional, --python)", example: "/opt/envs/model/bin/python" },
  { field: "setup", label: "Setup script inside the repository (optional, --setup)", example: "example_pkg/utils/setup.py" },
];
const column: React.CSSProperties = { display: "flex", flexDirection: "column", gap: "6px", minWidth: 0 };
const wrap: React.CSSProperties = { overflowWrap: "anywhere" };

interface Server {
  id: string;
  name: string;
}

/** The run this panel stands beside: the code it imports and how to change that. */
export interface CodeUse {
  choice: CodeChoice | null;
  onChoose: (choice: CodeChoice | null) => void;
}

/** `use` is null while the chosen model takes no code from a clone folder. */
export function OwnModels({ server, use }: { server: Server; use: CodeUse | null }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const toggle = useRef<HTMLButtonElement>(null);
  return (
    <section className="c-step" aria-label="Bring your own model">
      <span className="c-step-index" aria-hidden="true">
        +
      </span>
      <div className="c-step-body">
        <button
          ref={toggle}
          type="button"
          className="c-secondary"
          style={{ alignSelf: "flex-start" }}
          aria-expanded={open}
          aria-controls={id}
          onClick={() => setOpen(!open)}
        >
          Bring your own model…
        </button>
        <div id={id} className="c-step-fields">
          {open ? <Panel server={server} toggle={toggle} use={use} /> : null}
        </div>
        {use?.choice ? (
          <span className="c-step-note" style={wrap}>
            This run imports {use.choice.url} at commit {use.choice.commit}
            {use.choice.build ? ", with its compiled modules" : ""}.
          </span>
        ) : null}
      </div>
    </section>
  );
}

function Panel({
  server,
  toggle,
  use,
}: {
  server: Server;
  toggle: React.RefObject<HTMLButtonElement | null>;
  use: CodeUse | null;
}) {
  const [models, setModels] = useState<OwnModel[] | null>(null);
  const [asking, setAsking] = useState<{ model: OwnModel; step: CodeStep } | null>(null);
  const [run, setRun] = useState<{ key: string; requestId: string } | null>(null);
  const [stopping, setStopping] = useState("");
  const [lines, setLines] = useState<string[]>([]);
  const [said, setSaid] = useState<{ ok: boolean; text: string } | null>(null);
  const mounted = useRef(true);
  const current = useRef("");
  const opener = useRef<HTMLButtonElement | null>(null);
  const stopRef = useRef<HTMLButtonElement>(null);

  const reload = useCallback(
    () =>
      listOwnModels(server.id).then(
        (list) => {
          if (!mounted.current) return;
          setModels(list);
          const earlier = list.find((model) => model.running)?.running;
          if (earlier) current.current = earlier.requestId;
        },
        (error: unknown) => {
          if (mounted.current) setSaid({ ok: false, text: errorText(error) });
        },
      ),
    [server.id],
  );

  useEffect(() => {
    mounted.current = true;
    let stop: (() => void) | null = null;
    // The output and the end of the command that runs, also when an earlier panel started it.
    void listenTauri<ClusterCommandProgress>(CLUSTER_PROGRESS_EVENT, (event) => {
      if (event?.kind !== MODEL_CODE_KIND) return;
      const line = event.line;
      if (event.event === "ended") void reload();
      else if (event.requestId === current.current && typeof line === "string") {
        setLines((kept) => [...kept.slice(-(KEPT_LINES - 1)), line]);
      }
    }).then(
      (unlisten) => {
        if (mounted.current) stop = unlisten;
        else unlisten();
      },
      // Without live output the panel still shows how the command ended.
      () => undefined,
    );
    void reload();
    return () => {
      mounted.current = false;
      stop?.();
    };
  }, [reload]);

  // The dialog has closed: the focus goes to Stop. When Stop goes and had the focus, the focus
  // goes back to the opener, or to the panel's own button for a command of an earlier panel.
  const own = run !== null;
  const active = run?.requestId ?? models?.find((model) => model.running)?.running?.requestId ?? "";
  const ran = useRef(false);
  useEffect(() => {
    const lost = document.activeElement === null || document.activeElement === document.body;
    if (own) stopRef.current?.focus();
    else if (ran.current && !active && lost) (opener.current ?? toggle.current)?.focus();
    ran.current = active !== "";
  }, [own, active, toggle]);

  const ask = (event: React.MouseEvent<HTMLButtonElement>, model: OwnModel, step: CodeStep) => {
    opener.current = event.currentTarget;
    opener.current.focus();
    setSaid(null);
    setAsking({ model, step });
  };

  // The dialog's confirm button: the only caller of runOwnModelStep.
  const confirm = (command: string) => {
    if (!asking) return;
    const { model, step } = asking;
    const requestId = newRequestId();
    current.current = requestId;
    setAsking(null);
    setLines([]);
    setRun({ key: model.key, requestId });
    void runOwnModelStep(step, server.id, model.key, command, requestId)
      .then(
        (list) => {
          if (!mounted.current) return;
          setModels(list);
          const now = list.find((entry) => entry.key === model.key);
          // A failed build of a good clone leaves "cloned": that is not this command's success.
          const ok = now?.state === (step === "clone" ? "cloned" : "built");
          setSaid({ ok, text: now?.report?.message ?? "" });
        },
        (error: unknown) => {
          if (!mounted.current) return;
          setSaid({ ok: false, text: errorText(error) });
          void reload();
        },
      )
      .finally(() => {
        if (mounted.current) setRun(null);
      });
  };

  const stop = () => {
    if (stopping === active) return;
    setStopping(active);
    void cancelClusterCommand(active).catch(() => undefined);
  };

  const remove = (model: OwnModel) => {
    setSaid(null);
    removeOwnModel(server.id, model.key).then(
      (list) => {
        if (!mounted.current) return;
        setModels(list);
        if (isChosen(use?.choice, model)) use?.onChoose(null);
        const folder = model.folder
          ? ` If ${model.folder} exists there, it stays until you remove it yourself, with its .build folder and its .python file.`
          : "";
        setSaid({ ok: true, text: `${modelName(model)} is off this list. Nothing was deleted on ${server.name}.${folder}` });
      },
      (error: unknown) => {
        if (mounted.current) setSaid({ ok: false, text: errorText(error) });
      },
    );
  };

  const busy = own || (models ?? []).some((model) => model.running);
  return (
    <>
      <span className="c-step-note">
        Use a model codebase that Coperceive does not list, from a public repository at one exact
        commit. Register it, clone it on {server.name}, build its compiled extensions there if it
        has any, then choose Use this code and check the plan.{" "}
        {use ? "" : "The model chosen now takes no registered code: choose a model of the OpenCOOD plugin to run it. "}
        For a script with its own arguments, use the custom pipeline of New evaluation.
      </span>
      {models === null && !said ? <span className="c-step-note">Reading this app&apos;s list…</span> : null}
      {models?.length === 0 ? <span className="c-step-note">No model code is registered for {server.name}.</span> : null}
      {models?.map((model) => (
        <Row
          key={model.key}
          model={model}
          own={run?.key === model.key}
          busy={busy}
          use={use}
          onAsk={ask}
          onRemove={remove}
        />
      ))}
      {active ? (
        <button
          ref={stopRef}
          type="button"
          className="c-secondary"
          style={{ alignSelf: "flex-start" }}
          disabled={stopping === active}
          onClick={stop}
        >
          {stopping === active ? "Stopping…" : "Stop waiting"}
        </button>
      ) : null}
      {lines.length > 0 ? (
        <pre
          className="c-mono"
          role="log"
          aria-label="Command output"
          tabIndex={0}
          style={{ margin: 0, maxHeight: "180px", overflow: "auto", fontSize: "11.5px", whiteSpace: "pre-wrap", ...wrap }}
        >
          {lines.join("\n")}
        </pre>
      ) : null}
      {said?.text ? (
        <span role={said.ok ? "status" : "alert"} style={wrap}>
          {said.text}
        </span>
      ) : null}
      <Register server={server} onListed={setModels} />
      {asking ? (
        <Confirm server={server} {...asking} onConfirm={confirm} onCancel={() => setAsking(null)} />
      ) : null}
    </>
  );
}

function Row({
  model,
  own,
  busy,
  use,
  onAsk,
  onRemove,
}: {
  model: OwnModel;
  /** This panel sent the command that runs for this model. */
  own: boolean;
  busy: boolean;
  use: CodeUse | null;
  onAsk: (event: React.MouseEvent<HTMLButtonElement>, model: OwnModel, step: CodeStep) => void;
  onRemove: (model: OwnModel) => void;
}) {
  const name = modelName(model);
  const state = own && !model.running ? { tone: "preparing" as const, label: "Running" } : stateLabel(model);
  const blocked = buildBlocked(model);
  const chosen = isChosen(use?.choice, model);
  return (
    <div role="group" aria-label={name} className="c-preset" style={{ minWidth: 0 }}>
      <strong style={wrap}>{name}</strong>
      <StatusPill tone={state.tone} label={state.label} />
      {own ? (
        <span className="c-step-note" role="status">
          The command is running on the login node. You can leave this screen; the result is kept here.
        </span>
      ) : model.running ? (
        <span className="c-step-note">
          A {model.running.step} command that was started earlier is still running. Its new output and its result
          appear here.
        </span>
      ) : (
        <span className="c-step-note" style={wrap}>
          {model.problem ?? stateSource(model)}
        </span>
      )}
      {model.folder ? (
        <span className="c-step-note" style={wrap}>
          Folder: <span className="c-mono">{model.folder}</span>
        </span>
      ) : null}
      <div style={{ display: "flex", flexWrap: "wrap", gap: "8px" }}>
        {use ? (
          <button
            type="button"
            className="c-secondary"
            aria-pressed={chosen}
            disabled={!model.folder}
            onClick={() => use.onChoose(chosen ? null : codeChoice(model, false))}
          >
            Use this code
          </button>
        ) : null}
        <button
          type="button"
          className="c-secondary"
          disabled={busy || !model.cloneCommand}
          onClick={(event) => onAsk(event, model, "clone")}
        >
          Clone…
        </button>
        <button
          type="button"
          className="c-secondary"
          disabled={busy || !model.buildCommand || blocked !== null}
          onClick={(event) => onAsk(event, model, "build")}
        >
          Build…
        </button>
        <button type="button" className="c-secondary" disabled={busy} onClick={() => onRemove(model)}>
          Remove from list
        </button>
      </div>
      {use && chosen ? (
        <label className="c-step-note" style={{ display: "flex", gap: "6px", alignItems: "flex-start" }}>
          <input
            type="checkbox"
            checked={use.choice?.build ?? false}
            onChange={(event) => use.onChoose(codeChoice(model, event.target.checked))}
          />
          <span>
            Use the compiled modules of its build folder. Off by default; build the code first. Check
            plan reads the clone, the build and the recorded interpreter on the server.
          </span>
        </label>
      ) : null}
      {blocked ? <span className="c-step-note">{blocked}</span> : null}
    </div>
  );
}

function Confirm({
  server,
  model,
  step,
  onConfirm,
  onCancel,
}: {
  server: Server;
  model: OwnModel;
  step: CodeStep;
  onConfirm: (command: string) => void;
  onCancel: () => void;
}) {
  const clone = step === "clone";
  return (
    <ConfirmCommandDialog
      title={clone ? "Clone this repository?" : "Build this repository's extensions?"}
      serverName={server.name}
      effect={
        clone
          ? "this runs the command below on the login node: it clones the commit and runs no code of the repository"
          : "this runs the command below on the login node: it runs the repository's setup script under your account"
      }
      details={
        <>
          <p>Repository: {model.url}</p>
          <p>Commit: {model.commit}</p>
          <p>Package: {model.package}</p>
          <p>Interpreter: {model.python ?? "the plugin manifest's own"}</p>
          <p>Clone folder: {model.folder}</p>
          {clone ? (
            <p>
              Cloning downloads the files of this commit into that folder, or only checks the folder
              when it is there already, and records the interpreter beside it. It runs git and the
              shell&apos;s own tools, and no code of the repository. The app waits up to{" "}
              {LIMIT_MINUTES.clone} minutes.
            </p>
          ) : (
            <>
              <p>Setup script: {model.setup}</p>
              <p>
                Building copies the clone into {model.folder}.build and runs the setup script there
                with that interpreter. The script is the repository&apos;s code: it can do anything
                your account can, so read it at this commit first. The clone itself is checked again
                afterwards. The app waits up to {LIMIT_MINUTES.build} minutes.
              </p>
              <p>
                If your site does not allow builds on the login node, choose Cancel and run this
                command in a CPU job instead.
              </p>
            </>
          )}
        </>
      }
      command={{ state: "ready", text: (clone ? model.cloneCommand : model.buildCommand) ?? "" }}
      commandLabel="Command"
      confirmLabel={clone ? "Clone" : "Build"}
      onConfirm={onConfirm}
      onCancel={onCancel}
    />
  );
}

function Register({ server, onListed }: { server: Server; onListed: (models: OwnModel[]) => void }) {
  const [form, setForm] = useState<OwnModelForm>(EMPTY);
  const [problems, setProblems] = useState<Partial<Record<FormField, string>>>({});
  const [failed, setFailed] = useState("");
  const [saving, setSaving] = useState(false);
  const id = useId();

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (saving) return;
    setSaving(true);
    setFailed("");
    try {
      const typed = Object.fromEntries(FIELDS.map(({ field }) => [field, form[field].trim()]));
      const listed = await registerOwnModel(server.id, typed as unknown as OwnModelForm);
      setProblems(Object.fromEntries(listed.problems.map(({ field, message }) => [field, message])));
      if (listed.problems.length === 0) setForm(EMPTY);
      onListed(listed.codes);
    } catch (error) {
      setFailed(errorText(error));
    } finally {
      setSaving(false);
    }
  };

  return (
    <form aria-label="Register model code" onSubmit={(event) => void submit(event)} style={column}>
      {FIELDS.map(({ field, label, example }) => {
        const problem = problems[field];
        return (
          <div key={field} style={column}>
            <label className="c-step-note" htmlFor={`${id}-${field}`}>
              {label}
            </label>
            <IdentifierInput
              id={`${id}-${field}`}
              className="c-path-input"
              style={{ flex: "none" }}
              value={form[field]}
              placeholder={example}
              aria-invalid={problem ? true : undefined}
              aria-describedby={problem ? `${id}-${field}-problem` : undefined}
              onChange={(event) => setForm({ ...form, [field]: event.target.value })}
            />
            {problem ? (
              <span id={`${id}-${field}-problem`} role="alert" className="c-step-note" style={{ color: "var(--danger)", ...wrap }}>
                {problem}
              </span>
            ) : null}
          </div>
        );
      })}
      <span className="c-step-note">
        Registering saves these values in this app only; nothing runs. Do not put a user name or a
        token in the address.
      </span>
      <button type="submit" className="c-secondary" style={{ alignSelf: "flex-start" }} disabled={saving}>
        {saving ? "Registering…" : "Register"}
      </button>
      {failed ? (
        <span role="alert" style={wrap}>
          {failed}
        </span>
      ) : null}
    </form>
  );
}

// SPDX-License-Identifier: Apache-2.0
/**
 * "Bring your own model" beside the model step: register a codebase by address and commit,
 * then clone it on the server's login node.
 *
 * Closed by default, and it asks the shell nothing until it is opened. Clone opens the shared
 * confirmation dialog with the exact command; only its confirm button sends it, and the shell
 * refuses any other text. The state is what the last command from this app reported; the
 * cluster is never asked in the background.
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
  listOwnModels,
  modelName,
  registerOwnModel,
  removeOwnModel,
  runOwnModelStep,
  stateLabel,
  stateSource,
  type FormField,
  type OwnModel,
  type OwnModelForm,
} from "./ownModelData";

/** The most output lines kept on screen; older ones are dropped. */
const KEPT_LINES = 500;
const EMPTY: OwnModelForm = { url: "", commit: "", package: "", python: "" };
const FIELDS: { field: FormField; label: string; example: string }[] = [
  { field: "url", label: "Repository address", example: "https://github.com/<owner>/<repository>" },
  { field: "commit", label: "Full commit (40 characters)", example: "0123456789abcdef0123456789abcdef01234567" },
  { field: "package", label: "Python package of the model code", example: "example_pkg" },
  { field: "python", label: "Interpreter on the server (optional, --python)", example: "/opt/envs/model/bin/python" },
];
const column: React.CSSProperties = { display: "flex", flexDirection: "column", gap: "6px", minWidth: 0 };
const wrap: React.CSSProperties = { overflowWrap: "anywhere" };

interface Server {
  id: string;
  name: string;
}

export function OwnModels({ server }: { server: Server }) {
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
          {open ? <Panel server={server} toggle={toggle} /> : null}
        </div>
      </div>
    </section>
  );
}

function Panel({ server, toggle }: { server: Server; toggle: React.RefObject<HTMLButtonElement | null> }) {
  const [models, setModels] = useState<OwnModel[] | null>(null);
  const [asking, setAsking] = useState<OwnModel | null>(null);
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

  const ask = (event: React.MouseEvent<HTMLButtonElement>, model: OwnModel) => {
    opener.current = event.currentTarget;
    opener.current.focus();
    setSaid(null);
    setAsking(model);
  };

  // The dialog's confirm button: the only caller of runOwnModelStep.
  const confirm = (command: string) => {
    if (!asking) return;
    const model = asking;
    const requestId = newRequestId();
    current.current = requestId;
    setAsking(null);
    setLines([]);
    setRun({ key: model.key, requestId });
    void runOwnModelStep(server.id, model.key, command, requestId)
      .then(
        (list) => {
          if (!mounted.current) return;
          setModels(list);
          const now = list.find((entry) => entry.key === model.key);
          setSaid({ ok: now?.state === "cloned", text: now?.report?.message ?? "" });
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
        const folder = model.folder
          ? ` If ${model.folder} exists there, it stays until you remove it yourself, with its .python file and any .build folder.`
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
        commit. This panel registers it and clones it on {server.name}. Building its compiled
        extensions and running it are done with the command line for now:{" "}
        <code>coperceive model build</code> and <code>coperceive model run</code> on the server. For
        a script with its own arguments, use the custom pipeline of New evaluation.
      </span>
      {models === null && !said ? <span className="c-step-note">Reading this app&apos;s list…</span> : null}
      {models?.length === 0 ? <span className="c-step-note">No model code is registered for {server.name}.</span> : null}
      {models?.map((model) => (
        <Row
          key={model.key}
          model={model}
          own={run?.key === model.key}
          busy={busy}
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
        <Confirm server={server} model={asking} onConfirm={confirm} onCancel={() => setAsking(null)} />
      ) : null}
    </>
  );
}

function Row({
  model,
  own,
  busy,
  onAsk,
  onRemove,
}: {
  model: OwnModel;
  /** This panel sent the command that runs for this model. */
  own: boolean;
  busy: boolean;
  onAsk: (event: React.MouseEvent<HTMLButtonElement>, model: OwnModel) => void;
  onRemove: (model: OwnModel) => void;
}) {
  const name = modelName(model);
  const state = own && !model.running ? { tone: "preparing" as const, label: "Running" } : stateLabel(model);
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
          A clone command that was started earlier is still running. Its new output and its result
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
        <button
          type="button"
          className="c-secondary"
          disabled={busy || !model.cloneCommand}
          onClick={(event) => onAsk(event, model)}
        >
          Clone…
        </button>
        <button type="button" className="c-secondary" disabled={busy} onClick={() => onRemove(model)}>
          Remove from list
        </button>
      </div>
    </div>
  );
}

function Confirm({
  server,
  model,
  onConfirm,
  onCancel,
}: {
  server: Server;
  model: OwnModel;
  onConfirm: (command: string) => void;
  onCancel: () => void;
}) {
  return (
    <ConfirmCommandDialog
      title="Clone this repository?"
      serverName={server.name}
      effect="this runs the command below on the login node: it clones the commit and runs no code of the repository"
      details={
        <>
          <p>Repository: {model.url}</p>
          <p>Commit: {model.commit}</p>
          <p>Package: {model.package}</p>
          <p>Interpreter: {model.python ?? "the plugin manifest's own"}</p>
          <p>Clone folder: {model.folder}</p>
          <p>
            Cloning downloads the files of this commit into that folder, or only checks the folder
            when it is there already, and records the interpreter beside it. It runs git and the
            shell&apos;s own tools, and no code of the repository. The app waits up to{" "}
            {LIMIT_MINUTES} minutes.
          </p>
        </>
      }
      command={{ state: "ready", text: model.cloneCommand ?? "" }}
      commandLabel="Command"
      confirmLabel="Clone"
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

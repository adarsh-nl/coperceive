// SPDX-License-Identifier: Apache-2.0
/**
 * "Update on the cluster…" in the cluster version warning.
 *
 * The button opens the shared confirmation dialog, which first shows the app's
 * read-only check of the checkout and then the exact command. Only the dialog's
 * Update button runs it, once, for this server; nothing is remembered for next
 * time. While it runs, its output is shown here with a Stop button. Afterwards
 * the app reads the version again and the caller gets the new status.
 */
import { useEffect, useRef, useState } from "react";
import type React from "react";
import { ConfirmCommandDialog, type ConfirmCommandText } from "../components/ConfirmCommandDialog";
import {
  CLUSTER_PROGRESS_EVENT,
  cancelClusterCommand,
  clusterUpdateCheck,
  clusterUpdateRun,
  listenTauri,
  newRequestId,
  progressForRequest,
  type ClusterUpdateCheck,
  type ClusterUpdateDone,
  type ClusterVersionStatus,
} from "../clusterDatasets";
import { errorText } from "../errors";
import type { UpdateServer } from "../hpc";

/** The most output lines kept on screen; older ones are dropped. */
const KEPT_LINES = 500;

type Phase =
  | { kind: "idle" }
  | { kind: "confirm"; requestId: string; text: ConfirmCommandText; check: ClusterUpdateCheck | null }
  | { kind: "running"; requestId: string; stopping: boolean }
  | { kind: "ended"; ok: boolean; message: string };

export function ClusterUpdate({
  server,
  status,
  onDone,
}: {
  server: UpdateServer;
  status: ClusterVersionStatus;
  /** The update ended and the app read the version again (null: that read did not answer). */
  onDone: (done: ClusterUpdateDone) => void;
}) {
  const [phase, setPhase] = useState<Phase>({ kind: "idle" });
  const [lines, setLines] = useState<string[]>([]);
  const openerRef = useRef<HTMLButtonElement>(null);
  const stopRef = useRef<HTMLButtonElement>(null);
  const unlisten = useRef<(() => void) | null>(null);
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      unlisten.current?.();
      unlisten.current = null;
    };
  }, []);

  // The dialog has closed: Stop while the update runs, the button again once it ended.
  useEffect(() => {
    if (phase.kind === "running") stopRef.current?.focus();
    if (phase.kind === "ended") openerRef.current?.focus();
  }, [phase.kind]);

  const open = (event: React.MouseEvent<HTMLButtonElement>) => {
    event.currentTarget.focus();
    const requestId = newRequestId();
    setPhase({ kind: "confirm", requestId, text: { state: "loading" }, check: null });
    const settle = (text: ConfirmCommandText, check: ClusterUpdateCheck | null) =>
      setPhase((current) =>
        current.kind === "confirm" && current.requestId === requestId ? { ...current, text, check } : current,
      );
    clusterUpdateCheck(server.id, requestId).then(
      (check) =>
        settle(
          check.outcome === "ready"
            ? { state: "ready", text: check.command }
            : { state: "failed", message: check.message },
          check,
        ),
      (error: unknown) => settle({ state: "failed", message: errorText(error) }, null),
    );
  };

  const cancel = () => {
    if (phase.kind === "confirm") void cancelClusterCommand(phase.requestId).catch(() => undefined);
    setPhase({ kind: "idle" });
  };

  // The dialog's Update: the only caller of clusterUpdateRun.
  const confirm = async (command: string) => {
    const requestId = newRequestId();
    setLines([]);
    unlisten.current = await listenTauri<unknown>(CLUSTER_PROGRESS_EVENT, (payload) => {
      const progress = progressForRequest(payload, requestId);
      if (progress?.kind !== "update" || typeof progress.line !== "string") return;
      const line = progress.line;
      setLines((current) => [...current.slice(-(KEPT_LINES - 1)), line]);
    });
    setPhase({ kind: "running", requestId, stopping: false });
    void clusterUpdateRun(server.id, command, requestId)
      .then(
        (done) => {
          if (!mounted.current) return;
          setPhase({ kind: "ended", ok: done.status?.verdict === "same", message: done.message });
          onDone(done);
        },
        (error: unknown) => {
          if (mounted.current) setPhase({ kind: "ended", ok: false, message: errorText(error) });
        },
      )
      .finally(() => {
        unlisten.current?.();
        unlisten.current = null;
      });
  };

  const stop = () => {
    if (phase.kind !== "running" || phase.stopping) return;
    setPhase({ ...phase, stopping: true });
    void cancelClusterCommand(phase.requestId).catch(() => undefined);
  };

  const check = phase.kind === "confirm" ? phase.check : null;
  const location = check?.location ?? status.install.location ?? "";
  const tag = check?.tag ?? `v${status.appVersion.trim()}`;
  const now = check ? [check.current, check.found ? `coperceive ${check.found}` : ""].filter(Boolean).join(", ") : "";
  return (
    <div style={{ flexBasis: "100%", display: "flex", flexDirection: "column", gap: "6px", minWidth: 0 }}>
      {phase.kind === "running" ? null : (
        <button ref={openerRef} type="button" className="c-secondary" style={{ alignSelf: "flex-start" }} onClick={open}>
          Update on the cluster…
        </button>
      )}
      {phase.kind === "confirm" ? (
        <ConfirmCommandDialog
          title="Update coperceive on the cluster?"
          serverName={server.name}
          effect={`this runs the command below on the login node: it fetches release ${tag} into the checkout and reinstalls it there`}
          details={
            <>
              <p>
                Server: {server.name} ({server.hostAlias})
              </p>
              <p>Checkout folder: {location}</p>
              {now ? <p>Now: {now}</p> : null}
              <p>Moves to: release {tag}</p>
              <p>This changes files in that folder on the cluster. It does not submit any job.</p>
            </>
          }
          command={phase.text}
          commandLabel="Command"
          confirmLabel="Update"
          busyLabel="Starting…"
          onConfirm={confirm}
          onCancel={cancel}
        />
      ) : null}
      {phase.kind === "running" ? (
        <span role="status">
          {phase.stopping ? "Stopping the update…" : `Updating coperceive on ${server.name}…`}
        </span>
      ) : null}
      {lines.length > 0 && (phase.kind === "running" || phase.kind === "ended") ? (
        <pre
          className="c-mono"
          role="log"
          aria-label="Update output"
          tabIndex={0}
          style={{ margin: 0, maxHeight: "180px", overflow: "auto", fontSize: "11.5px", whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}
        >
          {lines.join("\n")}
        </pre>
      ) : null}
      {phase.kind === "running" ? (
        <button ref={stopRef} type="button" className="c-secondary" style={{ alignSelf: "flex-start" }} disabled={phase.stopping} onClick={stop}>
          {phase.stopping ? "Stopping…" : "Stop update"}
        </button>
      ) : null}
      {phase.kind === "ended" ? (
        <span role={phase.ok ? "status" : "alert"} style={{ whiteSpace: "pre-wrap" }}>
          {phase.message}
        </span>
      ) : null}
    </div>
  );
}

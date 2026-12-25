// SPDX-License-Identifier: Apache-2.0
/**
 * "Capsule" in the predictions panel: the capsule of the run the viewer shows, in plain
 * language, read only. Closed until it is opened; it asks the server for nothing before.
 */
import { useEffect, useState } from "react";
import { apiBase, authHeaders, errorDetail } from "../api/client";
import { capsuleSummary } from "../desktop/capsule";
import CapsuleSummaryView from "../desktop/CapsuleSummaryView";
import { capsuleOrigin, capsulePath, documentWords, isRunCapsule, missingWords, type CapsuleLoad } from "./runCapsuleData";

export function RunCapsuleView({ load, onRetry }: { load: CapsuleLoad; onRetry: () => void }) {
  if (load.state === "loading") {
    return (
      <p className="muted" role="status">
        Reading the run's capsule…
      </p>
    );
  }
  if (load.state === "error") {
    return (
      <div className="pred-capsule-problem" role="alert">
        <p>Could not read the run's capsule: {load.message}</p>
        <button type="button" className="ghost" onClick={onRetry}>
          Try again
        </button>
      </div>
    );
  }
  const body = load.body;
  if (body.state === "missing") {
    const words = missingWords(body);
    return (
      <div className="pred-capsule-missing">
        <p>{words.lead}</p>
        <pre>
          <code>{body.command}</code>
        </pre>
        <p className="muted">{words.help}</p>
      </div>
    );
  }
  if (body.state === "refused" || !body.capsule) {
    return (
      <p className="pred-capsule-problem" role="alert">
        The capsule cannot be shown. {body.problem}
      </p>
    );
  }
  const summary = capsuleSummary(body.capsule);
  return (
    <div className="pred-capsule-body">
      <p className="muted">{capsuleOrigin(body)}</p>
      <p>{documentWords(body, summary.version)}</p>
      <CapsuleSummaryView summary={summary} />
    </div>
  );
}

type Held = { key: string; load: CapsuleLoad };

export default function RunCapsule({ runId, token }: { runId: string; token: string }) {
  const [open, setOpen] = useState(false);
  // Each Try again is a new request for the same run.
  const [asked, setAsked] = useState(0);
  const [held, setHeld] = useState<Held | null>(null);
  const key = `${asked}\n${runId}`;

  useEffect(() => {
    if (!open) return;
    const wanted = `${asked}\n${runId}`;
    const controller = new AbortController();
    void (async () => {
      const response = await fetch(`${apiBase()}${capsulePath(runId)}`, {
        headers: authHeaders(token),
        signal: controller.signal,
      });
      if (!response.ok) {
        const message = await errorDetail(response);
        if (!controller.signal.aborted) setHeld({ key: wanted, load: { state: "error", message } });
        return;
      }
      const body: unknown = await response.json();
      // An answer for a run or a request that is no longer asked for is dropped.
      if (controller.signal.aborted) return;
      setHeld({
        key: wanted,
        load: isRunCapsule(body)
          ? { state: "answer", body }
          : { state: "error", message: "the server's answer was incomplete." },
      });
    })().catch((error: unknown) => {
      if (!controller.signal.aborted) {
        const message = error instanceof Error ? error.message : "the request failed.";
        setHeld({ key: wanted, load: { state: "error", message } });
      }
    });
    return () => controller.abort();
  }, [open, asked, runId, token]);

  const load: CapsuleLoad = held !== null && held.key === key ? held.load : { state: "loading" };
  return (
    <details className="pred-capsule" onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>Capsule</summary>
      {open ? <RunCapsuleView load={load} onRetry={() => setAsked((n) => n + 1)} /> : null}
    </details>
  );
}

// SPDX-License-Identifier: Apache-2.0
/**
 * In the Feature maps block, for a scene whose maps the run saved but this computer does not
 * have: fetch them from the cluster (the desktop app, a cluster run) or why that is not
 * possible, and for any other run how to copy them by hand. The copy belongs to the app, not to
 * this block: closing the scene does not stop it, and the block picks it up again. Mount it with
 * a key of the run and the scene.
 */
import { useEffect, useRef, useState } from "react";
import { errorText } from "../desktop/errors";
import { readFeatureFetch, requestFeatureFetch, type FetchStanding } from "../desktop/featureFetch";

const READ_EVERY_MS = 1000;

type Props = {
  runId: string;
  sceneId: string;
  /** The maps are on this computer now: read the scene's index again. */
  onArrived: () => void;
};

export default function FeatureFetchControls({ runId, sceneId, onArrived }: Props) {
  const [standing, setStanding] = useState<FetchStanding | null>(null);
  const [asks, setAsks] = useState(0);
  const arrived = useRef(onArrived);
  useEffect(() => {
    arrived.current = onArrived;
  }, [onArrived]);

  // Reads how the fetch stands once, and then every second for as long as one is under way.
  useEffect(() => {
    let stopped = false;
    let timer = 0;
    let following = asks > 0;
    const read = async () => {
      const next = await readFeatureFetch(runId, sceneId);
      if (stopped) return;
      setStanding(next);
      if (next.phase === "done" && following) arrived.current();
      following = next.phase === "asked" || next.phase === "copying";
      if (following) timer = window.setTimeout(() => void read(), READ_EVERY_MS);
    };
    void read();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [runId, sceneId, asks]);

  if (standing === null) return null;
  const copying = standing.phase === "copying";
  if (!standing.available && !copying) {
    return standing.message ? (
      <p className="alert" role="alert">
        {standing.message}
      </p>
    ) : (
      <p className="muted panel-note">
        To see them, copy the scene's features folder into this copy of the run. The viewer guide gives the command
        under Copy the maps by hand.
      </p>
    );
  }
  const ask = () => {
    if (copying) return;
    requestFeatureFetch(runId, sceneId).then(
      () => setAsks((count) => count + 1),
      (error: unknown) => setStanding({ available: true, phase: "failed", message: errorText(error) }),
    );
  };
  return (
    <>
      <button type="button" className="ghost" aria-disabled={copying} onClick={ask}>
        {copying ? "Fetching feature maps…" : "Fetch feature maps…"}
      </button>
      {standing.phase === "failed" ? (
        <p className="alert" role="alert">
          {standing.message}
        </p>
      ) : (
        <p className="muted panel-note" role="status">
          {copying
            ? "Copying them from the cluster. They are shown here once all of them have arrived; you can go on working."
            : standing.phase === "asked"
              ? "The main window shows the command. Confirm it there."
              : "Copies them from the cluster; the main window shows the command first."}
        </p>
      )}
    </>
  );
}

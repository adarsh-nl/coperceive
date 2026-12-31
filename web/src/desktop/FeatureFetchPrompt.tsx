// SPDX-License-Identifier: Apache-2.0
/**
 * The main window's side of "Fetch feature maps…": when the viewer window asks for a
 * scene's maps, shows the command that copies them and runs it once it is confirmed. Both
 * answers bring the viewer back, where the block says how the copy goes.
 */
import { useEffect, useRef, useState } from "react";
import { sizeText } from "../viewer/featureMaps";
import { ConfirmCommandDialog, type ConfirmCommandText } from "./components/ConfirmCommandDialog";
import { errorText } from "./errors";
import {
  dismissFeatureFetch,
  onFeatureFetchAsked,
  planFeatureFetch,
  runFeatureFetch,
  type FetchPlan,
  type FetchQuestion,
} from "./featureFetch";

const DIALOG = '[role="dialog"][aria-modal="true"], [role="alertdialog"]';
export const ANOTHER_QUESTION =
  "Another dialog is open in the main window. Answer or close it there, then fetch the feature maps again.";

type Asked = { question: FetchQuestion; plan: FetchPlan | null; failure: string };

export function FeatureFetchPrompt() {
  const [asked, setAsked] = useState<Asked | null>(null);
  const open = useRef(false);
  useEffect(() => {
    open.current = asked !== null;
  }, [asked]);

  useEffect(() => {
    let disposed = false;
    let stop: (() => void) | undefined;
    const onAsked = (question: FetchQuestion) => {
      if (!open.current && document.querySelector(DIALOG) !== null) {
        void dismissFeatureFetch(question, ANOTHER_QUESTION).catch(() => undefined);
        return;
      }
      setAsked({ question, plan: null, failure: "" });
      const settle = (change: Partial<Asked>) =>
        setAsked((current) => (current?.question === question ? { ...current, ...change } : current));
      planFeatureFetch(question).then(
        (plan) => settle({ plan }),
        (error: unknown) => settle({ failure: errorText(error) }),
      );
    };
    void onFeatureFetchAsked(onAsked).then((unlisten) => {
      if (disposed) unlisten();
      else stop = unlisten;
    });
    return () => {
      disposed = true;
      stop?.();
    };
  }, []);

  if (asked === null) return null;
  const { question, plan, failure } = asked;
  const command: ConfirmCommandText = plan
    ? { state: "ready", text: plan.command }
    : failure
      ? { state: "failed", message: failure }
      : { state: "loading" };
  return (
    <ConfirmCommandDialog
      key={JSON.stringify([question.run_id, question.scene_id])}
      title="Fetch the feature maps of this scene?"
      serverName={plan?.server_name ?? "the cluster"}
      effect="this reads the scene's feature maps and copies them to this computer; it changes nothing there and submits no job"
      command={command}
      commandLabel="Command"
      confirmLabel="Fetch feature maps"
      details={
        <>
          <p>
            Run {question.run_id}, scene {question.scene_id}
            {plan ? `: maps for ${plan.frames} samples, ${sizeText(plan.bytes)}` : ""}.
          </p>
          <p>
            They go into this app's copy of the run, in place of maps of this scene fetched before. Every file is
            checked against what the run recorded, and nothing is kept unless all of them arrive.
          </p>
        </>
      }
      onConfirm={(text) => {
        setAsked(null);
        // The viewer's block says how it ended.
        void runFeatureFetch(question, text).catch(() => undefined);
      }}
      onCancel={() => {
        setAsked(null);
        void dismissFeatureFetch(question).catch(() => undefined);
      }}
    />
  );
}

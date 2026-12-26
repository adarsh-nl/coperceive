// SPDX-License-Identifier: Apache-2.0
import { useEffect, useRef, useState } from "react";
import { SettingRow } from "./components/SettingRow";
import {
  EXPERIMENT_BUILDER_DEFAULT,
  EXPERIMENT_BUILDER_EVENT,
  loadExperimentBuilder,
} from "./experimentBuilderFlag";
import { updatePersistentState } from "./local";
import { defaultNote, onOff } from "./settingsDefaults";

function saveChoice(on: boolean): Promise<void> {
  return updatePersistentState({ experiment_builder: on });
}

/**
 * Settings → General → "Experiment builder (preview)" (main window only): shows New
 * experiment in the HPC workspace. Saved first, then announced, so the sidebar never shows
 * a screen whose plans the desktop shell would still refuse.
 */
export function ExperimentBuilderSetting({
  resetCount = 0,
  load = loadExperimentBuilder,
  save = saveChoice,
}: {
  /** Grows by one each time the General section is reset to its defaults. */
  resetCount?: number;
  load?: () => Promise<boolean>;
  save?: (on: boolean) => Promise<void>;
}) {
  const [checked, setChecked] = useState<boolean>(EXPERIMENT_BUILDER_DEFAULT);
  const [note, setNote] = useState("");
  const seenReset = useRef(resetCount);
  const changes = useRef(0);

  useEffect(() => {
    let live = true;
    void load()
      .then((saved) => {
        if (live && changes.current === 0) setChecked(saved);
      })
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [load]);

  const change = async (on: boolean) => {
    changes.current += 1;
    const mine = changes.current;
    setChecked(on);
    setNote("");
    try {
      await save(on);
    } catch {
      if (changes.current !== mine) return;
      setChecked(!on);
      setNote("Coperceive could not save this setting, so it did not change. Try again; if it keeps failing, restart Coperceive.");
      return;
    }
    if (changes.current === mine) {
      window.dispatchEvent(new CustomEvent(EXPERIMENT_BUILDER_EVENT, { detail: on }));
    }
  };

  useEffect(() => {
    if (resetCount === seenReset.current) return;
    seenReset.current = resetCount;
    void change(EXPERIMENT_BUILDER_DEFAULT);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [resetCount]);

  return (
    <div style={{ borderTop: "1px solid var(--line-subtle)" }}>
      <SettingRow
        checked={checked}
        title="Experiment builder (preview)"
        description={`Adds New experiment to the HPC workspace: choose prepared scenes, a model of the cluster's model list, a preset and faults, and submit the job after you have read it. Still being finished. ${defaultNote(onOff(EXPERIMENT_BUILDER_DEFAULT))}`}
        onChange={(next) => void change(next)}
      />
      {note ? (
        <div role="alert" style={{ padding: "0 0 8px 24px", fontSize: "12px", lineHeight: 1.4, color: "var(--text)" }}>
          {note}
        </div>
      ) : null}
    </div>
  );
}

// SPDX-License-Identifier: Apache-2.0
import { useEffect, useId, useRef, useState } from "react";
import { SettingRow } from "./components/SettingRow";
import { PERMISSION_FAILED, requestJobNotificationPermission, type PermissionAnswer } from "./jobNotifications";
import { getPersistentState, updatePersistentState } from "./local";
import { defaultNote, onOff, SETTINGS_DEFAULTS } from "./settingsDefaults";

const DEFAULT_ON = SETTINGS_DEFAULTS.general.notify_job_finished;

async function loadSaved(): Promise<boolean> {
  const saved = (await getPersistentState())?.notify_job_finished;
  return typeof saved === "boolean" ? saved : DEFAULT_ON;
}

function saveChoice(on: boolean): Promise<void> {
  return updatePersistentState({ notify_job_finished: on });
}

/**
 * Settings → General → "Notify me when a cluster job finishes" (main window
 * only). Turning it on first makes sure the system lets the app notify; when
 * it does not, the switch goes back to off and a note says why and what to do.
 * Turning it off asks nothing.
 */
export function JobNotificationSetting({
  resetCount = 0,
  ask = requestJobNotificationPermission,
  load = loadSaved,
  save = saveChoice,
}: {
  /** Grows by one each time the General section is reset to its defaults. */
  resetCount?: number;
  ask?: () => Promise<PermissionAnswer>;
  load?: () => Promise<boolean>;
  save?: (on: boolean) => Promise<void>;
}) {
  const [checked, setChecked] = useState<boolean>(DEFAULT_ON);
  const [asking, setAsking] = useState(false);
  const [note, setNote] = useState("");
  const noteId = useId();
  const seenReset = useRef(resetCount);
  // Grows with every change made here (on, off, reset). The saved value, or the
  // system's answer, that arrives for an earlier change is dropped.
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

  const turnOff = () => {
    changes.current += 1;
    setNote("");
    setAsking(false);
    setChecked(false);
    void save(false).catch(() => undefined);
  };

  useEffect(() => {
    if (resetCount === seenReset.current) return;
    seenReset.current = resetCount;
    changes.current += 1;
    setNote("");
    setAsking(false);
    setChecked(DEFAULT_ON);
    void save(DEFAULT_ON).catch(() => undefined);
  }, [resetCount, save]);

  const turnOn = async () => {
    changes.current += 1;
    const mine = changes.current;
    setNote("");
    setChecked(true);
    setAsking(true);
    const answer = await ask().catch((): PermissionAnswer => ({ ok: false, message: PERMISSION_FAILED }));
    // Reset to defaults came first: it has set and saved the default, and this answer is dropped.
    if (changes.current !== mine) return;
    setAsking(false);
    if (!answer.ok) {
      setChecked(false);
      setNote(answer.message);
      return;
    }
    void save(true).catch(() => undefined);
  };

  return (
    <div style={{ borderTop: "1px solid var(--line-subtle)" }}>
      <SettingRow
        checked={checked}
        busy={asking}
        describedBy={note ? noteId : undefined}
        title="Notify me when a cluster job finishes"
        description={`Shows a system notification when a job this app is watching finishes, fails or is cancelled. Works only while Coperceive is open. ${defaultNote(onOff(DEFAULT_ON))}`}
        onChange={(next) => (next ? void turnOn() : turnOff())}
      />
      {note ? (
        <div
          id={noteId}
          role="alert"
          style={{ padding: "0 0 8px 24px", fontSize: "12px", lineHeight: 1.4, color: "var(--text)" }}
        >
          {note}
        </div>
      ) : null}
    </div>
  );
}

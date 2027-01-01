// SPDX-License-Identifier: Apache-2.0
/**
 * "Fault studio" (Settings → Viewer, main window only): whether the viewer shows the Fault
 * studio block. On by default; the block starts with "Show fault studio" off and asks the
 * server for nothing until it is turned on. A page in a browser cannot save the setting and always has the block. Stored in
 * state.json as `fault_studio`; the viewer window reads it (the Rust state layer refuses a
 * write from that window), applies a change made in this window at once and reads it again on
 * focus.
 */
import { useEffect, useState } from "react";
import { getViewerPreferences, updatePersistentState } from "../desktop/local";

export const DEFAULT_FAULT_STUDIO = true;

/** Fired on window when the setting changes in this window; detail is the new value. */
export const FAULT_STUDIO_EVENT = "coperceive-fault-studio";

/** The value of a state.json-shaped object, when it holds a boolean. */
export function faultStudioFrom(state: unknown): boolean | null {
  if (!state || typeof state !== "object") return null;
  const value = (state as { fault_studio?: unknown }).fault_studio;
  return typeof value === "boolean" ? value : null;
}

/** What the window was opened with, before any read of state.json answers. */
export function initialFaultStudio(): boolean {
  if (typeof window === "undefined") return DEFAULT_FAULT_STUDIO;
  return faultStudioFrom(window.__COPERCEIVE_INITIAL_STATE__) ?? DEFAULT_FAULT_STUDIO;
}

export async function loadFaultStudio(): Promise<boolean> {
  const saved = await getViewerPreferences().catch(() => null);
  return faultStudioFrom(saved) ?? initialFaultStudio();
}

export function saveFaultStudio(on: boolean): void {
  window.dispatchEvent(new CustomEvent(FAULT_STUDIO_EVENT, { detail: on }));
  void updatePersistentState({ fault_studio: on }).catch(() => undefined);
}

export function useFaultStudioSetting(): [boolean, (on: boolean) => void] {
  const [on, setOn] = useState<boolean>(initialFaultStudio);
  useEffect(() => {
    let active = true;
    let changed = false;
    const onChange = (event: Event) => {
      const next = (event as CustomEvent<unknown>).detail;
      if (typeof next === "boolean") {
        changed = true;
        setOn(next);
      }
    };
    const reread = () => {
      void loadFaultStudio().then((saved) => {
        if (active) setOn(saved);
      });
    };
    window.addEventListener(FAULT_STUDIO_EVENT, onChange);
    window.addEventListener("focus", reread);
    void loadFaultStudio().then((saved) => {
      // A change made while the saved value loaded wins.
      if (active && !changed) setOn(saved);
    });
    return () => {
      active = false;
      window.removeEventListener(FAULT_STUDIO_EVENT, onChange);
      window.removeEventListener("focus", reread);
    };
  }, []);
  return [on, saveFaultStudio];
}

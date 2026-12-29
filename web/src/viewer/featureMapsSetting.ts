// SPDX-License-Identifier: Apache-2.0
/**
 * "Feature maps (preview)" (Settings → Viewer, main window only): whether the viewer offers
 * its Feature maps panel, which draws the feature maps a run captured (`coperceive model run
 * --capture-features`). Off by default while the feature lands in parts. Stored in
 * state.json as `feature_maps`; the viewer only reads it, and reads it again when its window
 * gets focus, so a change made in the main window applies when you come back.
 */
import { useEffect, useState } from "react";
import { getViewerPreferences, updatePersistentState } from "../desktop/local";

export const DEFAULT_FEATURE_MAPS = false;

/** Fired on window when the setting changes in this window; detail is the new value. */
export const FEATURE_MAPS_EVENT = "coperceive-feature-maps";

/** What the window was opened with, before any read of state.json answers. */
export function initialFeatureMaps(): boolean {
  if (typeof window === "undefined") return DEFAULT_FEATURE_MAPS;
  const init = window.__COPERCEIVE_INITIAL_STATE__ as { feature_maps?: unknown } | undefined;
  return typeof init?.feature_maps === "boolean" ? init.feature_maps : DEFAULT_FEATURE_MAPS;
}

export async function loadFeatureMaps(): Promise<boolean> {
  const saved = await getViewerPreferences().catch(() => null);
  return typeof saved?.feature_maps === "boolean" ? saved.feature_maps : initialFeatureMaps();
}

export function saveFeatureMaps(on: boolean): void {
  window.dispatchEvent(new CustomEvent(FEATURE_MAPS_EVENT, { detail: on }));
  void updatePersistentState({ feature_maps: on }).catch(() => undefined);
}

/** The saved value, kept in step with changes in this window and read again on focus. */
export function useFeatureMaps(): [boolean, (on: boolean) => void] {
  const [on, setOn] = useState<boolean>(initialFeatureMaps);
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
      void loadFeatureMaps().then((saved) => {
        if (active) setOn(saved);
      });
    };
    window.addEventListener(FEATURE_MAPS_EVENT, onChange);
    window.addEventListener("focus", reread);
    void loadFeatureMaps().then((saved) => {
      // A change made while the saved value loaded wins.
      if (active && !changed) setOn(saved);
    });
    return () => {
      active = false;
      window.removeEventListener(FEATURE_MAPS_EVENT, onChange);
      window.removeEventListener("focus", reread);
    };
  }, []);
  return [on, saveFeatureMaps];
}

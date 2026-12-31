// SPDX-License-Identifier: Apache-2.0
/**
 * "Edit boxes" (Settings → Viewer, main window only): whether the viewer shows Edit boxes,
 * which writes annotation patches beside the scenes. On by default; the card starts closed and
 * asks the server for nothing until it is shown. A page in a browser cannot save the setting
 * and always has the card. Stored in state.json as `annotation_editing`; the viewer
 * window reads it (the Rust state layer refuses a write from that window), applies a
 * change made in this window at once and reads the setting again when it gets focus.
 */
import { useEffect, useState } from "react";
import { getViewerPreferences, updatePersistentState } from "../desktop/local";

export const DEFAULT_ANNOTATION_EDITING = true;

/** Fired on window when the setting changes in this window; detail is the new value. */
export const ANNOTATION_EDITING_EVENT = "coperceive-annotation-editing";

/** The value of a state.json-shaped object, when it holds a boolean. */
export function annotationEditingFrom(state: unknown): boolean | null {
  if (!state || typeof state !== "object") return null;
  const value = (state as { annotation_editing?: unknown }).annotation_editing;
  return typeof value === "boolean" ? value : null;
}

/** What the window was opened with, before any read of state.json answers. */
export function initialAnnotationEditing(): boolean {
  if (typeof window === "undefined") return DEFAULT_ANNOTATION_EDITING;
  return annotationEditingFrom(window.__COPERCEIVE_INITIAL_STATE__) ?? DEFAULT_ANNOTATION_EDITING;
}

export async function loadAnnotationEditing(): Promise<boolean> {
  const saved = await getViewerPreferences().catch(() => null);
  return annotationEditingFrom(saved) ?? initialAnnotationEditing();
}

export function saveAnnotationEditing(on: boolean): void {
  window.dispatchEvent(new CustomEvent(ANNOTATION_EDITING_EVENT, { detail: on }));
  void updatePersistentState({ annotation_editing: on }).catch(() => undefined);
}

export function useAnnotationEditing(): [boolean, (on: boolean) => void] {
  const [on, setOn] = useState<boolean>(initialAnnotationEditing);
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
      void loadAnnotationEditing().then((saved) => {
        if (active) setOn(saved);
      });
    };
    window.addEventListener(ANNOTATION_EDITING_EVENT, onChange);
    window.addEventListener("focus", reread);
    void loadAnnotationEditing().then((saved) => {
      // A change made while the saved value loaded wins.
      if (active && !changed) setOn(saved);
    });
    return () => {
      active = false;
      window.removeEventListener(ANNOTATION_EDITING_EVENT, onChange);
      window.removeEventListener("focus", reread);
    };
  }, []);
  return [on, saveAnnotationEditing];
}

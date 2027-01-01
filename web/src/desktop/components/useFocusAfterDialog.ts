// SPDX-License-Identifier: Apache-2.0
import { useCallback, useEffect, useRef } from "react";

/**
 * Where the keyboard goes when a confirmation dialog has closed.
 *
 * The dialog gives the focus back to the button that opened it. That button is often gone
 * by then: the action succeeded, or a status read removed it while the dialog was open. The
 * focus then goes to `target()` instead of being left on the page body.
 *
 * Returns a function to call just before closing the dialog after a success: the focus then
 * goes to `target()` even when the button is still there, as it may leave a moment later.
 */
export function useFocusAfterDialog(open: boolean, target: () => HTMLElement | null): () => void {
  const wasOpen = useRef(false);
  const succeeded = useRef(false);
  const latest = useRef(target);
  useEffect(() => {
    latest.current = target;
  });
  // After the render that removed the dialog, whose own clean-up has run by then.
  useEffect(() => {
    if (open) {
      wasOpen.current = true;
      return;
    }
    if (!wasOpen.current) return;
    wasOpen.current = false;
    const active = document.activeElement;
    if (succeeded.current || active === null || active === document.body) latest.current()?.focus();
    succeeded.current = false;
  }, [open]);
  return useCallback(() => {
    succeeded.current = true;
  }, []);
}

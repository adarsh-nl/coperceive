// SPDX-License-Identifier: Apache-2.0
/** Record window-level errors and console.error calls for diagnostics. */

export interface RecordedUiError {
  message: string;
  stack?: string;
}

export interface RecordedCspViolation {
  violatedDirective: string;
  effectiveDirective: string;
  blockedURI: string;
  sourceFile: string;
  lineNumber: number;
  columnNumber: number;
  disposition: string;
}

const MAX_CONSOLE_ERRORS = 50;
const MAX_CSP_VIOLATIONS = 50;

export function stripQueryAndFragment(uri: string): string {
  const q = uri.indexOf("?");
  const h = uri.indexOf("#");
  let cut = uri.length;
  if (q !== -1 && q < cut) cut = q;
  if (h !== -1 && h < cut) cut = h;
  return uri.slice(0, cut);
}

let cspRecorderInstalled = false;

export function installCspViolationRecorder(): () => void {
  if (typeof window === "undefined" || typeof document === "undefined") {
    return () => {};
  }
  const host = window as unknown as { __COPERCEIVE_CSP_VIOLATIONS__?: RecordedCspViolation[] };
  if (!Array.isArray(host.__COPERCEIVE_CSP_VIOLATIONS__)) {
    host.__COPERCEIVE_CSP_VIOLATIONS__ = [];
  }
  if (cspRecorderInstalled) {
    return () => {};
  }
  cspRecorderInstalled = true;
  const onViolation = (event: Event) => {
    const e = event as SecurityPolicyViolationEvent;
    if (!Array.isArray(host.__COPERCEIVE_CSP_VIOLATIONS__)) {
      host.__COPERCEIVE_CSP_VIOLATIONS__ = [];
    }
    host.__COPERCEIVE_CSP_VIOLATIONS__.push({
      violatedDirective: String(e.violatedDirective || ""),
      effectiveDirective: String(e.effectiveDirective || ""),
      blockedURI: stripQueryAndFragment(String(e.blockedURI || "")),
      sourceFile: stripQueryAndFragment(String(e.sourceFile || "")),
      lineNumber: typeof e.lineNumber === "number" ? e.lineNumber : 0,
      columnNumber: typeof e.columnNumber === "number" ? e.columnNumber : 0,
      disposition: String(e.disposition || ""),
    });
    if (host.__COPERCEIVE_CSP_VIOLATIONS__.length > MAX_CSP_VIOLATIONS) {
      host.__COPERCEIVE_CSP_VIOLATIONS__.shift();
    }
  };
  document.addEventListener("securitypolicyviolation", onViolation);
  return () => {
    document.removeEventListener("securitypolicyviolation", onViolation);
    cspRecorderInstalled = false;
  };
}

function appendConsoleError(args: unknown[]): void {
  const formatted = args
    .map((item) => {
      if (item instanceof Error) return item.stack || item.message;
      if (typeof item === "string") return item;
      try {
        return JSON.stringify(item);
      } catch {
        return String(item);
      }
    })
    .join(" ");
  const host = window as unknown as { __COPERCEIVE_CONSOLE_ERRORS__?: string[] };
  if (!Array.isArray(host.__COPERCEIVE_CONSOLE_ERRORS__)) {
    host.__COPERCEIVE_CONSOLE_ERRORS__ = [];
  }
  host.__COPERCEIVE_CONSOLE_ERRORS__.push(formatted);
  if (host.__COPERCEIVE_CONSOLE_ERRORS__.length > MAX_CONSOLE_ERRORS) {
    host.__COPERCEIVE_CONSOLE_ERRORS__.shift();
  }
}

/**
 * The notification plugin's page script asks, in every window, whether
 * notifications are allowed. Only the main window may ask
 * (src-tauri/capabilities/default.json), so in the viewer window the desktop
 * shell refuses that one call. The refusal is expected and is not an error of
 * the app: it is not recorded. The two texts are the shell's, for a
 * development build and for a release build.
 */
export function isExpectedNotificationRefusal(reason: unknown): boolean {
  return (
    typeof reason === "string" &&
    (reason.startsWith("notification.is_permission_granted not allowed") ||
      reason === "Command plugin:notification|is_permission_granted not allowed by ACL")
  );
}

export function recordGlobalError(value: RecordedUiError): void {
  (window as unknown as { __COPERCEIVE_LAST_ERROR__?: RecordedUiError }).__COPERCEIVE_LAST_ERROR__ = value;
  try {
    localStorage.setItem("coperceive-last-ui-error", JSON.stringify(value));
  } catch {
    // Storage can be unavailable; the in-memory record still works.
  }
}

export function installGlobalErrorRecorders(): () => void {
  const host = window as unknown as { __COPERCEIVE_CONSOLE_ERRORS__?: string[] };
  if (!Array.isArray(host.__COPERCEIVE_CONSOLE_ERRORS__)) {
    host.__COPERCEIVE_CONSOLE_ERRORS__ = [];
  }
  const origConsoleError = console.error;
  console.error = (...args: unknown[]) => {
    appendConsoleError(args);
    origConsoleError.apply(console, args);
  };
  const onError = (event: ErrorEvent) => {
    recordGlobalError({
      message: event.message,
      stack: event.error instanceof Error ? event.error.stack : undefined,
    });
  };
  const onRejection = (event: PromiseRejectionEvent) => {
    if (isExpectedNotificationRefusal(event.reason)) {
      event.preventDefault();
      return;
    }
    recordGlobalError({ message: String(event.reason) });
  };
  window.addEventListener("error", onError);
  window.addEventListener("unhandledrejection", onRejection);
  return () => {
    if (console.error) {
      console.error = origConsoleError;
    }
    window.removeEventListener("error", onError);
    window.removeEventListener("unhandledrejection", onRejection);
  };
}

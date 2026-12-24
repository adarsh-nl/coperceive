// SPDX-License-Identifier: Apache-2.0
/**
 * The viewer window has no notification permission, so the desktop shell
 * refuses the one question the notification plugin's page script asks there.
 * That refusal is expected and must not show up as the app's last error.
 */
import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "http://127.0.0.1/" });
const globals = globalThis as unknown as Record<string, unknown>;
globals.window = dom.window;
globals.document = dom.window.document;

const { installGlobalErrorRecorders, isExpectedNotificationRefusal } = await import("./globalErrors.ts");

const DEVELOPMENT_BUILD =
  'notification.is_permission_granted not allowed on window "viewer", webview "viewer", URL: http://127.0.0.1:1234/';
const RELEASE_BUILD = "Command plugin:notification|is_permission_granted not allowed by ACL";

function reject(reason: unknown) {
  const event = new dom.window.Event("unhandledrejection", { cancelable: true });
  Object.assign(event, { reason });
  dom.window.dispatchEvent(event);
  return event;
}

const lastError = () =>
  (dom.window as unknown as { __COPERCEIVE_LAST_ERROR__?: { message: string } }).__COPERCEIVE_LAST_ERROR__;

test("the refused permission question is not recorded; every other rejection still is", () => {
  const uninstall = installGlobalErrorRecorders();
  try {
    for (const reason of [DEVELOPMENT_BUILD, RELEASE_BUILD]) {
      const event = reject(reason);
      assert.equal(event.defaultPrevented, true, reason);
      assert.equal(lastError(), undefined, reason);
    }
    const others: unknown[] = [
      "notification.notify not allowed on window \"viewer\"",
      "Command plugin:notification|notify not allowed by ACL",
      "Command plugin:dialog|open not allowed by ACL",
      new Error(RELEASE_BUILD),
      { message: DEVELOPMENT_BUILD },
      undefined,
    ];
    for (const reason of others) {
      assert.equal(isExpectedNotificationRefusal(reason), false, String(reason));
      const event = reject(reason);
      assert.equal(event.defaultPrevented, false, String(reason));
      assert.equal(lastError()?.message, String(reason));
    }
  } finally {
    uninstall();
  }
});

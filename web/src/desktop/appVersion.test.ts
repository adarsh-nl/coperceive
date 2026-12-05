// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { appVersionLine, readSettingsVersion } from "./appVersion.ts";

test("the Settings version line shows the version the app reports at runtime", async () => {
  // A version no build ships, so a hard-coded or package.json value cannot pass.
  let asked = 0;
  const version = await readSettingsVersion({
    canAsk: () => true,
    getVersion: async () => {
      asked++;
      return " 9.8.7-runtime ";
    },
  });
  assert.equal(asked, 1);
  assert.equal(version, "9.8.7-runtime");
  assert.equal(appVersionLine(version), "Coperceive 9.8.7-runtime");
});

test("outside the desktop app, or when the app does not answer, Settings shows no version", async () => {
  let asked = 0;
  const notAsked = await readSettingsVersion({
    canAsk: () => false,
    getVersion: async () => {
      asked++;
      return "9.8.7";
    },
  });
  assert.equal(notAsked, null);
  assert.equal(asked, 0, "a browser or the viewer window never calls the app");
  assert.equal(
    await readSettingsVersion({
      canAsk: () => true,
      getVersion: async () => {
        throw new Error("IPC unavailable");
      },
    }),
    null,
  );
  assert.equal(await readSettingsVersion({ canAsk: () => true, getVersion: async () => "  " }), null);
  // No window and no Tauri IPC (plain node): nothing is shown and nothing throws.
  assert.equal(await readSettingsVersion(), null);
  assert.equal(appVersionLine(null), null);
});

test("Settings renders the runtime version line, never a built-in one", () => {
  const view = readFileSync(new URL("./SettingsView.tsx", import.meta.url), "utf8");
  assert.match(view, /readSettingsVersion\(\)/);
  assert.match(view, /appVersionLine\(appVersion\)/);
  assert.match(view, /\{versionLine\}/);
  assert.doesNotMatch(view, /package\.json/);
  assert.doesNotMatch(view, /Coperceive \d+\.\d+/);
  const source = readFileSync(new URL("./appVersion.ts", import.meta.url), "utf8");
  assert.doesNotMatch(source, /package\.json/);
  assert.doesNotMatch(source, /["'`]\d+\.\d+\.\d+/, "no literal version fallback");
});

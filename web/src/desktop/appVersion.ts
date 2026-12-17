// SPDX-License-Identifier: Apache-2.0
import { isTauriEnvironment, isViewerWindow } from "./local";

export interface SettingsVersionDeps {
  /** True when this window may ask the app for its version. */
  canAsk?: () => boolean;
  /** The version source; Tauri's getVersion() when not given. */
  getVersion?: () => Promise<string>;
}

/**
 * The running app's version for the Settings line, read at runtime from
 * Tauri's getVersion(): the bundle version (package_info().version), the same
 * one the About panel and the updater report. Null in a browser, in the
 * viewer window (its capability grants no core:app permission), or when the
 * call fails. There is no built-in fallback: no version is better than a
 * wrong one.
 */
export async function readSettingsVersion(deps: SettingsVersionDeps = {}): Promise<string | null> {
  const canAsk = deps.canAsk ? deps.canAsk() : isTauriEnvironment() && !isViewerWindow();
  if (!canAsk) return null;
  try {
    const getVersion = deps.getVersion ?? (await import("@tauri-apps/api/app")).getVersion;
    const version = await getVersion();
    return typeof version === "string" && version.trim().length > 0 ? version.trim() : null;
  } catch {
    return null;
  }
}

/** "Coperceive <version>", or null (show nothing) when the version is unknown. */
export function appVersionLine(version: string | null): string | null {
  return version ? `Coperceive ${version}` : null;
}

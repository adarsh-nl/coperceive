// SPDX-License-Identifier: Apache-2.0
import { hasDesktopController, isTauriEnvironment, pickSavePath, saveExportedFile } from "../desktop/local";

/**
 * Saves a CSV text: the desktop app asks where with its save dialog, a browser downloads
 * it under `name`. Answers the sentence to show, also when nothing was saved; `what` is
 * the thing saved, for example "failure list", and `hint` what else helps when it is refused.
 */
export async function saveCsv(text: string, name: string, what: string, hint?: string): Promise<string> {
  if (isTauriEnvironment() || hasDesktopController()) {
    const chosen = await pickSavePath(name, "csv");
    if (!chosen) return `The ${what} was not saved: no file was chosen.`;
    try {
      return `Saved the ${what} to ${await saveExportedFile(undefined, new TextEncoder().encode(text))}.`;
    } catch (error) {
      // The app's commands reject with a plain text.
      const said = (error instanceof Error ? error.message : String(error)).replace(/[.\s]*$/, "");
      return `The ${what} was not saved: ${said}. Export it again and choose another folder${hint ? `, ${hint}` : ""}.`;
    }
  }
  const url = URL.createObjectURL(new Blob([text], { type: "text/csv;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  // Let go of the file once the browser has started saving it.
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  return `Your browser saves the ${what} as ${name}.`;
}

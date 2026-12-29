// SPDX-License-Identifier: Apache-2.0
/**
 * New evaluation's "Save feature maps" (built-in models): the run line's
 * `--capture-features` and `--capture-max-bytes`, as `coperceive model run` takes them
 * (docs/spec/feature-capture.md). The form takes the budget in MiB and sends bytes.
 */
export const MIB = 1024 * 1024;
export const DEFAULT_BUDGET_MIB = 256;

/** What is wrong with the budget as typed, or null (empty means the default budget). */
export function captureBudgetProblem(text: string): string | null {
  const typed = text.trim();
  if (!typed) return null;
  if (!/^[0-9]+$/.test(typed) || Number(typed) < 1) {
    return `Give the feature-map budget as a whole number of MiB above 0, for example ${DEFAULT_BUDGET_MIB}, or leave it empty for the default (${DEFAULT_BUDGET_MIB} MiB).`;
  }
  if (!Number.isSafeInteger(Number(typed) * MIB)) {
    return "That feature-map budget is larger than this app can send. Give a smaller number of MiB.";
  }
  return null;
}

/** The budget in bytes for `--capture-max-bytes`; undefined for the default or a bad value. */
export function captureBudgetBytes(text: string): number | undefined {
  const typed = text.trim();
  return typed && captureBudgetProblem(typed) === null ? Number(typed) * MIB : undefined;
}

/** The review line: whether the job saves feature maps, and within what. */
export function captureLabel(on: boolean, budgetText: string): string {
  if (!on) return "Not saved";
  const bytes = captureBudgetBytes(budgetText);
  return bytes === undefined
    ? `Saved, at most ${DEFAULT_BUDGET_MIB} MiB for the run (the default)`
    : `Saved, at most ${budgetText.trim()} MiB (${bytes} bytes) for the run`;
}

// SPDX-License-Identifier: Apache-2.0
/** Which columns of a `GridTable` (`components/Page.tsx`) fit in its width. */

/** The least width of the columns with the gaps and side padding of `.c-grid-row`. */
export function gridMinWidth(columns: Array<{ min: number }>): number {
  return columns.reduce((sum, column) => sum + column.min, 0) + 12 * (columns.length - 1) + 48;
}

/**
 * The columns that fit in `width` px: those with a `drop` number leave in that order
 * until the rest fits. Without a width (not measured yet) every column stays.
 */
export function fittingColumns<C extends { min: number; drop?: number }>(columns: C[], width: number | null): C[] {
  let shown = columns;
  while (width !== null && gridMinWidth(shown) > width) {
    const next = Math.min(...shown.map((column) => column.drop ?? Infinity));
    if (next === Infinity) break;
    shown = shown.filter((column) => column.drop !== next);
  }
  return shown;
}

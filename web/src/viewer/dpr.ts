/**
 * Maximum devicePixelRatio used by the 3D WebGL viewer and 2D overlays.
 *
 * Keeps macOS Retina (2x) and Windows HiDPI (125%, 150%, 200%) displays crisp
 * while capping 3x+ displays so pixel count and UnrealBloomPass cost stay
 * bounded (<= 4x pixels vs 1x, instead of 9x+ at 3x DPR).
 */
export const MAX_VIEWER_DPR = 2;

/**
 * Clamps `window.devicePixelRatio` into `[1, maxDpr]`.
 * Non-finite, non-positive, or missing values fall back safely to `1`.
 */
export function capDevicePixelRatio(
  rawDpr: number | null | undefined,
  maxDpr: number = MAX_VIEWER_DPR,
): number {
  const cap = Number.isFinite(maxDpr) && maxDpr >= 1 ? maxDpr : MAX_VIEWER_DPR;
  if (typeof rawDpr !== "number" || !Number.isFinite(rawDpr) || rawDpr <= 0) {
    return 1;
  }
  return Math.min(Math.max(rawDpr, 1), cap);
}

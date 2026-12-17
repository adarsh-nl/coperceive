// SPDX-License-Identifier: Apache-2.0
// The one-line outcome under the dataset header after a prepare: a submitted job (ok) or a
// watched job that ended without completing (error). A failure never carries the check mark
// or the success colours.

export type PrepareNotice = { tone: "ok" | "error"; text: string };

export function PrepareOutcome({ notice }: { notice: PrepareNotice }) {
  if (notice.tone === "error") {
    return (
      <div role="alert" className="dv-outcome is-error">
        {notice.text}
      </div>
    );
  }
  return (
    <div role="status" className="dv-outcome">
      ✓ {notice.text}
    </div>
  );
}

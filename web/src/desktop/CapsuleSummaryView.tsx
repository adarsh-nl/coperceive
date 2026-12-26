// SPDX-License-Identifier: Apache-2.0
/**
 * The plain-language body of a capsule or a version 1 card (`capsuleSummary`): its
 * sections, whether it can run again, and what it does not record. One view for every
 * place that shows one: "Show capsule" in Run history and Job watch, and the viewer's
 * predictions panel.
 */
import type { CapsuleSummary } from "./capsule";

const list = { margin: "0.2rem 0", paddingLeft: "1.1rem" } as const;
const capsuleHeading = { margin: "0.5rem 0 0", fontSize: "12px", fontWeight: 600 } as const;

export default function CapsuleSummaryView({ summary }: { summary: CapsuleSummary }) {
  return (
    <>
      {summary.sections.map((section) => (
        <div key={section.title}>
          <h4 style={capsuleHeading}>{section.title}</h4>
          <ul style={list}>
            {section.lines.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        </div>
      ))}
      <p style={{ margin: "0.4rem 0 0" }}>{summary.rerun}</p>
      {summary.unknown.length > 0 ? (
        <div>
          <h4 style={capsuleHeading}>Not recorded, and left blank in the file</h4>
          <ul style={list}>
            {summary.unknown.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        </div>
      ) : null}
    </>
  );
}

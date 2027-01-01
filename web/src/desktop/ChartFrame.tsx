// SPDX-License-Identifier: Apache-2.0
/**
 * The frame of the desktop pages' charts: a title, both axes with round ticks and their names,
 * and room for what is drawn in it. A training's curves and a sweep's scores use it.
 */
import type { ReactNode } from "react";
import { scaleLinear, type Extent } from "../viewer/charts";
import { axisTicks, clamp, shortNumber, valueDomain } from "./curvePlot";

const WIDTH = 720;
const HEIGHT = 210;
const PLOT = { left: 68, right: WIDTH - 12, top: 10, bottom: HEIGHT - 40 };
const small = { fontSize: "12px", fill: "var(--text-subtle)" } as const;

type Scale = (value: number) => number;
type ChartFrameProps = {
  title: string;
  /** What the chart shows in numbers, for a reader who does not see it. */
  summary: string;
  xName: string;
  yName: string;
  domain: Extent;
  /** Every value drawn: the vertical axis goes from the lowest to the highest, with some room. */
  values: number[];
  children: (x: Scale, y: Scale) => ReactNode;
};

/** One chart: the frame, both axes with their names, and what `children` draws in it. */
export function ChartFrame({ title, summary, xName, yName, domain, values, children }: ChartFrameProps) {
  const levels = valueDomain(values);
  const x = scaleLinear(domain, PLOT.left, PLOT.right);
  const level = scaleLinear(levels, PLOT.bottom, PLOT.top);
  // A value too large for the domain (valueDomain) lies on the chart's edge.
  const y = (value: number) => level(clamp(value, levels));
  const middle = (PLOT.top + PLOT.bottom) / 2;
  return (
    <figure style={{ margin: 0 }}>
      <figcaption style={{ fontWeight: 500 }}>{title}</figcaption>
      <svg role="img" aria-label={summary} viewBox={`0 0 ${WIDTH} ${HEIGHT}`} style={{ width: "100%", height: "auto", color: "var(--text)" }}>
        {axisTicks(levels, 5).map((tick) => (
          <g key={`y${tick}`}>
            <path d={`M${PLOT.left} ${y(tick)}H${PLOT.right}`} stroke="var(--line-elevated)" />
            <text x={PLOT.left - 6} y={y(tick) + 4} textAnchor="end" style={small}>{shortNumber(tick)}</text>
          </g>
        ))}
        {axisTicks(domain, 8).map((tick) => (
          <g key={`x${tick}`}>
            <path d={`M${x(tick)} ${PLOT.bottom}v5`} stroke="var(--text-subtle)" />
            <text x={x(tick)} y={PLOT.bottom + 18} textAnchor="middle" style={small}>{shortNumber(tick)}</text>
          </g>
        ))}
        <path d={`M${PLOT.left} ${PLOT.top}V${PLOT.bottom}H${PLOT.right}`} fill="none" stroke="var(--text-subtle)" />
        <text x={(PLOT.left + PLOT.right) / 2} y={HEIGHT - 5} textAnchor="middle" style={small}>{xName}</text>
        <text x={12} y={middle} textAnchor="middle" transform={`rotate(-90 12 ${middle})`} style={small}>{yName}</text>
        {children(x, y)}
      </svg>
    </figure>
  );
}

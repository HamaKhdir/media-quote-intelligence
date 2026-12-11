import { useState } from "react";

import { cx } from "./ui";

export interface Bar {
  key: string;
  label: string; // the x-axis label, e.g. "3 Dec"
  value: number;
}

/**
 * A small bar chart in plain SVG: no chart library, nothing inline to weaken
 * the Content-Security-Policy. Hovering or focusing a bar shows its value.
 */
export function BarChart({
  bars,
  format,
  color = "indigo",
  title,
}: {
  bars: Bar[];
  format: (value: number) => string;
  color?: "indigo" | "emerald";
  title: string;
}) {
  const [active, setActive] = useState<number | null>(null);
  const width = 600;
  const height = 160;
  const gap = 4;
  const max = Math.max(...bars.map((b) => b.value), 0);
  const barWidth = bars.length ? (width - gap * (bars.length - 1)) / bars.length : 0;
  const shown = active === null ? null : bars[active];
  const total = bars.reduce((sum, b) => sum + b.value, 0);
  const fill = color === "indigo" ? "fill-indigo-500" : "fill-emerald-500";
  const fillActive = color === "indigo" ? "fill-indigo-700 dark:fill-indigo-300" : "fill-emerald-700 dark:fill-emerald-300";

  return (
    <figure>
      <figcaption className="mb-3 flex items-baseline justify-between gap-4 text-sm">
        <span className="font-medium text-slate-700 dark:text-slate-200">{title}</span>
        <span className="text-slate-500 tabular-nums dark:text-slate-400">
          {shown ? `${shown.label}: ${format(shown.value)}` : `${format(total)} in ${bars.length} days`}
        </span>
      </figcaption>
      <svg
        viewBox={`0 0 ${width} ${height}`}
        className="h-40 w-full overflow-visible"
        role="img"
        aria-label={`${title}: ${format(total)} in ${bars.length} days`}
        onMouseLeave={() => { setActive(null); }}
      >
        {[0.5, 1].map((f) => (
          <line
            key={f}
            x1={0}
            x2={width}
            y1={height - height * f}
            y2={height - height * f}
            className="stroke-slate-200 dark:stroke-slate-800"
            strokeDasharray="4 4"
          />
        ))}
        {bars.map((bar, i) => {
          const h = max > 0 ? Math.max((bar.value / max) * (height - 4), bar.value > 0 ? 3 : 0) : 0;
          return (
            <g key={bar.key}>
              <rect
                x={i * (barWidth + gap)}
                y={0}
                width={barWidth}
                height={height}
                className="fill-transparent"
                onMouseEnter={() => { setActive(i); }}
              />
              <rect
                x={i * (barWidth + gap)}
                y={height - h}
                width={barWidth}
                height={h}
                rx={2}
                className={cx("pointer-events-none transition-colors", active === i ? fillActive : fill)}
              >
                <title>{`${bar.label}: ${format(bar.value)}`}</title>
              </rect>
            </g>
          );
        })}
        <line x1={0} x2={width} y1={height} y2={height} className="stroke-slate-300 dark:stroke-slate-700" />
      </svg>
      <div className="mt-2 flex justify-between text-xs text-slate-500 dark:text-slate-400">
        <span>{bars[0]?.label}</span>
        <span>max {format(max)}</span>
        <span>{bars.at(-1)?.label}</span>
      </div>
    </figure>
  );
}

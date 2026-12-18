/** Gridlines, axis text and the hatched bands of what wasn't recorded. Recessive: hairlines, small gray text. */
import { everyNth, NOT_RECORDED, type Span, textWidth, type Tick, type ValueScale } from "@/lib/insights/chart";

/** Axis text at the interface's normal size. */
export const AXIS_TEXT = 11;

export interface Area {
  left: number;
  top: number;
  width: number;
  height: number;
}

/** Room for the widest tick, so numbers never lose their first digit. */
export function tickRoom(ticks: readonly Tick[], size: number): number {
  return Math.ceil(Math.max(0, ...ticks.map((t) => textWidth(t.label, size)))) + 8;
}

/** Horizontal gridlines with their numbers at the left; the zero line is a little stronger. */
export function ValueAxis({ scale, area, size }: { scale: ValueScale; area: Area; size: number }) {
  const y = (v: number) => Math.round(area.top + area.height * (1 - scale.at(v))) + 0.5;
  return (
    <g>
      {scale.ticks.map((t) => (
        <g key={t.value}>
          <line x1={area.left} x2={area.left + area.width} y1={y(t.value)} y2={y(t.value)} stroke={t.value === 0 ? "var(--ins-base)" : "var(--ins-grid)"} strokeWidth={1} />
          <text x={area.left - 6} y={y(t.value)} dy="0.32em" textAnchor="end" fontSize={size} fill="var(--ins-ink-quiet)" className="tabular-nums">
            {t.label}
          </text>
        </g>
      ))}
    </g>
  );
}

export interface PlaceLabel {
  x: number;
  text: string;
}

/** Text under the axis: as many labels as fit without touching, none cut off at the edges. */
export function PlaceLabels({ labels, y, size, min, max }: { labels: readonly PlaceLabel[]; y: number; size: number; min: number; max: number }) {
  const spans: Span[] = labels.map((l) => {
    const width = textWidth(l.text, size);
    return { width, at: max - min > width ? Math.min(max - width / 2, Math.max(min + width / 2, l.x)) : l.x };
  });
  const shown = everyNth(spans, 10, min, max);
  return (
    <g>
      {labels.map((l, i) =>
        shown[i] && l.text ? (
          <text key={i} x={spans[i].at} y={y} textAnchor="middle" fontSize={size} fill="var(--ins-ink-quiet)">
            {l.text}
          </text>
        ) : null,
      )}
    </g>
  );
}

/** Where nothing was recorded: hatched from top to bottom, and named where there's room. */
export function UnknownBands({ bands, area, pattern, size, label = NOT_RECORDED }: { bands: readonly { from: number; to: number }[]; area: Area; pattern: string; size: number; label?: string }) {
  return (
    <g data-testid="chart-gaps">
      {bands.map((b, i) => {
        const width = Math.max(1, b.to - b.from);
        const named = width >= textWidth(label, size) + 12;
        return (
          <g key={i}>
            <rect x={b.from} y={area.top} width={width} height={area.height} fill={`url(#${pattern}-missing)`} opacity={0.75} />
            {named && (
              <text x={b.from + width / 2} y={area.top + area.height / 2} dy="0.32em" textAnchor="middle" fontSize={size} fill="var(--ins-ink-quiet)" className="ins-halo">
                {label}
              </text>
            )}
          </g>
        );
      })}
    </g>
  );
}

/** A bar with rounded corners at its data end and square ones at the baseline. */
export function barPath(x: number, y: number, w: number, h: number, end: "top" | "bottom" | "right" | "left", radius = 4): string {
  const r = Math.max(0, Math.min(radius, end === "top" || end === "bottom" ? w / 2 : h / 2, end === "top" || end === "bottom" ? h : w));
  if (end === "top") return `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`;
  if (end === "bottom") return `M${x},${y}V${y + h - r}Q${x},${y + h} ${x + r},${y + h}H${x + w - r}Q${x + w},${y + h} ${x + w},${y + h - r}V${y}Z`;
  if (end === "right") return `M${x},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h - r}Q${x + w},${y + h} ${x + w - r},${y + h}H${x}Z`;
  return `M${x + w},${y}H${x + r}Q${x},${y} ${x},${y + r}V${y + h - r}Q${x},${y + h} ${x + r},${y + h}H${x + w}Z`;
}

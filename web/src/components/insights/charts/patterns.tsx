/** Hatching and textures, and the small pictures of marks that legends and tooltips use. */
import { type ReactNode, useId } from "react";
import { OTHER_COLOR } from "@/lib/insights/chart";

/** Ids for `url(#…)` that are safe in SVG and unique on the page. */
export function usePatternId(): string {
  return `ins-${useId().replace(/[^a-zA-Z0-9_-]/g, "")}`;
}

const line = (d: string, width: number, stroke: string) => <path d={d} stroke={stroke} strokeWidth={width} fill="none" />;

/** Textures of slots 2–7 (slot 1 stays plain), drawn over a mark in the card's color; shown only where color isn't enough. */
const TEXTURES: { size: number; draw: ReactNode }[] = [
  { size: 6, draw: line("M-1,7L7,-1M-1,1L1,-1M5,7L7,5", 1.4, "var(--ins-paper)") },
  { size: 5, draw: <circle cx="2.5" cy="2.5" r="1.1" fill="var(--ins-paper)" /> },
  { size: 6, draw: line("M0,0L6,6M6,0L0,6", 1, "var(--ins-paper)") },
  { size: 5, draw: line("M2.5,0V5", 1.4, "var(--ins-paper)") },
  { size: 5, draw: line("M0,2.5H5", 1.4, "var(--ins-paper)") },
  { size: 8, draw: <circle cx="4" cy="4" r="2.2" fill="var(--ins-paper)" /> },
];

export function PatternDefs({ id }: { id: string }) {
  return (
    <defs>
      {/* not recorded: thin gray lines rising to the right */}
      <pattern id={`${id}-missing`} width="7" height="7" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
        <path d="M0,0V7" stroke="var(--ins-quiet)" strokeWidth="1.2" opacity="0.85" />
      </pattern>
      {/* estimated: gaps falling to the right, in the mark's own color */}
      <pattern id={`${id}-estimated`} width="5" height="5" patternUnits="userSpaceOnUse" patternTransform="rotate(-45)">
        <path d="M0,0V5" stroke="var(--ins-paper)" strokeWidth="3.4" />
      </pattern>
      {TEXTURES.map(({ size, draw }, i) => (
        <pattern key={i} id={`${id}-slot-${i + 2}`} width={size} height={size} patternUnits="userSpaceOnUse">
          {draw}
        </pattern>
      ))}
    </defs>
  );
}

/** The texture for a mark in `slot` (none for slot 1 or a single series). */
export function textureUrl(id: string, slot: number | null | undefined): string | null {
  return slot && slot > 1 && slot <= 7 ? `url(#${id}-slot-${slot})` : null;
}

export type SwatchKind = "bar" | "line" | "previous-line" | "previous-bar" | "missing" | "estimated" | "estimated-line" | Shape;
export type Shape = "circle" | "square" | "triangle";
export const SHAPES: readonly Shape[] = ["circle", "square", "triangle"];

/** A marker around (x, y): different shapes, so groups differ without color. */
export function shapePath(shape: Shape, x: number, y: number, r: number): string {
  if (shape === "square") return `M${x - r * 0.9},${y - r * 0.9}h${r * 1.8}v${r * 1.8}h${-r * 1.8}Z`;
  if (shape === "triangle") return `M${x},${y - r * 1.2}L${x + r * 1.15},${y + r * 0.85}H${x - r * 1.15}Z`;
  return `M${x - r},${y}a${r},${r} 0 1 0 ${r * 2},0a${r},${r} 0 1 0 ${-r * 2},0Z`;
}

/** The picture of a mark beside its name. SVG, so it survives forced colors and print. */
export function Swatch({ kind, color = OTHER_COLOR, slot, small }: { kind: SwatchKind; color?: string; slot?: number | null; small?: boolean }) {
  const id = usePatternId();
  const size = small ? 10 : 12;
  const shape = (SHAPES as readonly string[]).includes(kind);
  const texture = textureUrl(id, slot);
  return (
    <svg width={size + 2} height={size} viewBox="0 0 14 12" className="shrink-0" aria-hidden focusable="false">
      {kind === "line" && <path d="M1,6H13" stroke={color} strokeWidth="2.5" strokeLinecap="round" data-slot-line={slot ?? undefined} />}
      {kind === "previous-line" && <path d="M0,6H14" stroke="var(--ins-quiet)" strokeWidth="2" strokeDasharray="5 3" />}
      {kind === "estimated-line" && <path d="M1.5,6H14" stroke={color} strokeWidth="2.5" strokeLinecap="round" strokeDasharray="0.1 4.4" />}
      {(kind === "bar" || kind === "estimated") && <PatternDefs id={id} />}
      {kind === "bar" && (
        <>
          <rect x="1" y="0" width="12" height="12" rx="3" fill={color} />
          {texture && <rect x="1" y="0" width="12" height="12" rx="3" fill={texture} className="ins-texture" />}
        </>
      )}
      {kind === "estimated" && (
        <>
          <rect x="1" y="0" width="12" height="12" rx="2" fill={color} />
          <rect x="1" y="0" width="12" height="12" rx="2" fill={`url(#${id}-estimated)`} />
          <rect x="1.5" y="0.5" width="11" height="11" rx="2" fill="none" stroke={color} />
        </>
      )}
      {kind === "missing" && <path d="M1,4L5,0M1,8L9,0M1,12L13,0M5,12L13,4M9,12L13,8" stroke="var(--ins-quiet)" strokeWidth="1.2" fill="none" />}
      {kind === "previous-bar" && (
        <>
          <rect x="1" y="1" width="12" height="11" fill="var(--ins-quiet)" opacity="0.28" />
          <path d="M1,1H13" stroke="var(--ins-quiet)" strokeWidth="2" />
        </>
      )}
      {shape && <path d={shapePath(kind as Shape, 7, 6, 4.5)} fill={color} />}
    </svg>
  );
}

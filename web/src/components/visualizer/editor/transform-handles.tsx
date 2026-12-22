"use client";

/**
 * Sonara Visualizer (Phase 44), editor: the chosen layer's place on the preview: drag it to move it, a corner to size
 * it, the dot above to turn it. With the keyboard: arrows move it, + and − size it, [ and ] turn it (Shift: larger steps).
 * The same values are fields in the inspector.
 */
import { useRef } from "react";
import type { Transform } from "@/lib/visualizer/scene/types";

const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v));
const r3 = (v: number) => Math.round(v * 1000) / 1000;

export interface TransformHandlesProps {
  transform: Transform;
  name: string;
  /** One undo step per drag: the same key while it lasts. */
  onChange(next: Partial<Transform>): void;
}

export function TransformHandles({ transform, name, onChange }: TransformHandlesProps) {
  const box = useRef<HTMLDivElement>(null);
  const drag = useRef<{ kind: "move" | "size" | "turn"; x: number; y: number; start: Transform; w: number; h: number; cx: number; cy: number } | null>(null);
  const { x, y, scale, stretch, rotation } = transform;

  const begin = (e: React.PointerEvent, kind: "move" | "size" | "turn") => {
    const frame = box.current?.parentElement?.getBoundingClientRect();
    if (!frame) return;
    e.stopPropagation();
    e.preventDefault();
    (e.target as Element).setPointerCapture(e.pointerId);
    const cx = frame.left + frame.width / 2 + (x * frame.width) / 2;
    const cy = frame.top + frame.height / 2 - (y * frame.height) / 2;
    drag.current = { kind, x: e.clientX, y: e.clientY, start: { ...transform }, w: frame.width, h: frame.height, cx, cy };
  };
  const move = (e: React.PointerEvent) => {
    const d = drag.current;
    if (!d) return;
    if (d.kind === "move") {
      onChange({ x: r3(clamp(d.start.x + ((e.clientX - d.x) * 2) / d.w, -1.5, 1.5)), y: r3(clamp(d.start.y - ((e.clientY - d.y) * 2) / d.h, -1.5, 1.5)) });
    } else if (d.kind === "size") {
      const before = Math.hypot(d.x - d.cx, d.y - d.cy) || 1;
      const now = Math.hypot(e.clientX - d.cx, e.clientY - d.cy);
      onChange({ scale: r3(clamp(d.start.scale * (now / before), 0.05, 4)) });
    } else {
      const angle = (Math.atan2(e.clientX - d.cx, -(e.clientY - d.cy)) * 180) / Math.PI;
      onChange({ rotation: Math.round(clamp(angle, -360, 360)) });
    }
  };
  const end = () => {
    drag.current = null;
  };

  const onKeyDown = (e: React.KeyboardEvent) => {
    const big = e.shiftKey;
    const step = big ? 0.1 : 0.01;
    const keys: Record<string, () => Partial<Transform>> = {
      ArrowLeft: () => ({ x: r3(clamp(x - step, -1.5, 1.5)) }),
      ArrowRight: () => ({ x: r3(clamp(x + step, -1.5, 1.5)) }),
      ArrowUp: () => ({ y: r3(clamp(y + step, -1.5, 1.5)) }),
      ArrowDown: () => ({ y: r3(clamp(y - step, -1.5, 1.5)) }),
      "+": () => ({ scale: r3(clamp(scale * (big ? 1.1 : 1.02), 0.05, 4)) }),
      "=": () => ({ scale: r3(clamp(scale * (big ? 1.1 : 1.02), 0.05, 4)) }),
      "-": () => ({ scale: r3(clamp(scale / (big ? 1.1 : 1.02), 0.05, 4)) }),
      "[": () => ({ rotation: clamp(Math.round(rotation - (big ? 15 : 1)), -360, 360) }),
      "]": () => ({ rotation: clamp(Math.round(rotation + (big ? 15 : 1)), -360, 360) }),
    };
    const action = keys[e.key];
    if (!action) return;
    e.preventDefault();
    onChange(action());
  };

  const width = `${scale * Math.min(stretch, 4) * 100}%`;
  const height = `${scale * 100}%`;
  return (
    <div
      ref={box}
      role="group"
      tabIndex={0}
      aria-label={`Place of ${name}`}
      aria-roledescription="movable layer"
      aria-describedby="viz-handles-keys"
      data-testid="viz-transform-handles"
      onKeyDown={onKeyDown}
      onPointerDown={(e) => begin(e, "move")}
      onPointerMove={move}
      onPointerUp={end}
      onPointerCancel={end}
      className="absolute cursor-move touch-none rounded-sm border border-dashed border-white/80 outline-none ring-offset-0 [box-shadow:0_0_0_1px_rgb(0_0_0/0.5)] focus-visible:ring-2 focus-visible:ring-ring"
      style={{
        width,
        height,
        left: `${50 + x * 50}%`,
        top: `${50 - y * 50}%`,
        transform: `translate(-50%, -50%) rotate(${rotation}deg)`,
      }}
    >
      {[
        ["-left-1.5 -top-1.5", "nwse"],
        ["-right-1.5 -top-1.5", "nesw"],
        ["-left-1.5 -bottom-1.5", "nesw"],
        ["-right-1.5 -bottom-1.5", "nwse"],
      ].map(([place, cursor]) => (
        <span key={place} aria-hidden onPointerDown={(e) => begin(e, "size")} onPointerMove={move} onPointerUp={end} className={`absolute size-3 rounded-sm border border-black/60 bg-white ${place}`} style={{ cursor: `${cursor}-resize` }} />
      ))}
      <span aria-hidden onPointerDown={(e) => begin(e, "turn")} onPointerMove={move} onPointerUp={end} className="absolute -top-6 left-1/2 size-3 -translate-x-1/2 cursor-grab rounded-full border border-black/60 bg-white" />
      <span id="viz-handles-keys" className="sr-only">
        Arrow keys move it, plus and minus change its size, square brackets turn it. Hold Shift for larger steps.
      </span>
    </div>
  );
}

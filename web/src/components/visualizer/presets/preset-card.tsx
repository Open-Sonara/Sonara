"use client";

/**
 * Sonara Visualizer (Phase 44), U2: one preset in the gallery. Its still picture (16:9), name, who it's by and a few
 * honest marks; a click starts it in the player's view (or opens it while there is none). Resting the pointer on it, or
 * the keyboard's focus, plays a live preview in place of the still after a moment: not with reduced motion, not for
 * presets that flash strongly or bring shader code nobody has looked at here (those preview on "Preview" only).
 */
import { Play, Star } from "lucide-react";
import { useEffect, useRef } from "react";
import { ToneBadge } from "@/components/ui/tone-badge";
import { useReducedMotion } from "@/lib/timemachine/motion";
import { cn } from "@/lib/utils";
import { presetByline, presetMarks } from "@/lib/viz-app/center/gallery";
import type { GalleryPreset } from "@/lib/viz-app/center/types";
import type { VizPreset } from "@/lib/viz-app/types";
import { useMarkPreset } from "@/lib/viz-app/use-visualizer";
import { PresetPicture } from "../preset-picture";
import { useGalleryContext } from "./gallery-context";
import { PresetMenu } from "./preset-menu";
import { previewLabel, usePreview } from "./use-preview";

const HOVER_MS = 450;
const FOCUS_MS = 900;

/** Whether resting on a card may start its preview by itself. */
export function previewsByItself(preset: Pick<GalleryPreset, "flashing" | "requirements" | "origin">, reduced: boolean): boolean {
  if (reduced || preset.flashing === "strong") return false;
  // Shader text from a file runs only once somebody asks for it (decisions §8); built-in and shared code is fine.
  return !(preset.requirements.code && (preset.origin === "import" || preset.origin === "template"));
}

export function PresetCard({
  preset,
  showCategory = false,
  level = 3,
  sizes = "(min-width: 1280px) 20vw, (min-width: 640px) 30vw, 80vw",
}: {
  preset: GalleryPreset;
  showCategory?: boolean;
  /** The heading level of its name. */
  level?: 3 | 4;
  sizes?: string;
}) {
  const Heading = level === 4 ? "h4" : "h3";
  const gallery = useGalleryContext();
  const mark = useMarkPreset();
  const reduced = useReducedMotion() || gallery.settings?.safety.motion === "reduced";
  const { container, state, active, start, stop } = usePreview({ ref: preset.ref, controls: preset.marks.controls }, gallery.settings?.safety);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const main = useRef<HTMLButtonElement>(null);
  const { favorite } = preset.marks;
  const isDefault = gallery.settings?.start_preset === preset.ref;
  const auto = previewsByItself(preset, reduced);
  const label = previewLabel(state);

  const cancel = () => {
    if (timer.current !== null) clearTimeout(timer.current);
    timer.current = null;
  };
  const later = (ms: number) => {
    cancel();
    if (auto) timer.current = setTimeout(() => start(false), ms);
  };
  const leave = () => {
    cancel();
    stop();
  };
  useEffect(() => cancel, []);

  const byline = [presetByline(preset), showCategory ? gallery.categoryLabel(preset.category) : null].filter(Boolean).join(" · ");
  const action = gallery.canStart ? `Start ${preset.name}` : `Open ${preset.name}`;
  return (
    <article
      className="group relative grid min-w-0 content-start gap-2"
      data-testid="viz-preset"
      data-ref={preset.ref}
      onPointerEnter={(e) => e.pointerType === "mouse" && later(HOVER_MS)}
      onPointerLeave={(e) => e.pointerType === "mouse" && leave()}
      onFocus={(e) => e.target === main.current && later(FOCUS_MS)}
      onBlur={(e) => !e.currentTarget.contains(e.relatedTarget as Node | null) && leave()}
    >
      <div className="relative overflow-hidden rounded-lg" data-card-media>
        <PresetPicture url={preset.preview_url} sizes={sizes} className={cn("w-full transition-opacity duration-300", state?.phase === "running" && "opacity-0")} />
        {/* The live preview's canvas goes in here; the still stays below until the first frame. */}
        <div ref={container} className="absolute inset-0" aria-hidden data-testid="viz-preview-slot" />
        {isDefault && (
          <span className="absolute top-2 left-2 rounded-full bg-background/85 px-2 py-0.5 text-xs font-medium shadow-sm backdrop-blur-sm">Default</span>
        )}
        {label && (
          <span className="absolute bottom-2 left-2 max-w-[calc(100%-1rem)] truncate rounded-full bg-background/85 px-2 py-0.5 text-xs shadow-sm backdrop-blur-sm" role="status" data-testid="viz-preview-label">
            {label}
          </span>
        )}
        {gallery.canStart && (
          <span aria-hidden className="pointer-events-none absolute right-2 bottom-2 grid size-10 place-items-center rounded-full bg-brand text-brand-foreground opacity-0 shadow-lg transition-opacity group-hover:opacity-100 group-focus-within:opacity-100 pointer-coarse:opacity-100">
            <Play className="size-4 translate-x-px" fill="currentColor" />
          </span>
        )}
      </div>
      <div className="flex min-w-0 items-start gap-1">
        <div className="grid min-w-0 flex-1 gap-1">
          <Heading className="min-w-0 text-sm font-medium">
            <button
              type="button"
              ref={main}
              onClick={() => (gallery.canStart ? gallery.start(preset) : gallery.open(preset))}
              className="block max-w-full truncate rounded-sm text-left outline-none after:absolute after:inset-0 after:content-[''] hover:underline focus-visible:ring-2 focus-visible:ring-ring"
              title={preset.name}
              aria-label={action === `Open ${preset.name}` ? undefined : action}
              data-testid="viz-preset-open"
            >
              {preset.name}
            </button>
          </Heading>
          <p className="truncate text-xs text-muted-foreground">{byline}</p>
          <ul className="flex flex-wrap gap-1" aria-label="About it">
            {presetMarks(preset).map((m) => (
              <li key={m.key}>
                <ToneBadge tone={m.tone} className="px-1.5 font-normal">
                  {m.label}
                </ToneBadge>
              </li>
            ))}
          </ul>
        </div>
        <button
          type="button"
          aria-pressed={favorite}
          aria-label={`Favorite: ${preset.name}`}
          title={favorite ? "Remove from favorites" : "Add to favorites"}
          onClick={() => mark.mutate({ preset: preset as unknown as VizPreset, changes: { favorite: !favorite } })}
          data-testid="viz-favorite"
          className={cn(
            "relative z-10 grid size-8 shrink-0 place-items-center rounded-full outline-none transition-colors hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring",
            favorite ? "text-brand-text" : "text-muted-foreground hover:text-foreground",
          )}
        >
          <Star className="size-4" fill={favorite ? "currentColor" : "none"} aria-hidden />
        </button>
        <PresetMenu preset={preset} previewing={active} onPreview={(on) => (on ? start(true) : stop())} className="relative z-10 size-8 rounded-full" />
      </div>
    </article>
  );
}

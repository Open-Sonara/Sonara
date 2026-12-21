"use client";

import { Star } from "lucide-react";
import { cn } from "@/lib/utils";
import type { VizPreset } from "@/lib/viz-app/types";
import { useMarkPreset } from "@/lib/viz-app/use-visualizer";
import { PresetPicture } from "../preset-picture";

/** One preset in a list (the foundation's plain version; U2's gallery takes its place). */
export function PresetCard({ preset, category }: { preset: VizPreset; category: string }) {
  const mark = useMarkPreset();
  const { favorite } = preset.marks;
  const label = favorite ? "Remove from favorites" : "Add to favorites";
  return (
    <article className="grid min-w-0 content-start gap-2" data-testid="viz-preset" data-ref={preset.ref}>
      <PresetPicture url={preset.preview_url} sizes="(min-width: 1280px) 20vw, (min-width: 640px) 30vw, 90vw" />
      <div className="flex min-w-0 items-start gap-2">
        <div className="grid min-w-0 flex-1 gap-0.5">
          <h3 className="truncate text-sm font-medium" title={preset.name}>
            {preset.name}
          </h3>
          <p className="truncate text-xs text-muted-foreground">{[category, preset.shared_by && `Shared by ${preset.shared_by}`].filter(Boolean).join(" · ")}</p>
        </div>
        <button
          type="button"
          aria-pressed={favorite}
          aria-label={`${label}: ${preset.name}`}
          title={label}
          onClick={() => mark.mutate({ preset, changes: { favorite: !favorite } })}
          data-testid="viz-favorite"
          className={cn(
            "grid size-8 shrink-0 place-items-center rounded-full outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ring",
            favorite ? "text-brand" : "text-muted-foreground hover:text-foreground",
          )}
        >
          <Star className="size-4" fill={favorite ? "currentColor" : "none"} aria-hidden />
        </button>
      </div>
      {preset.description && <p className="line-clamp-2 text-xs text-pretty text-muted-foreground">{preset.description}</p>}
    </article>
  );
}

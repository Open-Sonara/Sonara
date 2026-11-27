"use client";

import { useEffect, type CSSProperties } from "react";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import type { AlbumDetail, TrackFormat } from "@/lib/api/types";
import { qualitySummary } from "@/lib/library/track-mapping";
import { foregroundForAccent, isHexColor } from "@/lib/theme/color";

function paletteTint(colors: AlbumDetail["artwork_colors"]): string | null {
  const tint = colors?.vivid ?? colors?.primary;
  return tint && isHexColor(tint) ? tint : null;
}

/** A local accent from the artwork palette (button text stays readable). */
export function paletteStyle(colors: AlbumDetail["artwork_colors"]): CSSProperties | undefined {
  const tint = paletteTint(colors);
  if (!tint) return undefined;
  return {
    ["--brand" as string]: tint,
    ["--brand-foreground" as string]: foregroundForAccent(tint),
  } as CSSProperties;
}

/** Tints the top of the page (behind the top bar) while mounted. */
export function usePageTint(colors: AlbumDetail["artwork_colors"] | undefined) {
  const tint = paletteTint(colors ?? null);
  useEffect(() => {
    if (!tint) return;
    const root = document.documentElement;
    root.style.setProperty("--page-tint", tint);
    return () => {
      root.style.removeProperty("--page-tint");
    };
  }, [tint]);
}

export function QualityBadge({ formats }: { formats: TrackFormat[] }) {
  const quality = qualitySummary(formats);
  if (!quality) return null;
  const badge = (
    <span
      className="inline-flex items-center rounded-md border border-foreground/15 bg-background/40 px-2 py-0.5 font-mono text-[0.7rem] font-medium"
      data-testid="quality-badge"
    >
      {quality.lossless && <span className="mr-1.5 size-1.5 rounded-full bg-success" aria-hidden />}
      {quality.label}
      <span className="sr-only">{quality.lossless ? ", lossless" : ", lossy"}</span>
    </span>
  );
  if (quality.variants.length <= 1) return badge;
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span tabIndex={0} className="rounded-md outline-none focus-visible:ring-2 focus-visible:ring-ring">
          {badge}
        </span>
      </TooltipTrigger>
      <TooltipContent>{quality.variants.join(" · ")}</TooltipContent>
    </Tooltip>
  );
}


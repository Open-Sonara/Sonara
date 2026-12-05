"use client";

/**
 * Sonara Quality (Phase 36): a recording's Quality section on the track page (§52.31). QX owns the composition
 * (order, headings, empty states, the Compare assets action); each part is its builder's file. A part that isn't
 * available yet is left out entirely, and with none available the section doesn't render: no placeholders. The
 * history (QX) always works, so people who may use Quality see the section with it and Compare assets.
 */
import { GitCompareArrows } from "lucide-react";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { compareHref } from "@/lib/quality/experience";
import { canUseQuality } from "@/lib/quality/nav";
import { Assets } from "./assets";
import { History } from "./history";
import { Profile } from "./profile";
import { Storage } from "./storage";
import { Technical } from "./technical";
import type { QualityPart } from "./types";
import { Upgrades } from "./upgrades";

/** The parts in the section's order (the history last: it's the record of what the others did). */
export const QUALITY_PARTS: readonly QualityPart[] = [Technical, Profile, Upgrades, Assets, Storage, History];

export function availableParts(parts: readonly QualityPart[] = QUALITY_PARTS): QualityPart[] {
  return parts.filter((p) => p.available);
}

export function QualitySection({ trackId, title }: { trackId: string; title: string }) {
  const user = useCurrentUser();
  const parts = availableParts();
  if (!canUseQuality(user) || parts.length === 0) return null;
  return (
    <section aria-labelledby="track-quality-title" className="grid gap-3" data-testid="track-quality">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="track-quality-title" className="text-base font-semibold">
          Quality
        </h2>
        <Button variant="outline" size="sm" className="min-h-6" asChild>
          <Link href={compareHref({ track: trackId })} aria-label={`Compare the assets of ${title}`}>
            <GitCompareArrows aria-hidden /> Compare assets
          </Link>
        </Button>
      </div>
      {parts.map(({ heading, Component }) => (
        <div key={heading} className="grid gap-2">
          <h3 className="text-sm font-medium text-muted-foreground">{heading}</h3>
          <Component trackId={trackId} title={title} />
        </div>
      ))}
    </section>
  );
}

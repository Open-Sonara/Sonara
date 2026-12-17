"use client";

/**
 * Sonara Blend (Phase 42), W2: "Why these tracks?": each person's part of the tracks made for everyone (only people who
 * show their statistics and their name; the others are counted), what the weighting gives them, the mode and weighting
 * the playlist was made with, and its rules in plain sentences (`GET /blends/{id}/snapshots/{s}`, read when opened).
 */
import { useQuery } from "@tanstack/react-query";
import { ChevronDown } from "lucide-react";
import { useState } from "react";
import { Person, personLabel } from "@/components/blend/shared/person";
import { Bars, type BarRow } from "@/components/blend/shared/bars";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import type { BlendPlaylistHead, BlendShares } from "@/lib/blend/items";
import { playlistApi, playlistKeys, rulesSummary } from "@/lib/blend/playlist";
import type { BlendOptions } from "@/lib/blend/types";
import { labelOf, useBlendOptions } from "@/lib/blend/use-blends";
import { cn } from "@/lib/utils";

/** The bars of people's shares, by position (never by member id). */
export function shareRows(shares: BlendShares): BarRow[] {
  return shares.people.map((p, i) => ({
    id: `p${i}`,
    label: <Person person={p} />,
    text: personLabel(p),
    value: p.share,
    detail: `The weighting gives ${p.you ? "you" : "them"} ${p.weight}%.`,
  }));
}

/** "2 people don’t show their part." (empty for none). */
export function hiddenSharesText(hidden: number): string {
  if (hidden <= 0) return "";
  return `${hidden === 1 ? "1 person doesn’t" : `${hidden.toLocaleString("en-US")} people don’t`} show their part.`;
}

export function WhyTheseTracks({ blendId, head, shares, className }: { blendId: string; head: BlendPlaylistHead; shares: BlendShares | null; className?: string }) {
  const [open, setOpen] = useState(false);
  const options = useBlendOptions().data;
  return (
    <Collapsible open={open} onOpenChange={setOpen} className={cn("grid min-w-0 gap-3", className)} data-testid="blend-why">
      <CollapsibleTrigger asChild>
        <Button variant="ghost" size="sm" className="w-fit gap-1.5">
          <ChevronDown aria-hidden className={cn("motion-safe:transition-transform", open && "rotate-180")} />
          Why these tracks?
        </Button>
      </CollapsibleTrigger>
      <CollapsibleContent className="grid min-w-0 gap-4 rounded-xl border p-4">{open && <WhyBody blendId={blendId} head={head} shares={shares} options={options} />}</CollapsibleContent>
    </Collapsible>
  );
}

function WhyBody({ blendId, head, shares, options }: { blendId: string; head: BlendPlaylistHead; shares: BlendShares | null; options: BlendOptions | undefined }) {
  const detail = useQuery({ queryKey: playlistKeys.snapshot(blendId, head.id), queryFn: () => playlistApi.snapshot(blendId, head.id), staleTime: 5 * 60_000 });
  const mode = labelOf(options?.modes, head.mode);
  const weighting = labelOf(options?.weightings, head.weighting);
  const rows = shares ? shareRows(shares) : [];
  const hidden = shares ? hiddenSharesText(shares.hidden) : "";
  const rules = detail.data ? rulesSummary(detail.data.rules, (list, id) => labelOf(options?.[list], id)) : [];
  return (
    <>
      {(mode || weighting) && (
        <dl className="grid gap-3 sm:grid-cols-2">
          {mode && (
            <div className="grid gap-0.5">
              <dt className="text-xs text-muted-foreground">Mode</dt>
              <dd className="text-sm">
                <span className="font-medium">{mode}</span>
                {options?.modes.find((m) => m.id === head.mode)?.description && <span className="block text-muted-foreground">{options.modes.find((m) => m.id === head.mode)?.description}</span>}
              </dd>
            </div>
          )}
          {weighting && (
            <div className="grid gap-0.5">
              <dt className="text-xs text-muted-foreground">Weighting</dt>
              <dd className="text-sm">
                <span className="font-medium">{weighting}</span>
                {options?.weightings.find((m) => m.id === head.weighting)?.description && <span className="block text-muted-foreground">{options.weightings.find((m) => m.id === head.weighting)?.description}</span>}
              </dd>
            </div>
          )}
        </dl>
      )}
      <div className="grid gap-2">
        <h3 className="text-sm font-medium">Each person’s part of the tracks made for everyone</h3>
        {rows.length > 0 ? (
          <Bars rows={rows} label="Each person’s part of the tracks made for everyone" unit="percent" valueHeader="Part" />
        ) : (
          <p className="text-sm text-muted-foreground">Nobody here shows their part.</p>
        )}
        {hidden && <p className="text-xs text-muted-foreground">{hidden}</p>}
      </div>
      <div className="grid gap-2">
        <h3 className="text-sm font-medium">The rules it was made with</h3>
        {detail.isPending ? (
          <Skeleton className="h-16" />
        ) : detail.isError ? (
          <ErrorState error={detail.error} title="Couldn’t load the rules" onRetry={() => void detail.refetch()} />
        ) : rules.length > 0 ? (
          <ul className="grid list-disc gap-1 pl-5 text-sm">
            {rules.map((r) => (
              <li key={r}>{r}</li>
            ))}
          </ul>
        ) : (
          <p className="text-sm text-muted-foreground">The Blend’s usual rules.</p>
        )}
      </div>
    </>
  );
}

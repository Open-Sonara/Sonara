"use client";

import { useInfiniteQuery, useMutation } from "@tanstack/react-query";
import { ArrowUpCircle } from "lucide-react";
import { useId, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import type { Collection } from "@/lib/collections/types";
import {
  COLLECTION_QUALITY_FILTER_LABELS,
  COLLECTION_QUALITY_FILTERS,
  type CollectionQualityFilter,
  coverageOf,
  coverageParts,
  coverageText,
  profileOf,
  profileSourceText,
  qualityAutomationApi,
  qualityAutomationKeys,
  upgradeRequestText,
} from "@/lib/quality/automation";

const NONE = "none";

/** The owned recordings that match one of §52.29's quality filters (`GET …/requirements?quality=`). */
function QualityFilterList({ collectionId, filter }: { collectionId: string; filter: CollectionQualityFilter }) {
  const rows = useInfiniteQuery({
    queryKey: qualityAutomationKeys.requirements(collectionId, filter),
    queryFn: ({ pageParam }) => qualityAutomationApi.requirements(collectionId, filter, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    retry: false,
  });
  if (rows.isPending) return <ListSkeleton rows={2} />;
  if (rows.isError) return <ErrorState error={rows.error} title="Couldn’t load these recordings" onRetry={() => void rows.refetch()} />;
  const items = rows.data.pages.flatMap((p) => p.items);
  if (items.length === 0) return <p className="text-sm text-muted-foreground" data-testid="collection-quality-list-empty">No owned recordings here.</p>;
  return (
    <div className="grid gap-2">
      <ul className="grid divide-y rounded-xl border" data-testid="collection-quality-list">
        {items.map((r) => (
          <li key={r.id} className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 px-3 py-2 text-sm">
            <span className="grid min-w-0">
              <span className="truncate font-medium">{r.track_hidden ? "A recording you can’t see" : (r.track?.title ?? r.title ?? "Untitled")}</span>
              <span className="truncate text-xs text-muted-foreground">{[r.artist_name, r.release_title].filter(Boolean).join(" · ")}</span>
            </span>
            <span className="flex flex-wrap gap-1.5">
              {r.quality_label && <ToneBadge tone={r.quality_state === "below_quality" ? "warning" : "neutral"}>{r.quality_label}</ToneBadge>}
              {r.upgrade_available && <ToneBadge tone="good">Upgrade available</ToneBadge>}
            </span>
          </li>
        ))}
      </ul>
      {rows.hasNextPage && (
        <Button variant="outline" size="sm" className="justify-self-start" onClick={() => void rows.fetchNextPage()} disabled={rows.isFetchingNextPage}>
          Show more
        </Button>
      )}
    </div>
  );
}

/**
 * A collection's quality (Phase 36): the owned recordings in each state under its quality profile, apart from
 * ownership (an owned recording below the quality wanted is still owned), "Not applicable" without a profile, and,
 * for people with quality.use, asking Sonara Quality for better versions of the ones below it.
 */
export function CollectionQuality({ collection }: { collection: Collection }) {
  const user = useCurrentUser();
  const filterId = useId();
  const [filter, setFilter] = useState<CollectionQualityFilter | null>(null);
  const coverage = coverageOf(collection.stats);
  const profile = profileOf(collection.stats);
  const parts = coverageParts(coverage).filter((p) => p.state !== "not_applicable");
  const below = coverage ? coverage.below_quality + coverage.temporary : 0;
  const canAsk = hasPermission(user, "quality.use") && !!profile?.applicable && below > 0 && collection.state !== "archived";
  const ask = useMutation({
    mutationFn: () => qualityAutomationApi.requestCollectionUpgrades(collection.id, { states: ["below_quality", "temporary"] }),
    onSuccess: (result) => toast.success(upgradeRequestText(result)),
    onError: (error) => toast.error(errorMessage(error, "Couldn’t ask for better versions.")),
  });
  return (
    <section aria-labelledby={`collection-quality-${collection.id}`} className="grid min-w-0 gap-3 rounded-2xl border bg-card p-4" data-testid="collection-quality">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="grid min-w-0 gap-0.5">
          <h3 id={`collection-quality-${collection.id}`} className="text-sm font-semibold">
            Quality
          </h3>
          <p className="text-sm" data-testid="collection-quality-summary">
            {coverageText(coverage, profile)}
          </p>
          <p className="text-[0.8rem] text-muted-foreground text-pretty" data-testid="collection-quality-profile">
            {coverage ? profileSourceText(profile) : "Counted with Sonara Quality’s states at the next refresh."}
          </p>
        </div>
        {canAsk && (
          <Button variant="outline" size="sm" onClick={() => ask.mutate()} disabled={ask.isPending} data-testid="collection-quality-upgrade">
            <ArrowUpCircle aria-hidden /> Ask for better versions
          </Button>
        )}
      </div>
      {profile?.applicable && parts.length > 0 && (
        <ul className="flex flex-wrap gap-x-4 gap-y-1 text-sm" data-testid="collection-quality-parts">
          {parts.map((p) => (
            <li key={p.state} data-testid={`collection-quality-${p.state}`}>
              <span className="font-medium tabular-nums">{p.count.toLocaleString("en-US")}</span> <span className="text-muted-foreground">{p.label.toLowerCase()}</span>
            </li>
          ))}
        </ul>
      )}
      {profile?.applicable && below > 0 && <p className="text-[0.8rem] text-muted-foreground">Recordings below the quality wanted still count as owned; they never make the collection incomplete.</p>}
      {coverage && (coverage.applicable > 0 || profile?.applicable) && (
        <div className="grid gap-2">
          <div className="grid max-w-xs gap-1.5">
            <Label htmlFor={filterId} className="text-sm font-medium">
              Show owned recordings
            </Label>
            <Select value={filter ?? NONE} onValueChange={(v) => setFilter(v === NONE ? null : (v as CollectionQualityFilter))}>
              <SelectTrigger id={filterId} className="w-full min-w-0" data-testid="collection-quality-filter">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={NONE}>None</SelectItem>
                {COLLECTION_QUALITY_FILTERS.map((f) => (
                  <SelectItem key={f} value={f}>
                    {COLLECTION_QUALITY_FILTER_LABELS[f]}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          {filter && <QualityFilterList collectionId={collection.id} filter={filter} />}
        </div>
      )}
    </section>
  );
}

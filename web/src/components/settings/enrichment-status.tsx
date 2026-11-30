"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Play } from "lucide-react";
import Link from "next/link";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { metadataApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { EnrichmentOverview, EnrichmentStatus } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { serviceKeysHref } from "@/lib/integrations/service-keys";
import { ENRICHMENT_STATUS, LASTFM_STATE_TEXT, lastfmState } from "@/lib/metadata/enrichment";
import { SettingsSection } from "./settings-section";

const ORDER: EnrichmentStatus[] = ["matched", "review", "pending", "no_match", "rejected", "error"];

const LASTFM_ORDER: EnrichmentStatus[] = ["matched", "pending", "no_match", "error"];

/** Optional Last.fm tags: not configured (no API key yet), not selected, or on with counts. */
function LastfmRow({ overview, canAddKey }: { overview: EnrichmentOverview; canAddKey: boolean }) {
  const state = lastfmState(overview);
  return (
    <div className="grid min-w-0 gap-2 rounded-xl border bg-background/40 p-3" data-testid="lastfm-status">
      <p className="flex flex-wrap items-center gap-2 text-sm">
        <span className="font-medium">Last.fm tags</span>
        <span
          className={
            state === "enabled"
              ? "rounded-full border border-success/40 bg-success/10 px-2 py-px text-xs font-medium text-success"
              : "rounded-full border px-2 py-px text-xs font-medium text-muted-foreground"
          }
        >
          {state === "enabled" ? "On" : state === "not_selected" ? "Off" : "Not configured"}
        </span>
        <span className="text-xs text-muted-foreground">Optional</span>
      </p>
      <p className="text-xs text-muted-foreground text-pretty">{LASTFM_STATE_TEXT[state]}</p>
      {state === "not_configured" && canAddKey && (
        <Link href={serviceKeysHref("lastfm")} className="w-fit rounded-sm py-0.5 text-xs font-medium text-brand-text underline-offset-4 hover:underline">
          Add a Last.fm API key
        </Link>
      )}
      {state === "enabled" && overview.lastfm_counts && (
        <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border bg-border sm:grid-cols-4">
          {LASTFM_ORDER.map((status) => (
            <div key={status} className="grid gap-0.5 bg-card px-3 py-1.5">
              <dt className="text-xs text-muted-foreground">{status === "matched" ? "Tagged" : ENRICHMENT_STATUS[status].label}</dt>
              <dd className="font-mono text-sm tabular-nums">{(overview.lastfm_counts?.[status] ?? 0).toLocaleString()}</dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  );
}

/** MusicBrainz progress: counts by status, the User-Agent Sonara identifies with, and "Run now". */
export function EnrichmentStatusCard() {
  const queryClient = useQueryClient();
  const user = useCurrentUser();
  const overview = useQuery({ queryKey: queryKeys.enrichmentOverview, queryFn: metadataApi.enrichmentOverview, refetchInterval: 30_000 });
  const run = useMutation({
    mutationFn: metadataApi.runEnrichment,
    onSuccess: () => {
      toast.success("MusicBrainz run started. About one track per second, so a large library takes a while.");
      window.setTimeout(() => void queryClient.invalidateQueries({ queryKey: queryKeys.enrichmentOverview }), 4000);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t start a MusicBrainz run.")),
  });
  return (
    <SettingsSection
      id="enrichment"
      title="MusicBrainz enrichment"
      description="Sonara looks each track up on MusicBrainz in the background, sending titles, artist names and ISRCs (never your files), fetches missing covers from the Cover Art Archive and, if configured, reads Last.fm tags."
    >
      {overview.isPending ? (
        <Skeleton className="h-32" />
      ) : overview.isError ? (
        <ErrorState error={overview.error} title="Couldn’t load the enrichment status" onRetry={() => void overview.refetch()} />
      ) : (
        <div className="grid min-w-0 gap-4" data-testid="enrichment-overview">
          <p className="text-sm">
            MusicBrainz is <span className="font-medium">{overview.data.musicbrainz_enabled ? "on" : "off"}</span>; Cover Art Archive is{" "}
            <span className="font-medium">{overview.data.cover_art_enabled ? "on" : "off"}</span>.{" "}
            {hasPermission(user, "system.manage") ? (
              <Link href="/settings/server?tab=library" className="text-muted-foreground underline-offset-4 hover:text-foreground hover:underline">
                Change in Server settings → Library
              </Link>
            ) : (
              <span className="text-muted-foreground">An administrator can change this in Server settings → Library.</span>
            )}
          </p>
          <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-xl border bg-border sm:grid-cols-3">
            {ORDER.map((status) => (
              <div key={status} className="grid gap-0.5 bg-card px-3 py-2">
                <dt className="text-xs text-muted-foreground">{ENRICHMENT_STATUS[status].label}</dt>
                <dd className="font-mono text-sm tabular-nums">{(overview.data.counts[status] ?? 0).toLocaleString()}</dd>
              </div>
            ))}
          </dl>
          {overview.data.lastfm_key_configured !== undefined && <LastfmRow overview={overview.data} canAddKey={hasPermission(user, "system.manage")} />}
          <p className="min-w-0 text-xs text-muted-foreground">
            Identifies itself to MusicBrainz as <code className="break-all text-foreground">{overview.data.user_agent}</code>. MusicBrainz allows about one request per
            second, so the first pass over a large library takes hours.
          </p>
          <div className="flex flex-wrap gap-2">
            <Button type="button" variant="outline" onClick={() => run.mutate()} disabled={run.isPending || !overview.data.musicbrainz_enabled}>
              <Play aria-hidden /> {run.isPending ? "Starting…" : "Run now"}
            </Button>
            {(overview.data.counts.review ?? 0) > 0 && (
              <Button asChild variant="ghost">
                <Link href="/review">Review {overview.data.counts.review} match{overview.data.counts.review === 1 ? "" : "es"}</Link>
              </Button>
            )}
          </div>
        </div>
      )}
    </SettingsSection>
  );
}

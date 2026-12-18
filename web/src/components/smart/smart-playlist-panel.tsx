"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, History, Pencil, RefreshCw, Shuffle, Sparkles } from "lucide-react";
import Link from "next/link";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { smartPlaylistsApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { SmartPlaylist } from "@/lib/api/types";
import { invalidatePlaylist } from "@/lib/library/use-playlists";
import { orderSummary, ruleSummary } from "@/lib/smart/format";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { useSmartCatalog } from "./smart-playlist-editor";
import { useRuleLookup } from "./use-rule-lookup";

/** Rules, status and actions shown on a smart playlist's page. */
export function SmartPlaylistPanel({ id, isOwner }: { id: string; isOwner: boolean }) {
  const queryClient = useQueryClient();
  const smart = useQuery({ queryKey: queryKeys.smartPlaylist(id), queryFn: () => smartPlaylistsApi.get(id) });
  const catalog = useSmartCatalog();
  const { lookup } = useRuleLookup(smart.data?.rules);
  const applied = (result: SmartPlaylist, message: string) => {
    queryClient.setQueryData(queryKeys.smartPlaylist(id), result);
    invalidatePlaylist(queryClient, id);
    toast.success(message);
  };
  const refresh = useMutation({
    mutationFn: () => smartPlaylistsApi.refresh(id),
    onSuccess: (r) => applied(r, "Playlist refreshed"),
    onError: (e) => toast.error(errorMessage(e, "Couldn’t refresh the playlist.")),
  });
  const reshuffle = useMutation({
    mutationFn: () => smartPlaylistsApi.reshuffle(id),
    onSuccess: (r) => applied(r, "Reshuffled"),
    onError: (e) => toast.error(errorMessage(e, "Couldn’t reshuffle the playlist.")),
  });

  if (smart.isPending) return <Skeleton className="h-24" />;
  if (smart.isError) return null;
  const s = smart.data;
  return (
    <section className="grid min-w-0 gap-3 rounded-xl border bg-card p-4" aria-label="Smart playlist rules" data-testid="smart-panel">
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <span className="inline-flex items-center gap-1 rounded-full border border-brand/40 bg-brand/10 px-2 py-0.5 text-xs font-medium text-brand-text" data-testid="smart-badge">
          <Sparkles className="size-3.5" aria-hidden /> Auto-updating
        </span>
        <span className="text-xs text-muted-foreground" data-testid="smart-matched">
          {s.matched.toLocaleString()} matching track{s.matched === 1 ? "" : "s"}
          {s.refreshed_at && (
            <>
              {" · refreshed "}
              <time dateTime={s.refreshed_at} title={formatDateTime(s.refreshed_at)}>
                {formatRelativeTime(s.refreshed_at)}
              </time>
            </>
          )}
        </span>
      </div>
      {s.insights ? (
        <>
          <p className="text-sm text-pretty" data-testid="smart-summary">
            {s.insights.summary ? `From Sonara Insights: ${s.insights.summary}` : "Filled by Sonara Insights"}
          </p>
          <p className="text-xs text-muted-foreground">
            Counted again once a day{s.limit_tracks ? `, up to ${s.limit_tracks.toLocaleString("en-US")} tracks` : ""}. It has no rules to edit.
          </p>
        </>
      ) : (
        <>
          <p className="text-sm text-pretty" data-testid="smart-summary">
            {catalog.data ? ruleSummary(s.rules, catalog.data.fields, lookup) : "…"}
          </p>
          <p className="text-xs text-muted-foreground">{orderSummary(s)}.</p>
        </>
      )}
      {s.uses_listening_data && (
        <p className="flex items-center gap-1.5 text-xs text-muted-foreground">
          <History className="size-3.5" aria-hidden /> Uses {isOwner ? "your" : "the owner’s"} listening history.
        </p>
      )}
      {s.error && (
        <p role="alert" className="flex items-start gap-2 text-sm text-destructive">
          <AlertTriangle className="mt-0.5 size-4 shrink-0" aria-hidden /> {s.error}
          {!s.insights && " The last entries are kept until the rules are fixed."}
        </p>
      )}
      <div className="flex flex-wrap items-center gap-2">
        {isOwner && (
          <>
            {!s.insights && (
              <Button asChild size="sm" variant="outline">
                <Link href={`/smart-playlists/${id}/edit`}>
                  <Pencil aria-hidden /> Edit rules
                </Link>
              </Button>
            )}
            <Button size="sm" variant="ghost" onClick={() => refresh.mutate()} disabled={refresh.isPending}>
              <RefreshCw aria-hidden /> {refresh.isPending ? "Refreshing…" : "Refresh now"}
            </Button>
            {s.sort === "random" && (
              <Button size="sm" variant="ghost" onClick={() => reshuffle.mutate()} disabled={reshuffle.isPending}>
                <Shuffle aria-hidden /> Reshuffle
              </Button>
            )}
          </>
        )}
        <span className="text-xs text-muted-foreground">Tracks can’t be added or removed by hand. Duplicate it for an ordinary, editable copy.</span>
      </div>
    </section>
  );
}

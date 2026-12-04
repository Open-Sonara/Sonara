"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, ChevronDown, Columns3, RefreshCw, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Progress } from "@/components/ui/progress";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { collectionKeys, collectionsApi } from "@/lib/collections/api";
import {
  ISSUE_LABELS,
  MATCH_STATE_LABELS,
  catalogApi,
  catalogKeys,
  completenessText,
  ownedText,
  positionLabel,
  type AlbumCompleteness,
  type EditionComparison,
  type EditionPosition,
} from "@/lib/collections/catalog";
import { cn } from "@/lib/utils";
import { formatDuration } from "@/lib/utils/format";

function length(ms: number | null): string {
  return ms ? formatDuration(Math.round(ms / 1000)) : "";
}

/** Polls a collection job until it finishes, then refreshes what it changed. */
export function useJobWatch(onDone: () => void) {
  const [jobId, setJobId] = useState<UUID | null>(null);
  const done = useRef(onDone);
  useEffect(() => {
    done.current = onDone;
  });
  useQuery({
    queryKey: [...collectionKeys.all, "job", jobId],
    queryFn: async () => {
      const job = await collectionsApi.job(jobId as UUID);
      if (!["queued", "running"].includes(job.state)) {
        if (job.state === "failed") toast.error(job.error ?? "Couldn’t finish the check.");
        setJobId(null);
        done.current();
      }
      return job;
    },
    enabled: jobId !== null,
    refetchInterval: 1500,
  });
  return { running: jobId !== null, watch: setJobId };
}

/**
 * An owned album against its edition's tracklist (§51.6): expected, owned and missing tracks, which ones, the
 * album's issues, matches waiting for review, and the comparison of its editions (§51.8).
 */
export function AlbumCompletenessPanel({ albumId }: { albumId: UUID }) {
  const user = useCurrentUser();
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [comparing, setComparing] = useState(false);
  const query = useQuery({ queryKey: catalogKeys.album(albumId), queryFn: () => catalogApi.albumCompleteness(albumId) });
  const refreshAll = () => {
    void queryClient.invalidateQueries({ queryKey: catalogKeys.album(albumId) });
    void queryClient.invalidateQueries({ queryKey: catalogKeys.editions(albumId) });
  };
  const job = useJobWatch(refreshAll);
  const refresh = useMutation({
    mutationFn: () => catalogApi.refreshAlbum(albumId),
    onSuccess: (r) => {
      toast.success("Checking the tracklist…");
      job.watch(r.job.id);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t check the tracklist.")),
  });

  if (query.isPending) return <ListSkeleton rows={1} />;
  if (query.isError) return <ErrorState error={query.error} title="Couldn’t load this album’s completeness" onRetry={() => void query.refetch()} />;
  const data = query.data;
  const canRefresh = data.can_fetch && (hasPermission(user, "collections.use") || hasPermission(user, "collections.manage"));
  const multiDisc = new Set(data.tracks.map((t) => t.disc_number)).size > 1;
  const missing = data.tracks.filter((t) => t.satisfaction === "missing");
  const unverified = data.tracks.filter((t) => t.satisfaction === "unverified");
  const issues = data.issues.filter((i) => i.kind !== "missing_track" && i.kind !== "unverified");
  const canReview = hasPermission(user, "metadata.edit");
  const complete = data.expected !== null && (data.owned ?? 0) >= data.expected;

  return (
    <section aria-labelledby="album-completeness-title" className="grid min-w-0 gap-3 rounded-xl border p-4" data-testid="album-completeness">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="grid gap-1">
          <h2 id="album-completeness-title" className="text-base font-semibold">
            Completeness
          </h2>
          <p className="text-sm" data-testid="album-completeness-summary">
            <span className="font-medium">{ownedText(data)}</span>
            {data.expected !== null && <span className="text-muted-foreground"> · {data.missing ?? 0} missing · {completenessText(data)}</span>}
          </p>
          <p className="text-xs text-muted-foreground text-pretty">{sourceText(data)}</p>
        </div>
        <div className="flex flex-wrap gap-2">
          {canRefresh && (
            <Button variant="outline" className="h-9" onClick={() => refresh.mutate()} disabled={refresh.isPending || job.running} data-testid="album-completeness-refresh">
              <RefreshCw className={cn(job.running && "animate-spin motion-reduce:animate-none")} aria-hidden /> {job.running ? "Checking…" : "Check the tracklist"}
            </Button>
          )}
          {data.edition?.release_group_id && (
            <Button variant="outline" className="h-9" onClick={() => setComparing(true)} data-testid="album-editions-open">
              <Columns3 aria-hidden /> Compare editions
            </Button>
          )}
        </div>
      </div>
      {data.completion !== null && <Progress value={Math.min(100, data.completion)} aria-label={`${completenessText(data)} complete`} className="h-1.5" />}
      {(missing.length > 0 || unverified.length > 0 || issues.length > 0) && (
        <div className="grid gap-2">
          <button
            type="button"
            className="flex w-fit items-center gap-1 rounded-sm text-sm font-medium outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring"
            aria-expanded={open}
            onClick={() => setOpen((v) => !v)}
            data-testid="album-completeness-toggle"
          >
            <ChevronDown className={cn("size-4 transition-transform motion-reduce:transition-none", open && "rotate-180")} aria-hidden />
            {open ? "Hide details" : complete ? "Show details" : `Show which tracks are missing`}
          </button>
          {open && (
            <div className="grid gap-4">
              {missing.length > 0 && <MissingList positions={missing} multiDisc={multiDisc} />}
              {unverified.length > 0 && <UnverifiedList positions={unverified} multiDisc={multiDisc} canReview={canReview} onDecided={refreshAll} />}
              {issues.length > 0 && (
                <div className="grid gap-1">
                  <h3 className="text-sm font-semibold">Other things to look at</h3>
                  <ul className="grid gap-0.5 text-sm" data-testid="album-issues">
                    {issues.map((i) => (
                      <li key={i.kind}>
                        {ISSUE_LABELS[i.kind]}: <span className="tabular-nums">{i.count}</span>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          )}
        </div>
      )}
      {comparing && <EditionsDialog albumId={albumId} onClose={() => setComparing(false)} />}
    </section>
  );
}

function sourceText(data: AlbumCompleteness): string {
  if (data.expected === null) {
    return "Sonara doesn’t know this album’s tracklist yet, so there’s nothing to compare with (the track counts in a multi-disc album’s tags can be per disc).";
  }
  if (data.catalog_state === "complete") {
    const label = data.edition?.edition_label ? ` (${data.edition.edition_label})` : "";
    return `Compared with the tracklist of this edition${label}${data.edition?.providers.length ? ` from ${data.edition.providers.map(providerName).join(" and ")}` : ""}. Other editions don’t count against it.`;
  }
  return "Provisional: compared with the track count in your files’ tags until a catalog tracklist is fetched.";
}

function providerName(id: string): string {
  return { musicbrainz: "MusicBrainz", deezer: "Deezer" }[id] ?? id;
}

function MissingList({ positions, multiDisc }: { positions: EditionPosition[]; multiDisc: boolean }) {
  return (
    <div className="grid gap-1">
      <h3 className="text-sm font-semibold">Missing tracks</h3>
      <ol className="grid gap-0.5" data-testid="album-missing">
        {positions.map((p) => (
          <li key={`${p.disc_number}-${p.position}`} className="flex min-w-0 items-baseline gap-3 rounded-md px-2 py-1 text-sm odd:bg-muted/40">
            <span className="w-10 shrink-0 tabular-nums text-muted-foreground">{positionLabel(p, multiDisc)}</span>
            <span className="min-w-0 flex-1 truncate">{p.title ?? `Track ${p.position} (title unknown)`}</span>
            {p.is_bonus && <ToneBadge tone="neutral">Bonus</ToneBadge>}
            <span className="shrink-0 tabular-nums text-muted-foreground">{length(p.length_ms)}</span>
          </li>
        ))}
      </ol>
    </div>
  );
}

function UnverifiedList({ positions, multiDisc, canReview, onDecided }: { positions: EditionPosition[]; multiDisc: boolean; canReview: boolean; onDecided: () => void }) {
  const queryClient = useQueryClient();
  const decide = useMutation({
    mutationFn: ({ id, confirm }: { id: UUID; confirm: boolean }) => (confirm ? catalogApi.confirmMatch(id) : catalogApi.rejectMatch(id)),
    onSuccess: (_, v) => {
      toast.success(v.confirm ? "Match confirmed" : "Match rejected");
      void queryClient.invalidateQueries({ queryKey: catalogKeys.all });
      onDecided();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save the decision.")),
  });
  return (
    <div className="grid gap-1">
      <h3 className="text-sm font-semibold">Matches waiting for review</h3>
      <p className="text-xs text-muted-foreground">Sonara found a likely track for these positions. Title similarity alone is never enough to count it as owned.</p>
      <ul className="grid gap-1" data-testid="album-unverified">
        {positions.map((p) => (
          <li key={`${p.disc_number}-${p.position}`} className="flex flex-wrap items-center gap-2 rounded-md border px-2 py-1.5 text-sm">
            <span className="w-10 shrink-0 tabular-nums text-muted-foreground">{positionLabel(p, multiDisc)}</span>
            <span className="min-w-0 flex-1">
              <span className="font-medium">{p.title}</span>
              {p.track && <span className="text-muted-foreground"> — your “{p.track.title}”</span>}
              {p.match && <span className="text-muted-foreground"> ({MATCH_STATE_LABELS[p.match.state]})</span>}
            </span>
            {canReview && p.match?.id && (
              <span className="flex gap-1">
                <Button variant="outline" className="h-8" disabled={decide.isPending} onClick={() => decide.mutate({ id: p.match!.id as UUID, confirm: true })}>
                  <Check aria-hidden /> Confirm
                </Button>
                <Button variant="ghost" className="h-8" disabled={decide.isPending} onClick={() => decide.mutate({ id: p.match!.id as UUID, confirm: false })}>
                  <X aria-hidden /> Reject
                </Button>
              </span>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}

function EditionsDialog({ albumId, onClose }: { albumId: UUID; onClose: () => void }) {
  const query = useQuery({ queryKey: catalogKeys.editions(albumId), queryFn: () => catalogApi.albumEditions(albumId) });
  return (
    <Dialog open onOpenChange={(v) => !v && onClose()}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-3xl" data-testid="album-editions">
        <DialogHeader>
          <DialogTitle>Editions</DialogTitle>
          <DialogDescription>The editions of this release: which recordings they share, which are exclusive or bonus tracks, and which you own.</DialogDescription>
        </DialogHeader>
        {query.isPending ? (
          <ListSkeleton rows={3} />
        ) : query.isError ? (
          <ErrorState error={query.error} title="Couldn’t load the editions" onRetry={() => void query.refetch()} />
        ) : query.data.comparison ? (
          <EditionComparisonTable comparison={query.data.comparison} />
        ) : (
          <p className="text-sm text-muted-foreground">Sonara knows only this edition so far.</p>
        )}
      </DialogContent>
    </Dialog>
  );
}

const CELL: Record<string, string> = { owned: "Owned", owned_quality_fail: "Owned", unverified: "To review", missing: "Missing" };

/** The comparison of §51.8 as a table: recordings as rows, editions as columns. */
export function EditionComparisonTable({ comparison }: { comparison: EditionComparison }) {
  const s = comparison.summary;
  return (
    <div className="grid gap-3">
      <p className="text-sm" data-testid="edition-summary">
        {s.shared} shared · {s.exclusive} exclusive · {s.bonus} bonus{s.alternate_masterings ? ` · ${s.alternate_masterings} other versions` : ""} · {s.owned} owned · {s.missing} missing
      </p>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[32rem] border-collapse text-sm">
          <caption className="sr-only">Recordings across editions</caption>
          <thead>
            <tr className="border-b text-left">
              <th scope="col" className="py-1.5 pr-3 font-medium">
                Recording
              </th>
              {comparison.editions.map((e) => (
                <th key={e.id} scope="col" className="px-2 py-1.5 font-medium">
                  <span className="block">{e.edition_label ?? e.title}</span>
                  <span className="block text-xs font-normal text-muted-foreground">
                    {[e.release_date?.slice(0, 4), e.country, e.track_count ? `${e.track_count} tracks` : null, e.extra_discs ? `+${e.extra_discs} disc${e.extra_discs > 1 ? "s" : ""}` : null, e.different_order ? "other order" : null]
                      .filter(Boolean)
                      .join(" · ")}
                  </span>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {comparison.recordings.map((r) => (
              <tr key={r.key} className="border-b last:border-b-0">
                <th scope="row" className="py-1.5 pr-3 text-left font-normal">
                  {r.title}
                  {r.bonus && <ToneBadge tone="neutral" className="ml-2">Bonus</ToneBadge>}
                  {r.alternate_mastering && <ToneBadge tone="neutral" className="ml-2">Other version</ToneBadge>}
                </th>
                {r.in.map((cell, index) => (
                  <td key={comparison.editions[index]?.id ?? index} className="px-2 py-1.5">
                    {cell ? (
                      <span className={cn(cell.state === "missing" ? "text-muted-foreground" : "font-medium")}>
                        {cell.disc_number > 1 ? `${cell.disc_number}-` : ""}
                        {cell.position} · {CELL[cell.state]}
                      </span>
                    ) : (
                      <span className="text-muted-foreground">Not on it</span>
                    )}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

"use client";

import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Brain, History, ListMusic, Play, Plus, RefreshCw, Rewind } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { type ReactNode, useState } from "react";
import { toast } from "sonner";
import { PageHeader } from "@/components/layout/page-header";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { modulesApi, rewindApi } from "@/lib/api/endpoints";
import { useModuleItems } from "@/components/modules/use-extensions";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { RewindPlaylist, RewindReport, RewindScope } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { playTracks } from "@/lib/library/play";
import { beforeWords, KIND_LABELS, parsePeriodKey, periodTitle, plural, reportTitle, rewindHref, scopeKey, storySlides, withModuleSlides, type StorySlide } from "@/lib/rewind/rewind";
import { loadTracks } from "@/lib/rewind/tracks";
import { formatDateTime } from "@/lib/utils/format";
import { formatDay } from "@/lib/stats/stats";
import { RewindCollectionInsights } from "@/components/collections/rewind-insights";
import { RewindQualityInsights } from "@/components/quality/automation/rewind-quality";
import { RewindWatchInsights } from "@/components/watch/automation/rewind-watch";
import { CoverageNote } from "@/components/stats/coverage-note";
import { ScopeChooser } from "./scope-chooser";
import { SharePanel } from "./share-panel";
import { PlayAsVisuals } from "@/components/visualizer/rewind/play-as-visuals";
import { Story } from "./story";
import { HistoricalRewindLink } from "@/components/timemachine/rewind/historical-rewind-link";
import { MilestonesCard } from "@/components/timemachine/rewind/milestones-card";

function PlaylistRow({ period, playlist, canSave }: { period: string; playlist: RewindPlaylist; canSave: boolean }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [loading, setLoading] = useState(false);
  const save = useMutation({
    mutationFn: () => rewindApi.savePlaylist(period, playlist.key),
    onSuccess: (saved) => {
      void queryClient.invalidateQueries({ queryKey: ["playlists"] });
      toast.success(`Saved as “${saved.name}”.`, { action: { label: "Open", onClick: () => router.push(`/playlists/${saved.playlist_id}`) } });
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save the playlist.")),
  });
  const play = async () => {
    setLoading(true);
    try {
      const tracks = await loadTracks(playlist.track_ids);
      if (tracks.length === 0) toast.error("None of these tracks are available any more.");
      else playTracks(tracks, 0);
    } finally {
      setLoading(false);
    }
  };
  return (
    <li className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-2 rounded-2xl border bg-card p-4" data-testid="rewind-playlist">
      <div className="grid min-w-0 flex-1 basis-56 gap-0.5">
        <p className="font-medium">{playlist.name}</p>
        <p className="text-sm text-muted-foreground text-pretty">{playlist.description}</p>
        <p className="text-xs text-muted-foreground">{plural(playlist.track_count, "track")}</p>
      </div>
      <div className="flex flex-wrap gap-2">
        <Button size="sm" onClick={() => void play()} disabled={loading} aria-label={`Play ${playlist.name}`}>
          <Play aria-hidden /> {loading ? "Loading…" : "Play"}
        </Button>
        {canSave && (
          <Button size="sm" variant="outline" onClick={() => save.mutate()} disabled={save.isPending} aria-label={`Save ${playlist.name} as a playlist`}>
            <Plus aria-hidden /> {save.isPending ? "Saving…" : "Save as playlist"}
          </Button>
        )}
      </div>
    </li>
  );
}

function Playlists({ period }: { period: string }) {
  const user = useCurrentUser();
  const list = useQuery({ queryKey: queryKeys.rewindPlaylists(period), queryFn: () => rewindApi.playlists(period) });
  return (
    <section aria-labelledby="rewind-playlists-title" className="grid min-w-0 gap-3" data-testid="rewind-playlists">
      <header className="grid gap-1">
        <h2 id="rewind-playlists-title" className="text-base font-semibold tracking-tight">
          Playlists from this period
        </h2>
        {list.data?.frozen && (
          <p className="text-sm text-muted-foreground text-pretty" data-testid="rewind-playlists-frozen">
            Saved with this Rewind: they stay the same until you regenerate it. Tracks that are no longer in the library are left out.
          </p>
        )}
      </header>
      {list.isPending ? (
        <ListSkeleton rows={2} />
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load the playlists" onRetry={() => void list.refetch()} />
      ) : list.data.items.length === 0 ? (
        <p className="rounded-2xl border border-dashed p-4 text-sm text-muted-foreground">
          Playlists appear once a collection has at least five tracks you can still play, like your top 100 or your discoveries.
        </p>
      ) : (
        <ul className="grid gap-2">
          {list.data.items.map((p) => (
            <PlaylistRow key={p.key} period={period} playlist={p} canSave={hasPermission(user, "playlists.create")} />
          ))}
        </ul>
      )}
    </section>
  );
}

function ReportHeader({ report, title, onRegenerate, regenerating }: { report: RewindReport; title: string; onRegenerate: () => void; regenerating: boolean }) {
  const p = report.period;
  return (
    <PageHeader
      title={title}
      description={
        <>
          {KIND_LABELS[report.kind]} · {formatDay(p.first_day)} – {formatDay(p.last_day)} · days in {p.tz}.{" "}
          {report.finalized && report.stored ? (
            <span data-testid="rewind-saved">Saved on {formatDateTime(report.generated_at)}; it stays the same until you regenerate it.</span>
          ) : report.finalized ? null : (
            <span>This period isn’t over, so it updates as you listen.</span>
          )}
        </>
      }
      className="pb-0"
      actions={
        <>
          {!report.scope && (
            <Button asChild variant="outline">
              <Link href={`/rewind/quiz?period=${encodeURIComponent(p.key)}`}>
                <Brain aria-hidden /> Quiz
              </Link>
            </Button>
          )}
          {report.finalized && report.stored && (
            <Button variant="outline" onClick={onRegenerate} disabled={regenerating} data-testid="rewind-regenerate">
              <RefreshCw aria-hidden /> {regenerating ? "Regenerating…" : "Regenerate"}
            </Button>
          )}
          <HistoricalRewindLink />
        </>
      }
    />
  );
}

/** One line above the story, with the button that fixes it. */
function Notice({ testId, children, action, onAction, disabled }: { testId: string; children: ReactNode; action: string; onAction: () => void; disabled: boolean }) {
  return (
    <div className="flex flex-wrap items-center gap-3 rounded-xl border bg-card p-3 text-sm" role="status" data-testid={testId}>
      <History className="size-4 shrink-0 text-muted-foreground" aria-hidden />
      <p className="min-w-0 flex-1 basis-56 text-muted-foreground">{children}</p>
      <Button size="sm" variant="outline" onClick={onAction} disabled={disabled} data-testid={`${testId}-action`}>
        <RefreshCw aria-hidden /> {action}
      </Button>
    </div>
  );
}

/** `scope`: the Rewind of one artist or genre instead of all listening. */
export function RewindPeriodView({ period, scope = null }: { period: string; scope?: Pick<RewindScope, "kind" | "id"> | null }) {
  const queryClient = useQueryClient();
  const valid = parsePeriodKey(period) !== null;
  const about = scope ? scopeKey(scope.kind, scope.id) : undefined;
  const [confirm, setConfirm] = useState(false);
  const report = useQuery({ queryKey: queryKeys.rewindReport(period, about), queryFn: () => rewindApi.report(period, about), enabled: valid, retry: (n, e) => !(isApiError(e) && e.status < 500) && n < 2 });
  // Phase 19: module cards join the story once their content loads; a card that fails is left out.
  // Story slides are declarative: cards that name a custom component instead of a source aren't part of the story.
  const moduleCards = useModuleItems("rewind_cards").flatMap(({ module, item }) => (item.source ? [{ module, item, source: item.source }] : []));
  const moduleContent = useQueries({
    queries: moduleCards.map(({ module, source }) => ({ queryKey: ["modules", "ui", module.id, source], queryFn: ({ signal }: { signal: AbortSignal }) => modulesApi.ui(module.id, source, signal), retry: false })),
  });
  const moduleSlides: StorySlide[] = moduleCards.flatMap(({ module, item, source }, i) =>
    moduleContent[i]?.isSuccess ? [{ kind: "module" as const, moduleId: module.id, moduleName: module.name, title: item.title, source }] : [],
  );
  const regenerate = useMutation({
    mutationFn: () => rewindApi.regenerate(period, about),
    onSuccess: (fresh) => {
      queryClient.setQueryData(queryKeys.rewindReport(period, about), fresh);
      void queryClient.invalidateQueries({ queryKey: queryKeys.rewindArchive });
      void queryClient.invalidateQueries({ queryKey: queryKeys.rewindPlaylists(period) });
      toast.success("Rebuilt from your current history and library.");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t regenerate this Rewind.")),
  });
  const back = (
    <div>
      <Button asChild variant="ghost" size="sm">
        <Link href="/rewind">
          <ArrowLeft aria-hidden /> Rewind
        </Link>
      </Button>
    </div>
  );

  if (!valid || (report.isError && isApiError(report.error) && report.error.status === 422)) {
    return (
      <div className="grid gap-4 pt-4">
        {back}
        <EmptyState icon={Rewind} title="That isn’t a period Rewind can show" description="Pick a year, quarter, month, week, all time or a date range from the Rewind page." />
      </div>
    );
  }
  if (scope && report.isError && isApiError(report.error) && report.error.status === 404) {
    return (
      <div className="grid gap-4 pt-4">
        {back}
        <EmptyState
          icon={Rewind}
          title={scope.kind === "artist" ? "That artist isn’t in the library" : "That genre isn’t in the library"}
          description="It may have been merged or removed since. Choose another, or see all your listening."
          action={
            <Button asChild variant="outline">
              <Link href={rewindHref(period)}>All your listening</Link>
            </Button>
          }
        />
      </div>
    );
  }
  if (report.isPending) return <Skeleton className="mt-6 h-[32rem]" />;
  if (report.isError) return <ErrorState error={report.error} title="Couldn’t load this Rewind" onRetry={() => void report.refetch()} />;
  const r = report.data;
  const title = reportTitle(period, r.scope);
  // module cards are about all listening
  const slides = r.available ? withModuleSlides(storySlides(r), r.scope ? [] : moduleSlides) : [];
  const compared = r.available ? r.compared_with : null;
  return (
    <div className="grid min-w-0 gap-6 pt-4" data-testid="rewind-period">
      {back}
      <ReportHeader report={r} title={title} onRegenerate={() => setConfirm(true)} regenerating={regenerate.isPending} />
      <ScopeChooser period={period} scope={scope} name={r.scope?.name} />
      {r.stale && r.stored && (
        <div className="flex flex-wrap items-center gap-3 rounded-xl border bg-card p-3 text-sm" role="status" data-testid="rewind-stale">
          <History className="size-4 shrink-0 text-muted-foreground" aria-hidden />
          <p className="min-w-0 flex-1 text-muted-foreground">
            <span className="font-medium text-foreground">Imported listening history now covers part of this period.</span> This Rewind was saved before it, so those plays aren’t in it yet.
          </p>
          <Button size="sm" variant="outline" onClick={() => setConfirm(true)} disabled={regenerate.isPending} data-testid="rewind-update-imported">
            <RefreshCw aria-hidden /> Update with imported history
          </Button>
        </div>
      )}
      {r.counted_before && r.stored && !r.stale && (
        <Notice testId="rewind-counted-before" action="Count it again" onAction={() => setConfirm(true)} disabled={regenerate.isPending}>
          <span className="font-medium text-foreground">Counted before Sonara {r.counted_before}.</span> Some numbers are counted differently since, so this saved Rewind can differ from your statistics.
        </Notice>
      )}
      <CoverageNote coverage={r.coverage} />
      {!r.available || slides.length === 0 ? (
        <EmptyState
          icon={ListMusic}
          title="Not enough listening yet"
          description={`A Rewind needs at least five plays in the period; this one has ${plural(r.totals.plays, "play")}${r.scope ? ` of ${r.scope.name}` : ""}. Listen a little more, or pick a longer period.`}
          action={
            <Button asChild variant="outline">
              <Link href="/rewind">Choose another period</Link>
            </Button>
          }
        />
      ) : (
        <>
          <Story slides={slides} report={r} title={`Your Rewind: ${title}`} extra={<PlayAsVisuals title={title} report={r} slides={slides} cardReport={r} />} />
          {compared && (
            <p className="-mt-3 text-sm text-muted-foreground" data-testid="rewind-compared-with">
              Changes are against {beforeWords(r)}: {formatDay(compared.first_day)} – {formatDay(compared.last_day)}.
            </p>
          )}
          <MilestonesCard report={r} />
          {r.personality_hidden && (
            <p className="-mt-3 text-sm text-muted-foreground" data-testid="rewind-personality-hidden">
              Your listening personality is hidden.{" "}
              <Link href="/rewind#rewind-settings-title" className="underline underline-offset-2">
                Show it again
              </Link>
            </p>
          )}
          {!r.scope && <Playlists period={r.period.key} />}
          <RewindCollectionInsights report={r} />
          <RewindQualityInsights report={r} />
          <RewindWatchInsights report={r} />
          <SharePanel report={r} periodTitle={periodTitle(period)} />
        </>
      )}
      <ConfirmDialog
        open={confirm}
        onOpenChange={setConfirm}
        title="Regenerate this Rewind?"
        description="It’s rebuilt from your history and library as they are now, and replaces the saved version. Numbers, top lists and the personality may change if your history or metadata changed since."
        confirmLabel="Regenerate"
        onConfirm={() => regenerate.mutateAsync()}
      />
    </div>
  );
}

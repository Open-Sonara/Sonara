"use client";

import { useMutation, useQuery, useQueryClient, type QueryKey } from "@tanstack/react-query";
import { CheckCheck, CheckCircle2, Copy, Languages, Merge, PencilLine, Settings2, Smile, Tags } from "lucide-react";
import Link from "next/link";
import { useMemo, useState, type ReactNode } from "react";
import { toast } from "sonner";
import { PageHeader } from "@/components/layout/page-header";
import { MbCandidateRow } from "@/components/metadata/enrichment-panel";
import { GenrePicker, useGenres } from "@/components/metadata/genre-picker";
import { useRefreshCatalog } from "@/components/metadata/use-metadata-actions";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { duplicatesApi, genresApi, metadataApi, tracksApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { ApiTrack, Genre, GenresResponse, MbCandidate, ReviewCounts, ReviewEnrichmentItem, ReviewMoodItem, ReviewPage } from "@/lib/api/types";
import { sortCandidates } from "@/lib/metadata/enrichment";
import { descendantIds, needsReview } from "@/lib/metadata/genre-tree";
import { confidenceLabel, decrementCount, totalToReview, withoutEnrichment, withoutSuggestion } from "@/lib/metadata/review";
import { sourceName } from "@/lib/metadata/sources";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { useMetadataDialogStore } from "@/stores/metadata-dialog-store";

const PAGE = 50;

/**
 * Optimistic update for one review action: patch the list (and the dashboard
 * counts) right away, roll back if the request fails, refetch either way.
 */
function useOptimisticAction<V, T>({
  listKey,
  run,
  patch,
  countKey,
  success,
  failure,
}: {
  listKey: QueryKey;
  run: (vars: V) => Promise<unknown>;
  patch: (data: T | undefined, vars: V) => T | undefined;
  countKey: keyof ReviewCounts | ((vars: V, before: T | undefined, after: T | undefined) => keyof ReviewCounts | null);
  success: (vars: V) => string;
  failure: string;
}) {
  const queryClient = useQueryClient();
  const refresh = useRefreshCatalog();
  return useMutation({
    mutationFn: run,
    onMutate: async (vars: V) => {
      await queryClient.cancelQueries({ queryKey: listKey });
      await queryClient.cancelQueries({ queryKey: queryKeys.reviewCounts });
      const previous = queryClient.getQueryData<T>(listKey);
      const previousCounts = queryClient.getQueryData<ReviewCounts>(queryKeys.reviewCounts);
      const next = patch(previous, vars);
      queryClient.setQueryData(listKey, next);
      const key = typeof countKey === "function" ? countKey(vars, previous, next) : countKey;
      if (key) queryClient.setQueryData(queryKeys.reviewCounts, decrementCount(previousCounts, key));
      return { previous, previousCounts };
    },
    onError: (error, _vars, context) => {
      if (context) {
        queryClient.setQueryData(listKey, context.previous);
        queryClient.setQueryData(queryKeys.reviewCounts, context.previousCounts);
      }
      toast.error(errorMessage(error, failure));
    },
    onSuccess: (_data, vars) => toast.success(success(vars)),
    onSettled: () => void refresh(),
  });
}

function Section({ id, icon: Icon, title, count, description, children }: { id: string; icon: typeof Tags; title: string; count?: number; description: ReactNode; children: ReactNode }) {
  return (
    <section aria-labelledby={`${id}-title`} className="grid min-w-0 gap-4 rounded-2xl border bg-card p-4 md:p-5" data-testid={`review-${id}`}>
      <header className="grid gap-1">
        <h2 id={`${id}-title`} className="flex flex-wrap items-center gap-2 text-base font-semibold tracking-tight">
          <Icon className="size-4 text-muted-foreground" aria-hidden /> {title}
          {count !== undefined && (
            <span className="rounded-full bg-muted px-2 py-px font-mono text-xs font-medium tabular-nums" data-testid={`review-${id}-count`}>
              {count.toLocaleString()}
            </span>
          )}
        </h2>
        <p className="text-sm text-muted-foreground text-pretty">{description}</p>
      </header>
      {children}
    </section>
  );
}

function Done({ text }: { text: string }) {
  return (
    <p className="flex items-center gap-2 rounded-xl border border-dashed px-3 py-4 text-sm text-muted-foreground" data-testid="review-empty">
      <CheckCircle2 className="size-4 text-success" aria-hidden /> {text}
    </p>
  );
}

function TrackLine({ track }: { track: ApiTrack }) {
  const open = useMetadataDialogStore((s) => s.open);
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
      <div className="grid min-w-0 flex-1 basis-48">
        <span className="truncate text-sm font-medium">{track.title}</span>
        <span className="truncate text-xs text-muted-foreground">
          {[track.artists.map((a) => a.name).join(", "), track.album?.title].filter(Boolean).join(" · ")}
        </span>
      </div>
      <Button size="sm" variant="ghost" onClick={() => open({ kind: "edit-track", trackId: track.id, title: track.title })}>
        <PencilLine aria-hidden /> Edit details…
      </Button>
    </div>
  );
}

// ---------------------------------------------------------------------------

function EnrichmentReview({ count }: { count?: number }) {
  const list = useQuery({ queryKey: queryKeys.reviewEnrichment, queryFn: () => metadataApi.reviewEnrichment({ limit: PAGE }) });
  const accept = useOptimisticAction<{ item: ReviewEnrichmentItem; candidate: MbCandidate }, ReviewPage<ReviewEnrichmentItem>>({
    listKey: queryKeys.reviewEnrichment,
    run: ({ item, candidate }) => tracksApi.applyEnrichment(item.track.id, { recording_id: candidate.recording_id, release_id: candidate.release_id }),
    patch: (data, { item }) => withoutEnrichment(data, item.track.id),
    countKey: "enrichment",
    success: ({ item }) => `Matched “${item.track.title}”. Locked fields were left as they are.`,
    failure: "Couldn’t apply that match.",
  });
  const dismiss = useOptimisticAction<ReviewEnrichmentItem, ReviewPage<ReviewEnrichmentItem>>({
    listKey: queryKeys.reviewEnrichment,
    run: (item) => tracksApi.rejectEnrichment(item.track.id),
    patch: (data, item) => withoutEnrichment(data, item.track.id),
    countKey: "enrichment",
    success: (item) => `Dismissed the matches for “${item.track.title}”; it won’t be looked up automatically again.`,
    failure: "Couldn’t dismiss the matches.",
  });
  return (
    <Section
      id="enrichment"
      icon={CheckCheck}
      title="MusicBrainz matches to check"
      count={count}
      description="Likely matches that weren’t certain enough to apply on their own. Using one marks it as chosen by you; dismissing stops automatic lookups for that track."
    >
      {list.isPending ? (
        <ListSkeleton rows={2} />
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load the matches" onRetry={() => void list.refetch()} />
      ) : list.data.items.length === 0 ? (
        <Done text="No MusicBrainz matches waiting for you." />
      ) : (
        <ul className="grid gap-4" aria-label="Tracks with matches to check">
          {list.data.items.map((item) => (
            <li key={item.track.id} className="grid min-w-0 gap-2 rounded-xl border bg-background/40 p-3">
              <TrackLine track={item.track} />
              <ul className="grid gap-2" aria-label={`Matches for ${item.track.title}`}>
                {sortCandidates(item.enrichment.candidates).map((c) => (
                  <MbCandidateRow
                    key={`${c.recording_id}-${c.release_id}`}
                    candidate={c}
                    durationMs={item.track.duration_ms}
                    busy={accept.isPending || dismiss.isPending}
                    pending={accept.isPending && accept.variables?.candidate.recording_id === c.recording_id}
                    onUse={() => accept.mutate({ item, candidate: c })}
                  />
                ))}
              </ul>
              <div>
                <Button size="sm" variant="ghost" className="text-muted-foreground" onClick={() => dismiss.mutate(item)} disabled={dismiss.isPending}>
                  None of these: dismiss
                </Button>
              </div>
            </li>
          ))}
        </ul>
      )}
      {list.data && list.data.total > list.data.items.length && (
        <p className="text-xs text-muted-foreground">
          Showing {list.data.items.length} of {list.data.total.toLocaleString()}; more appear as you work through these.
        </p>
      )}
    </Section>
  );
}

function MergeIntoDialog({ genre, genres, onClose }: { genre: Genre; genres: Genre[]; onClose: () => void }) {
  const refresh = useRefreshCatalog();
  const [target, setTarget] = useState<string[]>([]);
  const exclude = useMemo(() => [...descendantIds(genres, genre.id)], [genres, genre.id]);
  const targetName = genres.find((g) => g.id === target[0])?.name;
  const merge = useMutation({
    mutationFn: () => genresApi.merge(target[0], [genre.id]),
    onSuccess: () => {
      void refresh();
      toast.success(`Merged “${genre.name}” into “${targetName}”`);
      onClose();
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t merge the genres.")),
  });
  return (
    <Dialog open onOpenChange={(o) => !o && !merge.isPending && onClose()}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Merge “{genre.name}” into…</DialogTitle>
          <DialogDescription>Its tracks and spellings move to the genre you pick, and “{genre.name}” becomes another spelling of it.</DialogDescription>
        </DialogHeader>
        <GenrePicker value={target} onChange={(v) => setTarget(v.slice(-1))} max={1} label="target genre" exclude={exclude} />
        {targetName && (
          <p role="note" className="rounded-xl border border-destructive/40 bg-destructive/10 p-3 text-sm">
            <span className="font-medium">This can’t be undone.</span> “{genre.name}” will be deleted after its tracks move to “{targetName}”.
          </p>
        )}
        <DialogFooter>
          <Button type="button" variant="outline" onClick={onClose} disabled={merge.isPending}>
            Cancel
          </Button>
          <Button type="button" variant="destructive" disabled={!targetName || merge.isPending} onClick={() => merge.mutate()}>
            {merge.isPending ? "Merging…" : "Merge permanently"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function GenreReview({ count }: { count?: number }) {
  const genres = useGenres();
  const [merging, setMerging] = useState<Genre | null>(null);
  const items = (genres.data?.items ?? []).filter(needsReview);
  const reviewed = useOptimisticAction<Genre, GenresResponse>({
    listKey: queryKeys.genres,
    run: (g) => genresApi.update(g.id, { needs_review: false }),
    patch: (data, g) => (data ? { ...data, items: data.items.map((x) => (x.id === g.id ? { ...x, needs_review: false } : x)) } : data),
    countKey: "genres",
    success: (g) => `“${g.name}” kept as a genre`,
    failure: "Couldn’t update the genre.",
  });
  return (
    <Section
      id="genres"
      icon={Tags}
      title="New genres from your tags"
      count={count}
      description="Genres Sonara found in your files that weren’t in the list yet. Keep the ones that are real, merge spellings of existing genres, or manage them in Settings → Genres."
    >
      {genres.isPending ? (
        <ListSkeleton rows={2} />
      ) : genres.isError ? (
        <ErrorState error={genres.error} title="Couldn’t load genres" onRetry={() => void genres.refetch()} />
      ) : items.length === 0 ? (
        <Done text="No new genres to review." />
      ) : (
        <ul className="divide-y rounded-xl border" aria-label="New genres">
          {items.map((g) => (
            <li key={g.id} className="flex min-w-0 flex-wrap items-center gap-2 px-3 py-2.5">
              <div className="grid min-w-0 flex-1 basis-40">
                <Link href={`/genres/${g.id}`} className="truncate text-sm font-medium hover:underline">
                  {g.name}
                </Link>
                <span className="text-xs text-muted-foreground">
                  {g.track_count.toLocaleString()} track{g.track_count === 1 ? "" : "s"}
                </span>
              </div>
              <Button size="sm" variant="outline" onClick={() => reviewed.mutate(g)} disabled={reviewed.isPending}>
                <CheckCheck aria-hidden /> Mark reviewed
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setMerging(g)}>
                <Merge aria-hidden /> Merge into…
              </Button>
              <Button asChild size="sm" variant="ghost">
                <Link href={`/settings/genres?genre=${g.id}`}>
                  <Settings2 aria-hidden /> Manage
                </Link>
              </Button>
            </li>
          ))}
        </ul>
      )}
      {merging && genres.data && <MergeIntoDialog genre={merging} genres={genres.data.items} onClose={() => setMerging(null)} />}
    </Section>
  );
}

function MoodReview({ count }: { count?: number }) {
  const list = useQuery({ queryKey: queryKeys.reviewMoods, queryFn: () => metadataApi.reviewMoods({ limit: PAGE }) });
  const decide = useOptimisticAction<{ track: ApiTrack; moodId: string; name: string; accept: boolean }, ReviewPage<ReviewMoodItem>>({
    listKey: queryKeys.reviewMoods,
    run: ({ track, moodId, accept }) => (accept ? tracksApi.acceptMood(track.id, moodId) : tracksApi.dismissMood(track.id, moodId)),
    patch: (data, { track, moodId }) => withoutSuggestion(data, track.id, moodId),
    // The dashboard counts tracks with suggestions: lower it only when the track's last one goes.
    countKey: (_vars, before, after) => (before && after && after.total < before.total ? "moods" : null),
    success: ({ name, accept }) => (accept ? `“${name}” accepted` : `“${name}” dismissed`),
    failure: "Couldn’t save that decision.",
  });
  return (
    <Section
      id="moods"
      icon={Smile}
      title="Mood and activity suggestions"
      count={count}
      description="Guesses from audio analysis and rules that weren’t certain enough to count. Accepting or dismissing one sticks, even when tracks are re-classified."
    >
      {list.isPending ? (
        <ListSkeleton rows={2} />
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load the suggestions" onRetry={() => void list.refetch()} />
      ) : list.data.items.length === 0 ? (
        <Done text="No mood or activity suggestions waiting." />
      ) : (
        <ul className="grid gap-2" aria-label="Tracks with suggestions">
          {list.data.items.map((item) => (
            <li key={item.track.id} className="grid min-w-0 gap-2 rounded-xl border bg-background/40 p-3">
              <TrackLine track={item.track} />
              <ul className="flex flex-wrap gap-2" aria-label={`Suggestions for ${item.track.title}`}>
                {item.suggestions.map((s) => (
                  <li key={s.id} className="flex items-center gap-1 rounded-full border bg-card py-0.5 pl-3 pr-1 text-sm">
                    <span className="font-medium">{s.name}</span>
                    <span className="hidden text-xs text-muted-foreground sm:inline">
                      · {sourceName(s.source).toLowerCase()}, {confidenceLabel(s.confidence)}
                    </span>
                    <Button
                      size="xs"
                      variant="ghost"
                      className="text-success"
                      aria-label={`Accept ${s.name} for ${item.track.title}`}
                      onClick={() => decide.mutate({ track: item.track, moodId: s.id, name: s.name, accept: true })}
                    >
                      Accept
                    </Button>
                    <Button
                      size="xs"
                      variant="ghost"
                      aria-label={`Dismiss ${s.name} for ${item.track.title}`}
                      onClick={() => decide.mutate({ track: item.track, moodId: s.id, name: s.name, accept: false })}
                    >
                      Dismiss
                    </Button>
                  </li>
                ))}
              </ul>
            </li>
          ))}
        </ul>
      )}
      {list.data && list.data.total > list.data.items.length && (
        <p className="text-xs text-muted-foreground">
          Showing {list.data.items.length} of {list.data.total.toLocaleString()} tracks.
        </p>
      )}
    </Section>
  );
}

function DuplicatesReview() {
  const open = useQuery({ queryKey: [...queryKeys.duplicates("open"), "count"], queryFn: () => duplicatesApi.list({ status: "open", limit: 1 }) });
  const total = open.data?.total;
  return (
    <Section
      id="duplicates"
      icon={Copy}
      title="Duplicates"
      count={total}
      description="Exact copies, identical recordings and probable duplicates. Merge them or keep both on the duplicates page, where related versions are listed too."
    >
      {open.isError ? (
        <ErrorState error={open.error} title="Couldn’t load duplicates" onRetry={() => void open.refetch()} />
      ) : total === 0 ? (
        <Done text="No duplicates found." />
      ) : total !== undefined ? (
        <div>
          <Button asChild variant="outline" size="sm">
            <Link href="/library/duplicates">Review {total.toLocaleString()} duplicate group{total === 1 ? "" : "s"}</Link>
          </Button>
        </div>
      ) : null}
    </Section>
  );
}

export function ReviewDashboard() {
  const counts = useQuery({ queryKey: queryKeys.reviewCounts, queryFn: metadataApi.review });
  const { user } = useAuth();
  const canManage = hasPermission(user, "library.manage");
  const c = counts.data;
  return (
    <div className="grid min-w-0 gap-6 pt-4">
      <PageHeader
        title="Review"
        description="Things Sonara wasn’t sure enough about to decide on its own. Nothing here is required; your library works without it."
        className="pb-0"
      />
      {counts.isError ? (
        <ErrorState error={counts.error} title="Couldn’t load the review counts" onRetry={() => void counts.refetch()} />
      ) : (
        <p className="text-sm text-muted-foreground" aria-live="polite" data-testid="review-summary">
          {c ? (totalToReview(c) === 0 ? "Nothing to review right now." : `${totalToReview(c).toLocaleString()} item${totalToReview(c) === 1 ? "" : "s"} to review.`) : "Counting…"}
        </p>
      )}
      <EnrichmentReview count={c?.enrichment} />
      <GenreReview count={c?.genres} />
      <MoodReview count={c?.moods} />
      {canManage && <DuplicatesReview />}
      <Section
        id="languages"
        icon={Languages}
        title="Tracks without a language"
        count={c?.unknown_language}
        description="No language tag, MusicBrainz release language or clear writing system. Set languages in each track’s editor (instrumental tracks use “zxx”). There is no list of these tracks to browse."
      >
        {c && c.unknown_language === 0 && <Done text="Every track has a language." />}
      </Section>
    </div>
  );
}

"use client";

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, AudioLines, Check, ExternalLink, Info, Mic, Play, ScanSearch, Settings2, Trash2, X, XCircle } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";
import { toast } from "sonner";
import { PageHeader } from "@/components/layout/page-header";
import { useRefreshCatalog } from "@/components/metadata/use-metadata-actions";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { formatTileCount } from "@/lib/admin/admin";
import { recognitionApi, tracksApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { RecognitionCandidate, RecognitionFilter, RecognitionJob, RecognitionSummary } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { playTracks } from "@/lib/library/play";
import {
  RECOGNITION_TABS,
  approveResultText,
  attemptText,
  canDecide,
  candidateDetails,
  candidateLinkLabel,
  candidateMethodLabel,
  candidateSources,
  paidServiceState,
  paidUsageText,
  parseRecognitionTab,
  queueResultText,
  recognitionNotices,
  recognitionReasonLabel,
  recognitionStatusLabel,
  scorePercent,
  skippedTitles,
  sortedCandidates,
  tabCount,
  type RecognitionNotice,
} from "@/lib/library/recognition";
import { formatLabel, isPlayable } from "@/lib/library/track-mapping";
import { safeHttpsUrl } from "@/lib/library/listen";
import { useModuleNames } from "@/components/modules/use-extensions";
import { cn } from "@/lib/utils";

const PAGE = 25;
const POLL_MS = 5_000;

/** A failed decision explained: 409 (nothing to apply any more) and 422 (that suggestion is gone). */
function decisionError(error: unknown, fallback: string): string {
  if (isApiError(error) && error.status === 409) return "There’s nothing to apply for this track any more. The list has been refreshed.";
  if (isApiError(error) && error.status === 422) return "That suggestion is no longer available. The list has been refreshed.";
  return errorMessage(error, fallback);
}

function useRefreshRecognition() {
  const queryClient = useQueryClient();
  const refreshCatalog = useRefreshCatalog();
  return () => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.recognitionAll });
    void refreshCatalog();
  };
}

// --- summary --------------------------------------------------------------------------------------------------

function Tile({ label, value, detail, testId, children }: { label: string; value: number; detail?: ReactNode; testId?: string; children?: ReactNode }) {
  return (
    <div className="grid min-w-0 content-start gap-1 rounded-2xl border bg-card p-4" data-testid={testId}>
      <p className="text-xs font-medium text-muted-foreground">{label}</p>
      <p className="text-2xl font-semibold leading-tight tracking-tight" data-testid={testId ? `${testId}-value` : undefined}>
        {formatTileCount(value)}
      </p>
      {detail && <p className="text-xs text-muted-foreground text-pretty">{detail}</p>}
      {children}
    </div>
  );
}

function SummaryTiles({ summary, canManageLibrary }: { summary: RecognitionSummary; canManageLibrary: boolean }) {
  const jobs = summary.jobs;
  const fp = summary.fingerprints;
  return (
    <section aria-label="Summary" className="grid min-w-0 grid-cols-2 gap-3 md:grid-cols-4 2xl:grid-cols-5" data-testid="recognition-summary">
      <Tile label="Unidentified tracks" value={summary.unidentified} detail="No MusicBrainz id, and a title from the file name, a placeholder title or no artist." testId="recognition-unidentified" />
      <Tile label="Queued" value={jobs.queued ?? 0} detail="Waiting for the next recognition run." testId="recognition-queued" />
      <Tile label="Identified" value={jobs.applied ?? 0} detail="A suggestion was applied." testId="recognition-identified" />
      <Tile label="Needs review" value={summary.needs_review} detail="Suggestions waiting for you to decide." testId="recognition-needs-review" />
      <Tile label="Low confidence" value={jobs.review ?? 0} detail="Part of “Needs review”: not certain enough to apply on their own." testId="recognition-low-confidence" />
      <Tile label="Not found" value={jobs.no_match ?? 0} detail="No suggestion; tried again after 30 days." testId="recognition-not-found" />
      <Tile label="Failed" value={jobs.failed ?? 0} detail="The lookup couldn’t run; retried automatically." testId="recognition-failed" />
      <Tile label="Rejected" value={jobs.rejected ?? 0} detail="You turned the suggestions down; not retried." testId="recognition-rejected" />
      <Tile label="Potential duplicates" value={summary.potential_duplicates} detail="Exact copies, identical recordings and probable duplicates." testId="recognition-duplicates">
        {canManageLibrary && (
          <Link
            href="/library/duplicates"
            className="w-fit rounded-sm py-0.5 text-xs font-medium text-brand-text underline-offset-4 outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring"
          >
            Review duplicates
          </Link>
        )}
      </Tile>
      <Tile
        label="Fingerprint database"
        value={fp.total}
        detail={`${formatTileCount(fp.identified)} identified · ${formatTileCount(fp.orphaned)} without a file`}
        testId="recognition-fingerprints"
      />
    </section>
  );
}

const NOTICE_STYLES: Record<RecognitionNotice["tone"], { box: string; icon: typeof Info; iconClass: string }> = {
  error: { box: "border-destructive/40 bg-destructive/10", icon: XCircle, iconClass: "text-destructive" },
  warning: { box: "border-warning/40 bg-warning/10", icon: AlertTriangle, iconClass: "text-warning" },
  info: { box: "bg-card", icon: Info, iconClass: "text-muted-foreground" },
};

function Notices({ notices, canEditSettings, canAddKeys }: { notices: RecognitionNotice[]; canEditSettings: boolean; canAddKeys: boolean }) {
  if (notices.length === 0) return null;
  return (
    <ul className="grid gap-2" aria-label="Recognition status" data-testid="recognition-notices">
      {notices.map((n) => {
        const style = NOTICE_STYLES[n.tone];
        const Icon = style.icon;
        return (
          <li key={n.id} className={cn("flex items-start gap-3 rounded-xl border p-3 text-sm", style.box)} data-testid={`recognition-notice-${n.id}`}>
            <Icon className={cn("mt-0.5 size-4 shrink-0", style.iconClass)} aria-hidden />
            <div className="grid min-w-0 gap-0.5">
              <p className="font-medium">{n.title}</p>
              <p className="break-words text-muted-foreground text-pretty">{n.body}</p>
              {n.id === "disabled" && canEditSettings && (
                <Link href="/settings/recognition" className="w-fit rounded-sm py-0.5 text-xs font-medium text-brand-text underline-offset-4 hover:underline">
                  Open recognition settings
                </Link>
              )}
              {n.id === "acoustid" && canAddKeys && (
                <Link href="/settings/recognition#recognition-keys" className="w-fit rounded-sm py-0.5 text-xs font-medium text-brand-text underline-offset-4 hover:underline">
                  Add an AcoustID key
                </Link>
              )}
            </div>
          </li>
        );
      })}
    </ul>
  );
}

const SERVICE_DOT: Record<string, string> = { good: "bg-success", warning: "bg-warning", neutral: "bg-muted-foreground/50" };

/** AudD and ACRCloud: whether each is set up and on, today's paid requests, and whether "Identify a song" works. */
function PaidServices({ summary }: { summary: RecognitionSummary }) {
  const services = summary.services ?? [];
  if (services.length === 0) return null;
  const mic = summary.microphone;
  return (
    <section aria-labelledby="recognition-paid-title" className="grid min-w-0 gap-3 rounded-2xl border bg-card p-4" data-testid="recognition-paid">
      <div className="flex min-w-0 flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <h2 id="recognition-paid-title" className="text-sm font-semibold">
          Paid services
        </h2>
        <p className="text-xs text-muted-foreground tabular-nums" data-testid="recognition-paid-usage">
          {paidUsageText(summary.paid_used_today, summary.paid_daily_limit)}
        </p>
      </div>
      <p className="text-xs text-muted-foreground text-pretty">
        Optional, with your own keys. They get a 15-second clip only when your fingerprint database and AcoustID weren’t conclusive.
      </p>
      <ul className="grid gap-2 sm:grid-cols-2" aria-label="Paid recognition services">
        {services.map((s) => {
          const state = paidServiceState(s);
          return (
            <li key={s.id} className="grid min-w-0 content-start gap-0.5 rounded-xl border bg-background/40 px-3 py-2" data-testid={`recognition-service-${s.id}`}>
              <span className="text-sm font-medium">{s.name}</span>
              <span className="flex min-w-0 items-start gap-1.5 text-xs text-muted-foreground">
                <span className={cn("mt-1 size-1.5 shrink-0 rounded-full", SERVICE_DOT[state.tone])} aria-hidden />
                <span className="min-w-0 [overflow-wrap:anywhere]">{state.text}</span>
              </span>
            </li>
          );
        })}
      </ul>
      {mic && (
        <p className="flex items-start gap-2 text-xs text-muted-foreground" data-testid="recognition-microphone">
          <Mic className="mt-px size-3.5 shrink-0" aria-hidden />
          <span className="text-pretty">
            {mic.available ? `Identify a song (the microphone in the top bar) uses ${mic.services.join(" and ")}.` : `Identify a song: ${mic.reason ?? "not available."}`}
          </span>
        </p>
      )}
    </section>
  );
}

// --- jobs -----------------------------------------------------------------------------------------------------

/** Plays or opens the library track a candidate is the same recording as. */
function LibraryTrackActions({ trackId, title }: { trackId: string; title: string }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const withTrack = async (then: (track: Awaited<ReturnType<typeof tracksApi.get>>) => void) => {
    setBusy(true);
    try {
      then(await tracksApi.get(trackId));
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t find that track in your library."));
    } finally {
      setBusy(false);
    }
  };
  return (
    <span className="flex flex-wrap items-center gap-1">
      <Button size="xs" variant="ghost" disabled={busy} aria-label={`Play library copy of ${title}`} onClick={() => void withTrack((t) => playTracks([t], 0, { source: { kind: "library" } }))}>
        <Play aria-hidden /> Play library copy
      </Button>
      <Button
        size="xs"
        variant="ghost"
        disabled={busy}
        aria-label={`Show in library: ${title}`}
        onClick={() =>
          void withTrack((t) => {
            if (t.album) router.push(`/albums/${t.album.id}`);
            else if (t.artists[0]) router.push(`/artists/${t.artists[0].id}`);
            else toast.info("That track has no album or artist page.");
          })
        }
      >
        <ExternalLink aria-hidden /> Show in library
      </Button>
    </span>
  );
}

function CandidateRow({
  candidate,
  best,
  trackTitle,
  decidable,
  busy,
  pending,
  onApply,
}: {
  candidate: RecognitionCandidate;
  best: boolean;
  trackTitle: string;
  decidable: boolean;
  busy: boolean;
  pending: boolean;
  onApply: () => void;
}) {
  const title = candidate.title ?? "Unknown title";
  const details = candidateDetails(candidate);
  const method = candidateMethodLabel(candidate);
  const modules = useModuleNames();
  const linkLabel = candidateLinkLabel(candidate);
  const link = linkLabel ? safeHttpsUrl(candidate.link) : null;
  return (
    <li className={cn("grid min-w-0 gap-1.5 rounded-xl border bg-background/40 p-3", best && "border-brand/40")} data-testid="recognition-candidate">
      <div className="flex min-w-0 flex-wrap items-start gap-x-3 gap-y-1">
        <div className="grid min-w-0 flex-1 basis-48 gap-0.5">
          <p className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 text-sm">
            <span className="break-words font-medium">{title}</span>
            {best && <span className="rounded-full border border-brand/40 bg-brand/10 px-1.5 py-px text-[0.65rem] font-medium text-brand-text">Best match</span>}
          </p>
          {details && <p className="break-words text-xs text-muted-foreground">{details}</p>}
        </div>
        <span className="font-mono text-sm font-medium tabular-nums" aria-label={`${scorePercent(candidate.score)} match`}>
          {scorePercent(candidate.score)}
        </span>
      </div>
      <ul className="flex flex-wrap items-center gap-1" aria-label="Found by">
        {candidateSources(candidate, modules).map((label) => (
          <li key={label} className="rounded-md border px-1.5 py-px text-[0.65rem] text-muted-foreground">
            {label}
          </li>
        ))}
        {method && <li className="rounded-md border px-1.5 py-px text-[0.65rem] text-muted-foreground">{method}</li>}
      </ul>
      {link && (
        <p>
          <a
            href={link}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1 rounded-sm text-xs font-medium text-brand-text underline-offset-4 outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring"
          >
            {linkLabel} <ExternalLink className="size-3" aria-hidden />
          </a>
        </p>
      )}
      {candidate.track_id && (
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <p className="text-xs text-muted-foreground">Same recording as a track in your library.</p>
          <LibraryTrackActions trackId={candidate.track_id} title={title} />
        </div>
      )}
      {decidable && (
        <div>
          <Button size="sm" variant={best ? "default" : "outline"} onClick={onApply} disabled={busy} aria-label={`Apply “${title}” to ${trackTitle}`}>
            <Check aria-hidden /> {pending ? "Applying…" : "Apply"}
          </Button>
        </div>
      )}
    </li>
  );
}

function JobRow({
  job,
  selectable,
  selected,
  skipped,
  onSelect,
}: {
  job: RecognitionJob;
  selectable: boolean;
  selected: boolean;
  /** Left out of the last bulk approval. */
  skipped: boolean;
  onSelect: (checked: boolean) => void;
}) {
  const refresh = useRefreshRecognition();
  const track = job.track;
  const title = track?.title ?? "A track that’s no longer in the library";
  const decidable = canDecide(job);
  const apply = useMutation({
    mutationFn: (candidate?: string) => recognitionApi.apply(job.id, candidate),
    onSuccess: (result) => toast.success(`Applied to “${result.track?.title ?? title}”. MusicBrainz fills in the rest shortly; locked fields stay as they are.`),
    onError: (error) => toast.error(decisionError(error, "Couldn’t apply that suggestion.")),
    onSettled: refresh,
  });
  const reject = useMutation({
    mutationFn: () => recognitionApi.reject(job.id),
    onSuccess: () => toast.success(`Left “${title}” as it is. It won’t be looked up automatically again.`),
    onError: (error) => toast.error(decisionError(error, "Couldn’t save that.")),
    onSettled: refresh,
  });
  const remove = useMutation({
    mutationFn: () => recognitionApi.remove(job.id),
    onSuccess: () => toast.success(`Removed “${title}” from the list. It comes back only while the track is still unidentified, or when you queue it again.`),
    onError: (error) => toast.error(errorMessage(error, "Couldn’t remove it from the list.")),
    onSettled: refresh,
  });
  const busy = apply.isPending || reject.isPending || remove.isPending;
  const candidates = sortedCandidates(job.candidates);
  const attempts = attemptText(job);
  const playable = track ? isPlayable(track) : false;
  return (
    <li className={cn("grid min-w-0 gap-3 rounded-2xl border bg-card p-4", skipped && "border-warning/60")} data-testid="recognition-job">
      {skipped && (
        <p className="flex items-start gap-2 rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-xs" data-testid="recognition-skipped">
          <AlertTriangle className="mt-px size-3.5 shrink-0 text-warning" aria-hidden />
          Not approved: it was already decided, or there was nothing to apply.
        </p>
      )}
      <div className="flex min-w-0 items-start gap-3">
        {selectable && (
          <Checkbox
            checked={selected}
            onCheckedChange={(v) => onSelect(v === true)}
            aria-label={`Select ${title}`}
            className="mt-2"
            disabled={!decidable}
          />
        )}
        <Button
          size="icon"
          variant="outline"
          className="shrink-0 rounded-full"
          disabled={!track || !playable}
          aria-label={`Play ${title}`}
          title={!track ? "This track is no longer in the library" : !playable ? "This track can’t be played" : undefined}
          onClick={() => track && playTracks([track], 0, { source: { kind: "library" } })}
        >
          <Play aria-hidden />
        </Button>
        <div className="grid min-w-0 flex-1 gap-1">
          <p className="break-words text-sm font-medium">{title}</p>
          {track && (
            <p className="break-words text-xs text-muted-foreground">
              {[track.artists.map((a) => a.name).join(", ") || "No artist", track.album?.title, formatLabel(track.format)].filter(Boolean).join(" · ")}
            </p>
          )}
          <ul className="flex flex-wrap items-center gap-1 text-[0.7rem]" aria-label="About this lookup">
            <li className="rounded-full border px-2 py-px font-medium">{recognitionReasonLabel(job.reason)}</li>
            <li className="rounded-full border px-2 py-px text-muted-foreground">{recognitionStatusLabel(job.status)}</li>
            {job.best_score !== null && <li className="rounded-full border px-2 py-px text-muted-foreground">Best {scorePercent(job.best_score)}</li>}
            {attempts && <li className="px-1 text-muted-foreground">{attempts}</li>}
          </ul>
        </div>
      </div>
      {job.error && (
        <p className="break-words rounded-lg border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs" data-testid="recognition-error">
          {job.error}
        </p>
      )}
      {candidates.length > 0 && (
        <ul className="grid gap-2" aria-label={`Suggestions for ${title}`}>
          {candidates.map((c, i) => (
            <CandidateRow
              key={c.key}
              candidate={c}
              best={i === 0}
              trackTitle={title}
              decidable={decidable}
              busy={busy}
              pending={apply.isPending && apply.variables === c.key}
              onApply={() => apply.mutate(c.key)}
            />
          ))}
        </ul>
      )}
      <div className="flex flex-wrap gap-1">
        {decidable && (
          <Button size="sm" variant="ghost" className="text-muted-foreground" onClick={() => reject.mutate()} disabled={busy} aria-label={`None of these suggestions are right for ${title}`}>
            <X aria-hidden /> {reject.isPending ? "Saving…" : "None of these"}
          </Button>
        )}
        <Button
          size="sm"
          variant="ghost"
          className="text-muted-foreground"
          onClick={() => remove.mutate()}
          disabled={busy}
          aria-label={`Remove ${title} from this list`}
          title="Forget this lookup. It comes back only while the track is still unidentified, or when queued again."
        >
          <Trash2 aria-hidden /> {remove.isPending ? "Removing…" : "Remove"}
        </Button>
      </div>
    </li>
  );
}

function JobList({ tab, polling }: { tab: RecognitionFilter; polling: boolean }) {
  const refresh = useRefreshRecognition();
  const [page, setPage] = useState(0);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [skippedIds, setSkippedIds] = useState<Set<string>>(new Set());
  const list = useQuery({
    queryKey: [...queryKeys.recognitionJobs(tab), page],
    queryFn: () => recognitionApi.list({ status: tab, limit: PAGE, offset: page * PAGE }),
    placeholderData: keepPreviousData,
    refetchInterval: polling ? POLL_MS : false,
  });
  const approve = useMutation({
    mutationFn: (ids: string[]) => recognitionApi.approve(ids.slice(0, 200)),
    onSuccess: (result) => {
      const skipped = result.skipped_ids ?? [];
      const names = skippedTitles(skipped, list.data?.items ?? []);
      toast.success(approveResultText(result), { description: names ? `Not approved: ${names}.` : undefined, duration: 10_000 });
      setSkippedIds(new Set(skipped));
      setSelected(new Set());
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t approve those matches.")),
    onSettled: refresh,
  });
  const info = RECOGNITION_TABS.find((t) => t.value === tab)!;
  const items = list.data?.items ?? [];
  const total = list.data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / PAGE));
  // Decisions shrink the list: step back when this page has emptied.
  const loadedTotal = list.data?.total;
  useEffect(() => {
    if (loadedTotal !== undefined && page > 0 && page * PAGE >= loadedTotal) queueMicrotask(() => setPage(Math.max(0, Math.ceil(loadedTotal / PAGE) - 1)));
  }, [loadedTotal, page]);
  const selectable = tab === "needs_review";
  const decidable = items.filter(canDecide);
  // Selections only count for jobs on this page that can still be decided.
  const chosen = decidable.filter((j) => selected.has(j.id)).map((j) => j.id);
  const allChosen = decidable.length > 0 && chosen.length === decidable.length;

  if (list.isPending) return <ListSkeleton rows={3} />;
  if (list.isError) return <ErrorState error={list.error} title="Couldn’t load recognition results" onRetry={() => void list.refetch()} />;
  if (items.length === 0 && page === 0) return <EmptyState icon={AudioLines} title={`${info.label}: nothing here`} description={info.empty} />;

  return (
    <div className="grid min-w-0 gap-3">
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-2">
        {selectable && decidable.length > 0 && (
          <label className="flex items-center gap-2 text-sm">
            <Checkbox
              checked={allChosen ? true : chosen.length > 0 ? "indeterminate" : false}
              onCheckedChange={(v) => setSelected(v === true ? new Set(decidable.map((j) => j.id)) : new Set())}
              aria-label="Select every track on this page"
            />
            <span>Select all on this page</span>
          </label>
        )}
        <p className="text-sm text-muted-foreground" aria-live="polite">
          {total.toLocaleString()} track{total === 1 ? "" : "s"}
          {selectable && chosen.length > 0 && ` · ${chosen.length} selected`}
        </p>
        {selectable && (
          <Button size="sm" className="ml-auto" disabled={chosen.length === 0 || approve.isPending} onClick={() => approve.mutate(chosen)} data-testid="recognition-approve">
            <Check aria-hidden /> {approve.isPending ? "Approving…" : chosen.length > 0 ? `Approve best match (${chosen.length})` : "Approve best match"}
          </Button>
        )}
      </div>
      <ul className="grid gap-3" aria-label={`${info.label} tracks`} data-testid="recognition-jobs">
        {items.map((job) => (
          <JobRow
            key={job.id}
            job={job}
            selectable={selectable}
            selected={selected.has(job.id)}
            skipped={skippedIds.has(job.id)}
            onSelect={(checked) =>
              setSelected((current) => {
                const next = new Set(current);
                if (checked) next.add(job.id);
                else next.delete(job.id);
                return next;
              })
            }
          />
        ))}
      </ul>
      {pages > 1 && (
        <nav className="flex flex-wrap items-center gap-2" aria-label="Pages">
          <Button size="sm" variant="outline" disabled={page === 0} onClick={() => {
              setPage((p) => p - 1);
              setSelected(new Set());
            }}>
            Previous
          </Button>
          <span className="text-sm text-muted-foreground">
            Page {page + 1} of {pages}
          </span>
          <Button size="sm" variant="outline" disabled={page + 1 >= pages} onClick={() => {
              setPage((p) => p + 1);
              setSelected(new Set());
            }}>
            Next
          </Button>
        </nav>
      )}
    </div>
  );
}

// --- page -----------------------------------------------------------------------------------------------------

export function RecognitionDashboard() {
  const params = useSearchParams();
  const router = useRouter();
  const user = useCurrentUser();
  const refresh = useRefreshRecognition();
  const tab = parseRecognitionTab(params.get("tab"));
  const summary = useQuery({
    queryKey: queryKeys.recognitionSummary,
    queryFn: recognitionApi.summary,
    refetchInterval: (q) => ((q.state.data?.jobs.queued ?? 0) > 0 ? POLL_MS : 30_000),
  });
  const queue = useMutation({
    mutationFn: () => recognitionApi.queue({ all_unidentified: true }),
    onSuccess: ({ queued }) => toast.success(queueResultText(queued), { duration: 8_000 }),
    onError: (error) => toast.error(errorMessage(error, "Couldn’t queue the unidentified tracks.")),
    onSettled: refresh,
  });
  const polling = (summary.data?.jobs.queued ?? 0) > 0;
  const notices = summary.data ? recognitionNotices(summary.data) : [];
  return (
    <div className="grid min-w-0 gap-5 pt-4">
      <PageHeader
        title="Recognition"
        description="Finds out what untagged or unnamed music is by its sound. Sonara compares fingerprints with the music it already knows first, then asks AcoustID, AudD or ACRCloud when they’re set up."
        className="pb-0"
        actions={
          <>
            <Button asChild variant="ghost">
              <Link href="/settings/recognition">
                <Settings2 aria-hidden /> Settings
              </Link>
            </Button>
            <Button onClick={() => queue.mutate()} disabled={queue.isPending} data-testid="recognition-queue">
              <ScanSearch aria-hidden /> {queue.isPending ? "Queueing…" : "Recognize all unidentified"}
            </Button>
          </>
        }
      />
      {summary.isPending ? (
        <Skeleton className="h-48" />
      ) : summary.isError ? (
        <ErrorState error={summary.error} title="Couldn’t load the recognition summary" onRetry={() => void summary.refetch()} />
      ) : (
        <>
          <Notices notices={notices} canEditSettings={hasPermission(user, "metadata.edit")} canAddKeys={hasPermission(user, "system.manage")} />
          <SummaryTiles summary={summary.data} canManageLibrary={hasPermission(user, "library.manage")} />
          <PaidServices summary={summary.data} />
          {polling && (
            <p className="text-sm text-muted-foreground" role="status">
              Recognizing {formatTileCount(summary.data.jobs.queued ?? 0)} track{summary.data.jobs.queued === 1 ? "" : "s"} in the background. This page updates on its own.
            </p>
          )}
        </>
      )}
      <Tabs value={tab} onValueChange={(v) => router.replace(v === "needs_review" ? "/library/recognition" : `/library/recognition?tab=${v}`, { scroll: false })} className="min-w-0 gap-4">
        <TabsList aria-label="Recognition results" className="scrollbar-thin h-9 w-full justify-start overflow-x-auto overflow-y-hidden sm:w-fit" data-testid="recognition-tabs">
          {RECOGNITION_TABS.map((t) => {
            const n = tabCount(summary.data, t.value);
            return (
              <TabsTrigger key={t.value} value={t.value} className="flex-none">
                {t.label}
                {n !== undefined && ` (${n.toLocaleString()})`}
              </TabsTrigger>
            );
          })}
        </TabsList>
        {/* A panel per tab (only the active one renders its list), so every trigger points at a real panel. */}
        {RECOGNITION_TABS.map((t) => (
          <TabsContent key={t.value} value={t.value} className="min-w-0">
            <JobList tab={t.value} polling={polling} />
          </TabsContent>
        ))}
      </Tabs>
    </div>
  );
}

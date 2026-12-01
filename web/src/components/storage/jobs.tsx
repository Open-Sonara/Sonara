"use client";

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, ArrowRight, Clock, CopyPlus, FolderSync, Loader2, Pause, Play, Plus, RotateCcw, X } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { LoadMore } from "@/components/library/cards";
import { PageIntro, SettingsSection } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Progress } from "@/components/ui/progress";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { ToneBadge } from "@/components/ui/tone-badge";
import { libraryApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import { storageApi, storageKeys } from "@/lib/storage/api";
import { EMPTY_TREE, describeConditions, serializeConditions, validateConditions } from "@/lib/storage/conditions";
import {
  ACTION_LABELS,
  ITEM_STATE_FILTERS,
  ITEM_STATE_LABELS,
  JOB_STATE_FILTERS,
  MEDIA_CHOICES,
  TRIGGER_LABELS,
  actionConfirm,
  canStart,
  costText,
  destinationVerdict,
  durationText,
  formatJobProgress,
  isBusyState,
  isFinishedState,
  isWaitingNote,
  itemSource,
  itemStateTone,
  jobActions,
  jobHref,
  jobPercent,
  jobPollInterval,
  jobTitle,
  listPollInterval,
  mediaChoice,
  mediaFor,
  selectionComplete,
  selectionSummary,
  startBlocker,
  type JobAction,
  type JobKind,
} from "@/lib/storage/jobs";
import { ROLE_INFO } from "@/lib/storage/rules";
import type { ConditionNode, JobEstimate, JobItem, JobItemState, JobState, MigrationJob, ReplicaRole, ReplicationJob, Selection } from "@/lib/storage/types";
import { formatBytes, formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { cn } from "@/lib/utils";
import { ConditionEditor } from "./condition-editor";
import { SelectionPicker } from "./selection-picker";
import { BackToStorage, ChoiceCards, DeleteSourceWarning, JobStateBadge, TierBadge, locationLabel, useStorageLocations, writableLocations } from "./storage-common";

type AnyJob = MigrationJob | ReplicationJob;

interface KindInfo {
  base: string;
  title: string;
  description: string;
  noun: string;
  newLabel: string;
  empty: string;
}

export const JOB_KINDS: Record<JobKind, KindInfo> = {
  migration: {
    base: "/settings/storage/migrations",
    title: "Migrations",
    description: "Move files to another storage location. Each file keeps its place in playlists, likes and listening history.",
    noun: "migration",
    newLabel: "New migration",
    empty: "Move tracks, albums, artists, playlists or whole library folders to another location, or let a routing rule do it on a schedule.",
  },
  replication: {
    base: "/settings/storage/replications",
    title: "Replication",
    description: "Keep extra copies of files on other storage locations, for failover or as backups. Copies never show up as separate songs.",
    noun: "replication",
    newLabel: "New replication",
    empty: "Copy tracks, albums, artists, playlists or whole library folders to another location, or let a routing rule do it after each import.",
  },
};

const jobApi = {
  list: (kind: JobKind, state: JobState | undefined, cursor: string | null): Promise<{ items: AnyJob[]; next_cursor: string | null }> =>
    kind === "migration" ? storageApi.migrations({ state, cursor }) : storageApi.replications({ state, cursor }),
  get: (kind: JobKind, id: string): Promise<AnyJob> => (kind === "migration" ? storageApi.migration(id) : storageApi.replication(id)),
  items: (kind: JobKind, id: string, state: JobItemState | undefined, cursor: string | null) =>
    kind === "migration" ? storageApi.migrationItems(id, { state, cursor }) : storageApi.replicationItems(id, { state, cursor }),
  action: (kind: JobKind, id: string, action: JobAction): Promise<AnyJob> =>
    kind === "migration" ? storageApi.migrationAction(id, action) : storageApi.replicationAction(id, action as Exclude<JobAction, "rollback">),
};

const listKey = (kind: JobKind, state: string) => (kind === "migration" ? storageKeys.migrations(state) : storageKeys.replications(state));
const listPrefix = (kind: JobKind) => ["storage", kind === "migration" ? "migrations" : "replications"] as const;
const jobKey = (kind: JobKind, id: string) => (kind === "migration" ? storageKeys.migration(id) : storageKeys.replication(id));
const itemsKey = (kind: JobKind, id: string, state: string) => (kind === "migration" ? storageKeys.migrationItems(id, state) : storageKeys.replicationItems(id, state));

function JobProgress({ job, label }: { job: AnyJob; label: string }) {
  const percent = jobPercent(job);
  return (
    <div className="grid gap-1.5">
      <Progress value={percent ?? 0} aria-label={label} aria-valuetext={percent === null ? "Not started" : `${percent}%`} className="h-1.5" />
      <p className="text-xs text-muted-foreground tabular-nums" data-testid="job-progress">
        {percent !== null && `${percent}% · `}
        {formatJobProgress(job)}
      </p>
    </div>
  );
}

// --- history ------------------------------------------------------------------------------------------------------

export function JobListPage({ kind }: { kind: JobKind }) {
  const info = JOB_KINDS[kind];
  const [filter, setFilter] = useState<"all" | JobState>("all");
  const jobs = useInfiniteQuery({
    queryKey: listKey(kind, filter),
    queryFn: ({ pageParam }) => jobApi.list(kind, filter === "all" ? undefined : filter, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    refetchInterval: (q) => listPollInterval(q.state.data?.pages.flatMap((p) => p.items)),
  });
  const items = jobs.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <div className="grid min-w-0 gap-6">
      <BackToStorage />
      <PageIntro
        title={info.title}
        description={info.description}
        actions={
          <Button asChild>
            <Link href={`${info.base}/new`}>
              <Plus aria-hidden /> {info.newLabel}
            </Link>
          </Button>
        }
      />
      <SettingsSection
        title="History"
        description={kind === "migration" ? "Newest first. A file’s source is removed only after its new copy is verified, and only when the migration was set to do so." : "Newest first."}
      >
        <SelectField
          aria-label="Show jobs in this state"
          className="w-full sm:w-56"
          value={filter}
          onValueChange={setFilter}
          options={JOB_STATE_FILTERS.map((f) => ({ value: f.value, label: f.label }))}
        />
        {jobs.isPending ? (
          <ListSkeleton rows={3} />
        ) : jobs.isError ? (
          <ErrorState error={jobs.error} title={`Couldn’t load the ${info.noun}s`} onRetry={() => void jobs.refetch()} />
        ) : items.length === 0 ? (
          <EmptyState
            icon={kind === "migration" ? FolderSync : CopyPlus}
            title={filter === "all" ? `No ${info.noun}s yet` : `No ${info.noun}s in this state`}
            description={filter === "all" ? info.empty : "Choose another state, or All."}
          />
        ) : (
          <>
            <ul className="grid gap-2" aria-label={info.title} data-testid="job-list">
              {items.map((job) => (
                <li key={job.id} className="grid min-w-0 gap-2 rounded-xl border bg-background/40 p-3" data-testid="job-row">
                  <div className="flex min-w-0 flex-wrap items-center gap-2">
                    <JobStateBadge state={job.state} />
                    <Link href={jobHref(kind, job.id)} className="min-w-0 truncate text-sm font-medium underline-offset-4 outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
                      {jobTitle(kind, job)}
                    </Link>
                  </div>
                  <p className="flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-1 text-xs text-muted-foreground">
                    <span>{selectionSummary(job.selection)}</span>
                    <ArrowRight className="size-3" role="img" aria-label="to" />
                    <span>{job.destination?.name ?? "a removed location"}</span>
                    {job.destination && <TierBadge tier={job.destination.tier} />}
                    <span>· {TRIGGER_LABELS[job.trigger] ?? job.trigger}</span>
                    <span title={formatDateTime(job.created_at)}>· created {formatRelativeTime(job.created_at)}</span>
                    {job.finished_at && <span title={formatDateTime(job.finished_at)}>· finished {formatRelativeTime(job.finished_at)}</span>}
                  </p>
                  {(job.started_at || isBusyState(job.state)) && job.state !== "estimating" && <JobProgress job={job} label={`Progress of ${jobTitle(kind, job)}`} />}
                </li>
              ))}
            </ul>
            <LoadMore hasMore={Boolean(jobs.hasNextPage)} loading={jobs.isFetchingNextPage} onLoad={() => void jobs.fetchNextPage()} label={`Load older ${info.noun}s`} />
          </>
        )}
      </SettingsSection>
    </div>
  );
}

// --- detail -------------------------------------------------------------------------------------------------------

const ACTION_ICONS: Record<JobAction, typeof Play> = { start: Play, pause: Pause, resume: Play, cancel: X, rollback: RotateCcw };

export function JobDetailPage({ kind, id }: { kind: JobKind; id: string }) {
  const info = JOB_KINDS[kind];
  const queryClient = useQueryClient();
  const [confirming, setConfirming] = useState<JobAction | null>(null);
  const job = useQuery({
    queryKey: jobKey(kind, id),
    queryFn: () => jobApi.get(kind, id),
    refetchInterval: (q) => jobPollInterval(q.state.data?.state),
  });
  const act = useMutation({
    mutationFn: (action: JobAction) => jobApi.action(kind, id, action),
    onSuccess: (next, action) => {
      queryClient.setQueryData(jobKey(kind, id), next);
      void queryClient.invalidateQueries({ queryKey: listPrefix(kind) });
      void queryClient.invalidateQueries({ queryKey: ["storage", kind, id, "items"] });
      const done: Record<JobAction, string> = { start: "Started", pause: "Pausing after the file in progress", resume: "Resumed", cancel: "Cancelled", rollback: "Rolling back" };
      toast.success(done[action]);
    },
    onError: (e, action) => toast.error(errorMessage(e, `Couldn’t ${ACTION_LABELS[action].toLowerCase()} the ${info.noun}.`)),
  });

  if (job.isPending) return <Skeleton className="mt-2 h-64" />;
  if (job.isError) {
    return (
      <div className="grid gap-4">
        <BackToStorage href={info.base} label={info.title} />
        <ErrorState error={job.error} title={`Couldn’t load this ${info.noun}`} onRetry={() => void job.refetch()} />
      </div>
    );
  }
  const j = job.data;
  const actions = jobActions(kind, j);
  const blocker = startBlocker(j);
  const deleteSource = kind === "migration" && (j as MigrationJob).delete_source;
  const confirm = confirming ? actionConfirm(kind, confirming, { items_done: j.items_done, delete_source: deleteSource }) : null;

  return (
    <div className="grid min-w-0 gap-6" data-testid="job-detail">
      <BackToStorage href={info.base} label={info.title} />
      <div className="grid gap-2">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <h2 className="min-w-0 text-lg font-semibold tracking-tight break-words">{jobTitle(kind, j)}</h2>
          <JobStateBadge state={j.state} />
        </div>
        <p className="flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-1 text-sm text-muted-foreground">
          <span>{selectionSummary(j.selection)}</span>
          <ArrowRight className="size-3.5" role="img" aria-label="to" />
          <span>{j.destination?.name ?? "a removed location"}</span>
          {j.destination && <TierBadge tier={j.destination.tier} />}
          {kind === "replication" && <span>· {ROLE_INFO[(j as ReplicationJob).role]?.label ?? (j as ReplicationJob).role}</span>}
          <span>· {TRIGGER_LABELS[j.trigger] ?? j.trigger}</span>
          {j.rule && <span>({j.rule.name})</span>}
          {j.created_by && <span>· by {j.created_by.display_name}</span>}
        </p>
        <p className="max-w-2xl text-sm text-muted-foreground text-pretty">
          {kind === "replication"
            ? "Copies are added and verified; the originals stay where they are."
            : deleteSource
              ? "Each file’s source is deleted only after its new copy is verified, because this migration was set to delete the source. Files on read-only locations are never deleted."
              : "Each file switches to its new copy once that copy is verified. The old copies stay where they are, so nothing is deleted and you can roll back."}
        </p>
      </div>

      {actions.length > 0 && (
        <div className="flex flex-wrap items-center gap-2" role="group" aria-label={`${info.noun[0].toUpperCase()}${info.noun.slice(1)} actions`}>
          {actions.map((a) => {
            const Icon = ACTION_ICONS[a];
            const disabled = act.isPending || (a === "start" && !canStart(j));
            return (
              <Button
                key={a}
                variant={a === "start" || a === "resume" ? "default" : "outline"}
                className={cn(a === "cancel" && "text-destructive hover:text-destructive")}
                disabled={disabled}
                onClick={() => (actionConfirm(kind, a, { items_done: j.items_done, delete_source: deleteSource }) ? setConfirming(a) : act.mutate(a))}
              >
                <Icon aria-hidden /> {a === "start" && j.state === "scheduled" ? "Start now" : ACTION_LABELS[a]}
              </Button>
            );
          })}
          {blocker && <p className="text-sm text-muted-foreground">{blocker}</p>}
        </div>
      )}
      {j.state === "scheduled" && j.schedule_at && <p className="text-sm">Starts by itself {formatDateTime(j.schedule_at)}.</p>}
      {j.state === "pausing" && <p className="text-sm text-muted-foreground">Pausing after the file in progress…</p>}

      {j.state === "estimating" && !j.estimate ? (
        <SettingsSection title="Estimate">
          <p className="flex items-center gap-2 text-sm text-muted-foreground" role="status" aria-live="polite">
            <Loader2 className="size-4 animate-spin motion-reduce:animate-none" aria-hidden /> Counting the files and checking the destination…
          </p>
        </SettingsSection>
      ) : j.estimate && !isFinishedState(j.state) && !j.started_at ? (
        <SettingsSection title="Estimate" description="What starting it would do. Nothing is copied until you start it.">
          <EstimateView estimate={j.estimate} kind={kind} />
        </SettingsSection>
      ) : null}

      {(j.started_at || isBusyState(j.state) || isFinishedState(j.state)) && j.state !== "estimating" && (
        <SettingsSection title="Progress">
          <div aria-live="polite" className="grid gap-3">
            <JobProgress job={j} label="Progress" />
            <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1 text-sm">
              {j.started_at && (
                <>
                  <dt className="text-muted-foreground">Started</dt>
                  <dd>{formatDateTime(j.started_at)}</dd>
                </>
              )}
              {j.finished_at && (
                <>
                  <dt className="text-muted-foreground">Finished</dt>
                  <dd>{formatDateTime(j.finished_at)}</dd>
                </>
              )}
              <dt className="text-muted-foreground">Check by</dt>
              <dd>{j.verify === "size" ? "Size" : "Checksum"}</dd>
            </dl>
            {j.error &&
              (isWaitingNote(j.error) ? (
                <p className="flex items-start gap-2 rounded-lg border bg-muted/30 p-3 text-sm" role="status" data-testid="job-waiting">
                  <Clock className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />
                  <span>
                    {j.error}{" "}
                    <Link href="/settings/storage/transfers" className="underline underline-offset-4">
                      Background transfers
                    </Link>
                  </span>
                </p>
              ) : (
                <p className="flex items-start gap-2 rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-sm" role="alert">
                  <AlertTriangle className="mt-0.5 size-4 shrink-0 text-destructive" aria-hidden />
                  {j.error}
                </p>
              ))}
          </div>
          {j.estimate && (
            <details className="rounded-lg border px-3 py-2 text-sm">
              <summary className="cursor-pointer text-muted-foreground">Estimate</summary>
              <div className="pt-3">
                <EstimateView estimate={j.estimate} kind={kind} />
              </div>
            </details>
          )}
        </SettingsSection>
      )}

      {j.state !== "estimating" && <JobItems kind={kind} job={j} />}

      <ConfirmDialog
        open={confirm !== null}
        onOpenChange={(o) => !o && setConfirming(null)}
        title={confirm?.title ?? ""}
        description={confirm?.description ?? ""}
        confirmLabel={confirm?.confirmLabel ?? "Continue"}
        destructive={confirm?.destructive}
        onConfirm={async () => {
          if (confirming) await act.mutateAsync(confirming);
        }}
      />
    </div>
  );
}

export function EstimateView({ estimate, kind }: { estimate: JobEstimate; kind: JobKind }) {
  const verdict = destinationVerdict(estimate);
  return (
    <div className="grid min-w-0 gap-4" data-testid="job-estimate">
      <dl className="grid grid-cols-2 gap-3 sm:grid-cols-3">
        <div className="rounded-xl border p-3">
          <dt className="text-xs text-muted-foreground">Files</dt>
          <dd className="text-lg font-semibold tabular-nums">{estimate.items.toLocaleString("en-US")}</dd>
        </div>
        <div className="rounded-xl border p-3">
          <dt className="text-xs text-muted-foreground">Size</dt>
          <dd className="text-lg font-semibold tabular-nums">{formatBytes(estimate.bytes)}</dd>
        </div>
        <div className="rounded-xl border p-3">
          <dt className="text-xs text-muted-foreground">Already there</dt>
          <dd className="text-lg font-semibold tabular-nums">{(estimate.already_there + (estimate.identical ?? 0)).toLocaleString("en-US")}</dd>
        </div>
      </dl>
      {(estimate.identical ?? 0) > 0 && (
        <p className="text-sm text-muted-foreground">
          {estimate.identical?.toLocaleString("en-US")} {estimate.identical === 1 ? "file has" : "files have"} the same content as a file already there (verified), so {estimate.identical === 1 ? "it isn’t" : "they aren’t"} copied again.
        </p>
      )}
      {estimate.media && (estimate.media.video > 0 || estimate.media.variant > 0) && (
        <p className="text-sm text-muted-foreground" data-testid="estimate-media">
          {[
            estimate.media.audio > 0 ? `${estimate.media.audio.toLocaleString("en-US")} audio` : null,
            estimate.media.video > 0 ? `${estimate.media.video.toLocaleString("en-US")} music ${estimate.media.video === 1 ? "video" : "videos"}` : null,
            estimate.media.variant > 0 ? `${estimate.media.variant.toLocaleString("en-US")} streaming ${estimate.media.variant === 1 ? "variant" : "variants"}` : null,
          ]
            .filter(Boolean)
            .join(" · ")}
        </p>
      )}
      {estimate.items > 0 && "duration_s" in estimate && (
        <dl className="grid grid-cols-1 gap-x-4 gap-y-1 rounded-lg border bg-muted/30 p-3 text-sm sm:grid-cols-[auto_minmax(0,1fr)]" data-testid="estimate-cost">
          <dt className="font-medium">Time</dt>
          <dd>{durationText(estimate)}</dd>
          <dt className="font-medium">Estimated cost</dt>
          <dd>
            {estimate.cost ? (
              <>
                {costText(estimate.cost)} <span className="text-muted-foreground">{estimate.cost.notice}</span>
                {estimate.cost.notes.map((n) => (
                  <span key={n} className="block text-muted-foreground">
                    {n}
                  </span>
                ))}
              </>
            ) : (
              <span className="text-muted-foreground">No prices are set for the destination, so there’s no cost estimate.</span>
            )}
          </dd>
        </dl>
      )}
      {estimate.more && <p className="text-sm text-muted-foreground">This run takes the rule’s first 10,000 files; the next batch starts as soon as it finishes.</p>}
      <p className={cn("flex items-start gap-2 rounded-lg border p-3 text-sm", verdict.ok ? "bg-muted/30" : "border-destructive/40 bg-destructive/5")} data-testid="estimate-destination">
        {!verdict.ok && <AlertTriangle className="mt-0.5 size-4 shrink-0 text-destructive" aria-hidden />}
        <span>
          <span className="font-medium">Destination: </span>
          {verdict.text}
        </span>
      </p>
      {estimate.by_source.length > 0 && (
        <div className="grid gap-1.5">
          <p className="text-sm font-medium">From</p>
          <ul className="grid gap-1 text-sm">
            {estimate.by_source.map((s) => (
              <li key={s.location.id ?? "videos-folder"} className="flex min-w-0 flex-wrap justify-between gap-2 rounded-lg bg-muted/30 px-3 py-1.5">
                <span className="min-w-0 truncate">{s.location.name}</span>
                <span className="text-muted-foreground tabular-nums">
                  {s.items.toLocaleString("en-US")} {s.items === 1 ? "file" : "files"} · {formatBytes(s.bytes)}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {estimate.problems.length > 0 && (
        <div className="grid gap-1.5 rounded-lg border border-warning/40 bg-warning/10 p-3">
          <p className="text-sm font-medium">Problems</p>
          <ul className="grid list-disc gap-1 pl-5 text-sm">
            {estimate.problems.map((p) => (
              <li key={p}>{p}</li>
            ))}
          </ul>
        </div>
      )}
      {estimate.sample.length > 0 && (
        <div className="grid gap-1.5">
          <p className="text-sm font-medium">For example</p>
          <ul className="grid gap-1 text-xs">
            {estimate.sample.map((s, i) => (
              <li key={s.track?.id ?? i} className="min-w-0 truncate">
                <span className="font-medium">{s.track?.title ?? "A file"}</span>
                <span className="text-muted-foreground">
                  {" "}
                  {s.track && s.track.artists.length > 0 ? `· ${s.track.artists.join(", ")} ` : ""}· {s.from?.name ?? "Videos folder"} → {s.to?.name ?? "the destination"}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {kind === "migration" && <p className="text-xs text-muted-foreground">Playlists, likes and listening history stay as they are: tracks keep their identity when their files move.</p>}
    </div>
  );
}

function JobItems({ kind, job }: { kind: JobKind; job: AnyJob }) {
  const [filter, setFilter] = useState<"all" | JobItemState>(job.items_failed > 0 ? "failed" : "all");
  const items = useInfiniteQuery({
    queryKey: itemsKey(kind, job.id, filter),
    queryFn: ({ pageParam }) => jobApi.items(kind, job.id, filter === "all" ? undefined : filter, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    refetchInterval: isBusyState(job.state) ? 5_000 : false,
  });
  const rows = items.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <SettingsSection title="Files" description="Each file in this job, with any error.">
      <SelectField
        aria-label="Show files in this state"
        className="w-full sm:w-48"
        value={filter}
        onValueChange={setFilter}
        options={ITEM_STATE_FILTERS.map((f) => ({ value: f.value, label: f.label }))}
      />
      {items.isPending ? (
        <ListSkeleton rows={3} />
      ) : items.isError ? (
        <ErrorState error={items.error} title="Couldn’t load the files" onRetry={() => void items.refetch()} />
      ) : rows.length === 0 ? (
        <p className="text-sm text-muted-foreground">{filter === "all" ? "No files yet." : "No files in this state."}</p>
      ) : (
        <>
          <ul className="grid gap-1.5" aria-label="Files" data-testid="job-items">
            {rows.map((item) => (
              <ItemRow key={item.id} item={item} />
            ))}
          </ul>
          <LoadMore hasMore={Boolean(items.hasNextPage)} loading={items.isFetchingNextPage} onLoad={() => void items.fetchNextPage()} label="Load more files" />
        </>
      )}
    </SettingsSection>
  );
}

function ItemRow({ item }: { item: JobItem }) {
  return (
    <li className="grid min-w-0 gap-1 rounded-lg border bg-background/40 px-3 py-2" data-testid="job-item">
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <ToneBadge tone={itemStateTone(item.state)}>{ITEM_STATE_LABELS[item.state] ?? item.state}</ToneBadge>
        {item.track ? (
          <Link href={`/tracks/${item.track.id}`} className="min-w-0 truncate text-sm font-medium underline-offset-4 hover:underline">
            {item.track.title}
          </Link>
        ) : item.video ? (
          <span className="min-w-0 truncate text-sm font-medium">
            {item.video.title} <span className="font-normal text-muted-foreground">(music video)</span>
          </span>
        ) : (
          <span className="text-sm font-medium">{item.asset_type === "variant" ? "Streaming variant" : item.asset_type}</span>
        )}
        {item.track && <span className="min-w-0 truncate text-xs text-muted-foreground">{item.track.artists.join(", ")}</span>}
        {item.size_bytes !== null && <span className="ml-auto text-xs text-muted-foreground tabular-nums">{formatBytes(item.size_bytes)}</span>}
      </div>
      <p className="min-w-0 text-xs break-all text-muted-foreground">
        {itemSource(item)}: {item.source_key} → {item.dest?.name ?? "the destination"}
        {item.dest_key ? `: ${item.dest_key}` : ""}
        {item.attempts > 1 ? ` · ${item.attempts} attempts` : ""}
      </p>
      {item.error && <p className="text-xs text-destructive">{item.error}</p>}
    </li>
  );
}

// --- new job ------------------------------------------------------------------------------------------------------

const STEPS = ["What", "Destination", "Options", "Review"] as const;

/** A datetime-local value as an ISO timestamp, or null when it's empty or not in the future. */
function futureIso(local: string, now = Date.now()): string | null {
  if (!local) return null;
  const t = new Date(local).getTime();
  return Number.isFinite(t) && t > now ? new Date(t).toISOString() : null;
}

export function NewJobPage({ kind }: { kind: JobKind }) {
  const info = JOB_KINDS[kind];
  const router = useRouter();
  const queryClient = useQueryClient();
  const locations = useStorageLocations();
  const fields = useQuery({ queryKey: storageKeys.ruleFields, queryFn: storageApi.ruleFields, staleTime: 300_000 });
  const roots = useQuery({ queryKey: queryKeys.libraryRoots, queryFn: libraryApi.roots, staleTime: 60_000 });
  const [step, setStep] = useState(0);
  const [selection, setSelection] = useState<Selection>({ kind: "albums", ids: [] });
  const [labels, setLabels] = useState<Record<string, string>>({});
  const [useFilters, setUseFilters] = useState(false);
  const [filters, setFilters] = useState<ConditionNode>(EMPTY_TREE);
  const [destination, setDestination] = useState<string | null>(null);
  const [role, setRole] = useState<ReplicaRole>("secondary");
  const [verify, setVerify] = useState<"checksum" | "size">("checksum");
  const [deleteSource, setDeleteSource] = useState(false);
  const [when, setWhen] = useState<"manual" | "at" | "billing">("manual");
  const [scheduleAt, setScheduleAt] = useState("");
  const [name, setName] = useState("");
  const [tried, setTried] = useState(false);

  const targets = writableLocations(locations.data?.items);
  const dest = targets.find((l) => l.id === destination) ?? null;
  const filterProblems = useFilters ? validateConditions(filters, fields.data?.items ?? []) : {};
  // Delete source can't apply when everything selected is on read-only storage.
  const readOnlySources =
    (selection.kind === "library_roots" && (selection.ids ?? []).length > 0 && (selection.ids ?? []).every((id) => roots.data?.items.find((r) => r.id === id)?.read_only)) ||
    (selection.kind === "locations" && (selection.ids ?? []).length > 0 && (selection.ids ?? []).every((id) => locations.data?.items.find((l) => l.id === id)?.mode === "read_only"));
  const schedule = when === "at" ? futureIso(scheduleAt) : null;

  const stepProblem = (s: number): string | null => {
    if (s === 0) {
      if (!selectionComplete(selection)) return "Choose at least one item, or Everything.";
      if (Object.keys(filterProblems).length) return "Complete the conditions, or turn them off.";
    }
    if (s === 1 && !dest) return "Choose a destination.";
    if (s === 2 && when === "at" && !schedule) return "Choose a time in the future.";
    return null;
  };
  const problem = stepProblem(step);
  const next = () => {
    setTried(true);
    if (!problem) {
      setTried(false);
      setStep((n) => Math.min(n + 1, STEPS.length - 1));
    }
  };

  const fullSelection: Selection = {
    ...selection,
    ids: selection.kind === "all" ? undefined : selection.ids,
    filters: useFilters ? serializeConditions(filters) : null,
    variants: kind === "replication" && selection.variants ? true : undefined,
  };
  const create = useMutation({
    mutationFn: async (): Promise<AnyJob> => {
      const base = {
        name: name.trim() || null,
        selection: fullSelection,
        destination_location_id: destination as string,
        verify,
        schedule_at: schedule,
        defer_to_next_billing_period: when === "billing" ? true : undefined,
      };
      return kind === "migration"
        ? storageApi.createMigration({ ...base, delete_source: deleteSource && !readOnlySources })
        : storageApi.createReplication({ ...base, role });
    },
    onSuccess: (job) => {
      void queryClient.invalidateQueries({ queryKey: listPrefix(kind) });
      queryClient.setQueryData(jobKey(kind, job.id), job);
      router.push(jobHref(kind, job.id));
    },
    onError: (e) => toast.error(errorMessage(e, `Couldn’t create the ${info.noun}.`)),
  });

  return (
    <div className="grid min-w-0 gap-6" data-testid="new-job">
      <BackToStorage href={info.base} label={info.title} />
      <PageIntro title={info.newLabel} description={kind === "migration" ? "Choose what to move and where. Sonara estimates first; nothing moves until you start it." : "Choose what to copy and where. Sonara estimates first; nothing is copied until you start it."} />
      <ol className="flex flex-wrap gap-1.5 text-sm" aria-label="Steps">
        {STEPS.map((s, i) => (
          <li
            key={s}
            aria-current={i === step ? "step" : undefined}
            className={cn("rounded-full border px-3 py-1", i === step ? "border-brand bg-brand/10 font-medium" : i < step ? "text-foreground" : "text-muted-foreground")}
          >
            {i + 1}. {s}
          </li>
        ))}
      </ol>

      {step === 0 && (
        <SettingsSection title="What to include">
          <SelectionPicker value={selection} onChange={setSelection} labels={labels} onLabel={(id, label) => setLabels((l) => ({ ...l, [id]: label }))} />
          <SwitchRow
            className="pb-0"
            title="Only files that match conditions"
            description="For example: lossless files nobody played in a year."
            control={(p) => <Switch {...p} checked={useFilters} onCheckedChange={setUseFilters} disabled={!fields.data} />}
          />
          {useFilters && fields.data && (
            <ConditionEditor value={filters} onChange={setFilters} fields={fields.data.items} problems={tried ? filterProblems : {}} label="Conditions" emptyText="No conditions yet: everything selected is included." />
          )}
          {fields.isError && <ErrorState error={fields.error} title="Couldn’t load the condition fields" onRetry={() => void fields.refetch()} />}
          <fieldset className="grid gap-2">
            <legend className="pb-1 text-sm font-medium">Files</legend>
            <ChoiceCards<"audio" | "video" | "both">
              value={mediaChoice(selection)}
              onChange={(choice) => setSelection({ ...selection, media: mediaFor(choice) })}
              label="Files"
              columns={3}
              choices={MEDIA_CHOICES.map((m) => ({
                value: m.value,
                label: m.label,
                description: m.value === "audio" ? m.description : selection.kind === "library_roots" ? "Library folders hold no music videos." : m.description,
              }))}
            />
          </fieldset>
          {kind === "replication" && (
            <SwitchRow
              className="pb-0"
              title="Streaming variants too"
              description="Also copy the streaming-optimized copies Sonara made of these files (for example Opus for remote playback), when there are any."
              control={(p) => <Switch {...p} checked={Boolean(selection.variants)} onCheckedChange={(on) => setSelection({ ...selection, variants: on || undefined })} />}
            />
          )}
        </SettingsSection>
      )}

      {step === 1 && (
        <SettingsSection title="Destination" description="Enabled storage locations that can be written to.">
          {locations.isPending ? (
            <Skeleton className="h-24" />
          ) : locations.isError ? (
            <ErrorState error={locations.error} title="Couldn’t load the storage locations" onRetry={() => void locations.refetch()} />
          ) : targets.length === 0 ? (
            <EmptyState
              title="No location to send files to"
              description="Add a storage location and enable it first."
              action={
                <Button asChild variant="outline">
                  <Link href="/settings/storage">Open Storage</Link>
                </Button>
              }
            />
          ) : (
            <ChoiceCards
              value={destination ?? ""}
              onChange={setDestination}
              label="Destination"
              columns={2}
              choices={targets.map((l) => ({
                value: l.id,
                label: l.name,
                description: `${locationLabel(l).split(" · ").slice(1).join(" · ")}${l.health.status === "unavailable" ? " · unavailable right now" : ""}${l.quota_bytes ? ` · quota ${formatBytes(l.quota_bytes)}` : ""}`,
              }))}
            />
          )}
          {kind === "replication" && (
            <fieldset className="grid gap-2">
              <legend className="pb-1 text-sm font-medium">Kind of copy</legend>
              <ChoiceCards<ReplicaRole>
                value={role}
                onChange={setRole}
                label="Kind of copy"
                columns={3}
                choices={(["secondary", "backup", "replica"] as const).map((r) => ({ value: r, label: ROLE_INFO[r].label, description: ROLE_INFO[r].description }))}
              />
            </fieldset>
          )}
        </SettingsSection>
      )}

      {step === 2 && (
        <SettingsSection title="Options">
          <FormField label="Name" optional hint="Shown in the history and the activity menu.">
            {(c) => <Input {...c} value={name} onChange={(e) => setName(e.target.value)} maxLength={100} placeholder={jobTitle(kind, { name: null, destination: dest ? { id: dest.id, name: dest.name, tier: dest.tier } : { id: "", name: "the destination", tier: "hot" } })} />}
          </FormField>
          <FormField label="Check each copy by" hint="A checksum reads the whole copy back; size only compares lengths, which is faster but can miss damage.">
            {(c) => (
              <SelectField
                {...c}
                value={verify}
                onValueChange={setVerify}
                options={[
                  { value: "checksum", label: "Checksum (recommended)" },
                  { value: "size", label: "Size only" },
                ]}
              />
            )}
          </FormField>
          {kind === "migration" && (
            <div className="grid gap-2">
              <SwitchRow
                className="py-0"
                title="Delete the source after moving"
                description={
                  readOnlySources
                    ? "Not available: the selected files are on read-only storage, which Sonara never deletes from."
                    : "Off: each old copy stays where it is as a secondary copy, so you can roll back. Files on read-only locations are never deleted."
                }
                disabled={readOnlySources}
                control={(p) => <Switch {...p} checked={deleteSource && !readOnlySources} disabled={readOnlySources} onCheckedChange={setDeleteSource} />}
              />
              {deleteSource && !readOnlySources && <DeleteSourceWarning />}
            </div>
          )}
          <fieldset className="grid gap-2">
            <legend className="pb-1 text-sm font-medium">When it starts</legend>
            <ChoiceCards<"manual" | "at" | "billing">
              value={when}
              onChange={setWhen}
              label="When it starts"
              columns={3}
              choices={[
                { value: "manual", label: "When I start it", description: "After the estimate, on the next page." },
                { value: "at", label: "At a set time", description: "It starts by itself once the estimate is in." },
                { value: "billing", label: "Next billing period", description: "It starts by itself when the next billing period begins." },
              ]}
            />
            {when === "at" && (
              <FormField label="Start at" error={tried && !schedule ? "Choose a time in the future." : null}>
                {(c) => <Input {...c} type="datetime-local" value={scheduleAt} onChange={(e) => setScheduleAt(e.target.value)} className="w-full sm:w-64" />}
              </FormField>
            )}
          </fieldset>
        </SettingsSection>
      )}

      {step === 3 && (
        <SettingsSection title="Review" description="Creating it counts the files and checks the destination first. Nothing is copied until it starts.">
          <dl className="grid grid-cols-1 gap-x-6 gap-y-2 text-sm sm:grid-cols-[auto_minmax(0,1fr)]" data-testid="job-review">
            <dt className="text-muted-foreground">What</dt>
            <dd>
              {selectionSummary(fullSelection)}
              {fullSelection.filters ? `: ${describeConditions(fullSelection.filters, fields.data?.items ?? [])}` : ""}
            </dd>
            <dt className="text-muted-foreground">Destination</dt>
            <dd>{dest ? locationLabel(dest) : "—"}</dd>
            {kind === "replication" && (
              <>
                <dt className="text-muted-foreground">Kind of copy</dt>
                <dd>{ROLE_INFO[role].label}</dd>
              </>
            )}
            <dt className="text-muted-foreground">Check by</dt>
            <dd>{verify === "size" ? "Size only" : "Checksum"}</dd>
            {kind === "migration" && (
              <>
                <dt className="text-muted-foreground">Old copies</dt>
                <dd>{deleteSource && !readOnlySources ? "Deleted, each only after its new copy is verified" : "Kept as secondary copies"}</dd>
              </>
            )}
            <dt className="text-muted-foreground">Starts</dt>
            <dd>{when === "billing" ? "When the next billing period begins" : schedule ? formatDateTime(schedule) : "When you start it, after the estimate"}</dd>
          </dl>
        </SettingsSection>
      )}

      {tried && problem && (
        <p role="alert" className="text-sm text-destructive">
          {problem}
        </p>
      )}
      <div className="flex flex-wrap justify-between gap-2">
        <Button variant="outline" onClick={() => setStep((n) => Math.max(0, n - 1))} disabled={step === 0}>
          Back
        </Button>
        {step < STEPS.length - 1 ? (
          <Button onClick={next}>Next</Button>
        ) : (
          <Button onClick={() => create.mutate()} disabled={create.isPending}>
            {create.isPending ? "Creating…" : "Create and estimate"}
          </Button>
        )}
      </div>
    </div>
  );
}

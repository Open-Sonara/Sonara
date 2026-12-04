"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Archive, ArchiveRestore, Brush, Download, Pause, Pencil, Pin, Play, RefreshCw, Share2, ShoppingBasket, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { SelectField } from "@/components/ui/fields";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ToneBadge } from "@/components/ui/tone-badge";
import { workspaceApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { collectionKeys, collectionsApi } from "@/lib/collections/api";
import { experienceApi, experienceKeys, exportFileName, formatBytes, saveFile } from "@/lib/collections/experience";
import { JOB_LABELS } from "@/lib/collections/job-labels";
import { ACCESS_LABELS, canEditCollection, canManageCollection, completionText, countsText, kindLabel, SCOPE_LABELS, STATE_LABELS } from "@/lib/collections/labels";
import { COLLECTION_SECTIONS } from "@/lib/collections/nav";
import type { Collection, CollectionJob } from "@/lib/collections/types";
import { CollectionActivity } from "./collection-activity";
import { CollectionCleanupDialog } from "./collection-cleanup-dialog";
import { CollectionFormDialog } from "./collection-form-dialog";
import { CollectionListen } from "./collection-listen";
import { CollectionMatrix } from "./collection-matrix";
import { CollectionShareDialog } from "./collection-share-dialog";

export const DELETE_PROMISE = "Deleting removes the collection’s definition only. Your recordings, playlists, favorites and listening history stay as they are.";

const MODE_LABELS: Record<string, string> = {
  disabled: "Off",
  manual: "Manual",
  selected: "Selected releases",
  studio: "Studio albums",
  existing: "Existing releases",
  future: "Future releases",
  full: "Full discography",
  completionist: "Completionist",
  custom: "Custom",
  suggest: "Suggest only",
  ask: "Request approval",
  wishlist: "Wishlist",
  auto: "Automatic",
};

function ratio(part: number, whole: number): string {
  if (whole <= 0) return "Not applicable";
  return `${part.toLocaleString("en-US")} of ${whole.toLocaleString("en-US")}`;
}

function sectionExists(href: string): boolean {
  return COLLECTION_SECTIONS.some((s) => s.href === href);
}

function Facts({ collection, profileName, activeJobs }: { collection: Collection; profileName: string | null; activeJobs: number | null }) {
  const s = collection.stats;
  const estimated = typeof s.extra?.estimated_bytes === "number" ? (s.extra.estimated_bytes as number) : null;
  const rows: [string, string][] = [
    ["Kind", kindLabel(collection.kind)],
    ["Visibility", SCOPE_LABELS[collection.scope]],
    ["Owner", collection.owner_name ?? "Everyone on this server"],
    ["Your access", ACCESS_LABELS[collection.access]],
    ["State", STATE_LABELS[collection.state]],
    ["Monitoring profile", collection.profile_id ? (profileName ?? "A profile") : "None"],
    ["Monitoring", MODE_LABELS[collection.monitoring] ?? collection.monitoring],
    ["Acquisition", MODE_LABELS[collection.acquisition_mode] ?? collection.acquisition_mode],
    ["Completion", completionText(s)],
    ["Recordings", countsText(s)],
    ["Owned", ratio(s.owned, s.eligible)],
    ["Playable now", ratio(s.playable, s.owned)],
    ["Missing", s.eligible > 0 ? s.missing.toLocaleString("en-US") : "Not applicable"],
    ["Quality compliance", ratio(s.quality_ok, s.owned)],
    ["Cloud replication", ratio(s.replicated, s.owned)],
  ];
  if (estimated !== null) rows.push(["Estimated storage", `${formatBytes(estimated)} (estimated)`]);
  rows.push(["Last refreshed", collection.refreshed_at ? new Date(collection.refreshed_at).toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" }) : "Not yet"]);
  if (activeJobs !== null) rows.push(["Active jobs", activeJobs ? activeJobs.toLocaleString("en-US") : "None"]);
  return (
    <dl className="grid gap-x-6 gap-y-2 rounded-2xl border bg-card p-4 text-sm sm:grid-cols-[max-content_1fr] lg:grid-cols-[max-content_1fr_max-content_1fr]" data-testid="collection-facts">
      {rows.map(([label, value]) => (
        <div key={label} className="contents">
          <dt className="text-muted-foreground">{label}</dt>
          <dd data-testid={`collection-fact-${label.toLowerCase().replace(/\s+/g, "-")}`}>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

function Jobs({ collection, manage }: { collection: Collection; manage: boolean }) {
  const queryClient = useQueryClient();
  const jobs = useQuery({ queryKey: collectionKeys.jobs(collection.id), queryFn: () => collectionsApi.jobs(collection.id) });
  const cancel = useMutation({
    mutationFn: (jobId: UUID) => collectionsApi.cancelJob(jobId),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: collectionKeys.jobs(collection.id) }),
    onError: (e) => toast.error(errorMessage(e, "Couldn’t stop the job.")),
  });
  if (jobs.isPending) return <ListSkeleton rows={2} />;
  if (jobs.isError) return <ErrorState error={jobs.error} title="Couldn’t load the jobs" onRetry={() => void jobs.refetch()} />;
  if (jobs.data.items.length === 0) return <p className="text-sm text-muted-foreground">No jobs yet.</p>;
  return (
    <ul className="grid divide-y rounded-2xl border bg-card" data-testid="collection-jobs">
      {jobs.data.items.map((job) => (
        <li key={job.id} className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 px-4 py-2.5 text-sm">
          <span className="grid min-w-0">
            <span className="font-medium">{JOB_LABELS[job.kind] ?? job.kind}</span>
            <span className="text-xs text-muted-foreground">
              {new Date(job.created_at).toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" })}
              {job.error ? ` · ${job.error}` : ""}
            </span>
          </span>
          <span className="flex items-center gap-2">
            <ToneBadge tone={job.state === "failed" ? "bad" : job.state === "completed" ? "good" : job.state === "cancelled" ? "neutral" : "warning"}>
              {job.state === "ready" ? "Waiting for you" : job.state.charAt(0).toUpperCase() + job.state.slice(1)}
              {job.state === "running" && job.progress !== null ? ` ${Math.round(job.progress * 100)} %` : ""}
            </ToneBadge>
            {manage && ["queued", "running", "ready"].includes(job.state) && (
              <Button variant="ghost" size="sm" onClick={() => cancel.mutate(job.id)} disabled={cancel.isPending}>
                Stop
              </Button>
            )}
          </span>
        </li>
      ))}
    </ul>
  );
}

/** The estimate of a completion preview, in words: the numbers and texts its result holds. */
function PreviewResult({ job }: { job: CollectionJob }) {
  const entries = Object.entries(job.result ?? {}).filter(([, v]) => typeof v === "number" || typeof v === "string");
  return (
    <dl className="grid gap-x-4 gap-y-1 text-sm sm:grid-cols-[max-content_1fr]">
      {entries.map(([key, value]) => (
        <div key={key} className="contents">
          <dt className="text-muted-foreground">{key.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase())}</dt>
          <dd>{typeof value === "number" && /bytes/.test(key) ? `${formatBytes(value)} (estimated)` : String(value)}</dd>
        </div>
      ))}
    </dl>
  );
}

/** Preview what completing the collection would mean, then request it through the collection's acquisition mode. */
function CompletionDialog({ collection, open, onOpenChange }: { collection: Collection; open: boolean; onOpenChange: (open: boolean) => void }) {
  const queryClient = useQueryClient();
  const [jobId, setJobId] = useState<UUID | null>(null);
  const start = useMutation({
    mutationFn: () => experienceApi.preview(collection.id),
    onSuccess: ({ job }) => setJobId(job.id),
    onError: (e) => toast.error(errorMessage(e, "Couldn’t estimate the completion.")),
  });
  const job = useQuery({
    queryKey: ["collections", "completion", jobId],
    queryFn: () => collectionsApi.job(jobId as UUID),
    enabled: jobId !== null,
    refetchInterval: (q) => (q.state.data && ["queued", "running"].includes(q.state.data.state) ? 1500 : false),
  });
  const request = useMutation({
    mutationFn: () => experienceApi.complete(collection.id, jobId ?? undefined),
    onSuccess: () => {
      toast.success("Missing recordings requested");
      void queryClient.invalidateQueries({ queryKey: collectionKeys.jobs(collection.id) });
      setJobId(null);
      onOpenChange(false);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t request the missing recordings.")),
  });
  return (
    <Dialog open={open} onOpenChange={(o) => !request.isPending && (setJobId(null), onOpenChange(o))}>
      <DialogContent className="sm:max-w-lg" data-testid="collection-completion">
        <DialogHeader>
          <DialogTitle>Complete “{collection.name}”</DialogTitle>
          <DialogDescription>
            See what completing it would take first: recordings, storage and bandwidth are estimates. Recordings are requested only from sources an administrator
            authorized, with your usual permissions and limits.
          </DialogDescription>
        </DialogHeader>
        {jobId === null ? (
          <Button className="justify-self-start" onClick={() => start.mutate()} disabled={start.isPending}>
            {start.isPending ? "Starting…" : "Estimate"}
          </Button>
        ) : !job.data || ["queued", "running"].includes(job.data.state) ? (
          <p className="text-sm text-muted-foreground" aria-live="polite">
            Estimating…
          </p>
        ) : job.data.state === "ready" ? (
          <PreviewResult job={job.data} />
        ) : (
          <p className="text-sm text-destructive" role="alert">
            {job.data.error ?? "The estimate didn’t finish."}
          </p>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={request.isPending}>
            Close
          </Button>
          <Button onClick={() => request.mutate()} disabled={request.isPending || job.data?.state !== "ready"}>
            {request.isPending ? "Requesting…" : "Request the missing recordings"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function ProfilePicker({ collection }: { collection: Collection }) {
  const queryClient = useQueryClient();
  const profiles = useQuery({ queryKey: experienceKeys.profiles, queryFn: experienceApi.profiles, retry: false, staleTime: 60_000 });
  const change = useMutation({
    mutationFn: (profileId: string) => collectionsApi.update(collection.id, { profile_id: profileId === "none" ? null : profileId }),
    onSuccess: (saved) => {
      queryClient.setQueryData(collectionKeys.detail(collection.id), saved);
      toast.success("Monitoring profile changed");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change the profile.")),
  });
  if (!profiles.data) return null; // profiles aren't available on this server (yet)
  return (
    <SelectField
      aria-label="Monitoring profile"
      className="w-56"
      value={collection.profile_id ?? "none"}
      onValueChange={(v) => change.mutate(v)}
      disabled={change.isPending}
      options={[{ value: "none", label: "No monitoring profile" }, ...profiles.data.items.map((p) => ({ value: p.id, label: p.name }))]}
    />
  );
}

/** `/collections/[id]`: a collection's definition, its recordings (play, matrix), activity and the actions on it (§51.26). */
export function CollectionDetail({ id }: { id: UUID }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [sharing, setSharing] = useState(false);
  const [cleaning, setCleaning] = useState(false);
  const [completing, setCompleting] = useState(false);
  const detail = useQuery({ queryKey: collectionKeys.detail(id), queryFn: () => collectionsApi.get(id) });
  const jobs = useQuery({ queryKey: collectionKeys.jobs(id), queryFn: () => collectionsApi.jobs(id), enabled: detail.isSuccess });
  const profiles = useQuery({ queryKey: experienceKeys.profiles, queryFn: experienceApi.profiles, retry: false, staleTime: 60_000, enabled: Boolean(detail.data?.profile_id) });
  const act = useMutation({
    mutationFn: (action: "pause" | "resume" | "archive" | "restore") => collectionsApi[action](id),
    onSuccess: (saved, action) => {
      queryClient.setQueryData(collectionKeys.detail(id), saved);
      void queryClient.invalidateQueries({ queryKey: collectionKeys.lists });
      toast.success({ pause: "Collection paused", resume: "Collection resumed", archive: "Collection archived", restore: "Collection restored" }[action]);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change the collection.")),
  });
  const scan = useMutation({
    mutationFn: () => experienceApi.scan(id),
    onSuccess: () => {
      toast.success("Checking the collection’s recordings");
      void queryClient.invalidateQueries({ queryKey: collectionKeys.jobs(id) });
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t refresh the collection.")),
  });
  const pin = useMutation({
    mutationFn: async () => {
      await workspaceApi.addItem(`collection:${id}`);
      await workspaceApi.pin(`collection:${id}`);
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["me", "library"] });
      toast.success("Pinned to your library");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t pin the collection.")),
  });
  const exportFile = useMutation({
    mutationFn: async (kind: "public" | "backup" | "csv") => {
      const collection = detail.data;
      if (!collection) return;
      if (kind === "csv") saveFile(await experienceApi.exportCsv(id), exportFileName(collection.name, "csv"), "text/csv");
      else saveFile(JSON.stringify(await experienceApi.exportJson(id, kind === "public"), null, 2), exportFileName(collection.name, "json"), "application/json");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t export the collection.")),
  });

  if (detail.isPending) return <ListSkeleton rows={3} />;
  if (detail.isError) return <ErrorState error={detail.error} title="Couldn’t load the collection" onRetry={() => void detail.refetch()} />;
  const collection = detail.data;
  const manage = canManageCollection(collection.access);
  const edit = canEditCollection(collection.access);
  const archived = collection.state === "archived";
  const activeJobs = jobs.data ? jobs.data.items.filter((j) => ["queued", "running", "ready"].includes(j.state)).length : null;
  const profileName = profiles.data?.items.find((p) => p.id === collection.profile_id)?.name ?? null;
  const missingHref = sectionExists("/collections/missing") ? `/collections/missing?collection=${collection.id}` : null;
  const reviewHref = sectionExists("/collections/review") ? `/collections/review?collection=${collection.id}` : null;

  const remove = async () => {
    try {
      await collectionsApi.remove(id);
    } catch (e) {
      toast.error(errorMessage(e, "Couldn’t delete the collection."));
      throw e;
    }
    queryClient.removeQueries({ queryKey: collectionKeys.detail(id) });
    void queryClient.invalidateQueries({ queryKey: collectionKeys.lists });
    toast.success(`Deleted “${collection.name}”. No music was removed.`);
    router.push("/collections/mine");
  };

  return (
    <article className="grid min-w-0 gap-4" data-testid="collection-detail">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex min-w-0 items-start gap-3">
          {collection.artwork_url && (
            // eslint-disable-next-line @next/next/no-img-element -- an address the owner chose; not optimized by Next
            <img src={collection.artwork_url} alt="" className="size-20 shrink-0 rounded-xl border object-cover" referrerPolicy="no-referrer" />
          )}
          <div className="grid min-w-0 gap-1">
            <p className="text-sm">
              <Link href="/collections/mine" className="text-muted-foreground underline underline-offset-4">
                My collections
              </Link>
            </p>
            <h2 className="text-xl font-semibold text-balance break-words" data-testid="collection-title">
              {collection.name}
            </h2>
            <div className="flex flex-wrap gap-2">
              {collection.state !== "active" && <ToneBadge tone={collection.state === "paused" ? "warning" : "neutral"}>{STATE_LABELS[collection.state]}</ToneBadge>}
              {collection.needs_review && <ToneBadge tone="warning">Needs review</ToneBadge>}
              {collection.scope !== "personal" && <ToneBadge tone="neutral">{SCOPE_LABELS[collection.scope]}</ToneBadge>}
            </div>
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          {edit && !archived && (
            <Button variant="outline" onClick={() => setEditing(true)} data-testid="collection-edit">
              <Pencil aria-hidden /> Edit
            </Button>
          )}
          {manage && collection.state === "active" && (
            <Button variant="outline" onClick={() => act.mutate("pause")} disabled={act.isPending} data-testid="collection-pause">
              <Pause aria-hidden /> Pause
            </Button>
          )}
          {manage && collection.state === "paused" && (
            <Button variant="outline" onClick={() => act.mutate("resume")} disabled={act.isPending} data-testid="collection-resume">
              <Play aria-hidden /> Resume
            </Button>
          )}
          {manage && collection.scope !== "system" && !archived && (
            <Button variant="outline" onClick={() => setSharing(true)} data-testid="collection-share">
              <Share2 aria-hidden /> Share
            </Button>
          )}
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button variant="outline" data-testid="collection-export">
                <Download aria-hidden /> Export
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuItem onSelect={() => exportFile.mutate("public")}>Collection file (to share)</DropdownMenuItem>
              {manage && <DropdownMenuItem onSelect={() => exportFile.mutate("backup")}>Backup for this server</DropdownMenuItem>}
              <DropdownMenuItem onSelect={() => exportFile.mutate("csv")}>Recordings as CSV</DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
          <Button variant="outline" onClick={() => pin.mutate()} disabled={pin.isPending} data-testid="collection-pin">
            <Pin aria-hidden /> Pin
          </Button>
          {manage && !archived && (
            <Button variant="outline" onClick={() => act.mutate("archive")} disabled={act.isPending} data-testid="collection-archive">
              <Archive aria-hidden /> Archive
            </Button>
          )}
          {manage && archived && (
            <Button variant="outline" onClick={() => act.mutate("restore")} disabled={act.isPending} data-testid="collection-restore">
              <ArchiveRestore aria-hidden /> Restore
            </Button>
          )}
          {manage && (
            <Button variant="outline" onClick={() => setDeleting(true)} data-testid="collection-delete">
              <Trash2 aria-hidden /> Delete
            </Button>
          )}
        </div>
      </div>
      {collection.description && <p className="max-w-3xl text-sm text-pretty whitespace-pre-line">{collection.description}</p>}
      {archived && <p className="text-sm text-muted-foreground">Archived: nothing is monitored or acquired for it. Restore it to change it again.</p>}
      {collection.needs_review && !archived && (
        <p className="text-sm text-muted-foreground">
          It was {collection.origin === "template" ? "made from a template" : "imported"}: monitoring and acquisition are off and it’s paused. Check its recordings, then resume it.
        </p>
      )}
      <CollectionListen collection={collection} />
      <Facts collection={collection} profileName={profileName} activeJobs={activeJobs} />
      <div className="flex flex-wrap items-center gap-2" data-testid="collection-work">
        {edit && !archived && (
          <Button variant="outline" onClick={() => scan.mutate()} disabled={scan.isPending}>
            <RefreshCw aria-hidden /> Refresh
          </Button>
        )}
        {reviewHref && (
          <Button variant="outline" asChild>
            <Link href={reviewHref}>Review missing requirements</Link>
          </Button>
        )}
        {missingHref && (
          <Button variant="outline" asChild>
            <Link href={missingHref}>Search for missing recordings</Link>
          </Button>
        )}
        {manage && !archived && collection.stats.missing > 0 && (
          <Button variant="outline" onClick={() => setCompleting(true)}>
            <ShoppingBasket aria-hidden /> Preview completion
          </Button>
        )}
        {manage && !archived && <ProfilePicker collection={collection} />}
        {manage && (
          <Button variant="outline" onClick={() => setCleaning(true)} data-testid="collection-cleanup">
            <Brush aria-hidden /> Clean up music
          </Button>
        )}
      </div>
      <Tabs defaultValue="matrix">
        <TabsList>
          <TabsTrigger value="matrix">Recordings</TabsTrigger>
          <TabsTrigger value="activity">Activity</TabsTrigger>
          <TabsTrigger value="jobs">Jobs</TabsTrigger>
        </TabsList>
        <TabsContent value="matrix" className="pt-2">
          <CollectionMatrix id={collection.id} />
        </TabsContent>
        <TabsContent value="activity" className="pt-2">
          <CollectionActivity id={collection.id} />
        </TabsContent>
        <TabsContent value="jobs" className="pt-2">
          <Jobs collection={collection} manage={manage} />
        </TabsContent>
      </Tabs>
      <CollectionFormDialog open={editing} onOpenChange={setEditing} collection={collection} />
      {manage && <CollectionShareDialog collection={collection} open={sharing} onOpenChange={setSharing} />}
      {manage && <CollectionCleanupDialog collection={collection} open={cleaning} onOpenChange={setCleaning} />}
      {manage && <CompletionDialog collection={collection} open={completing} onOpenChange={setCompleting} />}
      <ConfirmDialog
        open={deleting}
        onOpenChange={setDeleting}
        title={`Delete “${collection.name}”?`}
        description={DELETE_PROMISE}
        confirmLabel="Delete collection"
        destructive
        onConfirm={remove}
      />
    </article>
  );
}

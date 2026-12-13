"use client";

/**
 * Sonara Time Machine (Phase 41), W1: one soundtrack (`/time-machine/soundtracks/[id]`, `GET /timemachine/mixes/{id}`):
 * its latest snapshot (or an earlier one) with every entry's evidence and substitution, how much of its periods the
 * history covers and what may be missing, the seed it was made with. Generate it again (a new snapshot; earlier ones and
 * playlists saved from them never change), with a new seed or the same one; keep it up to date as a dynamic playlist;
 * rename or delete it; save a snapshot as a playlist, with a report of the recordings that couldn't go in. While a
 * large soundtrack is being made in the background, its progress shows here (the `mix` job, refreshed by real-time
 * events).
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Pencil, RefreshCw, Repeat, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { type FormEvent, useId, useState } from "react";
import { toast } from "sonner";
import { CoverageNote } from "@/components/timemachine/shared/coverage-note";
import { ItemActions, type SavedPlaylist } from "@/components/timemachine/shared/item-actions";
import { ItemList } from "@/components/timemachine/shared/item-list";
import { ShareButton } from "@/components/timemachine/sharing/share-dialog";
import { TimeMachineOff } from "@/components/timemachine/time-machine-shell";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { invalidatePlaylist, useCanCreatePlaylists } from "@/lib/library/use-playlists";
import { disabledReason, retryUnlessDisabled, timeMachineApi, timeMachineKeys } from "@/lib/timemachine/api";
import { COVERAGE_STATE_LABELS, isCoverageState } from "@/lib/timemachine/coverage";
import { countLabel, formatDay, formatInstantDay, JOB_STATUS_LABELS } from "@/lib/timemachine/format";
import { countsLine, isJobAccepted, jobMixId, type Mix, mixesApi, mixKeys, ORIGIN_LABELS, REFRESH_LABELS, type SavedMixPlaylist, skippedReason, snapshotNotes, type Snapshot, type SnapshotWithItems, strategyLabel } from "@/lib/timemachine/mixes";
import type { TimeMachineJob, TimeMachineWarning } from "@/lib/timemachine/types";

const REFRESH_OPTIONS = (["daily", "weekly", "monthly"] as const).map((value) => ({ value, label: REFRESH_LABELS[value] }));

/** The `mix` job making this soundtrack, if one is running. */
function useMixJob(id: string) {
  const jobs = useQuery({
    queryKey: [...timeMachineKeys.jobs, "mix", "active"],
    queryFn: () => timeMachineApi.jobs({ kind: "mix", active: true, limit: 50 }),
    retry: retryUnlessDisabled,
    refetchInterval: (query) => (query.state.data?.items.some((j) => jobMixId(j) === id) ? 4000 : false),
  });
  return jobs.data?.items.find((j) => jobMixId(j) === id) ?? null;
}

function JobProgress({ job }: { job: TimeMachineJob }) {
  const done = typeof job.progress?.done === "number" ? job.progress.done : null;
  const total = typeof job.progress?.total === "number" ? job.progress.total : null;
  return (
    <div className="grid gap-2 rounded-xl border border-dashed p-3" role="status" data-testid="mix-job">
      <p className="text-sm font-medium">
        Making this soundtrack: {job.status === "waiting" && job.waiting_for === "slot" ? "waiting for another job to finish" : (JOB_STATUS_LABELS[job.status]?.toLowerCase() ?? job.status)}
      </p>
      {done !== null && total !== null && total > 0 && (
        <div className="grid gap-1">
          <div className="h-1.5 overflow-hidden rounded-full bg-muted" aria-hidden>
            <div className="h-full rounded-full bg-chart" style={{ width: `${Math.min(100, Math.round((100 * done) / total))}%` }} />
          </div>
          <p className="text-xs text-muted-foreground">
            {done.toLocaleString("en-US")} of {total.toLocaleString("en-US")}
          </p>
        </div>
      )}
      <p className="text-xs text-muted-foreground">You can leave this page; the soundtrack appears here when it’s ready.</p>
    </div>
  );
}

function RenameDialog({ mix, open, onOpenChange }: { mix: Mix; open: boolean; onOpenChange: (open: boolean) => void }) {
  const queryClient = useQueryClient();
  const [name, setName] = useState(mix.name);
  const [error, setError] = useState<string | null>(null);
  const rename = useMutation({
    mutationFn: () => mixesApi.update(mix.id, { name: name.trim() }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.mixes });
      toast.success("Soundtrack renamed");
      onOpenChange(false);
    },
    onError: (e) => setError(isApiError(e) ? (e.fieldErrors.name ?? e.message) : errorMessage(e, "Couldn’t rename it.")),
  });
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">
        <form
          noValidate
          className="grid gap-4"
          onSubmit={(e: FormEvent) => {
            e.preventDefault();
            if (!name.trim()) return setError("Give it a name.");
            if (name.trim().length > 200) return setError("Use at most 200 characters.");
            rename.mutate();
          }}
        >
          <DialogHeader>
            <DialogTitle>Rename soundtrack</DialogTitle>
            <DialogDescription>Playlists saved from it keep their own names.</DialogDescription>
          </DialogHeader>
          <FormField label="Name" error={error}>
            {(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} autoFocus maxLength={220} />}
          </FormField>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={rename.isPending}>
              {rename.isPending ? "Saving…" : "Rename"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function DynamicSettings({ mix }: { mix: Mix }) {
  const queryClient = useQueryClient();
  const canCreate = useCanCreatePlaylists();
  const change = useMutation({
    mutationFn: (changes: { dynamic?: boolean; refresh?: "daily" | "weekly" | "monthly" }) => mixesApi.update(mix.id, changes),
    onSuccess: (updated) => {
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.mixes });
      if (updated.playlist_id) invalidatePlaylist(queryClient, updated.playlist_id);
      toast.success(updated.dynamic ? "The linked playlist follows this soundtrack" : "The linked playlist stays as it is now");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change it.")),
  });
  return (
    <div className="grid gap-2 rounded-xl border border-border/70 p-3" data-testid="mix-dynamic">
      <SwitchRow
        className="py-0"
        title="Keep a playlist up to date"
        disabled={!canCreate && !mix.dynamic}
        description={
          mix.dynamic
            ? `Time Machine makes this soundtrack again ${(REFRESH_LABELS[mix.refresh ?? "weekly"] ?? "").toLowerCase()} and the linked playlist follows.`
            : canCreate
              ? "Time Machine makes it again on a schedule and keeps a linked playlist the same. Turning it off keeps the playlist as it is."
              : "Making playlists needs the playlists.create permission."
        }
        control={(props) => <Switch {...props} checked={mix.dynamic} disabled={change.isPending || (!canCreate && !mix.dynamic)} onCheckedChange={(v) => change.mutate(v ? { dynamic: true, refresh: mix.refresh ?? "weekly" } : { dynamic: false })} />}
      />
      {mix.dynamic && (
        <FormField label="How often" className="max-w-56">
          {(control) => <SelectField {...control} value={mix.refresh ?? "weekly"} onValueChange={(v) => change.mutate({ refresh: v })} options={REFRESH_OPTIONS} disabled={change.isPending} />}
        </FormField>
      )}
      {mix.playlist_id && (
        <Link href={`/playlists/${mix.playlist_id}`} className="text-sm font-medium underline-offset-4 hover:underline focus-visible:underline">
          Open the linked playlist
        </Link>
      )}
    </div>
  );
}

function SaveReport({ result, onClose }: { result: SavedMixPlaylist & { name: string }; onClose: () => void }) {
  const titleId = useId();
  return (
    <section aria-labelledby={titleId} className="grid gap-2 rounded-xl border border-border/70 bg-muted/30 p-3" data-testid="mix-save-report" role="status">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 id={titleId} className="text-sm font-semibold">
          Saved as “{result.name}”
        </h3>
        <Button variant="ghost" size="sm" onClick={onClose}>
          Close
        </Button>
      </div>
      <p className="text-sm text-muted-foreground">
        {countLabel(result.added, "track")} added
        {result.unmatched > 0 && `, ${countLabel(result.unmatched, "recording")} kept in place as ${result.unmatched === 1 ? "an entry" : "entries"} not in your library`}
        {result.hidden > 0 && `, ${countLabel(result.hidden, "recording")} hidden by your library restrictions left out`}
        {result.skipped.length > 0 && `, ${countLabel(result.skipped.length, "recording")} left out`}.
      </p>
      {result.skipped.length > 0 && (
        <ul className="grid gap-1 text-sm" aria-label="Left out of the playlist">
          {result.skipped.map((s) => (
            <li key={`${s.position}-${s.recording_key}`}>
              <span className="font-medium">{s.title ?? "Unknown title"}</span>
              {s.artist && <span className="text-muted-foreground"> · {s.artist}</span>}
              <span className="text-muted-foreground"> — {skippedReason(s.reason)}</span>
            </li>
          ))}
        </ul>
      )}
      <Link href={`/playlists/${result.playlist_id}`} className="text-sm font-medium underline-offset-4 hover:underline focus-visible:underline">
        Open the playlist
      </Link>
    </section>
  );
}

function warningText(code: string | TimeMachineWarning, all: readonly TimeMachineWarning[]): string {
  if (typeof code !== "string") return code.message;
  return all.find((w) => w.code === code)?.message ?? code.replace(/_/g, " ");
}

function SnapshotCoverage({ snapshot }: { snapshot: Snapshot }) {
  const cov = snapshot.coverage ?? {};
  const all = cov.warnings ?? [];
  const notes = snapshotNotes(cov);
  return (
    <div className="grid gap-2" data-testid="mix-coverage">
      <CoverageNote coverage={{ state: cov.state ?? null, warnings: all }} />
      {(cov.periods ?? []).length > 0 && (
        <ul className="grid gap-1 text-sm">
          {(cov.periods ?? []).map((p) => (
            <li key={p.spec}>
              <span className="font-medium">{p.label}</span>
              <span className="text-muted-foreground">
                {" "}
                · {formatDay(p.start_day)} – {formatDay(p.end_day)} · {isCoverageState(p.state) ? COVERAGE_STATE_LABELS[p.state] : p.state}
              </span>
              {p.warnings.length > 0 && <span className="block text-xs text-muted-foreground">{p.warnings.map((w) => warningText(w, all)).join(" ")}</span>}
            </li>
          ))}
        </ul>
      )}
      {notes.length > 0 && (
        <ul className="grid gap-1 text-xs text-muted-foreground">
          {notes.map((n, i) => (
            <li key={i}>{n}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function MixPage({ id }: { id: string }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [number, setNumber] = useState<number | null>(null);
  const [renaming, setRenaming] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [saved, setSaved] = useState<(SavedMixPlaylist & { name: string }) | null>(null);
  const job = useMixJob(id);
  const detail = useQuery({ queryKey: mixKeys.detail(id), queryFn: () => mixesApi.get(id), retry: retryUnlessDisabled, refetchInterval: job ? 4000 : false });
  const snapshots = useQuery({ queryKey: mixKeys.snapshots(id), queryFn: () => mixesApi.snapshots(id), retry: retryUnlessDisabled, enabled: detail.isSuccess && (detail.data?.mix.snapshots ?? 0) > 1 });
  const latestNumber = detail.data?.snapshot?.number ?? null;
  const older = number !== null && number !== latestNumber;
  const earlier = useQuery({ queryKey: mixKeys.snapshot(id, number ?? 0), queryFn: () => mixesApi.snapshot(id, number!), enabled: older, retry: retryUnlessDisabled });

  const regenerate = useMutation({
    mutationFn: (seed: string | null) => mixesApi.regenerate(id, seed),
    onSuccess: (result) => {
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.mixes });
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.jobs });
      setNumber(null);
      toast.success(isJobAccepted(result) ? "Making it again in the background" : "Made again: a new snapshot");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t make it again.")),
  });

  if (detail.isError) {
    const reason = disabledReason(detail.error);
    if (reason) return <TimeMachineOff reason={reason} />;
    return <ErrorState error={detail.error} title="Couldn’t load this soundtrack" onRetry={() => void detail.refetch()} />;
  }
  if (detail.isPending) return <ListSkeleton rows={6} />;

  const mix = detail.data.mix;
  const snapshot: SnapshotWithItems | null = older ? (earlier.data ?? null) : detail.data.snapshot;
  const label = mix.name;
  const contextId = `mix:${mix.id}:${snapshot?.number ?? 0}`;
  const save = async (name: string): Promise<SavedPlaylist> => {
    const out = await mixesApi.save(mix.id, { snapshot: snapshot?.number, name });
    setSaved({ ...out, name });
    void queryClient.invalidateQueries({ queryKey: timeMachineKeys.mixes });
    return { playlist_id: out.playlist_id, name, added: out.added, left_out: out.skipped.length };
  };
  const periodsText = (snapshot?.coverage?.periods ?? []).map((p) => p.label).join(", ") || (mix.periods.length ? mix.periods.join(", ") : "All your listening history");

  return (
    <div className="grid min-w-0 gap-5" data-testid="mix-page">
      <div>
        <Button asChild variant="ghost" size="sm">
          <Link href="/time-machine/soundtracks">
            <ArrowLeft aria-hidden /> All soundtracks
          </Link>
        </Button>
      </div>
      <div className="grid gap-3 rounded-2xl border border-border/70 bg-muted/30 p-4 sm:p-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="grid min-w-0 gap-1">
            <h2 className="text-lg font-semibold tracking-tight break-words" data-testid="mix-name">
              {mix.name}
            </h2>
            <p className="text-sm text-muted-foreground">
              {strategyLabel(mix.strategy)} · {periodsText}
            </p>
            <p className="text-xs text-muted-foreground">
              {ORIGIN_LABELS[mix.origin] ?? mix.origin} · made {formatInstantDay(mix.created_at)} · {countLabel(mix.snapshots, "snapshot")}
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" size="sm" onClick={() => setRenaming(true)} data-testid="mix-rename">
              <Pencil aria-hidden /> Rename
            </Button>
            <Button variant="outline" size="sm" onClick={() => setDeleting(true)} data-testid="mix-delete">
              <Trash2 aria-hidden /> Delete
            </Button>
          </div>
        </div>
        {mix.outdated && (
          <p className="text-sm">
            <ToneBadge tone="warning">Earlier version</ToneBadge> <span className="text-muted-foreground">Made with an earlier version of Time Machine. Make it again to use the current one; this snapshot stays as it is.</span>
          </p>
        )}
        {job && <JobProgress job={job} />}
        <div className="flex flex-wrap gap-2">
          <Button variant="secondary" size="sm" onClick={() => regenerate.mutate(null)} disabled={regenerate.isPending || Boolean(job)} data-testid="mix-regenerate">
            <RefreshCw aria-hidden /> Make it again
          </Button>
          {snapshot && (
            <Button variant="outline" size="sm" onClick={() => regenerate.mutate(snapshot.seed)} disabled={regenerate.isPending || Boolean(job)} data-testid="mix-regenerate-same">
              <Repeat aria-hidden /> Again with the same seed
            </Button>
          )}
        </div>
        <DynamicSettings mix={mix} />
      </div>

      {!snapshot && !job && !older && (
        <EmptyState title="Nothing made yet" description="This soundtrack has no snapshot. Make it to see what it holds." action={<Button onClick={() => regenerate.mutate(null)}>Make it now</Button>} />
      )}
      {older && earlier.isPending && <ListSkeleton rows={4} />}

      {snapshot && (
        <section aria-labelledby="mix-snapshot-title" className="grid min-w-0 gap-3">
          <div className="flex flex-wrap items-end justify-between gap-3">
            <div className="grid gap-0.5">
              <h3 id="mix-snapshot-title" className="text-base font-semibold tracking-tight">
                Snapshot {snapshot.number}
                {snapshot.number === latestNumber ? " (latest)" : ""}
              </h3>
              <p className="text-xs text-muted-foreground" data-testid="mix-snapshot-meta">
                Made {formatInstantDay(snapshot.generated_at, "long")} · seed <span className="font-mono">{snapshot.seed}</span> · {countsLine(snapshot.counts)}
              </p>
            </div>
            {(snapshots.data?.items.length ?? 0) > 1 && (
              <FormField label="Snapshot" className="w-56">
                {(control) => (
                  <SelectField
                    {...control}
                    value={String(snapshot.number)}
                    onValueChange={(v) => setNumber(Number(v))}
                    options={(snapshots.data?.items ?? []).map((s) => ({ value: String(s.number), label: `${s.number}${s.number === latestNumber ? " (latest)" : ""} · ${formatInstantDay(s.generated_at)}` }))}
                  />
                )}
              </FormField>
            )}
          </div>
          <SnapshotCoverage snapshot={snapshot} />
          <ItemActions
            items={snapshot.items}
            label={label}
            contextId={contextId}
            playlistName={label}
            onSave={save}
            saveNote="Saves this snapshot as a new playlist in its order, repeats kept. Recordings never in your library keep their place when Sonara knows them; the rest are left out and listed after saving."
            extraButtons={<ShareButton subject={{ kind: mix.strategy === "on_this_day" ? "on_this_day" : "mix_snapshot", id: snapshot.id }} name={mix.name} size="sm" />}
          />
          {saved && <SaveReport result={saved} onClose={() => setSaved(null)} />}
          {snapshot.total > snapshot.items.length && <p className="text-xs text-muted-foreground">Showing the first {snapshot.items.length.toLocaleString("en-US")} of {snapshot.total.toLocaleString("en-US")} entries.</p>}
          <ItemList items={snapshot.items} label={`${label}, snapshot ${snapshot.number}`} contextId={contextId} showEvidenceKinds hidden={snapshot.hidden} testId="mix-items" />
        </section>
      )}

      {renaming && <RenameDialog mix={mix} open={renaming} onOpenChange={setRenaming} />}
      <ConfirmDialog
        open={deleting}
        onOpenChange={setDeleting}
        title={`Delete “${mix.name}”?`}
        description="The soundtrack and its snapshots are deleted. Playlists you saved from it stay."
        confirmLabel="Delete soundtrack"
        destructive
        onConfirm={async () => {
          try {
            await mixesApi.remove(mix.id);
            void queryClient.invalidateQueries({ queryKey: timeMachineKeys.mixes });
            toast.success("Soundtrack deleted");
            router.push("/time-machine/soundtracks");
          } catch (e) {
            toast.error(errorMessage(e, "Couldn’t delete it."));
          }
        }}
      />
    </div>
  );
}

"use client";

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArchiveRestore, CheckCheck, Copy, EyeOff, Pause, Play, ScanSearch, Star, TriangleAlert, X } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { PageHeader } from "@/components/layout/page-header";
import { useRefreshCatalog } from "@/components/metadata/use-metadata-actions";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { duplicatesApi, settingsApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { ApiTrack, DuplicateBackup, DuplicateGroup, DuplicateTier } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import {
  DUPLICATE_TIERS,
  MERGE_EFFECTS,
  bulkResultText,
  canMerge,
  canMergeInBulk,
  compareQuality,
  confidenceText,
  duplicateChoice,
  duplicateClassInfo,
  duplicateKindLabel,
  memberReasons,
  mergeResultText,
  orderedMembers,
  parseTier,
  tierCount,
  tierInfo,
} from "@/lib/library/duplicates";
import { playTracks } from "@/lib/library/play";
import { cn } from "@/lib/utils";
import { formatBytes, formatDuration, formatRelativeTime } from "@/lib/utils/format";
import { selectCurrentEntry, usePlayerStore } from "@/stores/player-store";

const PAGE = 25;
type Status = "open" | "resolved";
const STATUSES: Status[] = ["open", "resolved"];
type Tab = Status | "backups";

/** The backup folder merges move copies to now, and why it can't be used, if so. */
function useBackupFolder() {
  return useQuery({ queryKey: queryKeys.duplicateBackups("folder"), queryFn: () => duplicatesApi.backups({ limit: 1 }) });
}
const TIER_VALUES = ["all", "1", "2", "3", "4"] as const;

/** Plays one copy (pauses it when it's playing), to hear which sounds better. */
function PreviewButton({ track, label }: { track: ApiTrack; label: string }) {
  const current = usePlayerStore((s) => selectCurrentEntry(s)?.track.id === track.id);
  const playing = usePlayerStore((s) => s.isPlaying);
  const togglePlay = usePlayerStore((s) => s.togglePlay);
  const on = current && playing;
  return (
    <Button
      type="button"
      size="icon-sm"
      variant={current ? "secondary" : "ghost"}
      className="shrink-0"
      aria-label={on ? `Pause ${label}` : `Play ${label}`}
      onClick={(e) => {
        e.preventDefault();
        e.stopPropagation();
        if (current) togglePlay();
        else playTracks([track], 0, { context: { type: "library", id: null }, source: { kind: "library" } });
      }}
      data-testid="duplicate-preview"
    >
      {on ? <Pause aria-hidden /> : <Play aria-hidden />}
    </Button>
  );
}

/** "Northern Light (FLAC · 24-bit · 2 files)": tells copies apart for screen readers. */
function copyLabel(m: DuplicateGroup["members"][number]): string {
  const quality = m.track.format ? compareQuality([m.track.format])[0].map((f) => f.label).join(" · ") : "";
  return `${m.track.title}${quality ? ` (${quality})` : ""}`;
}

/** Why a group's recordings shouldn't be merged without a look (automatic merges skip it). */
function GroupWarnings({ warnings, role }: { warnings: string[]; role?: "alert" }) {
  if (warnings.length === 0) return null;
  return (
    <div role={role} className="flex items-start gap-2 rounded-xl border border-warning/40 bg-warning/10 p-3 text-sm text-pretty" data-testid="duplicate-warnings">
      <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />
      <div className="grid min-w-0 gap-1">
        <p className="font-medium">Check before merging: automatic merges leave this group alone.</p>
        <ul className="grid gap-0.5">
          {warnings.map((w) => (
            <li key={w} className="break-words">
              {w}
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}

function MergeDialog({ group, moveByDefault, onClose }: { group: DuplicateGroup; moveByDefault: boolean; onClose: (result?: string) => void }) {
  const refresh = useRefreshCatalog();
  const queryClient = useQueryClient();
  const folder = useBackupFolder();
  const [keep, setKeep] = useState(group.suggested_keep_track_id);
  const [removeFiles, setRemoveFiles] = useState(moveByDefault);
  const members = orderedMembers(group);
  const keptTitle = members.find((m) => m.track.id === keep)?.track.title ?? "the kept track";
  const merge = useMutation({
    mutationFn: () => duplicatesApi.resolve(group.id, { action: "merge", keep_track_id: keep, remove_files: removeFiles }),
    onSuccess: (result) => {
      void refresh();
      if (result.files_moved_to_trash) void queryClient.invalidateQueries({ queryKey: queryKeys.duplicateBackups("backed_up") });
      const text = mergeResultText(result, removeFiles);
      toast.success(text, { duration: 10_000 });
      onClose(text);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t resolve the duplicates.")),
  });
  return (
    <Dialog open onOpenChange={(o) => !o && !merge.isPending && onClose()}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-lg" data-testid="merge-duplicates">
        <DialogHeader>
          <DialogTitle>Resolve duplicates</DialogTitle>
          <DialogDescription>Choose the copy to keep; play them to hear which sounds better. The suggested one has the best quality.</DialogDescription>
        </DialogHeader>
        <GroupWarnings warnings={group.warnings ?? []} role="alert" />
        <RadioGroup value={keep} onValueChange={setKeep} className="grid gap-2" aria-label="Copy to keep">
          {members.map((m) => (
            <div key={m.track.id} className="flex items-center gap-1 rounded-xl border pr-2 has-[[data-state=checked]]:border-brand has-[[data-state=checked]]:bg-brand/5">
              <Label htmlFor={`keep-${m.track.id}`} className="flex min-w-0 flex-1 cursor-pointer items-start gap-3 p-3 font-normal">
                <RadioGroupItem id={`keep-${m.track.id}`} value={m.track.id} className="mt-0.5" />
                <span className="grid min-w-0 gap-0.5">
                  <span className="flex flex-wrap items-center gap-1.5 text-sm font-medium">
                    <span className="break-words">{m.track.title}</span>
                    {m.track.id === group.suggested_keep_track_id && <Badge variant="secondary">Suggested</Badge>}
                  </span>
                  <span className="text-xs text-muted-foreground">
                    {m.track.format ? compareQuality([m.track.format])[0].map((f) => f.label).join(" · ") : ""} · {m.file_count} file{m.file_count === 1 ? "" : "s"}
                  </span>
                </span>
              </Label>
              <PreviewButton track={m.track} label={copyLabel(m)} />
            </div>
          ))}
        </RadioGroup>
        <div className="grid gap-1 text-sm text-muted-foreground text-pretty" data-testid="merge-effects">
          <p>The others become part of “{keptTitle}”:</p>
          <ul className="grid list-disc gap-0.5 pl-5">
            {MERGE_EFFECTS.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        </div>
        <div className="flex items-start gap-2 rounded-xl border bg-background/40 p-3">
          <Checkbox id="remove-files" checked={removeFiles} onCheckedChange={(v) => setRemoveFiles(v === true)} className="mt-0.5" />
          <Label htmlFor="remove-files" className="grid gap-0.5 font-normal">
            <span className="text-sm font-medium">Move the other copies to the backup folder</span>
            <span className="text-xs text-muted-foreground">
              They leave the library for {folder.data ? <code className="break-all">{folder.data.folder}</code> : "the backup folder"}, sorted by date and library, which
              Sonara doesn’t scan. Put them back any time from <span className="font-medium">Backed up</span>. Nothing is deleted, and files in read-only libraries are
              never touched.
            </span>
          </Label>
        </div>
        {removeFiles && folder.data?.folder_problem && (
          <p role="alert" className="flex items-start gap-2 rounded-xl border border-warning/40 bg-warning/10 p-3 text-sm text-pretty">
            <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />
            <span>
              The backup folder can’t be used: {folder.data.folder_problem} The files would stay in the library. Change the folder in{" "}
              <Link href="/settings/duplicates" className="underline underline-offset-4">
                Settings → Duplicates
              </Link>
              .
            </span>
          </p>
        )}
        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => onClose()} disabled={merge.isPending}>
            Cancel
          </Button>
          <Button type="button" onClick={() => merge.mutate()} disabled={merge.isPending}>
            <CheckCheck aria-hidden /> {merge.isPending ? "Resolving…" : "Keep this copy"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function GroupCard({ group, onMerge, selected, onSelect }: { group: DuplicateGroup; onMerge: () => void; selected?: boolean; onSelect?: (on: boolean) => void }) {
  const refresh = useRefreshCatalog();
  const related = group.tier === 4;
  const members = related ? group.members : orderedMembers(group);
  const kind = duplicateClassInfo(group.duplicate_class);
  const quality = compareQuality(members.map((m) => m.track.format).filter((f): f is NonNullable<typeof f> => Boolean(f)));
  const keepBoth = useMutation({
    mutationFn: () => duplicatesApi.resolve(group.id, { action: "keep_both" }),
    onSuccess: () => {
      void refresh();
      toast.success(related ? "Dismissed. These versions won’t be suggested again." : "Kept both. They won’t be flagged as duplicates again.");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save that.")),
  });
  return (
    <li className="grid min-w-0 gap-3 rounded-2xl border bg-card p-4" data-testid="duplicate-group">
      <header className="flex min-w-0 flex-wrap items-center gap-2">
        {onSelect && (
          <Checkbox
            checked={Boolean(selected)}
            onCheckedChange={(v) => onSelect(v === true)}
            aria-label={`Select ${duplicateKindLabel(group.kind).toLowerCase()}: ${members[0]?.track.title ?? "group"}`}
            data-testid="duplicate-select"
          />
        )}
        <h2 className="text-sm font-semibold">{duplicateKindLabel(group.kind)}</h2>
        {!related && <span className="text-xs text-muted-foreground">{confidenceText(group.confidence)}</span>}
        {group.status === "resolved" && (
          <Badge variant="outline">{group.resolution === "merged" ? "Kept one copy" : related ? "Dismissed" : "Kept both"}</Badge>
        )}
        <span className="ml-auto text-xs text-muted-foreground">
          {group.status === "resolved" && group.resolved_at ? `Resolved ${formatRelativeTime(group.resolved_at)}` : `Found ${formatRelativeTime(group.created_at)}`}
        </span>
      </header>
      {kind && (
        <p className="text-xs text-muted-foreground text-pretty" data-testid="duplicate-class">
          <span className="font-medium text-foreground">{kind.label}.</span> {kind.description}
        </p>
      )}
      {group.status === "open" && <GroupWarnings warnings={group.warnings ?? []} />}
      <ul className="grid gap-2" aria-label="Tracks in this group">
        {members.map((m, i) => {
          const suggested = !related && m.track.id === group.suggested_keep_track_id;
          return (
            <li key={m.track.id} className={cn("grid min-w-0 gap-1.5 rounded-xl border bg-background/40 p-3", suggested && "border-brand/40")}>
              <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
                <PreviewButton track={m.track} label={copyLabel(m)} />
                <span className="min-w-0 truncate text-sm font-medium">{m.track.title}</span>
                {suggested && group.status === "open" && (
                  <span className="inline-flex items-center gap-1 rounded-full border border-brand/40 bg-brand/10 px-1.5 py-px text-[0.65rem] font-medium text-brand-text">
                    <Star className="size-3" aria-hidden /> Suggested to keep
                  </span>
                )}
                <span className="ml-auto font-mono text-xs tabular-nums text-muted-foreground">{formatDuration(m.track.duration_ms / 1000)}</span>
              </div>
              <p className="truncate text-xs text-muted-foreground">
                {m.track.artists.map((a) => a.name).join(", ") || "Unknown artist"}
                {m.track.album && (
                  <>
                    {" · "}
                    <Link href={`/albums/${m.track.album.id}`} className="hover:text-foreground hover:underline">
                      {m.track.album.title}
                    </Link>
                  </>
                )}
              </p>
              <ul className="flex flex-wrap gap-1" aria-label="Quality">
                {quality[i].map((fact) => (
                  <li
                    key={fact.key}
                    className={cn(
                      "rounded-md border px-1.5 py-px font-mono text-[0.65rem]",
                      fact.best ? "border-success/40 bg-success/10 text-success" : "text-muted-foreground",
                    )}
                    title={fact.best ? "Best in this group" : undefined}
                  >
                    {fact.label}
                  </li>
                ))}
                <li className="rounded-md border px-1.5 py-px font-mono text-[0.65rem] text-muted-foreground">
                  {m.file_count} file{m.file_count === 1 ? "" : "s"}
                </li>
              </ul>
              {m.reasons.length > 0 && <p className="text-xs text-muted-foreground">{memberReasons(m).join(" · ")}</p>}
            </li>
          );
        })}
      </ul>
      {group.status === "open" && (
        <div className="flex flex-wrap gap-2">
          {canMerge(group) ? (
            <>
              <Button size="sm" onClick={onMerge} title="Choose the copy to keep">
                <CheckCheck aria-hidden /> Resolve…
              </Button>
              <Button size="sm" variant="outline" onClick={() => keepBoth.mutate()} disabled={keepBoth.isPending} title="They’re not duplicates; don’t flag them again">
                <Copy aria-hidden /> Keep both
              </Button>
            </>
          ) : (
            <Button size="sm" variant="outline" onClick={() => keepBoth.mutate()} disabled={keepBoth.isPending} title="Don’t suggest these versions again">
              <EyeOff aria-hidden /> Dismiss
            </Button>
          )}
        </div>
      )}
    </li>
  );
}

function emptyText(status: Status, tier: DuplicateTier | null, relatedOff: boolean): { title: string; description: string } {
  if (status === "resolved") return { title: "Nothing resolved yet", description: "Duplicates you resolve, keep or dismiss appear here." };
  if (tier === 4)
    return relatedOff
      ? { title: "Related versions are turned off", description: "Turn on “Show related versions” in Settings → Duplicates to see other versions of the same song." }
      : { title: "No related versions found", description: "Other versions of the same song (live, remix, edit) appear here. They’re never merged." };
  const info = tier ? tierInfo(tier) : null;
  return {
    title: info ? `No ${info.label.toLowerCase()} found` : "No duplicates found",
    description: "Detection runs after scans that change files and after fingerprinting. Different versions (live, remix…) are never treated as duplicates.",
  };
}

/** Resolve several groups at once: each keeps its suggested (best-quality) copy. */
function BulkResolveDialog({
  groups,
  related,
  warned,
  moveByDefault,
  onClose,
  onDone,
}: {
  groups: DuplicateGroup[];
  related: number;
  warned: number;
  moveByDefault: boolean;
  onClose: () => void;
  onDone: (text: string, moved: boolean) => void;
}) {
  const skipped = related + warned;
  const folder = useBackupFolder();
  const [removeFiles, setRemoveFiles] = useState(moveByDefault);
  const resolve = useMutation({
    mutationFn: () => duplicatesApi.resolveMany({ group_ids: groups.map((g) => g.id), action: "keep_suggested", remove_files: removeFiles }),
    onSuccess: (result) => {
      const text = bulkResultText({ ...result, skipped: result.skipped + skipped }, "keep_suggested");
      toast.success(text, { duration: 10_000 });
      onDone(text, result.files_moved_to_trash > 0);
      onClose();
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t resolve the duplicates.")),
  });
  return (
    <Dialog open onOpenChange={(o) => !o && !resolve.isPending && onClose()}>
      <DialogContent className="sm:max-w-lg" data-testid="bulk-resolve">
        <DialogHeader>
          <DialogTitle>
            Resolve {groups.length.toLocaleString()} group{groups.length === 1 ? "" : "s"}
          </DialogTitle>
          <DialogDescription>
            Each keeps its suggested copy, the best quality. The others become part of it (playlists, likes, ratings and play counts move to it), and nothing is
            deleted.{related > 0 && ` ${related} selected related version${related === 1 ? " is" : "s are"} left out: they can only be dismissed.`}
            {warned > 0 && ` ${warned} selected group${warned === 1 ? " has a warning and is" : "s have a warning and are"} left out: resolve ${warned === 1 ? "it" : "them"} one by one.`}
          </DialogDescription>
        </DialogHeader>
        <div className="flex items-start gap-2 rounded-xl border bg-background/40 p-3">
          <Checkbox id="bulk-remove-files" checked={removeFiles} onCheckedChange={(v) => setRemoveFiles(v === true)} className="mt-0.5" />
          <Label htmlFor="bulk-remove-files" className="grid gap-0.5 font-normal">
            <span className="text-sm font-medium">Move the other copies to the backup folder</span>
            <span className="text-xs text-muted-foreground">
              {folder.data ? <code className="break-all">{folder.data.folder}</code> : "The backup folder"}, which Sonara doesn’t scan. Put them back any time from Backed up.
            </span>
          </Label>
        </div>
        {removeFiles && folder.data?.folder_problem && (
          <p role="alert" className="flex items-start gap-2 rounded-xl border border-warning/40 bg-warning/10 p-3 text-sm text-pretty">
            <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />
            <span>The backup folder can’t be used: {folder.data.folder_problem} The files would stay in the library.</span>
          </p>
        )}
        <DialogFooter>
          <Button type="button" variant="outline" onClick={onClose} disabled={resolve.isPending}>
            Cancel
          </Button>
          <Button type="button" onClick={() => resolve.mutate()} disabled={resolve.isPending}>
            <CheckCheck aria-hidden /> {resolve.isPending ? "Resolving…" : "Keep suggested copies"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function BackupRow({ backup }: { backup: DuplicateBackup }) {
  const queryClient = useQueryClient();
  const refresh = useRefreshCatalog();
  const restore = useMutation({
    mutationFn: () => duplicatesApi.restore(backup.id),
    onSuccess: (done) => {
      toast.success(`Put back in “${done.root_name}” as ${done.restored_path}. The library is being scanned, so it’s a track again shortly.`, { duration: 10_000 });
      void queryClient.invalidateQueries({ queryKey: queryKeys.duplicatesAll });
      void refresh();
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t put it back.")),
  });
  return (
    <li className="grid min-w-0 gap-2 rounded-2xl border bg-card p-4" data-testid="duplicate-backup">
      <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
        <span className="min-w-0 truncate text-sm font-medium">{backup.title}</span>
        {backup.artist && <span className="min-w-0 truncate text-sm text-muted-foreground">{backup.artist}</span>}
        {backup.automatic && <Badge variant="outline">Automatic</Badge>}
        <span className="ml-auto text-xs text-muted-foreground">Moved {formatRelativeTime(backup.created_at)}</span>
      </div>
      <dl className="grid min-w-0 gap-1 text-xs sm:grid-cols-[auto_minmax(0,1fr)] sm:gap-x-3">
        <dt className="text-muted-foreground">Was</dt>
        <dd className="min-w-0 break-all font-mono">
          {backup.root_name}: {backup.relative_path}
        </dd>
        <dt className="text-muted-foreground">Now</dt>
        <dd className="min-w-0 break-all font-mono">{backup.backup_path}</dd>
        {backup.size_bytes !== null && (
          <>
            <dt className="text-muted-foreground">Size</dt>
            <dd>{formatBytes(backup.size_bytes)}</dd>
          </>
        )}
      </dl>
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="outline" onClick={() => restore.mutate()} disabled={restore.isPending} aria-label={restore.isPending ? undefined : `Put back in the library: ${backup.title} (${backup.relative_path})`}>
          <ArchiveRestore aria-hidden /> {restore.isPending ? "Putting back…" : "Put back in the library"}
        </Button>
      </div>
    </li>
  );
}

/** Copies merges moved to the backup folder; each can go back to its library. */
function BackupList() {
  const backups = useInfiniteQuery({
    queryKey: queryKeys.duplicateBackups("backed_up"),
    queryFn: ({ pageParam }) => duplicatesApi.backups({ status: "backed_up", limit: PAGE, offset: pageParam }),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => {
      const loaded = pages.reduce((n, p) => n + p.items.length, 0);
      return loaded < last.total ? loaded : undefined;
    },
  });
  const first = backups.data?.pages[0];
  const items = backups.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <div className="grid min-w-0 gap-4">
      {first && (
        <p className="max-w-3xl text-sm text-muted-foreground text-pretty" data-testid="backup-folder">
          Copies a merge didn’t keep, moved out of the library so Sonara doesn’t scan them. Backup folder: <code className="break-all text-foreground">{first.folder}</code> (
          <Link href="/settings/duplicates" className="underline underline-offset-4">
            change
          </Link>
          ).
        </p>
      )}
      {first?.folder_problem && (
        <p role="alert" className="flex items-start gap-2 rounded-xl border border-warning/40 bg-warning/10 p-3 text-sm text-pretty">
          <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />
          <span>The backup folder can’t be used: {first.folder_problem} Merges leave the files in the library until it’s fixed.</span>
        </p>
      )}
      {backups.isPending ? (
        <ListSkeleton rows={3} />
      ) : backups.isError ? (
        <ErrorState error={backups.error} title="Couldn’t load the backed-up files" onRetry={() => void backups.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState
          icon={ArchiveRestore}
          title="No backed-up files"
          description="When you merge duplicates and choose to move the other copies (or Sonara does it automatically), or confirm a collection’s media cleanup, the files are listed here so you can put them back."
        />
      ) : (
        <>
          <p className="text-sm text-muted-foreground">
            {first!.total.toLocaleString()} file{first!.total === 1 ? "" : "s"}
          </p>
          <ul className="grid gap-3" aria-label="Backed-up files">
            {items.map((b) => (
              <BackupRow key={b.id} backup={b} />
            ))}
          </ul>
          {backups.hasNextPage && (
            <Button variant="outline" className="justify-self-start" onClick={() => void backups.fetchNextPage()} disabled={backups.isFetchingNextPage}>
              {backups.isFetchingNextPage ? "Loading…" : "Show more"}
            </Button>
          )}
        </>
      )}
    </div>
  );
}

function GroupList({ status, tier, relatedOff, moveByDefault }: { status: Status; tier: DuplicateTier | null; relatedOff: boolean; moveByDefault: boolean }) {
  const [merging, setMerging] = useState<DuplicateGroup | null>(null);
  const [lastResult, setLastResult] = useState<string | null>(null);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [bulk, setBulk] = useState(false);
  const refresh = useRefreshCatalog();
  const queryClient = useQueryClient();
  const groups = useInfiniteQuery({
    queryKey: queryKeys.duplicates(status, tier ?? "all"),
    queryFn: ({ pageParam }) => duplicatesApi.list({ status, tier: tier ?? undefined, limit: PAGE, offset: pageParam }),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => {
      const loaded = pages.reduce((n, p) => n + p.items.length, 0);
      return loaded < last.total ? loaded : undefined;
    },
  });
  const items = groups.data?.pages.flatMap((p) => p.items) ?? [];
  const total = groups.data?.pages[0]?.total ?? 0;
  // Picks only count while their group is listed (resolved ones drop out).
  const selected = items.filter((g) => picked.has(g.id));
  const mergeable = selected.filter((g) => canMergeInBulk(g));
  const warned = selected.filter((g) => canMerge(g) && !canMergeInBulk(g)).length;
  const pick = (id: string, on: boolean) =>
    setPicked((s) => {
      const next = new Set(s);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });
  const keepAll = useMutation({
    mutationFn: () => duplicatesApi.resolveMany({ group_ids: selected.map((g) => g.id), action: "keep_both" }),
    onSuccess: (result) => {
      void refresh();
      setPicked(new Set());
      const text = bulkResultText(result, "keep_both");
      toast.success(text);
      setLastResult(text);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save that.")),
  });
  const done = (text: string, moved: boolean) => {
    void refresh();
    if (moved) void queryClient.invalidateQueries({ queryKey: queryKeys.duplicateBackups("backed_up") });
    setPicked(new Set());
    setLastResult(text);
  };
  return (
    <div className="grid min-w-0 gap-4">
      {lastResult && (
        <div role="status" className="flex items-start gap-3 rounded-xl border border-success/40 bg-success/10 p-3 text-sm">
          <p className="min-w-0 flex-1">{lastResult}</p>
          <Button size="icon-sm" variant="ghost" aria-label="Dismiss" onClick={() => setLastResult(null)}>
            <X aria-hidden />
          </Button>
        </div>
      )}
      {groups.isPending ? (
        <ListSkeleton rows={3} />
      ) : groups.isError ? (
        <ErrorState error={groups.error} title="Couldn’t load duplicates" onRetry={() => void groups.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState icon={Copy} {...emptyText(status, tier, relatedOff)} />
      ) : (
        <>
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <p className="text-sm text-muted-foreground">
              {total.toLocaleString()} group{total === 1 ? "" : "s"}
            </p>
            {status === "open" && (
              <Button size="sm" variant="ghost" onClick={() => setPicked(selected.length === items.length ? new Set() : new Set(items.map((g) => g.id)))}>
                {selected.length === items.length ? "Clear selection" : `Select all ${items.length.toLocaleString()} shown`}
              </Button>
            )}
          </div>
          {status === "open" && selected.length > 0 && (
            // Resolve many at once; each group can still be resolved on its own below.
            <div role="region" aria-label="Selected groups" className="sticky top-2 z-10 flex min-w-0 flex-wrap items-center gap-2 rounded-xl border bg-card/95 p-2 shadow-sm backdrop-blur" data-testid="duplicate-selection">
              <span className="px-1 text-sm font-medium">{selected.length.toLocaleString()} selected</span>
              <Button size="sm" onClick={() => setBulk(true)} disabled={mergeable.length === 0}>
                <CheckCheck aria-hidden /> Keep suggested copies…
              </Button>
              <Button size="sm" variant="outline" onClick={() => keepAll.mutate()} disabled={keepAll.isPending}>
                <Copy aria-hidden /> {selected.every((g) => canMerge(g)) ? "Keep both" : "Keep both / dismiss"}
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setPicked(new Set())}>
                Clear
              </Button>
            </div>
          )}
          <ul className="grid gap-3" aria-label={`${status === "open" ? "Open" : "Resolved"} ${tier ? tierInfo(tier)!.label.toLowerCase() : "duplicates"}`}>
            {items.map((g) => (
              <GroupCard key={g.id} group={g} onMerge={() => setMerging(g)} selected={picked.has(g.id)} onSelect={status === "open" ? (on) => pick(g.id, on) : undefined} />
            ))}
          </ul>
          {groups.hasNextPage && (
            <Button variant="outline" className="justify-self-start" onClick={() => void groups.fetchNextPage()} disabled={groups.isFetchingNextPage}>
              {groups.isFetchingNextPage ? "Loading…" : "Show more"}
            </Button>
          )}
        </>
      )}
      {bulk && (
        <BulkResolveDialog
          groups={mergeable}
          related={selected.length - mergeable.length - warned}
          warned={warned}
          moveByDefault={moveByDefault}
          onClose={() => setBulk(false)}
          onDone={done}
        />
      )}
      {merging && (
        <MergeDialog
          group={merging}
          moveByDefault={moveByDefault}
          onClose={(result) => {
            setMerging(null);
            if (result) setLastResult(result);
          }}
        />
      )}
    </div>
  );
}

function duplicatesHref(status: Tab, tier: DuplicateTier | null): string {
  const q = new URLSearchParams();
  if (status !== "open") q.set("tab", status);
  if (tier && status !== "backups") q.set("tier", String(tier));
  const s = q.toString();
  return s ? `/library/duplicates?${s}` : "/library/duplicates";
}

export function DuplicatesManager() {
  const params = useSearchParams();
  const router = useRouter();
  const queryClient = useQueryClient();
  const user = useCurrentUser();
  const tab = params.get("tab");
  const status: Tab = tab === "resolved" || tab === "backups" ? tab : "open";
  const tier = parseTier(params.get("tier"));
  const listed: Status = status === "backups" ? "open" : status;
  const counts = useQuery({ queryKey: [...queryKeys.duplicates(listed), "counts"], queryFn: () => duplicatesApi.list({ status: listed, limit: 1 }) });
  const settings = useQuery({
    queryKey: queryKeys.settingsGroup("duplicates"),
    queryFn: () => settingsApi.get("duplicates"),
    enabled: hasPermission(user, "library.manage"),
  });
  const tiers = counts.data?.tiers;
  const moveByDefault = settings.data ? duplicateChoice(settings.data).moveFiles : false;
  const countText = (t: DuplicateTier | null) => {
    const n = tierCount(tiers, t);
    return n === undefined ? "" : ` (${n.toLocaleString()})`;
  };
  const selected = tier ? tierInfo(tier) : null;
  const scan = useMutation({
    mutationFn: duplicatesApi.scan,
    onSuccess: () => {
      toast.success("Scanning for duplicates in the background. New groups appear here when it finishes.");
      window.setTimeout(() => void queryClient.invalidateQueries({ queryKey: queryKeys.duplicatesAll }), 5000);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t start the duplicate scan.")),
  });
  return (
    <div className="grid min-w-0 gap-5 pt-4">
      <PageHeader
        title="Duplicates"
        description="The same recording more than once: identical files, the same sound (Chromaprint fingerprints), ISRC or MusicBrainz recording. Merging keeps one track; files are never deleted."
        className="pb-0"
        actions={
          <Button variant="outline" onClick={() => scan.mutate()} disabled={scan.isPending}>
            <ScanSearch aria-hidden /> {scan.isPending ? "Starting…" : "Scan for duplicates"}
          </Button>
        }
      />
      {/* Each tab owns a panel (Radix renders only the active one's content), so every trigger's aria-controls is valid. */}
      <Tabs value={status} onValueChange={(v) => router.replace(duplicatesHref(v === "resolved" || v === "backups" ? v : "open", tier), { scroll: false })} className="min-w-0 gap-3">
        <TabsList aria-label="Status">
          <TabsTrigger value="open">Open</TabsTrigger>
          <TabsTrigger value="resolved">Resolved</TabsTrigger>
          <TabsTrigger value="backups">Backed up</TabsTrigger>
        </TabsList>
        <TabsContent value="backups" className="min-w-0">
          <BackupList />
        </TabsContent>
        {STATUSES.map((st) => (
          <TabsContent key={st} value={st} className="min-w-0">
            <Tabs value={tier ? String(tier) : "all"} onValueChange={(v) => router.replace(duplicatesHref(st, parseTier(v)), { scroll: false })} className="min-w-0 gap-3">
              <TabsList aria-label="Kind of duplicate" className="scrollbar-thin h-9 w-full justify-start overflow-x-auto overflow-y-hidden sm:w-fit" data-testid="duplicate-tiers">
                <TabsTrigger value="all" className="flex-none">
                  All duplicates{countText(null)}
                </TabsTrigger>
                {DUPLICATE_TIERS.map((t) => (
                  <TabsTrigger key={t.tier} value={String(t.tier)} className="flex-none" data-testid={`duplicate-tier-${t.tier}`}>
                    {t.label}
                    {countText(t.tier)}
                  </TabsTrigger>
                ))}
              </TabsList>
              <p className="max-w-3xl text-sm text-muted-foreground text-pretty" data-testid="duplicate-tier-help">
                {selected
                  ? selected.description
                  : "Exact copies, identical recordings and probable duplicates, most certain first. Related versions are listed on their own tab because they aren’t duplicates."}
              </p>
              {TIER_VALUES.map((value) => (
                <TabsContent key={value} value={value} className="min-w-0 pt-2">
                  <GroupList status={st} tier={parseTier(value)} relatedOff={settings.data?.show_related === false} moveByDefault={moveByDefault} />
                </TabsContent>
              ))}
            </Tabs>
          </TabsContent>
        ))}
      </Tabs>
    </div>
  );
}

"use client";

import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Copy, Merge, ScanSearch, Star, X } from "lucide-react";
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
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { duplicatesApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { DuplicateGroup } from "@/lib/api/types";
import { compareQuality, confidenceText, duplicateKindLabel, memberReasons, mergeResultText, orderedMembers } from "@/lib/library/duplicates";
import { cn } from "@/lib/utils";
import { formatDuration, formatRelativeTime } from "@/lib/utils/format";

const PAGE = 25;
type Status = "open" | "resolved";

function MergeDialog({ group, onClose }: { group: DuplicateGroup; onClose: (result?: string) => void }) {
  const refresh = useRefreshCatalog();
  const [keep, setKeep] = useState(group.suggested_keep_track_id);
  const [removeFiles, setRemoveFiles] = useState(false);
  const members = orderedMembers(group);
  const keptTitle = members.find((m) => m.track.id === keep)?.track.title ?? "the kept track";
  const merge = useMutation({
    mutationFn: () => duplicatesApi.resolve(group.id, { action: "merge", keep_track_id: keep, remove_files: removeFiles }),
    onSuccess: (result) => {
      void refresh();
      const text = mergeResultText(result, removeFiles);
      toast.success(text, { duration: 10_000 });
      onClose(text);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t merge the duplicates.")),
  });
  return (
    <Dialog open onOpenChange={(o) => !o && !merge.isPending && onClose()}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-lg" data-testid="merge-duplicates">
        <DialogHeader>
          <DialogTitle>Merge duplicates</DialogTitle>
          <DialogDescription>Choose the track to keep. The suggested one has the best quality.</DialogDescription>
        </DialogHeader>
        <RadioGroup value={keep} onValueChange={setKeep} className="grid gap-2" aria-label="Track to keep">
          {members.map((m) => (
            <Label
              key={m.track.id}
              htmlFor={`keep-${m.track.id}`}
              className="flex cursor-pointer items-start gap-3 rounded-xl border p-3 font-normal has-[[data-state=checked]]:border-brand has-[[data-state=checked]]:bg-brand/5"
            >
              <RadioGroupItem id={`keep-${m.track.id}`} value={m.track.id} className="mt-0.5" />
              <span className="grid min-w-0 gap-0.5">
                <span className="flex flex-wrap items-center gap-1.5 text-sm font-medium">
                  <span className="break-words">{m.track.title}</span>
                  {m.track.id === group.suggested_keep_track_id && <Badge variant="secondary">Suggested</Badge>}
                </span>
                <span className="text-xs text-muted-foreground">
                  {compareQuality([m.track.format])[0].map((f) => f.label).join(" · ")} · {m.file_count} file{m.file_count === 1 ? "" : "s"}
                </span>
              </span>
            </Label>
          ))}
        </RadioGroup>
        <p className="text-sm text-muted-foreground text-pretty">
          Playlists, likes, ratings, play counts and listening history move to “{keptTitle}”. The other files stay in your library as extra files of it, so nothing is deleted.
        </p>
        <div className="flex items-start gap-2 rounded-xl border bg-background/40 p-3">
          <Checkbox id="remove-files" checked={removeFiles} onCheckedChange={(v) => setRemoveFiles(v === true)} className="mt-0.5" />
          <Label htmlFor="remove-files" className="grid gap-0.5 font-normal">
            <span className="text-sm font-medium">Also move the other files to Sonara’s trash folder</span>
            <span className="text-xs text-muted-foreground">
              They go to the trash folder in Sonara’s data directory, sorted by date, and can be moved back. Files in read-only libraries are never touched.
            </span>
          </Label>
        </div>
        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => onClose()} disabled={merge.isPending}>
            Cancel
          </Button>
          <Button type="button" onClick={() => merge.mutate()} disabled={merge.isPending}>
            <Merge aria-hidden /> {merge.isPending ? "Merging…" : "Merge"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function GroupCard({ group, onMerge }: { group: DuplicateGroup; onMerge: () => void }) {
  const refresh = useRefreshCatalog();
  const members = orderedMembers(group);
  const quality = compareQuality(members.map((m) => m.track.format));
  const keepBoth = useMutation({
    mutationFn: () => duplicatesApi.resolve(group.id, { action: "keep_both" }),
    onSuccess: () => {
      void refresh();
      toast.success("Kept both. They won’t be flagged as duplicates again.");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save that.")),
  });
  return (
    <li className="grid min-w-0 gap-3 rounded-2xl border bg-card p-4" data-testid="duplicate-group">
      <header className="flex min-w-0 flex-wrap items-center gap-2">
        <h2 className="text-sm font-semibold">{duplicateKindLabel(group.kind)}</h2>
        <span className="text-xs text-muted-foreground">{confidenceText(group.confidence)}</span>
        {group.status === "resolved" && (
          <Badge variant="outline">{group.resolution === "merged" ? "Merged" : "Kept both"}</Badge>
        )}
        <span className="ml-auto text-xs text-muted-foreground">
          {group.status === "resolved" && group.resolved_at ? `Resolved ${formatRelativeTime(group.resolved_at)}` : `Found ${formatRelativeTime(group.created_at)}`}
        </span>
      </header>
      <ul className="grid gap-2" aria-label="Tracks in this group">
        {members.map((m, i) => {
          const suggested = m.track.id === group.suggested_keep_track_id;
          return (
            <li key={m.track.id} className={cn("grid min-w-0 gap-1.5 rounded-xl border bg-background/40 p-3", suggested && "border-brand/40")}>
              <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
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
          <Button size="sm" onClick={onMerge}>
            <Merge aria-hidden /> Merge…
          </Button>
          <Button size="sm" variant="outline" onClick={() => keepBoth.mutate()} disabled={keepBoth.isPending} title="They’re not duplicates; don’t flag them again">
            <Copy aria-hidden /> Keep both
          </Button>
        </div>
      )}
    </li>
  );
}

function GroupList({ status }: { status: Status }) {
  const [merging, setMerging] = useState<DuplicateGroup | null>(null);
  const [lastResult, setLastResult] = useState<string | null>(null);
  const groups = useInfiniteQuery({
    queryKey: queryKeys.duplicates(status),
    queryFn: ({ pageParam }) => duplicatesApi.list({ status, limit: PAGE, offset: pageParam }),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => {
      const loaded = pages.reduce((n, p) => n + p.items.length, 0);
      return loaded < last.total ? loaded : undefined;
    },
  });
  const items = groups.data?.pages.flatMap((p) => p.items) ?? [];
  const total = groups.data?.pages[0]?.total ?? 0;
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
        <EmptyState
          icon={Copy}
          title={status === "open" ? "No duplicates found" : "Nothing resolved yet"}
          description={
            status === "open"
              ? "Tracks are flagged when they share an ISRC or MusicBrainz recording, or sound the same. Different versions (live, remix…) are never flagged."
              : "Duplicates you merge or keep appear here."
          }
        />
      ) : (
        <>
          <p className="text-sm text-muted-foreground">
            {total.toLocaleString()} group{total === 1 ? "" : "s"}
          </p>
          <ul className="grid gap-3" aria-label={status === "open" ? "Open duplicates" : "Resolved duplicates"}>
            {items.map((g) => (
              <GroupCard key={g.id} group={g} onMerge={() => setMerging(g)} />
            ))}
          </ul>
          {groups.hasNextPage && (
            <Button variant="outline" className="justify-self-start" onClick={() => void groups.fetchNextPage()} disabled={groups.isFetchingNextPage}>
              {groups.isFetchingNextPage ? "Loading…" : "Show more"}
            </Button>
          )}
        </>
      )}
      {merging && (
        <MergeDialog
          group={merging}
          onClose={(result) => {
            setMerging(null);
            if (result) setLastResult(result);
          }}
        />
      )}
    </div>
  );
}

export function DuplicatesManager() {
  const params = useSearchParams();
  const router = useRouter();
  const queryClient = useQueryClient();
  const status: Status = params.get("tab") === "resolved" ? "resolved" : "open";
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
        description="The same recording more than once: by ISRC, MusicBrainz recording or sound (Chromaprint fingerprints). Merging keeps one track and never deletes files unless you ask."
        className="pb-0"
        actions={
          <Button variant="outline" onClick={() => scan.mutate()} disabled={scan.isPending}>
            <ScanSearch aria-hidden /> {scan.isPending ? "Starting…" : "Scan for duplicates"}
          </Button>
        }
      />
      <Tabs value={status} onValueChange={(v) => router.replace(v === "resolved" ? "/library/duplicates?tab=resolved" : "/library/duplicates", { scroll: false })} className="min-w-0">
        <TabsList>
          <TabsTrigger value="open">Open</TabsTrigger>
          <TabsTrigger value="resolved">Resolved</TabsTrigger>
        </TabsList>
      </Tabs>
      <GroupList key={status} status={status} />
    </div>
  );
}

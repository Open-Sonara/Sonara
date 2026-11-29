"use client";

import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Check, RotateCcw, ShieldCheck, Trash2, Undo2 } from "lucide-react";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { inboxApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { InboxItem } from "@/lib/api/types";
import { candidateLabel, inboxDestinations, inboxReasonLabel, INBOX_REASONS, pickableCandidates, QUARANTINE_REASONS } from "@/lib/inbox/inbox";
import { scorePercent } from "@/lib/library/recognition";
import { formatRelativeTime } from "@/lib/utils/format";
import { ItemFacts, LibraryTrackLink, useLibraryRoots } from "./inbox-shared";

const PAGE = 50;
const AUTOMATIC = "automatic";

function useRefreshInbox() {
  const queryClient = useQueryClient();
  return () => void queryClient.invalidateQueries({ queryKey: queryKeys.inboxAll });
}

function RetryDialog({ item, onClose }: { item: InboxItem; onClose: () => void }) {
  const refresh = useRefreshInbox();
  const roots = useLibraryRoots();
  const destinations = inboxDestinations(roots.data?.items ?? []);
  const [title, setTitle] = useState("");
  const [artist, setArtist] = useState("");
  const [album, setAlbum] = useState("");
  const [root, setRoot] = useState(AUTOMATIC);
  const [allowDuplicate, setAllowDuplicate] = useState(false);
  const [allowUnidentified, setAllowUnidentified] = useState(false);
  const retry = useMutation({
    mutationFn: () =>
      inboxApi.retry(item.id, {
        title: title.trim() || undefined,
        artist: artist.trim() || undefined,
        album: album.trim() || undefined,
        root_id: root === AUTOMATIC ? undefined : root,
        allow_duplicate: allowDuplicate,
        allow_unidentified: allowUnidentified,
      }),
    onSuccess: (result) => {
      refresh();
      if (result.status === "imported") toast.success("Imported into your library.");
      else toast.warning(`Still in quarantine: ${inboxReasonLabel(result.reason) || "it couldn’t be imported"}.`, { description: result.error ?? undefined });
      onClose();
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t try that file again.")),
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    retry.mutate();
  };
  return (
    <Dialog open onOpenChange={(o) => !o && !retry.isPending && onClose()}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-lg" data-testid="inbox-retry-dialog">
        <form onSubmit={submit} className="grid gap-4">
          <DialogHeader>
            <DialogTitle>Try again</DialogTitle>
            <DialogDescription>Process this file again. Details you enter become the track’s identity; leave them empty to use what the file says.</DialogDescription>
          </DialogHeader>
          <div className="grid gap-3">
            <FormField label="Title" optional>
              {(control) => <Input {...control} value={title} onChange={(e) => setTitle(e.target.value)} maxLength={500} />}
            </FormField>
            <FormField label="Artist" optional>
              {(control) => <Input {...control} value={artist} onChange={(e) => setArtist(e.target.value)} maxLength={500} />}
            </FormField>
            <FormField label="Album" optional>
              {(control) => <Input {...control} value={album} onChange={(e) => setAlbum(e.target.value)} maxLength={500} />}
            </FormField>
            <FormField label="Destination library" hint={destinations.length === 0 ? "No enabled, writable managed library exists, so the file can’t be imported yet." : undefined}>
              {(control) => (
                <SelectField
                  {...control}
                  value={root}
                  onValueChange={setRoot}
                  options={[{ value: AUTOMATIC, label: "Automatic (routing rules, then the default)" }, ...destinations.map((r) => ({ value: r.id, label: r.name }))]}
                />
              )}
            </FormField>
            <div className="flex items-start gap-2">
              <Checkbox id="allow-duplicate" checked={allowDuplicate} onCheckedChange={(v) => setAllowDuplicate(v === true)} className="mt-0.5" />
              <Label htmlFor="allow-duplicate" className="grid gap-0.5 font-normal">
                <span className="text-sm font-medium">Import even if it’s a duplicate</span>
                <span className="text-xs text-muted-foreground">It then appears on the duplicates page.</span>
              </Label>
            </div>
            <div className="flex items-start gap-2">
              <Checkbox id="allow-unidentified" checked={allowUnidentified} onCheckedChange={(v) => setAllowUnidentified(v === true)} className="mt-0.5" />
              <Label htmlFor="allow-unidentified" className="grid gap-0.5 font-normal">
                <span className="text-sm font-medium">Import even if it can’t be identified</span>
                <span className="text-xs text-muted-foreground">It’s filed with the “unidentified” template.</span>
              </Label>
            </div>
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={retry.isPending}>
              Cancel
            </Button>
            <Button type="submit" disabled={retry.isPending}>
              <RotateCcw aria-hidden /> {retry.isPending ? "Trying…" : "Try again"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function DeleteDialog({ item, onClose }: { item: InboxItem; onClose: () => void }) {
  const refresh = useRefreshInbox();
  const [sure, setSure] = useState(false);
  const remove = useMutation({
    mutationFn: () => inboxApi.deleteFile(item.id),
    onSuccess: () => {
      refresh();
      toast.success("The file was deleted.");
      onClose();
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t delete the file.")),
  });
  return (
    <Dialog open onOpenChange={(o) => !o && !remove.isPending && onClose()}>
      <DialogContent className="sm:max-w-lg" data-testid="inbox-delete-dialog">
        <DialogHeader>
          <DialogTitle>Delete this file permanently?</DialogTitle>
          <DialogDescription>
            The file is removed from the quarantine folder and from the disk. It doesn’t go to a trash folder and can’t be recovered by Sonara.
          </DialogDescription>
        </DialogHeader>
        <p className="min-w-0 rounded-lg border bg-background/40 px-3 py-2 font-mono text-xs break-all">{item.quarantine_path ?? item.source_path}</p>
        <div className="flex items-start gap-2">
          <Checkbox id="confirm-delete" checked={sure} onCheckedChange={(v) => setSure(v === true)} className="mt-0.5" />
          <Label htmlFor="confirm-delete" className="text-sm font-normal">
            I understand this file will be gone for good.
          </Label>
        </div>
        <DialogFooter>
          <Button type="button" variant="outline" onClick={onClose} disabled={remove.isPending}>
            Cancel
          </Button>
          <Button type="button" variant="destructive" disabled={!sure || remove.isPending} onClick={() => remove.mutate()}>
            <Trash2 aria-hidden /> {remove.isPending ? "Deleting…" : "Delete permanently"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function QuarantineItem({ item, onRetry, onDelete }: { item: InboxItem; onRetry: () => void; onDelete: () => void }) {
  const refresh = useRefreshInbox();
  const roots = useLibraryRoots();
  const restore = useMutation({
    mutationFn: () => inboxApi.restore(item.id),
    onSuccess: () => {
      refresh();
      toast.success("Back in the inbox. It’s processed again on the next run.");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t put the file back.")),
  });
  const review = useMutation({
    mutationFn: (key: string) => inboxApi.review(item.id, { candidate: key }),
    onSuccess: (result) => {
      refresh();
      if (result.status === "imported") toast.success("Imported with the details of the match you picked.");
      else toast.warning(`Still in quarantine: ${inboxReasonLabel(result.reason) || "it couldn’t be imported"}.`, { description: result.error ?? undefined });
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t use that match.")),
  });
  const candidates = pickableCandidates(item);
  const name = item.source_path.split(/[/\\]/).pop() || item.source_path;
  return (
    <li className="grid min-w-0 gap-3 rounded-2xl border bg-card p-4" data-testid="quarantine-item">
      <header className="flex min-w-0 flex-wrap items-center gap-2">
        <h3 className="min-w-0 text-sm font-semibold break-all">{name}</h3>
        <span className="rounded-full border px-2 py-px text-[0.7rem]">{inboxReasonLabel(item.reason)}</span>
        <span className="ml-auto text-xs text-muted-foreground">{formatRelativeTime(item.updated_at)}</span>
      </header>
      <ItemFacts item={item} roots={roots.data?.items} />
      {item.duplicate_of_track_id && (
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
          <span>The same music is already in your library.</span>
          <LibraryTrackLink trackId={item.duplicate_of_track_id}>Show it</LibraryTrackLink>
        </div>
      )}
      {candidates.length > 0 && (
        <div className="grid gap-1.5">
          <p className="text-xs font-medium">Possible matches: pick the right one to import the file with its details</p>
          <ul className="grid gap-1" aria-label="Possible matches" data-testid="quarantine-candidates">
            {candidates.map((c) => (
              <li key={c.key} className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 rounded-lg border bg-background/40 px-3 py-1.5 text-xs">
                <span className="font-medium break-words">{c.title ?? "Unknown title"}</span>
                <span className="text-muted-foreground break-words">{[c.artist, c.album].filter(Boolean).join(" · ")}</span>
                <span className="ml-auto flex items-center gap-2">
                  {typeof c.score === "number" && <span className="font-mono tabular-nums">{scorePercent(c.score)}</span>}
                  <Button size="xs" variant="outline" onClick={() => review.mutate(c.key)} disabled={review.isPending} aria-label={`Use ${candidateLabel(c)}`}>
                    <Check aria-hidden /> {review.isPending && review.variables === c.key ? "Importing…" : "Use this"}
                  </Button>
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
      <div className="flex flex-wrap gap-2">
        <Button size="sm" onClick={onRetry}>
          <RotateCcw aria-hidden /> Retry…
        </Button>
        <Button size="sm" variant="outline" onClick={() => restore.mutate()} disabled={restore.isPending}>
          <Undo2 aria-hidden /> {restore.isPending ? "Restoring…" : "Restore to inbox"}
        </Button>
        <Button size="sm" variant="ghost" className="text-destructive" onClick={onDelete}>
          <Trash2 aria-hidden /> Delete file…
        </Button>
      </div>
    </li>
  );
}

export function QuarantineList() {
  const [reason, setReason] = useState<string>("all");
  const [retrying, setRetrying] = useState<InboxItem | null>(null);
  const [deleting, setDeleting] = useState<InboxItem | null>(null);
  const items = useInfiniteQuery({
    queryKey: queryKeys.inboxItems(`quarantined:${reason}`),
    queryFn: ({ pageParam }) => inboxApi.items({ status: "quarantined", reason: reason === "all" ? undefined : reason, limit: PAGE, offset: pageParam }),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => {
      const loaded = pages.reduce((n, p) => n + p.items.length, 0);
      return loaded < last.total ? loaded : undefined;
    },
  });
  const list = items.data?.pages.flatMap((p) => p.items) ?? [];
  const total = items.data?.pages[0]?.total ?? 0;
  return (
    <div className="grid min-w-0 gap-4" data-testid="quarantine">
      <p className="max-w-3xl text-sm text-muted-foreground text-pretty">
        Files Sonara couldn’t file safely. Pick one of the suggested matches, retry them with the right details, put them back where they came from, or delete them. Nothing here is
        deleted unless you ask. Files waiting for a library that can receive them stay in the inbox instead.
      </p>
      <FormField label="Reason" className="max-w-xs">
        {(control) => (
          <SelectField
            {...control}
            value={reason}
            onValueChange={setReason}
            options={[{ value: "all", label: "All reasons" }, ...QUARANTINE_REASONS.map((value) => ({ value, label: INBOX_REASONS[value].label }))]}
          />
        )}
      </FormField>
      {items.isPending ? (
        <ListSkeleton rows={2} />
      ) : items.isError ? (
        <ErrorState error={items.error} title="Couldn’t load the quarantine" onRetry={() => void items.refetch()} />
      ) : list.length === 0 ? (
        <EmptyState
          icon={ShieldCheck}
          title={reason === "all" ? "Quarantine is empty" : `Nothing quarantined as “${inboxReasonLabel(reason)}”`}
          description="Files that can’t be identified (or only uncertainly), are damaged or unsupported, or would be duplicates or conflicts wait here for you."
        />
      ) : (
        <>
          <p className="text-sm text-muted-foreground">
            {total.toLocaleString()} file{total === 1 ? "" : "s"}
          </p>
          <ul className="grid gap-3" aria-label="Quarantined files">
            {list.map((item) => (
              <QuarantineItem key={item.id} item={item} onRetry={() => setRetrying(item)} onDelete={() => setDeleting(item)} />
            ))}
          </ul>
          {items.hasNextPage && (
            <Button variant="outline" className="justify-self-start" onClick={() => void items.fetchNextPage()} disabled={items.isFetchingNextPage}>
              {items.isFetchingNextPage ? "Loading…" : "Show more"}
            </Button>
          )}
        </>
      )}
      {retrying && <RetryDialog item={retrying} onClose={() => setRetrying(null)} />}
      {deleting && <DeleteDialog item={deleting} onClose={() => setDeleting(null)} />}
    </div>
  );
}

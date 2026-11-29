"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BookmarkPlus, Download, ExternalLink, Link2, Loader2, Pencil, RotateCcw, Search, Trash2, X } from "lucide-react";
import Link from "next/link";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { DemoAware } from "@/components/demo/demo-reason";
import { PageHeader } from "@/components/layout/page-header";
import { ToneBadge } from "@/components/ui/tone-badge";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { Textarea } from "@/components/ui/textarea";
import { discoveryApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { WishlistEntry, WishlistSourceCandidate } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { matchWords, WISHLIST_ORIGINS, WISHLIST_STATUS, wishlistActions, wishlistBusy } from "@/lib/discovery/external";
import { formatDateTime } from "@/lib/utils/format";

export const WISHLIST_KEY = ["me", "wishlist"] as const;

function AddByHand() {
  const queryClient = useQueryClient();
  const [title, setTitle] = useState("");
  const [artists, setArtists] = useState("");
  const [album, setAlbum] = useState("");
  const [error, setError] = useState<string | null>(null);
  const add = useMutation({
    mutationFn: () => discoveryApi.addWishlist({ title: title.trim(), artists: artists.split(",").map((a) => a.trim()).filter(Boolean), album: album.trim() || null }),
    onSuccess: (entry) => {
      void queryClient.invalidateQueries({ queryKey: WISHLIST_KEY });
      toast.success(`“${entry.title}” is on your wishlist.`);
      setTitle("");
      setArtists("");
      setAlbum("");
    },
    onError: (e) => setError(isApiError(e) && Object.keys(e.fields).length ? Object.values(e.fields)[0]?.[0] ?? errorMessage(e) : errorMessage(e, "Couldn’t add it.")),
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    if (!title.trim()) return setError("Enter a title.");
    if (!artists.trim()) return setError("Enter at least one artist.");
    add.mutate();
  };
  return (
    <form onSubmit={submit} noValidate className="grid gap-3 rounded-2xl border bg-card p-4 sm:grid-cols-[1fr_1fr_1fr_auto] sm:items-end" data-testid="wishlist-add">
      <FormField label="Title">{(c) => <Input {...c} value={title} onChange={(e) => setTitle(e.target.value)} maxLength={500} />}</FormField>
      <FormField label="Artists" hint="Separate several with commas.">
        {(c) => <Input {...c} value={artists} onChange={(e) => setArtists(e.target.value)} maxLength={500} />}
      </FormField>
      <FormField label="Album" optional>
        {(c) => <Input {...c} value={album} onChange={(e) => setAlbum(e.target.value)} maxLength={500} />}
      </FormField>
      <Button type="submit" disabled={add.isPending}>
        <BookmarkPlus aria-hidden /> Add
      </Button>
      {error && (
        <p role="alert" className="text-sm text-destructive sm:col-span-4">
          {error}
        </p>
      )}
    </form>
  );
}

function AcquireDialog({ entry, onClose }: { entry: WishlistEntry; onClose: () => void }) {
  const queryClient = useQueryClient();
  const [url, setUrl] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const go = useMutation({
    mutationFn: () => discoveryApi.acquire(entry.id, url.trim() || null),
    onSuccess: (done) => {
      void queryClient.invalidateQueries({ queryKey: WISHLIST_KEY });
      toast.success(`${WISHLIST_STATUS[done.status]?.label ?? done.status}${done.message ? `: ${done.message}` : "."}`);
      onClose();
    },
    onError: (e) => setProblem(isApiError(e) && Object.keys(e.fields).length ? Object.values(e.fields)[0]?.[0] ?? errorMessage(e) : errorMessage(e, "Couldn’t request it.")),
  });
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-md" data-testid="wishlist-acquire">
        <DialogHeader>
          <DialogTitle>Request “{entry.title}”</DialogTitle>
          <DialogDescription>It goes through your download settings: authorized sources, approvals and duplicate checks apply.</DialogDescription>
        </DialogHeader>
        {entry.source_url && (
          <p className="text-sm break-all">
            Found source:{" "}
            <a href={entry.source_url} target="_blank" rel="noopener noreferrer" className="text-brand-text underline-offset-4 hover:underline">
              {entry.source_url}
            </a>
          </p>
        )}
        <FormField label="Or use this address" optional hint="A link from an authorized source.">
          {(c) => <Input {...c} type="url" inputMode="url" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://…" />}
        </FormField>
        {problem && (
          <p role="alert" className="text-sm text-destructive">
            {problem}
          </p>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button onClick={() => go.mutate()} disabled={go.isPending || (!entry.source_url && !url.trim())}>
            <Download aria-hidden /> Request
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function NoteDialog({ entry, onClose }: { entry: WishlistEntry; onClose: () => void }) {
  const queryClient = useQueryClient();
  const [note, setNote] = useState(entry.note ?? "");
  const save = useMutation({
    mutationFn: () => discoveryApi.updateWishlist(entry.id, { note: note.trim() || null }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: WISHLIST_KEY });
      onClose();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save the note.")),
  });
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-md" data-testid="wishlist-note">
        <DialogHeader>
          <DialogTitle>Note for “{entry.title}”</DialogTitle>
          <DialogDescription>Only you see it.</DialogDescription>
        </DialogHeader>
        <Textarea value={note} onChange={(e) => setNote(e.target.value)} maxLength={2000} rows={4} aria-label="Note" />
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button onClick={() => save.mutate()} disabled={save.isPending}>
            Save note
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** Every source the last search found: authorized ones can be requested, the others say why not. */
function SourceList({ entry, canAcquire }: { entry: WishlistEntry; canAcquire: boolean }) {
  const queryClient = useQueryClient();
  const request = useMutation({
    mutationFn: (c: WishlistSourceCandidate) => discoveryApi.acquire(entry.id, c.url),
    onSuccess: (done) => {
      void queryClient.invalidateQueries({ queryKey: WISHLIST_KEY });
      toast.success(`${WISHLIST_STATUS[done.status]?.label ?? done.status}${done.message ? `: ${done.message}` : "."}`);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t request it.")),
  });
  const found = entry.source_candidates ?? [];
  if (found.length === 0) return null;
  const open = ["source_available", "unavailable", "interested"].includes(entry.status);
  return (
    <details className="text-xs" data-testid="wishlist-sources">
      <summary className="cursor-pointer text-muted-foreground">
        Sources found ({found.length}){entry.searched_at ? ` · ${formatDateTime(entry.searched_at)}` : ""}
      </summary>
      <ul className="mt-1 grid gap-1">
        {found.map((c) => (
          <li key={c.url} className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 rounded-lg border px-2 py-1.5" data-testid="wishlist-source">
            <span className="min-w-0 flex-1 basis-48 truncate">
              <span className="font-medium">{c.title}</span>
              <span className="text-muted-foreground"> · {[c.channel, c.provider_name].filter(Boolean).join(" · ")} · {matchWords(c.score)}</span>
            </span>
            {c.authorized ? <ToneBadge tone="good">Authorized</ToneBadge> : <ToneBadge tone="neutral">{c.note ?? "Not authorized"}</ToneBadge>}
            <a href={c.url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 underline-offset-4 hover:underline">
              <ExternalLink className="size-3" aria-hidden /> Open
            </a>
            {c.authorized && canAcquire && open && (
              <Button size="xs" variant="outline" onClick={() => request.mutate(c)} disabled={request.isPending}>
                <Download aria-hidden /> Request this one
              </Button>
            )}
          </li>
        ))}
      </ul>
    </details>
  );
}

function EntryRow({ entry }: { entry: WishlistEntry }) {
  const queryClient = useQueryClient();
  const user = useCurrentUser();
  const allowed = wishlistActions(entry.status, { canAcquire: hasPermission(user, "acquisition.request") });
  const [dialog, setDialog] = useState<"acquire" | "note" | "delete" | null>(null);
  const refresh = () => void queryClient.invalidateQueries({ queryKey: WISHLIST_KEY });
  const find = useMutation({
    mutationFn: () => discoveryApi.findSource(entry.id),
    onSuccess: (done) => {
      refresh();
      if (done.status === "searching") toast.info("Searching authorized sources. The result shows here in a moment.");
      else if (done.status === "source_available") toast.success("Found a source. Request it when you’re ready.");
      else toast.info(done.message || WISHLIST_STATUS[done.status]?.label || done.status);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t look for sources.")),
  });
  const setStatus = useMutation({
    mutationFn: (status: "interested" | "dismissed") => discoveryApi.updateWishlist(entry.id, { status }),
    onSuccess: refresh,
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change it.")),
  });
  const status = WISHLIST_STATUS[entry.status] ?? { label: entry.status, tone: "neutral" as const };
  return (
    <li className="flex min-w-0 flex-wrap items-start gap-3 rounded-xl border bg-card p-3" data-testid="wishlist-entry">
      <Artwork src={entry.recording?.artwork_url ?? entry.track?.artwork_url ?? null} alt="" className="size-14" rounded="rounded-lg" sizes="56px" />
      <div className="grid min-w-0 flex-1 basis-56 gap-1">
        <p className="min-w-0 truncate font-medium">
          {entry.track ? (
            <Link href={`/tracks/${entry.track.id}`} className="hover:underline">
              {entry.title}
            </Link>
          ) : (
            entry.title
          )}
        </p>
        <p className="truncate text-xs text-muted-foreground">{[entry.artists.join(", "), entry.album].filter(Boolean).join(" · ")}</p>
        <div className="flex flex-wrap items-center gap-1.5">
          <ToneBadge tone={status.tone}>{status.label}</ToneBadge>
          <span className="text-xs text-muted-foreground">
            {WISHLIST_ORIGINS[entry.origin] ?? entry.origin}
            {entry.related_track_id && entry.origin === "original" ? (
              <>
                {" "}
                (
                <Link href={`/tracks/${entry.related_track_id}`} className="underline-offset-4 hover:underline">
                  the version
                </Link>
                )
              </>
            ) : null}{" "}
            · {formatDateTime(entry.created_at)}
          </span>
        </div>
        {entry.status === "searching" ? (
          <p role="status" className="flex items-center gap-1.5 text-xs text-muted-foreground" data-testid="wishlist-searching">
            <Loader2 className="size-3 animate-spin motion-reduce:animate-none" aria-hidden /> Searching sources…
          </p>
        ) : (
          entry.message && <p className="text-xs text-muted-foreground" data-testid="wishlist-message">{entry.message}</p>
        )}
        <SourceList entry={entry} canAcquire={hasPermission(user, "acquisition.request")} />
        {entry.note && <p className="text-xs italic">“{entry.note}”</p>}
        {(entry.source_url || (entry.recording?.links.length ?? 0) > 0) && (
          <p className="flex flex-wrap gap-x-3 text-xs">
            {entry.source_url && (
              <a href={entry.source_url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-brand-text underline-offset-4 hover:underline">
                <Link2 className="size-3" aria-hidden /> Source found
              </a>
            )}
            {entry.recording?.links.map((l) => (
              <a key={l.url} href={l.url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 underline-offset-4 hover:underline">
                <ExternalLink className="size-3" aria-hidden /> {l.name}
              </a>
            ))}
          </p>
        )}
      </div>
      <div className="flex flex-wrap gap-1">
        {allowed.includes("find_source") && (
          <DemoAware feature="acquisition">
            {(demo) => (
              <Button size="sm" variant="outline" onClick={() => find.mutate()} disabled={find.isPending || demo.disabled} aria-describedby={demo["aria-describedby"]}>
                <Search aria-hidden /> {find.isPending ? "Looking…" : "Find source"}
              </Button>
            )}
          </DemoAware>
        )}
        {(allowed.includes("acquire") || allowed.includes("acquire_url")) && (
          <Button size="sm" variant="outline" onClick={() => setDialog("acquire")}>
            <Download aria-hidden /> Request
          </Button>
        )}
        {allowed.includes("note") && (
          <Button size="icon-sm" variant="ghost" aria-label={`Note for ${entry.title}`} onClick={() => setDialog("note")}>
            <Pencil aria-hidden />
          </Button>
        )}
        {allowed.includes("dismiss") && (
          <Button size="icon-sm" variant="ghost" aria-label={`Dismiss ${entry.title}`} onClick={() => setStatus.mutate("dismissed")} disabled={setStatus.isPending}>
            <X aria-hidden />
          </Button>
        )}
        {allowed.includes("restore") && (
          <Button size="sm" variant="ghost" onClick={() => setStatus.mutate("interested")} disabled={setStatus.isPending}>
            <RotateCcw aria-hidden /> Restore
          </Button>
        )}
        {allowed.includes("delete") && (
          <Button size="icon-sm" variant="ghost" className="text-destructive" aria-label={`Delete ${entry.title}`} onClick={() => setDialog("delete")}>
            <Trash2 aria-hidden />
          </Button>
        )}
      </div>
      {dialog === "acquire" && <AcquireDialog entry={entry} onClose={() => setDialog(null)} />}
      {dialog === "note" && <NoteDialog entry={entry} onClose={() => setDialog(null)} />}
      <ConfirmDialog
        open={dialog === "delete"}
        onOpenChange={(o) => !o && setDialog(null)}
        title={`Delete “${entry.title}” from your wishlist?`}
        description="Nothing in your library changes."
        confirmLabel="Delete"
        destructive
        onConfirm={async () => {
          await discoveryApi.removeWishlist(entry.id);
          refresh();
        }}
      />
    </li>
  );
}

/** The wishlist (`/wishlist`): music you want, and where it is on its way into the library. */
export function WishlistPage() {
  const list = useQuery({
    queryKey: WISHLIST_KEY,
    queryFn: () => discoveryApi.wishlist(),
    refetchInterval: (q) => (wishlistBusy((q.state.data?.items ?? []).map((i) => i.status)) ? 5000 : false),
  });
  const items = list.data?.items ?? [];
  const open = items.filter((i) => i.status !== "dismissed");
  const dismissed = items.filter((i) => i.status === "dismissed");
  return (
    <div className="grid min-w-0 gap-5 pt-4" data-testid="wishlist-page">
      <PageHeader title="Wishlist" description="Music you want that isn’t in your library yet. Entries resolve on their own when matching music arrives, however it gets there." className="pb-0" />
      <AddByHand />
      {list.isPending ? (
        <Skeleton className="h-40" />
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load your wishlist" onRetry={() => void list.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState icon={BookmarkPlus} title="Your wishlist is empty" description="Save suggestions from Discover, missing originals of versions you play, or add something by hand above." />
      ) : (
        <>
          <ul className="grid gap-2" data-testid="wishlist-list" aria-label="Wishlist">
            {open.map((e) => (
              <EntryRow key={e.id} entry={e} />
            ))}
          </ul>
          {dismissed.length > 0 && (
            <section aria-labelledby="dismissed-title" className="grid gap-2">
              <h2 id="dismissed-title" className="text-sm font-semibold text-muted-foreground">
                Dismissed ({dismissed.length})
              </h2>
              <ul className="grid gap-2" aria-label="Dismissed">
                {dismissed.map((e) => (
                  <EntryRow key={e.id} entry={e} />
                ))}
              </ul>
            </section>
          )}
        </>
      )}
    </div>
  );
}

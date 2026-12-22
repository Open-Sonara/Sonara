"use client";

/**
 * Sonara Visualizer (Phase 44), U2: `/visualizer/collections`. Sets of presets that take turns, one's own and those shared
 * here: which is the rotation (what plays when nothing else was chosen), where each plays by itself, and everything one
 * can do with one from its menu. A new one gets a name, then its page.
 */
import { Copy, Download, FileUp, Library, MoreHorizontal, Play, Plus, Repeat, Share2, Trash2, Users } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { useThemes } from "@/components/layout/theme-bridge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { DEMO_REASON } from "@/lib/auth/demo";
import { useDemoRestriction } from "@/lib/auth/use-demo";
import { collectionExportHref } from "@/lib/viz-app/center/api";
import { collectionSummary, placesWords } from "@/lib/viz-app/center/collections";
import { useCanStartCollections } from "@/lib/viz-app/center/hooks";
import { startCollection } from "@/lib/viz-app/center/start";
import type { VizCollection } from "@/lib/viz-app/center/types";
import { useCollections, useCopyCollection, useCreateCollection, useDeleteCollection, useSaveCollection } from "@/lib/viz-app/center/use-collections";
import { useVizCapabilities } from "@/lib/viz-app/use-visualizer";
import { ImportDialog } from "../presets/import-dialog";
import { PresetPicture } from "../preset-picture";

export const collectionHref = (id: string) => `/visualizer/collections/${encodeURIComponent(id)}`;

/** Up to four stills of what's in it. */
export function CollectionMosaic({ collection, className }: { collection: Pick<VizCollection, "previews">; className?: string }) {
  const four = collection.previews.slice(0, 4);
  if (four.length < 4) return <PresetPicture url={four[0]?.preview_url ?? null} sizes="16rem" className={className} />;
  return (
    <div className={`grid aspect-video grid-cols-2 grid-rows-2 gap-px overflow-hidden rounded-lg bg-muted ${className ?? ""}`}>
      {four.map((p) => (
        <PresetPicture key={p.ref} url={p.preview_url} sizes="8rem" className="rounded-none" />
      ))}
    </div>
  );
}

function CollectionMenu({ collection, canEdit }: { collection: VizCollection; canEdit: boolean }) {
  const save = useSaveCollection();
  const copy = useCopyCollection();
  const remove = useDeleteCollection();
  const canPlay = useCanStartCollections();
  const shareDemo = useDemoRestriction("public_sharing");
  const own = collection.mine && canEdit;
  return (
    <DropdownMenu modal={false}>
      <DropdownMenuTrigger asChild>
        <Button variant="ghost" size="icon-sm" className="relative z-10 rounded-full" aria-label={`More for ${collection.name}`} data-testid="viz-collection-menu">
          <MoreHorizontal aria-hidden />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-60">
        {canPlay && (
          <DropdownMenuItem onSelect={() => void startCollection(collection.id)}>
            <Play aria-hidden />
            Play now
          </DropdownMenuItem>
        )}
        {own && (
          <DropdownMenuItem
            onSelect={() =>
              save.mutate({
                id: collection.id,
                changes: {
                  version: collection.version,
                  rotation: !collection.rotation,
                },
              })
            }
            data-testid="viz-collection-rotation"
          >
            <Repeat aria-hidden />
            {collection.rotation ? "Stop using it for rotation" : "Use it for rotation"}
          </DropdownMenuItem>
        )}
        {own && (
          <DropdownMenuItem
            disabled={collection.visibility === "private" && Boolean(shareDemo)}
            title={collection.visibility === "private" && shareDemo ? DEMO_REASON : undefined}
            onSelect={() =>
              save.mutate({
                id: collection.id,
                changes: {
                  version: collection.version,
                  visibility: collection.visibility === "server" ? "private" : "server",
                },
              })
            }
          >
            {collection.visibility === "server" ? <Users aria-hidden /> : <Share2 aria-hidden />}
            {collection.visibility === "server" ? "Stop sharing" : "Share on this server"}
          </DropdownMenuItem>
        )}
        {canEdit && (
          <DropdownMenuItem onSelect={() => copy.mutate(collection)}>
            <Copy aria-hidden />
            Duplicate
          </DropdownMenuItem>
        )}
        <DropdownMenuItem asChild>
          <a href={collectionExportHref(collection.id)} download>
            <Download aria-hidden />
            Export as a file
          </a>
        </DropdownMenuItem>
        {own && (
          <>
            <DropdownMenuSeparator />
            <DropdownMenuItem variant="destructive" onSelect={() => remove.mutate(collection)} data-testid="viz-collection-delete">
              <Trash2 aria-hidden />
              Delete
            </DropdownMenuItem>
          </>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

function CollectionCard({ collection, canEdit }: { collection: VizCollection; canEdit: boolean }) {
  // Themes by name, not by id (the list is asked once for all cards, and only when one of them names a theme).
  const themes = useThemes(collection.themes.length > 0);
  const places = placesWords(collection, (id) => themes.data?.items.find((t) => t.id === id)?.name ?? "a theme that isn’t installed");
  return (
    <article className="group relative grid min-w-0 content-start gap-2" data-testid="viz-collection" data-id={collection.id}>
      <div className="relative">
        <CollectionMosaic collection={collection} />
        {collection.rotation && <span className="absolute top-2 left-2 rounded-full bg-background/85 px-2 py-0.5 text-xs font-medium shadow-sm">Rotation</span>}
      </div>
      <div className="flex min-w-0 items-start gap-1">
        <div className="grid min-w-0 flex-1 gap-0.5">
          <h3 className="min-w-0 text-sm font-medium">
            <Link href={collectionHref(collection.id)} className="block truncate rounded-sm outline-none after:absolute after:inset-0 hover:underline focus-visible:ring-2 focus-visible:ring-ring">
              {collection.name}
            </Link>
          </h3>
          <p className="text-xs text-muted-foreground">{collectionSummary(collection)}</p>
          {places && <p className="truncate text-xs text-muted-foreground">{places}</p>}
          {(!collection.mine || collection.visibility === "server" || collection.package?.update) && (
            <ul className="mt-1 flex flex-wrap gap-1" aria-label="About it">
              {!collection.mine && (
                <li>
                  <ToneBadge tone="neutral" className="px-1.5 font-normal">
                    {collection.shared_by ? `Shared by ${collection.shared_by}` : "Shared here"}
                  </ToneBadge>
                </li>
              )}
              {collection.mine && collection.visibility === "server" && (
                <li>
                  <ToneBadge tone="neutral" className="px-1.5 font-normal">
                    Shared here
                  </ToneBadge>
                </li>
              )}
              {collection.mine && collection.package?.update && (
                <li>
                  <ToneBadge tone="warning" className="px-1.5 font-normal">
                    Update: {collection.package.update}
                  </ToneBadge>
                </li>
              )}
            </ul>
          )}
        </div>
        <CollectionMenu collection={collection} canEdit={canEdit} />
      </div>
    </article>
  );
}

function NewCollection({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  const router = useRouter();
  const create = useCreateCollection();
  const [name, setName] = useState("");
  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    if (!name.trim()) return;
    create.mutate({ name: name.trim() }, { onSuccess: (saved) => router.push(collectionHref(saved.id)) });
  };
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">
        <form onSubmit={submit} className="grid gap-4">
          <DialogHeader>
            <DialogTitle>New collection</DialogTitle>
            <DialogDescription>Presets that take turns. You choose them and how they change on the next page.</DialogDescription>
          </DialogHeader>
          <div className="grid gap-1.5">
            <label htmlFor="viz-new-collection" className="text-sm font-medium">
              Name
            </label>
            <Input id="viz-new-collection" value={name} onChange={(e) => setName(e.target.value.slice(0, 100))} placeholder="Evenings" autoFocus required />
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={!name.trim() || create.isPending} data-testid="viz-collection-create">
              Make it
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

export function CollectionsPage() {
  const list = useCollections();
  const canEdit = useVizCapabilities().data?.can_edit ?? false;
  const [creating, setCreating] = useState(false);
  const [importing, setImporting] = useState(false);
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  const mine = items.filter((c) => c.mine);
  const shared = items.filter((c) => !c.mine);
  const grid = "grid grid-cols-1 gap-x-4 gap-y-6 min-[420px]:grid-cols-2 sm:grid-cols-3 xl:grid-cols-4";
  return (
    <section aria-labelledby="viz-collections-title" className="grid min-w-0 gap-5">
      <div className="grid gap-1">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 id="viz-collections-title" className="text-xl font-semibold tracking-tight">
            Collections
          </h2>
          {canEdit && (
            <div className="flex flex-wrap gap-2">
              <Button variant="outline" onClick={() => setImporting(true)}>
                <FileUp aria-hidden />
                Import
              </Button>
              <Button onClick={() => setCreating(true)} data-testid="viz-collection-new">
                <Plus aria-hidden />
                New collection
              </Button>
            </div>
          )}
        </div>
        <p className="max-w-2xl text-sm text-pretty text-muted-foreground">Presets that take turns. One of them can be the rotation: it plays whenever nothing else was chosen.</p>
      </div>
      {list.isPending ? (
        <LoadingRegion label="Loading the collections">
          <ListSkeleton rows={3} />
        </LoadingRegion>
      ) : !list.data ? (
        <ErrorState error={list.error} title="Couldn’t load the collections" onRetry={() => void list.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState
          icon={Library}
          title="No collections yet"
          description={
            canEdit
              ? "Put a few presets together: they take turns with every song, after a while, or at a quiet moment."
              : "Collections that people share on this server show up here. Making your own isn’t part of what your account may do."
          }
          action={
            canEdit ? (
              <Button onClick={() => setCreating(true)}>
                <Plus aria-hidden />
                New collection
              </Button>
            ) : undefined
          }
        />
      ) : (
        <>
          {mine.length > 0 && (
            <section aria-labelledby="viz-collections-mine" className="grid gap-3">
              <h3 id="viz-collections-mine" className={shared.length ? "text-base font-semibold tracking-tight" : "sr-only"}>
                Yours
              </h3>
              <ul className={grid} aria-labelledby="viz-collections-mine" data-testid="viz-collections">
                {mine.map((c) => (
                  <li key={c.id} className="min-w-0">
                    <CollectionCard collection={c} canEdit={canEdit} />
                  </li>
                ))}
              </ul>
            </section>
          )}
          {shared.length > 0 && (
            <section aria-labelledby="viz-collections-shared" className="grid gap-3">
              <h3 id="viz-collections-shared" className="text-base font-semibold tracking-tight">
                Shared here
              </h3>
              <ul className={grid} aria-labelledby="viz-collections-shared">
                {shared.map((c) => (
                  <li key={c.id} className="min-w-0">
                    <CollectionCard collection={c} canEdit={canEdit} />
                  </li>
                ))}
              </ul>
            </section>
          )}
          {list.hasNextPage && (
            <Button variant="outline" className="justify-self-center" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
              {list.isFetchingNextPage ? "Loading…" : "Show more"}
            </Button>
          )}
        </>
      )}
      <NewCollection open={creating} onOpenChange={setCreating} />
      <ImportDialog open={importing} onOpenChange={setImporting} />
    </section>
  );
}

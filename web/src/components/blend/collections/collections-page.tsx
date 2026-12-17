"use client";

/**
 * Sonara Blend (Phase 42), W2: `/blends/[id]/collections`. The collections this Blend uses, by what they're for (an
 * ordinary collection of the Blend's owner each), what fills itself, what is in each as this person may see it with the
 * state of every recording that is missing, making one or linking one of the owner's, and saving what's in them to
 * your own collections; then the watchlist with how its music is fetched (its owner chooses) and where each recording
 * is.
 */
import { keepPreviousData, useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, FolderOpen, FolderPlus, Link2, Plus, Trash2, Unlink } from "lucide-react";
import Link from "next/link";
import { useId, useState } from "react";
import { toast } from "sonner";
import { useBlend } from "@/components/blend/blend-shell";
import { BlendTrackList } from "@/components/blend/shared/blend-track-list";
import { BlendWarnings } from "@/components/blend/shared/warnings";
import { itemTitle } from "@/components/blend/votes/ballot";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { EmptyState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { genresApi, searchApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { retryBlends } from "@/lib/blend/api";
import {
  collectionKeys,
  collectionsApi,
  limitedByText,
  statsText,
  WATCH_MODE_LABELS,
  type BlendCollection,
  type BlendCollectionRole,
  type CollectionItem,
  type WatchlistModeId,
} from "@/lib/blend/collections";
import { blendKeys } from "@/lib/blend/keys";
import type { BlendDetail } from "@/lib/blend/types";
import { collectionsApi as ownCollections, collectionKeys as ownKeys } from "@/lib/collections/api";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { cn } from "@/lib/utils";
import { ClosedNote, isClosed, PageSection, QueryProblem } from "../music/page-parts";
import { problemText } from "../playlist/track-dialogs";
import { SaveToCollectionDialog } from "./save-dialog";

/** The words under a recording of a collection: where it is, and what happens about it when it's missing. */
export function itemStateText(item: CollectionItem): string {
  return item.progress ? `${item.state.label} · ${item.progress.label}` : item.state.label;
}

export function BlendCollectionsPage() {
  const blend = useBlend();
  const list = useQuery({ queryKey: collectionKeys.list(blend.id), queryFn: () => collectionsApi.list(blend.id), retry: retryBlends });
  const [making, setMaking] = useState<"make" | "link" | null>(null);
  const closed = isClosed(blend);
  return (
    <div className="grid min-w-0 gap-8">
      <ClosedNote blend={blend} />
      <PageSection
        title="Collections"
        headingId="blend-collections-heading"
        description="The collections this Blend uses. Each belongs to the Blend’s owner; everyone here sees what’s in it, as far as their own library allows. People who manage collections on this server can also open them in Collections."
        actions={
          list.data &&
          !closed && (
            <>
              {list.data.can_create && (
                <Button variant="outline" size="sm" onClick={() => setMaking("make")} data-testid="blend-collection-make">
                  <Plus aria-hidden /> Make a collection
                </Button>
              )}
              {list.data.can_link && (
                <Button variant="outline" size="sm" onClick={() => setMaking("link")}>
                  <Link2 aria-hidden /> Use one of mine
                </Button>
              )}
            </>
          )
        }
        testId="blend-collections"
      >
        {list.isPending ? (
          <ListSkeleton rows={3} />
        ) : list.isError ? (
          <QueryProblem error={list.error} title="Couldn’t load this Blend’s collections" onRetry={() => void list.refetch()} />
        ) : !list.data.enabled ? (
          <EmptyState icon={FolderOpen} title="Collections is turned off on this server" description="An administrator can turn it on in the server’s settings." className="max-w-3xl" />
        ) : list.data.items.filter((c) => c.role !== "watchlist").length === 0 ? (
          <EmptyState
            icon={FolderOpen}
            title="This Blend uses no collection yet"
            description={list.data.can_create && !closed ? "Make one for shared favorites, discoveries, an album, an artist, a genre or tracks you pick together." : "People who may curate here can make one."}
            className="max-w-3xl"
          />
        ) : (
          <ul className="grid gap-3" aria-label="This Blend’s collections">
            {list.data.items
              .filter((c) => c.role !== "watchlist")
              .map((c) => (
                <CollectionCard key={c.id} blend={blend} collection={c} />
              ))}
          </ul>
        )}
        {(list.data?.hidden ?? 0) > 0 && <p className="text-xs text-muted-foreground">{list.data?.hidden === 1 ? "1 collection is" : `${list.data?.hidden} collections are`} about music your library restrictions hide.</p>}
      </PageSection>
      <Watchlist blend={blend} />
      {making && list.data && <MakeDialog open={Boolean(making)} onOpenChange={(o) => !o && setMaking(null)} blend={blend} roles={list.data.roles} link={making === "link"} />}
    </div>
  );
}

function CollectionCard({ blend, collection: c }: { blend: BlendDetail; collection: BlendCollection }) {
  const queryClient = useQueryClient();
  const { user } = useAuth();
  const [open, setOpen] = useState(false);
  const [unlinking, setUnlinking] = useState(false);
  const closed = isClosed(blend);
  const stats = statsText(c.stats);
  const unlink = useMutation({
    mutationFn: () => collectionsApi.unlink(blend.id, c.id),
    onSuccess: () => {
      toast.success(`This Blend doesn’t use “${c.name}” anymore. It stays with its owner.`);
      void queryClient.invalidateQueries({ queryKey: blendKeys.collections(blend.id) });
    },
    onError: (error) => toast.error(problemText(error, "Couldn’t stop using it.")),
  });
  return (
    <li className="grid min-w-0 gap-2 rounded-xl border p-3 sm:p-4" data-testid="blend-collection">
      <Collapsible open={open} onOpenChange={setOpen} className="grid min-w-0 gap-2">
        <div className="flex min-w-0 flex-wrap items-start justify-between gap-2">
          <div className="grid min-w-0 gap-0.5">
            <p className="text-xs font-medium text-muted-foreground">{c.label}</p>
            <p className="text-sm font-medium break-words">{c.name}</p>
            {stats && <p className="text-xs text-muted-foreground">{stats}</p>}
          </div>
          <div className="flex flex-wrap gap-1.5">
            {c.filling && <ToneBadge tone="neutral">Fills by itself</ToneBadge>}
            {c.state === "archived" && <ToneBadge tone="warning">Archived</ToneBadge>}
          </div>
        </div>
        {c.full && <p className="text-xs text-muted-foreground">It’s full: what came after the limit wasn’t added.</p>}
        <div className="flex flex-wrap items-center gap-1.5">
          <CollapsibleTrigger asChild>
            <Button variant="ghost" size="sm" className="gap-1">
              <ChevronDown aria-hidden className={cn("motion-safe:transition-transform", open && "rotate-180")} />
              {open ? "Hide what’s in it" : "Show what’s in it"}
            </Button>
          </CollapsibleTrigger>
          {c.can_open && (
            <Button asChild variant="ghost" size="sm">
              <Link href={`/collections/${c.id}`}>
                <FolderOpen aria-hidden /> Open in Collections
              </Link>
            </Button>
          )}
          {c.can_unlink && !closed && (
            <Button variant="ghost" size="sm" onClick={() => setUnlinking(true)}>
              <Unlink aria-hidden /> Stop using it
            </Button>
          )}
        </div>
        <CollapsibleContent>{open && <CollectionItems blend={blend} collection={c} canSave={hasPermission(user, "collections.use")} />}</CollapsibleContent>
      </Collapsible>
      <ConfirmDialog
        open={unlinking}
        onOpenChange={setUnlinking}
        title={`Stop using “${c.name}”?`}
        description="The Blend stops using it and the people here can’t see it anymore. The collection itself isn’t deleted: it stays with its owner, as it is."
        confirmLabel="Stop using it"
        onConfirm={() => unlink.mutateAsync()}
      />
    </li>
  );
}

function CollectionItems({ blend, collection, canSave }: { blend: BlendDetail; collection: BlendCollection; canSave: boolean }) {
  const queryClient = useQueryClient();
  const [saving, setSaving] = useState<{ keys: string[]; what: string } | null>(null);
  const items = useInfiniteQuery({
    queryKey: collectionKeys.items(blend.id, collection.id),
    queryFn: ({ pageParam }) => collectionsApi.items(blend.id, collection.id, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    retry: retryBlends,
  });
  const remove = useMutation({
    mutationFn: (item: CollectionItem) => collectionsApi.removeItem(blend.id, collection.id, item.id as string),
    onSuccess: (_, item) => {
      toast.success(`“${itemTitle(item)}” is out of “${collection.name}”. No file was deleted.`);
      void queryClient.invalidateQueries({ queryKey: blendKeys.collections(blend.id) });
    },
    onError: (error) => toast.error(problemText(error, "Couldn’t take it out.")),
  });
  if (items.isPending) return <ListSkeleton rows={3} />;
  if (items.isError) return <QueryProblem error={items.error} title="Couldn’t load what’s in it" onRetry={() => void items.refetch()} />;
  const rows = items.data.pages.flatMap((p) => p.items);
  const first = items.data.pages[0];
  const canRemove = collection.can_remove && !isClosed(blend);
  return (
    <div className="grid gap-2 pt-1">
      {canSave && rows.length > 0 && (
        <Button variant="outline" size="sm" className="justify-self-start" onClick={() => setSaving({ keys: rows.map((r) => r.key), what: rows.length === 1 ? "1 recording" : `${rows.length.toLocaleString("en-US")} recordings` })}>
          <FolderPlus aria-hidden /> Save these to my collections
        </Button>
      )}
      <BlendWarnings warnings={first?.warnings ?? []} omit={["restricted_hidden"]} />
      <BlendTrackList
        items={rows}
        label={`What’s in ${collection.name}`}
        blendId={blend.id}
        reason={(item) => itemStateText(item)}
        markNew={false}
        selectable={false}
        trailing={(item) => (
          <>
            {canSave && (
              <Button variant="ghost" size="icon-sm" aria-label={`Save ${itemTitle(item)} to my collections`} onClick={() => setSaving({ keys: [item.key], what: `“${itemTitle(item)}”` })}>
                <FolderPlus aria-hidden />
              </Button>
            )}
            {canRemove && item.id && (
              <Button variant="ghost" size="icon-sm" aria-label={`Take ${itemTitle(item)} out of ${collection.name}`} disabled={remove.isPending} onClick={() => remove.mutate(item)}>
                <Trash2 aria-hidden />
              </Button>
            )}
          </>
        )}
        hidden={first?.hidden ?? 0}
        skipped={first?.skipped ?? 0}
        empty={<p className="text-sm text-muted-foreground">Nothing in it yet{collection.filling ? ": it fills with the next playlists." : "."}</p>}
        testId="blend-collection-items"
      />
      {items.hasNextPage && (
        <Button variant="outline" size="sm" className="justify-self-start" disabled={items.isFetchingNextPage} onClick={() => void items.fetchNextPage()}>
          {items.isFetchingNextPage ? "Loading…" : "Show more"}
        </Button>
      )}
      {saving && <SaveToCollectionDialog open onOpenChange={(o) => !o && setSaving(null)} blendId={blend.id} keys={saving.keys} what={saving.what} defaultName={collection.name} />}
    </div>
  );
}

function Watchlist({ blend }: { blend: BlendDetail }) {
  const ids = useId();
  const queryClient = useQueryClient();
  const watch = useInfiniteQuery({
    queryKey: collectionKeys.watchlist(blend.id),
    queryFn: ({ pageParam }) => collectionsApi.watchlist(blend.id, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    retry: retryBlends,
  });
  const mode = useMutation({
    mutationFn: (next: WatchlistModeId) => collectionsApi.setWatchMode(blend.id, next),
    onSuccess: (answer) => {
      toast.success(`The watchlist: ${WATCH_MODE_LABELS[answer.acquisition.mode]}.`);
      void queryClient.invalidateQueries({ queryKey: blendKeys.collections(blend.id) });
    },
    onError: (error) => toast.error(problemText(error, "Couldn’t change it.")),
  });
  const remove = useMutation({
    mutationFn: (item: CollectionItem) => collectionsApi.unwatch(blend.id, item.id as string),
    onSuccess: (_, item) => {
      toast.success(`“${itemTitle(item)}” is off the watchlist.`);
      void queryClient.invalidateQueries({ queryKey: blendKeys.collections(blend.id) });
    },
    onError: (error) => toast.error(problemText(error, "Couldn’t take it off.")),
  });
  const first = watch.data?.pages[0];
  const rows = watch.data?.pages.flatMap((p) => p.items) ?? [];
  const closed = isClosed(blend);
  const limited = first ? limitedByText(first.acquisition.limited_by) : null;
  return (
    <PageSection
      title="Watchlist"
      headingId="blend-watchlist-heading"
      description="Music people here want that isn’t in the library yet, and where each recording is. Add to it from a discovery that’s outside the library."
      testId="blend-watchlist"
    >
      {watch.isPending ? (
        <ListSkeleton rows={2} />
      ) : watch.isError ? (
        <QueryProblem error={watch.error} title="Couldn’t load the watchlist" onRetry={() => void watch.refetch()} />
      ) : !first?.enabled ? (
        <p className="text-sm text-muted-foreground">Collections is turned off on this server, so there’s no watchlist.</p>
      ) : (
        <div className="grid gap-4">
          {first.collection ? (
            first.can_change_mode && !closed ? (
              <fieldset className="grid max-w-2xl gap-2">
                <legend className="mb-1 text-sm font-medium">How its music is fetched</legend>
                <p className="text-xs text-muted-foreground">It happens in your name, with your permissions and limits.</p>
                <RadioGroup value={first.acquisition.mode} onValueChange={(v) => mode.mutate(v as WatchlistModeId)} disabled={mode.isPending}>
                  {first.modes.map((m) => (
                    <div key={m.id} className="flex items-start gap-2">
                      <RadioGroupItem value={m.id} id={`${ids}-${m.id}`} disabled={!m.available} className="mt-0.5" aria-describedby={`${ids}-${m.id}-d`} />
                      <div className="grid gap-0.5">
                        <Label htmlFor={`${ids}-${m.id}`} className={cn("font-normal", !m.available && "text-muted-foreground")}>
                          {WATCH_MODE_LABELS[m.id]}
                        </Label>
                        <p id={`${ids}-${m.id}-d`} className="text-xs text-muted-foreground">
                          {m.description}
                          {!m.available && m.reason ? ` ${m.reason}` : ""}
                        </p>
                      </div>
                    </div>
                  ))}
                </RadioGroup>
                {limited && <p className="text-xs text-muted-foreground">{limited} It works as “{WATCH_MODE_LABELS[first.acquisition.effective]}”.</p>}
              </fieldset>
            ) : (
              <p className="text-sm text-muted-foreground">
                How its music is fetched: {WATCH_MODE_LABELS[first.acquisition.effective]}. {first.modes.find((m) => m.id === first.acquisition.effective)?.description} The Blend’s owner chooses.
              </p>
            )
          ) : (
            <p className="text-sm text-muted-foreground">Nobody started the watchlist yet. It starts with the first recording someone who may curate puts on it.</p>
          )}
          <BlendWarnings warnings={first.warnings} omit={["restricted_hidden"]} />
          {first.collection && (
            <BlendTrackList
              items={rows}
              label="Watchlist"
              blendId={blend.id}
              reason={(item) => itemStateText(item)}
              markNew={false}
              selectable={false}
              trailing={(item) =>
                blend.access.curate && !closed && item.id ? (
                  <Button variant="ghost" size="icon-sm" aria-label={`Take ${itemTitle(item)} off the watchlist`} disabled={remove.isPending} onClick={() => remove.mutate(item)}>
                    <Trash2 aria-hidden />
                  </Button>
                ) : null
              }
              hidden={first.hidden}
              skipped={first.skipped}
              empty={<p className="text-sm text-muted-foreground">Nothing is wanted at the moment.</p>}
              testId="blend-watchlist-items"
            />
          )}
          {watch.hasNextPage && (
            <Button variant="outline" size="sm" className="justify-self-start" disabled={watch.isFetchingNextPage} onClick={() => void watch.fetchNextPage()}>
              {watch.isFetchingNextPage ? "Loading…" : "Show more"}
            </Button>
          )}
        </div>
      )}
    </PageSection>
  );
}

function MakeDialog({ open, onOpenChange, blend, roles, link }: { open: boolean; onOpenChange: (open: boolean) => void; blend: BlendDetail; roles: BlendCollectionRole[]; link: boolean }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg">{open && <MakeForm blend={blend} roles={roles} link={link} onDone={() => onOpenChange(false)} />}</DialogContent>
    </Dialog>
  );
}

type Picked = { id: string; label: string } | null;

function MakeForm({ blend, roles, link, onDone }: { blend: BlendDetail; roles: BlendCollectionRole[]; link: boolean; onDone: () => void }) {
  const ids = useId();
  const queryClient = useQueryClient();
  const usable = roles.filter((r) => r.available && (link ? !r.needs : true));
  const [role, setRole] = useState(usable[0]?.id ?? "");
  const [name, setName] = useState("");
  const [about, setAbout] = useState<Picked>(null);
  const [own, setOwn] = useState("");
  const [error, setError] = useState<string | null>(null);
  const chosen = roles.find((r) => r.id === role);
  const mine = useQuery({
    queryKey: [...ownKeys.list({ scope: "mine", state: "active" }), "blend-link"],
    queryFn: () => ownCollections.list({ scope: "mine", state: "active", limit: 200 }),
    enabled: link,
    retry: false,
  });
  const linkable = (mine.data?.items ?? []).filter((c) => c.access === "owner" && (c.kind === "recording_set" || c.kind === "custom"));
  const make = useMutation({
    mutationFn: () =>
      collectionsApi.make(
        blend.id,
        link
          ? { role, collection_id: own || linkable[0]?.id }
          : {
              role,
              name: name.trim() || undefined,
              album_id: chosen?.needs === "album" ? about?.id : undefined,
              artist_id: chosen?.needs === "artist" ? about?.id : undefined,
              genre_id: chosen?.needs === "genre" ? about?.id : undefined,
            },
      ),
    onSuccess: (made) => {
      toast.success(link ? `This Blend uses “${made.name}” now. Everyone here can see what’s in it.` : `Made “${made.name}”. It belongs to the Blend’s owner.`);
      void queryClient.invalidateQueries({ queryKey: blendKeys.collections(blend.id) });
      onDone();
    },
    onError: (err) => setError(problemText(err, link ? "Couldn’t use it." : "Couldn’t make it.")),
  });
  return (
    <form
      className="grid gap-4"
      onSubmit={(event) => {
        event.preventDefault();
        setError(null);
        if (!role) return setError("Choose what it’s for.");
        if (!link && chosen?.needs && !about) return setError(`Choose ${chosen.needs === "album" ? "an album" : chosen.needs === "artist" ? "an artist" : "a genre"}.`);
        if (link && !(own || linkable[0]?.id)) return setError("Choose one of your collections.");
        make.mutate();
      }}
    >
      <DialogHeader>
        <DialogTitle>{link ? "Use one of your collections" : "Make a collection for this Blend"}</DialogTitle>
        <DialogDescription>
          {link
            ? "Everyone in the Blend can then see what’s in it, as far as their library allows."
            : "It belongs to the Blend’s owner, and everyone in the Blend sees what’s in it."}
        </DialogDescription>
      </DialogHeader>
      <fieldset className="grid gap-2">
        <legend className="mb-1 text-sm font-medium">What it’s for</legend>
        {usable.length === 0 ? (
          <p className="text-sm text-muted-foreground">This Blend has every kind of collection it can have.</p>
        ) : (
          <RadioGroup
            value={role}
            onValueChange={(v) => {
              setRole(v);
              setAbout(null);
            }}
          >
            {usable.map((r) => (
              <div key={r.id} className="flex items-start gap-2">
                <RadioGroupItem value={r.id} id={`${ids}-${r.id}`} className="mt-0.5" aria-describedby={`${ids}-${r.id}-d`} />
                <div className="grid gap-0.5">
                  <Label htmlFor={`${ids}-${r.id}`} className="font-normal">
                    {r.label}
                  </Label>
                  <p id={`${ids}-${r.id}-d`} className="text-xs text-muted-foreground">
                    {r.description}
                    {r.fills_itself ? " It fills by itself." : ""}
                  </p>
                </div>
              </div>
            ))}
          </RadioGroup>
        )}
      </fieldset>
      {link ? (
        <FormField label="Your collection" hint="Collections you add tracks to yourself.">
          {(control) => (
            <SelectField
              {...control}
              value={own || linkable[0]?.id || ""}
              onValueChange={setOwn}
              options={linkable.map((c) => ({ value: c.id, label: c.name }))}
              placeholder={mine.isPending ? "Loading…" : linkable.length === 0 ? "You have none to use" : "Choose one"}
            />
          )}
        </FormField>
      ) : (
        <>
          {chosen?.needs === "album" && <SearchPicker kind="album" value={about} onChange={setAbout} />}
          {chosen?.needs === "artist" && <SearchPicker kind="artist" value={about} onChange={setAbout} />}
          {chosen?.needs === "genre" && <GenreSelect value={about} onChange={setAbout} />}
          <FormField label="Name" optional hint="Left empty, it’s named after the Blend and what it’s for.">
            {(control) => <Input {...control} value={name} maxLength={200} onChange={(e) => setName(e.target.value)} />}
          </FormField>
        </>
      )}
      {error && (
        <p className="text-sm text-destructive" role="alert">
          {error}
        </p>
      )}
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={make.isPending || usable.length === 0}>
          {make.isPending ? "Working…" : link ? "Use it" : "Make it"}
        </Button>
      </DialogFooter>
    </form>
  );
}

function SearchPicker({ kind, value, onChange }: { kind: "album" | "artist"; value: Picked; onChange: (value: Picked) => void }) {
  const ids = useId();
  const [text, setText] = useState("");
  const q = useDebouncedValue(text.trim(), 250);
  const results = useQuery({ queryKey: queryKeys.search(q), queryFn: ({ signal }) => searchApi.search(q, 10, signal), enabled: q.length > 0, placeholderData: keepPreviousData });
  const found =
    kind === "album"
      ? (results.data?.albums ?? []).map((a) => ({ id: a.id, label: a.artist ? `${a.title} by ${a.artist.name}` : a.title }))
      : (results.data?.artists ?? []).map((a) => ({ id: a.id, label: a.name }));
  return (
    <div className="grid gap-2">
      <FormField label={kind === "album" ? "Album" : "Artist"}>{(control) => <Input {...control} type="search" value={text} onChange={(e) => setText(e.target.value)} placeholder="Search the library" />}</FormField>
      <div aria-live="polite" className="grid gap-1">
        {value && <p className="text-xs text-muted-foreground">Chosen: {value.label}</p>}
        {q && results.isSuccess && found.length === 0 && <p className="text-sm text-muted-foreground">Nothing matches “{q}”.</p>}
        {found.length > 0 && (
          <RadioGroup value={value?.id ?? ""} onValueChange={(id) => onChange(found.find((f) => f.id === id) ?? null)} aria-label={kind === "album" ? "Albums found" : "Artists found"}>
            {found.slice(0, 8).map((f, i) => (
              <div key={f.id} className="flex items-center gap-2">
                <RadioGroupItem value={f.id} id={`${ids}-${i}`} />
                <Label htmlFor={`${ids}-${i}`} className="font-normal">
                  {f.label}
                </Label>
              </div>
            ))}
          </RadioGroup>
        )}
      </div>
    </div>
  );
}

function GenreSelect({ value, onChange }: { value: Picked; onChange: (value: Picked) => void }) {
  const genres = useQuery({ queryKey: queryKeys.genres, queryFn: genresApi.list, staleTime: 5 * 60_000 });
  const items = [...(genres.data?.items ?? [])].sort((a, b) => a.name.localeCompare(b.name));
  return (
    <FormField label="Genre" error={genres.isError ? "Couldn’t load the genres." : null}>
      {(control) => (
        <SelectField
          {...control}
          value={value?.id ?? ""}
          onValueChange={(id) => onChange({ id, label: items.find((g) => g.id === id)?.name ?? "" })}
          options={items.map((g) => ({ value: g.id, label: g.name }))}
          placeholder={genres.isPending ? "Loading…" : "Choose a genre"}
        />
      )}
    </FormField>
  );
}

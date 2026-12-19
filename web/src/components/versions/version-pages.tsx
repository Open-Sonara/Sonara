"use client";

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Clapperboard, Fingerprint, Layers, Play, Scissors, Trash2, X } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { YourListeningLink } from "@/components/insights/w2/your-listening-link";
import { PageHeader } from "@/components/layout/page-header";
import { TrackList } from "@/components/library/track-list";
import { GenrePicker } from "@/components/metadata/genre-picker";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { tracksApi, versionsApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import type { ApiTrack, CompositionDetail } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { playTracks } from "@/lib/library/play";
import { cn } from "@/lib/utils";
import { formatDuration } from "@/lib/utils/format";
import { confidenceText, evidenceWords, roleLabel, similarityWords, sourceWords, typeName } from "@/lib/versions/versions";
import { useMetadataDialogStore } from "@/stores/metadata-dialog-store";
import { TrackVersionsPanel, TypeBadge, useVersionTypes } from "./versions";
import { ModuleFields } from "@/components/modules/extension-surfaces";
import { useSplitTrack } from "@/components/compilations/use-split-track";
import { ExternalVersions } from "@/components/discovery/original-card";
import { formatTime } from "@/lib/compilations/compilations";
import { ModuleSlot } from "@/components/modules/slots";
import { TrackStoragePanel } from "@/components/storage/track-storage-panel";
import { QualitySection } from "@/components/quality/track/quality-section";
import { MoveToBinDialog, useCanTrash } from "@/components/vault/recovery/trash-action";

// --- track page ---------------------------------------------------------------------------------------------------

/** Phase 20: a part of a compilation names the recording it plays and its span. */
function SegmentOf({ segment }: { segment: NonNullable<ApiTrack["segment"]> }) {
  // Older servers didn’t send the title; fetch the original only then.
  const source = useQuery({ queryKey: ["tracks", "detail", segment.source_track_id], queryFn: () => tracksApi.get(segment.source_track_id), retry: false, enabled: !segment.source_title });
  return (
    <p className="mt-1 text-sm text-muted-foreground" data-testid="segment-of">
      Part of{" "}
      <Link href={`/tracks/${segment.source_track_id}`} className="font-medium text-foreground underline-offset-4 hover:underline">
        “{segment.source_title ?? source.data?.title ?? "the original recording"}”
      </Link>
      , {formatTime(segment.start_ms)}–{formatTime(segment.end_ms)}
    </p>
  );
}

export function TrackPage({ trackId }: { trackId: string }) {
  const track = useQuery({ queryKey: ["tracks", "detail", trackId], queryFn: () => tracksApi.get(trackId) });
  const canImport = hasPermission(useCurrentUser(), "imports.create");
  const split = useSplitTrack();
  const openMetadata = useMetadataDialogStore((s) => s.open);
  const canTrash = useCanTrash();
  const router = useRouter();
  const [trashing, setTrashing] = useState(false);
  if (track.isPending) return <Skeleton className="mt-6 h-64" />;
  if (track.isError) return <ErrorState error={track.error} title="Couldn’t load this track" onRetry={() => void track.refetch()} />;
  const t = track.data;
  return (
    <div className="grid min-w-0 gap-6 pt-4" data-testid="track-page">
      <div className="flex min-w-0 flex-wrap items-end gap-4">
        <Artwork src={t.artwork_url} size={256} className="size-32 md:size-40" rounded="rounded-2xl" sizes="160px" priority />
        <div className="grid min-w-0 flex-1 gap-1">
          <p className="text-xs font-medium tracking-wide text-muted-foreground uppercase">Track</p>
          <h1 className="text-3xl font-semibold tracking-tight text-balance break-words">{t.title}</h1>
          <p className="text-sm text-muted-foreground">
            {t.artists.map((a, i) => (
              <span key={a.id}>
                {i > 0 && ", "}
                <Link href={`/artists/${a.id}`} className="hover:underline">
                  {a.name}
                </Link>
              </span>
            ))}
            {t.album && (
              <>
                {" · "}
                <Link href={`/albums/${t.album.id}`} className="hover:underline">
                  {t.album.title}
                </Link>
              </>
            )}
            {` · ${formatDuration(t.duration_ms / 1000)}`}
          </p>
          <div className="mt-2 flex flex-wrap gap-2">
            <Button onClick={() => playTracks([t])}>
              <Play aria-hidden /> Play
            </Button>
            <Button variant="outline" onClick={() => openMetadata({ kind: "videos", trackId: t.id, title: t.title })}>
              <Clapperboard aria-hidden /> Videos
            </Button>
            <Button variant="outline" onClick={() => openMetadata({ kind: "identifiers", trackId: t.id, title: t.title })}>
              <Fingerprint aria-hidden /> Identifiers
            </Button>
            <YourListeningLink kind="track" id={t.id} />
            {canImport && !t.segment && (
              <Button variant="outline" disabled={split.isPending} onClick={() => split.mutate(t.id)}>
                <Scissors aria-hidden /> Split into tracks…
              </Button>
            )}
            {canTrash && !t.segment && (
              <Button variant="outline" onClick={() => setTrashing(true)}>
                <Trash2 aria-hidden /> Move to recycle bin
              </Button>
            )}
          </div>
          {t.segment && <SegmentOf segment={t.segment} />}
          {canTrash && (
            <MoveToBinDialog
              entityType="track"
              ids={[t.id]}
              label={t.title}
              open={trashing}
              onOpenChange={setTrashing}
              onMoved={() => router.push(t.album ? `/albums/${t.album.id}` : "/")}
            />
          )}
        </div>
      </div>
      <TrackVersionsPanel trackId={t.id} title={t.title} track={t} />
      <ExternalVersions trackId={t.id} />
      <TrackStoragePanel trackId={t.id} title={t.title} />
      <QualitySection trackId={t.id} title={t.title} />
      <ModuleFields entityType="track" entityId={t.id} />
      <ModuleSlot slot="track.details" context={{ track_id: t.id }} />
    </div>
  );
}

// --- composition page ---------------------------------------------------------------------------------------------

function CompositionEditDialog({ c, onClose }: { c: CompositionDetail; onClose: () => void }) {
  const queryClient = useQueryClient();
  const [form, setForm] = useState({ title: c.title, original_artist: c.original_artist ?? "", musicbrainz_work_id: c.musicbrainz_work_id ?? "", iswc: c.iswc ?? "", language: c.language ?? "", notes: c.notes ?? "" });
  // The original artist has its own field; the writers list holds the other roles.
  const [artists, setArtists] = useState(c.artists.filter((a) => a.role !== "original_artist").map((a) => ({ name: a.name, role: a.role, artist_id: a.artist_id })));
  const [genres, setGenres] = useState(c.genres.map((g) => g.id));
  const save = useMutation({
    mutationFn: async () => {
      const blank = (v: string) => (v.trim() ? v.trim() : null);
      await versionsApi.updateComposition(c.id, {
        title: form.title.trim(),
        original_artist: blank(form.original_artist),
        musicbrainz_work_id: blank(form.musicbrainz_work_id),
        iswc: blank(form.iswc),
        language: blank(form.language),
        notes: blank(form.notes),
        artists: artists.filter((a) => a.name.trim()).map((a) => ({ ...a, name: a.name.trim() })),
      });
      const before = c.genres.map((g) => g.id);
      if (genres.length !== before.length || genres.some((g, i) => g !== before[i])) await versionsApi.setCompositionGenres(c.id, genres);
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["versions"] });
      toast.success("Composition saved.");
      onClose();
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save the composition.")),
  });
  const field = (key: keyof typeof form, label: string) => (
    <FormField label={label} optional={key !== "title"}>
      {(control) => <Input {...control} value={form[key]} onChange={(e) => setForm((f) => ({ ...f, [key]: e.target.value }))} maxLength={key === "notes" ? 2000 : 300} />}
    </FormField>
  );
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg" data-testid="composition-edit">
        <DialogHeader>
          <DialogTitle>Edit composition</DialogTitle>
          <DialogDescription>The song itself. Its genres are separate from each recording’s genres.</DialogDescription>
        </DialogHeader>
        {field("title", "Title")}
        {field("original_artist", "Original artist")}
        {field("musicbrainz_work_id", "MusicBrainz work id")}
        {field("iswc", "ISWC")}
        {field("language", "Language")}
        {field("notes", "Notes")}
        <div className="grid gap-1.5">
          <p className="text-sm font-medium">Composition genres</p>
          <GenrePicker value={genres} onChange={setGenres} max={10} label="composition genres" />
        </div>
        <div className="grid gap-2">
          <p className="text-sm font-medium">Writers</p>
          {artists.map((a, i) => (
            <div key={i} className="flex flex-wrap items-end gap-2">
              <FormField label="Role" className="w-36">
                {(control) => (
                  <SelectField
                    {...control}
                    value={a.role}
                    onValueChange={(v) => setArtists((x) => x.map((y, j) => (j === i ? { ...y, role: v } : y)))}
                    options={["composer", "songwriter", "lyricist", "arranger"].map((r) => ({ value: r, label: r[0].toUpperCase() + r.slice(1) }))}
                  />
                )}
              </FormField>
              <FormField label="Name" className="min-w-40 flex-1">
                {(control) => <Input {...control} value={a.name} onChange={(e) => setArtists((x) => x.map((y, j) => (j === i ? { ...y, name: e.target.value } : y)))} />}
              </FormField>
              <Button size="icon-sm" variant="ghost" aria-label={`Remove ${a.name || "writer"}`} onClick={() => setArtists((x) => x.filter((_, j) => j !== i))}>
                <X aria-hidden />
              </Button>
            </div>
          ))}
          <div>
            <Button size="sm" variant="outline" onClick={() => setArtists((x) => [...x, { name: "", role: "composer", artist_id: null }])}>
              Add writer
            </Button>
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button onClick={() => save.mutate()} disabled={save.isPending || !form.title.trim()}>
            Save
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function MergeDialog({ c, onClose }: { c: CompositionDetail; onClose: () => void }) {
  const router = useRouter();
  const [q, setQ] = useState(c.title);
  const results = useQuery({ queryKey: ["versions", "compositions", "merge", q], queryFn: () => versionsApi.compositions({ q, limit: 10 }), enabled: q.trim().length > 0 });
  const merge = useMutation({
    mutationFn: (into: string) => versionsApi.mergeComposition(c.id, into),
    onSuccess: (_d, into) => {
      toast.success("Merged.");
      router.push(`/compositions/${into}`);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t merge.")),
  });
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-lg" data-testid="composition-merge">
        <DialogHeader>
          <DialogTitle>Merge into another composition</DialogTitle>
          <DialogDescription>Its recordings move to the one you pick, and this composition goes away.</DialogDescription>
        </DialogHeader>
        <Input value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search compositions" />
        <ul className="grid gap-1">
          {(results.data?.items ?? [])
            .filter((x) => x.id !== c.id)
            .map((x) => (
              <li key={x.id}>
                <Button variant="ghost" className="w-full justify-start" onClick={() => merge.mutate(x.id)} disabled={merge.isPending}>
                  {x.title}
                  {x.original_artist ? ` — ${x.original_artist}` : ""}
                </Button>
              </li>
            ))}
        </ul>
      </DialogContent>
    </Dialog>
  );
}

export function CompositionPage({ id }: { id: string }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const user = useCurrentUser();
  const canEdit = hasPermission(user, "metadata.edit");
  const catalog = useVersionTypes().data?.items ?? [];
  const composition = useQuery({ queryKey: ["versions", "composition", id], queryFn: () => versionsApi.composition(id) });
  const [dialog, setDialog] = useState<"edit" | "merge" | "delete" | null>(null);
  const setOriginal = useMutation({
    mutationFn: (trackId: string) => versionsApi.updateComposition(id, { original_track_id: trackId }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["versions"] }),
    onError: (error) => toast.error(errorMessage(error, "Couldn’t set the original.")),
  });
  if (composition.isPending) return <Skeleton className="mt-6 h-64" />;
  if (composition.isError) return <ErrorState error={composition.error} title="Couldn’t load this composition" onRetry={() => void composition.refetch()} />;
  const c = composition.data;
  // The original recording first, then the rest in the server’s order.
  const recordings = [...c.recordings].sort((a, b) => Number(b.relation === "original") - Number(a.relation === "original"));
  const tracks = recordings.map((r) => r.track);
  const writers = c.artists.filter((a) => a.role !== "original_artist");
  return (
    <div className="grid min-w-0 gap-6 pt-4" data-testid="composition-page">
      <PageHeader
        title={c.title}
        description={[c.original_artist ? `Originally by ${c.original_artist}` : null, `${c.recordings.length} recording${c.recordings.length === 1 ? "" : "s"}`, `${c.plays.toLocaleString("en-US")} plays across them`].filter(Boolean).join(" · ")}
        className="pb-0"
        actions={
          <>
            <Button onClick={() => playTracks(tracks)} disabled={tracks.length === 0}>
              <Play aria-hidden /> Play all versions
            </Button>
            {canEdit && (
              <>
                <Button variant="outline" onClick={() => setDialog("edit")}>
                  Edit
                </Button>
                <Button variant="outline" onClick={() => setDialog("merge")}>
                  Merge…
                </Button>
                <Button variant="ghost" className="text-destructive" onClick={() => setDialog("delete")}>
                  <Trash2 aria-hidden /> Delete
                </Button>
              </>
            )}
          </>
        }
      />
      <dl className="grid gap-x-6 gap-y-1 text-sm sm:grid-cols-[auto_1fr]">
        {c.musicbrainz_work_id && (
          <>
            <dt className="text-muted-foreground">MusicBrainz work</dt>
            <dd>
              <a href={`https://musicbrainz.org/work/${encodeURIComponent(c.musicbrainz_work_id)}`} target="_blank" rel="noreferrer" className="font-mono text-xs underline-offset-4 hover:underline">
                {c.musicbrainz_work_id}
              </a>
            </dd>
          </>
        )}
        {c.iswc && (
          <>
            <dt className="text-muted-foreground">ISWC</dt>
            <dd>{c.iswc}</dd>
          </>
        )}
        {c.language && (
          <>
            <dt className="text-muted-foreground">Language</dt>
            <dd>{c.language}</dd>
          </>
        )}
        {writers.length > 0 && (
          <>
            <dt className="text-muted-foreground">Writers</dt>
            <dd>{writers.map((a) => `${a.name} (${roleLabel(a.role).toLowerCase()})`).join(", ")}</dd>
          </>
        )}
        <dt className="text-muted-foreground">Composition genres</dt>
        <dd>{c.genres.length ? c.genres.map((g) => g.name).join(", ") : "—"}</dd>
        {c.notes && (
          <>
            <dt className="text-muted-foreground">Notes</dt>
            <dd className="whitespace-pre-line">{c.notes}</dd>
          </>
        )}
      </dl>
      <section aria-labelledby="recordings-title" className="grid gap-2">
        <h2 id="recordings-title" className="text-base font-semibold">
          Recordings
        </h2>
        {c.recordings.length === 0 && <p className="text-sm text-muted-foreground">No recordings are linked to this song yet. Link one from a track’s Versions and credits page.</p>}
        <ul className="grid gap-2 empty:hidden" data-testid="composition-recordings">
          {recordings.map((r) => (
            <li key={r.track.id} className="flex min-w-0 flex-wrap items-center gap-3 rounded-xl border bg-card p-3">
              <Artwork src={r.track.artwork_url} size={64} className="size-10" sizes="40px" />
              <div className="grid min-w-0 flex-1 basis-48">
                <Link href={`/tracks/${r.track.id}`} className="truncate text-sm font-medium hover:underline">
                  {r.track.title}
                </Link>
                <span className="truncate text-xs text-muted-foreground">{r.track.artists.map((a) => a.name).join(", ")}</span>
              </div>
              <span className="flex flex-wrap items-center gap-1">
                {r.relation === "original" && <span className="rounded-full border px-2 py-px text-[0.7rem]">Original</span>}
                {r.types.map((s) => (
                  <TypeBadge key={s} slug={s} catalog={catalog} />
                ))}
                {r.status === "suggested" && <span className="text-xs text-muted-foreground">suggested</span>}
              </span>
              <span className="text-xs text-muted-foreground tabular-nums">{r.plays.toLocaleString("en-US")} plays</span>
              <Button size="icon-sm" variant="ghost" aria-label={`Play ${r.track.title}`} onClick={() => playTracks([r.track])}>
                <Play aria-hidden />
              </Button>
              {canEdit && r.relation !== "original" && (
                <Button size="sm" variant="ghost" onClick={() => setOriginal.mutate(r.track.id)} disabled={setOriginal.isPending}>
                  Set as original
                </Button>
              )}
            </li>
          ))}
        </ul>
      </section>
      {dialog === "edit" && <CompositionEditDialog c={c} onClose={() => setDialog(null)} />}
      {dialog === "merge" && <MergeDialog c={c} onClose={() => setDialog(null)} />}
      <ConfirmDialog
        open={dialog === "delete"}
        onOpenChange={(o) => !o && setDialog(null)}
        title={`Delete “${c.title}”?`}
        description="Only the composition and its links go. The recordings stay in your library."
        confirmLabel="Delete composition"
        destructive
        onConfirm={async () => {
          await versionsApi.deleteComposition(c.id);
          void queryClient.invalidateQueries({ queryKey: ["versions"] });
          router.push("/versions");
        }}
      />
    </div>
  );
}

// --- artist sections ----------------------------------------------------------------------------------------------

export function ArtistVersions({ artistId, name }: { artistId: string; name: string }) {
  const versions = useQuery({ queryKey: ["versions", "artist", artistId], queryFn: () => versionsApi.artist(artistId) });
  const v = versions.data;
  const sections = v
    ? ([
        ["own", "Songs", v.own],
        ["remixes_by", `Remixes by ${name}`, v.remixes_by],
        ["covers_by", `Covers by ${name}`, v.covers_by],
        ["covers_of", `Covers of ${name}’s songs`, v.covers_of],
        ["related", "Other versions", v.related],
      ] as const).filter(([, , items]) => items.length > 0)
    : [];
  // Only worth showing when there's more than plain songs.
  if (sections.length === 0 || (sections.length === 1 && sections[0][0] === "own")) return null;
  return (
    <section aria-labelledby="artist-versions-title" className="grid min-w-0 gap-3" data-testid="artist-versions">
      <h2 id="artist-versions-title" className="text-xl font-semibold tracking-tight">
        Versions
      </h2>
      <Tabs defaultValue={sections[0][0]} className="min-w-0 gap-3">
        <TabsList className="scrollbar-thin h-9 w-full justify-start overflow-x-auto overflow-y-hidden sm:w-fit">
          {sections.map(([key, label, items]) => (
            <TabsTrigger key={key} value={key} className="flex-none">
              {label} ({items.length})
            </TabsTrigger>
          ))}
        </TabsList>
        {sections.map(([key, label, items]) => (
          <TabsContent key={key} value={key} className="min-w-0">
            <TrackList tracks={items as ApiTrack[]} context={{ type: "artist", id: artistId }} label={label} showAlbum numbering="index" />
          </TabsContent>
        ))}
      </Tabs>
    </section>
  );
}

// --- browse -------------------------------------------------------------------------------------------------------

export function VersionTypesBrowse() {
  const types = useVersionTypes();
  const shown = (types.data?.items ?? []).filter((t) => t.browsable && t.track_count > 0);
  return (
    <div className="grid min-w-0 gap-5 pt-4" data-testid="versions-browse">
      <PageHeader title="Versions" description="Covers, remixes, live recordings, nightcore and every other kind of version in your library." className="pb-0" />
      <p className="text-sm">
        <Link href="/library/missing-originals" className="underline underline-offset-4">
          Versions whose original is missing
        </Link>
      </p>
      {types.isPending ? (
        <ListSkeleton rows={3} />
      ) : types.isError ? (
        <ErrorState error={types.error} title="Couldn’t load the version types" onRetry={() => void types.refetch()} />
      ) : shown.length === 0 ? (
        <EmptyState icon={Layers} title="No versions yet" description="When recordings are recognized as covers, remixes, live or other versions, they’re grouped here." />
      ) : (
        <ul className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4">
          {shown.map((t) => (
            <li key={t.slug}>
              <Link href={`/versions/${t.slug}`} className="grid gap-1 rounded-2xl border bg-card p-4 outline-none hover:bg-accent/40 focus-visible:ring-2 focus-visible:ring-ring" data-testid="version-type-card">
                <span className="font-medium">{t.name}</span>
                <span className="text-xs text-muted-foreground">
                  {t.track_count.toLocaleString("en-US")} recording{t.track_count === 1 ? "" : "s"}
                </span>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function VersionTypeTracks({ slug }: { slug: string }) {
  const catalog = useVersionTypes().data?.items ?? [];
  const tracks = useInfiniteQuery({
    queryKey: ["versions", "type", slug],
    queryFn: ({ pageParam }) => versionsApi.typeTracks(slug, { limit: 100, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  const items = tracks.data?.pages.flatMap((p) => p.items) ?? [];
  const name = typeName(slug, catalog);
  const chips = catalog.filter((t) => (t.browsable && t.track_count > 0) || t.slug === slug);
  return (
    <div className="grid min-w-0 gap-4 pt-4" data-testid="version-type-tracks">
      <PageHeader title={name} description={catalog.find((t) => t.slug === slug)?.description || "Recordings of this kind in your library."} className="pb-0" />
      {chips.length > 0 && (
        <nav aria-label="Version types" className="flex flex-wrap gap-1.5" data-testid="version-type-chips">
          <Link href="/versions" className="rounded-full border px-3 py-1 text-xs font-medium text-muted-foreground outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring">
            All types
          </Link>
          {chips.map((t) => (
            <Link
              key={t.slug}
              href={`/versions/${t.slug}`}
              aria-current={t.slug === slug ? "page" : undefined}
              className={cn(
                "rounded-full border px-3 py-1 text-xs font-medium outline-none focus-visible:ring-2 focus-visible:ring-ring",
                t.slug === slug ? "border-foreground bg-foreground text-background" : "text-muted-foreground hover:bg-accent",
              )}
            >
              {t.name}
            </Link>
          ))}
        </nav>
      )}
      {tracks.isPending ? (
        <ListSkeleton rows={4} />
      ) : tracks.isError ? (
        <ErrorState error={tracks.error} title="Couldn’t load the recordings" onRetry={() => void tracks.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState icon={Layers} title={`No ${name.toLowerCase()} recordings`} />
      ) : (
        <>
          <TrackList tracks={items} context={{ type: "library", id: null }} label={name} showAlbum showArtwork numbering="index" />
          {tracks.hasNextPage && (
            <Button variant="outline" className="justify-self-start" onClick={() => void tracks.fetchNextPage()} disabled={tracks.isFetchingNextPage}>
              {tracks.isFetchingNextPage ? "Loading…" : "Show more"}
            </Button>
          )}
        </>
      )}
    </div>
  );
}

// --- review -------------------------------------------------------------------------------------------------------

function MiniTrack({ track }: { track: ApiTrack | null }) {
  if (!track) return <span className="text-sm text-muted-foreground">A removed track</span>;
  return (
    <span className="flex min-w-0 items-center gap-2">
      <Button size="icon-xs" variant="ghost" aria-label={`Play ${track.title}`} onClick={() => playTracks([track])}>
        <Play aria-hidden />
      </Button>
      <Link href={`/tracks/${track.id}`} className="min-w-0 truncate text-sm hover:underline">
        {track.title} <span className="text-muted-foreground">— {track.artists.map((a) => a.name).join(", ")}</span>
      </Link>
    </span>
  );
}

export function VersionReview() {
  const queryClient = useQueryClient();
  const catalog = useVersionTypes().data?.items ?? [];
  const review = useQuery({ queryKey: ["versions", "review"], queryFn: () => versionsApi.review({ limit: 100 }) });
  const [selected, setSelected] = useState<string[]>([]);
  const refresh = () => {
    setSelected([]);
    void queryClient.invalidateQueries({ queryKey: ["versions"] });
  };
  const bulk = useMutation({
    mutationFn: ({ ids, status }: { ids: string[]; status: "confirmed" | "rejected" }) => versionsApi.reviewBulk(ids, status),
    onSuccess: (_d, v) => {
      toast.success(`${v.status === "confirmed" ? "Confirmed" : "Rejected"} ${v.ids.length} link${v.ids.length === 1 ? "" : "s"}.`);
      refresh();
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save that.")),
  });
  const typeDecision = useMutation({
    mutationFn: ({ trackId, slug, status }: { trackId: string; slug: string; status: "confirmed" | "rejected" }) => versionsApi.reviewType(trackId, slug, status),
    onSuccess: refresh,
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save that.")),
  });
  const rels = review.data?.relationships ?? [];
  const types = review.data?.types ?? [];
  return (
    <div className="grid min-w-0 gap-5 pt-4" data-testid="version-review">
      <PageHeader title="Version review" description="Suggested links between recordings and suggested version types, most certain first. Nothing here changes your music until you confirm it." className="pb-0" />
      {review.isPending ? (
        <ListSkeleton rows={3} />
      ) : review.isError ? (
        <ErrorState error={review.error} title="Couldn’t load the suggestions" onRetry={() => void review.refetch()} />
      ) : rels.length === 0 && types.length === 0 ? (
        <EmptyState icon={Layers} title="Nothing to review" description="New suggestions appear after detection runs (every 15 minutes, for new or retitled tracks)." />
      ) : (
        <>
          {rels.length > 0 && (
            <section aria-labelledby="review-links" className="grid gap-3">
              <div className="flex flex-wrap items-center gap-2">
                <h2 id="review-links" className="text-base font-semibold">
                  Links ({review.data!.total.toLocaleString("en-US")})
                </h2>
                <span className="ml-auto flex gap-2">
                  <Button size="sm" variant="outline" disabled={selected.length === 0 || bulk.isPending} onClick={() => bulk.mutate({ ids: selected, status: "confirmed" })}>
                    <Check aria-hidden /> Confirm selected
                  </Button>
                  <Button size="sm" variant="ghost" disabled={selected.length === 0 || bulk.isPending} onClick={() => bulk.mutate({ ids: selected, status: "rejected" })}>
                    <X aria-hidden /> Reject selected
                  </Button>
                </span>
              </div>
              <ul className="grid gap-2" data-testid="review-relationships">
                {rels.map((r) => (
                  <li key={r.id} className="grid min-w-0 gap-1.5 rounded-xl border bg-card p-3" data-testid="review-relationship">
                    <div className="flex min-w-0 items-start gap-2">
                      <Checkbox checked={selected.includes(r.id)} onCheckedChange={(v) => setSelected((s) => (v === true ? [...s, r.id] : s.filter((x) => x !== r.id)))} aria-label={`Select the link for ${r.track?.title ?? "this track"}`} className="mt-1.5" />
                      <div className="grid min-w-0 flex-1 gap-1">
                        <MiniTrack track={r.track} />
                        <p className="pl-8 text-xs text-muted-foreground">{r.kind === "derived_from" ? "was made from" : "performs"}</p>
                        {r.related_track ? (
                          <MiniTrack track={r.related_track} />
                        ) : r.composition ? (
                          <Link href={`/compositions/${r.composition.id}`} className="pl-8 text-sm hover:underline">
                            {r.composition.title}
                            {r.composition.original_artist ? ` — ${r.composition.original_artist}` : ""}
                          </Link>
                        ) : null}
                      </div>
                    </div>
                    <p className="pl-8 text-xs text-muted-foreground">{[confidenceText(r.confidence), ...evidenceWords(r.evidence, r.method)].filter(Boolean).join(" · ")}</p>
                    {similarityWords(r.similarity).length > 0 && (
                      <ul className="grid gap-0.5 pl-8 text-xs text-muted-foreground" aria-label="What Sonara measured" data-testid="review-measured">
                        {similarityWords(r.similarity).map((m) => (
                          <li key={m}>{m}</li>
                        ))}
                      </ul>
                    )}
                    <div className="flex gap-1 pl-8">
                      <Button size="xs" variant="outline" onClick={() => bulk.mutate({ ids: [r.id], status: "confirmed" })} disabled={bulk.isPending}>
                        <Check aria-hidden /> Confirm
                      </Button>
                      <Button size="xs" variant="ghost" onClick={() => bulk.mutate({ ids: [r.id], status: "rejected" })} disabled={bulk.isPending}>
                        <X aria-hidden /> Reject
                      </Button>
                    </div>
                  </li>
                ))}
              </ul>
            </section>
          )}
          {types.length > 0 && (
            <section aria-labelledby="review-types" className="grid gap-2">
              <h2 id="review-types" className="text-base font-semibold">
                Suggested version types
              </h2>
              <ul className="grid gap-2" data-testid="review-types">
                {types.map((x) => (
                  <li key={`${x.track.id}-${x.type.slug}`} className="flex min-w-0 flex-wrap items-center gap-2 rounded-xl border bg-card p-3">
                    <div className="min-w-0 flex-1">
                      <MiniTrack track={x.track} />
                    </div>
                    <TypeBadge slug={x.type.slug} catalog={catalog} suggested />
                    {(x.type.sources ?? []).length > 0 && <span className="w-full text-xs text-muted-foreground sm:w-auto">{sourceWords(x.type.sources).join("; ")}</span>}
                    <Button size="xs" variant="outline" onClick={() => typeDecision.mutate({ trackId: x.track.id, slug: x.type.slug, status: "confirmed" })}>
                      Confirm
                    </Button>
                    <Button size="xs" variant="ghost" onClick={() => typeDecision.mutate({ trackId: x.track.id, slug: x.type.slug, status: "rejected" })}>
                      Reject
                    </Button>
                  </li>
                ))}
              </ul>
            </section>
          )}
        </>
      )}
    </div>
  );
}

// --- statistics ---------------------------------------------------------------------------------------------------

export function CompositionStats({ params }: { params: Record<string, string | number | undefined> }) {
  const stats = useQuery({ queryKey: ["statistics", "compositions", JSON.stringify(params)], queryFn: () => versionsApi.compositionStats({ ...params, limit: 10 }) });
  const items = (stats.data?.items ?? []).filter((i) => i.recordings.length > 1);
  if (items.length === 0) return null;
  return (
    <section aria-labelledby="songs-across" className="grid min-w-0 gap-3" data-testid="stats-compositions">
      <h2 id="songs-across" className="text-base font-semibold tracking-tight">
        Songs across versions
      </h2>
      <ol className="grid gap-2">
        {items.map((i) => (
          <li key={i.composition.id} className="grid min-w-0 gap-1 rounded-xl border bg-card p-3">
            <div className="flex min-w-0 items-baseline gap-2">
              <Link href={`/compositions/${i.composition.id}`} className="min-w-0 truncate font-medium hover:underline">
                {i.composition.title}
              </Link>
              <span className="ml-auto shrink-0 text-sm tabular-nums">{i.plays.toLocaleString("en-US")} plays</span>
            </div>
            <p className="text-xs text-muted-foreground">{i.recordings.map((r) => `${r.track.title} (${r.plays.toLocaleString("en-US")})`).join(" · ")}</p>
          </li>
        ))}
      </ol>
    </section>
  );
}

/** Compositions (songs) whose own genres include this genre or one of its sub-genres, apart from each recording's genres. */
export function GenreCompositions({ genreId, genreName }: { genreId: string; genreName: string }) {
  const songs = useQuery({ queryKey: ["versions", "compositions", "genre", genreId], queryFn: () => versionsApi.compositions({ genre_id: genreId, limit: 24 }) });
  const items = songs.data?.items ?? [];
  if (items.length === 0) return null;
  return (
    <section aria-labelledby={`genre-songs-${genreId}`} className="grid w-full min-w-0 gap-1.5" data-testid="genre-compositions">
      <h2 id={`genre-songs-${genreId}`} className="text-sm font-medium">
        Songs whose composition is {genreName}
      </h2>
      <ul className="flex min-w-0 flex-wrap gap-1.5">
        {items.map((c) => (
          <li key={c.id}>
            <Link href={`/compositions/${c.id}`} className="inline-flex h-7 max-w-full items-center rounded-full border bg-background/50 px-3 text-sm outline-none hover:border-foreground/30 focus-visible:ring-2 focus-visible:ring-ring">
              <span className="truncate">
                {c.title}
                {c.original_artist ? ` · ${c.original_artist}` : ""}
              </span>
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}

"use client";

/**
 * Sonara Time Machine (Phase 41), W2: the historical library (`/time-machine/library`): what your library held at a
 * moment. Around a date it's an approximation from when files were added to Sonara (the API says how approximate);
 * exactly, it's a Sonara Vault recovery point's catalog, opened only when you ask (reading it may download the catalog
 * from where the point is stored; Vault's transfer limits apply). Tracks still in your library play; ones that are gone
 * stay as references. A playlist can be made from what a point held. Nothing is restored here: Vault's explorer and
 * restores do that, linked.
 */
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Archive, FolderOpen, Library } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useMemo, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { EmptyState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ToneBadge } from "@/components/ui/tone-badge";
import { useVaultAccess } from "@/components/vault/recovery/shared";
import { errorMessage } from "@/lib/api/errors";
import { invalidatePlaylist, useCanCreatePlaylists } from "@/lib/library/use-playlists";
import { retryUnlessDisabled } from "@/lib/timemachine/api";
import { countLabel, formatDay, formatInstantDay } from "@/lib/timemachine/format";
import {
  historicalLibraryApi,
  historicalLibraryKeys,
  isRecord,
  LIBRARY_KIND_LABELS,
  LIBRARY_KINDS,
  pointTrackIds,
  RECORD_SOURCE,
  recordAlbum,
  recordArtists,
  vaultExplorerHref,
  yearsAgo,
  type ContentsAnswer,
  type LibraryKind,
  type LibraryRecord,
  type RecoveryPointSummary,
} from "@/lib/timemachine/library";
import type { TimeMachineItem } from "@/lib/timemachine/types";
import { formatDateTime } from "@/lib/utils/format";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { CoverageNote } from "../shared/coverage-note";
import { ItemActions } from "../shared/item-actions";
import { ItemList } from "../shared/item-list";
import { Fact, LoadError, MoreButton, SectionHeading } from "../w2/common";

function Around({ onPoint }: { onPoint: (point: RecoveryPointSummary) => void }) {
  const [date, setDate] = useState(() => yearsAgo(1));
  const day = useDebouncedValue(date, 400);
  const valid = /^\d{4}-\d{2}-\d{2}$/.test(day);
  const around = useInfiniteQuery({
    queryKey: historicalLibraryKeys.around(day),
    queryFn: ({ pageParam }) => historicalLibraryApi.around(day, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    enabled: valid,
    retry: retryUnlessDisabled,
  });
  const first = around.data?.pages[0];
  const items = useMemo(() => around.data?.pages.flatMap((p) => p.items) ?? [], [around.data]);
  return (
    <section className="grid min-w-0 gap-3" aria-labelledby="tm-library-around" data-testid="timemachine-library-around">
      <h3 id="tm-library-around" className="text-base font-semibold tracking-tight">
        Around a date
      </h3>
      <FormField label="Your library on" className="w-full sm:w-56">
        {(control) => <Input {...control} type="date" value={date} max={yearsAgo(0)} onChange={(e) => setDate(e.target.value)} data-testid="timemachine-library-date" />}
      </FormField>
      {!valid ? null : around.isPending ? (
        <LoadingRegion label="Loading your library then">
          <ListSkeleton rows={4} />
        </LoadingRegion>
      ) : around.isError ? (
        <LoadError error={around.error} title="Couldn’t work out your library then" onRetry={() => void around.refetch()} />
      ) : first ? (
        <div className="grid min-w-0 gap-3">
          <p className="rounded-xl border border-amber-500/40 bg-amber-500/5 p-3 text-sm" role="note">
            {first.label}
          </p>
          <dl className="grid grid-cols-2 gap-2 sm:grid-cols-3">
            <Fact label="Tracks">{first.counts.tracks.toLocaleString("en-US")}</Fact>
            <Fact label="Albums">{first.counts.albums.toLocaleString("en-US")}</Fact>
            <Fact label="Artists">{first.counts.artists.toLocaleString("en-US")}</Fact>
            <Fact label="Added in the 30 days before">{first.counts.added_in_previous_30_days.toLocaleString("en-US")}</Fact>
            <Fact label="Added since">{first.counts.added_since.toLocaleString("en-US")}</Fact>
          </dl>
          <CoverageNote warnings={first.warnings} />
          {first.nearest_point && (
            <p className="text-sm">
              The nearest recovery point is from {formatDateTime(first.nearest_point.created_at)}: it shows exactly what your library held.{" "}
              <Button variant="link" className="h-auto p-0" onClick={() => onPoint(first.nearest_point!)} data-testid="timemachine-library-nearest">
                Look at that point
              </Button>
            </p>
          )}
          {items.length > 0 && <ItemActions items={items} label={`Your library on ${formatDay(first.date, "long")}`} contextId={`library-around:${first.date}`} save={false} />}
          <ItemList
            items={items}
            label={`Your library on ${formatDay(first.date, "long")}, newest added first`}
            contextId={`library-around:${first.date}`}
            numbering="index"
            evidence={(item) => {
              const added = (item.evidence as { added_at?: string }).added_at;
              return added ? `Added ${formatDateTime(added)}` : null;
            }}
            empty={<EmptyState icon={Library} title="Nothing had been added to Sonara by then" />}
          />
          <MoreButton hasMore={Boolean(around.hasNextPage)} loading={around.isFetchingNextPage} onLoad={() => void around.fetchNextPage()} />
        </div>
      ) : null}
    </section>
  );
}

function MakePlaylist({ point, source, ids, entityId, name, label }: { point: RecoveryPointSummary; source: "tracks" | "album" | "artist" | "playlist"; ids?: string[]; entityId?: string; name: string; label: string }) {
  const queryClient = useQueryClient();
  const router = useRouter();
  const canCreate = useCanCreatePlaylists();
  const make = useMutation({
    mutationFn: () => historicalLibraryApi.playlist(point.id, { source, ids, entity_id: entityId, name: name.slice(0, 200) }),
    onSuccess: (made) => {
      invalidatePlaylist(queryClient, made.playlist_id);
      toast.success(`Made “${made.name}”`, {
        description: [made.slots ? `${countLabel(made.slots, "empty slot")} for tracks that are gone` : null, made.hidden ? `${made.hidden} hidden by your restrictions` : null].filter(Boolean).join(" · ") || undefined,
        action: { label: "Open", onClick: () => router.push(`/playlists/${made.playlist_id}`) },
      });
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t make the playlist.")),
  });
  if (!canCreate) return null;
  return (
    <Button variant="outline" size="sm" onClick={() => make.mutate()} disabled={make.isPending || (source === "tracks" && !ids?.length)} data-testid="timemachine-library-make-playlist">
      {make.isPending ? "Making…" : label}
    </Button>
  );
}

function RecordRow({ point, record, onOpen }: { point: RecoveryPointSummary; record: LibraryRecord; onOpen: (record: LibraryRecord) => void }) {
  const artists = recordArtists(record);
  const album = recordAlbum(record);
  const count = record.track_count ?? record.entry_count;
  return (
    <li className="grid min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-2 rounded-lg px-2 py-1.5">
      <div className="grid min-w-0 gap-0.5">
        <span className="flex min-w-0 flex-wrap items-center gap-2">
          <span className="truncate text-sm font-medium">{record.name ?? "Untitled"}</span>
          <ToneBadge tone={record.exists_now ? "good" : "neutral"}>{record.exists_now ? "In your library now" : "Not in your library now"}</ToneBadge>
        </span>
        <span className="truncate text-xs text-muted-foreground">{[artists, album, record.year ? String(record.year) : null, typeof count === "number" ? countLabel(count, record.kind === "playlists" ? "entry" : "track", record.kind === "playlists" ? "entries" : "tracks") : null].filter(Boolean).join(" · ")}</span>
      </div>
      <div className="flex flex-wrap justify-end gap-1">
        <Button variant="ghost" size="sm" onClick={() => onOpen(record)}>
          Show tracks
        </Button>
        <MakePlaylist point={point} source={RECORD_SOURCE[record.kind]} entityId={record.id} name={`${record.name ?? "Playlist"} (${formatInstantDay(point.created_at)})`} label="Make a playlist" />
      </div>
    </li>
  );
}

function Opened({ point }: { point: RecoveryPointSummary }) {
  const [kind, setKind] = useState<LibraryKind>("tracks");
  const [text, setText] = useState("");
  const [record, setRecord] = useState<LibraryRecord | null>(null);
  const q = useDebouncedValue(text.trim(), 300);
  const query = record
    ? record.kind === "albums"
      ? { kind: "tracks" as const, album_id: record.id, limit: 100 }
      : record.kind === "artists"
        ? { kind: "tracks" as const, artist_id: record.id, limit: 100 }
        : null
    : { kind, q, limit: 100 };
  const contents = useInfiniteQuery({
    queryKey: historicalLibraryKeys.contents(point.id, query ?? {}),
    queryFn: ({ pageParam }) => historicalLibraryApi.contents(point.id, { ...(query ?? {}), cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last: ContentsAnswer) => (last.state === "ready" ? (last.next_cursor ?? undefined) : undefined),
    enabled: query !== null,
    retry: retryUnlessDisabled,
  });
  const detail = useQuery({
    queryKey: historicalLibraryKeys.detail(point.id, "playlists", record?.id ?? ""),
    queryFn: () => historicalLibraryApi.detail(point.id, "playlists", record!.id),
    enabled: record?.kind === "playlists",
    retry: retryUnlessDisabled,
  });
  const pages = contents.data?.pages;
  const ready = pages?.[0]?.state === "ready" ? pages[0] : null;
  const rows = useMemo(() => pages?.flatMap((p) => (p.state === "ready" ? p.items : [])) ?? [], [pages]);
  const tracks = rows.filter((r): r is TimeMachineItem => !isRecord(r));
  const records = rows.filter(isRecord);
  const when = formatDateTime(point.created_at);
  const playlistItems = detail.data?.state === "ready" ? detail.data.items : [];
  const shownTracks = record?.kind === "playlists" ? playlistItems : tracks;
  const listLabel = record ? `${record.name ?? "Untitled"} at the point of ${when}` : `Tracks at the point of ${when}`;
  const results =
    contents.isPending && query ? (
      <ListSkeleton rows={4} />
    ) : contents.isError ? (
      <LoadError error={contents.error} title="Couldn’t read this recovery point" onRetry={() => void contents.refetch()} />
    ) : record?.kind === "playlists" && detail.isPending ? (
      <ListSkeleton rows={4} />
    ) : record?.kind === "playlists" && detail.isError ? (
      <LoadError error={detail.error} title="Couldn’t read this playlist" />
    ) : record || kind === "tracks" ? (
      <>
        {shownTracks.length > 0 && (
          <div className="flex flex-wrap items-start gap-2">
            <ItemActions items={shownTracks} label={listLabel} contextId={`library-point:${point.id}`} save={false} />
            {record ? (
              <MakePlaylist point={point} source={RECORD_SOURCE[record.kind]} entityId={record.id} name={`${record.name ?? "Playlist"} (${formatInstantDay(point.created_at)})`} label="Make a playlist of these" />
            ) : (
              <MakePlaylist point={point} source="tracks" ids={pointTrackIds(shownTracks)} name={`Library, ${formatInstantDay(point.created_at)}`} label="Make a playlist of these" />
            )}
          </div>
        )}
        <ItemList items={shownTracks} label={listLabel} contextId={`library-point:${point.id}`} numbering="index" evidence={false} hidden={record?.kind === "playlists" && detail.data?.state === "ready" ? detail.data.hidden : (ready?.hidden ?? 0)} empty={<p className="text-sm text-muted-foreground">Nothing here.</p>} />
      </>
    ) : (
      <ul className="grid min-w-0 gap-1" aria-label={`${LIBRARY_KIND_LABELS[kind]} at the point of ${when}`}>
        {records.length === 0 ? <li className="text-sm text-muted-foreground">Nothing here.</li> : records.map((r) => <RecordRow key={r.id} point={point} record={r} onOpen={setRecord} />)}
      </ul>
    );
  const more = !record || record.kind !== "playlists" ? <MoreButton hasMore={Boolean(contents.hasNextPage)} loading={contents.isFetchingNextPage} onLoad={() => void contents.fetchNextPage()} /> : null;
  return (
    <div className="grid min-w-0 gap-3" data-testid="timemachine-library-point-contents">
      {ready && (
        <dl className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          {LIBRARY_KINDS.map((k) => (
            <Fact key={k} label={LIBRARY_KIND_LABELS[k]}>
              {(ready.counts[k] ?? 0).toLocaleString("en-US")}
            </Fact>
          ))}
        </dl>
      )}
      {record ? (
        <>
          <Button variant="ghost" className="justify-self-start" onClick={() => setRecord(null)}>
            Back to {LIBRARY_KIND_LABELS[record.kind].toLowerCase()}
          </Button>
          {results}
          {more}
        </>
      ) : (
        <Tabs value={kind} onValueChange={(v) => setKind(v as LibraryKind)} className="grid min-w-0 gap-3">
          <div className="flex flex-wrap items-end gap-3">
            <TabsList aria-label="What to show" className="h-auto flex-wrap">
              {LIBRARY_KINDS.map((k) => (
                <TabsTrigger key={k} value={k}>
                  {LIBRARY_KIND_LABELS[k]}
                </TabsTrigger>
              ))}
            </TabsList>
            <FormField label="Search" className="w-full sm:w-64">
              {(control) => <Input {...control} type="search" value={text} onChange={(e) => setText(e.target.value)} maxLength={200} />}
            </FormField>
          </div>
          <TabsContent value={kind} className="grid min-w-0 gap-3">
            {results}
            {more}
          </TabsContent>
        </Tabs>
      )}
    </div>
  );
}

function PointView({ point: initial }: { point: RecoveryPointSummary }) {
  const queryClient = useQueryClient();
  const counts = useQuery({
    queryKey: historicalLibraryKeys.counts(initial.id),
    queryFn: () => historicalLibraryApi.contents(initial.id),
    retry: retryUnlessDisabled,
    refetchInterval: (q) => (q.state.data?.state === "preparing" ? 5000 : false),
  });
  const open = useMutation({
    mutationFn: () => historicalLibraryApi.open(initial.id),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: historicalLibraryKeys.all }),
    onError: (e) => toast.error(errorMessage(e, "Couldn’t open this recovery point.")),
  });
  const state = counts.data?.state;
  const when = formatDateTime(initial.created_at);
  return (
    <section className="grid min-w-0 gap-3 rounded-xl border bg-card p-3" aria-labelledby="tm-library-point" data-testid="timemachine-library-point">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <h4 id="tm-library-point" className="text-sm font-semibold">
          Your library at the recovery point of {when}
        </h4>
        <Button variant="outline" size="sm" asChild>
          <Link href={vaultExplorerHref(initial.id)}>
            <Archive aria-hidden /> Restore through Vault
          </Link>
        </Button>
      </div>
      {counts.isPending ? (
        <ListSkeleton rows={2} />
      ) : counts.isError ? (
        <LoadError error={counts.error} title="Couldn’t read this recovery point" onRetry={() => void counts.refetch()} />
      ) : state === "ready" ? (
        <Opened point={initial} />
      ) : (
        <div className="grid gap-2">
          <p className="text-sm text-muted-foreground">{counts.data && "message" in counts.data ? counts.data.message : ""}</p>
          {state === "not_opened" && (
            <Button className="justify-self-start" onClick={() => open.mutate()} disabled={open.isPending} data-testid="timemachine-library-open">
              <FolderOpen aria-hidden /> {open.isPending ? "Opening…" : "Open this recovery point"}
            </Button>
          )}
          {state === "preparing" && (
            <p className="text-sm" role="status">
              Reading its catalog… This page updates when it’s done.
            </p>
          )}
        </div>
      )}
    </section>
  );
}

function Points({ selected, onSelect }: { selected: RecoveryPointSummary | null; onSelect: (point: RecoveryPointSummary | null) => void }) {
  const points = useInfiniteQuery({
    queryKey: historicalLibraryKeys.points(),
    queryFn: ({ pageParam }) => historicalLibraryApi.points(pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    retry: retryUnlessDisabled,
  });
  const items = useMemo(() => points.data?.pages.flatMap((p) => p.items) ?? [], [points.data]);
  const warnings = points.data?.pages[0]?.warnings ?? [];
  return (
    <section className="grid min-w-0 gap-3" aria-labelledby="tm-library-points" data-testid="timemachine-library-points">
      <h3 id="tm-library-points" className="text-base font-semibold tracking-tight">
        Exactly, from a recovery point
      </h3>
      <p className="text-sm text-muted-foreground">Sonara Vault’s recovery points hold a catalog of your library. Opening one reads its catalog, which may take a moment and may download it from where the point is stored.</p>
      {points.isPending ? (
        <ListSkeleton rows={3} />
      ) : points.isError ? (
        <LoadError error={points.error} title="Couldn’t load recovery points" onRetry={() => void points.refetch()} />
      ) : items.length === 0 ? (
        <>
          <CoverageNote warnings={warnings} />
          <EmptyState icon={Archive} title="No recovery points of your library yet" description="Sonara Vault makes them on its schedule." />
        </>
      ) : (
        <>
          <ul className="grid min-w-0 gap-1">
            {items.map((p) => (
              <li key={p.id} className="flex min-w-0 flex-wrap items-center justify-between gap-2 rounded-lg px-2 py-1.5">
                <span className="grid min-w-0 gap-0.5">
                  <span className="text-sm font-medium">{formatDateTime(p.created_at)}</span>
                  <span className="text-xs text-muted-foreground">
                    {p.kind === "complete" ? "Complete" : p.kind === "partial" ? "Partial" : p.kind}
                    {p.opened ? " · opened" : p.preparing ? " · being read" : ""}
                    {!p.explorable ? (p.has_catalog ? " · can’t be read right now" : " · holds no catalog") : ""}
                  </span>
                </span>
                <Button variant={selected?.id === p.id ? "secondary" : "outline"} size="sm" disabled={!p.explorable} aria-pressed={selected?.id === p.id} onClick={() => onSelect(selected?.id === p.id ? null : p)}>
                  {selected?.id === p.id ? "Showing" : "Look at it"}
                </Button>
              </li>
            ))}
          </ul>
          <MoreButton hasMore={Boolean(points.hasNextPage)} loading={points.isFetchingNextPage} onLoad={() => void points.fetchNextPage()} />
        </>
      )}
      {selected && <PointView key={selected.id} point={selected} />}
    </section>
  );
}

export function HistoricalLibrary() {
  const access = useVaultAccess();
  const [point, setPoint] = useState<RecoveryPointSummary | null>(null);
  return (
    <div className="grid min-w-0 gap-8" data-testid="timemachine-library">
      <SectionHeading
        title="Historical library"
        description={
          access.use ? (
            <>
              What your library held at a moment. Nothing is restored from here: restoring is Sonara Vault’s, in its{" "}
              <Link href="/vault/explorer" className="underline underline-offset-4">
                explorer
              </Link>{" "}
              and{" "}
              <Link href="/vault/restores" className="underline underline-offset-4">
                restores
              </Link>
              .
            </>
          ) : (
            "What your library held around a date, worked out from when files were added to Sonara."
          )
        }
      />
      <Around onPoint={setPoint} />
      {access.use ? <Points selected={point} onSelect={setPoint} /> : null}
    </div>
  );
}

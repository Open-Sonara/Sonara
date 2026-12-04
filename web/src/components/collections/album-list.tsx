"use client";

import { useInfiniteQuery, useMutation, useQuery, useQueryClient, type InfiniteData, type UseInfiniteQueryResult } from "@tanstack/react-query";
import { useVirtualizer } from "@tanstack/react-virtual";
import { Check, Disc3, ListChecks, X } from "lucide-react";
import Link from "next/link";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Progress } from "@/components/ui/progress";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { catalogApi, catalogKeys, completenessText, MATCH_STATE_LABELS, ownedText, type AlbumList, type AlbumListItem, type AlbumListState, type ReviewState } from "@/lib/collections/catalog";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { useJobWatch } from "./album-completeness";

const ROW_HEIGHT = 68;
const STATES: { value: AlbumListState; label: string }[] = [
  { value: "incomplete", label: "Incomplete" },
  { value: "complete", label: "Complete" },
  { value: "unknown", label: "Tracklist unknown" },
  { value: "all", label: "All albums" },
];
const SORTS = [
  { value: "completion", label: "Closest to complete" },
  { value: "title", label: "Title" },
] as const;

function scrollParent(): HTMLElement | null {
  return typeof document === "undefined" ? null : document.getElementById("main");
}

/** Collections → Albums: owned albums by completeness (complete, incomplete), virtualized for large libraries. */
export function AlbumCompletenessList() {
  const user = useCurrentUser();
  const queryClient = useQueryClient();
  const [state, setState] = useState<AlbumListState>("incomplete");
  const [sort, setSort] = useState<"completion" | "title">("completion");
  const [search, setSearch] = useState("");
  const q = useDebouncedValue(search.trim(), 250);
  const params = useMemo(() => ({ state, sort, q: q || undefined, limit: 100 }), [state, sort, q]);
  const pages = useInfiniteQuery({
    queryKey: catalogKeys.albumList(params),
    queryFn: ({ pageParam }) => catalogApi.albumList({ ...params, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  const job = useJobWatch(() => void queryClient.invalidateQueries({ queryKey: catalogKeys.all }));
  const check = useMutation({
    mutationFn: () => catalogApi.checkAlbums(),
    onSuccess: (r) => {
      toast.success("Checking your albums…");
      job.watch(r.job.id);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t start the check.")),
  });
  const first = pages.data?.pages[0];
  const albums = useMemo(() => pages.data?.pages.flatMap((p) => p.items) ?? [], [pages.data]);
  const canCheck = hasPermission(user, "collections.use") || hasPermission(user, "collections.manage");
  const totals = first?.totals;
  const label = (v: AlbumListState, text: string) => {
    if (!totals || v === "all") return text;
    return `${text} (${totals[v as keyof typeof totals].toLocaleString("en-US")})`;
  };

  return (
    <div className="grid min-w-0 gap-4">
      <div className="grid gap-1">
        <h2 className="text-lg font-semibold tracking-tight">Albums</h2>
        <p className="text-sm text-muted-foreground text-pretty">
          Your albums compared with the tracklist of the edition each one is. An album isn’t incomplete because another edition has more tracks.
        </p>
      </div>
      <div className="grid grid-cols-1 gap-2 sm:flex sm:flex-wrap sm:items-center">
        <Select value={state} onValueChange={(v) => setState(v as AlbumListState)}>
          <SelectTrigger className="h-9 w-full sm:w-56" aria-label={`${STATES.find((s) => s.value === state)?.label ?? ""}: which albums to show`} data-testid="albums-state">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {STATES.map((s) => (
              <SelectItem key={s.value} value={s.value}>
                {label(s.value, s.label)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Select value={sort} onValueChange={(v) => setSort(v as "completion" | "title")}>
          <SelectTrigger className="h-9 w-full sm:w-48" aria-label={`${SORTS.find((s) => s.value === sort)?.label ?? ""}: sort order`}>
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {SORTS.map((s) => (
              <SelectItem key={s.value} value={s.value}>
                {s.label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search albums or artists" aria-label="Search albums or artists" className="h-9 sm:w-64" data-testid="albums-search" />
      </div>
      {first && first.pending > 0 && (
        <div className="flex flex-wrap items-center gap-3 rounded-lg border bg-muted/30 px-3 py-2 text-sm" data-testid="albums-pending">
          <span>
            {first.pending.toLocaleString("en-US")} album{first.pending === 1 ? "" : "s"} not checked yet.
          </span>
          {canCheck && (
            <Button variant="outline" className="h-9" onClick={() => check.mutate()} disabled={check.isPending || job.running} data-testid="albums-check">
              <ListChecks aria-hidden /> {job.running ? "Checking…" : "Check all albums"}
            </Button>
          )}
        </div>
      )}
      <AlbumRows pages={pages} albums={albums} />
      {hasPermission(user, "metadata.edit") && <MatchReview />}
    </div>
  );
}

function AlbumRows({ pages, albums }: { pages: UseInfiniteQueryResult<InfiniteData<AlbumList>>; albums: AlbumListItem[] }) {
  const listRef = useRef<HTMLUListElement>(null);
  const [scrollMargin, setScrollMargin] = useState(0);
  useLayoutEffect(() => {
    const measure = () => {
      const list = listRef.current;
      const main = scrollParent();
      if (!list || !main) return;
      setScrollMargin(list.getBoundingClientRect().top - main.getBoundingClientRect().top + main.scrollTop);
    };
    measure();
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, [pages.isSuccess]);
  const count = albums.length + (pages.hasNextPage ? 1 : 0);
  // eslint-disable-next-line react-hooks/incompatible-library -- TanStack Virtual is used as documented
  const virtualizer = useVirtualizer({
    count,
    getScrollElement: scrollParent,
    estimateSize: () => ROW_HEIGHT,
    overscan: 10,
    scrollMargin,
    getItemKey: (index) => albums[index]?.album_id ?? `more-${index}`,
  });
  const items = virtualizer.getVirtualItems();
  const lastVisible = items.at(-1)?.index ?? 0;
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = pages;
  useEffect(() => {
    if (hasNextPage && !isFetchingNextPage && lastVisible >= albums.length - 20) void fetchNextPage();
  }, [lastVisible, albums.length, hasNextPage, isFetchingNextPage, fetchNextPage]);

  if (pages.isPending) return <ListSkeleton rows={5} />;
  if (pages.isError) return <ErrorState error={pages.error} title="Couldn’t load the albums" onRetry={() => void pages.refetch()} />;
  if (albums.length === 0) return <EmptyState icon={Disc3} title="No albums here" description="Albums show up once Sonara has checked them." />;
  // Few albums (and test environments without a scroll container) render without virtualization.
  const rows = items.length > 0 ? items : albums.map((_, index) => ({ index, key: albums[index].album_id, start: index * ROW_HEIGHT }));
  return (
    <ul ref={listRef} aria-label="Albums" className="relative min-w-0" style={{ height: items.length > 0 ? virtualizer.getTotalSize() : undefined }} data-testid="albums-list">
      {rows.map((item) => {
        const album = albums[item.index];
        return (
          <li
            key={item.key}
            data-index={item.index}
            ref={items.length > 0 ? virtualizer.measureElement : undefined}
            className={items.length > 0 ? "absolute left-0 top-0 w-full" : undefined}
            style={items.length > 0 ? { transform: `translateY(${item.start - virtualizer.options.scrollMargin}px)` } : undefined}
            aria-posinset={item.index + 1}
          >
            {album ? <AlbumRow album={album} /> : <Skeleton className="m-1 h-14" />}
          </li>
        );
      })}
    </ul>
  );
}

function AlbumRow({ album }: { album: AlbumListItem }) {
  return (
    <div className="flex min-w-0 items-center gap-3 rounded-lg px-2 py-1.5 hover:bg-accent/40" data-testid="album-completeness-row">
      {album.artwork_url ? (
        <Artwork src={album.artwork_url} size={128} className="size-12 shrink-0" rounded="rounded-md" sizes="48px" alt="" />
      ) : (
        <div className="grid size-12 shrink-0 place-items-center rounded-md bg-muted text-muted-foreground" aria-hidden>
          <Disc3 className="size-5" />
        </div>
      )}
      <div className="grid min-w-0 flex-1 gap-0.5">
        <Link href={`/albums/${album.album_id}`} className="truncate rounded-sm font-medium outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
          {album.title}
        </Link>
        <span className="truncate text-xs text-muted-foreground">
          {[album.artist.name, album.year, album.edition_label].filter(Boolean).join(" · ")}
        </span>
        {album.completion !== null && <Progress value={Math.min(100, album.completion)} aria-hidden className="h-1 max-w-48" />}
      </div>
      <div className="grid shrink-0 justify-items-end gap-0.5 text-right text-xs">
        <span className="font-medium tabular-nums">{ownedText(album)}</span>
        <span className="tabular-nums text-muted-foreground">{completenessText(album)}</span>
        {album.provisional && album.expected !== null && <ToneBadge tone="neutral">Provisional</ToneBadge>}
      </div>
    </div>
  );
}

/** Recording matches waiting for a person (``metadata.edit``): confirm or reject; nothing here deletes media. */
export function MatchReview({ collectionId }: { collectionId?: UUID }) {
  const queryClient = useQueryClient();
  const [state, setState] = useState<ReviewState>("review");
  const params = { state, collection_id: collectionId, limit: 50 };
  const query = useQuery({ queryKey: catalogKeys.matches(params), queryFn: () => catalogApi.matches(params) });
  const decide = useMutation({
    mutationFn: ({ id, confirm }: { id: UUID; confirm: boolean }) => (confirm ? catalogApi.confirmMatch(id) : catalogApi.rejectMatch(id)),
    onSuccess: (_, v) => {
      toast.success(v.confirm ? "Match confirmed" : "Match rejected");
      void queryClient.invalidateQueries({ queryKey: catalogKeys.all });
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save the decision.")),
  });
  return (
    <section aria-labelledby="match-review-title" className="grid gap-3" data-testid="match-review">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="match-review-title" className="text-lg font-semibold tracking-tight">
          Matches to review
        </h2>
        <Select value={state} onValueChange={(v) => setState(v as ReviewState)}>
          <SelectTrigger className="h-9 w-56" aria-label={`${MATCH_STATE_LABELS[state]}: which matches to show`}>
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {(["review", "possible", "conflicting"] as const).map((s) => (
              <SelectItem key={s} value={s}>
                {MATCH_STATE_LABELS[s]}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
      {query.isPending ? (
        <ListSkeleton rows={2} />
      ) : query.isError ? (
        <ErrorState error={query.error} title="Couldn’t load the matches" onRetry={() => void query.refetch()} />
      ) : query.data.items.length === 0 ? (
        <p className="text-sm text-muted-foreground">Nothing waits for review.</p>
      ) : (
        <ul className="grid gap-2">
          {query.data.items.map((m) => (
            <li key={m.id} className="grid gap-2 rounded-lg border p-3 text-sm sm:flex sm:items-center sm:justify-between" data-testid="match-review-item">
              <div className="grid min-w-0 gap-0.5">
                <span>
                  <span className="text-muted-foreground">Expected: </span>
                  <span className="font-medium">{m.expected.title ?? "Unknown recording"}</span>
                  {m.expected.artist && <span className="text-muted-foreground"> by {m.expected.artist}</span>}
                  {m.expected.release && <span className="text-muted-foreground"> on {m.expected.release}</span>}
                </span>
                <span>
                  <span className="text-muted-foreground">Your track: </span>
                  <span className="font-medium">{m.track?.title}</span>
                  {m.track?.artists.length ? <span className="text-muted-foreground"> by {m.track.artists.join(", ")}</span> : null}
                  {m.track?.album && <span className="text-muted-foreground"> on {m.track.album}</span>}
                </span>
                {m.confidence !== null && <span className="text-xs text-muted-foreground">Confidence {Math.round(m.confidence * 100)} %</span>}
              </div>
              <div className="flex gap-2">
                <Button variant="outline" className="h-9" disabled={decide.isPending} onClick={() => decide.mutate({ id: m.id, confirm: true })} aria-label={`Confirm: ${m.track?.title ?? "this track"} is ${m.expected.title ?? "the recording"}`}>
                  <Check aria-hidden /> Confirm
                </Button>
                <Button variant="ghost" className="h-9" disabled={decide.isPending} onClick={() => decide.mutate({ id: m.id, confirm: false })} aria-label={`Reject: ${m.track?.title ?? "this track"} isn’t ${m.expected.title ?? "the recording"}`}>
                  <X aria-hidden /> Reject
                </Button>
              </div>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

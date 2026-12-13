"use client";

/**
 * Sonara Time Machine (Phase 41), W2: First known listens and milestones (`/time-machine/first-listens`). Milestones
 * (your first known play, the 100th to 100,000th play, your busiest day, your longest session, first known listens of
 * artists and genres, your first dated favorite and first playlist) by year, each with when, what it rests on and
 * whether imported history reached it; and the recordings, albums and artists you first listened to in a period. Always
 * "first known": Sonara only knows the history it has, and an older import can move a first listen earlier.
 */
import { useInfiniteQuery } from "@tanstack/react-query";
import { Flag, Play } from "lucide-react";
import Link from "next/link";
import { useMemo, useState } from "react";
import { FormField } from "@/components/ui/form-field";
import { SelectField } from "@/components/ui/fields";
import { EmptyState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { retryUnlessDisabled } from "@/lib/timemachine/api";
import { countLabel } from "@/lib/timemachine/format";
import { isPlayableItem, playItems } from "@/lib/timemachine/items";
import { nextOffset, renumber } from "@/lib/timemachine/lists";
import {
  byYear,
  firstKnownText,
  MILESTONE_GROUPS,
  milestoneDetail,
  milestoneHeading,
  milestoneHref,
  milestoneKeys,
  milestonesApi,
  milestoneSource,
  milestoneWhen,
  type FirstListenAlbum,
  type FirstListenArtist,
  type FirstListenKind,
  type FirstListens,
  type FirstListenTrack,
  type Milestone,
  type MilestonePage,
} from "@/lib/timemachine/milestones";
import { timeMachinePageBuilt } from "@/lib/timemachine/nav";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { ItemActions } from "../shared/item-actions";
import { ItemList } from "../shared/item-list";
import { PeriodPicker } from "../shared/period-picker";
import { LoadError, MoreButton, RowButton, SectionHeading, StoredNote } from "../w2/common";

const MILESTONE_PAGE = 100;
const FIRST_PAGE = 100;

/** One milestone: what, when, what it rests on, and where it came from. */
export function MilestoneEntry({ milestone }: { milestone: Milestone }) {
  const href = milestoneHref(milestone, timeMachinePageBuilt("artists"));
  const detail = milestoneDetail(milestone);
  const source = milestoneSource(milestone);
  const item = milestone.item;
  const title = item?.track?.title ?? item?.reference?.title ?? null;
  return (
    <li className="grid min-w-0 grid-cols-[minmax(0,1fr)_auto] items-start gap-2 rounded-xl border bg-card px-3 py-2" data-testid="timemachine-milestone" data-kind={milestone.kind}>
      <div className="grid min-w-0 gap-0.5">
        <p className="text-sm font-medium">
          {href ? (
            <Link href={href} className="underline-offset-4 hover:underline">
              {milestoneHeading(milestone)}
            </Link>
          ) : (
            milestoneHeading(milestone)
          )}
        </p>
        <p className="text-xs text-muted-foreground">{milestoneWhen(milestone)}</p>
        {title && (
          <p className="truncate text-xs text-muted-foreground">
            {title}
            {item?.track ? ` · ${item.track.artists.map((a) => a.name).join(", ")}` : item?.reference?.artist ? ` · ${item.reference.artist}` : ""}
          </p>
        )}
        {(detail || source) && <p className="text-xs text-muted-foreground">{[detail, source].filter(Boolean).join(" · ")}</p>}
      </div>
      {item && isPlayableItem(item) && <RowButton label={`Play ${item.track.title}`} icon={Play} onClick={() => playItems([item], 0, { contextId: `milestone:${milestone.id}` })} />}
    </li>
  );
}

function Milestones() {
  const [group, setGroup] = useState("all");
  const kinds = MILESTONE_GROUPS.find((g) => g.value === group)?.kinds ?? null;
  const query = { kinds, limit: MILESTONE_PAGE };
  const list = useInfiniteQuery({
    queryKey: milestoneKeys.list(query),
    queryFn: ({ pageParam }) => milestonesApi.list({ ...query, offset: pageParam }),
    initialPageParam: 0,
    getNextPageParam: (last: MilestonePage) => nextOffset(last),
    retry: retryUnlessDisabled,
  });
  const items = useMemo(() => list.data?.pages.flatMap((p) => p.items) ?? [], [list.data]);
  const years = useMemo(() => byYear(items), [items]);
  const first = list.data?.pages[0];
  return (
    <section className="grid min-w-0 gap-3" aria-labelledby="tm-milestones-title" data-testid="timemachine-milestones">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <h3 id="tm-milestones-title" className="text-base font-semibold tracking-tight">
          Milestones
        </h3>
        <FormField label="Show" className="w-full sm:w-64">
          {(control) => <SelectField {...control} value={group} onValueChange={setGroup} options={MILESTONE_GROUPS.map((g) => ({ value: g.value, label: g.label }))} />}
        </FormField>
      </div>
      {list.isPending ? (
        <LoadingRegion label="Loading milestones">
          <ListSkeleton rows={4} />
        </LoadingRegion>
      ) : list.isError ? (
        <LoadError error={list.error} title="Couldn’t load milestones" onRetry={() => void list.refetch()} />
      ) : (
        <>
          {first && <StoredNote computedAt={first.computed_at} pending={first.pending} jobId={first.job_id} onSettled={() => void list.refetch()} what="list of milestones" />}
          {years.length === 0 ? (
            <EmptyState icon={Flag} title="No milestones yet" description="Milestones are found from your listening history as it grows, or after you import it." />
          ) : (
            years.map((y) => (
              <div key={y.year} className="grid min-w-0 gap-2">
                <h4 className="text-sm font-semibold text-muted-foreground">{y.year}</h4>
                <ul className="grid min-w-0 gap-2">
                  {y.items.map((m) => (
                    <MilestoneEntry key={m.id} milestone={m} />
                  ))}
                </ul>
              </div>
            ))
          )}
          {first && first.hidden > 0 && <p className="text-xs text-muted-foreground">{countLabel(first.hidden, "milestone")} {first.hidden === 1 ? "is" : "are"} hidden by your library restrictions.</p>}
          <MoreButton hasMore={Boolean(list.hasNextPage)} loading={list.isFetchingNextPage} onLoad={() => void list.fetchNextPage()} />
        </>
      )}
    </section>
  );
}

function FirstListenRows({ data }: { data: FirstListens }) {
  const artistsBuilt = timeMachinePageBuilt("artists");
  if (data.kind === "tracks") return null;
  if (data.items.length === 0) return <EmptyState title={data.kind === "albums" ? "No albums first listened to in this period" : "No artists first listened to in this period"} description="Or none Sonara knows of: only the history it has counts." />;
  return (
    <ul className="grid min-w-0 gap-1" aria-label={data.kind === "albums" ? "Albums first listened to" : "Artists first listened to"}>
      {data.kind === "albums"
        ? (data.items as FirstListenAlbum[]).map((a) => (
            <li key={a.id} className="grid min-w-0 gap-0.5 rounded-lg px-2 py-1.5">
              <Link href={`/albums/${a.id}`} className="truncate text-sm font-medium underline-offset-4 hover:underline">
                {a.title}
              </Link>
              <span className="truncate text-xs text-muted-foreground">{[a.artist, firstKnownText(a.first_known)].filter(Boolean).join(" · ")}</span>
            </li>
          ))
        : (data.items as FirstListenArtist[]).map((a) => (
            <li key={a.id} className="grid min-w-0 gap-0.5 rounded-lg px-2 py-1.5">
              <Link href={artistsBuilt ? `/time-machine/artists/${a.id}` : `/artists/${a.id}`} className="truncate text-sm font-medium underline-offset-4 hover:underline">
                {a.name ?? "Unknown artist"}
              </Link>
              <span className="text-xs text-muted-foreground">{firstKnownText(a.first_known)}</span>
            </li>
          ))}
    </ul>
  );
}

function FirstListensSection() {
  const [period, setPeriod] = useState<string | null>(null);
  const [kind, setKind] = useState<FirstListenKind>("tracks");
  const spec = useDebouncedValue(period, 400);
  const list = useInfiniteQuery({
    queryKey: milestoneKeys.firstListens(spec ?? "", kind),
    queryFn: ({ pageParam }) => milestonesApi.firstListens(spec as string, kind, { limit: FIRST_PAGE, offset: pageParam }),
    initialPageParam: 0,
    getNextPageParam: (last: FirstListens) => nextOffset(last),
    enabled: Boolean(spec),
    retry: retryUnlessDisabled,
  });
  const pages = list.data?.pages;
  const first = pages?.[0];
  const merged: FirstListens | null = useMemo(() => {
    if (!pages?.length) return null;
    const head = pages[0];
    if (head.kind === "tracks") return { ...head, items: renumber(pages.map((p): FirstListenTrack[] => (p.kind === "tracks" ? p.items : []))) };
    return { ...head, items: pages.flatMap((p): unknown[] => p.items) } as FirstListens;
  }, [pages]);
  const label = first?.period?.label ?? "this period";
  return (
    <section className="grid min-w-0 gap-3" aria-labelledby="tm-first-listens-title" data-testid="timemachine-first-listens">
      <h3 id="tm-first-listens-title" className="text-base font-semibold tracking-tight">
        First known listens in a period
      </h3>
      <p className="text-sm text-muted-foreground">What you played in the period and never before it, in the order you first listened, as far as Sonara knows.</p>
      <PeriodPicker value={period} onChange={setPeriod} label="Period" />
      <Tabs value={kind} onValueChange={(v) => setKind(v as FirstListenKind)} className="grid min-w-0 gap-3">
        <TabsList aria-label="First known listens of" className="h-auto flex-wrap">
          <TabsTrigger value="tracks">Recordings</TabsTrigger>
          <TabsTrigger value="albums">Albums</TabsTrigger>
          <TabsTrigger value="artists">Artists</TabsTrigger>
        </TabsList>
        <TabsContent value={kind} className="min-w-0">
          {!spec ? null : list.isPending ? (
            <LoadingRegion label="Loading first known listens">
              <ListSkeleton rows={4} />
            </LoadingRegion>
          ) : list.isError ? (
            <LoadError error={list.error} title="Couldn’t load first known listens" onRetry={() => void list.refetch()} />
          ) : merged ? (
            <div className="grid min-w-0 gap-3">
              <p className="text-sm" data-testid="timemachine-first-listens-total">
                {merged.total === 0
                  ? `Nothing first listened to in ${label}, as far as Sonara knows.`
                  : `${countLabel(merged.total, merged.kind === "tracks" ? "recording" : merged.kind === "albums" ? "album" : "artist")} first listened to in ${label}.`}
                {merged.kind === "tracks" && merged.unmatched > 0 && ` ${countLabel(merged.unmatched, "recording")} of them ${merged.unmatched === 1 ? "isn’t" : "aren’t"} in your library and can’t be played.`}
              </p>
              {merged.kind === "tracks" ? (
                <>
                  {merged.items.length > 0 && <ItemActions items={merged.items} label={`First known listens, ${label}`} contextId={`first-listens:${spec}`} playlistName={`First listens: ${label}`} />}
                  <ItemList items={merged.items} label={`First known listens, ${label}`} contextId={`first-listens:${spec}`} numbering="index" evidence={(item) => firstKnownText((item as FirstListenTrack).first_known)} hidden={merged.hidden} />
                </>
              ) : (
                <FirstListenRows data={merged} />
              )}
              <MoreButton hasMore={Boolean(list.hasNextPage)} loading={list.isFetchingNextPage} onLoad={() => void list.fetchNextPage()} />
            </div>
          ) : null}
        </TabsContent>
      </Tabs>
    </section>
  );
}

export function FirstListensPage() {
  return (
    <div className="grid min-w-0 gap-8" data-testid="timemachine-first-listens-page">
      <SectionHeading
        title="First known listens"
        description="When you first listened to something, as far as Sonara knows. Sonara only knows the history it has: an older import can move a first known listen earlier. Milestones that rest on imported history say so."
      />
      <Milestones />
      <FirstListensSection />
    </div>
  );
}

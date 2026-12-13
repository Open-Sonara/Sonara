"use client";

/**
 * Sonara Time Machine (Phase 41), W2: Artists in your history (`/time-machine/artists`): your most played artists over
 * all your history or a period, credited like Statistics, each with plays, listening time, recordings, their share and
 * the first and last day you played them. Plays of recordings not in your library are counted, never named. Each opens
 * the artist's journey.
 */
import { useInfiniteQuery } from "@tanstack/react-query";
import { Users } from "lucide-react";
import Link from "next/link";
import { useMemo, useState } from "react";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import { EmptyState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { retryUnlessDisabled } from "@/lib/timemachine/api";
import { countLabel, formatDay, formatListening } from "@/lib/timemachine/format";
import { journeyKeys, journeysApi, type ArtistPage } from "@/lib/timemachine/journeys";
import { nextOffset } from "@/lib/timemachine/lists";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { PeriodPicker } from "../shared/period-picker";
import { LoadError, MoreButton, SectionHeading } from "../w2/common";

const PAGE = 50;

export function ArtistsPage() {
  const [byPeriod, setByPeriod] = useState(false);
  const [period, setPeriod] = useState<string | null>(null);
  const spec = useDebouncedValue(byPeriod ? period : null, 400);
  const waiting = byPeriod && !spec;
  const list = useInfiniteQuery({
    queryKey: journeyKeys.artists(spec),
    queryFn: ({ pageParam }) => journeysApi.artists({ period: spec, limit: PAGE, offset: pageParam }),
    initialPageParam: 0,
    getNextPageParam: (last: ArtistPage) => nextOffset(last),
    retry: retryUnlessDisabled,
    enabled: !waiting,
  });
  const items = useMemo(() => list.data?.pages.flatMap((p) => p.items) ?? [], [list.data]);
  const first = list.data?.pages[0];
  return (
    <div className="grid min-w-0 gap-5" data-testid="timemachine-artists">
      <SectionHeading title="Artists" description="The artists you played most, over all your history or in a period, credited the way Statistics credits them. Open one for your history with them." />
      <div className="grid min-w-0 gap-3">
        <div className="flex items-center gap-2">
          <Checkbox id="tm-artists-period" checked={byPeriod} onCheckedChange={(v) => setByPeriod(v === true)} data-testid="timemachine-artists-by-period" />
          <Label htmlFor="tm-artists-period">Only a period</Label>
        </div>
        {byPeriod && <PeriodPicker value={period} onChange={setPeriod} label="Period" />}
      </div>
      {waiting ? null : list.isPending ? (
        <LoadingRegion label="Loading artists">
          <ListSkeleton rows={6} />
        </LoadingRegion>
      ) : list.isError ? (
        <LoadError error={list.error} title="Couldn’t load artists" onRetry={() => void list.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState icon={Users} title="No artists here yet" description="Artists appear as you listen, or once you import your listening history." />
      ) : (
        <div className="grid min-w-0 gap-3">
          <ol className="grid min-w-0 gap-1" aria-label={first?.period ? `Most played artists, ${first.period.label}` : "Most played artists"} data-testid="timemachine-artist-list">
            {items.map((a, i) => (
              <li key={a.id} className="grid min-w-0 grid-cols-[2rem_minmax(0,1fr)_auto] items-center gap-3 rounded-lg px-2 py-1.5 hover:bg-accent/40">
                <span className="text-right font-mono text-xs tabular-nums text-muted-foreground">{i + 1}</span>
                <div className="grid min-w-0 gap-0.5">
                  <Link href={`/time-machine/artists/${a.id}`} className="truncate text-sm font-medium underline-offset-4 hover:underline" data-testid="timemachine-artist-link">
                    {a.name}
                  </Link>
                  <span className="truncate text-xs text-muted-foreground">
                    {countLabel(a.recordings, "recording")} · {formatListening(a.listened_ms)}
                    {a.first_played_on && ` · first known listen ${formatDay(a.first_played_on)}`}
                    {a.last_played_on && ` · last ${formatDay(a.last_played_on)}`}
                  </span>
                </div>
                <span className="text-right text-sm tabular-nums">
                  {countLabel(a.plays, "play")}
                  <span className="block text-xs text-muted-foreground">{Math.round(a.share * 1000) / 10}%</span>
                </span>
              </li>
            ))}
          </ol>
          {first && first.unmatched_plays > 0 && <p className="text-xs text-muted-foreground">{first.unmatched_label ?? `${countLabel(first.unmatched_plays, "play")} not matched to your library`}: they count in the shares but aren’t named.</p>}
          {first && first.hidden > 0 && <p className="text-xs text-muted-foreground">{countLabel(first.hidden, "artist")} {first.hidden === 1 ? "is" : "are"} hidden by your library restrictions.</p>}
          <MoreButton hasMore={Boolean(list.hasNextPage)} loading={list.isFetchingNextPage} onLoad={() => void list.fetchNextPage()} />
        </div>
      )}
    </div>
  );
}

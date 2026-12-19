"use client";

/**
 * Sonara Insights (Phase 43, 58.19): `/insights/achievements`: what somebody's listening reached, each on the day it happened.
 * Facts about the past: nothing says how far the next one is, nobody is compared with others, and it can be turned off.
 * Notifications lead here. What they haven't seen yet is marked until they leave the page.
 */
import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Trophy } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { Artwork } from "@/components/player/artwork";
import { PageIntro } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { errorMessage } from "@/lib/api/errors";
import { useGuestDemo } from "@/lib/auth/use-demo";
import { retryInsights } from "@/lib/insights/api";
import { insightsKeys } from "@/lib/insights/keys";
import { INSIGHTS_HOME, insightsPageBuilt } from "@/lib/insights/nav";
import { useInsightsStatus, useSaveInsightsPreferences } from "@/lib/insights/use-insights";
import { achievementsApi, playedKeys } from "@/lib/insights/w2/api";
import { libraryHref, oneHref, timeMachineHref } from "@/lib/insights/w2/links";
import type { Achievement, Achievements } from "@/lib/insights/w2/types";
import { formatCount, formatDay } from "@/lib/stats/stats";
import { type Behind, BehindSheet } from "../behind/behind-sheet";
import { NoHistory } from "../parts";
import { BackLink, Named, Opens, OutOfDate, Part, TextLink } from "../w2/parts";
import { useAddress } from "../w2/use-address";

const ALL = "all";
/** The kinds there are; anything else in the address is all of them. */
const FAMILIES = ["hours", "plays", "artists", "decades", "first_album", "discography", "new_genre", "favorite_again", "anniversary"];

export function AchievementsPage() {
  const address = useAddress();
  const status = useInsightsStatus().data;
  const family = FAMILIES.find((f) => f === address.get("family")) ?? null;
  const query = useInfiniteQuery({
    queryKey: playedKeys.achievements(family),
    queryFn: ({ pageParam }) => achievementsApi.list({ family: family ?? undefined, cursor: pageParam ?? undefined, limit: 50 }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    staleTime: 60_000,
    retry: retryInsights,
  });
  const first = query.data?.pages[0];
  if (status && status.history.first_day === null) return <NoHistory status={status} />;
  const items = query.data?.pages.flatMap((p) => p.items) ?? [];
  const retry = () => void query.refetch();
  return (
    <div className="grid min-w-0 grid-cols-1 gap-6" data-testid="insights-achievements">
      <div className="grid gap-4">
        <BackLink href={INSIGHTS_HOME}>Overview</BackLink>
        <PageIntro title="Achievements" description="What your listening reached, each on the day it happened. Only you see them, unless you share one." actions={first?.enabled ? <TurnOff /> : null} />
      </div>
      {!first ? (
        query.isError ? (
          <ErrorState error={query.error} title="Couldn’t load your achievements" onRetry={retry} />
        ) : (
          <LoadingRegion label="Loading your achievements">
            <ListSkeleton rows={6} />
          </LoadingRegion>
        )
      ) : !first.enabled ? (
        <TurnedOff />
      ) : (
        <>
          {query.isError && <OutOfDate since={query.dataUpdatedAt} onRetry={retry} />}
          <Body first={first} items={items} family={family} choose={(next) => address.set({ family: next === ALL ? null : next })} more={query.hasNextPage} loading={query.isFetchingNextPage} onMore={() => void query.fetchNextPage()} />
        </>
      )}
    </div>
  );
}

function useTurn() {
  const save = useSaveInsightsPreferences();
  return { pending: save.isPending, turn: (achievements: boolean) => save.mutate({ achievements }, { onSuccess: () => toast.success(achievements ? "Achievements are on." : "Achievements are off."), onError: (e) => toast.error(errorMessage(e, "Couldn’t change it.")) }) };
}

function TurnOff() {
  const { pending, turn } = useTurn();
  const guest = useGuestDemo();
  return (
    <Button variant="outline" size="sm" disabled={pending || Boolean(guest)} onClick={() => turn(false)}>
      Turn them off
    </Button>
  );
}

function TurnedOff() {
  const { pending, turn } = useTurn();
  const guest = useGuestDemo();
  return (
    <EmptyState
      icon={Trophy}
      title="Achievements are turned off"
      description="Nothing is shown here and nobody is told about any. Turned on, they are dated by the plays that reached them, whenever that was."
      action={
        <Button variant="outline" disabled={pending || Boolean(guest)} onClick={() => turn(true)}>
          Turn them on
        </Button>
      }
    />
  );
}

/** Those on the screen are seen now. The marks stay for as long as the page is open, or nobody would notice them. */
function useSeen(items: readonly Achievement[]): ReadonlySet<string> {
  const client = useQueryClient();
  const told = useRef(new Set<string>());
  const [marks, setMarks] = useState<ReadonlySet<string>>(new Set());
  const { mutate } = useMutation({ mutationFn: achievementsApi.seen, onSuccess: () => void client.invalidateQueries({ queryKey: insightsKeys.achievements, refetchType: "none" }) });
  const fresh = items.filter((i) => !i.seen).map((i) => i.id).join(" "); // prettier-ignore
  useEffect(() => {
    const ids = fresh.split(" ").filter((id) => id && !told.current.has(id));
    if (ids.length === 0) return;
    for (const id of ids) told.current.add(id);
    setMarks(new Set(told.current));
    mutate(ids);
  }, [fresh, mutate]);
  return marks;
}

function Body({ first, items, family, choose, more, loading, onMore }: { first: Achievements; items: readonly Achievement[]; family: string | null; choose: (family: string) => void; more: boolean; loading: boolean; onMore: () => void }) {
  const [behind, setBehind] = useState<Behind | null>(null);
  const marks = useSeen(items);
  const reached = first.families.filter((f) => f.count > 0);
  const others = first.families.filter((f) => f.count === 0);
  const total = reached.reduce((sum, f) => sum + f.count, 0);
  const years = [...new Set(items.map((i) => i.reached_on.slice(0, 4)))];
  const timeline = timeMachineHref("timeline", "/time-machine/timeline");
  return (
    <>
      {!first.ready ? (
        <EmptyState icon={Trophy} title="Not counted yet" description="Sonara goes through your history in the background. What your listening reached is here afterwards, with the day it happened." />
      ) : total === 0 ? (
        <EmptyState icon={Trophy} title="Nothing here yet" description="When your listening reaches one of the things below, it’s here with its day." />
      ) : (
        <div className="grid min-w-0 grid-cols-1 gap-6">
          {reached.length > 1 && (
            <SelectField
              aria-label="Which achievements"
              className="h-9 max-w-full sm:w-72"
              value={family && reached.some((f) => f.key === family) ? family : ALL}
              onValueChange={choose}
              options={[{ value: ALL, label: `All (${formatCount(total)})` }, ...reached.map((f) => ({ value: f.key, label: `${f.label} (${formatCount(f.count)})` }))]}
            />
          )}
          {years.map((year) => (
            <section key={year} aria-labelledby={`achievements-${year}`} className="grid min-w-0 grid-cols-1 gap-3">
              <h3 id={`achievements-${year}`} className="text-base font-semibold tracking-tight">
                {year}
              </h3>
              <ul className="@container min-w-0 rounded-2xl border bg-card px-4">
                {items
                  .filter((i) => i.reached_on.startsWith(year))
                  .map((i) => (
                    <Row
                      key={i.id}
                      item={i}
                      fresh={marks.has(i.id)}
                      onOpen={i.drill ? () => setBehind({ title: i.title, question: { dataset: i.drill!.dataset, metrics: ["plays"], period: i.drill!.period, filters: i.drill!.filters }, drill: null, from: formatDay(i.reached_on) }) : null}
                    />
                  ))}
              </ul>
            </section>
          ))}
          {more && (
            <Button variant="outline" className="w-fit" disabled={loading} onClick={onMore}>
              {loading ? "Loading…" : "Show earlier ones"}
            </Button>
          )}
        </div>
      )}
      <Part title={first.ready && total > 0 ? "What else there is" : "What there is"} testId="achievements-families">
        <dl className="grid gap-x-10 gap-y-3 text-sm md:grid-cols-2">
          {(first.ready && total > 0 ? others : first.families).map((f) => (
            <div key={f.key} className="min-w-0">
              <dt className="font-medium">{f.label}</dt>
              <dd className="text-pretty text-muted-foreground">{f.description}</dd>
            </div>
          ))}
        </dl>
        {first.ready && total > 0 && others.length === 0 && <p className="text-sm text-muted-foreground">You have at least one of every kind.</p>}
      </Part>
      <p className="max-w-3xl text-sm text-pretty text-muted-foreground" data-testid="achievements-note">
        {first.note} {timeline && <TextLink href={timeline}>Open Time Machine’s timeline</TextLink>}
      </p>
      {behind && <BehindSheet behind={behind} onClose={() => setBehind(null)} />}
    </>
  );
}

const SUBJECTS = { album: "album", artist: "artist", track: "track" } as const;

function Row({ item, fresh, onOpen }: { item: Achievement; fresh: boolean; onOpen: (() => void) | null }) {
  const create = useInsightsStatus().data?.can_create ?? false;
  const s = item.subject;
  const kind = s && s.kind in SUBJECTS ? SUBJECTS[s.kind as keyof typeof SUBJECTS] : null;
  // Only plain counts may be shown to others; the server says which those are.
  const share = item.outside && create && insightsPageBuilt("shared");
  const href = s ? (kind ? oneHref(kind, s.id) : libraryHref(s.kind, s.id)) : null;
  return (
    <li className="flex min-w-0 items-start gap-4 border-b py-3 last:border-b-0" data-testid="achievement">
      {s?.image ? (
        <Artwork src={s.image} size={64} sizes="40px" className="size-10 shrink-0" rounded={s.kind === "artist" ? "rounded-full" : "rounded-md"} />
      ) : (
        <span className="grid size-10 shrink-0 place-items-center rounded-full bg-muted text-muted-foreground">
          <Trophy className="size-4" aria-hidden />
        </span>
      )}
      <div className="flex min-w-0 flex-1 flex-col gap-x-4 @md:flex-row @md:items-center">
        <div className="grid min-w-0 gap-0.5 @md:flex-1">
          <p className="text-sm font-medium break-words">
            <Named text={item.title} name={s?.label ?? null} href={href} />
            {fresh && <span className="ml-2 rounded-full border px-1.5 py-px text-xs font-normal text-muted-foreground">New</span>}
          </p>
          {(item.detail || item.basis === "history") && (
            <p className="text-xs break-words text-muted-foreground">
              {item.detail && <Named text={item.detail} name={s?.label ?? null} href={href} />}
              {item.basis === "history" && (item.detail ? " · counts imported plays" : "Counts imported plays")}
            </p>
          )}
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-x-3 text-sm text-muted-foreground @md:grid @md:justify-items-end @md:gap-0.5 @md:text-right">
          <time dateTime={item.reached_on} className="tabular-nums @md:text-foreground">
            {formatDay(item.reached_on)}
          </time>
          {(onOpen || share) && (
            <span className="flex gap-3">
              {onOpen && (
                <Opens label={`That day: what you played on ${formatDay(item.reached_on)}`} onOpen={onOpen} className="text-xs text-muted-foreground">
                  That day
                </Opens>
              )}
              {share && (
                <TextLink href={`/insights/shared?make=achievement&subject=${item.id}`} label={`Share “${item.title}”`} className="inline-flex min-h-6 items-center text-xs font-normal text-muted-foreground">
                  Share
                </TextLink>
              )}
            </span>
          )}
        </div>
      </div>
    </li>
  );
}

"use client";

/**
 * Sonara Insights (Phase 43, 58.14): `/insights/discovery`: music that was new to somebody: how much, where each first play came
 * from, what came out lately against what was only new to them, and what they went back to.
 */
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Compass } from "lucide-react";
import type { ReactNode } from "react";
import { Segmented } from "@/components/settings/storage/storage-parts";
import { EmptyState } from "@/components/ui/states";
import { retryInsights } from "@/lib/insights/api";
import type { ChartData, TimeBucket } from "@/lib/insights/chart";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { playedKeys, tasteApi } from "@/lib/insights/w2/api";
import { oneHref } from "@/lib/insights/w2/links";
import type { Discovery, DiscoverySource, DiscoveryWait, Drill } from "@/lib/insights/w2/types";
import { inDays, plural, shareText, spanName } from "@/lib/insights/w2/words";
import { formatCount, formatDay } from "@/lib/stats/stats";
import { BarChart } from "../charts";
import { PlaylistButton } from "../playlist-dialog";
import { useInsightsView } from "../use-view";
import { BehindNumbers, comparedNumber, Ends, type Fact, Facts, KeyNumbers, Lead, MusicList, Notes, Opens, PageBody, Pair, Part, Quiet, useBehind } from "../w2/parts";
import { SoundtrackMenu } from "../w2/soundtrack-menu";
import { useAddress } from "../w2/use-address";
import { usePlayFromHere } from "../w2/use-play";
import { DiscoveryFrame } from "./frame";

export function DiscoveryPage() {
  const view = useInsightsView("listening");
  const { period, compare } = view;
  const ask = { period, compare };
  const query = useQuery({ queryKey: playedKeys.discovery(ask), queryFn: () => tasteApi.discovery(ask), enabled: view.ask !== null, staleTime: 60_000, retry: retryInsights, placeholderData: keepPreviousData });
  const data = query.data;
  const found = data?.totals.new_tracks.value ?? 0;
  return (
    <DiscoveryFrame
      current="new"
      description="Music you played for the first time, as far as Sonara knows."
      view={view}
      actions={
        data && (
          <>
            {data.time_machine && <SoundtrackMenu period={period} />}
            {found > 0 && <PlaylistButton size="sm" source={{ items: { dataset: "discovery", filters: null, period } }} name={`New to me, ${spanName(data.period)}`} count={found} />}
          </>
        )
      }
    >
      <PageBody query={query} title="what was new to you">
        {(answer) => (
          <BehindNumbers period={period}>
            <Body data={answer} />
          </BehindNumbers>
        )}
      </PageBody>
    </DiscoveryFrame>
  );
}

const ALL: Drill = { dataset: "discovery", filters: null };

function leadOf(data: Discovery): string {
  const { new_tracks: tracks, new_artists: artists, new_share: share } = data.totals;
  const days = inDays(data.period);
  if (!tracks.value && !artists.value) return `Nothing you played${days ? ` ${days}` : ""} was new to you.`;
  const said = `${plural(tracks.value ?? 0, "song")} and ${plural(artists.value ?? 0, "artist")} were new to you${days ? ` ${days}` : ""}`;
  return share.value === null ? `${said}.` : `${said}: ${shareText(share.value)} of the songs you played.`;
}

function Body({ data }: { data: Discovery }) {
  const behind = useBehind();
  const { totals: t } = data;
  const open = (title: string, drill: Drill) => () => behind.drill(title, drill);
  if (t.recordings === 0) return <EmptyState icon={Compass} title="Nothing played in these days" description="Choose other days to see what was new to you then." />;
  return (
    <>
      <Lead testId="discovery-lead">{leadOf(data)}</Lead>
      <KeyNumbers
        testId="discovery-numbers"
        comparison={data.comparison}
        items={[
          comparedNumber("new_tracks", "New songs", "tracks", t.new_tracks, { term: "new_to_you", onSelect: t.new_tracks.value ? open("New songs", ALL) : undefined }),
          comparedNumber("new_artists", "New artists", "artists", t.new_artists),
          comparedNumber("new_albums", "New albums", "albums", t.new_albums),
          comparedNumber("new_share", "Of the songs you played", "percent", t.new_share, { missing: "Fewer than 20 plays" }),
          comparedNumber("days_with_new", "Days with something new", "days", t.days_with_new),
        ]}
      />
      {(t.new_tracks.value ?? 0) === 0 ? (
        <Quiet>You had played all of it before. Choose more or other days to see what was new to you then.</Quiet>
      ) : (
        <>
          <OverTime data={data} />
          <Sources data={data} />
          <Pair>
            <Part title="New to you, or newly released" testId="discovery-released">
              <Released data={data} />
            </Part>
            <Part title="Within 30 days" description={data.after.discovered > 0 ? `What became of the ${plural(data.after.discovered, "song")} you first played in Sonara.` : undefined} testId="discovery-after">
              {data.after.discovered > 0 ? <After data={data} /> : <Quiet>You first played all of them elsewhere, so Sonara can’t tell what became of them in the days after.</Quiet>}
            </Part>
          </Pair>
          {data.newest.length > 0 && <Newest data={data} />}
        </>
      )}
      <Notes warnings={data.warnings} coverage={data.coverage.flatMap((c) => (c.key === "source" ? [{ ...c, label: "Where it was started" }] : c.key === "new_music" ? [{ ...c, label: "When it came out" }] : []))} />
    </>
  );
}

const MEASURES = ["tracks", "artists", "albums"] as const;

function OverTime({ data }: { data: Discovery }) {
  const address = useAddress();
  const behind = useBehind();
  const week = useInsightsStatus().data?.week_starts;
  const measure = address.one("show", MEASURES);
  const { grain, items } = data.over_time;
  if (items.length < 2) return null;
  const chart: ChartData = {
    axis: "time",
    bucket: grain as TimeBucket,
    unit: measure,
    valueLabel: { tracks: "New songs", artists: "New artists", albums: "New albums" }[measure],
    pointLabel: "Time",
    series: [{ key: "new", label: "New", points: items.map((i) => ({ key: i.id, label: "", value: i[`new_${measure}`], drill: i.new_tracks > 0 ? i.drill : null })) }],
  };
  return (
    <BarChart
      data={chart}
      title={`New to you by ${grain}`}
      height={220}
      weekStarts={week}
      onSelect={(s) => s.drill && behind.drill(`New to you, ${s.label}`, s.drill as Drill, "Discovery")}
      testId="discovery-over-time"
      actions={<Segmented label="What was new" value={measure} options={[{ value: "tracks", label: "Songs" }, { value: "artists", label: "Artists" }, { value: "albums", label: "Albums" }]} onChange={(next) => address.set({ show: next === "tracks" ? null : next })} />}
    />
  );
}

const TH = "py-2 pl-4 text-right font-medium";

/** Where first plays were started, and how often each led to another play. A rate stands beside the number it rests on. */
function Sources({ data }: { data: Discovery }) {
  const behind = useBehind();
  const { best_sources: best, sources } = data;
  const first = best.items[0];
  if (sources.every((s) => s.id === null)) {
    const since = data.coverage.find((c) => c.key === "source")?.since;
    return (
      <Part title="Where it came from" term="source" testId="discovery-sources">
        <Quiet>It isn’t known where in Sonara you first played these songs.{since && ` That is recorded since ${formatDay(since)}.`}</Quiet>
      </Part>
    );
  }
  const open = (s: DiscoverySource) => behind.drill(s.id === null ? "Where it was started isn’t known" : `First played from ${s.label}`, s.drill, "Where it came from");
  return (
    <Part
      title="Where it came from"
      term="source"
      description={
        best.enough_data && first && best.items.length > 1
          ? `You went back most to songs you first played from ${first.label}: ${shareText(first.played_again_rate)} of them on another day within 30 days.`
          : `The place in Sonara you first played each from. It takes ${best.needs} songs from a place to say how often you went back to them.`
      }
      testId="discovery-sources"
    >
      <div className="@container min-w-0 rounded-2xl border bg-card px-4 py-1">
        <table className="w-full text-left text-sm">
          <caption className="sr-only">Where songs that were new to you were first played from</caption>
          <thead className="border-b text-xs text-muted-foreground">
            <tr>
              <th scope="col" className="py-2 font-medium">
                Place
              </th>
              <th scope="col" className={TH}>
                New songs
              </th>
              <th scope="col" className={`${TH} @max-md:hidden`}>
                Share
              </th>
              <th scope="col" className={TH}>
                Played again
              </th>
              <th scope="col" className={`${TH} @max-md:hidden`}>
                Liked
              </th>
            </tr>
          </thead>
          <tbody className="tabular-nums">
            {sources.map((s) => (
              <tr key={s.id ?? "unknown"} className="border-b last:border-b-0" data-testid="discovery-source">
                <th scope="row" className="py-2.5 font-medium">
                  <Opens label={`${s.label}: show the ${plural(s.new_tracks, "song")}`} onOpen={() => open(s)}>
                    {s.label}
                  </Opens>
                  {s.share !== null && <span className="block text-xs font-normal text-muted-foreground @md:hidden">{shareText(s.share)} of them</span>}
                </th>
                <td className="py-2.5 pl-4 text-right">{formatCount(s.new_tracks)}</td>
                <td className="py-2.5 pl-4 text-right text-muted-foreground @max-md:hidden">{s.share === null ? "" : shareText(s.share)}</td>
                <td className="py-2.5 pl-4 text-right">
                  {s.played_again_rate === null ? formatCount(s.played_again) : shareText(s.played_again_rate)}
                  {s.played_again_rate !== null && <span className="block text-xs text-muted-foreground">{formatCount(s.played_again)} songs</span>}
                </td>
                <td className="py-2.5 pl-4 text-right @max-md:hidden">{formatCount(s.liked)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Part>
  );
}

function Released({ data }: { data: Discovery }) {
  const behind = useBehind();
  const { released: r } = data;
  const count = (label: string, part: Discovery["released"]["new"]): ReactNode => (
    <Opens label={`${label}, ${formatCount(part.tracks ?? 0)}: show them`} onOpen={part.tracks ? () => behind.drill(label, part.drill, "Discovery") : null}>
      {formatCount(part.tracks ?? 0)}
    </Opens>
  );
  const items: Fact[] = [
    { key: "new", label: "Newly released", term: "new_music", value: count("Newly released", r.new), note: r.new_share === null ? undefined : `${shareText(r.new_share)} of those whose release date is known.` },
    { key: "older", label: "Older, but new to you", value: count("Older, but new to you", r.older) },
    ...(r.unknown > 0 ? [{ key: "unknown", label: "Release date not known", value: formatCount(r.unknown) }] : []),
  ];
  return <Facts label="New to you, or newly released" items={items} />;
}

function wait(w: DiscoveryWait): string {
  if (w.median_days === null) return w.tracks === 0 ? "Not known" : "Too few to say";
  return w.median_days < 1 ? "Less than a day" : plural(Math.round(w.median_days), "day");
}

function After({ data }: { data: Discovery }) {
  const { after: a, time_to_first_play: t } = data;
  const of = (p: { tracks: number; rate: number | null }) => ({ value: p.rate === null ? formatCount(p.tracks) : shareText(p.rate), note: p.rate === null ? undefined : `${formatCount(p.tracks)} of ${plural(a.discovered, "song")}.` });
  return (
    <Facts
      label="What became of it"
      items={[
        { key: "again", label: "Played again on another day", term: "played_again", ...of(a.played_again) },
        { key: "liked", label: "Liked", ...of(a.liked) },
        { key: "added", label: "Added to a playlist", ...of(a.added_to_playlists) },
        { key: "since_added", label: "From being added to the first play", value: wait(t.since_added), note: t.since_added.enough_data ? `The middle of ${plural(t.since_added.tracks, "song")}.` : undefined },
        { key: "since_recommended", label: "From being recommended to the first play", value: wait(t.since_recommended), note: t.since_recommended.enough_data ? `The middle of ${plural(t.since_recommended.tracks, "song")}.` : undefined },
      ]}
    />
  );
}

function Newest({ data }: { data: Discovery }) {
  const behind = useBehind();
  const players = usePlayFromHere();
  const ids = data.newest.map((n) => n.track_id);
  return (
    <Part title="The latest" testId="discovery-newest">
      <MusicList
        label="The latest songs that were new to you"
        busy={players.busy}
        rows={data.newest.map((n) => ({
          key: n.track_id,
          title: n.title,
          detail: n.artist && <bdi>{n.artist}</bdi>,
          image: n.image,
          href: oneHref("track", n.track_id, behind.period),
          value: (
            <Ends>
              <span>{formatDay(n.day)}</span>
              {n.source_label && <span>{n.source_label}</span>}
            </Ends>
          ),
          onPlay: () => void players.tracks(ids, n.track_id),
        }))}
      />
    </Part>
  );
}

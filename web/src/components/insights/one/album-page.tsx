"use client";

/**
 * Sonara Insights (Phase 43, 58.12): `/insights/albums/{id}`: how much of an album somebody heard, which tracks they play and
 * which never, whether they play it in order, and what the library lacks of it. What was heard is always about everything
 * that is known; plays are about the days chosen.
 */
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Check, CircleDashed, Play } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Segmented } from "@/components/settings/storage/storage-parts";
import { Button } from "@/components/ui/button";
import { retryInsights } from "@/lib/insights/api";
import { keepPeriod } from "@/lib/insights/period";
import { playedApi, playedKeys } from "@/lib/insights/w2/api";
import { oneHref } from "@/lib/insights/w2/links";
import type { AlbumPage as AlbumData, AlbumTrack } from "@/lib/insights/w2/types";
import { inDays, inText, plural, shareText } from "@/lib/insights/w2/words";
import { formatCount, formatDay, formatListening } from "@/lib/stats/stats";
import { PlaylistButton } from "../playlist-dialog";
import { InsightsToolbar } from "../toolbar";
import { useInsightsView } from "../use-view";
import { BehindNumbers, type Fact, Facts, figureNumbers, KeyNumbers, Lead, MusicList, Notes, PageBody, Part, PlayButton } from "../w2/parts";
import { useAddress } from "../w2/use-address";
import { type Players, usePlayFromHere } from "../w2/use-play";
import { albumRow } from "./heard-albums";
import { MissingTracks } from "./missing-tracks";
import { Activity, ALL_TIME, lifeFacts, OneHeader, useOpenFigure } from "./shared";

const MAIN = ["plays", "listened_ms", "completion_rate", "skip_rate", "active_days"];

export function AlbumPage({ id }: { id: string }) {
  const view = useInsightsView("listening", ALL_TIME);
  const { period, compare } = view;
  const ask = { period, compare, filter: view.ask?.filters ?? null };
  const query = useQuery({ queryKey: playedKeys.album(id, ask), queryFn: () => playedApi.album(id, ask), enabled: view.ask !== null, staleTime: 60_000, retry: retryInsights, placeholderData: keepPreviousData });
  return (
    <div className="grid min-w-0 grid-cols-1 gap-6" data-testid="insights-album">
      <PageBody query={query} title="this album">
        {(data) => (
          <BehindNumbers period={period} filter={view.ask?.filters}>
            <Body data={data} view={view} id={id} />
          </BehindNumbers>
        )}
      </PageBody>
    </div>
  );
}

function leadOf({ album, heard }: AlbumData): string {
  const name = `“${inText(album.label)}”`;
  const all = plural(heard.tracks, "track");
  if (heard.state === "untouched") return `You haven’t played ${name} yet.`;
  if (heard.state === "full") return heard.tracks === 1 ? `You’ve heard ${name} to the end.` : `You’ve heard all ${all} of ${name} to the end.`;
  if (heard.state === "unknown") return `Perhaps you’ve heard all of ${name}: some plays don’t say how they ended.`;
  return heard.tracks_heard === 0 ? `You’ve played ${heard.tracks_played} of the ${all} of ${name}, none of them to the end yet.` : `You’ve heard ${heard.tracks_heard} of the ${all} of ${name} to the end.`;
}

/** Playing it through: how often, and when last. */
function orderFacts({ in_order: o }: AlbumData): Fact[] {
  const note = o.untimed_plays > 0 ? `${plural(o.untimed_plays, "play")} known only to the day can’t tell.` : undefined;
  if (o.runs === 0) return [{ key: "in_order", label: "Played in order", term: "album_in_order", value: "Not yet", note }];
  const longest = o.longest && o.full === 0 ? `The longest: ${plural(o.longest.tracks, "track")} on ${formatDay(o.longest.day)}. ` : "";
  return [
    {
      key: "in_order",
      label: "Played in order",
      term: "album_in_order",
      value: plural(o.runs, "time"),
      note: `${o.full > 0 ? `${plural(o.full, "time")} the whole album${o.last_full ? `, last on ${formatDay(o.last_full)}` : ""}. ` : longest}${note ?? ""}`.trim() || undefined,
    },
  ];
}

function Body({ data, view, id }: { data: AlbumData; view: ReturnType<typeof useInsightsView>; id: string }) {
  const back = keepPeriod(useSearchParams());
  const open = useOpenFigure(data.album.label);
  const players = usePlayFromHere();
  const { album, heard, figures } = data;
  const enough = data.comparison?.enough_data !== false;
  const played = data.tracks.some((t) => t.plays > 0);
  return (
    <>
      <OneHeader
        back={{ href: `/insights/albums${back}`, label: "Albums" }}
        image={album.image}
        title={album.label}
        detail={album.detail && <bdi>{album.detail}</bdi>}
        library={`/albums/${id}`}
        actions={
          <>
            {data.unplayed.length > 0 && heard.state !== "untouched" && (
              <Button size="sm" variant="outline" disabled={players.busy !== null} onClick={() => void players.tracks(data.unplayed)}>
                <Play aria-hidden /> Play what you haven’t heard
              </Button>
            )}
            {played && <PlaylistButton size="sm" source={{ items: data.requests.played }} name={`${album.label}, ${data.period.label}`} />}
          </>
        }
      />
      <InsightsToolbar view={view} labels={data.labels} />
      <Lead testId="album-lead">{leadOf(data)}</Lead>
      {heard.state !== "untouched" && (
        <div className="grid gap-4">
          <KeyNumbers
            items={[
              { key: "heard", label: "Heard to the end", value: heard.share_heard, unit: "percent", term: "album_in_full", note: `${heard.tracks_heard} of ${plural(heard.tracks, "track")}, ever` },
              ...figureNumbers(figures, MAIN, { open, enough }),
            ]}
            comparison={data.comparison}
            testId="album-numbers"
          />
          <Activity result={data.activity} steps={data.steps} about={album.label} />
        </div>
      )}
      <Tracks data={data} players={players} view={view} />
      {heard.state !== "untouched" && (
        <Part title="Over all the years" description="From everything Sonara knows, whichever days are chosen above.">
          <Facts items={[...lifeFacts({ first: data.first_listen, last: data.last_listen, peak: data.peak, streak: null, named: true, choosePeriod: view.setPeriod }), ...orderFacts(data)]} label={`You and ${album.label}`} testId="album-life" />
        </Part>
      )}
      <MissingTracks data={data} />
      {data.editions.length > 0 && (
        <Part title="Other editions here" description="Each edition is counted on its own.">
          <MusicList label="Other editions" rows={data.editions.map((e) => albumRow(e, view.period))} />
        </Part>
      )}
      <Notes warnings={data.warnings} coverage={figures.flatMap((f) => (f.coverage ? [{ ...f.coverage, label: f.label }] : []))} />
    </>
  );
}

// --- the tracks --------------------------------------------------------------------------------------------------------------

const VIEWS = ["all", "unplayed", "unfinished", "skipped"] as const;
const VIEW_LABELS: Record<(typeof VIEWS)[number], string> = { all: "All", unplayed: "Never played", unfinished: "Not heard to the end", skipped: "Skipped most" };

function Tracks({ data, players, view }: { data: AlbumData; players: Players; view: ReturnType<typeof useInsightsView> }) {
  const address = useAddress();
  const lists: Record<(typeof VIEWS)[number], string[] | null> = { all: null, unplayed: data.unplayed, unfinished: data.unfinished, skipped: data.most_skipped };
  // A list that is all of the tracks or none of them says nothing the first one doesn't.
  const offered = VIEWS.filter((v) => v === "all" || (lists[v]!.length > 0 && lists[v]!.length < data.tracks.length));
  const shown = address.one("tracks", offered);
  const only = lists[shown];
  const tracks = only === null ? data.tracks : shown === "skipped" ? only.flatMap((id) => data.tracks.find((t) => t.track_id === id) ?? []) : data.tracks.filter((t) => t.track_id && only.includes(t.track_id));
  const ids = tracks.flatMap((t) => t.track_id ?? []);
  const several = new Set(data.tracks.map((t) => t.disc)).size > 1;
  const days = inDays(data.period);
  return (
    <Part
      title="Track by track"
      description={days ? `Plays are from the days chosen above: ${data.period.label}. What you heard to the end is about everything Sonara knows.` : undefined}
      actions={offered.length > 1 ? <Segmented label="Which tracks" value={shown} options={offered.map((v) => ({ value: v, label: VIEW_LABELS[v] }))} onChange={(next) => address.set({ tracks: next === "all" ? null : next })} testId="album-tracks-view" /> : undefined}
      testId="album-tracks"
    >
      <div className="@container min-w-0 rounded-2xl border bg-card px-3">
        <table className="w-full text-left text-sm">
          <caption className="sr-only">
            {VIEW_LABELS[shown]}: {album(data)}
          </caption>
          <thead className="border-b text-xs text-muted-foreground">
            <tr>
              <th scope="col" className="w-px px-1 py-2 text-right font-medium">
                <span aria-hidden>#</span>
                <span className="sr-only">Number</span>
              </th>
              <th scope="col" className="px-1.5 py-2 font-medium">
                Track
              </th>
              <th scope="col" className="px-1.5 py-2 text-right font-medium">
                Plays
              </th>
              <th scope="col" className="px-1.5 py-2 text-right font-medium @max-lg:hidden">
                Listening time
              </th>
              <th scope="col" className="px-1.5 py-2 text-right font-medium @max-2xl:hidden">
                Completion rate
              </th>
              <th scope="col" className="px-1.5 py-2 text-right font-medium @max-2xl:hidden">
                Skips
              </th>
              <th scope="col" className="w-px">
                <span className="sr-only">Play</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {tracks.map((t) => (
              <TrackRow key={t.key} track={t} never={t.track_id !== null && data.unplayed.includes(t.track_id)} several={several} href={oneHref("track", t.track_id ?? t.key, view.period)} players={players} ids={ids} />
            ))}
          </tbody>
        </table>
      </div>
      {only !== null && ids.length > 0 && (
        <div className="flex flex-wrap gap-2">
          <Button size="sm" variant="outline" disabled={players.busy !== null} onClick={() => void players.tracks(ids)}>
            <Play aria-hidden /> Play these
          </Button>
          {shown !== "unfinished" && <PlaylistButton size="sm" source={{ items: shown === "unplayed" ? data.requests.unplayed : data.requests.skipped }} name={`${album(data)}: ${VIEW_LABELS[shown].toLowerCase()}`} count={null} />}
        </div>
      )}
      {shown === "unplayed" && <p className="text-xs text-muted-foreground">A playlist of them leaves out what the library counted without a date in your history, such as a play in a private session.</p>}
    </Part>
  );
}

const album = (data: AlbumData) => data.album.label;

const HEARD_ICONS = {
  yes: { Icon: Check, text: "Heard to the end" },
  no: { Icon: CircleDashed, text: "Not heard to the end" },
  unknown: { Icon: CircleDashed, text: "Not known whether to the end" },
  never: { Icon: CircleDashed, text: "Never played" },
};

function TrackRow({ track: t, never, several, href, players, ids }: { track: AlbumTrack; never: boolean; several: boolean; href: string; players: Players; ids: readonly string[] }) {
  const { Icon, text } = HEARD_ICONS[never ? "never" : t.heard === null ? "unknown" : t.heard ? "yes" : "no"];
  return (
    <tr className="border-b last:border-b-0" data-testid="album-track">
      <td className="px-1 py-2 text-right align-top leading-6 text-muted-foreground tabular-nums">{several ? `${t.disc}.${t.number ?? ""}` : (t.number ?? "")}</td>
      <th scope="row" className="w-full max-w-0 px-1.5 py-2 font-medium">
        <div className="grid min-w-0 gap-0.5">
          <Link href={href} dir="auto" className="min-w-0 justify-self-start rounded-sm leading-6 break-words outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
            {t.title}
          </Link>
          <span className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs font-normal text-muted-foreground">
            <span className="inline-flex items-center gap-1">
              <Icon className="size-3.5 shrink-0" aria-hidden /> {text}
            </span>
            {t.completion_rate !== null && <span className="tabular-nums @2xl:hidden">{shareText(t.completion_rate)} of plays to the end</span>}
            {t.skips > 0 && <span className="tabular-nums @2xl:hidden">{plural(t.skips, "skip")}</span>}
            {t.filed_elsewhere && <span>Counted under another album</span>}
          </span>
        </div>
      </th>
      <td className="px-1.5 py-2 text-right tabular-nums">{formatCount(t.plays)}</td>
      <td className="px-1.5 py-2 text-right whitespace-nowrap text-muted-foreground tabular-nums @max-lg:hidden">{formatListening(t.listened_ms)}</td>
      <td className="px-1.5 py-2 text-right text-muted-foreground tabular-nums @max-2xl:hidden">{t.completion_rate === null ? (t.starts ? "Not known" : "") : shareText(t.completion_rate)}</td>
      <td className="px-1.5 py-2 text-right text-muted-foreground tabular-nums @max-2xl:hidden">{formatCount(t.skips)}</td>
      <td className="py-1 text-right">{t.track_id && <PlayButton label={`Play ${t.title}`} busy={players.busy === t.track_id} onPlay={() => void players.tracks(ids, t.track_id!)} />}</td>
    </tr>
  );
}

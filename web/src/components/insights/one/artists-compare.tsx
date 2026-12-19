"use client";

/**
 * Sonara Insights (Phase 43, 58.11): `/insights/artists/compare?ids=…&ids=…`: two to five artists over the same days, their
 * numbers beside each other and their plays on one axis. Who is compared is in the address.
 */
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Scale } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useMemo } from "react";
import { Artwork } from "@/components/player/artwork";
import { PageIntro } from "@/components/settings/settings-section";
import { EmptyState } from "@/components/ui/states";
import { retryInsights } from "@/lib/insights/api";
import type { ChartData, TimeBucket } from "@/lib/insights/chart";
import { keepPeriod } from "@/lib/insights/period";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { playedApi, playedKeys } from "@/lib/insights/w2/api";
import { oneHref } from "@/lib/insights/w2/links";
import type { ArtistNumbers, ArtistsCompared as Compared } from "@/lib/insights/w2/types";
import { figureOf, inDays, inText, listed, numberOf, plural, spanName, valueText } from "@/lib/insights/w2/words";
import { useFilterNames } from "@/lib/insights/w4/use-values";
import { formatDay } from "@/lib/stats/stats";
import { LineChart } from "../charts";
import { ValuePicker } from "../filters/value-picker";
import { InsightsToolbar } from "../toolbar";
import { useInsightsView } from "../use-view";
import { BackLink, Explained, Lead, LINK, Notes, PageBody, Part } from "../w2/parts";
import { ALL_TIME } from "./shared";

const MOST = 5;
const ROWS = ["plays", "listened_ms", "share_plays", "unique_tracks", "unique_albums", "active_days", "completion_rate", "replay_rate", "skip_rate", "rating"];

export function ArtistsCompare() {
  const params = useSearchParams();
  const pathname = usePathname();
  const router = useRouter();
  const view = useInsightsView("listening", ALL_TIME);
  const ids = useMemo(() => [...new Set(params.getAll("ids"))].slice(0, MOST), [params]);
  const ask = { period: view.period, filter: view.ask?.filters ?? null };
  const query = useQuery({
    queryKey: playedKeys.artists(ids, ask),
    queryFn: () => playedApi.artists(ids, ask),
    enabled: ids.length > 1 && view.ask !== null,
    staleTime: 60_000,
    retry: retryInsights,
    placeholderData: keepPreviousData,
  });
  const field = view.dataset?.fields.find((f) => f.key === "artist");
  const chosen = useMemo(() => (ids.length ? { field: "artist", op: "in" as const, value: ids } : null), [ids]);
  useFilterNames(view.dataset, chosen);
  const choose = (next: string[]) => {
    const address = new URLSearchParams(params.toString());
    address.delete("ids");
    for (const id of next.slice(0, MOST)) address.append("ids", id);
    router.replace(address.size ? `${pathname}?${address}` : pathname, { scroll: false });
  };
  return (
    <div className="grid min-w-0 grid-cols-1 gap-6" data-testid="insights-artists-compare">
      <div className="grid gap-4">
        <BackLink href={`/insights/artists${keepPeriod(params)}`}>Artists</BackLink>
        <PageIntro title="Compare artists" description="Two to five artists over the same days." />
      </div>
      <div className="grid gap-3">
        <InsightsToolbar view={view} compare={false} />
        {view.dataset && field && (
          <div className="grid max-w-xl gap-1.5">
            <ValuePicker dataset={view.dataset} field={{ ...field, label: "Artists" }} value={ids} onChange={choose} />
            {ids.length >= MOST && <p className="text-xs text-muted-foreground">Five at most. Leave one out to choose another.</p>}
          </div>
        )}
      </div>
      {ids.length < 2 ? (
        <EmptyState icon={Scale} title={ids.length === 1 ? "Choose another artist" : "Choose two artists"} description="Their numbers are shown beside each other, for the days chosen above." />
      ) : (
        <PageBody query={query} title="these artists">
          {(data) => <Body data={data} view={view} />}
        </PageBody>
      )}
    </div>
  );
}

const playsOf = (item: ArtistNumbers) => numberOf(figureOf(item.figures, "plays")?.value) ?? 0;

function leadOf(data: Compared): string {
  const played = [...data.items].sort((a, b) => playsOf(b) - playsOf(a));
  const days = inDays(data.period);
  const most = playsOf(played[0]);
  const level = played.filter((i) => playsOf(i) === most);
  if (most === 0) return `You played none of them ${days || "yet"}.`;
  if (level.length > 1) return `You played ${listed(level.map((i) => inText(i.artist.label)))} equally often${days ? ` ${days}` : ""}: ${plural(most, "play")} each.`;
  if (playsOf(played[1]) === 0) return `Of them, you only played ${inText(played[0].artist.label)}${days ? ` ${days}` : ""}: ${plural(most, "play")}.`;
  return `You played ${inText(played[0].artist.label)} most${days ? ` ${days}` : ""}: ${plural(most, "play")}, then ${inText(played[1].artist.label)} with ${plural(playsOf(played[1]), "play")}.`;
}

function chartOf(data: Compared): ChartData {
  const bucket = data.steps as TimeBucket;
  return {
    axis: "time",
    bucket,
    unit: "plays",
    valueLabel: "Plays",
    pointLabel: "Time",
    seriesLabel: "Artist",
    series: data.items.map((item) => ({
      key: item.artist.id ?? item.artist.label,
      label: item.artist.label,
      points: item.activity.rows.map((row) => {
        const at = row.keys[data.steps] ?? Object.values(row.keys)[0];
        return { key: at.id ?? "unknown", label: "", value: numberOf(row.values.plays?.value) };
      }),
    })),
  };
}

function Body({ data, view }: { data: Compared; view: ReturnType<typeof useInsightsView> }) {
  const week = useInsightsStatus().data?.week_starts;
  const { items } = data;
  const rows = ROWS.flatMap((key) => {
    const first = items.map((i) => figureOf(i.figures, key)).find(Boolean);
    return first ? [{ key, label: first.label, term: first.definition, cells: items.map((i) => valueText(figureOf(i.figures, key)?.value ?? null, first.unit)) }] : [];
  });
  const ever = [
    { key: "first", label: "First listen", cells: items.map((i) => (i.first_listen ? formatDay(i.first_listen.day) : "Never")) },
    { key: "last", label: "Last listen", cells: items.map((i) => (i.last_listen ? formatDay(i.last_listen.day) : "Never")) },
    { key: "peak", label: "Most plays in a quarter", cells: items.map((i) => (i.peak ? `${i.peak.label}: ${i.peak.plays}` : "None")) },
    { key: "heard", label: "Tracks here you played", cells: items.map((i) => `${i.library.tracks_played} of ${i.library.tracks}`) },
    { key: "albums", label: "Albums heard in full", cells: items.map((i) => `${i.library.albums_heard} of ${i.library.albums}`) },
  ];
  // Nobody reads a column of "Not known": what nobody of them has is left out.
  const now = items.some((i) => playsOf(i) > 0);
  const before = items.some((i) => i.first_listen !== null || i.library.tracks_played > 0);
  if (!now && !before) return <EmptyState title="You played none of them yet" description="Their numbers are beside each other here once you have played two of them." />;
  const activity = chartOf(data);
  const anything = activity.series.some((s) => s.points.some((p) => p.value));
  return (
    <>
      <Lead testId="compare-lead">{leadOf(data)}</Lead>
      {anything && <LineChart data={activity} title={`Plays by ${data.steps}`} height={280} headingLevel={3} weekStarts={week} />}
      <Part title="Beside each other">
        <div className="@container min-w-0 overflow-x-auto rounded-2xl border bg-card" tabIndex={0} role="region" aria-label="Numbers of these artists">
          <table className="w-full text-left text-sm" data-testid="artists-table">
            <thead>
              <tr className="border-b align-bottom">
                <th scope="col" className="sticky left-0 bg-card px-4 py-3">
                  <span className="sr-only">Number</span>
                </th>
                {items.map((i) => (
                  <th key={i.artist.id} scope="col" className="min-w-32 px-4 py-3 font-medium">
                    <span className="grid justify-items-start gap-2">
                      <Artwork src={i.artist.image} size={64} sizes="40px" className="size-10" rounded="rounded-full" />
                      <Link href={oneHref("artist", i.artist.id ?? "", view.period)} className={`${LINK} line-clamp-4 break-words`} title={i.artist.label} dir="auto">
                        {i.artist.label}
                      </Link>
                    </span>
                  </th>
                ))}
              </tr>
            </thead>
            {now && <NumberRows rows={rows} heading={spanName(data.period)} columns={items.length} />}
            <NumberRows rows={ever} heading="Over all the years" columns={items.length} />
          </table>
        </div>
        {data.tracks_together > 0 && <p className="text-sm text-muted-foreground">{plural(data.tracks_together, "track")} in the library {data.tracks_together === 1 ? "has" : "have"} all of them.</p>}
      </Part>
      <Notes warnings={data.warnings}>A play counts for everybody who is credited, so a duet counts for both.</Notes>
    </>
  );
}

function NumberRows({ rows, heading, columns }: { rows: readonly { key: string; label: string; term?: string | null; cells: readonly string[] }[]; heading: string; columns: number }) {
  return (
    <tbody className="border-b last:border-b-0 [&>tr:last-child>*]:pb-3.5">
      <tr>
        <th scope="rowgroup" colSpan={columns + 1} className="px-4 pt-4 pb-1 text-xs font-medium text-muted-foreground">
          {heading}
        </th>
      </tr>
      {rows.map((r) => (
        <tr key={r.key} data-testid={`compare-${r.key}`}>
          <th scope="row" className="sticky left-0 min-w-32 bg-card px-4 py-2 leading-6 font-normal @2xl:whitespace-nowrap">
            <Explained label={r.label} term={r.term} />
          </th>
          {r.cells.map((c, i) => (
            <td key={i} className="px-4 py-2 tabular-nums">
              {c}
            </td>
          ))}
        </tr>
      ))}
    </tbody>
  );
}

"use client";

/**
 * Sonara Insights (Phase 43, 58.18): `/insights/taste/diversity`: how somebody's plays are spread over artists, genres and
 * songs, how much comes back and how much is new. A narrow taste isn't worse than a wide one, so nothing here is a grade; one
 * number from 0 to 100 is there only for those who ask for it.
 */
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useRef } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { errorMessage } from "@/lib/api/errors";
import { retryInsights } from "@/lib/insights/api";
import { formatValue } from "@/lib/insights/chart";
import { useInsightsStatus, useSaveInsightsPreferences } from "@/lib/insights/use-insights";
import { playedKeys, tasteApi } from "@/lib/insights/w2/api";
import { namedCoverage } from "@/lib/insights/w2/taste";
import { barsData, drawable, linesData } from "@/lib/insights/w2/graphs";
import type { Compared, Drill, TasteDiversity } from "@/lib/insights/w2/types";
import { plural, said, shareText, UNKNOWN } from "@/lib/insights/w2/words";
import { BarChart, LineChart } from "../charts";
import { ExplainButton } from "../methodology";
import { useInsightsView } from "../use-view";
import { BehindNumbers, comparedNumber, type Fact, Facts, KeyNumbers, Lead, NoPlays, Notes, Opens, PageBody, Pair, Part, Quiet, useBehind } from "../w2/parts";
import { SoundtrackMenu } from "../w2/soundtrack-menu";
import { useAddress } from "../w2/use-address";
import { TasteFrame, WeightChoice, weightOf } from "./frame";

export function TasteDiversityPage() {
  const view = useInsightsView("listening");
  const address = useAddress();
  const weight = weightOf(address, "plays");
  const { period, compare } = view;
  const ask = { period, compare, weight };
  const query = useQuery({ queryKey: playedKeys.tastePart("diversity", ask), queryFn: () => tasteApi.diversity(ask), enabled: view.ask !== null, staleTime: 60_000, retry: retryInsights, placeholderData: keepPreviousData });
  return (
    <TasteFrame current="diversity" description="How your plays are spread over artists, genres and songs." view={view} controls={<WeightChoice address={address} usual="plays" />} actions={query.data?.time_machine ? <SoundtrackMenu period={period} /> : null}>
      <PageBody query={query} title="these numbers">
        {(data) => (
          <BehindNumbers period={period}>
            <Body data={data} />
          </BehindNumbers>
        )}
      </PageBody>
    </TasteFrame>
  );
}

const DIMENSIONS = { artists: { one: "artist", title: "Artists" }, genres: { one: "genre", title: "Genres" } } as const;

function Body({ data }: { data: TasteDiversity }) {
  const behind = useBehind();
  const week = useInsightsStatus().data?.week_starts;
  const { unique: u, over_time: over, repetition: rep, new_music: fresh, listening_time: time } = data;
  const played = (u.tracks.value ?? 0) > 0;
  const sentences = data.dimensions.flatMap((d) => (d.sentence ? said(d.sentence) : []));
  // Of what nothing is known about, there is no "0".
  const known = (key: string, n: Compared): Compared => (data.coverage.some((c) => c.key === key && c.known === 0) ? { value: null, previous: null, change: null, percent: null, new: false } : n);
  const lines = [
    { id: "artists", name: "Artists", values: over.effective_artists },
    { id: "genres", name: "Genres", values: over.effective_genres },
  ];
  if (!played) return <NoPlays period={data.period} />;
  // With a handful of plays every section would say the same: once is enough.
  const thin = !data.dimensions.some((d) => d.enough_data) && !fresh.enough_data && !time.enough_data && rep.replay_rate.value === null;
  const all: Drill = { dataset: "listening", filters: null };
  return (
    <>
      <Lead testId="diversity-lead">{sentences.length > 0 ? sentences.join(" ") : "There are too few plays in these days to say how they are spread."}</Lead>
      <KeyNumbers
        testId="diversity-numbers"
        comparison={data.comparison}
        items={[
          comparedNumber("tracks", "Different recordings", "tracks", u.tracks, { onSelect: () => behind.drill("Different recordings", all) }),
          comparedNumber("artists", "Artists", "artists", u.artists),
          comparedNumber("albums", "Albums", "albums", known("albums", u.albums)),
          comparedNumber("genres", "Genres", "genres", known("genres", u.genres)),
          comparedNumber("subgenres", "Styles", "count", known("subgenres", u.subgenres)),
        ]}
      />
      {thin ? (
        <Quiet>It takes 20 plays to say how they are spread, how much came back and what was new.</Quiet>
      ) : (
        <>
          <Pair>
            {data.dimensions.map((d) => {
              const { one, title } = DIMENSIONS[d.id];
              if (!d.enough_data) return <Part key={d.id} title={title}><Quiet>It takes 20 plays whose {one} is known to say how they are spread.</Quiet></Part>; // prettier-ignore
              return (
                <BarChart
                  key={d.id}
                  title={`${title} you played most`}
                  description={
                    d.top_share.value !== null && (
                      <>
                        {`The first ten make up ${shareText(d.top_share.value)} of your ${data.weight === "time" ? "listening time" : "plays"}${d.top_share.previous !== null ? `, ${shareText(d.top_share.previous)} before` : ""}. `}
                        <ExplainButton term="top_share" label="Share of the first ten" />
                      </>
                    )
                  }
                  data={barsData(
                    d.top.map((t) => ({ id: t.id, name: t.name, value: t.share, drill: t.drill })),
                    { unit: "percent", valueLabel: data.weight === "time" ? "Share of your listening time" : "Share of your plays", pointLabel: title.slice(0, -1) },
                  )}
                  orientation="horizontal"
                  onSelect={(s) => s.drill && behind.drill(s.point.label, s.drill as Drill, title)}
                  testId={`diversity-${d.id}`}
                />
              );
            })}
          </Pair>
          {drawable(lines) && (
            <LineChart
              data={linesData({ grain: over.grain, steps: over.steps, lines, unit: "ratio", valueLabel: "Played equally often", seriesLabel: "What" })}
              title="How varied it was over time"
              description={`As varied as so many artists or genres played equally often, per ${over.grain}.`}
              height={260}
              weekStarts={week}
              actions={<ExplainButton term="effective_number" label="As varied as … played equally often" />}
              testId="diversity-over-time"
            />
          )}
          <Pair>
            <Part title="Songs that come back" testId="diversity-repetition">
              <Facts
                label="Songs that come back"
                items={[
                  { key: "replay_rate", label: "Plays of songs already played", term: "replay_rate", value: withBefore(rep.replay_rate, "percent") },
                  { key: "plays_per_track", label: "Plays per song", value: withBefore(rep.plays_per_track, "ratio") },
                  { key: "played_once", label: "Songs played once", value: plural(rep.played_once.tracks, "song"), note: rep.played_once.share === null ? undefined : `${shareText(rep.played_once.share)} of the songs you played.` },
                ]}
              />
            </Part>
            <Part title="New to you" testId="diversity-new">
              {fresh.enough_data ? (
                <Facts
                  label="New to you"
                  items={[
                    {
                      key: "new_tracks",
                      label: "Songs",
                      term: "new_to_you",
                      value: (
                        <Opens label={`${fresh.new_tracks} new songs: show them`} onOpen={fresh.new_tracks > 0 ? () => behind.drill("Songs that were new to you", fresh.drill) : null}>
                          {fresh.new_tracks}
                        </Opens>
                      ),
                      note: newNote(data),
                    },
                    { key: "new_artists", label: "Artists", value: fresh.new_artists, note: fresh.new_artists_share === null ? undefined : `${shareText(fresh.new_artists_share)} of your plays are of them.` },
                    { key: "days_with_new", label: "Days with something new", value: plural(fresh.days_with_new, "day") },
                  ]}
                />
              ) : (
                <Quiet>To say what was new, Sonara has to know what you played before these days, and 20 plays in them.</Quiet>
              )}
            </Part>
          </Pair>
          <Part title="How your time is spread over songs" term="spread" testId="diversity-spread">
            {time.enough_data ? (
              <Facts
                label="How your time is spread over songs"
                items={time.parts.map((p): Fact => ({ key: String(p.songs), label: p.songs === 50 ? "The half you played longest" : `The ${p.songs}% you played longest`, value: p.share === null ? UNKNOWN : `${shareText(p.share)} of your time`, note: `${p.count ?? 0} of ${plural(time.songs, "song")}.` }))}
              />
            ) : (
              <Quiet>It takes 20 different songs to say this.</Quiet>
            )}
          </Part>
          <Score data={data} />
        </>
      )}
      <Notes warnings={data.warnings} coverage={namedCoverage(data.coverage)}>
        {data.note}
      </Notes>
    </>
  );
}

function newNote(data: TasteDiversity): string | undefined {
  const { share_of_songs: songs, share_of_plays: plays } = data.new_music;
  if (songs === null) return undefined;
  return `${shareText(songs)} of the songs you played${plays === null ? "" : ` and ${shareText(plays)} of your plays`}.`;
}

function withBefore(value: { value: number | null; previous: number | null }, unit: string) {
  if (value.value === null) return UNKNOWN;
  return (
    <>
      {formatValue(value.value, unit)}
      {value.previous !== null && <span className="block text-xs font-normal text-muted-foreground">{formatValue(value.previous, unit)} before</span>}
    </>
  );
}

/** One number for all of it, only for people who turned it on. */
function Score({ data }: { data: TasteDiversity }) {
  const place = useRef<HTMLDivElement>(null);
  const save = useSaveInsightsPreferences();
  // The button that was pressed is gone afterwards, so reading goes on where it was.
  const turn = (diversity_score: boolean) => save.mutate({ diversity_score }, { onSuccess: () => place.current?.focus(), onError: (e) => toast.error(errorMessage(e, "Couldn’t change it.")) });
  return (
    <div ref={place} tabIndex={-1} className="min-w-0 rounded-sm outline-none">
      <ScoreBody data={data} saving={save.isPending} turn={turn} />
    </div>
  );
}

function ScoreBody({ data, saving, turn }: { data: TasteDiversity; saving: boolean; turn: (on: boolean) => void }) {
  const week = useInsightsStatus().data?.week_starts;
  const { score } = data;
  if (!score)
    return (
      <Part title="All of it in one number" description="A score from 0 to 100 that says how likely it is that two of your plays are of different artists and genres. A higher one isn’t better, so it’s only shown if you want it." testId="diversity-score-off">
        <Button variant="outline" size="sm" className="w-fit" disabled={saving} onClick={() => turn(true)}>
          Show the score
        </Button>
      </Part>
    );
  const line = [{ id: "score", name: "Diversity score", values: score.over_time }];
  const { value, previous } = score.value;
  return (
    <Part
      title="Diversity score"
      description={score.note}
      testId="diversity-score"
      actions={
        <>
          <ExplainButton term="diversity_score" label="Diversity score" />
          <Button variant="outline" size="sm" disabled={saving} onClick={() => turn(false)}>
            Don’t show it
          </Button>
        </>
      }
    >
      {value === null ? (
        <Quiet>It takes 20 plays whose artist and genre are known.</Quiet>
      ) : (
        <>
          <p className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
            <span className="text-2xl font-semibold tabular-nums">{formatValue(value, "score")}</span>
            {previous !== null && <span className="text-sm text-muted-foreground tabular-nums">{formatValue(previous, "score")} in the period before</span>}
          </p>
          {score.sentence && <p className="text-sm text-pretty">{said(score.sentence)}</p>}
          {drawable(line) && <LineChart data={linesData({ grain: data.over_time.grain, steps: data.over_time.steps, lines: line, unit: "score", valueLabel: "Diversity score" })} title="The score over time" max={100} height={200} headingLevel={4} weekStarts={week} />}
        </>
      )}
    </Part>
  );
}

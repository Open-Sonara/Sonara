"use client";

/**
 * Sonara Insights (Phase 43, 58.16): `/insights/taste/sound`: tempo, energy, danceability, loudness and keys of what somebody
 * played, one at a time (`?sound=`), how each changed, and the songs with a sound somebody looks for. All of it is estimated
 * from the files, and only says something about the music.
 */
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Search } from "lucide-react";
import { useRef, useState } from "react";
import { Segmented } from "@/components/settings/storage/storage-parts";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { retryInsights } from "@/lib/insights/api";
import { type ChartData, formatValue } from "@/lib/insights/chart";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { playedKeys, tasteApi } from "@/lib/insights/w2/api";
import { barsData, drawable, linesData } from "@/lib/insights/w2/graphs";
import { oneHref } from "@/lib/insights/w2/links";
import { ENERGY_LABELS, ENERGY_LEVELS, keyName, KEYS, namedCoverage, SOUND_PARTS, soundAsk, soundText } from "@/lib/insights/w2/taste";
import type { Drill, SoundAsk, SoundFeature, SoundTags, TasteSound } from "@/lib/insights/w2/types";
import { playsAndTime, plural, shareText } from "@/lib/insights/w2/words";
import { formatCount } from "@/lib/stats/stats";
import { BarChart, Histogram, LineChart } from "../charts";
import { ExplainButton } from "../methodology";
import { PlaylistButton } from "../playlist-dialog";
import { useInsightsView } from "../use-view";
import { BehindNumbers, Ends, Lead, MusicList, NoPlays, Notes, PageBody, Pair, Part, Quiet, useBehind } from "../w2/parts";
import { SoundtrackMenu } from "../w2/soundtrack-menu";
import { type Address, useAddress } from "../w2/use-address";
import { usePlayFromHere } from "../w2/use-play";
import { NotSaid, TasteFrame, WeightChoice, weightOf } from "./frame";

const FEATURES = ["bpm", "energy", "danceability", "loudness", "loudness_range"] as const;
const FEATURE_LABELS: Record<(typeof FEATURES)[number], string> = { bpm: "Tempo", energy: "Energy", danceability: "Danceability", loudness: "Loudness", loudness_range: "Dynamic range" };
const TERMS: Partial<Record<string, string>> = { bpm: "typical_tempo", energy: "energy_level" };

export function TasteSoundPage() {
  const view = useInsightsView("listening");
  const address = useAddress();
  const weight = weightOf(address, "plays");
  const { period, compare } = view;
  const sound = soundAsk(address.get);
  const ask = { period, compare, weight, sound };
  const query = useQuery({ queryKey: playedKeys.tastePart("sound", ask), queryFn: () => tasteApi.sound(ask), enabled: view.ask !== null, staleTime: 60_000, retry: retryInsights, placeholderData: keepPreviousData });
  return (
    <TasteFrame current="sound" description="How the music you play sounds, estimated from the files." view={view} controls={<WeightChoice address={address} usual="plays" />} actions={query.data?.time_machine ? <SoundtrackMenu period={period} /> : null}>
      <PageBody query={query} title="how your music sounds">
        {(data) => (
          <BehindNumbers period={period}>
            <Body data={data} address={address} sound={sound} />
          </BehindNumbers>
        )}
      </PageBody>
    </TasteFrame>
  );
}

const written = (value: number | null, unit: string) => (value === null ? "not known" : formatValue(value, unit));

/** The middle half: what most of it is like, without one odd song pulling it. */
function middleText(f: SoundFeature, weight: string): string {
  const of = weight === "time" ? "your listening time is" : "your plays are";
  const low = written(f.quarter, f.unit).replace(/ (BPM|LUFS)$/, "");
  return f.quarter === f.three_quarters ? `Half of ${of} at ${written(f.quarter, f.unit)}.` : `Half of ${of} between ${low} and ${written(f.three_quarters, f.unit)}.`;
}

function Body({ data, address, sound }: { data: TasteSound; address: Address; sound: SoundAsk }) {
  const behind = useBehind();
  const week = useInsightsStatus().data?.week_starts;
  const key = address.one("sound", FEATURES);
  const feature = data.features.find((f) => f.id === key) ?? data.features[0];
  const tempo = data.features.find((f) => f.id === "bpm");
  const line = data.over_time.features.filter((l) => l.id === feature?.id);
  const played = data.features.some((f) => f.plays > 0);
  const anything = data.features.some((f) => f.enough_data);
  const openDrill = (from: string) => (s: { label: string; drill: unknown }) => {
    if (s.drill) behind.drill(s.label, s.drill as Drill, from);
  };
  if (!played) return <NoPlays period={data.period} />;
  return (
    <>
      <div className="grid gap-2">
        <Lead testId="sound-lead">{tempo?.enough_data ? middleText(tempo, data.weight) : `The ${anything ? "tempo" : "sound"} of too few of these plays is known to say something about it.`}</Lead>
        {!anything && <p className="max-w-3xl text-sm text-pretty text-muted-foreground">It takes 20 plays. Sonara listens to the files of the library in the background; imported plays without a file never count here.</p>}
      </div>
      {anything && feature && (
        <div className="grid min-w-0 gap-4">
          <div className="flex flex-wrap items-center gap-2">
            <Segmented label="What about the sound" value={key} options={FEATURES.map((f) => ({ value: f, label: data.features.find((d) => d.id === f)?.name ?? FEATURE_LABELS[f] }))} onChange={(next) => address.set({ sound: next === FEATURES[0] ? null : next })} testId="sound-feature" />
            <ExplainButton term={TERMS[feature.id]} label={feature.name} />
          </div>
          {feature.enough_data ? (
            <Pair>
              <Histogram
                title={`${feature.name} of what you played`}
                description={`${feature.id === "bpm" ? "" : `${middleText(feature, data.weight)} `}On average ${written(feature.average.value, feature.unit)}${feature.average.previous !== null ? `, ${written(feature.average.previous, feature.unit)} before` : ""}. Known for ${formatCount(feature.known_plays)} of ${plural(feature.plays, "play")}.`}
                data={spreadData(feature)}
                rangeUnit={feature.unit}
                height={240}
                onSelect={openDrill(feature.name)}
                testId="sound-spread"
              />
              {drawable(line) ? (
                <LineChart
                  data={linesData({ grain: data.over_time.grain, steps: data.over_time.steps, lines: line, unit: feature.unit, valueLabel: `${feature.name}, on average` })}
                  title={`${feature.name} over time`}
                  description={`On average, per ${data.over_time.grain}.`}
                  height={240}
                  weekStarts={week}
                  testId="sound-over-time"
                />
              ) : (
                <Quiet>It takes two {data.over_time.grain}s with 20 plays each to draw how it went over time.</Quiet>
              )}
            </Pair>
          ) : (
            <Quiet>{feature.name} is known for {formatCount(feature.known_plays)} of {plural(feature.plays, "play")}; it takes 20 to say something.</Quiet>
          )}
        </div>
      )}
      <Combination data={data} address={address} sound={sound} />
      {anything && (
        <Pair>
          {data.keys.enough_data && (
            <BarChart
              title="Keys"
              description={data.keys.minor_share === null ? undefined : `${shareText(data.keys.minor_share)} in a minor key.`}
              data={barsData(
                data.keys.items.map((k) => ({ id: k.id, name: keyName(k.id), value: k.share, drill: k.drill })),
                { unit: "percent", valueLabel: data.weight === "time" ? "Share of your listening time" : "Share of your plays", pointLabel: "Key" },
              )}
              orientation="horizontal"
              limit={8}
              onSelect={openDrill("Keys")}
              testId="sound-keys"
            />
          )}
          <Tags title="Moods the music is marked with" one="Mood" tags={data.moods} onSelect={openDrill("Moods")} testId="sound-moods" />
          <Tags title="What the music is marked as being for" one="Activity" tags={data.activities} onSelect={openDrill("Activities")} testId="sound-activities" />
        </Pair>
      )}
      <NotSaid items={data.not_measured} />
      <Notes warnings={data.warnings} coverage={namedCoverage(data.coverage, ["keys", "moods", "activities"])}>
        {data.note}
      </Notes>
    </>
  );
}

function spreadData(f: SoundFeature): ChartData {
  return {
    axis: "ordinal",
    unit: "percent",
    valueLabel: "Share of your plays",
    pointLabel: f.name,
    additive: true,
    series: [{ key: "all", label: "Share", points: f.buckets.map((b) => ({ key: b.id, label: formatValue(b.low, f.unit, { noun: false }), longLabel: b.label, value: b.share, from: b.low, to: b.high, estimated: true, note: plural(b.plays, "play"), drill: b.plays > 0 ? b.drill : null })) }],
  };
}

function Tags({ title, one, tags, onSelect, testId }: { title: string; one: string; tags: SoundTags; onSelect: (s: { label: string; drill: unknown }) => void; testId: string }) {
  if (!tags.enough_data || tags.items.length === 0) return null;
  return (
    <BarChart
      title={title}
      description="Of the plays whose files or services say so. It isn’t about how you feel."
      data={barsData(
        tags.items.map((t) => ({ id: t.id, name: t.name, value: t.share, drill: t.drill })),
        { unit: "percent", valueLabel: "Share of the plays it is known for", pointLabel: one },
      )}
      orientation="horizontal"
      limit={8}
      onSelect={onSelect}
      testId={testId}
    />
  );
}

// --- songs with a sound -----------------------------------------------------------------------------------------------------------

const ANY = "any";

/** What somebody looks for is in the address, so the songs stay when they come back. */
function Combination({ data, address, sound }: { data: TasteSound; address: Address; sound: SoundAsk }) {
  const behind = useBehind();
  const first = useRef<HTMLInputElement>(null);
  const players = usePlayFromHere();
  const [low, setLow] = useState(sound.bpm_min?.toString() ?? "");
  const [high, setHigh] = useState(sound.bpm_max?.toString() ?? "");
  const [level, setLevel] = useState<string>(sound.energy_level ?? ANY);
  const [key, setKey] = useState(sound.key ?? ANY);
  const [mood, setMood] = useState(sound.mood ?? ANY);
  const [tried, setTried] = useState(false);
  const value = (text: string) => (text.trim() === "" ? null : Number(text));
  const wrong = (text: string) => text.trim() !== "" && !(Number(text) >= 1 && Number(text) <= 400);
  const [a, b] = [value(low), value(high)];
  const problems = {
    low: wrong(low) ? "Enter a number from 1 to 400." : null,
    high: wrong(high) ? "Enter a number from 1 to 400." : a !== null && b !== null && b < a ? "The second number is lower than the first." : null,
  };
  const nothing = a === null && b === null && level === ANY && key === ANY && mood === ANY;
  const asked = Object.keys(sound).length > 0;
  const found = asked ? data.combination : null;
  // (of the answer, which is the one from before while the next is on its way)
  const name = found ? soundText(found.asked as SoundAsk, data.moods.items.find((m) => m.id === found.asked.mood)?.name) : "";
  const moods = data.moods.items.map((m) => ({ value: m.id, label: m.name ?? "Unknown" }));
  if (sound.mood && !moods.some((m) => m.value === sound.mood)) moods.unshift({ value: sound.mood, label: "The mood you chose" });
  const submit = () => {
    setTried(true);
    if (problems.low || problems.high) return;
    address.set({ bpm_min: low.trim() || null, bpm_max: high.trim() || null, energy_level: level === ANY ? null : level, key: key === ANY ? null : key, mood: mood === ANY ? null : mood });
  };
  const clear = () => {
    setLow("");
    setHigh("");
    for (const set of [setLevel, setKey, setMood]) set(ANY);
    setTried(false);
    address.set(Object.fromEntries(SOUND_PARTS.map((p) => [p, null])));
    first.current?.focus();
  };
  return (
    <Part title="Songs with a sound you choose" description="Among the songs you played in these days. Leave out what doesn’t matter." testId="sound-combination">
      <form
        noValidate
        className="@container rounded-2xl border bg-card p-4 md:p-5"
        onSubmit={(e) => {
          e.preventDefault();
          submit();
        }}
      >
        <div className="grid items-start gap-3 @md:grid-cols-2 @3xl:grid-cols-[1fr_1fr_1fr_1.4fr_1.2fr]">
          <FormField label="From BPM" error={tried ? problems.low : null}>
            {(c) => <Input {...c} ref={first} inputMode="numeric" value={low} onChange={(e) => setLow(e.target.value)} placeholder="140" />}
          </FormField>
          <FormField label="To BPM" error={tried ? problems.high : null}>
            {(c) => <Input {...c} inputMode="numeric" value={high} onChange={(e) => setHigh(e.target.value)} placeholder="180" />}
          </FormField>
          <FormField label="Energy">{(c) => <SelectField {...c} value={level} onValueChange={setLevel} options={[{ value: ANY, label: "Any" }, ...ENERGY_LEVELS.map((l) => ({ value: l as string, label: ENERGY_LABELS[l] }))]} />}</FormField>
          <FormField label="Key">{(c) => <SelectField {...c} value={key} onValueChange={setKey} options={[{ value: ANY, label: "Any" }, ...KEYS.map((k) => ({ value: k, label: keyName(k) }))]} />}</FormField>
          {moods.length > 0 && <FormField label="Mood">{(c) => <SelectField {...c} value={mood} onValueChange={setMood} options={[{ value: ANY, label: "Any" }, ...moods]} />}</FormField>}
        </div>
        <div className="mt-4 flex flex-wrap gap-2">
          <Button type="submit" size="sm" disabled={nothing && !asked}>
            <Search aria-hidden /> Find songs
          </Button>
          {asked && (
            <Button type="button" variant="ghost" size="sm" onClick={clear}>
              Clear
            </Button>
          )}
        </div>
      </form>
      {found && (
        <div className="grid min-w-0 gap-3" data-testid="sound-found">
          <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
            <p role="status" className="min-w-0 text-sm">
              <span className="font-medium">{name}.</span>{" "}
              {found.tracks === 0 ? "You played no such song in these days." : `${plural(found.tracks, "song")}, ${playsAndTime(found.plays, found.listened_ms)}${found.share === null ? "" : `: ${shareText(found.share)} of your plays`}.`}
            </p>
            {found.tracks > 0 && (
              <div className="flex flex-wrap gap-2">
                <Button size="sm" variant="outline" disabled={players.busy !== null} onClick={() => void players.tracks(found.items.map((i) => i.track_id))}>
                  Play them
                </Button>
                {found.tracks > found.items.length && (
                  <Button size="sm" variant="outline" onClick={() => behind.drill(name, found.drill)}>
                    See all {formatCount(found.tracks)}
                  </Button>
                )}
                <PlaylistButton size="sm" source={{ items: { dataset: found.drill.dataset, filters: found.drill.filters, period: behind.period } }} name={name} count={found.tracks} />
              </div>
            )}
          </div>
          {found.items.length > 0 && (
            <MusicList
              label={name}
              busy={players.busy}
              testId="sound-songs"
              rows={found.items.slice(0, 10).map((t) => ({
                key: t.track_id,
                title: t.title,
                image: t.image,
                href: oneHref("track", t.track_id, behind.period),
                detail: t.artist && <bdi>{t.artist}</bdi>,
                value: (
                  <Ends>
                    <span>{[t.bpm !== null && formatValue(Math.round(t.bpm), "bpm"), t.key && keyName(t.key)].filter(Boolean).join(", ")}</span>
                    <span>{plural(t.plays, "play")}</span>
                  </Ends>
                ),
                onPlay: () => void players.tracks(found.items.map((i) => i.track_id), t.track_id),
              }))}
            />
          )}
          {found.unknown.tracks > 0 && <p className="text-xs text-muted-foreground">It can’t be said of {plural(found.unknown.tracks, "more song", "more songs")}, because something you asked for isn’t known about {found.unknown.tracks === 1 ? "it" : "them"}.</p>}
        </div>
      )}
    </Part>
  );
}

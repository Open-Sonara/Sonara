"use client";

/**
 * Sonara Insights (Phase 43, 58.17): `/insights/taste/versions`: originals, covers, remixes, live recordings and the other kinds
 * of recordings somebody plays, the songs they play in several recordings, covers played more than the original, and
 * originals that aren't in the library, with what can be done about them. A person who never plays other versions gets one
 * sentence rather than empty sections.
 */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import type { ReactNode } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { discoveryApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import type { MissingOriginalAction, MissingOriginalStatus } from "@/lib/api/types";
import { ACTION_LABELS, bulkResultText, MISSING_STATUS } from "@/lib/discovery/missing-originals";
import { retryInsights } from "@/lib/insights/api";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { playedKeys, tasteApi } from "@/lib/insights/w2/api";
import { barsData, drawable, linesData } from "@/lib/insights/w2/graphs";
import { libraryHref, oneHref } from "@/lib/insights/w2/links";
import { namedCoverage } from "@/lib/insights/w2/taste";
import type { Drill, PlayedVersion, TasteVersions } from "@/lib/insights/w2/types";
import { plural, said, shareText, spanName } from "@/lib/insights/w2/words";
import { formatListening } from "@/lib/stats/stats";
import { BarChart, LineChart } from "../charts";
import { ExplainButton } from "../methodology";
import { useInsightsView } from "../use-view";
import { BehindNumbers, Facts, Lead, MusicList, Notes, Opens, PageBody, Pair, Part, Quiet, TextLink, useBehind } from "../w2/parts";
import { SoundtrackMenu } from "../w2/soundtrack-menu";
import { useAddress } from "../w2/use-address";
import { usePlayFromHere } from "../w2/use-play";
import { TasteFrame, WeightChoice, weightOf } from "./frame";

export function TasteVersionsPage() {
  const view = useInsightsView("listening");
  const address = useAddress();
  const weight = weightOf(address, "time");
  const { period, compare } = view;
  const ask = { period, compare, weight };
  const query = useQuery({ queryKey: playedKeys.tastePart("versions", ask), queryFn: () => tasteApi.versions(ask), enabled: view.ask !== null, staleTime: 60_000, retry: retryInsights, placeholderData: keepPreviousData });
  return (
    <TasteFrame current="versions" description="Which recordings of a song you play: originals, covers, remixes, live ones and others." view={view} controls={<WeightChoice address={address} usual="time" />} actions={query.data?.time_machine ? <SoundtrackMenu period={period} /> : null}>
      <PageBody query={query} title="the versions you play">
        {(data) => (
          <BehindNumbers period={period}>
            <Body data={data} />
          </BehindNumbers>
        )}
      </PageBody>
    </TasteFrame>
  );
}

const PLAIN = new Set(["original", "none", "unknown"]);

function leadOf(data: TasteVersions): string {
  if (data.types.length === 0) return "Of none of the plays in these days it is known what kind of recording they are.";
  const others = data.types.filter((t) => !PLAIN.has(t.id) && t.plays > 0);
  if (others.length === 0) return "Everything you played is an original recording, as far as Sonara knows.";
  const most = others[0];
  const share = most.share.value;
  const of = data.weight === "time" ? "your listening time" : "your plays";
  if (share === null) return "There are too few plays in these days for percentages.";
  return `Besides originals, you play this kind most: ${most.name}, ${shareText(share)} of ${of}.`;
}

function Body({ data }: { data: TasteVersions }) {
  const behind = useBehind();
  const { covers, editions, nightcore } = data;
  const kinds = data.types.some((t) => t.share.value !== null);
  const suggested = data.types.reduce((sum, t) => sum + t.suggested_plays, 0);
  const marked = editions.explicit_plays + editions.clean_plays;
  return (
    <>
      <Lead testId="versions-lead">{leadOf(data)}</Lead>
      {data.types.length > 0 && (
        <Pair>
          {kinds ? (
            <BarChart
              title="Kinds of recordings"
              description={
                <>
                  A recording can be of several kinds, so this can add up to more than 100%. <ExplainButton term="version_types" label="Kinds of recordings" />
                </>
              }
              data={barsData(
                data.types.map((t) => ({ id: t.id, name: t.name, value: t.share.value, previous: data.comparison ? t.share.previous : undefined, detail: `${plural(t.plays, "play")} of ${plural(t.recordings, "recording")}`, drill: t.drill })),
                { unit: "percent", valueLabel: data.weight === "time" ? "Share of your listening time" : "Share of your plays", pointLabel: "Kind", previousLabel: data.comparison ? spanName(data.comparison.period) : undefined },
              )}
              orientation="horizontal"
              onSelect={(s) => s.drill && behind.drill(s.point.label, s.drill as Drill, "Kinds of recordings")}
              testId="versions-kinds"
            />
          ) : (
            <Quiet>It takes 20 plays of recordings whose kind is known to say how they are spread.</Quiet>
          )}
          <Part title="In numbers">
            <Facts
              label="Versions in numbers"
              items={[
                {
                  key: "covers",
                  label: "Covers",
                  value: <Opens label={`${plural(covers.plays, "play")} of covers: show them`} onOpen={covers.plays > 0 ? () => behind.drill("Covers", covers.drill) : null}>{plural(covers.plays, "play")}</Opens>, // prettier-ignore
                  note: covers.sentence ? said(covers.sentence) : undefined,
                },
                {
                  key: "nightcore",
                  label: "Nightcore",
                  value: <Opens label={`${plural(nightcore.plays, "play")} of nightcore: show them`} onOpen={nightcore.plays > 0 ? () => behind.drill("Nightcore", nightcore.drill) : null}>{plural(nightcore.plays, "play")}</Opens>, // prettier-ignore
                  note: nightcore.sentence ? said(nightcore.sentence) : undefined,
                },
                {
                  key: "explicit",
                  label: "Marked explicit",
                  value: <Opens label={`${plural(editions.explicit_plays, "play")} of recordings marked explicit: show them`} onOpen={editions.explicit_plays > 0 ? () => behind.drill("Marked explicit", editions.drill) : null}>{plural(editions.explicit_plays, "play")}</Opens>, // prettier-ignore
                  note: marked === 0 ? "No file or service says it of these recordings." : `${editions.explicit_share === null ? "Among the" : `${shareText(editions.explicit_share)} of the`} ${plural(marked, "play")} where a file or a service says whether it is.`,
                },
              ]}
            />
          </Part>
        </Pair>
      )}
      {drawable(data.over_time.series) && <OverTime data={data} />}
      <Works data={data} />
      {data.covers_over_originals.length > 0 && <CoversOver data={data} />}
      {data.missing_originals.total > 0 && <MissingOriginals data={data} />}
      {data.remixers.length > 0 && (
        <Part title="Remixers you played" testId="versions-remixers">
          <MusicList
            label="Remixers you played"
            pictures={false}
            rank={1}
            rows={data.remixers.map((r) => ({
              key: r.id,
              title: r.name ?? "Unknown",
              href: r.artist_id ? oneHref("artist", r.artist_id, behind.period) : null,
              detail: plural(r.recordings, "recording"),
              value: (
                <Opens label={`${plural(r.plays, "play")} of remixes by ${r.name ?? "them"}: show them`} onOpen={() => behind.drill(r.name ?? "Remixer", r.drill, "Remixers")}>
                  {plural(r.plays, "play")}
                </Opens>
              ),
            }))}
          />
        </Part>
      )}
      <Notes warnings={data.warnings} coverage={namedCoverage(data.coverage, ["version_types", "works"])}>
        {suggested > 0 ? `${plural(suggested, "play")} count for a kind Sonara suggested and nobody has confirmed or rejected yet.` : undefined}
      </Notes>
    </>
  );
}

function OverTime({ data }: { data: TasteVersions }) {
  const week = useInsightsStatus().data?.week_starts;
  // Originals are nearly everything for most people; the others couldn't be told apart beside them.
  const others = data.over_time.series.filter((s) => !PLAIN.has(s.id) && s.values.some((v) => v));
  const { grain, steps } = data.over_time;
  if (!drawable(others)) return null;
  return (
    <LineChart
      data={linesData({ grain, steps, lines: others.slice(0, 6), unit: "percent", valueLabel: "Share of your plays", seriesLabel: "Kind" })}
      title="Other versions over time"
      description={`Share of your plays per ${grain}, without originals. A gap is a ${grain} with fewer than 20 plays.`}
      height={260}
      weekStarts={week}
      testId="versions-over-time"
    />
  );
}

function versionRow(v: PlayedVersion, most: boolean, names: ReadonlyMap<string, string>) {
  return [v.artist && <bdi key="a">{v.artist}</bdi>, v.types.map((t) => names.get(t) ?? t.replace(/_/g, " ")).join(", "), most && "played most"].filter(Boolean);
}

function joined(parts: readonly ReactNode[]) {
  return parts.map((p, i) => (
    <span key={i}>
      {i > 0 && ", "}
      {p}
    </span>
  ));
}

function Works({ data }: { data: TasteVersions }) {
  const behind = useBehind();
  const players = usePlayFromHere();
  const names = new Map(data.types.map((t) => [t.id, t.name]));
  const { items, total } = data.works;
  if (total === 0) return null;
  return (
    <Part
      title="Songs you play in several recordings"
      description={total > items.length ? `The ${items.length} you play most, of ${total}.` : undefined} term="work_versions"
      testId="versions-works"
    >
      <div className="@container min-w-0">
        <ul className="grid min-w-0 gap-4 @2xl:grid-cols-2" aria-label="Songs you play in several recordings">
          {items.map((w) => {
            const library = libraryHref("work", w.work_id);
            return (
              <li key={w.work_id} className="grid min-w-0 content-start gap-2 rounded-2xl border bg-card p-4">
                <div className="flex min-w-0 flex-wrap items-baseline justify-between gap-x-4">
                  <h4 className="min-w-0 text-sm font-semibold break-words" dir="auto">
                    {library ? <TextLink href={library}>{w.title ?? "Unknown song"}</TextLink> : (w.title ?? "Unknown song")}
                  </h4>
                  <span className="text-sm text-muted-foreground tabular-nums">
                    <Opens label={`${plural(w.plays, "play")} of ${w.title ?? "this song"}: show them`} onOpen={() => behind.drill(w.title ?? "This song", w.drill, "Versions")}>
                      {plural(w.plays, "play")}
                    </Opens>
                    , {formatListening(w.listened_ms)}
                  </span>
                </div>
                <ul className="grid gap-2" aria-label={`Recordings of ${w.title ?? "this song"}`}>
                  {w.versions.map((v) => (
                    <li key={v.track_id} className="flex min-w-0 items-baseline justify-between gap-4 text-sm">
                      <span className="min-w-0 break-words">
                        <TextLink href={oneHref("track", v.track_id, behind.period)}>
                          <bdi>{v.title ?? "Unknown recording"}</bdi>
                        </TextLink>
                        <span className="block text-xs text-muted-foreground">{joined(versionRow(v, v.track_id === w.most_played, names))}</span>
                      </span>
                      <span className="shrink-0 text-muted-foreground tabular-nums">{plural(v.plays, "play")}</span>
                    </li>
                  ))}
                </ul>
                {w.recordings > w.versions.length && <p className="text-xs text-muted-foreground">And {plural(w.recordings - w.versions.length, "more recording")}.</p>}
                <div>
                  <Button variant="outline" size="xs" disabled={players.busy !== null} aria-label={`Play the recordings of ${w.title ?? "this song"}`} onClick={() => void players.tracks(w.versions.map((v) => v.track_id))}>
                    Play them
                  </Button>
                </div>
              </li>
            );
          })}
        </ul>
      </div>
    </Part>
  );
}

function CoversOver({ data }: { data: TasteVersions }) {
  const players = usePlayFromHere();
  const behind = useBehind();
  return (
    <Part title="Covers you play more than the original" term="cover_over_original" testId="versions-covers">
      <MusicList
        label="Covers you play more than the original"
        busy={players.busy}
        rows={data.covers_over_originals.map((c) => ({
          key: c.cover.track_id,
          title: c.cover.title ?? c.title ?? "Unknown recording",
          image: c.cover.image,
          href: oneHref("track", c.cover.track_id, behind.period),
          note: said(c.sentence),
          value: (
            <TextLink href={oneHref("track", c.original.track_id, behind.period)} label={`The original: ${c.original.title ?? c.title ?? "unknown"}`}>
              Original
            </TextLink>
          ),
          onPlay: () => void players.tracks([c.cover.track_id], c.cover.track_id),
        }))}
      />
    </Part>
  );
}

/** What Sonara offers for an original that isn't there. Most of it needs a recording that was found. */
function MissingOriginals({ data }: { data: TasteVersions }) {
  const client = useQueryClient();
  const behind = useBehind();
  const { items, total, actions, drill } = data.missing_originals;
  const act = useMutation({
    mutationFn: ({ id, action }: { id: string; action: MissingOriginalAction }) => discoveryApi.missingOriginalsAction([id], action),
    onSuccess: (out, v) => {
      toast[out.items.some((r) => !r.ok) ? "warning" : "success"](bulkResultText(v.action, out.items));
      void client.invalidateQueries({ queryKey: ["missing-originals"] });
      void client.invalidateQueries({ queryKey: ["me", "wishlist"] });
      void client.invalidateQueries({ queryKey: playedKeys.taste });
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t do that.")),
  });
  return (
    <Part
      title="Originals that aren’t in the library"
      description={`${plural(total, "version")} you played ${total === 1 ? "has" : "have"} an original this library doesn’t have.`}
      actions={
        <>
          {drill && (
            <Button variant="outline" size="sm" onClick={() => behind.drill("Versions without their original", drill)}>
              What you played
            </Button>
          )}
          <Button asChild variant="outline" size="sm">
            <Link href="/library/missing-originals">All missing originals</Link>
          </Button>
        </>
      }
      testId="versions-missing"
    >
      <ul className="min-w-0 rounded-2xl border bg-card px-4" aria-label="Originals that aren’t in the library">
        {items.map((i) => {
          const status = MISSING_STATUS[i.status as MissingOriginalStatus];
          const name = i.original_title ?? i.title ?? "Unknown song";
          const offered = i.status === "candidate" ? actions.filter((a): a is MissingOriginalAction => a in ACTION_LABELS) : [];
          return (
            <li key={i.track_id} className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-2 border-b py-3 last:border-b-0" data-testid="missing-original">
              <div className="grid min-w-0 flex-1 basis-56 gap-0.5 text-sm">
                <span className="font-medium break-words">
                  <bdi>{name}</bdi>
                  {i.original_artist && (
                    <>
                      {" by "}
                      <bdi>{i.original_artist}</bdi>
                    </>
                  )}
                </span>
                <span className="text-xs break-words text-muted-foreground">
                  You played{" "}
                  <TextLink href={oneHref("track", i.track_id, behind.period)}>
                    <bdi>{i.title ?? "a version"}</bdi>
                  </TextLink>{" "}
                  {plural(i.plays, "time")}. {status?.label}.
                </span>
              </div>
              {offered.length > 0 && (
                <span className="flex flex-wrap gap-1">
                  {offered.map((a) => (
                    <Button key={a} size="sm" variant={a === "acquire" ? "outline" : "ghost"} disabled={act.isPending} aria-label={`${ACTION_LABELS[a]}: ${name}`} onClick={() => act.mutate({ id: i.track_id, action: a })}>
                      {ACTION_LABELS[a]}
                    </Button>
                  ))}
                </span>
              )}
            </li>
          );
        })}
      </ul>
    </Part>
  );
}

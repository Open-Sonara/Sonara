"use client";

/**
 * Sonara Blend (Phase 42), W3: `/blends/[id]/compatibility`. The Blend's score with its lowest and highest pair, each
 * category with what it rests on, the pairs this person may see, who isn't in the score (only ever said about yourself)
 * and that it's about music; then the analysis: what the tastes have in common, where they differ and what connects
 * them, with Play and Save wherever there are tracks. Names are as the server gives them for the person asking.
 */
import { useQuery } from "@tanstack/react-query";
import { Info, Users } from "lucide-react";
import Link from "next/link";
import { BlendItemActions } from "@/components/blend/shared/item-actions";
import { BlendTrackList } from "@/components/blend/shared/blend-track-list";
import { Bars, type BarRow } from "@/components/blend/shared/bars";
import { People, Person } from "@/components/blend/shared/person";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { retryBlends } from "@/lib/blend/api";
import {
  ABOUT_MUSIC,
  type Analysis,
  ANALYSIS_SECTIONS,
  type AnalysisBridge,
  type AnalysisContrast,
  type AnalysisDiscovery,
  analysisEmpty,
  type AnalysisKnown,
  type AnalysisSections,
  type AnalysisTrack,
  type AnalysisValue,
  type AnalysisVersions,
  basisWords,
  type Compatibility,
  compatibilityApi,
  compatibilityKeys,
  type CompatibilityCategory,
  type CompatibilityPair,
  coverageText,
  moreHidden,
  pairName,
  scoreText,
  whoText,
  type Who,
} from "@/lib/blend/compatibility";
import { dayText } from "@/lib/blend/history";
import { hiddenText } from "@/lib/blend/items";
import { blendHref, blendPageBuilt } from "@/lib/blend/nav";
import { saveItemsAsPlaylist } from "@/lib/blend/notifications";
import { percent } from "@/lib/blend/taste";
import type { BlendDetail, BlendItem } from "@/lib/blend/types";
import { Loading, QueryProblem, Section } from "../insights/states";

const waitingFor = (data: { updating?: boolean; waiting?: boolean; reason?: { code: string } | null } | undefined) =>
  Boolean(data && (data.updating || data.waiting || data.reason?.code === "waiting"));

export function CompatibilityPage({ blend }: { blend: BlendDetail }) {
  const score = useQuery({
    queryKey: compatibilityKeys.score(blend.id),
    queryFn: () => compatibilityApi.get(blend.id),
    retry: retryBlends,
    // a finished comparison refreshes it by event; look again now and then in case none comes
    refetchInterval: (q) => (waitingFor(q.state.data) ? 15_000 : false),
  });
  return (
    <div className="grid min-w-0 gap-8" data-testid="blend-compatibility">
      <div className="grid gap-1">
        <h2 className="text-xl font-semibold tracking-tight">Musical compatibility</h2>
        <p className="max-w-3xl text-sm text-pretty text-muted-foreground" data-testid="compatibility-about">
          {ABOUT_MUSIC}
        </p>
      </div>
      {score.isPending ? (
        <Loading label="Loading musical compatibility" />
      ) : score.isError ? (
        <QueryProblem error={score.error} what="musical compatibility" onRetry={() => void score.refetch()} />
      ) : (
        <Score blend={blend} data={score.data} />
      )}
      <AnalysisView blend={blend} />
    </div>
  );
}

// --- the score ---------------------------------------------------------------------------------------------------

function categoryRows(categories: readonly CompatibilityCategory[]): BarRow[] {
  return categories.map((c) => ({
    id: c.id,
    label: c.label,
    value: c.score,
    reason: c.reason?.message,
    detail: [c.score !== null ? basisWords(c.basis) : null, `counts for ${percent(c.weight)} of the score`].filter(Boolean).join(" · ").replace(/^./, (x) => x.toUpperCase()),
  }));
}

function Score({ blend, data }: { blend: BlendDetail; data: Compatibility }) {
  const coverage = coverageText(data);
  const privacyLink = blendPageBuilt("privacy") && blend.role !== "viewer";
  return (
    <div className="grid min-w-0 gap-6">
      <section aria-labelledby="compatibility-score" className="grid min-w-0 gap-3 rounded-2xl border bg-card p-5" data-testid="compatibility-score">
        <h3 id="compatibility-score" className="text-base font-semibold">
          This Blend
        </h3>
        {data.score !== null ? (
          <div className="flex flex-wrap items-end gap-x-6 gap-y-2">
            <p className="flex items-baseline gap-2">
              <span className="text-5xl font-semibold tracking-tight tabular-nums" aria-hidden>
                {Math.round(data.score)}
              </span>
              <span className="text-sm text-muted-foreground" aria-hidden>
                of 100
              </span>
              <span className="sr-only">{scoreText(data.score)}</span>
            </p>
            {data.lowest !== null && data.highest !== null && data.lowest !== data.highest && (
              <p className="text-sm text-muted-foreground" data-testid="compatibility-range">
                Pairs go from {Math.round(data.lowest)} to {Math.round(data.highest)}.
              </p>
            )}
          </div>
        ) : (
          <p className="text-sm" data-testid="compatibility-no-score">
            {data.reason?.message ?? "There isn’t a score yet."}
          </p>
        )}
        <div className="grid gap-1 text-sm text-muted-foreground">
          {data.day && <p>As of {dayText(data.day)}.{data.note ? ` ${data.note}.` : ""}</p>}
          {coverage && <p data-testid="compatibility-coverage">{coverage}</p>}
          {data.updating && (
            <p role="status" className="font-medium text-foreground">
              A new comparison is on its way.
            </p>
          )}
        </div>
        {!data.you_allow && blend.role !== "viewer" && (
          <Alert data-testid="compatibility-you-off">
            <Info aria-hidden />
            <AlertTitle>You’re not in it</AlertTitle>
            <AlertDescription>
              <p>You turned musical compatibility off in this Blend, so your music isn’t compared with anyone’s.</p>
              {privacyLink && (
                <Button asChild variant="link" className="h-auto p-0">
                  <Link href={blendHref(blend.id, "/privacy")}>Change it in My privacy</Link>
                </Button>
              )}
            </AlertDescription>
          </Alert>
        )}
      </section>
      {data.categories.length > 0 && (
        <Section id="compatibility-categories" title="By category" description="What each number rests on is under it. A category without enough to go by isn’t counted." testId="compatibility-categories">
          <Bars rows={categoryRows(data.categories)} label="Musical compatibility by category" valueHeader="Score" />
        </Section>
      )}
      <Pairs data={data} />
    </div>
  );
}

function Pairs({ data }: { data: Compatibility }) {
  if (data.pairs.length === 0 && data.unlisted_pairs === 0) return null;
  return (
    <Section id="compatibility-pairs" title="Pairs" description="Two people at a time. Only pairs where you may see both names are listed." testId="compatibility-pairs">
      {data.pairs.length > 0 && (
        <ul className="grid min-w-0 gap-3" aria-label="Pairs">
          {data.pairs.map((pair, index) => (
            // the position, never an id
            <PairRow key={index} pair={pair} />
          ))}
        </ul>
      )}
      {data.unlisted_pairs > 0 && (
        <p className="text-sm text-muted-foreground" data-testid="compatibility-unlisted">
          {data.unlisted_pairs === 1 ? "1 more pair is" : `${data.unlisted_pairs.toLocaleString("en-US")} more pairs are`} in the score but not listed, because someone in it isn’t named to you.
        </p>
      )}
    </Section>
  );
}

function PairRow({ pair }: { pair: CompatibilityPair }) {
  const name = pairName(pair);
  const shared = pair.categories.filter((c) => c.shared && c.shared.items.length > 0);
  return (
    <li className="grid min-w-0 gap-2 rounded-xl border p-4" data-testid="compatibility-pair">
      <div className="flex min-w-0 flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
          {pair.people.map((p, i) => (
            <Person key={i} person={p} />
          ))}
        </div>
        {pair.score !== null ? (
          <p className="text-sm">
            <span className="text-2xl font-semibold tabular-nums">{Math.round(pair.score)}</span> <span className="text-muted-foreground">of 100</span>
          </p>
        ) : (
          <ToneBadge tone="neutral">No score</ToneBadge>
        )}
      </div>
      {pair.score === null && pair.reason && <p className="text-sm text-muted-foreground">{pair.reason.message}</p>}
      {pair.note && <p className="text-xs text-muted-foreground">{pair.note}</p>}
      {pair.categories.length > 0 && (
        <details className="group min-w-0">
          <summary className="w-fit cursor-pointer rounded-sm py-1 text-sm font-medium outline-none focus-visible:ring-2 focus-visible:ring-ring">
            By category, and what {name} share
          </summary>
          <div className="grid min-w-0 gap-4 pt-3">
            <Bars rows={categoryRows(pair.categories)} label={`Musical compatibility of ${name} by category`} valueHeader="Score" />
            {shared.length > 0 && (
              <dl className="grid gap-2 text-sm">
                {shared.map((c) => (
                  <div key={c.id} className="grid gap-0.5">
                    <dt className="font-medium">{c.label}</dt>
                    <dd className="text-muted-foreground">
                      {c.shared!.items.map((s) => (s.artist ? `${s.name} (${s.artist})` : s.name)).join(", ")}
                      {c.shared!.hidden > 0 ? `. ${moreHidden(c.shared!.hidden)}` : ""}
                    </dd>
                  </div>
                ))}
              </dl>
            )}
          </div>
        </details>
      )}
    </li>
  );
}

// --- the analysis --------------------------------------------------------------------------------------------------

function AnalysisView({ blend }: { blend: BlendDetail }) {
  const query = useQuery({
    queryKey: compatibilityKeys.analysis(blend.id),
    queryFn: () => compatibilityApi.analysis(blend.id),
    retry: retryBlends,
    refetchInterval: (q) => (waitingFor(q.state.data) ? 15_000 : false),
  });
  return (
    <section aria-labelledby="compatibility-analysis" className="grid min-w-0 gap-6" data-testid="compatibility-analysis">
      <div className="grid gap-1 border-t pt-6">
        <h2 id="compatibility-analysis" className="text-xl font-semibold tracking-tight">
          What your tastes have in common
        </h2>
        <p className="max-w-3xl text-sm text-pretty text-muted-foreground">Only from people who allow it. Each list says who, as far as they show their name.</p>
      </div>
      {query.isPending ? (
        <Loading label="Loading what your tastes have in common" />
      ) : query.isError ? (
        <QueryProblem error={query.error} what="what your tastes have in common" onRetry={() => void query.refetch()} />
      ) : (
        <AnalysisBody blend={blend} analysis={query.data} />
      )}
    </section>
  );
}

function AnalysisBody({ blend, analysis }: { blend: BlendDetail; analysis: Analysis }) {
  const waiting = analysis.waiting || analysis.reason?.code === "waiting";
  if (analysisEmpty(analysis)) {
    return (
      <EmptyState
        icon={Users}
        title={waiting ? "Still comparing" : "Nothing to show yet"}
        description={analysis.reason?.message ?? "There isn’t enough of everyone’s music yet to find what it has in common."}
      />
    );
  }
  return (
    <div className="grid min-w-0 gap-8">
      <div className="grid gap-1 text-sm text-muted-foreground">
        {analysis.counted !== null && (
          <p data-testid="analysis-counted">
            From the taste of {analysis.counted.toLocaleString("en-US")} of {analysis.participants.toLocaleString("en-US")} participants.
          </p>
        )}
        {waiting && <p role="status">Someone’s taste is still being read. This updates when it’s done.</p>}
        {analysis.reason && !waiting && <p>{analysis.reason.message}</p>}
      </div>
      {ANALYSIS_SECTIONS.map((s) => {
        const section = analysis.sections[s.id];
        if (!section || section.items.length === 0) return null;
        return (
          <Section key={s.id} id={`analysis-${s.id}`} title={s.title} description={s.description} testId={`analysis-${s.id}`}>
            <AnalysisPart blend={blend} id={s.id} items={section.items} title={s.title} />
            {section.hidden > 0 && <p className="text-xs text-muted-foreground">{TRACK_SECTIONS.has(s.id) ? hiddenText(section.hidden) : moreHidden(section.hidden)}</p>}
          </Section>
        );
      })}
    </div>
  );
}

/** Sections that list tracks (the others list names). */
const TRACK_SECTIONS = new Set<keyof AnalysisSections>(["tracks", "versions", "known", "discoveries", "bridges"]);

function AnalysisPart({ blend, id, items, title }: { blend: BlendDetail; id: keyof AnalysisSections; items: readonly unknown[]; title: string }) {
  switch (id) {
    case "tracks":
      return <SharedTracks blend={blend} rows={items as AnalysisTrack[]} title={title} />;
    case "artists":
    case "genres":
    case "subgenres":
    case "albums":
      return <SharedValues rows={items as (AnalysisValue & { artist?: string | null })[]} label={title} />;
    case "versions":
      return <VersionGroups blend={blend} rows={items as AnalysisVersions[]} />;
    case "known":
      return <KnownToOne blend={blend} rows={items as AnalysisKnown[]} title={title} />;
    case "discoveries":
      return <Discoveries blend={blend} rows={items as AnalysisDiscovery[]} title={title} />;
    case "bridges":
      return <Bridges blend={blend} rows={items as AnalysisBridge[]} />;
    case "contrasts":
      return <Contrasts rows={items as AnalysisContrast[]} />;
  }
}

/** Play, Shuffle, the menu and "Save as playlist" for a list of tracks. */
function TrackActions({ blend, items, label }: { blend: BlendDetail; items: readonly BlendItem[]; label: string }) {
  if (items.length === 0) return null;
  return <BlendItemActions items={items} blendId={blend.id} label={label} playlistName={`${blend.name}: ${label}`} onSave={(name) => saveItemsAsPlaylist(name, items)} />;
}

function WhoLine({ who, prefix }: { who: Who; prefix?: string }) {
  const text = whoText(who);
  if (!text) return null;
  return (
    <span className="inline-flex min-w-0 flex-wrap items-center gap-x-1.5">
      {prefix && <span className="text-muted-foreground">{prefix}</span>}
      <People people={who.people} others={who.others} max={4} hideNames label={text} size="sm" />
      <span>{text}</span>
    </span>
  );
}

function SharedTracks({ blend, rows, title }: { blend: BlendDetail; rows: readonly AnalysisTrack[]; title: string }) {
  const items = rows.map((r) => r.item);
  const byItem = new Map(rows.map((r) => [r.item, r]));
  return (
    <div className="grid min-w-0 gap-3">
      <TrackActions blend={blend} items={items} label={title} />
      <BlendTrackList
        items={items}
        label={title}
        blendId={blend.id}
        markNew={false}
        reason={(item) => {
          const row = byItem.get(item);
          return row ? (row.everyone ? "Everyone in it enjoys this" : whoText(row)) : null;
        }}
      />
    </div>
  );
}

function SharedValues({ rows, label }: { rows: readonly (AnalysisValue & { artist?: string | null })[]; label: string }) {
  return (
    <ul aria-label={label} className="grid min-w-0 gap-2 sm:grid-cols-2">
      {rows.map((row, i) => (
        <li key={`${row.id}:${i}`} className="grid min-w-0 gap-1 rounded-xl border px-3 py-2">
          <span className="flex min-w-0 flex-wrap items-center gap-2 text-sm font-medium">
            <span className="min-w-0 break-words">{row.name}</span>
            {row.artist && <span className="font-normal text-muted-foreground">{row.artist}</span>}
            {row.everyone && <ToneBadge tone="good">Everyone</ToneBadge>}
          </span>
          <span className="text-xs">
            <WhoLine who={row} />
          </span>
        </li>
      ))}
    </ul>
  );
}

function VersionGroups({ blend, rows }: { blend: BlendDetail; rows: readonly AnalysisVersions[] }) {
  return (
    <ul className="grid min-w-0 gap-4" aria-label="Songs with different preferred recordings">
      {rows.map((group, i) => {
        const items = group.versions.map((v) => v.item);
        const byItem = new Map(group.versions.map((v) => [v.item, v]));
        const first = group.versions[0]?.item;
        const song = first?.track?.title ?? first?.reference?.title ?? "A song";
        return (
          <li key={i} className="grid min-w-0 gap-2 rounded-xl border p-3" data-testid="analysis-version-group">
            <h3 className="text-sm font-semibold break-words">{song}</h3>
            <BlendTrackList
              items={items}
              label={`Recordings of ${song}`}
              blendId={blend.id}
              markNew={false}
              selectable={false}
              reason={(item) => {
                const v = byItem.get(item);
                if (!v) return null;
                const types = v.types.map((t) => t.name).join(", ");
                const who = whoText(v);
                return [types, who && `preferred by ${who.charAt(0).toLowerCase()}${who.slice(1)}`].filter(Boolean).join(" · ");
              }}
            />
          </li>
        );
      })}
    </ul>
  );
}

function KnownToOne({ blend, rows, title }: { blend: BlendDetail; rows: readonly AnalysisKnown[]; title: string }) {
  const items = rows.map((r) => r.item);
  const byItem = new Map(rows.map((r) => [r.item, r]));
  return (
    <div className="grid min-w-0 gap-3">
      <TrackActions blend={blend} items={items} label={title} />
      <BlendTrackList
        items={items}
        label={title}
        blendId={blend.id}
        markNew={false}
        reason={(item) => {
          const row = byItem.get(item);
          if (!row) return null;
          const known = whoText(row);
          const fresh = whoText(row.new_to);
          return [known && `Known to ${known.charAt(0).toLowerCase()}${known.slice(1)}`, fresh && `new to ${fresh.charAt(0).toLowerCase()}${fresh.slice(1)}`].filter(Boolean).join("; ");
        }}
      />
    </div>
  );
}

function Discoveries({ blend, rows, title }: { blend: BlendDetail; rows: readonly AnalysisDiscovery[]; title: string }) {
  const items = rows.map((r) => r.item);
  const byItem = new Map(rows.map((r) => [r.item, r]));
  return (
    <div className="grid min-w-0 gap-3">
      <TrackActions blend={blend} items={items} label={title} />
      <BlendTrackList
        items={items}
        label={title}
        blendId={blend.id}
        markNew={false}
        reason={(item) => {
          const row = byItem.get(item);
          if (!row) return null;
          const forWhom = whoText(row.for);
          const fits = [...row.fits.artists, ...row.fits.genres, ...row.fits.moods].map((f) => f.name).slice(0, 4);
          const from = whoText(row);
          return [
            forWhom && `For ${forWhom.charAt(0).toLowerCase()}${forWhom.slice(1)}`,
            fits.length > 0 && `fits ${fits.join(", ")}`,
            from && `from ${from.charAt(0).toLowerCase()}${from.slice(1)}`,
          ]
            .filter(Boolean)
            .join(" · ");
        }}
      />
    </div>
  );
}

function sideText(side: AnalysisBridge["sides"][number]): string {
  const who = whoText(side);
  const what = side.genre?.name ?? side.artist?.name ?? null;
  return [who, what && `(${what})`].filter(Boolean).join(" ");
}

function Bridges({ blend, rows }: { blend: BlendDetail; rows: readonly AnalysisBridge[] }) {
  return (
    <ul className="grid min-w-0 gap-4" aria-label="What connects your tastes">
      {rows.map((bridge, i) => (
        <li key={i} className="grid min-w-0 gap-2 rounded-xl border p-4" data-testid="analysis-bridge">
          <p className="text-sm font-medium text-pretty">{bridge.text}</p>
          {bridge.sides.length > 0 && (
            <p className="text-sm text-muted-foreground" data-testid="analysis-bridge-sides">
              Between {bridge.sides.map(sideText).filter(Boolean).join(" and ")}
            </p>
          )}
          {bridge.moods.length > 0 && <p className="text-xs text-muted-foreground">Moods: {bridge.moods.map((m) => m.name).join(", ")}</p>}
          {bridge.tracks.length > 0 && (
            <>
              <TrackActions blend={blend} items={bridge.tracks} label={bridge.about?.name ? `Bridge: ${bridge.about.name}` : "Bridge"} />
              <BlendTrackList items={bridge.tracks} label={bridge.about?.name ? `Tracks of ${bridge.about.name}` : "Tracks of this bridge"} blendId={blend.id} markNew={false} selectable={false} />
            </>
          )}
        </li>
      ))}
    </ul>
  );
}

function Contrasts({ rows }: { rows: readonly AnalysisContrast[] }) {
  return (
    <ul className="grid min-w-0 gap-2" aria-label="Where your music differs">
      {rows.map((c, i) => (
        <li key={i} className="grid min-w-0 gap-1 rounded-xl border px-3 py-2 text-sm" data-testid="analysis-contrast">
          <span className="font-medium text-pretty">{c.text}</span>
          <span className="flex flex-wrap gap-x-4 gap-y-1 text-xs">
            <WhoLine who={c.more} prefix="More:" />
            <WhoLine who={c.less} prefix="Less:" />
          </span>
        </li>
      ))}
    </ul>
  );
}

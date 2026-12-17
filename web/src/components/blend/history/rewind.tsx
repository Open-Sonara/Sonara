"use client";

/**
 * Sonara Blend (Phase 42), W3: Blend Rewind. `/blends/[id]/history/rewind` lists every month and year the Blend has
 * been around and all time; `/history/rewind/[kind]/[period]` shows one, made on first opening. Listening time, variety,
 * top track and top artist are Rewind's own cards (`components/rewind/cards`); the top genre and the seven `blend_`
 * cards are this Blend's. Every recap says how many participants are in it.
 */
import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, CalendarRange } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { JobStatus } from "@/components/blend/shared/job-status";
import { Person } from "@/components/blend/shared/person";
import { SlideContent } from "@/components/rewind/cards";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import type { RewindCard, RewindTrackSnap } from "@/lib/api/types";
import { retryBlends } from "@/lib/blend/api";
import { type BlendRecap, type BlendRecapCard, changeWords, countedText, dayText, historyApi, historyKeys, jobRunning, type RecapListItem, recapPath } from "@/lib/blend/history";
import { blendHref } from "@/lib/blend/nav";
import { percent } from "@/lib/blend/taste";
import type { BlendDetail } from "@/lib/blend/types";
import { formatListening } from "@/lib/stats/stats";
import { formatDateTime } from "@/lib/utils/format";
import { Loading, QueryProblem, Section } from "../insights/states";

const n = (value: number) => value.toLocaleString("en-US");

const KIND_TITLES: Record<RecapListItem["kind"], string> = { month: "Months", year: "Years", lifetime: "All time" };

export function RewindList({ blend }: { blend: BlendDetail }) {
  const query = useQuery({ queryKey: historyKeys.recaps(blend.id), queryFn: () => historyApi.recaps(blend.id), retry: retryBlends });
  if (query.isPending) return <Loading label="Loading Blend Rewind" />;
  if (query.isError) return <QueryProblem error={query.error} what="Blend Rewind" onRetry={() => void query.refetch()} />;
  const items = query.data.items;
  if (items.length === 0) {
    return <EmptyState icon={CalendarRange} title="No Blend Rewind yet" description="Each month and year of this Blend gets one, with what you listened to together." />;
  }
  return (
    <div className="grid min-w-0 gap-8" data-testid="blend-rewind-list">
      <p className="max-w-3xl text-sm text-muted-foreground">What you listened to together in this Blend, by month and year. One is made the first time someone opens it.</p>
      {(["month", "year", "lifetime"] as const).map((kind) => {
        const rows = items.filter((r) => r.kind === kind);
        if (rows.length === 0) return null;
        return (
          <Section key={kind} id={`rewind-${kind}`} title={KIND_TITLES[kind]}>
            <ul className="grid min-w-0 gap-2 sm:grid-cols-2 lg:grid-cols-3">
              {rows.map((r) => (
                <li key={`${r.kind}:${r.period_key}`}>
                  <Link
                    href={recapPath(blend.id, r.kind, r.period_key)}
                    className="grid min-h-16 gap-0.5 rounded-xl border px-3 py-2 outline-none transition-colors hover:bg-accent/60 focus-visible:ring-2 focus-visible:ring-ring"
                    data-testid="blend-rewind-link"
                  >
                    <span className="flex flex-wrap items-center gap-2 text-sm font-medium">
                      {r.label}
                      {!r.finished && <ToneBadge tone="neutral">So far</ToneBadge>}
                    </span>
                    <span className="text-xs text-muted-foreground">
                      {r.generated_at ? `${n(r.plays)} ${r.plays === 1 ? "play" : "plays"} · ${formatListening(r.listened_ms)}` : "Made when you open it"}
                    </span>
                  </Link>
                </li>
              ))}
            </ul>
          </Section>
        );
      })}
    </div>
  );
}

export function RecapView({ blend, kind, period }: { blend: BlendDetail; kind: string; period: string }) {
  const query = useQuery({
    queryKey: historyKeys.recap(blend.id, kind, period),
    queryFn: () => historyApi.recap(blend.id, kind, period),
    retry: retryBlends,
    // while it's made: look again (an event refreshes it too)
    refetchInterval: (q) => (q.state.data && !q.state.data.recap && jobRunning(q.state.data.job) ? 3000 : false),
  });
  const back = (
    <Button asChild variant="ghost" size="sm" className="justify-self-start">
      <Link href={blendHref(blend.id, "/history/rewind")}>
        <ArrowLeft aria-hidden /> All of Blend Rewind
      </Link>
    </Button>
  );
  if (query.isPending) return <Loading label="Loading this Blend Rewind" />;
  if (query.isError) return <QueryProblem error={query.error} what="this Blend Rewind" onRetry={() => void query.refetch()} action={back} />;
  const { recap, job } = query.data;
  return (
    <div className="grid min-w-0 gap-6" data-testid="blend-recap">
      {back}
      {!recap && job ? (
        <JobStatus job={job} label="Making this Blend Rewind" onRetry={() => void query.refetch()} showFinished />
      ) : !recap ? (
        <EmptyState
          icon={CalendarRange}
          title="This Blend Rewind isn’t there"
          description="It couldn’t be made just now."
          action={
            <Button variant="outline" size="sm" onClick={() => void query.refetch()}>
              Try again
            </Button>
          }
        />
      ) : (
        <Recap recap={recap} />
      )}
    </div>
  );
}

function Recap({ recap }: { recap: BlendRecap }) {
  const p = recap.period;
  return (
    <article aria-labelledby="blend-recap-title" className="grid min-w-0 gap-6">
      <header className="grid gap-1">
        <h2 id="blend-recap-title" className="text-2xl font-semibold tracking-tight">
          {p.label}
        </h2>
        <p className="text-sm text-muted-foreground">
          {recap.kind !== "lifetime" && `${dayText(p.first_day)} to ${dayText(p.last_day)}. `}
          <span data-testid="blend-recap-counted">{countedText(recap.counted)}.</span>
          {!recap.finalized && " It isn’t over yet, so this can still change."}
        </p>
        <p className="text-xs text-muted-foreground">Made {formatDateTime(recap.generated_at)}. {recap.note}</p>
      </header>
      {!recap.available || recap.cards.length === 0 ? (
        <EmptyState icon={CalendarRange} title="Not enough for a Blend Rewind" description={recap.reason ?? "There wasn’t enough listening together in this time."} />
      ) : (
        <ul className="grid min-w-0 gap-4 md:grid-cols-2" aria-label={`Blend Rewind: ${p.label}`}>
          {recap.cards.map((card, i) => (
            <li key={`${card.type}:${i}`} className="min-w-0 rounded-2xl border bg-card p-5" data-testid="blend-recap-card" data-card={card.type}>
              <RecapCard card={card} kind={recap.kind} headingId={`blend-recap-card-${i}`} />
            </li>
          ))}
        </ul>
      )}
      {recap.hidden > 0 && <p className="text-xs text-muted-foreground">{recap.hidden === 1 ? "1 card is" : `${n(recap.hidden)} cards are`} left out because of what people share.</p>}
    </article>
  );
}

const REWIND_TYPES = new Set(["listening_time", "variety", "top_track", "top_artist"]);

export const BLEND_CARD_TITLES: Record<string, string> = {
  top_genre: "Top genre",
  blend_shared_tracks: "Tracks you played together",
  blend_discoveries: "Discoveries",
  blend_unexpected: "Unexpected favorites",
  blend_genres_together: "Genres together",
  blend_compatibility: "Musical compatibility",
  blend_contributions: "What each person brought",
  blend_forgotten: "Favorites nobody played lately",
};

function RecapCard({ card, kind, headingId }: { card: BlendRecapCard; kind: BlendRecap["kind"]; headingId: string }) {
  if (REWIND_TYPES.has(card.type)) {
    // Rewind's own card: the numbers are the Blend's, the words are neutral
    return <SlideContent slide={{ kind: "card", card: card as unknown as RewindCard }} report={{ kind }} headingId={headingId} />;
  }
  return (
    <div className="grid min-w-0 content-start gap-4">
      <h2 id={headingId} className="text-sm font-semibold tracking-[0.08em] text-brand-text uppercase">
        {BLEND_CARD_TITLES[card.type] ?? card.type}
      </h2>
      <BlendCardBody card={card} />
    </div>
  );
}

function trackLine(track: RewindTrackSnap): string {
  return track.artists.length > 0 ? `${track.title} · ${track.artists.join(", ")}` : track.title;
}

function Rows({ rows, label }: { rows: { key: string; main: ReactNode; detail: ReactNode }[]; label: string }) {
  return (
    <ol aria-label={label} className="grid min-w-0 gap-2">
      {rows.map((r, i) => (
        <li key={r.key} className="grid min-w-0 grid-cols-[1.5rem_1fr] gap-2 text-sm">
          <span className="text-right text-muted-foreground tabular-nums">{i + 1}</span>
          <span className="min-w-0">
            <span className="block break-words">{r.main}</span>
            <span className="block text-xs text-muted-foreground">{r.detail}</span>
          </span>
        </li>
      ))}
    </ol>
  );
}

function BlendCardBody({ card }: { card: BlendRecapCard }) {
  switch (card.type) {
    case "top_genre":
      return (
        <>
          <p className="text-4xl font-semibold leading-none tracking-tight break-words">{card.genre}</p>
          <p className="text-base">{percent(card.share)} of the plays in this Blend.</p>
          {card.others.length > 0 && <p className="text-sm text-muted-foreground">Then {card.others.map((o) => `${o.genre} (${percent(o.share)})`).join(", ")}.</p>}
        </>
      );
    case "blend_shared_tracks":
      return (
        <Rows
          label="Tracks you played together"
          rows={card.tracks.map((t, i) => ({ key: `${t.track.id}:${i}`, main: trackLine(t.track), detail: `${n(t.plays)} plays by ${n(t.listeners)} people` }))}
        />
      );
    case "blend_discoveries":
      return (
        <Rows
          label="Discoveries"
          rows={card.tracks.map((t, i) => ({
            key: `${t.track.id}:${i}`,
            main: trackLine(t.track),
            detail: [t.likes > 0 && `${n(t.likes)} ${t.likes === 1 ? "like" : "likes"}`, `${n(t.plays)} plays by ${n(t.listeners)} ${t.listeners === 1 ? "person" : "people"}`].filter(Boolean).join(" · "),
          }))}
        />
      );
    case "blend_unexpected":
      return (
        <>
          <p className="text-sm text-muted-foreground">Liked by several of you, though at most one person’s taste brought them in.</p>
          <Rows
            label="Unexpected favorites"
            rows={card.tracks.map((t, i) => ({
              key: `${t.track.id}:${i}`,
              main: trackLine(t.track),
              detail: `${n(t.likes)} people like it · ${t.from === 0 ? "the Blend found it" : "one person’s taste brought it in"}`,
            }))}
          />
        </>
      );
    case "blend_genres_together":
      return (
        <Rows
          label="Genres together"
          rows={card.genres.map((g, i) => ({
            key: `${g.genre.id}:${i}`,
            main: (
              <span className="inline-flex flex-wrap items-center gap-2">
                {g.genre.name}
                {g.new && <ToneBadge tone="good">New together</ToneBadge>}
              </span>
            ),
            detail: `${n(g.plays)} plays by ${n(g.listeners)} people`,
          }))}
        />
      );
    case "blend_compatibility":
      return (
        <>
          <p className="text-4xl font-semibold leading-none tracking-tight tabular-nums">
            {card.before} → {card.after}
          </p>
          <p className="text-base">
            {changeWords(card.change) === "the same" ? "The same" : `${changeWords(card.change)!.replace(/^./, (c) => c.toUpperCase())}`} from {dayText(card.first_day)} to {dayText(card.last_day)}, of 100.
          </p>
        </>
      );
    case "blend_contributions":
      return (
        <ul className="grid min-w-0 gap-2 text-sm" aria-label="What each person brought">
          {card.people.map((row, i) => (
            <li key={i} className="grid min-w-0 gap-0.5">
              <Person person={row.person} />
              <span className="text-xs text-muted-foreground">{contributionText(row)}</span>
            </li>
          ))}
          {card.others && (
            <li className="text-xs text-muted-foreground">
              {card.others.participants === 1 ? "1 other person" : `${n(card.others.participants)} other people`}: {contributionText(card.others)}
            </li>
          )}
        </ul>
      );
    case "blend_forgotten":
      return (
        <Rows
          label="Favorites nobody played lately"
          rows={card.tracks.map((t, i) => ({ key: `${t.track.id}:${i}`, main: trackLine(t.track), detail: `Shared by ${n(t.people)} people · last played ${dayText(t.last_on)}` }))}
        />
      );
    default:
      return null;
  }
}

function contributionText(row: { tracks?: number | null; added?: number | null; introduced?: number | null } | Record<string, number | null | undefined>): string {
  return [
    row.tracks ? `${n(row.tracks)} ${row.tracks === 1 ? "track" : "tracks"} from their taste` : null,
    row.added ? `${n(row.added)} added` : null,
    row.introduced ? `${n(row.introduced)} found through them` : null,
  ]
    .filter(Boolean)
    .join(" · ") || "Nothing counted";
}

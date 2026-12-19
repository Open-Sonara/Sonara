"use client";

/**
 * Sonara Insights (Phase 43), W1: one listening session (58.8): when it was, its songs in time with their energy, what was
 * played more than once, how songs ended, and every play in order, to play again or to keep as a playlist.
 */
import { Headphones, ListPlus, Play, Trash2 } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { type ReactNode, useId, useState } from "react";
import { SaveDialog } from "@/components/timemachine/shared/item-actions";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/states";
import { playlistsApi } from "@/lib/api/endpoints";
import { isApiError } from "@/lib/api/errors";
import type { ApiTrack, UUID } from "@/lib/api/types";
import { keepPeriod } from "@/lib/insights/period";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { listeningApi, listeningKeys } from "@/lib/insights/w1/api";
import type { ListeningSession, SessionAnswer, SessionParts, Split } from "@/lib/insights/w1/types";
import { usePage } from "@/lib/insights/w1/use-page";
import { plays, sessionLength, sessionName, sessionTimes, SUMMARIZED_SESSION, UNKNOWN, whereText } from "@/lib/insights/w1/words";
import { deletePlaysHref } from "@/lib/insights/w5/deleting";
import { useCanCreatePlaylists } from "@/lib/library/use-playlists";
import { playTracks } from "@/lib/library/play";
import { formatCount, formatListening } from "@/lib/stats/stats";
import { PlayRow } from "../history/play-row";
import { Answered, BackLink, coverageText, Named, Section, SmallPrint } from "../listening/common";
import { SessionTimeline } from "./session-timeline";

const ENTITIES: Record<string, string> = { artists: "artist", genres: "genre", subgenres: "genre" };

/** The shares of one thing in a session: names with their part, as bars. */
export function SplitList({ title, entity, split, most = 6 }: { title: string; entity: string; split: Split | undefined; most?: number }) {
  const id = useId();
  if (!split || split.values.length === 0) return null;
  const { known, total } = split.coverage;
  const rest = split.different - Math.min(most, split.values.length);
  return (
    <section aria-labelledby={id} className="grid min-w-0 content-start gap-2">
      <h3 id={id} className="text-sm font-semibold">
        {title}
      </h3>
      <ul className="grid gap-1.5 text-sm">
        {split.values.slice(0, most).map((v) => (
          <li key={v.id ?? v.label} className="grid gap-1">
            <span className="flex min-w-0 items-baseline justify-between gap-3">
              <Named entity={entity} name={v} className="min-w-0 truncate text-left" />
              <span className="shrink-0 text-xs text-muted-foreground tabular-nums">
                {plays(v.plays)} · {v.share < 1 ? "under 1" : Math.round(v.share)}%
              </span>
            </span>
            <span className="h-1.5 rounded-full bg-muted" aria-hidden>
              <span className="block h-full rounded-full bg-chart" style={{ width: `${Math.max(1, Math.min(100, v.share))}%` }} />
            </span>
          </li>
        ))}
      </ul>
      {(rest > 0 || known < total) && (
        <p className="text-xs text-muted-foreground">
          {rest > 0 && `${formatCount(rest)} more. `}
          {known < total && coverageText(split.coverage)}
        </p>
      )}
    </section>
  );
}

/** "10", and how many more were started but too short to count: "10 (12 started)". */
export const playsText = (session: Pick<ListeningSession, "plays" | "starts">): string => (session.starts > session.plays ? `${formatCount(session.plays)} (${formatCount(session.starts)} started)` : formatCount(session.plays));

/** "9 heard to the end, 2 partly, 1 skipped". */
export function outcomesText({ outcomes }: Pick<SessionParts, "outcomes">): string {
  const parts = [
    outcomes.completed ? `${formatCount(outcomes.completed)} heard to the end` : null,
    outcomes.partial ? `${formatCount(outcomes.partial)} partly heard` : null,
    outcomes.skipped ? `${formatCount(outcomes.skipped)} skipped` : null,
    outcomes.continued ? `${formatCount(outcomes.continued)} went on elsewhere` : null,
    outcomes.unknown ? `${formatCount(outcomes.unknown)} without a known end` : null,
  ].filter(Boolean);
  return parts.join(", ") || "Not known";
}

export function energyText({ energy }: Pick<SessionParts, "energy">): string {
  if (energy.mean === null) return "Not analysed";
  const level = `${Math.round(energy.mean * 100)} of 100 on average`;
  const trend = energy.trend === "rising" ? ", rising towards the end" : energy.trend === "falling" ? ", falling towards the end" : energy.trend === "steady" ? ", about the same all the way" : "";
  return level + trend;
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid min-w-0 content-start gap-0.5">
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="text-sm font-medium break-words tabular-nums">{children}</dd>
    </div>
  );
}

function Actions({ data }: { data: SessionAnswer }) {
  const canCreate = useCanCreatePlaylists();
  const [saving, setSaving] = useState(false);
  const songs = data.track_ids.flatMap((id): ApiTrack[] => (data.tracks[id] ? [data.tracks[id]] : []));
  const left = data.plays.filter((p) => !p.track_id || !data.tracks[p.track_id]).length;
  const name = sessionName(data.session);
  // It opens the place where plays are chosen for deleting, with this session chosen: what would go is shown there first.
  const remove = (
    <Button asChild variant="ghost">
      <Link href={deletePlaysHref({ sessions: [data.session.id] })} data-testid="session-delete">
        <Trash2 aria-hidden /> Delete this session…
      </Link>
    </Button>
  );
  if (songs.length === 0) {
    return (
      <div className="grid justify-items-start gap-2">
        <p className="text-sm text-muted-foreground">None of these songs are in your library, so the session can’t be played again.</p>
        {remove}
      </div>
    );
  }
  return (
    <div className="grid gap-2">
      <div className="flex flex-wrap gap-2">
        <Button onClick={() => playTracks(songs, 0, { source: { kind: "insights" } })} data-testid="session-play">
          <Play aria-hidden /> Play it again
        </Button>
        {canCreate && (
          <Button variant="outline" onClick={() => setSaving(true)} data-testid="session-save">
            <ListPlus aria-hidden /> Save as playlist
          </Button>
        )}
        {remove}
      </div>
      <p className="text-xs text-muted-foreground">
        In the order you played it{left > 0 ? `, without ${left === 1 ? "one song that isn’t" : `${formatCount(left)} that aren’t`} in your library` : ""}. Playing it again makes new plays; this session stays as it is.
      </p>
      {saving && (
        <SaveDialog
          open
          onOpenChange={setSaving}
          initialName={name}
          tracks={songs.length}
          leftOut={left}
          save={async (title) => {
            const made = await playlistsApi.create({ name: title, track_ids: songs.map((t) => t.id) });
            return { playlist_id: made.id, name: made.name, added: songs.length, left_out: left };
          }}
          testIdPrefix="session"
        />
      )}
    </div>
  );
}

export function SessionPage({ id }: { id: UUID }) {
  const search = keepPeriod(useSearchParams());
  const zone = useInsightsStatus().data?.timezone ?? "UTC";
  const answer = usePage(listeningKeys.session(id), (signal) => listeningApi.session(id, signal), { keep: false });
  const gone = isApiError(answer.error) && answer.error.status === 404 ? answer.error : null;
  return (
    <div className="@container grid min-w-0 grid-cols-1 gap-6" data-testid="session-page">
      <BackLink href={`/insights/listening/sessions${search}`}>All sessions</BackLink>
      {gone ? (
        gone.details?.reason === "summarized" ? (
          <EmptyState icon={Headphones} title="This session can’t be opened any more" description={SUMMARIZED_SESSION} />
        ) : (
          <EmptyState icon={Headphones} title="This session isn’t there any more" description="Sessions are put together again when plays are added or removed, or when you change the break between them." />
        )
      ) : (
        <Answered answer={answer} title="this session" rows={8}>
          {(data) => <Page data={data} zone={zone} />}
        </Answered>
      )}
    </div>
  );
}

function Page({ data, zone }: { data: SessionAnswer; zone: string }) {
  const base = useId();
  const { session: s } = data;
  const rowId = (i: number) => `${base}-play-${i}`;
  // The timeline leads to a song's row, with the focus on it.
  const show = (i: number) => {
    const row = document.getElementById(rowId(i));
    row?.scrollIntoView({ block: "center", behavior: "auto" });
    row?.focus({ preventScroll: true });
  };
  const songs = data.plays.flatMap((p) => (p.track_id && data.tracks[p.track_id] ? [data.tracks[p.track_id]] : []));
  const playFrom = (id: UUID) => {
    const track = data.tracks[id];
    if (track) playTracks(songs, songs.indexOf(track), { source: { kind: "insights" } });
  };
  const { breakdowns } = data;
  return (
    <div className="grid min-w-0 grid-cols-1 gap-8">
      <div className="grid min-w-0 gap-4">
        <div className="grid gap-1">
          <h2 className="text-lg font-semibold tracking-tight text-balance">{sessionName(s)}</h2>
          <p className="text-sm text-muted-foreground tabular-nums">{[sessionTimes(s, zone), whereText(s)].filter(Boolean).join(" · ")}</p>
        </div>
        <dl className="grid grid-cols-2 gap-x-6 gap-y-4 @lg:grid-cols-3 @3xl:grid-cols-6" data-testid="session-figures">
          <Fact label="Length">{sessionLength(s)}</Fact>
          <Fact label="Music heard">{s.listened_ms > 0 ? formatListening(s.listened_ms) : "Not known"}</Fact>
          <Fact label="Plays">{playsText(s)}</Fact>
          <Fact label="Different songs">{formatCount(s.tracks)}</Fact>
          <Fact label="Artists">{s.different_artists === null ? UNKNOWN : formatCount(s.different_artists)}</Fact>
          <Fact label="Completion rate">{s.completion_rate === null ? "Not known" : `${Math.round(s.completion_rate)}%`}</Fact>
        </dl>
        <Actions data={data} />
      </div>

      {data.plays.length > 0 && <SessionTimeline session={data} zone={zone} onSelect={show} />}

      <div className="grid min-w-0 gap-x-10 gap-y-8 @xl:grid-cols-2">
        <SplitList title="Artists" entity={ENTITIES.artists} split={breakdowns.artists} />
        <SplitList title="Genres" entity={ENTITIES.genres} split={breakdowns.genres} />
        <SplitList title="Decades" entity="decade" split={breakdowns.decades} />
        <SplitList title="Versions" entity="version" split={breakdowns.version_types} />
        <section className="grid min-w-0 content-start gap-2" aria-label="How songs ended">
          <h3 className="text-sm font-semibold">How songs ended</h3>
          <p className="text-sm" data-testid="session-outcomes">
            {outcomesText(data)}.
          </p>
        </section>
        <section className="grid min-w-0 content-start gap-2" aria-label="Played more than once">
          <h3 className="text-sm font-semibold">Played more than once</h3>
          {data.repeated.length === 0 ? (
            <p className="text-sm text-muted-foreground">Nothing: every song was played once.</p>
          ) : (
            <ul className="grid gap-1 text-sm" data-testid="session-repeated">
              {data.repeated.map((r) => (
                <li key={r.key} className="flex min-w-0 items-baseline justify-between gap-3">
                  <span className="min-w-0 truncate">
                    <Named entity="track" name={{ id: r.track_id, label: r.title }} />
                    {r.artist && <span className="text-muted-foreground"> by {r.artist}</span>}
                  </span>
                  <span className="shrink-0 text-xs text-muted-foreground tabular-nums">{plays(r.plays)}</span>
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>

      <Section title="Every play in order" testId="session-plays">
        <ol className="grid min-w-0 gap-0.5 rounded-2xl sm:border sm:bg-card sm:p-2">
          {data.plays.map((p, i) => (
            <PlayRow key={p.id} id={rowId(i)} play={p} zone={zone} device={s.client?.label} onPlay={p.track_id && data.tracks[p.track_id] ? () => playFrom(p.track_id!) : undefined} />
          ))}
        </ol>
      </Section>
      <SmallPrint
        notes={[
          ...(s.approximate ? ["When it began or ended is about right: some plays don’t say how long they were, or only their minute is known."] : []),
          ...(s.truncated ? ["It went on for longer than is kept as one session, so only its first part is here."] : []),
          ...(data.hidden > 0 ? [`${plays(data.hidden)} ${data.hidden === 1 ? "isn’t" : "aren’t"} shown because of your library restrictions.`] : []),
          `A break of more than ${s.gap_min} minutes starts a new session.`,
        ]}
      />
    </div>
  );
}

"use client";

/**
 * Sonara Insights (Phase 43, 58.32): what a Blend's people do together, on its statistics page: genres month by month, which
 * kinds of recordings, what becomes of its playlist and its discoveries, how evenly it comes from everybody, and
 * milestones. Each part needs three people who have a share in it, because of two each could work out the other's number:
 * otherwise it says so. Nothing here names anybody.
 */
import type { ReactNode } from "react";
import { BarChart } from "@/components/insights/charts";
import { type BlendGroup, dayText, type OfGroup } from "@/lib/blend/history";
import { percent } from "@/lib/blend/taste";
import { Section } from "../insights/states";

const n = (value: number) => value.toLocaleString("en-US");
const count = (value: number, one: string) => `${n(value)} ${value === 1 ? one : `${one}s`}`;

const BALANCE: Record<string, string> = {
  even: "The playlist comes about evenly from everybody.",
  mostly_even: "The playlist comes mostly evenly from everybody, and from some a little more.",
  uneven: "The playlist comes much more from some people than from others.",
};

export function GroupStatistics({ group }: { group: BlendGroup }) {
  const parts = [group.genre_exploration, group.recording_preferences, group.playlist, group.discoveries, group.representation];
  const nothing = parts.every((p) => p.reason !== null);
  return (
    <Section id="statistics-group" title="Together" description={`About all of you, never about one person. Each number needs ${group.needs} people with a part in it, or each of two could work out the other’s.`} testId="statistics-group">
      {nothing ? (
        <p className="rounded-xl border border-dashed px-4 py-3 text-sm text-muted-foreground" data-testid="group-too-few">
          Fewer than {group.needs} people who share their statistics have a part in this period, so there are no numbers about the group.
        </p>
      ) : (
        <div className="grid min-w-0 gap-6 md:grid-cols-2">
          <Part title="Genres" of={group.genre_exploration} needs={group.needs} testId="group-genres">
            {(g) => {
              const months = g.months.filter((m) => m.genres !== null);
              const fresh = g.months.reduce((sum, m) => sum + (m.new_genres ?? 0), 0);
              return (
                <>
                  <p>
                    You played {count(g.genres, "genre")} from this Blend{fresh > 0 ? `, ${n(fresh)} of them for the first time in it` : ""}.
                  </p>
                  {months.length > 1 && (
                    <BarChart
                      bare
                      headingLevel={4}
                      height={160}
                      title="Genres by month"
                      data={{
                        axis: "time",
                        bucket: "month",
                        unit: "genres",
                        valueLabel: "Genres",
                        pointLabel: "Month",
                        additive: false,
                        missingLabel: "Too few people",
                        series: [{ key: "genres", label: "Genres", points: g.months.map((m) => ({ key: m.month, label: "", value: m.genres, note: m.new_genres ? `${n(m.new_genres)} for the first time` : undefined })) }],
                      }}
                      testId="group-genres-chart"
                    />
                  )}
                  {g.months.length > months.length && <Small>Months in which fewer than {group.needs} people played something are left out.</Small>}
                  {g.known < 1 && <Small>{percent(g.known)} of the plays are of music whose genre is known.</Small>}
                </>
              );
            }}
          </Part>
          <Part title="Kinds of recordings" of={group.recording_preferences} needs={group.needs} testId="group-recordings">
            {(r) =>
              r.kinds.length === 0 && !r.others ? (
                <p>Of none of the plays it is known what kind of recording they are.</p>
              ) : (
                <>
                  <ul className="grid gap-1" aria-label="Kinds of recordings">
                    {r.kinds.map((k) => (
                      <Line key={k.id} label={k.name} value={`${percent(k.share)} of the plays`} />
                    ))}
                    {r.others && <Line label="Other kinds" value={`${percent(r.others.share)} of the plays`} />}
                  </ul>
                  {r.others && <Small>Other kinds: each was played by fewer than {group.needs} of you, so they are only added up.</Small>}
                  {r.known < 1 && <Small>The kind is known for {percent(r.known)} of the plays. A recording can be of several.</Small>}
                </>
              )
            }
          </Part>
          <Part title="The playlist" of={group.playlist} needs={group.needs} testId="group-playlist">
            {(p) =>
              p.recordings === 0 ? (
                <p>Nothing that can be played was in the playlist in this period.</p>
              ) : (
                <ul className="grid gap-1" aria-label="What was played of the playlist">
                  <Line label="Tracks that were in it" value={n(p.recordings)} />
                  <Line label="Played by anybody" value={n(p.played)} />
                  <Line label="Played by several of you" value={n(p.played_by_several)} />
                  {p.average_share !== null && <Line label="Played by each of you, on average" value={percent(p.average_share)} />}
                </ul>
              )
            }
          </Part>
          <Part title="Found through each other" of={group.discoveries} needs={group.needs} testId="group-discoveries">
            {(d) => (
              <>
                <ul className="grid gap-1" aria-label="What you found through each other">
                  <Line label="First plays of somebody else’s music" value={n(d.found)} />
                  <Line label="Liked or played again" value={d.success_rate === null ? n(d.kept) : `${percent(d.success_rate)} (${n(d.kept)})`} />
                  <Line label="Found by several of you" value={n(d.found_by_several)} />
                </ul>
                {d.success_rate === null && <Small>It takes {n(d.needs_found)} first plays to say a share.</Small>}
              </>
            )}
          </Part>
          <Part title="Who it comes from" of={group.representation} needs={group.needs} testId="group-balance">
            {(r) => (
              <>
                <p>{r.balance === null ? "The playlist is empty right now." : BALANCE[r.balance]}</p>
                {r.yours !== null && (
                  <p className="text-muted-foreground">
                    Your part is {percent(r.yours)}. An equal part would be {percent(r.equal_share)}.
                  </p>
                )}
              </>
            )}
          </Part>
          {group.milestones.length > 0 && (
            <div className="grid min-w-0 content-start gap-2 text-sm" data-testid="group-milestones">
              <h3 className="font-semibold">Milestones</h3>
              <ul className="grid gap-1" aria-label="Milestones of this period">
                {group.milestones.map((m) => (
                  <Line key={`${m.kind}-${m.day}-${m.value}`} label={m.text} value={dayText(m.day)} />
                ))}
              </ul>
            </div>
          )}
        </div>
      )}
    </Section>
  );
}

function Part<T>({ title, of, needs, testId, children }: { title: string; of: OfGroup<T>; needs: number; testId: string; children: (data: T) => ReactNode }) {
  return (
    <div className="grid min-w-0 content-start gap-2 text-sm" data-testid={testId}>
      <h3 className="font-semibold">{title}</h3>
      {of.reason === null ? (
        children(of as { people: number; reason: null } & T)
      ) : (
        <p className="text-muted-foreground">
          {of.people === 0 ? "Nobody" : of.people === 1 ? "One person" : `${n(of.people)} people`} {of.people < 2 ? "has" : "have"} a part in this, and it takes {needs}.
        </p>
      )}
    </div>
  );
}

function Line({ label, value }: { label: string; value: string }) {
  return (
    <li className="flex min-w-0 items-baseline justify-between gap-4 border-b py-1.5 last:border-b-0">
      <span className="min-w-0 break-words">{label}</span>
      <span className="shrink-0 text-right text-muted-foreground tabular-nums">{value}</span>
    </li>
  );
}

function Small({ children }: { children: ReactNode }) {
  return <p className="text-xs text-pretty text-muted-foreground">{children}</p>;
}

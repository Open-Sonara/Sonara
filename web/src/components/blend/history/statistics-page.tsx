"use client";

/**
 * Sonara Blend (Phase 42), W3: `/blends/[id]/history/statistics`, the Blend's numbers for a period: listening time, plays,
 * most played tracks, artists and genres, what was added and liked, each person's part (only people who allow it, the
 * rest added up), and what the Blend's statistics extensions add. Periods start with the Blend.
 */
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { BarChart3, Puzzle } from "lucide-react";
import { useMemo, useState } from "react";
import { BlendItemActions } from "@/components/blend/shared/item-actions";
import { BlendTrackList } from "@/components/blend/shared/blend-track-list";
import { Person } from "@/components/blend/shared/person";
import { BlendWarnings } from "@/components/blend/shared/warnings";
import { BarChart } from "@/components/stats/bar-chart";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { EmptyState } from "@/components/ui/states";
import { retryBlends } from "@/lib/blend/api";
import { type BlendStatistics, countedText, dayText, historyApi, historyKeys, monthLabel, statisticsPeriods } from "@/lib/blend/history";
import { saveItemsAsPlaylist } from "@/lib/blend/notifications";
import { percent } from "@/lib/blend/taste";
import type { BlendDetail } from "@/lib/blend/types";
import { formatListening } from "@/lib/stats/stats";
import { formatDateTime } from "@/lib/utils/format";
import { Loading, QueryProblem, Section } from "../insights/states";
import { GroupStatistics } from "./group-statistics";

const n = (value: number) => value.toLocaleString("en-US");

export function StatisticsPage({ blend }: { blend: BlendDetail }) {
  const periods = useMemo(() => statisticsPeriods(blend.created_at), [blend.created_at]);
  const [period, setPeriod] = useState("all");
  const query = useQuery({
    queryKey: historyKeys.statistics(blend.id, period),
    queryFn: () => historyApi.statistics(blend.id, period),
    retry: retryBlends,
    placeholderData: keepPreviousData,
  });
  return (
    <div className="grid min-w-0 gap-6" data-testid="blend-statistics">
      <FormField label="Period" className="max-w-xs">
        {(control) => <SelectField {...control} value={period} onValueChange={setPeriod} options={periods} />}
      </FormField>
      {query.isPending ? (
        <Loading label="Loading the statistics" />
      ) : query.isError ? (
        <QueryProblem error={query.error} what="the statistics" onRetry={() => void query.refetch()} />
      ) : (
        <Statistics blend={blend} data={query.data} stale={query.isPlaceholderData} />
      )}
    </div>
  );
}

function Statistics({ blend, data, stale }: { blend: BlendDetail; data: BlendStatistics; stale: boolean }) {
  const t = data.totals;
  const months = data.months.map((m) => ({ key: m.month, label: monthLabel(m.month), longLabel: monthLabel(m.month, "long"), listening_ms: m.listened_ms, plays: m.plays }));
  const label = data.period.kind === "lifetime" ? "All time" : data.period.label;
  return (
    <div className="grid min-w-0 gap-8" aria-busy={stale || undefined} data-testid="statistics-body">
      <div className="grid gap-1 text-sm">
        <p className="font-medium">
          {label}
          {data.period.kind !== "lifetime" && `: ${dayText(data.period.first_day)} to ${dayText(data.period.last_day)}`}
          {!data.period.finished && data.period.kind !== "lifetime" ? " (so far)" : ""}
        </p>
        <p className="text-muted-foreground" data-testid="statistics-counted">
          {countedText(data.counted)}. Only plays in this Blend count.
        </p>
      </div>
      <dl className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4" data-testid="statistics-totals">
        {(
          [
            ["Listening time", formatListening(t.listened_ms)],
            ["Plays", n(t.plays)],
            ["Tracks played", n(t.recordings)],
            ["People who listened", n(t.listeners)],
            ["Tracks added", n(t.added)],
            ["Likes", n(t.likes)],
            ["Dislikes", n(t.dislikes)],
          ] as const
        ).map(([k, v]) => (
          <div key={k} className="grid gap-0.5 rounded-xl border px-3 py-2">
            <dt className="text-xs text-muted-foreground">{k}</dt>
            <dd className="text-xl font-semibold tabular-nums">{v}</dd>
          </div>
        ))}
      </dl>
      {t.plays === 0 && <EmptyState icon={BarChart3} title="No plays in this period" description="Plays started from this Blend’s playlist show up here." />}
      {months.length > 1 && <BarChart title="Listening by month" data={months} testId="statistics-months" />}
      {data.most_played.items.length > 0 && (
        <Section id="statistics-tracks" title="Most played" testId="statistics-tracks">
          <BlendItemActions
            items={data.most_played.items}
            blendId={blend.id}
            label="Most played"
            playlistName={`${blend.name}: most played, ${label}`}
            onSave={(name) => saveItemsAsPlaylist(name, data.most_played.items)}
          />
          <BlendTrackList
            items={data.most_played.items}
            label="Most played"
            blendId={blend.id}
            markNew={false}
            reason={false}
            hidden={data.most_played.hidden}
            trailing={(item) => (
              <span className="text-xs whitespace-nowrap text-muted-foreground tabular-nums">
                {n(item.plays)} {item.plays === 1 ? "play" : "plays"}
              </span>
            )}
          />
        </Section>
      )}
      {(data.artists.length > 0 || data.genres.length > 0) && (
        <div className="grid min-w-0 gap-8 md:grid-cols-2">
          {data.artists.length > 0 && (
            <Section id="statistics-artists" title="Most played artists" testId="statistics-artists">
              <Ranked rows={data.artists.map((a) => ({ id: a.id, name: a.name, text: `${n(a.plays)} plays · ${n(a.listeners)} ${a.listeners === 1 ? "listener" : "listeners"}` }))} label="Most played artists" />
            </Section>
          )}
          {data.genres.length > 0 && (
            <Section id="statistics-genres" title="Most played genres" testId="statistics-genres">
              <Ranked rows={data.genres.map((g) => ({ id: g.id, name: g.name, text: `${percent(g.share)} of the plays · ${n(g.listeners)} ${g.listeners === 1 ? "listener" : "listeners"}` }))} label="Most played genres" />
            </Section>
          )}
        </div>
      )}
      {(data.people.length > 0 || data.others) && <PeopleTable data={data} />}
      {data.group && <GroupStatistics group={data.group} />}
      {data.modules && data.modules.length > 0 && <ModuleCards modules={data.modules} />}
      <p className="text-xs text-muted-foreground">{data.note}</p>
    </div>
  );
}

function Ranked({ rows, label }: { rows: { id: string; name: string; text: string }[]; label: string }) {
  return (
    <ol aria-label={label} className="grid min-w-0 gap-1">
      {rows.map((row, i) => (
        <li key={`${row.id}:${i}`} className="grid min-w-0 grid-cols-[1.75rem_1fr] items-baseline gap-2 text-sm">
          <span className="text-right text-muted-foreground tabular-nums">{i + 1}</span>
          <span className="min-w-0">
            <span className="block break-words">{row.name}</span>
            <span className="block text-xs text-muted-foreground">{row.text}</span>
          </span>
        </li>
      ))}
    </ol>
  );
}

function PeopleTable({ data }: { data: BlendStatistics }) {
  const others = data.others;
  const known = (v: number | null | undefined, text: (x: number) => string) => (v === null || v === undefined ? <span className="text-muted-foreground">Not shared</span> : text(v));
  return (
    <Section id="statistics-people" title="Each person" description="Only people who show their numbers are named. The others are added up." testId="statistics-people">
      <div className="overflow-x-auto rounded-md outline-none focus-visible:ring-2 focus-visible:ring-ring" role="region" aria-label="Each person’s numbers" tabIndex={0}>
        <table className="w-full min-w-[36rem] text-sm">
          <caption className="sr-only">Each person’s numbers</caption>
          <thead>
            <tr className="border-b text-left text-muted-foreground">
              <th scope="col" className="py-2 pr-4 font-medium">
                Person
              </th>
              <th scope="col" className="py-2 pr-4 text-right font-medium">
                Plays
              </th>
              <th scope="col" className="py-2 pr-4 text-right font-medium">
                Listening time
              </th>
              <th scope="col" className="py-2 pr-4 text-right font-medium">
                Part of the playlist
              </th>
              <th scope="col" className="py-2 pr-4 text-right font-medium">
                Added
              </th>
              <th scope="col" className="py-2 text-right font-medium">
                Votes
              </th>
            </tr>
          </thead>
          <tbody>
            {data.people.map((row, i) => (
              <tr key={i} className="border-b last:border-0">
                <th scope="row" className="py-2 pr-4 text-left font-normal">
                  <Person person={row.person} />
                </th>
                <td className="py-2 pr-4 text-right tabular-nums">{known(row.plays, n)}</td>
                <td className="py-2 pr-4 text-right tabular-nums">{known(row.listened_ms, formatListening)}</td>
                <td className="py-2 pr-4 text-right tabular-nums">{percent(row.playlist_share)}</td>
                <td className="py-2 pr-4 text-right tabular-nums">{n(row.added)}</td>
                <td className="py-2 text-right tabular-nums">{n(row.votes)}</td>
              </tr>
            ))}
            {others && (
              <tr data-testid="statistics-others">
                <th scope="row" className="py-2 pr-4 text-left font-normal text-muted-foreground">
                  {others.participants === 1 ? "1 other person" : `${n(others.participants)} other people`}
                </th>
                <td className="py-2 pr-4 text-right tabular-nums">{n(Number(others.plays ?? 0))}</td>
                <td className="py-2 pr-4 text-right tabular-nums">{formatListening(Number(others.listened_ms ?? 0))}</td>
                <td className="py-2 pr-4 text-right tabular-nums">{percent(Number(others.playlist_share ?? 0))}</td>
                <td className="py-2 pr-4 text-right tabular-nums">{n(Number(others.added ?? 0))}</td>
                <td className="py-2 text-right tabular-nums">{n(Number(others.votes ?? 0))}</td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </Section>
  );
}

function ModuleCards({ modules }: { modules: NonNullable<BlendStatistics["modules"]> }) {
  return (
    <Section id="statistics-modules" title="From extensions" description="Asked once a day, so they don’t follow the period above." testId="statistics-modules">
      <div className="grid min-w-0 gap-4">
        {modules.map((m) => (
          <section key={`${m.module_id}:${m.key}`} aria-labelledby={`statistics-module-${m.module_id}-${m.key}`} className="grid min-w-0 gap-2 rounded-xl border p-4">
            <h3 id={`statistics-module-${m.module_id}-${m.key}`} className="flex flex-wrap items-center gap-2 text-sm font-semibold">
              <Puzzle aria-hidden className="size-4 text-muted-foreground" />
              {m.label}
              <span className="font-normal text-muted-foreground">from {m.module_name ?? "a module that isn’t installed anymore"}</span>
            </h3>
            {m.as_of && <p className="text-xs text-muted-foreground">As of {formatDateTime(m.as_of)}</p>}
            {m.warning ? (
              <BlendWarnings warnings={[m.warning]} />
            ) : (
              <dl className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
                {m.cards.map((card, i) => (
                  <div key={i} className="grid gap-0.5 rounded-lg border px-3 py-2">
                    <dt className="text-xs text-muted-foreground">{card.label}</dt>
                    <dd className="text-lg font-semibold break-words">{String(card.value)}</dd>
                    {(card.detail || card.person) && (
                      <dd className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                        {card.person && <Person person={card.person} />}
                        {card.detail}
                      </dd>
                    )}
                  </div>
                ))}
              </dl>
            )}
          </section>
        ))}
      </div>
    </Section>
  );
}

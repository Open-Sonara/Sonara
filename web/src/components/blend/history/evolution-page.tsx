"use client";

/**
 * Sonara Blend (Phase 42), W3: `/blends/[id]/history`, how the Blend changed since the day it was made: musical
 * compatibility over time with what happened on the way, artists that became shared, genres discovered together, what
 * each person plays more or less of, what people found through each other, and milestones. Nothing from before the Blend
 * is shown here (its note says so); reconstructions of earlier times are on the Time Machine page, always labelled.
 */
import { useQuery } from "@tanstack/react-query";
import { History, Milestone as MilestoneIcon } from "lucide-react";
import { BlendItemActions } from "@/components/blend/shared/item-actions";
import { BlendTrackList } from "@/components/blend/shared/blend-track-list";
import { People, Person } from "@/components/blend/shared/person";
import { EmptyState } from "@/components/ui/states";
import { retryBlends } from "@/lib/blend/api";
import { changeWords, dayText, historyApi, historyKeys, monthLabel, TREND_WORDS, type BlendEvolution } from "@/lib/blend/history";
import { saveItemsAsPlaylist } from "@/lib/blend/notifications";
import { percent } from "@/lib/blend/taste";
import type { BlendDetail } from "@/lib/blend/types";
import { Loading, QueryProblem, Section } from "../insights/states";
import { ScoreChart } from "./score-chart";

export function EvolutionPage({ blend }: { blend: BlendDetail }) {
  const query = useQuery({ queryKey: historyKeys.evolution(blend.id), queryFn: () => historyApi.evolution(blend.id), retry: retryBlends });
  if (query.isPending) return <Loading label="Loading how the Blend changed" />;
  if (query.isError) return <QueryProblem error={query.error} what="how the Blend changed" onRetry={() => void query.refetch()} />;
  return <Evolution blend={blend} data={query.data} />;
}

function Evolution({ blend, data }: { blend: BlendDetail; data: BlendEvolution }) {
  const c = data.compatibility;
  const nothing =
    c.points.length === 0 && data.shared_artists.length === 0 && data.shared_genres.length === 0 && data.changes.length === 0 && data.recommendations.items.length === 0 && data.milestones.length === 0;
  return (
    <div className="grid min-w-0 gap-8" data-testid="blend-evolution">
      <p className="text-sm text-muted-foreground" data-testid="evolution-note">
        Since {dayText(data.since)}. {data.note}
      </p>
      {nothing && (
        <EmptyState icon={History} title="Nothing has changed yet" description="As people listen, like and join, how the Blend changes shows up here." />
      )}
      {c.points.length > 0 && (
        <Section id="evolution-compatibility" title="Musical compatibility over time" testId="evolution-compatibility">
          {c.trend && (
            <p className="text-sm" data-testid="evolution-trend">
              {TREND_WORDS[c.trend]}
              {c.change !== null && c.change !== 0 ? ` (${changeWords(c.change)} since ${dayText(c.since)})` : ""}.
            </p>
          )}
          <ScoreChart points={c.points} title="The Blend’s score" description="The mean of the pairs that allow it now. A marked point says what happened that day." testId="evolution-chart" />
          {c.categories.length > 0 && (
            <div className="overflow-x-auto">
              <table className="w-full min-w-[20rem] text-sm" data-testid="evolution-categories">
                <caption className="mb-2 text-left text-sm font-medium">By category, four weeks ago and now</caption>
                <thead>
                  <tr className="border-b text-left text-muted-foreground">
                    <th scope="col" className="py-2 pr-4 font-medium">
                      Category
                    </th>
                    <th scope="col" className="py-2 pr-4 text-right font-medium">
                      Then
                    </th>
                    <th scope="col" className="py-2 pr-4 text-right font-medium">
                      Now
                    </th>
                    <th scope="col" className="py-2 font-medium">
                      Change
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {c.categories.map((cat) => (
                    <tr key={cat.id} className="border-b last:border-0">
                      <th scope="row" className="py-2 pr-4 text-left font-normal">
                        {cat.label}
                      </th>
                      <td className="py-2 pr-4 text-right tabular-nums">{cat.before}</td>
                      <td className="py-2 pr-4 text-right tabular-nums">{cat.after}</td>
                      <td className="py-2 text-muted-foreground">{changeWords(cat.after - cat.before)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {c.yours.length > 0 && <YourPairs yours={c.yours} />}
        </Section>
      )}
      {data.shared_artists.length > 0 && (
        <Section id="evolution-artists" title="Artists you came to share" description="Artists that became shared in this Blend, not ones you already had in common." testId="evolution-artists">
          <Shared rows={data.shared_artists} label="Artists you came to share" />
        </Section>
      )}
      {data.shared_genres.length > 0 && (
        <Section id="evolution-genres" title="Genres discovered together" testId="evolution-genres">
          <Shared rows={data.shared_genres} label="Genres discovered together" />
        </Section>
      )}
      {data.changes.length > 0 && (
        <Section id="evolution-changes" title="How people’s listening changed" description="What someone plays clearly more or less of than in the year before. Each number is that part of their plays." testId="evolution-changes">
          <ul className="grid min-w-0 gap-3">
            {data.changes.map((change, i) => (
              <li key={i} className="grid min-w-0 gap-2 rounded-xl border p-3 text-sm">
                <p className="flex flex-wrap items-center gap-2">
                  <Person person={change.person} />
                  <span className="text-muted-foreground">as of {monthLabel(change.month, "long")}</span>
                </p>
                {[...change.artists, ...change.genres].map((thing) => (
                  <p key={thing.id}>
                    {thing.name}: {thing.now > thing.before ? "more" : "less"}, {percent(thing.before)} before, {percent(thing.now)} now
                  </p>
                ))}
              </li>
            ))}
          </ul>
        </Section>
      )}
      {data.recommendations.items.length > 0 && (
        <Section
          id="evolution-recommendations"
          title="Found through each other"
          description="Music someone heard first in this Blend and then liked or kept playing."
          testId="evolution-recommendations"
        >
          <BlendItemActions
            items={data.recommendations.items}
            blendId={blend.id}
            label="Found through each other"
            playlistName={`${blend.name}: found through each other`}
            onSave={(name) => saveItemsAsPlaylist(name, data.recommendations.items)}
          />
          <BlendTrackList
            items={data.recommendations.items}
            label="Found through each other"
            blendId={blend.id}
            markNew={false}
            hidden={data.recommendations.hidden}
            reason={(item) => {
              const extra = [item.liked > 0 && `liked by ${item.liked}`, item.listeners > 0 && `played by ${item.listeners}`].filter(Boolean).join(", ");
              return [item.reason?.text, extra].filter(Boolean).join(" · ");
            }}
          />
        </Section>
      )}
      {data.milestones.length > 0 && (
        <Section id="evolution-milestones" title="Milestones" testId="evolution-milestones">
          <ol className="grid min-w-0 gap-2">
            {[...data.milestones]
              .sort((a, b) => (a.day < b.day ? 1 : -1))
              .map((m, i) => (
                <li key={`${m.kind}:${m.value}:${i}`} className="flex min-w-0 items-start gap-3 text-sm">
                  <MilestoneIcon aria-hidden className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
                  <span className="min-w-0">
                    <span className="block">{m.text}</span>
                    <time dateTime={m.day} className="text-xs text-muted-foreground">
                      {dayText(m.day)}
                    </time>
                  </span>
                </li>
              ))}
          </ol>
        </Section>
      )}
    </div>
  );
}

function YourPairs({ yours }: { yours: BlendEvolution["compatibility"]["yours"] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[20rem] text-sm" data-testid="evolution-yours">
        <caption className="mb-2 text-left text-sm font-medium">You and each person</caption>
        <thead>
          <tr className="border-b text-left text-muted-foreground">
            <th scope="col" className="py-2 pr-4 font-medium">
              With
            </th>
            <th scope="col" className="py-2 pr-4 text-right font-medium">
              First
            </th>
            <th scope="col" className="py-2 pr-4 text-right font-medium">
              Now
            </th>
          </tr>
        </thead>
        <tbody>
          {yours.map((row, i) => {
            const first = row.points[0];
            const last = row.points[row.points.length - 1];
            return (
              <tr key={i} className="border-b last:border-0">
                <th scope="row" className="py-2 pr-4 text-left font-normal">
                  <Person person={row.person} />
                </th>
                <td className="py-2 pr-4 text-right tabular-nums">{first ? `${first.score} (${dayText(first.day)})` : "—"}</td>
                <td className="py-2 pr-4 text-right tabular-nums">{last ? last.score : "—"}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function Shared({ rows, label }: { rows: readonly { id: string; name: string; day: string; participants: number; people: BlendEvolution["shared_artists"][number]["people"] }[]; label: string }) {
  return (
    <ul aria-label={label} className="grid min-w-0 gap-2 sm:grid-cols-2">
      {rows.map((row, i) => (
        <li key={`${row.id}:${i}`} className="grid min-w-0 gap-1 rounded-xl border px-3 py-2">
          <span className="text-sm font-medium break-words">{row.name}</span>
          <span className="text-xs text-muted-foreground">
            Since {dayText(row.day)} · {row.participants.toLocaleString("en-US")} {row.participants === 1 ? "person" : "people"}
          </span>
          <People people={row.people} others={Math.max(0, row.participants - row.people.length) || null} max={4} label={`Who shares ${row.name}`} />
        </li>
      ))}
    </ul>
  );
}

"use client";

/**
 * Sonara Blend (Phase 42), W3: `/blends/[id]/history/influence`, what people found through each other in this Blend.
 * What is confirmed (someone heard it here first and then liked it or kept playing it) is kept apart from what only may
 * have come from here (a guess from listening), and each says so. Below: how much each person brought in.
 */
import { useQuery } from "@tanstack/react-query";
import { Play, Sparkles } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Person } from "@/components/blend/shared/person";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { retryBlends } from "@/lib/blend/api";
import { dayText, historyApi, historyKeys, type Influence, type InfluenceItem, type InfluencePage as Page } from "@/lib/blend/history";
import { hiddenText, isPlayableItem, playItems } from "@/lib/blend/items";
import type { BlendDetail } from "@/lib/blend/types";
import { Loading, QueryProblem, Section } from "../insights/states";

export function InfluencePage({ blend }: { blend: BlendDetail }) {
  const query = useQuery({ queryKey: historyKeys.influence(blend.id), queryFn: () => historyApi.influence(blend.id), retry: retryBlends });
  if (query.isPending) return <Loading label="Loading what people found through each other" />;
  if (query.isError) return <QueryProblem error={query.error} what="what people found through each other" onRetry={() => void query.refetch()} />;
  return <InfluenceBody blend={blend} data={query.data} />;
}

function InfluenceBody({ blend, data }: { blend: BlendDetail; data: Influence }) {
  if (data.confirmed.items.length === 0 && data.inferred.items.length === 0) {
    return (
      <EmptyState
        icon={Sparkles}
        title="Nothing found through each other yet"
        description="When someone hears something here first and then likes it or keeps playing it, it shows up here."
      />
    );
  }
  return (
    <div className="grid min-w-0 gap-8" data-testid="blend-influence">
      <Certain
        blend={blend}
        certainty="confirmed"
        first={data.confirmed}
        title="Confirmed"
        description="Someone heard it in this Blend first, then liked it, made it a favorite or kept playing it."
      />
      <Certain
        blend={blend}
        certainty="inferred"
        first={data.inferred}
        title="May have come from here"
        description="A guess from listening: someone played it more after it was in this Blend. Nobody said so."
      />
      {(data.contributions.people.length > 0 || data.contributions.others) && <Contributions data={data} />}
    </div>
  );
}

function Certain({ blend, certainty, first, title, description }: { blend: BlendDetail; certainty: "confirmed" | "inferred"; first: Page; title: string; description: string }) {
  const [more, setMore] = useState<InfluenceItem[]>([]);
  const [cursor, setCursor] = useState<string | null>(first.next_cursor);
  const [busy, setBusy] = useState(false);
  const items = [...first.items, ...more];
  const loadMore = async () => {
    if (!cursor) return;
    setBusy(true);
    try {
      const page = await historyApi.influencePage(blend.id, certainty, cursor);
      setMore((m) => [...m, ...page.items]);
      setCursor(page.next_cursor);
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t load more."));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Section id={`influence-${certainty}`} title={title} description={description} testId={`influence-${certainty}`}>
      {items.length === 0 ? (
        <p className="text-sm text-muted-foreground">Nothing yet.</p>
      ) : (
        <ul className="grid min-w-0 gap-2" aria-label={title}>
          {items.map((item, i) => (
            <InfluenceRow key={`${item.id}:${i}`} blend={blend} item={item} certainty={certainty} />
          ))}
        </ul>
      )}
      {first.hidden > 0 && <p className="text-xs text-muted-foreground">{hiddenText(first.hidden)}</p>}
      {cursor && (
        <Button variant="outline" size="sm" className="justify-self-start" onClick={() => void loadMore()} disabled={busy}>
          {busy ? "Loading…" : "Show more"}
        </Button>
      )}
    </Section>
  );
}

function InfluenceRow({ blend, item, certainty }: { blend: BlendDetail; item: InfluenceItem; certainty: "confirmed" | "inferred" }) {
  const recording = item.subject.type === "recording" ? item.subject.recording : null;
  const title = recording?.track?.title ?? recording?.reference?.title ?? null;
  return (
    <li className="flex min-w-0 items-start gap-3 rounded-xl border px-3 py-2" data-testid="influence-item">
      <div className="grid min-w-0 flex-1 gap-1 text-sm">
        <p className="text-pretty">{item.text}</p>
        <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
          <time dateTime={item.day}>{dayText(item.day)}</time>
          <ToneBadge tone={certainty === "confirmed" ? "good" : "neutral"}>{certainty === "confirmed" ? "Confirmed" : "May have"}</ToneBadge>
          {item.introducers.length > 0 && (
            <span className="inline-flex flex-wrap items-center gap-1">
              Brought in by{" "}
              {item.introducers.map((p, i) => (
                <Person key={i} person={p} size="sm" />
              ))}
            </span>
          )}
        </p>
      </div>
      {recording && isPlayableItem(recording) && (
        <Button variant="ghost" size="icon" className="size-9 shrink-0" aria-label={`Play ${title}`} onClick={() => playItems([recording], 0, { blendId: blend.id })}>
          <Play aria-hidden />
        </Button>
      )}
    </li>
  );
}

function Contributions({ data }: { data: Influence }) {
  const others = data.contributions.others;
  return (
    <Section id="influence-people" title="What each person brought in" description="Only people who show their name and numbers are named." testId="influence-people">
      <div className="overflow-x-auto">
        <table className="w-full min-w-[22rem] text-sm">
          <caption className="sr-only">What each person brought in</caption>
          <thead>
            <tr className="border-b text-left text-muted-foreground">
              <th scope="col" className="py-2 pr-4 font-medium">
                Person
              </th>
              <th scope="col" className="py-2 pr-4 text-right font-medium">
                Confirmed
              </th>
              <th scope="col" className="py-2 text-right font-medium">
                May have
              </th>
            </tr>
          </thead>
          <tbody>
            {data.contributions.people.map((row, i) => (
              <tr key={i} className="border-b last:border-0">
                <th scope="row" className="py-2 pr-4 text-left font-normal">
                  <Person person={row.person} />
                </th>
                <td className="py-2 pr-4 text-right tabular-nums">{row.confirmed.toLocaleString("en-US")}</td>
                <td className="py-2 text-right tabular-nums">{row.inferred.toLocaleString("en-US")}</td>
              </tr>
            ))}
            {others && (
              <tr>
                <th scope="row" className="py-2 pr-4 text-left font-normal text-muted-foreground">
                  {others.participants === 1 ? "1 other person" : `${others.participants.toLocaleString("en-US")} other people`}
                </th>
                <td className="py-2 pr-4 text-right tabular-nums">{Number(others.confirmed ?? 0).toLocaleString("en-US")}</td>
                <td className="py-2 text-right tabular-nums">{Number(others.inferred ?? 0).toLocaleString("en-US")}</td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </Section>
  );
}

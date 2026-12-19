"use client";

/**
 * Sonara Insights (Phase 43, 58.12): `/insights/albums/unfinished`: albums that were started and not yet heard to the end,
 * with what is left of each. It is about everything that is known, so it has no period.
 */
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Disc3 } from "lucide-react";
import Link from "next/link";
import { useRef } from "react";
import { PageIntro } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { EmptyState } from "@/components/ui/states";
import { retryInsights } from "@/lib/insights/api";
import { playedApi, playedKeys } from "@/lib/insights/w2/api";
import type { UnfinishedAlbums as Albums } from "@/lib/insights/w2/types";
import { heardText, plural, shareText } from "@/lib/insights/w2/words";
import { formatCount } from "@/lib/stats/stats";
import { ExplainButton } from "../methodology";
import { BackLink, Lead, MusicList, Notes, PageBody, Pager } from "../w2/parts";
import { pageOf, useAddress } from "../w2/use-address";
import { usePlayFromHere } from "../w2/use-play";
import { albumRow } from "./heard-albums";

const ROWS = 50;
const ORDERS = ["closest", "most_plays", "least_heard"] as const;
const ORDER_LABELS: Record<(typeof ORDERS)[number], string> = { closest: "Almost finished", most_plays: "Most plays", least_heard: "Least heard" };

export function UnfinishedAlbums() {
  const address = useAddress();
  const page = pageOf(address);
  const order = address.one("order", ORDERS);
  const ask = { order, limit: ROWS, offset: (page - 1) * ROWS };
  const query = useQuery({ queryKey: playedKeys.unfinished(ask), queryFn: () => playedApi.unfinished(ask), staleTime: 60_000, retry: retryInsights, placeholderData: keepPreviousData });
  return (
    <div className="grid min-w-0 grid-cols-1 gap-6" data-testid="insights-unfinished-albums">
      <div className="grid gap-4">
        <BackLink href="/insights/albums">Albums</BackLink>
        <PageIntro title="Albums you haven’t finished" description="Albums in the library with tracks you have heard to the end and tracks you haven’t." />
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <SelectField
          aria-label="Order by"
          className="w-48"
          value={order}
          onValueChange={(next) => address.set({ order: next === ORDERS[0] ? null : next, page: null })}
          options={ORDERS.map((o) => ({ value: o, label: query.data?.orders.find((s) => s.id === o)?.label ?? ORDER_LABELS[o] }))}
        />
        <ExplainButton term="album_in_full" label="Heard in full" />
      </div>
      <PageBody query={query} title="your albums">
        {(data) => <Body data={data} page={page} href={(n) => address.href({ page: n === 1 ? null : String(n) })} />}
      </PageBody>
    </div>
  );
}

function Body({ data, page, href }: { data: Albums; page: number; href: (page: number) => string }) {
  const players = usePlayFromHere();
  const top = useRef<HTMLParagraphElement>(null);
  const offset = (page - 1) * ROWS;
  const full = data.heard_in_full > 0 ? `You have heard ${plural(data.heard_in_full, "album")} in full.` : "";
  const unsure = data.not_known > 0 ? `Of ${plural(data.not_known, "more album", "more albums")} it isn’t known whether you heard everything, because imported plays don’t say how they ended.` : "";
  if (data.total === 0)
    return (
      <EmptyState
        icon={Disc3}
        title="No unfinished albums"
        description={[full || "An album is here once you have heard some of its tracks to the end.", unsure].filter(Boolean).join(" ")}
        action={
          <Button asChild variant="outline">
            <Link href="/insights/albums">See the albums you played</Link>
          </Button>
        }
      />
    );
  return (
    <>
      <Lead testId="unfinished-lead">
        {plural(data.total, "album")} {data.total === 1 ? "is" : "are"} heard in part. {full}
      </Lead>
      <div className="grid gap-3">
        <p ref={top} tabIndex={-1} className="scroll-mt-24 text-sm text-muted-foreground outline-none" role="status">
          {data.items.length === 0 ? "Nothing more." : `${formatCount(offset + 1)} to ${formatCount(offset + data.items.length)} of ${formatCount(data.total)}`}
        </p>
        <MusicList
          label="Unfinished albums"
          testId="unfinished-albums"
          busy={players.busy}
          rows={data.items.map((a) => {
            const key = a.id ?? a.label;
            return {
              ...albumRow(a, null),
              key,
              value: a.share_heard !== null ? `${shareText(a.share_heard)} heard` : plural(a.plays, "play"),
              note: `${heardText(a)}. ${plural(a.plays, "play")}.`,
              playLabel: `Play the ${plural(a.unfinished.length, "track")} of ${a.label} you haven’t heard to the end`,
              onPlay: a.unfinished.length ? () => void players.tracks(a.unfinished, a.unfinished[0]) : undefined,
              busy: a.unfinished.length ? players.busy === a.unfinished[0] : false,
            };
          })}
        />
        <Pager page={page} size={ROWS} next={data.next_offset !== null} href={href} focus={() => top.current?.focus()} />
      </div>
      <Notes warnings={data.warnings}>{unsure || undefined}</Notes>
    </>
  );
}

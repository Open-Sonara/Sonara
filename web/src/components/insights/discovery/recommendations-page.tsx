"use client";

/**
 * Sonara Insights (Phase 43, 58.15): `/insights/discovery/recommendations`: what Sonara recommended and what became of it, by
 * algorithm, place or service (`?by=`), each rate beside the number of recordings it rests on. Not chosen is not disliked.
 * Somebody can let this steer later recommendations; until they turn that on, it changes nothing.
 */
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Lightbulb } from "lucide-react";
import type { ReactNode } from "react";
import { toast } from "sonner";
import { Segmented } from "@/components/settings/storage/storage-parts";
import { SwitchRow } from "@/components/ui/form-field";
import { EmptyState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { errorMessage } from "@/lib/api/errors";
import { useGuestDemo } from "@/lib/auth/use-demo";
import { retryInsights } from "@/lib/insights/api";
import { useInsightsStatus, useSaveInsightsPreferences } from "@/lib/insights/use-insights";
import { playedKeys, tasteApi } from "@/lib/insights/w2/api";
import type { Recommendations, RecommendationsGroup } from "@/lib/insights/w2/types";
import { inDays, plural, shareText } from "@/lib/insights/w2/words";
import { formatCount, formatDay } from "@/lib/stats/stats";
import { ExplainButton } from "../methodology";
import { Note, SettingsLink } from "../parts";
import { useInsightsView } from "../use-view";
import { BehindNumbers, comparedNumber, Facts, type KeyNumber, KeyNumbers, Lead, Notes, Opens, PageBody, Part, Quiet, useBehind } from "../w2/parts";
import { useAddress } from "../w2/use-address";
import { DiscoveryFrame } from "./frame";

export function RecommendationsPage() {
  const view = useInsightsView("listening");
  const { period, compare } = view;
  const ask = { period, compare };
  const query = useQuery({ queryKey: playedKeys.recommendations(ask), queryFn: () => tasteApi.recommendations(ask), enabled: view.ask !== null, staleTime: 60_000, retry: retryInsights, placeholderData: keepPreviousData });
  return (
    <DiscoveryFrame current="recommendations" description="What Sonara recommended to you, and what became of it." view={view}>
      <PageBody query={query} title="your recommendations">
        {(data) => (
          <BehindNumbers period={period}>
            <Body data={data} />
          </BehindNumbers>
        )}
      </PageBody>
    </DiscoveryFrame>
  );
}

const numberIn = (data: Recommendations, key: string): number => data.totals[key]?.value ?? 0;

function leadOf(data: Recommendations): string {
  const days = inDays(data.period);
  const shown = numberIn(data, "shown");
  const chosen = numberIn(data, "selected");
  const offered = numberIn(data, "offered");
  const taken = Math.max(0, shown - numberIn(data, "not_chosen"));
  if (shown > 0) return `You were shown ${plural(shown, "recommended recording")}${days ? ` ${days}` : ""} and chose ${taken === 0 ? "none" : formatCount(taken)} of them.`;
  return `Sonara recommended ${plural(offered, "recording")}${days ? ` ${days}` : ""}${chosen > 0 ? `, and you started ${formatCount(chosen)} of them from there` : ""}.`;
}

/** Nothing is remembered: why, and what to do about it. */
function Recording({ data }: { data: Recommendations }) {
  const { on, server } = data.recording;
  // (the frame of the page says so already)
  const history = useInsightsStatus().data?.recording !== false;
  if (!history) return null;
  if (!server)
    return (
      <Note testId="recommendations-server-off">
        <span>An administrator turned off remembering what was recommended, so nothing new is added here.</span>
      </Note>
    );
  if (!on)
    return (
      <Note testId="recommendations-off">
        <span>
          Sonara doesn’t remember what it recommends to you, so nothing new is added here. <SettingsLink>Turn it on in the settings</SettingsLink>
        </span>
      </Note>
    );
  return null;
}

function Body({ data }: { data: Recommendations }) {
  const behind = useBehind();
  const { recording, totals: t } = data;
  const number = (key: string, label: string, unit: string, more: Partial<KeyNumber> = {}): KeyNumber[] => (t[key] ? [comparedNumber(key, label, unit, t[key], more)] : []);
  if (numberIn(data, "offered") === 0)
    return (
      <>
        <Recording data={data} />
        <EmptyState
          icon={Lightbulb}
          title={recording.since === null ? "No recommendations are remembered yet" : "Nothing was recommended in these days"}
          description={recording.since === null ? "This page fills as you use mixes, radio, Discover and the other places that recommend music." : `Recommendations are remembered since ${formatDay(recording.since)}. Choose days after that.`}
        />
        <Learning data={data} />
      </>
    );
  const missed = data.unsuccessful;
  return (
    <>
      <Recording data={data} />
      <Lead testId="recommendations-lead">{leadOf(data)}</Lead>
      <KeyNumbers
        testId="recommendations-numbers"
        comparison={data.comparison}
        items={[
          ...number("offered", "Recommended", "tracks", { term: "offered" }),
          ...number("shown", "Shown to you", "tracks", { term: "shown" }),
          ...number("selected", "Chosen", "tracks", { term: "selected" }),
          ...number("chosen_rate", "Share chosen", "percent", { term: "chosen_rate", missing: `Fewer than ${data.needs} shown` }),
          ...number("first_listens", "First listens", "tracks"),
        ]}
      />
      <Groups data={data} />
      <Part title="What became of them" description={`Within ${data.within_days} days.`} testId="recommendations-outcomes">
        <Facts
          label="What became of them"
          items={[
            { key: "completed", label: "Played to the end", value: formatCount(numberIn(data, "completed")), note: t.completed_rate?.value === null ? undefined : `${shareText(t.completed_rate?.value)} of those you played.` },
            { key: "repeated", label: "Played again", value: formatCount(numberIn(data, "repeated")) },
            { key: "liked", label: "Liked", value: formatCount(numberIn(data, "liked")) },
            { key: "added", label: "Added to a playlist", value: formatCount(numberIn(data, "added")) },
            { key: "acquired", label: "Came into the library", term: "acquired", value: formatCount(numberIn(data, "acquired")) },
            { key: "skipped", label: "Skipped", term: "recommendation_skips", value: formatCount(numberIn(data, "skipped")), note: "A skip says nothing about whether you like a song." },
            { key: "hidden", label: "Hidden by you", value: formatCount(numberIn(data, "hidden")) },
            {
              key: "not_chosen",
              label: "Shown, not chosen",
              term: "not_chosen",
              value: (
                <Opens label={`${plural(missed.tracks ?? 0, "recording")} shown and not chosen: show them`} onOpen={missed.tracks ? () => behind.drill("Shown, not chosen", missed.drill, "Recommendations") : null}>
                  {missed.tracks === null ? "Not known" : formatCount(missed.tracks)}
                </Opens>
              ),
            },
          ]}
        />
      </Part>
      <Learning data={data} />
      <Notes warnings={data.warnings}>
        {recording.since ? `Remembered since ${formatDay(recording.since)}.` : ""} After {recording.kept_days} days only sums are kept{data.older_are_sums ? ", so what is behind some of these numbers can’t be listed any more" : ""}.
      </Notes>
    </>
  );
}

const BY = ["algorithms", "places", "providers"] as const;
const BY_LABELS: Record<(typeof BY)[number], string> = { algorithms: "List", places: "Place", providers: "Service" };
const TH = "py-2 pl-4 text-right font-medium";

function Groups({ data }: { data: Recommendations }) {
  const address = useAddress();
  const behind = useBehind();
  const by = address.one("by", BY);
  const groups = data[by];
  // Radio and autoplay put songs straight into the queue: there is no list that could have been looked at.
  const quiet = groups.some((g) => !g.has_list);
  return (
    <Part
      title="Which recommendations you chose"
      description={`A share stands here once ${data.needs} recordings were shown.${quiet ? " Radio and autoplay start songs by themselves, so nothing of theirs is shown or chosen first." : ""}`}
      actions={<Segmented label="By" value={by} options={BY.map((b) => ({ value: b, label: BY_LABELS[b] }))} onChange={(next) => address.set({ by: next === BY[0] ? null : next })} testId="recommendations-by" />}
      testId="recommendations-groups"
    >
      <div className="@container min-w-0 rounded-2xl border bg-card px-4 py-1">
        <table className="w-full text-left text-sm">
          <caption className="sr-only">Recommendations by {BY_LABELS[by].toLowerCase()}</caption>
          <thead className="border-b text-xs text-muted-foreground">
            <tr>
              <th scope="col" className="py-2 font-medium">
                {BY_LABELS[by]}
              </th>
              <th scope="col" className={TH}>
                Chosen
              </th>
              <th scope="col" className={`${TH} @max-lg:hidden`}>
                Played to the end
              </th>
              <th scope="col" className={`${TH} @max-lg:hidden`}>
                Liked
              </th>
              <th scope="col" className={`${TH} @max-2xl:hidden`}>
                First listens
              </th>
            </tr>
          </thead>
          <tbody className="tabular-nums">
            {groups.map((g) => (
              <GroupRow key={g.id} group={g} needs={data.needs} onOpen={() => behind.drill(g.label, g.drill, "Recommendations")} />
            ))}
          </tbody>
        </table>
      </div>
    </Part>
  );
}

/** A rate, or the count it is too small for. */
function Rate({ rate, count, of }: { rate: number | null; count: number; of: string }) {
  if (rate === null) return <>{formatCount(count)}</>;
  return (
    <>
      {shareText(rate)}
      <span className="block text-xs text-muted-foreground">{of}</span>
    </>
  );
}

function GroupRow({ group: g, needs, onOpen }: { group: RecommendationsGroup; needs: number; onOpen: () => void }) {
  const under: ReactNode = g.has_list ? `${formatCount(g.shown ?? 0)} shown of ${formatCount(g.offered)}` : `${plural(g.offered, "recording")} started by it`;
  return (
    <tr className="border-b last:border-b-0" data-testid="recommendations-group">
      <th scope="row" className="py-2.5 font-medium">
        <Opens label={`${g.label}: show the recordings`} onOpen={onOpen}>
          {g.label}
        </Opens>
        <span className="block text-xs font-normal text-muted-foreground">
          {under}
          {g.versions.length > 1 && `, versions ${g.versions.join(", ")} of it`}
        </span>
        <span className="block text-xs font-normal text-muted-foreground @lg:hidden">
          {formatCount(g.completed)} played to the end, {formatCount(g.liked)} liked
        </span>
      </th>
      <td className="py-2.5 pl-4 text-right align-top">
        {g.has_list ? (
          <Rate rate={g.chosen_rate} count={g.selected} of={`${formatCount(Math.max(0, (g.shown ?? 0) - (g.not_chosen ?? 0)))} of ${formatCount(g.shown ?? 0)}`} />
        ) : (
          <span className="text-muted-foreground" title={`Nothing is shown first, and it takes ${needs} shown`}>
            None to choose
          </span>
        )}
      </td>
      <td className="py-2.5 pl-4 text-right align-top @max-lg:hidden">
        <Rate rate={g.completed_rate} count={g.completed} of={`${formatCount(g.completed)} of ${formatCount(g.played)} played`} />
      </td>
      <td className="py-2.5 pl-4 text-right align-top @max-lg:hidden">
        <Rate rate={g.liked_rate} count={g.liked} of={`${formatCount(g.liked)} of ${formatCount(g.played)} played`} />
      </td>
      <td className="py-2.5 pl-4 text-right align-top @max-2xl:hidden">{formatCount(g.first_listens)}</td>
    </tr>
  );
}

/** Off until somebody turns it on, with exactly what it changes. */
function Learning({ data }: { data: Recommendations }) {
  const guest = useGuestDemo();
  const save = useSaveInsightsPreferences();
  const { on, server, learning } = data.recording;
  const shown = save.isPending ? (save.variables?.learn_from_outcomes ?? learning) : learning;
  return (
    <Part title="Use this to improve recommendations" testId="recommendations-learning">
      <div className="grid gap-3 rounded-2xl border bg-card p-4 md:p-5">
        <SwitchRow
          className="py-0"
          title="Let this steer what is recommended to me"
          description={shown ? "On. You can turn it off at any time." : "Off. Nothing on this page changes what you are recommended."}
          control={(c) => (
            <Switch
              {...c}
              checked={shown}
              disabled={save.isPending || Boolean(guest) || (!learning && !(on && server))}
              onCheckedChange={(learn_from_outcomes) => save.mutate({ learn_from_outcomes }, { onError: (e) => toast.error(errorMessage(e, "Couldn’t change it.")) })}
            />
          )}
        />
        <ul className="grid gap-1 pl-5 text-sm text-pretty text-muted-foreground [list-style:disc]">
          <li>A list that was on your screen for two weeks or more, with 100 recordings or more, and from which you chose nothing in 60 days, gets half the room. It stays visible, and one choice gives it its room back.</li>
          <li>One skip weighs less, and it takes two to keep a song out of recommendations for a while.</li>
          <li>Likes, ratings, what you hid and the artists you follow count as they always do. It only concerns you, never anybody else on this server.</li>
        </ul>
        {!(on && server) && !learning && <p className="text-sm text-muted-foreground">It needs recommendations to be remembered first.</p>}
      </div>
    </Part>
  );
}

"use client";

/**
 * Sonara Blend (Phase 42), W2: `/blends/[id]/votes`, votes and suggestions. How this Blend decides (its rule, how many
 * votes decide, how long voting stays open, whether votes can be cast without a name), the suggestions open and decided,
 * and what is left out of it, yours and the Blend's.
 */
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useBlend } from "@/components/blend/blend-shell";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { retryBlends } from "@/lib/blend/api";
import type { BlendOptions } from "@/lib/blend/types";
import { useBlendOptions } from "@/lib/blend/use-blends";
import { APPLIES_TO_TEXT, votesApi, voteKeys, type VoteRule } from "@/lib/blend/votes";
import { ClosedNote, PageSection, QueryProblem } from "../music/page-parts";
import { LeftOut } from "./left-out";
import { SuggestionList } from "./suggestions";

/** The rule in sentences, for the person asking. */
export function ruleSentences(rule: VoteRule, options: Pick<BlendOptions, "veto_rules"> | undefined): string[] {
  if (!rule.enabled || rule.rule === "none") {
    return ["This Blend doesn’t vote on tracks. Likes, dislikes and “more or less like this” still steer the next playlists."];
  }
  const label = options?.veto_rules.find((r) => r.id === rule.rule);
  const out: string[] = [];
  if (label) out.push(label.description ? `${label.label}: ${label.description}` : `${label.label}.`);
  out.push(APPLIES_TO_TEXT[rule.applies_to]);
  if (rule.needed > 0) {
    const people = rule.eligible === 1 ? "1 person votes" : `${rule.eligible.toLocaleString("en-US")} people vote`;
    const votes = rule.needed === 1 ? "1 vote decides" : `${rule.needed.toLocaleString("en-US")} votes decide`;
    out.push(`${people}; ${votes}.`);
  }
  if (rule.open_days > 0) out.push(`Voting stays open for ${rule.open_days === 1 ? "1 day" : `${rule.open_days} days`}.`);
  if (rule.anonymous.always) out.push("Your votes here never carry your name, and they count with the next update.");
  else if (rule.anonymous.allowed) out.push(`You can vote without your name; such a vote counts with the next update.${rule.anonymous.note ? ` ${rule.anonymous.note}` : ""}`);
  else out.push("Votes here carry the name of who cast them, as far as each person shows it.");
  if (!rule.can_react) out.push("You don’t vote in this Blend.");
  return out;
}

export function BlendVotesPage() {
  const blend = useBlend();
  const options = useBlendOptions().data;
  const votes = useQuery({ queryKey: voteKeys.playlist(blend.id), queryFn: () => votesApi.votes(blend.id), retry: retryBlends });
  const [tab, setTab] = useState<"open" | "decided">("open");
  const rule = votes.data?.rule ?? null;
  return (
    <div className="grid min-w-0 gap-8">
      <ClosedNote blend={blend} />
      <PageSection title="How this Blend decides" headingId="blend-rule-heading" testId="blend-rule">
        {votes.isPending ? (
          <Skeleton className="h-16 max-w-2xl" />
        ) : votes.isError ? (
          <QueryProblem error={votes.error} title="Couldn’t load this Blend’s voting rule" onRetry={() => void votes.refetch()} />
        ) : (
          <ul className="grid max-w-2xl gap-1 text-sm text-pretty">
            {ruleSentences(votes.data.rule, options).map((s) => (
              <li key={s}>{s}</li>
            ))}
          </ul>
        )}
      </PageSection>
      <PageSection title="Suggestions" headingId="blend-suggestions-heading" testId="blend-suggestions">
        <Tabs value={tab} onValueChange={(v) => setTab(v as "open" | "decided")}>
          <TabsList>
            <TabsTrigger value="open">Open</TabsTrigger>
            <TabsTrigger value="decided">Decided</TabsTrigger>
          </TabsList>
          <TabsContent value="open" className="pt-3">
            <SuggestionList blend={blend} status="open" rule={rule} />
          </TabsContent>
          <TabsContent value="decided" className="pt-3">
            <SuggestionList blend={blend} status="decided" rule={rule} />
          </TabsContent>
        </Tabs>
      </PageSection>
      <LeftOut blend={blend} />
    </div>
  );
}

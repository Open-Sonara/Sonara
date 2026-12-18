"use client";

/**
 * Sonara Blend (Phase 42), W2: suggestions, open and decided (`GET /blends/{id}/suggestions`): what was suggested, by
 * whom when they show their name, their note, how the vote stands (in totals, never who voted without their name),
 * how many more votes are needed and when voting ends; approve, turn down or vote (without your name where the Blend
 * allows it), and withdraw your own.
 */
import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Check, Play, Undo2, X } from "lucide-react";
import { useId, useState } from "react";
import { toast } from "sonner";
import { Person } from "@/components/blend/shared/person";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import { ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { retryBlends } from "@/lib/blend/api";
import { isPlayableItem, playItems } from "@/lib/blend/items";
import { blendKeys } from "@/lib/blend/keys";
import type { BlendDetail } from "@/lib/blend/types";
import { canChooseAnonymous, neededText, suggestionStatusText, totalsText, votesApi, voteKeys, type Suggestion, type VoteRule } from "@/lib/blend/votes";
import { formatDate } from "@/lib/utils/format";
import { isClosed, QueryProblem } from "../music/page-parts";
import { problemText } from "../playlist/track-dialogs";
import { itemTitle } from "./ballot";

export function SuggestionList({ blend, status, rule }: { blend: BlendDetail; status: "open" | "decided"; rule: VoteRule | null }) {
  const list = useInfiniteQuery({
    queryKey: voteKeys.suggestions(blend.id, status),
    queryFn: ({ pageParam }) => votesApi.suggestions(blend.id, status, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    retry: retryBlends,
  });
  if (list.isPending) return <ListSkeleton rows={3} />;
  if (list.isError) return <QueryProblem error={list.error} title="Couldn’t load the suggestions" onRetry={() => void list.refetch()} />;
  const items = list.data.pages.flatMap((p) => p.items);
  const hidden = list.data.pages[0]?.hidden ?? 0;
  const byVote = list.data.pages[0]?.by_vote ?? false;
  return (
    <div className="grid gap-3">
      {items.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          {status === "open"
            ? blend.access.suggest && !isClosed(blend)
              ? "Nothing waits for a decision. Suggest a track from the playlist’s “Suggest tracks”, or another version from a track’s menu."
              : "Nothing waits for a decision."
            : "Nothing was decided yet."}
        </p>
      ) : (
        <ul className="grid gap-3" aria-label={status === "open" ? "Open suggestions" : "Decided suggestions"} data-testid={`blend-suggestions-${status}`}>
          {items.map((s) => (
            <SuggestionCard key={s.id} blend={blend} suggestion={s} rule={rule} byVote={byVote} />
          ))}
        </ul>
      )}
      {hidden > 0 && <p className="text-xs text-muted-foreground">{hidden === 1 ? "1 suggestion is" : `${hidden.toLocaleString("en-US")} suggestions are`} about music your library restrictions hide.</p>}
      {list.hasNextPage && (
        <Button variant="outline" size="sm" className="justify-self-start" disabled={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>
          {list.isFetchingNextPage ? "Loading…" : "Show more"}
        </Button>
      )}
    </div>
  );
}

/** Who suggested it, as the Blend shows it to you. */
function ByLine({ suggestion }: { suggestion: Suggestion }) {
  const when = formatDate(suggestion.created_at);
  if (!suggestion.by) return <span>Suggested {when}, without a name</span>;
  return (
    <span className="inline-flex flex-wrap items-center gap-1">
      Suggested by <Person person={suggestion.by} /> on {when}
    </span>
  );
}

function SuggestionCard({ blend, suggestion: s, rule, byVote }: { blend: BlendDetail; suggestion: Suggestion; rule: VoteRule | null; byVote: boolean }) {
  const ids = useId();
  const queryClient = useQueryClient();
  const [anonymous, setAnonymous] = useState(rule?.anonymous.always ?? false);
  const open = s.status === "pending";
  const closed = isClosed(blend);
  // Voted on here: an open one gets votes; a decided one shows them when the votes decided it (`by_vote`)
  const voting = byVote && (open || s.by_vote);
  const you = s.votes.you;
  const after = (message: string) => {
    toast.success(message);
    void queryClient.invalidateQueries({ queryKey: blendKeys.votes(blend.id) });
    void queryClient.invalidateQueries({ queryKey: blendKeys.tracks(blend.id) });
  };
  const decide = useMutation({
    mutationFn: async (what: "approve" | "reject" | "withdraw" | "take-back") => {
      if (what === "withdraw") return votesApi.withdraw(blend.id, s.id);
      if (what === "take-back") {
        await votesApi.feedback(blend.id, { recording_key: s.item.key, aspect: "approval", value: null });
        return s;
      }
      return what === "approve" ? votesApi.approve(blend.id, s.id, voting && anonymous) : votesApi.reject(blend.id, s.id, voting && anonymous);
    },
    onSuccess: (row, what) => {
      if (what === "withdraw") return after("Your suggestion is withdrawn.");
      if (what === "take-back") return after("Your vote is taken back.");
      if (row.status === "approved") return after("Approved: it’s in the playlist.");
      if (row.status === "rejected") return after("Turned down.");
      after(row.votes.you.pending ? "Your vote is saved. It counts with the next update." : "Your vote is saved.");
    },
    onError: (error) => toast.error(problemText(error, "Couldn’t do that.")),
  });
  const totals = totalsText(s.votes.totals);
  const needed = rule && open ? neededText(s.votes, rule) : null;
  const canVote = voting && open && !closed && Boolean(rule?.can_approve);
  const canDecide = !voting && open && !closed && s.can_decide;
  const title = itemTitle(s.item);
  return (
    <li className="grid min-w-0 gap-2 rounded-xl border p-3 sm:p-4" data-testid="blend-suggestion">
      <div className="flex min-w-0 flex-wrap items-start justify-between gap-2">
        <div className="grid min-w-0 gap-0.5">
          <p className="text-sm font-medium break-words">{title}</p>
          <p className="text-xs text-muted-foreground">
            {s.kind === "version" && s.replaces ? `Another version, in place of “${itemTitle(s.replaces)}”` : "A track for the playlist"} · {s.item.availability.label}
          </p>
        </div>
        <ToneBadge tone={s.status === "approved" ? "good" : s.status === "rejected" ? "bad" : "neutral"}>{suggestionStatusText(s.status)}</ToneBadge>
      </div>
      <div className="grid gap-1 text-xs text-muted-foreground">
        <ByLine suggestion={s} />
        {s.note && <p className="text-sm text-foreground text-pretty">“{s.note}”</p>}
        {open && s.closes_at && <p>Voting ends {formatDate(s.closes_at)}.</p>}
        {(totals || needed) && <p>{[totals ? `${totals}.` : null, needed].filter(Boolean).join(" ")}</p>}
        {!open && s.decided_at && (
          <p className="inline-flex flex-wrap items-center gap-1">
            {suggestionStatusText(s.status)} on {formatDate(s.decided_at)}
            {s.status === "approved" && s.decided_by && (
              <>
                {" "}by <Person person={s.decided_by} />
              </>
            )}
            {s.by_vote ? ", by vote" : ""}.
          </p>
        )}
        {voting && you.approval && (
          <p>
            You {you.approval === "approve" ? "approve" : "voted against"}
            {you.anonymous ? ", without your name" : ""}.{" "}
            {you.pending && (
              <span className="font-medium text-foreground" data-testid="blend-vote-pending">
                Counts with the next update.
              </span>
            )}
          </p>
        )}
      </div>
      {(canVote || canDecide || (s.can_withdraw && open && !closed) || isPlayableItem(s.item)) && (
        <div className="flex flex-wrap items-center gap-2">
          {isPlayableItem(s.item) && (
            <Button variant="ghost" size="sm" onClick={() => playItems([s.item], 0, { blendId: blend.id })} aria-label={`Play ${title}`}>
              <Play aria-hidden /> Play
            </Button>
          )}
          {canVote && (
            <>
              <Button
                variant={you.approval === "approve" ? "secondary" : "outline"}
                size="sm"
                aria-pressed={you.approval === "approve"}
                disabled={decide.isPending}
                onClick={() => decide.mutate(you.approval === "approve" ? "take-back" : "approve")}
              >
                <Check aria-hidden /> Approve
              </Button>
              <Button
                variant={you.approval === "reject" ? "secondary" : "outline"}
                size="sm"
                aria-pressed={you.approval === "reject"}
                disabled={decide.isPending}
                onClick={() => decide.mutate(you.approval === "reject" ? "take-back" : "reject")}
              >
                <X aria-hidden /> Vote against
              </Button>
              {rule && canChooseAnonymous(rule) && (
                <div className="flex items-start gap-2">
                  <Checkbox id={`${ids}-anon`} checked={anonymous} onCheckedChange={(v) => setAnonymous(v === true)} aria-describedby={rule.anonymous.note ? `${ids}-anon-note` : undefined} className="mt-0.5" />
                  <div className="grid gap-0.5">
                    <Label htmlFor={`${ids}-anon`} className="font-normal">
                      Without my name
                    </Label>
                    {rule.anonymous.note && (
                      <p id={`${ids}-anon-note`} className="text-xs text-muted-foreground" data-testid="blend-anonymous-note">
                        {rule.anonymous.note}
                      </p>
                    )}
                  </div>
                </div>
              )}
            </>
          )}
          {canDecide && (
            <>
              <Button size="sm" disabled={decide.isPending} onClick={() => decide.mutate("approve")}>
                <Check aria-hidden /> Approve
              </Button>
              <Button variant="outline" size="sm" disabled={decide.isPending} onClick={() => decide.mutate("reject")}>
                <X aria-hidden /> Turn down
              </Button>
            </>
          )}
          {s.can_withdraw && open && !closed && (
            <Button variant="ghost" size="sm" disabled={decide.isPending} onClick={() => decide.mutate("withdraw")}>
              <Undo2 aria-hidden /> Withdraw
            </Button>
          )}
        </div>
      )}
    </li>
  );
}

"use client";

/**
 * Sonara Blend (Phase 42), W2: votes on one recording of a Blend. `BallotLine` is what sits under a track: how it stands
 * in totals (never who voted without their name), your own vote with "Counts with the next update" while it waits, how
 * many more votes decide, when voting ends, the notes people wrote, and quick Like, Dislike, Veto and Approve buttons
 * where the Blend's rule has them. `SayDialog` is everything at once: a reaction, more or less like it, a veto, a vote
 * on a proposal, "without my name" (with the note for small groups) and "also use this for my own recommendations".
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Ban, Check, ThumbsDown, ThumbsUp, X } from "lucide-react";
import { useId, useState } from "react";
import { toast } from "sonner";
import { Person } from "@/components/blend/shared/person";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { errorMessage } from "@/lib/api/errors";
import { blendKeys } from "@/lib/blend/keys";
import type { BlendItem } from "@/lib/blend/types";
import {
  appliedText,
  canChooseAnonymous,
  neededText,
  REACTIONS,
  stateText,
  STEERS,
  totalsText,
  votesApi,
  type Aspect,
  type Ballot,
  type FeedbackBody,
  type Note,
  type Reaction,
  type Steer,
  type VoteRule,
  type VoteValue,
} from "@/lib/blend/votes";
import { formatDate } from "@/lib/utils/format";
import { cn } from "@/lib/utils";

/** The title of a Blend item for labels ("Song by Artist"). */
export function itemTitle(item: BlendItem): string {
  const title = item.track?.title || item.reference?.title || "Unknown track";
  const artist = item.track?.artists.map((a) => a.name).join(", ") || item.reference?.artist || "";
  return artist ? `${title} by ${artist}` : title;
}

/** Send votes and refresh what they change. Each call is one aspect; the dialog sends several in a row. */
export function useFeedback(blendId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (bodies: FeedbackBody[]) => {
      let last = null;
      for (const body of bodies) last = await votesApi.feedback(blendId, body);
      return last;
    },
    onSuccess: (answer, bodies) => {
      const applied = appliedText(answer?.applied_globally ?? null);
      if (answer?.you.pending) toast.success("Saved. It counts with the next update.", { description: applied ?? undefined });
      else if (applied) toast.success(applied);
      void queryClient.invalidateQueries({ queryKey: blendKeys.votes(blendId) });
      // a veto or a vote that decides acts on the playlist at once
      if (bodies.some((b) => b.aspect === "veto" || b.aspect === "approval")) {
        void queryClient.invalidateQueries({ queryKey: blendKeys.tracks(blendId) });
        void queryClient.invalidateQueries({ queryKey: blendKeys.discoveries(blendId) });
      }
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save your vote.")),
  });
}

/** What the person may say about this recording under the Blend's rule. */
export function canSay(rule: VoteRule | null | undefined, ballot: Ballot | null | undefined): { react: boolean; veto: boolean; approve: boolean } {
  if (!rule) return { react: false, veto: false, approve: false };
  const votable = ballot?.votable ?? false;
  return {
    react: rule.can_react,
    veto: rule.can_veto && votable,
    approve: rule.can_approve && votable && (ballot?.state === "open" || ballot?.you.approval !== null),
  };
}

const VALUE_WORDS: Record<string, string> = {
  like: "likes it",
  love: "loves it",
  dislike: "dislikes it",
  skip: "skips it",
  more: "wants more like it",
  less: "wants less like it",
  veto: "vetoed it",
  approve: "approves",
  reject: "voted against",
};

/** "Ana likes it, wants more like it" for the people who voted with their name. */
function namedText(named: Ballot["named"][number]): string {
  return [named.reaction, named.steer, named.veto, named.approval]
    .filter((v): v is NonNullable<typeof v> => v !== null)
    .map((v) => VALUE_WORDS[v])
    .join(", ");
}

const YOUR_WORDS: Record<string, string> = {
  like: "like it",
  love: "love it",
  dislike: "dislike it",
  skip: "skip it",
  more: "want more like it",
  less: "want less like it",
  veto: "vetoed it",
  approve: "approve",
  reject: "voted against",
};

/** "You like it, want more like it, without your name." (null: you said nothing). */
export function yourText(ballot: Pick<Ballot, "you">): string | null {
  const said = [ballot.you.reaction, ballot.you.steer, ballot.you.veto, ballot.you.approval].filter((v): v is NonNullable<typeof v> => v !== null);
  if (said.length === 0) return null;
  return `You ${said.map((v) => YOUR_WORDS[v]).join(", ")}${ballot.you.anonymous ? ", without your name" : ""}.`;
}

/** A sentence ends with a period. */
const sentence = (text: string) => (/[.!?]$/.test(text) ? text : `${text}.`);

export interface BallotLineProps {
  item: BlendItem;
  ballot: Ballot | null | undefined;
  rule: VoteRule | null | undefined;
  notes?: readonly Note[];
  /** Open the full dialog (with the veto, or a vote on a proposal, chosen). */
  onSay?: (preset?: Partial<SayChoice>) => void;
  /** The quick buttons (false: only the words). */
  quick?: boolean;
  blendId: string;
  className?: string;
}

/** Under a track: how it stands, what you said, and the quick votes. */
export function BallotLine({ item, ballot, rule, notes = [], onSay, quick = true, blendId, className }: BallotLineProps) {
  const send = useFeedback(blendId);
  const may = canSay(rule, ballot);
  const title = item.track?.title || item.reference?.title || "this track";
  const you = ballot?.you;
  const toggle = (aspect: Aspect, value: VoteValue, now: string | null) =>
    send.mutate([{ recording_key: item.key, aspect, value: now === value ? null : value, anonymous: you?.anonymous ?? rule?.anonymous.always ?? false }]);
  const words = ballot ? [stateText(ballot.state), totalsText(ballot.totals), rule ? neededText(ballot, rule) : null].filter(Boolean) : [];
  const mine = ballot ? yourText(ballot) : null;
  const closes = ballot?.state === "open" && ballot.closes_at ? `Voting ends ${formatDate(ballot.closes_at)}.` : null;
  const showQuick = quick && (may.react || may.veto || may.approve);
  if (!showQuick && words.length === 0 && !mine && notes.length === 0 && (ballot?.named.length ?? 0) === 0) return null;
  return (
    <div className={cn("grid min-w-0 gap-1 text-xs text-muted-foreground", className)} data-testid="blend-ballot">
      {showQuick && (
        <div className="flex flex-wrap items-center gap-1" role="group" aria-label={`Your vote on ${title}`}>
          {may.react && (
            <>
              <Button type="button" size="xs" variant={you?.reaction === "like" ? "secondary" : "ghost"} aria-pressed={you?.reaction === "like"} disabled={send.isPending} onClick={() => toggle("reaction", "like", you?.reaction ?? null)}>
                <ThumbsUp aria-hidden /> Like
              </Button>
              <Button type="button" size="xs" variant={you?.reaction === "dislike" ? "secondary" : "ghost"} aria-pressed={you?.reaction === "dislike"} disabled={send.isPending} onClick={() => toggle("reaction", "dislike", you?.reaction ?? null)}>
                <ThumbsDown aria-hidden /> Dislike
              </Button>
            </>
          )}
          {may.veto &&
            (you?.veto ? (
              <Button type="button" size="xs" variant="secondary" aria-pressed disabled={send.isPending} onClick={() => toggle("veto", "veto", "veto")}>
                <Ban aria-hidden /> Vetoed: take it back
              </Button>
            ) : (
              <Button type="button" size="xs" variant="ghost" onClick={() => onSay?.({ veto: true })} disabled={!onSay}>
                <Ban aria-hidden /> Veto…
              </Button>
            ))}
          {may.approve && (
            <>
              <Button type="button" size="xs" variant={you?.approval === "approve" ? "secondary" : "ghost"} aria-pressed={you?.approval === "approve"} disabled={send.isPending} onClick={() => toggle("approval", "approve", you?.approval ?? null)}>
                <Check aria-hidden /> Approve
              </Button>
              <Button type="button" size="xs" variant={you?.approval === "reject" ? "secondary" : "ghost"} aria-pressed={you?.approval === "reject"} disabled={send.isPending} onClick={() => toggle("approval", "reject", you?.approval ?? null)}>
                <X aria-hidden /> Vote against
              </Button>
            </>
          )}
          {onSay && (may.react || may.veto || may.approve) && (
            <Button type="button" size="xs" variant="ghost" onClick={() => onSay()}>
              More…
            </Button>
          )}
        </div>
      )}
      {(words.length > 0 || closes) && <p className="text-pretty">{[...words.map((w) => sentence(String(w))), closes].filter(Boolean).join(" ")}</p>}
      {ballot && ballot.named.length > 0 && (
        <ul className="flex flex-wrap gap-x-3 gap-y-1" aria-label="Who voted with their name">
          {ballot.named.map((n, i) => (
            // positions, never ids
            <li key={i} className="inline-flex items-center gap-1">
              <Person person={{ name: n.name, color: n.color, member_id: n.member_id }} />
              <span>{namedText(n)}</span>
            </li>
          ))}
        </ul>
      )}
      {mine && (
        <p className="text-pretty">
          {mine} {you?.pending && <span className="font-medium text-foreground" data-testid="blend-vote-pending">Counts with the next update.</span>}
        </p>
      )}
      {notes.length > 0 && (
        <ul className="grid gap-0.5" aria-label="Notes">
          {notes.map((n, i) => (
            <li key={i} className="text-pretty">
              <span className="font-medium text-foreground">{n.yours ? "Your note" : `${n.by?.name ?? "A participant"}`}:</span> {n.text}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** What the dialog sends: each aspect's value (null: none) and how. */
export interface SayChoice {
  reaction: Reaction | null;
  steer: Steer | null;
  veto: boolean;
  approval: "approve" | "reject" | null;
  anonymous: boolean;
  applyGlobally: boolean;
}

function initialChoice(ballot: Ballot | null | undefined, rule: VoteRule | null | undefined, preset?: Partial<SayChoice>): SayChoice {
  return {
    reaction: ballot?.you.reaction ?? null,
    steer: ballot?.you.steer ?? null,
    veto: ballot?.you.veto === "veto",
    approval: ballot?.you.approval ?? null,
    anonymous: ballot?.you.anonymous ?? rule?.anonymous.always ?? false,
    applyGlobally: false,
    ...preset,
  };
}

/** The votes to send for what changed. */
export function sayBodies(key: string, before: SayChoice, after: SayChoice): FeedbackBody[] {
  const bodies: FeedbackBody[] = [];
  const how = { anonymous: after.anonymous, apply_globally: after.applyGlobally };
  const anonymityChanged = before.anonymous !== after.anonymous;
  const push = (aspect: Aspect, was: VoteValue | null, now: VoteValue | null) => {
    if (was === now && !(anonymityChanged && now !== null) && !(after.applyGlobally && now !== null)) return;
    bodies.push({ recording_key: key, aspect, value: now, ...how, apply_globally: now !== null && how.apply_globally });
  };
  push("reaction", before.reaction, after.reaction);
  push("steer", before.steer, after.steer);
  push("veto", before.veto ? "veto" : null, after.veto ? "veto" : null);
  push("approval", before.approval, after.approval);
  return bodies;
}

export function SayDialog({
  open,
  onOpenChange,
  item,
  ballot,
  rule,
  preset,
  blendId,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  item: BlendItem;
  ballot: Ballot | null | undefined;
  rule: VoteRule | null | undefined;
  preset?: Partial<SayChoice>;
  blendId: string;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg">
        {open && <SayForm item={item} ballot={ballot} rule={rule} preset={preset} blendId={blendId} onDone={() => onOpenChange(false)} />}
      </DialogContent>
    </Dialog>
  );
}

function SayForm({ item, ballot, rule, preset, blendId, onDone }: { item: BlendItem; ballot: Ballot | null | undefined; rule: VoteRule | null | undefined; preset?: Partial<SayChoice>; blendId: string; onDone: () => void }) {
  const ids = useId();
  const before = initialChoice(ballot, rule);
  const [choice, setChoice] = useState<SayChoice>(() => initialChoice(ballot, rule, preset));
  const send = useFeedback(blendId);
  const may = canSay(rule, ballot);
  const anonymousChoice = rule ? canChooseAnonymous(rule) : false;
  const set = (patch: Partial<SayChoice>) => setChoice((c) => ({ ...c, ...patch }));
  const bodies = sayBodies(item.key, before, choice);
  const title = itemTitle(item);
  return (
    <form
      className="grid gap-4"
      onSubmit={(event) => {
        event.preventDefault();
        if (bodies.length === 0) {
          onDone();
          return;
        }
        send.mutate(bodies, { onSuccess: onDone });
      }}
    >
      <DialogHeader>
        <DialogTitle>Your say about this track</DialogTitle>
        <DialogDescription>
          {title}. It counts in this Blend only{rule?.enabled && rule.rule !== "none" ? "" : "; the next playlists follow it"}.
        </DialogDescription>
      </DialogHeader>
      {may.react && (
        <>
          <fieldset className="grid gap-2">
            <legend className="mb-1 text-sm font-medium">How you feel about it</legend>
            <RadioGroup value={choice.reaction ?? "none"} onValueChange={(v) => set({ reaction: v === "none" ? null : (v as Reaction) })} className="grid-cols-2 sm:grid-cols-3">
              {[{ value: "none", label: "Nothing" }, ...REACTIONS].map((r) => (
                <div key={r.value} className="flex items-center gap-2">
                  <RadioGroupItem value={r.value} id={`${ids}-r-${r.value}`} />
                  <Label htmlFor={`${ids}-r-${r.value}`} className="font-normal">
                    {r.label}
                  </Label>
                </div>
              ))}
            </RadioGroup>
          </fieldset>
          <fieldset className="grid gap-2">
            <legend className="mb-1 text-sm font-medium">For the next playlists</legend>
            <RadioGroup value={choice.steer ?? "none"} onValueChange={(v) => set({ steer: v === "none" ? null : (v as Steer) })} className="grid-cols-1 sm:grid-cols-3">
              {[{ value: "none", label: "No change" }, ...STEERS].map((r) => (
                <div key={r.value} className="flex items-center gap-2">
                  <RadioGroupItem value={r.value} id={`${ids}-s-${r.value}`} />
                  <Label htmlFor={`${ids}-s-${r.value}`} className="font-normal">
                    {r.label}
                  </Label>
                </div>
              ))}
            </RadioGroup>
          </fieldset>
        </>
      )}
      {may.veto && (
        <div className="flex items-start gap-2">
          <Checkbox id={`${ids}-veto`} checked={choice.veto} onCheckedChange={(v) => set({ veto: v === true })} aria-describedby={`${ids}-veto-hint`} className="mt-0.5" />
          <div className="grid gap-0.5">
            <Label htmlFor={`${ids}-veto`}>Veto it</Label>
            <p id={`${ids}-veto-hint`} className="text-xs text-muted-foreground">
              {rule?.rule === "any" ? "It leaves this Blend’s playlist at once and doesn’t come back while your veto stands." : "It leaves the playlist once enough people are against it."}
            </p>
          </div>
        </div>
      )}
      {may.approve && (
        <fieldset className="grid gap-2">
          <legend className="mb-1 text-sm font-medium">Your vote on this proposal</legend>
          <RadioGroup value={choice.approval ?? "none"} onValueChange={(v) => set({ approval: v === "none" ? null : (v as "approve" | "reject") })} className="grid-cols-1 sm:grid-cols-3">
            {[
              { value: "none", label: "No vote" },
              { value: "approve", label: "Approve" },
              { value: "reject", label: "Vote against" },
            ].map((r) => (
              <div key={r.value} className="flex items-center gap-2">
                <RadioGroupItem value={r.value} id={`${ids}-a-${r.value}`} />
                <Label htmlFor={`${ids}-a-${r.value}`} className="font-normal">
                  {r.label}
                </Label>
              </div>
            ))}
          </RadioGroup>
        </fieldset>
      )}
      {rule?.anonymous.always ? (
        <p className="text-xs text-muted-foreground">Your votes in this Blend never carry your name: they count with the next update.</p>
      ) : anonymousChoice ? (
        <div className="flex items-start gap-2">
          <Checkbox id={`${ids}-anon`} checked={choice.anonymous} onCheckedChange={(v) => set({ anonymous: v === true })} aria-describedby={`${ids}-anon-hint`} className="mt-0.5" />
          <div className="grid gap-0.5">
            <Label htmlFor={`${ids}-anon`}>Without my name</Label>
            <p id={`${ids}-anon-hint`} className="text-xs text-muted-foreground" data-testid="blend-anonymous-note">
              Nobody sees that it was you, and it counts with the next update so the moment doesn’t tell either.{rule?.anonymous.note ? ` ${rule.anonymous.note}` : ""}
            </p>
          </div>
        </div>
      ) : null}
      <div className="flex items-start gap-2">
        <Checkbox id={`${ids}-global`} checked={choice.applyGlobally} onCheckedChange={(v) => set({ applyGlobally: v === true })} aria-describedby={`${ids}-global-hint`} className="mt-0.5" />
        <div className="grid gap-0.5">
          <Label htmlFor={`${ids}-global`}>Also use this for my own recommendations</Label>
          <p id={`${ids}-global-hint`} className="text-xs text-muted-foreground">
            Once, as you: a like becomes a favorite, a dislike or veto hides it from your recommendations, and more or less like it goes to Discover. Taking the vote back later doesn’t undo that.
          </p>
        </div>
      </div>
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={send.isPending}>
          {send.isPending ? "Saving…" : bodies.length === 0 ? "Done" : "Save"}
        </Button>
      </DialogFooter>
    </form>
  );
}

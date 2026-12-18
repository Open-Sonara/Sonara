"use client";

/**
 * Sonara Blend (Phase 42), W3: `/blends/[id]/challenges/[challengeId]`, one challenge: taking part, answering a quiz one
 * question at a time (no timer: the answer counts whenever it comes), a goal's progress for all of you, the results of
 * the people who may be named, and closing or deleting it. A question's clip has its own Play and Stop buttons, named
 * in words, and a line that says what it does; it pauses what plays while it runs and changes nothing else.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Check, Flag, Puzzle, Trash2, X } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { toast } from "sonner";
import { BlendTrackList } from "@/components/blend/shared/blend-track-list";
import { Person } from "@/components/blend/shared/person";
import { ClipPlayer } from "@/components/rewind/quiz";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { EmptyState } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { retryBlends } from "@/lib/blend/api";
import { type Challenge, type ChallengeAnswer, challengeKeys, challengeProgress, challengesApi, closesText, goalDescription, goalText, nextStep, rightText } from "@/lib/blend/challenges";
import { blendKeys } from "@/lib/blend/keys";
import { blendHref } from "@/lib/blend/nav";
import type { BlendDetail } from "@/lib/blend/types";
import { cn } from "@/lib/utils";
import { Loading, QueryProblem, ReadOnlyNote, readOnlyReason, Section, takePartReason } from "../insights/states";

export function ChallengePage({ blend, challengeId }: { blend: BlendDetail; challengeId: string }) {
  const query = useQuery({ queryKey: challengeKeys.one(blend.id, challengeId), queryFn: () => challengesApi.get(blend.id, challengeId), retry: retryBlends });
  const back = (
    <Button asChild variant="ghost" size="sm" className="justify-self-start">
      <Link href={blendHref(blend.id, "/challenges")}>
        <ArrowLeft aria-hidden /> All challenges
      </Link>
    </Button>
  );
  if (query.isPending) return <Loading label="Loading the challenge" />;
  if (query.isError) return <QueryProblem error={query.error} what="the challenge" onRetry={() => void query.refetch()} action={back} />;
  return (
    <div className="grid min-w-0 gap-6" data-testid="blend-challenge">
      {back}
      <ChallengeBody blend={blend} challenge={query.data} />
    </div>
  );
}

function ChallengeBody({ blend, challenge: c }: { blend: BlendDetail; challenge: Challenge }) {
  const progress = challengeProgress(c);
  return (
    <article aria-labelledby="challenge-title" className="grid min-w-0 gap-6">
      <header className="grid gap-1">
        <h2 id="challenge-title" className="flex flex-wrap items-center gap-2 text-2xl font-semibold tracking-tight">
          {c.label}
          {c.status === "closed" && <ToneBadge tone="neutral">Closed</ToneBadge>}
          {c.goal?.reached && <ToneBadge tone="good">Reached</ToneBadge>}
        </h2>
        <p className="text-sm text-pretty">{c.goal ? goalDescription(c.goal, c.kind) || c.description : c.description}</p>
        <p className="text-sm text-muted-foreground">{[progress, closesText(c)].filter(Boolean).join(" · ")}</p>
        {c.created_by && (
          <p className="flex flex-wrap items-center gap-1 text-sm text-muted-foreground">
            Started by <Person person={c.created_by} />
          </p>
        )}
      </header>
      <ReadOnlyNote blend={blend} />
      {c.quiz ? <QuizPart blend={blend} challenge={c} /> : <GoalPart blend={blend} challenge={c} />}
      <Results challenge={c} />
      <Manage blend={blend} challenge={c} />
    </article>
  );
}

// --- taking part ---------------------------------------------------------------------------------------------------

function useStart(blend: BlendDetail, challenge: Challenge) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => challengesApi.start(blend.id, challenge.id),
    onSuccess: (updated) => {
      client.setQueryData(challengeKeys.one(blend.id, challenge.id), updated);
      void client.invalidateQueries({ queryKey: blendKeys.history(blend.id) });
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t take part.")),
  });
}

function GoalPart({ blend, challenge: c }: { blend: BlendDetail; challenge: Challenge }) {
  const start = useStart(blend, c);
  const goal = c.goal;
  if (!goal) return null;
  const own = c.kind === "explore_genre" ? c.mine?.progress ?? null : goal.progress;
  const share = own === null ? null : Math.min(1, own / Math.max(1, goal.target));
  const canStart = c.kind === "explore_genre" && c.mine === null && c.status === "open" && !takePartReason(blend);
  const mine = c.goal?.person?.you;
  return (
    <Section id="challenge-goal" title={c.kind === "explore_genre" ? "Your progress" : "Progress of all of you"} testId="challenge-goal">
      {share !== null && (
        <div className="grid max-w-md gap-1">
          <p className="text-sm font-medium tabular-nums">{goalText({ ...goal, progress: own }, c.kind)}</p>
          <div className="h-2 overflow-hidden rounded-full bg-chart/15" aria-hidden>
            <div className="h-full rounded-e-[4px] bg-chart motion-safe:transition-[width]" style={{ width: `${share * 100}%` }} />
          </div>
        </div>
      )}
      {c.kind === "explore_genre" && mine && <p className="text-sm text-muted-foreground">It’s about one of your favorite genres, so it’s for the others.</p>}
      {c.kind === "explore_genre" && c.mine === null && !mine && (
        <p className="text-sm text-muted-foreground">Your plays of this genre count from when you take part. Your listening is read only if you share it with this Blend.</p>
      )}
      {canStart && !mine && (
        <Button className="justify-self-start" onClick={() => start.mutate()} disabled={start.isPending} data-testid="challenge-take-part">
          <Flag aria-hidden /> Take part
        </Button>
      )}
      {c.tracks && c.tracks.items.length > 0 && (
        <BlendTrackList items={c.tracks.items} label="Tracks that count" blendId={blend.id} markNew={false} hidden={c.tracks.hidden} reason={false} />
      )}
    </Section>
  );
}

function QuizPart({ blend, challenge: c }: { blend: BlendDetail; challenge: Challenge }) {
  const start = useStart(blend, c);
  const step = nextStep(c);
  const writable = !readOnlyReason(blend);
  if (step === "start") {
    return (
      <Section id="challenge-quiz" title="Play" testId="challenge-quiz">
        <p className="text-sm text-muted-foreground">
          {c.questions === 1 ? "1 question" : `${c.questions ?? 0} questions`}, one at a time. Take your time: answers aren’t timed.
        </p>
        {writable ? (
          <Button className="justify-self-start" onClick={() => start.mutate()} disabled={start.isPending} data-testid="challenge-take-part">
            <Flag aria-hidden /> {start.isPending ? "Starting…" : "Start"}
          </Button>
        ) : (
          <p className="text-sm text-muted-foreground">{readOnlyReason(blend)}</p>
        )}
        {writable && !blend.access.take_part && <p className="text-sm text-muted-foreground" data-testid="challenge-for-yourself">Viewers play for themselves: only you see how you did.</p>}
      </Section>
    );
  }
  if (step === "continue" && c.mine?.next_question !== null && c.mine?.next_question !== undefined) {
    return <Runner blend={blend} challenge={c} index={c.mine.next_question} />;
  }
  if (c.mine) {
    return (
      <Section id="challenge-quiz" title="Your result" testId="challenge-done">
        <p className="text-lg font-semibold">{rightText(c.mine.correct, c.mine.answered) ?? "No answers"}</p>
        {c.mine.score !== null && <p className="text-sm text-muted-foreground">Score: {c.mine.score.toLocaleString("en-US")}</p>}
      </Section>
    );
  }
  return null;
}

/** One question at a time: choose, answer, see whether it was right and why, go on. */
function Runner({ blend, challenge: c, index }: { blend: BlendDetail; challenge: Challenge; index: number }) {
  const client = useQueryClient();
  const id = useId();
  const resultRef = useRef<HTMLHeadingElement>(null);
  const questionRef = useRef<HTMLHeadingElement>(null);
  const [at, setAt] = useState(index);
  const [choice, setChoice] = useState<string>("");
  const [answer, setAnswer] = useState<ChallengeAnswer | null>(null);
  const question = useQuery({ queryKey: challengeKeys.question(blend.id, c.id, at), queryFn: () => challengesApi.question(blend.id, c.id, at), retry: retryBlends });
  const send = useMutation({
    mutationFn: (picked: number) => challengesApi.answer(blend.id, c.id, at, picked),
    onSuccess: (result) => setAnswer(result),
    onError: (e) => toast.error(errorMessage(e, "Couldn’t send the answer.")),
  });
  useEffect(() => {
    if (answer) resultRef.current?.focus();
  }, [answer]);
  const refresh = () => void client.invalidateQueries({ queryKey: challengeKeys.one(blend.id, c.id) });
  const next = () => {
    if (!answer || answer.finished || answer.next_question === null) {
      refresh();
      void client.invalidateQueries({ queryKey: blendKeys.history(blend.id) });
      return;
    }
    setAt(answer.next_question);
    setChoice("");
    setAnswer(null);
    requestAnimationFrame(() => questionRef.current?.focus());
  };
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (choice !== "" && !answer) send.mutate(Number(choice));
  };

  if (question.isPending) return <Loading label="Loading the question" rows={3} />;
  if (question.isError) {
    // a question that isn't next anymore, or is gone: start again from where the server says
    if (isApiError(question.error) && (question.error.status === 404 || question.error.status === 409)) {
      return (
        <EmptyState
          title="This question isn’t there anymore"
          description="Questions about someone go away when they stop sharing what they’re about."
          action={
            <Button variant="outline" size="sm" onClick={refresh}>
              Go on
            </Button>
          }
        />
      );
    }
    return <QueryProblem error={question.error} what="the question" onRetry={() => void question.refetch()} />;
  }
  const q = question.data;
  const total = c.questions ?? 0;
  const correctChoice = answer?.correct_choice ?? null;
  return (
    <Section id="challenge-quiz" title={`Question ${Math.min(at + 1, Math.max(total, at + 1))}${total ? ` of ${total}` : ""}`} testId="challenge-question">
      <form onSubmit={submit} className="grid max-w-2xl gap-4 rounded-2xl border bg-card p-5">
        <h3 ref={questionRef} tabIndex={-1} className="text-lg font-semibold text-pretty outline-none">
          {q.prompt}
        </h3>
        {q.source && (
          <p className="flex items-center gap-1.5 text-xs text-muted-foreground" data-testid="challenge-question-source">
            <Puzzle aria-hidden className="size-3.5" /> A question from {q.source.module_name ?? "a module that isn’t installed anymore"}
          </p>
        )}
        {q.media.clip && (
          <div className="grid gap-1">
            <ClipPlayer key={at} clip={q.media.clip} label={`Play the clip (${q.media.clip.duration_s} seconds)`} />
            <p className="text-xs text-muted-foreground">
              This question needs sound: the clip is {q.media.clip.duration_s} seconds of a track, without its name. Play starts it, Stop ends it, and you can play it as often as you like. What was playing pauses while it runs and goes on after it.
            </p>
          </div>
        )}
        <fieldset className="grid gap-2" disabled={answer !== null}>
          <legend className="sr-only">Choices</legend>
          <RadioGroup value={choice} onValueChange={setChoice} className="grid gap-2">
            {q.choices.map((option, i) => {
              const right = correctChoice === i;
              const wrong = answer !== null && Number(choice) === i && !right;
              return (
                <div
                  key={i}
                  className={cn(
                    "flex min-h-11 items-center gap-3 rounded-xl border px-3 py-2",
                    right && "border-success bg-success/10",
                    wrong && "border-destructive bg-destructive/5",
                  )}
                >
                  <RadioGroupItem value={String(i)} id={`${id}-choice-${i}`} />
                  <Label htmlFor={`${id}-choice-${i}`} className="min-w-0 flex-1 cursor-pointer text-sm font-normal break-words">
                    {option.label}
                  </Label>
                  {right && <Check aria-label="The right answer" className="size-4 shrink-0 text-success" />}
                  {wrong && <X aria-label="Your answer" className="size-4 shrink-0 text-destructive" />}
                </div>
              );
            })}
          </RadioGroup>
        </fieldset>
        {!answer ? (
          <Button type="submit" className="justify-self-start" disabled={choice === "" || send.isPending} data-testid="challenge-answer">
            {send.isPending ? "Sending…" : "Answer"}
          </Button>
        ) : (
          <div className="grid gap-2" role="status">
            <h4 ref={resultRef} tabIndex={-1} className="text-base font-semibold outline-none" data-testid="challenge-result">
              {answer.correct ? "Right" : `Not quite: it was “${q.choices[answer.correct_choice]?.label ?? ""}”`}
            </h4>
            {answer.explanation && <p className="text-sm text-pretty text-muted-foreground">{answer.explanation}</p>}
            <p className="text-sm text-muted-foreground">
              Score: {answer.score.toLocaleString("en-US")}
              {answer.streak > 1 ? ` · ${answer.streak} right in a row` : ""}
            </p>
            <Button type="button" className="justify-self-start" onClick={next} data-testid="challenge-next">
              {answer.finished || answer.next_question === null ? "See the results" : "Next question"}
            </Button>
          </div>
        )}
      </form>
    </Section>
  );
}

// --- results and managing -------------------------------------------------------------------------------------------

function Results({ challenge: c }: { challenge: Challenge }) {
  if (c.results.length === 0) {
    return (
      <Section id="challenge-results" title="Results" testId="challenge-results">
        <p className="text-sm text-muted-foreground">Nobody who shows their results has taken part yet.</p>
      </Section>
    );
  }
  return (
    <Section id="challenge-results" title="Results" description="Only people who show their name and numbers are listed." testId="challenge-results">
      <div className="overflow-x-auto">
        <table className="w-full min-w-[20rem] text-sm">
          <caption className="sr-only">Results of {c.label}</caption>
          <thead>
            <tr className="border-b text-left text-muted-foreground">
              <th scope="col" className="py-2 pr-4 font-medium">
                Person
              </th>
              <th scope="col" className="py-2 pr-4 font-medium">
                {c.quiz ? "Right" : "Progress"}
              </th>
              <th scope="col" className="py-2 font-medium">
                State
              </th>
            </tr>
          </thead>
          <tbody>
            {c.results.map((r, i) => (
              <tr key={i} className="border-b last:border-0">
                <th scope="row" className="py-2 pr-4 text-left font-normal">
                  <Person person={r.person} />
                </th>
                <td className="py-2 pr-4 tabular-nums">
                  {c.quiz ? (rightText(r.correct, r.answered) ?? "—") : c.goal && r.progress !== null ? goalText({ ...c.goal, progress: r.progress }, c.kind) : "—"}
                </td>
                <td className="py-2 text-muted-foreground">{r.finished ? "Finished" : "Playing"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Section>
  );
}

function Manage({ blend, challenge: c }: { blend: BlendDetail; challenge: Challenge }) {
  const client = useQueryClient();
  const router = useRouter();
  const [confirm, setConfirm] = useState(false);
  const close = useMutation({
    mutationFn: () => challengesApi.close(blend.id, c.id),
    onSuccess: (updated) => {
      client.setQueryData(challengeKeys.one(blend.id, c.id), updated);
      void client.invalidateQueries({ queryKey: blendKeys.history(blend.id) });
      toast.success("The challenge is closed.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t close it.")),
  });
  if (!c.can_manage) return null;
  const remove = async () => {
    try {
      await challengesApi.remove(blend.id, c.id);
      toast.success(`Deleted “${c.label}”.`);
      void client.invalidateQueries({ queryKey: blendKeys.history(blend.id) });
      router.push(blendHref(blend.id, "/challenges"));
    } catch (e) {
      toast.error(errorMessage(e, "Couldn’t delete it."));
      throw e;
    }
  };
  return (
    <div className="flex flex-wrap gap-2 border-t pt-4" data-testid="challenge-manage">
      {c.status === "open" && !readOnlyReason(blend) && (
        <Button variant="outline" onClick={() => close.mutate()} disabled={close.isPending} data-testid="challenge-close">
          Close it
        </Button>
      )}
      <Button variant="ghost" onClick={() => setConfirm(true)}>
        <Trash2 aria-hidden /> Delete
      </Button>
      <ConfirmDialog
        open={confirm}
        onOpenChange={setConfirm}
        title={`Delete “${c.label}”?`}
        description="Everyone’s answers and results go with it."
        confirmLabel="Delete"
        destructive
        onConfirm={remove}
      />
    </div>
  );
}

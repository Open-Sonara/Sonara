"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Brain, Check, ChevronRight, Flame, Play, Square, Trophy, X } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { toast } from "sonner";
import { PageHeader } from "@/components/layout/page-header";
import { Artwork } from "@/components/player/artwork";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { rewindApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { QuizAnswerResult, QuizClip, QuizDifficulty, QuizFinishResult, RewindQuiz } from "@/lib/api/types";
import { streamUrlWith } from "@/lib/player/sound";
import { accuracyText, answerSummary, DIFFICULTIES, difficultyLabel, nextQuestion, periodTitle, quizPeriodOptions, TIME_BONUS_TEXT } from "@/lib/rewind/rewind";
import { cn } from "@/lib/utils";
import { usePlaybackSettings } from "@/stores/playback-settings-store";
import { usePlayerStore } from "@/stores/player-store";

// --- start --------------------------------------------------------------------------------------------------------

export function QuizStart({ initialPeriod }: { initialPeriod: string | null }) {
  const router = useRouter();
  const periods = useQuery({ queryKey: queryKeys.rewindPeriods, queryFn: () => rewindApi.periods() });
  const [period, setPeriod] = useState(initialPeriod ?? "all");
  const [difficulty, setDifficulty] = useState<QuizDifficulty>("normal");
  const [count, setCount] = useState(10);
  const [timeBonus, setTimeBonus] = useState(true);
  const [problem, setProblem] = useState<string | null>(null);
  const countError = !Number.isInteger(count) || count < 3 || count > 20 ? "Choose 3–20 questions." : null;
  const start = useMutation({
    mutationFn: () => rewindApi.startQuiz({ period: period === "all" ? undefined : period, difficulty, count, time_bonus: timeBonus }),
    onSuccess: (quiz) => router.push(`/rewind/quiz/${quiz.id}`),
    onError: (error) => {
      if (isApiError(error) && error.status === 422) setProblem("There isn’t enough listening or music in this period for a quiz yet. Listen a little more, or pick a longer period.");
      else toast.error(errorMessage(error, "Couldn’t start a quiz."));
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    setProblem(null);
    if (!countError) start.mutate();
  };
  return (
    <div className="grid min-w-0 gap-5 pt-4">
      <div>
        <Button asChild variant="ghost" size="sm">
          <Link href="/rewind">
            <ArrowLeft aria-hidden /> Rewind
          </Link>
        </Button>
      </div>
      <PageHeader title="Quiz" description="Questions made from your own listening. Every question has exactly one right answer." className="pb-0" />
      <form onSubmit={submit} noValidate className="grid max-w-2xl min-w-0 gap-5 rounded-3xl border bg-card p-5 md:p-6" data-testid="quiz-start">
        <FormField label="About" hint="Any week, month, quarter or year you listened in, or all time.">
          {(control) => <SelectField {...control} value={period} onValueChange={setPeriod} options={quizPeriodOptions(initialPeriod, periods.data)} />}
        </FormField>
        <fieldset className="grid gap-2">
          <legend className="mb-1 text-sm font-medium">Difficulty</legend>
          <RadioGroup value={difficulty} onValueChange={(v) => setDifficulty(v as QuizDifficulty)} className="grid gap-2 sm:grid-cols-2">
            {DIFFICULTIES.map((d) => (
              <Label key={d.value} htmlFor={`difficulty-${d.value}`} className="flex cursor-pointer items-start gap-2 rounded-xl border p-3 font-normal has-[[data-state=checked]]:border-brand">
                <RadioGroupItem id={`difficulty-${d.value}`} value={d.value} className="mt-0.5" />
                <span className="grid gap-0.5">
                  <span className="text-sm font-medium">
                    {d.label} <span className="font-normal text-muted-foreground">×{d.multiplier}</span>
                  </span>
                  <span className="text-xs text-muted-foreground">{d.description}</span>
                </span>
              </Label>
            ))}
          </RadioGroup>
        </fieldset>
        <FormField label="Questions" error={countError} hint="3–20.">
          {(control) => <NumberInput {...control} className="max-w-32" value={count} onValueChange={setCount} />}
        </FormField>
        <SwitchRow title="Time bonus" description={TIME_BONUS_TEXT} control={(p) => <Switch {...p} checked={timeBonus} onCheckedChange={setTimeBonus} />} />
        {problem && (
          <p role="alert" className="rounded-xl border border-warning/40 bg-warning/10 p-3 text-sm" data-testid="quiz-not-enough">
            {problem}
          </p>
        )}
        <div>
          <Button type="submit" disabled={start.isPending || Boolean(countError)}>
            <Brain aria-hidden /> {start.isPending ? "Making your quiz…" : "Start"}
          </Button>
        </div>
      </form>
    </div>
  );
}

// --- clips --------------------------------------------------------------------------------------------------------

/**
 * Plays a question's clip without saying what it is: the server cuts just those seconds (no tags) and serves them
 * through the quiz, so nothing here names the track. No media session; it stops on its own. Phase 42: Blend challenges
 * play their questions' clips with it too.
 *
 * A clip doesn't touch normal playback: what was playing pauses while it runs and goes on when it stops or ends, or when
 * the question or the quiz closes; the queue and the position stay as they were. The clip is its own audio element, so
 * it's no play: nothing is reported as listened. Starting the player during a clip stops the clip.
 */
export function ClipPlayer({ clip, label }: { clip: QuizClip; label: string }) {
  const audio = useRef<HTMLAudioElement>(null);
  const [playing, setPlaying] = useState(false);
  const [progress, setProgress] = useState(0);
  const running = useRef(false); // the clip runs or is starting
  const paused = useRef(false); // it paused the player, which goes on afterwards
  const src = streamUrlWith(clip.url, { formats: usePlaybackSettings.getState().formats });

  const giveBack = useCallback(() => {
    if (!paused.current) return;
    paused.current = false;
    const player = usePlayerStore.getState();
    if (!player.isPlaying) player.play();
  }, []);

  useEffect(() => {
    const el = audio.current;
    const unsubscribe = usePlayerStore.subscribe((now, before) => {
      if (now.isPlaying && !before.isPlaying && running.current) {
        paused.current = false; // they started it themselves
        running.current = false;
        el?.pause();
      }
    });
    return () => {
      unsubscribe();
      running.current = false;
      el?.pause();
      giveBack();
    };
  }, [giveBack]);

  const finished = () => {
    running.current = false;
    setPlaying(false);
    giveBack();
  };
  const stop = () => {
    running.current = false;
    audio.current?.pause();
    finished();
  };
  const play = async () => {
    const el = audio.current;
    if (!el) return;
    const player = usePlayerStore.getState();
    if (player.isPlaying) {
      paused.current = true;
      player.pause();
    }
    running.current = true;
    try {
      if (el.readyState < 1) {
        el.load();
        await new Promise<void>((resolve, reject) => {
          el.addEventListener("loadedmetadata", () => resolve(), { once: true });
          el.addEventListener("error", () => reject(new Error("load")), { once: true });
        });
      }
      if (!running.current) return; // stopped while it loaded
      el.currentTime = 0;
      await el.play();
      if (!running.current) {
        el.pause();
        return;
      }
      setPlaying(true);
    } catch {
      finished();
      toast.error("Couldn’t play the clip.");
    }
  };
  return (
    <div className="grid gap-2" data-testid="quiz-clip">
      <audio
        ref={audio}
        src={src}
        preload="none"
        onTimeUpdate={(e) => {
          const t = e.currentTarget.currentTime;
          setProgress(Math.max(0, Math.min(1, t / clip.duration_s)));
          if (t >= clip.duration_s) stop();
        }}
        onPause={() => (running.current ? finished() : setPlaying(false))}
        onEnded={finished}
      />
      <div className="flex items-center gap-3">
        <Button type="button" size="lg" onClick={() => (playing ? stop() : void play())} aria-label={playing ? "Stop the clip" : label} data-testid="quiz-clip-play">
          {playing ? <Square aria-hidden /> : <Play aria-hidden />} {playing ? "Stop" : `Play the clip (${clip.duration_s} s)`}
        </Button>
        <div className="h-1.5 min-w-0 flex-1 overflow-hidden rounded-full bg-muted" aria-hidden>
          <div className="h-full bg-brand transition-[width] duration-200 motion-reduce:transition-none" style={{ width: `${progress * 100}%` }} />
        </div>
      </div>
    </div>
  );
}

// --- runner -------------------------------------------------------------------------------------------------------

function PracticeNote() {
  return (
    <p className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground" data-testid="quiz-practice">
      <Badge variant="secondary">Practice</Badge> You’ve taken this challenge before, so this round doesn’t go on the leaderboard and earns no achievements or high score.
    </p>
  );
}

function Results({ result, quiz }: { result: QuizFinishResult; quiz: RewindQuiz }) {
  return (
    <section aria-labelledby="quiz-results-title" className="grid min-w-0 gap-4 rounded-3xl border bg-card p-5 md:p-6" data-testid="quiz-results">
      <h2 id="quiz-results-title" className="text-xl font-semibold tracking-tight">
        {result.practice ? "Practice round finished" : result.new_high_score ? "A new high score!" : "Quiz finished"}
      </h2>
      <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        {(
          [
            ["Score", result.score.toLocaleString("en-US")],
            ["Right", `${result.correct} of ${result.questions}`],
            ["Accuracy", accuracyText(result.accuracy)],
            ["Best streak", String(result.best_streak)],
          ] as const
        ).map(([k, v]) => (
          <div key={k} className="grid gap-0.5 rounded-xl border px-3 py-2">
            <dt className="text-xs text-muted-foreground">{k}</dt>
            <dd className="text-2xl font-semibold">{v}</dd>
          </div>
        ))}
      </dl>
      {result.practice ? (
        <PracticeNote />
      ) : (
        <p className="text-sm text-muted-foreground">
          High score on {difficultyLabel(quiz.difficulty)}: <span className="font-medium text-foreground">{result.high_score.toLocaleString("en-US")}</span>
        </p>
      )}
      {result.achievements.length > 0 && (
        <div className="grid gap-1.5">
          <p className="text-sm font-medium">New achievements</p>
          <ul className="flex flex-wrap gap-2">
            {result.achievements.map((a) => (
              <li key={a.code} className="flex items-center gap-1.5 rounded-full border border-brand/40 bg-brand/10 px-3 py-1 text-sm">
                <Trophy className="size-4 text-brand-text" aria-hidden /> {a.name}
              </li>
            ))}
          </ul>
        </div>
      )}
      <div className="flex flex-wrap gap-2">
        <Button asChild>
          <Link href="/rewind/quiz">Another quiz</Link>
        </Button>
        <Button asChild variant="outline">
          <Link href="/rewind">Back to Rewind</Link>
        </Button>
      </div>
    </section>
  );
}

export function QuizRunner({ quizId }: { quizId: string }) {
  const queryClient = useQueryClient();
  const quiz = useQuery({ queryKey: queryKeys.rewindQuiz(quizId), queryFn: () => rewindApi.quiz(quizId), staleTime: Infinity, retry: false });
  const [feedback, setFeedback] = useState<{ question: number; choice: number; result: QuizAnswerResult } | null>(null);
  const [finished, setFinished] = useState<QuizFinishResult | null>(null);
  const [leaderboard, setLeaderboard] = useState(false);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const challengeCode = useSearchParams().get("challenge");
  const firstFocus = useRef(true);

  const data = quiz.data;
  const index = data && !data.finished_at ? (feedback ? feedback.question : nextQuestion(data)) : null;
  // Questions come one at a time: the server starts a question's clock the first time it is fetched, so the next
  // one is only asked for when it is shown.
  const question = useQuery({
    queryKey: [...queryKeys.rewindQuiz(quizId), "question", index],
    queryFn: () => rewindApi.question(quizId, index ?? 0),
    enabled: index !== null,
    staleTime: Infinity,
    retry: false,
  });

  useEffect(() => {
    // Keyboard and screen-reader users land on each new question (not on the first, which the page heading leads to).
    if (!question.data) return;
    if (firstFocus.current) firstFocus.current = false;
    else headingRef.current?.focus();
  }, [question.data]);

  const answer = useMutation({
    mutationFn: ({ question: q, choice }: { question: number; choice: number }) => rewindApi.answer(quizId, { question: q, choice }),
    onSuccess: (result, vars) => {
      setFeedback({ ...vars, result });
      queryClient.setQueryData<RewindQuiz>(queryKeys.rewindQuiz(quizId), (q) =>
        q
          ? {
              ...q,
              score: result.score,
              streak: result.streak,
              answers: [...q.answers, { question: vars.question, choice: vars.choice, correct: result.correct, points: result.points, elapsed_ms: result.elapsed_ms ?? null }],
            }
          : q,
      );
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save that answer.")),
  });
  const finish = useMutation({
    mutationFn: () => rewindApi.finish(quizId, Boolean(data?.challenge_id) && !data?.practice && leaderboard),
    onSuccess: (result) => {
      setFinished(result);
      void queryClient.invalidateQueries({ queryKey: queryKeys.rewindAchievements });
      if (challengeCode) {
        void queryClient.invalidateQueries({ queryKey: queryKeys.rewindLeaderboard(challengeCode) });
        void queryClient.invalidateQueries({ queryKey: queryKeys.rewindChallenge(challengeCode) });
      }
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t finish the quiz.")),
  });

  if (quiz.isPending) return <Skeleton className="mt-6 h-96" />;
  if (quiz.isError) {
    return isApiError(quiz.error) && quiz.error.status === 404 ? (
      <EmptyState icon={Brain} title="Quiz not found" description="It may belong to someone else, or the link is incomplete." action={<Button asChild variant="outline"><Link href="/rewind/quiz">Start a quiz</Link></Button>} />
    ) : (
      <ErrorState error={quiz.error} title="Couldn’t load the quiz" onRetry={() => void quiz.refetch()} />
    );
  }
  const q = quiz.data;
  const total = q.question_count;
  const back = (
    <div>
      <Button asChild variant="ghost" size="sm">
        <Link href={challengeCode ? `/rewind/challenge/${encodeURIComponent(challengeCode)}` : "/rewind"}>
          <ArrowLeft aria-hidden /> {challengeCode ? "Challenge" : "Rewind"}
        </Link>
      </Button>
    </div>
  );
  const header = (
    <PageHeader
      title={q.challenge_id ? (q.practice ? "Challenge (practice)" : "Challenge") : "Quiz"}
      description={`${difficultyLabel(q.difficulty)} · ${q.period ? periodTitle(q.period) : q.challenge_id ? "about the library" : "all time"}${q.time_bonus ? " · time bonus on" : ""}`}
      className="pb-0"
    />
  );

  if (finished) {
    return (
      <div className="grid min-w-0 gap-5 pt-4">
        {back}
        {header}
        <Results result={finished} quiz={q} />
        {challengeCode && (
          <Button asChild variant="outline" className="justify-self-start">
            <Link href={`/rewind/challenge/${encodeURIComponent(challengeCode)}`}>See the leaderboard</Link>
          </Button>
        )}
      </div>
    );
  }
  if (q.finished_at) {
    return (
      <div className="grid min-w-0 gap-5 pt-4">
        {back}
        {header}
        <EmptyState icon={Trophy} title="This quiz is finished" description={`You scored ${q.score.toLocaleString("en-US")} with ${q.correct} of ${total} right.`} action={<Button asChild><Link href="/rewind/quiz">Another quiz</Link></Button>} />
      </div>
    );
  }

  if (index === null) {
    // Every question answered: finish (with the leaderboard choice for a challenge's first attempt).
    return (
      <div className="grid min-w-0 gap-5 pt-4">
        {back}
        {header}
        <section className="grid max-w-2xl gap-4 rounded-3xl border bg-card p-5 md:p-6" aria-labelledby="quiz-done-title" data-testid="quiz-finish">
          <h2 id="quiz-done-title" ref={headingRef} tabIndex={-1} className="text-xl font-semibold tracking-tight outline-none">
            All {total} questions answered
          </h2>
          <p className="text-sm text-muted-foreground">Score so far: {q.score.toLocaleString("en-US")}.</p>
          {q.challenge_id && q.practice && <PracticeNote />}
          {q.challenge_id && !q.practice && (
            <div className="flex items-start gap-2">
              <Checkbox id="leaderboard" checked={leaderboard} onCheckedChange={(v) => setLeaderboard(v === true)} className="mt-0.5" />
              <Label htmlFor="leaderboard" className="grid gap-0.5 font-normal">
                <span className="text-sm font-medium">Show my score on this challenge’s leaderboard</span>
                <span className="text-xs text-muted-foreground">With your display name, visible to people who took the challenge. Off unless you tick it. Only your first attempt can be listed.</span>
              </Label>
            </div>
          )}
          <div>
            <Button onClick={() => finish.mutate()} disabled={finish.isPending} data-testid="quiz-see-results">
              <Trophy aria-hidden /> {finish.isPending ? "Finishing…" : "See results"}
            </Button>
          </div>
        </section>
      </div>
    );
  }

  if (question.isPending) {
    return (
      <div className="grid min-w-0 gap-5 pt-4">
        {back}
        {header}
        <Skeleton className="h-80 max-w-2xl" />
      </div>
    );
  }
  if (question.isError) {
    return (
      <div className="grid min-w-0 gap-5 pt-4">
        {back}
        {header}
        <ErrorState error={question.error} title="Couldn’t load the question" onRetry={() => void question.refetch()} />
      </div>
    );
  }
  const current = question.data;
  const answered = feedback?.question === index ? feedback : null;
  return (
    <div className="grid min-w-0 gap-5 pt-4">
      {back}
      {header}
      <section className="grid max-w-2xl min-w-0 gap-5 rounded-3xl border bg-card p-5 md:p-6" aria-labelledby="quiz-question" data-testid="quiz-question">
        {q.challenge_id && q.practice && <PracticeNote />}
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-muted-foreground">
          <span>
            Question {index + 1} of {total}
          </span>
          <span>Score {q.score.toLocaleString("en-US")}</span>
          {q.streak > 1 && (
            <span className="flex items-center gap-1">
              <Flame className="size-4 text-brand-text" aria-hidden /> Streak {q.streak}
            </span>
          )}
        </div>
        <h2 id="quiz-question" ref={headingRef} tabIndex={-1} className="text-2xl font-semibold tracking-tight text-balance outline-none">
          {current.prompt}
        </h2>
        {current.media.clip && <ClipPlayer key={index} clip={current.media.clip} label="Play the clip" />}
        {current.media.cover && <Artwork src={`${current.media.cover.url}?size=512`} alt="The cover in question" rounded="rounded-2xl" sizes="240px" className="aspect-square w-48 sm:w-60" />}
        <ul className="grid gap-2" aria-label="Choices">
          {current.choices.map((c, i) => {
            const isCorrect = answered?.result.correct_choice === i;
            const isChosen = answered?.choice === i;
            return (
              <li key={i}>
                <button
                  type="button"
                  disabled={Boolean(answered) || answer.isPending}
                  onClick={() => answer.mutate({ question: index, choice: i })}
                  className={cn(
                    "flex min-h-11 w-full items-center gap-3 rounded-xl border px-4 py-2.5 text-left text-sm outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ring enabled:hover:bg-accent disabled:cursor-default",
                    answered && isCorrect && "border-success/60 bg-success/10",
                    answered && isChosen && !isCorrect && "border-destructive/60 bg-destructive/10",
                  )}
                  data-testid="quiz-choice"
                >
                  <span className="min-w-0 flex-1 break-words">{c.label}</span>
                  {answered && isCorrect && (
                    <span className="flex shrink-0 items-center gap-1 text-xs font-medium text-success">
                      <Check className="size-4" aria-hidden /> Right answer
                    </span>
                  )}
                  {answered && isChosen && !isCorrect && (
                    <span className="flex shrink-0 items-center gap-1 text-xs font-medium text-destructive">
                      <X className="size-4" aria-hidden /> Your answer
                    </span>
                  )}
                </button>
              </li>
            );
          })}
        </ul>
        {answered && (
          <div className="grid gap-3" aria-live="polite" data-testid="quiz-feedback">
            <p className={cn("text-lg font-semibold", answered.result.correct ? "text-success" : "text-destructive")}>{answered.result.correct ? "Right!" : "Not quite."}</p>
            {answered.result.explanation && <p className="text-sm">{answered.result.explanation}</p>}
            <p className="text-sm text-muted-foreground">{answerSummary(answered.result)}</p>
            <div>
              <Button onClick={() => setFeedback(null)} data-testid="quiz-next">
                {index + 1 < total ? "Next question" : "Finish"} <ChevronRight aria-hidden />
              </Button>
            </div>
          </div>
        )}
      </section>
    </div>
  );
}

"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { ArrowLeft, Swords, Trophy } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { PageHeader } from "@/components/layout/page-header";
import { Button } from "@/components/ui/button";
import { CopyButton } from "@/components/ui/copy-button";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { rewindApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { QuizDifficulty, RewindChallenge } from "@/lib/api/types";
import { CHALLENGE_DIFFICULTIES, challengeLink, DIFFICULTIES, difficultyLabel } from "@/lib/rewind/rewind";
import { formatDateTime } from "@/lib/utils/format";

function Back({ href, label }: { href: string; label: string }) {
  return (
    <div>
      <Button asChild variant="ghost" size="sm">
        <Link href={href}>
          <ArrowLeft aria-hidden /> {label}
        </Link>
      </Button>
    </div>
  );
}

function Created({ challenge }: { challenge: RewindChallenge }) {
  const link = challengeLink(window.location.origin, challenge.code);
  return (
    <div className="grid min-w-0 gap-3 rounded-2xl border border-brand/40 bg-brand/5 p-4" data-testid="challenge-created">
      <p className="text-sm">
        “{challenge.name}” is ready: {challenge.questions} questions on {difficultyLabel(challenge.difficulty)}
        {challenge.expires_at ? `, open until ${formatDateTime(challenge.expires_at)}` : ""}.
      </p>
      <p className="text-sm">
        Code: <span className="font-mono text-lg font-semibold" data-testid="challenge-code">{challenge.code}</span>
      </p>
      <p className="min-w-0 rounded-lg border bg-background/60 px-3 py-2 font-mono text-xs break-all">{link}</p>
      <div className="flex flex-wrap gap-2">
        <CopyButton value={link} label="Copy link" />
        <Button asChild>
          <Link href={`/rewind/challenge/${encodeURIComponent(challenge.code)}`}>Open the challenge</Link>
        </Button>
      </div>
      <p className="text-xs text-muted-foreground">Share it with people who use this server. The questions are about the library, not anyone’s history.</p>
    </div>
  );
}

export function ChallengeHub() {
  const router = useRouter();
  const [name, setName] = useState("Music challenge");
  const [difficulty, setDifficulty] = useState<QuizDifficulty>("normal");
  const [count, setCount] = useState(10);
  const [days, setDays] = useState(14);
  const [code, setCode] = useState("");
  const [created, setCreated] = useState<RewindChallenge | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const countError = !Number.isInteger(count) || count < 3 || count > 20 ? "Choose 3–20 questions." : null;
  const daysError = !Number.isInteger(days) || days < 1 || days > 90 ? "Choose 1–90 days." : null;
  const create = useMutation({
    mutationFn: () => rewindApi.createChallenge({ name: name.trim() || "Music challenge", difficulty, count, days }),
    onSuccess: (c) => setCreated(c),
    onError: (error) => {
      if (isApiError(error) && error.status === 422) setProblem("The library is too small for a challenge yet: it needs enough different songs, artists and covers to ask about.");
      else toast.error(errorMessage(error, "Couldn’t create the challenge."));
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    setProblem(null);
    if (!countError && !daysError) create.mutate();
  };
  const join = (e: FormEvent) => {
    e.preventDefault();
    const value = code.trim();
    if (value) router.push(`/rewind/challenge/${encodeURIComponent(value)}`);
  };
  return (
    <div className="grid min-w-0 gap-5 pt-4">
      <Back href="/rewind" label="Rewind" />
      <PageHeader title="Challenges" description="Shared quizzes about the library: guess the song, artist, cover, year or genre. Everyone gets the same questions." className="pb-0" />
      <div className="grid min-w-0 gap-5 lg:grid-cols-2">
        <form onSubmit={join} className="grid content-start gap-3 rounded-3xl border bg-card p-5 md:p-6" data-testid="challenge-join">
          <h2 className="text-base font-semibold tracking-tight">Join with a code</h2>
          <FormField label="Code">{(control) => <Input {...control} value={code} onChange={(e) => setCode(e.target.value)} autoComplete="off" spellCheck={false} maxLength={32} />}</FormField>
          <div>
            <Button type="submit" variant="outline" disabled={!code.trim()}>
              Open
            </Button>
          </div>
        </form>
        <form onSubmit={submit} noValidate className="grid content-start gap-3 rounded-3xl border bg-card p-5 md:p-6" data-testid="challenge-create">
          <h2 className="text-base font-semibold tracking-tight">Create a challenge</h2>
          <FormField label="Name">{(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} maxLength={100} />}</FormField>
          <FormField label="Difficulty" hint={CHALLENGE_DIFFICULTIES[difficulty]}>
            {(control) => <SelectField {...control} value={difficulty} onValueChange={setDifficulty} options={DIFFICULTIES.map((d) => ({ value: d.value, label: d.label }))} />}
          </FormField>
          <div className="grid gap-3 sm:grid-cols-2">
            <FormField label="Questions" error={countError} hint="3–20.">
              {(control) => <NumberInput {...control} value={count} onValueChange={setCount} />}
            </FormField>
            <FormField label="Open for" error={daysError} hint="1–90 days.">
              {(control) => <NumberInput {...control} value={days} onValueChange={setDays} suffix="days" />}
            </FormField>
          </div>
          {problem && (
            <p role="alert" className="rounded-xl border border-warning/40 bg-warning/10 p-3 text-sm">
              {problem}
            </p>
          )}
          <div>
            <Button type="submit" disabled={create.isPending || Boolean(countError || daysError)}>
              <Swords aria-hidden /> {create.isPending ? "Creating…" : "Create"}
            </Button>
          </div>
          {created && <Created challenge={created} />}
        </form>
      </div>
    </div>
  );
}

function Leaderboard({ code }: { code: string }) {
  const board = useQuery({ queryKey: queryKeys.rewindLeaderboard(code), queryFn: () => rewindApi.leaderboard(code), retry: false });
  return (
    <section aria-labelledby="leaderboard-title" className="grid min-w-0 gap-3 rounded-3xl border bg-card p-5 md:p-6" data-testid="challenge-leaderboard">
      <h2 id="leaderboard-title" className="flex items-center gap-2 text-base font-semibold tracking-tight">
        <Trophy className="size-4 text-muted-foreground" aria-hidden /> Leaderboard
      </h2>
      {board.isPending ? (
        <Skeleton className="h-20" />
      ) : board.isError ? (
        isApiError(board.error) && board.error.status === 404 ? (
          <p className="text-sm text-muted-foreground" data-testid="leaderboard-locked">
            Take the challenge first to see its leaderboard.
          </p>
        ) : (
          <ErrorState error={board.error} title="Couldn’t load the leaderboard" onRetry={() => void board.refetch()} />
        )
      ) : board.data.items.length === 0 ? (
        <p className="text-sm text-muted-foreground">Nobody has chosen to show their score yet.</p>
      ) : (
        <ol className="grid gap-1.5">
          {board.data.items.map((row) => (
            <li key={`${row.rank}-${row.name}`} className="flex min-w-0 items-center gap-3 rounded-xl border px-3 py-2 text-sm">
              <span className="w-6 shrink-0 font-semibold tabular-nums">{row.rank}</span>
              <span className="min-w-0 flex-1 truncate">{row.name}</span>
              <span className="shrink-0 text-muted-foreground tabular-nums">
                {row.correct}/{row.questions}
              </span>
              <span className="w-16 shrink-0 text-right font-medium tabular-nums">{row.score.toLocaleString("en-US")}</span>
            </li>
          ))}
        </ol>
      )}
      <p className="text-xs text-muted-foreground">Only people who finished the challenge and chose to be listed appear, by display name, each with their first attempt. Retakes are practice and never change it.</p>
    </section>
  );
}

export function ChallengeView({ code }: { code: string }) {
  const router = useRouter();
  const challenge = useQuery({ queryKey: queryKeys.rewindChallenge(code), queryFn: () => rewindApi.challenge(code), retry: false });
  const [ended, setEnded] = useState(false);
  // When the page opened; a challenge that ends while you look at it is caught by the 409 on “Take”.
  const [openedAt] = useState(() => Date.now());
  const take = useMutation({
    mutationFn: () => rewindApi.takeChallenge(code),
    onSuccess: (quiz) => router.push(`/rewind/quiz/${quiz.id}?challenge=${encodeURIComponent(code)}`),
    onError: (error) => {
      if (isApiError(error) && error.status === 409) setEnded(true);
      else toast.error(errorMessage(error, "Couldn’t start the challenge."));
    },
  });
  if (challenge.isPending) return <Skeleton className="mt-6 h-64" />;
  if (challenge.isError) {
    return (
      <div className="grid gap-4 pt-4">
        <Back href="/rewind/challenge" label="Challenges" />
        {isApiError(challenge.error) && challenge.error.status === 404 ? (
          <EmptyState icon={Swords} title="No challenge with that code" description="Check the code, or ask for the link again." />
        ) : (
          <ErrorState error={challenge.error} title="Couldn’t load the challenge" onRetry={() => void challenge.refetch()} />
        )}
      </div>
    );
  }
  const c = challenge.data;
  const expired = ended || (c.expires_at !== null && Date.parse(c.expires_at) < openedAt);
  const attempt = c.attempt ?? null;
  const takeLabel = !attempt ? "Take the challenge" : !attempt.finished ? "Continue your attempt" : "Practice again";
  return (
    <div className="grid min-w-0 gap-5 pt-4" data-testid="challenge-view">
      <Back href="/rewind/challenge" label="Challenges" />
      <PageHeader
        title={c.name}
        description={`${c.questions} questions · ${difficultyLabel(c.difficulty)}${c.expires_at ? ` · ${expired ? "ended" : "open until"} ${formatDateTime(c.expires_at)}` : ""}`}
        className="pb-0"
        actions={
          <>
            <CopyButton value={challengeLink(typeof window === "undefined" ? "" : window.location.origin, c.code)} label="Copy link" />
            <Button onClick={() => take.mutate()} disabled={take.isPending || expired} data-testid="challenge-take">
              <Swords aria-hidden /> {take.isPending ? "Starting…" : takeLabel}
            </Button>
          </>
        }
      />
      {expired && (
        <p role="status" className="rounded-xl border border-warning/40 bg-warning/10 p-3 text-sm">
          This challenge has ended. Its leaderboard stays visible to people who took it.
        </p>
      )}
      <p className="text-sm text-muted-foreground">{CHALLENGE_DIFFICULTIES[c.difficulty]}</p>
      {attempt?.finished && (
        <p className="rounded-xl border p-3 text-sm" data-testid="challenge-attempt">
          Your attempt: <span className="font-medium tabular-nums">{attempt.score.toLocaleString("en-US")}</span> points, {attempt.correct} of {c.questions} right
          {attempt.on_leaderboard ? ", shown on the leaderboard" : ", not on the leaderboard"}. You can take it again as practice; practice rounds never change the
          leaderboard{attempt.practice_attempts > 0 ? ` (practice rounds so far: ${attempt.practice_attempts})` : ""}.
        </p>
      )}
      {attempt && !attempt.finished && (
        <p className="rounded-xl border p-3 text-sm" data-testid="challenge-attempt">
          You’ve started this challenge. Continuing picks up where you left off; the time on a question you already saw keeps counting.
        </p>
      )}
      <Leaderboard code={c.code} />
    </div>
  );
}

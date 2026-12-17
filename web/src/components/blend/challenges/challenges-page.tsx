"use client";

/**
 * Sonara Blend (Phase 42), W3: `/blends/[id]/challenges`, the Blend's challenges and games: the open and closed ones with
 * how far you and the others are, and starting one. Each kind says why it can't be started now; quizzes have no timer
 * and goals count what all of you do. Nothing here changes how the playlist plays.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Gamepad2, Puzzle } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useId, useState, type FormEvent } from "react";
import { toast } from "sonner";
import { JobStatus } from "@/components/blend/shared/job-status";
import { Person } from "@/components/blend/shared/person";
import { Button } from "@/components/ui/button";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { EmptyState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { ToneBadge } from "@/components/ui/tone-badge";
import type { QuizDifficulty } from "@/lib/api/types";
import { retryBlends } from "@/lib/blend/api";
import {
  type Challenge,
  CHALLENGE_DIFFICULTIES,
  type ChallengeList,
  challengeKeys,
  challengesApi,
  challengeProgress,
  closesText,
  GOAL_KINDS,
  genrePeople,
  kindBlocked,
  madeChallenge,
  type NewChallenge,
  nextStep,
  refusalText,
} from "@/lib/blend/challenges";
import { jobRunning } from "@/lib/blend/history";
import { blendKeys } from "@/lib/blend/keys";
import { blendHref } from "@/lib/blend/nav";
import type { BlendDetail, BlendJob } from "@/lib/blend/types";
import { Loading, QueryProblem, ReadOnlyNote, readOnlyReason, Section } from "../insights/states";
import { useTrackedJob } from "../insights/use-tracked-job";

export function challengeHref(blendId: string, challengeId: string): string {
  return blendHref(blendId, `/challenges/${challengeId}`);
}

export function ChallengesPage({ blend }: { blend: BlendDetail }) {
  const open = useQuery({ queryKey: challengeKeys.list(blend.id, "open"), queryFn: () => challengesApi.list(blend.id, "open"), retry: retryBlends });
  const closed = useQuery({ queryKey: challengeKeys.list(blend.id, "closed"), queryFn: () => challengesApi.list(blend.id, "closed"), retry: retryBlends });
  return (
    <div className="grid min-w-0 gap-8" data-testid="blend-challenges">
      <div className="grid gap-1">
        <h2 className="text-xl font-semibold tracking-tight">Challenges</h2>
        <p className="max-w-3xl text-sm text-pretty text-muted-foreground">
          Games about the music of this Blend, for anyone who wants to play. Answers aren’t timed, and nothing here changes how the playlist plays.
        </p>
      </div>
      <ReadOnlyNote blend={blend} />
      {open.isPending ? (
        <Loading label="Loading the challenges" />
      ) : open.isError ? (
        <QueryProblem error={open.error} what="the challenges" onRetry={() => void open.refetch()} />
      ) : (
        <>
          <Section id="challenges-open" title="Open" testId="challenges-open">
            <ChallengeRows blend={blend} items={open.data.items} empty="No open challenges. Start one below." />
          </Section>
          <StartChallenge blend={blend} list={open.data} />
        </>
      )}
      {closed.data && closed.data.items.length > 0 && (
        <Section id="challenges-closed" title="Closed" testId="challenges-closed">
          <ChallengeRows blend={blend} items={closed.data.items} empty="" />
        </Section>
      )}
    </div>
  );
}

const STEP_WORDS: Record<ReturnType<typeof nextStep>, string> = { start: "Take part", continue: "Continue", results: "See the results", closed: "See the results" };

function ChallengeRows({ blend, items, empty }: { blend: BlendDetail; items: readonly Challenge[]; empty: string }) {
  if (items.length === 0) return empty ? <EmptyState icon={Gamepad2} title={empty} /> : null;
  return (
    <ul className="grid min-w-0 gap-2">
      {items.map((c) => (
        <ChallengeRow key={c.id} blend={blend} challenge={c} />
      ))}
    </ul>
  );
}

function ChallengeRow({ blend, challenge: c }: { blend: BlendDetail; challenge: Challenge }) {
  const step = nextStep(c);
  return (
    <li className="flex min-w-0 flex-wrap items-center justify-between gap-3 rounded-xl border p-3" data-testid="challenge-row">
      <div className="grid min-w-0 gap-1">
        <p className="flex min-w-0 flex-wrap items-center gap-2 text-sm font-medium">
          <span className="min-w-0 break-words">{c.label}</span>
          {c.goal?.reached && <ToneBadge tone="good">Reached</ToneBadge>}
          {c.status === "closed" && <ToneBadge tone="neutral">Closed</ToneBadge>}
        </p>
        <p className="text-xs text-muted-foreground">{[challengeProgress(c), closesText(c)].filter(Boolean).join(" · ")}</p>
        {c.created_by && (
          <p className="flex flex-wrap items-center gap-1 text-xs text-muted-foreground">
            Started by <Person person={c.created_by} className="text-xs" />
          </p>
        )}
      </div>
      <Button asChild variant={step === "start" || step === "continue" ? "default" : "outline"} size="sm">
        <Link href={challengeHref(blend.id, c.id)}>
          {STEP_WORDS[step]}
          <span className="sr-only">: {c.label}</span>
        </Link>
      </Button>
    </li>
  );
}

// --- starting one ------------------------------------------------------------------------------------------------------

const AUTO = "auto";

function StartChallenge({ blend, list }: { blend: BlendDetail; list: ChallengeList }) {
  const router = useRouter();
  const client = useQueryClient();
  const id = useId();
  const blockedAll = readOnlyReason(blend) ?? (blend.me?.role === "viewer" ? "Viewers listen along. Ask the owner to make you a participant." : null);
  const [kind, setKind] = useState<string>(() => (list.kinds.find((k) => kindBlocked(k.id, blend, list.modules === true) === null) ?? list.kinds[0])?.id ?? "");
  const [count, setCount] = useState(5);
  const [difficulty, setDifficulty] = useState<QuizDifficulty>("normal");
  const [target, setTarget] = useState(5);
  const [person, setPerson] = useState<string>(AUTO);
  const [days, setDays] = useState<string>("none");
  const [modules, setModules] = useState(false);
  const [refused, setRefused] = useState<Record<string, string>>({});
  const [started, setStarted] = useState<BlendJob | null>(null);
  const [error, setError] = useState<string | null>(null);
  const chosen = list.kinds.find((k) => k.id === kind) ?? null;
  const isGoal = GOAL_KINDS.has(kind);
  const people = useQuery({ queryKey: challengeKeys.people(blend.id), queryFn: () => challengesApi.people(blend.id), enabled: kind === "explore_genre", retry: retryBlends });
  const named = people.data ? genrePeople(people.data.items) : [];

  const job = useTrackedJob(blend.id, started, (done) => {
    const made = madeChallenge(done.result ?? {});
    if (done.status === "completed" && made.id) {
      for (const warning of made.warnings) toast.info(warning);
      void client.invalidateQueries({ queryKey: blendKeys.history(blend.id) });
      router.push(challengeHref(blend.id, made.id));
    }
  });

  const create = useMutation({
    mutationFn: (body: NewChallenge) => challengesApi.create(blend.id, body),
    onSuccess: (made) => {
      setError(null);
      void client.invalidateQueries({ queryKey: blendKeys.history(blend.id) });
      if (made.challenge) router.push(challengeHref(blend.id, made.challenge.id));
      else setStarted(made.job);
    },
    onError: (e, body) => {
      const why = refusalText(e);
      if (why) setRefused((r) => ({ ...r, [body.kind]: why }));
      setError(why ?? "Couldn’t start the challenge. Try again.");
    },
  });

  const countOk = Number.isInteger(count) && count >= 3 && count <= 10;
  const targetOk = Number.isInteger(target) && target >= 1 && target <= 100;
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!chosen || (isGoal ? !targetOk : !countOk)) return;
    const body: NewChallenge = { kind };
    if (isGoal) body.target = target;
    else {
      body.count = count;
      body.difficulty = difficulty;
      if (list.modules && modules && kind !== "module") body.modules = true;
    }
    if (kind === "explore_genre" && person !== AUTO) body.member_id = person;
    if (days !== "none") body.days = Number(days);
    create.mutate(body);
  };

  return (
    <Section id="challenges-start" title="Start a challenge" description="Everyone in the Blend can take part. Questions about a person only come from what they share." testId="challenges-start">
      {blockedAll ? (
        <p className="text-sm text-muted-foreground" data-testid="challenges-start-blocked">
          {blockedAll}
        </p>
      ) : list.kinds.length === 0 ? (
        <p className="text-sm text-muted-foreground">There are no kinds of challenges on this server.</p>
      ) : (
        <form className="grid max-w-3xl gap-5 rounded-xl border p-4" onSubmit={submit}>
          <fieldset className="grid gap-2">
            <legend className="mb-1 text-sm font-medium">Kind</legend>
            <RadioGroup value={kind} onValueChange={setKind} className="grid gap-3">
              {list.kinds.map((k) => {
                const blocked = kindBlocked(k.id, blend, list.modules === true);
                const why = blocked ?? refused[k.id] ?? null;
                return (
                  <div key={k.id} className="flex items-start gap-3" data-testid="challenge-kind">
                    <RadioGroupItem value={k.id} id={`${id}-${k.id}`} aria-describedby={`${id}-${k.id}-d`} disabled={blocked !== null} className="mt-0.5" />
                    <div className="grid gap-0.5">
                      <Label htmlFor={`${id}-${k.id}`} className="flex flex-wrap items-center gap-2 text-sm">
                        {k.label}
                        {k.id === "module" && <Puzzle aria-hidden className="size-3.5 text-muted-foreground" />}
                      </Label>
                      <p id={`${id}-${k.id}-d`} className="text-xs text-muted-foreground">
                        {k.description}
                        {why && <span className="block text-foreground">Not possible now: {why.replace(/^./, (c) => c.toUpperCase())}</span>}
                      </p>
                    </div>
                  </div>
                );
              })}
            </RadioGroup>
          </fieldset>
          {chosen && !isGoal && (
            <div className="grid gap-4 sm:grid-cols-2">
              <FormField label="Questions" hint="3 to 10." error={countOk ? null : "Enter a whole number from 3 to 10."}>
                {(control) => <NumberInput {...control} value={count} onValueChange={setCount} />}
              </FormField>
              {kind === "guess_song" && (
                <FormField label="Clip length" hint="Shorter clips are harder.">
                  {(control) => (
                    <SelectField {...control} value={difficulty} onValueChange={setDifficulty} options={CHALLENGE_DIFFICULTIES.map((d) => ({ value: d.value, label: `${d.label}: ${d.description.toLowerCase()}` }))} />
                  )}
                </FormField>
              )}
            </div>
          )}
          {chosen && !isGoal && list.modules && kind !== "module" && (
            <SwitchRow
              title="Also questions from extensions"
              description="Up to half of the questions come from this Blend’s extensions. Each says which one wrote it."
              control={(props) => <Switch {...props} checked={modules} onCheckedChange={setModules} />}
            />
          )}
          {chosen && isGoal && (
            <FormField
              label={kind === "explore_genre" ? "Plays to reach" : "Tracks everyone likes"}
              hint="1 to 100."
              error={targetOk ? null : "Enter a whole number from 1 to 100."}
              className="max-w-56"
            >
              {(control) => <NumberInput {...control} value={target} onValueChange={setTarget} />}
            </FormField>
          )}
          {kind === "explore_genre" && (
            <FormField label="Whose favorite genre" hint="Only people who show their name can be chosen. Sonara picks one of their top three genres.">
              {(control) => (
                <SelectField
                  {...control}
                  value={person}
                  onValueChange={setPerson}
                  options={[{ value: AUTO, label: "Let Sonara choose" }, ...named.map((p) => ({ value: p.member_id, label: p.name }))]}
                />
              )}
            </FormField>
          )}
          <FormField label="Open for" className="max-w-56">
            {(control) => (
              <SelectField
                {...control}
                value={days}
                onValueChange={setDays}
                options={[
                  { value: "none", label: "Until someone closes it" },
                  { value: "1", label: "1 day" },
                  { value: "7", label: "7 days" },
                  { value: "14", label: "14 days" },
                  { value: "30", label: "30 days" },
                  { value: "90", label: "90 days" },
                ]}
              />
            )}
          </FormField>
          {error && (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          )}
          <Button type="submit" className="justify-self-start" disabled={!chosen || create.isPending || jobRunning(job)} data-testid="challenge-start">
            {create.isPending ? "Starting…" : "Start"}
          </Button>
          <JobStatus job={job} label="Writing the questions" showFinished />
        </form>
      )}
    </Section>
  );
}

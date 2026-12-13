"use client";

/**
 * Sonara Time Machine (Phase 41), W1: listening sessions (`/time-machine/sessions`, `GET /timemachine/sessions`). No
 * source keeps sessions, so each one is reconstructed from plays close together on one source and device; the gap that
 * splits them is your setting or the one chosen here (5–240 minutes). Up to 92 days at a time (the last 30 by default),
 * newest first, grouped by day; "About" marks start and end times that are approximate (plays without a known length,
 * times known only to the minute). Times are in your time zone. Replay plays a session again in order: new plays,
 * nothing backdated.
 */
import { useInfiniteQuery, useMutation } from "@tanstack/react-query";
import { Play, Timer } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { TimeMachineOff } from "@/components/timemachine/time-machine-shell";
import { Button } from "@/components/ui/button";
import { NumberInput } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { useAuth } from "@/lib/auth/auth-provider";
import { disabledReason, retryUnlessDisabled } from "@/lib/timemachine/api";
import { countLabel, formatDay, formatListening } from "@/lib/timemachine/format";
import { playItems } from "@/lib/timemachine/items";
import { approximateText, MAX_GAP, MAX_RANGE_DAYS, MIN_GAP, rangeError, sessionKeys, sessionsApi, type SessionSummary, sessionTimes, sourcesText } from "@/lib/timemachine/sessions";
import { isLocalDay } from "@/lib/timemachine/timeline";

/** The person's time zone (the one Time Machine counts days in; UTC when unset). */
export function useTimeZone(): string {
  const { preferences } = useAuth();
  return preferences?.timezone || "UTC";
}

export function sessionHref(id: string, gap: number | null): string {
  return `/time-machine/sessions/${id}${gap !== null ? `?gap=${gap}` : ""}`;
}

/** Play a session again from its first playable recording (loads its plays first). */
export function ReplayButton({ id, gap, label, size = "sm" }: { id: string; gap: number | null; label: string; size?: "sm" | "default" }) {
  const replay = useMutation({
    mutationFn: () => sessionsApi.get(id, gap),
    onSuccess: (session) => playItems(session.items, undefined, { contextId: `session:${id}` }),
    onError: (e) => toast.error(errorMessage(e, "Couldn’t load the session.")),
  });
  return (
    <Button variant="outline" size={size} onClick={() => replay.mutate()} disabled={replay.isPending} aria-label={`Replay ${label}`} data-testid="session-replay">
      <Play aria-hidden /> Replay
    </Button>
  );
}

function SessionRow({ session, tz, gap }: { session: SessionSummary; tz: string; gap: number | null }) {
  const times = sessionTimes(session, tz);
  const label = `the session on ${formatDay(session.day, "long")}, ${times}`;
  return (
    <li className="flex flex-wrap items-center justify-between gap-3 px-4 py-3" data-testid="session-row">
      <div className="grid min-w-0 gap-0.5">
        <Link href={sessionHref(session.id, gap)} className="font-medium tabular-nums underline-offset-4 hover:underline focus-visible:underline">
          {times}
        </Link>
        <p className="text-sm text-muted-foreground">
          {countLabel(session.plays, "play")} · {countLabel(session.recordings, "recording")}
          {session.listened_ms > 0 && ` · ${formatListening(session.listened_ms)}`}
          {session.unknown_durations > 0 && ` · ${countLabel(session.unknown_durations, "play")} without a known length`}
        </p>
        <p className="text-xs text-muted-foreground">{sourcesText(session)}</p>
        {session.approximate && <p className="text-xs text-muted-foreground">{approximateText(session)}</p>}
      </div>
      <div className="flex items-center gap-2">
        {session.approximate && <ToneBadge tone="neutral">Approximate</ToneBadge>}
        {session.truncated && <ToneBadge tone="warning">First 48 hours</ToneBadge>}
        <ReplayButton id={session.id} gap={gap} label={label} />
      </div>
    </li>
  );
}

function byDay(items: SessionSummary[]): { day: string; sessions: SessionSummary[] }[] {
  const out: { day: string; sessions: SessionSummary[] }[] = [];
  for (const s of items) {
    const last = out[out.length - 1];
    if (last && last.day === s.day) last.sessions.push(s);
    else out.push({ day: s.day, sessions: [s] });
  }
  return out;
}

export function SessionsPage() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const tz = useTimeZone();
  const from = isLocalDay(params.get("from")) ? params.get("from") : null;
  const to = isLocalDay(params.get("to")) ? params.get("to") : null;
  const rawGap = Number(params.get("gap"));
  const gap = params.get("gap") && Number.isInteger(rawGap) && rawGap >= MIN_GAP && rawGap <= MAX_GAP ? rawGap : null;
  const [draft, setDraft] = useState({ from: from ?? "", to: to ?? "", gap: gap as number | null });
  const [error, setError] = useState<string | null>(null);

  const query = useInfiniteQuery({
    queryKey: sessionKeys.list({ from, to, gap }),
    queryFn: ({ pageParam }) => sessionsApi.list({ from, to, gap, cursor: pageParam, limit: 50 }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    retry: retryUnlessDisabled,
  });
  const reason = disabledReason(query.error);
  if (reason) return <TimeMachineOff reason={reason} />;

  const first = query.data?.pages[0];
  const items = query.data?.pages.flatMap((p) => p.items) ?? [];
  const groups = byDay(items);
  const apply = (next: { from: string; to: string; gap: number | null }) => {
    const q = new URLSearchParams();
    if (next.from) q.set("from", next.from);
    if (next.to) q.set("to", next.to);
    if (next.gap !== null) q.set("gap", String(next.gap));
    const text = q.toString();
    router.replace(text ? `${pathname}?${text}` : pathname, { scroll: false });
  };

  return (
    <div className="grid min-w-0 gap-5" data-testid="sessions-page">
      <div className="grid gap-1">
        <h2 className="text-lg font-semibold tracking-tight">Listening sessions</h2>
        <p className="text-sm text-muted-foreground">
          Sessions are reconstructed from plays close together on one source and device; no source keeps them. Times are in your time zone ({tz}).
        </p>
      </div>
      <form
        className="flex flex-wrap items-end gap-3"
        noValidate
        onSubmit={(e) => {
          e.preventDefault();
          const both = draft.from || draft.to;
          const problem = both ? rangeError(draft.from, draft.to) : null;
          const gapProblem = draft.gap !== null && (!Number.isInteger(draft.gap) || draft.gap < MIN_GAP || draft.gap > MAX_GAP) ? `Enter a whole number from ${MIN_GAP} to ${MAX_GAP}.` : null;
          setError(problem ?? gapProblem);
          if (!problem && !gapProblem) apply(draft);
        }}
      >
        <FormField label="From" className="w-40">
          {(control) => <Input {...control} type="date" value={draft.from} onChange={(e) => setDraft({ ...draft, from: e.target.value })} data-testid="sessions-from" />}
        </FormField>
        <FormField label="To" className="w-40">
          {(control) => <Input {...control} type="date" value={draft.to} onChange={(e) => setDraft({ ...draft, to: e.target.value })} data-testid="sessions-to" />}
        </FormField>
        <FormField label="Gap between sessions" className="w-48" hint={draft.gap === null ? `Empty: your setting${first ? ` (${first.gap_min} min)` : ""}` : `${MIN_GAP}–${MAX_GAP} minutes`}>
          {(control) => <NumberInput {...control} value={draft.gap} onValueChange={(v) => setDraft({ ...draft, gap: Number.isNaN(v) ? null : v })} suffix="min" data-testid="sessions-gap" />}
        </FormField>
        <Button type="submit" variant="outline" data-testid="sessions-apply">
          Show sessions
        </Button>
        {error && (
          <p className="basis-full text-sm text-destructive" role="alert">
            {error}
          </p>
        )}
        <p className="basis-full text-xs text-muted-foreground">Up to {MAX_RANGE_DAYS} days at a time; without dates, the last 30 days.</p>
      </form>

      {query.isPending && <ListSkeleton rows={5} />}
      {query.isError && <ErrorState error={query.error} title="Couldn’t load your sessions" onRetry={() => void query.refetch()} />}
      {first && (
        <p className="text-sm text-muted-foreground" data-testid="sessions-range">
          {formatDay(first.from, "long")} – {formatDay(first.to, "long")} · sessions split after {first.gap_min} minutes without a play
        </p>
      )}
      {query.isSuccess && items.length === 0 && <EmptyState icon={Timer} title="No sessions in these days" description="Sonara’s listening history has no plays in these days. Choose other days, or import your history in the Migration center." />}
      {groups.map((g) => (
        <section key={g.day} aria-labelledby={`sessions-${g.day}`} className="grid gap-2">
          <h3 id={`sessions-${g.day}`} className="text-sm font-semibold">
            {formatDay(g.day, "long")}
          </h3>
          <ul className="divide-y rounded-2xl border border-border/70 bg-muted/20">
            {g.sessions.map((s) => (
              <SessionRow key={s.id} session={s} tz={tz} gap={gap} />
            ))}
          </ul>
        </section>
      ))}
      {query.hasNextPage && (
        <div>
          <Button variant="outline" onClick={() => void query.fetchNextPage()} disabled={query.isFetchingNextPage}>
            {query.isFetchingNextPage ? "Loading…" : "Show more sessions"}
          </Button>
        </div>
      )}
    </div>
  );
}

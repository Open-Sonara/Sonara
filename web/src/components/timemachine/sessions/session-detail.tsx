"use client";

/**
 * Sonara Time Machine (Phase 41), W1: one reconstructed listening session (`/time-machine/sessions/[id]`,
 * `GET /timemachine/sessions/{id}`): its plays in order with how long each played (when known), skips and the time
 * precision; when it started and ended ("About" when approximate), sources and device. Replay plays it again in order
 * from its first playable recording; "Continue from here" plays it from any recording. Replaying makes ordinary new
 * plays: nothing is backdated and the session itself never changes. Recordings that can't be played now stay in their
 * place, and the exact historical file is never promised (only noted).
 */
import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, ListStart } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { CoverageNote } from "@/components/timemachine/shared/coverage-note";
import { ItemActions } from "@/components/timemachine/shared/item-actions";
import { ItemList } from "@/components/timemachine/shared/item-list";
import { TimeMachineOff } from "@/components/timemachine/time-machine-shell";
import { Button } from "@/components/ui/button";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { disabledReason, retryUnlessDisabled } from "@/lib/timemachine/api";
import { countLabel, formatDay, formatListening } from "@/lib/timemachine/format";
import { isPlayableItem, playItems, type TimeMachineItem } from "@/lib/timemachine/items";
import { approximateText, clockTime, MAX_GAP, MIN_GAP, sessionItemNote, sessionKeys, sessionsApi, sessionTimes, sourcesText } from "@/lib/timemachine/sessions";
import { useTimeZone } from "./sessions-page";

export function SessionDetailPage({ id }: { id: string }) {
  const params = useSearchParams();
  const raw = Number(params.get("gap"));
  const gap = params.get("gap") && Number.isInteger(raw) && raw >= MIN_GAP && raw <= MAX_GAP ? raw : null;
  const tz = useTimeZone();
  const query = useQuery({ queryKey: sessionKeys.detail(id, gap), queryFn: () => sessionsApi.get(id, gap), retry: retryUnlessDisabled });
  const reason = disabledReason(query.error);
  if (reason) return <TimeMachineOff reason={reason} />;
  if (query.isPending) return <ListSkeleton rows={6} />;
  if (query.isError) return <ErrorState error={query.error} title="Couldn’t load this session" onRetry={() => void query.refetch()} />;

  const s = query.data;
  const contextId = `session:${s.id}`;
  const label = `Session on ${formatDay(s.day, "long")}`;
  const continueFrom = (item: TimeMachineItem) => playItems(s.items, item.position, { contextId });
  return (
    <div className="grid min-w-0 gap-5" data-testid="session-detail">
      <div>
        <Button asChild variant="ghost" size="sm">
          <Link href={`/time-machine/sessions${gap !== null ? `?gap=${gap}` : ""}`}>
            <ArrowLeft aria-hidden /> All sessions
          </Link>
        </Button>
      </div>
      <div className="grid gap-3 rounded-2xl border border-border/70 bg-muted/30 p-4 sm:p-5">
        <div className="grid gap-1">
          <h2 className="text-lg font-semibold tracking-tight">{label}</h2>
          <p className="text-sm tabular-nums">{sessionTimes(s, tz)}</p>
          <p className="text-sm text-muted-foreground">
            {countLabel(s.plays, "play")} · {countLabel(s.recordings, "recording")}
            {s.listened_ms > 0 && ` · ${formatListening(s.listened_ms)}`}
            {s.unknown_durations > 0 && ` · ${countLabel(s.unknown_durations, "play")} without a known length`}
          </p>
          <p className="text-sm text-muted-foreground">{sourcesText(s)}</p>
        </div>
        <div className="flex flex-wrap gap-2">
          <ToneBadge tone="neutral">Reconstructed</ToneBadge>
          {s.approximate && <ToneBadge tone="neutral">Approximate</ToneBadge>}
          {s.truncated && <ToneBadge tone="warning">First 48 hours only</ToneBadge>}
        </div>
        <p className="text-xs text-muted-foreground">
          {s.reason} Sessions split after {s.gap_min} minutes without a play.
          {s.approximate && ` ${approximateText(s)}`}
          {s.truncated && " Plays continued for more than 48 hours, so only the first 48 are shown."}
        </p>
        {s.warnings.length > 0 && <CoverageNote warnings={s.warnings} />}
        <ItemActions items={s.items} label={label} contextId={contextId} playlistName={label} />
        <p className="text-xs text-muted-foreground">Playing it again makes new plays. The session and its plays don’t change.</p>
      </div>
      <ItemList
        items={s.items}
        label={`Plays in the ${label.toLowerCase()}`}
        contextId={contextId}
        evidence={(item) => sessionItemNote(item)}
        substitution="changed"
        hidden={s.hidden}
        skipped={s.skipped}
        trailing={(item) => (item.played_at ? <span className="text-xs text-muted-foreground tabular-nums">{clockTime(item.played_at, tz)}</span> : null)}
        menuExtra={(item, kit) => (
          <kit.Item onSelect={() => continueFrom(item)}>
            <ListStart aria-hidden /> Continue the session from here
          </kit.Item>
        )}
        referenceActions={(item) =>
          s.items.some((other) => other.position > item.position && isPlayableItem(other)) ? (
            <Button variant="ghost" size="sm" onClick={() => continueFrom(item)} data-testid="session-continue">
              Continue from the next playable recording
            </Button>
          ) : null
        }
        testId="session-items"
      />
    </div>
  );
}

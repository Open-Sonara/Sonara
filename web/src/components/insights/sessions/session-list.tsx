"use client";

/** Sonara Insights (Phase 43), W1: listening sessions as a list: when, how long, how much music, and who was heard. */
import Link from "next/link";
import { Checkbox } from "@/components/ui/checkbox";
import type { UUID } from "@/lib/api/types";
import type { ListeningSession } from "@/lib/insights/w1/types";
import { dayText, plays, sessionLength, sessionTimes, someNames, whereText } from "@/lib/insights/w1/words";
import { formatListening } from "@/lib/stats/stats";
import { LINK } from "../listening/common";

export interface Choosing {
  chosen: readonly UUID[];
  /** No more can be chosen. */
  full: boolean;
  toggle: (session: ListeningSession) => void;
}

/** `search`: the period, which the session's own page keeps for the way back. */
export function SessionList({ sessions, zone, search = "", choosing, label = "Sessions" }: { sessions: readonly ListeningSession[]; zone: string; search?: string; choosing?: Choosing; label?: string }) {
  return (
    <ul className="grid min-w-0 divide-y rounded-2xl border bg-card" aria-label={label} data-testid="session-list">
      {sessions.map((s) => {
        const chosen = choosing?.chosen.includes(s.id) ?? false;
        const name = `${dayText(s.day)}, ${sessionTimes(s, zone).replace(/^About/, "about")}`;
        return (
          <li key={s.id} className="flex min-w-0 items-start gap-3 px-3 py-3 md:px-4">
            {choosing && (
              <span className="grid size-6 shrink-0 place-items-center">
                {!s.summarized && <Checkbox checked={chosen} disabled={!chosen && choosing.full} onCheckedChange={() => choosing.toggle(s)} aria-label={`Compare the session of ${name}`} />}
              </span>
            )}
            <div className="grid min-w-0 flex-1 gap-0.5">
              <div className="flex min-w-0 flex-wrap items-baseline justify-between gap-x-4">
                {s.summarized ? (
                  <span className="min-h-6 min-w-0 text-sm font-medium">{name}</span>
                ) : (
                  <Link href={`/insights/listening/sessions/${s.id}${search}`} className={`min-h-6 min-w-0 text-sm font-medium ${LINK}`}>
                    {name}
                  </Link>
                )}
                <span className="text-sm tabular-nums">{sessionLength(s)}</span>
              </div>
              <p className="text-xs text-muted-foreground tabular-nums">{[plays(s.plays), s.listened_ms > 0 ? `${formatListening(s.listened_ms)} of music` : null, whereText(s), s.summarized && "only sums kept"].filter(Boolean).join(" · ")}</p>
              {s.artists.length > 0 && (
                <p className="text-left text-xs break-words text-muted-foreground" dir="auto">
                  {someNames(s.artists, s.different_artists)}
                </p>
              )}
            </div>
          </li>
        );
      })}
    </ul>
  );
}

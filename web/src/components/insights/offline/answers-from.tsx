"use client";

/**
 * Sonara Insights (Phase 43), W1: numbers that aren't the latest say from when they are: without a connection, and where newer
 * ones couldn't be had (58.55, 58.56). One line above the page speaks for everything on it.
 */
import { useQueryClient } from "@tanstack/react-query";
import { RotateCw, WifiOff } from "lucide-react";
import { useCallback, useEffect, useMemo, useState, useSyncExternalStore } from "react";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/states";
import { type AnswersFrom, answersFrom, keepAnswers, NOT_HERE } from "@/lib/insights/w1/offline";
import { formatDateTime } from "@/lib/utils/format";
import { useOfflineStore } from "@/stores/offline-store";

/** Keeps what the pages are told for the next time without a connection. True once what was kept before is there. */
export function useKeptAnswers(owner: string | null): boolean {
  const client = useQueryClient();
  const [ready, setReady] = useState(false);
  useEffect(() => {
    if (!owner) return;
    const kept = keepAnswers(client, owner);
    let left = false;
    void kept.ready.then(() => {
      if (!left) setReady(true);
    });
    return () => {
      left = true;
      kept.stop();
    };
  }, [client, owner]);
  return ready || !owner;
}

/** What was there before this page was loaded is from another time. */
const OPENED_AT = typeof performance === "undefined" ? 0 : performance.timeOrigin;

function useAnswersFrom(): AnswersFrom | null {
  const client = useQueryClient();
  const online = useOfflineStore((s) => s.online);
  const subscribe = useCallback((changed: () => void) => client.getQueryCache().subscribe(changed), [client]);
  const read = useCallback(() => JSON.stringify(answersFrom(client, { online, openedAt: OPENED_AT })), [client, online]);
  const said = useSyncExternalStore(subscribe, read, () => "null");
  return useMemo(() => JSON.parse(said) as AnswersFrom | null, [said]);
}

/** "These numbers are from Dec 17, 2026, 2:02 PM." */
export function fromText({ at, some }: Pick<AnswersFrom, "at" | "some">): string | null {
  return at === null ? null : `${some ? "Some of these numbers are" : "These numbers are"} from ${formatDateTime(new Date(at).toISOString())}.`;
}

export function AnswersFromWhen() {
  const client = useQueryClient();
  const from = useAnswersFrom();
  if (!from) return null;
  const offline = from.why === "offline";
  // A part that failed says so in its own place, with its own "Try again".
  if (!offline && from.at === null) return null;
  const said = [offline ? "You’re offline." : from.asking ? null : "Newer numbers couldn’t be loaded.", fromText(from), offline && from.missing ? "What wasn’t opened on this device before needs a connection." : null];
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-2 rounded-lg border bg-muted/40 p-3 text-sm print:border-0 print:p-0" data-testid="insights-from">
      <WifiOff className="size-4 shrink-0 text-muted-foreground print:hidden" aria-hidden />
      <p className="min-w-0 flex-1 basis-60 text-pretty" role="status">
        {said.filter(Boolean).join(" ")}
      </p>
      {!offline && (
        <Button size="sm" variant="outline" className="print:hidden" disabled={from.asking} onClick={() => void client.refetchQueries({ queryKey: ["insights"], type: "active", predicate: (q) => q.state.status === "error" || q.state.dataUpdatedAt < OPENED_AT })}>
          <RotateCw aria-hidden /> {from.asking ? "Loading…" : "Try again"}
        </Button>
      )}
    </div>
  );
}

/** One part of a page that was never opened here, in its place. */
export function NotHere({ title }: { title?: string }) {
  return <EmptyState icon={WifiOff} title={title ?? "Not kept on this device"} description={NOT_HERE.message} />;
}

/** Nothing of Insights was opened here before. */
export function NeedsConnection() {
  return <EmptyState icon={WifiOff} title="Insights needs a connection" description="What you look at here is kept on this device, so you can read it again without one. Nothing was kept yet." />;
}

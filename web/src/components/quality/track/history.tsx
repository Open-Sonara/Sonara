"use client";

/**
 * Sonara Quality (Phase 36), QX: a recording's quality history in its Quality section (§52.33): the latest entries,
 * and a link to all of them on the Upgrade History page. Owned by QX.
 */
import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { HistoryEntryItem } from "@/components/quality/experience/history-entry";
import { experienceApi, experienceKeys } from "@/lib/quality/experience";
import type { QualityPart, QualityPartProps } from "./types";

const LATEST = 5;

function HistoryPart({ trackId }: QualityPartProps) {
  const history = useQuery({ queryKey: experienceKeys.trackHistory(trackId), queryFn: () => experienceApi.trackHistory(trackId, null, LATEST) });
  if (history.isPending) return <ListSkeleton rows={2} />;
  if (history.isError) return <ErrorState error={history.error} title="Couldn’t load this recording’s quality history" onRetry={() => void history.refetch()} />;
  if (history.data.items.length === 0) return <p className="text-sm text-muted-foreground">Nothing has happened to this recording’s quality yet: analyses, upgrades and backups appear here.</p>;
  return (
    <div className="grid gap-2" data-testid="track-quality-history">
      <ul className="divide-y rounded-2xl border bg-card">
        {history.data.items.map((entry) => (
          <HistoryEntryItem key={entry.id} entry={entry} showRecording={false} />
        ))}
      </ul>
      {history.data.next_cursor && (
        <Link href={`/quality/history?track=${encodeURIComponent(trackId)}`} className="justify-self-start text-sm underline underline-offset-4">
          All of this recording’s quality history
        </Link>
      )}
    </div>
  );
}

export const History: QualityPart = { available: true, heading: "History", Component: HistoryPart };

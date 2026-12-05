"use client";

/**
 * Sonara Quality (Phase 36), QA: Corrupted Recordings (`/quality/corrupted`): files whose last verification found
 * damage. Files that only couldn't be read (storage offline) aren't listed. Sonara never repairs or deletes them;
 * people verify again, or replace them from a backup or a better source.
 */
import { useInfiniteQuery } from "@tanstack/react-query";
import { ShieldCheck } from "lucide-react";
import { LoadMore } from "@/components/library/cards";
import { PageIntro } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { analysisApi, analysisKeys, FAILURE_LABELS, formatMs, labelOf, LEVEL_LABELS, type FailureItem } from "@/lib/quality/analysis";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { FileTitle, IntegrityBadge, useAnalysisActions } from "./common";

export function CorruptedPage() {
  const list = useInfiniteQuery({
    queryKey: analysisKeys.failures,
    queryFn: ({ pageParam }) => analysisApi.failures({ cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  const rows = list.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <div className="grid min-w-0 gap-4" data-testid="corrupted-recordings">
      <PageIntro
        title="Corrupted recordings"
        description="Files whose last check found damage: an unreadable header, decoder errors, missing audio at the end or a checksum that doesn’t match. Files that couldn’t be read because their storage was offline aren’t listed; that isn’t damage. Sonara never repairs or deletes these files: verify again, or replace them from a backup or a better source."
      />
      {list.isPending ? (
        <ListSkeleton rows={4} />
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load the list" onRetry={() => void list.refetch()} />
      ) : rows.length === 0 ? (
        <EmptyState icon={ShieldCheck} title="No damaged files found" description="Files appear here when a verification finds damage. Audio health shows how much of the library has been verified." />
      ) : (
        <>
          <ul className="grid gap-2" aria-label="Damaged files" data-testid="corrupted-list">
            {rows.map((item) => (
              <FailureRow key={item.audio_file_id} item={item} />
            ))}
          </ul>
          <LoadMore hasMore={Boolean(list.hasNextPage)} loading={list.isFetchingNextPage} onLoad={() => void list.fetchNextPage()} />
        </>
      )}
    </div>
  );
}

function FailureRow({ item }: { item: FailureItem }) {
  const { verify } = useAnalysisActions(item.track_id);
  const check = item.check;
  const level = check?.level === "metadata" || check?.level === "checksum" ? check.level : "full_decode";
  return (
    <li className="grid min-w-0 gap-2 rounded-xl border bg-card p-3" data-testid="corrupted-row">
      <div className="flex min-w-0 flex-wrap items-start gap-2">
        <div className="min-w-0 flex-1">
          <FileTitle file={item} />
        </div>
        <IntegrityBadge status={item.integrity_status} />
      </div>
      {check && (
        <div className="grid gap-1 text-xs">
          <p>
            <span className="font-medium">{labelOf(FAILURE_LABELS, check.failure, "Failed")}</span>
            <span className="text-muted-foreground">
              {" "}
              · {labelOf(LEVEL_LABELS, check.level)} check{" "}
              <span title={formatDateTime(check.checked_at)}>{formatRelativeTime(check.checked_at)}</span>
            </span>
          </p>
          {check.detail && <p className="break-words text-muted-foreground">{check.detail}</p>}
          {(check.measured_duration_ms != null || check.header_duration_ms != null) && (
            <p className="text-muted-foreground">
              Decoded {formatMs(check.measured_duration_ms)}
              {check.header_duration_ms != null ? `, the header says ${formatMs(check.header_duration_ms)}` : ""}
              {check.decoder_messages ? ` · ${check.decoder_messages.toLocaleString("en-US")} decoder ${check.decoder_messages === 1 ? "message" : "messages"}` : ""}
            </p>
          )}
        </div>
      )}
      {item.track_id && (
        <div className="flex flex-wrap gap-2">
          <Button
            variant="outline"
            size="sm"
            disabled={verify.isPending}
            onClick={() => verify.mutate({ ids: [item.audio_file_id], level })}
            aria-label={`Verify again: ${item.title ?? "this file"}`}
          >
            <ShieldCheck aria-hidden /> Verify again
          </Button>
        </div>
      )}
    </li>
  );
}

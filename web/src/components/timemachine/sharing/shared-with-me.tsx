"use client";

/**
 * Sonara Time Machine (Phase 41), W3: "Shared with me" (`/time-machine/shared`): what other people on this server
 * shared with you or one of your roles, newest first, and one share read-only (`/time-machine/shared/[id]`): who
 * shared it and when, what they left out, and the frozen copy through your own access rules. Nothing here plays or
 * changes anything; a share that was stopped is simply gone.
 */
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { ArrowLeft, Inbox, Link2Off } from "lucide-react";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { isApiError } from "@/lib/api/errors";
import { disabledReason, retryUnlessDisabled } from "@/lib/timemachine/api";
import { formatInstantDay } from "@/lib/timemachine/format";
import { REDACTION_LABELS, REDACTIONS, shareKeys, sharesApi, subjectLabel, type SharedView } from "@/lib/timemachine/shares";
import { TimeMachineOff } from "../time-machine-shell";
import { SnapshotView } from "./snapshot-view";
import { useTimeMachineSharing } from "./use-sharing";

function day(at: string): string {
  return formatInstantDay(at, "long");
}

export function SharedWithMeList() {
  const sharing = useTimeMachineSharing();
  const list = useInfiniteQuery({
    queryKey: shareKeys.received,
    queryFn: ({ pageParam }) => sharesApi.received(pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    retry: retryUnlessDisabled,
  });
  const heading = (
    <div className="grid gap-1">
      <h2 className="text-lg font-semibold tracking-tight">Shared with me</h2>
      <p className="text-sm text-muted-foreground">Memories, eras, soundtracks and more that people on this server shared with you. Each is a copy as it was when they shared it.</p>
    </div>
  );
  if (list.isPending) {
    return (
      <div className="grid gap-4">
        {heading}
        <ListSkeleton rows={3} />
      </div>
    );
  }
  if (list.isError) {
    const reason = disabledReason(list.error);
    if (reason) return <TimeMachineOff reason={reason} />;
    return (
      <div className="grid gap-4">
        {heading}
        <ErrorState error={list.error} title="Couldn’t load what was shared with you" onRetry={() => void list.refetch()} />
      </div>
    );
  }
  const items = list.data.pages.flatMap((p) => p.items);
  return (
    <div className="grid gap-4" data-testid="timemachine-shared">
      {heading}
      {items.length === 0 ? (
        <EmptyState
          icon={Inbox}
          title="Nothing has been shared with you yet"
          description={
            sharing.reason === "off"
              ? "Sharing is turned off on this server, so nothing shared can be opened."
              : sharing.reason === "demo"
                ? "Demo guests don’t receive shares."
                : "When someone on this server shares a memory, an era or a soundtrack with you, it appears here."
          }
        />
      ) : (
        <ul className="grid gap-2" aria-label="Shared with you">
          {items.map((s) => (
            <li key={s.id}>
              <Link
                href={`/time-machine/shared/${s.id}`}
                className="grid min-w-0 gap-0.5 rounded-xl border bg-card px-4 py-3 outline-none transition-colors hover:bg-accent/50 focus-visible:ring-2 focus-visible:ring-ring"
                data-testid="timemachine-shared-item"
              >
                <span className="truncate font-medium">{s.title}</span>
                <span className="text-sm text-muted-foreground">
                  {subjectLabel(s.subject_kind)} · from {s.owner.name ?? "someone on this server"} · {day(s.created_at)}
                </span>
              </Link>
            </li>
          ))}
        </ul>
      )}
      {list.hasNextPage && (
        <Button variant="outline" className="justify-self-start" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
          {list.isFetchingNextPage ? "Loading…" : "Show more"}
        </Button>
      )}
    </div>
  );
}

function LeftOut({ share }: { share: SharedView }) {
  const left = REDACTIONS.filter((r) => share.redactions?.[r]).map((r) => REDACTION_LABELS[r].label.toLowerCase());
  if (left.length === 0) return null;
  return <p className="text-sm text-muted-foreground">Left out by {share.owner.name ?? "the person who shared it"}: {left.join(", ")}.</p>;
}

export function SharedWithMeView({ id }: { id: string }) {
  const share = useQuery({
    queryKey: shareKeys.receivedOne(id),
    queryFn: () => sharesApi.receivedOne(id),
    // A share that was revoked (404) won't come back by asking again.
    retry: (failures, error) => !(isApiError(error) && error.status === 404) && retryUnlessDisabled(failures, error),
  });
  const back = (
    <Button asChild variant="ghost" size="sm" className="justify-self-start">
      <Link href="/time-machine/shared">
        <ArrowLeft aria-hidden /> Shared with me
      </Link>
    </Button>
  );
  if (share.isPending) {
    return (
      <div className="grid gap-4">
        {back}
        <ListSkeleton rows={4} />
      </div>
    );
  }
  if (share.isError) {
    const reason = disabledReason(share.error);
    if (reason) return <TimeMachineOff reason={reason} />;
    if (isApiError(share.error) && share.error.status === 404) {
      return (
        <div className="grid gap-4">
          {back}
          <EmptyState icon={Link2Off} title="This share isn’t available" description="The person who shared it may have stopped sharing it, or sharing is turned off on this server." />
        </div>
      );
    }
    return (
      <div className="grid gap-4">
        {back}
        <ErrorState error={share.error} title="Couldn’t open this share" onRetry={() => void share.refetch()} />
      </div>
    );
  }
  const s = share.data;
  return (
    <div className="grid min-w-0 gap-4" data-testid="timemachine-shared-view">
      {back}
      <div className="grid gap-1 rounded-xl border bg-muted/40 px-4 py-3 text-sm">
        <p>
          Shared with you by <strong>{s.owner.name ?? "someone on this server"}</strong> on {day(s.created_at)}. Read-only: a copy as it was then.
        </p>
        <LeftOut share={s} />
      </div>
      <SnapshotView snapshot={s.snapshot} title={s.title} owner={s.owner.name ?? "the person who shared it"} hidden={s.hidden} level={2} rowsShown={25} className="rounded-2xl border bg-card p-4 md:p-5" />
    </div>
  );
}

"use client";

import { useInfiniteQuery } from "@tanstack/react-query";
import { ScrollText, Search } from "lucide-react";
import { useState } from "react";
import { PageIntro } from "@/components/settings/settings-section";
import { RequirePermission } from "@/components/settings/settings-nav";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { auditApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import type { AuditLogEntry } from "@/lib/api/types";
import { formatDateTime } from "@/lib/utils/format";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";

const PAGE_SIZE = 50;

function EntryRow({ entry }: { entry: AuditLogEntry }) {
  const hasDetails = entry.details && Object.keys(entry.details).length > 0;
  return (
    <li className="grid gap-1 p-3 sm:grid-cols-[11rem_minmax(0,1fr)] sm:gap-4">
      <time dateTime={entry.created_at} className="text-xs tabular-nums text-muted-foreground">
        {formatDateTime(entry.created_at)}
      </time>
      <div className="grid min-w-0 gap-1">
        <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 text-sm">
          <span className="font-mono text-[0.8rem] font-medium">{entry.action}</span>
          <span className="text-muted-foreground">
            by {entry.actor ? `@${entry.actor.username}` : "system"}
            {entry.target_type && (
              <>
                {" "}
                · {entry.target_type}
                {entry.target_id && <span className="font-mono text-xs"> {entry.target_id.slice(0, 8)}</span>}
              </>
            )}
            {entry.ip_address && <> · {entry.ip_address}</>}
          </span>
        </div>
        {hasDetails && (
          <details className="text-xs">
            <summary className="cursor-pointer text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">
              Details
            </summary>
            <pre className="mt-1 overflow-x-auto rounded-lg bg-muted/60 p-2 font-mono text-[0.7rem]">{JSON.stringify(entry.details, null, 2)}</pre>
          </details>
        )}
      </div>
    </li>
  );
}

function AuditLog() {
  const [filter, setFilter] = useState("");
  const action = useDebouncedValue(filter.trim(), 350);
  const log = useInfiniteQuery({
    queryKey: queryKeys.audit(action),
    queryFn: ({ pageParam }) => auditApi.list({ cursor: pageParam, limit: PAGE_SIZE, action: action || undefined }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  const items = log.data?.pages.flatMap((p) => p.items) ?? [];

  return (
    <div className="grid gap-5">
      <PageIntro title="Audit log" description="Administrative actions on this server, newest first." />
      <div className="relative max-w-sm">
        <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
        <Input
          type="search"
          aria-label="Filter by action"
          placeholder="Filter by action, e.g. user.create"
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          className="pl-8 font-mono text-sm"
          spellCheck={false}
        />
      </div>
      {log.isPending ? (
        <ListSkeleton rows={6} />
      ) : log.isError ? (
        <ErrorState error={log.error} title="Couldn’t load the audit log" onRetry={() => void log.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState icon={ScrollText} title={action ? "No entries for this action" : "No audit entries yet"} />
      ) : (
        <div className="grid gap-3">
          <ol className="divide-y rounded-2xl border bg-card" aria-label="Audit log entries">
            {items.map((entry) => (
              <EntryRow key={entry.id} entry={entry} />
            ))}
          </ol>
          {log.hasNextPage && (
            <Button variant="outline" className="justify-self-center" onClick={() => void log.fetchNextPage()} disabled={log.isFetchingNextPage}>
              {log.isFetchingNextPage ? "Loading…" : "Load older entries"}
            </Button>
          )}
        </div>
      )}
    </div>
  );
}

export default function AuditSettingsPage() {
  return (
    <RequirePermission permission="audit.view">
      <AuditLog />
    </RequirePermission>
  );
}

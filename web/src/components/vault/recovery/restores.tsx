"use client";

/**
 * Sonara Vault (Phase 40), W2: the Restore Center's list (`/vault/restores`, `vault.use`): one's own restores
 * (everyone's for Vault managers), newest first, with their state. Restores start from the Explorer; each opens on
 * its preview, progress and results.
 */
import { useInfiniteQuery } from "@tanstack/react-query";
import { ArchiveRestore, FolderSearch } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import {
  POLICY_TEXT,
  STATE_FILTERS,
  STATE_FILTER_LABELS,
  inProgress,
  restoreKeys,
  restoreStateLabel,
  restoresApi,
  resultCounts,
  selectionText,
  stateTone,
  type Restore,
} from "@/lib/vault/restores";
import { RecoveryPage, ShowMore, When } from "./shared";

function RestoreRow({ restore }: { restore: Restore }) {
  const counts = resultCounts(restore.results);
  const finished = restore.state === "completed" || restore.state === "partial" || restore.state === "failed";
  return (
    <li className="flex flex-wrap items-center gap-3 rounded-xl border p-3" data-testid="vault-restore-row">
      <div className="grid min-w-0 flex-1 basis-56 gap-0.5">
        <span className="flex flex-wrap items-center gap-2">
          <span className="font-medium">{selectionText(restore.selection)}</span>
          <ToneBadge tone={stateTone(restore)}>{restoreStateLabel(restore)}</ToneBadge>
          {restore.results?.undone_at && <ToneBadge tone="neutral">Undone</ToneBadge>}
        </span>
        <span className="text-sm text-muted-foreground">
          <When at={restore.created_at} prefix="Asked" />
          {" · "}
          {POLICY_TEXT[restore.conflict_policy]?.label ?? restore.conflict_policy}
          {finished && ` · ${counts.restored.toLocaleString("en-US")} restored, ${counts.skipped.toLocaleString("en-US")} left as they were, ${counts.failed.toLocaleString("en-US")} failed`}
        </span>
      </div>
      <Button asChild size="sm" variant={inProgress(restore) || restore.state === "preview" ? "default" : "outline"}>
        <Link href={`/vault/restores/${encodeURIComponent(restore.id)}`} aria-label={`Open the restore of ${selectionText(restore.selection)}`}>
          Open
        </Link>
      </Button>
    </li>
  );
}

export function RestoreCenter() {
  const [state, setState] = useState<string>("any");
  const filter = state === "any" ? null : state;
  const list = useInfiniteQuery({
    queryKey: restoreKeys.list(filter),
    queryFn: ({ pageParam }) => restoresApi.list(filter, pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    refetchInterval: (query) => (query.state.data?.pages.some((p) => p.items.some(inProgress)) ? 5000 : false),
  });
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  const options = STATE_FILTERS.map((s) => ({ value: s, label: STATE_FILTER_LABELS[s] ?? s }));
  return (
    <RecoveryPage
      title="Restores"
      permission="vault.use"
      testId="vault-restores"
      description="Restores from recovery points: each starts as a preview of what would change, and nothing changes until you start it. Overwritten things can be put back with Undo."
      actions={
        <Button asChild size="sm" variant="outline">
          <Link href="/vault/explorer">
            <FolderSearch aria-hidden /> Choose what to restore
          </Link>
        </Button>
      }
    >
      <FormField label="State" className="w-full sm:w-64">
        {(control) => <SelectField {...control} value={state} onValueChange={setState} options={options} />}
      </FormField>
      {list.isPending ? (
        <LoadingRegion label="Loading restores">
          <ListSkeleton rows={3} />
        </LoadingRegion>
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load restores" onRetry={() => void list.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState
          icon={ArchiveRestore}
          title={filter ? "No restores in this state" : "No restores yet"}
          description={filter ? "Try another state." : "Open a recovery point in the Explorer, select what to bring back and preview the restore."}
        />
      ) : (
        <>
          <ul className="grid gap-2" aria-label="Restores">
            {items.map((restore) => (
              <RestoreRow key={restore.id} restore={restore} />
            ))}
          </ul>
          <ShowMore hasMore={list.hasNextPage} loading={list.isFetchingNextPage} onLoad={() => void list.fetchNextPage()} />
        </>
      )}
    </RecoveryPage>
  );
}

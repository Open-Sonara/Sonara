"use client";

import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { Import, Plus } from "lucide-react";
import { useState } from "react";
import { ImportStateBadge, MatchBar } from "@/components/imports/import-badges";
import { NewImportDialog } from "@/components/imports/new-import-dialog";
import { PageHeader } from "@/components/layout/page-header";
import { RequirePermission } from "@/components/settings/settings-nav";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { importsApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import type { PlaylistImport } from "@/lib/api/types";
import { isImportActive, sourceLabel } from "@/lib/imports/match-explain";
import { formatRelativeTime } from "@/lib/utils/format";

function ImportRow({ item }: { item: PlaylistImport }) {
  return (
    <li className="relative grid min-w-0 gap-2 p-4" data-testid="import-row">
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <Link
          href={`/imports/${item.id}`}
          className="min-w-0 truncate rounded-sm font-medium outline-none after:absolute after:inset-0 after:content-[''] hover:underline focus-visible:ring-2 focus-visible:ring-ring"
        >
          {item.name}
        </Link>
        <ImportStateBadge state={item.state} />
      </div>
      <p className="truncate text-xs text-muted-foreground">
        {sourceLabel(item.source_type)}
        {item.source_ref ? ` · ${item.source_ref}` : ""} · {formatRelativeTime(item.created_at)}
      </p>
      <MatchBar item={item} />
      <p className="text-xs tabular-nums text-muted-foreground">
        {item.matched.toLocaleString()} of {item.total.toLocaleString()} in your library
        {item.review > 0 && ` · ${item.review.toLocaleString()} to review`}
        {item.unmatched > 0 && ` · ${item.unmatched.toLocaleString()} not found`}
      </p>
    </li>
  );
}

function ImportsList() {
  const [creating, setCreating] = useState(false);
  const imports = useQuery({
    queryKey: queryKeys.imports,
    queryFn: importsApi.list,
    refetchInterval: (q) => (q.state.data?.items.some((i) => isImportActive(i.state)) ? 2000 : false),
  });
  const items = imports.data ? [...imports.data.items].sort((a, b) => b.created_at.localeCompare(a.created_at)) : [];
  return (
    <div className="grid min-w-0 gap-4 pt-4">
      <PageHeader
        title="Imports"
        description="Bring playlists in from Spotify exports, CSV and M3U files, pasted lists or YouTube, and match them against your library."
        actions={
          <Button onClick={() => setCreating(true)}>
            <Plus aria-hidden /> New import
          </Button>
        }
      />
      {imports.isPending ? (
        <ListSkeleton rows={3} />
      ) : imports.isError ? (
        <ErrorState error={imports.error} title="Couldn’t load imports" onRetry={() => void imports.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState
          icon={Import}
          title="No imports yet"
          description="Import a playlist to see which tracks you already have. You review uncertain matches, then turn it into a playlist."
          action={
            <Button onClick={() => setCreating(true)}>
              <Plus aria-hidden /> New import
            </Button>
          }
        />
      ) : (
        <ul className="divide-y rounded-2xl border bg-card" aria-label="Imports">
          {items.map((item) => (
            <ImportRow key={item.id} item={item} />
          ))}
        </ul>
      )}
      <NewImportDialog open={creating} onOpenChange={setCreating} />
    </div>
  );
}

export default function ImportsPage() {
  return (
    <RequirePermission permission="imports.create">
      <ImportsList />
    </RequirePermission>
  );
}

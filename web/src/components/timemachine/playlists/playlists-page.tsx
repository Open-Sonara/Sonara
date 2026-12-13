"use client";

/**
 * Sonara Time Machine (Phase 41), W2: Historical playlists (`/time-machine/playlists`): your own playlists with the
 * versions Sonara Vault keeps of them, and your deleted playlists still in the recycle bin. Each opens its versions on a
 * time slider. Versions are kept from Sonara 1.12.0 on. Needs `vault.use` (Vault's own permission), never for demo
 * guests.
 */
import { useInfiniteQuery } from "@tanstack/react-query";
import { ListMusic, Search } from "lucide-react";
import Link from "next/link";
import { useMemo, useState } from "react";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { EmptyState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { useVaultAccess, VaultAccessNeeded } from "@/components/vault/recovery/shared";
import { retryUnlessDisabled } from "@/lib/timemachine/api";
import { countLabel } from "@/lib/timemachine/format";
import { historicalPlaylistKeys, historicalPlaylistsApi, REVISIONS_START, type PlaylistListPage } from "@/lib/timemachine/playlists";
import { formatDate } from "@/lib/utils/format";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { LoadError, MoreButton, SectionHeading } from "../w2/common";

const PAGE = 50;

function versionsText(versions: number, oldest: string | null): string {
  if (versions === 0) return "No earlier versions kept";
  return `${countLabel(versions, "earlier version")}${oldest ? `, the oldest replaced ${formatDate(oldest)}` : ""}`;
}

export function HistoricalPlaylists() {
  const access = useVaultAccess();
  const [text, setText] = useState("");
  const q = useDebouncedValue(text.trim(), 300);
  const list = useInfiniteQuery({
    queryKey: historicalPlaylistKeys.list(q),
    queryFn: ({ pageParam }) => historicalPlaylistsApi.list({ q, limit: PAGE, offset: pageParam }),
    initialPageParam: 0,
    getNextPageParam: (last: PlaylistListPage, pages) => {
      const loaded = pages.reduce((n, p) => n + p.items.length, 0);
      return last.items.length > 0 && loaded < last.total ? loaded : undefined;
    },
    retry: retryUnlessDisabled,
    enabled: access.use,
  });
  const items = useMemo(() => list.data?.pages.flatMap((p) => p.items) ?? [], [list.data]);
  const deleted = list.data?.pages[0]?.deleted ?? [];

  if (!access.use) return <VaultAccessNeeded permission="vault.use" what="Historical playlists" demo={access.demo} />;
  return (
    <div className="grid min-w-0 gap-5" data-testid="timemachine-playlists">
      <SectionHeading title="Historical playlists" description={<>Your playlists as they were: Sonara Vault keeps a version before each change. {REVISIONS_START}</>} />
      <FormField label="Find a playlist" className="w-full sm:w-80">
        {(control) => (
          <div className="relative">
            <Search className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
            <Input {...control} type="search" className="pl-9" value={text} onChange={(e) => setText(e.target.value)} maxLength={200} />
          </div>
        )}
      </FormField>
      {list.isPending ? (
        <LoadingRegion label="Loading playlists">
          <ListSkeleton rows={5} />
        </LoadingRegion>
      ) : list.isError ? (
        <LoadError error={list.error} title="Couldn’t load your playlists" onRetry={() => void list.refetch()} />
      ) : (
        <>
          {items.length === 0 ? (
            <EmptyState icon={ListMusic} title={q ? "No playlist by that name" : "You have no playlists yet"} />
          ) : (
            <ul className="grid min-w-0 gap-1" aria-label="Your playlists" data-testid="timemachine-playlist-list">
              {items.map((p) => (
                <li key={p.id} className="grid min-w-0 gap-0.5 rounded-lg px-2 py-1.5 hover:bg-accent/40">
                  <span className="flex min-w-0 flex-wrap items-center gap-2">
                    <Link href={`/time-machine/playlists/${p.id}`} className="truncate text-sm font-medium underline-offset-4 hover:underline" data-testid="timemachine-playlist-link">
                      {p.name}
                    </Link>
                    {p.smart && <ToneBadge tone="neutral">Smart</ToneBadge>}
                  </span>
                  <span className="text-xs text-muted-foreground">
                    {p.smart ? "Rules only" : countLabel(p.entries, "entry", "entries")} · {versionsText(p.versions, p.oldest_version_at)}
                  </span>
                </li>
              ))}
            </ul>
          )}
          <MoreButton hasMore={Boolean(list.hasNextPage)} loading={list.isFetchingNextPage} onLoad={() => void list.fetchNextPage()} />
          {deleted.length > 0 && (
            <section className="grid min-w-0 gap-2" aria-labelledby="tm-deleted-playlists" data-testid="timemachine-deleted-playlists">
              <h3 id="tm-deleted-playlists" className="text-base font-semibold tracking-tight">
                Deleted playlists in the recycle bin
              </h3>
              <ul className="grid min-w-0 gap-1">
                {deleted.map((p) => (
                  <li key={p.bin_entry_id} className="grid min-w-0 gap-0.5 rounded-lg px-2 py-1.5">
                    <Link href={`/time-machine/playlists/${p.id}`} className="truncate text-sm font-medium underline-offset-4 hover:underline">
                      {p.name}
                    </Link>
                    <span className="text-xs text-muted-foreground">
                      Deleted {formatDate(p.deleted_at)}
                      {p.expires_at ? ` · kept until ${formatDate(p.expires_at)}` : ""} · {versionsText(p.versions, p.oldest_version_at)}
                    </span>
                  </li>
                ))}
              </ul>
              <p className="text-xs text-muted-foreground">
                To bring one back, restore it from the{" "}
                <Link href="/vault/recycle-bin" className="underline underline-offset-4">
                  recycle bin
                </Link>
                .
              </p>
            </section>
          )}
        </>
      )}
    </div>
  );
}

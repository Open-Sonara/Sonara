"use client";

/**
 * Sonara Insights (Phase 43), `/insights/library/duplicates?kind=artists|albums`: entries of the library that may be one,
 * why Sonara thinks so, and the merge dialog of the metadata editor with the others already in it. Nothing is merged here
 * without somebody looking at both.
 */
import { useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { MergeDialog } from "@/components/metadata/merge-dialog";
import { Artwork } from "@/components/player/artwork";
import { PageIntro } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { insightsKeys } from "@/lib/insights/keys";
import { keepPeriod } from "@/lib/insights/period";
import { LIBRARY_TABS } from "@/lib/insights/w3/details";
import { useTwins } from "@/lib/insights/w3/hooks";
import type { LibraryTwin, LibraryTwinGroup, TwinKind } from "@/lib/insights/w3/types";
import { plural } from "@/lib/insights/w3/words";
import { formatCount } from "@/lib/stats/stats";
import { PageAccessNeeded } from "../parts";
import { BackLink, Quiet, ViewChoice } from "../w3/parts";
import { useAddressChoice } from "../w3/use-details";

const KINDS = ["artists", "albums"] as const;
const WORDS: Record<TwinKind, { one: string; many: string; none: string }> = {
  artists: { one: "artist", many: "artists", none: "No artists look like they are in the library twice." },
  albums: { one: "album", many: "albums", none: "No albums look like they are in the library twice." },
};

const hrefOf = (kind: TwinKind, id: string) => `/${kind}/${id}`;
const detailOf = (kind: TwinKind, t: LibraryTwin) => [t.detail, t.year, kind === "artists" && t.albums !== null ? plural(t.albums, "album") : null, plural(t.tracks, "track")].filter(Boolean).join(" · ");

export function LibraryTwins() {
  const params = useSearchParams();
  const [kind, setKind] = useAddressChoice<TwinKind>("kind", KINDS);
  const allowed = hasPermission(useCurrentUser(), "metadata.edit");
  if (!allowed) return <PageAccessNeeded permission="metadata.edit" />;
  return (
    <div className="grid min-w-0 grid-cols-1 gap-5" data-testid="insights-twins">
      <BackLink href={`${LIBRARY_TABS.completeness.href}${keepPeriod(params)}`}>Library: {LIBRARY_TABS.completeness.label}</BackLink>
      <PageIntro
        title={`${kind === "artists" ? "Artists" : "Albums"} that may be one`}
        description="Compare them before you merge: the same name can belong to two different ones, and a merge can’t be undone."
        actions={<ViewChoice label="What to compare" value={kind} options={[{ value: "artists", label: "Artists" }, { value: "albums", label: "Albums" }]} onChange={setKind} />}
      />
      <TwinList key={kind} kind={kind} />
    </div>
  );
}

function TwinList({ kind }: { kind: TwinKind }) {
  const list = useTwins(kind);
  const queryClient = useQueryClient();
  const status = useRef<HTMLParagraphElement>(null);
  const merged = useRef(false);
  const groups = list.data?.pages.flatMap((p) => p.groups) ?? [];
  const { isFetching } = list;
  // The group somebody merged is gone once the list is here again, and the button that had the focus with it.
  useEffect(() => {
    if (!merged.current || isFetching) return;
    merged.current = false;
    if (document.activeElement === null || document.activeElement === document.body) status.current?.focus();
  }, [isFetching]);
  if (list.isPending)
    return (
      <LoadingRegion label={`Loading ${WORDS[kind].many} that may be one`}>
        <ListSkeleton rows={4} />
      </LoadingRegion>
    );
  if (list.data === undefined) return <ErrorState error={list.error} title={`Couldn’t load the ${WORDS[kind].many}`} onRetry={() => void list.refetch()} />;
  const total = list.data.pages[0].total;
  return (
    <div className="grid min-w-0 grid-cols-1 gap-3">
      <p ref={status} tabIndex={-1} className="text-sm text-muted-foreground outline-none" role="status">
        {total === 0 ? "" : groups.length < total ? `${formatCount(groups.length)} of ${plural(total, "group")}` : plural(total, "group")}
      </p>
      {groups.length === 0 && <Quiet>{WORDS[kind].none}</Quiet>}
      <ul className="grid min-w-0 grid-cols-1 gap-3">
        {groups.map((group) => (
          <Twins
            key={group.entries.map((e) => e.id).join("|")}
            kind={kind}
            group={group}
            onMerged={() => {
              merged.current = true;
              void queryClient.invalidateQueries({ queryKey: insightsKeys.library });
            }}
          />
        ))}
      </ul>
      {list.isFetchNextPageError && <ErrorState error={list.error} title="Couldn’t load more" />}
      {list.hasNextPage && (
        <Button variant="outline" className="justify-self-start" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
          {list.isFetchingNextPage ? "Loading…" : "Show more"}
        </Button>
      )}
    </div>
  );
}

function Twins({ kind, group, onMerged }: { kind: TwinKind; group: LibraryTwinGroup; onMerged: () => void }) {
  const [open, setOpen] = useState(false);
  const [first, ...others] = group.entries;
  return (
    <li className="grid min-w-0 gap-3 rounded-2xl border bg-card p-4" data-testid="twin-group">
      <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 flex-wrap items-center gap-2 text-sm text-muted-foreground">
          <span>{group.reason_label}</span>
          {group.different_ids && <ToneBadge tone="warning">MusicBrainz lists them as different</ToneBadge>}
        </div>
        <Button variant="outline" size="sm" onClick={() => setOpen(true)} aria-label={`Compare and merge: ${group.entries.map((e) => e.name).join(", ")}`}>
          Compare and merge
        </Button>
      </div>
      <ul className="grid min-w-0 gap-x-4 gap-y-2 sm:grid-cols-2">
        {group.entries.map((entry) => (
          <li key={entry.id} className="flex min-w-0 items-center gap-3">
            <Artwork src={entry.artwork_url} size={128} sizes="48px" className="size-12 shrink-0" rounded={kind === "artists" ? "rounded-full" : "rounded-md"} />
            <div className="grid min-w-0 gap-0.5">
              <Link href={hrefOf(kind, entry.id)} className="min-w-0 rounded-sm text-sm font-medium break-words outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
                <bdi>{entry.name}</bdi>
              </Link>
              <span className="text-xs break-words text-muted-foreground">{detailOf(kind, entry)}</span>
            </div>
          </li>
        ))}
      </ul>
      {open && (
        <MergeDialog
          open
          onOpenChange={setOpen}
          kind={kind === "artists" ? "artist" : "album"}
          current={{ id: first.id, name: first.name }}
          suggested={others.map((o) => ({ id: o.id, name: o.name, detail: detailOf(kind, o), artwork: o.artwork_url }))}
          onMerged={onMerged}
        />
      )}
    </li>
  );
}

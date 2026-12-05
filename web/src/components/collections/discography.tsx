"use client";

import { useInfiniteQuery } from "@tanstack/react-query";
import { Disc3, Eye, Library, Radar } from "lucide-react";
import Link from "next/link";
import { useId, useMemo, useState } from "react";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import type { UUID } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import {
  CATEGORY_LABELS,
  DISCOGRAPHY_CATEGORIES,
  catalogApi,
  catalogKeys,
  completenessText,
  ownedText,
  ownershipOf,
  type DiscographyCategory,
  type DiscographyParams,
  type DiscographyRelease,
} from "@/lib/collections/catalog";
import { cn } from "@/lib/utils";
import { canUseWatch } from "@/lib/watch/nav";
import { formatDate } from "@/lib/utils/format";

const ALL = "all";
const OWNERSHIP_OPTIONS = [
  { value: ALL, label: "Any ownership" },
  { value: "owned", label: "In your library" },
  { value: "partial", label: "Partly owned" },
  { value: "missing", label: "Not in your library" },
] as const;
const COMPLETION_OPTIONS = [
  { value: ALL, label: "Any completeness" },
  { value: "complete", label: "Complete" },
  { value: "incomplete", label: "Incomplete" },
] as const;
const MONITORING_OPTIONS = [
  { value: ALL, label: "Monitored or not" },
  { value: "yes", label: "Monitored" },
  { value: "no", label: "Not monitored" },
] as const;

interface Filters {
  type: string;
  ownership: string;
  completion: string;
  monitoring: string;
  year: string;
}

const EMPTY: Filters = { type: ALL, ownership: ALL, completion: ALL, monitoring: ALL, year: "" };

export function discographyParams(f: Filters): DiscographyParams {
  const year = Number.parseInt(f.year, 10);
  return {
    release_type: f.type !== ALL ? (f.type as DiscographyCategory) : undefined,
    ownership: f.ownership !== ALL ? (f.ownership as DiscographyParams["ownership"]) : undefined,
    completion: f.completion !== ALL ? (f.completion as DiscographyParams["completion"]) : undefined,
    monitored: f.monitoring === ALL ? undefined : f.monitoring === "yes",
    year: Number.isFinite(year) && year >= 1000 && year <= 2200 ? year : undefined,
    limit: 50,
  };
}

function FilterSelect({ value, onChange, options, label, testId }: { value: string; onChange: (v: string) => void; options: readonly { value: string; label: string }[]; label: string; testId: string }) {
  const current = options.find((o) => o.value === value)?.label ?? "";
  return (
    <Select value={value} onValueChange={onChange}>
      {/* The accessible name starts with the visible value (WCAG 2.5.3). */}
      <SelectTrigger className="h-9 w-full min-w-0 sm:w-auto" aria-label={`${current}: ${label}`} data-testid={testId}>
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {options.map((o) => (
          <SelectItem key={o.value} value={o.value}>
            {o.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

/** The artist page's Discography view (§51.7): releases from the catalog next to the owned albums, lazy-loaded. */
export function ArtistDiscography({ artistId }: { artistId: UUID }) {
  const [filters, setFilters] = useState<Filters>(EMPTY);
  const params = useMemo(() => discographyParams(filters), [filters]);
  const yearId = useId();
  const pages = useInfiniteQuery({
    queryKey: catalogKeys.discography(artistId, params),
    queryFn: ({ pageParam }) => catalogApi.discography(artistId, { ...params, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  const first = pages.data?.pages[0];
  const releases = useMemo(() => pages.data?.pages.flatMap((p) => p.items) ?? [], [pages.data]);
  const typeOptions = useMemo(
    () => [
      { value: ALL, label: "Every type" },
      ...DISCOGRAPHY_CATEGORIES.filter((c) => (first?.categories[c] ?? 0) > 0 || c === filters.type).map((c) => ({ value: c, label: `${CATEGORY_LABELS[c]} (${first?.categories[c] ?? 0})` })),
    ],
    [first, filters.type],
  );
  const set = (key: keyof Filters) => (value: string) => setFilters((f) => ({ ...f, [key]: value }));
  const filtered = JSON.stringify(filters) !== JSON.stringify(EMPTY);

  return (
    <section aria-labelledby="discography-title" className="grid min-w-0 gap-4" data-testid="artist-discography">
      <div className="grid gap-1">
        <h2 id="discography-title" className="text-lg font-semibold tracking-tight">
          Discography
        </h2>
        <p className="text-sm text-muted-foreground text-pretty" data-testid="discography-source">
          {first?.catalog_known
            ? `Releases from the catalog next to the albums in your library${first.refreshed_at ? `, last refreshed ${formatDate(first.refreshed_at)}` : ""}. Releases you don’t have are outlined.`
            : "Sonara hasn’t fetched this artist’s releases from a catalog yet, so only the albums in your library are listed. Scanning a collection of this artist’s discography, or monitoring the artist, can fetch them."}
        </p>
      </div>
      <div className="grid grid-cols-1 gap-2 sm:flex sm:flex-wrap sm:items-center" role="group" aria-label="Filter the discography">
        <FilterSelect value={filters.type} onChange={set("type")} options={typeOptions} label="release type" testId="discography-type" />
        <FilterSelect value={filters.ownership} onChange={set("ownership")} options={OWNERSHIP_OPTIONS} label="ownership" testId="discography-ownership" />
        <FilterSelect value={filters.completion} onChange={set("completion")} options={COMPLETION_OPTIONS} label="completeness" testId="discography-completion" />
        <FilterSelect value={filters.monitoring} onChange={set("monitoring")} options={MONITORING_OPTIONS} label="monitoring" testId="discography-monitoring" />
        <div className="flex items-center gap-2">
          <label htmlFor={yearId} className="text-sm text-muted-foreground">
            Year
          </label>
          <Input id={yearId} inputMode="numeric" value={filters.year} onChange={(e) => set("year")(e.target.value.replace(/\D/g, "").slice(0, 4))} className="h-9 w-24" placeholder="Any" data-testid="discography-year" />
        </div>
        {filtered && (
          <Button variant="ghost" className="h-9" onClick={() => setFilters(EMPTY)}>
            Clear filters
          </Button>
        )}
      </div>
      {pages.isPending ? (
        <ListSkeleton rows={4} />
      ) : pages.isError ? (
        <ErrorState error={pages.error} title="Couldn’t load the discography" onRetry={() => void pages.refetch()} />
      ) : releases.length === 0 ? (
        <EmptyState icon={Disc3} title={filtered ? "No releases match these filters" : "No releases yet"} description={filtered ? "Try other filters." : undefined} />
      ) : (
        <ReleaseGroups releases={releases} grouped={filters.type === ALL} />
      )}
      {pages.hasNextPage && (
        <Button variant="outline" className="justify-self-start" onClick={() => void pages.fetchNextPage()} disabled={pages.isFetchingNextPage} data-testid="discography-more">
          {pages.isFetchingNextPage ? "Loading…" : "Show more releases"}
        </Button>
      )}
    </section>
  );
}

function ReleaseGroups({ releases, grouped }: { releases: DiscographyRelease[]; grouped: boolean }) {
  if (!grouped) return <ReleaseList releases={releases} label="Releases" />;
  const groups = DISCOGRAPHY_CATEGORIES.map((c) => ({ category: c, items: releases.filter((r) => r.category === c) })).filter((g) => g.items.length > 0);
  return (
    <div className="grid gap-6">
      {groups.map((g) => (
        <div key={g.category} className="grid gap-2">
          <h3 className="text-sm font-semibold text-muted-foreground">{CATEGORY_LABELS[g.category]}</h3>
          <ReleaseList releases={g.items} label={CATEGORY_LABELS[g.category]} />
        </div>
      ))}
    </div>
  );
}

function ReleaseList({ releases, label }: { releases: DiscographyRelease[]; label: string }) {
  return (
    <ul aria-label={label} className="grid gap-2">
      {releases.map((r) => (
        <ReleaseRow key={`${r.release_group_id ?? ""}-${r.album_id ?? ""}-${r.title}`} release={r} />
      ))}
    </ul>
  );
}

export function ReleaseRow({ release }: { release: DiscographyRelease }) {
  const releasePages = canUseWatch(useCurrentUser());
  const ownership = ownershipOf(release);
  const year = release.release_date ? release.release_date.slice(0, 4) : null;
  const edition = release.edition?.label;
  return (
    <li
      className={cn(
        "flex min-w-0 items-center gap-3 rounded-lg border p-2",
        ownership === "catalog" ? "border-dashed bg-transparent" : "bg-card",
      )}
      data-testid="discography-release"
      data-ownership={ownership}
    >
      {release.artwork_url ? (
        <Artwork src={release.artwork_url} size={128} className={cn("size-14 shrink-0", ownership === "catalog" && "opacity-70")} rounded="rounded-md" sizes="56px" alt="" />
      ) : (
        <div className="grid size-14 shrink-0 place-items-center rounded-md bg-muted text-muted-foreground" aria-hidden>
          <Disc3 className="size-6" />
        </div>
      )}
      <div className="grid min-w-0 flex-1 gap-1">
        <div className="flex min-w-0 flex-wrap items-baseline gap-x-2">
          {release.album_id ? (
            <Link href={`/albums/${release.album_id}`} className="truncate rounded-sm font-medium underline-offset-2 outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
              {release.title}
            </Link>
          ) : release.release_group_id && releasePages ? (
            // Phase 37: a release that isn't in the library opens its Watch release page
            <Link href={`/watch/releases/${release.release_group_id}`} className="truncate rounded-sm font-medium underline-offset-2 outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
              {release.title}
            </Link>
          ) : (
            <span className="truncate font-medium">{release.title}</span>
          )}
          <span className="text-xs text-muted-foreground">
            {[year, edition, release.editions > 1 ? `${release.editions} editions` : null].filter(Boolean).join(" · ")}
          </span>
        </div>
        <div className="flex flex-wrap items-center gap-1.5 text-xs">
          {ownership === "owned" && (
            <ToneBadge tone="good">
              <Library className="mr-1 size-3" aria-hidden /> In your library
            </ToneBadge>
          )}
          {ownership === "partial" && <ToneBadge tone="warning">Partly owned</ToneBadge>}
          {ownership === "catalog" && <ToneBadge tone="neutral">Not in your library</ToneBadge>}
          {release.upcoming && <ToneBadge tone="neutral">Announced</ToneBadge>}
          {release.monitored && (
            <ToneBadge tone="neutral">
              <Radar className="mr-1 size-3" aria-hidden /> Monitored
            </ToneBadge>
          )}
          {release.availability === "partly_unavailable" && (
            <ToneBadge tone="warning">
              <Eye className="mr-1 size-3" aria-hidden /> Some tracks can’t play now
            </ToneBadge>
          )}
          {release.quality === "upgrade_available" && <ToneBadge tone="neutral">Upgrade available</ToneBadge>}
          {release.quality === "below_quality" && <ToneBadge tone="warning">Below the quality wanted</ToneBadge>}
        </div>
      </div>
      <div className="grid shrink-0 justify-items-end gap-0.5 text-right text-xs">
        <span className="font-medium tabular-nums" data-testid="discography-counts">
          {ownedText(release)}
        </span>
        {release.expected !== null && (
          <span className="text-muted-foreground tabular-nums">
            {release.missing ? `${release.missing} missing · ` : ""}
            {completenessText(release)}
          </span>
        )}
      </div>
    </li>
  );
}

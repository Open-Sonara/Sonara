"use client";

/**
 * Sonara Watch (Phase 37), WR: release groups from `GET /watch/releases` with their lifecycle, date at its precision
 * and confidence, filtered and paged. WX's Monitored Releases page uses it (`fixed={{ monitored: true }}`), and the
 * artist panel shows one artist's releases with it (`fixed={{ artist_id }}`). Filters a page fixes aren't offered.
 */
import { useInfiniteQuery } from "@tanstack/react-query";
import { CalendarClock } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { releaseKeys, watchReleaseApi, type ReleaseFilters, type ReleaseSort } from "@/lib/watch/release";
import { ReleaseRow } from "./release-bits";

function options<K extends string>(o: Record<K, { label: string; filters: ReleaseFilters }>) {
  return o;
}

export const STATUS_OPTIONS = options({
  all: { label: "Any status", filters: {} },
  upcoming: { label: "Upcoming", filters: { upcoming: true } },
  out: { label: "Out", filters: { upcoming: false } },
  delayed: { label: "Delayed", filters: { lifecycle: ["delayed"] } },
  partial: { label: "Partly out", filters: { lifecycle: ["pre_release", "partially_released"] } },
  ended: { label: "Cancelled or withdrawn", filters: { lifecycle: ["cancelled", "withdrawn"] } },
});
type Status = keyof typeof STATUS_OPTIONS;

export const TYPE_OPTIONS = options({
  all: { label: "Any type", filters: {} },
  album: { label: "Albums", filters: { primary_type: ["album"] } },
  ep: { label: "EPs", filters: { primary_type: ["ep"] } },
  single: { label: "Singles", filters: { primary_type: ["single"] } },
});
type ReleaseType = keyof typeof TYPE_OPTIONS;

export const MINE_OPTIONS = options({
  all: { label: "Everything you can see", filters: {} },
  followed: { label: "Artists you follow", filters: { followed: true } },
  monitored: { label: "Monitored", filters: { monitored: true } },
  owned: { label: "In your library", filters: { owned: true } },
  missing: { label: "Missing tracks", filters: { missing: true } },
});
type Mine = keyof typeof MINE_OPTIONS;

export const DATE_OPTIONS = options({
  all: { label: "Any date", filters: {} },
  confirmed: { label: "Confirmed date", filters: { confirmed: true } },
  provisional: { label: "Provisional date", filters: { confirmed: false } },
});
type DateKind = keyof typeof DATE_OPTIONS;

export const SORT_LABELS: Record<ReleaseSort, string> = {
  "-date": "Newest first",
  date: "Soonest first",
  changed: "Recently changed",
  title: "Title",
};

interface ReleaseListProps {
  /** Filters the page sets; their controls aren't shown. */
  fixed?: ReleaseFilters;
  /** The list's accessible name. */
  label: string;
  sort?: ReleaseSort;
  pageSize?: number;
  showArtist?: boolean;
  /** Show the filter controls (the artist panel keeps it to status and type). */
  controls?: "full" | "compact";
  empty: { title: string; description: string };
}

export function ReleaseList({ fixed = {}, label, sort: initialSort = "-date", pageSize = 50, showArtist = true, controls = "full", empty }: ReleaseListProps) {
  const [q, setQ] = useState("");
  const [status, setStatus] = useState<Status>("all");
  const [type, setType] = useState<ReleaseType>("all");
  const [mine, setMine] = useState<Mine>("all");
  const [dateKind, setDateKind] = useState<DateKind>("all");
  const [sort, setSort] = useState<ReleaseSort>(initialSort);
  const search = useDebouncedValue(q.trim(), 300);
  const filters: ReleaseFilters = {
    ...STATUS_OPTIONS[status].filters,
    ...TYPE_OPTIONS[type].filters,
    ...(controls === "full" ? { ...MINE_OPTIONS[mine].filters, ...DATE_OPTIONS[dateKind].filters } : {}),
    ...(search && controls === "full" ? { q: search } : {}),
    ...fixed,
    sort,
    limit: pageSize,
  } as ReleaseFilters;
  const list = useInfiniteQuery({
    queryKey: releaseKeys.list(filters),
    queryFn: ({ pageParam, signal }) => watchReleaseApi.list({ ...filters, cursor: pageParam ?? undefined }, signal),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  const filtered = status !== "all" || type !== "all" || mine !== "all" || dateKind !== "all" || search !== "";
  const hidden = (key: keyof ReleaseFilters) => key in fixed;
  return (
    <div className="grid min-w-0 gap-3" data-testid="watch-release-list">
      <div className="flex flex-wrap items-center gap-2" role="group" aria-label={`Filter ${label.toLowerCase()}`}>
        {controls === "full" && !hidden("q") && (
          <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search releases" aria-label="Search releases" className="h-9 w-full sm:w-56" />
        )}
        {!hidden("lifecycle") && !hidden("upcoming") && (
          <Choice label="Status" value={status} onChange={setStatus} options={STATUS_OPTIONS} />
        )}
        {!hidden("primary_type") && <Choice label="Type" value={type} onChange={setType} options={TYPE_OPTIONS} />}
        {controls === "full" && !hidden("followed") && !hidden("monitored") && !hidden("owned") && !hidden("missing") && (
          <Choice label="Yours" value={mine} onChange={setMine} options={MINE_OPTIONS} />
        )}
        {controls === "full" && !hidden("confirmed") && <Choice label="Date" value={dateKind} onChange={setDateKind} options={DATE_OPTIONS} />}
        <Select value={sort} onValueChange={(v) => setSort(v as ReleaseSort)}>
          <SelectTrigger className="h-9 w-40" aria-label="Sort">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {(Object.keys(SORT_LABELS) as ReleaseSort[]).map((key) => (
              <SelectItem key={key} value={key}>
                {SORT_LABELS[key]}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
      {list.isPending ? (
        <ListSkeleton rows={4} />
      ) : list.isError ? (
        <ErrorState error={list.error} title={`Couldn’t load ${label.toLowerCase()}`} onRetry={() => void list.refetch()} />
      ) : items.length === 0 ? (
        filtered ? (
          <EmptyState icon={CalendarClock} title="No releases match" description="Try other filters." />
        ) : (
          <EmptyState icon={CalendarClock} title={empty.title} description={empty.description} />
        )
      ) : (
        <div className="grid gap-3">
          <ul className="divide-y rounded-2xl border bg-card" aria-label={label}>
            {items.map((r) => (
              <ReleaseRow key={r.release_group_id} release={r} showArtist={showArtist} />
            ))}
          </ul>
          {list.hasNextPage && (
            <Button variant="outline" className="justify-self-center" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
              {list.isFetchingNextPage ? "Loading…" : "Show more"}
            </Button>
          )}
        </div>
      )}
    </div>
  );
}

function Choice<K extends string>({ label, value, onChange, options }: { label: string; value: K; onChange: (v: K) => void; options: Record<K, { label: string }> }) {
  return (
    <Select value={value} onValueChange={(v) => onChange(v as K)}>
      <SelectTrigger className="h-9 w-44" aria-label={label}>
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {(Object.keys(options) as K[]).map((key) => (
          <SelectItem key={key} value={key}>
            {options[key].label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

/** WX's Monitored Releases page: the releases you monitor (one by one or through an artist), newest first. */
export function MonitoredReleaseList() {
  return (
    <ReleaseList
      fixed={{ monitored: true }}
      label="Monitored releases"
      empty={{
        title: "No monitored releases yet",
        description: "Monitor an artist or a release, and its releases show up here with their status and date.",
      }}
    />
  );
}

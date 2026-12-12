"use client";

/**
 * Sonara Vault (Phase 40), W2: comparing in the Explorer. Two recovery points (`POST /vault/recovery-points/compare`,
 * the older one first) or two dates (`GET /vault/changes`: the points nearest to them, and how far each is from the
 * date asked). Per kind: how many things were added, removed and changed; each count lists them. While a point's
 * index is being read the page follows the job and loads when it's done.
 */
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge, type Tone } from "@/components/ui/tone-badge";
import {
  CHANGES,
  CHANGE_LABELS,
  KIND_LABELS,
  changeTotal,
  explorerApi,
  explorerKeys,
  isoToLocal,
  itemDetails,
  localToIso,
  offsetText,
  pointName,
  type Change,
  type CompareAnswer,
  type CompareReady,
  type ExplorerKind,
  type ExplorerPoint,
} from "@/lib/vault/explorer";
import { formatDateTime } from "@/lib/utils/format";
import { JobProgress, RecoverySection, ShowMore } from "./shared";

const CHANGE_TONES: Record<Change, Tone> = { added: "good", removed: "bad", modified: "neutral" };

type Source = { mode: "points"; from: string; to: string } | { mode: "dates"; from: string; to: string };

function fetchPage(source: Source, kind: ExplorerKind | null, change: Change | null, cursor?: string | null): Promise<CompareAnswer> {
  return source.mode === "points" ? explorerApi.compare(source.from, source.to, kind, change, cursor) : explorerApi.changes(source.from, source.to, kind, change, cursor);
}

function sourceKey(source: Source, kind: string | null, change: string | null) {
  return source.mode === "points" ? explorerKeys.compare(source.from, source.to, kind, change) : explorerKeys.changes(source.from, source.to, kind, change);
}

function PointLink({ point, label }: { point: ExplorerPoint; label: string }) {
  return (
    <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
      <span className="text-muted-foreground">{label}:</span>
      <span className="font-medium">{pointName(point, formatDateTime)}</span>
      <Button asChild size="xs" variant="outline">
        <Link href={`/vault/explorer?point=${encodeURIComponent(point.id)}`} aria-label={`Browse ${label.toLowerCase()} point`}>
          Browse
        </Link>
      </Button>
    </span>
  );
}

function ChangeList({ source, kind, change }: { source: Source; kind: ExplorerKind; change: Change }) {
  const list = useInfiniteQuery({
    queryKey: [...sourceKey(source, kind, change), "list"],
    queryFn: ({ pageParam }) => fetchPage(source, kind, change, pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => (last.state === "ready" ? (last.next_cursor ?? undefined) : undefined),
  });
  if (list.isPending)
    return (
      <LoadingRegion label="Loading the changes">
        <ListSkeleton rows={3} />
      </LoadingRegion>
    );
  if (list.isError) return <ErrorState error={list.error} title="Couldn’t load the changes" onRetry={() => void list.refetch()} />;
  const items = list.data.pages.flatMap((p) => (p.state === "ready" ? p.items : []));
  if (items.length === 0) return <EmptyState title="Nothing here" description="Nothing you can see changed this way." />;
  return (
    <>
      <ul className="grid gap-2" aria-label={`${KIND_LABELS[kind]}: ${CHANGE_LABELS[change].toLowerCase()}`} data-testid="vault-explorer-changes">
        {items.map((item) => {
          const details = itemDetails(item);
          return (
            <li key={`${item.kind}:${item.id}`} className="grid gap-0.5 rounded-xl border p-3 text-sm">
              <span className="flex flex-wrap items-center gap-2">
                <ToneBadge tone={CHANGE_TONES[item.change]}>{CHANGE_LABELS[item.change]}</ToneBadge>
                <span className="font-medium break-words">{item.name || "Untitled"}</span>
                {item.deleted && <ToneBadge tone="warning">Deleted</ToneBadge>}
              </span>
              {details && <span className="text-muted-foreground break-words">{details}</span>}
            </li>
          );
        })}
      </ul>
      <ShowMore hasMore={list.hasNextPage} loading={list.isFetchingNextPage} onLoad={() => void list.fetchNextPage()} />
    </>
  );
}

function Counts({ answer, picked, onPick }: { answer: CompareReady; picked: { kind: ExplorerKind; change: Change } | null; onPick: (kind: ExplorerKind, change: Change) => void }) {
  const rows = (Object.entries(answer.counts) as [ExplorerKind, Record<Change, number>][]).filter(([, c]) => changeTotal(c) > 0);
  if (rows.length === 0) return <EmptyState title="Nothing changed" description="Nothing you can see differs between these two points." />;
  return (
    <div className="overflow-x-auto rounded-xl border">
      <table className="w-full min-w-[18rem] text-sm" data-testid="vault-explorer-counts">
        <caption className="sr-only">Changes by kind</caption>
        <thead>
          <tr className="border-b text-left text-muted-foreground">
            <th scope="col" className="p-2 font-medium">
              Kind
            </th>
            {CHANGES.map((c) => (
              <th key={c} scope="col" className="p-2 text-end font-medium">
                {CHANGE_LABELS[c]}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map(([kind, counts]) => (
            <tr key={kind} className="border-b last:border-0">
              <th scope="row" className="p-2 text-left font-medium">
                {KIND_LABELS[kind]}
              </th>
              {CHANGES.map((c) => (
                <td key={c} className="p-1 text-end tabular-nums">
                  {counts[c] > 0 ? (
                    <Button
                      size="xs"
                      variant={picked?.kind === kind && picked.change === c ? "secondary" : "ghost"}
                      aria-pressed={picked?.kind === kind && picked.change === c}
                      aria-label={`${counts[c].toLocaleString("en-US")} ${KIND_LABELS[kind].toLowerCase()} ${CHANGE_LABELS[c].toLowerCase()}`}
                      onClick={() => onPick(kind, c)}
                    >
                      {counts[c].toLocaleString("en-US")}
                    </Button>
                  ) : (
                    <span className="px-2 text-muted-foreground">0</span>
                  )}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Comparison({ source }: { source: Source }) {
  const [picked, setPicked] = useState<{ kind: ExplorerKind; change: Change } | null>(null);
  const summary = useQuery({
    queryKey: sourceKey(source, null, null),
    queryFn: () => fetchPage(source, null, null),
    refetchInterval: (query) => (query.state.data?.state === "preparing" ? 5000 : false),
  });
  if (summary.isPending)
    return (
      <LoadingRegion label="Comparing">
        <ListSkeleton rows={3} />
      </LoadingRegion>
    );
  if (summary.isError) return <ErrorState error={summary.error} title="Couldn’t compare" onRetry={() => void summary.refetch()} />;
  const answer = summary.data;
  return (
    <div className="grid gap-4" data-testid="vault-explorer-compare">
      <div className="grid gap-1.5 rounded-xl border p-3 text-sm">
        <PointLink point={answer.from} label="Older" />
        {answer.state === "ready" && answer.offset_s && <span className="text-xs text-muted-foreground">{offsetText(answer.offset_s.from)} from the start date you asked for.</span>}
        <PointLink point={answer.to} label="Newer" />
        {answer.state === "ready" && answer.offset_s && <span className="text-xs text-muted-foreground">{offsetText(answer.offset_s.to)} from the end date you asked for.</span>}
      </div>
      {answer.state === "preparing" ? (
        answer.job_ids.length > 0 ? (
          answer.job_ids.map((id) => <JobProgress key={id} jobId={id} label="Reading a recovery point" message={`${answer.message} The comparison appears here when it’s done.`} />)
        ) : (
          <JobProgress jobId={null} label="Reading the recovery points" message={answer.message} />
        )
      ) : answer.same_point ? (
        <EmptyState title="The same recovery point" description={answer.message ?? "The same recovery point is nearest to both dates, so there is nothing to compare."} />
      ) : (
        <>
          <Counts answer={answer} picked={picked} onPick={(kind, change) => setPicked({ kind, change })} />
          {picked && (
            <RecoverySection id="vault-explorer-change-list" title={`${KIND_LABELS[picked.kind]}: ${CHANGE_LABELS[picked.change].toLowerCase()}`}>
              <ChangeList source={source} kind={picked.kind} change={picked.change} />
            </RecoverySection>
          )}
        </>
      )}
    </div>
  );
}

/** Comparing two recovery points. */
export function PointComparison({ from, to }: { from: string; to: string }) {
  return <Comparison source={{ mode: "points", from, to }} />;
}

/** What changed between two dates; `since` and `until` are ISO strings from the page's address (or null). */
export function ChangesBetweenDates({ since, until, onChange }: { since: string | null; until: string | null; onChange: (since: string, until: string) => void }) {
  const [from, setFrom] = useState(since ? isoToLocal(since) : "");
  const [to, setTo] = useState(until ? isoToLocal(until) : "");
  const [error, setError] = useState<string | null>(null);
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const a = localToIso(from);
    const b = localToIso(to);
    if (!a || !b) return setError("Give both dates.");
    if (new Date(b) <= new Date(a)) return setError("The end date must be after the start date.");
    setError(null);
    onChange(a, b);
  };
  return (
    <div className="grid gap-4">
      <form onSubmit={submit} className="grid gap-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto] sm:items-end" noValidate>
        <FormField label="From" error={error && !localToIso(from) ? error : null}>
          {(control) => <Input {...control} type="datetime-local" value={from} onChange={(e) => setFrom(e.target.value)} />}
        </FormField>
        <FormField label="To" error={error && localToIso(from) ? error : null}>
          {(control) => <Input {...control} type="datetime-local" value={to} onChange={(e) => setTo(e.target.value)} />}
        </FormField>
        <Button type="submit">Show changes</Button>
      </form>
      {since && until && <Comparison key={`${since}|${until}`} source={{ mode: "dates", from: since, to: until }} />}
    </div>
  );
}

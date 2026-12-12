"use client";

/**
 * Sonara Vault (Phase 40), W2: the Explorer (`/vault/explorer`, `vault.use`). Browse a recovery point
 * (`?point=<id>`), compare two (`?from=<id>&to=<id>`) or see what changed between two dates (`?since=&until=`).
 * Listing recovery points needs `vault.restore` (`GET /vault/recovery-points`); everyone else reaches points through
 * "changes between dates" and links. Selected things go to a restore preview in the Restore Center.
 */
import { useInfiniteQuery } from "@tanstack/react-query";
import { ArrowLeft, Pin } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { browsable, explorerApi, explorerKeys, pointKindLabel, pointName, type PointListItem } from "@/lib/vault/explorer";
import { formatDateTime } from "@/lib/utils/format";
import { ChangesBetweenDates, PointComparison } from "./explorer-compare";
import { PointBrowser } from "./explorer-point";
import { RecoveryPage, RecoverySection, ShowMore, When, useVaultAccess } from "./shared";

const STATUS_TEXT: Record<string, string> = {
  creating: "Being made",
  failed: "Failed",
  expired: "Expired",
  deleted: "Deleted",
};

function PointRow({ point }: { point: PointListItem }) {
  const open = browsable(point);
  return (
    <li className="flex flex-wrap items-center gap-3 rounded-xl border p-3" data-testid="vault-explorer-point-row">
      <div className="grid min-w-0 flex-1 basis-56 gap-0.5">
        <span className="flex flex-wrap items-center gap-2">
          <span className="font-medium">{pointKindLabel(point.kind)}</span>
          <span className="text-sm text-muted-foreground">
            <When at={point.created_at} />
          </span>
          {point.pinned && (
            <ToneBadge tone="neutral">
              <Pin className="size-3" aria-hidden /> Pinned
            </ToneBadge>
          )}
          {point.status === "partial" && <ToneBadge tone="warning">Partly stored</ToneBadge>}
          {!open && <ToneBadge tone="neutral">{STATUS_TEXT[point.status] ?? point.status}</ToneBadge>}
        </span>
        <span className="text-sm text-muted-foreground break-words">
          {[point.policy_name, formatDateTime(point.created_at), point.categories.map((c) => c.replace(/_/g, " ")).join(", ")].filter(Boolean).join(" · ")}
        </span>
        {point.note && <span className="text-sm break-words">{point.note}</span>}
      </div>
      {open ? (
        <Button asChild size="sm" variant="outline">
          <Link href={`/vault/explorer?point=${encodeURIComponent(point.id)}`} aria-label={`Browse the ${pointName(point, formatDateTime)} point`}>
            Browse
          </Link>
        </Button>
      ) : (
        <span className="text-xs text-muted-foreground">Can’t be browsed</span>
      )}
    </li>
  );
}

function PointPicker() {
  const router = useRouter();
  const list = useInfiniteQuery({
    queryKey: explorerKeys.pointList,
    queryFn: ({ pageParam }) => explorerApi.points(pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  const points = list.data?.pages.flatMap((p) => p.items) ?? [];
  const readable = points.filter(browsable);
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const options = readable.map((p) => ({ value: p.id, label: pointName(p, formatDateTime) }));
  return (
    <>
      <RecoverySection id="vault-explorer-points" title="Recovery points" description="Newest first. Browse one to see what it holds.">
        {list.isPending ? (
          <LoadingRegion label="Loading recovery points">
            <ListSkeleton rows={3} />
          </LoadingRegion>
        ) : list.isError ? (
          <ErrorState error={list.error} title="Couldn’t load recovery points" onRetry={() => void list.refetch()} />
        ) : points.length === 0 ? (
          <EmptyState title="No recovery points yet" description="Recovery points appear here once Sonara Vault has made a backup." />
        ) : (
          <>
            <ul className="grid gap-2">
              {points.map((point) => (
                <PointRow key={point.id} point={point} />
              ))}
            </ul>
            <ShowMore hasMore={list.hasNextPage} loading={list.isFetchingNextPage} onLoad={() => void list.fetchNextPage()} label="Show older points" />
          </>
        )}
      </RecoverySection>
      {readable.length >= 2 && (
        <RecoverySection id="vault-explorer-compare-points" title="Compare two points" description="What was added, removed and changed between them.">
          <form
            className="grid gap-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto] sm:items-end"
            onSubmit={(event) => {
              event.preventDefault();
              if (from && to && from !== to) router.push(`/vault/explorer?from=${encodeURIComponent(from)}&to=${encodeURIComponent(to)}`);
            }}
          >
            <FormField label="One point">{(control) => <SelectField {...control} value={from} onValueChange={setFrom} options={options} placeholder="Choose a point" />}</FormField>
            <FormField label="The other point">{(control) => <SelectField {...control} value={to} onValueChange={setTo} options={options} placeholder="Choose a point" />}</FormField>
            <Button type="submit" disabled={!from || !to || from === to}>
              Compare
            </Button>
          </form>
          {from && to && from === to && <p className="text-sm text-muted-foreground">Choose two different points.</p>}
        </RecoverySection>
      )}
    </>
  );
}

function BackLink() {
  return (
    <div>
      <Button asChild size="sm" variant="ghost">
        <Link href="/vault/explorer">
          <ArrowLeft aria-hidden /> All recovery points
        </Link>
      </Button>
    </div>
  );
}

export function Explorer() {
  const access = useVaultAccess();
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const point = params.get("point");
  const from = params.get("from");
  const to = params.get("to");
  const since = params.get("since");
  const until = params.get("until");
  return (
    <RecoveryPage
      title="Explorer"
      permission="vault.use"
      testId="vault-explorer"
      description="Look inside a recovery point as it was when it was made, compare points, and pick what to bring back. You see only what your account may see now."
    >
      {point ? (
        <>
          <BackLink />
          <PointBrowser key={point} pointId={point} />
        </>
      ) : from && to ? (
        <>
          <BackLink />
          <RecoverySection id="vault-explorer-comparison" title="Comparing two recovery points">
            <PointComparison from={from} to={to} />
          </RecoverySection>
        </>
      ) : (
        <>
          {access.restore || access.manage ? (
            <PointPicker />
          ) : (
            <p className="rounded-xl border bg-muted/40 p-3 text-sm text-pretty">
              Listing recovery points needs the vault.restore permission. You can still see what changed between two dates below, and browse the points used.
            </p>
          )}
          <RecoverySection id="vault-explorer-dates" title="What changed between two dates" description="Sonara compares the recovery points nearest to each date and says how far they are from it.">
            <ChangesBetweenDates
              since={since}
              until={until}
              onChange={(a, b) => router.replace(`${pathname}?since=${encodeURIComponent(a)}&until=${encodeURIComponent(b)}`)}
            />
          </RecoverySection>
        </>
      )}
    </RecoveryPage>
  );
}

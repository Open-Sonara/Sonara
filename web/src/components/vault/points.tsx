"use client";

/**
 * Sonara Vault (Phase 40), W1: recovery points (`/vault/points`, vault.restore): a cursor-paged list, newest first, with
 * the API's filters (kind, status, verification, dates; policy and destination for vault.manage). People without
 * vault.manage see what points cover but not where the copies are (the API leaves destinations out for them).
 */
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Archive, Pin } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { EmptyState } from "@/components/ui/states";
import { opsKeys, vaultApi } from "@/lib/vault/api";
import { formatCount } from "@/lib/vault/format";
import { CATEGORY_LABELS, label, POINT_KIND_LABELS, POINT_STATUS_LABELS, pointStatusTone, VERIFICATION_LABELS, verificationTone } from "@/lib/vault/labels";
import { POINT_KINDS, POINT_STATUSES, VERIFICATION_STATES, type PointFilters, type RecoveryPoint } from "@/lib/vault/types";
import { formatBytes, formatDateTime } from "@/lib/utils/format";
import { Badge, QueryState, Section, useVaultPermission, VaultPage } from "./shared";

const ANY = "any";

/** A date field's day as the start (or end) of that day in the browser's time zone, as ISO. */
export function dayBound(day: string, end: boolean): string | undefined {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(day)) return undefined;
  const date = new Date(`${day}T${end ? "23:59:59.999" : "00:00:00"}`);
  return Number.isNaN(date.getTime()) ? undefined : date.toISOString();
}

export function PointRow({ point }: { point: RecoveryPoint }) {
  const size = point.counts.bytes_total;
  return (
    <li className="grid gap-1 rounded-lg border p-3 text-sm" data-testid="vault-point-row">
      <div className="flex flex-wrap items-center gap-2">
        <Link href={`/vault/points/${point.id}`} className="font-medium underline-offset-4 hover:underline">
          {formatDateTime(point.completed_at ?? point.created_at)}
        </Link>
        <span className="text-muted-foreground">{label(POINT_KIND_LABELS, point.kind)}</span>
        <Badge tone={pointStatusTone(point.status)}>{label(POINT_STATUS_LABELS, point.status)}</Badge>
        <Badge tone={verificationTone(point.verification)}>{label(VERIFICATION_LABELS, point.verification)}</Badge>
        {point.pinned && (
          <span className="inline-flex items-center gap-1 text-xs text-muted-foreground">
            <Pin className="size-3.5" aria-hidden /> Pinned
          </span>
        )}
      </div>
      <p className="text-muted-foreground">
        {point.policy_name ?? (point.legacy ? "Earlier database backup" : "No policy")}
        {" · "}
        {point.categories.map((c) => label(CATEGORY_LABELS, c)).join(", ") || "No data"}
        {typeof size === "number" ? ` · ${formatBytes(size)}` : ""}
        {point.copies ? ` · ${formatCount(point.copies.length)} ${point.copies.length === 1 ? "copy" : "copies"}` : ""}
      </p>
      {point.note && <p className="line-clamp-2 text-muted-foreground">Note: {point.note}</p>}
    </li>
  );
}

function Filters({ filters, onChange, manager }: { filters: PointFilters; onChange: (next: PointFilters) => void; manager: boolean }) {
  const policies = useQuery({ queryKey: opsKeys.policies, queryFn: vaultApi.policies, enabled: manager });
  const destinations = useQuery({ queryKey: opsKeys.destinations, queryFn: vaultApi.destinations, enabled: manager });
  const [since, setSince] = useState("");
  const [until, setUntil] = useState("");
  const set = (patch: Partial<PointFilters>) => onChange({ ...filters, ...patch });
  return (
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3" role="group" aria-label="Filter recovery points">
      <FormField label="Kind">
        {(c) => (
          <SelectField
            {...c}
            value={filters.kind ?? ANY}
            onValueChange={(v) => set({ kind: v === ANY ? undefined : (v as PointFilters["kind"]) })}
            options={[{ value: ANY, label: "Any kind" }, ...POINT_KINDS.map((k) => ({ value: k, label: label(POINT_KIND_LABELS, k) }))]}
          />
        )}
      </FormField>
      <FormField label="Status">
        {(c) => (
          <SelectField
            {...c}
            value={filters.status ?? ANY}
            onValueChange={(v) => set({ status: v === ANY ? undefined : (v as PointFilters["status"]) })}
            options={[{ value: ANY, label: "Any status" }, ...POINT_STATUSES.map((k) => ({ value: k, label: label(POINT_STATUS_LABELS, k) }))]}
          />
        )}
      </FormField>
      <FormField label="Verification">
        {(c) => (
          <SelectField
            {...c}
            value={filters.verification ?? ANY}
            onValueChange={(v) => set({ verification: v === ANY ? undefined : (v as PointFilters["verification"]) })}
            options={[{ value: ANY, label: "Any verification" }, ...VERIFICATION_STATES.map((k) => ({ value: k, label: label(VERIFICATION_LABELS, k) }))]}
          />
        )}
      </FormField>
      {manager && (
        <FormField label="Policy">
          {(c) => (
            <SelectField
              {...c}
              value={filters.policy_id ?? ANY}
              onValueChange={(v) => set({ policy_id: v === ANY ? undefined : v })}
              options={[{ value: ANY, label: "Any policy" }, ...(policies.data?.items ?? []).map((p) => ({ value: p.id, label: p.name }))]}
            />
          )}
        </FormField>
      )}
      {manager && (
        <FormField label="Destination">
          {(c) => (
            <SelectField
              {...c}
              value={filters.destination_id ?? ANY}
              onValueChange={(v) => set({ destination_id: v === ANY ? undefined : v })}
              options={[{ value: ANY, label: "Any destination" }, ...(destinations.data?.items ?? []).map((d) => ({ value: d.id, label: d.name }))]}
            />
          )}
        </FormField>
      )}
      <FormField label="From" optional>
        {(c) => (
          <Input
            {...c}
            type="date"
            value={since}
            onChange={(e) => {
              setSince(e.target.value);
              set({ since: dayBound(e.target.value, false) });
            }}
          />
        )}
      </FormField>
      <FormField label="Until" optional>
        {(c) => (
          <Input
            {...c}
            type="date"
            value={until}
            onChange={(e) => {
              setUntil(e.target.value);
              set({ until: dayBound(e.target.value, true) });
            }}
          />
        )}
      </FormField>
    </div>
  );
}

export function PointList({ filters }: { filters: PointFilters }) {
  const query = useInfiniteQuery({
    queryKey: opsKeys.pointList(filters),
    queryFn: ({ pageParam }) => vaultApi.points({ ...filters, limit: 50, cursor: pageParam }),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  return (
    <QueryState query={{ ...query, data: query.data }} label="Loading recovery points" errorTitle="Couldn’t load recovery points" rows={4}>
      {(data) => {
        const points = data.pages.flatMap((p) => p.items);
        if (points.length === 0) {
          const filtered = Object.values(filters).some((v) => v !== undefined);
          return (
            <EmptyState
              icon={Archive}
              title={filtered ? "No recovery points match these filters" : "No recovery points yet"}
              description={filtered ? "Change or clear the filters." : "A recovery point is made each time a backup runs. Run a policy, or wait for its schedule."}
            />
          );
        }
        return (
          <div className="grid gap-3">
            <ul className="grid gap-2" aria-label="Recovery points">
              {points.map((p) => (
                <PointRow key={p.id} point={p} />
              ))}
            </ul>
            {query.hasNextPage && (
              <Button variant="outline" className="justify-self-start" onClick={() => void query.fetchNextPage()} disabled={query.isFetchingNextPage}>
                {query.isFetchingNextPage ? "Loading…" : "Show more"}
              </Button>
            )}
          </div>
        );
      }}
    </QueryState>
  );
}

function PointsBody() {
  const manager = useVaultPermission("vault.manage");
  const [filters, setFilters] = useState<PointFilters>({});
  return (
    <Section
      id="points"
      title="Recovery points"
      description={manager ? "Every backup is a recovery point. Open one to see what it covers, where its copies are and how it was verified." : "Every backup is a recovery point. Open one to see what it covers."}
    >
      <Filters filters={filters} onChange={setFilters} manager={manager} />
      <PointList filters={filters} />
    </Section>
  );
}

export function RecoveryPointsPage() {
  return (
    <VaultPage permission="vault.restore">
      <PointsBody />
    </VaultPage>
  );
}

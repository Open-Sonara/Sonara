"use client";

/**
 * Sonara Migration (Phase 38), MX: names of sources and plans for the job lists (job views carry ids only), read from
 * the lists the person may see (administrators: everyone's with `everyone`).
 */
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import { migrationApi, migrationKeys } from "@/lib/migration/api";
import type { PlanView, SourceView } from "@/lib/migration/types";

export function usePlansList(everyone: boolean) {
  return useQuery({
    queryKey: [...migrationKeys.plans, "list", { everyone }] as const,
    queryFn: () => api.get<{ items: PlanView[] }>("/migration/plans", { query: { everyone: everyone || undefined, limit: 200 } }),
  });
}

export function useSourcesList(everyone: boolean, includeDisconnected = true) {
  return useQuery({
    queryKey: [...migrationKeys.sources, "list", { everyone, includeDisconnected }] as const,
    queryFn: () => migrationApi.sources({ everyone: everyone || undefined, include_disconnected: includeDisconnected, limit: 200 }),
  });
}

export function useNames(everyone: boolean): { source: (id: UUID | null) => SourceView | null; plan: (id: UUID | null) => PlanView | null } {
  const sources = useSourcesList(everyone);
  const plans = usePlansList(everyone);
  const sourceMap = new Map((sources.data?.items ?? []).map((s) => [s.id, s]));
  const planMap = new Map((plans.data?.items ?? []).map((p) => [p.id, p]));
  return { source: (id) => (id ? (sourceMap.get(id) ?? null) : null), plan: (id) => (id ? (planMap.get(id) ?? null) : null) };
}

"use client";

import { useQuery } from "@tanstack/react-query";
import { useAuth } from "@/lib/auth/auth-provider";
import { flowApi, flowKeys } from "@/lib/flow/api";
import { canSeeFlow } from "@/lib/flow/flow-access";

/** Approvals refresh this often while a Flow page (or the account menu) shows their count. */
export const APPROVALS_POLL_MS = 60_000;

/**
 * Pending approvals (the same query as the approvals page). `poll` refreshes them every minute while the caller is
 * shown; the count is how many you can decide.
 */
export function usePendingApprovals({ poll = false, enabled = true }: { poll?: boolean; enabled?: boolean } = {}) {
  const { user } = useAuth();
  const query = useQuery({
    queryKey: flowKeys.approvals("pending"),
    queryFn: () => flowApi.approvals("pending"),
    enabled: enabled && canSeeFlow(user),
    staleTime: 30_000,
    refetchInterval: poll ? APPROVALS_POLL_MS : false,
    retry: false,
  });
  const count = (query.data?.items ?? []).filter((a) => a.can_decide).length;
  return { query, count };
}

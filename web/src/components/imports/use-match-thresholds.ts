"use client";

import { useQuery } from "@tanstack/react-query";
import { settingsApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { DEFAULT_THRESHOLDS, type MatchThresholds } from "@/lib/imports/match-explain";

/** The server's matching thresholds when the user may read them, otherwise the documented defaults. */
export function useMatchThresholds(): MatchThresholds {
  const user = useCurrentUser();
  const matching = useQuery({
    queryKey: queryKeys.settingsGroup("matching"),
    queryFn: () => settingsApi.get("matching"),
    enabled: hasPermission(user, "system.manage"),
    staleTime: 5 * 60_000,
  });
  return matching.data ? { auto: matching.data.auto_threshold, review: matching.data.review_threshold } : DEFAULT_THRESHOLDS;
}

"use client";

/**
 * Sonara Time Machine (Phase 41), W3: whether Share is offered. It isn't for demo guests (`public_sharing`) or while
 * the server's `allow_sharing` is off (read from `GET /timemachine/shares`, which answers for everyone with
 * `library.stream`, also while Time Machine is off for them). Until the answer is in, Share stays hidden.
 */
import { useQuery } from "@tanstack/react-query";
import { useDemoRestriction } from "@/lib/auth/use-demo";
import { shareKeys, sharesApi } from "@/lib/timemachine/shares";

export interface SharingState {
  /** Share can be offered. */
  available: boolean;
  /** Why not: a demo guest, or sharing is off on this server. */
  reason: "demo" | "off" | null;
}

export function useTimeMachineSharing(): SharingState {
  const demo = useDemoRestriction("public_sharing");
  const allowed = useQuery({
    queryKey: shareKeys.allowed,
    queryFn: () => sharesApi.list({ limit: 1 }),
    select: (page) => page.allow_sharing !== false,
    enabled: !demo,
    staleTime: 60_000,
    retry: false,
  });
  if (demo) return { available: false, reason: "demo" };
  if (allowed.data === false) return { available: false, reason: "off" };
  return { available: allowed.data === true, reason: null };
}

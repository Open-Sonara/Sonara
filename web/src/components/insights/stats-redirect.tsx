"use client";

/**
 * Sonara Insights (Phase 43): `/stats` goes to `/insights`, keeping the period, once the full overview is built (`OVERVIEW`
 * in `lib/insights/built/w1.ts`) and while Insights is on for the server and the person. Otherwise it stays what it was.
 */
import { useRouter, useSearchParams } from "next/navigation";
import { type ReactNode, useEffect } from "react";
import { ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { OVERVIEW } from "@/lib/insights/built/w1";
import { keepPeriod } from "@/lib/insights/period";
import { useWorkspace } from "@/lib/workspace/use-workspace";

export function StatsOrInsights({ children, overview = OVERVIEW }: { children: ReactNode; overview?: boolean }) {
  const router = useRouter();
  const workspace = useWorkspace();
  const target = `/insights${keepPeriod(useSearchParams())}`;
  const go = overview && workspace.data?.insights === true;
  useEffect(() => {
    if (go) router.replace(target);
  }, [go, router, target]);
  if (go || (overview && workspace.isPending))
    return (
      <LoadingRegion label="Loading your statistics">
        <ListSkeleton rows={4} />
      </LoadingRegion>
    );
  return children;
}

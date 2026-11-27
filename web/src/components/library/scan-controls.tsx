"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { RefreshCw, ScanSearch } from "lucide-react";
import { useEffect, useRef } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { scansApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { Scan, ScanKind } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";

export const ACTIVE_SCAN_STATES = new Set(["queued", "running"]);

/**
 * Scan history, polled every 2 s while any scan is queued or running. When a
 * scan finishes, library views (stats, albums, artists, search) refresh.
 */
export function useScans(enabled = true) {
  const queryClient = useQueryClient();
  const query = useQuery({
    queryKey: queryKeys.scans,
    queryFn: () => scansApi.list(20),
    enabled,
    refetchInterval: (q) => (q.state.data?.items.some((s) => ACTIVE_SCAN_STATES.has(s.state)) ? 2000 : false),
  });
  const active = useRef<Set<string>>(new Set());
  const items = query.data?.items;
  useEffect(() => {
    if (!items) return;
    const nowActive = new Set(items.filter((s) => ACTIVE_SCAN_STATES.has(s.state)).map((s) => s.id));
    const finished = [...active.current].some((id) => !nowActive.has(id));
    active.current = nowActive;
    if (finished) invalidateLibrary(queryClient);
  }, [items, queryClient]);
  return query;
}

/** Refreshes library views once a scan finishes. */
export function invalidateLibrary(queryClient: ReturnType<typeof useQueryClient>) {
  for (const key of [queryKeys.libraryStats, ["albums"], ["artists"], ["search"], queryKeys.libraryRoots]) {
    void queryClient.invalidateQueries({ queryKey: key });
  }
}

export function useStartScan() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ rootId, kind }: { rootId: string | null; kind: ScanKind }) => scansApi.start({ root_id: rootId, kind }),
    onSuccess: (scan: Scan) => {
      queryClient.setQueryData<{ items: Scan[] }>(queryKeys.scans, (old) => {
        const items = (old?.items ?? []).filter((s) => s.id !== scan.id);
        return { items: [scan, ...items] };
      });
      void queryClient.invalidateQueries({ queryKey: queryKeys.scans });
      toast.success(scan.kind === "full" ? "Full rescan started" : "Scan started");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t start the scan.")),
  });
}

/** "Scan now" / "Full rescan" for all enabled roots. Hidden without `library.scan`. */
export function ScanAllButtons({ size = "default" }: { size?: "default" | "sm" }) {
  const { user } = useAuth();
  const start = useStartScan();
  const scans = useScans(hasPermission(user, "library.scan"));
  if (!hasPermission(user, "library.scan")) return null;
  const active = scans.data?.items.some((s) => s.root === null && ACTIVE_SCAN_STATES.has(s.state));
  return (
    <div className="flex flex-wrap gap-2">
      <Button size={size} onClick={() => start.mutate({ rootId: null, kind: "incremental" })} disabled={start.isPending || active} data-testid="scan-now">
        <ScanSearch aria-hidden /> {active ? "Scanning…" : "Scan now"}
      </Button>
      <Button size={size} variant="outline" onClick={() => start.mutate({ rootId: null, kind: "full" })} disabled={start.isPending || active}>
        <RefreshCw aria-hidden /> Full rescan
      </Button>
    </div>
  );
}

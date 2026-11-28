"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Wrench } from "lucide-react";
import Link from "next/link";
import { useEffect, type ReactNode } from "react";
import { create } from "zustand";
import { Button } from "@/components/ui/button";
import { setMaintenanceHandler } from "@/lib/api/client";
import { systemApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { SonaraLogo } from "./logo";

interface MaintenanceState {
  /** The server's message while it answers 503 maintenance; null otherwise. */
  message: string | null;
  set: (message: string) => void;
  clear: () => void;
}

export const useMaintenanceStore = create<MaintenanceState>()((set) => ({
  message: null,
  set: (message) => set({ message }),
  clear: () => set({ message: null }),
}));

export const MAINTENANCE_RETRY_MS = 30_000;

/** Wires the API client's `503 maintenance` answers to the maintenance screen (mounted once). */
export function MaintenanceListener() {
  useEffect(() => setMaintenanceHandler((message) => useMaintenanceStore.getState().set(message)), []);
  return null;
}

/**
 * Full-page screen while maintenance mode keeps this user out. It checks every 30 seconds (and on
 * "Try again") whether the server is back, then reloads the data.
 */
function MaintenanceScreen({ message }: { message: string }) {
  const queryClient = useQueryClient();
  const clear = useMaintenanceStore((s) => s.clear);
  const info = useQuery({
    queryKey: [...queryKeys.systemInfo, "maintenance-watch"],
    queryFn: systemApi.info,
    refetchInterval: MAINTENANCE_RETRY_MS,
    refetchIntervalInBackground: true,
    staleTime: 0,
  });
  const over = info.data ? !info.data.maintenance?.enabled : false;
  useEffect(() => {
    if (!over) return;
    clear();
    void queryClient.invalidateQueries();
  }, [over, clear, queryClient]);
  return (
    <div className="grid min-h-dvh place-items-center bg-background p-6" role="alert" aria-live="assertive" data-testid="maintenance-screen">
      <div className="grid max-w-md justify-items-center gap-4 text-center">
        <SonaraLogo markClassName="size-7" />
        <Wrench className="size-10 text-muted-foreground" aria-hidden />
        <h1 className="text-2xl font-semibold tracking-tight">Down for maintenance</h1>
        <p className="text-pretty text-muted-foreground" data-testid="maintenance-message">
          {message || "Sonara is down for maintenance. Please try again later."}
        </p>
        <p className="text-xs text-muted-foreground">This page checks again every 30 seconds.</p>
        <Button variant="outline" onClick={() => void info.refetch()} disabled={info.isFetching}>
          {info.isFetching ? "Checking…" : "Try again"}
        </Button>
      </div>
    </div>
  );
}

/** Shows the maintenance screen instead of the app while the server answers 503 maintenance. */
export function MaintenanceGate({ children }: { children: ReactNode }) {
  const message = useMaintenanceStore((s) => s.message);
  if (message !== null) return <MaintenanceScreen message={message} />;
  return <>{children}</>;
}

/** Administrators keep working during maintenance; remind them it's on. */
export function MaintenanceBanner() {
  const { user } = useAuth();
  const admin = hasPermission(user, "system.manage");
  const info = useQuery({ queryKey: queryKeys.systemInfo, queryFn: systemApi.info, enabled: admin, refetchInterval: 60_000, staleTime: 30_000 });
  if (!admin || !info.data?.maintenance?.enabled) return null;
  return (
    <div className="flex flex-wrap items-center justify-center gap-x-3 gap-y-1 bg-warning px-4 py-1.5 text-center text-sm font-medium text-black" role="status" data-testid="maintenance-banner">
      <Wrench className="size-4" aria-hidden />
      Maintenance mode is on: only administrators can use Sonara.
      <Link href="/settings/maintenance" className="underline underline-offset-4">
        Maintenance settings
      </Link>
    </div>
  );
}

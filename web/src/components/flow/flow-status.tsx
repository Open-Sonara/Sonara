"use client";

import { useQuery } from "@tanstack/react-query";
import { OctagonX, PowerOff } from "lucide-react";
import Link from "next/link";
import { useEffect } from "react";
import { create } from "zustand";
import { settingsApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { canReadFlowSettings, flowStateFromError, flowStateFromSettings, type FlowServerState } from "@/lib/flow/flow-access";

/** What refusals said about the server-wide state, for people who can't read the settings. */
const useInferredState = create<{ state: Exclude<FlowServerState, "on"> | null; set: (state: Exclude<FlowServerState, "on"> | null) => void }>((set) => ({
  state: null,
  set: (state) => set({ state }),
}));

/** Remember what a refused request says about Flow being off or stopped (no-op for other errors). */
export function noteFlowError(error: unknown): void {
  const state = flowStateFromError(error);
  if (state) useInferredState.getState().set(state);
}

/** A run started, so Flow is on: forget an earlier "off / stopped" refusal. */
export function noteFlowWorking(): void {
  useInferredState.getState().set(null);
}

/** Watches a query's error for "Flow is off / stopped" refusals. */
export function useNoteFlowError(error: unknown): void {
  useEffect(() => {
    noteFlowError(error);
  }, [error]);
}

/** The flow settings group, for people who may read it (administrators). */
export function useFlowSettings() {
  const user = useCurrentUser();
  return useQuery({
    queryKey: queryKeys.settingsGroup("flow"),
    queryFn: () => settingsApi.get("flow"),
    enabled: canReadFlowSettings(user),
    staleTime: 30_000,
    retry: false,
  });
}

/** On, off or stopped: from the settings for administrators, else from what the server refused (null = unknown). */
export function useFlowServerState(): FlowServerState | null {
  const settings = useFlowSettings();
  const inferred = useInferredState((s) => s.state);
  return flowStateFromSettings(settings.data) ?? inferred;
}

/** A clear banner while Flow is turned off or stopped for the whole server. */
export function FlowStatusBanner() {
  const state = useFlowServerState();
  const user = useCurrentUser();
  const admin = canReadFlowSettings(user);
  if (state === "suspended") {
    return (
      <div role="alert" className="flex flex-wrap items-start gap-3 rounded-xl border border-destructive/40 bg-destructive/10 p-3 text-sm" data-testid="flow-suspended-banner">
        <OctagonX className="mt-0.5 size-4 shrink-0 text-destructive" aria-hidden />
        <div className="grid min-w-0 flex-1 gap-0.5">
          <p className="font-medium">Flow is stopped for the whole server (emergency stop)</p>
          <p className="text-muted-foreground text-pretty">No workflow starts, by trigger or by hand. Runs that were going finished the step they were on and stopped.</p>
        </div>
        {admin && (
          <Link href="/settings/flow" className="self-center text-sm font-medium underline underline-offset-4">
            Flow settings
          </Link>
        )}
      </div>
    );
  }
  if (state === "off") {
    return (
      <div role="status" className="flex flex-wrap items-start gap-3 rounded-xl border border-warning/40 bg-warning/10 p-3 text-sm" data-testid="flow-off-banner">
        <PowerOff className="mt-0.5 size-4 shrink-0" aria-hidden />
        <div className="grid min-w-0 flex-1 gap-0.5">
          <p className="font-medium">Flow is turned off on this server</p>
          <p className="text-muted-foreground text-pretty">
            Triggers don’t fire and no runs start. You can still build and edit workflows.{admin ? "" : " An administrator can turn it back on."}
          </p>
        </div>
        {admin && (
          <Link href="/settings/flow" className="self-center text-sm font-medium underline underline-offset-4">
            Flow settings
          </Link>
        )}
      </div>
    );
  }
  return null;
}

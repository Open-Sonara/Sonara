"use client";

/**
 * Sonara Time Machine (Phase 41): the Overview (`/time-machine`), built from the blocks the server sends
 * (`GET /timemachine/overview`) in the server's order. Each block is shown by the panel registered under its name in
 * the web areas' maps (`overview/w1.tsx`, `w2.tsx`, `w3.tsx`; see `overview/types.ts`); a block without a panel isn't
 * shown, a block that isn't sent is never shown as empty, and a panel that fails is left out instead of taking the
 * page with it. Pin Time Machine to the sidebar here. The panels share the quieter look of `overview/panel.tsx`.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Pin, PinOff } from "lucide-react";
import { Component, type ReactNode } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { workspaceApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { disabledReason, retryUnlessDisabled, timeMachineApi, timeMachineKeys } from "@/lib/timemachine/api";
import { formatDay } from "@/lib/timemachine/format";
import { PANELS as W1 } from "./overview/w1";
import { PANELS as W2 } from "./overview/w2";
import { PANELS as W3 } from "./overview/w3";
import type { OverviewPanel } from "./overview/types";
import { TimeMachineOff } from "./time-machine-shell";

export { block } from "./overview/types";

/** Every area's panels by block name (W1, then W2, then W3). */
export const OVERVIEW_PANELS: Record<string, OverviewPanel> = { ...W1, ...W2, ...W3 };

/** Leaves out a panel that throws (React reports the error), like the server leaves out a block that fails. */
class PanelBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  render() {
    return this.state.failed ? null : this.props.children;
  }
}

/** Pin Time Machine to the sidebar (`page:time-machine`), or unpin it. */
function PinButton({ pinned }: { pinned: boolean }) {
  const queryClient = useQueryClient();
  const toggle = useMutation({
    mutationFn: async () => {
      if (pinned) return workspaceApi.unpin("page:time-machine");
      await workspaceApi.addItem("page:time-machine");
      return workspaceApi.pin("page:time-machine");
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.overview });
      void queryClient.invalidateQueries({ queryKey: ["me", "library"] });
      toast.success(pinned ? "Time Machine unpinned from the sidebar" : "Time Machine pinned to the sidebar");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change the sidebar.")),
  });
  return (
    <Button variant="outline" onClick={() => toggle.mutate()} disabled={toggle.isPending} data-testid="timemachine-pin">
      {pinned ? <PinOff aria-hidden /> : <Pin aria-hidden />} {pinned ? "Unpin from sidebar" : "Pin to sidebar"}
    </Button>
  );
}

export function TimeMachineOverview({ panels = OVERVIEW_PANELS }: { panels?: Record<string, OverviewPanel> }) {
  const overview = useQuery({ queryKey: timeMachineKeys.overview, queryFn: timeMachineApi.overview, retry: retryUnlessDisabled });
  if (overview.isPending) return <ListSkeleton rows={4} />;
  if (overview.isError) {
    const reason = disabledReason(overview.error);
    if (reason) return <TimeMachineOff reason={reason} />;
    return <ErrorState error={overview.error} title="Couldn’t load Time Machine" onRetry={() => void overview.refetch()} />;
  }
  const data = overview.data;
  return (
    <div className="grid min-w-0 gap-5" data-testid="timemachine-overview">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="grid gap-0.5">
          <h2 className="text-lg font-semibold tracking-tight">Overview</h2>
          <p className="text-sm text-muted-foreground" data-testid="timemachine-today">
            Today is {formatDay(data.today, "long")}
          </p>
        </div>
        <PinButton pinned={data.pinned} />
      </div>
      {data.blocks.map((b) => {
        const Panel = Object.hasOwn(panels, b.name) ? panels[b.name] : undefined;
        if (!Panel) return null;
        return (
          <PanelBoundary key={b.name}>
            <Panel data={b.data} overview={data} />
          </PanelBoundary>
        );
      })}
    </div>
  );
}

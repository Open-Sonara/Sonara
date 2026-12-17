"use client";

/**
 * Sonara Blend (Phase 42): W1's entries (see `./types.ts`). W1 owns this file. It holds the foundation's first Overview,
 * in parts: what the Blend is (10), what runs or went wrong (20), the facts (30), and the way back into Your Library (90).
 * Orders on the Overview: W1 10–40 and 90; W2 and W3 take 50–80 (leave gaps).
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle } from "lucide-react";
import type { ReactNode } from "react";
import { toast } from "sonner";
import { JobStatus } from "@/components/blend/shared/job-status";
import { BlendWarnings } from "@/components/blend/shared/warnings";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { workspaceApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { blendKeys } from "@/lib/blend/keys";
import { labelOf, useBlendOptions } from "@/lib/blend/use-blends";
import { formatDateTime } from "@/lib/utils/format";
import { LIBRARY_KEY } from "@/lib/workspace/use-workspace";
import type { BlendSlot, BlendSlotProps } from "./types";

function About({ blend }: BlendSlotProps) {
  return <p className="max-w-2xl text-sm text-pretty whitespace-pre-line">{blend.description}</p>;
}

/** The generation that runs, the last failure (the last playlist stays) and the playlist's warnings. */
function State({ blend }: BlendSlotProps) {
  const { job, last_error: failed, snapshot } = blend;
  // a fragment: what isn't there takes no room in the page's grid
  return (
    <>
      <JobStatus job={job} />
      {failed && !job && (
        <Alert>
          <AlertTriangle aria-hidden />
          <AlertTitle>{failed.message}</AlertTitle>
          <AlertDescription>
            {failed.hint} {snapshot ? "The last playlist is still here." : null}
          </AlertDescription>
        </Alert>
      )}
      <BlendWarnings warnings={snapshot?.warnings ?? []} label="About this playlist" />
    </>
  );
}

function Fact({ term, children }: { term: string; children: ReactNode }) {
  return (
    <div className="grid gap-0.5">
      <dt className="text-xs text-muted-foreground">{term}</dt>
      <dd className="text-sm font-medium text-pretty">{children}</dd>
    </div>
  );
}

function Facts({ blend }: BlendSlotProps) {
  const options = useBlendOptions().data;
  const others = blend.participants + blend.viewers - blend.people.length;
  return (
    <dl className="grid max-w-2xl grid-cols-2 gap-4 sm:grid-cols-3">
      <Fact term="In this Blend">{blend.people.map((p) => p.name).join(", ") + (others > 0 ? ` and ${others} more` : "")}</Fact>
      {options && <Fact term="Mode">{labelOf(options.modes, blend.mode) ?? blend.mode}</Fact>}
      {options && <Fact term="New playlist">{labelOf(options.cadences, blend.settings.refresh.cadence) ?? blend.settings.refresh.cadence}</Fact>}
      {blend.last_generated_at && <Fact term="Last playlist">{formatDateTime(blend.last_generated_at)}</Fact>}
      {blend.next_refresh_at && <Fact term="Next refresh">{formatDateTime(blend.next_refresh_at)}</Fact>}
      {blend.expires_at && <Fact term={blend.status === "expired" ? "Ended" : "Ends"}>{formatDateTime(blend.expires_at)}</Fact>}
    </dl>
  );
}

/** For someone who took the Blend out of Your Library (the sidebar's "Remove from library"); they're still in it. */
function ShowInLibrary({ blend }: BlendSlotProps) {
  const queryClient = useQueryClient();
  const show = useMutation({
    mutationFn: () => workspaceApi.addItem(`blend:${blend.id}`),
    onSuccess: () => {
      toast.success(`“${blend.name}” is in Your Library again.`);
      void queryClient.invalidateQueries({ queryKey: LIBRARY_KEY });
      void queryClient.invalidateQueries({ queryKey: blendKeys.detail(blend.id) });
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t show the Blend in Your Library.")),
  });
  return (
    <div className="flex flex-wrap items-center gap-3 text-sm text-muted-foreground" data-testid="blend-hidden">
      <p>You took this Blend out of Your Library.</p>
      <Button variant="outline" size="sm" disabled={show.isPending} onClick={() => show.mutate()}>
        Show in Your Library
      </Button>
    </div>
  );
}

export const OVERVIEW: readonly BlendSlot[] = [
  { key: "about", order: 10, show: (b) => Boolean(b.description), Component: About },
  { key: "state", order: 20, Component: State },
  { key: "facts", order: 30, Component: Facts },
  { key: "in-library", order: 90, show: (b) => Boolean(b.me && !b.me.in_library && (b.status === "active" || b.status === "paused")), Component: ShowInLibrary },
];
export const SETTINGS: readonly BlendSlot[] = [];
export const MINE: readonly BlendSlot[] = [];

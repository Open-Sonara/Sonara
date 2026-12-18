"use client";

/**
 * Sonara Blend (Phase 42): W1's entries (see `./types.ts`). W1 owns this file. The Overview, in parts: what the Blend is
 * (10), "confirm what you share" when it asks for more (12), quick actions (15: play, a new playlist, invite, leave),
 * what runs, went wrong, waits or changed (20), the facts (30), and the way back into Your Library (90).
 * Orders on the Overview: W1 10–40 and 90; W2 and W3 take 50–80 (leave gaps).
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, LogOut, Play, RefreshCw, ShieldAlert, UserPlus } from "lucide-react";
import Link from "next/link";
import { type ReactNode, useRef, useState } from "react";
import { toast } from "sonner";
import { LeaveDialog } from "@/components/blend/people/leave-dialog";
import { focusInstead } from "@/components/blend/people/parts";
import { JobStatus } from "@/components/blend/shared/job-status";
import { BlendWarnings } from "@/components/blend/shared/warnings";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { workspaceApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { outdatedText, refreshApi, refreshProblem, turnoverText, waitingText } from "@/lib/blend/actions";
import { blendsApi, retryBlends } from "@/lib/blend/api";
import { playItems } from "@/lib/blend/items";
import { blendKeys } from "@/lib/blend/keys";
import { blendHref, blendPageBuilt } from "@/lib/blend/nav";
import { labelOf, useBlendOptions } from "@/lib/blend/use-blends";
import { formatDateTime } from "@/lib/utils/format";
import { LIBRARY_KEY } from "@/lib/workspace/use-workspace";
import type { BlendSlot, BlendSlotProps } from "./types";

function About({ blend }: BlendSlotProps) {
  return <p className="max-w-2xl text-sm text-pretty whitespace-pre-line">{blend.description}</p>;
}

/** For someone whose Blend asks for more than when they agreed: what that means, and where to look. */
function ConfirmAgain({ blend }: BlendSlotProps) {
  return (
    <Alert data-testid="blend-confirm-again">
      <ShieldAlert aria-hidden />
      <AlertTitle>This Blend asks for more than when you agreed</AlertTitle>
      <AlertDescription>
        <p>It keeps using only what you shared before until you look and decide.</p>
        {blendPageBuilt("privacy") && (
          <Link href={blendHref(blend.id, "/privacy")} className="w-fit rounded-sm font-medium text-foreground underline-offset-4 outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
            Look at it in My privacy
          </Link>
        )}
      </AlertDescription>
    </Alert>
  );
}

const closed = (b: BlendSlotProps["blend"]) => b.status === "archived" || b.status === "expired";

/** Play, a new playlist, invite, leave: what this person may do. */
function QuickActions({ blend }: BlendSlotProps) {
  const queryClient = useQueryClient();
  const [leaving, setLeaving] = useState(false);
  const leaveButton = useRef<HTMLButtonElement>(null);
  const tracks = useQuery({ queryKey: blendKeys.tracks(blend.id), queryFn: () => blendsApi.tracks(blend.id), enabled: blend.has_playlist, retry: retryBlends });
  const refresh = useMutation({
    mutationFn: () => refreshApi.refresh(blend.id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: blendKeys.detail(blend.id) });
      void queryClient.invalidateQueries({ queryKey: blendKeys.jobs(blend.id) });
      toast.success("A new playlist is being made.");
    },
    onError: (error) => toast.error(refreshProblem(error, formatDateTime) ?? errorMessage(error, "Couldn’t ask for a new playlist.")),
  });
  const canInvite = blend.access.invite && !closed(blend) && blendPageBuilt("participants");
  const canRefresh = blend.access.generate && !closed(blend);
  const canLeave = blend.me !== null && blend.me.role !== "owner";
  return (
    <div className="flex flex-wrap items-center gap-2" data-testid="blend-quick-actions">
      {blend.has_playlist && (
        <Button onClick={() => tracks.data && playItems(tracks.data.items, undefined, { blendId: blend.id })} disabled={!tracks.data} data-testid="blend-play">
          <Play aria-hidden /> Play
        </Button>
      )}
      {canRefresh && (
        <Button variant="outline" onClick={() => refresh.mutate()} disabled={refresh.isPending || blend.job !== null} data-testid="blend-refresh">
          <RefreshCw aria-hidden /> {blend.job ? "Being made…" : "New playlist"}
        </Button>
      )}
      {canInvite && (
        <Button asChild variant="outline">
          <Link href={blendHref(blend.id, "/participants?invite=1")} data-testid="blend-overview-invite">
            <UserPlus aria-hidden /> Invite
          </Link>
        </Button>
      )}
      {canLeave && (
        <>
          <Button ref={leaveButton} variant="ghost" onClick={() => setLeaving(true)} data-testid="blend-overview-leave">
            <LogOut aria-hidden /> Leave
          </Button>
          <LeaveDialog blend={blend} open={leaving} onOpenChange={setLeaving} onCloseAutoFocus={(event) => focusInstead(event, leaveButton.current)} />
        </>
      )}
    </div>
  );
}

/** The generation that runs, the last failure (the last playlist stays), what it waits for, what changed since the last
 * playlist, and the playlist's warnings. */
function State({ blend }: BlendSlotProps) {
  const { job, last_error: failed, snapshot } = blend;
  const options = useBlendOptions().data;
  const tracks = useQuery({ queryKey: blendKeys.tracks(blend.id), queryFn: () => blendsApi.tracks(blend.id), enabled: blend.has_playlist, retry: retryBlends });
  const waiting = waitingText(blend);
  const changed = job ? null : outdatedText(blend.outdated, options?.triggers);
  const turnover = turnoverText(tracks.data?.snapshot);
  // a fragment: what isn't there takes no room in the page's grid
  return (
    <>
      {waiting && (
        <p className="text-sm text-muted-foreground" data-testid="blend-waiting">
          {waiting}
        </p>
      )}
      {(changed || turnover) && (
        <p className="text-sm text-muted-foreground" data-testid="blend-changed">
          {[turnover, changed].filter(Boolean).join(" ")}
        </p>
      )}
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
  { key: "confirm-again", order: 12, show: (b) => b.me?.consent_outdated === true, Component: ConfirmAgain },
  { key: "quick-actions", order: 15, show: (b) => b.has_playlist || ((b.access.generate || b.access.invite) && !closed(b)) || (b.me !== null && b.me.role !== "owner"), Component: QuickActions },
  { key: "state", order: 20, Component: State },
  { key: "facts", order: 30, Component: Facts },
  { key: "in-library", order: 90, show: (b) => Boolean(b.me && !b.me.in_library && (b.status === "active" || b.status === "paused")), Component: ShowInLibrary },
];
export const SETTINGS: readonly BlendSlot[] = [];
export const MINE: readonly BlendSlot[] = [];

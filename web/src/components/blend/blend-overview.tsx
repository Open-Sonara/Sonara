"use client";

/**
 * Sonara Blend (Phase 42): `/blends/[id]`, the overview of a Blend. The foundation's first version: what it is, who is in
 * it, how it refreshes, and what went wrong if something did. W1 builds the rest.
 */
import { AlertTriangle, Info, Loader2 } from "lucide-react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { toast } from "sonner";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { workspaceApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { blendKeys } from "@/lib/blend/keys";
import type { BlendDetail } from "@/lib/blend/types";
import { labelOf, useBlendOptions } from "@/lib/blend/use-blends";
import { LIBRARY_KEY } from "@/lib/workspace/use-workspace";
import { formatDateTime } from "@/lib/utils/format";
import { useBlend } from "./blend-shell";

function Fact({ term, children }: { term: string; children: ReactNode }) {
  return (
    <div className="grid gap-0.5">
      <dt className="text-xs text-muted-foreground">{term}</dt>
      <dd className="text-sm font-medium text-pretty">{children}</dd>
    </div>
  );
}

/** For someone who took the Blend out of Your Library (the sidebar's "Remove from library"); they're still in it. */
function ShowInLibrary({ blend }: { blend: BlendDetail }) {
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

export function BlendOverview() {
  const blend = useBlend();
  const options = useBlendOptions().data;
  const { job, last_error: failed, snapshot, people } = blend;
  const others = blend.participants + blend.viewers - people.length;
  return (
    <section className="grid gap-5" aria-label="Overview" data-testid="blend-overview">
      {blend.description && <p className="max-w-2xl text-sm text-pretty whitespace-pre-line">{blend.description}</p>}
      {job && (
        <p className="flex items-center gap-2 text-sm text-muted-foreground" role="status">
          <Loader2 className="size-4 motion-safe:animate-spin" aria-hidden /> {job.label}…
        </p>
      )}
      {failed && !job && (
        <Alert>
          <AlertTriangle aria-hidden />
          <AlertTitle>{failed.message}</AlertTitle>
          <AlertDescription>
            {failed.hint} {snapshot ? "The last playlist is still here." : null}
          </AlertDescription>
        </Alert>
      )}
      {snapshot?.warnings.map((w) => (
        <p key={w.code} className="flex items-start gap-2 text-sm text-muted-foreground">
          <Info className="mt-0.5 size-4 shrink-0" aria-hidden /> {w.message}
        </p>
      ))}
      <dl className="grid max-w-2xl grid-cols-2 gap-4 sm:grid-cols-3">
        <Fact term="In this Blend">{people.map((p) => p.name).join(", ") + (others > 0 ? ` and ${others} more` : "")}</Fact>
        {options && <Fact term="Mode">{labelOf(options.modes, blend.mode) ?? blend.mode}</Fact>}
        {options && <Fact term="New playlist">{labelOf(options.cadences, blend.settings.refresh.cadence) ?? blend.settings.refresh.cadence}</Fact>}
        {blend.last_generated_at && <Fact term="Last playlist">{formatDateTime(blend.last_generated_at)}</Fact>}
        {blend.next_refresh_at && <Fact term="Next refresh">{formatDateTime(blend.next_refresh_at)}</Fact>}
        {blend.expires_at && <Fact term={blend.status === "expired" ? "Ended" : "Ends"}>{formatDateTime(blend.expires_at)}</Fact>}
      </dl>
      {blend.me && !blend.me.in_library && (blend.status === "active" || blend.status === "paused") && <ShowInLibrary blend={blend} />}
    </section>
  );
}

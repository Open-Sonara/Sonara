"use client";

/**
 * Sonara Visualizer (Phase 44), U5: the look a Blend shares with everybody in it (docs/API.md, "The look a Blend shares"), in
 * the dialog "Visualizer for this Blend". Everybody sees what it is and who chose it, and can turn it off for themselves;
 * whoever may change the Blend's settings chooses it. Each person's own rules come first, then this, then their own settings.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useId, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { cleanAction } from "@/lib/viz-app/center/rules";
import type { RuleAction } from "@/lib/viz-app/center/types";
import { vizKeys } from "@/lib/viz-app/keys";
import { type BlendShared, type NeighborAction, neighborKey, neighborsApi, sharedPart, type VizNeighbor } from "@/lib/viz-app/neighbors";
import { ActionEditor } from "../rules/rule-editor";

const PROBLEM: Record<string, string> = {
  missing: "What it shows isn’t there for you any more (it was deleted or isn’t shared now), so your own settings decide.",
  category: "Its kind of preset is switched off in your settings, so your own settings decide.",
  ended: "This Blend is archived or has ended, so its look isn’t used now and your own settings decide. It comes back when the Blend is restored.",
};

const FIELD: Record<string, string> = { "action.preset": "The preset", "action.collection": "The collection" };

/** A 422 with fields says which part can't be shared, in the server's words. */
function shareError(error: unknown): string {
  if (isApiError(error)) {
    if (error.code === "forbidden") return "Only who may change this Blend’s settings can choose what it shares.";
    if (error.code === "blend_archived") return error.message;
    const [field, messages] = Object.entries(error.fields)[0] ?? [];
    if (field && messages?.length) return `${FIELD[field] ?? "It"} ${messages[0]}.`;
  }
  return errorMessage(error, "Couldn’t share that.");
}

export function BlendSharedSection({ neighbor, name }: { neighbor: VizNeighbor; name: string }) {
  const shared = neighbor.shared as BlendShared;
  const queryClient = useQueryClient();
  const heading = useId();
  const [editing, setEditing] = useState(false);
  const [action, setAction] = useState<RuleAction>({});
  const [tried, setTried] = useState(false);
  const wanted = sharedPart(cleanAction(action) as NeighborAction);
  const empty = !wanted.preset && !wanted.collection && !wanted.palette;
  const done = (answer: VizNeighbor | null) => {
    queryClient.setQueryData(neighborKey("blend", neighbor.id), answer ?? { ...neighbor, shared: { ...shared, action: null, then: null, preset: null, preset_preview_url: null, collection: null, problem: null, set_by: null, updated_at: null } });
    void queryClient.invalidateQueries({ queryKey: vizKeys.picks });
  };
  const save = useMutation({
    mutationFn: () => neighborsApi.share(neighbor.id, wanted),
    onSuccess: (answer) => {
      toast.success(`Everybody in ${name} sees this now while they play from it, unless their own rules say otherwise.`);
      setEditing(false);
      done(answer);
    },
    onError: (error) => toast.error(shareError(error)),
  });
  const stop = useMutation({
    mutationFn: () => neighborsApi.unshare(neighbor.id),
    onSuccess: () => {
      toast.success(`${name} shares no look now. Everybody’s own settings decide.`);
      done(null);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t stop sharing it.")),
  });
  const mine = useMutation({
    mutationFn: (off: boolean) => neighborsApi.sharedOff(neighbor.id, off),
    onSuccess: (answer, off) => {
      toast.success(off ? "You don’t see the Blend’s look now. Your own settings decide." : "You see the Blend’s look again.");
      done(answer);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t change that.")),
  });
  const start = () => {
    const now = shared.action ?? {};
    setAction({ ...(now as RuleAction) });
    setTried(false);
    setEditing(true);
  };
  return (
    <section aria-labelledby={heading} className="grid gap-3 rounded-xl border p-3" data-testid="viz-blend-shared">
      <div className="grid gap-1">
        <h3 id={heading} className="text-sm font-medium">
          Shared with everybody in {name}
        </h3>
        <p className="text-xs text-muted-foreground">Everybody who plays from this Blend sees it, unless one of their own rules says otherwise.</p>
      </div>
      {shared.action ? (
        <div className="grid gap-2 text-sm">
          <p data-testid="viz-blend-shared-then">{shared.then}</p>
          {shared.set_by && <p className="text-xs text-muted-foreground">Chosen by {shared.set_by.you ? "you" : shared.set_by.name}</p>}
          {shared.problem && (
            <p role="status" className="rounded-lg border border-amber-500/40 bg-amber-500/5 px-3 py-2">
              {PROBLEM[shared.problem] ?? "It can’t be shown to you at the moment, so your own settings decide."}
            </p>
          )}
          <div className="flex items-center justify-between gap-3">
            <span>
              <span className="font-medium">Show it to me</span>
              <span className="block text-xs text-muted-foreground">Off: your own settings decide while you play from this Blend. Nobody else is told.</span>
            </span>
            <Switch checked={!shared.off} disabled={mine.isPending} onCheckedChange={(on) => mine.mutate(!on)} aria-label="Show the Blend’s look to me" />
          </div>
        </div>
      ) : (
        !editing && (
          <p className="text-sm text-muted-foreground">
            {shared.can_change ? "Nothing yet: everybody sees what their own settings say." : "Nothing yet. Who may change this Blend’s settings can share a look here."}
          </p>
        )
      )}
      {shared.can_change && !editing && (
        <div className="flex flex-wrap gap-2">
          <Button type="button" variant="outline" size="sm" onClick={start} data-testid="viz-blend-share">
            {shared.action ? "Change what it shares…" : "Share a look…"}
          </Button>
          {shared.action && (
            <Button type="button" variant="ghost" size="sm" className="text-destructive" disabled={stop.isPending} onClick={() => stop.mutate()}>
              {stop.isPending ? "Stopping…" : "Stop sharing"}
            </Button>
          )}
        </div>
      )}
      {editing && (
        <form
          className="grid gap-4"
          aria-label="What the Blend shares"
          onSubmit={(event) => {
            event.preventDefault();
            setTried(true);
            if (!empty) save.mutate();
          }}
        >
          <p className="text-xs text-muted-foreground">Only presets and collections shared with the server: everybody in the Blend has to be able to see them. How strong it is and the music video stay each person’s own.</p>
          <ActionEditor action={action} onChange={setAction} shared />
          {tried && empty && (
            <p className="text-sm text-destructive" role="alert">
              Choose a preset, a collection or colors.
            </p>
          )}
          <div className="flex flex-wrap justify-end gap-2">
            <Button type="button" variant="outline" size="sm" onClick={() => setEditing(false)}>
              Cancel
            </Button>
            <Button type="submit" size="sm" disabled={save.isPending} data-testid="viz-blend-share-save">
              {save.isPending ? "Sharing…" : "Share with everybody"}
            </Button>
          </div>
        </form>
      )}
    </section>
  );
}

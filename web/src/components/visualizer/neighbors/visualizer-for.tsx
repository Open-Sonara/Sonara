"use client";

/**
 * Sonara Visualizer (Phase 44), U5: "Visualizer for this playlist / Collection / Blend / era / chapter". A page offers it in
 * its menu (only when the Visualizer is on for the person and the server keeps rules); the dialog makes or changes the one
 * rule of theirs about this thing, which comes before their other rules. Its colors (its own picture, or the covers in it)
 * are offered as the rule's colors. Nothing of the engine is loaded here.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Sparkles } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import type { MenuKit } from "@/components/library/menu-kit";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Switch } from "@/components/ui/switch";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { actionProblem, cleanAction } from "@/lib/viz-app/center/rules";
import type { RuleAction } from "@/lib/viz-app/center/types";
import { vizKeys } from "@/lib/viz-app/keys";
import { canUseVisualizer, vizBuilt } from "@/lib/viz-app/nav";
import { useVisualizerOnForMe } from "@/lib/viz-app/on-for-me";
import { type NeighborAction, type NeighborKind, neighborKey, neighborsApi, ownColors, type VizNeighbor } from "@/lib/viz-app/neighbors";
import { ActionEditor } from "../rules/rule-editor";
import { BlendSharedSection } from "./blend-shared";

const THING: Record<NeighborKind, string> = { playlist: "playlist", collection: "Collection", blend: "Blend", era: "era", chapter: "chapter" };

const PROBLEM: Record<string, string> = {
  missing: "What it shows isn’t there any more, so it’s passed over. Choose another preset or collection.",
  category: "Its kind of preset is switched off in your settings, so it’s passed over.",
  unreadable: "It can’t be read any more, so it’s passed over. Save it again.",
};

const BASIS: Record<"artwork" | "covers", string> = { artwork: "of its picture", covers: "of the covers in it" };

/** The menu entry of a page's "Visualizer for this …", and its dialog. Asks the server once the person may use it. */
export function useVisualizerFor(kind: NeighborKind, id: UUID | null | undefined, name: string) {
  const user = useCurrentUser();
  const on = useVisualizerOnForMe();
  const [open, setOpen] = useState(false);
  const enabled = Boolean(id) && vizBuilt("rules") && canUseVisualizer(user) && on;
  const neighbor = useQuery({ queryKey: neighborKey(kind, id ?? ""), queryFn: () => neighborsApi.get(kind, id!), enabled, staleTime: 60_000, retry: false });
  const offered = enabled && neighbor.data?.rules_available === true;
  const label = `Visualizer for this ${THING[kind]}`;
  return {
    offered,
    label,
    open: () => setOpen(true),
    menuItem: (kit: MenuKit) =>
      offered ? (
        <kit.Item onSelect={() => setOpen(true)}>
          <Sparkles aria-hidden /> {label}…
        </kit.Item>
      ) : null,
    dialog: offered && neighbor.data ? <VisualizerForDialog open={open} onOpenChange={setOpen} neighbor={neighbor.data} name={name} /> : null,
  };
}

/** A button for pages without a menu (a Collection's row of buttons). */
export function VisualizerForButton({ kind, id, name }: { kind: NeighborKind; id: UUID; name: string }) {
  const viz = useVisualizerFor(kind, id, name);
  if (!viz.offered) return null;
  return (
    <>
      <Button variant="outline" onClick={viz.open} data-testid="viz-for">
        <Sparkles aria-hidden /> Visualizer
      </Button>
      {viz.dialog}
    </>
  );
}

export function VisualizerForDialog({ open, onOpenChange, neighbor, name }: { open: boolean; onOpenChange: (open: boolean) => void; neighbor: VizNeighbor; name: string }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      {open && (
        <DialogContent className="max-h-[calc(100dvh-2rem)] overflow-y-auto sm:max-w-2xl" data-testid="viz-for-dialog">
          <Body neighbor={neighbor} name={name} onClose={() => onOpenChange(false)} />
        </DialogContent>
      )}
    </Dialog>
  );
}

function Body({ neighbor, name, onClose }: { neighbor: VizNeighbor; name: string; onClose: () => void }) {
  const queryClient = useQueryClient();
  const rule = neighbor.rule;
  const [action, setAction] = useState<RuleAction>(rule?.action ?? {});
  const [on, setOn] = useState(rule?.enabled ?? true);
  const [tried, setTried] = useState(false);
  const thing = THING[neighbor.kind];
  const theirs = ownColors(neighbor.colors);
  const problem = actionProblem(action);
  const done = (answer: VizNeighbor | null) => {
    queryClient.setQueryData(neighborKey(neighbor.kind, neighbor.id), answer ?? { ...neighbor, rule: null });
    void queryClient.invalidateQueries({ queryKey: vizKeys.rules });
    onClose();
  };
  const fail = (error: unknown, fallback: string) => {
    if (isApiError(error) && error.code === "timemachine_disabled") toast.error("Time Machine is off, so eras and chapters can’t have a picture of their own.");
    else toast.error(errorMessage(error, fallback));
  };
  const save = useMutation({
    mutationFn: () => neighborsApi.put(neighbor.kind, neighbor.id, cleanAction(action) as NeighborAction, on),
    onSuccess: (answer) => {
      toast.success(rule ? "Saved." : `While you play from ${name}, the visualizer follows this now.`);
      done(answer);
    },
    onError: (error) => fail(error, "Couldn’t save that."),
  });
  const clear = useMutation({
    mutationFn: () => neighborsApi.clear(neighbor.kind, neighbor.id),
    onSuccess: () => {
      toast.success(`${name} shows what your other rules and settings say again.`);
      done(null);
    },
    onError: (error) => fail(error, "Couldn’t take it away."),
  });
  const colors = theirs?.colors ?? [];
  const basis = neighbor.colors?.basis;
  const usingTheirs = colors.length > 0 && action.palette === "custom" && JSON.stringify(action.colors) === JSON.stringify(colors);
  const blend = neighbor.kind === "blend" && neighbor.shared;
  return (
    <div className="grid gap-5">
      <DialogHeader className="pr-8">
        <DialogTitle>Visualizer for {name}</DialogTitle>
        <DialogDescription>
          {blend
            ? "What the Blend shares with everybody in it, and what you choose for yourself."
            : `While you play from this ${thing}, the visualizer shows what you choose here. It comes before your other rules, and only you see it: others who play it keep their own.`}
        </DialogDescription>
      </DialogHeader>
      {blend && <BlendSharedSection neighbor={neighbor} name={name} />}
      <form
        className="grid gap-5"
        aria-label={blend ? "Just for you" : undefined}
        onSubmit={(event) => {
          event.preventDefault();
          setTried(true);
          if (!problem) save.mutate();
        }}
      >
        {blend && (
          <div className="grid gap-1">
            <h3 className="text-sm font-medium">Just for you</h3>
            <p className="text-xs text-muted-foreground">While you play from this Blend, this comes before what it shares and before your other rules. Only you see it.</p>
          </div>
        )}
        {rule?.problem && (
          <p role="status" className="rounded-lg border border-amber-500/40 bg-amber-500/5 px-3 py-2 text-sm">
            {PROBLEM[rule.problem] ?? "It’s passed over at the moment."}
          </p>
        )}
        {rule?.then && <p className="text-sm text-muted-foreground">Now: {rule.then}</p>}
        {theirs && basis && basis !== "none" && (
          <div className="grid gap-2 rounded-xl border p-3" data-testid="viz-for-colors">
            <p className="text-sm font-medium">The colors {BASIS[basis]}</p>
            <ul className="flex flex-wrap gap-1.5" aria-label={`The colors ${BASIS[basis]}`}>
              {colors.map((c) => (
                <li key={c} className="size-7 rounded-md border" style={{ backgroundColor: c }} title={c}>
                  <span className="sr-only">{c}</span>
                </li>
              ))}
            </ul>
            <Button type="button" variant="outline" size="sm" className="w-fit" disabled={usingTheirs} onClick={() => setAction((a) => ({ ...a, ...theirs }))}>
              {usingTheirs ? "It uses these colors" : "Use these colors"}
            </Button>
          </div>
        )}
        <ActionEditor action={action} onChange={setAction} />
        {tried && problem && (
          <p className="text-sm text-destructive" role="alert">
            {problem}
          </p>
        )}
        {rule && (
          <div className="flex items-center justify-between gap-3 text-sm">
            <span>
              <span className="font-medium">On</span>
              <span className="block text-xs text-muted-foreground">Off: it’s kept, and your other rules decide meanwhile.</span>
            </span>
            <Switch checked={on} onCheckedChange={setOn} aria-label="On" />
          </div>
        )}
        {neighbor.other_rules > 0 && (
          <p className="text-sm text-muted-foreground">
            {neighbor.other_rules === 1 ? "One more of your rules names" : `${neighbor.other_rules} more of your rules name`} this {thing}; this one comes first.{" "}
            <Link href="/visualizer/rules" className="text-foreground underline underline-offset-4">
              See your rules
            </Link>
          </p>
        )}
        <DialogFooter className="gap-2">
          {rule && (
            <Button type="button" variant="ghost" className="mr-auto text-destructive" disabled={clear.isPending} onClick={() => clear.mutate()}>
              {clear.isPending ? "Taking it away…" : "Take it away"}
            </Button>
          )}
          <Button type="button" variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" disabled={save.isPending} data-testid="viz-for-save">
            {save.isPending ? "Saving…" : "Save"}
          </Button>
        </DialogFooter>
      </form>
    </div>
  );
}

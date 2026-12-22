"use client";

/**
 * Sonara Visualizer (Phase 44): "What should this track change?" The preset, its colors, the transition, and every number
 * of the preset that plays at that moment, grouped where it is (a layer, an effect, the camera, the whole picture). The
 * names come from `timelineTargets` (`lib/viz-app/timelines/targets.ts`), the one interface the editor asks; the preset
 * editor's picker (U3) uses the same paths, so either can serve.
 */
import { Search } from "lucide-react";
import { useId, useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import type { TimelineTarget } from "@/lib/viz-app/timelines/targets";

export function TargetPickerDialog({
  open,
  onOpenChange,
  targets,
  taken,
  presetName,
  onPick,
}: {
  open: boolean;
  onOpenChange(open: boolean): void;
  targets: readonly TimelineTarget[];
  /** Targets that have a track already (one track each). */
  taken: ReadonlySet<string>;
  /** The preset whose numbers are listed, or null when none is known at that moment. */
  presetName: string | null;
  onPick(target: TimelineTarget): void;
}) {
  const [text, setText] = useState("");
  const listId = useId();
  const groups = useMemo(() => {
    const q = text.trim().toLowerCase();
    const out = new Map<string, TimelineTarget[]>();
    for (const t of targets) {
      if (q && !`${t.group} ${t.label} ${t.help}`.toLowerCase().includes(q)) continue;
      const list = out.get(t.group) ?? [];
      list.push(t);
      out.set(t.group, list);
    }
    return [...out.entries()];
  }, [targets, text]);
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next) setText("");
        onOpenChange(next);
      }}
    >
      <DialogContent className="sm:max-w-lg" data-testid="viz-target-picker">
        <DialogHeader>
          <DialogTitle>Add a track</DialogTitle>
          <DialogDescription>
            {presetName
              ? `A track changes one thing over the song. Besides the preset, its colors and the transition, these are the numbers of “${presetName}”, the preset playing at the playhead.`
              : "A track changes one thing over the song. Choose a preset first to change its numbers too."}
          </DialogDescription>
        </DialogHeader>
        <div className="relative">
          <Search aria-hidden className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
          <Input value={text} onChange={(e) => setText(e.target.value)} placeholder="Find" aria-label="Find what to change" aria-controls={listId} className="pl-8" />
        </div>
        <div id={listId} className="-mx-1 max-h-[min(55vh,26rem)] overflow-y-auto px-1">
          {groups.length === 0 ? (
            <p className="py-6 text-center text-sm text-muted-foreground">Nothing matches “{text.trim()}”.</p>
          ) : (
            groups.map(([group, list]) => (
              <section key={group} aria-label={group} className="grid gap-0.5 py-1.5">
                <h3 className="px-2 text-xs font-medium text-muted-foreground">{group}</h3>
                <ul className="grid gap-0.5">
                  {list.map((t) => {
                    const has = taken.has(t.path);
                    return (
                      <li key={t.path}>
                        <button
                          type="button"
                          disabled={has}
                          onClick={() => onPick(t)}
                          className={cn(
                            "grid w-full gap-0.5 rounded-md px-2 py-1.5 text-left text-sm outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-60",
                          )}
                          data-testid="viz-target-option"
                          data-path={t.path}
                        >
                          <span className="flex items-center gap-2">
                            <span className="font-medium">{t.label}</span>
                            {has && <span className="text-xs text-muted-foreground">Has a track</span>}
                          </span>
                          {t.help && <span className="text-xs text-muted-foreground">{t.help}</span>}
                        </button>
                      </li>
                    );
                  })}
                </ul>
              </section>
            ))
          )}
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

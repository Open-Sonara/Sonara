"use client";

/**
 * Sonara Visualizer (Phase 44): the small chip that says what the picture rests on ("Live", "From stored analysis",
 * "Not reacting: …", "Lighter picture"), with the sentence behind it and what helps.
 */
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { chipText } from "@/lib/viz-app/chip";
import { hearsText, loadVizSession, useVizPlayer } from "@/lib/viz-app/player";
import { useVizModule } from "./viz-module";

const DOTS = {
  live: "bg-success",
  stored: "bg-brand",
  quiet: "bg-muted-foreground",
  warning: "bg-warning",
} as const;

/** "Try again" for the preset that was stopped. */
export async function retryShown(): Promise<void> {
  try {
    const { vizSession } = await loadVizSession();
    await vizSession().retry();
  } catch {
    // The chip keeps saying what happened.
  }
}

export function VizChip({ dark = false, className }: { dark?: boolean; className?: string }) {
  const basis = useVizPlayer((s) => s.basis);
  const stage = useVizPlayer((s) => s.stage);
  const moduleViz = useVizModule();
  // A module that hears the analysis gets the page's, with the same basis; one that doesn't rests on nothing of it.
  const text =
    moduleViz && moduleViz.hears !== "analysis"
      ? { tone: "quiet" as const, label: "Module visualizer", detail: `${hearsText(moduleViz.hears)} It draws in the module’s own frame. The music isn’t affected.`, action: null }
      : chipText(basis, moduleViz ? null : stage);
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button
          type="button"
          className={cn(
            "inline-flex h-7 max-w-full min-w-0 items-center gap-1.5 rounded-full px-2.5 text-xs font-medium outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ring",
            dark ? "bg-black/55 text-white backdrop-blur-sm hover:bg-black/70" : "border border-border bg-background/80 text-foreground hover:bg-accent",
          )}
          aria-label={`${text.label}. What the picture rests on`}
          data-testid="viz-chip"
          data-tone={text.tone}
        >
          <span aria-hidden className={cn("size-1.5 shrink-0 rounded-full", DOTS[text.tone])} />
          <span className="truncate">{text.label}</span>
        </button>
      </PopoverTrigger>
      <PopoverContent align="start" className={cn("w-[min(20rem,calc(100vw-2rem))]", className)} data-testid="viz-chip-detail">
        <p className="font-medium">{text.label}</p>
        <p className="text-muted-foreground">{text.detail}</p>
        {text.action === "retry" && (
          <Button variant="outline" size="sm" className="justify-self-start" onClick={() => void retryShown()}>
            Try again
          </Button>
        )}
      </PopoverContent>
    </Popover>
  );
}

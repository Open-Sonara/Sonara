"use client";

/** Sonara Visualizer (Phase 44), editor: small pieces the tabs share. */
import { ChevronRight, MonitorSmartphone } from "lucide-react";
import { useState, type ReactNode } from "react";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { cn } from "@/lib/utils";

export function Section({ title, description, action, children, className, id }: { title: string; description?: ReactNode; action?: ReactNode; children: ReactNode; className?: string; id?: string }) {
  return (
    <section className={cn("grid gap-3", className)} aria-labelledby={id ? `${id}-title` : undefined}>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="grid gap-0.5">
          <h3 id={id ? `${id}-title` : undefined} className="text-sm font-semibold">
            {title}
          </h3>
          {description && <p className="text-[0.8rem] text-muted-foreground">{description}</p>}
        </div>
        {action}
      </div>
      {children}
    </section>
  );
}

/** "More" for what an author wants and a listener doesn't need: folded until asked for. */
export function Folded({ title, children, count }: { title: string; children: ReactNode; count?: number }) {
  const [open, setOpen] = useState(false);
  return (
    <Collapsible open={open} onOpenChange={setOpen}>
      <CollapsibleTrigger className="flex items-center gap-1 rounded-sm text-sm text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">
        <ChevronRight className={cn("size-4 transition-transform motion-reduce:transition-none", open && "rotate-90")} aria-hidden />
        {title}
        {count !== undefined && <span className="text-xs">({count})</span>}
      </CollapsibleTrigger>
      <CollapsibleContent className="mt-3 grid gap-4">{children}</CollapsibleContent>
    </Collapsible>
  );
}

/** On phones: what a tab holds, and that changing it needs a wider screen. */
export function WiderScreen({ what, children }: { what: string; children?: ReactNode }) {
  return (
    <div className="grid gap-3" data-testid="viz-edit-wider">
      <p className="flex items-start gap-2 rounded-md border border-border bg-muted/40 px-3 py-2 text-sm text-muted-foreground">
        <MonitorSmartphone className="mt-0.5 size-4 shrink-0" aria-hidden />
        Changing {what} needs a wider screen, at least a tablet. The simple settings and the details work here.
      </p>
      {children}
    </div>
  );
}

/** A refusal of the server that belongs to something as a whole. */
export function Refused({ messages }: { messages: readonly string[] }) {
  if (!messages.length) return null;
  return (
    <p className="text-[0.8rem] text-destructive" role="alert">
      {messages.join(" ")}
    </p>
  );
}

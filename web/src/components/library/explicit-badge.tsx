import { cn } from "@/lib/utils";

/** The "E" next to explicit tracks (track lists, the player, the side panel), named "Explicit" for screen readers. */
export function ExplicitBadge({ className }: { className?: string }) {
  return (
    <span
      role="img"
      aria-label="Explicit"
      title="Explicit"
      className={cn("inline-flex h-4 shrink-0 items-center rounded-[0.25rem] bg-muted px-1 text-[0.6rem] font-semibold leading-none text-muted-foreground", className)}
      data-testid="explicit-badge"
    >
      E
    </span>
  );
}

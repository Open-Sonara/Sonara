/**
 * Sonara Watch (Phase 37), WD: why something is in Release Radar or the Discovery Inbox. Reasons are the signed-in
 * person's own (the server never sends anyone else's), and with personalization off none of them cite listening.
 */
import type { InboxReason } from "@/lib/watch/types";
import { cn } from "@/lib/utils";

export function Reasons({ reasons, className, label = "Why it’s here" }: { reasons: readonly InboxReason[]; className?: string; label?: string }) {
  if (reasons.length === 0) return null;
  return (
    <ul className={cn("grid gap-0.5 text-sm text-muted-foreground", className)} aria-label={label} data-testid="reasons">
      {reasons.map((r, i) => (
        <li key={`${r.code}:${i}`} data-code={r.code} className="text-pretty">
          {r.text}
        </li>
      ))}
    </ul>
  );
}

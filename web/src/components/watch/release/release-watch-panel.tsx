"use client";

/**
 * Sonara Watch (Phase 37): a release's Watch panel (§53.31), on the album page (before the completeness panel) and on
 * WX's release detail page. WX owns the composition (order, headings); each part is its builder's file. A part that
 * isn't available yet is left out entirely, and with none available the panel doesn't render: no placeholders.
 */
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { canUseWatch } from "@/lib/watch/nav";
import { Completeness } from "./completeness";
import { Lifecycle } from "./lifecycle";
import { Monitoring } from "./monitoring";
import { Reminder } from "./reminder";
import type { ReleaseWatchPart, ReleaseWatchPartProps } from "./types";

/** The parts in the panel's order. */
export const RELEASE_WATCH_PARTS: readonly ReleaseWatchPart[] = [Lifecycle, Reminder, Monitoring, Completeness];

export function availableReleaseParts(parts: readonly ReleaseWatchPart[] = RELEASE_WATCH_PARTS): ReleaseWatchPart[] {
  return parts.filter((p) => p.available);
}

export function ReleaseWatchPanel(props: ReleaseWatchPartProps) {
  const user = useCurrentUser();
  const parts = availableReleaseParts();
  if (!canUseWatch(user) || parts.length === 0 || (!props.releaseGroupId && !props.albumId)) return null;
  return (
    <section aria-labelledby="release-watch-title" className="grid min-w-0 gap-3" data-testid="release-watch">
      <h2 id="release-watch-title" className="text-lg font-semibold tracking-tight">
        Watch
      </h2>
      {parts.map(({ heading, Component }) => (
        <div key={heading} className="grid min-w-0 gap-2">
          <h3 className="text-sm font-medium text-muted-foreground">{heading}</h3>
          <Component {...props} />
        </div>
      ))}
    </section>
  );
}

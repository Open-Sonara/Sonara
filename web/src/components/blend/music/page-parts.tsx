"use client";

/**
 * Sonara Blend (Phase 42), W2: what the music pages of a Blend (playlist, votes and suggestions, discoveries,
 * collections) share: the answer to a query that failed (Blend turned off, not allowed, offline, an error with a way on)
 * and the note of a Blend that is archived or ended (read-only, and why).
 */
import { Archive, Lock, WifiOff } from "lucide-react";
import type { ReactNode } from "react";
import { BlendsOff } from "@/components/blend/blend-parts";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { blendsOff } from "@/lib/blend/api";
import type { BlendDetail } from "@/lib/blend/types";
import { formatDate } from "@/lib/utils/format";
import { cn } from "@/lib/utils";
import { useOfflineStore } from "@/stores/offline-store";

/** Whether the browser says it's offline. */
export function useOffline(): boolean {
  return useOfflineStore((s) => !s.online);
}

/** Instead of a part of a page whose query failed: why, and what to do. */
export function QueryProblem({ error, title, onRetry, className }: { error: unknown; title: string; onRetry?: () => void; className?: string }) {
  const offline = useOffline();
  if (blendsOff(error)) return <BlendsOff />;
  if (offline) {
    return (
      <EmptyState
        icon={WifiOff}
        title="You’re offline"
        description="This part of the Blend comes from the server. It loads again when you’re back online."
        action={
          onRetry && (
            <Button variant="outline" size="sm" onClick={onRetry}>
              Try again
            </Button>
          )
        }
        className={className}
      />
    );
  }
  if (isApiError(error) && error.status === 403) {
    return <EmptyState icon={Lock} title="You can’t see this in this Blend" description={errorMessage(error)} className={className} />;
  }
  return <ErrorState error={error} title={title} onRetry={onRetry} className={className} />;
}

/** Whether nothing in the Blend changes anymore (archived or ended): everything is read-only. */
export function isClosed(blend: Pick<BlendDetail, "status">): boolean {
  return blend.status === "archived" || blend.status === "expired";
}

/** The note of an archived or ended Blend: you can listen and look; nothing changes until it's restored. */
export function ClosedNote({ blend, className }: { blend: Pick<BlendDetail, "status" | "archived_at" | "expires_at">; className?: string }) {
  if (!isClosed(blend)) return null;
  const ended = blend.status === "expired";
  const when = ended ? blend.expires_at : blend.archived_at;
  return (
    <Alert role="note" className={cn("max-w-3xl", className)} data-testid="blend-closed-note">
      <Archive aria-hidden />
      <AlertTitle>{ended ? `This Blend ended${when ? ` on ${formatDate(when)}` : ""}` : `This Blend is archived${when ? ` since ${formatDate(when)}` : ""}`}</AlertTitle>
      <AlertDescription>You can listen and look around. Nothing here changes, and nobody can vote, add or refresh, until its owner restores it.</AlertDescription>
    </Alert>
  );
}

/** A section of a page with its heading (`h2`) and an optional line under it. */
export function PageSection({
  title,
  description,
  actions,
  children,
  className,
  testId,
  headingId,
}: {
  title: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
  testId?: string;
  headingId?: string;
}) {
  return (
    <section className={cn("grid min-w-0 content-start gap-3", className)} data-testid={testId} aria-labelledby={headingId}>
      <div className="flex min-w-0 flex-wrap items-end justify-between gap-x-4 gap-y-2">
        <div className="grid min-w-0 gap-0.5">
          <h2 id={headingId} className="text-lg font-semibold tracking-[-0.01em] text-balance">
            {title}
          </h2>
          {description && <div className="max-w-2xl text-sm text-muted-foreground text-pretty">{description}</div>}
        </div>
        {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
      </div>
      {children}
    </section>
  );
}

/** "1 track", "3 tracks". */
export function tracksText(n: number): string {
  return n === 1 ? "1 track" : `${n.toLocaleString("en-US")} tracks`;
}

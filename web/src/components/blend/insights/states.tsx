"use client";

/**
 * Sonara Blend (Phase 42), W3: what the pages of taste, compatibility, history and challenges show while something
 * loads or fails, and the note of a Blend that can only be read. Every failure says what happened and offers a way on.
 */
import { Archive, Lock, SearchX, WifiOff } from "lucide-react";
import type { ReactNode } from "react";
import { BlendsOff } from "@/components/blend/blend-parts";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { isApiError } from "@/lib/api/errors";
import { LISTENS_ALONG } from "@/lib/blend/actions";
import { blendsOff } from "@/lib/blend/api";
import type { BlendDetail } from "@/lib/blend/types";

/** "Loading …" for screen readers, skeleton rows for the eye. */
export function Loading({ label, rows = 4 }: { label: string; rows?: number }) {
  return (
    <LoadingRegion label={label}>
      <ListSkeleton rows={rows} />
    </LoadingRegion>
  );
}

/** Whether an error means the browser is offline or the server can't be reached. */
export function isOffline(error: unknown): boolean {
  return isApiError(error) && error.status === 0;
}

/**
 * A failed query: Blend turned off (409 `blends_disabled`), offline, not allowed (403), not there (404), or anything
 * else with "Try again". `what` finishes "Couldn’t load …".
 */
export function QueryProblem({ error, what, onRetry, action, className }: { error: unknown; what: string; onRetry?: () => void; action?: ReactNode; className?: string }) {
  if (blendsOff(error)) return <BlendsOff />;
  const retry = onRetry ? (
    <Button variant="outline" size="sm" onClick={onRetry}>
      Try again
    </Button>
  ) : null;
  if (isOffline(error)) {
    return (
      <EmptyState
        icon={WifiOff}
        title="You’re offline"
        description={`This needs the server. ${what.charAt(0).toUpperCase()}${what.slice(1)} loads when you’re back online.`}
        action={retry}
        className={className}
      />
    );
  }
  if (isApiError(error) && error.status === 403) {
    return <EmptyState icon={Lock} title="This isn’t open to you" description={error.message} action={action} className={className} />;
  }
  if (isApiError(error) && error.status === 404) {
    return <EmptyState icon={SearchX} title="Nothing here" description={error.message} action={action} className={className} />;
  }
  return <ErrorState error={error} title={`Couldn’t load ${what}`} onRetry={onRetry} className={className} />;
}

/** Why nothing new can be made in this Blend (null: it can). */
export function readOnlyReason(blend: Pick<BlendDetail, "status">): string | null {
  if (blend.status === "archived") return "This Blend is archived. Everything here can still be read, but nothing new can be made until its owner restores it.";
  if (blend.status === "expired") return "This Blend has ended. Everything here can still be read, but nothing new can be made.";
  return null;
}

/** Why this person can't start what participants start together (challenges, reconstructions): the Blend can only be
 * read, or they don't have the need `take_part` (viewers). Null: they can. */
export function takePartReason(blend: Pick<BlendDetail, "status" | "access">): string | null {
  return readOnlyReason(blend) ?? (blend.access.take_part ? null : LISTENS_ALONG);
}

/** The note at the top of a page in a Blend that can only be read. */
export function ReadOnlyNote({ blend }: { blend: Pick<BlendDetail, "status"> }) {
  const reason = readOnlyReason(blend);
  if (!reason) return null;
  return (
    <Alert data-testid="blend-read-only">
      <Archive aria-hidden />
      <AlertTitle>{blend.status === "archived" ? "Archived" : "Ended"}</AlertTitle>
      <AlertDescription>{reason}</AlertDescription>
    </Alert>
  );
}

/** A section with a heading the page's outline can use. */
export function Section({ id, title, description, actions, children, className, testId }: { id: string; title: ReactNode; description?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string; testId?: string }) {
  return (
    <section aria-labelledby={id} className={className ?? "grid min-w-0 gap-3"} data-testid={testId}>
      <div className="flex min-w-0 flex-wrap items-end justify-between gap-x-4 gap-y-2">
        <div className="grid min-w-0 gap-1">
          <h2 id={id} className="text-lg font-semibold tracking-tight text-balance">
            {title}
          </h2>
          {description && <p className="max-w-3xl text-sm text-pretty text-muted-foreground">{description}</p>}
        </div>
        {actions}
      </div>
      {children}
    </section>
  );
}

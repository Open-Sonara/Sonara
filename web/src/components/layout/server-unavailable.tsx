"use client";

import { RotateCw, ServerOff } from "lucide-react";
import { Button } from "@/components/ui/button";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { SonaraLogo } from "./logo";

/** Full-page state when the API cannot be reached during gating. */
export function ServerUnavailable({ error, onRetry }: { error: unknown; onRetry: () => void }) {
  const requestId = isApiError(error) ? error.requestId : null;
  return (
    <main className="grid min-h-dvh place-items-center px-4 py-10">
      <div className="grid w-full max-w-md gap-6">
        <SonaraLogo />
        <div className="grid gap-4 rounded-2xl border bg-card p-6" role="alert">
          <span className="grid size-10 place-items-center rounded-full bg-destructive/10 text-destructive">
            <ServerOff className="size-5" aria-hidden />
          </span>
          <div className="grid gap-1.5">
            <h1 className="text-lg font-semibold tracking-tight">Can’t reach the Sonara server</h1>
            <p className="text-sm text-muted-foreground">{errorMessage(error)}</p>
            <p className="text-sm text-muted-foreground">
              If you run Sonara yourself, check that the <span className="font-mono text-foreground">api</span>,{" "}
              <span className="font-mono text-foreground">postgres</span> and{" "}
              <span className="font-mono text-foreground">redis</span> containers are running.
            </p>
            {requestId && <p className="font-mono text-xs text-muted-foreground">Request ID: {requestId}</p>}
          </div>
          <Button onClick={onRetry} className="justify-self-start" size="lg">
            <RotateCw aria-hidden /> Try again
          </Button>
        </div>
      </div>
    </main>
  );
}

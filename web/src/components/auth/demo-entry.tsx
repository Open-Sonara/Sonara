"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { FlaskConical } from "lucide-react";
import { useSearchParams } from "next/navigation";
import { Button } from "@/components/ui/button";
import { authApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError, rateLimitMessage } from "@/lib/api/errors";
import { useAuth } from "@/lib/auth/auth-provider";
import { FormAlert } from "./form-alert";
import { useRetryCountdown } from "./use-retry-countdown";

export const DEMO_INFO_KEY = ["system", "demo"] as const;

/** What to say when a demo guest can't be created. */
export function demoStartError(error: unknown): string {
  if (!isApiError(error)) return errorMessage(error, "Couldn’t start the demo.");
  if (error.status === 429) {
    // The server says it in minutes ("Try again in about 25 minutes"); older servers gave seconds, which can be
    // thousands (the limit is per address and hour), so those are rephrased here.
    if (error.message && !/\d+\s*seconds?/i.test(error.message)) return error.message;
    const wait = error.retryAfterSeconds;
    if (!wait) return error.message || rateLimitMessage(null);
    const minutes = Math.ceil(wait / 60);
    const when = wait < 60 ? `${wait} second${wait === 1 ? "" : "s"}` : `${minutes} minute${minutes === 1 ? "" : "s"}`;
    return `Too many demos were started from this address. Try again in ${when}.`;
  }
  if (error.status === 404) return "The demo isn’t available on this server any more.";
  // 503: "The demo is full right now…" from the server.
  return errorMessage(error, "Couldn’t start the demo.");
}

/** "Try the demo" on the sign-in page of a demo server: a temporary guest account, signed in at once. */
export function DemoEntry() {
  const { applySession } = useAuth();
  const info = useQuery({ queryKey: DEMO_INFO_KEY, queryFn: authApi.demo, staleTime: 60_000, retry: false });
  const [secondsLeft, startCountdown] = useRetryCountdown();
  const start = useMutation({
    mutationFn: authApi.startDemo,
    // The gate takes the new guest to ?next= (or Home) as soon as the session is stored.
    onSuccess: (session) => applySession(session),
    onError: (error) => {
      if (isApiError(error) && error.status === 429) startCountdown(error.retryAfterSeconds ?? 60);
    },
  });
  if (!info.data?.enabled) return null;
  const hours = info.data.guest_hours;
  const locked = secondsLeft > 0;
  return (
    <section className="mb-5 grid gap-3" aria-label="Demo" data-testid="demo-entry">
      {start.isError && <FormAlert>{demoStartError(start.error)}</FormAlert>}
      <Button size="lg" className="w-full" onClick={() => start.mutate()} disabled={start.isPending || locked} data-testid="demo-start">
        <FlaskConical aria-hidden />
        {start.isPending ? "Starting the demo…" : locked ? `Try again in ${secondsLeft < 60 ? `${secondsLeft}s` : `${Math.ceil(secondsLeft / 60)} min`}` : "Try the demo"}
      </Button>
      {hours !== null && (
        <p className="text-center text-xs text-muted-foreground text-pretty" data-testid="demo-hours">
          A temporary account for {hours} hour{hours === 1 ? "" : "s"}; everything you create is removed afterwards.
        </p>
      )}
      <div className="flex items-center gap-3 text-xs text-muted-foreground" aria-hidden>
        <span className="h-px flex-1 bg-border" />
        or sign in
        <span className="h-px flex-1 bg-border" />
      </div>
    </section>
  );
}

/** `/login?demo=ended`: after "End demo" or when the guest's time is up. */
export function DemoEndedNote() {
  if (useSearchParams().get("demo") !== "ended") return null;
  return (
    <p className="mb-4 rounded-lg border bg-muted/40 px-3 py-2.5 text-sm text-pretty" role="status" data-testid="demo-ended">
      <span className="font-medium">Your demo has ended.</span> The temporary account and everything in it were removed.
    </p>
  );
}

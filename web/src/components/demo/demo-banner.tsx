"use client";

import { FlaskConical, ListMusic } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import type { DemoFeatures } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/auth-provider";
import { DEMO_ENDED_PATH, DEMO_REASON, demoEndTime, demoTimeLeft, guestDemo } from "@/lib/auth/demo";

/** The current time, updated every minute on the minute (and right away when the tab comes back). */
function useMinuteClock(): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    let timer = 0;
    const tick = () => {
      setNow(Date.now());
      timer = window.setTimeout(tick, 60_000 - (Date.now() % 60_000) + 50);
    };
    timer = window.setTimeout(tick, 60_000 - (Date.now() % 60_000) + 50);
    const onVisible = () => document.visibilityState === "visible" && setNow(Date.now());
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, []);
  return now;
}

/** What a guest can't do, as the server describes it. */
function RestrictedList({ restricted }: { restricted: DemoFeatures["restricted"] }) {
  const items = Object.entries(restricted ?? {});
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button type="button" className="rounded-sm font-medium underline underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-ring" data-testid="demo-restricted-trigger">
          {DEMO_REASON}
        </button>
      </PopoverTrigger>
      <PopoverContent align="center" className="w-80 max-w-[calc(100vw-2rem)]" data-testid="demo-restricted-list">
        <p className="font-medium">{DEMO_REASON}</p>
        {items.length === 0 ? (
          <p className="text-muted-foreground">Everything is available.</p>
        ) : (
          <ul className="grid list-disc gap-1.5 pl-4 text-muted-foreground">
            {items.map(([feature, description]) => (
              <li key={feature} data-feature={feature}>
                {description}
              </li>
            ))}
          </ul>
        )}
        <p className="text-xs text-muted-foreground">These stay visible in the app, switched off.</p>
      </PopoverContent>
    </Popover>
  );
}

/**
 * A slim banner for demo guests: when the temporary account (and everything in it) is removed, what isn't
 * available, and "End demo". When the time is up, it returns to the sign-in page with a short note.
 */
export function DemoBanner() {
  const { features, signOut } = useAuth();
  const demo = guestDemo(features);
  const now = useMinuteClock();
  const [confirming, setConfirming] = useState(false);
  const expiresAt = demo?.expires_at ?? null;

  // Leave gracefully the moment the guest expires (the server removes it within ten minutes; its session is over).
  useEffect(() => {
    if (!expiresAt) return;
    const ms = Date.parse(expiresAt) - Date.now();
    if (!Number.isFinite(ms)) return;
    const timer = window.setTimeout(() => void signOut(DEMO_ENDED_PATH), Math.max(0, Math.min(ms, 2_147_000_000)));
    return () => window.clearTimeout(timer);
  }, [expiresAt, signOut]);

  if (!demo) return <DemoPlaylistProblem />;
  const left = demoTimeLeft(expiresAt, now);
  return (
    <div
      className="flex flex-wrap items-center justify-center gap-x-3 gap-y-1 border-b bg-brand/10 px-4 py-1.5 text-center text-sm"
      role="region"
      aria-label="Sonara demo"
      data-testid="demo-banner"
    >
      <FlaskConical className="size-4 shrink-0 text-brand-text" aria-hidden />
      <span data-testid="demo-banner-text">
        You’re exploring the Sonara demo.
        {expiresAt && (
          <>
            {" "}
            Your account and everything you create are removed at {demoEndTime(expiresAt, now)}
            {left ? ` (in ${left})` : ""}.
          </>
        )}
      </span>
      {demo.playlist && (
        <Link
          href={`/playlists/${demo.playlist.id}`}
          className="inline-flex items-center gap-1 rounded-sm font-medium underline underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-ring"
          data-testid="demo-playlist-link"
        >
          <ListMusic className="size-3.5" aria-hidden />
          Start with {demo.playlist.name || "the demo playlist"}
        </Link>
      )}
      <RestrictedList restricted={demo.restricted} />
      <Button size="xs" variant="outline" onClick={() => setConfirming(true)} data-testid="demo-end">
        End demo
      </Button>
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title="End the demo?"
        description="Your temporary account and everything you created are removed right away."
        confirmLabel="End demo"
        destructive
        onConfirm={() => signOut(DEMO_ENDED_PATH)}
      />
    </div>
  );
}

/** For administrators of a demo server: why the demo playlist (SONARA_DEMO_PLAYLIST) isn't set up yet. */
function DemoPlaylistProblem() {
  const { features } = useAuth();
  const status = features?.demo?.playlist_status;
  if (!status || (status.state !== "error" && status.state !== "waiting") || !status.message) return null;
  return (
    <div
      className="flex flex-wrap items-center justify-center gap-x-2 border-b bg-warning/10 px-4 py-1.5 text-center text-sm"
      role="status"
      data-testid="demo-playlist-problem"
    >
      <ListMusic className="size-4 shrink-0" aria-hidden />
      <span>Demo playlist: {status.message} Sonara tries again every ten minutes.</span>
    </div>
  );
}

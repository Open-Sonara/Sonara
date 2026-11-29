"use client";

import { useRouter } from "next/navigation";
import { useEffect, type ReactNode } from "react";
import { ServerUnavailable } from "@/components/layout/server-unavailable";
import { OfflineBoot } from "@/components/offline/offline-boot";
import { isApiError } from "@/lib/api/errors";
import { decideGate, type GateArea } from "@/lib/auth/gate";
import { takeSignOutDestination, useAuth, useSetupStatusQuery } from "@/lib/auth/auth-provider";

interface GateProps {
  area: GateArea;
  children: ReactNode;
  /** Shown while loading or redirecting. */
  fallback: ReactNode;
}

/**
 * Routes between /setup, /login and the app based on `GET /setup/status` and
 * `GET /auth/me`. Children render only when the decision is "allow".
 *
 * The user comes from the auth context (not a second query observer) so the
 * gate and everything it renders always agree on who is signed in.
 */
export function Gate({ area, children, fallback }: GateProps) {
  const router = useRouter();
  const setup = useSetupStatusQuery();
  const { user, meError, refetchMe } = useAuth();

  const decision = decideGate(area, { setup: setup.data, user });

  useEffect(() => {
    if (decision.status !== "redirect") return;
    const location = window.location.pathname + window.location.search;
    const next = new URLSearchParams(window.location.search).get("next");
    const resolved = decideGate(area, { setup: setup.data, user, location, next });
    if (resolved.status !== "redirect") return;
    // Signed out on purpose to a particular page (the demo's "ended" note): go there, not to the plain sign-in page.
    const asked = area === "app" && user === null ? takeSignOutDestination() : null;
    router.replace(asked ?? resolved.to);
  }, [area, decision.status, router, setup.data, user]);

  const error = (!setup.data && setup.error) || (user === undefined && meError);
  if (error) {
    const retry = () => {
      void setup.refetch();
      refetchMe();
    };
    const unavailable = <ServerUnavailable error={error} onRetry={retry} />;
    // No connection at all: music saved on this device can still play.
    if (area === "app" && isApiError(error) && error.status === 0) return <OfflineBoot fallback={unavailable} onRetry={retry} />;
    return unavailable;
  }

  if (decision.status !== "allow") return <>{fallback}</>;
  return <>{children}</>;
}

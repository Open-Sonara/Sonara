"use client";

import { useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, type ReactNode } from "react";
import { toast } from "sonner";
import { authApi, setupApi } from "@/lib/api/endpoints";
import { clearCsrfToken, setCsrfToken } from "@/lib/api/csrf";
import { setUnauthorizedHandler } from "@/lib/api/client";
import { isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { MeResponse, Preferences, SessionResponse, SetupStatus, User } from "@/lib/api/types";
import { useTheme } from "@/components/layout/theme-provider";
import { leaveReporting } from "@/lib/player/play-reporting";
import { usePlayerStore } from "@/stores/player-store";
import { DEMO_ENDED_PATH, guestDemo } from "./demo";
import { loginPathFor } from "./gate";

/** Queries that do not belong to a signed-in user and survive sign-out. */
const PUBLIC_QUERY_ROOTS = new Set(["setup", "system"]);

function clearUserQueries(queryClient: QueryClient) {
  queryClient.removeQueries({
    predicate: (query) => {
      const [root, sub] = query.queryKey as [string, string?];
      if (root === "auth" && sub === "me") return false;
      if (root === "system" && sub === "status") return true;
      return !PUBLIC_QUERY_ROOTS.has(root);
    },
  });
}

/** Phase 43: what Insights kept of a person's numbers for reading without a connection goes with their session. */
async function forgetInsights(): Promise<void> {
  if (typeof indexedDB === "undefined") return;
  await import("@/lib/insights/w1/offline").then((m) => m.forgetAnswers({ signedOut: true })).catch(() => undefined);
}

export function useMeQuery() {
  return useQuery({
    queryKey: queryKeys.me,
    queryFn: async (): Promise<MeResponse | null> => {
      try {
        return await authApi.me();
      } catch (error) {
        if (isApiError(error) && error.status === 401) {
          clearCsrfToken();
          return null;
        }
        throw error;
      }
    },
    staleTime: 5 * 60_000,
  });
}

export function useSetupStatusQuery() {
  return useQuery({
    queryKey: queryKeys.setupStatus,
    queryFn: () => setupApi.status(),
    staleTime: (query) => ((query.state.data as SetupStatus | undefined)?.completed ? 5 * 60_000 : 0),
  });
}

interface AuthContextValue {
  /** `undefined` while loading, `null` when signed out. */
  user: User | null | undefined;
  preferences: Preferences | null;
  /** Stores a session returned by login, register, setup-admin or refresh. */
  applySession: (session: SessionResponse | MeResponse) => void;
  /** Replaces cached preferences (after PUT /me/preferences). */
  applyPreferences: (preferences: Preferences) => void;
  /** Replaces the cached user (after PATCH /me). */
  applyUser: (user: User) => void;
  /** Signs out and goes to the sign-in page (or `to`, e.g. the demo-ended note). */
  signOut: (to?: string) => Promise<void>;
  /** Server-wide switches from GET /auth/me (null until known). */
  features: NonNullable<MeResponse["features"]> | null;
  /** Error from GET /auth/me other than 401 (e.g. API unreachable). */
  meError: unknown;
  refetchMe: () => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

/** Where a sign-out in progress goes (`signOut(to)`), for the gate's own redirect; read once. */
let signOutDestination: string | null = null;
export function takeSignOutDestination(): string | null {
  const to = signOutDestination;
  signOutDestination = null;
  return to;
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const router = useRouter();
  const me = useMeQuery();
  const { setTheme, setAccent } = useTheme();
  const notifiedAt = useRef(0);

  // Global handler for sessions that expire or are revoked mid-use.
  useEffect(() => {
    return setUnauthorizedHandler(() => {
      const previous = queryClient.getQueryData<MeResponse | null>(queryKeys.me);
      const hadUser = Boolean(previous);
      // A demo guest's session ends with the guest: there's no account to sign back into.
      const wasGuest = Boolean(guestDemo(previous?.features));
      clearCsrfToken();
      queryClient.setQueryData(queryKeys.me, null);
      if (hadUser && !wasGuest && Date.now() - notifiedAt.current > 5000) {
        notifiedAt.current = Date.now();
        toast.info("Your session has ended. Please sign in again.");
      }
      const { pathname, search } = window.location;
      // The wizard shows its own sign-in form; the auth pages are already there.
      if (["/setup", "/login", "/register"].some((p) => pathname === p || pathname.startsWith(`${p}/`))) return;
      router.replace(wasGuest ? DEMO_ENDED_PATH : loginPathFor(pathname + search));
    });
  }, [queryClient, router]);

  // Nobody is signed in (any more), however that came about.
  const signedOut = me.data === null;
  useEffect(() => {
    if (signedOut) void forgetInsights();
  }, [signedOut]);

  // Server-side preferences are the source of truth for theme and accent.
  const prefs = me.data?.preferences;
  useEffect(() => {
    if (!prefs) return;
    setTheme(prefs.theme);
    setAccent(prefs.accent_color);
  }, [prefs, setTheme, setAccent]);

  const applySession = useCallback(
    (session: SessionResponse | MeResponse) => {
      const previous = queryClient.getQueryData<MeResponse | null>(queryKeys.me);
      const sameUser = previous?.user.id === session.user.id;
      if (!sameUser) clearUserQueries(queryClient);
      setCsrfToken(session.csrf_token);
      // Session responses carry `features` (a demo guest's banner and restrictions need them). From an older server
      // without them: keep the known ones for the same user, and otherwise ask GET /auth/me.
      const features = session.features ?? (sameUser ? previous?.features : undefined);
      const data: MeResponse = {
        user: session.user,
        preferences: session.preferences,
        csrf_token: session.csrf_token,
        session: session.session,
        ...(features ? { features } : {}),
      };
      queryClient.setQueryData(queryKeys.me, data);
      if (!features) void queryClient.invalidateQueries({ queryKey: queryKeys.me, exact: true });
    },
    [queryClient],
  );

  const applyPreferences = useCallback(
    (preferences: Preferences) => {
      queryClient.setQueryData<MeResponse | null>(queryKeys.me, (old) => (old ? { ...old, preferences } : old));
    },
    [queryClient],
  );

  const applyUser = useCallback(
    (user: User) => {
      queryClient.setQueryData<MeResponse | null>(queryKeys.me, (old) => (old ? { ...old, user } : old));
    },
    [queryClient],
  );

  const signOut = useCallback(
    async (to?: string) => {
      // Phase 43: the play under way is reported while the session still works; none stays here for the next person.
      // The queue goes only afterwards: emptied now, it would be emptied on the server too.
      usePlayerStore.getState().pause();
      await leaveReporting().catch(() => undefined);
      try {
        await authApi.logout();
      } catch {
        // The session may already be gone; signing out locally is still correct.
      }
      clearCsrfToken();
      usePlayerStore.getState().reset();
      // Offline music and the device's record of who it belongs to go with the session.
      if (typeof indexedDB !== "undefined") await import("@/lib/offline/offline").then((m) => m.clearOffline()).catch(() => undefined);
      await forgetInsights();
      await queryClient.cancelQueries();
      // The app's gate reacts to the signed-out user by sending this page to the sign-in page; it goes where the
      // sign-out asked instead (the demo's "ended" note), whichever navigation runs first.
      signOutDestination = to ?? null;
      queryClient.setQueryData(queryKeys.me, null);
      clearUserQueries(queryClient);
      router.replace(to ?? "/login");
    },
    [queryClient, router],
  );

  const { refetch: refetchMeQuery } = me;
  const refetchMe = useCallback(() => {
    void refetchMeQuery();
  }, [refetchMeQuery]);

  // The single source of the signed-in user for the whole tree (the gate
  // included), so every consumer sees the same value in the same render.
  const value = useMemo<AuthContextValue>(
    () => ({
      user: me.data === undefined ? undefined : (me.data?.user ?? null),
      preferences: me.data?.preferences ?? null,
      applySession,
      applyPreferences,
      applyUser,
      signOut,
      features: me.data?.features ?? null,
      meError: me.error,
      refetchMe,
    }),
    [me.data, me.error, applySession, applyPreferences, applyUser, signOut, refetchMe],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext);
  if (!context) throw new Error("useAuth must be used inside AuthProvider");
  return context;
}

/** The signed-in user; only call inside the gated app. */
export function useCurrentUser(): User {
  const { user } = useAuth();
  if (!user) throw new Error("useCurrentUser called without a signed-in user");
  return user;
}

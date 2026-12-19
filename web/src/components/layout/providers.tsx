"use client";

import { MutationCache, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { usePathname } from "next/navigation";
import { useState, type ReactNode } from "react";
import { Toaster } from "@/components/ui/sonner";
import { TooltipProvider } from "@/components/ui/tooltip";
import { AudioEngine } from "@/components/player/audio-engine";
import { isApiError } from "@/lib/api/errors";
import { announceDemoRestricted } from "@/lib/auth/demo-toast";
import { AuthProvider } from "@/lib/auth/auth-provider";
import { MaintenanceListener } from "./maintenance";
import { ServiceWorkerManager } from "./pwa";
import { ThemeProvider } from "./theme-provider";

function createQueryClient() {
  return new QueryClient({
    // Demo guests: a refused feature (403 demo_restricted) says so in a toast, unless the mutation shows its own errors.
    mutationCache: new MutationCache({
      onError: (error, _variables, _context, mutation) => announceDemoRestricted(error, Boolean(mutation.options.onError)),
    }),
    defaultOptions: {
      queries: {
        staleTime: 30_000,
        refetchOnWindowFocus: true,
        retry: (failureCount, error) => {
          // Client errors (4xx) are answers, not glitches.
          if (isApiError(error) && error.status >= 400 && error.status < 500) return false;
          return failureCount < 2;
        },
      },
      mutations: { retry: false },
    },
  });
}

/**
 * The pages for people without an account: guests of a Blend (Phase 42) and what somebody shares from Insights (Phase 43). No
 * sign-in, no maintenance screen, no service worker, no player. They're only reached and left by loading a page, so the
 * player never goes away under anyone.
 */
const GUEST_PAGES: readonly (string | null)[] = ["/blend-guest", "/shared"];

export function Providers({ children }: { children: ReactNode }) {
  const [queryClient] = useState(createQueryClient);
  const guest = GUEST_PAGES.includes(usePathname());
  return (
    <QueryClientProvider client={queryClient}>
      <ThemeProvider>
        <TooltipProvider delayDuration={250}>
          {guest ? (
            children
          ) : (
            <AuthProvider>
              <MaintenanceListener />
              <ServiceWorkerManager />
              {children}
              {/* The single persistent playback engine: lives above every route. */}
              <AudioEngine />
            </AuthProvider>
          )}
          <Toaster position="top-right" closeButton />
        </TooltipProvider>
      </ThemeProvider>
    </QueryClientProvider>
  );
}

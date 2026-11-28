"use client";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { Toaster } from "@/components/ui/sonner";
import { TooltipProvider } from "@/components/ui/tooltip";
import { AudioEngine } from "@/components/player/audio-engine";
import { isApiError } from "@/lib/api/errors";
import { AuthProvider } from "@/lib/auth/auth-provider";
import { MaintenanceListener } from "./maintenance";
import { ServiceWorkerManager } from "./pwa";
import { ThemeProvider } from "./theme-provider";

function createQueryClient() {
  return new QueryClient({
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

export function Providers({ children }: { children: ReactNode }) {
  const [queryClient] = useState(createQueryClient);
  return (
    <QueryClientProvider client={queryClient}>
      <ThemeProvider>
        <TooltipProvider delayDuration={250}>
          <AuthProvider>
            <MaintenanceListener />
            <ServiceWorkerManager />
            {children}
            {/* The single persistent playback engine: lives above every route. */}
            <AudioEngine />
            <Toaster position="top-right" closeButton />
          </AuthProvider>
        </TooltipProvider>
      </ThemeProvider>
    </QueryClientProvider>
  );
}

"use client";

import { useQuery } from "@tanstack/react-query";
import { compilationsApi } from "@/lib/api/endpoints";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";

export const COMPILATION_OPTIONS_KEY = ["compilations", "options"] as const;

/** What the importer can do on this server: on or off, the default way to make tracks, FFmpeg, tracklist modules. */
export function useCompilationOptions() {
  const canImport = hasPermission(useCurrentUser(), "imports.create");
  return useQuery({ queryKey: COMPILATION_OPTIONS_KEY, queryFn: compilationsApi.options, enabled: canImport, staleTime: 60_000 });
}

export const IMPORTER_OFF = "Compilation imports are turned off in the server settings.";

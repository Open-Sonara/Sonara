"use client";

import { useQuery } from "@tanstack/react-query";
import { modulesApi } from "@/lib/api/endpoints";
import type { ModuleExtensions } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/auth-provider";

export const EXTENSIONS_KEY = ["modules", "extensions"] as const;

/** Extensions of the enabled modules that you may see (empty when there are none). */
export function useModuleExtensions() {
  const { user } = useAuth();
  return useQuery({ queryKey: EXTENSIONS_KEY, queryFn: modulesApi.extensions, enabled: Boolean(user), staleTime: 60_000, retry: false });
}

type Group = Exclude<keyof ModuleExtensions, "module">;
export type ExtensionOf<G extends Group> = ModuleExtensions[G][number];

/** One extension group across modules, each item with its module. */
export function useModuleItems<G extends Group>(group: G): { module: ModuleExtensions["module"]; item: ExtensionOf<G> }[] {
  const extensions = useModuleExtensions();
  return (extensions.data?.items ?? []).flatMap((e) => ((e[group] ?? []) as ExtensionOf<G>[]).map((item) => ({ module: e.module, item })));
}

"use client";

import { useQuery } from "@tanstack/react-query";
import { modulesApi } from "@/lib/api/endpoints";
import type { ModuleExtensions } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";

export const EXTENSIONS_KEY = ["modules", "extensions"] as const;

/**
 * Extensions of the enabled modules that you may see (empty when there are none). Refreshed every few hours too:
 * custom components' addresses carry a token that changes daily.
 */
export function useModuleExtensions() {
  const { user } = useAuth();
  return useQuery({ queryKey: EXTENSIONS_KEY, queryFn: modulesApi.extensions, enabled: Boolean(user), staleTime: 60_000, refetchInterval: 3 * 60 * 60_000, retry: false });
}

type Group = Exclude<keyof ModuleExtensions, "module">;
export type ExtensionOf<G extends Group> = NonNullable<ModuleExtensions[G]>[number];

/** One extension group across modules, each item with its module. */
export function useModuleItems<G extends Group>(group: G): { module: ModuleExtensions["module"]; item: ExtensionOf<G> }[] {
  const extensions = useModuleExtensions();
  return (extensions.data?.items ?? []).flatMap((e) => ((e[group] ?? []) as ExtensionOf<G>[]).map((item) => ({ module: e.module, item })));
}

/**
 * Module ids → names for labelling (recognition candidates from `module:<id>`): from the modules list for
 * administrators, and from the extensions of enabled modules for everyone else.
 */
export function useModuleNames(): Record<string, string> {
  const { user } = useAuth();
  const admin = hasPermission(user, "system.manage");
  const extensions = useModuleExtensions();
  // The same query (and cache) as Settings → Modules.
  const modules = useQuery({ queryKey: ["modules", "admin"], queryFn: modulesApi.list, enabled: admin, staleTime: 60_000, retry: false });
  const names: Record<string, string> = {};
  for (const e of extensions.data?.items ?? []) names[e.module.id] = e.module.name;
  for (const m of modules.data?.items ?? []) names[m.id] = m.name;
  return names;
}

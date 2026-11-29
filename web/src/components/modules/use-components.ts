"use client";

import { useMemo } from "react";
import type { ComponentTarget, ModuleComponent, ModuleExtensions } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/auth-provider";
import { parseComponentRef, readAppearancePrefs } from "@/lib/theme/components";
import { useModuleExtensions } from "./use-extensions";

/** A custom component that can be shown here: its module and the component (with its sandboxed `url`). */
export interface ComponentEntry {
  module: ModuleExtensions["module"];
  component: ModuleComponent & { url: string };
}

/** Whether "Custom components from modules" is on for you (Settings → Appearance; on unless switched off). */
export function useCustomComponentsEnabled(): boolean {
  const { preferences } = useAuth();
  return readAppearancePrefs(preferences?.preferences).customComponents;
}

/**
 * Every custom component of the enabled modules you may see (only listed when the module has `ui:custom_code` and
 * its files are here), optionally of one target. Empty when custom components are switched off.
 */
export function useComponents(target?: ComponentTarget): ComponentEntry[] {
  const extensions = useModuleExtensions();
  const enabled = useCustomComponentsEnabled();
  const items = extensions.data?.items;
  return useMemo(() => {
    if (!enabled) return [];
    const out: ComponentEntry[] = [];
    for (const e of items ?? [])
      for (const c of e.components ?? []) if (c.url && (!target || c.target === target)) out.push({ module: e.module, component: c as ComponentEntry["component"] });
    return out;
  }, [items, enabled, target]);
}

/**
 * The component a theme or a person names ("<module id>:<component id>"), when it's here, of that target and custom
 * components are on. Null otherwise: the caller falls back to the built-in look, silently.
 */
export function useComponentRef(ref: string | null | undefined, target: Exclude<ComponentTarget, "embed">): ComponentEntry | null {
  const all = useComponents(target);
  return useMemo(() => {
    const parsed = parseComponentRef(ref);
    if (!parsed) return null;
    return all.find((e) => e.module.id === parsed.moduleId && e.component.id === parsed.componentId) ?? null;
  }, [all, ref]);
}

/** One of a module's `embed` components (a page, card, panel or slot that names it), or null. */
export function useEmbedComponent(moduleId: string, componentId: string | null | undefined): ComponentEntry | null {
  const all = useComponents("embed");
  return useMemo(() => (componentId ? (all.find((e) => e.module.id === moduleId && e.component.id === componentId) ?? null) : null), [all, moduleId, componentId]);
}

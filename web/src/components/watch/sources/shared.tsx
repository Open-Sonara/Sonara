"use client";

/**
 * Sonara Watch (Phase 37), WS: pieces the target pages share: a section heading, the check for `collections.use`, a
 * group of checkboxes, and the target kinds with their availability and caps.
 */
import { useQuery } from "@tanstack/react-query";
import { KeyRound } from "lucide-react";
import { useId, type ReactNode } from "react";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import { EmptyState } from "@/components/ui/states";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { sourcesApi, sourcesKeys, type TargetKindInfo } from "@/lib/watch/sources";
import type { TargetKind } from "@/lib/watch/types";

export function SourcesIntro({ title, description, extra }: { title: string; description: string; extra?: ReactNode }) {
  return (
    <div className="flex flex-wrap items-end justify-between gap-3">
      <div className="grid max-w-2xl gap-1">
        <h2 className="text-lg font-semibold tracking-tight">{title}</h2>
        <p className="text-sm text-pretty text-muted-foreground">{description}</p>
      </div>
      {extra}
    </div>
  );
}

/** Monitoring needs `collections.use` (the API refuses without it); pages say so instead of failing. */
export function useCanMonitor(): boolean {
  return hasPermission(useCurrentUser(), "collections.use");
}

export function MonitoringNeeded() {
  return (
    <EmptyState
      icon={KeyRound}
      title="Monitoring isn’t available for your account"
      description="Watching labels, compositions, credits, searches and feeds needs the “Use collections” permission (collections.use). Ask an administrator to add it to your role."
      className="mt-2"
    />
  );
}

export interface Choice<T extends string> {
  value: T;
  label: string;
}

/** Checkboxes for a set of values (a fieldset with a legend). */
export function ChoiceGroup<T extends string>({ legend, hint, choices, value, onChange, testId }: { legend: string; hint?: string; choices: readonly Choice<T>[]; value: readonly T[]; onChange: (value: T[]) => void; testId?: string }) {
  const id = useId();
  return (
    <fieldset className="grid gap-2" data-testid={testId} aria-describedby={hint ? `${id}-hint` : undefined}>
      <legend className="mb-1 text-sm font-medium">{legend}</legend>
      <div className="grid grid-cols-2 gap-x-4 gap-y-2 sm:grid-cols-3">
        {choices.map((c) => {
          const checked = value.includes(c.value);
          return (
            <div key={c.value} className="flex items-center gap-2">
              <Checkbox
                id={`${id}-${c.value}`}
                checked={checked}
                onCheckedChange={(on) => onChange(on === true ? [...value, c.value] : value.filter((v) => v !== c.value))}
              />
              <Label htmlFor={`${id}-${c.value}`} className="text-sm font-normal">
                {c.label}
              </Label>
            </div>
          );
        })}
      </div>
      {hint && (
        <p id={`${id}-hint`} className="text-[0.8rem] text-muted-foreground">
          {hint}
        </p>
      )}
    </fieldset>
  );
}

/** The target kinds, their availability and the person's caps (`GET /watch/target-kinds`). */
export function useTargetKinds(enabled = true) {
  return useQuery({ queryKey: sourcesKeys.kinds, queryFn: sourcesApi.kinds, enabled, staleTime: 30_000 });
}

export function kindInfo(items: readonly TargetKindInfo[] | undefined, kind: TargetKind): TargetKindInfo | undefined {
  return items?.find((k) => k.kind === kind && !k.module_type);
}

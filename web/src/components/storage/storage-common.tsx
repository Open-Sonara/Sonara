"use client";

import { useQuery } from "@tanstack/react-query";
import { ChevronLeft, Loader2 } from "lucide-react";
import Link from "next/link";
import { useId, type ReactNode } from "react";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { ToneBadge } from "@/components/ui/tone-badge";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { storageApi, storageKeys } from "@/lib/storage/api";
import { JOB_STATE_LABELS, isBusyState, jobStateTone } from "@/lib/storage/jobs";
import { TIER_LABELS } from "@/lib/storage/rules";
import type { JobState, StorageLocation, StorageTier } from "@/lib/storage/types";
import { cn } from "@/lib/utils";

export function useCanManageStorage(): boolean {
  return hasPermission(useCurrentUser(), "storage.manage");
}

/** Every storage location (shared with the other storage pages through the query cache). */
export function useStorageLocations(enabled = true) {
  return useQuery({ queryKey: storageKeys.locations, queryFn: () => storageApi.locations(), enabled, staleTime: 30_000 });
}

/** Enabled locations that can be written to: where jobs and rules can send things. */
export function writableLocations(locations: StorageLocation[] | undefined): StorageLocation[] {
  return (locations ?? []).filter((l) => l.enabled && l.mode === "read_write").sort((a, b) => a.priority - b.priority || a.name.localeCompare(b.name));
}

const KIND_LABELS: Record<string, string> = { local: "This server", s3: "S3", module: "Module" };

/** "Archive · Cold · S3": a location as a choice. */
export function locationLabel(location: Pick<StorageLocation, "name" | "tier" | "provider">): string {
  return `${location.name} · ${TIER_LABELS[location.tier] ?? location.tier} · ${KIND_LABELS[location.provider.kind] ?? location.provider.kind}`;
}

export function TierBadge({ tier, className }: { tier: StorageTier | string; className?: string }) {
  return (
    <span className={cn("inline-flex shrink-0 items-center rounded-full border px-2 py-px text-xs font-medium text-muted-foreground", className)}>
      {TIER_LABELS[tier as StorageTier] ?? tier}
    </span>
  );
}

export function JobStateBadge({ state }: { state: JobState }) {
  return (
    <ToneBadge tone={jobStateTone(state)} className="gap-1.5">
      {isBusyState(state) && <Loader2 className="size-3 animate-spin motion-reduce:animate-none" aria-hidden />}
      <span data-testid="job-state">{JOB_STATE_LABELS[state] ?? state}</span>
    </ToneBadge>
  );
}

/** "‹ Storage": the way back to the storage overview from its sub-pages. */
export function BackToStorage({ href = "/settings/storage", label = "Storage" }: { href?: string; label?: string }) {
  return (
    <Link
      href={href}
      className="inline-flex items-center gap-1 justify-self-start rounded-md text-sm text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
    >
      <ChevronLeft className="size-4" aria-hidden />
      {label}
    </Link>
  );
}

export interface Choice<T extends string> {
  value: T;
  label: string;
  description?: ReactNode;
  disabled?: boolean;
}

/** Radio cards: a label and a sentence for each choice. */
export function ChoiceCards<T extends string>({
  value,
  onChange,
  choices,
  label,
  columns = 1,
}: {
  value: T;
  onChange: (value: T) => void;
  choices: Choice<T>[];
  label: string;
  columns?: 1 | 2 | 3;
}) {
  const id = useId();
  return (
    <RadioGroup
      value={value}
      onValueChange={(v) => onChange(v as T)}
      aria-label={label}
      className={cn("grid gap-2", columns === 2 && "sm:grid-cols-2", columns === 3 && "sm:grid-cols-3")}
    >
      {choices.map((c) => (
        <Label
          key={c.value}
          htmlFor={`${id}-${c.value}`}
          className={cn(
            "flex items-start gap-3 rounded-xl border p-3 font-normal has-[[data-state=checked]]:border-brand",
            c.disabled ? "opacity-60" : "cursor-pointer",
          )}
        >
          <RadioGroupItem id={`${id}-${c.value}`} value={c.value} disabled={c.disabled} className="mt-0.5" />
          <span className="grid gap-0.5">
            <span className="text-sm font-medium">{c.label}</span>
            {c.description && <span className="text-xs text-muted-foreground">{c.description}</span>}
          </span>
        </Label>
      ))}
    </RadioGroup>
  );
}

/** The strong warning next to "Delete the source after copying". */
export function DeleteSourceWarning() {
  return (
    <p className="rounded-lg border border-destructive/40 bg-destructive/5 p-3 text-xs" role="note">
      <strong className="font-semibold">The old copy is deleted for good.</strong> Each file’s source is removed only after its new copy is verified, and never on a read-only
      location. Without it, a later rollback can’t bring the file back to where it was. Keep backups of anything you can’t replace.
    </p>
  );
}

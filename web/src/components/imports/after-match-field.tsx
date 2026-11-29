"use client";

import Link from "next/link";
import { useEffect, useId } from "react";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import type { ImportAfterMatch } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { useDemoRestriction } from "@/lib/auth/use-demo";
import { afterMatchChoices, validAfterMatch } from "@/lib/imports/after-match";
import { cn } from "@/lib/utils";

/** Asks what a one-time import should do with the tracks you don't have yet: nothing, look for them, or download them. */
export function AfterMatchField({ value, onChange, youtube = false }: { value: ImportAfterMatch; onChange: (value: ImportAfterMatch) => void; youtube?: boolean }) {
  const { user } = useAuth();
  const demoReason = useDemoRestriction("acquisition");
  const canDownload = hasPermission(user, "acquisition.request");
  const canAuthorize = hasPermission(user, "acquisition.manage");
  const choices = afterMatchChoices({ canDownload, demoReason, youtube });
  const id = useId();
  const valid = validAfterMatch(value, choices);
  useEffect(() => {
    if (valid !== value) onChange(valid);
  }, [valid, value, onChange]);

  return (
    <fieldset className="grid gap-2" data-testid="after-match">
      <legend className="pb-1 text-sm font-medium">{youtube ? "Videos you don’t have yet" : "Tracks you don’t have yet"}</legend>
      <RadioGroup value={valid} onValueChange={(v) => onChange(v as ImportAfterMatch)} className="grid gap-2" aria-label={youtube ? "Videos you don’t have yet" : "Tracks you don’t have yet"}>
        {choices.map((c) => (
          <Label
            key={c.value}
            htmlFor={`${id}-${c.value}`}
            className={cn(
              "flex items-start gap-3 rounded-xl border p-3 font-normal has-[[data-state=checked]]:border-brand has-[[data-state=checked]]:bg-brand/5",
              c.unavailable ? "cursor-not-allowed opacity-60" : "cursor-pointer",
            )}
          >
            <RadioGroupItem id={`${id}-${c.value}`} value={c.value} disabled={Boolean(c.unavailable)} className="mt-0.5" aria-describedby={`${id}-${c.value}-desc`} />
            <span className="grid gap-0.5">
              <span className="text-sm font-medium">{c.label}</span>
              <span id={`${id}-${c.value}-desc`} className="text-xs text-muted-foreground">
                {c.unavailable ?? c.description}
              </span>
            </span>
          </Label>
        ))}
      </RadioGroup>
      {valid === "download" && (
        <p className="text-xs text-muted-foreground">
          Downloads only come from sources an administrator has authorized; the rest are listed on the import.{" "}
          {canAuthorize && (
            <Link href="/settings/acquisition" className="font-medium underline underline-offset-4">
              Authorized sources
            </Link>
          )}
        </p>
      )}
    </fieldset>
  );
}

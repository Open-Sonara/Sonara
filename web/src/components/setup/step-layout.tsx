"use client";

import { ArrowLeft } from "lucide-react";
import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";

export function StepHeader({ title, description }: { title: string; description: ReactNode }) {
  return (
    <header className="grid gap-1.5">
      <h1 className="text-xl font-semibold tracking-tight text-balance sm:text-2xl" data-step-heading tabIndex={-1}>
        {title}
      </h1>
      <p className="text-sm text-muted-foreground text-pretty">{description}</p>
    </header>
  );
}

export function StepFooter({
  onBack,
  backDisabled,
  primaryLabel,
  busy,
  busyLabel = "Saving…",
  primaryType = "submit",
  onPrimary,
  form,
  primaryDisabled,
  extra,
}: {
  onBack?: () => void;
  backDisabled?: boolean;
  primaryLabel: string;
  busy?: boolean;
  busyLabel?: string;
  primaryType?: "submit" | "button";
  onPrimary?: () => void;
  form?: string;
  primaryDisabled?: boolean;
  extra?: ReactNode;
}) {
  return (
    <footer className="flex flex-col-reverse gap-3 border-t pt-5 sm:flex-row sm:items-center sm:justify-between">
      {onBack ? (
        <Button type="button" variant="ghost" onClick={onBack} disabled={backDisabled || busy}>
          <ArrowLeft aria-hidden /> Back
        </Button>
      ) : (
        <span />
      )}
      <div className="flex flex-col-reverse gap-2 sm:flex-row sm:items-center">
        {extra}
        <Button type={primaryType} form={form} size="lg" onClick={onPrimary} disabled={busy || primaryDisabled} className="min-w-36">
          {busy ? busyLabel : primaryLabel}
        </Button>
      </div>
    </footer>
  );
}

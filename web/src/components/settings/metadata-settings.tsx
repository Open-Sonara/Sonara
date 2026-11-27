"use client";

import { ArrowDown, ArrowUp, Lock } from "lucide-react";
import { useCallback } from "react";
import { toast } from "sonner";
import Link from "next/link";
import { ChangeHistory } from "@/components/metadata/change-history";
import { EnrichmentStatusCard } from "./enrichment-status";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import type { MetadataSettings } from "@/lib/api/types";
import { PRECEDENCE_INFO, isValidPrecedence, moveItem } from "@/lib/metadata/precedence";
import type { FieldErrors } from "@/lib/utils/validation";
import { PageIntro, SettingsSection } from "./settings-section";
import { useSettingsGroup } from "./use-settings-group";

function validate(value: MetadataSettings): FieldErrors {
  return isValidPrecedence(value.precedence) ? {} : { precedence: "Each source must appear exactly once." };
}

function PrecedenceCard() {
  const settings = useSettingsGroup("metadata", validate);
  const order = settings.value?.precedence ?? [];
  const move = (index: number, delta: number) => {
    settings.setDraft((c) => ({ ...c, precedence: moveItem(c.precedence, index, delta) }));
    // Keep keyboard focus on the moved item (its other button once it reaches an end).
    const target = index + delta;
    const dir = target === 0 ? "down" : target === order.length - 1 ? "up" : delta < 0 ? "up" : "down";
    requestAnimationFrame(() => document.getElementById(`precedence-${order[index]}-${dir}`)?.focus());
  };
  const save = useCallback(async () => {
    if (await settings.save({ toastOnSuccess: false })) {
      toast.success("Order saved. Sonara is re-resolving every track in the background; changes appear over the next few minutes.");
    }
  }, [settings]);

  return (
    <form
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
    >
      <SettingsSection
        title="Which source wins"
        description="When sources disagree about a field, the first one in this list that has a value is used."
        footer={
          settings.value && (
            <>
              {settings.dirty && (
                <Button type="button" variant="ghost" onClick={settings.reset}>
                  Discard changes
                </Button>
              )}
              <Button type="submit" disabled={!settings.dirty || settings.saving}>
                {settings.saving ? "Saving…" : "Save order"}
              </Button>
            </>
          )
        }
      >
        <p className="flex items-start gap-2 rounded-xl border bg-background/40 p-3 text-sm">
          <Lock className="mt-0.5 size-4 shrink-0 text-brand-text" aria-hidden />
          <span>
            <span className="font-medium">Locked fields always win.</span> Anything you edit is locked and keeps your value whatever the order. Saving a new order
            re-resolves the whole library in the background.
          </span>
        </p>
        {settings.query.isPending ? (
          <Skeleton className="h-56" />
        ) : settings.query.isError ? (
          <ErrorState error={settings.query.error} title="Couldn’t load metadata settings" onRetry={() => void settings.query.refetch()} />
        ) : (
          <ol className="grid gap-2" aria-label="Source order" data-testid="precedence-list">
            {order.map((category, index) => (
              <li key={category} className="flex min-w-0 items-start gap-3 rounded-xl border bg-card p-3" data-testid="precedence-item">
                <span className="grid size-7 shrink-0 place-items-center rounded-full bg-muted font-mono text-xs tabular-nums" aria-hidden>
                  {index + 1}
                </span>
                <div className="grid min-w-0 flex-1 gap-0.5">
                  <p className="text-sm font-medium">{PRECEDENCE_INFO[category]?.label ?? category}</p>
                  <p className="text-xs text-muted-foreground text-pretty">{PRECEDENCE_INFO[category]?.description}</p>
                </div>
                <div className="flex shrink-0 flex-col gap-1 sm:flex-row">
                  <Button
                    id={`precedence-${category}-up`}
                    type="button"
                    size="icon-sm"
                    variant="outline"
                    disabled={index === 0}
                    onClick={() => move(index, -1)}
                    aria-label={`Move ${PRECEDENCE_INFO[category]?.label ?? category} up`}
                  >
                    <ArrowUp aria-hidden />
                  </Button>
                  <Button
                    id={`precedence-${category}-down`}
                    type="button"
                    size="icon-sm"
                    variant="outline"
                    disabled={index === order.length - 1}
                    onClick={() => move(index, 1)}
                    aria-label={`Move ${PRECEDENCE_INFO[category]?.label ?? category} down`}
                  >
                    <ArrowDown aria-hidden />
                  </Button>
                </div>
              </li>
            ))}
          </ol>
        )}
        {settings.errors.precedence && (
          <p role="alert" className="text-sm text-destructive">
            {settings.errors.precedence}
          </p>
        )}
      </SettingsSection>
    </form>
  );
}

export function MetadataSettingsPage() {
  return (
    <div className="grid min-w-0 gap-6">
      <PageIntro
        title="Metadata"
        description="Sonara keeps every source’s values for each track (your files’ tags, the file name and MusicBrainz) and picks one per field."
        actions={
          <Button asChild variant="outline" size="sm">
            <Link href="/review">Open the review page</Link>
          </Button>
        }
      />
      <PrecedenceCard />
      <EnrichmentStatusCard />
      <SettingsSection
        title="Change history"
        description="Every edit, bulk edit, merge and undo. Undo restores the previous values and locks; fields that changed again since are left alone and listed. Merges can’t be undone."
      >
        <ChangeHistory />
      </SettingsSection>
    </div>
  );
}

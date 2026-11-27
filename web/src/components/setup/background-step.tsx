"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { BackgroundSettingsFields, useSettingsLimits } from "@/components/settings/background-settings-fields";
import { useSettingsGroup } from "@/components/settings/use-settings-group";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { queryKeys } from "@/lib/api/query-keys";
import { validateBackgroundSettings } from "@/lib/utils/settings-validation";
import { StepFooter, StepHeader } from "./step-layout";

export function BackgroundStep({ onNext, onBack }: { onNext: () => void; onBack: () => void }) {
  const queryClient = useQueryClient();
  const limits = useSettingsLimits();
  const max = limits.data?.max_download_concurrency;
  const background = useSettingsGroup("background", (value) => validateBackgroundSettings(value, max));
  const [busy, setBusy] = useState(false);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    try {
      if (await background.save()) {
        await queryClient.invalidateQueries({ queryKey: queryKeys.setupStatus });
        onNext();
      }
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} noValidate className="grid gap-6">
      <StepHeader
        title="Background processing"
        description="When Sonara scans, refreshes metadata and runs maintenance. These jobs run in the worker and scheduler containers."
      />
      {background.query.isPending ? (
        <Skeleton className="h-96" />
      ) : background.query.isError ? (
        <ErrorState error={background.query.error} title="Couldn’t load the current settings" onRetry={() => void background.query.refetch()} />
      ) : (
        background.value && <BackgroundSettingsFields value={background.value} onChange={background.setDraft} errors={background.errors} />
      )}
      <StepFooter onBack={onBack} primaryLabel="Save and continue" busy={busy} primaryDisabled={!background.value} />
    </form>
  );
}

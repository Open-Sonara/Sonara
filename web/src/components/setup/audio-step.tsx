"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { AudioSettingsFields } from "@/components/settings/audio-settings-fields";
import { LibrarySettingsFields } from "@/components/settings/library-settings-fields";
import { useSettingsGroup } from "@/components/settings/use-settings-group";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { queryKeys } from "@/lib/api/query-keys";
import { validateAudioSettings, validateLibrarySettings } from "@/lib/utils/settings-validation";
import { hasErrors } from "@/lib/utils/validation";
import { StepFooter, StepHeader } from "./step-layout";

export function AudioStep({ onNext, onBack }: { onNext: () => void; onBack: () => void }) {
  const queryClient = useQueryClient();
  const audio = useSettingsGroup("audio", validateAudioSettings);
  const library = useSettingsGroup("library", validateLibrarySettings);
  const [busy, setBusy] = useState(false);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!audio.value || !library.value) return;
    // Validate both before saving either, so errors show together.
    const audioErrors = validateAudioSettings(audio.value);
    const libraryErrors = validateLibrarySettings(library.value);
    audio.setErrors(audioErrors);
    library.setErrors(libraryErrors);
    if (hasErrors(audioErrors) || hasErrors(libraryErrors)) {
      toast.error("Check the highlighted fields.");
      return;
    }
    setBusy(true);
    try {
      const savedAudio = await audio.save({ toastOnSuccess: false });
      if (!savedAudio) return;
      const savedLibrary = await library.save({ toastOnSuccess: false });
      if (!savedLibrary) return;
      await queryClient.invalidateQueries({ queryKey: queryKeys.setupStatus });
      toast.success("Audio preferences saved");
      onNext();
    } finally {
      setBusy(false);
    }
  };

  const loading = audio.query.isPending || library.query.isPending;
  const error = audio.query.error ?? library.query.error;

  return (
    <form onSubmit={submit} noValidate className="grid gap-6">
      <StepHeader
        title="Audio preferences"
        description="How Sonara prefers formats, streams to devices and organises music it acquires. Defaults suit most servers; you can change them later."
      />
      {loading ? (
        <div className="grid gap-3" aria-hidden>
          <Skeleton className="h-40" />
          <Skeleton className="h-32" />
        </div>
      ) : error ? (
        <ErrorState
          error={error}
          title="Couldn’t load the current settings"
          onRetry={() => {
            void audio.query.refetch();
            void library.query.refetch();
          }}
        />
      ) : (
        audio.value &&
        library.value && (
          <>
            <section aria-labelledby="audio-heading" className="grid gap-4">
              <h2 id="audio-heading" className="text-sm font-semibold uppercase tracking-[0.08em] text-muted-foreground">
                Formats and streaming
              </h2>
              <AudioSettingsFields value={audio.value} onChange={audio.setDraft} errors={audio.errors} />
            </section>
            <section aria-labelledby="library-heading" className="grid gap-4">
              <h2 id="library-heading" className="text-sm font-semibold uppercase tracking-[0.08em] text-muted-foreground">
                Organisation and metadata
              </h2>
              <LibrarySettingsFields value={library.value} onChange={library.setDraft} errors={library.errors} />
            </section>
          </>
        )
      )}
      <StepFooter onBack={onBack} primaryLabel="Save and continue" busy={busy} primaryDisabled={loading || Boolean(error)} />
    </form>
  );
}

"use client";

import { PageIntro, SettingsSection } from "@/components/settings/settings-section";
import { useSettingsGroup } from "@/components/settings/use-settings-group";
import { Button } from "@/components/ui/button";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import type { CompilationsSettings } from "@/lib/api/types";
import type { FieldErrors } from "@/lib/utils/validation";

function validate(v: CompilationsSettings): FieldErrors {
  const e: FieldErrors = {};
  if (!Number.isInteger(v.min_segment_s) || v.min_segment_s < 1 || v.min_segment_s > 600) e.min_segment_s = "A whole number from 1 to 600.";
  if (!Number.isFinite(v.silence_noise_db) || v.silence_noise_db < -90 || v.silence_noise_db > -10) e.silence_noise_db = "From -90 to -10 dB.";
  if (!Number.isInteger(v.silence_min_ms) || v.silence_min_ms < 200 || v.silence_min_ms > 30_000) e.silence_min_ms = "From 200 to 30000 ms.";
  return e;
}

/** Settings → Compilations (library.manage). */
export function CompilationSettingsPage() {
  const s = useSettingsGroup("compilations", validate);
  const v = s.value;
  const set = (patch: Partial<CompilationsSettings>) => s.setDraft((c) => ({ ...c, ...patch }));
  return (
    <div className="grid min-w-0 gap-6">
      <PageIntro title="Compilations" description="Turning long recordings (albums in one file, DJ mixes, concerts) into tracks." />
      <form
        noValidate
        onSubmit={(e) => {
          e.preventDefault();
          void s.save();
        }}
      >
        <SettingsSection
          title="Compilation importer"
          footer={
            v && (
              <>
                {s.dirty && (
                  <Button type="button" variant="ghost" onClick={s.reset}>
                    Discard changes
                  </Button>
                )}
                <Button type="submit" disabled={!s.dirty || s.saving}>
                  Save changes
                </Button>
              </>
            )
          }
        >
          {s.query.isPending ? (
            <Skeleton className="h-40" />
          ) : s.query.isError ? (
            <ErrorState error={s.query.error} title="Couldn’t load the compilation settings" onRetry={() => void s.query.refetch()} />
          ) : (
            v && (
              <div className="grid gap-3" data-testid="compilation-settings">
                <SwitchRow className="pt-0" title="Allow compilation imports" description="People who can import playlists can also split long recordings. When off, new imports and processing are refused; existing imports stay readable." control={(c) => <Switch {...c} checked={v.enabled} onCheckedChange={(x) => set({ enabled: x })} />} />
                <FormField label="Default way to make tracks" hint="Where “Make the tracks” starts. Virtual tracks keep one file; splitting makes a file per chapter (needs FFmpeg and library management).">
                  {(c) => (
                    <SelectField
                      {...c}
                      className="max-w-sm"
                      value={v.default_mode}
                      onValueChange={(x) => set({ default_mode: x as CompilationsSettings["default_mode"] })}
                      options={[
                        { value: "virtual", label: "Virtual tracks" },
                        { value: "split", label: "Split into files" },
                      ]}
                    />
                  )}
                </FormField>
                <div className="grid gap-3 sm:grid-cols-3">
                  <FormField label="Shortest chapter (s)" hint="Chapters shorter than this aren’t made into tracks." error={s.errors.min_segment_s}>
                    {(c) => <NumberInput {...c} className="max-w-32" value={v.min_segment_s} onValueChange={(x) => set({ min_segment_s: x })} />}
                  </FormField>
                  <FormField label="Silence level (dB)" hint="Quieter than this counts as silence when detecting boundaries." error={s.errors.silence_noise_db}>
                    {(c) => <NumberInput {...c} className="max-w-32" value={v.silence_noise_db} onValueChange={(x) => set({ silence_noise_db: x })} />}
                  </FormField>
                  <FormField label="Minimum silence (ms)" hint="Shorter pauses don’t count as a boundary." error={s.errors.silence_min_ms}>
                    {(c) => <NumberInput {...c} className="max-w-32" value={v.silence_min_ms} onValueChange={(x) => set({ silence_min_ms: x })} />}
                  </FormField>
                </div>
              </div>
            )
          )}
        </SettingsSection>
      </form>
    </div>
  );
}

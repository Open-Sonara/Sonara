"use client";

import { Info } from "lucide-react";
import { useState, type FormEvent } from "react";
import { SettingsSection } from "@/components/settings/settings-section";
import { useSavePreferences } from "@/components/settings/use-preferences";
import { Button } from "@/components/ui/button";
import { NumberInput } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Skeleton } from "@/components/ui/skeleton";
import type { Preferences, StreamingQuality } from "@/lib/api/types";
import { validateCustomBitrate } from "@/lib/utils/validation";

const QUALITIES: { value: StreamingQuality; label: string; description: string }[] = [
  { value: "original", label: "Original", description: "Stream the file as stored when your browser can play it; otherwise the server transcodes." },
  { value: "high", label: "High", description: "Transcoded at the server’s high bitrate." },
  { value: "standard", label: "Standard", description: "Transcoded at the server’s standard bitrate. A good balance on mobile networks." },
  { value: "data_saver", label: "Data saver", description: "Transcoded at the server’s lowest bitrate." },
  { value: "custom", label: "Custom", description: "Choose your own bitrate between 32 and 512 kbps." },
];

function PlaybackForm({ preferences }: { preferences: Preferences }) {
  const { save, mutation } = useSavePreferences();
  const [quality, setQuality] = useState<StreamingQuality>(preferences.streaming_quality);
  const [bitrate, setBitrate] = useState<number>(preferences.custom_bitrate_kbps ?? 192);
  const [error, setError] = useState<string | null>(null);
  const dirty =
    quality !== preferences.streaming_quality ||
    (quality === "custom" && bitrate !== preferences.custom_bitrate_kbps);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (quality === "custom") {
      const e = validateCustomBitrate(bitrate);
      setError(e);
      if (e) return;
    }
    setError(null);
    await save(
      { streaming_quality: quality, custom_bitrate_kbps: quality === "custom" ? bitrate : null },
      { successMessage: "Playback preferences saved" },
    );
  };

  return (
    <form onSubmit={submit} noValidate>
      <SettingsSection
        title="Streaming quality"
        description="Your preference for every device you sign in on. The server never labels transcoded audio as lossless."
        footer={
          <Button type="submit" disabled={!dirty || mutation.isPending}>
            {mutation.isPending ? "Saving…" : "Save"}
          </Button>
        }
      >
        <div className="flex items-start gap-2.5 rounded-xl bg-muted/60 p-3 text-sm text-muted-foreground">
          <Info className="mt-0.5 size-4 shrink-0" aria-hidden />
          <p>Streaming from your library arrives in Phase 2. Your choice is saved now and applied from then on.</p>
        </div>
        <RadioGroup value={quality} onValueChange={(v) => setQuality(v as StreamingQuality)} aria-label="Streaming quality" className="grid gap-2">
          {QUALITIES.map((q) => (
            <Label
              key={q.value}
              htmlFor={`quality-${q.value}`}
              className="flex cursor-pointer items-start gap-3 rounded-xl border p-3 font-normal has-[[data-state=checked]]:border-brand has-[[data-state=checked]]:bg-brand/5"
            >
              <RadioGroupItem id={`quality-${q.value}`} value={q.value} className="mt-0.5" />
              <span className="grid gap-0.5">
                <span className="text-sm font-medium">{q.label}</span>
                <span className="text-xs text-muted-foreground">{q.description}</span>
              </span>
            </Label>
          ))}
        </RadioGroup>
        {quality === "custom" && (
          <FormField label="Custom bitrate" error={error} hint="32–512 kbps.">
            {(control) => <NumberInput {...control} className="max-w-xs" value={bitrate} onValueChange={setBitrate} suffix="kbps" />}
          </FormField>
        )}
      </SettingsSection>
    </form>
  );
}

export default function PlaybackSettingsPage() {
  const { preferences } = useSavePreferences();
  if (!preferences) return <Skeleton className="h-96 rounded-2xl" />;
  return <PlaybackForm preferences={preferences} />;
}

"use client";

import { useQueryClient } from "@tanstack/react-query";
import { Info } from "lucide-react";
import { useState, type FormEvent } from "react";
import { SettingsSection } from "@/components/settings/settings-section";
import { LyricsDisplayFields } from "@/components/settings/lyrics-display-fields";
import { SoundSettings } from "@/components/settings/sound-settings";
import { OfflineSettingsSection } from "@/components/offline/offline";
import { VersionPreferencesSection } from "@/components/versions/version-settings";
import { useSavePreferences } from "@/components/settings/use-preferences";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Skeleton } from "@/components/ui/skeleton";
import { queryKeys } from "@/lib/api/query-keys";
import type { Preferences, StreamingQuality } from "@/lib/api/types";
import { validateCustomBitrate } from "@/lib/utils/validation";
import { usePlaybackSettings } from "@/stores/playback-settings-store";
import { useDeviceWords } from "@/lib/desktop/use-device-words";

/** The bitrates the server streams custom quality at (other values snap to the nearest). */
const CUSTOM_BITRATES = [64, 96, 128, 160, 192, 256, 320] as const;

function snapBitrate(kbps: number): number {
  return CUSTOM_BITRATES.reduce((best, b) => (Math.abs(b - kbps) < Math.abs(best - kbps) ? b : best), 192);
}

const QUALITIES: { value: StreamingQuality; label: string; description: string }[] = [
  { value: "original", label: "Original", description: "Stream the file as stored when your browser can play it; otherwise the server transcodes." },
  { value: "high", label: "High", description: "Transcoded at the server’s high bitrate." },
  { value: "standard", label: "Standard", description: "Transcoded at the server’s standard bitrate. A good balance on mobile networks." },
  { value: "data_saver", label: "Data saver", description: "Transcoded at the server’s lowest bitrate." },
  { value: "custom", label: "Custom", description: "Choose your own bitrate, from 64 to 320 kbps." },
];

function PlaybackForm({ preferences }: { preferences: Preferences }) {
  const { save, mutation } = useSavePreferences();
  const queryClient = useQueryClient();
  const formats = usePlaybackSettings((s) => s.formats);
  const words = useDeviceWords();
  const [quality, setQuality] = useState<StreamingQuality>(preferences.streaming_quality);
  const [bitrate, setBitrate] = useState<number>(snapBitrate(preferences.custom_bitrate_kbps ?? 192));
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
    void queryClient.invalidateQueries({ queryKey: queryKeys.streamInfoAll });
  };

  return (
    <form onSubmit={submit} noValidate>
      <SettingsSection
        title="Streaming quality"
        description="Your default on every device you sign in on; a device can have its own in Devices settings. The server never labels transcoded audio as lossless."
        footer={
          <Button type="submit" disabled={!dirty || mutation.isPending}>
            {mutation.isPending ? "Saving…" : "Save"}
          </Button>
        }
      >
        <div className="flex items-start gap-2.5 rounded-xl bg-muted/60 p-3 text-sm text-muted-foreground">
          <Info className="mt-0.5 size-4 shrink-0" aria-hidden />
          <p>
            Applies from the next track. The original file is sent whenever {words.desktop ? "this app" : "your browser"} can play it and the quality allows; the player’s quality badge
            shows what is streamed.{formats.length > 0 && ` ${words.Software} plays: ${formats.map((f) => f.toUpperCase()).join(", ")}.`}
          </p>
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
          <FormField label="Custom bitrate" error={error} hint="The server streams custom quality at these bitrates.">
            {(control) => (
              <SelectField
                {...control}
                className="max-w-xs"
                value={String(snapBitrate(bitrate))}
                onValueChange={(v) => setBitrate(Number(v))}
                options={CUSTOM_BITRATES.map((b) => ({ value: String(b), label: `${b} kbps` }))}
              />
            )}
          </FormField>
        )}
      </SettingsSection>
    </form>
  );
}

export default function PlaybackSettingsPage() {
  const { preferences } = useSavePreferences();
  if (!preferences) return <Skeleton className="h-96 rounded-2xl" />;
  return (
    <div className="grid min-w-0 gap-6">
      <PlaybackForm preferences={preferences} />
      <SoundSettings />
      <SettingsSection title="Lyrics" description="Where the lyrics button opens lyrics, and how the full lyrics view looks. These are yours: nobody else sees them.">
        <LyricsDisplayFields />
      </SettingsSection>
      <VersionPreferencesSection />
      <SettingsSection title="Offline listening" description="Keep albums and playlists on this device to play them without a connection. Turn on “Available offline” on an album, playlist or Liked Songs.">
        <OfflineSettingsSection />
      </SettingsSection>
    </div>
  );
}

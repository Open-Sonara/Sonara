"use client";

import { useQueryClient } from "@tanstack/react-query";
import { Info } from "lucide-react";
import { useState, type FormEvent } from "react";
import { SettingsSection } from "@/components/settings/settings-section";
import { useSavePreferences } from "@/components/settings/use-preferences";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { queryKeys } from "@/lib/api/query-keys";
import type { Preferences, StreamingQuality, TranscodeCodec } from "@/lib/api/types";
import { CUSTOM_BITRATES, QUALITY_CHOICES, snapBitrate, type QualityDraft } from "@/lib/player/quality";
import { validateCustomBitrate } from "@/lib/utils/validation";
import { usePlaybackSettings } from "@/stores/playback-settings-store";
import { useDeviceWords } from "@/lib/desktop/use-device-words";
import { PLAYBACK_MODE_LABELS, readPlaybackMode } from "@/lib/quality/streaming";

const CODECS: { value: "server" | TranscodeCodec; label: string }[] = [
  { value: "server", label: "The server’s choice" },
  { value: "opus", label: "Opus" },
  { value: "aac", label: "AAC" },
  { value: "mp3", label: "MP3" },
];

function QualityPicker({ id, draft, onChange, error, sameOption }: { id: string; draft: QualityDraft; onChange: (next: QualityDraft) => void; error: string | null; sameOption?: string }) {
  const value = draft.quality ?? "same";
  return (
    <div className="grid gap-3">
      <RadioGroup value={value} onValueChange={(v) => onChange({ ...draft, quality: v === "same" ? null : (v as StreamingQuality) })} aria-label={id === "remote" ? "Quality on remote connections" : "Streaming quality"} className="grid gap-2">
        {[...(sameOption ? [{ value: "same", label: "Same as above", description: sameOption }] : []), ...QUALITY_CHOICES].map((q) => (
          <Label
            key={q.value}
            htmlFor={`${id}-quality-${q.value}`}
            className="flex cursor-pointer items-start gap-3 rounded-xl border p-3 font-normal has-[[data-state=checked]]:border-brand has-[[data-state=checked]]:bg-brand/5"
          >
            <RadioGroupItem id={`${id}-quality-${q.value}`} value={q.value} className="mt-0.5" />
            <span className="grid gap-0.5">
              <span className="text-sm font-medium">{q.label}</span>
              <span className="text-xs text-muted-foreground">{q.description}</span>
            </span>
          </Label>
        ))}
      </RadioGroup>
      {draft.quality === "custom" && (
        <div className="grid gap-4 sm:grid-cols-2">
          <FormField label="Custom bitrate" error={error} hint="The server streams custom quality at these bitrates.">
            {(control) => (
              <SelectField
                {...control}
                value={String(snapBitrate(draft.bitrate))}
                onValueChange={(v) => onChange({ ...draft, bitrate: Number(v) })}
                options={CUSTOM_BITRATES.map((b) => ({ value: String(b), label: `${b} kbps` }))}
              />
            )}
          </FormField>
          <FormField label="Codec" hint="Used when the player can play it; otherwise the server picks one it can.">
            {(control) => <SelectField {...control} value={draft.codec ?? "server"} onValueChange={(v) => onChange({ ...draft, codec: v === "server" ? null : (v as TranscodeCodec) })} options={CODECS} />}
          </FormField>
        </div>
      )}
    </div>
  );
}

const sameDraft = (a: QualityDraft, b: QualityDraft) => a.quality === b.quality && (a.quality !== "custom" || (a.bitrate === b.bitrate && a.codec === b.codec));

/** Settings → Playback: streaming quality, and (Phase 34) a separate quality for remote connections. */
export function StreamingQualityForm({ preferences }: { preferences: Preferences }) {
  const { save, mutation } = useSavePreferences();
  const queryClient = useQueryClient();
  const formats = usePlaybackSettings((s) => s.formats);
  const words = useDeviceWords();
  const initialLocal: QualityDraft = { quality: preferences.streaming_quality, bitrate: snapBitrate(preferences.custom_bitrate_kbps ?? 192), codec: preferences.custom_codec ?? null };
  const initialRemote: QualityDraft = { quality: preferences.remote_streaming_quality ?? null, bitrate: snapBitrate(preferences.remote_custom_bitrate_kbps ?? 128), codec: preferences.remote_custom_codec ?? null };
  const [local, setLocal] = useState<QualityDraft>(initialLocal);
  const [remote, setRemote] = useState<QualityDraft>(initialRemote);
  const [errors, setErrors] = useState<{ local: string | null; remote: string | null }>({ local: null, remote: null });
  const dirty = !sameDraft(local, initialLocal) || !sameDraft(remote, initialRemote);
  // Phase 36: a playback mode other than Custom picks the quality; these apply in Custom (and on older servers).
  const mode = readPlaybackMode(preferences.preferences).mode;

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const next = {
      local: local.quality === "custom" ? validateCustomBitrate(local.bitrate) : null,
      remote: remote.quality === "custom" ? validateCustomBitrate(remote.bitrate) : null,
    };
    setErrors(next);
    if (next.local || next.remote) return;
    await save(
      {
        streaming_quality: local.quality ?? "original",
        custom_bitrate_kbps: local.quality === "custom" ? local.bitrate : null,
        custom_codec: local.quality === "custom" ? local.codec : null,
        remote_streaming_quality: remote.quality,
        remote_custom_bitrate_kbps: remote.quality === "custom" ? remote.bitrate : null,
        remote_custom_codec: remote.quality === "custom" ? remote.codec : null,
      },
      { successMessage: "Playback preferences saved" },
    );
    void queryClient.invalidateQueries({ queryKey: queryKeys.streamInfoAll });
  };

  return (
    <form onSubmit={submit} noValidate>
      <SettingsSection
        title="Streaming quality"
        description="Your default on every device you sign in on; a device can have its own in Devices settings. The server never labels lossy audio as lossless."
        footer={
          <Button type="submit" disabled={!dirty || mutation.isPending}>
            {mutation.isPending ? "Saving…" : "Save"}
          </Button>
        }
      >
        {mode !== "custom" && (
          <p role="status" className="rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-sm" data-testid="mode-overrides-quality">
            Your playback quality mode is {PLAYBACK_MODE_LABELS[mode]}: it picks the quality now. The qualities here apply when the mode is Custom.
          </p>
        )}
        <div className="flex items-start gap-2.5 rounded-xl bg-muted/60 p-3 text-sm text-muted-foreground">
          <Info className="mt-0.5 size-4 shrink-0" aria-hidden />
          <p>
            Applies from the next track. The original file is sent whenever {words.desktop ? "this app" : "your browser"} can play it and the quality allows; the player’s quality badge
            shows what is streamed.{formats.length > 0 && ` ${words.Software} plays: ${formats.map((f) => f.toUpperCase()).join(", ")}.`}
          </p>
        </div>
        <QualityPicker id="local" draft={local} onChange={setLocal} error={errors.local} />
        <div className="grid gap-3 border-t pt-5" data-testid="remote-quality">
          <div className="grid gap-1">
            <h3 className="text-sm font-semibold">On remote connections</h3>
            <p className="text-xs text-muted-foreground">
              When you listen from outside your server’s local networks (on mobile data, say). Your administrator sets which networks count as local.
            </p>
          </div>
          <QualityPicker id="remote" draft={remote} onChange={setRemote} error={errors.remote} sameOption="Use the quality above everywhere." />
        </div>
      </SettingsSection>
    </form>
  );
}

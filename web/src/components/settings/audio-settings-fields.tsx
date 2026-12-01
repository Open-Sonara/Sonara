"use client";

import { ArrowDown, ArrowUp, Plus, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { NumberInput, SelectField, type Option } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Switch } from "@/components/ui/switch";
import { AUDIO_FORMATS, type AudioFormat, type AudioSettings, type TranscodeCodec } from "@/lib/api/types";
import { moveItem } from "@/lib/player/queue";
import type { FieldErrors } from "@/lib/utils/validation";

const FORMAT_LABELS: Record<AudioFormat, string> = {
  flac: "FLAC",
  alac: "ALAC",
  wav: "WAV",
  opus: "Opus",
  ogg: "Ogg Vorbis",
  m4a: "M4A (AAC)",
  aac: "AAC",
  mp3: "MP3",
};

const LOSSLESS = new Set<AudioFormat>(["flac", "alac", "wav"]);

export const QUALITY_OPTIONS: Option<"original" | "lossless" | "high" | "standard" | "data_saver">[] = [
  { value: "original", label: "Original", description: "The file as stored, when the browser can play it" },
  { value: "lossless", label: "Lossless only", description: "Lossless files stay lossless (FLAC when the browser can’t play them); lossy files play as they are" },
  { value: "high", label: "High", description: "Transcoded at the high bitrate" },
  { value: "standard", label: "Standard", description: "Transcoded at the standard bitrate" },
  { value: "data_saver", label: "Data saver", description: "Transcoded at the data-saver bitrate" },
];

const CODEC_OPTIONS: Option<TranscodeCodec>[] = [
  { value: "opus", label: "Opus (best quality per bit)" },
  { value: "aac", label: "AAC (widest Apple support)" },
  { value: "mp3", label: "MP3 (most compatible)" },
];

interface Props {
  value: AudioSettings;
  onChange: (updater: (current: AudioSettings) => AudioSettings) => void;
  errors: FieldErrors;
}

function FormatOrder({ value, onChange, error }: { value: AudioFormat[]; onChange: (next: AudioFormat[]) => void; error?: string }) {
  const available = AUDIO_FORMATS.filter((f) => !value.includes(f));
  return (
    <fieldset className="grid gap-2" aria-describedby="formats-hint formats-error">
      <legend className="text-sm font-medium">Preferred formats</legend>
      <p id="formats-hint" className="text-[0.8rem] text-muted-foreground">
        When the same recording exists in several formats, Sonara prefers them in this order. Use the arrows to reorder.
      </p>
      <ol className="grid gap-1.5" aria-label="Preferred formats, in order">
        {value.map((format, index) => (
          <li key={format} className="flex items-center gap-2 rounded-lg border bg-background/40 py-1 pl-3 pr-1">
            <span className="w-5 font-mono text-xs tabular-nums text-muted-foreground">{index + 1}</span>
            <span className="flex-1 text-sm font-medium">
              {FORMAT_LABELS[format]}
              {LOSSLESS.has(format) && <span className="ml-2 text-xs font-normal text-muted-foreground">lossless</span>}
            </span>
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              aria-label={`Move ${FORMAT_LABELS[format]} up`}
              disabled={index === 0}
              onClick={() => onChange(moveItem(value, index, index - 1))}
            >
              <ArrowUp aria-hidden />
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              aria-label={`Move ${FORMAT_LABELS[format]} down`}
              disabled={index === value.length - 1}
              onClick={() => onChange(moveItem(value, index, index + 1))}
            >
              <ArrowDown aria-hidden />
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              aria-label={`Remove ${FORMAT_LABELS[format]}`}
              onClick={() => onChange(value.filter((f) => f !== format))}
            >
              <X aria-hidden />
            </Button>
          </li>
        ))}
      </ol>
      {available.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="text-xs text-muted-foreground">Add:</span>
          {available.map((format) => (
            <Button key={format} type="button" variant="outline" size="xs" onClick={() => onChange([...value, format])}>
              <Plus aria-hidden /> {FORMAT_LABELS[format]}
            </Button>
          ))}
        </div>
      )}
      {error && (
        <p id="formats-error" role="alert" className="text-[0.8rem] text-destructive">
          {error}
        </p>
      )}
    </fieldset>
  );
}

export function AudioSettingsFields({ value, onChange, errors }: Props) {
  const t = value.transcoding;
  const setTranscoding = (patch: Partial<AudioSettings["transcoding"]>) =>
    onChange((c) => ({ ...c, transcoding: { ...c.transcoding, ...patch } }));
  const quality = (["original", "lossless", "high", "standard", "data_saver"] as const).includes(
    value.default_streaming_quality as "original",
  )
    ? (value.default_streaming_quality as "original" | "lossless" | "high" | "standard" | "data_saver")
    : "original";
  const remoteQuality = value.default_remote_streaming_quality ?? "same";

  return (
    <div className="grid gap-6">
      <FormatOrder
        value={value.preferred_formats}
        onChange={(next) => onChange((c) => ({ ...c, preferred_formats: next }))}
        error={errors.preferred_formats}
      />

      <FormField
        label="Default streaming quality"
        hint={`${QUALITY_OPTIONS.find((o) => o.value === quality)?.description}. Used for people who haven’t chosen their own quality.`}
        error={errors.default_streaming_quality}
      >
        {(control) => (
          <SelectField
            {...control}
            className="sm:max-w-xs"
            value={quality}
            onValueChange={(v) => onChange((c) => ({ ...c, default_streaming_quality: v }))}
            options={QUALITY_OPTIONS}
          />
        )}
      </FormField>

      <FormField
        label="Default quality on remote connections"
        hint="For listeners outside the local networks (Storage → Streaming) who haven’t chosen a remote quality of their own."
        error={errors.default_remote_streaming_quality}
      >
        {(control) => (
          <SelectField
            {...control}
            className="sm:max-w-xs"
            value={remoteQuality}
            onValueChange={(v) => onChange((c) => ({ ...c, default_remote_streaming_quality: v === "same" ? null : v }))}
            options={[{ value: "same", label: "Same as the default" }, ...QUALITY_OPTIONS]}
          />
        )}
      </FormField>

      <div className="grid gap-4 rounded-xl border p-4">
        <SwitchRow
          className="py-0"
          title="Transcoding"
          description="Convert on the fly when a browser can’t play the original or a lower quality is requested. Transcoded audio is never labelled lossless."
          control={(p) => (
            <Switch {...p} checked={t.enabled} onCheckedChange={(enabled) => setTranscoding({ enabled })} />
          )}
        />
        <div className="grid gap-4 sm:grid-cols-2">
          <FormField label="Codec" error={errors["transcoding.codec"]} className="sm:col-span-2">
            {(control) => (
              <SelectField
                {...control}
                value={t.codec}
                onValueChange={(codec) => setTranscoding({ codec })}
                options={CODEC_OPTIONS}
                disabled={!t.enabled}
              />
            )}
          </FormField>
          <FormField label="High" error={errors["transcoding.high_kbps"]}>
            {(control) => (
              <NumberInput {...control} value={t.high_kbps} onValueChange={(high_kbps) => setTranscoding({ high_kbps })} suffix="kbps" disabled={!t.enabled} />
            )}
          </FormField>
          <FormField label="Standard" error={errors["transcoding.standard_kbps"]}>
            {(control) => (
              <NumberInput {...control} value={t.standard_kbps} onValueChange={(standard_kbps) => setTranscoding({ standard_kbps })} suffix="kbps" disabled={!t.enabled} />
            )}
          </FormField>
          <FormField label="Data saver" error={errors["transcoding.data_saver_kbps"]} hint="32–512 kbps; data saver ≤ standard ≤ high.">
            {(control) => (
              <NumberInput {...control} value={t.data_saver_kbps} onValueChange={(data_saver_kbps) => setTranscoding({ data_saver_kbps })} suffix="kbps" disabled={!t.enabled} />
            )}
          </FormField>
          <FormField
            label="Transcode cache limit"
            error={errors["transcoding.cache_limit_gb"]}
            hint="1–10,000 GB. Transcoded files are reused; the least recently played are removed hourly above this size."
          >
            {(control) => (
              <NumberInput
                {...control}
                value={t.cache_limit_gb ?? 10}
                onValueChange={(cache_limit_gb) => setTranscoding({ cache_limit_gb })}
                suffix="GB"
                disabled={!t.enabled}
              />
            )}
          </FormField>
        </div>
      </div>

      {value.offline_downloads !== undefined && (
        <div className="rounded-xl border p-4">
          <SwitchRow
            className="py-0"
            title="Offline listening in the web app"
            description="Let people keep albums and playlists in their browser to play without a connection (needs HTTPS). The files are copies of the streams, at the quality each person picks."
            control={(p) => <Switch {...p} checked={value.offline_downloads ?? true} onCheckedChange={(offline_downloads) => onChange((c) => ({ ...c, offline_downloads }))} />}
          />
        </div>
      )}

      <div className="grid gap-3 rounded-xl border p-4">
        <SwitchRow
          className="py-0"
          title="Limit storage for acquired music"
          description="Applies to music Sonara downloads into managed libraries. Your existing files are never counted against it or deleted."
          control={(p) => (
            <Switch
              {...p}
              checked={value.storage_limit_gb !== null}
              onCheckedChange={(on) => onChange((c) => ({ ...c, storage_limit_gb: on ? (c.storage_limit_gb ?? 500) : null }))}
            />
          )}
        />
        {value.storage_limit_gb !== null && (
          <FormField label="Storage limit" error={errors.storage_limit_gb}>
            {(control) => (
              <NumberInput
                {...control}
                className="max-w-xs"
                value={value.storage_limit_gb}
                onValueChange={(storage_limit_gb) => onChange((c) => ({ ...c, storage_limit_gb }))}
                suffix="GB"
              />
            )}
          </FormField>
        )}
      </div>
    </div>
  );
}

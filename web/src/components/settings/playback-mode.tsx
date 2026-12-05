"use client";

/**
 * Sonara Quality (Phase 36), QS: Settings → Playback → Playback quality mode (§52.25) and whether another version of
 * a recording may play when its preferred file can't be reached (§52.24). Saved in `preferences.playback`
 * (`quality_mode`, `alternate_assets`); the server applies them from the next stream.
 */
import { useQueryClient } from "@tanstack/react-query";
import { Info } from "lucide-react";
import { useState, type FormEvent } from "react";
import { SettingsSection } from "@/components/settings/settings-section";
import { useSavePreferences } from "@/components/settings/use-preferences";
import { Button } from "@/components/ui/button";
import { SwitchRow } from "@/components/ui/form-field";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Switch } from "@/components/ui/switch";
import { queryKeys } from "@/lib/api/query-keys";
import type { PlaybackQualityMode, Preferences } from "@/lib/api/types";
import { PLAYBACK_MODES, readPlaybackMode, withPlaybackMode, type PlaybackModeDraft } from "@/lib/quality/streaming";

const same = (a: PlaybackModeDraft, b: PlaybackModeDraft) => a.mode === b.mode && a.alternate_assets === b.alternate_assets;

export function PlaybackModeForm({ preferences }: { preferences: Preferences }) {
  const { save, mutation } = useSavePreferences();
  const queryClient = useQueryClient();
  const initial = readPlaybackMode(preferences.preferences);
  const [draft, setDraft] = useState<PlaybackModeDraft>(initial);
  const dirty = !same(draft, initial);
  const original = draft.mode === "original";

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    // The latest saved preferences with the mode set (the sound settings and every other key kept).
    const saved = await save({ preferences: withPlaybackMode(preferences.preferences, draft) }, { successMessage: "Playback mode saved" });
    if (saved) void queryClient.invalidateQueries({ queryKey: queryKeys.streamInfoAll });
  };

  return (
    <form onSubmit={submit} noValidate>
      <SettingsSection
        id="playback-mode"
        title="Playback quality mode"
        description="How the server picks the quality of each track for you, on every device you sign in on. A device’s own quality in Devices settings still applies to that device."
        footer={
          <Button type="submit" disabled={!dirty || mutation.isPending}>
            {mutation.isPending ? "Saving…" : "Save"}
          </Button>
        }
      >
        <RadioGroup value={draft.mode} onValueChange={(v) => setDraft({ ...draft, mode: v as PlaybackQualityMode })} aria-label="Playback quality mode" className="grid gap-2" data-testid="playback-modes">
          {PLAYBACK_MODES.map((m) => (
            <Label
              key={m.value}
              htmlFor={`playback-mode-${m.value}`}
              className="flex cursor-pointer items-start gap-3 rounded-xl border p-3 font-normal has-[[data-state=checked]]:border-brand has-[[data-state=checked]]:bg-brand/5"
            >
              <RadioGroupItem id={`playback-mode-${m.value}`} value={m.value} className="mt-0.5" />
              <span className="grid gap-0.5">
                <span className="text-sm font-medium">{m.label}</span>
                <span className="text-xs text-muted-foreground">{m.description}</span>
              </span>
            </Label>
          ))}
        </RadioGroup>
        <div className="flex items-start gap-2.5 rounded-xl bg-muted/60 p-3 text-sm text-muted-foreground" data-testid="adaptive-not-built">
          <Info className="mt-0.5 size-4 shrink-0" aria-hidden />
          <p>
            Quality changes between tracks, never in the middle of one. Adaptive streaming that measures your connection’s speed while a track plays isn’t built: modes go by the network
            the server sees and what your device reports. A stream the server limits (an allowance running low) can still be lower.
          </p>
        </div>
        <div className="rounded-xl border px-4" data-testid="alternate-assets">
          <SwitchRow
            title="Play another version when the preferred one can’t be reached"
            description={
              original
                ? "Original quality only never plays another version: a track whose file can’t be reached doesn’t play."
                : "When every copy of a track’s preferred file is unreachable (a storage location is offline, say), play another version of the same recording that can be read, and carry on from the same position. The player’s quality badge shows which one plays. Backups kept of replaced audio are never played. Your administrator can turn this off for everyone."
            }
            disabled={original}
            control={(p) => <Switch {...p} checked={!original && draft.alternate_assets} onCheckedChange={(on) => setDraft({ ...draft, alternate_assets: on })} disabled={original} />}
          />
        </div>
      </SettingsSection>
    </form>
  );
}

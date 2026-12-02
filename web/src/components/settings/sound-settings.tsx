"use client";

import { DefaultEqEditor } from "@/components/equalizer/equalizer-editors";
import { SongEqList } from "@/components/equalizer/song-eq-list";
import { usePlaybackPrefs } from "@/components/player/use-playback-prefs";
import { SleepTimerField } from "@/components/player/sound-controls";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Slider } from "@/components/ui/slider";
import { Switch } from "@/components/ui/switch";
import { useState, useSyncExternalStore } from "react";
import { chooseSoundProcessing, MAX_CROSSFADE_S, soundProcessingChosen, SPEEDS, webAudioStopsInBackground, type NormalizationMode, type PreloadNext } from "@/lib/player/sound";
import { SettingsSection } from "./settings-section";

const db = (v: number) => `${v > 0 ? "+" : ""}${v} dB`;

const NORMALIZATION: { value: NormalizationMode; label: string }[] = [
  { value: "off", label: "Off" },
  { value: "track", label: "Per track" },
  { value: "album", label: "Per album (when playing an album)" },
];

const PRELOAD: { value: PreloadNext; label: string; hint: string }[] = [
  {
    value: "auto",
    label: "Automatically",
    hint: "Buffered while the current track plays, except on a connection your browser reports as cellular or with Data Saver on. Browsers that don’t report the connection (Safari, Firefox) always buffer it.",
  },
  { value: "always", label: "Always", hint: "Buffered while the current track plays, on every connection." },
  {
    value: "off",
    label: "Never",
    hint: "Each track starts downloading when it begins, so there can be a short gap between tracks, and crossfades into the next track don’t happen.",
  },
];

const noop = () => () => undefined;

/**
 * iPhone and iPad only: iOS stops processed sound (Web Audio) when the browser leaves the screen, so by default this
 * device plays the music as it is and keeps playing in the background. Kept on the device, not the account.
 */
function BackgroundPlayback() {
  const ios = useSyncExternalStore(noop, () => webAudioStopsInBackground(), () => false);
  const [chosen, setChosen] = useState(() => soundProcessingChosen());
  const [changed, setChanged] = useState(false);
  if (!ios) return null;
  return (
    <SettingsSection
      title="On this iPhone or iPad"
      description="iOS stops processed sound as soon as your browser leaves the screen. So by default the music plays as it is here, and keeps playing when you switch apps or lock the screen."
    >
      <SwitchRow
        title="Equalizer, crossfades and volume normalization"
        description="On: they work here, but the music stops when you switch apps or lock the screen. Off: the music keeps playing in the background, without them; use the phone’s buttons for the volume."
        control={(p) => (
          <Switch
            {...p}
            checked={chosen}
            onCheckedChange={(on) => {
              chooseSoundProcessing(on);
              setChosen(on);
              setChanged(true);
            }}
          />
        )}
      />
      {changed && (
        <p className="text-sm text-muted-foreground" role="status" data-testid="sound-processing-reload">
          Reload Sonara for this to take effect.
        </p>
      )}
    </SettingsSection>
  );
}

/** Crossfade, normalization, equalizer, speed, sleep timer and autoplay (saved to preferences.playback). */
export function SoundSettings() {
  const { prefs, update, ready } = usePlaybackPrefs();
  return (
    <>
      <BackgroundPlayback />
      <SettingsSection title="Transitions" description="Tracks play back to back without a gap when the next one is buffered while the current one plays.">
        <FormField label="Buffer the next track" hint={PRELOAD.find((p) => p.value === prefs.preload_next)?.hint}>
          {(control) => (
            <SelectField
              {...control}
              className="max-w-xs"
              value={prefs.preload_next}
              onValueChange={(preload_next) => update({ preload_next })}
              options={PRELOAD.map(({ value, label }) => ({ value, label }))}
              disabled={!ready}
            />
          )}
        </FormField>
        <FormField
          label="Crossfade"
          hint={
            prefs.crossfade_s === 0
              ? "Off. Consecutive tracks of an album played in order are never crossfaded."
              : `${prefs.crossfade_s} s overlap between tracks. Consecutive tracks of an album played in order still play gaplessly.${prefs.preload_next === "off" ? " Buffering the next track is off, so tracks don’t crossfade." : ""}`
          }
        >
          {(control) => (
            <div className="flex items-center gap-3">
              <Slider
                id={control.id}
                className="max-w-xs"
                min={0}
                max={MAX_CROSSFADE_S}
                step={1}
                value={[prefs.crossfade_s]}
                onValueChange={([v]) => update({ crossfade_s: v })}
                disabled={!ready}
                thumbProps={{ "aria-label": "Crossfade seconds", "aria-valuetext": prefs.crossfade_s === 0 ? "Off" : `${prefs.crossfade_s} seconds` }}
              />
              <span className="w-12 font-mono text-sm tabular-nums">{prefs.crossfade_s === 0 ? "Off" : `${prefs.crossfade_s} s`}</span>
            </div>
          )}
        </FormField>
        <SwitchRow
          title="Autoplay"
          description="When your queue runs out, keep playing similar tracks from your library (track radio from the last track)."
          control={(p) => <Switch {...p} checked={prefs.autoplay} onCheckedChange={(autoplay) => update({ autoplay })} disabled={!ready} />}
        />
      </SettingsSection>

      <SettingsSection
        title="Volume normalization"
        description="Evens out loudness between tracks using ReplayGain tags, or Sonara’s own analysis when a file has none. Tracks with no loudness data play unchanged."
      >
        <div className="grid min-w-0 gap-4 sm:grid-cols-2">
          <FormField label="Mode">
            {(control) => <SelectField {...control} value={prefs.normalization} onValueChange={(normalization) => update({ normalization })} options={NORMALIZATION} disabled={!ready} />}
          </FormField>
          <FormField label="Preamp" hint="Added to the normalization gain; limited by each file’s peak so it can’t clip.">
            {(control) => (
              <div className="flex items-center gap-3">
                <Slider
                  id={control.id}
                  min={-12}
                  max={12}
                  step={0.5}
                  value={[prefs.preamp_db]}
                  onValueChange={([v]) => update({ preamp_db: v })}
                  disabled={!ready || prefs.normalization === "off"}
                  thumbProps={{ "aria-label": "Preamp", "aria-valuetext": db(prefs.preamp_db) }}
                />
                <span className="w-16 text-right font-mono text-sm tabular-nums">{db(prefs.preamp_db)}</span>
              </div>
            )}
          </FormField>
        </div>
      </SettingsSection>

      <SettingsSection
        id="equalizer"
        title="Equalizer"
        description="Your default EQ, applied in your browser to every song. It starts working once you press play in this tab. Drag the bands on the curve, or type exact values."
      >
        <DefaultEqEditor />
      </SettingsSection>

      <SettingsSection
        id="song-eq"
        title="Songs with their own EQ"
        description="A song’s own EQ plays while that song is heard, on top of your default EQ or instead of it."
      >
        <SongEqList />
      </SettingsSection>

      <SettingsSection title="Speed and sleep timer">
        <div className="grid min-w-0 gap-4 sm:grid-cols-2">
          <FormField label="Playback speed" hint="Pitch is kept, so voices don’t sound higher or lower.">
            {(control) => <SelectField {...control} value={String(prefs.speed)} onValueChange={(v) => update({ speed: Number(v) })} options={SPEEDS.map((s) => ({ value: String(s), label: `${s}×` }))} disabled={!ready} />}
          </FormField>
          <FormField label="Sleep timer" hint="For this session only.">
            {(control) => <SleepTimerField id={control.id} />}
          </FormField>
        </div>
      </SettingsSection>
    </>
  );
}

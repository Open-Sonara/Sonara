"use client";

import { RotateCcw } from "lucide-react";
import { usePlaybackPrefs } from "@/components/player/use-playback-prefs";
import { SleepTimerField } from "@/components/player/sound-controls";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Slider } from "@/components/ui/slider";
import { Switch } from "@/components/ui/switch";
import { EQ_BANDS, EQ_PRESETS, EQ_RANGE_DB, MAX_CROSSFADE_S, SPEEDS, matchPreset, type NormalizationMode } from "@/lib/player/sound";
import { SettingsSection } from "./settings-section";

const bandLabel = (hz: number) => (hz >= 1000 ? `${hz / 1000}k` : String(hz));
const db = (v: number) => `${v > 0 ? "+" : ""}${v} dB`;

const NORMALIZATION: { value: NormalizationMode; label: string }[] = [
  { value: "off", label: "Off" },
  { value: "track", label: "Per track" },
  { value: "album", label: "Per album (when playing an album)" },
];

/** Crossfade, normalization, equalizer, speed, sleep timer and autoplay (saved to preferences.playback). */
export function SoundSettings() {
  const { prefs, update, ready } = usePlaybackPrefs();
  const presetOptions = [...Object.entries(EQ_PRESETS).map(([value, p]) => ({ value, label: p.label })), ...(prefs.eq_preset === "custom" ? [{ value: "custom", label: "Custom" }] : [])];
  return (
    <>
      <SettingsSection title="Transitions" description="Tracks always play back to back without a gap: the next one is buffered while the current one plays.">
        <FormField
          label="Crossfade"
          hint={
            prefs.crossfade_s === 0
              ? "Off. Consecutive tracks of an album played in order are never crossfaded."
              : `${prefs.crossfade_s} s overlap between tracks. Consecutive tracks of an album played in order still play gaplessly.`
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
        title="Equalizer"
        description="Ten bands from 32 Hz to 16 kHz, applied in your browser. It starts working once you press play in this tab."
        footer={
          <Button type="button" variant="ghost" onClick={() => update({ eq_preset: "flat", eq_gains: EQ_PRESETS.flat.gains })} disabled={!ready || prefs.eq_preset === "flat"}>
            <RotateCcw aria-hidden /> Reset to flat
          </Button>
        }
      >
        <FormField label="Preset">
          {(control) => (
            <SelectField
              {...control}
              className="max-w-xs"
              value={prefs.eq_preset}
              onValueChange={(v) => v !== "custom" && update({ eq_preset: v, eq_gains: EQ_PRESETS[v].gains })}
              options={presetOptions}
              disabled={!ready}
            />
          )}
        </FormField>
        <div className="scrollbar-thin -mx-1 flex min-w-0 justify-between gap-2 overflow-x-auto px-1 pb-1" role="group" aria-label="Equalizer bands" data-testid="eq-bands">
          {EQ_BANDS.map((hz, i) => (
            <div key={hz} className="flex w-9 shrink-0 flex-col items-center gap-2">
              <span className="font-mono text-[0.65rem] tabular-nums text-muted-foreground">{db(prefs.eq_gains[i])}</span>
              <Slider
                orientation="vertical"
                className="h-36 min-h-36"
                min={-EQ_RANGE_DB}
                max={EQ_RANGE_DB}
                step={1}
                value={[prefs.eq_gains[i]]}
                disabled={!ready}
                onValueChange={([v]) => {
                  const gains = prefs.eq_gains.map((g, j) => (j === i ? v : g));
                  update({ eq_gains: gains, eq_preset: matchPreset(gains) });
                }}
                thumbProps={{ "aria-label": `${bandLabel(hz)} Hz`, "aria-valuetext": db(prefs.eq_gains[i]) }}
              />
              <span className="font-mono text-[0.65rem] text-muted-foreground">{bandLabel(hz)}</span>
            </div>
          ))}
        </div>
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

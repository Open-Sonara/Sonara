"use client";

import { Info } from "lucide-react";
import { useId, useState, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Skeleton } from "@/components/ui/skeleton";
import { SwitchRow } from "@/components/ui/form-field";
import { Switch } from "@/components/ui/switch";
import type { TrackEqMode } from "@/lib/api/types";
import { matchEqPreset } from "@/lib/player/sound";
import { selectCurrentEntry, usePlayerStore } from "@/stores/player-store";
import { ChainEditor } from "./chain-editor";
import { chainForPreset, useDefaultEq, useSongEq } from "./use-equalizer";

function Note({ children }: { children: ReactNode }) {
  return (
    <p className="flex items-start gap-2 rounded-xl bg-muted/60 p-3 text-[0.8rem] text-muted-foreground">
      <Info className="mt-0.5 size-3.5 shrink-0" aria-hidden />
      <span>{children}</span>
    </p>
  );
}

/** The default EQ: on/off (to compare), auto gain, and the curve. Changes are heard at once and saved. */
export function DefaultEqEditor() {
  const { eq, ready, presets, setChain, setFlags, applyPreset } = useDefaultEq();
  return (
    <div className="grid min-w-0 gap-4" data-testid="eq-default-editor">
      <div className="grid divide-y rounded-xl border px-3">
        <SwitchRow
          title="Equalizer"
          description="Turn it off to hear songs without any EQ (songs’ own EQs too), and on again to compare."
          control={(p) => <Switch {...p} checked={eq.enabled} onCheckedChange={(enabled) => setFlags({ enabled })} disabled={!ready} data-testid="eq-enabled" />}
        />
        <SwitchRow
          title="Auto gain"
          description="Lowers the level by the EQ’s highest boost, so boosts can’t clip. Applies to songs’ own EQs too."
          control={(p) => <Switch {...p} checked={eq.auto_gain} onCheckedChange={(auto_gain) => setFlags({ auto_gain })} disabled={!ready} />}
        />
      </div>
      {!eq.enabled && <Note>The equalizer is off: your changes are kept, but you won’t hear them until you turn it on.</Note>}
      <ChainEditor chain={eq} onChange={setChain} autoGain={eq.auto_gain} presetKey={matchEqPreset(eq, presets)} onApplyPreset={applyPreset} disabled={!ready} name="Default EQ" />
    </div>
  );
}

const MODES: { value: TrackEqMode; label: string; description: string }[] = [
  { value: "layer", label: "On top of the default EQ", description: "Your default EQ plays, then this song’s." },
  { value: "replace", label: "Instead of the default EQ", description: "Only this song’s EQ plays while it’s heard." },
];

function ModeChoice({ value, onChange, disabled }: { value: TrackEqMode; onChange: (mode: TrackEqMode) => void; disabled?: boolean }) {
  const id = useId();
  return (
    <RadioGroup value={value} onValueChange={(v) => onChange(v as TrackEqMode)} aria-label="How this song’s EQ is used" className="grid gap-2 sm:grid-cols-2" disabled={disabled}>
      {MODES.map((mode) => (
        <Label
          key={mode.value}
          htmlFor={`${id}-${mode.value}`}
          className="flex cursor-pointer items-start gap-3 rounded-xl border p-3 font-normal has-[[data-state=checked]]:border-brand has-[[data-state=checked]]:bg-brand/5"
        >
          <RadioGroupItem id={`${id}-${mode.value}`} value={mode.value} className="mt-0.5" />
          <span className="grid gap-0.5">
            <span className="text-sm font-medium">{mode.label}</span>
            <span className="text-xs text-muted-foreground">{mode.description}</span>
          </span>
        </Label>
      ))}
    </RadioGroup>
  );
}

/** A song's own EQ: give it one (on top of the default or instead of it), change how it's used, edit it, or remove it. */
export function SongEqEditor({ trackId, title }: { trackId: string; title: string }) {
  const { eq, failed, retry, change, create, remove } = useSongEq(trackId);
  const defaults = useDefaultEq();
  const playingThis = usePlayerStore((s) => selectCurrentEntry(s)?.track.id === trackId);
  const [newMode, setNewMode] = useState<TrackEqMode>("layer");
  const [busy, setBusy] = useState(false);

  if (eq === undefined) {
    return failed ? (
      <div role="alert" className="grid justify-items-start gap-2 rounded-xl border border-destructive/30 bg-destructive/5 p-4 text-sm">
        <p>Couldn’t check this song’s EQ. While Sonara can’t be reached, it plays with your default EQ.</p>
        <Button type="button" variant="outline" size="sm" onClick={retry}>
          Try again
        </Button>
      </div>
    ) : (
      <div className="grid gap-3" aria-busy="true" aria-label="Loading this song’s EQ">
        <Skeleton className="h-6 w-2/3" />
        <Skeleton className="h-40" />
      </div>
    );
  }

  if (eq === null) {
    return (
      <div className="grid min-w-0 gap-4" data-testid="eq-song-editor">
        <p className="text-sm">
          “{title}” uses your default EQ. Give it its own, used on top of the default or instead of it; you can change that later.
        </p>
        <ModeChoice value={newMode} onChange={setNewMode} disabled={busy} />
        <p className="text-xs text-muted-foreground">{newMode === "layer" ? "It starts flat, so the song sounds as it does now." : "It starts as a copy of your default EQ, so the song sounds as it does now."}</p>
        <div>
          <Button
            type="button"
            disabled={busy}
            onClick={async () => {
              setBusy(true);
              await create(newMode);
              setBusy(false);
            }}
          >
            {busy ? "Saving…" : "Give this song its own EQ"}
          </Button>
        </div>
        {!playingThis && <Note>Play this song to hear your changes.</Note>}
      </div>
    );
  }

  return (
    <div className="grid min-w-0 gap-4" data-testid="eq-song-editor">
      <ModeChoice value={eq.mode} onChange={(mode) => change({ mode, bands: eq.bands, preamp_db: eq.preamp_db })} />
      {!defaults.eq.enabled && <Note>The equalizer is off, so this song’s EQ isn’t heard. Turn it on in the default EQ.</Note>}
      {!playingThis && <Note>Play this song to hear your changes.</Note>}
      <ChainEditor
        key={trackId}
        chain={eq}
        onChange={(chain) => change({ mode: eq.mode, ...chain })}
        under={eq.mode === "layer" ? defaults.eq : null}
        autoGain={defaults.eq.auto_gain}
        presetKey={matchEqPreset(eq, defaults.presets)}
        onApplyPreset={(key) => {
          const chain = chainForPreset(key, defaults.presets);
          if (chain) change({ mode: eq.mode, ...chain });
        }}
        name={title}
      />
      <div className="flex flex-wrap items-center gap-2 border-t pt-3">
        <Button type="button" variant="outline" onClick={() => void remove()} data-testid="eq-song-remove">
          Use the default for this song
        </Button>
        <span className="text-xs text-muted-foreground">Removes this song’s own EQ.</span>
      </div>
    </div>
  );
}

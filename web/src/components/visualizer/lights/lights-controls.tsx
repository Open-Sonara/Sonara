"use client";

/**
 * Sonara Visualizer (Phase 44): a person's part of lights: switching them on and off, what they do now, and how they follow
 * the music. Used by the switch in the visualizer (compact) and the Lights page (everything). The server drives the lamps;
 * nothing here talks to a lamp.
 */
import { Plus, Trash2 } from "lucide-react";
import { useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Slider } from "@/components/ui/slider";
import { Switch } from "@/components/ui/switch";
import { ToneBadge } from "@/components/ui/tone-badge";
import type { UUID } from "@/lib/api/types";
import type { LightSettings, LightsAnswer } from "@/lib/viz-app/lights/types";
import { useLightsSwitch, useSaveLightSettings } from "@/lib/viz-app/lights/use-lights";
import { BASIS_WORDS, ENDED_WORDS, lightsAbsent, PAUSE_WORDS, REACT_WORDS, SESSION_LIGHT_WORDS, SHOW_WORDS, STATE_WORDS, STATUS_WORDS } from "@/lib/viz-app/lights/words";

/** Why there are no lights to switch, or null when there are. */
export function LightsPower({ answer, deviceId = null, compact = false }: { answer: LightsAnswer; deviceId?: UUID | null; compact?: boolean }) {
  const power = useLightsSwitch();
  const session = answer.session;
  const on = power.isPending ? Boolean(power.variables?.on) : session !== null;
  const names = new Map(answer.lights.map((l) => [l.id, l.name]));
  const absent = lightsAbsent(answer);
  return (
    <div className="grid gap-3">
      <SwitchRow
        className="py-0"
        title="Lights"
        // only the switch is disabled: the reason beside it has to stay readable (a faded row fails contrast)
        description={
          absent ??
          (session
            ? `${STATE_WORDS[session.state]}${session.basis ? `. ${BASIS_WORDS[session.basis]}` : ""}.${session.origin === "flow" ? " A workflow switched them on." : ""}`
            : deviceId
              ? "Lamps follow this player’s music. They go back as they were when they’re switched off."
              : "Lamps follow whatever you play. They go back as they were when they’re switched off.")
        }
        control={(p) => <Switch {...p} checked={on} disabled={absent !== null || power.isPending} onCheckedChange={(v) => power.mutate({ on: v, deviceId })} data-testid="lights-power" />}
      />
      {power.isPending && (
        <p role="status" className="text-sm text-muted-foreground">
          {power.variables?.on ? "Switching on… (up to three seconds)" : "Putting the lamps back…"}
        </p>
      )}
      {session && session.lights.length > 0 && (
        <ul className="grid gap-1 text-sm" aria-label="What each light does">
          {session.lights.map((l) => (
            <li key={l.id} className="flex flex-wrap items-baseline gap-x-2">
              <span className="font-medium">{names.get(l.id) ?? "A light"}</span>
              <span className="text-muted-foreground">{SESSION_LIGHT_WORDS[l.status]}</span>
              {l.message && !compact && <span className="basis-full text-xs text-muted-foreground">{l.message}</span>}
            </li>
          ))}
        </ul>
      )}
      {!session && answer.ended && !compact && (
        <p className="text-sm text-muted-foreground">
          Last switched off: {ENDED_WORDS[answer.ended.reason] ?? "They stopped."}
          {!answer.ended.put_back && " A lamp couldn’t be put back yet; Sonara tries again."}
        </p>
      )}
    </div>
  );
}

function percent(value: number) {
  return `${Math.round(value * 100)} %`;
}

/** A slider that saves when it's let go, and moves while it's dragged. */
function CommitSlider({ id, label, value, min, max, step, text, describedBy, onCommit }: { id: string; label: string; value: number; min: number; max: number; step: number; text(v: number): string; describedBy?: string; onCommit(v: number): void }) {
  const [moving, setMoving] = useState<number | null>(null);
  const shown = moving ?? value;
  return (
    <Slider
      id={id}
      min={min}
      max={max}
      step={step}
      value={[shown]}
      onValueChange={([v]) => setMoving(v)}
      onValueCommit={([v]) => {
        setMoving(null);
        onCommit(v);
      }}
      thumbProps={{ "aria-label": label, "aria-valuetext": text(shown), "aria-describedby": describedBy }}
    />
  );
}

export function LightsMapping({ answer, compact = false }: { answer: LightsAnswer; compact?: boolean }) {
  const id = useId();
  const save = useSaveLightSettings();
  const s = answer.settings;
  const set = (changes: Partial<LightSettings>) => save.mutate(changes);
  const maxCap = Math.max(...answer.lights.map((l) => l.max_brightness), 0.05);
  return (
    <div className="grid gap-4">
      <fieldset className="grid gap-2">
        <legend className="mb-1 text-sm font-medium">What the lamps show</legend>
        <RadioGroup value={s.show} onValueChange={(v) => set({ show: v as LightSettings["show"] })} className="grid gap-2">
          {(Object.keys(SHOW_WORDS) as LightSettings["show"][]).map((key) => (
            <Label key={key} htmlFor={`${id}-show-${key}`} className="flex cursor-pointer items-start gap-3 rounded-xl border p-3 font-normal has-[[data-state=checked]]:border-brand has-[[data-state=checked]]:bg-brand/5">
              <RadioGroupItem id={`${id}-show-${key}`} value={key} className="mt-0.5" />
              <span className="grid gap-0.5">
                <span className="text-sm font-medium">{SHOW_WORDS[key].label}</span>
                {!compact && <span className="text-xs text-muted-foreground">{SHOW_WORDS[key].help}</span>}
              </span>
            </Label>
          ))}
        </RadioGroup>
      </fieldset>
      <FormField label="Brightest" hint={`${percent(s.brightness)} at most${maxCap < 1 ? `; no light is ever brighter than its administrator allows` : ""}.`}>
        {(p) => (
          <CommitSlider id={p.id} label="Brightest" min={0.05} max={1} step={0.05} value={s.brightness} text={percent} describedBy={p["aria-describedby"]} onCommit={(v) => set({ brightness: v })} />
        )}
      </FormField>
      <SwitchRow className="py-0" title="Quiet" description="Dark and slow, for the evening." control={(p) => <Switch {...p} checked={s.quiet} onCheckedChange={(v) => set({ quiet: v })} />} />
      {!compact && (
        <>
          <FormField label="How they react">
            {(p) => (
              <Select value={s.react} onValueChange={(v) => set({ react: v as LightSettings["react"] })}>
                <SelectTrigger {...p} className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {(Object.keys(REACT_WORDS) as LightSettings["react"][]).map((key) => (
                    <SelectItem key={key} value={key}>
                      {REACT_WORDS[key].label}: {REACT_WORDS[key].help}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            )}
          </FormField>
          <FormField label="How strongly" hint={percent(s.intensity)}>
            {(p) => (
              <CommitSlider id={p.id} label="How strongly" min={0} max={1} step={0.05} value={s.intensity} text={percent} describedBy={p["aria-describedby"]} onCommit={(v) => set({ intensity: v })} />
            )}
          </FormField>
          <div className="grid gap-4 sm:grid-cols-2">
            <FormField label="Rising" hint={`${s.rise_ms} ms`}>
              {(p) => <CommitSlider id={p.id} label="Rising" min={0} max={5000} step={20} value={s.rise_ms} text={(v) => `${v} ms`} describedBy={p["aria-describedby"]} onCommit={(v) => set({ rise_ms: v })} />}
            </FormField>
            <FormField label="Falling" hint={`${s.fall_ms} ms`}>
              {(p) => <CommitSlider id={p.id} label="Falling" min={50} max={10000} step={50} value={s.fall_ms} text={(v) => `${v} ms`} describedBy={p["aria-describedby"]} onCommit={(v) => set({ fall_ms: v })} />}
            </FormField>
          </div>
          <FormField label="Colors">
            {(p) => (
              <Select value={s.colors} onValueChange={(v) => set({ colors: v as LightSettings["colors"], ...(v === "own" && s.own_colors.length === 0 ? { own_colors: ["#59c9a5", "#1f7a6d"] } : {}) })}>
                <SelectTrigger {...p} className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="song">The song’s (the picture’s, else the cover’s)</SelectItem>
                  <SelectItem value="own">My own</SelectItem>
                </SelectContent>
              </Select>
            )}
          </FormField>
          {s.colors === "own" && (
            <div className="flex flex-wrap items-center gap-2" role="group" aria-label="My own colors">
              {s.own_colors.map((c, i) => (
                <span key={i} className="flex items-center gap-1">
                  <input type="color" aria-label={`Color ${i + 1}`} value={c} onChange={(e) => set({ own_colors: s.own_colors.map((x, j) => (j === i ? e.target.value : x)) })} className="h-8 w-10 cursor-pointer rounded border bg-transparent" />
                  <Button variant="ghost" size="icon-sm" aria-label={`Remove color ${i + 1}`} onClick={() => set({ own_colors: s.own_colors.filter((_, j) => j !== i) })}>
                    <Trash2 aria-hidden />
                  </Button>
                </span>
              ))}
              {s.own_colors.length < 6 && (
                <Button variant="outline" size="sm" onClick={() => set({ own_colors: [...s.own_colors, "#ffffff"] })}>
                  <Plus aria-hidden />
                  Color
                </Button>
              )}
            </div>
          )}
          <FormField label="Gentle" hint={answer.gentle ? "Gentle now: brightness moves slowly and nothing pulses with the beat." : "Not gentle now. At most three noticeable changes a second, whatever you choose."}>
            {(p) => (
              <Select value={s.gentle === null ? "auto" : s.gentle ? "on" : "off"} onValueChange={(v) => set({ gentle: v === "auto" ? null : v === "on" })}>
                <SelectTrigger {...p} className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="auto">As my flashing setting says</SelectItem>
                  <SelectItem value="on">Always gentle</SelectItem>
                  <SelectItem value="off">Not gentle</SelectItem>
                </SelectContent>
              </Select>
            )}
          </FormField>
          <FormField label="When the music pauses">
            {(p) => (
              <Select value={s.on_pause} onValueChange={(v) => set({ on_pause: v as LightSettings["on_pause"] })}>
                <SelectTrigger {...p} className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {(Object.keys(PAUSE_WORDS) as LightSettings["on_pause"][]).map((key) => (
                    <SelectItem key={key} value={key}>
                      {PAUSE_WORDS[key]}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            )}
          </FormField>
          <fieldset className="grid gap-2">
            <legend className="mb-1 text-sm font-medium">Which lights</legend>
            <p className="text-xs text-muted-foreground">None ticked: all you may use.</p>
            {answer.lights.map((light) => (
              <label key={light.id} className="flex items-start gap-3 text-sm">
                <Checkbox
                  checked={s.use.includes(light.id)}
                  onCheckedChange={(v) => set({ use: v === true ? [...s.use, light.id] : s.use.filter((x) => x !== light.id) })}
                  className="mt-0.5"
                />
                <span className="grid gap-0.5">
                  <span className="flex flex-wrap items-center gap-2">
                    <span className="font-medium">{light.name}</span>
                    <ToneBadge tone={STATUS_WORDS[light.status].tone}>{STATUS_WORDS[light.status].label}</ToneBadge>
                    {light.in_use && <ToneBadge tone="warning">In use by somebody else</ToneBadge>}
                  </span>
                  <span className="text-xs text-muted-foreground">
                    {light.zones.length === 1 ? "One zone" : `${light.zones.length} zones`}
                    {light.follows_beats ? ", follows beats" : ""}, brightest {percent(light.max_brightness)}
                    {light.message ? `. ${light.message}` : ""}
                  </span>
                </span>
              </label>
            ))}
          </fieldset>
        </>
      )}
    </div>
  );
}

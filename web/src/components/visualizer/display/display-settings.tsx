"use client";

/**
 * Sonara Visualizer (Phase 44): what a display (`/visualizer-display`) can be told on itself: its name, the player it
 * follows, its preset, its quality, the timing against the sound, the ambient options and whether it keeps the screen on.
 * Kept in this browser only (`lib/viz-app/display/options.ts`); the Displays page can change name, player, preset and
 * brightness from afar.
 */
import { useQuery } from "@tanstack/react-query";
import { useId, useState } from "react";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Slider } from "@/components/ui/slider";
import { Switch } from "@/components/ui/switch";
import { Button } from "@/components/ui/button";
import { displaysApi, displaysKeys } from "@/lib/viz-app/displays/api";
import { BACKENDS, BACKEND_WORDS, DIM_MAX, DISPLAY_PROFILES, type DisplayAmbient, type DisplayOptions, OFFSET_MAX_MS, PROFILE_WORDS, TIMEOUT_CHOICES } from "@/lib/viz-app/display/options";
import type { DisplayView } from "@/lib/viz-app/display/runtime";
import { wakeSupport } from "@/lib/viz-app/display/wake";
import type { PresetRef } from "@/lib/viz-app/types";
import { usePresets } from "@/lib/viz-app/use-visualizer";

export type DisplayChange = Partial<Omit<DisplayOptions, "ambient">> & { ambient?: Partial<DisplayAmbient> };

const AUTO = "auto";
const PLAYER = "player";

function offsetWords(ms: number): string {
  if (ms === 0) return "With the sound";
  return ms > 0 ? `${ms} ms after the sound` : `${-ms} ms before the sound`;
}

function timeoutWords(min: number): string {
  if (min === 0) return "Never";
  return min < 60 ? `After ${min} minutes` : min === 60 ? "After an hour" : `After ${min / 60} hours`;
}

export function DisplaySettings({
  open,
  onOpenChange,
  options,
  onChange,
  view,
  canFull,
  held,
}: {
  open: boolean;
  onOpenChange(open: boolean): void;
  options: DisplayOptions;
  onChange(change: DisplayChange): void;
  view: DisplayView | null;
  canFull: boolean;
  held: boolean;
}) {
  const id = useId();
  const [name, setName] = useState(options.name);
  const [editing, setEditing] = useState(false);
  const shownName = editing ? name : options.name;
  const players = useQuery({ queryKey: displaysKeys.sessions, queryFn: ({ signal }) => displaysApi.sessions(signal), enabled: open, refetchInterval: open ? 10_000 : false });
  // A display is seen by others: presets that flash strongly aren't offered (it wouldn't show them by itself either).
  const presets = usePresets({ flashing: "mild", limit: 100 });
  const presetList = presets.data?.pages.flatMap((p) => p.items) ?? [];
  const wake = typeof window === "undefined" ? { ok: false as const, reason: "" } : wakeSupport();
  const known = players.data?.players ?? [];
  const followed = options.follow;

  const commitName = () => {
    setEditing(false);
    const clean = name.replace(/\s+/g, " ").trim().slice(0, 60);
    if (clean && clean !== options.name) onChange({ name: clean });
  };

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent side="right" className="w-full overflow-y-auto sm:max-w-md">
        <SheetHeader>
          <SheetTitle>This display</SheetTitle>
          <SheetDescription>It shows what you play on another device and never plays a sound itself. What you choose here stays in this browser.</SheetDescription>
        </SheetHeader>
        <div className="grid gap-6 px-4 pb-6">
          <FormField label="Name" hint="What the Displays page calls it.">
            {(p) => (
              <Input
                {...p}
                value={shownName}
                maxLength={60}
                onFocus={() => {
                  setName(options.name);
                  setEditing(true);
                }}
                onChange={(e) => setName(e.target.value)}
                onBlur={commitName}
                onKeyDown={(e) => {
                  if (e.key === "Enter") commitName();
                }}
              />
            )}
          </FormField>

          <FormField
            label="Follows"
            hint={players.isError ? "Your players couldn’t be listed. Whatever plays is followed meanwhile." : "A player that is off is followed again once it plays."}
          >
            {(p) => (
              <Select value={followed ?? AUTO} onValueChange={(v) => onChange({ follow: v === AUTO ? null : v })}>
                <SelectTrigger {...p} className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={AUTO}>Whatever plays</SelectItem>
                  {known.map((player) => (
                    <SelectItem key={player.session} value={player.session}>
                      {player.name}
                      {player.playing ? " (playing)" : player.online ? "" : " (off)"}
                    </SelectItem>
                  ))}
                  {followed && !known.some((player) => player.session === followed) && (
                    <SelectItem value={followed}>{view?.snapshot.session?.session === followed ? view.snapshot.session.name : "The chosen player (not on now)"}</SelectItem>
                  )}
                </SelectContent>
              </Select>
            )}
          </FormField>

          <FormField
            label="Picture"
            hint={
              <>
                <span className="block">Presets that flash strongly aren’t offered here: a display is seen by others.</span>
                {view?.preset.note && <span className="mt-1 block text-foreground">{view.preset.note}</span>}
              </>
            }
          >
            {(p) => (
              <Select value={options.preset ?? PLAYER} onValueChange={(v) => onChange({ preset: v === PLAYER ? null : (v as PresetRef) })}>
                <SelectTrigger {...p} className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={PLAYER}>What the player shows</SelectItem>
                  {presetList.map((preset) => (
                    <SelectItem key={preset.ref} value={preset.ref}>
                      {preset.name}
                    </SelectItem>
                  ))}
                  {options.preset && !presetList.some((preset) => preset.ref === options.preset) && <SelectItem value={options.preset}>{view?.preset.ref === options.preset ? (view.preset.name ?? options.preset) : "The chosen preset"}</SelectItem>}
                </SelectContent>
              </Select>
            )}
          </FormField>

          <fieldset className="grid gap-2">
            <legend className="mb-1 text-sm font-medium">Quality on this screen</legend>
            <RadioGroup value={options.profile} onValueChange={(v) => onChange({ profile: v as DisplayOptions["profile"] })} className="grid gap-2">
              {DISPLAY_PROFILES.map((profile) => (
                <Label key={profile} htmlFor={`${id}-${profile}`} className="flex cursor-pointer items-start gap-3 rounded-xl border p-3 font-normal has-[[data-state=checked]]:border-brand has-[[data-state=checked]]:bg-brand/5">
                  <RadioGroupItem id={`${id}-${profile}`} value={profile} className="mt-0.5" />
                  <span className="grid gap-0.5">
                    <span className="text-sm font-medium">{PROFILE_WORDS[profile].label}</span>
                    <span className="text-xs text-muted-foreground">{PROFILE_WORDS[profile].help}</span>
                  </span>
                </Label>
              ))}
            </RadioGroup>
            {view?.stage?.lite && <p className="text-xs text-muted-foreground">{view.stage.lite}</p>}
          </fieldset>

          <FormField label="Drawing" hint="Automatic picks what this screen does best.">
            {(p) => (
              <Select value={options.backend} onValueChange={(v) => onChange({ backend: v as DisplayOptions["backend"] })}>
                <SelectTrigger {...p} className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {BACKENDS.map((backend) => (
                    <SelectItem key={backend} value={backend}>
                      {BACKEND_WORDS[backend]}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            )}
          </FormField>

          <FormField label="Timing" hint={`${offsetWords(options.sync_offset_ms)}. Move it when the picture is early or late against what you hear.`}>
            {(p) => (
              <div className="flex items-center gap-3">
                <Slider
                  id={p.id}
                  min={-OFFSET_MAX_MS}
                  max={OFFSET_MAX_MS}
                  step={10}
                  value={[options.sync_offset_ms]}
                  onValueChange={([v]) => onChange({ sync_offset_ms: v })}
                  thumbProps={{ "aria-label": "Timing", "aria-valuetext": offsetWords(options.sync_offset_ms), "aria-describedby": p["aria-describedby"] }}
                />
                <Button variant="outline" size="sm" disabled={options.sync_offset_ms === 0} onClick={() => onChange({ sync_offset_ms: 0 })}>
                  Reset
                </Button>
              </div>
            )}
          </FormField>

          <FormField label="Brightness" hint={`${Math.round(options.brightness * 100)} %. The Displays page can change it too.`}>
            {(p) => (
              <Slider
                id={p.id}
                min={0.1}
                max={1}
                step={0.05}
                value={[options.brightness]}
                onValueChange={([v]) => onChange({ brightness: v })}
                thumbProps={{ "aria-label": "Brightness", "aria-valuetext": `${Math.round(options.brightness * 100)} %`, "aria-describedby": p["aria-describedby"] }}
              />
            )}
          </FormField>

          <fieldset className="grid gap-4">
            <legend className="mb-1 text-sm font-medium">Around the picture</legend>
            <SwitchRow className="py-0" title="Clock" description="The time in a corner." control={(p) => <Switch {...p} checked={options.ambient.clock} onCheckedChange={(v) => onChange({ ambient: { clock: v } })} />} />
            <SwitchRow
              className="py-0"
              title="Move text a little"
              description="Text and the clock move a few pixels every few minutes, so nothing burns into the screen."
              control={(p) => <Switch {...p} checked={options.ambient.shift} onCheckedChange={(v) => onChange({ ambient: { shift: v } })} />}
            />
            <FormField label="Dim the picture" hint={options.ambient.dim === 0 ? "Not dimmed." : `${Math.round(options.ambient.dim * 100)} % darker.`}>
              {(p) => (
                <Slider
                  id={p.id}
                  min={0}
                  max={DIM_MAX}
                  step={0.05}
                  value={[options.ambient.dim]}
                  onValueChange={([v]) => onChange({ ambient: { dim: v } })}
                  thumbProps={{ "aria-label": "Dim the picture", "aria-valuetext": `${Math.round(options.ambient.dim * 100)} %`, "aria-describedby": p["aria-describedby"] }}
                />
              )}
            </FormField>
            <FormField label="Go dark without music" hint="The screen turns black when nothing has played for this long, and wakes when music plays or it’s touched.">
              {(p) => (
                <Select value={String(options.ambient.timeout_min)} onValueChange={(v) => onChange({ ambient: { timeout_min: Number(v) } })}>
                  <SelectTrigger {...p} className="w-full">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {TIMEOUT_CHOICES.map((min) => (
                      <SelectItem key={min} value={String(min)}>
                        {timeoutWords(min)}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              )}
            </FormField>
          </fieldset>

          <SwitchRow
            className="py-0"
            title="Keep the screen on"
            description={wake.ok ? (options.keep_awake ? (held ? "The screen stays on now." : "Only while music plays and this page is shown.") : "While music plays, the screen doesn’t go to sleep.") : wake.reason}
            disabled={!wake.ok}
            control={(p) => <Switch {...p} checked={wake.ok && options.keep_awake} disabled={!wake.ok} onCheckedChange={(v) => onChange({ keep_awake: v })} />}
          />

          {!canFull && <p className="text-sm text-muted-foreground">This browser can’t show the page in full screen by itself. Use its own full-screen view, or add the page to the home screen.</p>}

          <p className="text-sm text-muted-foreground">
            Every screen that follows you is on{" "}
            <a href="/visualizer/displays" className="rounded-sm font-medium text-foreground underline underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-ring">
              Displays and overlays
            </a>
            , where you can end it.
          </p>
        </div>
      </SheetContent>
    </Sheet>
  );
}

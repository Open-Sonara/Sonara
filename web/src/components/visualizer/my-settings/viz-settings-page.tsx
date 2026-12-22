"use client";

/**
 * Sonara Visualizer (Phase 44): your settings (`/visualizer/settings`): the switch, how a picture starts, its look,
 * accessibility, this device (profile, test, sync, ambient), privacy and what is counted. Your settings hold on every
 * device (`PATCH /visualizer/settings`); "This device" only here (`PUT /visualizer/settings/devices/{id}`). Every change
 * is saved at once and the open picture takes it on.
 */
import { Plus, X } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { PageIntro, SettingsSection } from "@/components/settings/settings-section";
import { useReducedMotion } from "@/lib/timemachine/motion";
import { vizBuilt } from "@/lib/viz-app/nav";
import type { VizPalette, VizSettings } from "@/lib/viz-app/types";
import { useVizCapabilities, useVizSettings, vizIsOn } from "@/lib/viz-app/use-visualizer";
import { useVizDevice } from "../player/use-viz";
import { STRONG_WARNING } from "../player/viz-dialogs";
import { usePlayerPresets } from "../player/viz-presets";
import { DeviceSection } from "./device-section";
import { ChoiceRow, percent, SliderRow, times, useSaveSettings } from "./setting-parts";
import { PrivacySection } from "./privacy-section";

const AUTO = "auto";

const PALETTE_SOURCES: { value: VizPalette["source"]; label: string }[] = [
  { value: "preset", label: "The preset’s own colors" },
  { value: "artwork", label: "From the cover" },
  { value: "playlist", label: "From the playlist or collection that plays" },
  { value: "theme", label: "From Sonara’s theme" },
  { value: "genre", label: "By the song’s genre" },
  { value: "time", label: "By the time of day" },
  { value: "procedural", label: "Made up for each song" },
  { value: "custom", label: "My own colors" },
];

const DEFAULT_COLORS = ["#6d5dfc", "#22d3ee"];

function Section({ id, title, description, children }: { id: string; title: string; description?: string; children: React.ReactNode }) {
  return (
    <SettingsSection id={id} title={title} description={description}>
      <div className="grid gap-5">{children}</div>
    </SettingsSection>
  );
}

function StartSection({ settings }: { settings: VizSettings }) {
  const { apply } = useSaveSettings();
  const { items, query } = usePlayerPresets();
  const device = useVizDevice();
  const options = [{ value: AUTO, label: "Sonara’s choice for each song" }, ...items.map((p) => ({ value: p.ref, label: p.name }))];
  if (settings.start_preset && !items.some((p) => p.ref === settings.start_preset)) options.push({ value: settings.start_preset, label: "A preset that isn’t in your list any more" });
  return (
    <Section id="viz-start" title="Starting" description="What a picture shows when it opens, and how long your own choice holds.">
      <FormField label="Start with" hint="Sonara’s choice follows your rules, the theme and what you used last.">
        {(c) => (
          <SelectField
            {...c}
            className="max-w-sm"
            value={settings.start_preset ?? AUTO}
            onValueChange={(v) => apply({ start_preset: v === AUTO ? null : v })}
            options={options}
            disabled={query.isPending}
          />
        )}
      </FormField>
      <ChoiceRow
        label="A preset you choose holds"
        value={settings.keep_choice}
        onChange={(keep_choice) => apply({ keep_choice })}
        choices={[
          { value: "song", label: "For this song", description: "The next song gets Sonara’s choice again." },
          { value: "session", label: "Until you close the tab" },
          { value: "always", label: "Until you choose another" },
        ]}
        testId="viz-keep-choice"
      />
      <ChoiceRow
        label="The Visualizer button opens"
        value={device.settings.open_as}
        onChange={(open_as) => device.save.mutate({ ...device.settings, open_as })}
        choices={[
          { value: "view", label: "In the full-screen player", description: "In place of the cover, with the controls under it." },
          { value: "immersive", label: "Immersive", description: "The picture on the whole screen." },
          { value: "ambient", label: "Ambient", description: "Calm and dim, for a screen in the background." },
        ]}
        testId="viz-open-as"
      />
      {vizBuilt("rules") && (
        <SwitchRow
          className="py-0"
          title="Follow my rules"
          description="Rules choose presets by what plays (a genre, a playlist, the time). Off: they wait until you switch them on again."
          control={(c) => <Switch {...c} checked={settings.rules_enabled} onCheckedChange={(rules_enabled) => apply({ rules_enabled })} />}
        />
      )}
    </Section>
  );
}

function Colors({ palette }: { palette: VizPalette }) {
  const { apply } = useSaveSettings();
  const [colors, setColors] = useState(palette.colors.length >= 2 ? palette.colors : DEFAULT_COLORS);
  const save = (next: string[]) => {
    setColors(next);
    apply({ palette: { colors: next } });
  };
  return (
    <fieldset className="grid gap-2">
      <legend className="pb-2 text-sm font-medium">My colors</legend>
      <div className="flex flex-wrap items-center gap-2">
        {colors.map((color, i) => (
          <div key={i} className="flex items-center gap-1 rounded-lg border p-1">
            <input
              type="color"
              value={color}
              aria-label={`Color ${i + 1}`}
              onChange={(e) => setColors(colors.map((c, j) => (j === i ? e.target.value : c)))}
              onBlur={() => apply({ palette: { colors } })}
              className="size-8 cursor-pointer rounded border-0 bg-transparent p-0"
            />
            {colors.length > 2 && (
              <Button variant="ghost" size="icon-xs" aria-label={`Remove color ${i + 1}`} onClick={() => save(colors.filter((_, j) => j !== i))}>
                <X aria-hidden />
              </Button>
            )}
          </div>
        ))}
        {colors.length < 6 && (
          <Button variant="outline" size="sm" onClick={() => save([...colors, colors.at(-1) ?? "#ffffff"])}>
            <Plus aria-hidden /> Add a color
          </Button>
        )}
      </div>
    </fieldset>
  );
}

function LookSection({ settings }: { settings: VizSettings }) {
  const { apply } = useSaveSettings();
  const on = vizIsOn(useVizSettings().data) === true;
  const capabilities = useVizCapabilities(on);
  const { palette, lyrics } = settings;
  const categories = capabilities.data?.categories ?? [];
  return (
    <Section id="viz-look" title="Look" description="What every picture takes on, whichever preset shows.">
      <FormField label="Colors" hint={palette.locked ? "Kept: rules and workflows don’t change them." : "Rules and workflows may choose other colors for a song."}>
        {(c) => (
          <SelectField
            {...c}
            className="max-w-sm"
            value={palette.source}
            onValueChange={(source) => apply({ palette: source === "custom" && palette.colors.length < 2 ? { source, colors: DEFAULT_COLORS } : { source } })}
            options={PALETTE_SOURCES}
            data-testid="viz-palette-source"
          />
        )}
      </FormField>
      {palette.source === "custom" && <Colors key={palette.colors.join()} palette={palette} />}
      {palette.source !== "preset" && (
        <ChoiceRow
          label="The colors"
          value={palette.behavior}
          onChange={(behavior) => apply({ palette: { behavior } })}
          choices={[
            { value: "fixed", label: "Stay as they are" },
            { value: "rotate", label: "Change slowly" },
            { value: "beat", label: "Change with the beat", description: "Beats are estimated from the sound." },
          ]}
        />
      )}
      <ChoiceRow
        label="Shades"
        value={palette.look}
        onChange={(look) => apply({ palette: { look } })}
        choices={[
          { value: "normal", label: "As they come" },
          { value: "monochrome", label: "One color in shades" },
          { value: "high_contrast", label: "High contrast", description: "Light against dark, also for text." },
        ]}
        testId="viz-palette-look"
      />
      <SwitchRow
        className="py-0"
        title="Keep my colors"
        description="Rules and workflows don’t change them."
        control={(c) => <Switch {...c} checked={palette.locked} onCheckedChange={(locked) => apply({ palette: { locked } })} />}
      />
      <ChoiceRow
        label="Title and artist over the picture"
        value={settings.track_info}
        onChange={(track_info) => apply({ track_info })}
        choices={[
          { value: "change", label: "When a song starts", description: "For a few seconds." },
          { value: "always", label: "Always" },
          { value: "off", label: "Never", description: "Also hides them in presets that show them." },
        ]}
      />
      <SwitchRow
        className="py-0"
        title="Covers move with the music"
        description="Off: covers stand still and backgrounds don’t drift."
        control={(c) => <Switch {...c} checked={settings.artwork_motion} onCheckedChange={(artwork_motion) => apply({ artwork_motion })} />}
      />
      <SwitchRow
        className="py-0"
        title="Lyrics over the picture"
        description="Where the song has lyrics. Presets with lyrics of their own show them anyway; L switches them off for a picture."
        control={(c) => <Switch {...c} checked={lyrics.on} onCheckedChange={(on) => apply({ lyrics: { on } })} data-testid="viz-lyrics-on" />}
      />
      {lyrics.on && (
        <div className="grid gap-5 border-l-2 pl-4">
          <ChoiceRow
            label="Lyrics as"
            value={lyrics.style}
            onChange={(style) => apply({ lyrics: { style } })}
            choices={[
              { value: "line", label: "One line, like subtitles" },
              { value: "words", label: "A few lines, the sung word lit", description: "Word by word where the lyrics have word timings." },
              { value: "scroll", label: "Scrolling" },
            ]}
          />
          <ChoiceRow
            label="Where"
            value={lyrics.position}
            onChange={(position) => apply({ lyrics: { position } })}
            choices={[
              { value: "top", label: "At the top" },
              { value: "middle", label: "In the middle" },
              { value: "bottom", label: "At the bottom" },
            ]}
          />
          <SliderRow label="Size" value={lyrics.size} min={0.5} max={2.5} step={0.1} format={times} onCommit={(size) => apply({ lyrics: { size } })} />
          <SwitchRow
            className="py-0"
            title="On a dark band"
            description="Easier to read over bright pictures."
            control={(c) => <Switch {...c} checked={lyrics.background} onCheckedChange={(background) => apply({ lyrics: { background } })} />}
          />
        </div>
      )}
      {categories.length > 0 && (
        <fieldset className="grid gap-2">
          <legend className="pb-1 text-sm font-medium">Kinds of presets</legend>
          <p className="text-[0.8rem] text-muted-foreground">A kind that is off is left out of lists, rotations and Sonara’s choice. You can still choose one of its presets yourself.</p>
          <div className="grid gap-2 sm:grid-cols-2">
            {categories.map((category) => {
              const id = `viz-category-${category.id}`;
              const shown = !settings.disabled_categories.includes(category.id);
              return (
                <div key={category.id} className="flex items-start gap-2.5">
                  <Checkbox
                    id={id}
                    checked={shown}
                    onCheckedChange={(checked) =>
                      apply({ disabled_categories: checked ? settings.disabled_categories.filter((c) => c !== category.id) : [...settings.disabled_categories, category.id] })
                    }
                    aria-describedby={category.description ? `${id}-d` : undefined}
                    className="mt-0.5"
                  />
                  <div className="grid gap-0.5">
                    <Label htmlFor={id} className="text-sm font-normal">
                      {category.label}
                    </Label>
                    {category.description && (
                      <p id={`${id}-d`} className="text-[0.8rem] text-muted-foreground">
                        {category.description}
                      </p>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        </fieldset>
      )}
    </Section>
  );
}

function SafetySection({ settings }: { settings: VizSettings }) {
  const { apply } = useSaveSettings();
  const device = useVizDevice();
  const systemReduced = useReducedMotion();
  const [asking, setAsking] = useState<"full" | "strong" | null>(null);
  const { safety } = settings;
  const allowStrong = async () => {
    await device.save.mutateAsync({ ...device.settings, strong_allowed: true });
  };
  return (
    <Section id="viz-safety" title="Accessibility" description="Limits every picture keeps: in the player, on displays and in recordings.">
      <ChoiceRow
        label="Flashing"
        value={safety.flashing === "full" && !device.settings.strong_allowed ? "standard" : safety.flashing}
        onChange={(flashing) => (flashing === "full" && !device.settings.strong_allowed ? setAsking("full") : apply({ safety: { flashing } }))}
        choices={[
          { value: "reduced", label: "Reduced", description: "Large areas only ever change slowly." },
          { value: "standard", label: "Limited", description: "Large flashes are kept under three a second." },
          { value: "full", label: "Not limited", description: "As the preset draws it. Only on devices where you allowed strong flashing." },
        ]}
        testId="viz-flashing"
      />
      <SwitchRow
        className="py-0"
        title="Allow strong flashing on this device"
        description="Presets marked with strong flashing may show here without asking first."
        control={(c) => (
          <Switch
            {...c}
            checked={device.settings.strong_allowed}
            onCheckedChange={(on) => (on ? setAsking("strong") : device.save.mutate({ ...device.settings, strong_allowed: false }))}
            data-testid="viz-strong-allowed"
          />
        )}
      />
      <SwitchRow
        className="py-0"
        title="Reduced motion"
        description={
          systemReduced
            ? "Your device asks for reduced motion, so pictures already move slowly and don’t flash here."
            : "Pictures move slowly, nothing shakes, and presets change by fading. Your device’s own setting counts too."
        }
        control={(c) => <Switch {...c} checked={safety.motion === "reduced" || systemReduced} disabled={systemReduced} onCheckedChange={(on) => apply({ safety: { motion: on ? "reduced" : "standard" } })} />}
      />
      <SliderRow label="Brightness" hint="At most this bright." value={safety.brightness} min={0.1} max={1} step={0.05} format={percent} onCommit={(brightness) => apply({ safety: { brightness } })} testId="viz-brightness" />
      <SliderRow label="Contrast" value={safety.contrast} min={0.5} max={1.5} step={0.05} format={percent} onCommit={(contrast) => apply({ safety: { contrast } })} />
      <SliderRow label="Intensity" hint="How strongly pictures react to the music." value={safety.intensity} min={0} max={1} step={0.05} format={percent} onCommit={(intensity) => apply({ safety: { intensity } })} testId="viz-intensity" />
      <SliderRow label="Speed" hint="Times the preset’s own speed." value={safety.speed} min={0.1} max={2} step={0.05} format={times} onCommit={(speed) => apply({ safety: { speed } })} />
      <ConfirmDialog
        open={asking !== null}
        onOpenChange={(open) => !open && setAsking(null)}
        title={asking === "full" ? "Switch the flash limiter off on this device?" : "Allow strong flashing on this device?"}
        description={`${STRONG_WARNING}${asking === "full" ? " Without the limiter, pictures flash as their presets draw them." : ""}`}
        confirmLabel={asking === "full" ? "Switch it off" : "Allow it"}
        onConfirm={async () => {
          await allowStrong();
          if (asking === "full") apply({ safety: { flashing: "full" } });
        }}
      />
    </Section>
  );
}

function OnSwitch({ settings, serverOn }: { settings: VizSettings; serverOn: boolean }) {
  const { apply, pending } = useSaveSettings();
  return (
    <SettingsSection id="viz-on" title="Visualizer">
      {serverOn ? (
        <SwitchRow
          className="py-0"
          title="Show the visualizer"
          description="Off: no Visualizer button in the player and no pictures on any of your devices. Your presets and settings are kept."
          control={(c) => <Switch {...c} checked={settings.enabled} disabled={pending} onCheckedChange={(enabled) => apply({ enabled })} data-testid="viz-enabled" />}
        />
      ) : (
        <p className="text-sm text-muted-foreground">The visualizer is off for everyone on this server. An administrator can turn it on in the server’s settings.</p>
      )}
    </SettingsSection>
  );
}

export function VizSettingsPage() {
  const query = useVizSettings();
  if (query.isPending) return <Skeleton className="h-96 rounded-2xl" />;
  if (!query.data) return <ErrorState error={query.error} title="Couldn’t load your visualizer settings" onRetry={() => void query.refetch()} />;
  const { settings, server_enabled } = query.data;
  const on = server_enabled && settings.enabled;
  return (
    <div className="grid min-w-0 gap-6" data-testid="viz-settings">
      <PageIntro title="Settings" description="How pictures look and run for you. Changes are saved at once and an open picture takes them on." />
      <OnSwitch settings={settings} serverOn={server_enabled} />
      {on && (
        <>
          <StartSection settings={settings} />
          <LookSection settings={settings} />
          <SafetySection settings={settings} />
          <DeviceSection />
          <PrivacySection settings={settings} />
        </>
      )}
    </div>
  );
}

"use client";

/**
 * Sonara Visualizer (Phase 44): "This device": how pictures run here. The profile (with the numbers measured now and a
 * ten-second test that proposes one), the way of drawing, presets that stopped too often here, the sync with the speakers
 * (the latency tool of the lyrics editor), keeping the screen on and ambient mode. Saved for this device only.
 * The profiles' words come from the engine's quality module, loaded with `import()` like the rest of the engine.
 */
import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { SettingsSection } from "@/components/settings/settings-section";
import { LatencyCalibration } from "@/components/lyrics/latency-calibration";
import type { QualitySettings } from "@/lib/visualizer/render/quality";
import { wakeLockSupport, type Measured } from "@/lib/viz-app/device";
import { loadVizSession, useVizPlayer, vizSessionLoaded } from "@/lib/viz-app/player";
import type { PresetRef, VizDeviceSettings, VizProfile, VizQuality } from "@/lib/viz-app/types";
import { useVizDevice } from "../player/use-viz";
import { BACKEND_NAMES, useVizStats } from "../player/viz-info";
import { usePlayerPresets } from "../player/viz-presets";
import { ChoiceRow, percent, SliderRow, times } from "./setting-parts";

type QualityModule = typeof import("@/lib/visualizer/render/quality");

function useQualityModule(): QualityModule | null {
  const [mod, setMod] = useState<QualityModule | null>(null);
  useEffect(() => {
    let alive = true;
    void import("@/lib/visualizer/render/quality").then(
      (m) => alive && setMod(m),
      () => undefined,
    );
    return () => {
      alive = false;
    };
  }, []);
  return mod;
}

/** The engine's quality in the API's spelling. */
export function toApiQuality(q: QualitySettings): VizQuality {
  return {
    max_fps: q.maxFps,
    scale: q.scale,
    max_ratio: q.maxRatio,
    max_pixels: q.maxPixels,
    particles: q.particles,
    texture_size: q.textureSize,
    shader_steps: q.shaderSteps,
    effects: q.effects,
    fft_size: q.fftSize as VizQuality["fft_size"],
    analysis_rate: q.analysisRate,
    antialias: q.antialias,
    detail_3d: q.detail3d,
    live_transitions: q.liveTransitions,
  };
}

const TIMEOUTS = [
  { value: "0", label: "Never" },
  { value: "15", label: "After 15 minutes" },
  { value: "30", label: "After 30 minutes" },
  { value: "60", label: "After an hour" },
  { value: "120", label: "After 2 hours" },
  { value: "240", label: "After 4 hours" },
  { value: "480", label: "After 8 hours" },
  { value: "720", label: "After 12 hours" },
];

const EFFECTS = ["None", "The cheap ones", "All", "All at full resolution"];

/** The picture's size at most, in pixels (the profiles' own values among them). */
const PIXELS = [
  { value: 500_000, label: "0.5 million" },
  { value: 700_000, label: "0.7 million" },
  { value: 1_000_000, label: "1 million (about HD)" },
  { value: 2_100_000, label: "2.1 million (Full HD)" },
  { value: 4_200_000, label: "4.2 million" },
  { value: 8_400_000, label: "8.4 million (4K)" },
  { value: 16_800_000, label: "16.8 million" },
  { value: 33_000_000, label: "33 million (8K)" },
];
const TEXTURES = [256, 512, 1024, 2048, 4096, 8192];
const FFT_SIZES: VizQuality["fft_size"][] = [512, 1024, 2048, 4096, 8192, 16384];

/** A select's choices, with the stored value among them when it's none of the usual ones. */
function choicesWith(options: { value: number; label: string }[], value: number, label: (v: number) => string): { value: string; label: string }[] {
  const all = options.some((o) => o.value === value) ? options : [...options, { value, label: label(value) }].sort((a, b) => a.value - b.value);
  return all.map((o) => ({ value: String(o.value), label: o.label }));
}

const pixelsLabel = (v: number) => `${Number((v / 1_000_000).toFixed(1)).toLocaleString()} million`;

function describe(m: Measured): string {
  const backend = BACKEND_NAMES[m.backend ?? ""] ?? "nothing";
  return `${Math.round(m.fps)} frames a second, ${m.frameMs.toFixed(1)} ms a frame${m.gpuMs !== null ? ` (${m.gpuMs.toFixed(1)} ms on the graphics card)` : ""}, drawn with ${backend}${m.software ? " on the processor" : ""}`;
}

/** Ten seconds at High in a small box, then what this device managed and the profile that fits. */
function DeviceTest({ labels, onUse }: { labels: Record<string, string>; onUse: (profile: VizProfile) => void }) {
  const box = useRef<HTMLDivElement>(null);
  const [state, setState] = useState<{ kind: "idle" } | { kind: "running"; left: number } | { kind: "done"; measured: Measured; proposal: VizProfile } | { kind: "failed"; message: string }>({ kind: "idle" });
  const run = async () => {
    setState({ kind: "running", left: 10 });
    // The box is on the page from the first render of "running".
    await new Promise((done) => requestAnimationFrame(done));
    const element = box.current;
    if (!element) return setState({ kind: "failed", message: "The test couldn’t start." });
    try {
      const { vizSession } = await loadVizSession();
      const { measured, proposal } = await vizSession().test(element, 10, (left) => setState({ kind: "running", left }));
      setState({ kind: "done", measured, proposal });
    } catch (error) {
      setState({ kind: "failed", message: error instanceof Error && error.message ? error.message : "The test couldn’t run in this browser." });
    }
  };
  return (
    <div className="grid gap-3" data-testid="viz-device-test">
      {state.kind === "running" && (
        <div className="grid gap-2">
          <div ref={box} role="img" aria-label="The test picture" className="relative aspect-video w-full max-w-sm overflow-hidden rounded-xl bg-black [&>*]:absolute [&>*]:inset-0 [&>*]:size-full" />
          <p className="text-sm text-muted-foreground" role="status">
            Measuring… {state.left} {state.left === 1 ? "second" : "seconds"} left. The music isn’t affected.
          </p>
        </div>
      )}
      {state.kind === "done" && (
        <div className="grid gap-2 rounded-xl border p-3 text-sm" role="status" data-testid="viz-test-result">
          <p>At High, this device managed {describe(state.measured)}.</p>
          <p>
            <span className="font-medium">{labels[state.proposal] ?? state.proposal}</span> fits it best.
          </p>
          <div>
            <Button size="sm" onClick={() => onUse(state.proposal)} data-testid="viz-use-proposal">
              Use {labels[state.proposal] ?? state.proposal}
            </Button>
          </div>
        </div>
      )}
      {state.kind === "failed" && (
        <p className="text-sm text-destructive" role="alert">
          {state.message}
        </p>
      )}
      <div>
        <Button variant="outline" size="sm" onClick={() => void run()} disabled={state.kind === "running"} data-testid="viz-run-test">
          {state.kind === "done" || state.kind === "failed" ? "Test again" : "Test this device (10 seconds)"}
        </Button>
      </div>
    </div>
  );
}

function Blocked() {
  const blocked = useVizPlayer((s) => s.blocked);
  const { items } = usePlayerPresets();
  useEffect(() => {
    void loadVizSession()
      .then(({ vizSession }) => vizSession().blockedPresets())
      .catch(() => undefined);
  }, []);
  if (!blocked.length) return null;
  const name = (ref: PresetRef) => items.find((p) => p.ref === ref)?.name ?? (ref.startsWith("builtin:") ? ref.slice(8) : "A preset of yours");
  return (
    <div className="grid gap-2" data-testid="viz-blocked">
      <p className="text-sm font-medium">Stopped too often here</p>
      <p className="text-[0.8rem] text-muted-foreground">These presets stopped three times on this device, so they don’t start by themselves any more. You can still choose them.</p>
      <ul className="grid gap-1">
        {blocked.map((ref) => (
          <li key={ref} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border px-3 py-2 text-sm">
            <span className="min-w-0 truncate">{name(ref)}</span>
            <Button
              variant="outline"
              size="sm"
              onClick={() =>
                void loadVizSession()
                  .then(({ vizSession }) => vizSession().forgive(ref))
                  .catch(() => undefined)
              }
            >
              Let it start again
            </Button>
          </li>
        ))}
      </ul>
    </div>
  );
}

function Sync({ device, save }: { device: VizDeviceSettings; save: (s: VizDeviceSettings) => void }) {
  const [measuring, setMeasuring] = useState(false);
  const basis = useVizPlayer((s) => s.basis);
  return (
    <div className="grid gap-3">
      <SliderRow
        label="Picture and sound"
        hint="Later when the picture comes before the sound (Bluetooth speakers), earlier when it comes after. The delay this browser reports is already taken off."
        value={device.sync_offset_ms}
        min={-500}
        max={500}
        step={10}
        format={(v) => (v === 0 ? "In step" : v > 0 ? `${v} ms later` : `${-v} ms earlier`)}
        onCommit={(sync_offset_ms) => save({ ...device, sync_offset_ms })}
        testId="viz-sync-offset"
      />
      {measuring ? (
        <LatencyCalibration
          markKey="KeyM"
          uses="Sonara takes the delay it measures as the picture’s, apart from what this browser already reports."
          onDone={(ms) => {
            setMeasuring(false);
            if (ms === null) return;
            // What the browser reports is waited for already: only the rest goes into the setting.
            const reported = basis?.kind === "live" ? Math.max(0, basis.delayMs - device.sync_offset_ms) : 0;
            save({ ...device, sync_offset_ms: Math.max(-500, Math.min(500, Math.round((ms - reported) / 10) * 10)) });
          }}
        />
      ) : (
        <div>
          <Button variant="outline" size="sm" onClick={() => setMeasuring(true)}>
            Measure it
          </Button>
        </div>
      )}
    </div>
  );
}

export function CustomQuality({ device, save, quality }: { device: VizDeviceSettings; save: (s: VizDeviceSettings) => void; quality: VizQuality }) {
  const set = (changes: Partial<VizQuality>) => save({ ...device, quality: { ...quality, ...changes } });
  return (
    <div className="grid gap-5 border-l-2 pl-4" data-testid="viz-custom-quality">
      <SliderRow label="Frames a second, at most" value={quality.max_fps} min={10} max={240} step={1} format={(v) => String(Math.round(v))} onCommit={(max_fps) => set({ max_fps: Math.round(max_fps) })} />
      <SliderRow label="Resolution" hint="Of the screen’s own." value={quality.scale} min={0.25} max={1} step={0.05} format={percent} onCommit={(scale) => set({ scale })} />
      <SliderRow
        label="Sharpness on dense screens, at most"
        hint="Pixels for each point of the screen, on screens that have more than one (high-DPI, Retina). More is sharper and costs more."
        value={quality.max_ratio}
        min={0.5}
        max={4}
        step={0.25}
        format={times}
        onCommit={(max_ratio) => set({ max_ratio })}
        testId="viz-custom-max-ratio"
      />
      <FormField label="Picture size, at most" hint="In pixels. A larger window shows a softer picture beyond this.">
        {(c) => (
          <SelectField
            {...c}
            className="max-w-xs"
            value={String(quality.max_pixels)}
            onValueChange={(v) => set({ max_pixels: Number(v) })}
            options={choicesWith(PIXELS, quality.max_pixels, pixelsLabel)}
            data-testid="viz-custom-max-pixels"
          />
        )}
      </FormField>
      <SliderRow label="Particles, at most" value={quality.particles} min={0} max={300_000} step={500} format={(v) => Math.round(v).toLocaleString()} onCommit={(particles) => set({ particles: Math.round(particles) })} />
      <SliderRow label="Effects" value={quality.effects} min={0} max={3} step={1} format={(v) => EFFECTS[Math.round(v)] ?? ""} onCommit={(effects) => set({ effects: Math.round(effects) })} />
      <SliderRow label="Detail of 3D scenes" value={quality.detail_3d} min={0} max={1} step={0.05} format={percent} onCommit={(detail_3d) => set({ detail_3d })} />
      <SliderRow
        label="Detail of drawn effects"
        hint="How finely shader scenes, gradients and auroras are worked out. Over 100 % costs a lot."
        value={quality.shader_steps}
        min={0.25}
        max={2}
        step={0.05}
        format={percent}
        onCommit={(shader_steps) => set({ shader_steps })}
        testId="viz-custom-shader-steps"
      />
      <FormField label="Images in the picture, at most" hint="The size covers and images are drawn at, in pixels on their longer side.">
        {(c) => (
          <SelectField
            {...c}
            className="max-w-xs"
            value={String(quality.texture_size)}
            onValueChange={(v) => set({ texture_size: Number(v) })}
            options={choicesWith(
              TEXTURES.map((t) => ({ value: t, label: `${t.toLocaleString()} px` })),
              quality.texture_size,
              (t) => `${t.toLocaleString()} px`,
            )}
            data-testid="viz-custom-texture-size"
          />
        )}
      </FormField>
      <FormField label="Detail of the sound" hint="How finely the music is split into frequencies. Finer shows more of it and reacts a little later.">
        {(c) => (
          <SelectField
            {...c}
            className="max-w-xs"
            value={String(quality.fft_size)}
            onValueChange={(v) => set({ fft_size: Number(v) as VizQuality["fft_size"] })}
            options={FFT_SIZES.map((n, i) => ({ value: String(n), label: `${(n / 2).toLocaleString()} bands${i === 0 ? " (coarsest)" : i === FFT_SIZES.length - 1 ? " (finest)" : ""}` }))}
            data-testid="viz-custom-fft-size"
          />
        )}
      </FormField>
      <SliderRow
        label="Listening, times a second"
        hint="How often the picture reads the music. More follows it more closely."
        value={quality.analysis_rate}
        min={10}
        max={240}
        step={1}
        format={(v) => String(Math.round(v))}
        onCommit={(analysis_rate) => set({ analysis_rate: Math.round(analysis_rate) })}
        testId="viz-custom-analysis-rate"
      />
      <SwitchRow className="py-0" title="Smooth edges" control={(c) => <Switch {...c} checked={quality.antialias} onCheckedChange={(antialias) => set({ antialias })} />} />
      <SwitchRow
        className="py-0"
        title="Both presets move while one changes into the next"
        description="Off: the one that goes stands still meanwhile, which costs less."
        control={(c) => <Switch {...c} checked={quality.live_transitions} onCheckedChange={(live_transitions) => set({ live_transitions })} data-testid="viz-custom-live-transitions" />}
      />
    </div>
  );
}

export function DeviceSection() {
  const { settings: device, save, saved, query } = useVizDevice();
  const quality = useQualityModule();
  const { items } = usePlayerPresets();
  const open = useVizPlayer((s) => s.mode !== null);
  const stats = useVizStats(open && vizSessionLoaded());
  const put = (next: VizDeviceSettings) => save.mutate(next);
  const wake = wakeLockSupport();
  const labels = Object.fromEntries((quality?.PROFILE_LIST ?? []).map((p) => [p.id, p.label]));
  const choose = (profile: VizProfile) => {
    if (profile === "custom" && quality) put({ ...device, profile, quality: device.quality ?? toApiQuality(quality.qualityOf(device.profile === "off" || device.profile === "custom" ? "balanced" : device.profile)) });
    else put({ ...device, profile });
  };
  return (
    <SettingsSection
      id="viz-device"
      title="This device"
      description={saved ? "How pictures run in this browser. Your other devices keep their own." : "How pictures run in this browser. Sonara Connect is off here, so these are kept in this browser only."}
    >
      <div className="grid gap-5">
        {!quality || query.isPending ? (
          <Skeleton className="h-10 max-w-sm rounded-lg" />
        ) : (
          <FormField label="Quality" hint={quality.PROFILE_LIST.find((p) => p.id === device.profile)?.help}>
            {(c) => (
              <SelectField
                {...c}
                className="max-w-sm"
                value={device.profile}
                onValueChange={(v) => choose(v as VizProfile)}
                options={quality.PROFILE_LIST.map((p) => ({ value: p.id, label: p.label }))}
                data-testid="viz-profile"
              />
            )}
          </FormField>
        )}
        {device.profile === "custom" && device.quality && <CustomQuality device={device} save={put} quality={device.quality} />}
        <div className="grid gap-1 text-sm">
          <p className="font-medium">Now</p>
          <p className="text-muted-foreground" data-testid="viz-stats-now">
            {stats
              ? `${describe({ ...stats, software: false })}, ${stats.width} × ${stats.height} px${stats.reduced ? ", resolution lowered to keep it smooth" : ""}.`
              : "Numbers appear here while a picture is open."}
          </p>
        </div>
        {quality && <DeviceTest labels={labels} onUse={(profile) => put({ ...device, profile: proposeProfileGuard(profile) })} />}
        <SwitchRow
          className="py-0"
          title="Lower the resolution when it can’t keep up"
          description="Only for as long as it’s needed. Your quality setting stays as it is."
          control={(c) => <Switch {...c} checked={device.adaptive} onCheckedChange={(adaptive) => put({ ...device, adaptive })} />}
        />
        <ChoiceRow
          label="Drawing"
          value={device.backend}
          onChange={(backend) => put({ ...device, backend })}
          choices={[
            { value: "automatic", label: "Automatic", description: "The best this browser can do, and simpler when that fails." },
            { value: "webgl2", label: "WebGL 2", description: "With the graphics card." },
            { value: "canvas2d", label: "Canvas", description: "Without the graphics card: fewer effects." },
            { value: "lite", label: "Lighter picture", description: "Cover, title and bars only. Uses the least power." },
          ]}
          testId="viz-backend"
        />
        <Blocked />
        <Sync device={device} save={put} />
        <FormField label="On this device, start with" hint="Before your own start preset, only here.">
          {(c) => (
            <SelectField
              {...c}
              className="max-w-sm"
              value={device.default_preset ?? "same"}
              onValueChange={(v) => put({ ...device, default_preset: v === "same" ? null : v })}
              options={[{ value: "same", label: "The same as on your other devices" }, ...items.map((p) => ({ value: p.ref, label: p.name }))]}
            />
          )}
        </FormField>
        <SwitchRow
          className="py-0"
          title="Keep the screen on in ambient mode"
          description={wake.ok ? "Only while ambient mode is open." : wake.reason || "Not possible in this browser."}
          disabled={!wake.ok}
          control={(c) => <Switch {...c} checked={device.keep_awake && wake.ok} disabled={!wake.ok} onCheckedChange={(keep_awake) => put({ ...device, keep_awake })} data-testid="viz-keep-awake" />}
        />
        <fieldset className="grid gap-5">
          <legend className="pb-1 text-sm font-medium">Ambient mode</legend>
          <SwitchRow className="py-0" title="Clock" control={(c) => <Switch {...c} checked={device.ambient.clock} onCheckedChange={(clock) => put({ ...device, ambient: { ...device.ambient, clock } })} />} />
          <SliderRow
            label="Brightness after a minute without anybody"
            value={device.ambient.dim}
            min={0.05}
            max={1}
            step={0.05}
            format={percent}
            onCommit={(dim) => put({ ...device, ambient: { ...device.ambient, dim } })}
          />
          <SwitchRow
            className="py-0"
            title="Move a little every few minutes"
            description="So that the clock and the title don’t burn into the screen."
            control={(c) => <Switch {...c} checked={device.ambient.shift} onCheckedChange={(shift) => put({ ...device, ambient: { ...device.ambient, shift } })} />}
          />
          <FormField label="Close by itself">
            {(c) => (
              <SelectField
                {...c}
                className="max-w-xs"
                value={String(device.ambient.timeout_min)}
                onValueChange={(v) => put({ ...device, ambient: { ...device.ambient, timeout_min: Number(v) } })}
                options={TIMEOUTS.some((t) => t.value === String(device.ambient.timeout_min)) ? TIMEOUTS : [...TIMEOUTS, { value: String(device.ambient.timeout_min), label: `After ${device.ambient.timeout_min} minutes` }]}
              />
            )}
          </FormField>
        </fieldset>
      </div>
    </SettingsSection>
  );
}

/** A proposal is always one of the named profiles. */
function proposeProfileGuard(profile: VizProfile): VizProfile {
  return profile === "custom" || profile === "off" ? "balanced" : profile;
}


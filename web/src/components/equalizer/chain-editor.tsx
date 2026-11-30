"use client";

import { ArrowDown, ArrowUp, Plus, TriangleAlert, Trash2 } from "lucide-react";
import { useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { Label } from "@/components/ui/label";
import { Slider } from "@/components/ui/slider";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import type { EqBand, EqChain } from "@/lib/api/types";
import {
  BAND_TYPES,
  FREQ_MAX_HZ,
  FREQ_MIN_HZ,
  GAIN_LIMIT_DB,
  GRAPHIC_FREQS,
  GRAPHIC_RANGE_DB,
  MAX_BANDS,
  PREAMP_MAX_DB,
  PREAMP_MIN_DB,
  Q_MAX,
  Q_MIN,
  formatDb,
  graphicBands,
  graphicGains,
  hasGain,
  hasQ,
  isGraphicLayout,
  newBand,
  peakDb,
  withType,
  type EqImport,
} from "@/lib/player/eq";
import { engineSampleRate } from "@/lib/player/eq-graph";
import { cn } from "@/lib/utils";
import { EqNumberField } from "./eq-number-field";
import { EqPresetsBar } from "./eq-presets-bar";
import { ResponseCurve } from "./response-curve";

const bandLabel = (hz: number) => (hz >= 1000 ? `${hz / 1000}k` : String(hz));
const round = (v: number, digits: number) => Math.round(v * 10 ** digits) / 10 ** digits;

export type EqView = "graphic" | "parametric";

/**
 * Edits one chain (the default EQ or a song's own): presets, import and export, the response curve with draggable
 * bands, the 10-band graphic view or the parametric band list with exact values, and the preamp with a clipping check.
 */
export function ChainEditor({
  chain,
  onChange,
  under,
  autoGain,
  presetKey,
  onApplyPreset,
  disabled,
  name,
}: {
  chain: EqChain;
  onChange: (chain: EqChain) => void;
  /** The default EQ under a song's EQ added on top. */
  under?: EqChain | null;
  autoGain: boolean;
  presetKey: string;
  onApplyPreset: (key: string) => void;
  disabled?: boolean;
  /** What is being edited ("Default EQ", a song's title), for labels and file names. */
  name: string;
}) {
  // Until the person picks a view, it follows the bands (they may arrive after the editor opens).
  const [picked, setView] = useState<EqView | null>(null);
  const view: EqView = picked ?? (isGraphicLayout(chain.bands) ? "graphic" : "parametric");
  const [selected, setSelected] = useState<number | null>(null);
  const sampleRate = engineSampleRate();
  const gains = graphicGains(chain.bands);
  const setBands = (bands: EqBand[]) => onChange({ ...chain, bands });
  const setBand = (index: number, band: EqBand) => setBands(chain.bands.map((b, i) => (i === index ? band : b)));

  const onImport = (imported: EqImport) => {
    onChange(imported.chain);
    setSelected(null);
    setView(null);
  };
  const applyPreset = (key: string) => {
    onApplyPreset(key);
    setSelected(null);
    setView(null);
  };

  return (
    <div className="grid min-w-0 gap-4">
      <EqPresetsBar chain={chain} presetKey={presetKey} onApply={applyPreset} onImport={onImport} disabled={disabled} label={name} />
      <Tabs value={view} onValueChange={(v) => setView(v as EqView)} className="min-w-0">
        <TabsList aria-label="Equalizer view">
          <TabsTrigger value="graphic">Graphic</TabsTrigger>
          <TabsTrigger value="parametric">Parametric</TabsTrigger>
        </TabsList>
        <TabsContent value="graphic" className="grid min-w-0 gap-3 pt-1">
          {gains ? (
            <>
              <ResponseCurve chain={chain} under={under} sampleRate={sampleRate} view="graphic" selected={selected} onSelect={setSelected} onBandChange={setBand} disabled={disabled} label={`${name}: response curve`} />
              <GraphicSliders gains={gains} disabled={disabled} onChange={(next) => setBands(graphicBands(next))} />
            </>
          ) : (
            <div className="grid gap-2 rounded-xl border border-dashed p-4 text-sm">
              <p>These bands don’t fit the 10-band graphic equalizer ({chain.bands.length === 0 ? "there are none" : `${chain.bands.length} ${chain.bands.length === 1 ? "band" : "bands"} of your own`}). Edit them in the Parametric view, or start over here.</p>
              <div>
                <Button type="button" variant="outline" onClick={() => setBands(graphicBands([]))} disabled={disabled}>
                  Replace them with the 10 graphic bands
                </Button>
              </div>
              <p className="text-xs text-muted-foreground">The ten bands start flat (0 dB); the preamp stays.</p>
            </div>
          )}
        </TabsContent>
        <TabsContent value="parametric" className="grid min-w-0 gap-3 pt-1">
          <ResponseCurve chain={chain} under={under} sampleRate={sampleRate} view="parametric" selected={selected} onSelect={setSelected} onBandChange={setBand} disabled={disabled} label={`${name}: response curve`} />
          {under && <p className="text-xs text-muted-foreground">The dashed line is this song’s EQ together with your default EQ, as you hear it.</p>}
          <BandList bands={chain.bands} selected={selected} onSelect={setSelected} onChange={setBands} disabled={disabled} />
        </TabsContent>
      </Tabs>
      <PreampAndLevel chain={chain} under={under} autoGain={autoGain} sampleRate={sampleRate} disabled={disabled} onPreamp={(preamp_db) => onChange({ ...chain, preamp_db })} />
    </div>
  );
}

function GraphicSliders({ gains, onChange, disabled }: { gains: number[]; onChange: (gains: number[]) => void; disabled?: boolean }) {
  return (
    <div className="scrollbar-thin -mx-1 flex min-w-0 justify-between gap-2 overflow-x-auto px-1 pb-1" role="group" aria-label="Equalizer bands" data-testid="eq-bands">
      {GRAPHIC_FREQS.map((hz, i) => (
        <div key={hz} className="flex w-9 shrink-0 flex-col items-center gap-2">
          <span className="font-mono text-[0.65rem] tabular-nums text-muted-foreground">{formatDb(gains[i], 0)}</span>
          <Slider
            orientation="vertical"
            className="h-32 min-h-32"
            min={-GRAPHIC_RANGE_DB}
            max={GRAPHIC_RANGE_DB}
            step={1}
            value={[gains[i]]}
            disabled={disabled}
            onValueChange={([v]) => onChange(gains.map((g, j) => (j === i ? v : g)))}
            thumbProps={{ "aria-label": `${bandLabel(hz)} Hz`, "aria-valuetext": formatDb(gains[i], 0) }}
          />
          <span className="font-mono text-[0.65rem] text-muted-foreground">{bandLabel(hz)}</span>
        </div>
      ))}
    </div>
  );
}

function BandList({ bands, selected, onSelect, onChange, disabled }: { bands: EqBand[]; selected: number | null; onSelect: (i: number | null) => void; onChange: (bands: EqBand[]) => void; disabled?: boolean }) {
  const move = (from: number, to: number) => {
    const next = [...bands];
    const [band] = next.splice(from, 1);
    next.splice(to, 0, band);
    onChange(next);
    onSelect(to);
  };
  return (
    <div className="grid min-w-0 gap-2">
      {bands.length === 0 ? (
        <p className="rounded-xl border border-dashed p-4 text-sm text-muted-foreground">No bands: the sound passes through unchanged (apart from the preamp).</p>
      ) : (
        <ol className="grid min-w-0 gap-2" aria-label="Bands" data-testid="eq-band-list">
          {bands.map((band, i) => (
            <BandRow
              key={i}
              band={band}
              index={i}
              count={bands.length}
              selected={selected === i}
              disabled={disabled}
              onSelect={() => onSelect(i)}
              onChange={(b) => onChange(bands.map((x, j) => (j === i ? b : x)))}
              onMove={(to) => move(i, to)}
              onRemove={() => {
                onChange(bands.filter((_, j) => j !== i));
                onSelect(null);
              }}
            />
          ))}
        </ol>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <Button
          type="button"
          variant="outline"
          onClick={() => {
            onChange([...bands, newBand(bands)]);
            onSelect(bands.length);
          }}
          disabled={disabled || bands.length >= MAX_BANDS}
        >
          <Plus aria-hidden /> Add band
        </Button>
        <span className="text-xs text-muted-foreground">
          {bands.length} of {MAX_BANDS} bands
        </span>
      </div>
    </div>
  );
}

/** A band field: two to a line on phones, side by side from md up. */
const FIELD = "grid min-w-0 grow basis-[calc(50%-0.25rem)] gap-1 md:basis-0";

function BandRow({
  band,
  index,
  count,
  selected,
  disabled,
  onSelect,
  onChange,
  onMove,
  onRemove,
}: {
  band: EqBand;
  index: number;
  count: number;
  selected: boolean;
  disabled?: boolean;
  onSelect: () => void;
  onChange: (band: EqBand) => void;
  onMove: (to: number) => void;
  onRemove: () => void;
}) {
  const id = useId();
  const n = index + 1;
  return (
    // One line from md up (Band n, type, frequency, gain, Q, buttons); on phones the fields wrap two by two.
    <li
      className={cn("flex min-w-0 flex-wrap items-end gap-2 rounded-xl border p-2.5 transition-colors", selected ? "border-brand bg-brand/5" : "border-border", !band.enabled && "opacity-70")}
      onFocusCapture={onSelect}
      data-testid="eq-band"
    >
      <div className="flex min-w-0 flex-1 items-center gap-2 md:h-8 md:w-24 md:flex-none">
        <Switch id={`${id}-on`} checked={band.enabled} onCheckedChange={(enabled) => onChange({ ...band, enabled })} disabled={disabled} aria-label={`Band ${n} on`} size="sm" />
        <span className="text-sm font-medium">Band {n}</span>
        {!band.enabled && <span className="text-xs text-muted-foreground">off</span>}
      </div>
      <div className="flex shrink-0 gap-0.5 md:order-last">
        <Button type="button" variant="ghost" size="icon-sm" aria-label={`Move band ${n} up`} disabled={disabled || index === 0} onClick={() => onMove(index - 1)}>
          <ArrowUp aria-hidden />
        </Button>
        <Button type="button" variant="ghost" size="icon-sm" aria-label={`Move band ${n} down`} disabled={disabled || index === count - 1} onClick={() => onMove(index + 1)}>
          <ArrowDown aria-hidden />
        </Button>
        <Button type="button" variant="ghost" size="icon-sm" aria-label={`Remove band ${n}`} disabled={disabled} onClick={onRemove}>
          <Trash2 aria-hidden />
        </Button>
      </div>
      <div className={cn(FIELD, "md:min-w-28 md:grow-[1.4]")}>
        <Label htmlFor={`${id}-type`} className="text-xs text-muted-foreground">
          Type
        </Label>
        <SelectField id={`${id}-type`} aria-label={`Band ${n} type`} value={band.type} onValueChange={(type) => onChange(withType(band, type))} options={BAND_TYPES} disabled={disabled} className="h-8" />
      </div>
      <div className={FIELD}>
        <Label htmlFor={`${id}-freq`} className="text-xs text-muted-foreground">
          Frequency
        </Label>
        <EqNumberField id={`${id}-freq`} label={`Band ${n} frequency in hertz`} value={band.freq} onCommit={(freq) => onChange({ ...band, freq })} min={FREQ_MIN_HZ} max={FREQ_MAX_HZ} step={band.freq < 1000 ? 1 : 10} digits={band.freq < 100 ? 1 : 0} suffix="Hz" disabled={disabled} />
      </div>
      <div className={FIELD}>
        <Label htmlFor={`${id}-gain`} className="text-xs text-muted-foreground">
          Gain
        </Label>
        {hasGain(band.type) ? (
          <EqNumberField id={`${id}-gain`} label={`Band ${n} gain in decibels`} value={band.gain} onCommit={(gain) => onChange({ ...band, gain })} min={-GAIN_LIMIT_DB} max={GAIN_LIMIT_DB} step={0.5} digits={1} suffix="dB" disabled={disabled} />
        ) : (
          <p id={`${id}-gain`} className="flex h-8 items-center text-xs text-muted-foreground">
            None for this type
          </p>
        )}
      </div>
      <div className={FIELD}>
        <Label htmlFor={`${id}-q`} className="text-xs text-muted-foreground">
          Q
        </Label>
        {hasQ(band.type) ? (
          <EqNumberField id={`${id}-q`} label={`Band ${n} Q`} value={band.q} onCommit={(q) => onChange({ ...band, q })} min={Q_MIN} max={Q_MAX} step={0.05} digits={2} disabled={disabled} />
        ) : (
          <p id={`${id}-q`} className="flex h-8 items-center text-xs text-muted-foreground">
            Fixed slope (0.71)
          </p>
        )}
      </div>
    </li>
  );
}

function PreampAndLevel({ chain, under, autoGain, sampleRate, disabled, onPreamp }: { chain: EqChain; under?: EqChain | null; autoGain: boolean; sampleRate: number; disabled?: boolean; onPreamp: (db: number) => void }) {
  const id = useId();
  const peak = peakDb([under ?? null, chain], sampleRate);
  const over = peak > 0.05;
  // Lowering the preamp by the boost rounded up to 0.1 dB keeps everything at or below 0 dB.
  const cut = Math.ceil(round(peak, 2) * 10) / 10;
  return (
    <div className="grid min-w-0 gap-2">
      <div className="grid min-w-0 gap-1.5">
        <Label htmlFor={`${id}-preamp`} className="text-sm font-medium">
          EQ preamp
        </Label>
        <div className="flex min-w-0 items-center gap-3">
          <Slider
            className="min-w-0 flex-1"
            min={PREAMP_MIN_DB}
            max={PREAMP_MAX_DB}
            step={0.5}
            value={[chain.preamp_db]}
            onValueChange={([v]) => onPreamp(v)}
            disabled={disabled}
            thumbProps={{ "aria-label": "EQ preamp", "aria-valuetext": formatDb(chain.preamp_db) }}
          />
          <EqNumberField id={`${id}-preamp`} label="EQ preamp in decibels" value={chain.preamp_db} onCommit={onPreamp} min={PREAMP_MIN_DB} max={PREAMP_MAX_DB} step={0.5} digits={1} suffix="dB" disabled={disabled} className="w-24 shrink-0" />
        </div>
      </div>
      <div className="text-[0.8rem]" aria-live="polite" data-testid="eq-level">
        {autoGain ? (
          <p className="text-muted-foreground">{over ? `Auto gain lowers the level by ${round(peak, 1)} dB, so nothing goes over 0 dB.` : "Nothing goes over 0 dB, so auto gain leaves the level as it is."}</p>
        ) : over ? (
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
            <p className="flex items-start gap-1.5">
              <TriangleAlert className="mt-0.5 size-3.5 shrink-0 text-warning" aria-hidden />
              <span>The EQ raises some frequencies by up to {round(peak, 1)} dB, which can clip loud songs.</span>
            </p>
            <Button type="button" variant="outline" size="sm" disabled={disabled || chain.preamp_db - cut < PREAMP_MIN_DB} onClick={() => onPreamp(round(chain.preamp_db - cut, 1))}>
              Lower the preamp by {cut} dB
            </Button>
          </div>
        ) : (
          <p className="text-muted-foreground">Nothing goes over 0 dB.</p>
        )}
      </div>
    </div>
  );
}

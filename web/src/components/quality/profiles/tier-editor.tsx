"use client";

/**
 * Sonara Quality (Phase 36), QP: the ordered tier editor. Tiers are listed best first; each is reordered with its
 * handle by pointer (mouse, touch, pen) or by keyboard (focus the handle, then the arrow keys, Home and End), and the
 * Move up / Move down buttons do the same. A live region says where a tier went.
 */
import { ArrowDown, ArrowUp, GripVertical, Plus, Trash2 } from "lucide-react";
import { useId, useRef, useState, type KeyboardEvent, type PointerEvent } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  blankRule,
  blankTier,
  type CodecOption,
  dropIndex,
  moveItem,
  type QualityProfileSettings,
  ruleSummary,
  type Tier,
  TIER_KIND_HINTS,
  TIER_KIND_LABELS,
  tierKey,
  type TierRule,
} from "@/lib/quality/profiles";
import { TIER_KINDS, type TierKind } from "@/lib/quality/types";
import { cn } from "@/lib/utils";

type Errors = Record<string, string>;

let tierIds = 0;
const makeId = () => `tier-${tierIds++}`;

function OptionalNumber({ label, value, onChange, suffix, error, hint, scale = 1 }: { label: string; value: number | null; onChange: (v: number | null) => void; suffix?: string; error?: string; hint?: string; scale?: number }) {
  return (
    <FormField label={label} optional error={error} hint={hint}>
      {(control) => (
        <NumberInput
          {...control}
          value={value === null ? null : value / scale}
          onValueChange={(v) => onChange(Number.isNaN(v) ? null : Math.round(v * scale))}
          suffix={suffix}
        />
      )}
    </FormField>
  );
}

const LOSSLESS_CHOICES = [
  { value: "any", label: "Lossless or lossy" },
  { value: "lossless", label: "Lossless only" },
  { value: "lossy", label: "Lossy only" },
] as const;

function RuleEditor({
  rule,
  path,
  codecs,
  errors,
  onChange,
  onRemove,
  canRemove,
  index,
}: {
  rule: TierRule;
  path: string;
  codecs: readonly CodecOption[];
  errors: Errors;
  onChange: (rule: TierRule) => void;
  onRemove: () => void;
  canRemove: boolean;
  index: number;
}) {
  const id = useId();
  const set = (patch: Partial<TierRule>) => onChange({ ...rule, ...patch });
  const toggle = (codec: string, on: boolean) => {
    const next = on ? [...rule.codecs, codec] : rule.codecs.filter((c) => c !== codec);
    const floors = { ...rule.min_bitrate_kbps };
    if (!on) delete floors[codec];
    set({ codecs: codecs.filter((c) => next.includes(c.key)).map((c) => c.key), min_bitrate_kbps: floors });
  };
  const lossyChosen = codecs.filter((c) => !c.lossless && rule.codecs.includes(c.key));
  const losslessValue = rule.lossless === true ? "lossless" : rule.lossless === false ? "lossy" : "any";
  const group = (lossless: boolean) => (
    <fieldset className="grid gap-2">
      <legend className="pb-1 text-xs font-medium text-muted-foreground">{lossless ? "Lossless formats" : "Lossy formats"}</legend>
      <div className="flex flex-wrap gap-x-4 gap-y-2">
        {codecs
          .filter((c) => c.lossless === lossless)
          .map((c) => (
            <div key={c.key} className="flex items-center gap-2">
              <Checkbox id={`${id}-${c.key}`} checked={rule.codecs.includes(c.key)} onCheckedChange={(v) => toggle(c.key, v === true)} />
              <Label htmlFor={`${id}-${c.key}`} className="text-sm font-normal">
                {c.label}
              </Label>
            </div>
          ))}
      </div>
    </fieldset>
  );
  return (
    <li className="grid gap-3 rounded-lg border bg-background/40 p-3" data-testid="tier-rule">
      <div className="flex items-start justify-between gap-2">
        <p className="text-sm">
          <span className="font-medium">{index === 0 ? "Matches when" : "Or when"}</span> <span className="text-muted-foreground">{ruleSummary(rule, codecs)}</span>
        </p>
        {canRemove && (
          <Button type="button" variant="ghost" size="icon-sm" aria-label={`Remove condition ${index + 1}`} onClick={onRemove}>
            <Trash2 aria-hidden />
          </Button>
        )}
      </div>
      <div className="grid gap-3">
        <p className="text-[0.8rem] text-muted-foreground">No format chosen: any format.</p>
        {group(true)}
        {group(false)}
        {errors[`${path}.codecs`] && (
          <p className="text-[0.8rem] text-destructive" role="alert">
            {errors[`${path}.codecs`]}
          </p>
        )}
      </div>
      {lossyChosen.length > 0 && (
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {lossyChosen.map((c) => (
            <OptionalNumber
              key={c.key}
              label={`Lowest ${c.label} bitrate`}
              value={rule.min_bitrate_kbps[c.key] ?? null}
              onChange={(v) => {
                const floors = { ...rule.min_bitrate_kbps };
                if (v === null) delete floors[c.key];
                else floors[c.key] = v;
                set({ min_bitrate_kbps: floors });
              }}
              suffix="kbps"
              hint={c.guideline_kbps ? `A common guideline is ${c.guideline_kbps} kbps, not a measurement.` : undefined}
            />
          ))}
        </div>
      )}
      {errors[`${path}.min_bitrate_kbps`] && (
        <p className="text-[0.8rem] text-destructive" role="alert">
          {errors[`${path}.min_bitrate_kbps`]}
        </p>
      )}
      <div className="grid gap-3 sm:grid-cols-2">
        <FormField label="Lossless" error={errors[`${path}.lossless`]}>
          {(control) => (
            <SelectField
              {...control}
              value={losslessValue}
              onValueChange={(v) => set({ lossless: v === "lossless" ? true : v === "lossy" ? false : null, verified: v === "lossy" ? false : rule.verified })}
              options={[...LOSSLESS_CHOICES]}
            />
          )}
        </FormField>
        <div className="grid content-start gap-1.5">
          <div className="flex items-center gap-2 pt-7">
            <Checkbox id={`${id}-verified`} checked={rule.verified} disabled={rule.lossless === false} onCheckedChange={(v) => set({ verified: v === true, lossless: v === true ? true : rule.lossless })} aria-describedby={`${id}-verified-hint`} />
            <Label htmlFor={`${id}-verified`} className="text-sm font-normal">
              Verified lossless only
            </Label>
          </div>
          <p id={`${id}-verified-hint`} className="text-[0.8rem] text-muted-foreground">
            Measured, with no sign of a lossy source. A file only claiming to be lossless doesn’t count.
          </p>
          {errors[`${path}.verified`] && (
            <p className="text-[0.8rem] text-destructive" role="alert">
              {errors[`${path}.verified`]}
            </p>
          )}
        </div>
      </div>
      <details className="group rounded-lg border px-3 py-2">
        <summary className="cursor-pointer text-sm font-medium outline-none focus-visible:ring-2 focus-visible:ring-ring">Sample rate, bit depth, channels and size</summary>
        <p className="pt-2 text-[0.8rem] text-muted-foreground">A higher sample rate or bit depth alone never makes a file better; use these to require or exclude a format, not to rank.</p>
        <div className="grid gap-3 pt-3 sm:grid-cols-2">
          <OptionalNumber label="Lowest sample rate" value={rule.min_sample_rate_hz} onChange={(v) => set({ min_sample_rate_hz: v })} suffix="kHz" scale={1000} error={errors[`${path}.min_sample_rate_hz`]} />
          <OptionalNumber label="Highest sample rate" value={rule.max_sample_rate_hz} onChange={(v) => set({ max_sample_rate_hz: v })} suffix="kHz" scale={1000} error={errors[`${path}.max_sample_rate_hz`]} />
          <OptionalNumber label="Lowest bit depth" value={rule.min_bit_depth} onChange={(v) => set({ min_bit_depth: v })} suffix="bit" error={errors[`${path}.min_bit_depth`]} />
          <OptionalNumber label="Highest bit depth" value={rule.max_bit_depth} onChange={(v) => set({ max_bit_depth: v })} suffix="bit" error={errors[`${path}.max_bit_depth`]} />
          <OptionalNumber label="Fewest channels" value={rule.min_channels} onChange={(v) => set({ min_channels: v })} error={errors[`${path}.min_channels`]} />
          <OptionalNumber label="Most channels" value={rule.max_channels} onChange={(v) => set({ max_channels: v })} error={errors[`${path}.max_channels`]} />
          <OptionalNumber label="Largest file" value={rule.max_size_mb} onChange={(v) => set({ max_size_mb: v })} suffix="MB" error={errors[`${path}.max_size_mb`]} />
        </div>
      </details>
    </li>
  );
}

/** The settings with one tier's key renamed everywhere it's used (the minimum and the desired tier). */
function renameKey(settings: QualityProfileSettings, from: string, to: string): QualityProfileSettings {
  if (from === to) return settings;
  return {
    ...settings,
    fallback: { ...settings.fallback, minimum_tier: settings.fallback.minimum_tier === from ? to : settings.fallback.minimum_tier },
    monitoring: { ...settings.monitoring, target_tier: settings.monitoring.target_tier === from ? to : settings.monitoring.target_tier },
  };
}

export function TierEditor({
  settings,
  onChange,
  codecs,
  errors,
  maxTiers = 12,
  maxRules = 8,
}: {
  settings: QualityProfileSettings;
  onChange: (settings: QualityProfileSettings) => void;
  codecs: readonly CodecOption[];
  errors: Errors;
  maxTiers?: number;
  maxRules?: number;
}) {
  const tiers = settings.tiers;
  const listRef = useRef<HTMLOListElement>(null);
  const handles = useRef<(HTMLButtonElement | null)[]>([]);
  const [drag, setDrag] = useState<{ from: number; to: number; pointerId: number } | null>(null);
  const [announcement, setAnnouncement] = useState("");
  const hintId = useId();
  // Stable React keys for the tiers (a tier's key changes while its name is typed, and keys can repeat while editing).
  const [ids, setIds] = useState<string[]>(() => tiers.map(makeId));
  let keys = ids;
  if (ids.length !== tiers.length) {
    keys = tiers.map((_, i) => ids[i] ?? makeId());
    setIds(keys);
  }

  const setTiers = (next: Tier[], base: QualityProfileSettings = settings) => onChange({ ...base, tiers: next });
  const move = (from: number, to: number, focus = true) => {
    const target = Math.max(0, Math.min(tiers.length - 1, to));
    if (target === from) return;
    setIds(moveItem(keys, from, target - from));
    setTiers(moveItem(tiers, from, target - from));
    setAnnouncement(`${tiers[from].label || "Tier"} moved to position ${target + 1} of ${tiers.length}.`);
    if (focus) requestAnimationFrame(() => handles.current[target]?.focus());
  };
  const updateTier = (index: number, patch: Partial<Tier>) => {
    const current = tiers[index];
    const next = { ...current, ...patch };
    const base = patch.key !== undefined ? renameKey(settings, current.key, patch.key) : settings;
    setTiers(
      tiers.map((t, i) => (i === index ? next : t)),
      base,
    );
  };
  const removeTier = (index: number) => {
    const gone = tiers[index].key;
    const base: QualityProfileSettings = {
      ...settings,
      fallback: { ...settings.fallback, minimum_tier: settings.fallback.minimum_tier === gone ? null : settings.fallback.minimum_tier },
      monitoring: { ...settings.monitoring, target_tier: settings.monitoring.target_tier === gone ? null : settings.monitoring.target_tier },
    };
    setIds(keys.filter((_, i) => i !== index));
    setTiers(
      tiers.filter((_, i) => i !== index),
      base,
    );
    setAnnouncement(`${tiers[index].label || "Tier"} removed.`);
  };
  const onLabel = (index: number, label: string) => {
    const tier = tiers[index];
    const derived = tierKey(tier.label, tiers, tier.key) === tier.key;
    updateTier(index, derived ? { label, key: tierKey(label, tiers, tier.key) } : { label });
  };

  const onHandleKey = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    const to = { ArrowUp: index - 1, ArrowDown: index + 1, Home: 0, End: tiers.length - 1 }[event.key];
    if (to === undefined) return;
    event.preventDefault();
    move(index, to);
  };
  const mids = () => Array.from(listRef.current?.children ?? []).map((el) => {
    const r = (el as HTMLElement).getBoundingClientRect();
    return r.top + r.height / 2;
  });
  const onPointerDown = (event: PointerEvent<HTMLButtonElement>, index: number) => {
    if (event.button !== 0 || tiers.length < 2) return;
    event.preventDefault();
    event.currentTarget.setPointerCapture?.(event.pointerId);
    setDrag({ from: index, to: index, pointerId: event.pointerId });
  };
  const onPointerMove = (event: PointerEvent<HTMLButtonElement>) => {
    if (!drag || event.pointerId !== drag.pointerId) return;
    const to = dropIndex(event.clientY, mids(), drag.from);
    if (to !== drag.to) setDrag({ ...drag, to });
  };
  const onPointerUp = (event: PointerEvent<HTMLButtonElement>) => {
    if (!drag || event.pointerId !== drag.pointerId) return;
    setDrag(null);
    move(drag.from, drag.to);
  };

  return (
    <div className="grid gap-3">
      <p id={hintId} className="text-[0.8rem] text-muted-foreground text-pretty">
        Best first. A file takes the first tier it matches; a tier matches when any one of its conditions does. Drag a tier by its handle, or focus the handle and use the arrow keys.
      </p>
      {errors.tiers && (
        <p className="text-[0.8rem] text-destructive" role="alert">
          {errors.tiers}
        </p>
      )}
      <ol ref={listRef} className="grid gap-3" aria-label="Tiers, best first" data-testid="tier-list">
        {tiers.map((tier, index) => {
          const path = `tiers.${index}`;
          const dragging = drag?.from === index;
          const dropBefore = drag && drag.to === index && drag.from > index;
          const dropAfter = drag && drag.to === index && drag.from < index;
          return (
            <li
              key={keys[index]}
              className={cn(
                "grid min-w-0 gap-3 rounded-xl border bg-card p-3 transition-shadow",
                dragging && "opacity-70 ring-2 ring-ring",
                dropBefore && "shadow-[0_-3px_0_0_var(--ring)]",
                dropAfter && "shadow-[0_3px_0_0_var(--ring)]",
              )}
              data-testid="tier-card"
              aria-label={`${index + 1}. ${tier.label || "Unnamed tier"}`}
            >
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  ref={(el) => {
                    handles.current[index] = el;
                  }}
                  className="flex size-8 cursor-grab touch-none items-center justify-center rounded-md text-muted-foreground outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring active:cursor-grabbing"
                  aria-label={`Reorder ${tier.label || `tier ${index + 1}`}, position ${index + 1} of ${tiers.length}`}
                  aria-describedby={hintId}
                  onKeyDown={(e) => onHandleKey(e, index)}
                  onPointerDown={(e) => onPointerDown(e, index)}
                  onPointerMove={onPointerMove}
                  onPointerUp={onPointerUp}
                  onPointerCancel={() => setDrag(null)}
                  data-testid="tier-handle"
                >
                  <GripVertical aria-hidden className="size-4" />
                </button>
                <span className="text-sm font-semibold tabular-nums">{index + 1}.</span>
                <span className="min-w-0 flex-1 truncate font-medium">{tier.label || "Unnamed tier"}</span>
                <Button type="button" variant="ghost" size="icon-sm" aria-label={`Move ${tier.label || "tier"} up`} disabled={index === 0} onClick={() => move(index, index - 1)}>
                  <ArrowUp aria-hidden />
                </Button>
                <Button type="button" variant="ghost" size="icon-sm" aria-label={`Move ${tier.label || "tier"} down`} disabled={index === tiers.length - 1} onClick={() => move(index, index + 1)}>
                  <ArrowDown aria-hidden />
                </Button>
                <Button type="button" variant="ghost" size="icon-sm" aria-label={`Remove ${tier.label || "tier"}`} disabled={tiers.length === 1} onClick={() => removeTier(index)}>
                  <Trash2 aria-hidden />
                </Button>
              </div>
              <div className="grid gap-3 sm:grid-cols-3">
                <FormField label="Name" error={errors[`${path}.label`]}>
                  {(control) => <Input {...control} value={tier.label} onChange={(e) => onLabel(index, e.target.value)} maxLength={60} autoComplete="off" data-testid="tier-label" />}
                </FormField>
                <FormField label="Kind" error={errors[`${path}.kind`]} hint={TIER_KIND_HINTS[tier.kind]}>
                  {(control) => (
                    <SelectField<TierKind>
                      {...control}
                      value={tier.kind}
                      onValueChange={(kind) => updateTier(index, { kind })}
                      options={TIER_KINDS.map((k) => ({ value: k, label: TIER_KIND_LABELS[k] }))}
                      data-testid="tier-kind"
                    />
                  )}
                </FormField>
                <FormField label="Key" error={errors[`${path}.key`]} hint="Used by rules and history.">
                  {(control) => <Input {...control} value={tier.key} onChange={(e) => updateTier(index, { key: e.target.value.toLowerCase() })} maxLength={32} autoComplete="off" spellCheck={false} className="font-mono" />}
                </FormField>
              </div>
              {errors[`${path}.rules`] && (
                <p className="text-[0.8rem] text-destructive" role="alert">
                  {errors[`${path}.rules`]}
                </p>
              )}
              <ul className="grid gap-2" aria-label={`Conditions of ${tier.label || "this tier"}`}>
                {tier.rules.map((rule, r) => (
                  <RuleEditor
                    key={r}
                    index={r}
                    rule={rule}
                    path={`${path}.rules.${r}`}
                    codecs={codecs}
                    errors={errors}
                    canRemove={tier.rules.length > 1}
                    onChange={(next) => updateTier(index, { rules: tier.rules.map((x, i) => (i === r ? next : x)) })}
                    onRemove={() => updateTier(index, { rules: tier.rules.filter((_, i) => i !== r) })}
                  />
                ))}
              </ul>
              {tier.rules.length < maxRules && (
                <Button type="button" variant="outline" size="sm" className="w-fit" onClick={() => updateTier(index, { rules: [...tier.rules, blankRule()] })}>
                  <Plus aria-hidden /> Add an alternative condition
                </Button>
              )}
            </li>
          );
        })}
      </ol>
      {tiers.length < maxTiers && (
        <Button type="button" variant="outline" className="w-fit" onClick={() => {
            setIds([...keys, makeId()]);
            setTiers([...tiers, blankTier(tiers)]);
          }} data-testid="tier-add">
          <Plus aria-hidden /> Add a tier
        </Button>
      )}
      <p className="sr-only" role="status" aria-live="polite">
        {announcement}
      </p>
    </div>
  );
}

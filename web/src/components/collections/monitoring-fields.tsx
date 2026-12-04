"use client";

import { useId, type ReactNode } from "react";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { ACQUISITION_LABELS, MODE_LABELS, RELEASE_TYPE_LABELS, RELEASE_TYPES, type Profile, type Tri } from "@/lib/collections/monitoring";
import { ACQUISITION_MODES, type AcquisitionMode, type MonitoringMode } from "@/lib/collections/types";
import { cn } from "@/lib/utils";

const INHERIT = "inherit";

/** A labelled select of the controls in this file: label above, hint (where a value comes from) below. */
export function LabelledSelect({ label, hint, children, className }: { label: string; hint?: ReactNode; children: (ids: { id: string; hintId?: string }) => ReactNode; className?: string }) {
  const id = useId();
  const hintId = hint ? `${id}-hint` : undefined;
  return (
    <div className={cn("grid min-w-0 content-start gap-1.5", className)}>
      <Label htmlFor={id} className="text-sm font-medium">
        {label}
      </Label>
      {children({ id, hintId })}
      {hint && (
        <p id={hintId} className="text-[0.8rem] text-muted-foreground text-pretty">
          {hint}
        </p>
      )}
    </div>
  );
}

/** A monitoring mode (or "inherit" when `inheritLabel` is given). The trigger's name starts with its visible value. */
export function ModeSelect({ label = "Mode", value, onChange, modes, inheritLabel, hint, testId }: { label?: string; value: MonitoringMode | null; onChange: (v: MonitoringMode | null) => void; modes: readonly MonitoringMode[]; inheritLabel?: string; hint?: ReactNode; testId?: string }) {
  const current = value ?? INHERIT;
  return (
    <LabelledSelect label={label} hint={hint}>
      {({ id, hintId }) => (
        <Select value={current} onValueChange={(v) => onChange(v === INHERIT ? null : (v as MonitoringMode))}>
          <SelectTrigger id={id} aria-describedby={hintId} className="w-full min-w-0" data-testid={testId}>
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {inheritLabel !== undefined && <SelectItem value={INHERIT}>{inheritLabel}</SelectItem>}
            {modes.map((m) => (
              <SelectItem key={m} value={m}>
                {MODE_LABELS[m]}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      )}
    </LabelledSelect>
  );
}

export function AcquisitionSelect({ label = "Acquisition", value, onChange, inheritLabel, hint, testId }: { label?: string; value: AcquisitionMode | null; onChange: (v: AcquisitionMode | null) => void; inheritLabel?: string; hint?: ReactNode; testId?: string }) {
  return (
    <LabelledSelect label={label} hint={hint}>
      {({ id, hintId }) => (
        <Select value={value ?? INHERIT} onValueChange={(v) => onChange(v === INHERIT ? null : (v as AcquisitionMode))}>
          <SelectTrigger id={id} aria-describedby={hintId} className="w-full min-w-0" data-testid={testId}>
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {inheritLabel !== undefined && <SelectItem value={INHERIT}>{inheritLabel}</SelectItem>}
            {ACQUISITION_MODES.map((m) => (
              <SelectItem key={m} value={m}>
                {ACQUISITION_LABELS[m]}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      )}
    </LabelledSelect>
  );
}

const NO_PROFILE = "none";

/** A profile, or none. Profiles waiting for review can't be chosen yet (the server refuses them). */
export function ProfileSelect({ label = "Profile", value, onChange, profiles, noneLabel = "No profile", hint, testId }: { label?: string; value: string | null; onChange: (v: string | null) => void; profiles: Profile[]; noneLabel?: string; hint?: ReactNode; testId?: string }) {
  const known = value === null || profiles.some((p) => p.id === value);
  return (
    <LabelledSelect label={label} hint={hint}>
      {({ id, hintId }) => (
        <Select value={value ?? NO_PROFILE} onValueChange={(v) => onChange(v === NO_PROFILE ? null : v)}>
          <SelectTrigger id={id} aria-describedby={hintId} className="w-full min-w-0" data-testid={testId}>
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={NO_PROFILE}>{noneLabel}</SelectItem>
            {!known && value && <SelectItem value={value}>The current profile</SelectItem>}
            {profiles.map((p) => (
              <SelectItem key={p.id} value={p.id} disabled={p.needs_review}>
                {p.needs_review ? `${p.name} (needs review first)` : p.name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      )}
    </LabelledSelect>
  );
}

/** On, off, or inherited (for profile and default settings, where "not set" means the next level decides). */
export function TriSelect({ label, value, onChange, inheritLabel = "Not set (inherited)", onLabel = "On", offLabel = "Off", hint }: { label: string; value: Tri; onChange: (v: boolean | null) => void; inheritLabel?: string; onLabel?: string; offLabel?: string; hint?: ReactNode }) {
  const current = value === true ? "on" : value === false ? "off" : INHERIT;
  return (
    <LabelledSelect label={label} hint={hint}>
      {({ id, hintId }) => (
        <Select value={current} onValueChange={(v) => onChange(v === "on" ? true : v === "off" ? false : null)}>
          <SelectTrigger id={id} aria-describedby={hintId} className="w-full min-w-0">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={INHERIT}>{inheritLabel}</SelectItem>
            <SelectItem value="on">{onLabel}</SelectItem>
            <SelectItem value="off">{offLabel}</SelectItem>
          </SelectContent>
        </Select>
      )}
    </LabelledSelect>
  );
}

/** Checkboxes for a set of words (release types, presets, events…). */
export function CheckboxGroup({ legend, hint, options, value, onChange, disabled, columns = "sm:grid-cols-3", testId }: { legend: string; hint?: ReactNode; options: { value: string; label: string }[]; value: string[]; onChange: (v: string[]) => void; disabled?: boolean; columns?: string; testId?: string }) {
  const id = useId();
  return (
    <fieldset className="grid min-w-0 gap-2" disabled={disabled} data-testid={testId} aria-describedby={hint ? `${id}-hint` : undefined}>
      <legend className="pb-1 text-sm font-medium">{legend}</legend>
      {hint && (
        <p id={`${id}-hint`} className="-mt-1 text-[0.8rem] text-muted-foreground text-pretty">
          {hint}
        </p>
      )}
      <div className={cn("grid grid-cols-2 gap-x-4 gap-y-2.5", columns)}>
        {options.map((o) => {
          const checked = value.includes(o.value);
          return (
            <div key={o.value} className="flex min-h-6 items-center gap-2">
              <Checkbox id={`${id}-${o.value}`} checked={checked} disabled={disabled} onCheckedChange={(next) => onChange(next === true ? [...value.filter((v) => v !== o.value), o.value] : value.filter((v) => v !== o.value))} />
              <Label htmlFor={`${id}-${o.value}`} className="text-sm font-normal">
                {o.label}
              </Label>
            </div>
          );
        })}
      </div>
    </fieldset>
  );
}

export const RELEASE_TYPE_OPTIONS = RELEASE_TYPES.map((t) => ({ value: t, label: RELEASE_TYPE_LABELS[t] ?? t }));

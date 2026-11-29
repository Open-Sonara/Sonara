"use client";

import { ChevronDown, RotateCcw } from "lucide-react";
import { useState } from "react";
import { useAppearance } from "@/components/layout/theme-bridge";
import { useComponents, type ComponentEntry } from "@/components/modules/use-components";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Switch } from "@/components/ui/switch";
import type { ThemeComponentPart, ThemeComponents } from "@/lib/api/types";
import {
  COMPONENT_PARTS,
  FONT_OPTIONS,
  overrideCount,
  PART_FIELDS,
  PART_LABELS,
  readAppearancePrefs,
  SEEK_STYLES,
  withOverride,
  withOverrides,
  writeAppearance,
  type FieldSpec,
} from "@/lib/theme/components";
import { cn } from "@/lib/utils";
import { SettingsSection } from "./settings-section";
import { useSavePreferences } from "./use-preferences";

const THEME_DEFAULT = "__theme__";
const NONE = "__none__";
const MODULE_PREFIX = "module:";

type Option = { value: string; label: string };

function componentLabel(ref: string | null, components: ComponentEntry[], none: string): string {
  if (!ref) return none;
  const found = components.find((e) => `${e.module.id}:${e.component.id}` === ref);
  return found ? `${found.component.title} (${found.module.name})` : "A module component that isn’t available here";
}

function encode(value: unknown): string {
  if (value === null) return NONE;
  return String(value);
}

/** The options of a field (without "Theme default") and how to read a chosen option back. */
function fieldOptions(spec: FieldSpec, components: ComponentEntry[]): { options: Option[]; decode: (v: string) => unknown; label: (v: unknown) => string } {
  switch (spec.kind) {
    case "choice":
      return { options: [...spec.options], decode: (v) => v, label: (v) => spec.options.find((x) => x.value === v)?.label ?? String(v) };
    case "number": {
      const options: Option[] = [...(spec.nullable ? [{ value: NONE, label: spec.nullable }] : []), ...spec.options.map((x) => ({ value: String(x.value), label: x.label }))];
      return {
        options,
        decode: (v) => (v === NONE ? null : Number(v)),
        label: (v) => (v === null ? (spec.nullable ?? "None") : (spec.options.find((x) => x.value === v)?.label ?? String(v))),
      };
    }
    case "boolean":
      return { options: [{ value: "true", label: spec.on }, { value: "false", label: spec.off }], decode: (v) => v === "true", label: (v) => (v ? spec.on : spec.off) };
    case "font":
      return {
        options: [{ value: NONE, label: "Same as the text" }, ...FONT_OPTIONS],
        decode: (v) => (v === NONE ? null : v),
        label: (v) => (v === null ? "Same as the text" : (FONT_OPTIONS.find((x) => x.value === v)?.label ?? String(v))),
      };
    case "component": {
      const none = spec.target === "artwork" ? "The artwork" : "None";
      const mine = components.filter((e) => e.component.target === spec.target);
      return {
        options: [{ value: NONE, label: none }, ...mine.map((e) => ({ value: `${e.module.id}:${e.component.id}`, label: `${e.component.title} (${e.module.name})` }))],
        decode: (v) => (v === NONE ? null : v),
        label: (v) => componentLabel((v as string | null) ?? null, components, none),
      };
    }
  }
}

/** One field: "Theme default (…)" plus its options; choosing "Theme default" removes the override. */
function FieldSelect({ part, field, spec, base, overrides, components, onChange, disabled }: {
  part: ThemeComponentPart;
  field: string;
  spec: FieldSpec;
  base: Record<string, unknown>;
  overrides: Record<string, unknown> | undefined;
  components: ComponentEntry[];
  onChange: (value: unknown) => void;
  disabled: boolean;
}) {
  const { options, decode, label } = fieldOptions(spec, components);
  // Component fields offer only what's here; an override naming one that's gone still shows.
  const overridden = overrides && field in overrides;
  const current = overridden ? encode(overrides![field]) : THEME_DEFAULT;
  const all: Option[] = [{ value: THEME_DEFAULT, label: `Theme default (${label(base[field] ?? null)})` }, ...options];
  if (overridden && !all.some((o) => o.value === current)) all.push({ value: current, label: label(overrides![field]) });
  return (
    <FormField label={spec.label}>
      {(control) => (
        <SelectField
          {...control}
          value={current}
          disabled={disabled}
          onValueChange={(v) => onChange(v === THEME_DEFAULT ? undefined : decode(v))}
          options={all}
          data-testid={`customize-${part}-${field}`}
        />
      )}
    </FormField>
  );
}

/** The seek bar's style: the built-in styles plus the enabled seek_bar components, as one choice. */
function SeekStyleSelect({ base, overrides, components, onChange, disabled }: {
  base: ThemeComponents["seek_bar"];
  overrides: Partial<ThemeComponents["seek_bar"]> | undefined;
  components: ComponentEntry[];
  onChange: (changes: Record<string, unknown>) => void;
  disabled: boolean;
}) {
  const seekComponents = components.filter((e) => e.component.target === "seek_bar");
  const describe = (style: string, ref: string | null) => (style === "module" ? componentLabel(ref, components, "None") : (SEEK_STYLES.find((s) => s.value === style)?.label ?? style));
  const overridden = Boolean(overrides?.style);
  const current = !overridden ? THEME_DEFAULT : overrides!.style === "module" ? `${MODULE_PREFIX}${overrides!.component ?? ""}` : overrides!.style!;
  const options: Option[] = [
    { value: THEME_DEFAULT, label: `Theme default (${describe(base.style, base.component)})` },
    ...SEEK_STYLES,
    ...seekComponents.map((e) => ({ value: `${MODULE_PREFIX}${e.module.id}:${e.component.id}`, label: `${e.component.title} (${e.module.name})` })),
  ];
  if (overridden && !options.some((o) => o.value === current)) options.push({ value: current, label: describe(overrides!.style!, overrides!.component ?? null) });
  return (
    <FormField label="Style" hint={seekComponents.length > 0 ? "Includes the seek bars your modules offer." : undefined}>
      {(control) => (
        <SelectField
          {...control}
          value={current}
          disabled={disabled}
          onValueChange={(v) => {
            if (v === THEME_DEFAULT) onChange({ style: undefined, component: undefined });
            else if (v.startsWith(MODULE_PREFIX)) onChange({ style: "module", component: v.slice(MODULE_PREFIX.length) });
            else onChange({ style: v, component: undefined });
          }}
          options={options}
          data-testid="customize-seek_bar-style"
        />
      )}
    </FormField>
  );
}

function PartGroup({ part, base, overrides, components, onField, onFields, disabled }: {
  part: ThemeComponentPart;
  base: ThemeComponents;
  overrides: Record<string, unknown> | undefined;
  components: ComponentEntry[];
  onField: (part: ThemeComponentPart, field: string, value: unknown) => void;
  onFields: (part: ThemeComponentPart, changes: Record<string, unknown>) => void;
  disabled: boolean;
}) {
  const [open, setOpen] = useState(false);
  const changed = overrides ? Object.keys(overrides).length : 0;
  const fields = Object.entries(PART_FIELDS[part]) as [string, FieldSpec][];
  return (
    <Collapsible open={open} onOpenChange={setOpen} className="rounded-xl border" data-testid={`customize-part-${part}`}>
      <CollapsibleTrigger className="flex w-full items-center gap-2 rounded-xl px-3 py-2.5 text-left text-sm font-medium outline-none hover:bg-accent/40 focus-visible:ring-2 focus-visible:ring-ring">
        <span className="min-w-0 flex-1 truncate">{PART_LABELS[part]}</span>
        <span className="text-xs font-normal text-muted-foreground">{changed === 0 ? "Theme default" : `${changed} change${changed === 1 ? "" : "s"}`}</span>
        <ChevronDown className={cn("size-4 shrink-0 text-muted-foreground transition-transform motion-reduce:transition-none", open && "rotate-180")} aria-hidden />
      </CollapsibleTrigger>
      <CollapsibleContent className="grid gap-3 border-t px-3 pb-3 pt-3 sm:grid-cols-2">
        {part === "seek_bar" && (
          <SeekStyleSelect base={base.seek_bar} overrides={overrides as Partial<ThemeComponents["seek_bar"]> | undefined} components={components} disabled={disabled} onChange={(changes) => onFields("seek_bar", changes)} />
        )}
        {fields
          .filter(([field]) => !(part === "seek_bar" && field === "style"))
          .map(([field, spec]) => (
            <FieldSelect
              key={field}
              part={part}
              field={field}
              spec={spec}
              base={base[part] as unknown as Record<string, unknown>}
              overrides={overrides}
              components={components}
              disabled={disabled}
              onChange={(value) => onField(part, field, value)}
            />
          ))}
      </CollapsibleContent>
    </Collapsible>
  );
}

/**
 * Settings → Appearance → "Customize": every part of the interface with "Theme default" and its options. Only
 * what you change is stored (`preferences.appearance.overrides`); "Reset all" goes back to the theme.
 */
export function CustomizeSection() {
  const look = useAppearance();
  const { preferences, save, mutation } = useSavePreferences();
  const components = useComponents();
  const prefs = preferences?.preferences ?? {};
  const { overrides, customComponents } = readAppearancePrefs(prefs);
  const count = overrideCount(overrides);
  const disabled = mutation.isPending || !preferences;
  const store = (next: Record<string, unknown>) => void save({ preferences: next });
  return (
    <SettingsSection
      title="Customize"
      id="customize"
      description={`Change single parts of ${look.theme ? `the ${look.theme.name} theme` : "Sonara’s look"}. Anything you leave on “Theme default” follows the theme you pick.`}
    >
      <div className="grid gap-2" data-testid="customize">
        {COMPONENT_PARTS.map((part) => (
          <PartGroup
            key={part}
            part={part}
            base={look.base}
            overrides={overrides[part] as Record<string, unknown> | undefined}
            components={components}
            disabled={disabled}
            onField={(p, field, value) => store(withOverride(prefs, p, field, value))}
            onFields={(p, changes) => store(withOverrides(prefs, p, changes))}
          />
        ))}
      </div>
      <div className="flex flex-wrap items-center gap-3 pt-3">
        <Button variant="outline" disabled={disabled || count === 0} onClick={() => store(writeAppearance(prefs, { overrides: {}, customComponents }))} data-testid="customize-reset">
          <RotateCcw aria-hidden /> Reset all
        </Button>
        <span className="text-sm text-muted-foreground" role="status">
          {count === 0 ? "Everything follows the theme." : `${count} change${count === 1 ? "" : "s"} on top of the theme.`}
        </span>
      </div>
      <SwitchRow
        title="Custom components from modules"
        description="Seek bars, visualizers, artwork and backgrounds that modules draw with their own code, in a sandbox without network access. Off: none of them load, and themes that use them show the built-in look."
        control={(p) => (
          <Switch {...p} checked={customComponents} disabled={disabled} onCheckedChange={(v) => store(writeAppearance(prefs, { overrides, customComponents: v }))} />
        )}
      />
    </SettingsSection>
  );
}

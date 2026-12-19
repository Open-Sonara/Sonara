"use client";

import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import type { ConfigControl, ConfigDraft } from "@/lib/modules/modules";

/** The fields of a settings form a module describes (`config_schema`, or `fields` of something it adds). */
export function ConfigFields({ controls, draft, errors, onChange }: { controls: readonly ConfigControl[]; draft: ConfigDraft; errors: Readonly<Record<string, string>>; onChange: (key: string, value: string | boolean) => void }) {
  return (
    <>
      {controls.map((c) =>
        c.kind === "boolean" ? (
          <SwitchRow key={c.key} className="py-0" title={c.title} description={c.description ?? undefined} control={(p) => <Switch {...p} checked={draft[c.key] === true} onCheckedChange={(v) => onChange(c.key, v)} />} />
        ) : (
          <FormField
            key={c.key}
            label={c.title}
            optional={!c.required}
            error={errors[c.key]}
            hint={[c.description, c.kind === "password" ? "Stored encrypted and never shown again; leave the dots to keep it." : null, c.min !== null || c.max !== null ? `From ${c.min ?? "any"} to ${c.max ?? "any"}.` : null].filter(Boolean).join(" ") || undefined}
          >
            {(control) =>
              c.kind === "select" ? (
                <SelectField {...control} className="max-w-sm" value={String(draft[c.key] ?? "")} placeholder="Choose" onValueChange={(v) => onChange(c.key, v)} options={c.options} />
              ) : (
                <Input
                  {...control}
                  className={c.kind === "integer" || c.kind === "number" ? "max-w-40" : undefined}
                  type={c.kind === "password" ? "password" : "text"}
                  inputMode={c.kind === "integer" ? "numeric" : c.kind === "number" ? "decimal" : undefined}
                  autoComplete={c.kind === "password" ? "new-password" : "off"}
                  maxLength={c.maxLength ?? undefined}
                  value={String(draft[c.key] ?? "")}
                  onChange={(e) => onChange(c.key, e.target.value)}
                />
              )
            }
          </FormField>
        ),
      )}
    </>
  );
}

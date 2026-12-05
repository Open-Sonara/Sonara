"use client";

/**
 * Sonara Quality (Phase 36), QP: `/quality/settings`, the `quality` settings group (administrators: system.manage,
 * enforced by the server). Every key is here. Settings that let Sonara act on its own or remove something say so, and
 * turning one on asks first.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { KeyRound, TriangleAlert } from "lucide-react";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { hasPermission } from "@/lib/auth/permissions";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import {
  INTEGRITY_LEVEL_LABELS,
  newlyDestructive,
  QUALITY_SETTING_GROUPS,
  qualitySettingsApi,
  qualitySettingsKey,
  qualitySettingsProblems,
  type QualitySettings,
  type SettingField,
  VERIFICATION_TRIGGERS,
} from "@/lib/quality/profiles";
import { qualityProfileKeys } from "@/lib/quality/profiles";
import { INTEGRITY_LEVELS, type IntegrityLevel } from "@/lib/quality/types";

function Field({ field, value, onChange, error }: { field: SettingField; value: unknown; onChange: (v: unknown) => void; error?: string }) {
  const note = field.destructive ? (
    <span className="flex items-start gap-1.5 text-[color-mix(in_oklab,var(--warning)_80%,black)] dark:text-warning">
      <TriangleAlert aria-hidden className="mt-0.5 size-3.5 shrink-0" />
      <span>{field.destructive}</span>
    </span>
  ) : null;
  if (field.kind === "bool") {
    return (
      <SwitchRow
        title={field.label}
        description={
          <>
            {field.description}
            {note && <span className="mt-1 block">{note}</span>}
          </>
        }
        control={(c) => <Switch {...c} checked={Boolean(value)} onCheckedChange={onChange} data-testid={`quality-setting-${field.key}`} />}
      />
    );
  }
  const hint = field.description || undefined;
  return (
    <FormField label={field.label} error={error} hint={hint} className="py-3">
      {(control) => {
        if (field.kind === "number") return <NumberInput {...control} value={typeof value === "number" ? value : null} onValueChange={onChange} suffix={field.unit} data-testid={`quality-setting-${field.key}`} />;
        if (field.kind === "time") return <Input {...control} type="time" value={typeof value === "string" ? value : ""} onChange={(e) => onChange(e.target.value || null)} className="w-40" data-testid={`quality-setting-${field.key}`} />;
        if (field.kind === "select") return <SelectField {...control} value={String(value)} onValueChange={onChange} options={[...(field.options ?? [])]} data-testid={`quality-setting-${field.key}`} />;
        return <Input {...control} value={typeof value === "string" ? value : ""} onChange={(e) => onChange(e.target.value)} maxLength={64} autoComplete="off" />;
      }}
    </FormField>
  );
}

function SettingsForm({ initial }: { initial: QualitySettings }) {
  const queryClient = useQueryClient();
  const [form, setForm] = useState<QualitySettings>(initial);
  const [saved, setSaved] = useState<QualitySettings>(initial);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [confirming, setConfirming] = useState<SettingField[] | null>(null);
  const dirty = JSON.stringify(form) !== JSON.stringify(saved);
  const save = useMutation({
    mutationFn: () => qualitySettingsApi.put(form),
    onSuccess: (next) => {
      queryClient.setQueryData(qualitySettingsKey, next);
      void queryClient.invalidateQueries({ queryKey: qualityProfileKeys.all });
      setForm(next);
      setSaved(next);
      setErrors({});
      toast.success("Quality settings saved.");
    },
    onError: (e) => {
      if (isApiError(e) && Object.keys(e.fields).length) {
        setErrors(Object.fromEntries(Object.entries(e.fields).map(([k, v]) => [k.replace(/^body\./, ""), v[0] ?? ""])));
      }
      toast.error(errorMessage(e, "Couldn’t save the Quality settings."));
    },
  });
  const set = (key: keyof QualitySettings, value: unknown) => setForm((f) => ({ ...f, [key]: value }));
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const found = qualitySettingsProblems(form);
    setErrors(found);
    if (Object.keys(found).length) {
      toast.error("Some settings need attention.");
      return;
    }
    const risky = newlyDestructive(saved, form);
    if (risky.length) setConfirming(risky);
    else save.mutate();
  };
  return (
    <form onSubmit={submit} className="grid gap-5" noValidate data-testid="quality-settings-form">
      {QUALITY_SETTING_GROUPS.map((group) => (
        <fieldset key={group.title} className="grid min-w-0 gap-1 rounded-2xl border bg-card px-4 pt-3 pb-1">
          <legend className="px-1 text-sm font-semibold">{group.title}</legend>
          {group.description && <p className="text-[0.8rem] text-muted-foreground text-pretty">{group.description}</p>}
          <div className="divide-y">
            {group.fields.map((field) => (
              <Field key={field.key} field={field} value={form[field.key]} onChange={(v) => set(field.key, v)} error={errors[field.key]} />
            ))}
          </div>
          {group.title === "Analysis and verification" && (
            <div className="grid gap-3 border-t py-3">
              <div className="grid gap-0.5">
                <h3 className="text-sm font-medium">How deep to verify</h3>
                <p className="text-[0.8rem] text-muted-foreground">Full decode and comprehensive read whole files; scheduled scans run them only inside the window.</p>
              </div>
              <div className="grid gap-3 sm:grid-cols-2">
                {VERIFICATION_TRIGGERS.map((t) => (
                  <FormField key={t.key} label={t.label} hint={t.description} error={errors[`verification.${t.key}`]}>
                    {(control) => (
                      <SelectField<IntegrityLevel>
                        {...control}
                        value={form.verification[t.key]}
                        onValueChange={(v) => setForm((f) => ({ ...f, verification: { ...f.verification, [t.key]: v } }))}
                        options={INTEGRITY_LEVELS.map((l) => ({ value: l, label: INTEGRITY_LEVEL_LABELS[l] }))}
                      />
                    )}
                  </FormField>
                ))}
              </div>
            </div>
          )}
        </fieldset>
      ))}
      <div className="sticky bottom-0 flex flex-wrap items-center justify-end gap-2 border-t bg-background/95 py-3 backdrop-blur">
        {dirty && <span className="mr-auto text-sm text-muted-foreground">Unsaved changes</span>}
        <Button type="button" variant="outline" disabled={!dirty || save.isPending} onClick={() => (setForm(saved), setErrors({}))}>
          Discard
        </Button>
        <Button type="submit" disabled={!dirty || save.isPending} data-testid="quality-settings-save">
          {save.isPending ? "Saving…" : "Save"}
        </Button>
      </div>
      <ConfirmDialog
        open={confirming !== null}
        onOpenChange={(o) => !o && setConfirming(null)}
        title="Let Sonara act on its own?"
        description={
          <span className="grid gap-2">
            <span>These settings turn on work that changes or removes things without asking each time:</span>
            {(confirming ?? []).map((f) => (
              <span key={f.key} className="block">
                <span className="font-medium text-foreground">{f.label}:</span> {f.destructive}
              </span>
            ))}
          </span>
        }
        confirmLabel="Turn on and save"
        destructive
        onConfirm={() => save.mutateAsync()}
      />
    </form>
  );
}

export function QualitySettingsPage() {
  const user = useCurrentUser();
  const admin = hasPermission(user, "system.manage");
  const settings = useQuery({ queryKey: qualitySettingsKey, queryFn: qualitySettingsApi.get, enabled: admin });
  if (!admin) {
    return <EmptyState icon={KeyRound} title="Administrators only" description="Quality settings decide what Sonara may do on its own for everyone, so they need the “Manage the system” permission (system.manage)." className="mt-2" />;
  }
  return (
    <div className="grid min-w-0 gap-4" data-testid="quality-settings-page">
      <div className="grid max-w-2xl gap-1">
        <h2 className="text-lg font-semibold">Quality settings</h2>
        <p className="text-sm text-muted-foreground text-pretty">Everything that acts on its own starts off. With these defaults, Sonara only reads the header of each new file.</p>
      </div>
      {settings.isPending ? (
        <ListSkeleton rows={6} />
      ) : settings.isError ? (
        <ErrorState error={settings.error} title="Couldn’t load the Quality settings" onRetry={() => void settings.refetch()} />
      ) : (
        <SettingsForm initial={settings.data} />
      )}
    </div>
  );
}

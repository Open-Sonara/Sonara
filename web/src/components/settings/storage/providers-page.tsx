"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, HardDrive, KeyRound, Play, Plus, Power, Puzzle, Server, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { storageApi, storageKeys } from "@/lib/storage/api";
import { flavorLabel } from "@/lib/storage/location-display";
import {
  ADDRESSING_OPTIONS,
  buildS3Credential,
  connectionFields,
  initialConnection,
  moduleSecretFields,
  validateEndpoint,
  type ConnectionDraft,
} from "@/lib/storage/location-form";
import type { AddressingStyle, Credential, CredentialIn, Flavor, Provider, ProviderIn, TestReport } from "@/lib/storage/types";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { hasErrors, type FieldErrors } from "@/lib/utils/validation";
import { PageIntro, SettingsSection } from "../settings-section";
import { AdvancedSection, S3CredentialFields } from "./location-fields";
import { PricingEditor } from "./pricing-editor";
import { NEW_LOCATION_HREF } from "./storage-overview";
import { Fact, StorageNotice, TestReportView, useStorageFlavors } from "./storage-parts";

export function providerHref(id: string): string {
  return `/settings/storage/providers/${encodeURIComponent(id)}`;
}

const CREDENTIAL_KIND_LABELS: Record<Credential["kind"], string> = {
  static: "Access key",
  env: "Environment variables",
  file: "Secret files",
  none: "No credentials",
  module: "Module settings",
};

const STATE_LABELS: Record<Credential["state"], string> = { active: "Active", pending: "Pending", retired: "Retired" };

/** What identifies a credential without revealing it: the key hint, or the variable or file names. */
export function credentialIdentity(c: Pick<Credential, "kind" | "key_hint" | "reference">): string {
  if (c.kind === "env") return [c.reference.access_key_env, c.reference.secret_env].filter(Boolean).join(", ");
  if (c.kind === "file") return [c.reference.access_key_file, c.reference.secret_file].filter(Boolean).join(", ");
  return c.key_hint ?? "";
}

function ProviderIcon({ kind }: { kind: Provider["kind"] }) {
  const Icon = kind === "local" ? Server : kind === "module" ? Puzzle : HardDrive;
  return <Icon className="mt-0.5 size-5 shrink-0 text-muted-foreground" aria-hidden />;
}

export function ProvidersPage() {
  const providers = useQuery({ queryKey: storageKeys.providers, queryFn: storageApi.providers });
  const flavors = useStorageFlavors();
  return (
    <div className="grid min-w-0 gap-6">
      <PageIntro
        title="Providers"
        description="The accounts and servers Sonara connects to, with their credentials. Locations in the same provider share its connection. New providers are added with a storage location."
        actions={
          <Button asChild variant="outline">
            <Link href={NEW_LOCATION_HREF}>
              <Plus aria-hidden /> Add a storage location
            </Link>
          </Button>
        }
      />
      {providers.isPending ? (
        <ListSkeleton rows={2} />
      ) : providers.isError ? (
        <ErrorState error={providers.error} title="Couldn’t load the providers" onRetry={() => void providers.refetch()} />
      ) : providers.data.items.length === 0 ? (
        <EmptyState icon={HardDrive} title="No providers yet" description="Providers appear here when you add a storage location." />
      ) : (
        <ul className="grid gap-2" aria-label="Providers">
          {providers.data.items.map((p) => (
            <li key={p.id} className="flex min-w-0 items-start gap-3 rounded-xl border bg-card p-4" data-testid="storage-provider" data-provider-id={p.id}>
              <ProviderIcon kind={p.kind} />
              <div className="grid min-w-0 flex-1 gap-1">
                <div className="flex min-w-0 flex-wrap items-center gap-2">
                  <Link href={providerHref(p.id)} className="font-medium break-words underline-offset-4 hover:underline">
                    {p.name}
                  </Link>
                  {p.builtin && <ToneBadge tone="neutral">Built in</ToneBadge>}
                  {p.last_test_ok === false && <ToneBadge tone="bad">Last test failed</ToneBadge>}
                </div>
                <p className="text-xs text-muted-foreground break-words">
                  {flavorLabel(p.kind, p.flavor, flavors.data?.items)} · {p.locations} location{p.locations === 1 ? "" : "s"}
                  {p.endpoint_url && <> · <span className="font-mono break-all">{p.endpoint_url}</span></>}
                </p>
                {p.credential && p.credential.kind !== "none" && (
                  <p className="text-xs text-muted-foreground break-words">
                    {CREDENTIAL_KIND_LABELS[p.credential.kind]}
                    {credentialIdentity(p.credential) && <span className="font-mono"> {credentialIdentity(p.credential)}</span>}
                    {p.credentials.some((c) => c.state === "pending") && " · a new credential is waiting to be activated"}
                  </p>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

// --- detail -------------------------------------------------------------------------------------------------------

interface ProviderDraft {
  name: string;
  endpoint_url: string;
  region: string;
  addressing_style: AddressingStyle;
  allow_private_network: boolean;
  caMode: "keep" | "replace" | "remove";
  ca_certificate: string;
  connect_timeout_s: number;
  read_timeout_s: number;
  max_attempts: number;
  config: Record<string, string | boolean>;
}

function draftFrom(p: Provider): ProviderDraft {
  const config = (p.options?.config ?? {}) as Record<string, unknown>;
  return {
    name: p.name,
    endpoint_url: p.endpoint_url ?? "",
    region: p.region ?? "",
    addressing_style: p.addressing_style,
    allow_private_network: p.allow_private_network,
    caMode: "keep",
    ca_certificate: "",
    connect_timeout_s: p.connect_timeout_s,
    read_timeout_s: p.read_timeout_s,
    max_attempts: p.max_attempts,
    config: Object.fromEntries(Object.entries(config).map(([k, v]) => [k, typeof v === "boolean" ? v : v == null ? "" : String(v)])),
  };
}

export function validateProviderDraft(d: ProviderDraft, kind: Provider["kind"]): FieldErrors {
  const errors: FieldErrors = {};
  if (!d.name.trim()) errors.name = "Give the provider a name.";
  else if (d.name.trim().length > 100) errors.name = "Use at most 100 characters.";
  if (kind === "s3") {
    const endpoint = validateEndpoint(d.endpoint_url, d.allow_private_network);
    if (endpoint) errors.endpoint_url = endpoint;
  }
  if (d.caMode === "replace" && !(d.ca_certificate.includes("-----BEGIN CERTIFICATE-----") && d.ca_certificate.includes("-----END CERTIFICATE-----"))) {
    errors.ca_certificate = "Paste the certificate in PEM format, from -----BEGIN CERTIFICATE----- to -----END CERTIFICATE-----.";
  }
  if (!Number.isInteger(d.connect_timeout_s) || d.connect_timeout_s < 1 || d.connect_timeout_s > 300) errors.connect_timeout_s = "Use 1–300 seconds.";
  if (!Number.isInteger(d.read_timeout_s) || d.read_timeout_s < 1 || d.read_timeout_s > 3600) errors.read_timeout_s = "Use 1–3600 seconds.";
  if (!Number.isInteger(d.max_attempts) || d.max_attempts < 1 || d.max_attempts > 20) errors.max_attempts = "Use 1–20 attempts.";
  return errors;
}

/** The PATCH body: only what this kind of provider has; the CA certificate only when replaced or removed. */
export function providerPatch(d: ProviderDraft, provider: Pick<Provider, "kind" | "options">, flavor: Flavor | undefined): Partial<Omit<ProviderIn, "credential" | "kind" | "flavor">> {
  const body: Partial<Omit<ProviderIn, "credential" | "kind" | "flavor">> = {
    name: d.name.trim(),
    connect_timeout_s: d.connect_timeout_s,
    read_timeout_s: d.read_timeout_s,
    max_attempts: d.max_attempts,
  };
  if (provider.kind === "s3") {
    body.endpoint_url = d.endpoint_url.trim() || null;
    body.region = d.region.trim() || null;
    body.addressing_style = d.addressing_style;
    body.allow_private_network = d.allow_private_network;
  }
  if (provider.kind === "module") {
    const config: Record<string, unknown> = {};
    for (const field of connectionFields(flavor).filter((f) => f.type !== "secret")) {
      const v = d.config[field.key];
      if (field.type === "boolean") config[field.key] = v === true;
      else if (typeof v === "string" && v.trim()) config[field.key] = field.type === "number" ? Number(v) : v.trim();
    }
    body.options = { ...provider.options, config };
  }
  if (d.caMode === "replace") body.ca_certificate = d.ca_certificate.trim();
  if (d.caMode === "remove") body.ca_certificate = null;
  return body;
}

function ConnectionEditor({ provider, flavor }: { provider: Provider; flavor: Flavor | undefined }) {
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState<ProviderDraft>(() => draftFrom(provider));
  const [shown, setShown] = useState(false);
  const errors = validateProviderDraft(draft, provider.kind);
  const set = <K extends keyof ProviderDraft>(key: K, value: ProviderDraft[K]) => setDraft((d) => ({ ...d, [key]: value }));
  const save = useMutation({
    mutationFn: () => storageApi.updateProvider(provider.id, providerPatch(draft, provider, flavor)),
    onSuccess: (p) => {
      queryClient.setQueryData(storageKeys.provider(p.id), p);
      void queryClient.invalidateQueries({ queryKey: storageKeys.providers, exact: true });
      setDraft(draftFrom(p));
      toast.success(`Saved “${p.name}”. Test its locations to check the new settings.`);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save the provider.")),
  });
  const moduleFields = provider.kind === "module" ? connectionFields(flavor).filter((f) => f.type !== "secret") : [];
  const submit = (e: FormEvent) => {
    e.preventDefault();
    setShown(true);
    if (hasErrors(errors)) {
      toast.error("Check the highlighted fields.");
      return;
    }
    save.mutate();
  };
  const err = shown ? errors : {};
  return (
    <form noValidate onSubmit={submit}>
      <SettingsSection
        id="provider-connection"
        title="Connection"
        footer={
          <Button type="submit" disabled={save.isPending}>
            {save.isPending ? "Saving…" : "Save changes"}
          </Button>
        }
      >
        <div className="grid gap-4">
          <FormField label="Name" error={err.name}>
            {(c) => <Input {...c} value={draft.name} onChange={(e) => set("name", e.target.value)} maxLength={100} autoComplete="off" />}
          </FormField>
          {provider.kind === "s3" && (
            <div className="grid gap-4 sm:grid-cols-2">
              <FormField label="Endpoint" optional error={err.endpoint_url} className="sm:col-span-2">
                {(c) => <Input {...c} className="font-mono" value={draft.endpoint_url} onChange={(e) => set("endpoint_url", e.target.value)} autoComplete="off" spellCheck={false} />}
              </FormField>
              <FormField label="Region" optional>
                {(c) => <Input {...c} value={draft.region} onChange={(e) => set("region", e.target.value)} autoComplete="off" spellCheck={false} />}
              </FormField>
              <FormField label="Addressing style">
                {(c) => <SelectField<AddressingStyle> {...c} value={draft.addressing_style} onValueChange={(v) => set("addressing_style", v)} options={ADDRESSING_OPTIONS} />}
              </FormField>
            </div>
          )}
          {moduleFields.length > 0 && (
            <div className="grid gap-4 sm:grid-cols-2">
              {moduleFields.map((f) =>
                f.type === "boolean" ? (
                  <div key={f.key} className="rounded-xl border px-4 sm:col-span-2">
                    <SwitchRow title={f.label} description={f.help ?? undefined} control={(p) => <Switch {...p} checked={draft.config[f.key] === true} onCheckedChange={(v) => setDraft((d) => ({ ...d, config: { ...d.config, [f.key]: v } }))} />} />
                  </div>
                ) : (
                  <FormField key={f.key} label={f.label} optional={!f.required} hint={f.help ?? undefined}>
                    {(c) => (
                      <Input
                        {...c}
                        value={typeof draft.config[f.key] === "string" ? (draft.config[f.key] as string) : ""}
                        onChange={(e) => setDraft((d) => ({ ...d, config: { ...d.config, [f.key]: e.target.value } }))}
                        placeholder={f.placeholder ?? undefined}
                        autoComplete="off"
                      />
                    )}
                  </FormField>
                ),
              )}
            </div>
          )}
          <AdvancedSection title="Advanced: certificate, timeouts and private networks" forceOpen={Boolean(err.ca_certificate || err.connect_timeout_s || err.read_timeout_s || err.max_attempts)}>
            {provider.kind === "s3" && (
              <SwitchRow
                className="pt-0"
                title="Provider on my private network"
                description="Allows local network addresses and plain http for this provider. It works only while “Allow private network endpoints” is on in the storage settings."
                control={(p) => <Switch {...p} checked={draft.allow_private_network} onCheckedChange={(v) => set("allow_private_network", v)} />}
              />
            )}
            <div className="grid gap-2">
              <p className="text-sm font-medium">Custom CA certificate</p>
              <p className="text-xs text-muted-foreground">{provider.has_ca_certificate ? "A custom certificate is set." : "None: the system’s trusted certificates are used."}</p>
              <div className="flex flex-wrap gap-2">
                {draft.caMode !== "replace" && (
                  <Button type="button" size="sm" variant="outline" onClick={() => set("caMode", "replace")}>
                    {provider.has_ca_certificate ? "Replace certificate" : "Add a certificate"}
                  </Button>
                )}
                {provider.has_ca_certificate && draft.caMode !== "remove" && (
                  <Button type="button" size="sm" variant="ghost" onClick={() => set("caMode", "remove")}>
                    Remove certificate
                  </Button>
                )}
                {draft.caMode !== "keep" && (
                  <Button type="button" size="sm" variant="ghost" onClick={() => setDraft((d) => ({ ...d, caMode: "keep", ca_certificate: "" }))}>
                    Keep it as it is
                  </Button>
                )}
              </div>
              {draft.caMode === "remove" && <p className="text-xs text-warning">The certificate is removed when you save.</p>}
              {draft.caMode === "replace" && (
                <FormField label="Certificate (PEM)" error={err.ca_certificate}>
                  {(c) => <Textarea {...c} className="min-h-24 font-mono text-xs" value={draft.ca_certificate} onChange={(e) => set("ca_certificate", e.target.value)} placeholder="-----BEGIN CERTIFICATE-----" spellCheck={false} />}
                </FormField>
              )}
            </div>
            <div className="grid gap-4 sm:grid-cols-3">
              <FormField label="Connect timeout" error={err.connect_timeout_s}>
                {(c) => <NumberInput {...c} value={draft.connect_timeout_s} onValueChange={(v) => set("connect_timeout_s", v)} suffix="s" />}
              </FormField>
              <FormField label="Read timeout" error={err.read_timeout_s}>
                {(c) => <NumberInput {...c} value={draft.read_timeout_s} onValueChange={(v) => set("read_timeout_s", v)} suffix="s" />}
              </FormField>
              <FormField label="Attempts" error={err.max_attempts}>
                {(c) => <NumberInput {...c} value={draft.max_attempts} onValueChange={(v) => set("max_attempts", v)} />}
              </FormField>
            </div>
          </AdvancedSection>
        </div>
      </SettingsSection>
    </form>
  );
}

function AddCredentialDialog({ provider, flavor, open, onOpenChange }: { provider: Provider; flavor: Flavor | undefined; open: boolean; onOpenChange: (open: boolean) => void }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">{open && <AddCredentialForm provider={provider} flavor={flavor} onDone={() => onOpenChange(false)} />}</DialogContent>
    </Dialog>
  );
}

export function validateCredentialDraft(d: ConnectionDraft, kind: Provider["kind"], secrets: { key: string; label: string; required: boolean }[]): FieldErrors {
  const errors: FieldErrors = {};
  if (kind === "module") {
    for (const f of secrets) if (f.required && !(typeof d.values[f.key] === "string" && d.values[f.key])) errors[f.key] = `Enter the ${f.label.toLowerCase()}.`;
    return errors;
  }
  if (d.credentialKind === "static") {
    if (!d.accessKeyId.trim()) errors.accessKeyId = "Enter the access key ID.";
    if (!d.secretAccessKey) errors.secretAccessKey = "Enter the secret access key.";
  } else if (d.credentialKind === "env") {
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(d.accessKeyEnv.trim())) errors.accessKeyEnv = "Enter the name of an environment variable.";
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(d.secretEnv.trim())) errors.secretEnv = "Enter the name of an environment variable.";
  } else {
    if (!d.accessKeyFile.trim().startsWith("/")) errors.accessKeyFile = "Enter the full path of the file.";
    if (!d.secretFile.trim().startsWith("/")) errors.secretFile = "Enter the full path of the file.";
  }
  return errors;
}

function AddCredentialForm({ provider, flavor, onDone }: { provider: Provider; flavor: Flavor | undefined; onDone: () => void }) {
  const queryClient = useQueryClient();
  const [label, setLabel] = useState("");
  const [draft, setDraft] = useState<ConnectionDraft>(() => initialConnection(undefined));
  const [shown, setShown] = useState(false);
  const secrets = moduleSecretFields(flavor);
  const errors = validateCredentialDraft(draft, provider.kind, secrets);
  const add = useMutation({
    mutationFn: () => {
      const body: CredentialIn =
        provider.kind === "module"
          ? { kind: "module", values: Object.fromEntries(secrets.map((f) => [f.key, draft.values[f.key] ?? ""])), ...(label.trim() ? { label: label.trim() } : {}) }
          : buildS3Credential(draft, label);
      return storageApi.addCredential(provider.id, body);
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: storageKeys.provider(provider.id) });
      void queryClient.invalidateQueries({ queryKey: storageKeys.providers, exact: true });
      toast.success("Credential added. Test it, then activate it.");
      onDone();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t add the credential.")),
  });
  return (
    <form
      noValidate
      className="grid gap-4"
      onSubmit={(e) => {
        e.preventDefault();
        setShown(true);
        if (!hasErrors(errors)) add.mutate();
      }}
    >
      <DialogHeader>
        <DialogTitle>Add a credential</DialogTitle>
        <DialogDescription>It starts as pending. The current credential keeps working until you test and activate the new one.</DialogDescription>
      </DialogHeader>
      <FormField label="Label" optional hint="For example “Key from March”.">
        {(c) => <Input {...c} value={label} onChange={(e) => setLabel(e.target.value)} maxLength={100} autoComplete="off" />}
      </FormField>
      {provider.kind === "module" ? (
        secrets.length > 0 ? (
          secrets.map((f) => (
            <FormField key={f.key} label={f.label} optional={!f.required} error={shown ? errors[f.key] : undefined} hint={f.help ?? undefined}>
              {(c) => (
                <Input
                  {...c}
                  type="password"
                  className="font-mono"
                  value={typeof draft.values[f.key] === "string" ? (draft.values[f.key] as string) : ""}
                  onChange={(e) => setDraft((d) => ({ ...d, values: { ...d.values, [f.key]: e.target.value } }))}
                  autoComplete="new-password"
                  data-1p-ignore
                  data-lpignore="true"
                  spellCheck={false}
                />
              )}
            </FormField>
          ))
        ) : (
          <p className="text-sm text-muted-foreground">This module’s storage has no secret settings.</p>
        )
      ) : (
        <S3CredentialFields draft={draft} onChange={setDraft} errors={shown ? errors : {}} />
      )}
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={add.isPending} data-testid="credential-add-submit">
          {add.isPending ? "Adding…" : "Add credential"}
        </Button>
      </DialogFooter>
    </form>
  );
}

function CredentialRow({ provider, credential, report, onTested }: { provider: Provider; credential: Credential; report: TestReport | undefined; onTested: (r: TestReport) => void }) {
  const queryClient = useQueryClient();
  const [removing, setRemoving] = useState(false);
  const [activating, setActivating] = useState(false);
  const c = credential;
  const test = useMutation({
    mutationFn: () => storageApi.testCredential(provider.id, c.id),
    onSuccess: onTested,
    onError: (e) => toast.error(errorMessage(e, "Couldn’t test the credential.")),
  });
  const identity = credentialIdentity(c);
  const spoken = c.label || `${CREDENTIAL_KIND_LABELS[c.kind].toLowerCase()}${c.key_hint ? ` ${c.key_hint}` : ""}`;
  return (
    <li className="grid min-w-0 gap-2 rounded-xl border bg-background/40 p-3" data-testid="credential" data-state={c.state}>
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <ToneBadge tone={c.state === "active" ? "good" : c.state === "pending" ? "warning" : "neutral"}>{STATE_LABELS[c.state]}</ToneBadge>
        <span className="text-sm font-medium break-words">{c.label || CREDENTIAL_KIND_LABELS[c.kind]}</span>
        {identity && <span className="font-mono text-xs break-all text-muted-foreground" data-testid="credential-hint">{identity}</span>}
      </div>
      <p className="text-xs text-muted-foreground">
        {CREDENTIAL_KIND_LABELS[c.kind]} · added {formatRelativeTime(c.created_at)}
        {c.activated_at && ` · activated ${formatRelativeTime(c.activated_at)}`}
        {c.last_used_at && ` · last used ${formatRelativeTime(c.last_used_at)}`}
      </p>
      {report && <TestReportView report={report} testId="credential-test-report" />}
      <div className="flex flex-wrap gap-1.5">
        {c.state !== "retired" && (
          <Button size="sm" variant="outline" onClick={() => test.mutate()} disabled={test.isPending}>
            <Play aria-hidden /> {test.isPending ? "Testing…" : "Test"}{" "}
            <span className="sr-only">{spoken}</span>
          </Button>
        )}
        {c.state === "pending" && (
          <Button size="sm" onClick={() => setActivating(true)} disabled={!report?.ok} title={report?.ok ? undefined : "Test it first"} data-testid="credential-activate">
            <Power aria-hidden /> Activate{" "}
            <span className="sr-only">{spoken}</span>
          </Button>
        )}
        {c.state === "retired" && (
          <Button size="sm" variant="ghost" className="text-destructive hover:text-destructive" onClick={() => setRemoving(true)}>
            <Trash2 aria-hidden /> Delete{" "}
            <span className="sr-only">{spoken}</span>
          </Button>
        )}
      </div>
      {c.state === "pending" && !report?.ok && <p className="text-xs text-muted-foreground">Test it first; a credential is activated only after a passing test.</p>}
      <ConfirmDialog
        open={activating}
        onOpenChange={setActivating}
        title="Activate this credential?"
        description="Sonara switches every location of this provider to it right away. The current credential is retired; you can delete it afterwards."
        confirmLabel="Activate"
        onConfirm={async () => {
          try {
            const p = await storageApi.activateCredential(provider.id, c.id);
            queryClient.setQueryData(storageKeys.provider(provider.id), p);
            void queryClient.invalidateQueries({ queryKey: storageKeys.providers, exact: true });
            toast.success("The new credential is active. The previous one is retired.");
          } catch (error) {
            toast.error(errorMessage(error, "Couldn’t activate it."));
            throw error;
          }
        }}
      />
      <ConfirmDialog
        open={removing}
        onOpenChange={setRemoving}
        title="Delete this retired credential?"
        description="Sonara forgets it. Also revoke the key at the provider if nothing else uses it."
        confirmLabel="Delete"
        destructive
        onConfirm={async () => {
          try {
            await storageApi.deleteCredential(provider.id, c.id);
            void queryClient.invalidateQueries({ queryKey: storageKeys.provider(provider.id) });
            toast.success("Credential deleted.");
          } catch (error) {
            toast.error(isApiError(error) && error.status === 409 ? "Only retired credentials can be deleted." : errorMessage(error, "Couldn’t delete it."));
            throw error;
          }
        }}
      />
    </li>
  );
}

function Credentials({ provider, flavor }: { provider: Provider; flavor: Flavor | undefined }) {
  const [adding, setAdding] = useState(false);
  const [reports, setReports] = useState<Record<string, TestReport>>({});
  const order: Credential["state"][] = ["active", "pending", "retired"];
  const list = [...provider.credentials].sort((a, b) => order.indexOf(a.state) - order.indexOf(b.state) || b.created_at.localeCompare(a.created_at));
  return (
    <SettingsSection
      id="provider-credentials"
      title="Credentials"
      description="To rotate keys: add the new credential, test it, then activate it. Sonara never shows a stored secret again, only the last characters of an access key or the names of variables and files."
      footer={
        <Button variant="outline" onClick={() => setAdding(true)} data-testid="credential-add">
          <KeyRound aria-hidden /> Add a credential
        </Button>
      }
    >
      {list.length === 0 ? (
        <p className="text-sm text-muted-foreground">No credentials yet.</p>
      ) : (
        <ul className="grid gap-2" aria-label="Credentials">
          {list.map((c) => (
            <CredentialRow key={c.id} provider={provider} credential={c} report={reports[c.id]} onTested={(r) => setReports((m) => ({ ...m, [c.id]: r }))} />
          ))}
        </ul>
      )}
      <AddCredentialDialog provider={provider} flavor={flavor} open={adding} onOpenChange={setAdding} />
    </SettingsSection>
  );
}

export function ProviderDetailPage({ id }: { id: string }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const detail = useQuery({ queryKey: storageKeys.provider(id), queryFn: () => storageApi.provider(id) });
  const flavors = useStorageFlavors();
  const [removing, setRemoving] = useState(false);
  if (detail.isPending) return <Skeleton className="h-96" />;
  if (detail.isError)
    return (
      <div className="grid gap-4">
        <ErrorState error={detail.error} title={isApiError(detail.error) && detail.error.status === 404 ? "This provider doesn’t exist" : "Couldn’t load the provider"} onRetry={() => void detail.refetch()} />
        <Button asChild variant="outline" className="justify-self-start">
          <Link href="/settings/storage/providers">
            <ArrowLeft aria-hidden /> Providers
          </Link>
        </Button>
      </div>
    );
  const p = detail.data;
  const flavor = flavors.data?.items.find((f) => f.kind === p.kind && f.flavor === p.flavor);
  return (
    <div className="grid min-w-0 gap-6" data-testid="provider-page">
      <div className="grid gap-3">
        <Link href="/settings/storage/providers" className="flex w-fit items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
          <ArrowLeft className="size-4" aria-hidden /> Providers
        </Link>
        <div className="flex min-w-0 flex-wrap items-end justify-between gap-3">
          <div className="grid min-w-0 gap-1.5">
            <h2 className="text-lg font-semibold tracking-tight break-words">{p.name}</h2>
            <div className="flex flex-wrap items-center gap-1.5">
              <ToneBadge tone="neutral">{flavorLabel(p.kind, p.flavor, flavors.data?.items)}</ToneBadge>
              {p.builtin && <ToneBadge tone="neutral">Built in</ToneBadge>}
            </div>
            <p className="text-sm text-muted-foreground">
              {p.locations} location{p.locations === 1 ? "" : "s"}
              {p.last_test_at && ` · last test ${p.last_test_ok ? "passed" : "failed"} ${formatRelativeTime(p.last_test_at)}`}
            </p>
          </div>
          {!p.builtin && (
            <Button variant="ghost" className="text-destructive hover:text-destructive" onClick={() => setRemoving(true)} data-testid="provider-delete">
              <Trash2 aria-hidden /> Delete provider
            </Button>
          )}
        </div>
      </div>
      {p.builtin ? (
        <>
          <StorageNotice tone="info" title="Built in" testId="provider-builtin">
            “{p.name}” is how Sonara reaches folders on this server. It can’t be changed or deleted.
          </StorageNotice>
          <dl className="grid gap-3 rounded-2xl border bg-card p-5 sm:grid-cols-3">
            <Fact label="Connect timeout">{p.connect_timeout_s} s</Fact>
            <Fact label="Read timeout">{p.read_timeout_s} s</Fact>
            <Fact label="Added">{formatDateTime(p.created_at)}</Fact>
          </dl>
        </>
      ) : (
        <>
          <ConnectionEditor key={`${p.id}-${p.name}-${p.endpoint_url}`} provider={p} flavor={flavor} />
          {(p.kind === "s3" || p.kind === "module") && <Credentials provider={p} flavor={flavor} />}
          <PricingEditor key={`${p.id}-pricing`} provider={p} />
        </>
      )}
      <ConfirmDialog
        open={removing}
        onOpenChange={setRemoving}
        title={`Delete “${p.name}”?`}
        description="Sonara forgets this provider and its credentials. Nothing is deleted at the provider. A provider that still has storage locations can’t be deleted."
        confirmLabel="Delete provider"
        destructive
        onConfirm={async () => {
          try {
            await storageApi.deleteProvider(p.id);
            void queryClient.invalidateQueries({ queryKey: storageKeys.all });
            toast.success(`Deleted “${p.name}”.`);
            router.push("/settings/storage/providers");
          } catch (error) {
            toast.error(
              isApiError(error) && error.status === 409 && p.locations > 0
                ? `“${p.name}” still has ${p.locations} storage location${p.locations === 1 ? "" : "s"}. Delete ${p.locations === 1 ? "it" : "them"} first.`
                : errorMessage(error, "Couldn’t delete the provider."),
            );
            throw error;
          }
        }}
      />
    </div>
  );
}

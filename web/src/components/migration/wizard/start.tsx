"use client";

/**
 * Sonara Migration (Phase 38), MX: the wizard's first two stages (§54.5): where you're coming from, and connecting it.
 * Export files are uploaded; services and servers get their address and credential, which goes straight to the
 * server's encrypted credential store when the source is created and is never kept in this page's state afterwards
 * (MX42). The draft (a plan) is saved on the server as soon as the source works, so the wizard resumes anywhere.
 * Sources Sonara can't read, or that aren't built on this server yet, are listed with their reasons, never as options.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronRight, FileUp, Plug, ShieldAlert, Upload } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useId, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { migrationApi, migrationKeys } from "@/lib/migration/api";
import { centerApi, wizardHref } from "@/lib/migration/center";
import type { CredentialInput, CredentialKind, CredentialRemoval, ProviderInfo, SourceInput, SourceView, UploadView } from "@/lib/migration/types";
import { formatBytes } from "@/lib/utils/format";
import { availableParts, UPLOAD_PARTS } from "../parts";
import { PartPanel, Section } from "../shared";
import { useSourcesList } from "../use-names";

const CREDENTIAL_LABELS: Record<CredentialKind, string> = { api_key: "API key", token: "Access token", password: "Password", oauth_ref: "Connected account" };

/** Providers sorted into what can be connected now, what needs an administrator, and what isn't available (with why). */
export function sortProviders(items: ProviderInfo[]): { usable: ProviderInfo[]; needsAdmin: ProviderInfo[]; unavailable: ProviderInfo[] } {
  const byName = (a: ProviderInfo, b: ProviderInfo) => a.name.localeCompare(b.name);
  return {
    usable: items.filter((p) => p.available && p.allowed).sort(byName),
    needsAdmin: items.filter((p) => p.available && !p.allowed).sort(byName),
    unavailable: items.filter((p) => !p.available).sort(byName),
  };
}

/** Whether a source type is read from uploaded export files (no address or credential). */
export function usesUploads(p: Pick<ProviderInfo, "auth_methods" | "export_formats" | "id">): boolean {
  return p.auth_methods.length === 0 && (p.export_formats.length > 0 || p.id === "files");
}

function ProviderChoice({ provider, onChoose }: { provider: ProviderInfo; onChoose: () => void }) {
  return (
    <li>
      <button type="button" onClick={onChoose} className="flex w-full min-w-0 items-center gap-3 rounded-xl border bg-card p-3 text-left outline-none transition-colors hover:bg-accent/40 focus-visible:ring-2 focus-visible:ring-ring" data-testid="provider-choice" data-provider={provider.id}>
        {usesUploads(provider) ? <FileUp className="size-4 shrink-0 text-muted-foreground" aria-hidden /> : <Plug className="size-4 shrink-0 text-muted-foreground" aria-hidden />}
        <span className="min-w-0 flex-1">
          <span className="block font-medium">{provider.name}</span>
          <span className="block text-sm text-muted-foreground">
            {usesUploads(provider) ? `Upload ${provider.export_formats.length ? provider.export_formats.join(", ") : "export"} files` : provider.scopes.includes("server") ? "A whole server" : "Your account"}
            {provider.supported_versions ? ` · ${provider.supported_versions}` : ""}
          </span>
        </span>
        <ChevronRight className="size-4 text-muted-foreground" aria-hidden />
      </button>
    </li>
  );
}

/** After the source is created: test it, save the draft, open the wizard on it. */
/** Saves the draft once the source works: a new plan, or the given draft (a template's, which has no source yet). */
function useStartDraft(planId?: UUID) {
  const router = useRouter();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ source, name }: { source: SourceView; name: string }) => {
      if (planId) return centerApi.advance(planId, "connection", { source_id: source.id });
      const plan = await migrationApi.createPlan({ source_id: source.id, name });
      await centerApi.advance(plan.id, "connection", { source_id: source.id });
      return plan;
    },
    onSuccess: (plan) => {
      void queryClient.invalidateQueries({ queryKey: migrationKeys.plans });
      if (planId) void queryClient.invalidateQueries({ queryKey: migrationKeys.plan(planId) });
      router.replace(wizardHref(plan.id));
    },
    onError: (error) => toast.error(errorMessage(error)),
  });
}

interface ConnectProps {
  provider: ProviderInfo;
  onBack: () => void;
  planId?: UUID;
}

function UploadConnect({ provider, onBack, planId }: ConnectProps) {
  const user = useCurrentUser();
  const inputId = useId();
  const [uploads, setUploads] = useState<UploadView[]>([]);
  const [uploading, setUploading] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const start = useStartDraft(planId);
  const parts = availableParts(UPLOAD_PARTS, user);
  const connect = useMutation({
    mutationFn: async () => {
      const source = await migrationApi.createSource({ adapter: provider.id, upload_ids: uploads.map((u) => u.id) });
      const tested = await migrationApi.testSource(source.id);
      if (!tested.ok) throw new Error(tested.detail ?? "Sonara couldn’t read these files.");
      return source;
    },
    onSuccess: (source) => start.mutate({ source, name: uploads.length === 1 ? uploads[0].filename : provider.name }),
    onError: (error) => setFailed(errorMessage(error)),
  });
  const add = async (files: FileList | null) => {
    if (!files?.length) return;
    setUploading(true);
    setFailed(null);
    try {
      for (const file of Array.from(files)) {
        const done = await migrationApi.uploadFile(file, file.name);
        setUploads((prev) => [...prev, done]);
      }
    } catch (error) {
      setFailed(errorMessage(error));
    } finally {
      setUploading(false);
    }
  };
  return (
    <Section id="wizard-connect" title={`Upload your ${provider.name} files`} description="Files are kept only for this migration and deleted afterwards. Nothing is imported until you approve the preview.">
      <div className="grid gap-3">
        <label htmlFor={inputId} className="flex cursor-pointer flex-col items-center gap-2 rounded-xl border border-dashed p-6 text-center text-sm outline-none focus-within:ring-2 focus-within:ring-ring">
          <Upload className="size-5 text-muted-foreground" aria-hidden />
          <span className="font-medium">Choose files</span>
          <span className="text-muted-foreground">{provider.export_formats.length ? provider.export_formats.join(", ") : "Export files or archives"}</span>
          <input id={inputId} type="file" multiple className="sr-only" onChange={(e) => void add(e.target.files)} disabled={uploading} data-testid="upload-input" />
        </label>
        {uploading && <p role="status" className="text-sm">Uploading…</p>}
        {uploads.length > 0 && (
          <ul className="grid gap-1 text-sm" aria-label="Uploaded files">
            {uploads.map((u) => (
              <li key={u.id} className="flex flex-wrap gap-2">
                <span className="font-medium break-all">{u.filename}</span>
                <span className="text-muted-foreground">
                  {formatBytes(u.size_bytes)} · {u.detected_kind}
                </span>
              </li>
            ))}
          </ul>
        )}
        {failed && (
          <p role="alert" className="text-sm text-destructive">
            {failed}
          </p>
        )}
        {parts.map((part) => (
          <PartPanel key={part.heading} heading={part.heading}>
            <part.Component onUploaded={(u) => setUploads((prev) => [...prev, u])} disabled={uploading} />
          </PartPanel>
        ))}
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" onClick={onBack}>
            Back
          </Button>
          <Button onClick={() => connect.mutate()} disabled={uploads.length === 0 || uploading || connect.isPending || start.isPending}>
            Continue
          </Button>
        </div>
      </div>
    </Section>
  );
}

interface ConfigField {
  label?: string;
  description?: string;
  secret?: boolean;
  required?: boolean;
}

function CredentialConnect({ provider, onBack, planId }: ConnectProps) {
  const server = provider.scopes.includes("server") && !provider.scopes.includes("personal");
  const [name, setName] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [kind, setKind] = useState<CredentialKind>((provider.auth_methods[0] as CredentialKind | undefined) ?? "api_key");
  const [username, setUsername] = useState("");
  const [keep, setKeep] = useState<"default" | CredentialRemoval>("default");
  const [config, setConfig] = useState<Record<string, string>>({});
  const [failed, setFailed] = useState<string | null>(null);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [created, setCreated] = useState<SourceView | null>(null);
  const [checking, setChecking] = useState(false);
  const start = useStartDraft(planId);
  const schema = (provider.config_schema ?? {}) as Record<string, ConfigField>;

  // Secrets are read from the form when it's sent and never put in this page's state (MX42); the inputs are cleared
  // once the source is saved.
  const submit = async (form: HTMLFormElement) => {
    const read = (field: string) => (form.elements.namedItem(field) as HTMLInputElement | null)?.value ?? "";
    const extra: Record<string, string> = {};
    const settings: Record<string, unknown> = {};
    for (const [key, field] of Object.entries(schema)) {
      const value = (field.secret ? read(`config-${key}`) : (config[key] ?? "")).trim();
      if (!value) continue;
      if (field.secret) extra[key] = value;
      else settings[key] = value;
    }
    if (kind === "password" && username.trim()) extra.username = username.trim();
    const secret = read("secret");
    const credential: CredentialInput | undefined = provider.auth_methods.length ? { kind, secret: secret || undefined, extra: Object.keys(extra).length ? extra : undefined, remove_after: keep === "default" ? undefined : keep } : undefined;
    const input: SourceInput = { adapter: provider.id, name: name.trim() || undefined, base_url: baseUrl.trim() || undefined, account_ref: kind === "password" && username.trim() ? username.trim() : undefined, settings: Object.keys(settings).length ? settings : undefined, credential };
    setChecking(true);
    setFailed(null);
    setFieldErrors({});
    try {
      // a source that failed its test is corrected in place (the credential is replaced, never shown)
      const source = created ? await migrationApi.updateSource(created.id, { name: input.name, base_url: input.base_url, account_ref: input.account_ref, settings: input.settings, credential }) : await migrationApi.createSource(input);
      setCreated(source);
      for (const el of Array.from(form.querySelectorAll<HTMLInputElement>("input[type=password]"))) el.value = "";
      const tested = await migrationApi.testSource(source.id);
      if (!tested.ok) {
        setFailed(tested.detail ?? "The connection test failed. Check the address and the credential, then try again.");
        return;
      }
      start.mutate({ source, name: source.name });
    } catch (error) {
      setFieldErrors(isApiError(error) ? error.fieldErrors : {});
      setFailed(errorMessage(error));
    } finally {
      setChecking(false);
    }
  };

  return (
    <Section id="wizard-connect" title={`Connect ${provider.name}`} description="Sonara only reads from it and never changes anything there. The credential is stored encrypted and never shown again.">
      <form
        className="grid gap-4"
        onSubmit={(e) => {
          e.preventDefault();
          void submit(e.currentTarget);
        }}
        autoComplete="off"
      >
        <FormField label="Name" optional hint="How this source is listed in Sonara.">
          {(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} placeholder={provider.name} />}
        </FormField>
        {provider.scopes.includes("server") && (
          <FormField label="Address" hint={server ? "For example https://music.example.org or http://192.168.1.20:4533" : undefined} error={fieldErrors.base_url ?? null}>
            {(control) => <Input {...control} type="url" inputMode="url" value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} required={server} />}
          </FormField>
        )}
        {provider.auth_methods.length > 1 && (
          <FormField label="Sign in with">{(control) => <SelectField {...control} value={kind} onValueChange={setKind} options={provider.auth_methods.map((m) => ({ value: m as CredentialKind, label: CREDENTIAL_LABELS[m as CredentialKind] ?? m }))} />}</FormField>
        )}
        {kind === "password" && <FormField label="Username">{(control) => <Input {...control} value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="off" />}</FormField>}
        {provider.auth_methods.length > 0 && kind !== "oauth_ref" && (
          <FormField label={CREDENTIAL_LABELS[kind]} hint={created ? "Enter it again to try once more: it isn’t kept in this page." : "Sent once over this connection and stored encrypted on the server."}>
            {(control) => <Input {...control} type="password" name="secret" autoComplete="new-password" spellCheck={false} required />}
          </FormField>
        )}
        {Object.entries(schema).map(([key, field]) => (
          <FormField key={key} label={field.label ?? key} hint={field.description} optional={!field.required}>
            {(control) => (field.secret ? <Input {...control} type="password" name={`config-${key}`} autoComplete="new-password" spellCheck={false} /> : <Input {...control} value={config[key] ?? ""} onChange={(e) => setConfig((prev) => ({ ...prev, [key]: e.target.value }))} />)}
          </FormField>
        ))}
        {provider.auth_methods.length > 0 && (
          <FormField label="Keep the credential">
            {(control) => (
              <SelectField
                {...control}
                value={keep}
                onValueChange={setKeep}
                options={[
                  { value: "default", label: "As this server does by default" },
                  { value: "never", label: "Keep it for later synchronizations" },
                  { value: "completion", label: "Delete it when this migration finishes" },
                ]}
              />
            )}
          </FormField>
        )}
        {provider.requirements.length > 0 && (
          <ul className="grid list-disc gap-1 pl-5 text-sm text-muted-foreground" aria-label="Requirements">
            {provider.requirements.map((r) => (
              <li key={r}>{r}</li>
            ))}
          </ul>
        )}
        {failed && (
          <p role="alert" className="rounded-xl border border-destructive/30 bg-destructive/5 p-3 text-sm">
            {failed}
          </p>
        )}
        <div className="flex flex-wrap gap-2">
          <Button type="button" variant="outline" onClick={onBack}>
            Back
          </Button>
          <Button type="submit" disabled={checking || start.isPending}>
            {checking ? "Checking the connection…" : "Connect and continue"}
          </Button>
        </div>
      </form>
    </Section>
  );
}

function ExistingSources({ onUse }: { onUse: (source: SourceView) => void }) {
  const sources = useSourcesList(false, false);
  const items = (sources.data?.items ?? []).filter((s) => s.state === "active");
  if (items.length === 0) return null;
  return (
    <Section id="wizard-existing" title="Or use a source you connected">
      <ul className="grid gap-2">
        {items.map((s) => (
          <li key={s.id}>
            <button type="button" onClick={() => onUse(s)} className="flex w-full min-w-0 items-center gap-3 rounded-xl border bg-card p-3 text-left outline-none transition-colors hover:bg-accent/40 focus-visible:ring-2 focus-visible:ring-ring">
              <Plug className="size-4 text-muted-foreground" aria-hidden />
              <span className="min-w-0 flex-1 truncate font-medium">{s.name}</span>
              <ChevronRight className="size-4 text-muted-foreground" aria-hidden />
            </button>
          </li>
        ))}
      </ul>
    </Section>
  );
}

/** The first stage: a new draft, or (with `planId`) connecting a source to a template's draft. */
export function StartMigration({ planId }: { planId?: UUID } = {}) {
  const [chosen, setChosen] = useState<UUID | null>(null);
  const providers = useQuery({ queryKey: migrationKeys.providers, queryFn: migrationApi.providers });
  const start = useStartDraft(planId);
  if (providers.isPending) {
    return (
      <LoadingRegion label="Loading source types">
        <ListSkeleton rows={4} />
      </LoadingRegion>
    );
  }
  if (providers.isError) return <ErrorState error={providers.error} onRetry={() => void providers.refetch()} />;
  const { usable, needsAdmin, unavailable } = sortProviders(providers.data.items);
  const provider = usable.find((p) => p.id === chosen) ?? null;
  if (provider) return usesUploads(provider) ? <UploadConnect provider={provider} planId={planId} onBack={() => setChosen(null)} /> : <CredentialConnect provider={provider} planId={planId} onBack={() => setChosen(null)} />;
  return (
    <div className="grid gap-6" data-testid="wizard-start">
      <Section id="wizard-source" title="Where are you coming from?" description="Choose the app, server or export you’re migrating from. Connecting it imports nothing: you choose what to import and see a preview first.">
        {usable.length === 0 ? (
          <p className="text-sm">No source type can be connected on this server yet.</p>
        ) : (
          <ul className="grid gap-2 sm:grid-cols-2">
            {usable.map((p) => (
              <ProviderChoice key={p.id} provider={p} onChoose={() => setChosen(p.id)} />
            ))}
          </ul>
        )}
      </Section>
      <ExistingSources onUse={(source) => start.mutate({ source, name: source.name })} />
      {needsAdmin.length > 0 && (
        <Section id="wizard-admin" title="Ask an administrator">
          <ul className="grid gap-1.5 text-sm">
            {needsAdmin.map((p) => (
              <li key={p.id} className="flex items-start gap-2">
                <ShieldAlert className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />
                <span>
                  <span className="font-medium">{p.name}: </span>
                  <span className="text-muted-foreground">{p.reason ?? "Only an administrator can connect a whole server."}</span>
                </span>
              </li>
            ))}
          </ul>
        </Section>
      )}
      {unavailable.length > 0 && (
        <Section id="wizard-unavailable" title="Not available" description="Sonara can’t read these, or reading them isn’t built on this server yet.">
          <ul className="grid gap-2 text-sm" data-testid="unavailable-providers">
            {unavailable.map((p) => (
              <li key={p.id} className="grid gap-0.5 rounded-xl border border-dashed p-3">
                <span className="font-medium">{p.name}</span>
                <span className="text-muted-foreground">{p.reason ?? "Not available."}</span>
                {p.alternative && <span>{p.alternative}</span>}
              </li>
            ))}
          </ul>
        </Section>
      )}
      <p className="text-sm text-muted-foreground">
        Already started one?{" "}
        <Link href="/migration/plans" className="underline-offset-4 hover:underline">
          Continue a saved configuration
        </Link>
        .
      </p>
    </div>
  );
}

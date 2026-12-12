"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, ArrowLeft, Check, ExternalLink, Eye, Power, PowerOff, RefreshCw, Stethoscope, Trash2, X } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { DeliveriesTable } from "@/components/settings/event-webhooks";
import { Button } from "@/components/ui/button";
import { RevisionsLink } from "@/components/vault/recovery/revisions-link";
import { Checkbox } from "@/components/ui/checkbox";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { CopyButton } from "@/components/ui/copy-button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { modulesApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { ModuleConnection, ModuleDetail } from "@/lib/api/types";
import {
  assetsState,
  COMPONENT_CAPABILITY_LABELS,
  COMPONENT_TARGET_LABELS,
  configBody,
  configControls,
  configDraft,
  CUSTOM_CODE_EXPLANATION,
  enableState,
  eventLabel,
  HEALTH_LABELS,
  healthTone,
  isStaticModule,
  networkLabel,
  outcomeTone,
  permissionExplanation,
  secretProblem,
  undecidedPermissions,
  type ConfigDraft,
} from "@/lib/modules/modules";
import { spectrumSupport } from "@/lib/player/spectrum";
import { cn } from "@/lib/utils";
import { formatDateTime } from "@/lib/utils/format";
import { ToneBadge } from "./blocks";
import { EMPTY_MANIFEST, ManifestErrorList, manifestErrors, ManifestInput, manifestSource, type ManifestDraft } from "./manifest-input";
import { ModuleChips, MODULES_KEY } from "./module-admin";

const detailKey = (id: string) => [...MODULES_KEY, id] as const;

function useRefresh(id: string) {
  const queryClient = useQueryClient();
  return (module?: ModuleDetail) => {
    if (module) queryClient.setQueryData(detailKey(id), module);
    void queryClient.invalidateQueries({ queryKey: ["modules"] });
  };
}

function Notice({ tone, children, testId }: { tone: "warning" | "bad"; children: React.ReactNode; testId?: string }) {
  return (
    <div role="status" className={cn("flex items-start gap-2 rounded-xl border p-3 text-sm", tone === "warning" ? "border-warning/40 bg-warning/10" : "border-destructive/40 bg-destructive/5")} data-testid={testId}>
      <AlertTriangle className={cn("mt-0.5 size-4 shrink-0", tone === "warning" ? "text-warning" : "text-destructive")} aria-hidden />
      <div className="min-w-0 break-words">{children}</div>
    </div>
  );
}

function External({ href, children }: { href: string; children: React.ReactNode }) {
  return /^https?:\/\//i.test(href) ? (
    <a href={href} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 break-all text-brand-text underline-offset-4 hover:underline">
      {children}
      <ExternalLink className="size-3.5 shrink-0" aria-hidden />
      <span className="sr-only">(opens in a new tab)</span>
    </a>
  ) : (
    <span className="break-all">{children}</span>
  );
}

/** A module's custom components (ui:custom_code): what each is for, whether its files are here, and Reload. */
function CustomComponents({ module }: { module: ModuleDetail }) {
  const refresh = useRefresh(module.id);
  const [reloaded, setReloaded] = useState<{ warning: string | null } | null>(null);
  const reload = useMutation({
    mutationFn: () => modulesApi.reload(module.id),
    onSuccess: (r) => {
      setReloaded({ warning: r.warning });
      refresh();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t reload it.")),
  });
  const components = module.frontend.components ?? [];
  const assets = module.assets;
  if (components.length === 0 && (!assets || assets.declared === 0)) return null;
  const state = assetsState(module);
  const spectrum = components.some((c) => c.capabilities.includes("audio.spectrum")) ? spectrumSupport() : null;
  const source = assets?.source ?? null;
  return (
    <section className="grid gap-3" aria-labelledby="module-components" data-testid="module-components">
      <h3 id="module-components" className="text-sm font-semibold">
        Custom components
      </h3>
      <p className="max-w-2xl text-sm text-muted-foreground text-pretty">{CUSTOM_CODE_EXPLANATION}</p>
      {components.length > 0 && (
        <ul className="grid gap-1.5">
          {components.map((c) => (
            <li key={c.id} className="grid min-w-0 gap-0.5 rounded-xl border bg-background/40 p-3 text-sm" data-testid="module-component">
              <p className="flex min-w-0 flex-wrap items-baseline gap-2">
                <span className="font-medium">{c.title}</span>
                <span className="text-xs text-muted-foreground">{COMPONENT_TARGET_LABELS[c.target] ?? c.target}</span>
              </p>
              {c.description && <p className="text-xs text-pretty">{c.description}</p>}
              <p className="text-xs text-muted-foreground">
                {c.capabilities.length ? `May use: ${c.capabilities.map((cap) => COMPONENT_CAPABILITY_LABELS[cap] ?? cap).join(", ")}` : "Uses nothing from Sonara: it only draws."}
              </p>
            </li>
          ))}
        </ul>
      )}
      {assets && assets.declared > 0 && (
        <dl className="grid gap-x-6 gap-y-1.5 text-sm sm:grid-cols-[auto_1fr]" data-testid="module-assets">
          <dt className="text-muted-foreground">Files</dt>
          <dd className="tabular-nums">
            {assets.stored} of {assets.declared} here
          </dd>
          {assets.version && (
            <>
              <dt className="text-muted-foreground">Version</dt>
              <dd>{assets.version}</dd>
            </>
          )}
          {source && (
            <>
              <dt className="text-muted-foreground">From</dt>
              <dd className="min-w-0">{source === "module" ? "The module itself (signed requests)" : <External href={source}>{source}</External>}</dd>
            </>
          )}
        </dl>
      )}
      {state && (
        <p className="flex flex-wrap items-center gap-2 text-sm" data-testid="module-assets-state">
          <ToneBadge tone={state.tone}>{state.tone === "good" ? "Ready" : state.tone === "bad" ? "Download failed" : state.tone === "warning" ? "Incomplete" : "Not downloaded"}</ToneBadge>
          <span>{state.text}</span>
        </p>
      )}
      {assets?.error && <Notice tone="bad">{assets.error}</Notice>}
      {spectrum?.state === "unavailable" && (
        <Notice tone="warning" testId="module-spectrum-unavailable">
          {spectrum.reason}
        </Notice>
      )}
      {assets && assets.declared > 0 && (
        <div className="grid gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="outline" size="sm" onClick={() => reload.mutate()} disabled={reload.isPending} data-testid="module-assets-reload">
              <RefreshCw aria-hidden /> {reload.isPending ? "Reloading…" : "Reload"}
            </Button>
            <span className="text-xs text-muted-foreground">Downloads the files again and checks each checksum.</span>
          </div>
          {reloaded &&
            (reloaded.warning ? (
              <Notice tone="warning" testId="module-assets-warning">
                {reloaded.warning}
              </Notice>
            ) : (
              <p role="status" className="text-sm text-muted-foreground">
                Reloaded.
              </p>
            ))}
        </div>
      )}
    </section>
  );
}

function Overview({ module }: { module: ModuleDetail }) {
  return (
    <div className="grid gap-4">
      {module.problems.length > 0 && (
        <Notice tone="bad" testId="module-problems">
          <p className="font-medium">It can’t run on this server:</p>
          <ul className="list-disc pl-5">
            {module.problems.map((p) => (
              <li key={p}>{p}</li>
            ))}
          </ul>
        </Notice>
      )}
      {module.warnings.map((w) => (
        <Notice key={w} tone="warning">
          {w}
        </Notice>
      ))}
      {module.last_error && <Notice tone="bad">Last error: {module.last_error}</Notice>}
      {module.description && <p className="max-w-2xl text-sm text-pretty">{module.description}</p>}
      {isStaticModule(module) && (
        <p className="max-w-2xl text-sm text-muted-foreground text-pretty" data-testid="module-static">
          Interface only: there’s no service to run, so there are no connection details. Its health only says whether its files could be downloaded.
        </p>
      )}
      <dl className="grid gap-x-6 gap-y-1.5 text-sm sm:grid-cols-[auto_1fr]">
        <dt className="text-muted-foreground">Id</dt>
        <dd className="font-mono text-xs break-all">{module.id}</dd>
        {module.author && (
          <>
            <dt className="text-muted-foreground">Author</dt>
            <dd>{module.author}</dd>
          </>
        )}
        {module.license && (
          <>
            <dt className="text-muted-foreground">License</dt>
            <dd>{module.license}</dd>
          </>
        )}
        {module.homepage && (
          <>
            <dt className="text-muted-foreground">Homepage</dt>
            <dd>
              <External href={module.homepage}>{module.homepage}</External>
            </dd>
          </>
        )}
        {module.repository && (
          <>
            <dt className="text-muted-foreground">Repository</dt>
            <dd>
              <External href={module.repository}>{module.repository}</External>
            </dd>
          </>
        )}
        {!isStaticModule(module) && (
          <>
            <dt className="text-muted-foreground">Runs at</dt>
            <dd className="font-mono text-xs break-all">
              {module.entrypoint} <span className="font-sans text-muted-foreground">({module.runtime === "remote" ? "remote service" : "container"})</span>
            </dd>
          </>
        )}
        {module.manifest_url && (
          <>
            <dt className="text-muted-foreground">Manifest</dt>
            <dd className="font-mono text-xs break-all">{module.manifest_url}</dd>
          </>
        )}
        <dt className="text-muted-foreground">Capabilities</dt>
        <dd>
          <ul className="grid gap-0.5">
            {module.capabilities.map((c) => (
              <li key={c.id}>
                <code className="font-mono text-xs">{c.id}</code> <span className="text-muted-foreground">{c.interface}</span>
              </li>
            ))}
          </ul>
        </dd>
        {module.events.length > 0 && (
          <>
            <dt className="text-muted-foreground">Events</dt>
            <dd>{module.events.map(eventLabel).join(", ")}</dd>
          </>
        )}
        {module.network && (
          <>
            <dt className="text-muted-foreground">Network</dt>
            <dd data-testid="module-network">
              {networkLabel(module.network, module.runtime)}
              {!isStaticModule(module) && <span className="block text-xs text-muted-foreground">Sonara can’t enforce this: it doesn’t run modules. Limit the module’s network where it runs, for example with an internal-only Docker network.</span>}
            </dd>
          </>
        )}
        {module.enabled_at && (
          <>
            <dt className="text-muted-foreground">Enabled</dt>
            <dd>{formatDateTime(module.enabled_at)}</dd>
          </>
        )}
      </dl>
      <CustomComponents module={module} />
      {module.versions.length > 0 && (
        <section className="grid gap-2" aria-labelledby="module-versions">
          <h3 id="module-versions" className="text-sm font-semibold">
            Versions
          </h3>
          <ul className="grid gap-1 text-sm">
            {module.versions.map((v) => (
              <li key={`${v.version}-${v.installed_at}`} className="flex flex-wrap gap-x-2">
                <span className="font-medium">{v.version}</span>
                <span className="text-muted-foreground">
                  {formatDateTime(v.installed_at)} · {v.source === "url" ? "from its address" : "pasted"} · <code className="font-mono text-xs">{v.checksum.slice(0, 12)}</code>
                </span>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

function Permissions({ module, highlight }: { module: ModuleDetail; highlight: string[] }) {
  const refresh = useRefresh(module.id);
  const decide = useMutation({
    mutationFn: ({ id, grant }: { id: string; grant: boolean }) => modulesApi.decide(module.id, grant ? { grant: [id], deny: [] } : { grant: [], deny: [id] }),
    onSuccess: (m) => refresh(m),
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save that.")),
  });
  const left = undecidedPermissions(module.permissions);
  if (module.permissions.length === 0) return <p className="text-sm text-muted-foreground">It asks for no permissions.</p>;
  return (
    <div className="grid gap-3">
      <p className="text-sm text-muted-foreground">
        {left.length > 0 ? `Decide each one; ${left.length} still waiting. It can be enabled once every permission is granted or denied.` : "Every permission is decided. Changing them replaces the module’s key."}
      </p>
      <ul className="grid gap-2" data-testid="module-permissions">
        {module.permissions.map((p) => (
          <li key={p.id} className={cn("grid min-w-0 gap-2 rounded-xl border p-3 sm:grid-cols-[1fr_auto] sm:items-center", highlight.includes(p.id) && "border-warning/60 bg-warning/5")} data-testid="module-permission">
            <div className="grid min-w-0 gap-0.5">
              <p className="flex flex-wrap items-center gap-2">
                <code className="font-mono text-sm">{p.id}</code>
                <ToneBadge tone={p.status === "granted" ? "good" : p.status === "denied" ? "bad" : "warning"}>{p.status === "requested" ? "Waiting for you" : p.status === "granted" ? "Granted" : "Denied"}</ToneBadge>
                {highlight.includes(p.id) && <ToneBadge tone="warning">New in this version</ToneBadge>}
              </p>
              <p className="text-sm text-muted-foreground">{p.description}</p>
              {permissionExplanation(p.id) && (
                <p className="rounded-lg border border-warning/40 bg-warning/10 px-2 py-1 text-xs text-pretty" data-testid="permission-explanation">
                  {permissionExplanation(p.id)}
                </p>
              )}
            </div>
            <div className="flex gap-1">
              <Button size="sm" variant={p.status === "granted" ? "default" : "outline"} aria-pressed={p.status === "granted"} disabled={decide.isPending} onClick={() => decide.mutate({ id: p.id, grant: true })} aria-label={`Grant ${p.id}`}>
                <Check aria-hidden /> Grant
              </Button>
              <Button size="sm" variant={p.status === "denied" ? "destructive" : "outline"} aria-pressed={p.status === "denied"} disabled={decide.isPending} onClick={() => decide.mutate({ id: p.id, grant: false })} aria-label={`Deny ${p.id}`}>
                <X aria-hidden /> Deny
              </Button>
            </div>
          </li>
        ))}
      </ul>
    </div>
  );
}

function ConfigForm({ module, warning, onWarning }: { module: ModuleDetail; warning: string | null; onWarning: (w: string | null) => void }) {
  const refresh = useRefresh(module.id);
  const controls = configControls(module.config_schema);
  const initial = configDraft(module.config_schema, module.config);
  const [draft, setDraft] = useState<ConfigDraft>(initial);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const save = useMutation({
    mutationFn: (values: Record<string, unknown>) => modulesApi.configure(module.id, values),
    onSuccess: (r) => {
      onWarning(r.warning);
      setErrors({});
      toast.success("Settings saved.");
      refresh();
    },
    onError: (e) => {
      if (isApiError(e) && Object.keys(e.fields).length) {
        const next: Record<string, string> = {};
        for (const [k, v] of Object.entries(e.fields)) next[k.replace(/^config\./, "")] = v[0] ?? "Check this setting.";
        setErrors(next);
      } else toast.error(errorMessage(e, "Couldn’t save the settings."));
    },
  });
  if (controls.length === 0) return <p className="text-sm text-muted-foreground">This module has no settings.</p>;
  const dirty = JSON.stringify(draft) !== JSON.stringify(initial);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    const { values, errors: found } = configBody(module.config_schema, draft);
    setErrors(found);
    if (Object.keys(found).length === 0) save.mutate(values);
  };
  const set = (key: string, value: string | boolean) => setDraft((d) => ({ ...d, [key]: value }));
  return (
    <form className="grid gap-4" noValidate onSubmit={submit} data-testid="module-config">
      {warning && <Notice tone="warning">{warning}</Notice>}
      {controls.map((c) =>
        c.kind === "boolean" ? (
          <SwitchRow key={c.key} className="py-0" title={c.title} description={c.description ?? undefined} control={(p) => <Switch {...p} checked={draft[c.key] === true} onCheckedChange={(v) => set(c.key, v)} />} />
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
                <SelectField {...control} className="max-w-sm" value={String(draft[c.key] ?? "")} placeholder="Choose" onValueChange={(v) => set(c.key, v)} options={c.options} />
              ) : (
                <Input
                  {...control}
                  className={c.kind === "integer" || c.kind === "number" ? "max-w-40" : undefined}
                  type={c.kind === "password" ? "password" : "text"}
                  inputMode={c.kind === "integer" ? "numeric" : c.kind === "number" ? "decimal" : undefined}
                  autoComplete={c.kind === "password" ? "new-password" : "off"}
                  maxLength={c.maxLength ?? undefined}
                  value={String(draft[c.key] ?? "")}
                  onChange={(e) => set(c.key, e.target.value)}
                />
              )
            }
          </FormField>
        ),
      )}
      <div className="flex flex-wrap gap-2">
        <Button type="submit" disabled={!dirty || save.isPending}>
          {save.isPending ? "Saving…" : "Save settings"}
        </Button>
        {dirty && (
          <Button type="button" variant="ghost" onClick={() => setDraft(initial)}>
            Discard changes
          </Button>
        )}
        <RevisionsLink entityType="module_config" entityId={module.id} what={`${module.name}’s settings`} className="sm:ml-auto" />
      </div>
    </form>
  );
}

/** A module's own settings form outside its page (Settings → Module settings, for administrators). */
export function ModuleSettingsForm({ moduleId }: { moduleId: string }) {
  const detail = useQuery({ queryKey: detailKey(moduleId), queryFn: () => modulesApi.get(moduleId), retry: false });
  const [warning, setWarning] = useState<string | null>(null);
  if (detail.isPending) return <Skeleton className="h-24" />;
  if (detail.isError) return <ErrorState error={detail.error} title="Couldn’t load the module’s settings" onRetry={() => void detail.refetch()} />;
  return <ConfigForm key={JSON.stringify(detail.data.config)} module={detail.data} warning={warning} onWarning={setWarning} />;
}

function Health({ module }: { module: ModuleDetail }) {
  const refresh = useRefresh(module.id);
  const [reloaded, setReloaded] = useState<{ health: string; warning: string | null; update_available: string | null } | null>(null);
  const check = useMutation({ mutationFn: () => modulesApi.health(module.id), onSuccess: () => refresh(), onError: (e) => toast.error(errorMessage(e, "Couldn’t check.")) });
  const reload = useMutation({
    mutationFn: () => modulesApi.reload(module.id),
    onSuccess: (r) => {
      setReloaded(r);
      refresh();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t reload it.")),
  });
  return (
    <div className="grid gap-3" data-testid="module-health">
      <p className="flex flex-wrap items-center gap-2 text-sm">
        <ToneBadge tone={healthTone(module.health)}>{HEALTH_LABELS[module.health] ?? module.health}</ToneBadge>
        <span className="text-muted-foreground">{module.health_checked_at ? `Checked ${formatDateTime(module.health_checked_at)}` : "Not checked yet"}</span>
      </p>
      {module.health_detail && <p className="text-sm break-words" data-testid="module-health-detail">{module.health_detail}</p>}
      <div className="flex flex-wrap gap-2">
        <Button variant="outline" onClick={() => check.mutate()} disabled={check.isPending}>
          <Stethoscope aria-hidden /> {check.isPending ? "Checking…" : "Check now"}
        </Button>
        <Button variant="outline" onClick={() => reload.mutate()} disabled={reload.isPending}>
          <RefreshCw aria-hidden /> {reload.isPending ? "Reloading…" : "Reload"}
        </Button>
      </div>
      <p className="text-xs text-muted-foreground">
        {isStaticModule(module)
          ? "Reload downloads its component files again, checks health and looks for a newer manifest at its address."
          : "Reload sends the connection details again (when it’s enabled), checks health and looks for a newer manifest at its address."}
      </p>
      {reloaded && (
        <div className="grid gap-2" data-testid="module-reload-result">
          <p className="text-sm">
            Reloaded: <ToneBadge tone={healthTone(reloaded.health)}>{HEALTH_LABELS[reloaded.health] ?? reloaded.health}</ToneBadge>
            {reloaded.update_available ? ` · version ${reloaded.update_available} is available` : ""}
          </p>
          {reloaded.warning && <Notice tone="warning">{reloaded.warning}</Notice>}
        </div>
      )}
    </div>
  );
}

function UpdateModule({ module, onUpdated }: { module: ModuleDetail; onUpdated: (newPermissions: string[]) => void }) {
  const refresh = useRefresh(module.id);
  const [draft, setDraft] = useState<ManifestDraft>(module.manifest_url ? { ...EMPTY_MANIFEST, mode: "url", url: module.manifest_url } : EMPTY_MANIFEST);
  const [problem, setProblem] = useState<string | null>(null);
  const [errors, setErrors] = useState<{ path: string; message: string }[]>([]);
  const update = useMutation({
    mutationFn: (source: Parameters<typeof modulesApi.update>[1]) => modulesApi.update(module.id, source),
    onSuccess: (m) => {
      const before = new Set(module.permissions.map((p) => p.id));
      const added = m.permissions.filter((p) => !before.has(p.id) || (p.status === "requested" && module.permissions.find((q) => q.id === p.id)?.status !== "requested")).map((p) => p.id);
      refresh(m);
      toast.success(`Now on version ${m.version}.`);
      onUpdated(added);
    },
    onError: (e) => {
      const list = manifestErrors(e);
      setErrors(list);
      setProblem(list.length ? null : errorMessage(e, "Couldn’t update the module."));
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    setErrors([]);
    setProblem(null);
    const { source, problem: local } = manifestSource(draft);
    if (!source) return setProblem(local);
    update.mutate(source);
  };
  return (
    <form className="grid gap-3" noValidate onSubmit={submit} data-testid="module-update">
      <p className="text-sm text-muted-foreground">
        Running version {module.version}
        {module.update_available ? `; version ${module.update_available} was found at its address` : ""}. New permissions wait for your review; existing grants stay.
      </p>
      <ManifestInput value={draft} onChange={setDraft} idPrefix="update-manifest" />
      {problem && (
        <p role="alert" className="text-sm text-destructive">
          {problem}
        </p>
      )}
      <ManifestErrorList errors={errors} />
      <div>
        <Button type="submit" variant="outline" disabled={update.isPending}>
          {update.isPending ? "Updating…" : "Update"}
        </Button>
      </div>
    </form>
  );
}

function ConnectionDetails({ module }: { module: ModuleDetail }) {
  const [asking, setAsking] = useState(false);
  const [details, setDetails] = useState<ModuleConnection | null>(null);
  const row = (label: string, value: string | null, empty: string) => (
    <div className="grid min-w-0 gap-1">
      <dt className="text-xs font-medium text-muted-foreground">{label}</dt>
      <dd className="flex min-w-0 flex-wrap items-center gap-2">
        {value ? (
          <>
            <code className="min-w-0 flex-1 rounded-lg border bg-background/60 px-2 py-1 font-mono text-xs break-all">{value}</code>
            <CopyButton value={value} label={`Copy ${label.toLowerCase()}`} className="h-8" />
          </>
        ) : (
          <span className="text-sm text-muted-foreground">{empty}</span>
        )}
      </dd>
    </div>
  );
  return (
    <div className="grid gap-3" data-testid="module-connection">
      <p className="text-sm text-muted-foreground">If the module couldn’t be reached when it was enabled, copy these into its environment, or start it and press Reload.</p>
      {details ? (
        <dl className="grid gap-3">
          {row("API address", details.api_url, "Set SONARA_PUBLIC_URL on the server so modules know where to reach Sonara.")}
          {row("API key", details.api_key, "Created when the module is enabled.")}
          {row("Signing secret", details.secret, "—")}
          <div className="grid gap-1">
            <dt className="text-xs font-medium text-muted-foreground">Signature</dt>
            <dd className="font-mono text-xs break-all">{details.signature}</dd>
          </div>
          <div className="grid gap-1">
            <dt className="text-xs font-medium text-muted-foreground">Granted</dt>
            <dd className="text-sm">{details.granted.join(", ") || "Nothing yet"}{details.scopes.length ? ` · key scopes: ${details.scopes.join(", ")}` : ""}</dd>
          </div>
        </dl>
      ) : (
        <div>
          <Button variant="outline" onClick={() => setAsking(true)}>
            <Eye aria-hidden /> Show connection details
          </Button>
        </div>
      )}
      <OwnSecret module={module} />
      <ConfirmDialog
        open={asking}
        onOpenChange={setAsking}
        title="Show the connection details?"
        description="The API key and signing secret are visible to you only, and viewing them is recorded in the audit log."
        confirmLabel="Show them"
        onConfirm={async () => {
          try {
            setDetails(await modulesApi.connection(module.id));
          } catch (error) {
            toast.error(errorMessage(error, "Couldn’t load the connection details."));
            throw error;
          }
        }}
      />
    </div>
  );
}

/**
 * The module checks every request's signature, the activation too. When it was started with its own secret
 * (SONARA_MODULE_SECRET), enter that secret here so Sonara signs with it; otherwise copy the signing secret above
 * into the module's environment.
 */
function OwnSecret({ module }: { module: ModuleDetail }) {
  const refresh = useRefresh(module.id);
  const [value, setValue] = useState("");
  const [warning, setWarning] = useState<string | null>(null);
  const problem = secretProblem(value);
  const save = useMutation({
    mutationFn: () => modulesApi.setSecret(module.id, value.trim()),
    onSuccess: (r) => {
      setValue("");
      setWarning(r.warning);
      toast.success(r.warning ? "Saved, but the module refused the activation." : "Sonara now signs its requests with the module’s secret.");
      refresh();
    },
    onError: (e) => toast.error(isApiError(e) && e.fields.secret?.[0] ? e.fields.secret[0] : errorMessage(e, "Couldn’t save the secret.")),
  });
  return (
    <form
      className="grid gap-2 border-t pt-4"
      onSubmit={(e: FormEvent) => {
        e.preventDefault();
        if (value.trim() && !problem) save.mutate();
      }}
      data-testid="module-own-secret"
    >
      <FormField
        label="The module’s own secret"
        optional
        error={problem}
        hint="Modules refuse activations they can’t verify. If this module was started with SONARA_MODULE_SECRET, enter the same value here; it replaces the signing secret above, and an enabled module is activated again."
      >
        {(control) => <Input {...control} type="password" autoComplete="off" className="max-w-md" value={value} onChange={(e) => setValue(e.target.value)} />}
      </FormField>
      {warning && <Notice tone="warning">{warning}</Notice>}
      <div>
        <Button type="submit" variant="outline" disabled={!value.trim() || Boolean(problem) || save.isPending}>
          {save.isPending ? "Saving…" : "Use this secret"}
        </Button>
      </div>
    </form>
  );
}

function LogTable({ moduleId }: { moduleId: string }) {
  const logs = useQuery({ queryKey: [...detailKey(moduleId), "logs"], queryFn: () => modulesApi.logs(moduleId) });
  if (logs.isPending) return <Skeleton className="h-24" />;
  if (logs.isError) return <ErrorState error={logs.error} title="Couldn’t load the log" onRetry={() => void logs.refetch()} />;
  const items = logs.data.items;
  if (items.length === 0) return <p className="text-sm text-muted-foreground">Nothing logged yet.</p>;
  return (
    <div className="min-w-0 overflow-x-auto rounded-xl border [contain:paint]" role="region" aria-label="Module log" tabIndex={0} data-testid="module-log">
      <table className="w-full min-w-[30rem] text-sm">
        <thead className="bg-muted/50 text-left text-xs">
          <tr>
            <th scope="col" className="px-3 py-2 font-medium">When</th>
            <th scope="col" className="px-3 py-2 font-medium">Kind</th>
            <th scope="col" className="px-3 py-2 font-medium">Status</th>
            <th scope="col" className="px-3 py-2 font-medium">Detail</th>
          </tr>
        </thead>
        <tbody>
          {items.map((l, i) => (
            <tr key={`${l.created_at}-${i}`} className="border-t align-top">
              <td className="px-3 py-2 whitespace-nowrap">{formatDateTime(l.created_at)}</td>
              <td className="px-3 py-2">{l.kind}</td>
              <td className="px-3 py-2">
                <ToneBadge tone={outcomeTone(l.status)}>{l.status}</ToneBadge>
              </td>
              <td className="px-3 py-2 text-xs break-words">
                {l.detail ?? "—"}
                {l.duration_ms !== null ? <span className="text-muted-foreground"> · {l.duration_ms} ms</span> : null}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Deliveries({ moduleId }: { moduleId: string }) {
  const deliveries = useQuery({ queryKey: [...detailKey(moduleId), "deliveries"], queryFn: () => modulesApi.deliveries(moduleId) });
  if (deliveries.isPending) return <Skeleton className="h-24" />;
  if (deliveries.isError) return <ErrorState error={deliveries.error} title="Couldn’t load the deliveries" onRetry={() => void deliveries.refetch()} />;
  return <DeliveriesTable items={deliveries.data.items} label="Hook deliveries" />;
}

function RemoveDialog({ module, onClose }: { module: ModuleDetail; onClose: () => void }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [removeData, setRemoveData] = useState(false);
  const remove = useMutation({
    mutationFn: () => modulesApi.remove(module.id, removeData),
    onSuccess: () => {
      queryClient.removeQueries({ queryKey: detailKey(module.id) });
      void queryClient.invalidateQueries({ queryKey: ["modules"] });
      toast.success(`${module.name} was removed.`);
      onClose();
      router.push("/settings/modules");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t remove the module.")),
  });
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-md" data-testid="remove-module">
        <DialogHeader>
          <DialogTitle>Remove {module.name}?</DialogTitle>
          <DialogDescription>Its service account, key, settings and log are deleted, and it’s told to clean up. The module’s own service keeps running until you stop it.</DialogDescription>
        </DialogHeader>
        <div className="flex items-start gap-2">
          <Checkbox id="remove-data" checked={removeData} onCheckedChange={(v) => setRemoveData(v === true)} className="mt-0.5" />
          <Label htmlFor="remove-data" className="font-normal">
            Also remove the data Sonara kept for it: custom field values, analysis results, links to its music service and its recognition suggestions. People’s followed artists and playlist subscriptions are kept but unlinked.
          </Label>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="destructive" onClick={() => remove.mutate()} disabled={remove.isPending}>
            {remove.isPending ? "Removing…" : "Remove module"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** Settings → Modules → one module. */
export function ModulePage({ id }: { id: string }) {
  const refresh = useRefresh(id);
  const detail = useQuery({ queryKey: detailKey(id), queryFn: () => modulesApi.get(id), retry: false });
  const [tab, setTab] = useState("overview");
  const [enableWarning, setEnableWarning] = useState<string | null>(null);
  const [disabling, setDisabling] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [highlight, setHighlight] = useState<string[]>([]);
  // Kept here: the settings form starts over with the saved values after a save.
  const [configWarning, setConfigWarning] = useState<string | null>(null);
  const enable = useMutation({
    mutationFn: () => modulesApi.enable(id),
    onSuccess: (r) => {
      refresh(r.module);
      setEnableWarning(r.warning);
      toast.success(r.warning ? "Enabled, but the module couldn’t be reached yet." : `${r.module.name} is enabled.`);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t enable it.")),
  });
  if (detail.isPending) return <Skeleton className="h-96" />;
  if (detail.isError)
    return (
      <div className="grid gap-4">
        <ErrorState error={detail.error} title={isApiError(detail.error) && detail.error.status === 404 ? "This module isn’t registered" : "Couldn’t load the module"} onRetry={() => void detail.refetch()} />
        <Button asChild variant="outline" className="justify-self-start">
          <Link href="/settings/modules">
            <ArrowLeft aria-hidden /> All modules
          </Link>
        </Button>
      </div>
    );
  const m = detail.data;
  const gate = enableState(m);
  return (
    <div className="grid min-w-0 gap-6" data-testid="module-page">
      <div className="grid gap-3">
        <Link href="/settings/modules" className="flex w-fit items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
          <ArrowLeft className="size-4" aria-hidden /> All modules
        </Link>
        <div className="flex min-w-0 flex-wrap items-end justify-between gap-3">
          <div className="grid min-w-0 gap-1.5">
            <h2 className="text-lg font-semibold tracking-tight break-words">
              {m.name} <span className="text-sm font-normal text-muted-foreground">{m.version}</span>
            </h2>
            <ModuleChips module={m} />
            {m.update_available && <p className="text-sm text-warning">Version {m.update_available} is available. Update it from the Update tab.</p>}
          </div>
          <div className="flex flex-wrap gap-2">
            {m.status === "enabled" ? (
              <Button variant="outline" onClick={() => setDisabling(true)}>
                <PowerOff aria-hidden /> Disable
              </Button>
            ) : (
              <Button onClick={() => enable.mutate()} disabled={!gate.can || enable.isPending} aria-describedby={gate.reason ? "enable-reason" : undefined} data-testid="module-enable">
                <Power aria-hidden /> {enable.isPending ? "Enabling…" : "Enable"}
              </Button>
            )}
            <Button variant="ghost" className="text-destructive hover:text-destructive" onClick={() => setRemoving(true)}>
              <Trash2 aria-hidden /> Remove
            </Button>
          </div>
        </div>
        {m.status !== "enabled" && gate.reason && (
          <p id="enable-reason" className="text-sm text-muted-foreground" data-testid="enable-reason">
            {gate.reason}
          </p>
        )}
        {enableWarning && m.status === "enabled" && (
          <Notice tone="warning" testId="module-enable-warning">
            {enableWarning}
          </Notice>
        )}
      </div>
      <Tabs value={tab} onValueChange={setTab} className="min-w-0 gap-4">
        <TabsList className="scrollbar-thin h-9 w-full justify-start overflow-x-auto overflow-y-hidden sm:w-fit">
          {[
            ["overview", "Overview"],
            ["permissions", `Permissions${undecidedPermissions(m.permissions).length ? ` (${undecidedPermissions(m.permissions).length})` : ""}`],
            ["settings", "Settings"],
            ["health", "Health"],
            ["update", "Update"],
            // Static modules have no service: no connection details, and no hooks to deliver.
            ...(isStaticModule(m) ? [] : [["connection", "Connection"]]),
            ["log", "Log"],
            ...(isStaticModule(m) ? [] : [["deliveries", "Deliveries"]]),
          ].map(([value, label]) => (
            <TabsTrigger key={value} value={value} className="flex-none">
              {label}
            </TabsTrigger>
          ))}
        </TabsList>
        <div className="min-w-0 rounded-2xl border bg-card p-5 md:p-6">
          <TabsContent value="overview">
            <Overview module={m} />
          </TabsContent>
          <TabsContent value="permissions">
            <Permissions module={m} highlight={highlight} />
          </TabsContent>
          <TabsContent value="settings">
            <ConfigForm key={JSON.stringify(m.config)} module={m} warning={configWarning} onWarning={setConfigWarning} />
          </TabsContent>
          <TabsContent value="health">
            <Health module={m} />
          </TabsContent>
          <TabsContent value="update">
            <UpdateModule
              module={m}
              onUpdated={(added) => {
                setHighlight(added);
                if (added.length > 0) setTab("permissions");
              }}
            />
          </TabsContent>
          {!isStaticModule(m) && (
            <TabsContent value="connection">
              <ConnectionDetails module={m} />
            </TabsContent>
          )}
          <TabsContent value="log">
            <LogTable moduleId={m.id} />
          </TabsContent>
          {!isStaticModule(m) && (
            <TabsContent value="deliveries">
              <Deliveries moduleId={m.id} />
            </TabsContent>
          )}
        </div>
      </Tabs>
      <ConfirmDialog
        open={disabling}
        onOpenChange={setDisabling}
        title={`Disable ${m.name}?`}
        description="It stops at once, with no restart: its hooks, providers and extensions stop and its key stops working. You can enable it again later."
        confirmLabel="Disable"
        destructive
        onConfirm={async () => {
          try {
            refresh(await modulesApi.disable(m.id));
            setEnableWarning(null);
            toast.success(`${m.name} is disabled.`);
          } catch (error) {
            toast.error(errorMessage(error, "Couldn’t disable it."));
            throw error;
          }
        }}
      />
      {removing && <RemoveDialog module={m} onClose={() => setRemoving(false)} />}
    </div>
  );
}

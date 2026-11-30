"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, BookOpen, CheckCircle2, Plus, Puzzle } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { PageIntro, SettingsSection } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { modulesApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { ManifestReport, ManifestSource, ModuleSummary } from "@/lib/api/types";
import { eventLabel, HEALTH_LABELS, healthTone, isStaticModule, networkLabel, secretProblem, STATUS_LABELS, statusTone } from "@/lib/modules/modules";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { ToneBadge } from "@/components/ui/tone-badge";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { DirectorySettingsSection } from "./directory-settings";
import { ModuleDirectoryView, useRegistry } from "./module-directory";
import { EMPTY_MANIFEST, ManifestErrorList, manifestErrors, ManifestInput, manifestSource, type ManifestDraft } from "./manifest-input";
import { PermissionText } from "./permission-text";

export const MODULES_KEY = ["modules", "admin"] as const;
export const MODULES_DOCS_URL = "https://github.com/Open-Sonara/Sonara-Docs/blob/main/MODULES.md";

export function ModuleChips({ module }: { module: Pick<ModuleSummary, "status" | "health" | "official"> & { runtime?: string | null } }) {
  return (
    <span className="flex flex-wrap items-center gap-1.5">
      <ToneBadge tone={statusTone(module.status)}>{STATUS_LABELS[module.status] ?? module.status}</ToneBadge>
      <ToneBadge tone={healthTone(module.health)}>{HEALTH_LABELS[module.health] ?? module.health}</ToneBadge>
      <ToneBadge tone="neutral">{module.official ? "Official" : "Community"}</ToneBadge>
      {isStaticModule(module) && (
        <span title="Interface only: it has no service to run" className="inline-flex">
          <ToneBadge tone="neutral">No service</ToneBadge>
        </span>
      )}
    </span>
  );
}

/** What an administrator reviews before registering (or updating) a module. */
export function ManifestReview({ report }: { report: ManifestReport }) {
  const m = report.manifest;
  return (
    <div className="grid gap-3" data-testid="manifest-review">
      <div className="grid gap-0.5">
        <p className="text-base font-semibold">
          {m.name} <span className="text-sm font-normal text-muted-foreground">{m.version}</span>
        </p>
        <p className="font-mono text-xs text-muted-foreground">{m.id}</p>
        {m.description && <p className="text-sm text-pretty">{m.description}</p>}
        {(m.author || m.license) && <p className="text-xs text-muted-foreground">{[m.author && `By ${m.author}`, m.license && `License: ${m.license}`].filter(Boolean).join(" · ")}</p>}
        {isStaticModule(m) && (
          <p className="text-sm text-muted-foreground" data-testid="manifest-static">
            Interface only: there’s no service to run. Its files are downloaded from the address in its manifest and checked when it’s enabled.
          </p>
        )}
      </div>
      {report.compatible ? (
        <p className="flex items-center gap-2 text-sm text-success" data-testid="manifest-compatible">
          <CheckCircle2 className="size-4" aria-hidden /> Compatible with this server.
        </p>
      ) : (
        <div className="grid gap-1 rounded-xl border border-destructive/40 bg-destructive/5 p-3 text-sm" data-testid="manifest-problems">
          <p className="font-medium text-destructive">It can’t run on this server:</p>
          <ul className="list-disc pl-5">
            {report.problems.map((p) => (
              <li key={p}>{p}</li>
            ))}
          </ul>
          <p className="text-xs text-muted-foreground">You can still register it; it stays incompatible until it’s updated.</p>
        </div>
      )}
      {report.warnings.length > 0 && (
        <ul className="grid gap-1 rounded-xl border border-warning/40 bg-warning/10 p-3 text-sm" aria-label="Warnings">
          {report.warnings.map((w) => (
            <li key={w} className="flex items-start gap-2">
              <AlertTriangle className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden /> {w}
            </li>
          ))}
        </ul>
      )}
      <section className="grid gap-1.5" aria-labelledby="review-permissions">
        <h3 id="review-permissions" className="text-sm font-semibold">
          Permissions it asks for
        </h3>
        {report.permissions.length === 0 ? (
          <p className="text-sm text-muted-foreground">None.</p>
        ) : (
          <ul className="grid gap-1">
            {report.permissions.map((p) => (
              <li key={p.id} className="text-sm">
                <PermissionText id={p.id} description={p.description} />
              </li>
            ))}
          </ul>
        )}
        <p className="text-xs text-muted-foreground">You grant or deny each one after registering. Nothing runs until you enable it.</p>
      </section>
      <section className="grid gap-1.5" aria-labelledby="review-capabilities">
        <h3 id="review-capabilities" className="text-sm font-semibold">
          What it is and how it plugs in
        </h3>
        <ul className="grid gap-1">
          {report.capabilities.map((c) => (
            <li key={c.id} className="text-sm">
              <code className="font-mono text-xs">{c.id}</code> <span className="text-muted-foreground">{c.interface}</span>
            </li>
          ))}
        </ul>
      </section>
      {report.network && (
        <section className="grid gap-1" aria-labelledby="review-network" data-testid="manifest-network">
          <h3 id="review-network" className="text-sm font-semibold">
            Network
          </h3>
          <p className="text-sm">{networkLabel(report.network, m.runtime)}</p>
          {!isStaticModule(m) && <p className="text-xs text-muted-foreground">Sonara can’t enforce this: it doesn’t run modules. Limit the module’s network where it runs, for example with an internal-only Docker network.</p>}
        </section>
      )}
      {report.events.length > 0 && (
        <section className="grid gap-1.5" aria-labelledby="review-events">
          <h3 id="review-events" className="text-sm font-semibold">
            Events it receives
          </h3>
          <ul className="flex flex-wrap gap-1.5">
            {report.events.map((e) => (
              <li key={e} className="rounded-full border px-2 py-px text-xs" title={e}>
                {eventLabel(e)}
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

function AddModuleDialog({ onClose }: { onClose: () => void }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState<ManifestDraft>(EMPTY_MANIFEST);
  const [problem, setProblem] = useState<string | null>(null);
  const [errors, setErrors] = useState<{ path: string; message: string }[]>([]);
  const [checked, setChecked] = useState<{ source: ManifestSource; report: ManifestReport } | null>(null);
  const [secret, setSecret] = useState("");
  const secretError = secretProblem(secret);
  const fail = (error: unknown, fallback: string) => {
    const list = manifestErrors(error);
    setErrors(list);
    setProblem(list.length ? null : isApiError(error) && error.status === 409 ? "A module with this id is already registered." : errorMessage(error, fallback));
  };
  const validate = useMutation({
    mutationFn: (source: ManifestSource) => modulesApi.validate(source).then((report) => ({ source, report })),
    onSuccess: (r) => setChecked(r),
    onError: (e) => fail(e, "Couldn’t check the manifest."),
  });
  const register = useMutation({
    mutationFn: () => modulesApi.register(checked!.source, secret.trim() || undefined),
    onSuccess: (module) => {
      void queryClient.invalidateQueries({ queryKey: ["modules"] });
      toast.success(`${module.name} is registered. Review its permissions, then enable it.`);
      onClose();
      router.push(`/settings/modules/${encodeURIComponent(module.id)}`);
    },
    onError: (e) => fail(e, "Couldn’t register the module."),
  });
  const check = () => {
    setErrors([]);
    setProblem(null);
    setChecked(null);
    const { source, problem: local } = manifestSource(draft);
    if (!source) return setProblem(local);
    validate.mutate(source);
  };
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-2xl" data-testid="add-module">
        <DialogHeader>
          <DialogTitle>Add a module</DialogTitle>
          <DialogDescription>Start the module next to Sonara first, then give Sonara its manifest. Sonara checks it before anything is registered.</DialogDescription>
        </DialogHeader>
        {checked ? (
          <>
            <ManifestReview report={checked.report} />
            {!isStaticModule(checked.report.manifest) && (
              <FormField
                label="The module’s secret"
                optional
                error={secretError}
                hint="If you started the module with SONARA_MODULE_SECRET, enter the same value so Sonara can activate it. Otherwise leave this empty: Sonara makes a secret, which you copy into the module (Connection tab) before enabling it."
              >
                {(control) => <Input {...control} type="password" autoComplete="off" value={secret} onChange={(e) => setSecret(e.target.value)} data-testid="module-secret" />}
              </FormField>
            )}
          </>
        ) : (
          <ManifestInput
            value={draft}
            onChange={(v) => {
              setDraft(v);
              setChecked(null);
            }}
          />
        )}
        {problem && (
          <p role="alert" className="text-sm text-destructive">
            {problem}
          </p>
        )}
        <ManifestErrorList errors={errors} />
        <DialogFooter className="flex-wrap">
          {checked ? (
            <>
              <Button variant="outline" onClick={() => setChecked(null)}>
                Back
              </Button>
              <Button onClick={() => register.mutate()} disabled={register.isPending || Boolean(secretError)}>
                {register.isPending ? "Registering…" : "Register"}
              </Button>
            </>
          ) : (
            <>
              <Button variant="outline" onClick={onClose}>
                Cancel
              </Button>
              <Button onClick={check} disabled={validate.isPending}>
                {validate.isPending ? "Checking…" : "Check the manifest"}
              </Button>
            </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function ModuleRow({ module, inDirectory }: { module: ModuleSummary; inDirectory: boolean }) {
  return (
    <li className="grid min-w-0 gap-2 rounded-xl border bg-background/40 p-3" data-testid="module-row">
      <div className="flex min-w-0 flex-wrap items-baseline gap-2">
        <Link href={`/settings/modules/${encodeURIComponent(module.id)}`} className="min-w-0 truncate font-medium hover:underline">
          {module.name}
        </Link>
        <span className="text-sm text-muted-foreground">{module.version}</span>
        {module.update_available && <ToneBadge tone="warning">Update available: {module.update_available}</ToneBadge>}
        {inDirectory && (
          <Link href={`/settings/modules?tab=directory&module=${encodeURIComponent(module.id)}`} className="ml-auto text-xs text-brand-text underline-offset-4 hover:underline">
            {module.update_available ? "Update from the directory" : "In the directory"}
          </Link>
        )}
      </div>
      <ModuleChips module={module} />
      <p className="text-xs text-muted-foreground">{[module.author && `By ${module.author}`, module.license && `License: ${module.license}`, module.id].filter(Boolean).join(" · ")}</p>
      {module.capabilities.length > 0 && (
        <ul className="flex flex-wrap gap-1" aria-label="Capabilities">
          {module.capabilities.map((c) => (
            <li key={c.id} className="rounded-md bg-muted px-1.5 py-px font-mono text-[0.7rem] text-muted-foreground" title={c.interface}>
              {c.id}
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}

/** Settings → Modules (system.manage). */
export function ModulesPage() {
  const params = useSearchParams();
  const router = useRouter();
  const modules = useQuery({ queryKey: MODULES_KEY, queryFn: modulesApi.list });
  const registry = useRegistry();
  const [adding, setAdding] = useState(false);
  const items = modules.data?.items ?? [];
  const tab = params.get("tab") === "directory" ? "directory" : "installed";
  const listed = new Set((registry.data?.modules ?? []).map((e) => e.id));
  return (
    <div className="grid min-w-0 gap-6" data-testid="modules-page">
      <PageIntro
        title="Modules"
        description="Extensions that run as their own services next to Sonara. They get only the permissions you grant, and a module that fails never affects playback."
        actions={
          <>
            <Button asChild variant="outline" size="sm">
              <a href={MODULES_DOCS_URL} target="_blank" rel="noopener noreferrer">
                <BookOpen aria-hidden /> Writing modules
              </a>
            </Button>
            <Button size="sm" onClick={() => setAdding(true)} data-testid="add-module-button">
              <Plus aria-hidden /> Add a module
            </Button>
          </>
        }
      />
      <Tabs value={tab} onValueChange={(v) => router.replace(v === "directory" ? "/settings/modules?tab=directory" : "/settings/modules", { scroll: false })} className="min-w-0 gap-4">
        <TabsList>
          <TabsTrigger value="installed">Installed</TabsTrigger>
          <TabsTrigger value="directory">Directory</TabsTrigger>
        </TabsList>
        <TabsContent value="directory" className="grid min-w-0 gap-6">
          <ModuleDirectoryView key={params.get("module") ?? ""} focus={params.get("module")} />
          <DirectorySettingsSection />
        </TabsContent>
        <TabsContent value="installed" className="min-w-0">
          <SettingsSection title="Registered modules">
            {modules.isPending ? (
              <Skeleton className="h-32" />
            ) : modules.isError ? (
              <ErrorState error={modules.error} title="Couldn’t load the modules" onRetry={() => void modules.refetch()} />
            ) : items.length === 0 ? (
              <EmptyState
                icon={Puzzle}
                title="No modules yet"
                description={
                  <>
                    Modules add scanners, notifications, metadata sources, music services, dashboard cards and themes without changing Sonara. You run a module yourself and register its manifest here.{" "}
                    <a href={MODULES_DOCS_URL} target="_blank" rel="noopener noreferrer" className="font-medium text-brand-text underline-offset-4 hover:underline">
                      How modules work
                    </a>
                    . You can also install one from the Directory tab when the server has a module directory.
                  </>
                }
                action={
                  <Button onClick={() => setAdding(true)}>
                    <Plus aria-hidden /> Add a module
                  </Button>
                }
              />
            ) : (
              <ul className="grid gap-2" data-testid="modules-list">
                {items.map((m) => (
                  <ModuleRow key={m.id} module={m} inDirectory={listed.has(m.id)} />
                ))}
              </ul>
            )}
          </SettingsSection>
        </TabsContent>
      </Tabs>
      {adding && <AddModuleDialog onClose={() => setAdding(false)} />}
    </div>
  );
}

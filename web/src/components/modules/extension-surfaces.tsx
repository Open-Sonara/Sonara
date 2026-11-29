"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Pencil, Puzzle } from "lucide-react";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { PageHeader } from "@/components/layout/page-header";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState } from "@/components/ui/states";
import { modulesApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { ModuleExtensions, ModuleFieldValue, ModuleSidebarItem } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { runModuleAction } from "./action-store";
import { ModuleLink } from "./blocks";
import { ModuleItemContent, ModuleSlot } from "./slots";
import { useModuleExtensions, useModuleItems } from "./use-extensions";

function ModuleCardFrame({ title, moduleName, children, testId }: { title: string; moduleName: string; children: React.ReactNode; testId: string }) {
  return (
    <section className="grid min-w-0 content-start gap-3 rounded-2xl border bg-card p-4" aria-label={title} data-testid={testId}>
      <header className="flex min-w-0 items-baseline gap-2">
        <h3 className="min-w-0 truncate text-sm font-semibold">{title}</h3>
        <span className="ml-auto flex shrink-0 items-center gap-1 text-xs text-muted-foreground">
          <Puzzle className="size-3.5" aria-hidden /> {moduleName}
        </span>
      </header>
      {children}
    </section>
  );
}

/** Dashboard cards from modules: on Home (management emphasis) and in the management center. */
export function ModuleDashboardCards() {
  const cards = useModuleItems("dashboard_cards");
  if (cards.length === 0) return null;
  return (
    <section aria-labelledby="module-cards" className="grid min-w-0 gap-3" data-testid="module-dashboard-cards">
      <h2 id="module-cards" className="text-lg font-semibold tracking-tight">
        From your modules
      </h2>
      <div className="grid min-w-0 gap-3 md:grid-cols-2">
        {cards.map(({ module, item }) => (
          <ModuleCardFrame key={`${module.id}:${item.id}`} title={item.title} moduleName={module.name} testId="module-card">
            <ModuleItemContent module={module} item={item} refreshS={item.refresh_s} headingLevel={3} />
          </ModuleCardFrame>
        ))}
      </div>
    </section>
  );
}

/** Shelves modules add to Discover. */
export function ModuleDiscoverySections() {
  const sections = useModuleItems("discovery_sections");
  if (sections.length === 0) return null;
  return (
    <>
      {sections.map(({ module, item }) => (
        <section key={`${module.id}:${item.id}`} aria-label={item.title} className="grid min-w-0 gap-3" data-testid="module-discovery-section">
          <h2 className="flex min-w-0 items-baseline gap-2 text-lg font-semibold tracking-tight">
            <span className="min-w-0 truncate">{item.title}</span>
            <span className="text-xs font-normal text-muted-foreground">from {module.name}</span>
          </h2>
          <ModuleItemContent module={module} item={item} refreshS={item.refresh_s} headingLevel={3} />
        </section>
      ))}
    </>
  );
}

function ImportProviderRow({ module, item }: { module: { id: string; name: string }; item: { id: string; title: string; description?: string | null; action: string; input: "url" | "text" | "none" } }) {
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (item.input !== "none" && !value.trim()) return;
    setBusy(true);
    const ok = await runModuleAction({ moduleId: module.id, moduleName: module.name, action: item.action, title: item.title, value: item.input === "none" ? null : value.trim() });
    setBusy(false);
    if (ok) setValue("");
  };
  return (
    <form onSubmit={(e) => void submit(e)} className="grid min-w-0 gap-2 rounded-xl border bg-background/40 p-3" data-testid="module-import-provider">
      <p className="text-sm font-medium">
        {item.title} <span className="text-xs font-normal text-muted-foreground">· {module.name}</span>
      </p>
      {item.description && <p className="text-xs text-muted-foreground">{item.description}</p>}
      <div className="flex min-w-0 flex-wrap gap-2">
        {item.input !== "none" && (
          <Input
            value={value}
            onChange={(e) => setValue(e.target.value)}
            type={item.input === "url" ? "url" : "text"}
            inputMode={item.input === "url" ? "url" : undefined}
            placeholder={item.input === "url" ? "https://…" : "Paste text"}
            aria-label={`${item.title}: ${item.input === "url" ? "address" : "text"}`}
            className="min-w-0 flex-1 basis-56"
          />
        )}
        <Button type="submit" variant="outline" disabled={busy || (item.input !== "none" && !value.trim())}>
          {busy ? "Sending…" : item.input === "none" ? "Run" : "Import"}
        </Button>
      </div>
    </form>
  );
}

/** Import providers from modules, for the Imports page. */
export function ModuleImportProviders() {
  const providers = useModuleItems("import_providers");
  if (providers.length === 0) return null;
  return (
    <section aria-labelledby="module-imports" className="grid min-w-0 gap-2" data-testid="module-import-providers">
      <h2 id="module-imports" className="text-base font-semibold">
        Import with a module
      </h2>
      {providers.map(({ module, item }) => (
        <ImportProviderRow key={`${module.id}:${item.id}`} module={module} item={item} />
      ))}
    </section>
  );
}

function FieldRow({ field, entityType, entityId, canEdit }: { field: ModuleFieldValue; entityType: "track" | "album" | "artist"; entityId: string; canEdit: boolean }) {
  const queryClient = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState(field.value ?? "");
  const [error, setError] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: () => modulesApi.setField(field.module_id, field.id, entityType, entityId, value.trim() ? value.trim() : null),
    onSuccess: () => {
      setEditing(false);
      setError(null);
      void queryClient.invalidateQueries({ queryKey: ["modules", "fields", entityType, entityId] });
      toast.success(`${field.label} saved.`);
    },
    onError: (e) => setError(isApiError(e) && e.fields.value?.[0] ? e.fields.value[0] : errorMessage(e, "Couldn’t save that.")),
  });
  const shown = field.value ? (field.type === "url" ? <ModuleLink href={field.value}>{field.value}</ModuleLink> : field.value) : <span className="text-muted-foreground">—</span>;
  return (
    <div className="grid min-w-0 gap-1 sm:grid-cols-[minmax(0,12rem)_1fr]" data-testid="module-field">
      <dt className="text-sm text-muted-foreground">
        {field.label}
        <span className="block text-xs">{field.module}</span>
      </dt>
      <dd className="min-w-0 text-sm break-words">
        {editing ? (
          <form
            className="grid gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              save.mutate();
            }}
          >
            <FormField label={field.label} error={error} hint={field.description ?? (field.type === "date" ? "A date like 2026-05-31. Empty clears it." : field.type === "url" ? "An https:// address. Empty clears it." : "Empty clears it.")}>
              {(control) => (
                <Input
                  {...control}
                  value={value}
                  onChange={(e) => setValue(e.target.value)}
                  type={field.type === "date" ? "date" : field.type === "url" ? "url" : "text"}
                  inputMode={field.type === "number" ? "decimal" : undefined}
                  maxLength={2000}
                />
              )}
            </FormField>
            <div className="flex gap-2">
              <Button type="submit" size="sm" disabled={save.isPending}>
                Save
              </Button>
              <Button
                type="button"
                size="sm"
                variant="ghost"
                onClick={() => {
                  setEditing(false);
                  setError(null);
                  setValue(field.value ?? "");
                }}
              >
                Cancel
              </Button>
            </div>
          </form>
        ) : (
          <span className="flex min-w-0 items-start gap-2">
            <span className="min-w-0 flex-1">{shown}</span>
            {canEdit && (
              <Button size="icon-xs" variant="ghost" aria-label={`Edit ${field.label}`} onClick={() => setEditing(true)}>
                <Pencil aria-hidden />
              </Button>
            )}
          </span>
        )}
      </dd>
    </div>
  );
}

/** Custom fields modules declare for tracks, albums and artists. Sonara stores the values; editors change them. */
export function ModuleFields({ entityType, entityId }: { entityType: "track" | "album" | "artist"; entityId: string }) {
  const user = useCurrentUser();
  const declared = useModuleItems("metadata_fields").some(({ item }) => item.entity === entityType);
  const fields = useQuery({ queryKey: ["modules", "fields", entityType, entityId], queryFn: () => modulesApi.fields(entityType, entityId), enabled: declared });
  const items = fields.data?.items ?? [];
  if (!declared || items.length === 0) return null;
  return (
    <section aria-labelledby={`module-fields-${entityId}`} className="grid min-w-0 gap-2" data-testid="module-fields">
      <h2 id={`module-fields-${entityId}`} className="text-base font-semibold">
        More details
      </h2>
      <dl className="grid gap-2 rounded-xl border bg-card p-3">
        {items.map((f) => (
          <FieldRow key={`${f.module_id}:${f.id}:${f.value ?? ""}`} field={f} entityType={entityType} entityId={entityId} canEdit={hasPermission(user, "metadata.edit")} />
        ))}
      </dl>
    </section>
  );
}

/** A module's sidebar destination (`/modules/{id}/{item}`). */
export function ModuleDestinationPage({ moduleId, itemId }: { moduleId: string; itemId: string }) {
  const extensions = useModuleExtensions();
  const entry = extensions.data?.items.find((e) => e.module.id === moduleId);
  const item = entry?.sidebar.find((s) => s.id === itemId);
  if (extensions.isPending) return <Skeleton className="mt-6 h-64" />;
  if (!entry || !item)
    return (
      <div className="pt-6">
        <EmptyState icon={Puzzle} title="This page isn’t available" description="Its module is turned off or removed, or your role doesn’t include it." />
      </div>
    );
  return (
    <div className="grid min-w-0 gap-5 pt-4" data-testid="module-destination">
      <PageHeader title={item.title} description={item.description ?? `From ${entry.module.name}`} className="pb-0" />
      <ModuleItemContent module={entry.module} item={item} headingLevel={2} />
    </div>
  );
}

/**
 * A layout's Home when it's a module page (`module:<id>:<item>`): the page, or `missing` when that module or page
 * isn't available (switched off, removed, or not for your role).
 */
export function useModuleHome(home: string | null | undefined): { page: { module: ModuleExtensions["module"]; item: ModuleSidebarItem } | null; missing: boolean } {
  const extensions = useModuleExtensions();
  if (!home?.startsWith("module:")) return { page: null, missing: false };
  for (const e of extensions.data?.items ?? []) {
    const item = e.sidebar.find((s) => s.key === home);
    if (item) return { page: { module: e.module, item }, missing: false };
  }
  return { page: null, missing: !extensions.isPending };
}

/** A module page shown as Home. */
export function ModuleHomePage({ module, item }: { module: ModuleExtensions["module"]; item: ModuleSidebarItem }) {
  return (
    <div className="grid min-w-0 gap-5 pt-4 md:pt-8" data-testid="module-home">
      <PageHeader title={item.title} description={item.description ?? `From ${module.name}`} className="pb-0" />
      <ModuleSlot slot="home.top" />
      <ModuleItemContent module={module} item={item} headingLevel={2} />
      <ModuleSlot slot="home.bottom" />
    </div>
  );
}

/** A module's right-panel view (`<module id>:<panel id>`). */
export function ModulePanelView({ panelKey }: { panelKey: string | null }) {
  const panels = useModuleItems("right_panels");
  const found = panels.find(({ module, item }) => `${module.id}:${item.id}` === panelKey);
  if (!found) return <p className="text-sm text-muted-foreground">This panel’s module is turned off or removed. Pick another view.</p>;
  return (
    <div className="grid gap-3" data-testid="panel-module-view">
      <p className="text-xs text-muted-foreground">From {found.module.name}</p>
      <ModuleItemContent module={found.module} item={found.item} refreshS={found.item.refresh_s} headingLevel={3} />
    </div>
  );
}

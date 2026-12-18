"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Check, LayoutDashboard, Pencil, Trash2 } from "lucide-react";
import Link from "next/link";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { PageIntro, SettingsSection } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { useModuleItems } from "@/components/modules/use-extensions";
import { workspaceApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { Workspace } from "@/lib/api/types";
import { useLayout, useSavePanel, WORKSPACE_KEY } from "@/lib/workspace/use-workspace";
import { statisticsPlace } from "@/lib/insights/use-place";
import { MOBILE_TABS, mobileTabs, SIDEBAR_STYLES, sidebarStyle } from "@/lib/workspace/workspace";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { cn } from "@/lib/utils";

function useWorkspaceAction<A extends unknown[]>(fn: (...args: A) => Promise<unknown>, success?: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (args: A) => fn(...args),
    onSuccess: () => success && toast.success(success),
    onError: (error) => toast.error(errorMessage(error, "Couldn’t change the layout.")),
    onSettled: () => void queryClient.invalidateQueries({ queryKey: WORKSPACE_KEY }),
  });
}

/** Your Library (artwork, filters, folders) or the simple style (main pages and a plain list of playlists). */
function SidebarStyle() {
  const { layout, update } = useLayout();
  const current = sidebarStyle(layout);
  return (
    <SettingsSection title="Sidebar style" description="What the left sidebar shows on larger screens. Phones keep their tabs at the bottom.">
      <RadioGroup
        value={current}
        onValueChange={(v) => {
          const style = v === "simple" ? "simple" : "library";
          update({ left: { style } }, { delay: 0 });
          toast.success(style === "simple" ? "Switched to the simple sidebar." : "Switched to Your Library.");
        }}
        className="grid gap-2 sm:grid-cols-2"
        aria-label="Sidebar style"
        data-testid="sidebar-style"
      >
        {SIDEBAR_STYLES.map((s) => (
          <Label
            key={s.value}
            htmlFor={`sidebar-style-${s.value}`}
            className="flex cursor-pointer items-start gap-3 rounded-xl border p-3 font-normal has-[[data-state=checked]]:border-brand has-[[data-state=checked]]:bg-brand/5"
          >
            <RadioGroupItem id={`sidebar-style-${s.value}`} value={s.value} className="mt-0.5" />
            <span className="grid gap-0.5">
              <span className="text-sm font-medium">{s.label}</span>
              <span className="text-xs text-muted-foreground text-pretty">{s.description}</span>
            </span>
          </Label>
        ))}
      </RadioGroup>
    </SettingsSection>
  );
}

function Presets({ workspace }: { workspace: Workspace }) {
  const apply = useWorkspaceAction((id: string) => workspaceApi.applyPreset(id), "Layout applied.");
  return (
    <SettingsSection
      title="Presets"
      description="Start from a ready-made arrangement. It replaces the current layout; your saved layouts stay."
      footer={
        <Link href="/templates?kind=layout" className="mr-auto text-sm font-medium text-brand-text underline-offset-4 hover:underline" data-testid="layout-templates-link">
          Layout templates in the Sonara registry
        </Link>
      }
    >
      <ul className="grid gap-2 sm:grid-cols-2" data-testid="workspace-presets">
        {workspace.presets.map((p) => (
          <li key={p.id} className="grid min-w-0 content-start gap-2 rounded-xl border bg-background/40 p-3">
            <p className="font-medium">{p.name}</p>
            <p className="text-sm text-muted-foreground text-pretty">{p.description}</p>
            <div>
              <Button size="sm" variant="outline" onClick={() => apply.mutate([p.id])} disabled={apply.isPending} aria-label={`Apply ${p.name}`}>
                Apply
              </Button>
            </div>
          </li>
        ))}
      </ul>
    </SettingsSection>
  );
}

function SavedLayouts({ workspace }: { workspace: Workspace }) {
  const [name, setName] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [renaming, setRenaming] = useState<{ id: string; name: string } | null>(null);
  const [deleting, setDeleting] = useState<{ id: string; name: string } | null>(null);
  const queryClient = useQueryClient();
  const activate = useWorkspaceAction((id: string) => workspaceApi.activateLayout(id), "Layout switched.");
  const rename = useWorkspaceAction((id: string, n: string) => workspaceApi.updateLayout(id, { name: n }));
  const create = useMutation({
    mutationFn: () => workspaceApi.createLayout({ name: name.trim(), config: workspace.layout, activate: true }),
    onSuccess: () => {
      toast.success(`Saved “${name.trim()}”.`);
      setName("");
      void queryClient.invalidateQueries({ queryKey: WORKSPACE_KEY });
    },
    onError: (e) => setError(isApiError(e) && e.status === 409 ? "You already have a layout with that name." : errorMessage(e, "Couldn’t save the layout.")),
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    if (name.trim()) create.mutate();
  };
  return (
    <SettingsSection title="Saved layouts" description="Keep arrangements you like and switch between them. Up to 20.">
      <ul className="grid gap-2" data-testid="workspace-layouts">
        {workspace.layouts.length === 0 && <li className="text-sm text-muted-foreground">No saved layouts yet.</li>}
        {workspace.layouts.map((l) => (
          <li key={l.id} className={cn("flex min-w-0 flex-wrap items-center gap-2 rounded-xl border p-3", l.active && "border-brand/50")} data-testid="workspace-layout">
            {renaming?.id === l.id ? (
              <form
                className="flex min-w-0 flex-1 gap-2"
                onSubmit={(e) => {
                  e.preventDefault();
                  if (renaming.name.trim()) rename.mutate([l.id, renaming.name.trim()]);
                  setRenaming(null);
                }}
              >
                <Input value={renaming.name} onChange={(e) => setRenaming({ id: l.id, name: e.target.value })} aria-label="Layout name" maxLength={60} autoFocus />
                <Button size="sm" type="submit">
                  Save
                </Button>
              </form>
            ) : (
              <span className="min-w-0 flex-1 truncate font-medium">
                {l.name}
                {l.active && <span className="ml-2 text-xs font-normal text-brand-text">In use</span>}
              </span>
            )}
            {!l.active && (
              <Button size="sm" variant="outline" onClick={() => activate.mutate([l.id])} aria-label={`Use ${l.name}`}>
                <Check aria-hidden /> Use
              </Button>
            )}
            <Button size="icon-sm" variant="ghost" aria-label={`Rename ${l.name}`} onClick={() => setRenaming({ id: l.id, name: l.name })}>
              <Pencil aria-hidden />
            </Button>
            <Button size="icon-sm" variant="ghost" className="text-destructive" aria-label={`Delete ${l.name}`} onClick={() => setDeleting({ id: l.id, name: l.name })}>
              <Trash2 aria-hidden />
            </Button>
          </li>
        ))}
      </ul>
      <form onSubmit={submit} noValidate className="flex flex-wrap items-end gap-2">
        <FormField label="Save the current layout as" error={error} className="min-w-56 flex-1">
          {(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} maxLength={60} />}
        </FormField>
        <Button type="submit" variant="outline" disabled={!name.trim() || create.isPending || workspace.layouts.length >= 20}>
          <LayoutDashboard aria-hidden /> Save layout
        </Button>
      </form>
      <ConfirmDialog
        open={Boolean(deleting)}
        onOpenChange={(o) => !o && setDeleting(null)}
        title={`Delete “${deleting?.name ?? ""}”?`}
        description="Only the saved arrangement goes; what’s on screen stays as it is."
        confirmLabel="Delete layout"
        destructive
        onConfirm={async () => {
          if (!deleting) return;
          await workspaceApi.deleteLayout(deleting.id).catch((e) => {
            toast.error(errorMessage(e, "Couldn’t delete the layout."));
            throw e;
          });
          void queryClient.invalidateQueries({ queryKey: WORKSPACE_KEY });
        }}
      />
    </SettingsSection>
  );
}

function Options({ workspace }: { workspace: Workspace }) {
  const { layout, update } = useLayout();
  const savePanel = useSavePanel();
  const tabs = mobileTabs(workspace.panels.mobile_nav?.tabs);
  const order = Object.keys(MOBILE_TABS);
  // Phase 26: module pages (sidebar items) can be Home too.
  const modulePages = useModuleItems("sidebar").flatMap(({ module, item }) => (item.key ? [{ value: item.key, label: `${item.title} (${module.name})` }] : []));
  const homeOptions = [
    { value: "default", label: "The usual mix" },
    { value: "discovery", label: "Discovery" },
    { value: "library", label: "Your library" },
    { value: "management", label: "Music management" },
    ...modulePages,
    // A module page that isn't available any more stays listed, so the choice is visible.
    ...(layout.home.startsWith("module:") && !modulePages.some((p) => p.value === layout.home) ? [{ value: layout.home, label: "A module page that isn’t available" }] : []),
  ];
  const toggleTab = (id: string, on: boolean) => {
    const next = on ? order.filter((t) => tabs.includes(t) || t === id) : tabs.filter((t) => t !== id);
    if (next.length < 2 || next.length > 5) return;
    savePanel.mutate({ panel: "mobile_nav", body: { tabs: next } });
  };
  return (
    <SettingsSection title="Display">
      <div className="grid gap-4" data-testid="workspace-options">
        <FormField label="Density" hint="Compact fits more rows on screen.">
          {(control) => (
            <SelectField
              {...control}
              className="max-w-xs"
              value={layout.density}
              onValueChange={(v) => update({ density: v }, { delay: 0 })}
              options={[
                { value: "comfortable", label: "Comfortable" },
                { value: "compact", label: "Compact" },
              ]}
            />
          )}
        </FormField>
        <FormField label="Home leads with" hint="Only real data: your recent collections, recommendations, or pending reviews, downloads and the inbox. Pages from your modules can be Home too.">
          {(control) => (
            <SelectField
              {...control}
              className="max-w-xs"
              value={layout.home}
              onValueChange={(v) => update({ home: v as typeof layout.home }, { delay: 0 })}
              options={homeOptions}
            />
          )}
        </FormField>
        <FormField label="Player" hint="The full-screen view opens on its own whenever there’s something to play.">
          {(control) => (
            <SelectField
              {...control}
              className="max-w-xs"
              value={layout.player}
              onValueChange={(v) => update({ player: v }, { delay: 0 })}
              options={[
                { value: "bar", label: "Player bar" },
                { value: "fullscreen", label: "Full-screen player" },
              ]}
            />
          )}
        </FormField>
        <SwitchRow
          title="Show the active device in the top bar"
          description="“Playing on …” when another device has playback."
          control={(p) => (
            <Switch {...p} checked={workspace.panels.top_nav?.show_device_indicator !== false} onCheckedChange={(v) => savePanel.mutate({ panel: "top_nav", body: { show_device_indicator: v } })} />
          )}
        />
        <fieldset className="grid gap-2" data-testid="workspace-mobile-tabs">
          <legend className="mb-1 text-sm font-medium">Phone tabs (2–5)</legend>
          <ul className="grid gap-1.5 sm:grid-cols-3">
            {order.map((id) => {
              const on = tabs.includes(id);
              const locked = (on && tabs.length <= 2) || (!on && tabs.length >= 5);
              return (
                <li key={id} className="flex items-center gap-2">
                  <Checkbox id={`tab-${id}`} checked={on} disabled={locked || savePanel.isPending} onCheckedChange={(v) => toggleTab(id, v === true)} />
                  <Label htmlFor={`tab-${id}`} className="font-normal">
                    {id === "statistics" ? statisticsPlace(workspace.insights).label : MOBILE_TABS[id].label}
                  </Label>
                </li>
              );
            })}
          </ul>
        </fieldset>
      </div>
    </SettingsSection>
  );
}

export function WorkspaceSettingsPage() {
  const { workspace } = useLayout();
  return (
    <div className="grid min-w-0 gap-6" data-testid="workspace-settings">
      <PageIntro title="Sidebar and layout" description="How the window is arranged: the sidebar style, presets, saved layouts, density, what Home leads with, and your phone tabs. Kept on the server, so it follows you." />
      {workspace.isPending ? (
        <Skeleton className="h-64" />
      ) : workspace.isError ? (
        <ErrorState error={workspace.error} title="Couldn’t load your layout" onRetry={() => void workspace.refetch()} />
      ) : (
        <>
          <SidebarStyle />
          <Presets workspace={workspace.data} />
          <SavedLayouts workspace={workspace.data} />
          <Options workspace={workspace.data} />
        </>
      )}
    </div>
  );
}

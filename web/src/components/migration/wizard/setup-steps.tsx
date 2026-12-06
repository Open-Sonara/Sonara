"use client";

/**
 * Sonara Migration (Phase 38), MX: the wizard's configuration stages (§54.5): what the source offers, what to import
 * (only what the source offers, this server has built and the person may import), accounts (administrators, server
 * sources), libraries and files (MA's parts), and matching and conflict choices (advanced mode; MI's, ML's, MH's and
 * MC's parts). Each stage is validated by the server when it's completed.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { CapabilityReportView } from "@/components/migration/capability-report";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { api } from "@/lib/api/client";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { migrationApi, migrationKeys } from "@/lib/migration/api";
import { type CategoryInfo, centerApi, centerKeys, isNotSupported } from "@/lib/migration/center";
import { type CapabilityReport, CATEGORY_LABELS, type MigrationCategory, MIGRATION_CATEGORIES, type PlanView, PLAYLIST_CONFLICTS, type PlaylistConflict, type SourceView, type SupportLine } from "@/lib/migration/types";
import { availableParts, categoryOptionsPart, PLAN_PARTS, SOURCE_PARTS } from "../parts";
import { MediaModes, PathMappings } from "../parts/adopt";
import { Template } from "../parts/automation";
import { Matching } from "../parts/identity";
import { NotBuilt, PartPanel, SupportBadge, useCanManage } from "../shared";
import { UserMappingsEditor } from "../user-mappings";

export interface StepProps {
  plan: PlanView;
  source: SourceView | null;
  /** Complete the step on the server (rejects with the server's validation error). */
  advance: (data?: Record<string, unknown>) => void;
  busy: boolean;
}

function Continue({ onClick, busy, disabled, label = "Continue" }: { onClick: () => void; busy: boolean; disabled?: boolean; label?: string }) {
  return (
    <div>
      <Button onClick={onClick} disabled={busy || disabled}>
        {label}
      </Button>
    </div>
  );
}

function useReport(source: SourceView | null) {
  return useQuery({ queryKey: migrationKeys.capabilities(source?.id ?? ""), queryFn: () => migrationApi.capabilities(source?.id as string), enabled: Boolean(source && source.state !== "disconnected"), retry: false });
}

interface LibraryItem {
  source_id: string;
  name: string;
  kind?: string | null;
  item_count?: number | null;
}

export function DiscoveryStep({ source, advance, busy }: StepProps) {
  const queryClient = useQueryClient();
  const report = useReport(source);
  const server = source?.scope === "server";
  const libraries = useQuery({ queryKey: [...migrationKeys.source(source?.id ?? ""), "libraries"] as const, queryFn: () => api.get<{ items: LibraryItem[] }>(`/migration/sources/${encodeURIComponent(source?.id ?? "")}/libraries`), enabled: Boolean(server && source), retry: false });
  const stored = Array.isArray(source?.settings?.libraries) ? (source?.settings?.libraries as string[]) : null;
  const [chosen, setChosen] = useState<Set<string> | null>(stored ? new Set(stored) : null);
  const refresh = useMutation({
    mutationFn: () => migrationApi.capabilities(source?.id as string, true),
    onSuccess: (next) => queryClient.setQueryData(migrationKeys.capabilities(source?.id ?? ""), next),
    onError: (error) => toast.error(errorMessage(error)),
  });
  const items = libraries.data?.items ?? [];
  const selected = chosen ?? new Set(items.map((l) => l.source_id));
  return (
    <div className="grid gap-4">
      {report.isPending ? (
        <LoadingRegion label="Checking what the source offers">
          <ListSkeleton rows={3} />
        </LoadingRegion>
      ) : report.isError ? (
        <ErrorState error={report.error} title="Couldn’t check the source" onRetry={() => void report.refetch()} />
      ) : (
        <>
          <CapabilityReportView report={report.data} />
          <div>
            <Button variant="outline" size="sm" onClick={() => refresh.mutate()} disabled={refresh.isPending}>
              <RefreshCw aria-hidden /> Check again
            </Button>
          </div>
        </>
      )}
      {server && libraries.isError && isNotSupported(libraries.error) && <NotBuilt title="Choosing the source’s libraries isn’t available on this server yet" />}
      {server && items.length > 0 && (
        <fieldset className="grid gap-2">
          <legend className="text-sm font-semibold">Libraries to migrate</legend>
          {items.map((l) => (
            <label key={l.source_id} className="flex items-center gap-2 text-sm">
              <Checkbox
                checked={selected.has(l.source_id)}
                onCheckedChange={(v) => {
                  const next = new Set(selected);
                  if (v === true) next.add(l.source_id);
                  else next.delete(l.source_id);
                  setChosen(next);
                }}
              />
              {l.name}
              {typeof l.item_count === "number" && <span className="text-muted-foreground">({l.item_count.toLocaleString("en-US")} items)</span>}
            </label>
          ))}
        </fieldset>
      )}
      <Continue busy={busy} disabled={!report.isSuccess || (items.length > 0 && selected.size === 0)} onClick={() => advance(items.length > 0 ? { libraries: [...selected] } : {})} />
    </div>
  );
}

/** Why a category can't be chosen here, or null when it can. */
export function categoryBlocker(line: SupportLine | undefined, info: CategoryInfo | undefined, canManage: boolean): string | null {
  if (!line) return "The source doesn’t offer this.";
  if (line.level !== "full" && line.level !== "partial") return line.reason ?? "The source doesn’t offer this.";
  if (!info || !info.built) return "Importing this isn’t available on this server yet.";
  if (!canManage && (!info.personal || info.manage_only)) return "Only an administrator can import this.";
  return null;
}

export function CategoriesStep({ plan, source, advance, busy }: StepProps) {
  const user = useCurrentUser();
  const canManage = useCanManage();
  const queryClient = useQueryClient();
  const report = useReport(source);
  const infos = useQuery({ queryKey: centerKeys.categories, queryFn: centerApi.categories, staleTime: 5 * 60_000 });
  const [enabled, setEnabled] = useState<Partial<Record<MigrationCategory, boolean>>>(() => Object.fromEntries((Object.entries(plan.categories) as [MigrationCategory, { enabled?: boolean } | undefined][]).map(([k, v]) => [k, v?.enabled !== false])));
  const [options, setOptions] = useState<Partial<Record<MigrationCategory, Record<string, unknown>>>>(() => Object.fromEntries((Object.entries(plan.categories) as [MigrationCategory, { options?: Record<string, unknown> } | undefined][]).map(([k, v]) => [k, v?.options ?? {}])));
  const [mode, setMode] = useState(plan.mode);
  const template = availableParts(PLAN_PARTS, user).find((p) => p === Template);
  if (report.isPending || infos.isPending) {
    return (
      <LoadingRegion label="Loading what can be imported">
        <ListSkeleton rows={4} />
      </LoadingRegion>
    );
  }
  if (report.isError) return <ErrorState error={report.error} onRetry={() => void report.refetch()} />;
  if (infos.isError) return <ErrorState error={infos.error} onRetry={() => void infos.refetch()} />;
  const r: CapabilityReport = report.data;
  const byKey = new Map(infos.data.items.map((i) => [i.key, i]));
  const offered = MIGRATION_CATEGORIES.filter((c) => r.categories[c]);
  const blocked = (c: MigrationCategory) => categoryBlocker(r.categories[c], byKey.get(c), canManage) !== null;
  const choice = Object.fromEntries((Object.keys(enabled) as MigrationCategory[]).map((c) => [c, { enabled: Boolean(enabled[c]) && !blocked(c), options: options[c] ?? {} }]));
  const any = Object.values(choice).some((v) => v.enabled);
  return (
    <div className="grid gap-4">
      {template && (
        <PartPanel heading={template.heading}>
          <template.Component plan={plan} source={source} canManage={canManage} onSaved={(next) => queryClient.setQueryData(migrationKeys.plan(plan.id), next)} />
        </PartPanel>
      )}
      <fieldset className="grid gap-2">
        <legend className="mb-1 text-sm font-semibold">What to import</legend>
        {offered.length === 0 && <p className="text-sm">The source didn’t report anything Sonara can import.</p>}
        {offered.map((c) => {
          const line = r.categories[c];
          const blocker = categoryBlocker(line, byKey.get(c), canManage);
          const part = categoryOptionsPart(c, user);
          const on = Boolean(enabled[c]) && !blocker;
          return (
            <div key={c} className="grid gap-2 rounded-xl border p-3" data-testid="category-choice" data-category={c}>
              <label className="flex min-w-0 flex-wrap items-center gap-2">
                <Checkbox checked={on} disabled={Boolean(blocker)} onCheckedChange={(v) => setEnabled((prev) => ({ ...prev, [c]: v === true }))} />
                <span className="font-medium">{byKey.get(c)?.label ?? CATEGORY_LABELS[c]}</span>
                {line && <SupportBadge level={line.level} />}
              </label>
              <p className="text-sm text-muted-foreground">{blocker ?? line?.reason ?? byKey.get(c)?.description}</p>
              {on && part && (
                <PartPanel heading={part.heading}>
                  <part.Component category={c} value={options[c] ?? {}} onChange={(next) => setOptions((prev) => ({ ...prev, [c]: next }))} plan={plan} source={source} canManage={canManage} />
                </PartPanel>
              )}
            </div>
          );
        })}
      </fieldset>
      <fieldset className="grid gap-2">
        <legend className="mb-1 text-sm font-semibold">How much to decide yourself</legend>
        <RadioGroup value={mode} onValueChange={(v) => setMode(v as PlanView["mode"])} aria-label="Mode">
          <label className="flex items-start gap-2 text-sm">
            <RadioGroupItem value="simple" className="mt-0.5" />
            <span>
              <span className="font-medium">Simple</span>
              <span className="block text-muted-foreground">Sonara uses the recommended matching and conflict choices.</span>
            </span>
          </label>
          <label className="flex items-start gap-2 text-sm">
            <RadioGroupItem value="advanced" className="mt-0.5" />
            <span>
              <span className="font-medium">Advanced</span>
              <span className="block text-muted-foreground">Choose how recordings are matched, what happens to existing playlists and which automations may react.</span>
            </span>
          </label>
        </RadioGroup>
      </fieldset>
      <Continue busy={busy} disabled={!any} onClick={() => advance({ categories: choice, mode })} />
    </div>
  );
}

export function UsersStep({ plan, advance, busy }: StepProps) {
  return (
    <div className="grid gap-4">
      <UserMappingsEditor plan={plan} />
      <Continue busy={busy} onClick={() => advance()} />
    </div>
  );
}

export function LibrariesStep({ plan, source, advance, busy }: StepProps) {
  const user = useCurrentUser();
  const canManage = useCanManage();
  const queryClient = useQueryClient();
  const planParts = availableParts(PLAN_PARTS, user).filter((p) => p === MediaModes);
  const sourceParts = source ? availableParts(SOURCE_PARTS, user).filter((p) => p === PathMappings) : [];
  return (
    <div className="grid gap-4">
      {planParts.length === 0 && sourceParts.length === 0 && (
        <NotBuilt title="Choosing what happens to music files isn’t available on this server yet">Migrations on this server import data about your music, never the files themselves.</NotBuilt>
      )}
      {planParts.map((part) => (
        <PartPanel key={part.heading} heading={part.heading}>
          <part.Component plan={plan} source={source} canManage={canManage} onSaved={(next) => queryClient.setQueryData(migrationKeys.plan(plan.id), next)} />
        </PartPanel>
      ))}
      {source &&
        sourceParts.map((part) => (
          <PartPanel key={part.heading} heading={part.heading}>
            <part.Component source={source} canManage={canManage} />
          </PartPanel>
        ))}
      <Continue busy={busy} onClick={() => advance()} />
    </div>
  );
}

const CONFLICT_LABELS: Record<PlaylistConflict, string> = {
  separate: "Keep both: import it as a separate playlist",
  merge: "Merge into the existing playlist",
  append: "Add the new tracks to the end of the existing playlist",
  replace: "Replace the existing playlist",
  skip: "Skip it",
  ask: "Ask me in the review queue",
};

export function MatchingStep({ plan, source, advance, busy }: StepProps) {
  const user = useCurrentUser();
  const canManage = useCanManage();
  const queryClient = useQueryClient();
  const [conflict, setConflict] = useState<PlaylistConflict>(plan.playlist_conflict);
  const [automation, setAutomation] = useState<"suppress" | "defer">(plan.automation_policy?.mode === "defer" ? "defer" : "suppress");
  const parts = availableParts(PLAN_PARTS, user).filter((p) => p === Matching);
  const playlists = plan.categories.playlists?.enabled !== undefined && plan.categories.playlists.enabled !== false;
  return (
    <div className="grid gap-4">
      {parts.map((part) => (
        <PartPanel key={part.heading} heading={part.heading}>
          <part.Component plan={plan} source={source} canManage={canManage} onSaved={(next) => queryClient.setQueryData(migrationKeys.plan(plan.id), next)} />
        </PartPanel>
      ))}
      {playlists && (
        <FormField label="When a playlist with the same name already exists" hint="Replacing needs an administrator’s approval and is listed in the preview.">
          {(control) => <SelectField {...control} value={conflict} onValueChange={setConflict} options={PLAYLIST_CONFLICTS.map((c) => ({ value: c, label: CONFLICT_LABELS[c] }))} />}
        </FormField>
      )}
      <FormField label="Automations while importing" hint="Imported playlists, likes and plays could otherwise start workflows, notifications and downloads. Allowing every automation can only be chosen when approving.">
        {(control) => (
          <SelectField
            {...control}
            value={automation}
            onValueChange={setAutomation}
            options={[
              { value: "suppress", label: "Hold them back: nothing reacts to imported data" },
              { value: "defer", label: "Hold them back and offer them for approval afterwards" },
            ]}
          />
        )}
      </FormField>
      <Continue busy={busy} onClick={() => advance({ ...(playlists ? { playlist_conflict: conflict } : {}), automation_policy: { mode: automation } })} />
    </div>
  );
}

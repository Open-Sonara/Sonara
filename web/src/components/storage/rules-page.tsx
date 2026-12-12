"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, Eye, History, MoreHorizontal, PencilLine, Play, Plus, Route, Trash2 } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { PageIntro, SettingsSection } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { storageApi, storageKeys } from "@/lib/storage/api";
import { describeConditions } from "@/lib/storage/conditions";
import { jobHref } from "@/lib/storage/jobs";
import {
  ACTION_INFO,
  ROLE_INFO,
  SCHEDULE_LABELS,
  changeAction,
  contentTypeInfo,
  contentTypesFor,
  describeRule,
  draftFromRule,
  draftToPayload,
  emptyDraft,
  excludedContentTypes,
  hasErrors,
  locationChoices,
  nextPriority,
  reorderRules,
  schedulesFor,
  sortRules,
  takesConditions,
  validateRule,
  type RuleDraft,
  type RuleErrors,
} from "@/lib/storage/rules";
import type { ReplicaRole, RoutingRule, RuleAction, RuleField, RulePreview, RuleSchedule, StorageContentType, StorageLocation } from "@/lib/storage/types";
import { formatBytes, formatRelativeTime } from "@/lib/utils/format";
import { useCanSeeRevisions } from "@/components/vault/recovery/revisions-link";
import { revisionsHref } from "@/lib/vault/revisions";
import { ConditionEditor } from "./condition-editor";
import { BackToStorage, ChoiceCards, DeleteSourceWarning, TierBadge, locationLabel, useStorageLocations } from "./storage-common";

const MANUAL = "manual";

function useRuleFields() {
  return useQuery({ queryKey: storageKeys.ruleFields, queryFn: storageApi.ruleFields, staleTime: 300_000 });
}

export function RulesPage() {
  const queryClient = useQueryClient();
  const router = useRouter();
  // Sonara Vault: each rule's earlier settings (revisions kept before each change).
  const canSeeHistory = useCanSeeRevisions();
  const rules = useQuery({ queryKey: storageKeys.rules, queryFn: storageApi.rules });
  const fields = useRuleFields();
  const locations = useStorageLocations();
  const [editing, setEditing] = useState<RoutingRule | "new" | null>(null);
  const [previewing, setPreviewing] = useState<RoutingRule | null>(null);
  const [removing, setRemoving] = useState<RoutingRule | null>(null);
  const sorted = sortRules(rules.data?.items ?? []);
  const refresh = () => queryClient.invalidateQueries({ queryKey: storageKeys.rules, exact: true });

  const reorder = useMutation({
    mutationFn: async ({ index, delta }: { index: number; delta: number }) => {
      for (const change of reorderRules(sorted, index, delta)) await storageApi.updateRule(change.id, { priority: change.priority });
    },
    onSettled: refresh,
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change the order.")),
  });
  const toggle = useMutation({
    mutationFn: ({ rule, enabled }: { rule: RoutingRule; enabled: boolean }) => storageApi.updateRule(rule.id, { enabled }),
    onSuccess: (rule) => toast.success(rule.enabled ? `“${rule.name}” is on` : `“${rule.name}” is off`),
    onSettled: refresh,
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change the rule.")),
  });
  const run = useMutation({
    mutationFn: (rule: RoutingRule) => storageApi.runRule(rule.id),
    onSuccess: ({ job_id, kind }, rule) => {
      void queryClient.invalidateQueries({ queryKey: storageKeys.rules, exact: true });
      toast.success(`“${rule.name}” created a ${kind === "migration" ? "migration" : "replication"} job`, {
        description: "Review its estimate, then start it.",
        action: { label: "Open", onClick: () => router.push(jobHref(kind, job_id)) },
      });
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t run the rule.")),
  });

  return (
    <div className="grid min-w-0 gap-6">
      <BackToStorage />
      <PageIntro
        title="Routing rules"
        description="Rules decide where content is stored, where copies are kept, and what moves to another tier over time. They’re checked from the top: for new content, the first matching “Place” rule decides where it goes."
        actions={
          <Button onClick={() => setEditing("new")} disabled={!fields.data || !locations.data} data-testid="add-rule">
            <Plus aria-hidden /> Add rule
          </Button>
        }
      />
      <SettingsSection title="Rules" description="Use the arrows to change the order. A rule that’s off is skipped.">
        {rules.isPending ? (
          <Skeleton className="h-32" />
        ) : rules.isError ? (
          <ErrorState error={rules.error} title="Couldn’t load the rules" onRetry={() => void rules.refetch()} />
        ) : sorted.length === 0 ? (
          <EmptyState
            icon={Route}
            title="No routing rules"
            description="Without rules, new music is stored in the library folder it’s imported into, as before."
            action={
              <Button variant="outline" onClick={() => setEditing("new")} disabled={!fields.data || !locations.data}>
                <Plus aria-hidden /> Add rule
              </Button>
            }
          />
        ) : (
          <ol className="grid gap-2" aria-label="Routing rules, in the order they’re checked" data-testid="rule-list">
            {sorted.map((rule, i) => (
              <li key={rule.id} className="grid min-w-0 gap-2 rounded-xl border bg-background/40 p-3" data-testid="rule-row">
                <div className="flex min-w-0 items-start gap-2">
                  <div className="flex shrink-0 flex-col">
                    <Button size="icon-xs" variant="ghost" aria-label={`Move “${rule.name}” up`} disabled={i === 0 || reorder.isPending} onClick={() => reorder.mutate({ index: i, delta: -1 })}>
                      <ArrowUp aria-hidden />
                    </Button>
                    <Button
                      size="icon-xs"
                      variant="ghost"
                      aria-label={`Move “${rule.name}” down`}
                      disabled={i === sorted.length - 1 || reorder.isPending}
                      onClick={() => reorder.mutate({ index: i, delta: 1 })}
                    >
                      <ArrowDown aria-hidden />
                    </Button>
                  </div>
                  <div className="grid min-w-0 flex-1 gap-1">
                    <div className="flex min-w-0 flex-wrap items-center gap-2">
                      <span className="text-sm font-medium break-words">{rule.name}</span>
                      <span className="rounded-full border px-2 py-px text-xs text-muted-foreground">{ACTION_INFO[rule.action].short}</span>
                      {rule.location && <TierBadge tier={rule.location.tier} />}
                    </div>
                    <p className="text-xs text-muted-foreground">{describeRule(rule)}</p>
                    <p className="text-xs text-muted-foreground">{describeConditions(rule.conditions, fields.data?.items ?? [])}</p>
                    {rule.last_run_at && <p className="text-xs text-muted-foreground">Last ran {formatRelativeTime(rule.last_run_at)}</p>}
                  </div>
                  <Switch
                    checked={rule.enabled}
                    disabled={toggle.isPending}
                    onCheckedChange={(enabled) => toggle.mutate({ rule, enabled })}
                    aria-label={`Rule on: ${rule.name}`}
                  />
                  <DropdownMenu>
                    <DropdownMenuTrigger asChild>
                      <Button size="icon-sm" variant="ghost" aria-label={`More actions for ${rule.name}`}>
                        <MoreHorizontal aria-hidden />
                      </Button>
                    </DropdownMenuTrigger>
                    <DropdownMenuContent align="end" className="w-48">
                      <DropdownMenuItem onSelect={() => setEditing(rule)} disabled={!fields.data || !locations.data}>
                        <PencilLine aria-hidden /> Edit…
                      </DropdownMenuItem>
                      <DropdownMenuItem onSelect={() => setPreviewing(rule)}>
                        <Eye aria-hidden /> Preview
                      </DropdownMenuItem>
                      {rule.action !== "place" && (
                        <DropdownMenuItem onSelect={() => run.mutate(rule)} disabled={run.isPending}>
                          <Play aria-hidden /> Run now
                        </DropdownMenuItem>
                      )}
                      {canSeeHistory && (
                        <DropdownMenuItem onSelect={() => router.push(revisionsHref("storage_rule", rule.id))}>
                          <History aria-hidden /> History
                        </DropdownMenuItem>
                      )}
                      <DropdownMenuSeparator />
                      <DropdownMenuItem variant="destructive" onSelect={() => setRemoving(rule)}>
                        <Trash2 aria-hidden /> Delete…
                      </DropdownMenuItem>
                    </DropdownMenuContent>
                  </DropdownMenu>
                </div>
              </li>
            ))}
          </ol>
        )}
        {fields.isError && <ErrorState error={fields.error} title="Couldn’t load the condition fields" onRetry={() => void fields.refetch()} />}
        {locations.isError && <ErrorState error={locations.error} title="Couldn’t load the storage locations" onRetry={() => void locations.refetch()} />}
      </SettingsSection>
      {editing && fields.data && locations.data && (
        <RuleEditorDialog
          rule={editing === "new" ? null : editing}
          fields={fields.data.items}
          locations={locations.data.items}
          priority={nextPriority(sorted)}
          onClose={() => setEditing(null)}
        />
      )}
      {previewing && <PreviewDialog rule={previewing} onClose={() => setPreviewing(null)} />}
      <ConfirmDialog
        open={removing !== null}
        onOpenChange={(o) => !o && setRemoving(null)}
        title={`Delete “${removing?.name ?? ""}”?`}
        description="The rule stops applying. Files it placed, copied or moved stay where they are, and jobs it started keep their history."
        confirmLabel="Delete rule"
        destructive
        onConfirm={async () => {
          if (!removing) return;
          try {
            await storageApi.deleteRule(removing.id);
            toast.success("Rule deleted");
            await refresh();
          } catch (error) {
            toast.error(errorMessage(error, "Couldn’t delete the rule."));
            throw error;
          }
        }}
      />
    </div>
  );
}

/** Maps the server's field errors onto the editor's fields. */
function serverErrors(error: unknown): RuleErrors {
  if (!isApiError(error)) return {};
  const fields = error.fieldErrors as Record<string, string | undefined>;
  const out: RuleErrors = {};
  for (const key of ["name", "content_type", "location_id", "schedule", "conditions"] as const) if (fields[key]) out[key] = fields[key];
  return out;
}

function RuleEditorDialog({
  rule,
  fields,
  locations,
  priority,
  onClose,
}: {
  rule: RoutingRule | null;
  fields: RuleField[];
  locations: StorageLocation[];
  priority: number;
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState<RuleDraft>(() => (rule ? draftFromRule(rule) : emptyDraft()));
  const [showErrors, setShowErrors] = useState(false);
  const [server, setServer] = useState<RuleErrors>({});
  const [preview, setPreview] = useState<RulePreview | null>(null);
  const errors = showErrors ? { ...validateRule(draft, { fields, locations }), ...server } : server;
  const set = (patch: Partial<RuleDraft>) => {
    setDraft((d) => ({ ...d, ...patch }));
    setPreview(null);
    setServer({});
  };
  const choices = locationChoices(locations, draft.content_type);
  const info = contentTypeInfo(draft.content_type);
  const schedules = schedulesFor(draft.action);

  const save = useMutation({
    mutationFn: () => {
      const body = draftToPayload(draft);
      return rule ? storageApi.updateRule(rule.id, body) : storageApi.createRule({ ...body, priority });
    },
    onSuccess: (saved) => {
      void queryClient.invalidateQueries({ queryKey: storageKeys.rules, exact: true });
      toast.success(rule ? `“${saved.name}” saved` : `“${saved.name}” added`);
      onClose();
    },
    onError: (e) => {
      setServer(serverErrors(e));
      toast.error(errorMessage(e, "Couldn’t save the rule."));
    },
  });
  const runPreview = useMutation({
    mutationFn: () => storageApi.previewRule({ rule: draftToPayload(draft) }),
    onSuccess: setPreview,
    onError: (e) => toast.error(errorMessage(e, "Couldn’t preview the rule.")),
  });
  const submit = () => {
    setShowErrors(true);
    if (hasErrors(validateRule(draft, { fields, locations }))) return;
    save.mutate();
  };
  const previewable = !hasErrors(validateRule({ ...draft, name: draft.name || "Preview" }, { fields, locations }));

  return (
    <Dialog open onOpenChange={(o) => !o && !save.isPending && onClose()}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-2xl" data-testid="rule-editor">
        <DialogHeader>
          <DialogTitle>{rule ? "Edit rule" : "New routing rule"}</DialogTitle>
          <DialogDescription>Choose what the rule does, what it applies to, and where things go.</DialogDescription>
        </DialogHeader>
        <form
          noValidate
          className="grid min-w-0 gap-5"
          onSubmit={(e) => {
            e.preventDefault();
            submit();
          }}
        >
          <FormField label="Name" error={errors.name}>
            {(c) => <Input {...c} value={draft.name} onChange={(e) => set({ name: e.target.value })} maxLength={100} placeholder="For example: Lossless to the NAS" />}
          </FormField>

          <fieldset className="grid gap-2">
            <legend className="pb-1 text-sm font-medium">What it does</legend>
            <ChoiceCards<RuleAction>
              value={draft.action}
              onChange={(action) => {
                setDraft((d) => changeAction(d, action));
                setPreview(null);
              }}
              label="What the rule does"
              choices={(["place", "replicate", "migrate"] as const).map((a) => ({ value: a, label: ACTION_INFO[a].label, description: ACTION_INFO[a].description }))}
            />
          </fieldset>

          <FormField label="Content type" error={errors.content_type} hint={info?.help}>
            {(c) => (
              <SelectField<StorageContentType>
                {...c}
                value={draft.content_type}
                onValueChange={(content_type) => set({ content_type })}
                options={contentTypesFor(draft.action).map((t) => ({ value: t.value, label: t.label }))}
              />
            )}
          </FormField>
          <details className="rounded-lg border px-3 py-2 text-sm">
            <summary className="cursor-pointer text-muted-foreground">Not routable ({excludedContentTypes(draft.action).length})</summary>
            <ul className="mt-2 grid gap-1.5" aria-label="Content that can’t be routed">
              {excludedContentTypes(draft.action).map(({ info: t, reason }) => (
                <li key={t.value} className="grid gap-0.5">
                  <span className="font-medium">{t.label}</span>
                  <span className="text-xs text-muted-foreground">{reason}</span>
                </li>
              ))}
            </ul>
          </details>

          {takesConditions(draft) ? (
            <div className="grid min-w-0 gap-2">
              <p className="text-sm font-medium" id="rule-conditions-label">
                Applies to
              </p>
              <ConditionEditor value={draft.conditions} onChange={(conditions) => set({ conditions })} fields={fields} problems={showErrors ? (errors.nodes ?? {}) : {}} label="Applies to" />
              {errors.conditions && !errors.nodes && (
                <p role="alert" className="text-[0.8rem] text-destructive">
                  {errors.conditions}
                </p>
              )}
            </div>
          ) : (
            <p className="text-sm text-muted-foreground">Applies to every music video file. The conditions describe audio files, so video rules have none.</p>
          )}

          <FormField
            label="Destination"
            error={errors.location_id}
            hint={choices.length === 0 ? "No storage location is enabled yet. Add one under Storage first." : info?.localOnly ? "Only locations on this server can hold this content." : undefined}
          >
            {(c) => (
              <SelectField
                {...c}
                value={draft.location_id ?? ""}
                placeholder="Choose a storage location"
                onValueChange={(location_id) => set({ location_id })}
                options={choices.filter((ch) => !ch.reason).map((ch) => ({ value: ch.location.id, label: locationLabel(ch.location) }))}
              />
            )}
          </FormField>
          {choices.some((ch) => ch.reason) && (
            <p className="-mt-3 text-xs text-muted-foreground">
              Not offered here: {choices.filter((ch) => ch.reason).map((ch) => `${ch.location.name} (${ch.reason?.toLowerCase()})`).join(", ")}.
            </p>
          )}

          {draft.action === "replicate" && (
            <fieldset className="grid gap-2">
              <legend className="pb-1 text-sm font-medium">Kind of copy</legend>
              <ChoiceCards<ReplicaRole>
                value={draft.role}
                onChange={(role) => set({ role })}
                label="Kind of copy"
                columns={3}
                choices={(["secondary", "backup", "replica"] as const).map((r) => ({ value: r, label: ROLE_INFO[r].label, description: ROLE_INFO[r].description }))}
              />
            </fieldset>
          )}

          {draft.action !== "place" && (
            <FormField label="When it runs" error={errors.schedule} hint="Runs create a job you can follow under Migrations or Replication.">
              {(c) => (
                <SelectField
                  {...c}
                  value={draft.schedule ?? MANUAL}
                  onValueChange={(v) => set({ schedule: v === MANUAL ? null : (v as RuleSchedule) })}
                  options={[...schedules.map((s) => ({ value: s, label: SCHEDULE_LABELS[s] })), { value: MANUAL, label: "Only when I run it" }]}
                />
              )}
            </FormField>
          )}

          {draft.action !== "place" && (
            <FormField label="Check each copy by" hint="A checksum reads the whole file back; size only compares lengths, which is faster but can miss damage.">
              {(c) => (
                <SelectField
                  {...c}
                  value={draft.verify}
                  onValueChange={(verify) => set({ verify })}
                  options={[
                    { value: "checksum", label: "Checksum (recommended)" },
                    { value: "size", label: "Size only" },
                  ]}
                />
              )}
            </FormField>
          )}

          {draft.action === "migrate" && (
            <div className="grid gap-2">
              <SwitchRow
                className="py-0"
                title="Delete the source after moving"
                description="Off: the old copy stays as a secondary copy, so you can roll back."
                control={(p) => <Switch {...p} checked={draft.delete_source} onCheckedChange={(delete_source) => set({ delete_source })} />}
              />
              {draft.delete_source && <DeleteSourceWarning />}
            </div>
          )}

          <SwitchRow className="py-0" title="Rule on" control={(p) => <Switch {...p} checked={draft.enabled} onCheckedChange={(enabled) => set({ enabled })} />} />

          {preview && <PreviewResult preview={preview} />}

          <DialogFooter>
            <Button type="button" variant="outline" disabled={!previewable || runPreview.isPending} onClick={() => runPreview.mutate()} title={previewable ? undefined : "Complete the rule to preview it"}>
              <Eye aria-hidden /> {runPreview.isPending ? "Previewing…" : "Preview"}
            </Button>
            <Button type="submit" disabled={save.isPending}>
              {save.isPending ? "Saving…" : rule ? "Save rule" : "Add rule"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

export function PreviewResult({ preview }: { preview: RulePreview }) {
  return (
    <section className="grid gap-2 rounded-xl border bg-muted/30 p-3" aria-label="Preview" data-testid="rule-preview" aria-live="polite">
      <p className="text-sm font-medium">
        {preview.matches === 0
          ? "Nothing matches right now."
          : `${preview.matches.toLocaleString("en-US")} ${preview.matches === 1 ? "file matches" : "files match"} · ${formatBytes(preview.bytes)}`}
      </p>
      {preview.sample.length > 0 && (
        <ul className="grid gap-1 text-xs" aria-label="Examples">
          {preview.sample.map((s) => (
            <li key={s.track.id} className="min-w-0 truncate">
              <span className="font-medium">{s.track.title}</span>
              <span className="text-muted-foreground">
                {" "}
                · {s.track.artists.join(", ")} · now on {s.from.name}
              </span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function PreviewDialog({ rule, onClose }: { rule: RoutingRule; onClose: () => void }) {
  const preview = useQuery({ queryKey: ["storage", "rules", rule.id, "preview"], queryFn: () => storageApi.previewRule({ rule_id: rule.id }), gcTime: 0 });
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Preview “{rule.name}”</DialogTitle>
          <DialogDescription>{describeRule(rule)}</DialogDescription>
        </DialogHeader>
        {preview.isPending ? (
          <Skeleton className="h-24" />
        ) : preview.isError ? (
          <ErrorState error={preview.error} title="Couldn’t preview the rule" onRetry={() => void preview.refetch()} />
        ) : (
          <PreviewResult preview={preview.data} />
        )}
      </DialogContent>
    </Dialog>
  );
}

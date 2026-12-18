"use client";

/**
 * Sonara Vault (Phase 40), W1: the policy editor (`/vault/policies/[id]`, `new` for a new one; vault.manage): every
 * field the server validates (what, where, when with its time zone, the chain, retention, verification and restore
 * tests, budgets, failure handling, notifications, recovery objectives, the 3-2-1 target with its live assessment),
 * and for a saved policy its assignments to operation kinds and libraries, run now, export and delete. The server
 * checks the whole policy on save and its field errors are shown by the fields.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, DatabaseBackup, FileDown, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { EmptyState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { libraryApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import { timeZones } from "@/lib/rewind/rewind";
import { opsKeys, vaultApi } from "@/lib/vault/api";
import { fileSlug, saveTextFile } from "@/lib/vault/download";
import {
  BACKUP_TYPE_LABELS,
  CATEGORY_HINTS,
  CATEGORY_LABELS,
  CHECK_LABELS,
  CHECK_STATUS_LABELS,
  COMPRESSION_HINTS,
  COMPRESSION_LABELS,
  humanize,
  label,
  OPERATION_KIND_LABELS,
  PRIORITY_LABELS,
  PROTECTION_TARGET_LABELS,
  ROLE_LABELS,
  SCHEDULE_MODE_LABELS,
  SEVERITY_LABELS,
} from "@/lib/vault/labels";
import { monthName } from "@/lib/stats/stats";
import { DAY_OF_MONTH_MODES, draftProblems, emptyPolicy, fromPolicy, policyBody, RETENTION_COUNTS, serverProblems, TIMED_MODES, TYPE_CATEGORIES } from "@/lib/vault/policy-form";
import { BACKUP_TYPES, CATEGORIES, WEEKDAYS, type AssignmentTarget, type PolicyFields, type ScheduleMode, type VaultPolicy, type Weekday } from "@/lib/vault/types";
import { BackUpNowDialog } from "./back-up-now";
import { Badge, CheckList, IntInput, Panel, QueryState, Section, VaultPage } from "./shared";

const GB = 1024 ** 3;

/** Field paths (the editor's and the server's) in words, for the list of problems above the Save button. */
const FIELD_NAMES: Record<string, string> = {
  name: "Name",
  enabled: "Turned on",
  categories: "What to back up",
  library_root_ids: "Library folders",
  destination_ids: "Destinations",
  retention: "How long to keep points",
  "schedule.every_minutes": "Minutes between runs",
  "schedule.cron": "Cron expression",
  "schedule.time": "Time",
  "schedule.timezone": "Time zone",
  "schedule.days": "Days",
  "schedule.day_of_month": "Day of the month",
  "schedule.month": "Month",
  "schedule.month_of_quarter": "Month of the quarter",
  protection_target: "3-2-1 target",
  encryption_required: "Require encryption",
};

const MONTHS = Array.from({ length: 12 }, (_, i) => ({ value: String(i + 1), label: monthName(i + 1) }));
const MONTHS_OF_QUARTER = [
  { value: "1", label: "First month (January, April, July, October)" },
  { value: "2", label: "Second month (February, May, August, November)" },
  { value: "3", label: "Third month (March, June, September, December)" },
];
const RETENTION_LABELS: Record<string, string> = { last: "Newest points", hourly: "Hourly points", daily: "Daily points", weekly: "Weekly points", monthly: "Monthly points", yearly: "Yearly points" };
const DAY_LABELS: Record<Weekday, string> = { mon: "Monday", tue: "Tuesday", wed: "Wednesday", thu: "Thursday", fri: "Friday", sat: "Saturday", sun: "Sunday" };
const SCOPE_LABELS: Record<string, string> = { metadata: "Database and configuration", sample_media: "Also a sample of media files", full: "Everything" };

function Assessment({ draft }: { draft: PolicyFields }) {
  const ids = [...draft.destination_ids].sort();
  const query = useQuery({
    queryKey: [...opsKeys.policies, "assess", ids, draft.protection_target],
    queryFn: () => vaultApi.assess(ids, draft.protection_target),
    enabled: ids.length > 0,
  });
  if (ids.length === 0) return <p className="text-sm text-muted-foreground">Choose destinations to see how many independent copies they give.</p>;
  return (
    <QueryState query={query} label="Checking the copies" errorTitle="Couldn’t check the copies" rows={2}>
      {(data) => (
        <div className="grid gap-2 text-sm" data-testid="policy-assessment">
          {data.met && (
            <p>
              {label(PROTECTION_TARGET_LABELS, data.target).split(":")[0]}: <Badge tone={data.met === "met" ? "good" : data.met === "not_met" ? "bad" : "neutral"}>{label(CHECK_STATUS_LABELS, data.met)}</Badge>
            </p>
          )}
          <ul className="grid gap-1.5">
            {data.checks.map((c) => (
              <li key={c.key} className="flex flex-wrap items-start justify-between gap-2 rounded-lg border px-3 py-2">
                <span className="grid min-w-0 gap-0.5">
                  <span className="font-medium">
                    {label(CHECK_LABELS, c.key)}
                    {c.required_by_target ? "" : <span className="font-normal text-muted-foreground"> (not required by the target)</span>}
                  </span>
                  <span className="text-muted-foreground">{c.reason}</span>
                </span>
                <Badge tone={c.status === "met" ? "good" : c.status === "not_met" ? (c.required_by_target ? "bad" : "neutral") : "neutral"}>{label(CHECK_STATUS_LABELS, c.status)}</Badge>
              </li>
            ))}
          </ul>
        </div>
      )}
    </QueryState>
  );
}

function Assignments({ policy }: { policy: VaultPolicy }) {
  const queryClient = useQueryClient();
  const assignments = useQuery({ queryKey: opsKeys.assignments(policy.id), queryFn: () => vaultApi.assignments(policy.id) });
  const roots = useQuery({ queryKey: queryKeys.libraryRoots, queryFn: libraryApi.roots });
  const [kind, setKind] = useState<AssignmentTarget>("operation");
  const [target, setTarget] = useState<string>(Object.keys(OPERATION_KIND_LABELS)[0]);
  const [required, setRequired] = useState(true);
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["vault", "policies", "assignments"] });
  const add = useMutation({
    mutationFn: () => vaultApi.createAssignment({ policy_id: policy.id, target_kind: kind, target_id: kind === "global" ? null : target, required }),
    onSuccess: async () => {
      toast.success("Assignment added.");
      await refresh();
    },
    onError: (error) => toast.error(errorMessage(error, "The assignment couldn’t be added.")),
  });
  const change = useMutation({
    mutationFn: ({ id, value }: { id: string; value: boolean }) => vaultApi.updateAssignment(id, value),
    onSuccess: refresh,
    onError: (error) => toast.error(errorMessage(error, "The assignment couldn’t be changed.")),
  });
  const remove = useMutation({
    mutationFn: (id: string) => vaultApi.deleteAssignment(id),
    onSuccess: refresh,
    onError: (error) => toast.error(errorMessage(error, "The assignment couldn’t be removed.")),
  });
  const rootName = (id: string | null) => roots.data?.items.find((r) => r.id === id)?.name ?? "a library folder";
  const targetText = (kindKey: AssignmentTarget, id: string | null) =>
    kindKey === "global" ? "Everything" : kindKey === "operation" ? label(OPERATION_KIND_LABELS, id) : kindKey === "library" ? `Library folder: ${rootName(id)}` : "A collection";
  const targetOptions =
    kind === "operation"
      ? Object.entries(OPERATION_KIND_LABELS)
          .filter(([k]) => k !== "flow.checkpoint")
          .map(([value, text]) => ({ value, label: text }))
      : kind === "library"
        ? (roots.data?.items ?? []).map((r) => ({ value: r.id, label: r.name }))
        : [];
  return (
    <div className="grid gap-4">
      <QueryState query={assignments} label="Loading assignments" errorTitle="Couldn’t load the assignments" rows={1}>
        {(data) =>
          data.items.length === 0 ? (
            <p className="text-sm text-muted-foreground">Not assigned to anything. Assign it to an operation kind to have that operation protected by this policy’s destinations.</p>
          ) : (
            <ul className="grid gap-2">
              {data.items.map((a) => (
                <li key={a.id} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border px-3 py-2 text-sm">
                  <span>{targetText(a.target_kind, a.target_id)}</span>
                  <span className="flex flex-wrap items-center gap-3">
                    <label className="flex min-h-6 items-center gap-2">
                      <Switch checked={a.required} onCheckedChange={(v) => change.mutate({ id: a.id, value: v })} aria-label={`Required for ${targetText(a.target_kind, a.target_id)}`} />
                      Required
                    </label>
                    <Button size="sm" variant="ghost" onClick={() => remove.mutate(a.id)} aria-label={`Remove the assignment to ${targetText(a.target_kind, a.target_id)}`}>
                      Remove
                    </Button>
                  </span>
                </li>
              ))}
            </ul>
          )
        }
      </QueryState>
      <div className="grid gap-3 rounded-lg border p-3 sm:grid-cols-[minmax(0,12rem)_minmax(0,1fr)_auto] sm:items-end">
        <FormField label="Assign to">
          {(c) => (
            <SelectField
              {...c}
              value={kind}
              onValueChange={(v) => {
                setKind(v);
                setTarget(v === "operation" ? Object.keys(OPERATION_KIND_LABELS)[0] : (roots.data?.items[0]?.id ?? ""));
              }}
              options={[
                { value: "operation" as AssignmentTarget, label: "An operation kind" },
                { value: "library" as AssignmentTarget, label: "A library folder" },
                { value: "global" as AssignmentTarget, label: "Everything" },
              ]}
            />
          )}
        </FormField>
        {kind !== "global" ? (
          <FormField label={kind === "operation" ? "Operation" : "Library folder"}>{(c) => <SelectField {...c} value={target} onValueChange={setTarget} options={targetOptions} />}</FormField>
        ) : (
          <p className="text-sm text-muted-foreground">Applies to the whole server.</p>
        )}
        <div className="flex flex-wrap items-center gap-3">
          <label className="flex min-h-6 items-center gap-2 text-sm">
            <Switch checked={required} onCheckedChange={setRequired} />
            Required
          </label>
          <Button variant="outline" onClick={() => add.mutate()} disabled={add.isPending || (kind !== "global" && !target)}>
            Add
          </Button>
        </div>
      </div>
    </div>
  );
}

function Editor({ policy }: { policy: VaultPolicy | null }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState<PolicyFields>(() => (policy ? fromPolicy(policy) : emptyPolicy()));
  const [problems, setProblems] = useState<Record<string, string>>({});
  const [dialog, setDialog] = useState<"run" | "delete" | null>(null);
  const destinations = useQuery({ queryKey: opsKeys.destinations, queryFn: vaultApi.destinations });
  const roots = useQuery({ queryKey: queryKeys.libraryRoots, queryFn: libraryApi.roots });
  const settings = useQuery({ queryKey: opsKeys.settings, queryFn: vaultApi.settings });
  const zones = timeZones();
  const set = <K extends keyof PolicyFields>(key: K, value: PolicyFields[K]) => setDraft((d) => ({ ...d, [key]: value }));
  const setIn = <K extends "schedule" | "retention" | "verification" | "restore_test" | "limits" | "failure" | "notify" | "full_every">(key: K, patch: Partial<PolicyFields[K]>) =>
    setDraft((d) => ({ ...d, [key]: { ...d[key], ...patch } }));
  const save = useMutation({
    mutationFn: () => (policy ? vaultApi.updatePolicy(policy.id, policyBody(draft)) : vaultApi.createPolicy(policyBody(draft))),
    onSuccess: async (saved) => {
      toast.success(policy ? "Policy saved." : "Policy created.");
      setProblems({});
      await queryClient.invalidateQueries({ queryKey: opsKeys.policies });
      await queryClient.invalidateQueries({ queryKey: opsKeys.schedule });
      if (!policy) router.replace(`/vault/policies/${saved.id}`);
      else setDraft(fromPolicy(saved));
    },
    onError: (error) => {
      if (isApiError(error) && Object.keys(error.fields).length) {
        setProblems(serverProblems(error.fields));
        toast.error("Some settings need changes; see the messages below.");
      } else toast.error(errorMessage(error, "The policy couldn’t be saved."));
    },
  });
  const submit = () => {
    const found = draftProblems(draft);
    setProblems(found);
    if (Object.keys(found).length === 0) save.mutate();
    else toast.error("Some settings need changes; see the messages below.");
  };
  const err = (key: string) => problems[key] ?? null;
  const allowed = TYPE_CATEGORIES[draft.backup_type];
  const s = draft.schedule;
  const chain = draft.backup_type === "incremental" || draft.backup_type === "differential";
  const zoneName = settings.data?.timezone ?? "the Vault setting";
  const listedProblems = Object.entries(problems);

  return (
    <div className="grid gap-8" data-testid="vault-policy-editor">
      <div className="grid gap-3">
        <Link href="/vault/policies" className="inline-flex w-fit items-center gap-1 text-sm text-muted-foreground underline-offset-4 hover:underline">
          <ArrowLeft className="size-4" aria-hidden /> Policies
        </Link>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-lg font-semibold tracking-tight">{policy ? policy.name : "New policy"}</h2>
          {policy && (
            <div className="flex flex-wrap gap-2">
              <Button variant="outline" onClick={() => setDialog("run")}>
                <DatabaseBackup aria-hidden /> Run now
              </Button>
              <Button
                variant="outline"
                onClick={async () => {
                  try {
                    const file = await vaultApi.exportPolicy(policy.id);
                    saveTextFile(`${fileSlug(policy.name)}.sonara-backup-policy.json`, `${JSON.stringify(file.content, null, 2)}\n`, "application/json");
                  } catch (error) {
                    toast.error(errorMessage(error, "The policy couldn’t be exported."));
                  }
                }}
              >
                <FileDown aria-hidden /> Export
              </Button>
              <Button variant="ghost" onClick={() => setDialog("delete")}>
                <Trash2 aria-hidden /> Delete
              </Button>
            </div>
          )}
        </div>
        {policy?.needs_review && (
          <p className="rounded-lg border border-warning/40 bg-warning/10 p-3 text-sm">This policy was imported. Check every setting, choose its destinations, then mark it as reviewed to turn it on.</p>
        )}
      </div>

      <Section id="basics" title="Name and state">
        <Panel>
          <FormField label="Name" error={err("name")}>
            {(c) => <Input {...c} value={draft.name} maxLength={100} onChange={(e) => set("name", e.target.value)} data-testid="policy-name" />}
          </FormField>
          <FormField label="Description" optional error={err("description")}>
            {(c) => <Textarea {...c} value={draft.description ?? ""} maxLength={2000} rows={2} onChange={(e) => set("description", e.target.value)} />}
          </FormField>
          {draft.needs_review && (
            <SwitchRow
              title="Reviewed"
              description="Turn this on once you’ve checked the imported settings."
              control={(p) => <Switch {...p} checked={!draft.needs_review} onCheckedChange={(v) => set("needs_review", !v)} />}
            />
          )}
          <SwitchRow
            title="Turned on"
            description="Runs on its schedule, and can protect operations it’s assigned to. Off: it only runs when you run it."
            disabled={draft.needs_review}
            control={(p) => <Switch {...p} checked={draft.enabled} disabled={draft.needs_review} onCheckedChange={(v) => set("enabled", v)} />}
          />
          {err("enabled") && <p className="text-[0.8rem] text-destructive">{err("enabled")}</p>}
        </Panel>
      </Section>

      <Section id="what" title="What to back up">
        <Panel>
          <FormField label="Backup type" error={err("backup_type")}>
            {(c) => (
              <SelectField
                {...c}
                value={draft.backup_type}
                onValueChange={(v) => {
                  const keep = TYPE_CATEGORIES[v];
                  setDraft((d) => ({ ...d, backup_type: v, categories: keep ? d.categories.filter((cat) => keep.includes(cat)) : d.categories }));
                }}
                options={BACKUP_TYPES.map((t) => ({ value: t, label: label(BACKUP_TYPE_LABELS, t) }))}
              />
            )}
          </FormField>
          <CheckList
            legend="Kinds of data"
            hint="Backing up the database always includes the configuration."
            options={CATEGORIES.map((c) => ({ value: c, label: label(CATEGORY_LABELS, c), hint: CATEGORY_HINTS[c], disabled: allowed ? !allowed.includes(c) : false }))}
            chosen={draft.categories}
            onChange={(next) => set("categories", next.includes("database") && !next.includes("configuration") ? [...next, "configuration"] : next)}
            error={err("categories")}
            testId="policy-categories"
          />
          {draft.categories.some((c) => ["audio", "artwork", "videos", "retired_audio", "originals"].includes(c)) && (
            <CheckList
              legend="Library folders"
              hint="None chosen: every library folder is included, also ones added later."
              options={(roots.data?.items ?? []).map((r) => ({ value: r.id, label: r.name, hint: r.read_only ? "Read-only: read, never written" : undefined }))}
              chosen={draft.library_root_ids ?? []}
              onChange={(next) => set("library_root_ids", next.length ? next : null)}
              error={err("library_root_ids")}
            />
          )}
        </Panel>
      </Section>

      <Section id="where" title="Where to keep the copies">
        <Panel>
          <QueryState query={destinations} label="Loading destinations" errorTitle="Couldn’t load the destinations" rows={2}>
            {(data) =>
              data.items.length === 0 ? (
                <p className="text-sm">
                  No destinations yet. <Link href="/vault/destinations" className="underline underline-offset-4">Add one</Link> first.
                </p>
              ) : (
                <CheckList
                  legend="Destinations"
                  options={data.items.map((d) => ({
                    value: d.id,
                    label: d.enabled ? d.name : `${d.name} (turned off)`,
                    hint: `${label(ROLE_LABELS, d.role)} · ${d.encryption === "none" ? "not encrypted" : "encrypted"}`,
                  }))}
                  chosen={draft.destination_ids}
                  onChange={(next) => set("destination_ids", next)}
                  error={err("destination_ids")}
                  testId="policy-destinations"
                />
              )
            }
          </QueryState>
          <SwitchRow
            title="Require encryption"
            description="Every destination of this policy must be encrypted."
            control={(p) => <Switch {...p} checked={draft.encryption_required} onCheckedChange={(v) => set("encryption_required", v)} />}
          />
          <FormField label="Compression" error={err("compression")} hint={`${label(COMPRESSION_HINTS, draft.compression)} Files a destination already holds are reused as they were stored.`}>
            {(c) => <SelectField {...c} value={draft.compression} onValueChange={(v) => set("compression", v)} options={(["auto", "none", "gzip"] as const).map((v) => ({ value: v, label: label(COMPRESSION_LABELS, v) }))} />}
          </FormField>
          <FormField label="Protection target" error={err("protection_target")} hint="Checked against the chosen destinations below.">
            {(c) => (
              <SelectField
                {...c}
                value={draft.protection_target}
                onValueChange={(v) => set("protection_target", v)}
                options={(["none", "3-2-1", "3-2-1-1-0"] as const).map((v) => ({ value: v, label: label(PROTECTION_TARGET_LABELS, v) }))}
              />
            )}
          </FormField>
          <Assessment draft={draft} />
        </Panel>
      </Section>

      <Section id="when" title="When to run">
        <Panel>
          <FormField label="Schedule" error={err("schedule.mode") ?? err("schedule")}>
            {(c) => (
              <SelectField
                {...c}
                value={s.mode}
                onValueChange={(v) => setIn("schedule", { mode: v as ScheduleMode })}
                options={(["manual", "interval", "hourly", "daily", "weekly", "monthly", "quarterly", "yearly", "cron"] as const).map((m) => ({ value: m, label: label(SCHEDULE_MODE_LABELS, m) }))}
              />
            )}
          </FormField>
          {s.mode === "interval" && (
            <FormField label="Minutes between runs" error={err("schedule.every_minutes")} hint="15 to 10080 (a week).">
              {(c) => <IntInput {...c} min={15} max={10080} value={s.every_minutes} onValueChange={(v) => setIn("schedule", { every_minutes: v })} />}
            </FormField>
          )}
          {s.mode === "hourly" && (
            <FormField label="Minute past the hour" error={err("schedule.minute")}>
              {(c) => <IntInput {...c} min={0} max={59} value={s.minute ?? 0} onValueChange={(v) => setIn("schedule", { minute: v })} />}
            </FormField>
          )}
          {TIMED_MODES.has(s.mode) && (
            <FormField label="Time" error={err("schedule.time")}>
              {(c) => <Input {...c} type="time" className="max-w-40" value={s.time ?? "03:00"} onChange={(e) => setIn("schedule", { time: e.target.value })} />}
            </FormField>
          )}
          {s.mode === "weekly" && (
            <CheckList legend="Days" options={WEEKDAYS.map((d) => ({ value: d, label: DAY_LABELS[d] }))} chosen={s.days ?? []} onChange={(next) => setIn("schedule", { days: next as Weekday[] })} error={err("schedule.days")} />
          )}
          {s.mode === "quarterly" && (
            <FormField label="In its" error={err("schedule.month_of_quarter")}>
              {(c) => <SelectField {...c} value={String(s.month_of_quarter ?? 1)} onValueChange={(v) => setIn("schedule", { month_of_quarter: Number(v) })} options={MONTHS_OF_QUARTER} />}
            </FormField>
          )}
          {s.mode === "yearly" && (
            <FormField label="In" error={err("schedule.month")}>
              {(c) => <SelectField {...c} value={String(s.month ?? 1)} onValueChange={(v) => setIn("schedule", { month: Number(v) })} options={MONTHS} className="max-w-60" />}
            </FormField>
          )}
          {DAY_OF_MONTH_MODES.has(s.mode) && (
            <FormField label="Day of the month" error={err("schedule.day_of_month")} hint="31 runs on the last day of shorter months.">
              {(c) => <IntInput {...c} min={1} max={31} value={s.day_of_month ?? 1} onValueChange={(v) => setIn("schedule", { day_of_month: v })} />}
            </FormField>
          )}
          {s.mode === "cron" && (
            <FormField label="Cron expression" error={err("schedule.cron")} hint="Five fields: minute, hour, day of month, month, day of week. For example 0 3 * * 1-5.">
              {(c) => <Input {...c} value={s.cron ?? ""} className="max-w-60 font-mono" onChange={(e) => setIn("schedule", { cron: e.target.value })} />}
            </FormField>
          )}
          {s.mode !== "manual" && (
            <>
              <FormField label="Time zone" optional error={err("schedule.timezone")} hint={`Leave empty to use the Vault setting (${zoneName}).`}>
                {(c) => (
                  <>
                    <Input {...c} list="vault-policy-zones" className="max-w-72" value={s.timezone ?? ""} placeholder={zoneName} onChange={(e) => setIn("schedule", { timezone: e.target.value || null })} />
                    <datalist id="vault-policy-zones">
                      {zones.map((z) => (
                        <option key={z} value={z} />
                      ))}
                    </datalist>
                  </>
                )}
              </FormField>
              <FormField label="Random delay" optional error={err("schedule.jitter_s")} hint="Up to this many minutes after the scheduled time, the same for every run of this policy, so policies don’t all start at once. At most half the time between runs.">
                {(c) => (
                  <IntInput {...c} min={0} max={360} value={Math.round((s.jitter_s ?? 0) / 60)} onValueChange={(v) => setIn("schedule", { jitter_s: Number.isFinite(v) ? v * 60 : 0 })} />
                )}
              </FormField>
              <SwitchRow
                title="Catch up missed runs"
                description="When the server was off at a scheduled time, run once as soon as it’s back."
                control={(p) => <Switch {...p} checked={s.catch_up ?? true} onCheckedChange={(v) => setIn("schedule", { catch_up: v })} />}
              />
            </>
          )}
          {chain && (
            <div className="grid gap-3 sm:grid-cols-2">
              <FormField label="A full backup every … runs" optional error={err("full_every.runs")}>
                {(c) => <IntInput {...c} min={1} max={1000} value={draft.full_every.runs} onValueChange={(v) => setIn("full_every", { runs: v })} />}
              </FormField>
              <FormField label="A full backup every … days" optional error={err("full_every.days")}>
                {(c) => <IntInput {...c} min={1} max={3650} value={draft.full_every.days} onValueChange={(v) => setIn("full_every", { days: v })} />}
              </FormField>
            </div>
          )}
        </Panel>
      </Section>

      <Section id="keep" title="How long to keep points" description="A point is kept when any rule keeps it. −1 keeps every point of that kind. The newest verified point is always kept.">
        <Panel>
          {err("retention") && (
            <p className="text-[0.8rem] text-destructive" role="alert">
              {err("retention")}
            </p>
          )}
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {RETENTION_COUNTS.map((k) => (
              <FormField key={k} label={RETENTION_LABELS[k]} optional error={err(`retention.${k}`)}>
                {(c) => <IntInput {...c} min={-1} max={100000} value={draft.retention[k]} onValueChange={(v) => setIn("retention", { [k]: v })} />}
              </FormField>
            ))}
            <FormField label="Everything from the last … days" optional error={err("retention.within_days")}>
              {(c) => <IntInput {...c} min={0} max={36500} value={draft.retention.within_days} onValueChange={(v) => setIn("retention", { within_days: v })} />}
            </FormField>
            <FormField label="Verified points always kept" error={err("retention.min_verified")}>
              {(c) => <IntInput {...c} min={1} max={100} value={draft.retention.min_verified ?? 1} onValueChange={(v) => setIn("retention", { min_verified: v })} />}
            </FormField>
          </div>
        </Panel>
      </Section>

      <Section id="verify" title="Verification and restore tests">
        <Panel>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            <FormField label="Verify every … days" optional error={err("verification.every_days")}>
              {(c) => <IntInput {...c} min={1} max={365} value={draft.verification.every_days} onValueChange={(v) => setIn("verification", { every_days: v })} />}
            </FormField>
            <FormField
              label="Check the newest point in depth every … days"
              optional
              error={err("verification.full_every_days")}
              hint="Needs “Verify every … days”. Every object of the policy’s newest recovery point is read back and decrypted (for an incremental point, what it added), the database archive is checked, and up to 5 files are restored to a scratch folder, checked and removed."
            >
              {(c) => <IntInput {...c} min={1} max={3650} value={draft.verification.full_every_days} onValueChange={(v) => setIn("verification", { full_every_days: v })} />}
            </FormField>
            <FormField label="Files sampled at each check (%)" error={err("verification.sample_percent")}>
              {(c) => <IntInput {...c} min={0} max={100} value={draft.verification.sample_percent ?? 5} onValueChange={(v) => setIn("verification", { sample_percent: v })} />}
            </FormField>
            <FormField label="Test a restore every … days" optional error={err("restore_test.every_days")}>
              {(c) => <IntInput {...c} min={1} max={3650} value={draft.restore_test.every_days} onValueChange={(v) => setIn("restore_test", { every_days: v })} />}
            </FormField>
            <FormField label="What a restore test restores" error={err("restore_test.scope")}>
              {(c) => (
                <SelectField
                  {...c}
                  value={draft.restore_test.scope ?? "metadata"}
                  onValueChange={(v) => setIn("restore_test", { scope: v })}
                  options={(["metadata", "sample_media", "full"] as const).map((v) => ({ value: v, label: SCOPE_LABELS[v] }))}
                />
              )}
            </FormField>
          </div>
          <p className="text-sm text-muted-foreground">Leave a field empty to not schedule that check.</p>
        </Panel>
      </Section>

      <Section id="limits" title="Budgets" description="When a budget is reached, media backups wait and you’re told. Costs are estimates from the prices set in Storage.">
        <Panel>
          <div className="grid gap-3 sm:grid-cols-2">
            <FormField label="Most storage to use (GB)" optional error={err("limits.max_storage_bytes")}>
              {(c) => (
                <IntInput {...c} min={1} value={draft.limits.max_storage_bytes ? Math.round(draft.limits.max_storage_bytes / GB) : Number.NaN} onValueChange={(v) => setIn("limits", { max_storage_bytes: Number.isFinite(v) && v > 0 ? v * GB : undefined })} />
              )}
            </FormField>
            <FormField label="Most data to send each month (GB)" optional error={err("limits.max_transfer_bytes_month")}>
              {(c) => (
                <IntInput
                  {...c}
                  min={1}
                  value={draft.limits.max_transfer_bytes_month ? Math.round(draft.limits.max_transfer_bytes_month / GB) : Number.NaN}
                  onValueChange={(v) => setIn("limits", { max_transfer_bytes_month: Number.isFinite(v) && v > 0 ? v * GB : undefined })}
                />
              )}
            </FormField>
            <FormField label="Most to spend each month" optional error={err("limits.max_cost_month")}>
              {(c) => (
                <Input
                  {...c}
                  type="number"
                  min={0}
                  step="0.01"
                  className="max-w-40"
                  value={draft.limits.max_cost_month ?? ""}
                  onChange={(e) => setIn("limits", { max_cost_month: e.target.value === "" ? undefined : Number(e.target.value) })}
                />
              )}
            </FormField>
            <FormField label="Currency" optional error={err("limits.currency")} hint="Three letters, like USD or EUR.">
              {(c) => <Input {...c} className="max-w-24 uppercase" maxLength={3} value={draft.limits.currency ?? ""} onChange={(e) => setIn("limits", { currency: e.target.value || undefined })} />}
            </FormField>
          </div>
        </Panel>
      </Section>

      <Section id="failures" title="Failures, notifications and objectives">
        <Panel>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            <FormField label="Tries after a failure" error={err("failure.retries")} hint="A backup that runs into an error is tried again this many times, after 1, 2, 4… minutes, before it gives up. 0: it isn’t tried again.">
              {(c) => <IntInput {...c} min={0} max={10} value={draft.failure.retries ?? 3} onValueChange={(v) => setIn("failure", { retries: v })} />}
            </FormField>
            <FormField
              label="Tell me after … failed runs in a row"
              error={err("failure.notify_after")}
              hint="Protection health lists a failed run at once; the notification waits until this many runs in a row have failed or couldn’t start. A successful run starts the count again."
            >
              {(c) => <IntInput {...c} min={1} max={100} value={draft.failure.notify_after ?? 1} onValueChange={(v) => setIn("failure", { notify_after: v })} />}
            </FormField>
            <FormField
              label="Notify from"
              error={err("notify.min_severity")}
              hint="For notifications about this policy’s backups (failed, couldn’t start, partly stored; with Information also each completed one). Critical ones are always sent, and each person’s own threshold applies too."
            >
              {(c) => (
                <SelectField
                  {...c}
                  value={draft.notify.min_severity ?? "warning"}
                  onValueChange={(v) => setIn("notify", { min_severity: v })}
                  options={(["info", "warning", "critical"] as const).map((v) => ({ value: v, label: label(SEVERITY_LABELS, v) }))}
                />
              )}
            </FormField>
            <FormField label="Priority" error={err("priority")}>
              {(c) => <SelectField {...c} value={draft.priority} onValueChange={(v) => set("priority", v)} options={(["essential", "normal", "low"] as const).map((v) => ({ value: v, label: label(PRIORITY_LABELS, v) }))} />}
            </FormField>
            <FormField label="Newest point at most … minutes old" optional error={err("rpo_minutes")} hint="Recovery point objective.">
              {(c) => <IntInput {...c} min={1} max={525600} value={draft.rpo_minutes} onValueChange={(v) => set("rpo_minutes", v)} />}
            </FormField>
            <FormField label="A restore takes at most … minutes" optional error={err("rto_minutes")} hint="Recovery time objective.">
              {(c) => <IntInput {...c} min={1} max={525600} value={draft.rto_minutes} onValueChange={(v) => set("rto_minutes", v)} />}
            </FormField>
          </div>
          <SwitchRow
            title="Block protected operations while backups fail"
            description="While this policy’s latest backup has failed, the operations it’s assigned to (or, with no operation assignments, every operation whose protection isn’t off) are stopped and nothing is deleted, until a backup succeeds. Someone who manages Vault can allow a stopped one without protection."
            control={(p) => <Switch {...p} checked={draft.failure.block_protected_operations ?? false} onCheckedChange={(v) => setIn("failure", { block_protected_operations: v })} />}
          />
        </Panel>
      </Section>

      <div className="grid gap-3">
        {listedProblems.length > 0 && (
          <div role="alert" className="rounded-lg border border-destructive/40 bg-destructive/5 p-3 text-sm">
            <p className="font-medium">Fix these before saving:</p>
            <ul className="list-disc pl-5">
              {listedProblems.map(([key, message]) => (
                <li key={key}>
                  <span className="font-medium">{FIELD_NAMES[key] ?? humanize(key)}</span>: {message}
                </li>
              ))}
            </ul>
          </div>
        )}
        <div className="flex flex-wrap gap-2">
          <Button onClick={submit} disabled={save.isPending} data-testid="policy-save">
            {save.isPending ? "Saving…" : policy ? "Save policy" : "Create policy"}
          </Button>
          <Button variant="outline" asChild>
            <Link href="/vault/policies">Cancel</Link>
          </Button>
        </div>
      </div>

      {policy && (
        <Section id="assignments" title="Assignments" description="Operations, library folders or the whole server this policy protects. Required: the operation waits for this policy’s protection.">
          <Assignments policy={policy} />
        </Section>
      )}

      {policy && dialog === "run" && <BackUpNowDialog open onOpenChange={(o) => !o && setDialog(null)} policies={[policy]} policyId={policy.id} />}
      {policy && (
        <ConfirmDialog
          open={dialog === "delete"}
          onOpenChange={(o) => !o && setDialog(null)}
          title={`Delete “${policy.name}”?`}
          description="Its schedule stops. Its recovery points stay and can still be restored; the policy’s retention rules keep applying to them."
          confirmLabel="Delete policy"
          destructive
          onConfirm={async () => {
            try {
              await vaultApi.deletePolicy(policy.id);
            } catch (error) {
              toast.error(errorMessage(error, "The policy couldn’t be deleted."));
              throw error;
            }
            toast.success("Policy deleted.");
            await queryClient.invalidateQueries({ queryKey: opsKeys.policies });
            router.push("/vault/policies");
          }}
        />
      )}
    </div>
  );
}

function ExistingPolicy({ id }: { id: string }) {
  const query = useQuery({ queryKey: opsKeys.policy(id), queryFn: () => vaultApi.policy(id) });
  return (
    <QueryState query={query} label="Loading the policy" errorTitle="Couldn’t load this policy" rows={6}>
      {(policy) => <Editor key={policy.updated_at} policy={policy} />}
    </QueryState>
  );
}

export function PolicyEditorPage({ id }: { id: string | undefined }) {
  return (
    <VaultPage permission="vault.manage">
      {!id ? <EmptyState title="Policy not found" /> : id === "new" ? <Editor policy={null} /> : <ExistingPolicy id={id} />}
    </VaultPage>
  );
}

"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, Gauge, Pencil, Plus, Trash2, X } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { ToneBadge } from "@/components/ui/tone-badge";
import { devicesApi, libraryApi, rolesApi, usersApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { storageApi, storageKeys } from "@/lib/storage/api";
import {
  ACTION_LABELS,
  ALL_ACTIONS,
  CLASS_LABELS,
  PERIOD_LABELS,
  PERIOD_WORDS,
  QUALITY_LABELS,
  SCOPE_LABELS,
  SCOPE_NEEDS_TARGET,
  SHARED_SCOPES,
  describeActions,
  draftFrom,
  draftToBody,
  emptyDraft,
  joinBytes,
  moveAction,
  protectionApi,
  protectionKeys,
  subjectLabel,
  usedShare,
  validateDraft,
  type Allowance,
  type AllowanceCounter,
  type AllowanceDraft,
  type AllowanceScope,
  type ByteUnit,
  type ExhaustionAction,
} from "@/lib/storage/protection";
import { formatBytes, formatDate } from "@/lib/utils/format";
import { hasErrors, type FieldErrors } from "@/lib/utils/validation";
import { cn } from "@/lib/utils";
import { PageIntro, SettingsSection } from "../settings-section";
import { ChoiceCards } from "./location-fields";
import { StorageNotice } from "./storage-parts";

const UNITS: { value: ByteUnit; label: string }[] = [
  { value: "MB", label: "MB" },
  { value: "GB", label: "GB" },
  { value: "TB", label: "TB" },
];

function useRefresh() {
  const queryClient = useQueryClient();
  return () => {
    void queryClient.invalidateQueries({ queryKey: protectionKeys.allowances });
    void queryClient.invalidateQueries({ queryKey: protectionKeys.status });
  };
}

const PER_PERIOD: Record<Allowance["period"], string> = { day: "a day", week: "a week", month: "a month", billing: "a billing period" };

function limitsSummary(a: Allowance): string {
  const parts: string[] = [];
  if (a.transfer_bytes != null) parts.push(`${formatBytes(a.transfer_bytes)} ${PER_PERIOD[a.period]}`);
  if (a.max_streams != null) parts.push(`${a.max_streams} stream${a.max_streams === 1 ? "" : "s"} at once`);
  if (a.requests_per_minute != null) parts.push(`${a.requests_per_minute} requests a minute`);
  if (a.requests_per_period != null) parts.push(`${a.requests_per_period.toLocaleString("en-US")} requests ${PERIOD_WORDS[a.period]}`);
  if (a.max_rate_kbps != null) parts.push(`at most ${a.max_rate_kbps.toLocaleString("en-US")} kbps`);
  return parts.join(" · ");
}

function CounterRow({ allowance, counter }: { allowance: Allowance; counter: AllowanceCounter }) {
  const [granting, setGranting] = useState(false);
  const share = usedShare(counter);
  const label = subjectLabel(counter);
  return (
    <li className="grid gap-1.5 py-2" data-testid="allowance-counter">
      <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
        <span className="min-w-0 truncate font-medium">{label}</span>
        <span className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground tabular-nums">
          {counter.limit_bytes != null ? (
            <span>
              {formatBytes(counter.used_bytes)} of {formatBytes(counter.limit_bytes + counter.granted_bytes)}
              {counter.granted_bytes > 0 && ` (${formatBytes(counter.granted_bytes)} granted)`}
            </span>
          ) : (
            <span>{counter.requests.toLocaleString("en-US")} requests</span>
          )}
          {counter.exhausted && <ToneBadge tone="bad">Used up</ToneBadge>}
          {counter.approval_requested_at && <ToneBadge tone="warning">Asks for approval</ToneBadge>}
          {!counter.live && <ToneBadge tone="neutral">Last saved values</ToneBadge>}
          {allowance.transfer_bytes != null && (
            <Button size="sm" variant="outline" onClick={() => setGranting(true)}>
              Grant more
            </Button>
          )}
        </span>
      </div>
      {share != null && (
        <div className="h-1.5 overflow-hidden rounded-full bg-muted" role="img" aria-label={`${label}: ${Math.round(share * 100)} % used`}>
          <div className={cn("h-full rounded-full", share >= 1 ? "bg-destructive" : share * 100 >= 100 - allowance.low_percent ? "bg-warning" : "bg-primary")} style={{ width: `${Math.round(share * 100)}%` }} />
        </div>
      )}
      <GrantDialog open={granting} onOpenChange={setGranting} allowance={allowance} counter={counter} />
    </li>
  );
}

function GrantDialog({ open, onOpenChange, allowance, counter }: { open: boolean; onOpenChange: (open: boolean) => void; allowance: Allowance; counter: AllowanceCounter }) {
  const refresh = useRefresh();
  const [amount, setAmount] = useState<number | null>(1);
  const [unit, setUnit] = useState<ByteUnit>("GB");
  const bytes = joinBytes(amount, unit);
  const grant = useMutation({
    mutationFn: () => protectionApi.grant(allowance.id, { subject: counter.subject, bytes: bytes ?? 0 }),
    onSuccess: () => {
      toast.success(`Granted ${formatBytes(bytes ?? 0)} until ${formatDate(counter.resets_at)}.`);
      refresh();
      onOpenChange(false);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t grant more.")),
  });
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>Grant more streaming</DialogTitle>
          <DialogDescription>
            Adds to “{allowance.name}” for {subjectLabel(counter).toLowerCase() === "everyone together" ? "everyone it covers" : subjectLabel(counter)} until the period ends on {formatDate(counter.resets_at)}.
          </DialogDescription>
        </DialogHeader>
        <div className="grid grid-cols-[1fr_6rem] gap-2">
          <FormField label="Amount" error={bytes == null ? "Enter an amount." : undefined}>
            {(c) => <NumberInput {...c} value={amount} onValueChange={setAmount} />}
          </FormField>
          <FormField label="Unit">{(c) => <SelectField {...c} value={unit} onValueChange={setUnit} options={UNITS} />}</FormField>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button onClick={() => grant.mutate()} disabled={bytes == null || grant.isPending}>
            {grant.isPending ? "Granting…" : "Grant"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function AllowanceCard({ allowance, onEdit }: { allowance: Allowance; onEdit: () => void }) {
  const refresh = useRefresh();
  const [deleting, setDeleting] = useState(false);
  const toggle = useMutation({
    mutationFn: (enabled: boolean) => protectionApi.updateAllowance(allowance.id, { enabled }),
    onSuccess: (a) => {
      toast.success(a.enabled ? `“${a.name}” is on.` : `“${a.name}” is off.`);
      refresh();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change the allowance.")),
  });
  return (
    <li className="grid gap-3 rounded-xl border p-4" data-testid="allowance">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="grid min-w-0 gap-1">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-sm font-semibold">{allowance.name}</h3>
            {!allowance.enabled && <ToneBadge tone="neutral">Off</ToneBadge>}
            {allowance.approvals_waiting > 0 && <ToneBadge tone="warning">{allowance.approvals_waiting} waiting for approval</ToneBadge>}
          </div>
          <p className="text-xs text-muted-foreground">
            {allowance.scope_label}
            {allowance.per_user && SHARED_SCOPES.includes(allowance.scope) ? ", each person on their own" : ""} · {CLASS_LABELS[allowance.traffic_class].title}
            {allowance.deliveries === "all" ? " · music on this server counts too" : " · cloud copies only"}
          </p>
          <p className="text-sm">{limitsSummary(allowance)}</p>
          <p className="text-xs text-muted-foreground">When it runs out: {describeActions(allowance.actions).join(" → ")}</p>
        </div>
        <div className="flex items-center gap-2">
          <Switch checked={allowance.enabled} onCheckedChange={(on) => toggle.mutate(on)} aria-label={`${allowance.name} on`} disabled={toggle.isPending} />
          <Button size="icon" variant="ghost" onClick={onEdit} aria-label={`Edit ${allowance.name}`}>
            <Pencil aria-hidden />
          </Button>
          <Button size="icon" variant="ghost" onClick={() => setDeleting(true)} aria-label={`Delete ${allowance.name}`}>
            <Trash2 aria-hidden />
          </Button>
        </div>
      </div>
      {allowance.enabled && allowance.usage.length > 0 && (
        <ul className="divide-y border-t" aria-label={`Use of ${allowance.name} ${PERIOD_WORDS[allowance.period]}`}>
          {allowance.usage.map((c) => (
            <CounterRow key={c.subject} allowance={allowance} counter={c} />
          ))}
        </ul>
      )}
      <ConfirmDialog
        open={deleting}
        onOpenChange={setDeleting}
        title={`Delete “${allowance.name}”?`}
        description="Its counters go with it. Nothing else changes: no file, copy or setting is touched."
        confirmLabel="Delete"
        destructive
        onConfirm={async () => {
          try {
            await protectionApi.deleteAllowance(allowance.id);
            toast.success(`Deleted “${allowance.name}”.`);
            refresh();
          } catch (error) {
            toast.error(errorMessage(error, "Couldn’t delete the allowance."));
            throw error;
          }
        }}
      />
    </li>
  );
}

// --- the editor ---------------------------------------------------------------------------------------------------

function ScopeTarget({ scope, value, onChange, error }: { scope: AllowanceScope; value: string; onChange: (id: string) => void; error?: string }) {
  const roles = useQuery({ queryKey: ["roles"], queryFn: rolesApi.list, enabled: scope === "role", retry: false });
  const users = useQuery({ queryKey: ["users", "list", ""], queryFn: () => usersApi.list({ limit: 200 }), enabled: scope === "user", retry: false });
  const devices = useQuery({ queryKey: ["devices"], queryFn: devicesApi.list, enabled: scope === "device", retry: false });
  const providers = useQuery({ queryKey: storageKeys.providers, queryFn: storageApi.providers, enabled: scope === "provider" });
  const locations = useQuery({ queryKey: storageKeys.locations, queryFn: () => storageApi.locations(), enabled: scope === "location" });
  const roots = useQuery({ queryKey: ["library", "roots"], queryFn: libraryApi.roots, enabled: scope === "library" });
  const options: { value: string; label: string }[] =
    scope === "role"
      ? (roles.data?.items ?? []).filter((r) => r.id).map((r) => ({ value: r.id as string, label: r.name }))
      : scope === "user"
        ? (users.data?.items ?? []).map((u) => ({ value: u.id, label: u.display_name || u.username }))
        : scope === "device"
          ? (devices.data?.items ?? []).map((d) => ({ value: d.id, label: d.name }))
          : scope === "provider"
            ? (providers.data?.items ?? []).map((p) => ({ value: p.id, label: p.name }))
            : scope === "location"
              ? (locations.data?.items ?? []).map((l) => ({ value: l.id, label: l.name }))
              : (roots.data?.items ?? []).map((r) => ({ value: r.id, label: r.name }));
  const failed = [roles, users, devices].some((q) => q.isError);
  const hint =
    scope === "device"
      ? "Devices of your own account. Limit someone else’s devices with an allowance for that person."
      : failed
        ? "This list needs permission to manage users."
        : undefined;
  return (
    <FormField label={`Which ${scope === "library" ? "library" : scope}`} error={error} hint={hint}>
      {(c) => <SelectField {...c} value={value} onValueChange={onChange} options={options} placeholder={options.length ? "Choose…" : "Nothing to choose"} />}
    </FormField>
  );
}

function ActionsEditor({ actions, onChange, error }: { actions: ExhaustionAction[]; onChange: (actions: ExhaustionAction[]) => void; error?: string }) {
  const unused = ALL_ACTIONS.filter((a) => !actions.includes(a));
  const [adding, setAdding] = useState<ExhaustionAction | "">("");
  return (
    <fieldset className="grid gap-2">
      <legend className="pb-1 text-sm font-semibold">When it runs out, in this order</legend>
      <p className="text-xs text-muted-foreground">
        Sonara tries these from the top until something can play. Restrictions apply as soon as the allowance is used up. If nothing in the list plays the track, the stream is refused with an explanation.
      </p>
      {actions.length === 0 ? (
        <p className="rounded-lg border border-dashed px-3 py-2 text-sm text-muted-foreground">No actions: streams are refused once it runs out.</p>
      ) : (
        <ol className="grid gap-1.5" data-testid="exhaustion-actions">
          {actions.map((action, index) => (
            <li key={action} className="flex items-start gap-2 rounded-lg border px-3 py-2">
              <span className="mt-0.5 w-5 shrink-0 text-xs font-semibold text-muted-foreground tabular-nums">{index + 1}.</span>
              <div className="grid min-w-0 flex-1 gap-0.5">
                <span className="text-sm font-medium">{ACTION_LABELS[action].title}</span>
                <span className="text-xs text-muted-foreground">{ACTION_LABELS[action].description}</span>
              </div>
              <div className="flex shrink-0 gap-1">
                <Button type="button" size="icon" variant="ghost" className="size-8" onClick={() => onChange(moveAction(actions, index, -1))} disabled={index === 0} aria-label={`Move “${ACTION_LABELS[action].title}” up`}>
                  <ArrowUp aria-hidden />
                </Button>
                <Button type="button" size="icon" variant="ghost" className="size-8" onClick={() => onChange(moveAction(actions, index, 1))} disabled={index === actions.length - 1} aria-label={`Move “${ACTION_LABELS[action].title}” down`}>
                  <ArrowDown aria-hidden />
                </Button>
                <Button type="button" size="icon" variant="ghost" className="size-8" onClick={() => onChange(actions.filter((a) => a !== action))} aria-label={`Remove “${ACTION_LABELS[action].title}”`}>
                  <X aria-hidden />
                </Button>
              </div>
            </li>
          ))}
        </ol>
      )}
      {unused.length > 0 && (
        <div className="flex flex-wrap items-end gap-2">
          <FormField label="Add an action" className="min-w-56 flex-1">
            {(c) => <SelectField {...c} value={adding} onValueChange={(v) => setAdding(v)} options={unused.map((a) => ({ value: a, label: ACTION_LABELS[a].title }))} placeholder="Choose…" />}
          </FormField>
          <Button
            type="button"
            variant="outline"
            disabled={!adding}
            onClick={() => {
              if (!adding) return;
              onChange([...actions, adding]);
              setAdding("");
            }}
          >
            <Plus aria-hidden /> Add
          </Button>
        </div>
      )}
      {error && (
        <p className="text-[0.8rem] text-destructive" role="alert">
          {error}
        </p>
      )}
    </fieldset>
  );
}

function BytesField({ label, hint, amount, unit, onAmount, onUnit, error, optional }: { label: string; hint?: string; amount: number | null; unit: ByteUnit; onAmount: (n: number | null) => void; onUnit: (u: ByteUnit) => void; error?: string; optional?: boolean }) {
  return (
    <div className="grid grid-cols-[1fr_5.5rem] items-start gap-2">
      <FormField label={label} hint={hint} error={error} optional={optional}>
        {(c) => <NumberInput {...c} value={amount} onValueChange={(n) => onAmount(Number.isNaN(n) ? null : n)} />}
      </FormField>
      <FormField label="Unit">{(c) => <SelectField {...c} value={unit} onValueChange={onUnit} options={UNITS} />}</FormField>
    </div>
  );
}

export function AllowanceEditor({ open, onOpenChange, allowance }: { open: boolean; onOpenChange: (open: boolean) => void; allowance: Allowance | null }) {
  const refresh = useRefresh();
  const [draft, setDraft] = useState<AllowanceDraft>(() => (allowance ? draftFrom(allowance) : emptyDraft()));
  const [errors, setErrors] = useState<FieldErrors>({});
  const set = <K extends keyof AllowanceDraft>(key: K, value: AllowanceDraft[K]) => setDraft((d) => ({ ...d, [key]: value }));
  const save = useMutation({
    mutationFn: () => (allowance ? protectionApi.updateAllowance(allowance.id, draftToBody(draft)) : protectionApi.createAllowance(draftToBody(draft))),
    onSuccess: (a) => {
      toast.success(allowance ? `Saved “${a.name}”.` : `Added “${a.name}”.`);
      refresh();
      onOpenChange(false);
    },
    onError: (e) => {
      if (isApiError(e) && Object.keys(e.fields).length > 0) setErrors({ limits: e.message });
      toast.error(errorMessage(e, "Couldn’t save the allowance."));
    },
  });
  const optionalNumber = (n: number) => (Number.isNaN(n) ? null : n);
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>{allowance ? `Edit “${allowance.name}”` : "New allowance"}</DialogTitle>
          <DialogDescription>Limits are counted exactly for streams through Sonara and estimated for direct streaming.</DialogDescription>
        </DialogHeader>
        <form
          noValidate
          className="grid gap-5"
          onSubmit={(e) => {
            e.preventDefault();
            const found = validateDraft(draft);
            setErrors(found);
            if (hasErrors(found)) return;
            save.mutate();
          }}
        >
          <FormField label="Name" error={errors.name}>
            {(c) => <Input {...c} value={draft.name} onChange={(e) => set("name", e.target.value)} maxLength={100} />}
          </FormField>
          <div className="grid gap-4 sm:grid-cols-2">
            <FormField label="Who or what it covers">
              {(c) => (
                <SelectField
                  {...c}
                  value={draft.scope}
                  onValueChange={(scope) => setDraft((d) => ({ ...d, scope, scopeId: "" }))}
                  options={(Object.keys(SCOPE_LABELS) as AllowanceScope[]).map((s) => ({ value: s, label: SCOPE_LABELS[s] }))}
                />
              )}
            </FormField>
            {SCOPE_NEEDS_TARGET[draft.scope] ? (
              <ScopeTarget scope={draft.scope} value={draft.scopeId} onChange={(id) => set("scopeId", id)} error={errors.scopeId} />
            ) : draft.scope === "media_type" ? (
              <FormField label="Kind of media">
                {(c) => (
                  <SelectField
                    {...c}
                    value={draft.mediaType}
                    onValueChange={(m) => set("mediaType", m)}
                    options={[
                      { value: "audio", label: "Music" },
                      { value: "video", label: "Music videos" },
                    ]}
                  />
                )}
              </FormField>
            ) : null}
          </div>
          {SHARED_SCOPES.includes(draft.scope) && (
            <ChoiceCards
              label="Counted"
              showLabel
              value={draft.perUser ? "each" : "pool"}
              onChange={(v) => set("perUser", v === "each")}
              options={[
                { value: "each", title: "For each person", description: "Everyone covered has the full allowance." },
                { value: "pool", title: "Shared", description: "Everyone covered uses one allowance together." },
              ]}
            />
          )}
          <ChoiceCards
            label="What counts"
            showLabel
            columns={3}
            value={draft.trafficClass}
            onChange={(v) => set("trafficClass", v)}
            options={(["interactive", "offline", "all"] as const).map((k) => ({ value: k, title: CLASS_LABELS[k].title, description: CLASS_LABELS[k].description }))}
          />
          <div className="rounded-xl border px-4">
            <SwitchRow
              title="Count music on this server too"
              description="Off: only cloud copies count (direct links, streams through Sonara, transcodes of cloud files). On: files on this server and in its cache count as well, for limits on this server’s own bandwidth."
              control={(p) => <Switch {...p} checked={draft.countLocal} onCheckedChange={(on) => set("countLocal", on)} />}
            />
          </div>
          <FormField label="Period" hint="Billing periods start on the day set in Cloud Usage; until that’s set they follow the calendar month.">
            {(c) => <SelectField {...c} value={draft.period} onValueChange={(p) => set("period", p)} options={(Object.keys(PERIOD_LABELS) as (keyof typeof PERIOD_LABELS)[]).map((p) => ({ value: p, label: PERIOD_LABELS[p] }))} />}
          </FormField>
          <fieldset className="grid gap-4">
            <legend className="pb-1 text-sm font-semibold">Limits</legend>
            <p className="text-xs text-muted-foreground">Leave a field empty for no such limit; set at least one.</p>
            <div className="grid gap-4 sm:grid-cols-2">
              <BytesField label="Transfer" optional amount={draft.transferAmount} unit={draft.transferUnit} onAmount={(n) => set("transferAmount", n)} onUnit={(u) => set("transferUnit", u)} />
              <FormField label="Streams at once" optional hint="Devices playing at the same time.">
                {(c) => <NumberInput {...c} value={draft.maxStreams} onValueChange={(n) => set("maxStreams", optionalNumber(n))} />}
              </FormField>
              <FormField label="Requests a minute" optional>
                {(c) => <NumberInput {...c} value={draft.requestsPerMinute} onValueChange={(n) => set("requestsPerMinute", optionalNumber(n))} />}
              </FormField>
              <FormField label="Requests a period" optional hint="Each stream request, range request or link counts once.">
                {(c) => <NumberInput {...c} value={draft.requestsPerPeriod} onValueChange={(n) => set("requestsPerPeriod", optionalNumber(n))} />}
              </FormField>
              <FormField label="Fastest transfer" optional error={errors.maxRateKbps} hint="For streams through Sonara; direct links can’t be slowed.">
                {(c) => <NumberInput {...c} value={draft.maxRateKbps} onValueChange={(n) => set("maxRateKbps", optionalNumber(n))} suffix="kbps" />}
              </FormField>
              <BytesField label="Emergency allowance" optional hint="Used only by the emergency action." amount={draft.emergencyAmount} unit={draft.emergencyUnit} onAmount={(n) => set("emergencyAmount", n)} onUnit={(u) => set("emergencyUnit", u)} error={errors.emergency} />
            </div>
            {errors.limits && (
              <p className="text-[0.8rem] text-destructive" role="alert">
                {errors.limits}
              </p>
            )}
          </fieldset>
          <div className="grid gap-4 sm:grid-cols-2">
            <FormField label="Warning level" error={errors.lowPercent} hint="Lower quality and streaming through Sonara start when less than this is left.">
              {(c) => <NumberInput {...c} value={draft.lowPercent} onValueChange={(n) => set("lowPercent", n)} suffix="% left" />}
            </FormField>
            <FormField label="Reduced quality">
              {(c) => <SelectField {...c} value={draft.reducedQuality} onValueChange={(q) => set("reducedQuality", q)} options={(Object.keys(QUALITY_LABELS) as (keyof typeof QUALITY_LABELS)[]).map((q) => ({ value: q, label: QUALITY_LABELS[q] }))} />}
            </FormField>
          </div>
          <ActionsEditor actions={draft.actions} onChange={(a) => set("actions", a)} error={errors.actions} />
          <FormField label="Notes" optional>
            {(c) => <Textarea {...c} value={draft.notes} onChange={(e) => set("notes", e.target.value)} maxLength={1000} rows={2} />}
          </FormField>
          <div className="rounded-xl border px-4">
            <SwitchRow title="On" description="Turned off, the allowance is kept but nothing is counted or limited." control={(p) => <Switch {...p} checked={draft.enabled} onCheckedChange={(on) => set("enabled", on)} />} />
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={save.isPending}>
              {save.isPending ? "Saving…" : allowance ? "Save allowance" : "Add allowance"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

// --- the page -----------------------------------------------------------------------------------------------------

export function AllowancesPage() {
  const list = useQuery({ queryKey: protectionKeys.allowances, queryFn: protectionApi.allowances, refetchInterval: 30_000 });
  const [editing, setEditing] = useState<Allowance | "new" | null>(null);
  const items = list.data?.items ?? [];
  return (
    <div className="grid gap-5">
      <PageIntro
        title="Allowances"
        description="Limit how much each person, role, device, provider, location, library or kind of media may stream, and choose what happens when an allowance runs out. Nothing is limited until you add one."
        actions={
          <Button onClick={() => setEditing("new")}>
            <Plus aria-hidden /> New allowance
          </Button>
        }
      />
      <StorageNotice tone="info" title="Exact or estimated">
        Streams through Sonara are counted exactly and stop at the limit. Direct streaming is counted from estimates (the size of what Sonara links to): a signed link works for anyone who has it until it expires, so a direct limit isn’t a hard cap. Use “Stream through Sonara while some is left” for an exact end.
      </StorageNotice>
      <SettingsSection id="allowances" title="Your allowances">
        {list.isPending ? (
          <ListSkeleton rows={2} />
        ) : list.isError ? (
          <ErrorState error={list.error} title="Couldn’t load the allowances" onRetry={() => void list.refetch()} />
        ) : items.length === 0 ? (
          <EmptyState icon={Gauge} title="No allowances" description="Playback isn’t limited. Add an allowance to limit transfers, simultaneous streams or requests." />
        ) : (
          <ul className="grid gap-3" data-testid="allowances">
            {items.map((a) => (
              <AllowanceCard key={a.id} allowance={a} onEdit={() => setEditing(a)} />
            ))}
          </ul>
        )}
      </SettingsSection>
      {editing !== null && <AllowanceEditor key={editing === "new" ? "new" : editing.id} open onOpenChange={(o) => !o && setEditing(null)} allowance={editing === "new" ? null : editing} />}
    </div>
  );
}

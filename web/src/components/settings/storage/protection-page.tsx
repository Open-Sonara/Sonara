"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CloudOff, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { ToneBadge } from "@/components/ui/tone-badge";
import { usersApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { ENFORCEMENT_TEXT, PROTECTIVE_LABELS, protectionApi, protectionKeys, type ProtectiveAction } from "@/lib/storage/protection";
import type { AbnormalUsageThresholds, ProtectiveActionKind, StorageProtectionSettings } from "@/lib/storage/types";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import type { FieldErrors } from "@/lib/utils/validation";
import { PageIntro, SettingsSection } from "../settings-section";
import { useSettingsGroup } from "../use-settings-group";
import { Fact, StorageNotice } from "./storage-parts";

const KINDS = Object.keys(PROTECTIVE_LABELS) as ProtectiveActionKind[];
const EVERYONE = "everyone";
const THRESHOLD_LABELS: Record<keyof AbnormalUsageThresholds, { label: string; suffix?: string }> = {
  transfer_mb: { label: "Data sent", suffix: "MB" },
  distinct_tracks: { label: "Different recordings" },
  full_downloads: { label: "Whole-file requests" },
  parallel_streams: { label: "Requests at once" },
  signed_urls: { label: "Signed links" },
  requests: { label: "Stream requests" },
  sessions: { label: "Devices or sign-ins" },
  seeks: { label: "Seeks (ranges not from the start)" },
};

function useRefresh() {
  const queryClient = useQueryClient();
  return () => void queryClient.invalidateQueries({ queryKey: protectionKeys.status });
}

/** `storage_protection` checks on the client (the server checks again). */
export function validateProtection(v: StorageProtectionSettings): FieldErrors {
  const errors: FieldErrors = {};
  const whole = (key: keyof StorageProtectionSettings, n: number, min: number, max: number) => {
    if (!Number.isInteger(n) || n < min || n > max) errors[key] = `A whole number from ${min} to ${max.toLocaleString("en-US")}.`;
  };
  whole("stream_requests_per_minute", v.stream_requests_per_minute, 0, 100_000);
  whole("signed_urls_per_minute", v.signed_urls_per_minute, 0, 10_000);
  whole("stream_lease_s", v.stream_lease_s, 30, 900);
  whole("proxy_open_range_cap_mb", v.proxy_open_range_cap_mb, 0, 4096);
  whole("proxy_min_read_kb", v.proxy_min_read_kb, 0, 4096);
  whole("reservation_step_kb", v.reservation_step_kb, 64, 65_536);
  whole("detection_window_minutes", v.detection_window_minutes, 5, 1440);
  whole("detection_persistence", v.detection_persistence, 1, 24);
  whole("detection_score", v.detection_score, 1, 8);
  whole("household_devices", v.household_devices, 1, 50);
  whole("response_minutes", v.response_minutes, 5, 43_200);
  whole("reduced_streams", v.reduced_streams, 1, 20);
  if (v.detection_persistence < 2 && v.detection_score < 2) errors.detection_persistence = "Never act on one event: ask for two windows in a row or two indicators at once.";
  return errors;
}

function Status() {
  const status = useQuery({ queryKey: protectionKeys.status, queryFn: protectionApi.status, refetchInterval: 15_000 });
  const s = status.data;
  return (
    <SettingsSection id="protection-status" title="Now">
      {status.isPending ? (
        <Skeleton className="h-24" />
      ) : status.isError ? (
        <ErrorState error={status.error} title="Couldn’t load usage protection" onRetry={() => void status.refetch()} />
      ) : (
        s && (
          <div className="grid gap-4" data-testid="protection-status">
            {!s.active && <StorageNotice tone="info">Nothing is limited: there are no allowances, protective actions, rate limits or detection. Streaming works exactly as without usage protection.</StorageNotice>}
            {s.cloud_suspended && <StorageNotice tone="warning" title="Cloud playback is suspended">Cloud copies don’t play; music on this server and in its cache still does. Lift the suspension below.</StorageNotice>}
            {s.budget_suspended && <StorageNotice tone="warning" title="Suspended by the budget">The estimated cost reached the emergency level set in Cloud Usage. That’s an estimate, not your provider’s bill.</StorageNotice>}
            <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
              <Fact label="Allowances on">{s.allowances}</Fact>
              <Fact label="Actions in force">{s.actions_in_force}</Fact>
              <Fact label="Streams now">{s.active_streams}</Fact>
              <Fact label="From outside the network">{s.remote_streams}</Fact>
            </dl>
            {s.locations.length > 0 && (
              <div className="grid gap-2">
                <h3 className="text-sm font-semibold">How each location’s limits are enforced</h3>
                <ul className="grid gap-2" data-testid="location-enforcement">
                  {s.locations.map((l) => (
                    <li key={l.id} className="grid gap-0.5 rounded-lg border px-3 py-2">
                      <span className="flex flex-wrap items-center gap-2 text-sm font-medium">
                        {l.name}
                        <ToneBadge tone={l.enforcement === "strict" ? "good" : "warning"}>{ENFORCEMENT_TEXT[l.enforcement].label}</ToneBadge>
                        {l.paid_fallback && <ToneBadge tone="neutral">Paid fallback</ToneBadge>}
                      </span>
                      <span className="text-xs text-muted-foreground">{l.local ? "On this server: counted exactly." : ENFORCEMENT_TEXT[l.enforcement].description}</span>
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        )
      )}
    </SettingsSection>
  );
}

function ActionRow({ action, onExtend }: { action: ProtectiveAction; onExtend: () => void }) {
  const queryClient = useQueryClient();
  const lift = useMutation({
    mutationFn: () => protectionApi.liftAction(action.id),
    onSuccess: () => {
      toast.success(`Lifted: ${action.label.toLowerCase()}.`);
      void queryClient.invalidateQueries({ queryKey: ["storage", "protection"] });
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t lift the action.")),
  });
  return (
    <li className="flex flex-wrap items-start justify-between gap-3 py-3" data-testid="protective-action">
      <div className="grid min-w-0 gap-0.5">
        <span className="flex flex-wrap items-center gap-2 text-sm font-medium">
          {action.label}
          {action.value != null && action.action === "reduce_concurrency" && <span className="text-muted-foreground">({action.value})</span>}
          <span className="text-muted-foreground">· {action.user ? action.user.display_name || action.user.username : "Everyone"}</span>
          <ToneBadge tone="neutral">{action.source === "detector" ? "Detection" : action.source === "flow" ? "Automation" : action.source === "budget" ? "Budget" : "Administrator"}</ToneBadge>
        </span>
        <span className="text-xs text-muted-foreground">{action.reason}</span>
        <span className="text-xs text-muted-foreground">
          {action.active ? `Ends ${formatRelativeTime(action.until)} (${formatDateTime(action.until)})` : action.lifted_at ? `Lifted ${formatRelativeTime(action.lifted_at)}` : `Ended ${formatRelativeTime(action.until)}`}
        </span>
      </div>
      {action.active && (
        <div className="flex gap-2">
          <Button size="sm" variant="outline" onClick={onExtend}>
            Extend
          </Button>
          <Button size="sm" variant="outline" onClick={() => lift.mutate()} disabled={lift.isPending}>
            {lift.isPending ? "Lifting…" : "Lift"}
          </Button>
        </div>
      )}
    </li>
  );
}

function ExtendDialog({ action, onClose }: { action: ProtectiveAction; onClose: () => void }) {
  const queryClient = useQueryClient();
  const [minutes, setMinutes] = useState<number>(60);
  const extend = useMutation({
    mutationFn: () => protectionApi.extendAction(action.id, minutes),
    onSuccess: () => {
      toast.success("Extended.");
      void queryClient.invalidateQueries({ queryKey: ["storage", "protection"] });
      onClose();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t extend the action.")),
  });
  const invalid = !Number.isInteger(minutes) || minutes < 1 || minutes > 43_200;
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-sm">
        <DialogHeader>
          <DialogTitle>Extend “{action.label}”</DialogTitle>
          <DialogDescription>It now ends {formatDateTime(action.until)}.</DialogDescription>
        </DialogHeader>
        <FormField label="Add" error={invalid ? "From 1 minute to 30 days." : undefined}>
          {(c) => <NumberInput {...c} value={minutes} onValueChange={setMinutes} suffix="minutes" />}
        </FormField>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button onClick={() => extend.mutate()} disabled={invalid || extend.isPending}>
            Extend
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function TakeAction() {
  const queryClient = useQueryClient();
  const users = useQuery({ queryKey: ["users", "list", ""], queryFn: () => usersApi.list({ limit: 200 }), retry: false });
  const [userId, setUserId] = useState("");
  const [kind, setKind] = useState<ProtectiveActionKind>("restrict_account");
  const [minutes, setMinutes] = useState<number>(60);
  const [reason, setReason] = useState("");
  const account = userId === EVERYONE ? "" : userId;
  const everyone = kind === "suspend_cloud" && !account;
  const take = useMutation({
    mutationFn: () => protectionApi.takeAction({ user_id: account || null, action: kind, minutes, reason }),
    onSuccess: (a) => {
      toast.success(`${a.label} until ${formatDateTime(a.until)}.`);
      setReason("");
      void queryClient.invalidateQueries({ queryKey: ["storage", "protection"] });
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t take the action.")),
  });
  const invalid = (!account && kind !== "suspend_cloud") || !Number.isInteger(minutes) || minutes < 1 || minutes > 43_200;
  return (
    <form
      noValidate
      className="grid gap-3 rounded-xl border p-4"
      onSubmit={(e) => {
        e.preventDefault();
        if (!invalid) take.mutate();
      }}
      aria-label="Take an action"
    >
      <h3 className="text-sm font-semibold">Take an action</h3>
      <div className="grid gap-3 sm:grid-cols-2">
        <FormField label="Action" hint={PROTECTIVE_LABELS[kind].description}>
          {(c) => <SelectField {...c} value={kind} onValueChange={setKind} options={KINDS.filter((k) => k !== "notify").map((k) => ({ value: k, label: PROTECTIVE_LABELS[k].title }))} />}
        </FormField>
        <FormField label="Account" hint={kind === "suspend_cloud" ? "Leave empty to suspend cloud playback for everyone." : undefined} error={!account && kind !== "suspend_cloud" ? "Choose an account." : undefined}>
          {(c) => (
            <SelectField
              {...c}
              value={userId}
              onValueChange={setUserId}
              options={[...(kind === "suspend_cloud" ? [{ value: EVERYONE, label: "Everyone" }] : []), ...(users.data?.items ?? []).map((u) => ({ value: u.id, label: u.display_name || u.username }))]}
              placeholder="Choose…"
            />
          )}
        </FormField>
        <FormField label="For">{(c) => <NumberInput {...c} value={minutes} onValueChange={setMinutes} suffix="minutes" />}</FormField>
        <FormField label="Reason" optional>
          {(c) => <Input {...c} value={reason} onChange={(e) => setReason(e.target.value)} maxLength={1000} />}
        </FormField>
      </div>
      <div className="flex justify-end">
        <Button type="submit" disabled={invalid || take.isPending}>
          {everyone ? <CloudOff aria-hidden /> : null}
          {everyone ? "Suspend cloud playback for everyone" : "Take the action"}
        </Button>
      </div>
    </form>
  );
}

function Actions() {
  const [ended, setEnded] = useState(false);
  const actions = useQuery({ queryKey: protectionKeys.actions(ended), queryFn: () => protectionApi.actions(ended), refetchInterval: 30_000 });
  const [extending, setExtending] = useState<ProtectiveAction | null>(null);
  const items = actions.data?.items ?? [];
  return (
    <SettingsSection id="protective-actions" title="Protective actions" description="Actions on an account (or cloud playback for everyone) end by themselves; lift one early or extend it here. Every change is in the audit log.">
      <div className="flex items-center gap-2">
        <Checkbox id="show-ended" checked={ended} onCheckedChange={(v) => setEnded(v === true)} />
        <Label htmlFor="show-ended" className="text-sm font-normal">
          Show ended actions
        </Label>
      </div>
      {actions.isPending ? (
        <ListSkeleton rows={2} />
      ) : actions.isError ? (
        <ErrorState error={actions.error} title="Couldn’t load the actions" onRetry={() => void actions.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState icon={ShieldCheck} title={ended ? "No actions yet" : "No actions in force"} />
      ) : (
        <ul className="divide-y" data-testid="protective-actions">
          {items.map((a) => (
            <ActionRow key={a.id} action={a} onExtend={() => setExtending(a)} />
          ))}
        </ul>
      )}
      <TakeAction />
      {extending && <ExtendDialog action={extending} onClose={() => setExtending(null)} />}
    </SettingsSection>
  );
}

function Settings() {
  const settings = useSettingsGroup("storage_protection", validateProtection);
  const refresh = useRefresh();
  const v = settings.value;
  const set = <K extends keyof StorageProtectionSettings>(key: K, value: StorageProtectionSettings[K]) => settings.setDraft((c) => ({ ...c, [key]: value }));
  const num = (key: keyof StorageProtectionSettings, label: string, hint?: string, suffix?: string) =>
    v && (
      <FormField label={label} hint={hint} error={settings.errors[key]}>
        {(c) => <NumberInput {...c} value={v[key] as number} onValueChange={(n) => set(key, n as never)} suffix={suffix} />}
      </FormField>
    );
  return (
    <form
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        void settings.save().then((ok) => ok && refresh());
      }}
    >
      <SettingsSection
        id="protection-settings"
        title="Limits and detection"
        footer={
          v && (
            <Button type="submit" disabled={!settings.dirty || settings.saving}>
              {settings.saving ? "Saving…" : "Save changes"}
            </Button>
          )
        }
      >
        {settings.query.isPending ? (
          <Skeleton className="h-64" />
        ) : settings.query.isError ? (
          <ErrorState error={settings.query.error} title="Couldn’t load the settings" onRetry={() => void settings.query.refetch()} />
        ) : (
          v && (
            <div className="grid gap-6">
              <fieldset className="grid gap-3">
                <legend className="pb-1 text-sm font-semibold">Playback requests</legend>
                <p className="text-xs text-muted-foreground">0 means no limit. Each person’s requests are counted per minute.</p>
                <div className="grid gap-4 sm:grid-cols-3">
                  {num("stream_requests_per_minute", "Stream requests a minute", "Streams, range requests, stream details and videos.")}
                  {num("signed_urls_per_minute", "Signed links a minute", "Links made for direct streaming.")}
                  {num("stream_lease_s", "A stream counts for", "After its last request or playback report.", "seconds")}
                </div>
              </fieldset>
              <fieldset className="grid gap-3">
                <legend className="pb-1 text-sm font-semibold">Streams through Sonara</legend>
                <div className="grid gap-4 sm:grid-cols-3">
                  {num("proxy_open_range_cap_mb", "Most sent per open request", "0: no cap. Players ask for the rest as they need it.", "MB")}
                  {num("proxy_min_read_kb", "Smallest provider read", "0: off. Tiny reads (Safari’s probe) are read once and kept briefly.", "KB")}
                  {num("reservation_step_kb", "Reserve at a time", "How much an exact allowance reserves while streaming.", "KB")}
                </div>
              </fieldset>
              <fieldset className="grid gap-3">
                <legend className="pb-1 text-sm font-semibold">Unusual usage</legend>
                <div className="rounded-xl border px-4">
                  <SwitchRow
                    title="Detect unusual usage"
                    description="Looks at each account’s streaming in windows. Offline downloads and sync never count; households get higher thresholds for each device they use."
                    control={(p) => <Switch {...p} checked={v.detection_enabled} onCheckedChange={(on) => set("detection_enabled", on)} />}
                  />
                </div>
                <div className="grid gap-4 sm:grid-cols-3">
                  {num("detection_window_minutes", "Window", undefined, "minutes")}
                  {num("detection_persistence", "Flagged windows in a row", "Before anything happens.")}
                  {num("detection_score", "Indicators at once", "To flag a window.")}
                  {num("household_devices", "Devices a household may use", "Thresholds grow with each, up to this many.")}
                  {num("response_minutes", "Actions last", undefined, "minutes")}
                  {num("reduced_streams", "Streams after reducing")}
                </div>
                <div className="grid gap-4 sm:grid-cols-4" role="group" aria-label="Thresholds per window">
                  {(Object.keys(THRESHOLD_LABELS) as (keyof AbnormalUsageThresholds)[]).map((key) => (
                    <FormField key={key} label={THRESHOLD_LABELS[key].label}>
                      {(c) => <NumberInput {...c} value={v.thresholds[key]} onValueChange={(n) => set("thresholds", { ...v.thresholds, [key]: n })} suffix={THRESHOLD_LABELS[key].suffix} />}
                    </FormField>
                  ))}
                </div>
                <fieldset className="grid gap-2">
                  <legend className="text-sm font-medium">What happens</legend>
                  <div className="grid gap-2 sm:grid-cols-2">
                    {KINDS.map((k) => (
                      <div key={k} className="flex items-start gap-2">
                        <Checkbox
                          id={`response-${k}`}
                          checked={v.responses.includes(k)}
                          onCheckedChange={(on) => set("responses", on === true ? [...v.responses, k] : v.responses.filter((r) => r !== k))}
                        />
                        <Label htmlFor={`response-${k}`} className="grid gap-0.5 text-sm font-normal">
                          <span className="font-medium">{PROTECTIVE_LABELS[k].title}</span>
                          <span className="text-xs text-muted-foreground">{PROTECTIVE_LABELS[k].description}</span>
                        </Label>
                      </div>
                    ))}
                  </div>
                </fieldset>
              </fieldset>
            </div>
          )
        )}
      </SettingsSection>
    </form>
  );
}

export function ProtectionPage() {
  return (
    <div className="grid gap-5">
      <PageIntro
        title="Usage protection"
        description="Protective actions, rate limits for playback, bounds on streams through Sonara, and detection of unusual usage. Everything here is off until you turn it on."
      />
      <Status />
      <Actions />
      <Settings />
    </div>
  );
}

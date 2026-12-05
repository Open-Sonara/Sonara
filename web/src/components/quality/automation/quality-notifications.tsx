"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId } from "react";
import { toast } from "sonner";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { errorMessage } from "@/lib/api/errors";
import {
  FREQUENCY_LABELS,
  QUALITY_FREQUENCIES,
  QUALITY_SEVERITIES,
  qualityAutomationApi,
  qualityAutomationKeys,
  type QualityFrequency,
  type QualityNotificationSettings,
  type QualityNotificationsInput,
  type QualitySeverity,
  SEVERITY_LABELS,
} from "@/lib/quality/automation";

const DEFAULT = "default";

function Choice<T extends string>({ label, hint, value, defaultLabel, options, labels, disabled, onChange, testId }: {
  label: string;
  hint: string;
  value: T | null;
  defaultLabel: string;
  options: readonly T[];
  labels: Record<T, string>;
  disabled: boolean;
  onChange: (value: T | null) => void;
  testId: string;
}) {
  const id = useId();
  return (
    <div className="grid min-w-0 content-start gap-1.5">
      <Label htmlFor={id} className="text-sm font-medium">
        {label}
      </Label>
      <Select value={value ?? DEFAULT} onValueChange={(v) => onChange(v === DEFAULT ? null : (v as T))} disabled={disabled}>
        <SelectTrigger id={id} aria-describedby={`${id}-hint`} className="w-full min-w-0" data-testid={testId}>
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value={DEFAULT}>{defaultLabel}</SelectItem>
          {options.map((o) => (
            <SelectItem key={o} value={o}>
              {labels[o]}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      <p id={`${id}-hint`} className="text-[0.8rem] text-muted-foreground text-pretty">
        {hint}
      </p>
    </div>
  );
}

/**
 * Quality notifications (§52.40), for people with quality.use: how often (as they happen, or a daily or weekly digest
 * when the server offers digests) and from which severity. A digest only holds what it summarizes; everything else
 * still arrives at once.
 */
export function QualityNotificationSettingsSection() {
  const queryClient = useQueryClient();
  const settings = useQuery({ queryKey: qualityAutomationKeys.notifications, queryFn: qualityAutomationApi.notifications, retry: false });
  const save = useMutation({
    mutationFn: (body: QualityNotificationsInput) => qualityAutomationApi.updateNotifications(body),
    onSuccess: (saved) => {
      queryClient.setQueryData<QualityNotificationSettings>(qualityAutomationKeys.notifications, saved);
      toast.success("Quality notifications saved.");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save quality notifications.")),
  });
  if (settings.isPending) return <Skeleton className="h-28" />;
  if (settings.isError) return <ErrorState error={settings.error} title="Couldn’t load quality notifications" onRetry={() => void settings.refetch()} />;
  const s = settings.data;
  return (
    <div className="grid min-w-0 gap-4" data-testid="quality-notification-settings">
      {s.muted && <p className="text-sm text-muted-foreground">Quality notifications are muted above, so none are collected.</p>}
      <div className="grid gap-4 sm:grid-cols-2">
        {s.digests_available ? (
          <Choice<QualityFrequency>
            label="How often"
            hint="A digest sums up upgrades, damaged files, fallbacks and backups. Anything it doesn’t sum up, like a full backup quota, still arrives at once."
            value={s.chosen_frequency}
            defaultLabel={`Server default (${FREQUENCY_LABELS[s.default_frequency].toLowerCase()})`}
            options={QUALITY_FREQUENCIES}
            labels={FREQUENCY_LABELS}
            disabled={save.isPending}
            onChange={(frequency) => save.mutate({ frequency })}
            testId="quality-notification-frequency"
          />
        ) : (
          <p className="text-sm text-muted-foreground" data-testid="quality-digests-off">
            Quality notifications arrive as they happen: an administrator hasn’t turned on quality digests for this server.
          </p>
        )}
        <Choice<QualitySeverity>
          label="Which ones"
          hint="Below this, quality notifications aren’t sent. Damaged files and failed upgrades are errors; suspected transcodes and upgrades waiting for review are warnings."
          value={s.chosen_min_severity}
          defaultLabel={`Server default (${SEVERITY_LABELS[s.default_min_severity].toLowerCase()})`}
          options={QUALITY_SEVERITIES}
          labels={SEVERITY_LABELS}
          disabled={save.isPending}
          onChange={(min_severity) => save.mutate({ min_severity })}
          testId="quality-notification-severity"
        />
      </div>
      {s.last_digest_at && <p className="text-xs text-muted-foreground">Last digest: {new Date(s.last_digest_at).toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" })}</p>}
    </div>
  );
}

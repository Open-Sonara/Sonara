"use client";

import { useQueryClient } from "@tanstack/react-query";
import { KeyRound, Rss } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { subscriptionsApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { SubscriptionDefaults, SubscriptionSchedule } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { SCHEDULE_OPTIONS, describeCron, scheduleLabel, validateCron } from "@/lib/subscriptions/format";
import { PageIntro, SettingsSection } from "./settings-section";
import { useSettingsGroup } from "./use-settings-group";

export function validateSubscriptionDefaults(value: SubscriptionDefaults): Record<string, string> {
  if (value.default_schedule !== "custom") return {};
  const error = validateCron(value.default_cron ?? "");
  return error ? { default_cron: error } : {};
}

function ScheduleForm() {
  const settings = useSettingsGroup("subscriptions", validateSubscriptionDefaults);
  const queryClient = useQueryClient();
  const [confirming, setConfirming] = useState(false);
  const v = settings.value;
  // "Apply to all" uses what's saved, so it never applies an unsaved draft.
  const saved = settings.query.data;
  return (
    <form
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        void settings.save().then((ok) => {
          if (ok) void queryClient.invalidateQueries({ queryKey: ["subscriptions", "defaults"] });
        });
      }}
    >
      <SettingsSection
        title="Schedule"
        description="How often subscriptions check their playlist, channel or feed for changes. New subscriptions start with this; each one can still be changed on its own."
        footer={
          v && (
            <>
              {settings.dirty && (
                <Button type="button" variant="ghost" onClick={settings.reset}>
                  Discard changes
                </Button>
              )}
              <Button type="submit" disabled={!settings.dirty || settings.saving}>
                {settings.saving ? "Saving…" : "Save changes"}
              </Button>
            </>
          )
        }
      >
        {settings.query.isPending ? (
          <Skeleton className="h-32" />
        ) : settings.query.isError ? (
          <ErrorState error={settings.query.error} title="Couldn’t load subscription settings" onRetry={() => void settings.query.refetch()} />
        ) : (
          v && (
            <div className="grid gap-4" data-testid="subscription-settings">
              <FormField label="Check subscriptions" error={settings.errors.default_schedule}>
                {(control) => (
                  <SelectField
                    {...control}
                    className="max-w-xs"
                    value={v.default_schedule}
                    onValueChange={(schedule: SubscriptionSchedule) =>
                      settings.setDraft((c) => ({ ...c, default_schedule: schedule, default_cron: schedule === "custom" ? (c.default_cron ?? "0 */6 * * *") : null }))
                    }
                    options={SCHEDULE_OPTIONS}
                  />
                )}
              </FormField>
              {v.default_schedule === "custom" && (
                <FormField
                  label="Cron expression"
                  error={settings.errors.default_cron}
                  hint={!validateCron(v.default_cron ?? "") ? describeCron(v.default_cron ?? "") : "Five fields: minute hour day-of-month month day-of-week, in the server’s time zone."}
                >
                  {(control) => (
                    <Input
                      {...control}
                      className="max-w-xs font-mono"
                      value={v.default_cron ?? ""}
                      onChange={(e) => settings.setDraft((c) => ({ ...c, default_cron: e.target.value }))}
                      spellCheck={false}
                      autoComplete="off"
                    />
                  )}
                </FormField>
              )}
              {saved && (
                <div className="flex flex-wrap items-center gap-3 rounded-xl border bg-background/40 p-3">
                  <p className="min-w-0 flex-1 basis-60 text-sm text-pretty">
                    Give every existing subscription, everyone’s, the saved schedule (<span className="font-medium">{scheduleLabel(saved.default_schedule, saved.default_cron)}</span>).
                  </p>
                  <Button type="button" variant="outline" onClick={() => setConfirming(true)} disabled={settings.dirty} title={settings.dirty ? "Save your changes first" : undefined}>
                    Apply to all subscriptions
                  </Button>
                </div>
              )}
            </div>
          )
        )}
      </SettingsSection>
      {saved && (
        <ConfirmDialog
          open={confirming}
          onOpenChange={setConfirming}
          title="Apply this schedule to every subscription?"
          description={`Every subscription on this server will be checked: ${scheduleLabel(saved.default_schedule, saved.default_cron).toLowerCase()}. Each one can still be changed on its own afterwards.`}
          confirmLabel="Apply to all"
          onConfirm={async () => {
            try {
              const { updated } = await subscriptionsApi.applySchedule({ schedule: saved.default_schedule, cron: saved.default_cron });
              toast.success(updated ? `Updated ${updated.toLocaleString()} subscription${updated === 1 ? "" : "s"}.` : "Every subscription already uses this schedule.");
              void queryClient.invalidateQueries({ queryKey: queryKeys.subscriptions });
            } catch (error) {
              toast.error(errorMessage(error, "Couldn’t apply the schedule."));
            }
          }}
        />
      )}
    </form>
  );
}

export function SubscriptionSettingsPage() {
  const user = useCurrentUser();
  if (!hasPermission(user, "system.manage")) {
    return <EmptyState icon={KeyRound} title="You don’t have access to this page" description="Subscription settings are for people who manage the server." />;
  }
  return (
    <div className="grid min-w-0 gap-6">
      <PageIntro
        title="Subscriptions"
        description="Subscriptions follow playlists, channels and feeds and keep a Sonara playlist in step with them."
        actions={
          <Button asChild variant="outline" size="sm">
            <Link href="/imports?tab=subscriptions">
              <Rss aria-hidden /> Open subscriptions
            </Link>
          </Button>
        }
      />
      <ScheduleForm />
    </div>
  );
}

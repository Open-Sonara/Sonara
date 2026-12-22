"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { SwitchRow } from "@/components/ui/form-field";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { toast } from "sonner";
import { notificationsApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { NotificationSettings } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { QualityNotificationSettingsSection } from "@/components/quality/automation/quality-notifications";
import { VisualizerNotificationsNote } from "@/components/visualizer/displays/notifications-note";
import { PageIntro, SettingsSection } from "./settings-section";
import { WebhookServerSettings, WebhooksSection } from "./webhooks";

/** One switch per notification category the user can receive; account and security notices are always on. */
export function NotificationSettingsPage() {
  const queryClient = useQueryClient();
  const user = useCurrentUser();
  const settings = useQuery({ queryKey: queryKeys.notificationSettings, queryFn: notificationsApi.settings });
  const save = useMutation({
    mutationFn: (muted: string[]) => notificationsApi.saveSettings(muted),
    onMutate: async (muted) => {
      await queryClient.cancelQueries({ queryKey: queryKeys.notificationSettings });
      const previous = queryClient.getQueryData<NotificationSettings>(queryKeys.notificationSettings);
      if (previous) {
        queryClient.setQueryData<NotificationSettings>(queryKeys.notificationSettings, {
          categories: previous.categories.map((c) => ({ ...c, muted: c.mutable && muted.includes(c.key) })),
        });
      }
      return { previous };
    },
    onSuccess: (saved) => queryClient.setQueryData(queryKeys.notificationSettings, saved),
    onError: (error, _muted, ctx) => {
      if (ctx?.previous) queryClient.setQueryData(queryKeys.notificationSettings, ctx.previous);
      toast.error(errorMessage(error, "Couldn’t save notification settings."));
    },
  });
  const toggle = (key: string, on: boolean) => {
    const current = settings.data?.categories ?? [];
    const muted = current.filter((c) => c.mutable && (c.key === key ? !on : c.muted)).map((c) => c.key);
    save.mutate(muted);
  };
  return (
    <div className="grid min-w-0 gap-6">
      <PageIntro title="Notifications" description="Choose what shows up in your notification center. Muted categories aren’t collected at all." />
      <SettingsSection title="Categories" description="You only see categories your role can receive.">
        {settings.isPending ? (
          <Skeleton className="h-40" />
        ) : settings.isError ? (
          <ErrorState error={settings.error} title="Couldn’t load notification settings" onRetry={() => void settings.refetch()} />
        ) : (
          <div className="grid divide-y" data-testid="notification-categories">
            {settings.data.categories.map((c) => (
              <SwitchRow
                key={c.key}
                title={c.label}
                description={c.mutable ? c.description : `${c.description} Always on, so you always hear about changes to your account’s security.`}
                control={(p) => (
                  <Switch {...p} checked={!c.muted} disabled={!c.mutable || save.isPending} onCheckedChange={(on) => toggle(c.key, on)} aria-label={`${c.label} notifications`} />
                )}
              />
            ))}
          </div>
        )}
      </SettingsSection>
      <VisualizerNotificationsNote />
      {settings.data?.categories.some((c) => c.key === "quality") && hasPermission(user, "quality.use") && (
        <SettingsSection title="Quality" description="How often Sonara Quality tells you about damaged files, upgrades, fallbacks and backups, and which of those it tells you about.">
          <QualityNotificationSettingsSection />
        </SettingsSection>
      )}
      {settings.data && <WebhooksSection categories={settings.data.categories} />}
      {hasPermission(user, "system.manage") && <WebhookServerSettings />}
    </div>
  );
}

"use client";

/**
 * Sonara Watch (Phase 37), WN: which Watch events notify the person (release announced, date changed, delayed, cancelled, release day, available, reminders, discoveries, collaborations, music videos, playlist changes, monitoring problems), reminder offsets, quiet hours, the digest, and private calendar feeds (create, copy the link once, revoke). Owned by WN.
 * People who may change the server's Watch settings also get its digest, reminder-day and calendar-feed keys here.
 */
import { CalendarFeeds } from "@/components/watch/notify/calendar-feeds";
import { NotificationSettings, ServerNotifySettings } from "@/components/watch/notify/notification-settings";
import type { WatchSettingsPart, WatchSettingsPartProps } from "./types";

function NotificationsPart({ canManageServer }: WatchSettingsPartProps) {
  return (
    <div className="grid gap-6" data-testid="watch-settings-notifications">
      <NotificationSettings />
      <section aria-labelledby="watch-settings-feeds" className="grid gap-2">
        <h3 id="watch-settings-feeds" className="text-sm font-semibold">
          Calendar feeds
        </h3>
        <CalendarFeeds />
      </section>
      {canManageServer && (
        <section aria-labelledby="watch-settings-server-notify" className="grid gap-2">
          <h3 id="watch-settings-server-notify" className="text-sm font-semibold">
            For everyone on this server
          </h3>
          <ServerNotifySettings />
        </section>
      )}
    </div>
  );
}

export const Notifications: WatchSettingsPart = { available: true, heading: "Notifications and reminders", Component: NotificationsPart };

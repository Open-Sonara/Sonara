"use client";

/**
 * Sonara Watch (Phase 37), WN: `/watch/notifications`: your reminders, how Watch notifications reach you (summaries,
 * kinds, reminder days, quiet hours) and your private calendar feeds.
 */
import { NotifyIntro } from "./common";
import { CalendarFeeds } from "./calendar-feeds";
import { NotificationSettings } from "./notification-settings";
import { YourReminders } from "./reminders-list";

export function WatchNotificationsPage() {
  return (
    <div className="grid min-w-0 gap-8" data-testid="watch-notifications-page">
      <section aria-label="Your reminders" className="grid gap-3">
        <NotifyIntro title="Your reminders" description="Reminders are due in your time zone. A release known only to the month or year gets its reminders once the day is announced; if its date changes, they follow it." />
        <YourReminders />
      </section>
      <section aria-label="Notifications" className="grid gap-3">
        <NotifyIntro title="Notifications" description="Each piece of Watch news reaches you once, however many catalogs or workflows report it." />
        <NotificationSettings />
      </section>
      <section aria-label="Calendar feeds" className="grid gap-3">
        <NotifyIntro title="Calendar feeds" description="Your release calendar in another calendar app, through a private address." />
        <CalendarFeeds />
      </section>
    </div>
  );
}

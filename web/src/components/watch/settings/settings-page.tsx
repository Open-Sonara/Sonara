"use client";

/**
 * Sonara Watch (Phase 37): `/watch/settings` (§53.32). WX owns the composition (order, headings, empty state); each
 * section is its builder's file. A section that isn't available yet is left out entirely; with none available the
 * page says so plainly: no placeholders. Below the sections, how Watch notifications reach people (§53.35): in the app
 * and through webhooks today; email and push only through a notification module; desktop notifications not yet.
 */
import { Settings2 } from "lucide-react";
import Link from "next/link";
import { EmptyState } from "@/components/ui/states";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { Automation } from "./automation";
import { Discovery } from "./discovery";
import { Engine } from "./engine";
import { Media } from "./media";
import { Notifications } from "./notifications";
import { Preferences } from "./preferences";
import { Server } from "./server";
import { Sources } from "./sources";
import type { WatchSettingsPart } from "./types";

/** The sections in the page's order. */
export const WATCH_SETTINGS_PARTS: readonly WatchSettingsPart[] = [Preferences, Engine, Notifications, Discovery, Sources, Media, Automation, Server];

export function availableSettingsParts(canManageServer: boolean, parts: readonly WatchSettingsPart[] = WATCH_SETTINGS_PARTS): WatchSettingsPart[] {
  return parts.filter((p) => p.available && (!p.serverOnly || canManageServer));
}

export function WatchSettingsPage() {
  const user = useCurrentUser();
  // The `watch` settings group is editable with acquisition.manage (the API also lets system.manage through).
  const canManageServer = hasPermission(user, "acquisition.manage") || hasPermission(user, "system.manage");
  const parts = availableSettingsParts(canManageServer);
  if (parts.length === 0) {
    return (
      <EmptyState
        icon={Settings2}
        title="Watch settings aren’t available yet"
        description="Preferences for monitoring, reminders, Release Radar and discoveries come with Sonara Watch (Phase 37). They appear here as they become available on this server."
        className="mt-2"
      />
    );
  }
  return (
    <div className="grid gap-6" data-testid="watch-settings">
      {parts.map(({ heading, Component }) => (
        <section key={heading} aria-label={heading} className="grid gap-3">
          <h2 className="text-base font-semibold">{heading}</h2>
          <Component canManageServer={canManageServer} />
        </section>
      ))}
      <DeliveryChannels />
    </div>
  );
}

/** Where Watch notifications can go, said plainly (decisions: no email or push of its own, desktop not yet). */
export function DeliveryChannels() {
  return (
    <section aria-label="How notifications reach you" className="grid gap-2" data-testid="watch-delivery-channels">
      <h2 className="text-base font-semibold">How notifications reach you</h2>
      <ul className="grid max-w-2xl gap-1.5 text-sm text-muted-foreground">
        <li>
          <span className="font-medium text-foreground">In Sonara:</span> every Watch notification appears in your{" "}
          <Link href="/notifications" className="underline underline-offset-4">
            notifications
          </Link>
          .
        </li>
        <li>
          <span className="font-medium text-foreground">Webhooks:</span> Watch notifications go to the webhooks you set up in your{" "}
          <Link href="/settings/notifications" className="underline underline-offset-4">
            notification settings
          </Link>
          .
        </li>
        <li>
          <span className="font-medium text-foreground">Email and push:</span> available through a notification module; Sonara doesn’t send email or push notifications by itself.
        </li>
        <li>
          <span className="font-medium text-foreground">Desktop notifications:</span> not available yet; they come with an update of Sonara Desktop.
        </li>
      </ul>
    </section>
  );
}

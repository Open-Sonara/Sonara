"use client";

/**
 * Sonara Watch (Phase 37): `/watch/settings` (§53.32). WX owns the composition (order, headings, empty state); each
 * section is its builder's file. A section that isn't available yet is left out entirely; with none available the
 * page says so plainly: no placeholders.
 */
import { Settings2 } from "lucide-react";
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
    </div>
  );
}

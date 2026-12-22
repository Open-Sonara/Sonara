"use client";

/**
 * Sonara Visualizer (Phase 44), U5: on Settings → Notifications, what the visualizer tells and doesn't tell: nothing when
 * a screen, an overlay or a program starts following your music (they're listed where they can be ended), and, for
 * administrators, a light that stopped working. Shown only while the Visualizer is on for the person.
 */
import Link from "next/link";
import { SettingsSection } from "@/components/settings/settings-section";
import { hasPermission } from "@/lib/auth/permissions";
import { DISPLAYS_PAGE } from "@/lib/viz-app/displays/words";
import { canOpenVizPage, vizBuilt } from "@/lib/viz-app/nav";
import { useSessionFacts } from "@/lib/viz-app/on-for-me";

export function VisualizerNotificationsNote() {
  const { user, visualizer } = useSessionFacts();
  if (!visualizer || !user) return null;
  const displays = canOpenVizPage(user, "displays");
  const lights = vizBuilt("lights") && hasPermission(user, "system.manage");
  if (!displays && !lights) return null;
  return (
    <SettingsSection id="visualizer" title="Visualizer">
      {displays && (
        <p className="text-sm text-pretty text-muted-foreground">
          No notification comes when a screen, an overlay in a stream or a program with a key starts following your music. They’re listed under{" "}
          <Link href={DISPLAYS_PAGE} className="font-medium text-foreground underline underline-offset-4">
            Displays and overlays
          </Link>{" "}
          and in the list of devices to play on, and you can end them there.
        </p>
      )}
      {lights && <p className="text-sm text-pretty text-muted-foreground">When a light that follows the music keeps failing, it’s paused and administrators are told under System.</p>}
    </SettingsSection>
  );
}

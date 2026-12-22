"use client";

/**
 * Sonara Visualizer (Phase 44), U5: on Settings → Privacy, what can be seen of your music from outside through the
 * visualizer (other screens, overlays in streams, programs with a key, what is counted), as it is now, with the way to the
 * switches. Shown only while the Visualizer is on for the person; nothing of the engine.
 */
import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { SettingsSection } from "@/components/settings/settings-section";
import { displaysApi, displaysKeys } from "@/lib/viz-app/displays/api";
import { DISPLAYS_PAGE } from "@/lib/viz-app/displays/words";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { canOpenVizPage, vizBuilt, VIZ_SETTINGS } from "@/lib/viz-app/nav";
import { useVisualizerOnForMe } from "@/lib/viz-app/on-for-me";
import { useVizCapabilities, useVizSettings } from "@/lib/viz-app/use-visualizer";

export function VisualizerPrivacySummary() {
  const user = useCurrentUser();
  const on = useVisualizerOnForMe();
  const settings = useVizSettings(on);
  const capabilities = useVizCapabilities(on);
  const privacy = settings.data?.settings.privacy;
  const caps = capabilities.data;
  const overlays = useQuery({ queryKey: displaysKeys.overlays, queryFn: displaysApi.overlays, enabled: on && vizBuilt("displays") && privacy?.overlays === true, staleTime: 60_000, retry: false });
  if (!on || !privacy || !caps) return null;
  const lines: { key: string; text: string }[] = [];
  if (vizBuilt("displays")) {
    lines.push({
      key: "displays",
      text: !caps.displays ? "Other screens can’t follow players on this server." : privacy.displays ? "Screens where you’re signed in may show the picture and what you play." : "No other screen may follow your player.",
    });
    const count = overlays.data?.items.length ?? 0;
    lines.push({
      key: "overlays",
      text: !caps.overlays
        ? "This server doesn’t allow overlays for streaming software."
        : !privacy.overlays
          ? "Overlays for streaming software show nothing."
          : count > 0
            ? `${count === 1 ? "One overlay address shows" : `${count} overlay addresses show`} what you chose of your music to everybody who watches the stream; nothing during a private session.`
            : "You have no overlay for streaming software.",
    });
  }
  lines.push({
    key: "programs",
    text: !caps.external_streams
      ? "Programs with an API key can’t follow the visualizer on this server."
      : `Programs you gave an API key that reads the visualizer get the levels, bands and beats${privacy.waveform_to_apps ? ", and the waveform" : ""}, never the music itself.`,
  });
  lines.push({
    key: "usage",
    text: caps.usage && privacy.usage ? "Which presets you use, and for how long, is counted for you only." : "Which presets you use isn’t counted.",
  });
  return (
    <SettingsSection id="visualizer" title="Visualizer" description="What others can see of your music through the visualizer.">
      <ul className="grid list-disc gap-1.5 pl-5 text-sm text-pretty" data-testid="privacy-visualizer">
        {lines.map((l) => (
          <li key={l.key}>{l.text}</li>
        ))}
      </ul>
      <p className="flex flex-wrap gap-x-4 gap-y-1 text-sm">
        {canOpenVizPage(user, "displays", caps) && (
          <Link href={`${DISPLAYS_PAGE}#who`} className="underline underline-offset-4">
            Displays and overlays
          </Link>
        )}
        <Link href={`${VIZ_SETTINGS}#viz-privacy`} className="underline underline-offset-4">
          The visualizer’s privacy settings
        </Link>
      </p>
    </SettingsSection>
  );
}

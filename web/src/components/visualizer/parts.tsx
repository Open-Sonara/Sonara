"use client";

/**
 * Sonara Visualizer (Phase 44): what its pages say when there is nothing to show: off for the server, off for the person, not
 * for this account.
 */
import { Lock, PowerOff } from "lucide-react";
import Link from "next/link";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/states";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { VIZ_SERVER_SETTINGS } from "@/lib/viz-app/nav";
import { useSaveVizSettings } from "@/lib/viz-app/use-visualizer";

/** The Visualizer is off: for everyone (an administrator can change that), or because the person turned it off. */
export function VisualizerOff({ by }: { by: "server" | "person" }) {
  const save = useSaveVizSettings();
  const manager = hasPermission(useCurrentUser(), "system.manage");
  if (by === "person")
    return (
      <EmptyState
        icon={PowerOff}
        title="You turned the visualizer off"
        description="Your presets and settings are still there."
        action={
          <Button
            onClick={() => save.mutate({ enabled: true }, { onError: (error) => toast.error(errorMessage(error, "Couldn’t turn it on.")) })}
            disabled={save.isPending}
            data-testid="viz-turn-on"
          >
            {save.isPending ? "Turning on…" : "Turn the visualizer on"}
          </Button>
        }
      />
    );
  return (
    <EmptyState
      icon={PowerOff}
      title="The visualizer is turned off on this server"
      description={manager ? "You can turn it on for everyone in the server’s settings. Presets and settings are kept." : "An administrator can turn it on again. Your presets and settings are kept."}
      action={
        manager && (
          <Button asChild variant="outline">
            <Link href={VIZ_SERVER_SETTINGS}>Open the server’s settings</Link>
          </Button>
        )
      }
    />
  );
}

/** Instead of the center for people without `library.stream`, or of a page they may not open. */
export function VisualizerAccessNeeded({ page = false, lights = false }: { page?: boolean; lights?: boolean }) {
  if (lights) return <EmptyState icon={Lock} title="No light is open to you" description="An administrator adds the lights of this server and says who may use them." />;
  return (
    <EmptyState
      icon={Lock}
      title={page ? "This page isn’t available for your account" : "The visualizer isn’t available for your account"}
      description={page ? "It is for people who may make visualizer presets. An administrator can change what your account may do." : "It follows the music you play, and your account can’t play music. An administrator can change that."}
    />
  );
}

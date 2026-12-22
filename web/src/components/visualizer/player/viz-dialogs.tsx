"use client";

/**
 * Sonara Visualizer (Phase 44): the question before a preset with strong flashing shows on a device where nobody allowed it
 * yet (decisions §0.5). A yes is this device's: such presets may then show here, until it's taken back in the settings.
 */
import { toast } from "sonner";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { errorMessage } from "@/lib/api/errors";
import { loadVizSession, useVizPlayer } from "@/lib/viz-app/player";
import { useVizDevice } from "./use-viz";

export const STRONG_WARNING =
  "Strong flashing can be uncomfortable, and for people with photosensitive epilepsy it can cause seizures. Sonara’s flash limiter still keeps large flashes under three a second unless you switch it off in the accessibility settings.";

export function VizConsentDialog() {
  const consent = useVizPlayer((s) => s.consent);
  const device = useVizDevice();
  if (!consent) return null;
  return (
    <ConfirmDialog
      open
      onOpenChange={(open) => !open && useVizPlayer.setState({ consent: null })}
      title={`${consent.name} has strong flashing`}
      description={
        <>
          {STRONG_WARNING} Allow presets like this on this device? You can take it back in the visualizer’s settings.
        </>
      }
      confirmLabel="Allow and show it"
      onConfirm={async () => {
        try {
          await device.save.mutateAsync({ ...device.settings, strong_allowed: true });
        } catch (error) {
          toast.error(errorMessage(error, "Couldn’t save that."));
          throw error;
        }
        const { vizSession } = await loadVizSession();
        useVizPlayer.setState({ consent: null });
        await vizSession().choose(consent.ref, { cause: "person", deliberate: true, consented: true });
      }}
    />
  );
}

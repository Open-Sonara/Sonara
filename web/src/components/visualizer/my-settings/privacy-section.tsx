"use client";

/**
 * Sonara Visualizer (Phase 44): privacy, and the presets you used when you let Sonara count them (`GET/DELETE
 * /visualizer/usage`). Switching counting off deletes the numbers: it asks first.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { SwitchRow } from "@/components/ui/form-field";
import { Switch } from "@/components/ui/switch";
import { SettingsSection } from "@/components/settings/settings-section";
import { errorMessage } from "@/lib/api/errors";
import { retryViz } from "@/lib/viz-app/api";
import { vizKeys } from "@/lib/viz-app/keys";
import { vizBuilt } from "@/lib/viz-app/nav";
import { playerApi } from "@/lib/viz-app/player-api";
import type { VizSettings } from "@/lib/viz-app/types";
import { useVizCapabilities } from "@/lib/viz-app/use-visualizer";
import { PresetPicture } from "../preset-picture";
import { useSaveSettings } from "./setting-parts";

const minutes = (seconds: number) => (seconds < 60 ? "under a minute" : `${Math.round(seconds / 60).toLocaleString()} min`);

function Usage() {
  const queryClient = useQueryClient();
  const usage = useQuery({ queryKey: [...vizKeys.usage, 30], queryFn: () => playerApi.usage(30), staleTime: 60_000, retry: retryViz });
  const forget = useMutation({
    mutationFn: (recent: boolean) => playerApi.forgetUsage(recent),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: vizKeys.usage });
      void queryClient.invalidateQueries({ queryKey: vizKeys.presets });
      toast.success("Deleted.");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t delete them.")),
  });
  const [asking, setAsking] = useState(false);
  if (usage.isPending) return <p className="text-sm text-muted-foreground">Loading…</p>;
  if (!usage.data) return <p className="text-sm text-muted-foreground">The numbers couldn’t be loaded.</p>;
  const { presets, days } = usage.data;
  const total = days.reduce((sum, d) => sum + d.seconds, 0);
  return (
    <div className="grid gap-3" data-testid="viz-usage">
      <p className="text-sm font-medium">The last 30 days</p>
      {presets.length === 0 ? (
        <p className="text-sm text-muted-foreground">Nothing yet. Presets you watch are counted from now on.</p>
      ) : (
        <>
          <p className="text-sm text-muted-foreground">
            {minutes(total)} of pictures on {days.filter((d) => d.seconds > 0 || d.starts > 0).length} {days.length === 1 ? "day" : "days"}.
          </p>
          <ul className="grid gap-1">
            {presets.slice(0, 10).map((p) => (
              <li key={p.ref} className="flex items-center gap-3 rounded-lg px-1 py-1 text-sm">
                <PresetPicture url={p.preview_url} className="w-14 rounded-md" />
                <span className="min-w-0 flex-1 truncate">{p.name ?? "A preset that is gone"}</span>
                <span className="shrink-0 tabular-nums text-muted-foreground">
                  {p.starts.toLocaleString()} {p.starts === 1 ? "start" : "starts"} · {minutes(p.seconds)}
                </span>
              </li>
            ))}
          </ul>
        </>
      )}
      <div className="flex flex-wrap gap-2">
        <Button variant="outline" size="sm" onClick={() => setAsking(true)} disabled={forget.isPending}>
          Delete the numbers
        </Button>
      </div>
      <ConfirmDialog
        open={asking}
        onOpenChange={setAsking}
        title="Delete what was counted?"
        description="Every number of starts and minutes goes. Counting goes on from now; which presets you used last stays for “Recent”."
        confirmLabel="Delete"
        destructive
        onConfirm={() => forget.mutateAsync(false)}
      />
    </div>
  );
}

export function PrivacySection({ settings }: { settings: VizSettings }) {
  const { apply } = useSaveSettings();
  const capabilities = useVizCapabilities();
  const [stopping, setStopping] = useState(false);
  const { privacy } = settings;
  const counting = capabilities.data?.usage !== false;
  return (
    <SettingsSection id="viz-privacy" title="Privacy" description="What leaves this player, and what Sonara keeps about the presets you use.">
      <div className="grid gap-5">
        {vizBuilt("displays") && (
          <>
            <SwitchRow
              className="py-0"
              title="Other screens may follow my player"
              description="Displays you connect show the picture and what plays. Off: they disconnect at once."
              control={(c) => <Switch {...c} checked={privacy.displays} onCheckedChange={(displays) => apply({ privacy: { displays } })} />}
            />
            <SwitchRow
              className="py-0"
              title="Overlays for streaming software"
              description="Pages for OBS and similar programs. Off: they stop at once."
              control={(c) => <Switch {...c} checked={privacy.overlays} onCheckedChange={(overlays) => apply({ privacy: { overlays } })} />}
            />
          </>
        )}
        <SwitchRow
          className="py-0"
          title="Programs with an API key get the sound’s waveform"
          description="Off: they get the levels, beats and colors only."
          control={(c) => <Switch {...c} checked={privacy.waveform_to_apps} onCheckedChange={(waveform_to_apps) => apply({ privacy: { waveform_to_apps } })} />}
        />
        {counting ? (
          <SwitchRow
            className="py-0"
            title="Count which presets I use"
            description="How often and how long, for you only. Nothing is counted in a private session. Off deletes the numbers."
            control={(c) => (
              <Switch
                {...c}
                checked={privacy.usage}
                onCheckedChange={(usage) => (usage ? apply({ privacy: { usage: true } }) : setStopping(true))}
                data-testid="viz-usage-switch"
              />
            )}
          />
        ) : (
          <p className="text-sm text-muted-foreground">This server doesn’t count which presets people use.</p>
        )}
        {privacy.usage && counting && <Usage />}
      </div>
      <ConfirmDialog
        open={stopping}
        onOpenChange={setStopping}
        title="Stop counting and delete the numbers?"
        description="What was counted about the presets you used is deleted. Which presets you used last stays for “Recent”."
        confirmLabel="Stop and delete"
        destructive
        onConfirm={() => apply({ privacy: { usage: false } })}
      />
    </SettingsSection>
  );
}

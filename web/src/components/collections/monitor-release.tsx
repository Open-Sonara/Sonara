"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Radar } from "lucide-react";
import Link from "next/link";
import { useId, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { collectionKeys } from "@/lib/collections/api";
import { canUseCollections } from "@/lib/collections/labels";
import { type AlbumMonitoring, MODE_DESCRIPTIONS, monitoringApi, monitoringKeys, profilesApi, RELEASE_MODES, type ReleaseMonitorInput, settingNote, usageText } from "@/lib/collections/monitoring";
import type { AcquisitionMode, MonitoringMode } from "@/lib/collections/types";
import { MONITORING_OFF } from "./monitor-artist";
import { AcquisitionSelect, ModeSelect, ProfileSelect } from "./monitoring-fields";

export const RELEASE_STOP_PROMISE = "Sonara stops checking this release for new editions and archives its collection. Your music, playlists and favorites stay.";

/** The album page's "Monitor release" control (a monitored release group with your preferred edition). */
export function MonitorReleaseButton({ albumId, title }: { albumId: string; title: string }) {
  const user = useCurrentUser();
  const allowed = canUseCollections(user);
  const hintId = useId();
  const [open, setOpen] = useState(false);
  const query = useQuery({ queryKey: monitoringKeys.album(albumId), queryFn: () => monitoringApi.album(albumId), enabled: allowed, retry: false });
  if (!allowed || !query.data) return null;
  const m = query.data;
  const off = !m.server.monitoring_enabled;
  return (
    <>
      <Button
        variant="outline"
        className={off && !m.monitored ? "h-11 rounded-full px-4 text-muted-foreground" : "h-11 rounded-full px-4"}
        aria-haspopup="dialog"
        aria-describedby={off && !m.monitored ? hintId : undefined}
        onClick={() => setOpen(true)}
        data-testid="monitor-release"
      >
        <Radar aria-hidden /> {m.monitored ? "Monitoring release" : "Monitor release"}
      </Button>
      {off && !m.monitored && (
        <span id={hintId} className="sr-only">
          {MONITORING_OFF}
        </span>
      )}
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-lg" data-testid="monitor-release-dialog">
          {open && <MonitorReleaseForm monitoring={m} title={title} onDone={() => setOpen(false)} />}
        </DialogContent>
      </Dialog>
    </>
  );
}

export function MonitorReleaseForm({ monitoring: m, title, onDone }: { monitoring: AlbumMonitoring; title: string; onDone: () => void }) {
  const queryClient = useQueryClient();
  const initialMode: MonitoringMode = m.mode && m.mode !== "disabled" ? m.mode : "selected";
  const [mode, setMode] = useState<MonitoringMode>(initialMode);
  const [acquisition, setAcquisition] = useState<AcquisitionMode | null>(m.monitored ? (m.acquisition_mode ?? null) : null);
  const [profileId, setProfileId] = useState<string | null>(m.profile_id ?? null);
  const [profileTouched, setProfileTouched] = useState(false);
  const [stopping, setStopping] = useState(false);
  const profiles = useQuery({ queryKey: monitoringKeys.profiles, queryFn: profilesApi.list, retry: false });
  const off = !m.server.monitoring_enabled;
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: monitoringKeys.album(m.album_id) });
    void queryClient.invalidateQueries({ queryKey: collectionKeys.all });
  };
  const save = useMutation({
    mutationFn: () => {
      const body: ReleaseMonitorInput = { mode };
      if (acquisition) body.acquisition_mode = acquisition;
      if (profileTouched) body.profile_id = profileId;
      return monitoringApi.monitorAlbum(m.album_id, body);
    },
    onSuccess: () => {
      refresh();
      toast.success(m.monitored ? `Monitoring of ${title} saved.` : `Monitoring ${title}.`);
      onDone();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save the monitoring.")),
  });
  const stop = useMutation({
    mutationFn: () => monitoringApi.unmonitorAlbum(m.album_id),
    onSuccess: () => {
      refresh();
      toast.success(`Stopped monitoring ${title}. Your music stays.`);
      onDone();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t stop monitoring.")),
  });

  return (
    <div className="grid gap-5">
      <DialogHeader>
        <DialogTitle>{m.monitored ? `Monitoring ${title}` : `Monitor ${title}`}</DialogTitle>
        <DialogDescription>Sonara watches this release for new editions and lists the recordings of your preferred edition that are missing. It never removes music.</DialogDescription>
      </DialogHeader>
      {off && (
        <p role="status" className="rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-sm" data-testid="monitoring-off">
          {MONITORING_OFF}
        </p>
      )}
      {!off && (
        <fieldset disabled={save.isPending} className="grid min-w-0 gap-4">
          <legend className="sr-only">Monitoring settings</legend>
          <ModeSelect value={mode} onChange={(v) => v && setMode(v)} modes={RELEASE_MODES} hint={MODE_DESCRIPTIONS[mode]} testId="monitor-release-mode" />
          <AcquisitionSelect value={acquisition} onChange={setAcquisition} inheritLabel="Inherited" hint={acquisition ? "Set for this release when you save." : settingNote(m.settings.acquisition_mode)} />
          <ProfileSelect
            value={profileId}
            onChange={(v) => {
              setProfileId(v);
              setProfileTouched(true);
            }}
            profiles={profiles.data?.items ?? []}
          />
        </fieldset>
      )}
      <p className="text-sm text-muted-foreground">
        {m.kind === "release" && "No release group is known for this album yet, so Sonara monitors the album itself. "}
        {usageText(m.server.monitored_releases, m.server.max_monitored_releases_per_user, "monitored releases")}
      </p>
      <DialogFooter className="flex-wrap gap-2 sm:justify-between">
        <div className="flex flex-wrap gap-2">
          {m.monitored && (
            <Button type="button" variant="outline" onClick={() => setStopping(true)} data-testid="monitor-release-stop">
              Stop monitoring
            </Button>
          )}
          {m.collection_id && (
            <Button type="button" variant="ghost" asChild>
              <Link href={`/collections/${m.collection_id}`}>Open collection</Link>
            </Button>
          )}
        </div>
        <div className="flex flex-wrap gap-2">
          <Button type="button" variant="outline" onClick={onDone}>
            {off ? "Close" : "Cancel"}
          </Button>
          {!off && (
            <Button type="button" onClick={() => save.mutate()} disabled={save.isPending} data-testid="monitor-release-save">
              {save.isPending ? "Saving…" : m.monitored ? "Save" : "Monitor release"}
            </Button>
          )}
        </div>
      </DialogFooter>
      <ConfirmDialog open={stopping} onOpenChange={setStopping} title={`Stop monitoring ${title}?`} description={RELEASE_STOP_PROMISE} confirmLabel="Stop monitoring" onConfirm={() => stop.mutateAsync()} />
    </div>
  );
}

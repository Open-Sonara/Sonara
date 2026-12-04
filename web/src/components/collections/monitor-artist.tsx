"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Radar, RefreshCw } from "lucide-react";
import Link from "next/link";
import { useId, useState } from "react";
import { toast } from "sonner";
import { FOLLOWING_KEY } from "@/components/discovery/follow-button";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SwitchRow } from "@/components/ui/form-field";
import { Switch } from "@/components/ui/switch";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { collectionKeys } from "@/lib/collections/api";
import { canUseCollections } from "@/lib/collections/labels";
import {
  ARTIST_MODES,
  type ArtistMonitoring,
  matchesPreset,
  MODE_DESCRIPTIONS,
  MODE_LABELS,
  MODE_PRESETS,
  type MonitorInput,
  monitoringApi,
  monitoringKeys,
  profilesApi,
  settingNote,
  usageText,
} from "@/lib/collections/monitoring";
import type { AcquisitionMode, MonitoringMode } from "@/lib/collections/types";
import { formatRelativeTime } from "@/lib/utils/format";
import { AcquisitionSelect, CheckboxGroup, ModeSelect, ProfileSelect, RELEASE_TYPE_OPTIONS } from "./monitoring-fields";

export const MONITORING_OFF = "Monitoring is turned off on this server. An administrator can turn it on in Collections → Settings.";
export const STOP_PROMISE = "Sonara stops checking for new releases and archives the artist’s collection. Your music, playlists and favorites stay, and you keep following the artist.";
const NO_IDENTITY = "Sonara doesn’t know this artist on a catalog service yet (no MusicBrainz id or service id), so it can’t check for releases.";

type Field = keyof Draft;
interface Draft {
  mode: MonitoringMode;
  existing: boolean;
  future: boolean;
  alternatives: boolean;
  videos: boolean;
  release_types: string[];
  acquisition_mode: AcquisitionMode;
  profile_id: string | null;
  notify: boolean;
}

function draftFrom(m: ArtistMonitoring): Draft {
  const s = m.settings;
  return {
    mode: s.mode.value === "disabled" ? "full" : s.mode.value,
    existing: s.existing.value,
    future: s.future.value,
    alternatives: s.alternatives.value,
    videos: s.videos.value,
    release_types: [...s.release_types.value],
    acquisition_mode: s.acquisition_mode.value,
    profile_id: m.profile?.id ?? null,
    notify: s.notify.value,
  };
}

/** What to send: the fields the person changed (`null` returns a field to its inherited value). */
export function monitorBody(draft: Draft, touched: Set<Field>, resets: Set<Field>, mustSendMode: boolean): MonitorInput {
  const body: MonitorInput = {};
  const put = <K extends Field>(key: K) => {
    if (resets.has(key)) (body as Record<string, unknown>)[key] = null;
    else if (touched.has(key)) (body as Record<string, unknown>)[key] = draft[key];
  };
  (["mode", "existing", "future", "alternatives", "videos", "release_types", "acquisition_mode", "profile_id", "notify"] as Field[]).forEach(put);
  if (mustSendMode && body.mode === undefined) body.mode = draft.mode;
  return body;
}

/** The artist page's Monitor button: opens the monitoring settings of this artist. Only for people who use Collections. */
export function MonitorArtistButton({ artistId, name }: { artistId: string; name: string }) {
  const user = useCurrentUser();
  const allowed = canUseCollections(user);
  const hintId = useId();
  const [open, setOpen] = useState(false);
  const query = useQuery({ queryKey: monitoringKeys.artist(artistId), queryFn: () => monitoringApi.artist(artistId), enabled: allowed, retry: false });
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
        data-testid="monitor-artist"
      >
        <Radar aria-hidden /> {m.monitored ? "Monitoring" : "Monitor"}
      </Button>
      {off && !m.monitored && (
        <span id={hintId} className="sr-only">
          {MONITORING_OFF}
        </span>
      )}
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-2xl" data-testid="monitor-artist-dialog">
          {open && <MonitorArtistForm monitoring={m} name={name} onDone={() => setOpen(false)} />}
        </DialogContent>
      </Dialog>
    </>
  );
}

export function MonitorArtistForm({ monitoring: m, name, onDone }: { monitoring: ArtistMonitoring; name: string; onDone: () => void }) {
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState<Draft>(() => draftFrom(m));
  const [touched, setTouched] = useState<Set<Field>>(new Set());
  const [resets, setResets] = useState<Set<Field>>(new Set());
  const [stopping, setStopping] = useState(false);
  const profiles = useQuery({ queryKey: monitoringKeys.profiles, queryFn: profilesApi.list, retry: false });
  const off = !m.server.monitoring_enabled;
  const s = m.settings;
  const profileName = m.profile?.name ?? null;

  const refreshAll = (saved?: ArtistMonitoring) => {
    if (saved) queryClient.setQueryData(monitoringKeys.artist(m.artist_id), saved);
    void queryClient.invalidateQueries({ queryKey: collectionKeys.all });
    void queryClient.invalidateQueries({ queryKey: FOLLOWING_KEY });
    void queryClient.invalidateQueries({ queryKey: ["me", "library"] });
  };
  const save = useMutation({
    mutationFn: () => {
      const body = monitorBody(draft, touched, resets, !m.monitored && m.settings.mode.value === "disabled");
      return m.monitored ? monitoringApi.updateArtist(m.artist_id, body) : monitoringApi.monitorArtist(m.artist_id, body);
    },
    onSuccess: (saved) => {
      refreshAll(saved);
      toast.success(m.monitored ? `Monitoring of ${name} saved.` : `Monitoring ${name}. Sonara checks the catalog for their releases.`);
      onDone();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save the monitoring.")),
  });
  const stop = useMutation({
    mutationFn: () => monitoringApi.unmonitorArtist(m.artist_id),
    onSuccess: () => {
      refreshAll();
      void queryClient.invalidateQueries({ queryKey: monitoringKeys.artist(m.artist_id) });
      toast.success(`Stopped monitoring ${name}. Your music stays.`);
      onDone();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t stop monitoring.")),
  });
  const refresh = useMutation({
    mutationFn: () => monitoringApi.refreshArtist(m.artist_id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: monitoringKeys.artist(m.artist_id) });
      toast.success(`Refreshing ${name}’s discography within the catalog request budget.`);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t refresh the discography.")),
  });

  const touch = (field: Field) => {
    setTouched((t) => new Set(t).add(field));
    setResets((r) => {
      const next = new Set(r);
      next.delete(field);
      return next;
    });
  };
  const set = <K extends Field>(field: K, value: Draft[K]) => {
    setDraft((d) => ({ ...d, [field]: value }));
    touch(field);
  };
  const chooseMode = (mode: MonitoringMode) => {
    const preset = MODE_PRESETS[mode];
    setDraft((d) => ({ ...d, mode, ...(preset ? { existing: preset.existing, future: preset.future, alternatives: preset.alternatives, videos: preset.videos } : {}), ...(preset?.release_types ? { release_types: [...preset.release_types] } : {}) }));
    touch("mode");
    if (preset) {
      // The toggles follow the mode again.
      setTouched((t) => {
        const next = new Set(t);
        for (const k of ["existing", "future", "alternatives", "videos", ...(preset.release_types ? ["release_types"] : [])] as Field[]) next.delete(k);
        return next;
      });
    }
  };
  const reset = (field: Field) => {
    setResets((r) => new Set(r).add(field));
    setTouched((t) => {
      const next = new Set(t);
      next.delete(field);
      return next;
    });
  };

  const becomesCustom = draft.mode !== "custom" && !matchesPreset(draft.mode, draft, MODE_PRESETS[draft.mode]?.release_types ? draft.release_types : undefined);
  const note = (field: Field, setting: Parameters<typeof settingNote>[0]) => {
    if (resets.has(field)) return "Goes back to the inherited value when you save.";
    if (touched.has(field)) return "Set for this artist when you save.";
    return settingNote(setting, profileName);
  };
  const resetButton = (field: Field, source: string) =>
    m.monitored && source === "artist" && !touched.has(field) && !resets.has(field) ? (
      <button type="button" className="ml-1 min-h-6 rounded-sm font-medium text-foreground underline underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-ring" onClick={() => reset(field)}>
        Use the inherited value
      </button>
    ) : null;
  const dirty = touched.size > 0 || resets.size > 0 || (!m.monitored && !off);
  const identities = m.catalog.identities;
  const failed = identities.filter((i) => i.state === "error");

  return (
    <div className="grid gap-5">
      <DialogHeader>
        <DialogTitle>{m.monitored ? `Monitoring ${name}` : `Monitor ${name}`}</DialogTitle>
        <DialogDescription>
          Sonara checks the catalog for this artist’s releases and lists what’s missing. Nothing is downloaded unless the acquisition setting asks for it, and stopping never removes music.
        </DialogDescription>
      </DialogHeader>

      {off && (
        <p role="status" className="rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-sm" data-testid="monitoring-off">
          {MONITORING_OFF}
        </p>
      )}

      {(!off || m.monitored) && (
        <fieldset disabled={off || save.isPending} className="grid min-w-0 gap-4">
          <legend className="sr-only">Monitoring settings</legend>
          <ModeSelect label="Mode" value={draft.mode} onChange={(v) => v && chooseMode(v)} modes={ARTIST_MODES} testId="monitor-mode" hint={<>{MODE_DESCRIPTIONS[draft.mode]} {note("mode", s.mode)}{resetButton("mode", s.mode.source)}</>} />
          <div className="grid gap-0 divide-y rounded-lg border px-3">
            <SwitchRow title="Existing discography" description={<>{note("existing", s.existing)}{resetButton("existing", s.existing.source)}</>} control={(c) => <Switch {...c} checked={draft.existing} onCheckedChange={(v) => set("existing", v)} />} />
            <SwitchRow title="Future releases" description={<>{note("future", s.future)}{resetButton("future", s.future.source)}</>} control={(c) => <Switch {...c} checked={draft.future} onCheckedChange={(v) => set("future", v)} />} />
            <SwitchRow title="Alternative recordings" description={<>Live, acoustic, remixed and other versions. {note("alternatives", s.alternatives)}{resetButton("alternatives", s.alternatives.source)}</>} control={(c) => <Switch {...c} checked={draft.alternatives} onCheckedChange={(v) => set("alternatives", v)} />} />
            <SwitchRow title="Music videos" description={<>{note("videos", s.videos)}{resetButton("videos", s.videos.source)}</>} control={(c) => <Switch {...c} checked={draft.videos} onCheckedChange={(v) => set("videos", v)} />} />
          </div>
          {becomesCustom && (
            <p className="text-sm text-muted-foreground" data-testid="monitor-becomes-custom">
              These choices differ from {MODE_LABELS[draft.mode]}, so Sonara saves the mode as Custom.
            </p>
          )}
          <CheckboxGroup legend="Release types" hint={<>{note("release_types", s.release_types)}{resetButton("release_types", s.release_types.source)}</>} options={RELEASE_TYPE_OPTIONS} value={draft.release_types} onChange={(v) => set("release_types", v)} testId="monitor-release-types" />
          <div className="grid gap-4 sm:grid-cols-2">
            <AcquisitionSelect value={draft.acquisition_mode} onChange={(v) => v && set("acquisition_mode", v)} testId="monitor-acquisition" hint={<>{note("acquisition_mode", s.acquisition_mode)}{resetButton("acquisition_mode", s.acquisition_mode.source)}</>} />
            <ProfileSelect value={draft.profile_id} onChange={(v) => set("profile_id", v)} profiles={profiles.data?.items ?? []} testId="monitor-profile" hint={m.profile?.needs_review ? "This profile waits for your review on the Collection profiles page." : "A profile fills in what you don’t set here."} />
          </div>
          <div className="rounded-lg border px-3">
            <SwitchRow title="Notify me about new releases" description={<>{note("notify", s.notify)}{resetButton("notify", s.notify.source)}</>} control={(c) => <Switch {...c} checked={draft.notify} onCheckedChange={(v) => set("notify", v)} />} />
          </div>
        </fieldset>
      )}

      <section aria-label="Catalog" className="grid gap-1 rounded-lg bg-muted/40 px-3 py-2.5 text-sm" data-testid="monitor-catalog">
        {identities.length === 0 ? (
          <p>{NO_IDENTITY}</p>
        ) : (
          <>
            <p>
              {m.catalog.refreshed_at ? `Catalog checked ${formatRelativeTime(m.catalog.refreshed_at)}` : "The catalog hasn’t been checked yet"}
              {` · ${m.catalog.release_groups} release${m.catalog.release_groups === 1 ? "" : "s"} known`}
              {m.catalog.upcoming > 0 && ` · ${m.catalog.upcoming} announced`}
              {` · checked every ${s.refresh_interval_hours.value} hours (${settingNote(s.refresh_interval_hours, profileName).toLowerCase()})`}
            </p>
            {failed.map((i) => (
              <p key={`${i.provider}-${i.external_id}`} className="text-destructive">
                The last check on {i.provider} failed{i.last_error ? `: ${i.last_error}` : ""}. Sonara keeps what it knew and tries again later.
              </p>
            ))}
          </>
        )}
        <p className="text-muted-foreground">{usageText(m.server.monitored_artists, m.server.max_monitored_artists_per_user, "monitored artists")}</p>
      </section>

      <DialogFooter className="flex-wrap gap-2 sm:justify-between">
        <div className="flex flex-wrap gap-2">
          {m.monitored && (
            <Button type="button" variant="outline" onClick={() => setStopping(true)} disabled={stop.isPending} data-testid="monitor-stop">
              Stop monitoring
            </Button>
          )}
          {m.catalog.can_refresh && (
            <Button type="button" variant="outline" onClick={() => refresh.mutate()} disabled={refresh.isPending} data-testid="monitor-refresh">
              <RefreshCw aria-hidden /> {refresh.isPending ? "Refreshing…" : "Refresh discography"}
            </Button>
          )}
        </div>
        <div className="flex flex-wrap gap-2">
          {m.collection_id && (
            <Button type="button" variant="ghost" asChild>
              <Link href={`/collections/${m.collection_id}`}>Open collection</Link>
            </Button>
          )}
          <Button type="button" variant="outline" onClick={onDone}>
            {off && !m.monitored ? "Close" : "Cancel"}
          </Button>
          {!off && (
            <Button type="button" onClick={() => save.mutate()} disabled={save.isPending || !dirty} data-testid="monitor-save">
              {save.isPending ? "Saving…" : m.monitored ? "Save" : "Monitor"}
            </Button>
          )}
        </div>
      </DialogFooter>
      <ConfirmDialog open={stopping} onOpenChange={setStopping} title={`Stop monitoring ${name}?`} description={STOP_PROMISE} confirmLabel="Stop monitoring" onConfirm={() => stop.mutateAsync()} />
    </div>
  );
}

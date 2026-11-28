"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, ScanSearch, XCircle } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { videosApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import type { HardwareAcceleration, VideoPreferences, VideoSettings } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { usePlaylistsIndex } from "@/lib/library/use-playlists";
import { cn } from "@/lib/utils";
import { formatBytes } from "@/lib/utils/format";
import type { FieldErrors } from "@/lib/utils/validation";
import { HARDWARE_OPTIONS, hardwareNotices, hardwareOptionLabel, type HardwareNotice } from "@/lib/videos/videos";
import { ArtistPicker } from "./public-profile";
import { PageIntro, SettingsSection } from "./settings-section";
import { useSettingsGroup } from "./use-settings-group";

const PREFS = ["me", "video-preferences"] as const;
const SUMMARY = ["videos", "summary"] as const;
const HARDWARE = ["videos", "hardware"] as const;

const AUTO: { value: VideoPreferences["auto_acquire"]; label: string; description: string }[] = [
  { value: "never", label: "Never", description: "No local copies are made for you." },
  { value: "requested", label: "Only when I ask", description: "Use “Keep a local copy” on a video." },
  { value: "liked", label: "My liked songs", description: "Confirmed official videos of your liked songs." },
  { value: "playlists", label: "Chosen playlists", description: "Confirmed official videos of the songs in the playlists you pick." },
  { value: "artists", label: "Chosen artists", description: "Confirmed official videos of the artists you pick." },
];

function Preferences() {
  const queryClient = useQueryClient();
  const user = useCurrentUser();
  const canAcquire = hasPermission(user, "acquisition.request");
  const prefs = useQuery({ queryKey: PREFS, queryFn: videosApi.preferences });
  const playlists = usePlaylistsIndex();
  const save = useMutation({
    mutationFn: (body: Partial<VideoPreferences>) => videosApi.savePreferences(body),
    onSuccess: (saved) => queryClient.setQueryData(PREFS, saved),
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save your video preferences.")),
  });
  const p = prefs.data;
  const auto = AUTO.find((a) => a.value === p?.auto_acquire);
  return (
    <SettingsSection title="Your video preferences">
      {prefs.isPending ? (
        <Skeleton className="h-32" />
      ) : prefs.isError ? (
        <ErrorState error={prefs.error} title="Couldn’t load your video preferences" onRetry={() => void prefs.refetch()} />
      ) : (
        p && (
          <div className="grid gap-4" data-testid="video-preferences">
            <SwitchRow
              className="pt-0"
              title="Prefer video"
              description="Switch to the music video on its own when a playing track has one."
              control={(c) => <Switch {...c} checked={p.prefer_video} disabled={save.isPending} onCheckedChange={(v) => save.mutate({ prefer_video: v })} />}
            />
            <FormField label="Video quality" hint="For files from Sonara. Auto picks what fits your screen and connection.">
              {(control) => (
                <SelectField
                  {...control}
                  className="max-w-xs"
                  value={p.quality}
                  onValueChange={(v) => save.mutate({ quality: v })}
                  options={[
                    { value: "auto", label: "Auto" },
                    { value: "original", label: "Original" },
                    { value: "1080p", label: "1080p" },
                    { value: "720p", label: "720p" },
                    { value: "480p", label: "480p" },
                  ]}
                />
              )}
            </FormField>
            {canAcquire && (
              <>
                <FormField label="Local copies of YouTube videos" hint={`${auto?.description ?? ""} Only from sources an administrator authorized; the rest are skipped.`}>
                  {(control) => <SelectField {...control} className="max-w-xs" value={p.auto_acquire} onValueChange={(v) => save.mutate({ auto_acquire: v })} options={AUTO.map((a) => ({ value: a.value, label: a.label }))} />}
                </FormField>
                {p.auto_acquire === "playlists" && (
                  <fieldset className="grid gap-1.5">
                    <legend className="mb-1 text-sm font-medium">Playlists</legend>
                    {(playlists.data?.playlists ?? []).length === 0 ? (
                      <p className="text-sm text-muted-foreground">You have no playlists.</p>
                    ) : (
                      <ul className="grid gap-1.5 sm:grid-cols-2">
                        {(playlists.data?.playlists ?? []).map((pl) => (
                          <li key={pl.id} className="flex items-center gap-2">
                            <Checkbox
                              id={`vp-${pl.id}`}
                              checked={p.playlist_ids.includes(pl.id)}
                              onCheckedChange={(v) => save.mutate({ playlist_ids: v === true ? [...p.playlist_ids, pl.id] : p.playlist_ids.filter((x) => x !== pl.id) })}
                            />
                            <Label htmlFor={`vp-${pl.id}`} className="min-w-0 truncate font-normal">
                              {pl.name}
                            </Label>
                          </li>
                        ))}
                      </ul>
                    )}
                  </fieldset>
                )}
                {p.auto_acquire === "artists" && <ArtistPicker ids={p.artist_ids} onChange={(ids) => save.mutate({ artist_ids: ids })} label="Artists" verb="Add" testId="video-artists" />}
              </>
            )}
          </div>
        )
      )}
    </SettingsSection>
  );
}

function Storage() {
  const queryClient = useQueryClient();
  const summary = useQuery({ queryKey: SUMMARY, queryFn: videosApi.summary });
  const scan = useMutation({
    mutationFn: videosApi.scan,
    onSuccess: () => {
      toast.success("Scanning the videos folder in the background.");
      window.setTimeout(() => void queryClient.invalidateQueries({ queryKey: SUMMARY }), 5000);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t start the scan.")),
  });
  const s = summary.data;
  const share = s && s.quota_bytes > 0 ? Math.min(1, s.used_bytes / s.quota_bytes) : 0;
  return (
    <SettingsSection title="Storage" description="Local and uploaded videos, and converted copies, live in the videos folder.">
      {summary.isPending ? (
        <Skeleton className="h-28" />
      ) : summary.isError ? (
        <ErrorState error={summary.error} title="Couldn’t load the video storage" onRetry={() => void summary.refetch()} />
      ) : (
        s && (
          <div className="grid gap-3" data-testid="video-storage">
            <p className="min-w-0 font-mono text-xs break-all text-muted-foreground">{s.videos_dir}</p>
            <div className="grid gap-1">
              <p className="text-sm">
                <span className="font-medium">{formatBytes(s.used_bytes)}</span> of {formatBytes(s.quota_bytes)} used
              </p>
              <div
                className="h-2 overflow-hidden rounded-full bg-brand/15"
                role="meter"
                aria-label="Video storage used"
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={Math.round(share * 100)}
                aria-valuetext={`${Math.round(share * 100)}%`}
              >
                <div className={share > 0.9 ? "h-full bg-destructive" : "h-full bg-brand"} style={{ width: `${share * 100}%` }} />
              </div>
            </div>
            <p className="text-sm text-muted-foreground">
              {s.files.toLocaleString("en-US")} files · {s.linked_tracks.toLocaleString("en-US")} tracks with videos · {s.suggestions.toLocaleString("en-US")} suggestions to review
            </p>
            <p className="flex items-center gap-1.5 text-sm">
              {s.ffmpeg_available ? <CheckCircle2 className="size-4 text-success" aria-hidden /> : <XCircle className="size-4 text-destructive" aria-hidden />}
              FFmpeg: {s.ffmpeg_available ? "available (thumbnails, details and conversions)" : "not installed, so files are catalogued without details and can’t be converted"}
            </p>
            <div>
              <Button variant="outline" onClick={() => scan.mutate()} disabled={scan.isPending || !s.enabled}>
                <ScanSearch aria-hidden /> Scan videos folder
              </Button>
            </div>
          </div>
        )
      )}
    </SettingsSection>
  );
}

function validate(v: VideoSettings): FieldErrors {
  const e: FieldErrors = {};
  if (!Number.isInteger(v.max_upload_mb) || v.max_upload_mb < 1) e.max_upload_mb = "Enter a size in MB.";
  if (!Number.isFinite(v.quota_gb) || v.quota_gb < 0) e.quota_gb = "Enter a size in GB.";
  return e;
}

const NOTICE_TONE: Record<HardwareNotice["tone"], string> = {
  warning: "border-warning/40 bg-warning/10",
  error: "border-destructive/40 bg-destructive/10",
  info: "bg-background/40",
};

/** The H.264 encoder for conversions, with what this server's FFmpeg offers and the last time it fell back. */
function HardwareField({ value, onChange, disabled }: { value: HardwareAcceleration; onChange: (v: HardwareAcceleration) => void; disabled: boolean }) {
  const hardware = useQuery({ queryKey: HARDWARE, queryFn: videosApi.hardware, staleTime: 30_000 });
  const hw = hardware.data;
  const notices = hardwareNotices(value, hw);
  return (
    <div className="grid gap-2" data-testid="video-hardware">
      <FormField
        label="Hardware acceleration"
        hint="For converting files browsers can’t play. The GPU must be passed to the container (for example --gpus all for NVIDIA, or /dev/dri for Intel and VA-API); if the encoder fails, Sonara converts in software instead."
      >
        {(control) => (
          <SelectField
            {...control}
            className="max-w-xs"
            value={value}
            onValueChange={onChange}
            disabled={disabled}
            options={HARDWARE_OPTIONS.map((o) => ({ value: o.value, label: hardwareOptionLabel(o, hw) }))}
          />
        )}
      </FormField>
      {hardware.isError && <p className="text-xs text-muted-foreground">Couldn’t check which encoders this server’s FFmpeg has: {errorMessage(hardware.error)}</p>}
      {notices.length > 0 && (
        <ul className="grid gap-1.5" aria-label="Hardware acceleration status">
          {notices.map((n) => (
            <li key={n.text} className={cn("rounded-lg border px-3 py-2 text-xs text-pretty", NOTICE_TONE[n.tone])} data-testid="video-hardware-notice">
              {n.text}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function ServerSettings() {
  const settings = useSettingsGroup("videos", validate);
  const queryClient = useQueryClient();
  const v = settings.value;
  const set = (patch: Partial<VideoSettings>) => settings.setDraft((c) => ({ ...c, ...patch }));
  return (
    <form
      noValidate
      onSubmit={async (e) => {
        e.preventDefault();
        if (await settings.save()) void queryClient.invalidateQueries({ queryKey: HARDWARE });
      }}
    >
      <SettingsSection
        title="Server settings"
        footer={
          v && (
            <>
              {settings.dirty && (
                <Button type="button" variant="ghost" onClick={settings.reset}>
                  Discard changes
                </Button>
              )}
              <Button type="submit" disabled={!settings.dirty || settings.saving}>
                {settings.saving ? "Saving…" : "Save changes"}
              </Button>
            </>
          )
        }
      >
        {settings.query.isPending ? (
          <Skeleton className="h-40" />
        ) : settings.query.isError ? (
          <ErrorState error={settings.query.error} title="Couldn’t load video settings" onRetry={() => void settings.query.refetch()} />
        ) : (
          v && (
            <div className="grid gap-3" data-testid="video-server-settings">
              <SwitchRow className="pt-0" title="Music videos" description="Off: videos aren’t offered or scanned. Audio never depends on them." control={(c) => <Switch {...c} checked={v.enabled} onCheckedChange={(x) => set({ enabled: x })} />} />
              <SwitchRow title="Find videos automatically" description="Looks up tracks added in the last two weeks on YouTube, each once a month. Clearly official ones are confirmed; the rest wait for review." control={(c) => <Switch {...c} checked={v.auto_match} onCheckedChange={(x) => set({ auto_match: x })} />} />
              <SwitchRow title="Allow uploads" description="People who can edit metadata may upload video files." control={(c) => <Switch {...c} checked={v.allow_uploads} onCheckedChange={(x) => set({ allow_uploads: x })} />} />
              <SwitchRow title="Convert files browsers can’t play" description="MKV, H.265 and similar are converted once into the cache with FFmpeg." control={(c) => <Switch {...c} checked={v.transcode} onCheckedChange={(x) => set({ transcode: x })} />} />
              <HardwareField value={v.hardware_acceleration ?? "none"} onChange={(x) => set({ hardware_acceleration: x })} disabled={!v.transcode} />
              <div className="grid gap-3 sm:grid-cols-2">
                <FormField label="Largest upload" error={settings.errors.max_upload_mb}>
                  {(control) => <NumberInput {...control} className="max-w-40" value={v.max_upload_mb} onValueChange={(x) => set({ max_upload_mb: x })} suffix="MB" />}
                </FormField>
                <FormField label="Storage limit" error={settings.errors.quota_gb}>
                  {(control) => <NumberInput {...control} className="max-w-40" value={v.quota_gb} onValueChange={(x) => set({ quota_gb: x })} suffix="GB" />}
                </FormField>
              </div>
            </div>
          )
        )}
      </SettingsSection>
    </form>
  );
}

export function VideoSettingsPage() {
  const user = useCurrentUser();
  const canManage = hasPermission(user, "library.manage");
  return (
    <div className="grid min-w-0 gap-6">
      <PageIntro title="Videos" description="Music videos from YouTube (in its privacy-enhanced player), Vimeo and Dailymotion, your videos folder and uploads." />
      <Preferences />
      {canManage && <Storage />}
      {canManage && <ServerSettings />}
    </div>
  );
}

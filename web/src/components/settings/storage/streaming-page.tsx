"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, RefreshCw, Trash2, Wand2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { InsightsLink } from "@/components/insights/insights-link";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { errorMessage } from "@/lib/api/errors";
import { storageApi, storageKeys } from "@/lib/storage/api";
import { formatCount } from "@/lib/storage/location-display";
import { networksFromText, validateStreamingSettings, variantCounts } from "@/lib/storage/streaming";
import type { StorageStreamingSettings, VariantProfile, VariantsOverview } from "@/lib/storage/types";
import { formatBytes } from "@/lib/utils/format";
import { PageIntro, SettingsSection } from "../settings-section";
import { useSettingsGroup } from "../use-settings-group";
import { locationLabel, useStorageLocations, writableLocations } from "@/components/storage/storage-common";
import { StorageNotice } from "./storage-parts";

const CODECS = [
  { value: "opus", label: "Opus" },
  { value: "aac", label: "AAC" },
  { value: "mp3", label: "MP3" },
] as const;
const QUALITIES = [
  { value: "none", label: "No quality (made on request only)" },
  { value: "high", label: "High" },
  { value: "standard", label: "Balanced (standard)" },
  { value: "data_saver", label: "Data saver" },
] as const;
const RATES = [
  { value: "source", label: "The source’s" },
  { value: "44100", label: "44.1 kHz" },
  { value: "48000", label: "48 kHz" },
] as const;

function NetworkSection({ settings }: { settings: ReturnType<typeof useSettingsGroup<"storage_streaming">> }) {
  const v = settings.value;
  const here = useQuery({ queryKey: storageKeys.network, queryFn: storageApi.network, staleTime: 30_000 });
  const [text, setText] = useState<string | null>(null);
  const shown = text ?? (v ? v.local_networks.join("\n") : "");
  return (
    <SettingsSection
      id="local-networks"
      title="Local networks"
      description="Clients on these networks count as local; everyone else as remote. Each storage location says which of its copies local and remote clients prefer (its Streaming tab), and listeners can choose another quality for remote connections. It only changes which copy and quality are chosen, never what anyone may play."
    >
      {v && (
        <div className="grid gap-4">
          <FormField label="Networks" hint="One per line, as CIDR (such as 192.168.0.0/16 or fd00::/8). The defaults are loopback, the private IPv4 ranges, unique local IPv6 and link-local addresses." error={settings.errors.local_networks}>
            {(c) => (
              <Textarea
                {...c}
                rows={6}
                className="font-mono text-sm"
                value={shown}
                spellCheck={false}
                onChange={(e) => {
                  setText(e.target.value);
                  const next = networksFromText(e.target.value);
                  settings.setDraft((cur) => ({ ...cur, local_networks: next }));
                }}
              />
            )}
          </FormField>
          <p className="text-sm text-muted-foreground" data-testid="this-browser-network">
            {here.data
              ? here.data.client_known === false
                ? `The proxy at ${here.data.client_ip ?? "an unknown address"} didn’t say where this browser is, so it counts as ${here.data.network}, and usage records leave the network out. Let the proxy send X-Forwarded-For.`
                : `This browser counts as ${here.data.network === "local" ? "local" : "remote"}${here.data.client_ip ? ` (${here.data.client_ip})` : ""}, by the saved networks.`
              : here.isError
                ? "Couldn’t check where this browser is."
                : "Checking where this browser is…"}{" "}
            Behind a reverse proxy, the address comes from X-Forwarded-For only when the proxy is listed in SONARA_TRUSTED_PROXIES.
          </p>
        </div>
      )}
    </SettingsSection>
  );
}

function ProfileCard({
  profile,
  index,
  errors,
  stats,
  locations,
  onChange,
  onRemove,
  onGenerate,
  canGenerate,
}: {
  profile: VariantProfile;
  index: number;
  errors: Record<string, string | undefined>;
  stats: VariantsOverview["profiles"][number] | undefined;
  locations: { value: string; label: string }[];
  onChange: (next: VariantProfile) => void;
  onRemove: () => void;
  onGenerate: () => void;
  canGenerate: boolean;
}) {
  const set = <K extends keyof VariantProfile>(key: K, value: VariantProfile[K]) => onChange({ ...profile, [key]: value });
  const counts = variantCounts(stats);
  const prefix = `variant_profiles.${index}`;
  return (
    <li className="grid gap-4 rounded-xl border p-4" data-testid="variant-profile">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="grid gap-0.5">
          <p className="text-sm font-semibold">{profile.label || "New profile"}</p>
          <p className="text-xs text-muted-foreground">{counts}{stats && stats.stored_bytes > 0 ? ` · ${formatBytes(stats.stored_bytes)} stored` : ""}</p>
        </div>
        <div className="flex items-center gap-2">
          <Switch checked={profile.enabled} onCheckedChange={(on) => set("enabled", on)} aria-label={`Use ${profile.label || "this profile"}`} />
          <Button type="button" variant="ghost" size="icon" onClick={onRemove} aria-label={`Remove ${profile.label || "this profile"}`}>
            <Trash2 aria-hidden />
          </Button>
        </div>
      </div>
      <div className="grid gap-4 sm:grid-cols-2">
        <FormField label="Name" error={errors[`${prefix}.label`]}>
          {(c) => <Input {...c} value={profile.label} maxLength={60} onChange={(e) => set("label", e.target.value)} />}
        </FormField>
        <FormField label="Key" hint="Lower-case letters, digits and _. Changing it starts the profile afresh." error={errors[`${prefix}.key`]}>
          {(c) => <Input {...c} value={profile.key} maxLength={32} className="font-mono" onChange={(e) => set("key", e.target.value.toLowerCase())} />}
        </FormField>
        <FormField label="Codec">
          {(c) => <SelectField {...c} value={profile.codec} onValueChange={(codec) => set("codec", codec)} options={CODECS.map((o) => ({ ...o }))} />}
        </FormField>
        <FormField label="Bitrate" error={errors[`${prefix}.bitrate_kbps`]}>
          {(c) => <NumberInput {...c} value={profile.bitrate_kbps} onValueChange={(n) => set("bitrate_kbps", Number.isFinite(n) ? n : 0)} suffix="kbps" />}
        </FormField>
        <FormField label="Sample rate" hint={profile.codec === "opus" ? "Opus is always 48 kHz." : undefined}>
          {(c) => (
            <SelectField
              {...c}
              disabled={profile.codec === "opus"}
              value={profile.codec === "opus" ? "48000" : profile.sample_rate_hz ? String(profile.sample_rate_hz) : "source"}
              onValueChange={(r) => set("sample_rate_hz", r === "source" ? null : (Number(r) as 44100 | 48000))}
              options={RATES.map((o) => ({ ...o }))}
            />
          )}
        </FormField>
        <FormField label="Channels">
          {(c) => <SelectField {...c} value={String(profile.channels)} onValueChange={(ch) => set("channels", Number(ch) as 1 | 2)} options={[{ value: "2", label: "Stereo" }, { value: "1", label: "Mono" }]} />}
        </FormField>
        <FormField label="Serves the quality" hint="Listeners who choose this quality get this encoding: stored when it’s been made, transcoded on demand otherwise." error={errors[`${prefix}.quality`]}>
          {(c) => <SelectField {...c} value={profile.quality ?? "none"} onValueChange={(q) => set("quality", q === "none" ? null : q)} options={QUALITIES.map((o) => ({ ...o }))} />}
        </FormField>
        <FormField label="Stored on" hint="A general-purpose location (replication can copy it further), or this server.">
          {(c) => <SelectField {...c} value={profile.location_id ?? "server"} onValueChange={(id) => set("location_id", id === "server" ? null : id)} options={[{ value: "server", label: "This server (data folder)" }, ...locations]} />}
        </FormField>
      </div>
      <div className="flex flex-wrap justify-end gap-2">
        <Button type="button" variant="outline" disabled={!canGenerate} onClick={onGenerate}>
          <Wand2 aria-hidden /> Make for the whole library
        </Button>
      </div>
    </li>
  );
}

function VariantsSection({ settings }: { settings: ReturnType<typeof useSettingsGroup<"storage_streaming">> }) {
  const queryClient = useQueryClient();
  const v = settings.value;
  const overview = useQuery({ queryKey: storageKeys.variants, queryFn: storageApi.variants, refetchInterval: (q) => ((q.state.data?.profiles ?? []).some((p) => (p.counts.pending ?? 0) + (p.counts.generating ?? 0) > 0) ? 10_000 : false) });
  const locations = useStorageLocations();
  const general = writableLocations(locations.data?.items).filter((l) => l.purpose === "general").map((l) => ({ value: l.id, label: locationLabel(l) }));
  const [bulk, setBulk] = useState<VariantProfile | null>(null);
  const refresh = () => void queryClient.invalidateQueries({ queryKey: storageKeys.variants });
  const generate = useMutation({
    mutationFn: (key: string) => storageApi.generateVariants({ profile: key, all: true }),
    onSuccess: (r) => {
      toast.success(r.queued > 0 ? `Queued ${formatCount(r.queued)} variant${r.queued === 1 ? "" : "s"}. They’re made in the background, within the daily limit.` : "Nothing to make: every file already has a current variant, or its original is already that small.");
      refresh();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t queue the variants.")),
  });
  const sweep = useMutation({
    mutationFn: storageApi.sweepVariants,
    onSuccess: (r) => {
      toast.success(`${formatCount(r.outdated)} outdated, ${formatCount(r.requeued)} queued again, ${formatCount(r.deleted + r.orphans)} unused variant file${r.deleted + r.orphans === 1 ? "" : "s"} deleted.`);
      refresh();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t check the variants.")),
  });
  if (!v) return null;
  const set = <K extends keyof StorageStreamingSettings>(key: K, value: StorageStreamingSettings[K]) => settings.setDraft((c) => ({ ...c, [key]: value }));
  const setProfiles = (profiles: VariantProfile[]) => set("variant_profiles", profiles);
  const stats = new Map((overview.data?.profiles ?? []).map((p) => [p.key, p]));
  return (
    <SettingsSection
      id="variants"
      title="Stored streaming variants"
      description="Reusable transcodes, such as Opus 128 kbps for remote listening, kept instead of transcoding on every play. They belong to the same recording as the original, which is never changed. A lossy file already at or below a profile’s bitrate gets no variant, and nothing is ever made lossless from a lossy file."
      footer={
        <Button type="button" variant="outline" onClick={() => sweep.mutate()} disabled={sweep.isPending}>
          <RefreshCw aria-hidden /> {sweep.isPending ? "Checking…" : "Check for outdated variants"}
        </Button>
      }
    >
      <div className="grid gap-5">
        <div className="grid rounded-xl border px-4">
          <SwitchRow title="Use stored variants" description="Off by default. While it’s off, nothing is made and streams transcode on demand as before." control={(p) => <Switch {...p} checked={v.variants_enabled} onCheckedChange={(on) => set("variants_enabled", on)} />} />
          <SwitchRow className="border-t" title="Make them for new music" description="Queue each profile’s variant when a recording is imported." control={(p) => <Switch {...p} checked={v.variants_on_import} disabled={!v.variants_enabled} onCheckedChange={(on) => set("variants_on_import", on)} />} />
          <SwitchRow className="border-t" title="Make one after an on-demand transcode" description="When a stream had to be transcoded for a profile’s quality, keep that encoding as a variant for next time." control={(p) => <Switch {...p} checked={v.variants_on_request} disabled={!v.variants_enabled} onCheckedChange={(on) => set("variants_on_request", on)} />} />
        </div>
        <FormField label="Variants made per day, at most" hint={overview.data ? `${formatCount(overview.data.made_today)} made today. Making a variant of a remote file downloads it once, within the background download limit.` : undefined} error={settings.errors.variant_daily_limit}>
          {(c) => <NumberInput {...c} value={v.variant_daily_limit} onValueChange={(n) => set("variant_daily_limit", n)} className="sm:max-w-56" />}
        </FormField>
        {overview.isError && <ErrorState error={overview.error} title="Couldn’t load the variant counts" onRetry={() => void overview.refetch()} />}
        <ul className="grid gap-3">
          {v.variant_profiles.map((profile, i) => (
            <ProfileCard
              key={i}
              index={i}
              profile={profile}
              errors={settings.errors}
              stats={stats.get(profile.key)}
              locations={general}
              onChange={(next) => setProfiles(v.variant_profiles.map((p, j) => (j === i ? next : p)))}
              onRemove={() => setProfiles(v.variant_profiles.filter((_, j) => j !== i))}
              onGenerate={() => setBulk(profile)}
              canGenerate={v.variants_enabled && profile.enabled && !settings.dirty && Boolean(overview.data?.enabled)}
            />
          ))}
        </ul>
        {settings.dirty && <StorageNotice tone="info">Save the changes before making variants.</StorageNotice>}
        {settings.errors.variant_profiles && (
          <p className="text-[0.8rem] text-destructive" role="alert">
            {settings.errors.variant_profiles}
          </p>
        )}
        <div>
          <Button
            type="button"
            variant="outline"
            disabled={v.variant_profiles.length >= 10}
            onClick={() => setProfiles([...v.variant_profiles, { key: `profile_${v.variant_profiles.length + 1}`, label: "", codec: "opus", bitrate_kbps: 96, sample_rate_hz: null, channels: 2, quality: null, location_id: null, enabled: true }])}
          >
            <Plus aria-hidden /> Add a profile
          </Button>
        </div>
      </div>
      <ConfirmDialog
        open={bulk !== null}
        onOpenChange={(open) => !open && setBulk(null)}
        title={`Make “${bulk?.label ?? ""}” for the whole library?`}
        description="Every file without a current variant of this profile is queued. They’re made in the background, at most the daily limit a day; remote files are downloaded once each to encode them."
        confirmLabel="Queue them"
        onConfirm={async () => {
          if (bulk) await generate.mutateAsync(bulk.key);
          setBulk(null);
        }}
      />
    </SettingsSection>
  );
}

/** Phase 34: Storage → Streaming: local networks for network-aware routing, and stored streaming variants. */
export function StreamingPage() {
  const settings = useSettingsGroup("storage_streaming", validateStreamingSettings);
  return (
    <div className="grid gap-6">
      <PageIntro title="Streaming" description="Where clients are, and the reusable transcodes Sonara can keep for them." actions={<InsightsLink page="bandwidth" />} />
      {settings.query.isPending ? (
        <Skeleton className="h-96 rounded-2xl" />
      ) : settings.query.isError ? (
        <ErrorState error={settings.query.error} title="Couldn’t load the streaming settings" onRetry={() => void settings.query.refetch()} />
      ) : (
        <form
          noValidate
          className="grid gap-6"
          onSubmit={(e) => {
            e.preventDefault();
            void settings.save();
          }}
        >
          <NetworkSection settings={settings} />
          <VariantsSection settings={settings} />
          <div className="flex justify-end">
            <Button type="submit" disabled={!settings.dirty || settings.saving}>
              {settings.saving ? "Saving…" : "Save changes"}
            </Button>
          </div>
        </form>
      )}
    </div>
  );
}

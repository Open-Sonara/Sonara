"use client";

import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Switch } from "@/components/ui/switch";
import { libraryApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import type { AcquisitionSettings, MatchingSettings } from "@/lib/api/types";
import type { FieldErrors } from "@/lib/utils/validation";
import { rootPlace } from "@/lib/storage/location-display";

const NO_DESTINATION = "none";

interface Props<T> {
  value: T;
  onChange: (updater: (current: T) => T) => void;
  errors: FieldErrors;
}

export function AcquisitionSettingsFields({ value, onChange, errors }: Props<AcquisitionSettings>) {
  const roots = useQuery({ queryKey: queryKeys.libraryRoots, queryFn: libraryApi.roots });
  const managed = (roots.data?.items ?? []).filter((r) => r.managed && r.enabled && !r.read_only);
  const set = <K extends keyof AcquisitionSettings>(key: K, v: AcquisitionSettings[K]) => onChange((c) => ({ ...c, [key]: v }));

  return (
    <div className="grid gap-5">
      <div className="grid rounded-xl border px-4">
        <SwitchRow
          title="Acquisition enabled"
          description="When off, no new downloads start and requests are refused."
          control={(p) => <Switch {...p} checked={value.enabled} onCheckedChange={(v) => set("enabled", v)} />}
        />
        <SwitchRow
          className="border-t"
          title="Require approval"
          description="Requests from people without approval rights wait until someone who can approve accepts them."
          control={(p) => <Switch {...p} checked={value.require_approval} onCheckedChange={(v) => set("require_approval", v)} />}
        />
        <SwitchRow
          className="border-t"
          title="Internet Archive: openly licensed items only"
          description="Download archive items only when they carry a Creative Commons or public-domain license. When off, any item from an authorized source downloads, and you're responsible for having the right to copy it. The demo playlist (SONARA_DEMO_PLAYLIST) is always allowed."
          control={(p) => <Switch {...p} checked={value.archive_open_license_only} onCheckedChange={(v) => set("archive_open_license_only", v)} />}
        />
        <SwitchRow
          className="border-t"
          title="Administrators can download from any source"
          description="People who may authorize sources download whatever they ask for (songs, music videos, playlists they subscribe to) without adding it to Authorized sources first. Everyone else, and automatic downloads, still need an authorized source. You're responsible for having the right to copy what you download."
          control={(p) => <Switch {...p} checked={value.admins_any_source} onCheckedChange={(v) => set("admins_any_source", v)} />}
        />
      </div>
      <FormField
        label="Destination library"
        error={errors.destination_root_id}
        hint={
          managed.length === 0 ? (
            <>
              No enabled, writable managed library exists yet.{" "}
              <Link href="/settings/library" className="font-medium text-foreground underline-offset-4 hover:underline">
                Add one in Library folders
              </Link>{" "}
              (choose “New managed library”).
            </>
          ) : (
            "Acquired music is organised here using the organization template."
          )
        }
      >
        {(control) => (
          <SelectField
            {...control}
            className="max-w-md"
            value={value.destination_root_id ?? NO_DESTINATION}
            onValueChange={(v) => set("destination_root_id", v === NO_DESTINATION ? null : v)}
            options={[{ value: NO_DESTINATION, label: "Not set" }, ...managed.map((r) => ({ value: r.id, label: `${r.name} (${rootPlace(r)})` }))]}
          />
        )}
      </FormField>
      <div className="grid gap-4 sm:grid-cols-2">
        <FormField label="Largest file" error={errors.max_file_size_mb}>
          {(control) => <NumberInput {...control} value={value.max_file_size_mb} onValueChange={(v) => set("max_file_size_mb", v)} suffix="MB" />}
        </FormField>
        <FormField label="Keep free on disk" error={errors.min_free_space_gb} hint="Downloads wait when free space drops below this.">
          {(control) => <NumberInput {...control} value={value.min_free_space_gb} onValueChange={(v) => set("min_free_space_gb", v)} suffix="GB" />}
        </FormField>
        <FormField label="Shortest track" error={errors.min_duration_s}>
          {(control) => <NumberInput {...control} value={value.min_duration_s} onValueChange={(v) => set("min_duration_s", v)} suffix="seconds" />}
        </FormField>
        <FormField label="Longest track" error={errors.max_duration_s} hint="Skips full albums, mixes and live streams.">
          {(control) => <NumberInput {...control} value={value.max_duration_s} onValueChange={(v) => set("max_duration_s", v)} suffix="seconds" />}
        </FormField>
      </div>
    </div>
  );
}

export function MatchingSettingsFields({ value, onChange, errors }: Props<MatchingSettings>) {
  return (
    <div className="grid gap-4">
      <div className="grid gap-4 sm:grid-cols-2">
        <FormField
          label="Automatic link at"
          error={errors.auto_threshold}
          hint="Imported tracks scoring this or more link without asking, but only when titles match exactly or share an identifier (ISRC, MusicBrainz)."
        >
          {(control) => <NumberInput {...control} value={value.auto_threshold} onValueChange={(v) => onChange((c) => ({ ...c, auto_threshold: v }))} suffix="/ 100" />}
        </FormField>
        <FormField
          label="Suggest for review at"
          error={errors.review_threshold}
          hint="Between this and the automatic threshold, the best candidate is suggested and waits for you. Below it, the track counts as not found."
        >
          {(control) => <NumberInput {...control} value={value.review_threshold} onValueChange={(v) => onChange((c) => ({ ...c, review_threshold: v }))} suffix="/ 100" />}
        </FormField>
      </div>
      <p className="text-xs text-muted-foreground">
        Different versions (live, remix, acoustic, sped up…) are never linked automatically, whatever the score. Changes apply to new matching
        runs; use “Retry matching” on an import to re-check it.
      </p>
    </div>
  );
}

"use client";

import { ShieldCheck } from "lucide-react";
import type { ReactNode } from "react";
import { Checkbox } from "@/components/ui/checkbox";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import type {
  RemovalPolicy,
  Subscription,
  SubscriptionAcquisitionMode,
  SubscriptionMode,
  SubscriptionSchedule,
  SubscriptionSettingsBody,
} from "@/lib/api/types";
import { isSpotifyPlaylistLink } from "@/lib/integrations/spotify";
import { ACQUISITION_INFO, MODE_INFO, REMOVAL_INFO, SCHEDULE_OPTIONS, describeCron, validateCron } from "@/lib/subscriptions/format";
import { cn } from "@/lib/utils";

export interface SubscriptionFormState {
  url: string;
  name: string;
  mode: SubscriptionMode;
  acquisition_mode: SubscriptionAcquisitionMode;
  schedule: SubscriptionSchedule;
  cron: string;
  removal_policy: RemovalPolicy;
  min_duration_s: number | null;
  max_duration_s: number | null;
  max_entries: number | null;
  authorize_source: boolean;
}

export function initialFormState(canAcquire: boolean): SubscriptionFormState {
  return {
    url: "",
    name: "",
    mode: "sync",
    acquisition_mode: canAcquire ? "automatic" : "none",
    schedule: "daily",
    cron: "0 */6 * * *",
    removal_policy: "unlink",
    min_duration_s: null,
    max_duration_s: null,
    max_entries: 500,
    authorize_source: true,
  };
}

export function formStateFrom(sub: Subscription): SubscriptionFormState {
  return {
    url: sub.source_url,
    name: sub.name,
    mode: sub.mode,
    acquisition_mode: sub.acquisition_mode,
    schedule: sub.schedule,
    cron: sub.cron ?? "0 */6 * * *",
    removal_policy: sub.removal_policy,
    min_duration_s: sub.min_duration_s,
    max_duration_s: sub.max_duration_s,
    max_entries: sub.max_entries,
    authorize_source: false,
  };
}

/** Modes that download, and so need `acquisition.request` (none and the wishlist don't). */
const DOWNLOADING: readonly SubscriptionAcquisitionMode[] = ["manual_approval", "automatic"];

/** The choices for missing tracks: all of them with `acquisition.request`, else none and the wishlist (plus the current mode, so it shows). */
export function acquisitionChoices(canAcquire: boolean, current: SubscriptionAcquisitionMode): SubscriptionAcquisitionMode[] {
  return (Object.keys(ACQUISITION_INFO) as SubscriptionAcquisitionMode[]).filter((m) => canAcquire || !DOWNLOADING.includes(m) || m === current);
}

/**
 * The settings part of the request body (shared by create and update). `acquisition_mode` is left out when it's
 * `original` (editing: what the subscription has now), so saving other settings never changes it: a mode Watch chose
 * keeps its origin (and the shared acquisition limit), and the wishlist isn't reset for people who can't download.
 * A downloading mode is sent only with `acquisition.request` (the server refuses it otherwise).
 */
export function settingsBody(state: SubscriptionFormState, canAcquire: boolean, original?: SubscriptionAcquisitionMode): SubscriptionSettingsBody {
  let acquisition: SubscriptionAcquisitionMode = state.mode === "metadata_only" ? "none" : state.acquisition_mode;
  if (!canAcquire && DOWNLOADING.includes(acquisition) && acquisition !== original) acquisition = "none";
  return {
    name: state.name.trim() || undefined,
    mode: state.mode,
    ...(original !== undefined && acquisition === original ? {} : { acquisition_mode: acquisition }),
    schedule: state.schedule,
    cron: state.schedule === "custom" ? state.cron.trim() : null,
    removal_policy: state.removal_policy,
    min_duration_s: state.min_duration_s,
    max_duration_s: state.max_duration_s,
    max_entries: state.max_entries,
  };
}

function ChoiceGroup<T extends string>({
  legend,
  value,
  onChange,
  options,
  name,
}: {
  legend: string;
  value: T;
  onChange: (value: T) => void;
  options: { value: T; label: string; description: string }[];
  name: string;
}) {
  return (
    <fieldset className="grid gap-2">
      <legend className="pb-1 text-sm font-medium">{legend}</legend>
      <RadioGroup value={value} onValueChange={(v) => onChange(v as T)} className="grid gap-2 sm:grid-cols-3" aria-label={legend}>
        {options.map((o) => (
          <Label
            key={o.value}
            htmlFor={`${name}-${o.value}`}
            className="flex cursor-pointer items-start gap-3 rounded-xl border p-3 font-normal has-[[data-state=checked]]:border-brand has-[[data-state=checked]]:bg-brand/5"
          >
            <RadioGroupItem id={`${name}-${o.value}`} value={o.value} className="mt-0.5" />
            <span className="grid gap-0.5">
              <span className="text-sm font-medium">{o.label}</span>
              <span className="text-xs text-muted-foreground">{o.description}</span>
            </span>
          </Label>
        ))}
      </RadioGroup>
    </fieldset>
  );
}

const toNullable = (v: number) => (Number.isNaN(v) ? null : v);

export function SubscriptionFields({
  state,
  onChange,
  errors,
  mode,
  canAcquire,
  canAuthorize,
  folderField,
  sources,
}: {
  state: SubscriptionFormState;
  onChange: (patch: Partial<SubscriptionFormState>) => void;
  errors: Record<string, string>;
  mode: "create" | "edit";
  canAcquire: boolean;
  canAuthorize: boolean;
  /** Where the playlist goes (shown after the name when creating). */
  folderField?: ReactNode;
  /** Several sources at once: shown instead of the link and name (each keeps its own). */
  sources?: ReactNode;
}) {
  const cronError = state.schedule === "custom" ? validateCron(state.cron) : null;
  const missingApplies = state.mode !== "metadata_only";
  const downloads = DOWNLOADING.includes(state.acquisition_mode);
  const spotify = isSpotifyPlaylistLink(state.url);
  const section = (title: string, children: ReactNode) => (
    <section className="grid gap-3" aria-label={title}>
      {children}
    </section>
  );

  return (
    <div className="grid gap-5">
      {mode === "create" && sources && section("Sources", sources)}
      {mode === "create" &&
        !sources &&
        section(
          "Source",
          <>
            <FormField
              label="Playlist, channel or feed link"
              error={errors.url}
              hint={
                spotify
                  ? "Read through your Spotify connection (Settings → Integrations). Only playlists you own or collaborate on can be monitored."
                  : "A YouTube playlist or channel, a Spotify playlist you own or collaborate on, or any RSS, Atom or podcast feed address."
              }
            >
              {(control) => (
                <Input
                  {...control}
                  value={state.url}
                  onChange={(e) => onChange({ url: e.target.value })}
                  placeholder="https://www.youtube.com/playlist?list=…"
                  inputMode="url"
                  autoFocus
                />
              )}
            </FormField>
          </>,
        )}
      {!sources && (
        <FormField label="Name" optional={mode === "create"} error={errors.name} hint={mode === "create" ? "Defaults to the playlist, channel or feed title." : undefined}>
          {(control) => <Input {...control} value={state.name} onChange={(e) => onChange({ name: e.target.value })} />}
        </FormField>
      )}
      {mode === "create" && folderField}

      <ChoiceGroup
        legend="What to do"
        name="mode"
        value={state.mode}
        onChange={(v) => onChange({ mode: v })}
        options={(Object.keys(MODE_INFO) as SubscriptionMode[]).map((k) => ({ value: k, ...MODE_INFO[k] }))}
      />

      <div className="grid gap-2">
        <FormField
          label="Check for new tracks"
          error={errors.schedule}
          hint={state.mode === "snapshot" ? "A snapshot syncs once; afterwards it only updates when you click Sync now." : undefined}
        >
          {(control) => (
            <SelectField
              {...control}
              className="max-w-xs"
              value={state.schedule}
              onValueChange={(v) => onChange({ schedule: v })}
              options={SCHEDULE_OPTIONS}
              disabled={state.mode === "snapshot"}
            />
          )}
        </FormField>
        {state.schedule === "custom" && state.mode !== "snapshot" && (
          <FormField
            label="Cron expression"
            error={errors.cron ?? null}
            hint={
              <span aria-live="polite">
                {cronError ? (
                  <span className="text-warning">{cronError}</span>
                ) : (
                  <>
                    <span className="font-medium text-foreground">{describeCron(state.cron)}</span> · minute hour day-of-month month day-of-week, in the
                    server’s time zone.
                  </>
                )}
              </span>
            }
          >
            {(control) => (
              <Input {...control} className="max-w-xs font-mono" value={state.cron} onChange={(e) => onChange({ cron: e.target.value })} spellCheck={false} />
            )}
          </FormField>
        )}
      </div>

      {missingApplies ? (
        <div className="grid gap-3">
          <ChoiceGroup
            legend="Missing tracks"
            name="acquisition"
            value={state.acquisition_mode}
            onChange={(v) => onChange({ acquisition_mode: v })}
            options={acquisitionChoices(canAcquire, state.acquisition_mode).map((k) => ({ value: k, ...ACQUISITION_INFO[k] }))}
          />
          {downloads && (
            <div className="grid gap-2 rounded-xl border bg-background/40 p-3 text-sm">
              <p className="flex items-start gap-2 text-muted-foreground">
                <ShieldCheck className="mt-0.5 size-4 shrink-0" aria-hidden />
                Only authorized sources are ever downloaded, and tracks that probably already exist in your library are skipped instead of
                downloaded again.
              </p>
              {spotify ? (
                <p className="text-xs text-muted-foreground" data-testid="spotify-download-note">
                  Spotify only provides the track list. Missing songs are searched on YouTube and downloaded only when the result comes from an
                  authorized source, such as an authorized channel or the provider-wide YouTube grant in Settings → Acquisition.
                </p>
              ) : (
                mode === "create" &&
                (canAuthorize ? (
                  <div className="flex items-start gap-2">
                    <Checkbox
                      id="authorize-source"
                      checked={state.authorize_source}
                      onCheckedChange={(v) => onChange({ authorize_source: v === true })}
                    />
                    <Label htmlFor="authorize-source" className="grid gap-0.5 text-sm font-normal">
                      <span className="font-medium">Allow downloads from this source</span>
                      <span className="text-xs text-muted-foreground">Adds it to the authorized sources in Settings → Acquisition.</span>
                    </Label>
                  </div>
                ) : (
                  <p className="text-xs text-muted-foreground">
                    An administrator must authorize this playlist or channel before anything is downloaded. Until then, missing tracks stay as
                    unavailable slots.
                  </p>
                ))
              )}
            </div>
          )}
        </div>
      ) : (
        <p className="text-xs text-muted-foreground">Metadata-only subscriptions never download anything or add to your wishlist.</p>
      )}

      <ChoiceGroup
        legend="When the source removes a track"
        name="removal"
        value={state.removal_policy}
        onChange={(v) => onChange({ removal_policy: v })}
        options={(Object.keys(REMOVAL_INFO) as RemovalPolicy[]).map((k) => ({ value: k, ...REMOVAL_INFO[k] }))}
      />

      <fieldset className="grid gap-2">
        <legend className="pb-1 text-sm font-medium">Limits</legend>
        <div className={cn("grid gap-4 sm:grid-cols-3")}>
          <FormField label="Shortest" optional error={errors.min_duration_s}>
            {(control) => (
              <NumberInput {...control} value={state.min_duration_s} onValueChange={(v) => onChange({ min_duration_s: toNullable(v) })} suffix="seconds" />
            )}
          </FormField>
          <FormField label="Longest" optional error={errors.max_duration_s}>
            {(control) => (
              <NumberInput {...control} value={state.max_duration_s} onValueChange={(v) => onChange({ max_duration_s: toNullable(v) })} suffix="seconds" />
            )}
          </FormField>
          <FormField label="Most items" optional error={errors.max_entries} hint="Newest first for channels.">
            {(control) => <NumberInput {...control} value={state.max_entries} onValueChange={(v) => onChange({ max_entries: toNullable(v) })} />}
          </FormField>
        </div>
        <p className="text-xs text-muted-foreground">Items outside the duration limits are listed as filtered and never downloaded.</p>
      </fieldset>
    </div>
  );
}

"use client";

/**
 * Sonara Watch (Phase 37), WP: a profile's Watch keys in the profile editor — what happens per discovery type,
 * reminders, music videos, collaborations, regions, refresh priority and what subscribing to a playlist turns on. Every key is optional ("not set" lets the
 * next level decide); the server's limits and the person's permissions still apply (an action never does more than
 * the acquisition mode allows).
 */
import { useState, type ReactNode } from "react";
import { CheckboxGroup, LabelledSelect, TriSelect } from "@/components/collections/monitoring-fields";
import { NumberInput } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import type { ProfileSettings } from "@/lib/collections/monitoring";
import { ACTION_LABELS, actionTypeLabel, type DiscoveryAction, MAIN_ACTION_TYPES, parseOffsets, VIDEO_POLICY_LABELS, type VideoPolicy, type WatchProfileOptions } from "@/lib/watch/automation";
import { CREDIT_ROLE_LABELS } from "@/lib/watch/sources";

const INHERIT = "inherit";
const ACTIONS = Object.keys(ACTION_LABELS) as DiscoveryAction[];
const ROLE_LABELS: Record<string, string | undefined> = CREDIT_ROLE_LABELS;
/** The playlist behaviours the server applies from a profile when someone subscribes (`playlists.PROFILE_BEHAVIOURS`). */
const PROFILE_PLAYLIST_BEHAVIOURS = ["notify", "discovery_playlist", "wishlist", "acquire"] as const;
type ProfilePlaylistBehaviour = (typeof PROFILE_PLAYLIST_BEHAVIOURS)[number];
const PLAYLIST_BEHAVIOUR_LABELS: Record<ProfilePlaylistBehaviour, string> = {
  notify: "Tell me what changes",
  discovery_playlist: "Keep a playlist of new finds",
  wishlist: "Add songs I don’t have to my wishlist",
  acquire: "Download songs I don’t have",
};
const KIND_LABELS: Record<string, string> = { official: "Official videos", lyric: "Lyric videos", acoustic: "Acoustic", live: "Live", visualizer: "Visualizers", alternate: "Alternate versions" };

function ActionSelect({ type, value, onChange }: { type: string; value: DiscoveryAction | undefined; onChange: (v: DiscoveryAction | undefined) => void }) {
  return (
    <LabelledSelect label={actionTypeLabel(type)}>
      {({ id }) => (
        <Select value={value ?? INHERIT} onValueChange={(v) => onChange(v === INHERIT ? undefined : (v as DiscoveryAction))}>
          <SelectTrigger id={id} className="w-full min-w-0" data-testid={`profile-action-${type}`}>
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={INHERIT}>Not set (inherited)</SelectItem>
            {ACTIONS.map((a) => (
              <SelectItem key={a} value={a}>
                {ACTION_LABELS[a]}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      )}
    </LabelledSelect>
  );
}

function Group({ title, description, children }: { title: string; description: string; children: ReactNode }) {
  return (
    <fieldset className="grid min-w-0 gap-4 rounded-xl border p-4" data-testid="profile-watch">
      <legend className="px-1 text-sm font-semibold">{title}</legend>
      <p className="-mt-2 text-[0.8rem] text-muted-foreground text-pretty">{description}</p>
      {children}
    </fieldset>
  );
}

export function WatchProfileFields({ settings, set, options, errors }: { settings: ProfileSettings; set: (patch: Partial<ProfileSettings>) => void; options: WatchProfileOptions | null | undefined; errors: Record<string, string> }) {
  const [offsetsText, setOffsetsText] = useState(Array.isArray(settings.reminder_offsets) ? settings.reminder_offsets.join(", ") : "");
  const [offsetsError, setOffsetsError] = useState<string | null>(null);
  const [regionsText, setRegionsText] = useState((settings.regions ?? []).join(", "));
  const [more, setMore] = useState(false);
  const actions = settings.actions ?? {};
  const known = options?.action_types ?? [...MAIN_ACTION_TYPES];
  const main = MAIN_ACTION_TYPES.filter((t) => known.includes(t));
  const shown = more ? known : [...main, ...known.filter((t) => !main.includes(t as (typeof MAIN_ACTION_TYPES)[number]) && actions[t])];
  const setAction = (type: string, action: DiscoveryAction | undefined) => {
    const next = { ...actions };
    if (action) next[type] = action;
    else delete next[type];
    set({ actions: Object.keys(next).length ? next : undefined });
  };
  const policies = (options?.video_policies ?? Object.keys(VIDEO_POLICY_LABELS)) as VideoPolicy[];
  const playlistChoices = PROFILE_PLAYLIST_BEHAVIOURS.filter((b) => (options?.playlist_behaviours ?? []).includes(b));
  return (
    <Group title="Sonara Watch" description="What happens to what Sonara Watch finds. Your permissions and the server’s limits always apply: an action never does more than the acquisition mode allows, and automatic acquisition needs the server to allow it.">
      <div className="grid gap-4 sm:grid-cols-2" data-testid="profile-watch-actions">
        {shown.map((type) => (
          <ActionSelect key={type} type={type} value={actions[type]} onChange={(v) => setAction(type, v)} />
        ))}
      </div>
      {known.length > main.length && (
        <button type="button" className="justify-self-start text-sm underline underline-offset-2" onClick={() => setMore((m) => !m)} aria-expanded={more}>
          {more ? "Fewer types" : "More types"}
        </button>
      )}
      <div className="grid gap-4 sm:grid-cols-2">
        <TriSelect label="Release reminders" value={settings.reminders} onChange={(v) => set({ reminders: v ?? undefined })} hint="Only releases with a known day get reminders." />
        <FormField label="Remind me (days before)" optional error={offsetsError ?? errors.reminder_offsets} hint="Up to five, such as 7, 1, 0 (0: on the day). Empty: inherited.">
          {(control) => (
            <Input
              {...control}
              value={offsetsText}
              inputMode="numeric"
              autoComplete="off"
              data-testid="profile-reminder-offsets"
              onChange={(e) => {
                setOffsetsText(e.target.value);
                const parsed = parseOffsets(e.target.value);
                setOffsetsError(parsed.error);
                set({ reminder_offsets: parsed.error ? [Number.NaN] : parsed.values });
              }}
            />
          )}
        </FormField>
        <LabelledSelect label="Music videos" hint="Music videos follow their own policy, apart from the audio.">
          {({ id, hintId }) => (
            <Select value={settings.video_policy ?? INHERIT} onValueChange={(v) => set({ video_policy: v === INHERIT ? undefined : (v as VideoPolicy) })}>
              <SelectTrigger id={id} aria-describedby={hintId} className="w-full min-w-0" data-testid="profile-video-policy">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={INHERIT}>Not set (inherited)</SelectItem>
                {policies.map((p) => (
                  <SelectItem key={p} value={p}>
                    {VIDEO_POLICY_LABELS[p] ?? p}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          )}
        </LabelledSelect>
        <FormField label="Refresh priority" optional error={errors.refresh_priority} hint="From −100 to 100. Among the artists due for a check, those whose profile ranks higher are checked first, so they go first when the request budget runs out. Labels, searches and other targets use their own priority.">
          {(control) => <NumberInput {...control} value={settings.refresh_priority ?? null} onValueChange={(v) => set({ refresh_priority: Number.isNaN(v) ? undefined : v })} />}
        </FormField>
        <FormField label="Regions" optional error={errors.regions} hint="Country codes such as GB, US. A release’s availability by region lists these first, before the regions in your Watch preferences.">
          {(control) => (
            <Input
              {...control}
              value={regionsText}
              autoComplete="off"
              onChange={(e) => {
                setRegionsText(e.target.value);
                const list = e.target.value
                  .split(/[\s,;]+/)
                  .map((r) => r.trim().toUpperCase())
                  .filter(Boolean);
                set({ regions: list.length ? [...new Set(list)] : undefined });
              }}
            />
          )}
        </FormField>
      </div>
      {(options?.video_kinds?.length ?? 0) > 0 && (
        <CheckboxGroup legend="Kinds of music video" options={(options?.video_kinds ?? []).map((k) => ({ value: k, label: KIND_LABELS[k] ?? actionTypeLabel(k) }))} value={settings.video_kinds ?? []} onChange={(v) => set({ video_kinds: v.length ? v : undefined })} />
      )}
      {(options?.collaboration_roles?.length ?? 0) > 0 && (
        <CheckboxGroup
          legend="Collaborations to propose"
          hint="Credit watches that use this profile only propose these roles (in the Discovery Inbox and notifications). None chosen: every role the watch follows."
          options={(options?.collaboration_roles ?? []).map((r) => ({ value: r, label: ROLE_LABELS[r] ?? actionTypeLabel(r) }))}
          value={settings.collaboration_roles ?? []}
          onChange={(v) => set({ collaboration_roles: v.length ? v : undefined })}
        />
      )}
      {playlistChoices.length > 0 && (
        <CheckboxGroup
          legend="When you subscribe to a playlist"
          hint="Applied when you subscribe (Imports, Subscriptions), within your limit of watched playlists; change it on each playlist in Watch afterwards. Downloads need the acquisition permission and go through the shared limit; without it, songs go to your wishlist."
          options={playlistChoices.map((b) => ({ value: b, label: PLAYLIST_BEHAVIOUR_LABELS[b] }))}
          value={(settings.playlist_behaviour ?? []).filter((b) => playlistChoices.includes(b as ProfilePlaylistBehaviour))}
          onChange={(v) => {
            // Behaviours this editor doesn't show (import, sync) are kept as they are.
            const kept = (settings.playlist_behaviour ?? []).filter((b) => !playlistChoices.includes(b as ProfilePlaylistBehaviour));
            const next = [...kept, ...v];
            set({ playlist_behaviour: next.length ? next : undefined });
          }}
          columns="sm:grid-cols-2"
          testId="profile-playlist-behaviour"
        />
      )}
    </Group>
  );
}

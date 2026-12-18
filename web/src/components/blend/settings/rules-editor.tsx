"use client";

/**
 * Sonara Blend (Phase 42), W1: editing a Blend's rules, used by New Blend and by a Blend's Settings. The few rules most
 * people change come first (`EssentialRules`: length, familiar or new, how often it's made again, clean music only);
 * everything else is under "More rules" (`MoreRules`), then voting (`VotingRules`), what each role may do
 * (`PermissionRules`, the owner only) and what the Blend asks people to share (`SharingRequest`). Every choice's words
 * come from `GET /blends/options`. `errors` are keyed by the draft's path (`settings.rules.length.value`).
 */
import { ChevronDown, X } from "lucide-react";
import { type ReactNode, useId, useState } from "react";
import { GenrePicker } from "@/components/metadata/genre-picker";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Slider } from "@/components/ui/slider";
import { Switch } from "@/components/ui/switch";
import type { BlendDetail, BlendOptions, BlendRules, BlendSettings } from "@/lib/blend/types";
import { cn } from "@/lib/utils";

export interface RulesProps {
  settings: BlendSettings;
  onChange: (next: BlendSettings) => void;
  options: BlendOptions;
  /** By the draft's path ("settings.rules.length.value"). */
  errors?: Record<string, string>;
  disabled?: boolean;
}

const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const HOURS = Array.from({ length: 24 }, (_, h) => ({ value: String(h), label: `${String(h).padStart(2, "0")}:00` }));
const DAYS = Array.from({ length: 31 }, (_, i) => ({ value: String(i + 1), label: i + 1 === 31 ? "31 (or the month’s last day)" : String(i + 1) }));
const DECADES = [1950, 1960, 1970, 1980, 1990, 2000, 2010, 2020];

const choices = (list: { id: string; label: string; description?: string }[]) => list.map((o) => ({ value: o.id, label: o.label, description: o.description || undefined }));
const describe = (list: { id: string; description?: string }[], id: string) => list.find((o) => o.id === id)?.description || undefined;

function Toggle({ title, description, checked, onChange, disabled, testId }: { title: ReactNode; description?: ReactNode; checked: boolean; onChange: (v: boolean) => void; disabled?: boolean; testId?: string }) {
  return <SwitchRow className="py-1.5" title={title} description={description} disabled={disabled} control={(p) => <Switch {...p} checked={checked} onCheckedChange={onChange} disabled={disabled} data-testid={testId} />} />;
}

function NumberField({ label, hint, value, onChange, error, suffix, disabled, testId }: { label: ReactNode; hint?: ReactNode; value: number | null; onChange: (v: number) => void; error?: string; suffix?: string; disabled?: boolean; testId?: string }) {
  return (
    <FormField label={label} hint={hint} error={error}>
      {(c) => <NumberInput {...c} value={value} onValueChange={onChange} suffix={suffix} disabled={disabled} data-testid={testId} className="max-w-48" />}
    </FormField>
  );
}

/** A number that may be "no limit" (null): a switch, then the number. */
function OptionalNumber({ title, description, value, start, onChange, label, hint, error, suffix, disabled }: { title: string; description?: string; value: number | null; start: number; onChange: (v: number | null) => void; label: string; hint?: string; error?: string; suffix?: string; disabled?: boolean }) {
  return (
    <div className="grid gap-2">
      <Toggle title={title} description={description} checked={value !== null} onChange={(on) => onChange(on ? start : null)} disabled={disabled} />
      {value !== null && <NumberField label={label} hint={hint} value={value} onChange={onChange} error={error} suffix={suffix} disabled={disabled} />}
    </div>
  );
}

function Group({ title, description, children }: { title: string; description?: ReactNode; children: ReactNode }) {
  const id = useId();
  return (
    <fieldset aria-labelledby={id} className="grid min-w-0 gap-3 border-t pt-4 first:border-t-0 first:pt-0">
      <div className="grid gap-0.5">
        <legend id={id} className="text-sm font-semibold">
          {title}
        </legend>
        {description && <p className="text-xs text-muted-foreground">{description}</p>}
      </div>
      {children}
    </fieldset>
  );
}

function useSetters({ settings, onChange }: Pick<RulesProps, "settings" | "onChange">) {
  const rules = (changes: Partial<BlendRules>) => onChange({ ...settings, rules: { ...settings.rules, ...changes } });
  const content = (changes: Partial<BlendRules["content"]>) => rules({ content: { ...settings.rules.content, ...changes } });
  return { rules, content, set: (changes: Partial<BlendSettings>) => onChange({ ...settings, ...changes }) };
}

/** How long, familiar or new, how often it's made again, clean music only. */
export function EssentialRules({ settings, onChange, options, errors = {}, disabled }: RulesProps) {
  const { rules, content, set } = useSetters({ settings, onChange });
  const r = settings.rules;
  const refresh = settings.refresh;
  const maxTracks = Math.min(500, options.limits.max_tracks);
  const familiarId = useId();
  return (
    <div className="grid gap-4" data-testid="blend-rules-essential">
      <div className="grid gap-3 sm:grid-cols-2">
        <FormField label="Length in" hint={r.length.unit === "tracks" ? `10 to ${maxTracks} tracks` : "30 to 1,440 minutes"}>
          {(c) => (
            <SelectField
              {...c}
              value={r.length.unit}
              onValueChange={(unit) => rules({ length: { unit, value: unit === "tracks" ? Math.min(r.length.value, maxTracks) : Math.max(30, Math.min(r.length.value * 3, 1440)) } })}
              options={[
                { value: "tracks", label: "Tracks" },
                { value: "minutes", label: "Minutes" },
              ]}
              disabled={disabled}
            />
          )}
        </FormField>
        <NumberField label={r.length.unit === "tracks" ? "Tracks" : "Minutes"} value={r.length.value} onChange={(value) => rules({ length: { ...r.length, value } })} error={errors["settings.rules.length.value"]} disabled={disabled} testId="blend-rule-length" />
      </div>
      <div className="grid gap-2">
        <p id={familiarId} className="text-sm font-medium">
          Familiar or new
        </p>
        <Slider
          min={0}
          max={100}
          step={5}
          value={[r.familiarity]}
          onValueChange={([v]) => rules({ familiarity: v ?? r.familiarity })}
          disabled={disabled}
          className="max-w-md"
          thumbProps={{ "aria-labelledby": familiarId, "aria-valuetext": `${r.familiarity}% music someone knows` }}
        />
        <p className="text-xs text-muted-foreground">
          {r.familiarity >= 95 ? "Only music someone here knows." : r.familiarity <= 5 ? "Only music nobody here knows yet." : `About ${r.familiarity}% music someone here knows, the rest new to everyone.`} It holds for each person’s part of the playlist, where there is enough.
        </p>
        {errors["settings.rules.familiarity"] && <p className="text-[0.8rem] text-destructive">{errors["settings.rules.familiarity"]}</p>}
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
        <FormField label="A new playlist" hint={refresh.cadence === "manual" ? "Only when someone asks for one." : "In the Blend’s time zone."}>
          {(c) => <SelectField {...c} value={refresh.cadence} onValueChange={(cadence) => set({ refresh: { ...refresh, cadence } })} options={choices(options.cadences)} disabled={disabled} />}
        </FormField>
        {refresh.cadence === "weekly" && (
          <FormField label="On">
            {(c) => <SelectField {...c} value={String(refresh.weekday)} onValueChange={(v) => set({ refresh: { ...refresh, weekday: Number(v) } })} options={WEEKDAYS.map((d, i) => ({ value: String(i), label: d }))} disabled={disabled} />}
          </FormField>
        )}
        {refresh.cadence === "monthly" && (
          <FormField label="On day">
            {(c) => <SelectField {...c} value={String(refresh.day)} onValueChange={(v) => set({ refresh: { ...refresh, day: Number(v) } })} options={DAYS} disabled={disabled} />}
          </FormField>
        )}
        {refresh.cadence !== "manual" && (
          <FormField label="Around">
            {(c) => <SelectField {...c} value={String(refresh.hour)} onValueChange={(v) => set({ refresh: { ...refresh, hour: Number(v) } })} options={HOURS} disabled={disabled} />}
          </FormField>
        )}
      </div>
      <Toggle title="Clean music only" description="Explicit tracks stay out; a clean version is used where there is one." checked={r.content.explicit === "clean_only"} onChange={(on) => content({ explicit: on ? "clean_only" : "any" })} disabled={disabled} testId="blend-rule-clean" />
    </div>
  );
}

/** Everything else about how the playlist is made. */
export function MoreRules({ settings, onChange, options, errors = {}, disabled, labels, type, open, onOpenChange }: RulesProps & { labels?: BlendDetail["labels"]; type: string; open?: boolean; onOpenChange?: (open: boolean) => void }) {
  const { rules, content, set } = useSetters({ settings, onChange });
  const [own, setOwn] = useState(false);
  const shown = open ?? own;
  const toggle = onOpenChange ?? setOwn;
  const r = settings.rules;
  const refresh = settings.refresh;
  const hasError = Object.keys(errors).some((k) => k.startsWith("settings.") && !["settings.rules.length.value", "settings.rules.familiarity"].includes(k));
  const genreError = errors["settings.rules.content.genres.include"];
  return (
    <Collapsible open={shown || hasError || (type === "genre" && r.content.genres.include.length === 0)} onOpenChange={toggle} className="grid gap-3">
      <CollapsibleTrigger asChild>
        <button type="button" className="inline-flex min-h-6 w-fit items-center gap-1 rounded-sm text-sm font-medium outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring" data-testid="blend-more-rules">
          <ChevronDown className={cn("size-4 transition-transform duration-150 motion-reduce:transition-none", shown && "rotate-180")} aria-hidden />
          More rules
        </button>
      </CollapsibleTrigger>
      <CollapsibleContent className="grid gap-5 rounded-xl border bg-background/40 p-3 sm:p-4">
        <Group title="How it’s made">
          <FormField label="Mode" hint={describe(options.modes, settings.mode)}>
            {(c) => <SelectField {...c} value={settings.mode} onValueChange={(mode) => set({ mode })} options={choices(options.modes)} disabled={disabled} />}
          </FormField>
          {settings.mode === "custom" && (
            <div className="grid gap-2">
              <p className="text-sm font-medium">Where tracks come from</p>
              <p className="text-xs text-muted-foreground">How much each source counts, from 0 (not used) to 10.</p>
              <div className="grid gap-3 sm:grid-cols-3">
                {options.pools.map((pool) => (
                  <NumberField key={pool.id} label={pool.label} value={r.pools[pool.id] ?? 0} onChange={(v) => rules({ pools: { ...r.pools, [pool.id]: v } })} error={errors[`settings.rules.pools.${pool.id}`]} disabled={disabled} />
                ))}
              </div>
              {errors["settings.rules.pools"] && <p className="text-[0.8rem] text-destructive" role="alert">{errors["settings.rules.pools"]}</p>}
            </div>
          )}
          <FormField label="How people count" hint={describe(options.weightings, settings.weighting)}>
            {(c) => <SelectField {...c} value={settings.weighting} onValueChange={(weighting) => set({ weighting })} options={choices(options.weightings)} disabled={disabled} />}
          </FormField>
          <Toggle title="Music nobody here knows yet" description="Off: only music someone in the Blend already knows." checked={r.allow_unfamiliar} onChange={(allow_unfamiliar) => rules({ allow_unfamiliar })} disabled={disabled} />
          {errors["settings.rules.allow_unfamiliar"] && <p className="text-[0.8rem] text-destructive" role="alert">{errors["settings.rules.allow_unfamiliar"]}</p>}
          <Toggle title="Music that connects tastes" description="Tracks between what different people like." checked={r.bridges} onChange={(bridges) => rules({ bridges })} disabled={disabled} />
          {options.limits.external_discovery && (
            <Toggle title="Music from outside the library" description="Suggestions found through this server’s music services; nothing is downloaded by itself." checked={r.external_discoveries} onChange={(external_discoveries) => rules({ external_discoveries })} disabled={disabled} />
          )}
          <FormField label="Who can play the tracks" hint={describe(options.availability, r.availability)}>
            {(c) => <SelectField {...c} value={r.availability} onValueChange={(availability) => rules({ availability })} options={choices(options.availability)} disabled={disabled} />}
          </FormField>
          <FormField label="Order" hint={describe(options.orders, r.order)}>
            {(c) => <SelectField {...c} value={r.order} onValueChange={(order) => rules({ order })} options={choices(options.orders)} disabled={disabled} />}
          </FormField>
        </Group>

        <Group title="Variety">
          <div className="grid gap-3 sm:grid-cols-2">
            <NumberField label="Tracks per artist, at most" value={r.artist_max} onChange={(artist_max) => rules({ artist_max })} error={errors["settings.rules.artist_max"]} disabled={disabled} hint="1 to 100" />
            <NumberField label="Tracks per album, at most" value={r.album_max} onChange={(album_max) => rules({ album_max })} error={errors["settings.rules.album_max"]} disabled={disabled} hint="1 to 100" />
            <NumberField label="Days before a track that left comes back" value={r.no_repeat_days} onChange={(no_repeat_days) => rules({ no_repeat_days })} error={errors["settings.rules.no_repeat_days"]} disabled={disabled} hint="0 to 365" suffix="days" />
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <NumberField label="New tracks with a refresh, at least" value={r.turnover.min} onChange={(min) => rules({ turnover: { ...r.turnover, min } })} error={errors["settings.rules.turnover.min"]} disabled={disabled} suffix="%" hint="Pinned tracks always stay." />
            <NumberField label="New tracks with a refresh, at most" value={r.turnover.max} onChange={(max) => rules({ turnover: { ...r.turnover, max } })} error={errors["settings.rules.turnover.max"]} disabled={disabled} suffix="%" />
          </div>
          <Toggle title="One version of each song" description="Off: a live version and the studio one may both be in it." checked={r.versions.one_per_work} onChange={(one_per_work) => rules({ versions: { ...r.versions, one_per_work } })} disabled={disabled} />
          {r.versions.one_per_work && (
            <Toggle
              title="Two versions when people clearly prefer different ones"
              description="Off: the version the group as a whole prefers."
              checked={r.versions.choice === "both"}
              onChange={(on) => rules({ versions: { ...r.versions, choice: on ? "both" : "collective" } })}
              disabled={disabled}
            />
          )}
          {r.versions.exclude.length > 0 && <Removable title="Versions left out" items={r.versions.exclude.map((v) => ({ id: v, label: v }))} onRemove={(v) => rules({ versions: { ...r.versions, exclude: r.versions.exclude.filter((x) => x !== v) } })} disabled={disabled} />}
        </Group>

        <Group title="What’s in it" description={type === "genre" ? "A Genre Blend needs at least one genre." : undefined}>
          <FormField label="Only these genres" hint="Empty: any genre." error={genreError}>
            {(c) => <GenrePicker id={c.id} value={r.content.genres.include} onChange={(include) => content({ genres: { ...r.content.genres, include } })} max={50} label="genres to include" invalid={!!genreError} describedBy={c["aria-describedby"]} exclude={r.content.genres.exclude} />}
          </FormField>
          <FormField label="Leave out these genres">
            {(c) => <GenrePicker id={c.id} value={r.content.genres.exclude} onChange={(exclude) => content({ genres: { ...r.content.genres, exclude } })} max={100} label="genres to leave out" describedBy={c["aria-describedby"]} exclude={r.content.genres.include} />}
          </FormField>
          <fieldset className="grid gap-2" disabled={disabled}>
            <legend className="text-sm font-medium">Decades</legend>
            <p className="text-xs text-muted-foreground">None chosen: any decade.</p>
            <div className="flex flex-wrap gap-x-4 gap-y-2">
              {DECADES.map((d) => (
                <label key={d} className="flex min-h-6 items-center gap-1.5 text-sm">
                  <input
                    type="checkbox"
                    className="size-4 accent-[var(--foreground)]"
                    checked={r.content.decades.includes(d)}
                    onChange={(e) => content({ decades: e.target.checked ? [...r.content.decades, d].sort((a, b) => a - b) : r.content.decades.filter((x) => x !== d) })}
                  />
                  {d}s
                </label>
              ))}
            </div>
          </fieldset>
          {r.content.artists_exclude.length > 0 && (
            <Removable
              title="Artists left out"
              items={r.content.artists_exclude.map((id) => ({ id, label: labels?.artists[id] ?? "An artist no longer in the library" }))}
              onRemove={(id) => content({ artists_exclude: r.content.artists_exclude.filter((x) => x !== id) })}
              disabled={disabled}
            />
          )}
          {(r.content.languages.include.length > 0 || r.content.languages.exclude.length > 0) && (
            <Removable
              title="Languages"
              items={[...r.content.languages.include.map((l) => ({ id: `+${l}`, label: `Only ${l}` })), ...r.content.languages.exclude.map((l) => ({ id: `-${l}`, label: `Not ${l}` }))]}
              onRemove={(id) => content({ languages: { include: r.content.languages.include.filter((l) => `+${l}` !== id), exclude: r.content.languages.exclude.filter((l) => `-${l}` !== id) } })}
              disabled={disabled}
            />
          )}
          <OptionalNumber
            title="Only recently added music"
            description="Tracks added to the library within a number of days."
            value={r.max_track_age_days}
            start={90}
            onChange={(max_track_age_days) => rules({ max_track_age_days })}
            label="Added within"
            suffix="days"
            hint="1 to 36,500"
            error={errors["settings.rules.max_track_age_days"]}
            disabled={disabled}
          />
          <OptionalNumber
            title="Look back at earlier years"
            description="Music from these years of everyone’s listening and of releases."
            value={r.nostalgia?.from_year ?? (r.nostalgia ? 1900 : null)}
            start={new Date().getFullYear() - 10}
            onChange={(from_year) => rules({ nostalgia: from_year === null ? null : { from_year, to_year: r.nostalgia?.to_year ?? null } })}
            label="From the year"
            hint="1900 to 2100"
            error={errors["settings.rules.nostalgia.from_year"]}
            disabled={disabled}
          />
          {r.nostalgia && (
            <NumberField
              label="To the year (empty: until now)"
              value={r.nostalgia.to_year}
              onChange={(v) => rules({ nostalgia: { from_year: r.nostalgia?.from_year ?? null, to_year: Number.isNaN(v) ? null : v } })}
              error={errors["settings.rules.nostalgia.to_year"]}
              disabled={disabled}
            />
          )}
        </Group>

        <Group title="Sound" description="Only for tracks whose sound was analyzed; empty: no limit.">
          <div className="grid gap-3 sm:grid-cols-2">
            <NumberField label="Energy, at least" value={r.sound.energy_min} onChange={(v) => rules({ sound: { ...r.sound, energy_min: Number.isNaN(v) ? null : v } })} suffix="%" error={errors["settings.rules.sound.energy_min"]} disabled={disabled} />
            <NumberField label="Danceability, at least" value={r.sound.danceability_min} onChange={(v) => rules({ sound: { ...r.sound, danceability_min: Number.isNaN(v) ? null : v } })} suffix="%" error={errors["settings.rules.sound.danceability_min"]} disabled={disabled} />
            <NumberField label="Tempo, at least" value={r.sound.bpm_min} onChange={(v) => rules({ sound: { ...r.sound, bpm_min: Number.isNaN(v) ? null : v } })} suffix="BPM" hint="40 to 250" error={errors["settings.rules.sound.bpm_min"]} disabled={disabled} />
            <NumberField label="Tempo, at most" value={r.sound.bpm_max} onChange={(v) => rules({ sound: { ...r.sound, bpm_max: Number.isNaN(v) ? null : v } })} suffix="BPM" hint="40 to 250" error={errors["settings.rules.sound.bpm_max"]} disabled={disabled} />
          </div>
        </Group>

        <Group title="Made again by itself when">
          <Toggle title="Someone joins" checked={refresh.on_join} onChange={(on_join) => set({ refresh: { ...refresh, on_join } })} disabled={disabled} />
          <Toggle title="Someone leaves" checked={refresh.on_leave} onChange={(on_leave) => set({ refresh: { ...refresh, on_leave } })} disabled={disabled} />
          <Toggle title="Someone’s taste changed a lot" checked={refresh.on_taste_change} onChange={(on_taste_change) => set({ refresh: { ...refresh, on_taste_change } })} disabled={disabled} />
          <Toggle title="New music arrives in the library" checked={refresh.on_new_music} onChange={(on_new_music) => set({ refresh: { ...refresh, on_new_music } })} disabled={disabled} />
          <p className="text-xs text-muted-foreground">Never more often than every {options.limits.min_interval_hours.toLocaleString("en-US")} hours (this server’s limit).</p>
        </Group>

        <Group title="Collections" description="Where this Blend’s tracks can be kept.">
          <Toggle title="Keep shared favorites" checked={settings.library.fill_shared_favorites} onChange={(fill_shared_favorites) => set({ library: { ...settings.library, fill_shared_favorites } })} disabled={disabled} />
          <Toggle title="Keep discoveries" checked={settings.library.fill_discoveries} onChange={(fill_discoveries) => set({ library: { ...settings.library, fill_discoveries } })} disabled={disabled} />
          <Toggle title="Keep tracks that left in an archive" checked={settings.library.fill_archive} onChange={(fill_archive) => set({ library: { ...settings.library, fill_archive } })} disabled={disabled} />
        </Group>
      </CollapsibleContent>
    </Collapsible>
  );
}

function Removable({ title, items, onRemove, disabled }: { title: string; items: { id: string; label: string }[]; onRemove: (id: string) => void; disabled?: boolean }) {
  return (
    <div className="grid gap-1.5">
      <p className="text-sm font-medium">{title}</p>
      <ul className="flex flex-wrap gap-1.5">
        {items.map((item) => (
          <li key={item.id} className="inline-flex items-center gap-1 rounded-full border bg-background py-0.5 pr-0.5 pl-2.5 text-xs">
            {item.label}
            <Button type="button" variant="ghost" size="icon-xs" className="size-6 rounded-full" onClick={() => onRemove(item.id)} disabled={disabled} aria-label={`Remove ${item.label}`}>
              <X aria-hidden />
            </Button>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** Voting: whether people vote, what a veto needs, on what, and for how long. */
export function VotingRules({ settings, onChange, options, errors = {}, disabled }: RulesProps) {
  const voting = settings.voting;
  const set = (changes: Partial<BlendSettings["voting"]>) => onChange({ ...settings, voting: { ...voting, ...changes } });
  return (
    <div className="grid gap-3" data-testid="blend-rules-voting">
      <Toggle title="People vote on tracks" description="Likes and dislikes steer the next playlists." checked={voting.enabled} onChange={(enabled) => set({ enabled })} disabled={disabled} />
      {voting.enabled && (
        <>
          <FormField label="Vetoes and approval" hint={describe(options.veto_rules, voting.rule)}>
            {(c) => <SelectField {...c} value={voting.rule} onValueChange={(rule) => set({ rule })} options={choices(options.veto_rules)} disabled={disabled} />}
          </FormField>
          {voting.rule === "threshold" && (
            <div className="grid gap-3 sm:grid-cols-2">
              <NumberField label="This many against it" value={voting.threshold.value} onChange={(value) => set({ threshold: { ...voting.threshold, value } })} error={errors["settings.voting.threshold.value"]} disabled={disabled} />
              <FormField label="Counted in">
                {(c) => (
                  <SelectField
                    {...c}
                    value={voting.threshold.unit}
                    onValueChange={(unit) => set({ threshold: { ...voting.threshold, unit } })}
                    options={[
                      { value: "votes", label: "Votes" },
                      { value: "percent", label: "Percent of the people who vote" },
                    ]}
                    disabled={disabled}
                  />
                )}
              </FormField>
            </div>
          )}
          <FormField label="Votes decide on">
            {(c) => (
              <SelectField
                {...c}
                value={voting.applies_to}
                onValueChange={(applies_to) => set({ applies_to })}
                options={[
                  { value: "suggestions", label: "Suggestions" },
                  { value: "discoveries", label: "Suggestions and discoveries" },
                  { value: "everything", label: "Every track" },
                ]}
                disabled={disabled}
              />
            )}
          </FormField>
          <NumberField label="Days a vote stays open" value={voting.open_days} onChange={(open_days) => set({ open_days })} error={errors["settings.voting.open_days"]} hint="1 to 90" suffix="days" disabled={disabled} />
          <Toggle title="Vetoes without names" description="Nobody sees who vetoed a track." checked={voting.anonymous_vetoes} onChange={(anonymous_vetoes) => set({ anonymous_vetoes })} disabled={disabled} />
        </>
      )}
    </div>
  );
}

/** The parts of the role matrix the owner may change (`settings.permissions`). */
export function PermissionRules({ settings, onChange, options, disabled }: RulesProps) {
  const roleLabel = (id: string) => options.roles.find((r) => r.id === id)?.label ?? id;
  const needLabel = (id: string) => options.needs.find((n) => n.id === id)?.label ?? id;
  const roles = Object.entries(settings.permissions);
  return (
    <div className="grid gap-4" data-testid="blend-rules-permissions">
      {roles.map(([role, needs]) => (
        <fieldset key={role} className="grid gap-1" disabled={disabled}>
          <legend className="text-sm font-semibold">{roleLabel(role)}</legend>
          {Object.entries(needs).map(([need, on]) => (
            <Toggle key={need} title={needLabel(need)} checked={on} onChange={(v) => onChange({ ...settings, permissions: { ...settings.permissions, [role]: { ...needs, [need]: v } } })} disabled={disabled} />
          ))}
        </fieldset>
      ))}
      <p className="text-xs text-muted-foreground">The owner may always do everything. Only the owner changes what roles may do.</p>
    </div>
  );
}

/** What the Blend asks people to share (`settings.sharing_request`). Asking for more makes everyone confirm again. */
export function SharingRequest({ settings, onChange, options, disabled, before }: RulesProps & { before?: BlendSettings["sharing_request"] }) {
  const asked = settings.sharing_request;
  const more = before ? options.switches.filter((s) => asked[s.id] === true && before[s.id] !== true) : [];
  return (
    <div className="grid gap-2" data-testid="blend-rules-sharing">
      <ul className="divide-y">
        {options.switches.map((s) => (
          <li key={s.id}>
            <Toggle title={s.label} description={s.description} checked={asked[s.id] === true} onChange={(v) => onChange({ ...settings, sharing_request: { ...asked, [s.id]: v } })} disabled={disabled} />
          </li>
        ))}
      </ul>
      {more.length > 0 && (
        <p className="rounded-lg border border-amber-500/40 bg-amber-500/5 p-3 text-sm" role="status" data-testid="blend-asks-more">
          You ask for more ({more.map((s) => s.label.toLowerCase()).join(", ")}). Everyone in the Blend is asked to confirm; until they do, they keep sharing only what they agreed to. Nobody’s switches change by themselves.
        </p>
      )}
    </div>
  );
}

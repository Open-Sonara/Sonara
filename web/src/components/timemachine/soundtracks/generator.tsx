"use client";

/**
 * Sonara Time Machine (Phase 41), W1: make a soundtrack (`/time-machine/soundtracks/new`,
 * `POST /timemachine/mixes/generate`). A strategy (most played, favorites then, first known listens, forgotten
 * favorites, an artist's journey, the order played, …), up to six periods (none: all your history), the length and
 * every option the API takes, each with its range. Suggestions are opt-in and always labelled as suggestions, never as
 * memories. The seed makes a soundtrack repeatable: the same seed and settings make the same soundtrack from the same
 * history. Large soundtracks are made in the background; the soundtrack's page shows the progress.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Dices, Plus, Sparkles, X } from "lucide-react";
import { useRouter, useSearchParams } from "next/navigation";
import { type ReactNode, useId, useState } from "react";
import { toast } from "sonner";
import { SingleSelect } from "@/components/smart/single-select";
import { PeriodPicker } from "@/components/timemachine/shared/period-picker";
import { TimeMachineOff } from "@/components/timemachine/time-machine-shell";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { searchApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { disabledReason, retryUnlessDisabled, timeMachineApi, timeMachineKeys } from "@/lib/timemachine/api";
import { buildMixConfig, defaultDraft, generatedMixId, isJobAccepted, isOrdered, JOURNEYS, MAX_TRACKS, MIX_RANGES, type MixDraft, mixesApi, mixPath, RECOMMENDATION_MODES, STRATEGIES, type Strategy } from "@/lib/timemachine/mixes";
import { newSeed } from "@/lib/timemachine/periods";
import { SUBSTITUTION_MODES } from "@/lib/timemachine/settings";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";

const SORTS: { value: MixDraft["sort"]; label: string }[] = [
  { value: "plays", label: "Most played first" },
  { value: "listened", label: "Longest listened first" },
  { value: "first", label: "First played first" },
  { value: "last", label: "Last played first" },
  { value: "random", label: "Random (from the seed)" },
];

const SHUFFLES: { value: MixDraft["shuffle"]; label: string }[] = [
  { value: "none", label: "Keep the strategy’s order" },
  { value: "shuffle", label: "Shuffle (from the seed)" },
  { value: "spread_artists", label: "Shuffle and spread artists apart" },
];

function Check({ checked, onChange, label, hint, testId, disabled }: { checked: boolean; onChange: (v: boolean) => void; label: string; hint?: string; testId?: string; disabled?: boolean }) {
  const id = useId();
  return (
    <div className="flex items-start gap-2">
      <Checkbox id={id} checked={checked} onCheckedChange={(v) => onChange(v === true)} aria-describedby={hint ? `${id}-hint` : undefined} data-testid={testId} disabled={disabled} className="mt-0.5" />
      <div className="grid gap-0.5">
        <Label htmlFor={id} className="text-sm font-normal">
          {label}
        </Label>
        {hint && (
          <p id={`${id}-hint`} className="text-xs text-muted-foreground">
            {hint}
          </p>
        )}
      </div>
    </div>
  );
}

function Num({ label, value, onChange, range, error, hint, suffix, testId, placeholder }: { label: string; value: number | null; onChange: (v: number | null) => void; range: readonly [number, number]; error?: string; hint?: ReactNode; suffix?: string; testId?: string; placeholder?: string }) {
  return (
    <FormField label={label} error={error} hint={hint ?? `${range[0].toLocaleString("en-US")}–${range[1].toLocaleString("en-US")}`}>
      {(control) => <NumberInput {...control} value={value} onValueChange={(v) => onChange(Number.isNaN(v) ? null : v)} suffix={suffix} data-testid={testId} placeholder={placeholder} />}
    </FormField>
  );
}

function ArtistPicker({ value, name, onChange, error }: { value: string | null; name: string | null; onChange: (id: string, name: string) => void; error?: string }) {
  const [query, setQuery] = useState("");
  const q = useDebouncedValue(query.trim(), 250);
  const found = useQuery({ queryKey: ["search", "timemachine-artist", q], queryFn: ({ signal }) => searchApi.search(q, 15, signal), enabled: q.length > 0 });
  const options = (found.data?.artists ?? []).map((a) => ({ value: a.id, label: a.name }));
  return (
    <div className="grid gap-1.5">
      <span className="text-sm font-medium">Artist</span>
      <SingleSelect value={value} onChange={(id, option) => onChange(id, option.label)} options={options} placeholder="Search for an artist" label="Artist" selectedLabel={name ?? undefined} loading={found.isFetching} onQueryChange={setQuery} emptyText={q ? "No artist matches." : "Type to search."} invalid={Boolean(error)} nameWithValue />
      {error && (
        <p className="text-[0.8rem] text-destructive" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}

export function MixGenerator() {
  const params = useSearchParams();
  const router = useRouter();
  const queryClient = useQueryClient();
  const initialPeriod = params.get("period");
  const initialStrategy = STRATEGIES.some((s) => s.value === params.get("strategy")) ? (params.get("strategy") as Strategy) : "most_played";
  const [draft, setDraft] = useState<MixDraft>(() => defaultDraft(initialStrategy, initialPeriod ? [initialPeriod] : []));
  const [pickers, setPickers] = useState<{ key: number; spec: string | null }[]>(() => (initialPeriod ? [{ key: 0, spec: initialPeriod }] : []));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const periods = useQuery({ queryKey: timeMachineKeys.periods, queryFn: timeMachineApi.periods, retry: retryUnlessDisabled, staleTime: 60_000 });
  const set = <K extends keyof MixDraft>(key: K, value: MixDraft[K]) => setDraft((d) => ({ ...d, [key]: value }));
  const setForgotten = (key: keyof MixDraft["forgotten"], value: number | null) => setDraft((d) => ({ ...d, forgotten: { ...d.forgotten, [key]: value } }));
  const syncPeriods = (next: { key: number; spec: string | null }[]) => {
    setPickers(next);
    set("periods", next.map((p) => p.spec).filter((s): s is string => Boolean(s)));
  };

  const generate = useMutation({
    mutationFn: (config: ReturnType<typeof buildMixConfig>["config"]) => mixesApi.generate(config),
    onSuccess: (result) => {
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.mixes });
      const id = generatedMixId(result);
      toast.success(isJobAccepted(result) ? "Making your soundtrack in the background" : "Soundtrack made");
      if (id) router.push(mixPath(id));
    },
    onError: (e) => {
      if (isApiError(e) && Object.keys(e.fieldErrors).length) {
        setErrors(e.fieldErrors);
        toast.error("Some settings need another look.");
      } else toast.error(errorMessage(e, "Couldn’t make the soundtrack."));
    },
  });

  if (periods.isError && disabledReason(periods.error)) return <TimeMachineOff reason={disabledReason(periods.error)!} />;

  const strategy = STRATEGIES.find((s) => s.value === draft.strategy)!;
  const ordered = isOrdered(draft);
  const forgottenRule = draft.strategy === "forgotten_favorites" || draft.include_forgotten;
  const errorList = Object.entries(errors);
  return (
    <form
      className="grid min-w-0 gap-6"
      noValidate
      data-testid="mix-generator"
      onSubmit={(e) => {
        e.preventDefault();
        const built = buildMixConfig(draft, periods.data?.today);
        setErrors(built.errors);
        if (Object.keys(built.errors).length) return;
        generate.mutate(built.config);
      }}
    >
      <div className="grid gap-1">
        <h2 className="text-lg font-semibold tracking-tight">Make a soundtrack</h2>
        <p className="text-sm text-muted-foreground">A playlist from your listening history. It’s kept as a snapshot that never changes; you can make it again any time.</p>
      </div>

      {errorList.length > 0 && (
        <div role="alert" className="rounded-xl border border-destructive/40 bg-destructive/5 p-3 text-sm" data-testid="mix-errors">
          <p className="font-medium">Some settings need another look:</p>
          <ul className="mt-1 list-disc pl-5">
            {errorList.map(([field, message]) => (
              <li key={field}>{message}</li>
            ))}
          </ul>
        </div>
      )}

      <fieldset className="grid gap-2">
        <legend className="mb-2 text-sm font-semibold">What to choose</legend>
        <div className="grid gap-2 sm:grid-cols-2">
          {STRATEGIES.map((s) => {
            const id = `strategy-${s.value}`;
            return (
              <label key={s.value} htmlFor={id} className="flex cursor-pointer items-start gap-2 rounded-xl border border-border/70 bg-muted/20 p-3 has-[:checked]:border-foreground has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring">
                <input id={id} type="radio" name="strategy" value={s.value} checked={draft.strategy === s.value} onChange={() => set("strategy", s.value)} className="mt-1 size-4 accent-[var(--foreground)]" data-testid={`mix-strategy-${s.value}`} />
                <span className="grid gap-0.5">
                  <span className="text-sm font-medium">{s.label}</span>
                  <span className="text-xs text-muted-foreground">{s.description}</span>
                </span>
              </label>
            );
          })}
        </div>
      </fieldset>

      {draft.strategy !== "on_this_day" && (
        <fieldset className="grid gap-3">
          <legend className="mb-1 text-sm font-semibold">When</legend>
          {pickers.length === 0 && <p className="text-sm text-muted-foreground">All your listening history. Add periods to choose from them only.</p>}
          {pickers.map((p, i) => (
            <div key={p.key} className="flex flex-wrap items-start gap-2 rounded-xl border border-border/70 p-3">
              <PeriodPicker value={p.spec} onChange={(spec) => syncPeriods(pickers.map((x) => (x.key === p.key ? { ...x, spec } : x)))} label={`Period ${i + 1}`} className="min-w-0 flex-1" testId={`mix-period-${i}`} />
              <Button type="button" variant="ghost" size="sm" onClick={() => syncPeriods(pickers.filter((x) => x.key !== p.key))} aria-label={`Remove period ${i + 1}`}>
                <X aria-hidden /> Remove
              </Button>
            </div>
          ))}
          {errors.periods && <p className="text-sm text-destructive">{errors.periods}</p>}
          {pickers.length < 6 && (
            <div>
              <Button type="button" variant="outline" size="sm" onClick={() => syncPeriods([...pickers, { key: (pickers.at(-1)?.key ?? -1) + 1, spec: null }])} data-testid="mix-add-period">
                <Plus aria-hidden /> Add a period
              </Button>
            </div>
          )}
        </fieldset>
      )}

      {draft.strategy === "artist_journey" && (
        <fieldset className="grid gap-3 sm:grid-cols-2">
          <legend className="mb-1 text-sm font-semibold">The journey</legend>
          <ArtistPicker value={draft.artist_id} name={draft.artist_name} onChange={(id, name) => setDraft((d) => ({ ...d, artist_id: id, artist_name: name }))} error={errors.artist_id} />
          <FormField label="Which part" hint={JOURNEYS.find((j) => j.value === draft.journey)?.description}>
            {(control) => <SelectField {...control} value={draft.journey} onValueChange={(v) => set("journey", v)} options={JOURNEYS} />}
          </FormField>
        </fieldset>
      )}

      {draft.strategy === "custom" && (
        <FormField label="Order" className="max-w-sm">
          {(control) => <SelectField {...control} value={draft.sort} onValueChange={(v) => set("sort", v)} options={SORTS} />}
        </FormField>
      )}

      {draft.strategy === "on_this_day" && (
        <fieldset className="grid gap-3 sm:grid-cols-3">
          <legend className="mb-1 text-sm font-semibold">The date</legend>
          <FormField label="Date" hint="Empty: the day it’s made" error={errors.day}>
            {(control) => <Input {...control} type="date" value={draft.day} max={periods.data?.today} onChange={(e) => set("day", e.target.value)} />}
          </FormField>
          <Num label="Days either side" value={draft.window} onChange={(v) => set("window", v)} range={MIX_RANGES.window} error={errors.window} hint="0–7; empty: your setting" />
          <div className="self-end pb-2">
            <Check checked={draft.include_nearby} onChange={(v) => set("include_nearby", v)} label="Include the days around it" />
          </div>
        </fieldset>
      )}

      {forgottenRule && (
        <fieldset className="grid gap-3 sm:grid-cols-3">
          <legend className="mb-1 text-sm font-semibold">Forgotten favorites</legend>
          <p className="text-xs text-muted-foreground sm:col-span-3">Empty fields use your Time Machine settings.</p>
          <Num label="Played at least" value={draft.forgotten.min_plays} onChange={(v) => setForgotten("min_plays", v)} range={MIX_RANGES["forgotten.min_plays"]} error={errors["forgotten.min_plays"]} suffix="times" />
          <Num label="Not played for" value={draft.forgotten.min_days_since} onChange={(v) => setForgotten("min_days_since", v)} range={MIX_RANGES["forgotten.min_days_since"]} error={errors["forgotten.min_days_since"]} suffix="days" />
          <Num label="Recent plays allowed" value={draft.forgotten.max_recent_plays} onChange={(v) => setForgotten("max_recent_plays", v)} range={MIX_RANGES["forgotten.max_recent_plays"]} error={errors["forgotten.max_recent_plays"]} />
          <Num label="“Recent” means the last" value={draft.forgotten.recent_days} onChange={(v) => setForgotten("recent_days", v)} range={MIX_RANGES["forgotten.recent_days"]} error={errors["forgotten.recent_days"]} suffix="days" />
          <FormField label="Artists">
            {(control) => (
              <SelectField
                {...control}
                value={draft.artist_scope}
                onValueChange={(v) => set("artist_scope", v)}
                options={[
                  { value: "all", label: "Any artist" },
                  { value: "previous_favorites", label: "Artists you played a lot then" },
                ]}
              />
            )}
          </FormField>
          <div className="grid content-end gap-2 pb-2">
            <Check checked={draft.rediscovered} onChange={(v) => set("rediscovered", v)} label="Only ones you’ve played again recently" />
          </div>
          {draft.rediscovered && <Num label="“Again recently” means the last" value={draft.forgotten.rediscovered_days} onChange={(v) => setForgotten("rediscovered_days", v)} range={MIX_RANGES["forgotten.rediscovered_days"]} error={errors["forgotten.rediscovered_days"]} suffix="days" />}
        </fieldset>
      )}

      <fieldset className="grid gap-3 sm:grid-cols-3">
        <legend className="mb-1 text-sm font-semibold">Length</legend>
        <Num label="At most" value={draft.max_tracks} onChange={(v) => set("max_tracks", v ?? Number.NaN)} range={[1, MAX_TRACKS]} error={errors.max_tracks} suffix="tracks" testId="mix-max-tracks" />
        <Num label="About" value={draft.target_minutes} onChange={(v) => set("target_minutes", v)} range={MIX_RANGES.target_minutes} error={errors.target_minutes} suffix="minutes" hint="Optional, 1–6,000" />
        <FormField label="Name" hint="Optional: empty names it after the strategy and periods" error={errors.name}>
          {(control) => <Input {...control} value={draft.name} onChange={(e) => set("name", e.target.value)} maxLength={220} data-testid="mix-name" />}
        </FormField>
      </fieldset>

      <details className="rounded-xl border border-border/70 p-3 sm:p-4">
        <summary className="cursor-pointer text-sm font-semibold outline-none focus-visible:ring-2 focus-visible:ring-ring">More options</summary>
        <div className="mt-4 grid gap-5">
          <div className="grid gap-3 sm:grid-cols-3">
            <Num label="Played at least" value={draft.min_plays} onChange={(v) => set("min_plays", v)} range={MIX_RANGES.min_plays} error={errors.min_plays} suffix="times" hint="In the periods; optional" />
            <Num label="Listened at least" value={draft.min_listened_minutes} onChange={(v) => set("min_listened_minutes", v)} range={MIX_RANGES.min_listened_minutes} error={errors.min_listened_minutes} suffix="min" hint="In the periods; optional" />
            <Num label="Leave out what I played in the last" value={draft.exclude_recent_days} onChange={(v) => set("exclude_recent_days", v)} range={MIX_RANGES.exclude_recent_days} error={errors.exclude_recent_days} suffix="days" hint="0–3,650; optional" />
            <Num label="At most per artist" value={draft.artist_max} onChange={(v) => set("artist_max", v)} range={MIX_RANGES.artist_max} error={errors.artist_max} hint="Optional" />
            <Num label="At most per album" value={draft.album_max} onChange={(v) => set("album_max", v)} range={MIX_RANGES.album_max} error={errors.album_max} hint="Optional" />
            <Num label="Genre variety" value={draft.genre_diversity} onChange={(v) => set("genre_diversity", v ?? 0)} range={[0, 100]} error={errors.genre_diversity} suffix="%" hint="0 (none) to 100 (as varied as possible)" />
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <Check checked={draft.include_repeats} onChange={(v) => set("include_repeats", v)} label="Keep repeats" hint="A recording played several times can appear more than once (in the order played)." />
            <Check checked={draft.chronological || draft.strategy === "chronological"} disabled={draft.strategy === "chronological"} onChange={(v) => set("chronological", v)} label="In the order first played" />
            <Check checked={draft.include_forgotten || draft.strategy === "forgotten_favorites"} disabled={draft.strategy === "forgotten_favorites"} onChange={(v) => set("include_forgotten", v)} label="Mix in forgotten favorites" />
            <Check checked={draft.include_discoveries || draft.strategy === "first_discoveries"} disabled={draft.strategy === "first_discoveries"} onChange={(v) => set("include_discoveries", v)} label="Mix in first known listens from the periods" />
            <Check checked={draft.owned_only} onChange={(v) => set("owned_only", v)} label="Only recordings in my library now" />
            <Check checked={draft.quality === "meets_profile"} onChange={(v) => set("quality", v ? "meets_profile" : "any")} label="Only files that meet my quality profile" />
            <Check checked={draft.explicit === "clean_only"} onChange={(v) => set("explicit", v ? "clean_only" : "any")} label="Leave out explicit tracks" />
          </div>
          <div className="grid gap-3 sm:grid-cols-3">
            <FormField label="Shuffle" error={errors.shuffle} hint={ordered ? "Not with the order played" : undefined}>
              {(control) => <SelectField {...control} value={draft.shuffle} onValueChange={(v) => set("shuffle", v)} options={SHUFFLES} disabled={ordered} />}
            </FormField>
            <FormField label="Which file plays">
              {(control) => (
                <SelectField
                  {...control}
                  value={draft.substitution_mode || "default"}
                  onValueChange={(v) => set("substitution_mode", v === "default" ? "" : (v as MixDraft["substitution_mode"]))}
                  options={[{ value: "default", label: "Your setting" }, ...SUBSTITUTION_MODES.map((m) => ({ value: m.value, label: m.label }))]}
                />
              )}
            </FormField>
            <FormField label="Recordings that can’t be played now">
              {(control) => (
                <SelectField
                  {...control}
                  value={draft.unavailable || "default"}
                  onValueChange={(v) => set("unavailable", v === "default" ? "" : (v as MixDraft["unavailable"]))}
                  options={[
                    { value: "default", label: "Your setting" },
                    { value: "reference", label: "Keep them in place, not playable" },
                    { value: "skip", label: "Leave them out" },
                  ]}
                />
              )}
            </FormField>
          </div>
          <div className="grid gap-3 rounded-xl border border-dashed p-3">
            <Check checked={draft.include_recommendations} onChange={(v) => set("include_recommendations", v)} label="Add suggestions" hint="Recordings you didn’t play then, each marked “Suggestion”. They’re never shown as memories." testId="mix-recommendations" />
            {draft.include_recommendations && (
              <FormField label="Suggest" className="max-w-md">
                {(control) => <SelectField {...control} value={draft.recommendation_mode} onValueChange={(v) => set("recommendation_mode", v)} options={RECOMMENDATION_MODES} />}
              </FormField>
            )}
          </div>
          <div className="flex flex-wrap items-end gap-2">
            <FormField label="Seed" className="w-64" error={errors.seed} hint="Optional. The same seed and settings make the same soundtrack from the same history.">
              {(control) => <Input {...control} inputMode="numeric" value={draft.seed} onChange={(e) => set("seed", e.target.value.replace(/\D/g, ""))} maxLength={19} data-testid="mix-seed" />}
            </FormField>
            <Button type="button" variant="outline" size="sm" className="mb-6" onClick={() => set("seed", newSeed())}>
              <Dices aria-hidden /> New seed
            </Button>
          </div>
        </div>
      </details>

      <div className="flex flex-wrap items-center gap-3">
        <Button type="submit" disabled={generate.isPending} data-testid="mix-generate">
          <Sparkles aria-hidden /> {generate.isPending ? "Making…" : "Make soundtrack"}
        </Button>
        <p className="text-xs text-muted-foreground">{strategy.label}: {strategy.description}</p>
      </div>
    </form>
  );
}

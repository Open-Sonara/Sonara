/**
 * Sonara Migration (Phase 38), MH: options for listening history and play counts in the wizard (duplicate tolerance,
 * how ambiguous plays are handled, what to do when Sonara already holds history for the period). The statistics and
 * Rewind coverage labels and the exclusion preference live on their own pages, not here. Owned by MH.
 */
"use client";

import { useQuery } from "@tanstack/react-query";
import { useId } from "react";
import { Checkbox } from "@/components/ui/checkbox";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { migrationApi, migrationKeys } from "@/lib/migration/api";
import {
  MAX_ALREADY_CONTAINS,
  MAX_DEDUPE_SECONDS,
  dedupeSecondsError,
  readHistoryOptions,
  writeHistoryOptions,
  type AmbiguousChoice,
  type HistoryPlanOptions,
} from "@/lib/migration/history";
import type { CategoryOptionsPart, CategoryOptionsProps } from "./types";

const AMBIGUOUS_OPTIONS: { value: AmbiguousChoice; label: string }[] = [
  { value: "separate", label: "Keep them as separate plays" },
  { value: "review", label: "Keep them separate and ask me in the review queue" },
];

function AlreadyContains({ value, onChange, sourceId, disabled }: { value: string[]; onChange: (ids: string[]) => void; sourceId: string | null; disabled?: boolean }) {
  const id = useId();
  const sources = useQuery({ queryKey: migrationKeys.sources, queryFn: () => migrationApi.sources() });
  const others = (sources.data?.items ?? []).filter((s) => s.id !== sourceId);
  if (sources.isPending || sources.isError || others.length === 0) return null;
  const toggle = (sid: string, on: boolean) => onChange(on ? [...value, sid].slice(0, MAX_ALREADY_CONTAINS) : value.filter((v) => v !== sid));
  return (
    <fieldset className="grid gap-2" aria-describedby={`${id}-hint`}>
      <legend className="text-sm font-medium">This source already includes the history of</legend>
      <ul className="grid gap-1.5">
        {others.map((s) => (
          <li key={s.id} className="flex items-center gap-2">
            <Checkbox
              id={`${id}-${s.id}`}
              checked={value.includes(s.id)}
              disabled={disabled || (!value.includes(s.id) && value.length >= MAX_ALREADY_CONTAINS)}
              onCheckedChange={(on) => toggle(s.id, on === true)}
            />
            <Label htmlFor={`${id}-${s.id}`} className="text-sm font-normal">
              {s.name}
            </Label>
          </li>
        ))}
      </ul>
      <p id={`${id}-hint`} className="text-[0.8rem] text-muted-foreground">
        For example, a Last.fm account that ListenBrainz copied in full. Plays inside the period those sources already cover are linked to the plays Sonara has and never added a second time.
      </p>
    </fieldset>
  );
}

function HistoryFields({ value, onChange, plan, disabled }: CategoryOptionsProps) {
  const options = readHistoryOptions(value);
  const set = (changes: Partial<HistoryPlanOptions>) => onChange(writeHistoryOptions({ ...options, ...changes }, value));
  // what was typed, kept even when it's out of range so the error shows next to it
  const typed = typeof value.dedupe_seconds === "number" ? value.dedupe_seconds : null;
  const error = dedupeSecondsError(typed);
  return (
    <div className="grid gap-4" data-testid="history-options">
      <FormField
        label="Duplicate tolerance"
        optional
        error={error}
        hint={
          <>
            Plays of the same recording from another source, or played in Sonara, that start within this many seconds are treated as one play. Leave it empty to use this server’s setting. Two plays from the same source are never merged.
          </>
        }
      >
        {(control) => (
          <NumberInput
            {...control}
            value={typed}
            min={0}
            max={MAX_DEDUPE_SECONDS}
            step={1}
            suffix="seconds"
            disabled={disabled}
            onValueChange={(v) => {
              if (Number.isNaN(v)) set({ dedupe_seconds: undefined });
              else onChange({ ...writeHistoryOptions(options, value), dedupe_seconds: v });
            }}
          />
        )}
      </FormField>
      <FormField label="Plays that might be duplicates" hint="When a play could be the same as more than one play Sonara already has, it’s never merged by guesswork.">
        {(control) => <SelectField {...control} value={options.ambiguous} options={AMBIGUOUS_OPTIONS} disabled={disabled} onValueChange={(v) => set({ ambiguous: v })} />}
      </FormField>
      <AlreadyContains value={options.already_contains} onChange={(ids) => set({ already_contains: ids })} sourceId={plan.source_id} disabled={disabled} />
      <SwitchRow
        title="Ask about recordings that aren’t in the library"
        description="Adds one review item per recording. Either way, those plays are kept and count in your totals, and they’re linked to the track when it arrives."
        disabled={disabled}
        control={(p) => <Switch {...p} checked={options.review_unmatched} disabled={disabled} onCheckedChange={(on) => set({ review_unmatched: on })} />}
      />
    </div>
  );
}

function PlayCountsInfo() {
  return (
    <p className="text-sm text-muted-foreground" data-testid="play-counts-info">
      Play counts stay counts: a track with 150 plays there has 150 plays here, and no dated plays are made up for them. Plays after the counts were taken add to them, and when two sources count the same track, the larger total is used rather than both. They show in each track’s play count, not in the statistics of a period.
    </p>
  );
}

function HistoryOptionsPart(props: CategoryOptionsProps) {
  return props.category === "history" ? <HistoryFields {...props} /> : <PlayCountsInfo />;
}

/** Wizard steps `categories`/`matching`: listening history and play count options. */
export const HistoryOptions: CategoryOptionsPart = { available: true, owner: "MH", heading: "Listening history", categories: ["history", "play_counts"], Component: HistoryOptionsPart };

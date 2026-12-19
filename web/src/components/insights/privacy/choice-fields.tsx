"use client";

/** Sonara Insights (Phase 43), W5: the fields of "Choose plays to delete": when, which music, played on what. */
import { type ReactNode, useId, useState } from "react";
import { Checkbox } from "@/components/ui/checkbox";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { type AskedPlays, type ChoiceKind, MOST, type PlayChoice, withTimes } from "@/lib/insights/w5/deleting";
import { rememberChoice, useMusicFound, useSessionOptions } from "@/lib/insights/w5/use-choices";
import type { FieldValues } from "@/lib/insights/w4/use-values";
import { localDayOf } from "@/lib/timemachine/sessions";
import { OptionPicker, usePicker } from "../filters/option-picker";

type NameOf = (kind: ChoiceKind, id: string) => string;
interface PickProps {
  kind: ChoiceKind;
  label: string;
  words: string;
  hint?: string;
  choice: PlayChoice;
  nameOf: NameOf;
  onChange: (changes: Partial<PlayChoice>) => void;
}

function Field({ kind, label, words, hint, choice, nameOf, onChange, picker, found }: PickProps & { picker: ReturnType<typeof usePicker>; found: FieldValues }) {
  const id = useId();
  const full = choice[kind].length >= MOST[kind];
  return (
    <div className="grid min-w-0 content-start gap-1.5">
      <p className="text-sm font-medium" aria-hidden>
        {label}
      </p>
      <OptionPicker
        label={label}
        words={words}
        picker={picker}
        found={found}
        value={choice[kind]}
        nameOf={(value) => nameOf(kind, value)}
        onTake={(option) => rememberChoice(kind, option)}
        onChange={(value) => onChange({ [kind]: value.slice(0, MOST[kind]) })}
        describedBy={hint || full ? id : undefined}
        testId={`choose-${kind}`}
      />
      {(hint || full) && (
        <p id={id} className="text-[0.8rem] text-muted-foreground">
          {full ? `${MOST[kind]} at once is the most.` : hint}
        </p>
      )}
    </div>
  );
}

function MusicField({ kind, ...props }: PickProps & { kind: "artists" | "albums" | "tracks" }) {
  const picker = usePicker();
  return <Field {...props} kind={kind} picker={picker} found={useMusicFound(kind, picker.query, picker.open)} />;
}

function ListField({ found, ...props }: PickProps & { found: FieldValues }) {
  return <Field {...props} picker={usePicker()} found={found} />;
}

function SessionField({ timeZone, ...props }: PickProps & { timeZone: string }) {
  const picker = usePicker();
  const { exact, from, to } = props.choice;
  const days = { from: from.slice(0, 10), to: to.slice(0, 10) };
  // With one end only, or none: the newest there are.
  const found = useSessionOptions(days.from && days.to && days.from <= days.to ? days : { from: "", to: "" }, timeZone, picker.open);
  return <Field {...props} hint={exact || from || to ? undefined : "With days chosen, the list has the sessions of those days."} picker={picker} found={found} />;
}

function Fields({ legend, children }: { legend: string; children: ReactNode }) {
  return (
    <fieldset className="grid min-w-0 gap-3">
      <legend className="pb-2 text-sm font-semibold">{legend}</legend>
      {children}
    </fieldset>
  );
}

export interface ChoiceFieldsProps {
  choice: PlayChoice;
  problems: AskedPlays["problems"];
  timeZone: string;
  nameOf: NameOf;
  players: { devices: FieldValues; apps: FieldValues };
  sources: FieldValues;
  /** Sessions can be listed: Insights is on. */
  sessions: boolean;
  onChange: (changes: Partial<PlayChoice>) => void;
}

export function ChoiceFields({ choice, problems, timeZone, nameOf, players, sources, sessions, onChange }: ChoiceFieldsProps) {
  const [today] = useState(() => localDayOf(new Date().toISOString(), timeZone));
  const times = useId();
  const type = choice.exact ? "datetime-local" : "date";
  const last = choice.exact ? undefined : today;
  const shared = { choice, nameOf, onChange };
  return (
    <div className="grid min-w-0 gap-6">
      <Fields legend="When">
        <div className="grid min-w-0 gap-3 sm:grid-cols-2">
          <FormField label={choice.exact ? "From" : "First day"} error={problems.from} className="min-w-0">
            {(c) => <Input {...c} type={type} value={choice.from} max={last} onChange={(e) => onChange({ from: e.target.value })} data-testid="choose-from" />}
          </FormField>
          <FormField label={choice.exact ? "Until" : "Last day"} error={problems.to} className="min-w-0">
            {(c) => <Input {...c} type={type} value={choice.to} max={last} onChange={(e) => onChange({ to: e.target.value })} data-testid="choose-to" />}
          </FormField>
        </div>
        <div className="flex min-h-6 items-start gap-2">
          <Checkbox id={times} checked={choice.exact} onCheckedChange={(on) => onChange(withTimes(choice, on === true))} className="mt-0.5" data-testid="choose-times" />
          <Label htmlFor={times} className="block leading-normal font-normal">
            With times of day{" "}
            <span className="text-muted-foreground">({timeZone})</span>
          </Label>
        </div>
      </Fields>
      <Fields legend="Which music">
        <div className="grid min-w-0 gap-3 sm:grid-cols-3">
          <MusicField kind="artists" label="Artists" words="Choose artists" {...shared} />
          <MusicField kind="albums" label="Albums" words="Choose albums" {...shared} />
          <MusicField kind="tracks" label="Songs" words="Choose songs" {...shared} />
        </div>
      </Fields>
      <Fields legend="Played on what, and where it came from">
        <div className="grid min-w-0 gap-3 sm:grid-cols-2">
          <ListField kind="devices" label="Devices" words="Choose devices" found={players.devices} {...shared} />
          <ListField kind="clients" label="Apps" words="Choose apps" found={players.apps} {...shared} />
          {(sources.options.length > 0 || choice.sources.length > 0) && <ListField kind="sources" label="Sonara and imports" words="Choose where from" found={sources} {...shared} />}
          {(sessions || choice.sessions.length > 0) && <SessionField kind="sessions" label="Listening sessions" words="Choose sessions" timeZone={timeZone} {...shared} />}
        </div>
      </Fields>
    </div>
  );
}

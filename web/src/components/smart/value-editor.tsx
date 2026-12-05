"use client";

import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { useGenres } from "@/components/metadata/genre-picker";
import { useMoods } from "@/components/metadata/mood-picker";
import { useTags } from "@/components/metadata/use-tags";
import { useVersionTypes } from "@/components/versions/versions";
import { ALBUM_TYPE_LABELS } from "@/components/metadata/entity-editors";
import { Input } from "@/components/ui/input";
import { searchApi } from "@/lib/api/endpoints";
import { collectionKeys, collectionsApi } from "@/lib/collections/api";
import type { SmartField, SmartFieldCatalog } from "@/lib/api/types";
import { codecName } from "@/lib/library/track-mapping";
import { COMPLIANCE_LABELS, TIER_KIND_LABELS } from "@/lib/quality/profiles";
import { COMPLIANCE, TIER_KINDS } from "@/lib/quality/types";
import { buildGenreTree, flattenTree } from "@/lib/metadata/genre-tree";
import { languageLabel, normalizeLanguageCode } from "@/lib/metadata/languages";
import { fromDisplay, keyLabel, toDisplay, unitSuffix } from "@/lib/smart/format";
import type { EditorCondition } from "@/lib/smart/rules";
import { cn } from "@/lib/utils";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { SingleSelect, type SelectOption } from "./single-select";

type Patch = Partial<Pick<EditorCondition, "value" | "value2">>;

/** A number typed with its display unit (%, m:ss, LUFS…); keeps partial input like "4:" while typing. */
function NumberField({ field, value, onValue, label, invalid }: { field: SmartField; value: unknown; onValue: (v: number | null) => void; label: string; invalid?: boolean }) {
  const external = toDisplay(field, value);
  const [text, setText] = useState(external);
  const [last, setLast] = useState(external);
  if (external !== last) {
    setLast(external);
    if (fromDisplay(field, text) !== (typeof value === "number" ? value : null)) setText(external);
  }
  const suffix = unitSuffix(field);
  const bad = text.trim() !== "" && fromDisplay(field, text) === null;
  return (
    <div className="relative min-w-0 flex-1">
      <Input
        value={text}
        onChange={(e) => {
          setText(e.target.value);
          onValue(fromDisplay(field, e.target.value));
        }}
        inputMode={suffix === "m:ss" ? "text" : "decimal"}
        aria-label={label}
        aria-invalid={invalid || bad || undefined}
        placeholder={suffix === "m:ss" ? "4:30" : field.minimum !== null && field.maximum !== null && suffix !== "%" ? `${field.minimum}–${field.maximum}` : undefined}
        className={cn("min-w-0 font-mono", suffix && "pr-14")}
      />
      {suffix && <span className="pointer-events-none absolute right-2.5 top-1/2 -translate-y-1/2 text-xs text-muted-foreground">{suffix}</span>}
    </div>
  );
}

function LanguageCode({ value, onValue, invalid }: { value: unknown; onValue: (v: string | null) => void; invalid?: boolean }) {
  const [text, setText] = useState(typeof value === "string" ? value : "");
  const code = normalizeLanguageCode(text);
  return (
    <div className="grid min-w-0 flex-1 gap-1">
      <Input
        value={text}
        onChange={(e) => {
          setText(e.target.value);
          onValue(normalizeLanguageCode(e.target.value));
        }}
        placeholder="e.g. en, ja, zxx"
        aria-label="Language code"
        aria-invalid={invalid || (text.trim() !== "" && !code) || undefined}
        className="font-mono"
        spellCheck={false}
      />
      {text.trim() && <span className="text-xs text-muted-foreground">{code ? languageLabel(code) : "Not a language code"}</span>}
    </div>
  );
}

function EntitySearch({
  kind,
  value,
  label,
  onPick,
  invalid,
}: {
  kind: "artist" | "album";
  value: unknown;
  label?: string;
  onPick: (id: string, label: string) => void;
  invalid?: boolean;
}) {
  const [query, setQuery] = useState("");
  const q = useDebouncedValue(query.trim(), 250);
  const results = useQuery({
    queryKey: ["search", "smart", kind, q],
    queryFn: ({ signal }) => searchApi.search(q, 15, signal),
    enabled: q.length > 0,
  });
  const options: SelectOption[] =
    kind === "artist"
      ? (results.data?.artists ?? []).map((a) => ({ value: a.id, label: a.name, hint: `${a.track_count} tracks` }))
      : (results.data?.albums ?? []).map((a) => ({ value: a.id, label: a.title, hint: a.artist?.name ?? undefined }));
  return (
    <SingleSelect
      value={typeof value === "string" ? value : null}
      onChange={(id, option) => onPick(id, option.label)}
      options={options}
      selectedLabel={label}
      placeholder={kind === "artist" ? "Choose an artist" : "Choose an album"}
      label={kind === "artist" ? "Artist" : "Album"}
      loading={results.isFetching && options.length === 0}
      onQueryChange={setQuery}
      invalid={invalid}
      className="flex-1"
    />
  );
}

/** Phase 35: one of the collections the playlist's owner can see (its owned recordings). */
function CollectionPick({ value, onPick, invalid }: { value: unknown; onPick: (id: string) => void; invalid?: boolean }) {
  const params = { state: "current" as const, limit: 200 };
  const collections = useQuery({ queryKey: collectionKeys.list(params), queryFn: () => collectionsApi.list(params), retry: false });
  const options: SelectOption[] = (collections.data?.items ?? []).map((c) => ({ value: c.id, label: c.name }));
  return (
    <SingleSelect
      value={typeof value === "string" ? value : null}
      onChange={onPick}
      options={options}
      placeholder="Choose a collection"
      label="Collection"
      loading={collections.isPending}
      emptyText={collections.isError ? "Collections aren’t available for your account." : "No collections yet."}
      invalid={invalid}
      className="flex-1"
    />
  );
}

/** The value input(s) for one condition, chosen by the field's kind and operator. */
export function ValueEditor({
  field,
  condition,
  catalog,
  onChange,
  labels,
  onLabel,
  invalid,
}: {
  field: SmartField;
  condition: EditorCondition;
  catalog: SmartFieldCatalog;
  onChange: (patch: Patch) => void;
  /** Names for artist/album ids chosen in this session or loaded for an existing playlist. */
  labels: Record<string, string>;
  onLabel: (id: string, label: string) => void;
  invalid?: boolean;
}) {
  const genres = useGenres();
  const moods = useMoods();
  const tags = useTags();
  const versionTypes = useVersionTypes();
  const genreOptions = useMemo(
    () => flattenTree(buildGenreTree(genres.data?.items ?? [])).map((g) => ({ value: g.id, label: g.name, depth: g.depth - 1 })),
    [genres.data],
  );
  const moodOptions = useMemo(
    () => [
      ...(moods.data?.moods ?? []).map((m) => ({ value: m.id, label: m.name, group: "Moods" })),
      ...(moods.data?.activities ?? []).map((m) => ({ value: m.id, label: m.name, group: "Activities" })),
    ],
    [moods.data],
  );
  const { op } = condition;
  const value = condition.value;
  const set = (v: unknown) => onChange({ value: v });

  switch (field.kind) {
    case "number":
      return (
        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
          <NumberField field={field} value={value} onValue={set} label={op === "between" ? `${field.label} from` : field.label} invalid={invalid} />
          {op === "between" && (
            <>
              <span className="text-sm text-muted-foreground">and</span>
              <NumberField field={field} value={condition.value2} onValue={(v) => onChange({ value2: v })} label={`${field.label} to`} invalid={invalid} />
            </>
          )}
        </div>
      );
    case "date":
      if (op === "in_last" || op === "not_in_last") {
        return (
          <div className="flex min-w-0 flex-1 items-center gap-2">
            <Input
              value={typeof value === "number" ? String(value) : ""}
              onChange={(e) => set(/^\d+$/.test(e.target.value) ? Number(e.target.value) : null)}
              inputMode="numeric"
              aria-label="Number of days"
              aria-invalid={invalid || undefined}
              className="w-24 font-mono"
            />
            <span className="text-sm text-muted-foreground">days</span>
          </div>
        );
      }
      return (
        <Input type="date" value={typeof value === "string" ? value : ""} onChange={(e) => set(e.target.value)} aria-label={`${field.label} date`} aria-invalid={invalid || undefined} className="w-44" />
      );
    case "bool":
      return (
        <div className="inline-flex w-fit rounded-lg border bg-background/40 p-0.5" role="radiogroup" aria-label={field.label}>
          {([true, false] as const).map((v) => (
            <button
              key={String(v)}
              type="button"
              role="radio"
              aria-checked={value === v}
              onClick={() => set(v)}
              className={cn(
                "h-7 rounded-md px-3 text-xs font-medium outline-none focus-visible:ring-2 focus-visible:ring-ring",
                value === v ? "bg-accent text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground",
              )}
            >
              {v ? "Yes" : "No"}
            </button>
          ))}
        </div>
      );
    case "genre":
      return <SingleSelect value={typeof value === "string" ? value : null} onChange={set} options={genreOptions} placeholder="Choose a genre" label="Genre" invalid={invalid} className="flex-1" />;
    case "mood":
      return <SingleSelect value={typeof value === "string" ? value : null} onChange={set} options={moodOptions} placeholder="Choose a mood or activity" label="Mood or activity" invalid={invalid} className="flex-1" />;
    case "tag":
      return (
        <SingleSelect
          value={typeof value === "string" ? value : null}
          onChange={set}
          options={(tags.data?.items ?? []).map((t) => ({ value: t.id, label: t.name, hint: String(t.track_count) }))}
          placeholder="Choose a tag"
          label="Tag"
          emptyText="No tags yet. Editors create them in the track editor or Settings → Tags."
          invalid={invalid}
          className="flex-1"
        />
      );
    case "version":
      return (
        <SingleSelect
          value={typeof value === "string" ? value : null}
          onChange={set}
          options={(versionTypes.data?.items ?? []).filter((t) => t.slug !== "original").map((t) => ({ value: t.slug, label: t.name, hint: String(t.track_count) }))}
          placeholder="Choose a version type"
          label="Version type"
          invalid={invalid}
          className="flex-1"
        />
      );
    case "language":
      return <LanguageCode key={condition.id} value={value} onValue={set} invalid={invalid} />;
    case "artist":
    case "album":
      return (
        <EntitySearch
          kind={field.kind === "album" ? "album" : "artist"}
          value={value}
          label={typeof value === "string" ? labels[value] : undefined}
          onPick={(id, label) => {
            onLabel(id, label);
            set(id);
          }}
          invalid={invalid}
        />
      );
    case "collection":
      return <CollectionPick value={value} onPick={set} invalid={invalid} />;
    case "album_type":
      return (
        <SingleSelect
          value={typeof value === "string" ? value : null}
          onChange={set}
          options={Object.entries(ALBUM_TYPE_LABELS).map(([v, l]) => ({ value: v, label: l }))}
          placeholder="Choose an album type"
          label="Album type"
          invalid={invalid}
          className="flex-1"
        />
      );
    case "format":
      return (
        <SingleSelect
          value={typeof value === "string" ? value : null}
          onChange={set}
          options={catalog.formats.map((f) => ({ value: f, label: codecName(f) }))}
          placeholder="Choose a format"
          label="Audio format"
          invalid={invalid}
          className="flex-1"
        />
      );
    case "key":
      return (
        <SingleSelect
          value={typeof value === "string" ? value : null}
          onChange={set}
          options={catalog.keys.map((k) => ({ value: k, label: keyLabel(k) }))}
          placeholder="Choose a key"
          label="Musical key"
          invalid={invalid}
          className="flex-1"
        />
      );
    case "quality_tier":
      return (
        <SingleSelect
          value={typeof value === "string" ? value : null}
          onChange={set}
          options={TIER_KINDS.map((k) => ({ value: k, label: TIER_KIND_LABELS[k] }))}
          placeholder="Choose a tier kind"
          label="Quality tier"
          invalid={invalid}
          className="flex-1"
        />
      );
    case "quality_compliance":
      return (
        <SingleSelect
          value={typeof value === "string" ? value : null}
          onChange={set}
          options={COMPLIANCE.map((c) => ({ value: c, label: COMPLIANCE_LABELS[c] }))}
          placeholder="Choose a compliance"
          label="Quality profile compliance"
          invalid={invalid}
          className="flex-1"
        />
      );
    default:
      return (
        <Input
          value={typeof value === "string" ? value : ""}
          onChange={(e) => set(e.target.value)}
          aria-label={field.label}
          aria-invalid={invalid || undefined}
          className="min-w-0 flex-1"
        />
      );
  }
}

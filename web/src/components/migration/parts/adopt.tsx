"use client";

/**
 * Sonara Migration (Phase 38), MA: the wizard's library and storage step (media mode per library: zero-copy adoption,
 * read-only, copy, move, metadata only, reference only, cloud; hints say plainly what each mode does to files), the
 * source's path mappings with validation results and suggestions (`/migration/sources/{id}/path-mappings`,
 * `…/validate`, `…/suggestions`), and a job's media side (libraries adopted, scans, Sonara Storage copies, the
 * replication held back for approval: `/migration/jobs/{id}/media`).
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Search, ShieldCheck, Trash2 } from "lucide-react";
import Link from "next/link";
import { useId, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { SelectField, type Option } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { PathText } from "@/components/ui/path-text";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { libraryApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { LibraryRoot } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import {
  adoptApi,
  adoptKeys,
  blankRow,
  defaultMode,
  type DestinationFacts,
  guessStyle,
  isSelected,
  libraryMode,
  MAX_PATH_MAPPINGS,
  type MappingDraft,
  MEDIA_MODE_INFO,
  MEDIA_MODE_ORDER,
  mediaChoice,
  mediaOptions,
  mediaPlanChange,
  type MediaOptions,
  modeProblem,
  modesInUse,
  PATH_STATE_LABELS,
  PATH_STYLE_LABELS,
  type PathSuggestion,
  type PathValidation,
  phaseText,
  progressText,
  rowProblem,
  runState,
  setLibraryMode,
  setSelected,
  type SourceLibrary,
  suggestionRow,
  TRANSFER_MODES,
  UNICODE_FORM_LABELS,
  validationSummary,
  VERIFY_OPTIONS,
  type VerifyMode,
} from "@/lib/migration/adopt";
import { migrationApi, migrationKeys } from "@/lib/migration/api";
import type { MediaMode, PathMapping, PathStyle, PlanView, SourceView, UnicodeForm } from "@/lib/migration/types";
import { storageApi, storageKeys } from "@/lib/storage/api";
import { jobHref } from "@/lib/storage/jobs";
import type { StorageLocation } from "@/lib/storage/types";
import { formatBytes } from "@/lib/utils/format";
import type { JobPartProps, MigrationPart, PlanPartProps, SourcePartProps } from "./types";

const MODE_OPTIONS: Option<MediaMode>[] = MEDIA_MODE_ORDER.map((mode) => ({ value: mode, label: MEDIA_MODE_INFO[mode].label }));

function facts(location: StorageLocation): DestinationFacts {
  return { id: location.id, name: location.name, enabled: location.enabled, writable: location.mode === "read_write", local: location.provider.kind === "local" };
}

// --- media modes (plan) ---------------------------------------------------------------------------------------------

function MediaModesPart({ plan, source, canManage, disabled, onSaved }: PlanPartProps) {
  if (!source) return <p className="text-sm text-muted-foreground">This plan’s source was removed, so there are no libraries to choose from.</p>;
  if (!mediaChoice(plan)) {
    return <p className="text-sm text-muted-foreground">Audio files aren’t part of this plan. Turn on “Audio files” among the categories to choose what happens to the files.</p>;
  }
  return <MediaModesEditor plan={plan} source={source} canManage={canManage} disabled={disabled} onSaved={onSaved} />;
}

function MediaModesEditor({ plan, source, canManage, disabled, onSaved }: PlanPartProps & { source: SourceView }) {
  const user = useCurrentUser();
  const queryClient = useQueryClient();
  const storageManager = hasPermission(user, "storage.manage");
  const readOnly = Boolean(disabled) || !canManage;
  const libraries = useQuery({ queryKey: adoptKeys.libraries(source.id), queryFn: () => adoptApi.libraries(source.id), retry: false });
  const locations = useQuery({ queryKey: storageKeys.locations, queryFn: () => storageApi.locations(), enabled: storageManager, staleTime: 60_000 });
  const [draft, setDraft] = useState<{ mode: MediaMode; options: MediaOptions } | null>(null);
  const mode = draft?.mode ?? defaultMode(plan);
  const options = draft?.options ?? mediaOptions(plan);
  const items = libraries.data?.items ?? [];
  const inUse = modesInUse(options, mode, items);
  const transfers = TRANSFER_MODES.some((m) => inUse.has(m) || (items.length === 0 && m === mode));
  const moving = inUse.has("move") || (items.length === 0 && mode === "move");

  const save = useMutation({
    mutationFn: () => migrationApi.updatePlan(plan.id, mediaPlanChange(plan, mode, options)),
    onSuccess: (saved: PlanView) => {
      setDraft(null);
      queryClient.setQueryData(migrationKeys.plan(plan.id), saved);
      void queryClient.invalidateQueries({ queryKey: migrationKeys.plans });
      toast.success("Media choices saved");
      onSaved?.(saved);
    },
  });

  const change = (next: Partial<{ mode: MediaMode; options: MediaOptions }>) => setDraft({ mode: next.mode ?? mode, options: next.options ?? options });
  const usable = (locations.data?.items ?? []).filter((l) => l.enabled && l.mode === "read_write");
  const locationOptions: Option[] = usable.map((l) => ({ value: l.id, label: `${l.name} (${l.provider.kind === "local" ? "this server" : l.provider.name})` }));
  if (options.location_id && !usable.some((l) => l.id === options.location_id)) {
    locationOptions.push({ value: options.location_id, label: "A location that is off, read-only or deleted" });
  }

  const problemFor = (libraryModeValue: MediaMode, locationId: string | undefined): string | null => {
    if (!TRANSFER_MODES.includes(libraryModeValue)) return null;
    const found = locations.data?.items.find((l) => l.id === locationId);
    if (locationId && !found) return null; // not visible here: the preview checks it
    return modeProblem(libraryModeValue, { destination: found ? facts(found) : null, authorizeMove: options.authorize_move === true, adapter: source.adapter, sourceLocationId: source.storage_location_id });
  };
  const defaultProblem = problemFor(mode, options.location_id);

  return (
    <div className="grid gap-4" data-testid="migration-media-modes">
      <FormField label="What happens to the files" hint={MEDIA_MODE_INFO[mode].hint} error={items.length === 0 ? defaultProblem : null}>
        {(control) => <SelectField {...control} value={mode} options={MODE_OPTIONS} onValueChange={(value) => change({ mode: value })} disabled={readOnly} />}
      </FormField>

      {transfers &&
        (storageManager ? (
          <div className="grid gap-4 sm:grid-cols-2">
            <FormField label="Copy to" hint="The storage location copies go to. A library can't be copied onto the location it's already on.">
              {(control) => (
                <SelectField
                  {...control}
                  value={options.location_id ?? ""}
                  placeholder={locations.isLoading ? "Loading locations…" : "Choose a location"}
                  options={locationOptions}
                  onValueChange={(value) => change({ options: { ...options, location_id: value } })}
                  disabled={readOnly || locations.isLoading}
                />
              )}
            </FormField>
            <FormField label="Check each copy by" hint="A copy replaces nothing until it passes this check.">
              {(control) => <SelectField<VerifyMode> {...control} value={options.verify ?? "checksum"} options={[...VERIFY_OPTIONS]} onValueChange={(value) => change({ options: { ...options, verify: value } })} disabled={readOnly} />}
            </FormField>
          </div>
        ) : (
          <p className="text-sm text-muted-foreground" role="note">
            Copies go to a storage location, which only people who manage storage can choose. Ask one of them, or keep the files where they are (read-only or zero-copy).
          </p>
        ))}
      {locations.isError && <ErrorState error={locations.error} title="Couldn’t load the storage locations" onRetry={() => void locations.refetch()} />}

      {moving && (
        <div className="flex items-start gap-2 rounded-lg border border-warning/40 bg-warning/5 p-3">
          <Checkbox id={`${plan.id}-authorize-move`} checked={options.authorize_move === true} onCheckedChange={(value) => change({ options: { ...options, authorize_move: value === true } })} disabled={readOnly} />
          <div className="grid gap-1">
            <Label htmlFor={`${plan.id}-authorize-move`} className="text-sm font-medium">
              Authorize deleting originals
            </Label>
            <p className="text-sm text-muted-foreground">Each original is deleted only after its copy is verified. Files in read-only folders are copied and kept. Approving the preview asks you to confirm again.</p>
          </div>
        </div>
      )}

      <fieldset className="grid gap-2" aria-describedby={`${plan.id}-libraries-hint`}>
        <legend className="text-sm font-medium">Libraries</legend>
        <p id={`${plan.id}-libraries-hint`} className="text-sm text-muted-foreground">
          Choose which of the source’s libraries to bring in and, if one needs it, a mode of its own.
        </p>
        {libraries.isLoading && <ListSkeleton rows={2} />}
        {libraries.isError && <ErrorState error={libraries.error} title="Couldn’t read the source’s libraries" onRetry={() => void libraries.refetch()} />}
        {libraries.isSuccess && items.length === 0 && <p className="text-sm text-muted-foreground">The source didn’t report any library.</p>}
        {items.length > 0 && (
          <ul className="grid gap-2" aria-label="The source’s libraries">
            {items.map((library) => (
              <LibraryRow
                key={library.source_id}
                library={library}
                options={options}
                fallback={mode}
                disabled={readOnly}
                problem={isSelected(options, library) ? problemFor(libraryMode(options, mode, library.source_id), options.libraries?.[library.source_id]?.location_id ?? options.location_id) : null}
                onSelect={(selected) => change({ options: setSelected(options, items, library.source_id, selected) })}
                onMode={(value) => change({ options: setLibraryMode(options, items, library.source_id, value) })}
              />
            ))}
          </ul>
        )}
      </fieldset>

      {save.isError && (
        <p className="text-sm text-destructive" role="alert">
          {errorMessage(save.error)}
        </p>
      )}
      {!readOnly && (
        <div className="flex flex-wrap gap-2">
          <Button onClick={() => save.mutate()} disabled={!draft || save.isPending}>
            {save.isPending ? "Saving…" : "Save media choices"}
          </Button>
          {draft && (
            <Button variant="ghost" onClick={() => setDraft(null)} disabled={save.isPending}>
              Discard changes
            </Button>
          )}
        </div>
      )}
    </div>
  );
}

function LibraryRow({ library, options, fallback, disabled, problem, onSelect, onMode }: {
  library: SourceLibrary;
  options: MediaOptions;
  fallback: MediaMode;
  disabled: boolean;
  problem: string | null;
  onSelect: (selected: boolean) => void;
  onMode: (mode: MediaMode | null) => void;
}) {
  const id = useId();
  const selected = isSelected(options, library);
  const own = options.libraries?.[library.source_id]?.mode;
  const effective = libraryMode(options, fallback, library.source_id);
  const modeOptions: Option[] = [{ value: "default", label: `Same as above (${MEDIA_MODE_INFO[fallback].label})` }, ...MODE_OPTIONS];
  const kind = library.kind === "sub_folder" ? "Folder inside" : library.kind === "bucket" ? "Bucket" : library.kind === "prefix" ? "Prefix" : null;
  return (
    <li className="grid gap-2 rounded-lg border p-3" data-testid="migration-media-library">
      <div className="flex flex-wrap items-start gap-3">
        <Checkbox id={`${id}-pick`} checked={selected} onCheckedChange={(value) => onSelect(value === true)} disabled={disabled} className="mt-0.5" />
        <div className="grid min-w-0 flex-1 gap-0.5">
          <Label htmlFor={`${id}-pick`} className="text-sm font-medium">
            {library.name || library.source_id}
          </Label>
          <p className="text-xs text-muted-foreground">
            {[kind, library.item_count !== null ? `${library.item_count.toLocaleString()} items` : null].filter(Boolean).join(" · ")}
          </p>
          {library.paths.slice(0, 3).map((path) => (
            <PathText key={path} path={path} />
          ))}
        </div>
        {selected && (
          <div className="w-full sm:w-64">
            <Label htmlFor={`${id}-mode`} className="sr-only">
              Mode for {library.name || library.source_id}
            </Label>
            <SelectField id={`${id}-mode`} aria-invalid={problem ? true : undefined} aria-describedby={`${id}-hint`} value={own ?? "default"} options={modeOptions} onValueChange={(value) => onMode(value === "default" ? null : (value as MediaMode))} disabled={disabled} />
          </div>
        )}
      </div>
      {selected && (
        <p id={`${id}-hint`} className="text-xs text-muted-foreground">
          {own ? MEDIA_MODE_INFO[effective].hint : null}
          {problem && (
            <span className="block text-destructive" role="alert">
              {problem}
            </span>
          )}
        </p>
      )}
    </li>
  );
}

// --- path mappings (source) -----------------------------------------------------------------------------------------

const NO_MAPPING: Record<string, string> = {
  filesystem: "Sonara reads this source’s folder itself, so its paths are already Sonara’s: there’s nothing to map.",
  s3: "Sonara reads this bucket through Sonara Storage: there are no folder paths to map.",
};

function PathMappingsPart({ source, canManage }: SourcePartProps) {
  const providers = useQuery({ queryKey: migrationKeys.providers, queryFn: migrationApi.providers, staleTime: 5 * 60_000, enabled: !NO_MAPPING[source.adapter] });
  if (NO_MAPPING[source.adapter]) return <p className="text-sm text-muted-foreground">{NO_MAPPING[source.adapter]}</p>;
  if (providers.isLoading) return <ListSkeleton rows={2} />;
  const media = providers.data?.items.find((p) => p.id === source.adapter)?.media;
  if (media === "none" || media === "storage") {
    return <p className="text-sm text-muted-foreground">This source doesn’t report where its files are on disk: there’s nothing to map.</p>;
  }
  return <PathMappingsEditor source={source} canManage={canManage} />;
}

function draftOf(mapping: PathMapping): MappingDraft {
  return { source_prefix: mapping.source_prefix, style: mapping.style, case_insensitive: mapping.case_insensitive, unicode_form: mapping.unicode_form, library_root_id: mapping.library_root_id, dest_prefix: mapping.dest_prefix };
}

function PathMappingsEditor({ source, canManage }: SourcePartProps) {
  const queryClient = useQueryClient();
  const mappings = useQuery({ queryKey: adoptKeys.pathMappings(source.id), queryFn: () => migrationApi.pathMappings(source.id) });
  const roots = useQuery({ queryKey: queryKeys.libraryRoots, queryFn: libraryApi.roots, staleTime: 60_000 });
  const [rows, setRows] = useState<MappingDraft[] | null>(null);
  const [asked, setAsked] = useState(false);
  const suggestions = useQuery({ queryKey: adoptKeys.suggestions(source.id), queryFn: () => adoptApi.suggestions(source.id), enabled: asked && canManage, retry: false });
  const saved = (mappings.data?.items ?? []).map(draftOf);
  const current = rows ?? saved;
  const connected = source.state !== "disconnected";
  const readOnly = !canManage || !connected;
  const problems = current.map(rowProblem);

  const validate = useMutation({ mutationFn: () => adoptApi.validate(source.id) });
  const save = useMutation({
    mutationFn: () => migrationApi.setPathMappings(source.id, current.map((r) => ({ ...r, source_prefix: r.source_prefix.trim(), dest_prefix: r.dest_prefix.trim() }))),
    onSuccess: (result) => {
      setRows(null);
      queryClient.setQueryData(adoptKeys.pathMappings(source.id), result);
      void queryClient.invalidateQueries({ queryKey: adoptKeys.suggestions(source.id) });
      validate.reset();
      toast.success("Path mappings saved");
    },
  });

  const update = (index: number, change: Partial<MappingDraft>) => setRows(current.map((r, i) => (i === index ? { ...r, ...change } : r)));
  const add = (row: MappingDraft) => setRows([...current, row]);
  const known = new Set(current.map((r) => r.source_prefix.trim().toLowerCase()));
  const offered = (suggestions.data?.items ?? []).filter((s) => !known.has(s.source_prefix.toLowerCase()));
  const rootList = roots.data?.items ?? [];

  if (mappings.isLoading) return <ListSkeleton rows={2} />;
  if (mappings.isError) return <ErrorState error={mappings.error} title="Couldn’t load the path mappings" onRetry={() => void mappings.refetch()} />;

  return (
    <div className="grid gap-4" data-testid="migration-path-mappings">
      <p className="text-sm text-muted-foreground">
        The source may see your music under another path than Sonara does (a NAS share mounted elsewhere, a Windows drive). Say where each of its folders is in Sonara’s libraries. The longest matching folder wins, and a mapped path never leaves its library.
      </p>
      {current.length === 0 && <p className="text-sm text-muted-foreground">No path mappings yet.</p>}
      {current.length > 0 && (
        <ul className="grid gap-3" aria-label="Path mappings">
          {current.map((row, index) => (
            <MappingRow key={index} index={index} row={row} roots={rootList} problem={problems[index]} disabled={readOnly} onChange={(change) => update(index, change)} onRemove={() => setRows(current.filter((_r, i) => i !== index))} />
          ))}
        </ul>
      )}
      {roots.isError && <ErrorState error={roots.error} title="Couldn’t load your libraries" onRetry={() => void roots.refetch()} />}
      {save.isError && (
        <p className="text-sm text-destructive" role="alert">
          {errorMessage(save.error)}
        </p>
      )}
      {!readOnly && (
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" onClick={() => add(blankRow())} disabled={current.length >= MAX_PATH_MAPPINGS}>
            <Plus aria-hidden /> Add a mapping
          </Button>
          <Button onClick={() => save.mutate()} disabled={rows === null || save.isPending || problems.some(Boolean)}>
            {save.isPending ? "Saving…" : "Save mappings"}
          </Button>
          {rows !== null && (
            <Button variant="ghost" onClick={() => setRows(null)} disabled={save.isPending}>
              Discard changes
            </Button>
          )}
        </div>
      )}
      {current.length >= MAX_PATH_MAPPINGS && <p className="text-sm text-muted-foreground">A source can have at most {MAX_PATH_MAPPINGS} mappings.</p>}

      {canManage && connected && (
        <section className="grid gap-2" aria-labelledby={`${source.id}-suggest-title`}>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h4 id={`${source.id}-suggest-title`} className="text-sm font-medium">
              Suggestions
            </h4>
            <Button variant="outline" size="sm" onClick={() => (asked ? void suggestions.refetch() : setAsked(true))} disabled={suggestions.isFetching}>
              <Search aria-hidden /> {suggestions.isFetching ? "Looking…" : asked ? "Look again" : "Suggest from the source’s folders"}
            </Button>
          </div>
          <div aria-live="polite">
            {suggestions.isError && <ErrorState error={suggestions.error} title="Couldn’t read the source’s folders" />}
            {suggestions.isSuccess && (
              <SuggestionList folders={suggestions.data.folders} items={offered} disabled={readOnly || current.length >= MAX_PATH_MAPPINGS} onAdd={(s) => add(suggestionRow(s))} />
            )}
          </div>
        </section>
      )}

      <section className="grid gap-2" aria-labelledby={`${source.id}-check-title`}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h4 id={`${source.id}-check-title`} className="text-sm font-medium">
            Check the mappings
          </h4>
          <Button variant="outline" size="sm" onClick={() => validate.mutate()} disabled={validate.isPending || rows !== null || !canManage || !connected}>
            <ShieldCheck aria-hidden /> {validate.isPending ? "Checking…" : "Check a sample of paths"}
          </Button>
        </div>
        {rows !== null && <p className="text-xs text-muted-foreground">Save your changes first: the check uses the saved mappings.</p>}
        {!connected && <p className="text-xs text-muted-foreground">The source is disconnected: reconnect it to check its paths.</p>}
        <div aria-live="polite">
          {validate.isError && <ErrorState error={validate.error} title="Couldn’t check the paths" />}
          {validate.isSuccess && <ValidationResult result={validate.data} roots={rootList} />}
        </div>
      </section>
    </div>
  );
}

const STYLE_OPTIONS: Option<PathStyle>[] = (Object.keys(PATH_STYLE_LABELS) as PathStyle[]).map((value) => ({ value, label: PATH_STYLE_LABELS[value] }));
const FORM_OPTIONS: Option<UnicodeForm>[] = (Object.keys(UNICODE_FORM_LABELS) as UnicodeForm[]).map((value) => ({ value, label: UNICODE_FORM_LABELS[value] }));

/** A new prefix; the style follows it while the person hasn't chosen one that differs from the guess. */
function prefixChange(row: MappingDraft, value: string): Partial<MappingDraft> {
  if (row.style !== guessStyle(row.source_prefix)) return { source_prefix: value };
  const style = guessStyle(value);
  return { source_prefix: value, style, case_insensitive: style === "windows" || style === "unc" };
}

function MappingRow({ index, row, roots, problem, disabled, onChange, onRemove }: {
  index: number;
  row: MappingDraft;
  roots: LibraryRoot[];
  problem: string | null;
  disabled: boolean;
  onChange: (change: Partial<MappingDraft>) => void;
  onRemove: () => void;
}) {
  const id = useId();
  const rootOptions: Option[] = roots.map((r) => ({ value: r.id, label: r.read_only ? `${r.name} (read-only)` : r.name }));
  if (row.library_root_id && !roots.some((r) => r.id === row.library_root_id)) rootOptions.push({ value: row.library_root_id, label: "A library that was removed" });
  const number = index + 1;
  return (
    <li className="grid gap-3 rounded-lg border p-3" data-testid="migration-path-mapping" aria-label={`Mapping ${number}`}>
      <div className="grid gap-3 sm:grid-cols-2">
        <FormField label="Folder on the source" hint="As the source writes it, e.g. D:\Music or /volume1/music.">
          {(control) => <Input {...control} value={row.source_prefix} onChange={(e) => onChange(prefixChange(row, e.target.value))} disabled={disabled} spellCheck={false} autoComplete="off" />}
        </FormField>
        <FormField label="Written as">
          {(control) => <SelectField<PathStyle> {...control} value={row.style} options={STYLE_OPTIONS} onValueChange={(style) => onChange({ style, case_insensitive: style === "windows" || style === "unc" ? true : row.case_insensitive })} disabled={disabled} />}
        </FormField>
        <FormField label="Sonara library">
          {(control) => <SelectField {...control} value={row.library_root_id} placeholder="Choose a library" options={rootOptions} onValueChange={(value) => onChange({ library_root_id: value })} disabled={disabled} />}
        </FormField>
        <FormField label="Folder inside the library" optional hint="Leave empty when the source's folder is the library's own folder.">
          {(control) => <Input {...control} value={row.dest_prefix} onChange={(e) => onChange({ dest_prefix: e.target.value })} disabled={disabled} spellCheck={false} autoComplete="off" />}
        </FormField>
        <FormField label="Accented names">
          {(control) => <SelectField<UnicodeForm> {...control} value={row.unicode_form} options={FORM_OPTIONS} onValueChange={(value) => onChange({ unicode_form: value })} disabled={disabled} />}
        </FormField>
        <div className="flex items-center gap-2 self-end pb-1.5">
          <Checkbox id={`${id}-case`} checked={row.case_insensitive} onCheckedChange={(value) => onChange({ case_insensitive: value === true })} disabled={disabled} />
          <Label htmlFor={`${id}-case`} className="text-sm">
            Ignore upper and lower case
          </Label>
        </div>
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2">
        {problem ? (
          <p className="text-[0.8rem] text-destructive" role="alert">
            {problem}
          </p>
        ) : (
          <span />
        )}
        {!disabled && (
          <Button variant="ghost" size="sm" onClick={onRemove}>
            <Trash2 aria-hidden /> Remove mapping {number}
          </Button>
        )}
      </div>
    </li>
  );
}

function SuggestionList({ folders, items, disabled, onAdd }: { folders: number; items: PathSuggestion[]; disabled: boolean; onAdd: (suggestion: PathSuggestion) => void }) {
  if (folders === 0) return <p className="text-sm text-muted-foreground">The source didn’t report any folders.</p>;
  if (items.length === 0) return <p className="text-sm text-muted-foreground">Every folder the source reports is covered by a mapping.</p>;
  return (
    <ul className="grid gap-2" aria-label="Suggested mappings">
      {items.map((s) => (
        <li key={s.source_prefix} className="flex flex-wrap items-start justify-between gap-2 rounded-lg border p-3" data-testid="migration-path-suggestion">
          <div className="grid min-w-0 flex-1 gap-0.5">
            <PathText path={s.source_prefix} />
            <p className="text-sm">{s.library_name ? `→ ${s.library_name}${s.dest_prefix ? ` / ${s.dest_prefix}` : ""}` : "No library chosen yet"}</p>
            <p className="text-xs text-muted-foreground">{s.reason}</p>
          </div>
          <Button variant="outline" size="sm" onClick={() => onAdd(s)} disabled={disabled} aria-label={`Add mapping for ${s.source_prefix}`}>
            <Plus aria-hidden /> Add
          </Button>
        </li>
      ))}
    </ul>
  );
}

function ValidationResult({ result, roots }: { result: PathValidation; roots: LibraryRoot[] }) {
  const names = new Map(roots.map((r) => [r.id, r.name]));
  const tone = result.sampled === 0 ? "neutral" : result.missing || result.unmapped ? "warning" : "good";
  return (
    <div className="grid gap-2" data-testid="migration-path-validation">
      <p className="text-sm">
        <ToneBadge tone={tone}>{result.sampled === 0 ? "Nothing checked" : result.missing || result.unmapped ? "Needs attention" : "All resolve"}</ToneBadge> {validationSummary(result)}
      </p>
      {result.sampled > 0 && result.note && <p className="text-sm text-muted-foreground">{result.note}</p>}
      {(result.refused > 0 || result.ambiguous > 0) && (
        <p className="text-sm text-muted-foreground">
          {[result.refused ? `${result.refused.toLocaleString()} would leave their library and are refused` : null, result.ambiguous ? `${result.ambiguous.toLocaleString()} match two files` : null].filter(Boolean).join("; ")}.
        </p>
      )}
      {result.examples.length > 0 && (
        <ul className="grid gap-1" aria-label="Examples">
          {result.examples.map((example, index) => (
            <li key={`${example.path}-${index}`} className="grid gap-0.5 rounded-md border px-2 py-1.5 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-center sm:gap-3">
              <div className="grid min-w-0 gap-0.5">
                <PathText path={example.path} />
                {example.library_root_id && (
                  <span className="truncate text-xs">
                    → {names.get(example.library_root_id) ?? "a library"}
                    {example.relative_path ? ` / ${example.relative_path}` : ""}
                    {example.catalogued === false ? " (not scanned yet)" : ""}
                  </span>
                )}
              </div>
              <ToneBadge tone={example.state === "mapped" ? "good" : example.state === "missing" ? "bad" : "warning"}>{PATH_STATE_LABELS[example.state] ?? example.state}</ToneBadge>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

// --- the job's media side -------------------------------------------------------------------------------------------

function MediaResultPart({ job, canManage }: JobPartProps) {
  if (!job.stages.some((s) => s.category === "media")) return null;
  return <MediaResultView job={job} canManage={canManage} />;
}

function MediaResultView({ job, canManage }: JobPartProps) {
  const user = useCurrentUser();
  const queryClient = useQueryClient();
  const summary = useQuery({ queryKey: adoptKeys.media(job.id), queryFn: () => adoptApi.media(job.id) });
  const replicate = useMutation({
    mutationFn: () => adoptApi.replicate(job.id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: adoptKeys.media(job.id) });
      toast.success("Replication approved");
    },
  });
  if (summary.isLoading) return <ListSkeleton rows={2} />;
  if (summary.isError) return <ErrorState error={summary.error} title="Couldn’t load the media side of this job" onRetry={() => void summary.refetch()} />;
  const data = summary.data;
  if (!data) return null;
  const phase = phaseText(data.phase);
  const canReplicate = canManage && hasPermission(user, "storage.manage");
  const approved = data.replication.approved;
  return (
    <div className="grid gap-4 text-sm" data-testid="migration-media-result">
      <p className="text-muted-foreground">
        {[phase, `${data.files_linked.toLocaleString()} files linked`, data.reviews_added ? `${data.reviews_added.toLocaleString()} paths to review` : null].filter(Boolean).join(" · ")}
      </p>
      {data.reviews_over > 0 && <p className="text-destructive">{data.reviews_over.toLocaleString()} more paths needed review than are listed: fix the path mappings and run the job again.</p>}

      {data.libraries.length > 0 && (
        <section className="grid gap-2" aria-labelledby={`${job.id}-media-libraries`}>
          <h4 id={`${job.id}-media-libraries`} className="font-medium">
            Libraries
          </h4>
          <ul className="grid gap-2">
            {data.libraries.map((library) => (
              <li key={`${library.key}-${library.library_root_id ?? ""}-${library.sub_path ?? ""}`} className="grid gap-1 rounded-lg border p-3">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium">{library.name}</span>
                  <ToneBadge tone="neutral">{MEDIA_MODE_INFO[library.mode]?.label ?? library.mode}</ToneBadge>
                  {library.read_only && <ToneBadge tone="good">Read-only</ToneBadge>}
                  {library.created && <ToneBadge tone="neutral">Added by this migration</ToneBadge>}
                </div>
                {library.library_name && (
                  <p className="text-muted-foreground">
                    In “{library.library_name}”{library.sub_path ? ` / ${library.sub_path}` : ""}
                  </p>
                )}
                {!library.library_root_id && <p className="text-muted-foreground">No library adopted: in “{MEDIA_MODE_INFO[library.mode]?.label ?? library.mode}” mode no file is adopted.</p>}
                {library.note && <p className="text-muted-foreground">{library.note}</p>}
              </li>
            ))}
          </ul>
        </section>
      )}

      {data.scans.length > 0 && (
        <section className="grid gap-2" aria-labelledby={`${job.id}-media-scans`}>
          <h4 id={`${job.id}-media-scans`} className="font-medium">
            Scans
          </h4>
          <ul className="grid gap-1">
            {data.scans.map((scan, index) => {
              const state = runState(scan.state);
              return (
                <li key={scan.scan_id ?? `${scan.library_root_id}-${index}`} className="flex flex-wrap items-center gap-2">
                  <span>
                    {scan.library_name ?? "A removed library"}
                    {scan.sub_path ? ` / ${scan.sub_path}` : ""}
                  </span>
                  <ToneBadge tone={state.tone}>{state.label}</ToneBadge>
                  <span className="text-muted-foreground">
                    {scan.files_added.toLocaleString()} added, {scan.files_moved.toLocaleString()} moved, {scan.files_missing.toLocaleString()} missing
                  </span>
                </li>
              );
            })}
          </ul>
        </section>
      )}

      {data.transfers.length > 0 && (
        <section className="grid gap-2" aria-labelledby={`${job.id}-media-transfers`}>
          <h4 id={`${job.id}-media-transfers`} className="font-medium">
            Copies through Sonara Storage
          </h4>
          <ul className="grid gap-2">
            {data.transfers.map((transfer) => {
              const state = runState(transfer.state);
              return (
                <li key={`${transfer.library}-${transfer.storage_job_id ?? ""}`} className="grid gap-1 rounded-lg border p-3">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-medium">
                      {transfer.name} → {transfer.location_name ?? "a removed location"}
                    </span>
                    <ToneBadge tone="neutral">{MEDIA_MODE_INFO[transfer.mode]?.label ?? transfer.mode}</ToneBadge>
                    <ToneBadge tone={state.tone}>{state.label}</ToneBadge>
                  </div>
                  <p className="text-muted-foreground">
                    {progressText(transfer.items_done, transfer.items_total)} files, {formatBytes(transfer.bytes_done)}
                    {transfer.items_failed ? `, ${transfer.items_failed.toLocaleString()} failed` : ""}
                  </p>
                  {transfer.error && <p className="text-muted-foreground">{transfer.error}</p>}
                  {transfer.storage_job_id && hasPermission(user, "storage.manage") && (
                    <Link className="text-primary underline-offset-4 hover:underline" href={jobHref("migration", transfer.storage_job_id)}>
                      Open the storage job
                    </Link>
                  )}
                </li>
              );
            })}
          </ul>
        </section>
      )}

      {(data.replication.available || approved) && (
        <section className="grid gap-2" aria-labelledby={`${job.id}-media-replication`}>
          <h4 id={`${job.id}-media-replication`} className="font-medium">
            Replication
          </h4>
          {approved ? (
            <p className="text-muted-foreground">
              Approved: {approved.files.toLocaleString()} files, {approved.replicated.toLocaleString()} added to replication, {approved.variants.toLocaleString()} streaming variants queued.
            </p>
          ) : (
            <>
              <p className="text-muted-foreground">
                While importing, Sonara held back {data.replication.on_import_rules ? "the replication rules that copy new files and " : ""}the streaming variants made on import for these files. Approve to run them now.
              </p>
              {canReplicate ? (
                <div>
                  <Button variant="outline" onClick={() => replicate.mutate()} disabled={replicate.isPending}>
                    {replicate.isPending ? "Approving…" : "Approve replication"}
                  </Button>
                </div>
              ) : (
                <p className="text-muted-foreground">Someone who manages storage can approve it.</p>
              )}
              {replicate.isError && (
                <p className="text-destructive" role="alert">
                  {errorMessage(replicate.error)}
                </p>
              )}
            </>
          )}
        </section>
      )}
    </div>
  );
}

/** Wizard step `libraries`: media mode per library (administrators). */
export const MediaModes: MigrationPart<PlanPartProps> = { available: true, owner: "MA", heading: "Music files", permission: "migration.manage", Component: MediaModesPart };

/** Source page and wizard step `libraries`: where the source's paths are in Sonara (administrators). */
export const PathMappings: MigrationPart<SourcePartProps> = { available: true, owner: "MA", heading: "Path mappings", permission: "migration.manage", Component: PathMappingsPart };

/** Job page: the media side of a job (libraries adopted, scans, copies, replication held back), on jobs with audio files. */
export const MediaResult: MigrationPart<JobPartProps> = {
  available: true,
  owner: "MA",
  heading: "Audio files",
  appliesTo: ({ job }) => job.stages.some((s) => s.stage === "media"),
  Component: MediaResultPart,
};

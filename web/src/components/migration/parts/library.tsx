"use client";

/**
 * Sonara Migration (Phase 38), ML: options for playlists, smart playlists, favorites, ratings, follows and tags in the
 * wizard (playlist conflict mode, visibility and folders, the CSV column mapping preview of playlist files, what
 * happens to smart playlist rules Sonara can't express, favorite-from-rating, wishlist for liked tracks) and the smart
 * playlist compatibility table on a job's page (per playlist: what translates, what doesn't, what will happen, and a
 * per-playlist choice while the preview waits for approval). Helpers and the column client: `lib/migration/library.ts`.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle } from "lucide-react";
import { useId, useState, type ReactNode } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { SwitchRow } from "@/components/ui/form-field";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { Table, TableBody, TableCaption, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { migrationApi, migrationKeys } from "@/lib/migration/api";
import {
  CONFLICT_LABELS,
  CSV_COLUMN_LABELS,
  CSV_COLUMNS,
  OUTCOME_LABELS,
  OUTCOME_TONES,
  SMART_OUTCOMES,
  UNTRANSLATABLE_LABELS,
  UNTRANSLATABLE_MODES,
  choosable,
  conflictChange,
  conflictOf,
  duplicateHeaders,
  favoriteThreshold,
  isCsvError,
  libraryApi,
  libraryKeys,
  mappingOf,
  perPlaylistChange,
  playlistOptions,
  settingsWithMapping,
  smartCompatibility,
  smartOptions,
  sortSummary,
  withOption,
  type CompatibilityRow,
  type CsvColumn,
  type CsvFileColumns,
  type CsvMapping,
  type UntranslatableMode,
} from "@/lib/migration/library";
import { PLAYLIST_CONFLICTS, type PlanView, type PlaylistConflict, type SourceView } from "@/lib/migration/types";
import type { CategoryOptionsPart, CategoryOptionsProps, JobPartProps, MigrationPart } from "./types";

const NONE = "__none__";
const PLAN_CHOICE = "__plan__";

function Note({ children }: { children: ReactNode }) {
  return <p className="text-[0.8rem] text-muted-foreground">{children}</p>;
}

function Choices<T extends string>({ legend, value, options, onChange, disabled, testId }: { legend: string; value: T; options: { value: T; label: string; description?: string }[]; onChange: (value: T) => void; disabled?: boolean; testId?: string }) {
  const id = useId();
  return (
    <fieldset className="grid gap-2" data-testid={testId}>
      <legend className="mb-1 text-sm font-medium">{legend}</legend>
      <RadioGroup value={value} onValueChange={(v) => onChange(v as T)} disabled={disabled} aria-label={legend}>
        {options.map((o) => (
          <div key={o.value} className="flex items-start gap-3">
            <RadioGroupItem value={o.value} id={`${id}-${o.value}`} aria-describedby={o.description ? `${id}-${o.value}-d` : undefined} className="mt-0.5" />
            <div className="grid gap-0.5">
              <Label htmlFor={`${id}-${o.value}`} className="text-sm font-normal">
                {o.label}
              </Label>
              {o.description && (
                <p id={`${id}-${o.value}-d`} className="text-[0.8rem] text-muted-foreground">
                  {o.description}
                </p>
              )}
            </div>
          </div>
        ))}
      </RadioGroup>
    </fieldset>
  );
}

function Toggle({ title, description, checked, onChange, disabled }: { title: string; description?: string; checked: boolean; onChange: (checked: boolean) => void; disabled?: boolean }) {
  return <SwitchRow title={title} description={description} disabled={disabled} control={(props) => <Switch {...props} checked={checked} onCheckedChange={onChange} disabled={disabled} />} />;
}

const VISIBILITY = [
  { value: "private" as const, label: "Private", description: "Only you see the imported playlists. You can share them afterwards." },
  { value: "keep" as const, label: "As in the source", description: "Public playlists are visible to everyone signed in here; shared ones are shared." },
];

// --- playlists ------------------------------------------------------------------------------------------------------

function ConflictMode({ plan, disabled }: { plan: PlanView; disabled?: boolean }) {
  const queryClient = useQueryClient();
  const save = useMutation({
    mutationFn: (mode: PlaylistConflict) => migrationApi.updatePlan(plan.id, conflictChange(plan, mode)),
    onSuccess: (updated) => {
      queryClient.setQueryData(migrationKeys.plan(plan.id), updated);
      void queryClient.invalidateQueries({ queryKey: migrationKeys.plan(plan.id) });
    },
    onError: (error) => toast.error("Couldn’t change what happens to playlists with the same name", { description: errorMessage(error) }),
  });
  // the saved plan until the page's plan catches up (whichever changed last)
  const latest = save.data && save.data.updated_at > plan.updated_at ? save.data : plan;
  const value = save.isPending && save.variables ? save.variables : conflictOf(latest);
  return (
    <Choices
      legend="When you already have a playlist with the same name"
      value={value}
      options={PLAYLIST_CONFLICTS.map((c) => ({ value: c, ...CONFLICT_LABELS[c] }))}
      onChange={(mode) => save.mutate(mode)}
      disabled={disabled || save.isPending}
      testId="playlist-conflict"
    />
  );
}

function PlaylistsOptions({ value, onChange, plan, source, disabled }: CategoryOptionsProps) {
  const opts = playlistOptions(value);
  const set = (key: string, next: unknown) => onChange(withOption(value, key, next));
  return (
    <div className="grid gap-5">
      <ConflictMode plan={plan} disabled={disabled} />
      <Note>A playlist imported earlier from this source is updated in place, never asked about again. Tracks Sonara doesn’t have yet keep their place as empty slots that fill in once they’re added.</Note>
      <Choices legend="Who sees the imported playlists" value={opts.visibility} options={VISIBILITY} onChange={(v) => set("visibility", v === "private" ? undefined : v)} disabled={disabled} />
      <div className="divide-y">
        <Toggle title="Keep folders" description="Playlists stay in the source’s folders (created here when missing; folders nested deeper than Sonara allows are joined)." checked={opts.folders} onChange={(v) => set("folders", v ? undefined : false)} disabled={disabled} />
        <Toggle title="Import playlist artwork" description="The source’s cover becomes the playlist’s cover where the source offers one." checked={opts.artwork} onChange={(v) => set("artwork", v ? undefined : false)} disabled={disabled} />
        <Toggle title="List unmatched tracks for review" description="Each track Sonara couldn’t match goes to the review queue with the playlists and places it appears in." checked={opts.review_unmatched} onChange={(v) => set("review_unmatched", v ? undefined : false)} disabled={disabled} />
      </div>
      {source?.adapter === "files" && <CsvColumns source={source} disabled={disabled} />}
    </div>
  );
}

// --- CSV column mapping -----------------------------------------------------------------------------------------------

function CsvColumns({ source, disabled }: { source: SourceView; disabled?: boolean }) {
  const columns = useQuery({ queryKey: libraryKeys.columns(source.id), queryFn: () => libraryApi.columns(source.id) });
  if (columns.isPending) {
    return (
      <LoadingRegion label="Reading the columns of your files">
        <ListSkeleton rows={2} />
      </LoadingRegion>
    );
  }
  if (columns.isError) return <ErrorState error={columns.error} title="Couldn’t read the columns of your files" onRetry={() => void columns.refetch()} />;
  const files = columns.data.files;
  if (files.length === 0) return null;
  return (
    <section className="grid gap-4" aria-labelledby={`csv-${source.id}`} data-testid="csv-columns">
      <div className="grid gap-1">
        <h3 id={`csv-${source.id}`} className="text-sm font-medium">
          Columns in your spreadsheet files
        </h3>
        <Note>Check that each column is read as the right thing. Sonara recognizes exports from common services; correct anything it got wrong.</Note>
      </div>
      {files.map((file, index) =>
        isCsvError(file) ? (
          <div key={file.upload_id ?? index} role="alert" className="flex items-start gap-2 rounded-xl border border-destructive/30 bg-destructive/5 p-3 text-sm">
            <AlertTriangle className="mt-0.5 size-4 shrink-0 text-destructive" aria-hidden />
            <span>
              <span className="font-medium">{file.name}</span>: {file.error}
            </span>
          </div>
        ) : (
          <CsvFileEditor key={`${file.upload_id ?? index}:${JSON.stringify(file.columns)}`} source={source} file={file} disabled={disabled} />
        ),
      )}
    </section>
  );
}

function CsvFileEditor({ source, file, disabled }: { source: SourceView; file: CsvFileColumns; disabled?: boolean }) {
  const queryClient = useQueryClient();
  const initial = mappingOf(file);
  const [mapping, setMapping] = useState<CsvMapping>(initial);
  const changed = CSV_COLUMNS.some((c) => mapping[c] !== initial[c]);
  const duplicates = duplicateHeaders(mapping);
  const uploadId = file.upload_id;
  const save = useMutation({
    mutationFn: async () => {
      if (!uploadId) throw new Error("This file can’t be corrected.");
      const latest = await migrationApi.source(source.id); // the newest settings: other files' corrections stay
      return migrationApi.updateSource(source.id, { settings: settingsWithMapping(latest, uploadId, mapping) });
    },
    onSuccess: (updated) => {
      queryClient.setQueryData(migrationKeys.source(source.id), updated);
      void queryClient.invalidateQueries({ queryKey: migrationKeys.source(source.id) });
      toast.success(`Columns of ${file.name} saved`);
    },
    onError: (error) => toast.error("Couldn’t save the columns", { description: errorMessage(error) }),
  });
  const shown = CSV_COLUMNS.filter((c) => mapping[c] !== null);
  const headingId = useId();
  return (
    <div className="grid gap-3 rounded-xl border p-4" aria-labelledby={headingId} role="group" data-testid="csv-file">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <p id={headingId} className="min-w-0 truncate text-sm font-medium">
          {file.name}
        </p>
        {file.preset ? <ToneBadge tone="good">Recognized: {file.preset.label}</ToneBadge> : <ToneBadge tone="neutral">Columns matched by name</ToneBadge>}
      </div>
      {mapping.title === null && (
        <p role="alert" className="text-[0.8rem] text-destructive">
          Choose the column with the track titles: without it this file can’t be imported.
        </p>
      )}
      {duplicates.length > 0 && (
        <p role="alert" className="text-[0.8rem] text-destructive">
          {duplicates.map((h) => `“${h}”`).join(", ")} {duplicates.length === 1 ? "is" : "are"} chosen for more than one column.
        </p>
      )}
      <div className="grid gap-x-4 gap-y-2 sm:grid-cols-2">
        {CSV_COLUMNS.map((column) => (
          <ColumnSelect key={column} column={column} headers={file.headers} value={mapping[column]} onChange={(header) => setMapping((m) => ({ ...m, [column]: header }))} disabled={disabled || save.isPending || !uploadId} />
        ))}
      </div>
      {file.sample.length > 0 && shown.length > 0 && (
        <Table>
          <TableCaption className="text-left">The first rows as Sonara reads them{changed ? " (saved mapping; save to see your changes)" : ""}.</TableCaption>
          <TableHeader>
            <TableRow>
              {CSV_COLUMNS.filter((c) => file.columns[c]).map((c) => (
                <TableHead key={c} scope="col">
                  {CSV_COLUMN_LABELS[c]}
                </TableHead>
              ))}
            </TableRow>
          </TableHeader>
          <TableBody>
            {file.sample.map((row, i) => (
              <TableRow key={i}>
                {CSV_COLUMNS.filter((c) => file.columns[c]).map((c) => (
                  <TableCell key={c} className="max-w-48 truncate">
                    {row[c] ?? ""}
                  </TableCell>
                ))}
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}
      <div className="flex flex-wrap gap-2">
        <Button size="sm" onClick={() => save.mutate()} disabled={!changed || disabled || save.isPending || mapping.title === null || duplicates.length > 0 || !uploadId}>
          {save.isPending ? "Saving…" : "Save columns"}
        </Button>
        {changed && (
          <Button size="sm" variant="outline" onClick={() => setMapping(initial)} disabled={save.isPending}>
            Undo changes
          </Button>
        )}
      </div>
    </div>
  );
}

function ColumnSelect({ column, headers, value, onChange, disabled }: { column: CsvColumn; headers: string[]; value: string | null; onChange: (header: string | null) => void; disabled?: boolean }) {
  const id = useId();
  return (
    <div className="grid gap-1">
      <Label htmlFor={id} className="text-[0.8rem] font-medium">
        {CSV_COLUMN_LABELS[column]}
      </Label>
      <Select value={value ?? NONE} onValueChange={(v) => onChange(v === NONE ? null : v)} disabled={disabled}>
        <SelectTrigger id={id} className="w-full min-w-0">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value={NONE}>Not in this file</SelectItem>
          {headers
            .filter((h) => h !== "")
            .map((h) => (
              <SelectItem key={h} value={h}>
                {h}
              </SelectItem>
            ))}
        </SelectContent>
      </Select>
    </div>
  );
}

// --- smart playlists, ratings, favorites, follows, tags ---------------------------------------------------------------

function SmartOptionsForm({ value, onChange, disabled }: CategoryOptionsProps) {
  const opts = smartOptions(value);
  return (
    <div className="grid gap-5">
      <Choices
        legend="When a smart playlist has rules Sonara can’t express"
        value={opts.untranslatable}
        options={UNTRANSLATABLE_MODES.map((m) => ({ value: m, ...UNTRANSLATABLE_LABELS[m] }))}
        onChange={(m) => onChange(withOption(value, "untranslatable", m === "keep" ? undefined : m))}
        disabled={disabled}
        testId="smart-untranslatable"
      />
      <Note>The preview lists every smart playlist with the rules that translate, those that don’t and what will happen; you can choose per playlist there. A smart playlist whose rules all fail to translate is never created as one that matches everything.</Note>
      <Choices legend="Who sees the imported smart playlists" value={opts.visibility} options={VISIBILITY} onChange={(v) => onChange(withOption(value, "visibility", v === "private" ? undefined : v))} disabled={disabled} />
      <Note>With the same name as one of yours, a smart playlist is created beside it (Keep both, Merge, Add to the end, Replace), skipped (Skip it) or left for review (Ask me): smart playlists are never merged into another.</Note>
    </div>
  );
}

const THRESHOLDS = [
  { value: "off", label: "Don’t add favorites from ratings" },
  { value: "5", label: "Tracks rated 5 stars" },
  { value: "4", label: "Tracks rated 4 stars or more" },
  { value: "3", label: "Tracks rated 3 stars or more" },
];

function RatingsOptions({ value, onChange, disabled }: CategoryOptionsProps) {
  const threshold = favoriteThreshold(value);
  const id = useId();
  return (
    <div className="grid gap-4">
      <Note>Ratings become 1 to 5 stars from the source’s scale (halves round up, so 2.5 is 3 stars); 0 means unrated and adds nothing. A rating you already gave a track here stays yours. Album and artist ratings aren’t imported: Sonara rates tracks.</Note>
      <div className="grid gap-1.5">
        <Label htmlFor={id} className="text-sm font-medium">
          Also add favorites from ratings
        </Label>
        <Select value={threshold === null ? "off" : String(threshold)} onValueChange={(v) => onChange(withOption(value, "favorite_from_rating_at_least", v === "off" ? undefined : Number(v)))} disabled={disabled}>
          <SelectTrigger id={id} className="w-full min-w-0 sm:w-80" aria-describedby={`${id}-hint`}>
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {THRESHOLDS.map((t) => (
              <SelectItem key={t.value} value={t.value}>
                {t.label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <p id={`${id}-hint`} className="text-[0.8rem] text-muted-foreground">
          Off unless you choose it.
        </p>
      </div>
    </div>
  );
}

function FavoritesOptions({ value, onChange, disabled }: CategoryOptionsProps) {
  const wishlist = value?.wishlist_unmatched === true;
  return (
    <div className="grid gap-3">
      <Note>Liked tracks, albums and artists keep the date you liked them. Importing them doesn’t notify anyone or start automations for each one.</Note>
      <Toggle title="Add liked tracks you don’t have to your wishlist" description="Off: they’re kept with the migration and become favorites once the tracks are in your library." checked={wishlist} onChange={(v) => onChange(withOption(value, "wishlist_unmatched", v ? true : undefined))} disabled={disabled} />
    </div>
  );
}

function LibraryOptionsPart(props: CategoryOptionsProps) {
  switch (props.category) {
    case "playlists":
      return <PlaylistsOptions {...props} />;
    case "smart_playlists":
      return <SmartOptionsForm {...props} />;
    case "ratings":
      return <RatingsOptions {...props} />;
    case "favorites":
      return <FavoritesOptions {...props} />;
    case "follows":
      return <Note>Artists are followed with the date you followed them in the source. Following doesn’t turn on release monitoring. Artists past your follow limit wait in the review queue instead of being dropped.</Note>;
    case "tags":
      return <Note>Tags are shared by everyone on this server, so only an administrator imports them, from a server source. Tags you already have with the same name are reused.</Note>;
    default:
      return null;
  }
}

// --- smart playlist compatibility (job page) ----------------------------------------------------------------------------

function SmartCompatibilityPart({ job, canManage }: JobPartProps) {
  const me = useCurrentUser();
  const queryClient = useQueryClient();
  const preview = useQuery({ queryKey: migrationKeys.preview(job.id), queryFn: () => migrationApi.preview(job.id), enabled: job.preview_at !== null });
  const editable = job.state === "ready" && job.plan_id !== null;
  const plan = useQuery({ queryKey: migrationKeys.plan(job.plan_id ?? ""), queryFn: () => migrationApi.plan(job.plan_id as string), enabled: editable });
  const canChoose = editable && plan.data !== undefined && (plan.data.owner_id === me.id || canManage);
  const choose = useMutation({
    mutationFn: async ({ row, mode }: { row: CompatibilityRow; mode: UntranslatableMode | null }) => {
      if (!plan.data) throw new Error("The plan isn’t loaded.");
      const updated = await migrationApi.updatePlan(plan.data.id, perPlaylistChange(plan.data, row.source_id, mode));
      queryClient.setQueryData(migrationKeys.plan(updated.id), updated);
      return migrationApi.previewAgain(job.id);
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: migrationKeys.job(job.id) });
      if (job.plan_id) void queryClient.invalidateQueries({ queryKey: migrationKeys.plan(job.plan_id) });
      toast.success("Choice saved. The preview is being made again.");
    },
    onError: (error) => toast.error("Couldn’t save your choice", { description: errorMessage(error) }),
  });

  if (job.preview_at === null || (preview.isError && isApiError(preview.error) && preview.error.details?.reason === "no_preview")) {
    return <Note>The table of smart playlist rules appears with the preview.</Note>;
  }
  if (preview.isPending) {
    return (
      <LoadingRegion label="Loading the smart playlist rules">
        <ListSkeleton rows={2} />
      </LoadingRegion>
    );
  }
  if (preview.isError) return <ErrorState error={preview.error} title="Couldn’t load the smart playlist rules" onRetry={() => void preview.refetch()} />;
  const summary = smartCompatibility(preview.data.preview);
  if (!summary) return <Note>This migration doesn’t import smart playlists.</Note>;
  if (summary.rows.length === 0) return <Note>The source has no smart playlists to import.</Note>;
  const per = smartOptions(plan.data?.categories.smart_playlists?.options).per_playlist;
  const planMode = UNTRANSLATABLE_LABELS[summary.untranslatable].label.toLowerCase();
  return (
    <div className="grid gap-3" data-testid="smart-compatibility">
      <ul className="flex flex-wrap gap-2" aria-label="Smart playlists by outcome">
        {SMART_OUTCOMES.filter((o) => summary.counts[o] > 0).map((o) => (
          <li key={o}>
            <ToneBadge tone={OUTCOME_TONES[o]}>
              {OUTCOME_LABELS[o]}: {summary.counts[o].toLocaleString()}
            </ToneBadge>
          </li>
        ))}
      </ul>
      {!summary.complete && <Note>The preview read part of the source in the time it had: the migration reads all of it.</Note>}
      {summary.total !== null && summary.total > summary.rows.length && <Note>Showing the first {summary.rows.length.toLocaleString()} of {summary.total.toLocaleString()} smart playlists.</Note>}
      <Table>
        <TableCaption className="text-left">Which rules of each smart playlist Sonara can express, and what the migration will do with it.</TableCaption>
        <TableHeader>
          <TableRow>
            <TableHead scope="col">Smart playlist</TableHead>
            <TableHead scope="col">What happens</TableHead>
            <TableHead scope="col">Rules</TableHead>
            {canChoose && <TableHead scope="col">Your choice</TableHead>}
          </TableRow>
        </TableHeader>
        <TableBody>
          {summary.rows.map((row) => (
            <TableRow key={row.source_id} className="align-top">
              <TableCell className="max-w-56">
                <span className="block truncate font-medium">{row.name || "Untitled"}</span>
                {row.format !== "snapshot" && <span className="text-xs text-muted-foreground">{row.format === "nsp" ? "Navidrome" : row.format === "sonara" ? "Sonara" : row.format}</span>}
              </TableCell>
              <TableCell>
                <ToneBadge tone={OUTCOME_TONES[row.outcome]}>{OUTCOME_LABELS[row.outcome]}</ToneBadge>
                {row.reason && <p className="mt-1 text-xs text-muted-foreground">{row.reason}</p>}
              </TableCell>
              <TableCell className="min-w-56">
                <RuleDetails row={row} />
              </TableCell>
              {canChoose && (
                <TableCell>
                  {choosable(row) ? (
                    <PerPlaylistChoice row={row} value={per[row.source_id] ?? null} planMode={planMode} onChange={(mode) => choose.mutate({ row, mode })} disabled={choose.isPending} />
                  ) : (
                    <span className="text-xs text-muted-foreground">Nothing to choose</span>
                  )}
                </TableCell>
              )}
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}

function RuleDetails({ row }: { row: CompatibilityRow }) {
  if (row.conditions === undefined) return <span className="text-xs text-muted-foreground">The source doesn’t offer its rules: its current {row.entries.toLocaleString()} tracks are imported.</span>;
  const sorted = sortSummary(row);
  return (
    <div className="grid gap-1 text-xs">
      <span>
        {row.translated ?? 0} of {row.conditions} {row.conditions === 1 ? "condition translates" : "conditions translate"}
      </span>
      {(row.untranslated?.length ?? 0) > 0 && (
        <div>
          <span className="font-medium">Can’t be expressed:</span>
          <ul className="ml-4 list-disc">
            {row.untranslated?.map((u, i) => (
              <li key={i}>{u}</li>
            ))}
          </ul>
        </div>
      )}
      {sorted && <span className="text-muted-foreground">{sorted}</span>}
      {(row.notes?.length ?? 0) > 0 && (
        <ul className="ml-4 list-disc text-muted-foreground">
          {row.notes?.map((n, i) => (
            <li key={i}>{n}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

function PerPlaylistChoice({ row, value, planMode, onChange, disabled }: { row: CompatibilityRow; value: UntranslatableMode | null; planMode: string; onChange: (mode: UntranslatableMode | null) => void; disabled?: boolean }) {
  const modes = UNTRANSLATABLE_MODES.filter((m) => (m !== "exclude" || row.can_create_without) && (m !== "snapshot" || row.entries > 0));
  return (
    <Select value={value ?? PLAN_CHOICE} onValueChange={(v) => onChange(v === PLAN_CHOICE ? null : (v as UntranslatableMode))} disabled={disabled}>
      <SelectTrigger className="w-56 min-w-0" aria-label={`What happens to ${row.name || "this smart playlist"}`}>
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={PLAN_CHOICE}>As for all ({planMode})</SelectItem>
        {modes.map((m) => (
          <SelectItem key={m} value={m}>
            {UNTRANSLATABLE_LABELS[m].label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

/** Wizard steps `categories`/`matching`: options per library data category. */
export const LibraryOptions: CategoryOptionsPart = {
  available: true,
  owner: "ML",
  heading: "Playlists and library data",
  categories: ["playlists", "smart_playlists", "favorites", "ratings", "follows", "tags"],
  Component: LibraryOptionsPart,
};

/**
 * Job page and review center: which smart playlist rules translate, partly translate or don't. On the job page: with the
 * preview while it waits for approval, and afterwards on jobs that imported smart playlists.
 */
export const SmartCompatibility: MigrationPart<JobPartProps> = {
  available: true,
  owner: "ML",
  heading: "Smart playlist rules",
  appliesTo: ({ job }) => job.preview_at !== null && (job.state === "ready" || job.stages.some((s) => s.category === "smart_playlists")),
  Component: SmartCompatibilityPart,
};

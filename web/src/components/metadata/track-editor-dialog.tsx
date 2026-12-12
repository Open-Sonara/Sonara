"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { usePathname, useRouter } from "next/navigation";
import { useMemo, useState, type FormEvent } from "react";
import { toast } from "sonner";
import { FormAlert } from "@/components/auth/form-alert";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import type { FieldControlProps } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { tagsApi, tracksApi } from "@/lib/api/endpoints";
import { toPlayerTrack } from "@/lib/library/track-mapping";
import { usePlayerStore } from "@/stores/player-store";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { MoodAssignment, MoodKind, PrecedenceCategory, TrackLanguageValue, TrackMetadata } from "@/lib/api/types";
import {
  hasChanges,
  locksFromFields,
  trackDiff,
  trackEditBody,
  trackFormFromMetadata,
  trackLockName,
  validateTrackForm,
  type LockState,
  type TrackFormState,
} from "@/lib/metadata/edit";
import { languageLabel, languageOrigin } from "@/lib/metadata/languages";
import { PRECEDENCE_INFO } from "@/lib/metadata/precedence";
import { confidenceLabel } from "@/lib/metadata/review";
import { fieldLabel, formatChangeValue, sourceName } from "@/lib/metadata/sources";
import { AnalysisPanel } from "./analysis-panel";
import { StarRating } from "@/components/library/star-rating";
import { ArtistListInput } from "./artist-list-input";
import { TagPicker } from "./tag-picker";
import { EnrichmentPanel } from "./enrichment-panel";
import { LanguageInput } from "./language-input";
import { MoodPicker } from "./mood-picker";
import { ChangeHistory } from "./change-history";
import { MetadataHistoryRestore } from "@/components/vault/recovery/metadata-restore";
import { MetaField } from "./field-chrome";
import { GenrePicker } from "./genre-picker";
import { TriStateField } from "./tri-state";
import { useEditToast, useRefreshCatalog } from "./use-metadata-actions";

/** Server field names → form field names. */
function mapServerErrors(fields: Record<string, string>): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [key, message] of Object.entries(fields)) {
    const name = key === "genres" || key.startsWith("genre_ids") ? "genre_ids" : key.split(".")[0];
    out[name] = message.charAt(0).toUpperCase() + message.slice(1);
  }
  return out;
}

/**
 * The page to go to after an edit: the track's own page when you were on the album or artist page it just left (an
 * album or artist left empty is removed, so that page would no longer exist).
 */
export function pageAfterEdit(pathname: string, before: TrackMetadata["track"], after: TrackMetadata["track"]): string | null {
  const leftAlbum = before.album !== null && before.album.id !== after.album?.id && pathname === `/albums/${before.album.id}`;
  const leftArtist = before.artists.some((a) => pathname === `/artists/${a.id}` && !after.artists.some((b) => b.id === a.id));
  return leftAlbum || leftArtist ? `/tracks/${after.id}` : null;
}

function DetailsForm({ meta, onDone }: { meta: TrackMetadata; onDone: () => void }) {
  const queryClient = useQueryClient();
  const router = useRouter();
  const pathname = usePathname();
  const refresh = useRefreshCatalog();
  const editToast = useEditToast();
  const initial = useMemo(() => trackFormFromMetadata(meta), [meta]);
  const initialLocks = useMemo(() => locksFromFields(meta.fields), [meta]);
  const [form, setForm] = useState<TrackFormState>(initial);
  const [locks, setLocks] = useState<LockState>(initialLocks);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const diff = trackDiff(initial, form, initialLocks, locks);
  const initialTags = useMemo(() => tagIds(meta), [meta]);
  const [tags, setTags] = useState<string[]>(initialTags);
  const tagsChanged = [...tags].sort().join() !== [...initialTags].sort().join();
  const fieldsDirty = hasChanges(diff);
  const dirty = fieldsDirty || tagsChanged;

  const save = useMutation({
    mutationFn: async () => {
      const result = fieldsDirty ? await tracksApi.update(meta.track.id, trackEditBody(initial, form, initialLocks, locks)) : null;
      // Tags aren't part of the edit history; they're set on their own.
      if (tagsChanged) await tagsApi.setTrackTags(meta.track.id, tags);
      return result;
    },
    onSuccess: (result) => {
      if (result) {
        queryClient.setQueryData(queryKeys.trackMetadata(meta.track.id), result);
        // The player and queue show the new title, artists and cover right away.
        usePlayerStore.getState().updateTracks([toPlayerTrack(result.track)]);
      }
      void refresh();
      editToast(`Saved “${result?.track.title ?? meta.track.title}”`, result?.change_set_id ?? null);
      onDone();
      const next = result ? pageAfterEdit(pathname, meta.track, result.track) : null;
      if (next) router.push(next);
    },
    onError: (error) => {
      if (isApiError(error) && Object.keys(error.fields).length) setErrors(mapServerErrors(error.fieldErrors));
      else setErrors({ form: errorMessage(error, "Couldn’t save the changes.") });
    },
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const next = validateTrackForm(form);
    setErrors(next);
    if (Object.keys(next).length === 0 && dirty) save.mutate();
  };

  const set = <K extends keyof TrackFormState>(key: K, value: TrackFormState[K]) => setForm((f) => ({ ...f, [key]: value }));
  const chrome = (key: keyof TrackFormState, fieldName: string = key) => {
    const lock = trackLockName(key);
    return {
      label: fieldLabel(fieldName),
      field: meta.fields[fieldName],
      locked: Boolean(locks[lock]),
      willLock: diff.edited.has(lock) && !locks[lock],
      onToggleLock: () => setLocks((l) => ({ ...l, [lock]: !l[lock] })),
      error: errors[key],
    };
  };
  // Render-prop factories for plain inputs (not components: they only build the control element).
  function text(key: "title" | "album" | "album_artist" | "isrc" | "composer", placeholder?: string) {
    const render = (control: FieldControlProps) => <Input {...control} value={form[key]} onChange={(e) => set(key, e.target.value)} placeholder={placeholder} />;
    render.displayName = `text-${key}`;
    return render;
  }
  function number(key: "track_number" | "disc_number" | "year") {
    const render = (control: FieldControlProps) => (
      <Input {...control} value={form[key]} onChange={(e) => set(key, e.target.value)} inputMode="numeric" className="font-mono" />
    );
    render.displayName = `number-${key}`;
    return render;
  }

  return (
    <form noValidate onSubmit={submit} className="grid min-w-0 gap-5">
      <FormAlert>{errors.form}</FormAlert>
      <p className="text-xs text-muted-foreground">
        Editing a field locks it, so scans and enrichment never overwrite it. Unlock a field to go back to the value from your files.
      </p>
      <MetaField {...chrome("title")}>{text("title")}</MetaField>
      <div className="grid min-w-0 gap-4 sm:grid-cols-2">
        <MetaField {...chrome("artists")}>
          {(control) => (
            <ArtistListInput
              id={control.id}
              label="Artists"
              value={form.artists}
              onChange={(v) => set("artists", v)}
              invalid={control["aria-invalid"]}
              describedBy={control["aria-describedby"]}
            />
          )}
        </MetaField>
        <MetaField {...chrome("featured_artists")}>
          {(control) => (
            <ArtistListInput
              id={control.id}
              label="Featured artists"
              placeholder="Add a featured artist"
              value={form.featured_artists}
              onChange={(v) => set("featured_artists", v)}
              invalid={control["aria-invalid"]}
              describedBy={control["aria-describedby"]}
            />
          )}
        </MetaField>
      </div>
      <div className="grid min-w-0 gap-4 sm:grid-cols-2">
        <MetaField {...chrome("album")} hint="Leave empty to take the track off its album.">
          {text("album")}
        </MetaField>
        <MetaField {...chrome("album_artist")} onToggleLock={undefined} hint="Shares the album’s lock.">
          {text("album_artist")}
        </MetaField>
      </div>
      <div className="grid min-w-0 grid-cols-2 gap-4 sm:grid-cols-3">
        <MetaField {...chrome("track_number")}>{number("track_number")}</MetaField>
        <MetaField {...chrome("disc_number")}>{number("disc_number")}</MetaField>
        <MetaField {...chrome("year")}>{number("year")}</MetaField>
      </div>
      <div className="grid min-w-0 gap-4 sm:grid-cols-2">
        <MetaField {...chrome("explicit")}>
          {(control) => <TriStateField {...control} value={form.explicit} onChange={(v) => set("explicit", v)} labels={{ yes: "Explicit", no: "Clean", unknown: "Unknown" }} />}
        </MetaField>
        <MetaField {...chrome("isrc")} hint="12 characters, e.g. USRC17607839.">
          {text("isrc", "e.g. USRC17607839")}
        </MetaField>
      </div>
      <MetaField {...chrome("composer")}>{text("composer")}</MetaField>
      <MetaField
        {...chrome("genre_ids", "genres")}
        hint={
          meta.genres.length > 0 ? (
            <span>
              Found:{" "}
              {meta.genres.map((g, i) => (
                <span key={`${g.id}-${g.source}`}>
                  {i > 0 && ", "}
                  {g.name} <span className="text-muted-foreground/80">({sourceName(g.source).toLowerCase()})</span>
                </span>
              ))}
              . Locking genres without changing them keeps the current ones as your choice.
            </span>
          ) : (
            "No genres from your files. Up to 10 per track."
          )
        }
      >
        {(control) => (
          <GenrePicker
            id={control.id}
            value={form.genre_ids}
            onChange={(v) => set("genre_ids", v)}
            invalid={control["aria-invalid"]}
            describedBy={control["aria-describedby"]}
          />
        )}
      </MetaField>
      <div className="grid min-w-0 gap-4 sm:grid-cols-2">
        <MetaField {...chrome("mood_ids", "moods")} hint={assignmentHint(meta, "mood")}>
          {(control) => (
            <MoodPicker kind="mood" id={control.id} value={form.mood_ids} onChange={(v) => set("mood_ids", v)} invalid={control["aria-invalid"]} describedBy={control["aria-describedby"]} />
          )}
        </MetaField>
        <MetaField {...chrome("activity_ids", "activities")} hint={assignmentHint(meta, "activity")}>
          {(control) => (
            <MoodPicker
              kind="activity"
              id={control.id}
              value={form.activity_ids}
              onChange={(v) => set("activity_ids", v)}
              invalid={control["aria-invalid"]}
              describedBy={control["aria-describedby"]}
            />
          )}
        </MetaField>
      </div>
      {(meta.suggestions?.length ?? 0) > 0 && <MoodSuggestions trackId={meta.track.id} suggestions={meta.suggestions ?? []} disabled={dirty} />}
      <MetaField label="Tags" error={errors.tags} hint="Shared labels for browsing and smart playlists, e.g. “road trip”. Not written to your files.">
        {(control) => <TagPicker id={control.id} value={tags} onChange={setTags} invalid={control["aria-invalid"]} describedBy={control["aria-describedby"]} />}
      </MetaField>
      <MetaField {...chrome("languages")} hint={languageHint(meta)}>
        {(control) => <LanguageInput id={control.id} value={form.languages} onChange={(v) => set("languages", v)} invalid={control["aria-invalid"]} describedBy={control["aria-describedby"]} />}
      </MetaField>
      <DialogFooter className="sticky -bottom-4 z-10 bg-popover">
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={!dirty || save.isPending}>
          {save.isPending ? "Saving…" : "Save"}
        </Button>
      </DialogFooter>
    </form>
  );
}

function tagIds(meta: TrackMetadata): string[] {
  const value = meta.fields.tags?.value;
  return Array.isArray(value) ? value.map((t) => String((t as { id: unknown }).id)) : [];
}

function languageHint(meta: TrackMetadata): string {
  const value = meta.fields.languages?.value;
  const items = Array.isArray(value) ? (value as TrackLanguageValue[]) : [];
  if (items.length === 0) return "No language known. Instrumental tracks use “zxx”.";
  return "Currently: " + items.map((l) => languageLabel(l.code) + " (" + languageOrigin(l).toLowerCase() + ")").join(", ") + ".";
}

/** "Found: Happy (file tags, high confidence)" under the moods/activities fields. */
function assignmentHint(meta: TrackMetadata, kind: MoodKind): string {
  const items = (meta.moods ?? []).filter((m) => m.kind === kind && m.source !== "user");
  const noun = kind === "mood" ? "moods" : "activities";
  if (items.length === 0) return "No automatic " + noun + ". Setting them locks the list.";
  return "Found: " + items.map((m) => m.name + " (" + sourceName(m.source).toLowerCase() + ", " + confidenceLabel(m.confidence) + ")").join(", ") + ". Setting them locks the list.";
}

/** Uncertain moods/activities waiting for a decision (applied immediately, kept across re-classification). */
function MoodSuggestions({ trackId, suggestions, disabled }: { trackId: string; suggestions: MoodAssignment[]; disabled: boolean }) {
  const queryClient = useQueryClient();
  const refresh = useRefreshCatalog();
  const decide = useMutation({
    mutationFn: ({ id, accept }: { id: string; accept: boolean }) => (accept ? tracksApi.acceptMood(trackId, id) : tracksApi.dismissMood(trackId, id)),
    onSuccess: (_, { accept }) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.trackMetadata(trackId) });
      void refresh();
      toast.success(accept ? "Suggestion accepted" : "Suggestion dismissed");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save that decision.")),
  });
  return (
    <section className="grid min-w-0 gap-2 rounded-xl border border-dashed bg-background/40 p-3" aria-labelledby="mood-suggestions-title" data-testid="mood-suggestions">
      <h3 id="mood-suggestions-title" className="text-sm font-medium">
        Suggestions to check
      </h3>
      <p className="text-xs text-muted-foreground">
        {disabled ? "Save or cancel your other changes first; decisions apply straight away." : "Not certain enough to apply on their own. Decisions apply straight away and stick."}
      </p>
      <ul className="grid gap-1.5">
        {suggestions.map((s) => (
          <li key={s.id} className="flex min-w-0 flex-wrap items-center gap-2 text-sm">
            <span className="min-w-0 flex-1 truncate">
              <span className="font-medium">{s.name}</span>{" "}
              <span className="text-xs text-muted-foreground">
                {s.kind === "mood" ? "mood" : "activity"} · {sourceName(s.source).toLowerCase()} · {confidenceLabel(s.confidence)}
              </span>
            </span>
            <Button type="button" size="xs" variant="outline" disabled={disabled || decide.isPending} onClick={() => decide.mutate({ id: s.id, accept: true })} aria-label={"Accept " + s.name}>
              Accept
            </Button>
            <Button type="button" size="xs" variant="ghost" disabled={disabled || decide.isPending} onClick={() => decide.mutate({ id: s.id, accept: false })} aria-label={"Dismiss " + s.name}>
              Dismiss
            </Button>
          </li>
        ))}
      </ul>
    </section>
  );
}

function FileTags({ meta }: { meta: TrackMetadata }) {
  if (meta.sources.length === 0) return <p className="text-sm text-muted-foreground">Sonara hasn’t stored any source values for this track yet. A rescan records them.</p>;
  return (
    <div className="grid min-w-0 gap-4" data-testid="file-tags">
      <p className="text-xs text-muted-foreground">The raw values each source reported. The details tab shows which one wins for each field.</p>
      {meta.sources.map((source) => (
        <section key={source.source} className="grid min-w-0 gap-2 rounded-xl border bg-background/40 p-3" aria-label={sourceName(source.source)}>
          <header className="flex flex-wrap items-center gap-2">
            <h3 className="text-sm font-medium">{sourceName(source.source)}</h3>
            <span className="text-xs text-muted-foreground">{PRECEDENCE_INFO[source.category as PrecedenceCategory]?.label ?? source.category}</span>
            {source.verified && <span className="rounded-full border px-1.5 text-[0.65rem]">Verified</span>}
          </header>
          {Object.keys(source.values).length === 0 ? (
            <p className="text-xs text-muted-foreground">No values.</p>
          ) : (
            <dl className="grid min-w-0 gap-x-4 gap-y-1 text-xs sm:grid-cols-[9rem_minmax(0,1fr)]">
              {Object.entries(source.values).map(([key, value]) => (
                <div key={key} className="contents">
                  <dt className="font-medium text-muted-foreground">{fieldLabel(key)}</dt>
                  <dd className="min-w-0 break-words">{formatChangeValue(key, value)}</dd>
                </div>
              ))}
            </dl>
          )}
        </section>
      ))}
    </div>
  );
}

/** "Edit details…" for one track: fields with lock and source, raw file tags, and the track's history. */
export function TrackEditorDialog({ trackId, title, open, onOpenChange }: { trackId: string; title: string; open: boolean; onOpenChange: (open: boolean) => void }) {
  const meta = useQuery({ queryKey: queryKeys.trackMetadata(trackId), queryFn: () => tracksApi.metadata(trackId), enabled: open, staleTime: 0, refetchOnWindowFocus: false });
  const [tab, setTab] = useState("details");
  // Kept here so rating doesn't touch the metadata query (which would reset the form).
  const [rating, setRating] = useState<number | null | undefined>(undefined);
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-3xl" data-testid="track-editor">
        <DialogHeader>
          <DialogTitle>Edit details</DialogTitle>
          <DialogDescription className="truncate">{title}</DialogDescription>
          {meta.data && (
            <div className="flex flex-wrap items-center gap-2 pt-1 text-xs text-muted-foreground">
              Your rating
              <StarRating trackId={trackId} title={title} rating={rating === undefined ? meta.data.track.rating : rating} onChange={setRating} size="sm" />
            </div>
          )}
        </DialogHeader>
        <Tabs value={tab} onValueChange={setTab} className="min-w-0 gap-4">
          <TabsList className="scrollbar-thin h-9 w-full justify-start overflow-x-auto overflow-y-hidden sm:w-fit">
            <TabsTrigger value="details" className="flex-none">
              Details
            </TabsTrigger>
            <TabsTrigger value="musicbrainz" className="flex-none">
              MusicBrainz
            </TabsTrigger>
            <TabsTrigger value="analysis" className="flex-none">
              Analysis
            </TabsTrigger>
            <TabsTrigger value="tags" className="flex-none">
              File tags
            </TabsTrigger>
            <TabsTrigger value="history" className="flex-none">
              History
            </TabsTrigger>
          </TabsList>
          {meta.isPending ? (
            <div className="grid gap-3" aria-hidden>
              <Skeleton className="h-9" />
              <Skeleton className="h-24" />
              <Skeleton className="h-9" />
            </div>
          ) : meta.isError ? (
            <ErrorState error={meta.error} title="Couldn’t load this track’s details" onRetry={() => void meta.refetch()} />
          ) : (
            <>
              <TabsContent value="details" className="min-w-0">
                <DetailsForm key={meta.dataUpdatedAt} meta={meta.data} onDone={() => onOpenChange(false)} />
              </TabsContent>
              <TabsContent value="musicbrainz" className="min-w-0">
                <EnrichmentPanel trackId={trackId} title={meta.data.track.title} artist={meta.data.track.artists[0]?.name ?? ""} durationMs={meta.data.track.duration_ms} />
              </TabsContent>
              <TabsContent value="analysis" className="min-w-0">
                <AnalysisPanel trackId={trackId} />
              </TabsContent>
              <TabsContent value="tags" className="min-w-0">
                <FileTags meta={meta.data} />
              </TabsContent>
              <TabsContent value="history" className="grid min-w-0 gap-6">
                <ChangeHistory entityType="track" entityId={trackId} pageSize={10} emptyText="Edits to this track appear here." />
                <MetadataHistoryRestore entityType="track" entityId={trackId} />
              </TabsContent>
            </>
          )}
        </Tabs>
      </DialogContent>
    </Dialog>
  );
}

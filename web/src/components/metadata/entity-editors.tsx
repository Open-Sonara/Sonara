"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useRef, useState, type FormEvent } from "react";
import { toast } from "sonner";
import { FormAlert } from "@/components/auth/form-alert";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import type { FieldControlProps } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { albumsApi, artistsApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import { ALBUM_TYPES, type AlbumType, type EntityMetadata } from "@/lib/api/types";
import {
  ALBUM_FIELDS,
  ARTIST_FIELDS,
  albumEditBody,
  albumFormFromMetadata,
  artistEditBody,
  artistFormFromMetadata,
  diffForm,
  hasChanges,
  locksFromFields,
  validateAlbumForm,
  validateArtistForm,
  type AlbumFormState,
  type ArtistFormState,
  type LockState,
} from "@/lib/metadata/edit";
import { fieldLabel } from "@/lib/metadata/sources";
import { MetaField } from "./field-chrome";
import { MergeDialog } from "./merge-dialog";
import { useEditToast, useRefreshCatalog } from "./use-metadata-actions";

export const ALBUM_TYPE_LABELS: Record<AlbumType, string> = {
  album: "Album",
  single: "Single",
  ep: "EP",
  compilation: "Compilation",
  live: "Live album",
  soundtrack: "Soundtrack",
  remix: "Remix album",
  other: "Other",
};

const MAX_ARTWORK_BYTES = 20 * 1024 * 1024;
const ARTWORK_TYPES = ["image/jpeg", "image/png", "image/webp", "image/gif"];

function capitalized(fields: Record<string, string>): Record<string, string> {
  return Object.fromEntries(Object.entries(fields).map(([k, v]) => [k.split(".")[0], v.charAt(0).toUpperCase() + v.slice(1)]));
}

function useEntityMetadata(kind: "album" | "artist", id: string, enabled: boolean) {
  return useQuery({
    queryKey: kind === "album" ? queryKeys.albumMetadata(id) : queryKeys.artistMetadata(id),
    queryFn: () => (kind === "album" ? albumsApi.metadata(id) : artistsApi.metadata(id)),
    enabled,
    staleTime: 0,
    refetchOnWindowFocus: false,
  });
}

// ---------------------------------------------------------------------------
// Album

function AlbumForm({ meta, onDone, onConflict }: { meta: EntityMetadata; onDone: () => void; onConflict: (albumId: string) => void }) {
  const queryClient = useQueryClient();
  const refresh = useRefreshCatalog();
  const editToast = useEditToast();
  const initial = useMemo(() => albumFormFromMetadata(meta), [meta]);
  const initialLocks = useMemo(() => locksFromFields(meta.fields), [meta]);
  const [form, setForm] = useState<AlbumFormState>(initial);
  const [locks, setLocks] = useState<LockState>(initialLocks);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [conflictId, setConflictId] = useState<string | null>(null);
  const diff = diffForm(ALBUM_FIELDS, initial, form, initialLocks, locks);
  const set = <K extends keyof AlbumFormState>(key: K, value: AlbumFormState[K]) => setForm((f) => ({ ...f, [key]: value }));

  const save = useMutation({
    mutationFn: () => albumsApi.update(meta.id, albumEditBody(initial, form, initialLocks, locks)),
    onSuccess: (result) => {
      queryClient.setQueryData(queryKeys.albumMetadata(meta.id), result);
      void refresh();
      editToast("Album saved", result.change_set_id);
      onDone();
    },
    onError: (error) => {
      setConflictId(null);
      if (isApiError(error) && error.status === 409 && typeof error.details?.album_id === "string") {
        setConflictId(error.details.album_id);
        setErrors({ form: error.message || "Another album by this artist already has that title." });
      } else if (isApiError(error) && Object.keys(error.fields).length) setErrors(capitalized(error.fieldErrors));
      else setErrors({ form: errorMessage(error, "Couldn’t save the album.") });
    },
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const next = validateAlbumForm(form);
    setErrors(next);
    if (Object.keys(next).length === 0 && hasChanges(diff)) save.mutate();
  };

  const chrome = (key: keyof AlbumFormState) => ({
    label: key === "album_type" ? "Type" : fieldLabel(key),
    locked: Boolean(locks[key]),
    willLock: diff.edited.has(key) && !locks[key],
    onToggleLock: () => setLocks((l) => ({ ...l, [key]: !l[key] })),
    error: errors[key],
  });
  function textInput(key: "title" | "album_artist" | "label" | "release_date", extra: Partial<FieldControlProps> & { placeholder?: string } = {}) {
    const render = (control: FieldControlProps) => <Input {...control} {...extra} value={form[key]} onChange={(e) => set(key, e.target.value)} />;
    render.displayName = `album-${key}`;
    return render;
  }
  function yearInput(key: "release_year" | "original_year") {
    const render = (control: FieldControlProps) => <Input {...control} value={form[key]} onChange={(e) => set(key, e.target.value)} inputMode="numeric" className="font-mono" />;
    render.displayName = `album-${key}`;
    return render;
  }

  return (
    <form noValidate onSubmit={submit} className="grid min-w-0 gap-4">
      <FormAlert>
        {errors.form}
        {conflictId && (
          <>
            {" "}
            <button type="button" className="font-medium underline underline-offset-4" onClick={() => onConflict(conflictId)}>
              Merge instead
            </button>
          </>
        )}
      </FormAlert>
      <MetaField {...chrome("title")}>{textInput("title")}</MetaField>
      <MetaField {...chrome("album_artist")} hint="Renaming keeps the old name as an alias, so files tagged with it stay on this album.">
        {textInput("album_artist")}
      </MetaField>
      <div className="grid min-w-0 grid-cols-2 gap-4 sm:grid-cols-3">
        <MetaField {...chrome("release_year")}>{yearInput("release_year")}</MetaField>
        <MetaField {...chrome("original_year")} hint="First release, for reissues.">
          {yearInput("original_year")}
        </MetaField>
        <MetaField {...chrome("release_date")} className="col-span-2 sm:col-span-1">
          {textInput("release_date", { placeholder: "YYYY-MM-DD" })}
        </MetaField>
      </div>
      <div className="grid min-w-0 gap-4 sm:grid-cols-2">
        <MetaField {...chrome("label")}>{textInput("label")}</MetaField>
        <MetaField {...chrome("album_type")}>
          {(control) => (
            <SelectField {...control} value={form.album_type} onValueChange={(v) => set("album_type", v)} options={ALBUM_TYPES.map((t) => ({ value: t, label: ALBUM_TYPE_LABELS[t] }))} />
          )}
        </MetaField>
      </div>
      <MetaField {...chrome("compilation")} hint="Various-artists albums are listed under “Various artists”.">
        {(control) => (
          <div className="flex items-center gap-2">
            <Switch id={control.id} aria-describedby={control["aria-describedby"]} checked={form.compilation} onCheckedChange={(v) => set("compilation", v)} />
            <span className="text-sm text-muted-foreground">{form.compilation ? "Compilation" : "Not a compilation"}</span>
          </div>
        )}
      </MetaField>
      <DialogFooter className="sticky -bottom-4 z-10 bg-popover">
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={!hasChanges(diff) || save.isPending}>
          {save.isPending ? "Saving…" : "Save"}
        </Button>
      </DialogFooter>
    </form>
  );
}

export function AlbumEditorDialog({ album, open, onOpenChange }: { album: { id: string; title: string }; open: boolean; onOpenChange: (open: boolean) => void }) {
  const meta = useEntityMetadata("album", album.id, open);
  const [mergeInto, setMergeInto] = useState<string | null>(null);
  return (
    <>
      <Dialog open={open} onOpenChange={onOpenChange}>
        <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-2xl" data-testid="album-editor">
          <DialogHeader>
            <DialogTitle>Edit album</DialogTitle>
            <DialogDescription>Edited fields are locked so rescans keep them. Unlock a field to follow your files again.</DialogDescription>
          </DialogHeader>
          {meta.isPending ? (
            <Skeleton className="h-64" />
          ) : meta.isError ? (
            <ErrorState error={meta.error} title="Couldn’t load the album’s details" onRetry={() => void meta.refetch()} />
          ) : (
            <AlbumForm
              key={meta.dataUpdatedAt}
              meta={meta.data}
              onDone={() => onOpenChange(false)}
              onConflict={(id) => {
                onOpenChange(false);
                setMergeInto(id);
              }}
            />
          )}
        </DialogContent>
      </Dialog>
      {mergeInto && <MergeDialog kind="album" current={{ id: album.id, name: album.title }} conflictTargetId={mergeInto} open onOpenChange={(o) => !o && setMergeInto(null)} />}
    </>
  );
}

// ---------------------------------------------------------------------------
// Artist

function ArtistForm({ meta, onDone, onConflict }: { meta: EntityMetadata; onDone: () => void; onConflict: (artistId: string) => void }) {
  const queryClient = useQueryClient();
  const refresh = useRefreshCatalog();
  const editToast = useEditToast();
  const initial = useMemo(() => artistFormFromMetadata(meta), [meta]);
  const initialLocks = useMemo(() => locksFromFields(meta.fields), [meta]);
  const [form, setForm] = useState<ArtistFormState>(initial);
  const [locks, setLocks] = useState<LockState>(initialLocks);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [conflictId, setConflictId] = useState<string | null>(null);
  const diff = diffForm(ARTIST_FIELDS, initial, form, initialLocks, locks);

  const save = useMutation({
    mutationFn: () => artistsApi.update(meta.id, artistEditBody(initial, form, initialLocks, locks)),
    onSuccess: (result) => {
      queryClient.setQueryData(queryKeys.artistMetadata(meta.id), result);
      void refresh();
      editToast("Artist saved", result.change_set_id);
      onDone();
    },
    onError: (error) => {
      setConflictId(null);
      if (isApiError(error) && error.status === 409 && typeof error.details?.artist_id === "string") {
        setConflictId(error.details.artist_id);
        setErrors({ form: error.message || "Another artist already has that name." });
      } else if (isApiError(error) && Object.keys(error.fields).length) setErrors(capitalized(error.fieldErrors));
      else setErrors({ form: errorMessage(error, "Couldn’t save the artist.") });
    },
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const next = validateArtistForm(form);
    setErrors(next);
    if (Object.keys(next).length === 0 && hasChanges(diff)) save.mutate();
  };
  const chrome = (key: keyof ArtistFormState) => ({
    label: fieldLabel(key),
    locked: Boolean(locks[key]),
    willLock: diff.edited.has(key) && !locks[key],
    onToggleLock: () => setLocks((l) => ({ ...l, [key]: !l[key] })),
    error: errors[key],
  });

  return (
    <form noValidate onSubmit={submit} className="grid min-w-0 gap-4">
      <FormAlert>
        {errors.form}
        {conflictId && (
          <>
            {" "}
            <button type="button" className="font-medium underline underline-offset-4" onClick={() => onConflict(conflictId)}>
              Merge instead
            </button>
          </>
        )}
      </FormAlert>
      <MetaField {...chrome("name")} hint="Renaming keeps the old spelling as an alias, so files tagged with it stay with this artist.">
        {(control) => <Input {...control} value={form.name} onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))} />}
      </MetaField>
      <MetaField {...chrome("sort_name")} hint="Used for sorting, e.g. “Beatles, The”. Follows the name unless locked.">
        {(control) => <Input {...control} value={form.sort_name} onChange={(e) => setForm((f) => ({ ...f, sort_name: e.target.value }))} />}
      </MetaField>
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={!hasChanges(diff) || save.isPending}>
          {save.isPending ? "Saving…" : "Save"}
        </Button>
      </DialogFooter>
    </form>
  );
}

export function ArtistEditorDialog({ artist, open, onOpenChange }: { artist: { id: string; name: string }; open: boolean; onOpenChange: (open: boolean) => void }) {
  const meta = useEntityMetadata("artist", artist.id, open);
  const [mergeInto, setMergeInto] = useState<string | null>(null);
  return (
    <>
      <Dialog open={open} onOpenChange={onOpenChange}>
        <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-lg" data-testid="artist-editor">
          <DialogHeader>
            <DialogTitle>Edit artist</DialogTitle>
            <DialogDescription>Edited fields are locked so rescans keep them.</DialogDescription>
          </DialogHeader>
          {meta.isPending ? (
            <Skeleton className="h-40" />
          ) : meta.isError ? (
            <ErrorState error={meta.error} title="Couldn’t load the artist’s details" onRetry={() => void meta.refetch()} />
          ) : (
            <ArtistForm
              key={meta.dataUpdatedAt}
              meta={meta.data}
              onDone={() => onOpenChange(false)}
              onConflict={(id) => {
                onOpenChange(false);
                setMergeInto(id);
              }}
            />
          )}
        </DialogContent>
      </Dialog>
      {mergeInto && <MergeDialog kind="artist" current={{ id: artist.id, name: artist.name }} conflictTargetId={mergeInto} open onOpenChange={(o) => !o && setMergeInto(null)} />}
    </>
  );
}

// ---------------------------------------------------------------------------
// Artwork

/** Upload a replacement image (locked) or go back to the artwork found in the files. */
export function useArtworkActions(kind: "album" | "artist", id: string, enabled: boolean) {
  const refresh = useRefreshCatalog();
  const inputRef = useRef<HTMLInputElement>(null);
  const meta = useEntityMetadata(kind, id, enabled);
  const custom = Boolean(meta.data?.fields.artwork?.locked);
  const noun = kind === "album" ? "Cover" : "Picture";
  const upload = useMutation({
    mutationFn: (file: File) => (kind === "album" ? albumsApi.setArtwork(id, file) : artistsApi.setArtwork(id, file)),
    onSuccess: () => {
      void refresh();
      toast.success(`${noun} updated`);
    },
    onError: (error) => toast.error(isApiError(error) && error.fieldErrors.file ? error.fieldErrors.file : errorMessage(error, `Couldn’t change the ${noun.toLowerCase()}.`)),
  });
  const reset = useMutation({
    mutationFn: () => (kind === "album" ? albumsApi.resetArtwork(id) : artistsApi.resetArtwork(id)),
    onSuccess: () => {
      void refresh();
      toast.success(`Using the ${noun.toLowerCase()} from your files`);
    },
    onError: (error) => toast.error(errorMessage(error, `Couldn’t reset the ${noun.toLowerCase()}.`)),
  });
  const onFile = (file: File | undefined) => {
    if (!file) return;
    if (!ARTWORK_TYPES.includes(file.type)) return void toast.error("Choose a JPEG, PNG, WebP or GIF image.");
    if (file.size > MAX_ARTWORK_BYTES) return void toast.error("Images can be up to 20 MB.");
    upload.mutate(file);
  };
  const input = (
    <input
      ref={inputRef}
      type="file"
      accept={ARTWORK_TYPES.join(",")}
      className="sr-only"
      tabIndex={-1}
      aria-label={`${noun} image`}
      data-testid={`${kind}-artwork-input`}
      onChange={(e) => {
        onFile(e.target.files?.[0]);
        e.target.value = "";
      }}
    />
  );
  return { input, choose: () => inputRef.current?.click(), reset: () => reset.mutate(), custom, busy: upload.isPending || reset.isPending, noun };
}

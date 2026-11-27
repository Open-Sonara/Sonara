"use client";

import { useMutation } from "@tanstack/react-query";
import { useState, type FormEvent, type ReactNode } from "react";
import { FormAlert } from "@/components/auth/form-alert";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { tagsApi, tracksApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import {
  BULK_FIELDS,
  MAX_BULK_TRACKS,
  bulkEditBody,
  bulkHasChanges,
  emptyBulkForm,
  validateBulkForm,
  type BulkField,
  type BulkFormState,
  type BulkLockAction,
} from "@/lib/metadata/edit";
import { fieldLabel } from "@/lib/metadata/sources";
import { ArtistListInput } from "./artist-list-input";
import { GenrePicker } from "./genre-picker";
import { TagPicker } from "./tag-picker";
import { TriStateField } from "./tri-state";
import { useEditToast, useRefreshCatalog } from "./use-metadata-actions";

const LOCK_OPTIONS: { value: BulkLockAction; label: string }[] = [
  { value: "keep", label: "Leave as is" },
  { value: "lock", label: "Lock" },
  { value: "unlock", label: "Unlock" },
];

function ApplyRow({ field, label, state, onToggle, children, error }: { field: BulkField; label?: string; state: BulkFormState; onToggle: (on: boolean) => void; children: ReactNode; error?: string }) {
  const id = `bulk-apply-${field}`;
  const on = state.apply[field];
  return (
    <div className="grid min-w-0 gap-2 rounded-xl border bg-background/40 p-3" data-testid={`bulk-${field}`}>
      <div className="flex items-center gap-2">
        <Checkbox id={id} checked={on} onCheckedChange={(v) => onToggle(v === true)} />
        <Label htmlFor={id} className="text-sm font-medium">
          Change {(label ?? fieldLabel(field)).toLowerCase()}
        </Label>
      </div>
      {on && <div className="grid min-w-0 gap-2 pl-6">{children}</div>}
      {error && (
        <p role="alert" className="pl-6 text-[0.8rem] text-destructive">
          {error}
        </p>
      )}
    </div>
  );
}

function BulkForm({ trackIds, onDone, onCancel }: { trackIds: string[]; onDone: () => void; onCancel: () => void }) {
  const refresh = useRefreshCatalog();
  const editToast = useEditToast();
  const [state, setState] = useState<BulkFormState>(emptyBulkForm);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const body = bulkEditBody(trackIds, state);
  const count = trackIds.length;
  const patch = (p: Partial<BulkFormState>) => setState((s) => ({ ...s, ...p }));
  const apply = (field: BulkField, on: boolean) => setState((s) => ({ ...s, apply: { ...s.apply, [field]: on } }));

  const [addTags, setAddTags] = useState<string[]>([]);
  const [removeTags, setRemoveTags] = useState<string[]>([]);
  const tagChanges = addTags.length > 0 || removeTags.length > 0;
  const anyChanges = bulkHasChanges(body) || tagChanges;
  const save = useMutation({
    mutationFn: async () => {
      const changeSet = bulkHasChanges(body) ? await tracksApi.bulkEdit(body) : null;
      // Tags are set separately (they aren't part of the edit history).
      if (tagChanges) await tagsApi.bulk({ track_ids: trackIds, add_tag_ids: addTags, remove_tag_ids: removeTags });
      return changeSet;
    },
    onSuccess: (changeSet) => {
      void refresh();
      editToast(`Edited ${count.toLocaleString()} track${count === 1 ? "" : "s"}`, changeSet?.undoable ? changeSet.id : null);
      onDone();
    },
    onError: (error) => {
      if (isApiError(error) && Object.keys(error.fields).length) {
        const mapped: Record<string, string> = {};
        for (const [k, v] of Object.entries(error.fieldErrors)) {
          const key = k.startsWith("genre") || k.includes("genre_ids") ? "genres" : k === "album_artist" ? "album" : k.split(".")[0];
          mapped[(BULK_FIELDS as readonly string[]).includes(key) ? key : "form"] = v.charAt(0).toUpperCase() + v.slice(1);
        }
        setErrors(mapped);
      } else setErrors({ form: errorMessage(error, "Couldn’t edit the tracks.") });
    },
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const next = validateBulkForm(state, count);
    setErrors(next);
    if (Object.keys(next).length === 0 && anyChanges) save.mutate();
  };

  return (
    <form noValidate onSubmit={submit} className="grid min-w-0 gap-4">
      <FormAlert>{errors.form}</FormAlert>
      <p className="text-xs text-muted-foreground">
        Tick what to change; everything else stays as it is on each track. Changed fields are locked. Title, track number and ISRC are edited one track
        at a time.
      </p>
      <ApplyRow field="artists" state={state} onToggle={(on) => apply("artists", on)} error={errors.artists}>
        <ArtistListInput label="Artists" value={state.artists} onChange={(v) => patch({ artists: v })} />
      </ApplyRow>
      <ApplyRow field="featured_artists" state={state} onToggle={(on) => apply("featured_artists", on)} error={errors.featured_artists}>
        <ArtistListInput label="Featured artists" placeholder="Add a featured artist (leave empty to clear)" value={state.featured_artists} onChange={(v) => patch({ featured_artists: v })} />
      </ApplyRow>
      <ApplyRow field="album" label="Album and album artist" state={state} onToggle={(on) => apply("album", on)} error={errors.album ?? errors.album_artist}>
        <div className="grid min-w-0 gap-2 sm:grid-cols-2">
          <Input aria-label="Album" placeholder="Album (empty removes them from their album)" value={state.album} onChange={(e) => patch({ album: e.target.value })} />
          <Input aria-label="Album artist" placeholder="Album artist (optional)" value={state.album_artist} onChange={(e) => patch({ album_artist: e.target.value })} />
        </div>
      </ApplyRow>
      <div className="grid min-w-0 gap-4 sm:grid-cols-2">
        <ApplyRow field="disc_number" state={state} onToggle={(on) => apply("disc_number", on)} error={errors.disc_number}>
          <Input aria-label="Disc number" inputMode="numeric" className="font-mono" placeholder="Empty clears it" value={state.disc_number} onChange={(e) => patch({ disc_number: e.target.value })} />
        </ApplyRow>
        <ApplyRow field="year" state={state} onToggle={(on) => apply("year", on)} error={errors.year}>
          <Input aria-label="Year" inputMode="numeric" className="font-mono" placeholder="Empty clears it" value={state.year} onChange={(e) => patch({ year: e.target.value })} />
        </ApplyRow>
      </div>
      <div className="grid min-w-0 gap-4 sm:grid-cols-2">
        <ApplyRow field="explicit" state={state} onToggle={(on) => apply("explicit", on)} error={errors.explicit}>
          <TriStateField aria-describedby={undefined} value={state.explicit} onChange={(v) => patch({ explicit: v })} labels={{ yes: "Explicit", no: "Clean", unknown: "Unknown" }} />
        </ApplyRow>
        <ApplyRow field="composer" state={state} onToggle={(on) => apply("composer", on)} error={errors.composer}>
          <Input aria-label="Composer" placeholder="Empty clears it" value={state.composer} onChange={(e) => patch({ composer: e.target.value })} />
        </ApplyRow>
      </div>
      <ApplyRow field="genres" state={state} onToggle={(on) => apply("genres", on)} error={errors.genres}>
        <div className="inline-flex w-fit rounded-lg border bg-background/40 p-0.5" role="radiogroup" aria-label="How to change genres">
          {(
            [
              ["set", "Replace genres"],
              ["add_remove", "Add or remove"],
            ] as const
          ).map(([mode, label]) => (
            <button
              key={mode}
              type="button"
              role="radio"
              aria-checked={state.genreMode === mode}
              onClick={() => patch({ genreMode: mode })}
              className={
                state.genreMode === mode
                  ? "h-7 rounded-md bg-accent px-3 text-xs font-medium shadow-sm outline-none focus-visible:ring-2 focus-visible:ring-ring"
                  : "h-7 rounded-md px-3 text-xs font-medium text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
              }
            >
              {label}
            </button>
          ))}
        </div>
        {state.genreMode === "set" ? (
          <GenrePicker value={state.genre_ids} onChange={(v) => patch({ genre_ids: v })} label="genres (empty clears them)" />
        ) : (
          <div className="grid min-w-0 gap-3 sm:grid-cols-2">
            <div className="grid min-w-0 gap-1">
              <span className="text-xs font-medium text-muted-foreground">Add</span>
              <GenrePicker value={state.add_genre_ids} onChange={(v) => patch({ add_genre_ids: v })} label="genres to add" exclude={state.remove_genre_ids} />
            </div>
            <div className="grid min-w-0 gap-1">
              <span className="text-xs font-medium text-muted-foreground">Remove</span>
              <GenrePicker value={state.remove_genre_ids} onChange={(v) => patch({ remove_genre_ids: v })} label="genres to remove" max={50} exclude={state.add_genre_ids} />
            </div>
          </div>
        )}
      </ApplyRow>
      <fieldset className="grid min-w-0 gap-2 rounded-xl border bg-background/40 p-3" data-testid="bulk-tags">
        <legend className="px-1 text-sm font-medium">Tags</legend>
        <p className="text-xs text-muted-foreground">Add or remove custom tags on every selected track. Other tags stay as they are.</p>
        <div className="grid min-w-0 gap-3 sm:grid-cols-2">
          <div className="grid min-w-0 gap-1">
            <span className="text-xs font-medium text-muted-foreground">Add</span>
            <TagPicker value={addTags} onChange={setAddTags} label="tags to add" exclude={removeTags} />
          </div>
          <div className="grid min-w-0 gap-1">
            <span className="text-xs font-medium text-muted-foreground">Remove</span>
            <TagPicker value={removeTags} onChange={setRemoveTags} label="tags to remove" exclude={addTags} canCreate={false} />
          </div>
        </div>
      </fieldset>
      <fieldset className="grid min-w-0 gap-2 rounded-xl border bg-background/40 p-3">
        <legend className="px-1 text-sm font-medium">Locks</legend>
        <p className="text-xs text-muted-foreground">Lock fields to keep their current values through rescans, or unlock them to follow the files again.</p>
        <div className="grid min-w-0 gap-2 sm:grid-cols-2">
          {BULK_FIELDS.map((field) => (
            <div key={field} className="flex min-w-0 items-center justify-between gap-2">
              <Label htmlFor={`bulk-lock-${field}`} className="truncate text-sm font-normal">
                {field === "album" ? "Album" : fieldLabel(field)}
              </Label>
              {state.apply[field] ? (
                <span className="text-xs text-muted-foreground">Locked by the change</span>
              ) : (
                <SelectField
                  id={`bulk-lock-${field}`}
                  className="w-36"
                  value={state.locks[field]}
                  onValueChange={(v) => setState((s) => ({ ...s, locks: { ...s.locks, [field]: v } }))}
                  options={LOCK_OPTIONS}
                />
              )}
            </div>
          ))}
        </div>
      </fieldset>
      <DialogFooter className="sticky -bottom-4 z-10 bg-popover">
        <Button type="button" variant="outline" onClick={onCancel}>
          Cancel
        </Button>
        <Button type="submit" disabled={!anyChanges || save.isPending || count > MAX_BULK_TRACKS}>
          {save.isPending ? "Saving…" : `Edit ${count.toLocaleString()} track${count === 1 ? "" : "s"}`}
        </Button>
      </DialogFooter>
    </form>
  );
}

/** "Edit N tracks…": set fields, genres (replace or add/remove) and locks on up to 1,000 tracks. */
export function BulkEditDialog({ trackIds, open, onOpenChange, onDone }: { trackIds: string[]; open: boolean; onOpenChange: (open: boolean) => void; onDone?: () => void }) {
  const count = trackIds.length;
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-2xl" data-testid="bulk-editor">
        <DialogHeader>
          <DialogTitle>
            Edit {count.toLocaleString()} track{count === 1 ? "" : "s"}
          </DialogTitle>
          <DialogDescription>
            {count > MAX_BULK_TRACKS
              ? `Up to ${MAX_BULK_TRACKS.toLocaleString()} tracks can be edited at once; select fewer.`
              : "The change is recorded in the history and can be undone."}
          </DialogDescription>
        </DialogHeader>
        {open && (
          <BulkForm
            trackIds={trackIds}
            onCancel={() => onOpenChange(false)}
            onDone={() => {
              onDone?.();
              onOpenChange(false);
            }}
          />
        )}
      </DialogContent>
    </Dialog>
  );
}

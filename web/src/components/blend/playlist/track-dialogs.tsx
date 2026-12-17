"use client";

/**
 * Sonara Blend (Phase 42), W2: the dialogs about one track of a Blend: leave it out (this track, the song in every
 * version, an artist, explicit music; for me or for everyone; always or until a day), your note beside it, and another
 * version of it to suggest instead.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Textarea } from "@/components/ui/textarea";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { blendKeys } from "@/lib/blend/keys";
import { playlistApi, playlistKeys } from "@/lib/blend/playlist";
import type { BlendDetail, BlendItem } from "@/lib/blend/types";
import { untilText, votesApi, type ExclusionKind } from "@/lib/blend/votes";
import { itemTitle } from "@/components/blend/votes/ballot";

/** The first error the server gave for a field, else its message. */
export function problemText(error: unknown, fallback: string): string {
  if (isApiError(error)) {
    const first = Object.values(error.fieldErrors)[0];
    return first || error.message || fallback;
  }
  return errorMessage(error, fallback);
}

/** Today as `YYYY-MM-DD` in the browser's time zone (a day the Blend's zone may still call yesterday is refused). */
export function todayIso(now: Date = new Date()): string {
  const y = now.getFullYear();
  const m = String(now.getMonth() + 1).padStart(2, "0");
  const d = String(now.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

export interface LeaveOutChoice {
  id: string;
  kind: ExclusionKind;
  ref: string | null;
  label: string;
}

/** What can be left out for a track: it, its song in every version, each of its artists, and explicit music. */
export function leaveOutChoices(item: BlendItem): LeaveOutChoice[] {
  const out: LeaveOutChoice[] = [
    { id: "recording", kind: "recording", ref: item.key, label: "This track" },
    { id: "work", kind: "work", ref: item.key, label: "This song, in every version" },
  ];
  for (const [i, artist] of (item.track?.artists ?? []).entries()) {
    if (artist.id) out.push({ id: `artist-${i}`, kind: "artist", ref: artist.id, label: `Everything by ${artist.name}` });
  }
  if (item.track?.explicit) out.push({ id: "explicit", kind: "explicit", ref: null, label: "All explicit music" });
  return out;
}

export function LeaveOutDialog({ open, onOpenChange, blend, item }: { open: boolean; onOpenChange: (open: boolean) => void; blend: BlendDetail; item: BlendItem }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg">{open && <LeaveOutForm blend={blend} item={item} onDone={() => onOpenChange(false)} />}</DialogContent>
    </Dialog>
  );
}

function LeaveOutForm({ blend, item, onDone }: { blend: BlendDetail; item: BlendItem; onDone: () => void }) {
  const ids = useId();
  const queryClient = useQueryClient();
  const choices = leaveOutChoices(item);
  const [what, setWhat] = useState(choices[0].id);
  const [scope, setScope] = useState<"me" | "blend">("me");
  const [always, setAlways] = useState(true);
  const [until, setUntil] = useState("");
  const [error, setError] = useState<string | null>(null);
  const chosen = choices.find((c) => c.id === what) ?? choices[0];
  const save = useMutation({
    mutationFn: () => votesApi.exclude(blend.id, { kind: chosen.kind, ref: chosen.ref, for: scope, until: always ? null : until }),
    onSuccess: (row) => {
      toast.success(`Left out: ${row.label}. ${untilText(row.until)}.`, {
        description: row.pending ? "It counts with the next playlist." : scope === "blend" ? "It’s out of the playlist now." : undefined,
      });
      void queryClient.invalidateQueries({ queryKey: blendKeys.votes(blend.id) });
      if (scope === "blend") void queryClient.invalidateQueries({ queryKey: blendKeys.tracks(blend.id) });
      onDone();
    },
    onError: (err) => setError(problemText(err, "Couldn’t leave it out.")),
  });
  return (
    <form
      className="grid gap-4"
      onSubmit={(event) => {
        event.preventDefault();
        setError(null);
        if (!always && !until) {
          setError("Choose the last day, or choose “Always”.");
          return;
        }
        save.mutate();
      }}
    >
      <DialogHeader>
        <DialogTitle>Leave out of this Blend</DialogTitle>
        <DialogDescription>{itemTitle(item)}. Only this Blend changes; your own library and recommendations stay as they are.</DialogDescription>
      </DialogHeader>
      <fieldset className="grid gap-2">
        <legend className="mb-1 text-sm font-medium">What</legend>
        <RadioGroup value={what} onValueChange={setWhat}>
          {choices.map((c) => (
            <div key={c.id} className="flex items-center gap-2">
              <RadioGroupItem value={c.id} id={`${ids}-${c.id}`} />
              <Label htmlFor={`${ids}-${c.id}`} className="font-normal">
                {c.label}
              </Label>
            </div>
          ))}
        </RadioGroup>
      </fieldset>
      <fieldset className="grid gap-2">
        <legend className="mb-1 text-sm font-medium">For whom</legend>
        <RadioGroup value={scope} onValueChange={(v) => setScope(v as "me" | "blend")}>
          <div className="flex items-start gap-2">
            <RadioGroupItem value="me" id={`${ids}-me`} className="mt-0.5" />
            <div className="grid gap-0.5">
              <Label htmlFor={`${ids}-me`} className="font-normal">
                Just for me
              </Label>
              <p className="text-xs text-muted-foreground">Nobody sees it. Your taste stops pulling it in from the next playlist on.</p>
            </div>
          </div>
          {blend.access.configure && (
            <div className="flex items-start gap-2">
              <RadioGroupItem value="blend" id={`${ids}-blend`} className="mt-0.5" />
              <div className="grid gap-0.5">
                <Label htmlFor={`${ids}-blend`} className="font-normal">
                  For everyone in this Blend
                </Label>
                <p className="text-xs text-muted-foreground">It leaves the playlist at once. Everyone sees it in Votes and suggestions.</p>
              </div>
            </div>
          )}
        </RadioGroup>
      </fieldset>
      <fieldset className="grid gap-2">
        <legend className="mb-1 text-sm font-medium">How long</legend>
        <RadioGroup value={always ? "always" : "until"} onValueChange={(v) => setAlways(v === "always")}>
          <div className="flex items-center gap-2">
            <RadioGroupItem value="always" id={`${ids}-always`} />
            <Label htmlFor={`${ids}-always`} className="font-normal">
              Always
            </Label>
          </div>
          <div className="flex items-center gap-2">
            <RadioGroupItem value="until" id={`${ids}-until`} />
            <Label htmlFor={`${ids}-until`} className="font-normal">
              Until a day
            </Label>
          </div>
        </RadioGroup>
        {!always && (
          <FormField label="Last day it’s left out">
            {(control) => <Input {...control} type="date" min={todayIso()} value={until} onChange={(e) => setUntil(e.target.value)} className="w-fit" />}
          </FormField>
        )}
      </fieldset>
      {error && (
        <p className="text-sm text-destructive" role="alert">
          {error}
        </p>
      )}
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={save.isPending}>
          {save.isPending ? "Saving…" : "Leave it out"}
        </Button>
      </DialogFooter>
    </form>
  );
}

export function NoteDialog({
  open,
  onOpenChange,
  blendId,
  item,
  current,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  blendId: string;
  item: BlendItem;
  /** Your note beside it now (null: none). */
  current: string | null;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">{open && <NoteForm blendId={blendId} item={item} current={current} onDone={() => onOpenChange(false)} />}</DialogContent>
    </Dialog>
  );
}

function NoteForm({ blendId, item, current, onDone }: { blendId: string; item: BlendItem; current: string | null; onDone: () => void }) {
  const queryClient = useQueryClient();
  const [text, setText] = useState(current ?? "");
  const [error, setError] = useState<string | null>(null);
  const done = (message: string) => {
    toast.success(message);
    void queryClient.invalidateQueries({ queryKey: blendKeys.votes(blendId) });
    onDone();
  };
  const save = useMutation({
    mutationFn: () => votesApi.writeNote(blendId, item.key, text.trim()),
    onSuccess: () => done("Your note is saved."),
    onError: (err) => setError(problemText(err, "Couldn’t save your note.")),
  });
  const remove = useMutation({
    mutationFn: () => votesApi.deleteNote(blendId, item.key),
    onSuccess: () => done("Your note is deleted."),
    onError: (err) => setError(problemText(err, "Couldn’t delete your note.")),
  });
  const busy = save.isPending || remove.isPending;
  return (
    <form
      className="grid gap-4"
      onSubmit={(event) => {
        event.preventDefault();
        setError(null);
        if (!text.trim()) {
          setError("Write something, or delete the note.");
          return;
        }
        save.mutate();
      }}
    >
      <DialogHeader>
        <DialogTitle>{current ? "Your note" : "Write a note"}</DialogTitle>
        <DialogDescription>{itemTitle(item)}. Everyone in this Blend can read it, with your name as the Blend shows it.</DialogDescription>
      </DialogHeader>
      <FormField label="Note" hint={`${text.length.toLocaleString("en-US")} of 1,000 characters`}>
        {(control) => <Textarea {...control} value={text} maxLength={1000} rows={4} onChange={(e) => setText(e.target.value)} />}
      </FormField>
      {error && (
        <p className="text-sm text-destructive" role="alert">
          {error}
        </p>
      )}
      <DialogFooter className="gap-2">
        {current && (
          <Button type="button" variant="outline" className="sm:mr-auto" disabled={busy} onClick={() => remove.mutate()}>
            Delete the note
          </Button>
        )}
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={busy}>
          {save.isPending ? "Saving…" : "Save"}
        </Button>
      </DialogFooter>
    </form>
  );
}

/** Other versions in the library to suggest in place of a track (`GET /alternatives`, `POST /suggestions`). */
export function VersionsDialog({ open, onOpenChange, blendId, item }: { open: boolean; onOpenChange: (open: boolean) => void; blendId: string; item: BlendItem }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg">
        {open && <VersionsForm blendId={blendId} item={item} onDone={() => onOpenChange(false)} />}
      </DialogContent>
    </Dialog>
  );
}

function VersionsForm({ blendId, item, onDone }: { blendId: string; item: BlendItem; onDone: () => void }) {
  const ids = useId();
  const queryClient = useQueryClient();
  const found = useQuery({ queryKey: playlistKeys.alternatives(blendId, item.key), queryFn: () => playlistApi.alternatives(blendId, item.key), retry: false });
  const choices = found.data?.items ?? [];
  const [picked, setPicked] = useState<string>("");
  const [note, setNote] = useState("");
  const [hideName, setHideName] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const chosen = picked || choices[0]?.key || "";
  const suggest = useMutation({
    mutationFn: () => votesApi.suggest(blendId, { recording_key: chosen, replaces_key: item.key, note: note.trim() || null, hide_name: hideName }),
    onSuccess: (row) => {
      toast.success(row.status === "approved" ? "Approved: that version takes its place." : "Suggested. It’s in Votes and suggestions.");
      void queryClient.invalidateQueries({ queryKey: blendKeys.votes(blendId) });
      void queryClient.invalidateQueries({ queryKey: blendKeys.tracks(blendId) });
      onDone();
    },
    onError: (err) => setError(problemText(err, "Couldn’t suggest it.")),
  });
  return (
    <form
      className="grid gap-4"
      onSubmit={(event) => {
        event.preventDefault();
        setError(null);
        if (!chosen) return;
        suggest.mutate();
      }}
    >
      <DialogHeader>
        <DialogTitle>Suggest another version</DialogTitle>
        <DialogDescription>In place of {itemTitle(item)}. The Blend decides as it does with every suggestion.</DialogDescription>
      </DialogHeader>
      {found.isPending ? (
        <div className="grid gap-2" aria-hidden>
          <Skeleton className="h-10" />
          <Skeleton className="h-10" />
        </div>
      ) : found.isError ? (
        <ErrorState error={found.error} title="Couldn’t look for other versions" onRetry={() => void found.refetch()} />
      ) : choices.length === 0 ? (
        <p className="text-sm text-muted-foreground">There’s no other version of it in the library that you can play.</p>
      ) : (
        <fieldset className="grid gap-2">
          <legend className="mb-1 text-sm font-medium">Version</legend>
          <RadioGroup value={chosen} onValueChange={setPicked}>
            {choices.map((alt, i) => {
              const kinds = alt.versions.map((v) => v.label).join(", ");
              const album = alt.track?.album?.title;
              return (
                <div key={alt.key} className="flex items-start gap-2">
                  <RadioGroupItem value={alt.key} id={`${ids}-${i}`} className="mt-0.5" />
                  <Label htmlFor={`${ids}-${i}`} className="grid gap-0.5 font-normal">
                    <span>{itemTitle(alt)}</span>
                    <span className="text-xs text-muted-foreground">{[kinds || null, album || null].filter(Boolean).join(" · ") || "No kind of version is known"}</span>
                  </Label>
                </div>
              );
            })}
          </RadioGroup>
        </fieldset>
      )}
      {choices.length > 0 && (
        <>
          <FormField label="Note" optional>
            {(control) => <Textarea {...control} value={note} maxLength={1000} rows={2} onChange={(e) => setNote(e.target.value)} />}
          </FormField>
          <div className="flex items-start gap-2">
            <Checkbox id={`${ids}-hide`} checked={hideName} onCheckedChange={(v) => setHideName(v === true)} className="mt-0.5" />
            <Label htmlFor={`${ids}-hide`} className="font-normal">
              Suggest it without my name
            </Label>
          </div>
        </>
      )}
      {error && (
        <p className="text-sm text-destructive" role="alert">
          {error}
        </p>
      )}
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        {choices.length > 0 && (
          <Button type="submit" disabled={suggest.isPending || !chosen}>
            {suggest.isPending ? "Suggesting…" : "Suggest it"}
          </Button>
        )}
      </DialogFooter>
    </form>
  );
}

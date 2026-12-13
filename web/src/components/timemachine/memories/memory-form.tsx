"use client";

/**
 * Sonara Time Machine (Phase 41), W3: writing or editing a memory. A memory is the person's own words: a title and a
 * note, an optional date (one approximate date or a range), tags, a reminder, their own image and what it refers to.
 * It needs at least one of a title, a note, an image or a reference. References are sent only when they changed, so
 * an edit never drops one that was deleted or hidden since.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useState, type FormEvent } from "react";
import { toast } from "sonner";
import { fieldError } from "@/components/timemachine/eras/era-dialogs";
import { ApproxDateField, ImageField, TagsField } from "@/components/timemachine/story/form-parts";
import { ReferencesField } from "@/components/timemachine/story/references";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Textarea } from "@/components/ui/textarea";
import { albumsApi, artistsApi, playlistsApi, tracksApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { timeMachineKeys } from "@/lib/timemachine/api";
import { approxError, rangeError } from "@/lib/timemachine/approx";
import { chaptersApi, cleanTags } from "@/lib/timemachine/chapters";
import { erasApi, localToday } from "@/lib/timemachine/eras";
import type { TimeMachineImage } from "@/lib/timemachine/images";
import { dateFields, dateModeOf, MEMORY_LIMITS, memoriesApi, memoryKeys, type DateMode, type Memory, type MemoryInput } from "@/lib/timemachine/memories";
import { draftFromReference, referencesToSend, REFERENCE_KIND_LABELS, type DraftReference, type ReferenceKind } from "@/lib/timemachine/references";

const PREFILL_KINDS: ReferenceKind[] = ["track", "album", "artist", "playlist", "era", "chapter", "recording"];

/** A reference to start a new memory with, from the address (`ref_kind`, `ref_id` or `ref_key`), with its name looked up. */
export function usePrefillReference(kind: string | null, id: string | null, key: string | null): DraftReference | null | undefined {
  const valid = kind && (PREFILL_KINDS as string[]).includes(kind) ? (kind as ReferenceKind) : null;
  const target = valid === "recording" ? key : id;
  const lookup = useQuery({
    queryKey: ["timemachine", "memory-prefill", valid, target],
    enabled: Boolean(valid && target),
    retry: false,
    queryFn: async (): Promise<{ label: string; subtitle: string | null }> => {
      switch (valid) {
        case "track": {
          const t = await tracksApi.get(target as string);
          return { label: t.title, subtitle: t.artists.map((a) => a.name).join(", ") || null };
        }
        case "album": {
          const a = await albumsApi.get(target as string);
          return { label: a.title, subtitle: a.artist?.name ?? null };
        }
        case "artist":
          return { label: (await artistsApi.get(target as string)).name, subtitle: null };
        case "playlist":
          return { label: (await playlistsApi.get(target as string)).name, subtitle: null };
        case "era":
          return { label: (await erasApi.get(target as string)).title, subtitle: null };
        case "chapter":
          return { label: (await chaptersApi.get(target as string)).title, subtitle: null };
        default:
          return { label: "A recording", subtitle: null };
      }
    },
  });
  if (!valid || !target) return null;
  if (lookup.isPending) return undefined;
  if (lookup.isError) return null;
  const input = valid === "recording" ? { kind: valid, key: target } : { kind: valid, id: target };
  return { input, label: lookup.data.label, subtitle: lookup.data.subtitle ?? REFERENCE_KIND_LABELS[valid], status: null, keepable: true };
}

function rangeParts(memory: Memory | null | undefined): [string, string] {
  const text = memory?.date?.precision === "range" ? memory.date.text : "";
  const [a, b] = text.split("..");
  return [a ?? "", b ?? ""];
}

export interface MemoryFormProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  memory?: Memory | null;
  /** References a new memory starts with (from a link: "Write a memory" on an era or chapter). */
  initialRefs?: DraftReference[];
  onSaved?: (memory: Memory) => void;
}

export function MemoryFormDialog({ open, onOpenChange, memory = null, initialRefs = [], onSaved }: MemoryFormProps) {
  const queryClient = useQueryClient();
  const modeName = useId();
  const [title, setTitle] = useState(memory?.title ?? "");
  const [note, setNote] = useState(memory?.note ?? "");
  const [mode, setMode] = useState<DateMode>(dateModeOf(memory?.date ?? null));
  const [one, setOne] = useState(memory?.date && memory.date.precision !== "range" ? memory.date.text : "");
  const [[from, to], setRange] = useState<[string, string]>(rangeParts(memory));
  const [tags, setTags] = useState((memory?.tags ?? []).join(", "));
  const [remind, setRemind] = useState(memory?.remind_on ?? "");
  const [image, setImage] = useState<TimeMachineImage | null>(memory?.image ?? null);
  const [refs, setRefs] = useState<DraftReference[]>(() => (memory?.refs ? memory.refs.map(draftFromReference) : initialRefs));
  const [refsChanged, setRefsChanged] = useState(!memory && initialRefs.length > 0);
  const [tried, setTried] = useState(false);
  const today = localToday();

  const dateError = mode === "one" ? approxError(one, "the date") : mode === "range" ? (approxError(from, "the start") ?? (to ? (approxError(to, "the end") ?? rangeError(from, to)) : null)) : null;
  const remindChanged = remind !== (memory?.remind_on ?? "");
  const remindError = remind && remindChanged && remind < today ? "Choose today or a later day." : null;
  const empty = !title.trim() && !note.trim() && !image && referencesToSend(refs).length === 0;

  const save = useMutation({
    mutationFn: () => {
      const body: MemoryInput = {
        title: title.trim() || null,
        note: note.trim() || null,
        tags: cleanTags(tags),
        ...dateFields(mode, one, from, to),
      };
      if (!memory || (image?.id ?? null) !== (memory.image?.id ?? null)) body.image_id = image?.id ?? null;
      if (!memory || remindChanged) body.remind_on = remind || null;
      if (refsChanged) body.refs = referencesToSend(refs);
      return memory ? memoriesApi.update(memory.id, body) : memoriesApi.create(body);
    },
    onSuccess: (saved) => {
      void queryClient.invalidateQueries({ queryKey: memoryKeys.all });
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.overview });
      queryClient.setQueryData(memoryKeys.detail(saved.id), saved);
      toast.success(memory ? "Memory saved" : "Memory written");
      onSaved?.(saved);
      onOpenChange(false);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save the memory.")),
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    setTried(true);
    if (empty || dateError || remindError) return;
    save.mutate();
  };

  return (
    <Dialog open={open} onOpenChange={(next) => !save.isPending && onOpenChange(next)}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-2xl" data-testid="timemachine-memory-form">
        <form onSubmit={submit} className="grid min-w-0 gap-4" noValidate>
          <DialogHeader>
            <DialogTitle>{memory ? "Edit memory" : "Write a memory"}</DialogTitle>
            <DialogDescription>Your own words about the music in your life. Only you can see it unless you share it.</DialogDescription>
          </DialogHeader>
          <FormField label="Title" optional error={fieldError(save.error, "title")}>
            {(control) => <Input {...control} value={title} maxLength={MEMORY_LIMITS.title} onChange={(e) => setTitle(e.target.value)} autoComplete="off" data-testid="timemachine-memory-title" />}
          </FormField>
          <FormField label="Note" optional error={fieldError(save.error, "note")}>
            {(control) => <Textarea {...control} value={note} maxLength={MEMORY_LIMITS.note} rows={5} onChange={(e) => setNote(e.target.value)} data-testid="timemachine-memory-note" />}
          </FormField>
          <fieldset className="grid gap-3">
            <legend className="mb-1 text-sm font-medium">When</legend>
            <RadioGroup value={mode} onValueChange={(v) => setMode(v as DateMode)} className="flex flex-wrap gap-x-5 gap-y-2">
              {(
                [
                  ["none", "No date"],
                  ["one", "A date"],
                  ["range", "From – to"],
                ] as const
              ).map(([value, label]) => (
                <div key={value} className="flex min-h-6 items-center gap-2">
                  <RadioGroupItem id={`${modeName}-${value}`} value={value} />
                  <Label htmlFor={`${modeName}-${value}`} className="font-normal">
                    {label}
                  </Label>
                </div>
              ))}
            </RadioGroup>
            {mode === "one" && <ApproxDateField label="Date" value={one} onChange={setOne} error={tried ? (dateError ?? fieldError(save.error, "date")) : fieldError(save.error, "date")} testId="timemachine-memory-date" />}
            {mode === "range" && (
              <div className="flex flex-wrap gap-3">
                <ApproxDateField label="From" value={from} onChange={(v) => setRange([v, to])} error={tried ? approxError(from, "the start") : fieldError(save.error, "date_from")} />
                <ApproxDateField label="To" optional value={to} onChange={(v) => setRange([from, v])} error={tried && to ? (approxError(to, "the end") ?? rangeError(from, to)) : fieldError(save.error, "date_to")} />
              </div>
            )}
          </fieldset>
          <TagsField value={tags} onChange={setTags} />
          <FormField label="Remind me on" optional hint="Time Machine shows it to you again on that day." error={(tried && remindError) || fieldError(save.error, "remind_on")} className="w-full min-[420px]:w-52">
            {(control) => <Input {...control} type="date" value={remind} min={today} onChange={(e) => setRemind(e.target.value)} />}
          </FormField>
          <ImageField image={image} onChange={setImage} alt={title.trim() ? `Image for “${title.trim()}”` : "Image for this memory"} />
          <ReferencesField
            value={refs}
            onChange={(next) => {
              setRefs(next);
              setRefsChanged(true);
            }}
          />
          {tried && empty && (
            <p className="text-sm text-destructive" role="alert">
              Write a title or a note, add an image, or add what it refers to.
            </p>
          )}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)} disabled={save.isPending}>
              Cancel
            </Button>
            <Button type="submit" disabled={save.isPending} data-testid="timemachine-memory-save">
              {save.isPending ? "Saving…" : memory ? "Save" : "Save memory"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

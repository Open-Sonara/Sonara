"use client";

/**
 * Sonara Time Machine (Phase 41), W3: naming or changing a life chapter: a name, approximate start and end (or
 * ongoing), a description, private notes, tags, the person's own image and what it refers to. Nothing is inferred from
 * listening. References are sent only when they changed.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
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
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { errorMessage } from "@/lib/api/errors";
import { timeMachineKeys } from "@/lib/timemachine/api";
import { approxError, rangeError } from "@/lib/timemachine/approx";
import { CHAPTER_LIMITS, chapterKeys, chaptersApi, cleanTags, type Chapter, type ChapterInput } from "@/lib/timemachine/chapters";
import type { TimeMachineImage } from "@/lib/timemachine/images";
import { draftFromReference, referencesToSend, type DraftReference } from "@/lib/timemachine/references";

export interface ChapterFormProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  chapter?: Chapter | null;
  onSaved?: (chapter: Chapter) => void;
}

export function ChapterFormDialog({ open, onOpenChange, chapter = null, onSaved }: ChapterFormProps) {
  const queryClient = useQueryClient();
  const ongoingId = useId();
  const [title, setTitle] = useState(chapter?.title ?? "");
  const [start, setStart] = useState(chapter?.start ?? "");
  const [ongoing, setOngoing] = useState(chapter ? chapter.end === null : false);
  const [end, setEnd] = useState(chapter?.end ?? "");
  const [description, setDescription] = useState(chapter?.description ?? "");
  const [notes, setNotes] = useState(chapter?.notes ?? "");
  const [tags, setTags] = useState((chapter?.tags ?? []).join(", "));
  const [image, setImage] = useState<TimeMachineImage | null>(chapter?.image ?? null);
  const [refs, setRefs] = useState<DraftReference[]>(() => (chapter?.refs ?? []).map(draftFromReference));
  const [refsChanged, setRefsChanged] = useState(false);
  const [tried, setTried] = useState(false);

  const titleError = !title.trim() ? "Give the chapter a name." : null;
  const startError = approxError(start, "the start");
  const endError = ongoing ? null : (approxError(end, "the end") ?? rangeError(start, end));
  const save = useMutation({
    mutationFn: () => {
      const body: ChapterInput = {
        title: title.trim(),
        start: start.trim(),
        end: ongoing ? null : end.trim(),
        description: description.trim() || null,
        notes: notes.trim() || null,
        tags: cleanTags(tags).slice(0, CHAPTER_LIMITS.tags),
        image_id: image?.id ?? null,
      };
      if (refsChanged || !chapter) body.refs = referencesToSend(refs);
      return chapter ? chaptersApi.update(chapter.id, body) : chaptersApi.create(body);
    },
    onSuccess: (saved) => {
      void queryClient.invalidateQueries({ queryKey: chapterKeys.all });
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.periods });
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.overview });
      queryClient.setQueryData(chapterKeys.detail(saved.id), saved);
      toast.success(chapter ? `Saved “${saved.title}”` : `Added “${saved.title}”`);
      onSaved?.(saved);
      onOpenChange(false);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save the chapter.")),
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    setTried(true);
    if (titleError || startError || endError) return;
    save.mutate();
  };
  return (
    <Dialog open={open} onOpenChange={(next) => !save.isPending && onOpenChange(next)}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-2xl" data-testid="timemachine-chapter-form">
        <form onSubmit={submit} className="grid min-w-0 gap-4" noValidate>
          <DialogHeader>
            <DialogTitle>{chapter ? "Edit chapter" : "New life chapter"}</DialogTitle>
            <DialogDescription>A time in your life you name yourself: school, a city, a job. Time Machine uses it as a period for statistics, soundtracks and comparisons.</DialogDescription>
          </DialogHeader>
          <FormField label="Name" error={(tried && titleError) || fieldError(save.error, "title")}>
            {(control) => <Input {...control} value={title} maxLength={CHAPTER_LIMITS.title} onChange={(e) => setTitle(e.target.value)} autoComplete="off" data-testid="timemachine-chapter-title" />}
          </FormField>
          <div className="flex flex-wrap items-start gap-3">
            <ApproxDateField label="Start" value={start} onChange={setStart} error={(tried && startError) || fieldError(save.error, "start")} testId="timemachine-chapter-start" />
            {!ongoing && <ApproxDateField label="End" value={end} onChange={setEnd} error={(tried && endError) || fieldError(save.error, "end")} testId="timemachine-chapter-end" />}
          </div>
          <div className="flex items-center gap-2">
            <Switch id={ongoingId} checked={ongoing} onCheckedChange={setOngoing} />
            <Label htmlFor={ongoingId} className="text-sm font-normal">
              Still going on
            </Label>
          </div>
          <FormField label="Description" optional error={fieldError(save.error, "description")}>
            {(control) => <Textarea {...control} value={description} maxLength={CHAPTER_LIMITS.description} rows={3} onChange={(e) => setDescription(e.target.value)} />}
          </FormField>
          <FormField label="Notes" optional hint="Private notes. Only you can see them." error={fieldError(save.error, "notes")}>
            {(control) => <Textarea {...control} value={notes} maxLength={CHAPTER_LIMITS.notes} rows={3} onChange={(e) => setNotes(e.target.value)} />}
          </FormField>
          <TagsField value={tags} onChange={setTags} />
          <ImageField image={image} onChange={setImage} alt={title.trim() ? `Image for “${title.trim()}”` : "Image for this chapter"} />
          <ReferencesField
            value={refs}
            excludeChapter={chapter?.id ?? null}
            onChange={(next) => {
              setRefs(next);
              setRefsChanged(true);
            }}
          />
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)} disabled={save.isPending}>
              Cancel
            </Button>
            <Button type="submit" disabled={save.isPending} data-testid="timemachine-chapter-save">
              {save.isPending ? "Saving…" : chapter ? "Save" : "Add chapter"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

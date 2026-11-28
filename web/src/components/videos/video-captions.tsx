"use client";

import { useMutation } from "@tanstack/react-query";
import { Captions, Trash2, Upload } from "lucide-react";
import { useId, useRef, useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { videosApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { Video, VideoCaption } from "@/lib/api/types";
import { captionSourceLabel, isCaptionFile, isCaptionLanguage } from "@/lib/videos/videos";

function captionError(error: unknown, fallback: string): string {
  if (isApiError(error)) {
    const field = Object.values(error.fieldErrors)[0];
    if (field) return field.charAt(0).toUpperCase() + field.slice(1);
    if (error.message) return error.message;
  }
  return errorMessage(error, fallback);
}

function CaptionRow({ video, caption, canEdit, onChanged }: { video: Video; caption: VideoCaption; canEdit: boolean; onChanged: () => void }) {
  const remove = useMutation({
    mutationFn: () => videosApi.deleteCaption(video.id, caption.id),
    onSuccess: () => {
      toast.success(`Removed the “${caption.label}” captions.`);
      onChanged();
    },
    onError: (error) => toast.error(captionError(error, "Couldn’t remove the captions.")),
  });
  const uploaded = caption.source === "upload";
  return (
    <li className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 py-1.5" data-testid="video-caption">
      <div className="grid min-w-0 flex-1 basis-40">
        <span className="truncate text-sm">
          {caption.label}
          {caption.language && <span className="ml-1.5 font-mono text-xs text-muted-foreground">{caption.language}</span>}
        </span>
        <span className="text-xs text-muted-foreground">{captionSourceLabel(caption.source)}</span>
      </div>
      {canEdit &&
        (uploaded ? (
          <Button size="xs" variant="ghost" className="text-destructive" onClick={() => remove.mutate()} disabled={remove.isPending} aria-label={`Remove the ${caption.label} captions`}>
            <Trash2 aria-hidden /> {remove.isPending ? "Removing…" : "Remove"}
          </Button>
        ) : (
          <span className="text-xs text-muted-foreground">Its file decides: change or remove that file instead.</span>
        ))}
    </li>
  );
}

function UploadCaptions({ video, onChanged }: { video: Video; onChanged: () => void }) {
  const fileId = useId();
  const input = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [language, setLanguage] = useState("");
  const [label, setLabel] = useState("");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const upload = useMutation({
    mutationFn: () => videosApi.uploadCaption(video.id, file!, { language: language.trim() || undefined, label: label.trim() || undefined }),
    onSuccess: (caption) => {
      toast.success(`Added the “${caption.label}” captions.`);
      setFile(null);
      setLanguage("");
      setLabel("");
      if (input.current) input.current.value = "";
      onChanged();
    },
    onError: (error) => setErrors({ form: captionError(error, "Couldn’t add the captions.") }),
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    const next: Record<string, string> = {};
    if (!file) next.file = "Choose a WebVTT (.vtt) or SubRip (.srt) file.";
    else if (!isCaptionFile(file.name)) next.file = "Only WebVTT (.vtt) and SubRip (.srt) files can be added.";
    else if (file.size > 2 * 1024 * 1024) next.file = "Caption files can be at most 2 MB.";
    if (language.trim() && !isCaptionLanguage(language.trim())) next.language = "Use a language code such as en or pt-BR.";
    setErrors(next);
    if (Object.keys(next).length === 0) upload.mutate();
  };
  return (
    <form onSubmit={submit} noValidate className="grid gap-2 border-t pt-2" aria-label={`Add captions to ${video.title}`}>
      <div className="grid gap-1.5">
        <label htmlFor={fileId} className="text-sm font-medium">
          Caption file
        </label>
        <input
          ref={input}
          id={fileId}
          type="file"
          accept=".vtt,.srt,text/vtt,application/x-subrip"
          onChange={(e) => {
            setFile(e.target.files?.[0] ?? null);
            setErrors({});
          }}
          aria-describedby={errors.file ? `${fileId}-error` : undefined}
          className="text-sm file:mr-3 file:rounded-md file:border file:bg-background file:px-2 file:py-1 file:text-sm"
          data-testid="caption-file"
        />
        {errors.file && (
          <p id={`${fileId}-error`} role="alert" className="text-[0.8rem] text-destructive">
            {errors.file}
          </p>
        )}
      </div>
      <div className="flex flex-wrap items-end gap-2">
        <FormField label="Language" optional className="w-32" error={errors.language} hint="e.g. en, pt-BR">
          {(control) => <Input {...control} value={language} onChange={(e) => setLanguage(e.target.value)} maxLength={16} autoComplete="off" spellCheck={false} />}
        </FormField>
        <FormField label="Label" optional className="min-w-40 flex-1" hint="Defaults to the language name.">
          {(control) => <Input {...control} value={label} onChange={(e) => setLabel(e.target.value)} maxLength={100} />}
        </FormField>
      </div>
      {errors.form && (
        <p role="alert" className="text-[0.8rem] text-destructive">
          {errors.form}
        </p>
      )}
      <div>
        <Button type="submit" size="sm" variant="outline" disabled={upload.isPending}>
          <Upload aria-hidden /> {upload.isPending ? "Adding…" : "Add captions"}
        </Button>
      </div>
    </form>
  );
}

/** Captions of a local or uploaded video: where each comes from, and (with `metadata.edit`) uploads. */
export function VideoCaptions({ video, canEdit, onChanged }: { video: Video; canEdit: boolean; onChanged: () => void }) {
  const captions = video.captions ?? [];
  if (!canEdit && captions.length === 0) return null;
  return (
    <details className="rounded-lg border bg-background/40 px-3 py-2" data-testid="video-captions-panel">
      <summary className="cursor-pointer text-xs font-medium">
        <Captions className="mr-1.5 inline size-3.5 align-[-3px] text-muted-foreground" aria-hidden />
        Captions{captions.length > 0 ? ` (${captions.length})` : ""}
      </summary>
      <div className="mt-2 grid gap-2">
        {captions.length === 0 ? (
          <p className="text-xs text-muted-foreground">
            None yet. Files next to the video (Name.vtt, Name.en.srt) and subtitles inside it are picked up on the next scan, or add a file here.
          </p>
        ) : (
          <ul className="grid divide-y" aria-label={`Captions of ${video.title}`}>
            {captions.map((c) => (
              <CaptionRow key={c.id} video={video} caption={c} canEdit={canEdit} onChanged={onChanged} />
            ))}
          </ul>
        )}
        {canEdit && <UploadCaptions video={video} onChanged={onChanged} />}
      </div>
    </details>
  );
}

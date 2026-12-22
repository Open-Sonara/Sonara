"use client";

/**
 * Sonara Visualizer (Phase 44), editor: a picture a layer draws with: none, the song's cover, one of the person's
 * pictures on this server (uploaded here) or one that came inside the preset's file.
 */
import { ImageOff, Music, Upload } from "lucide-react";
import { useId, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { cn } from "@/lib/utils";
import type { Asset } from "@/lib/visualizer/scene/types";
import { useUploadImage, useVizImages, type VizImage } from "@/lib/viz-app/editor/api";

const TYPES = ["image/jpeg", "image/png", "image/webp", "image/gif"];
const MAX_BYTES = 8 * 1024 * 1024;

export function uploadProblem(error: unknown): string {
  if (isApiError(error)) {
    if (error.status === 403 && error.code === "demo_restricted") return "Guests of the demo can't upload pictures.";
    if (error.status === 413) return "That picture is too large: at most 8 MB.";
    if (error.status === 409) return errorMessage(error, "You have as many pictures as this server keeps. Delete one you don't use first.");
    if (error.status === 422) return "That file isn't a picture Sonara can use: JPEG, PNG, WebP or GIF.";
  }
  return errorMessage(error, "The picture couldn't be uploaded.");
}

function picked(value: string, images: readonly VizImage[], assets: readonly Asset[]): { label: string; src: string | null } {
  if (!value) return { label: "No picture", src: null };
  if (value === "artwork") return { label: "The song's cover", src: null };
  const image = images.find((i) => i.asset === value);
  if (image) return { label: `Your picture, ${image.width} × ${image.height}`, src: image.url };
  const asset = assets.find((a) => `asset:${a.id}` === value);
  if (asset) return { label: asset.name || "A picture of the preset", src: `data:${asset.mime};base64,${asset.data}` };
  return { label: "A picture that isn't here anymore", src: null };
}

export interface ImageFieldProps {
  label: string;
  value: string;
  onChange(value: string): void;
  assets: readonly Asset[];
  /** The person can upload (not a guest of the demo). */
  uploads: boolean;
  help?: string;
  problems?: readonly string[];
}

export function ImageField({ label, value, onChange, assets, uploads, help, problems = [] }: ImageFieldProps) {
  const id = useId();
  const [open, setOpen] = useState(false);
  const images = useVizImages(open || value.startsWith("asset:"));
  const upload = useUploadImage();
  const file = useRef<HTMLInputElement>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const list = images.data?.items ?? [];
  const now = picked(value, list, assets);
  const full = images.data ? images.data.limit > 0 && images.data.textures >= images.data.limit : false;

  const choose = (next: string) => {
    onChange(next);
    setOpen(false);
  };
  const send = (chosen: File | undefined) => {
    setProblem(null);
    if (!chosen) return;
    if (!TYPES.includes(chosen.type)) return setProblem("Choose a JPEG, PNG, WebP or GIF picture.");
    if (chosen.size > MAX_BYTES) return setProblem("That picture is too large: at most 8 MB.");
    upload.mutate(chosen, {
      onSuccess: (image) => choose(image.asset),
      onError: (error) => setProblem(uploadProblem(error)),
    });
  };

  const option = (key: string, next: string, title: string, picture: React.ReactNode) => (
    <button
      key={key}
      type="button"
      onClick={() => choose(next)}
      aria-pressed={value === next}
      className={cn(
        "grid gap-1 rounded-md border border-border p-1 text-left text-xs outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring",
        value === next && "border-brand ring-1 ring-brand",
      )}
    >
      <span className="flex aspect-video items-center justify-center overflow-hidden rounded-sm bg-muted">{picture}</span>
      <span className="truncate">{title}</span>
    </button>
  );

  return (
    <div className="grid gap-1.5">
      <span id={`${id}-label`} className="text-sm font-medium">
        {label}
      </span>
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger asChild>
          <Button type="button" variant="outline" className="h-auto min-h-8 w-full justify-start gap-2 px-2 py-1 font-normal" aria-labelledby={`${id}-label ${id}-value`} aria-invalid={problems.length ? true : undefined}>
            <span className="flex h-6 w-10 shrink-0 items-center justify-center overflow-hidden rounded-sm bg-muted">
              {/* eslint-disable-next-line @next/next/no-img-element -- the person's own pictures, from this server */}
              {now.src ? <img src={now.src} alt="" className="size-full object-cover" /> : value === "artwork" ? <Music className="size-3.5" aria-hidden /> : <ImageOff className="size-3.5" aria-hidden />}
            </span>
            <span id={`${id}-value`} className="truncate text-sm">
              {now.label}
            </span>
          </Button>
        </PopoverTrigger>
        <PopoverContent className="w-80" align="start" aria-label={label}>
          <div className="grid max-h-80 gap-3 overflow-y-auto">
            <div className="grid grid-cols-3 gap-2">
              {option("none", "", "None", <ImageOff className="size-4 text-muted-foreground" aria-hidden />)}
              {option("artwork", "artwork", "The song's cover", <Music className="size-4 text-muted-foreground" aria-hidden />)}
            </div>
            {assets.length > 0 && (
              <div className="grid gap-1.5">
                <p className="text-xs font-medium text-muted-foreground">In this preset</p>
                <div className="grid grid-cols-3 gap-2">
                  {assets.map((a) =>
                    // eslint-disable-next-line @next/next/no-img-element -- a picture inside the preset, as data
                    option(a.id, `asset:${a.id}`, a.name || "Picture", <img src={`data:${a.mime};base64,${a.data}`} alt="" className="size-full object-cover" />),
                  )}
                </div>
              </div>
            )}
            <div className="grid gap-1.5">
              <p className="text-xs font-medium text-muted-foreground">Your pictures</p>
              {images.isPending && <p className="text-xs text-muted-foreground">Loading your pictures…</p>}
              {images.isError && <p className="text-xs text-destructive">{errorMessage(images.error, "Your pictures couldn't be loaded.")}</p>}
              {images.data && list.length === 0 && <p className="text-xs text-muted-foreground">None yet.</p>}
              {list.length > 0 && (
                <div className="grid grid-cols-3 gap-2">
                  {list.map((image) =>
                    // eslint-disable-next-line @next/next/no-img-element -- the person's own pictures, from this server
                    option(image.id, image.asset, `${image.width} × ${image.height}`, <img src={image.url} alt="" loading="lazy" className="size-full object-cover" />),
                  )}
                </div>
              )}
            </div>
            {uploads ? (
              <div className="grid gap-1.5 border-t border-border pt-3">
                <input ref={file} type="file" accept={TYPES.join(",")} className="sr-only" tabIndex={-1} aria-hidden onChange={(e) => send(e.target.files?.[0])} />
                <Button type="button" variant="outline" size="sm" className="justify-self-start" disabled={upload.isPending || full} onClick={() => file.current?.click()}>
                  <Upload className="size-4" aria-hidden />
                  {upload.isPending ? "Uploading…" : "Upload a picture"}
                </Button>
                <p className="text-xs text-muted-foreground">
                  JPEG, PNG, WebP or GIF, at most 8 MB.
                  {images.data && images.data.limit > 0 && ` ${images.data.textures} of ${images.data.limit} kept here.`}
                </p>
                {problem && (
                  <p className="text-xs text-destructive" role="alert">
                    {problem}
                  </p>
                )}
              </div>
            ) : (
              <p className="border-t border-border pt-3 text-xs text-muted-foreground">Guests of the demo can&apos;t upload pictures.</p>
            )}
          </div>
        </PopoverContent>
      </Popover>
      {problems.length > 0 && (
        <p className="text-[0.8rem] text-destructive" role="alert">
          {problems.join(" ")}
        </p>
      )}
      {help && <p className="text-[0.8rem] text-muted-foreground">{help}</p>}
    </div>
  );
}

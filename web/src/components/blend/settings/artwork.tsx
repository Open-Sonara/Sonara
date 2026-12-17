"use client";

/**
 * Sonara Blend (Phase 42), W2: a Blend's cover in its settings: the album covers of the playlist (each person's browser
 * makes the mosaic from covers they may see), a cover Sonara draws (album covers, initials, artists or colors, with or
 * without the name), one of your designs, or a picture; a preview of what Sonara would draw before it's saved; drawing
 * it again; and going back to the album covers. Sonara has no profile pictures: a drawn cover shows initials.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ImageUp, RotateCw } from "lucide-react";
import { useId, useRef, useState } from "react";
import { toast } from "sonner";
import { BlendCover } from "@/components/blend/blend-parts";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { artworkApi, artworkKeys, coverText, previewUrl, UPLOAD_TYPES, uploadProblem, type ArtworkLayout, type BlendArtwork } from "@/lib/blend/artwork";
import { blendKeys } from "@/lib/blend/keys";
import type { BlendDetail } from "@/lib/blend/types";
import { LIBRARY_KEY } from "@/lib/workspace/use-workspace";
import { isClosed, QueryProblem } from "../music/page-parts";
import { problemText } from "../playlist/track-dialogs";

type Choice = "auto" | "generated" | "template" | "upload";

export function ArtworkSettings({ blend }: { blend: BlendDetail }) {
  const ids = useId();
  const art = useQuery({ queryKey: artworkKeys.one(blend.id), queryFn: () => artworkApi.get(blend.id) });
  if (art.isPending) return <Skeleton className="h-40 max-w-2xl" />;
  if (art.isError) return <QueryProblem error={art.error} title="Couldn’t load the cover" onRetry={() => void art.refetch()} />;
  return (
    <section className="grid min-w-0 gap-4" aria-labelledby={`${ids}-h`} data-testid="blend-artwork">
      <h2 id={`${ids}-h`} className="text-lg font-semibold tracking-[-0.01em]">
        Cover
      </h2>
      <CoverForm blend={blend} artwork={art.data} />
    </section>
  );
}

function CoverForm({ blend, artwork }: { blend: BlendDetail; artwork: BlendArtwork }) {
  const ids = useId();
  const queryClient = useQueryClient();
  const fileRef = useRef<HTMLInputElement>(null);
  const may = artwork.can_change && !isClosed(blend);
  const [choice, setChoice] = useState<Choice>(artwork.mode === "uploaded" ? "upload" : artwork.mode);
  const [layout, setLayout] = useState<ArtworkLayout>(artwork.layout);
  const [showTitle, setShowTitle] = useState(artwork.show_title);
  const [designId, setDesignId] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [resetting, setResetting] = useState(false);
  const designs = useQuery({ queryKey: artworkKeys.designs, queryFn: artworkApi.designs, enabled: may, staleTime: 5 * 60_000 });
  const mine = designs.data?.items ?? [];
  const design = designId || mine[0]?.id || "";
  const changed = (answer: BlendArtwork, message: string) => {
    queryClient.setQueryData(artworkKeys.one(blend.id), answer);
    for (const key of [blendKeys.detail(blend.id), blendKeys.list, LIBRARY_KEY]) void queryClient.invalidateQueries({ queryKey: key });
    toast.success(message);
  };
  const save = useMutation({
    mutationFn: () =>
      choice === "upload" && file
        ? artworkApi.upload(blend.id, file)
        : artworkApi.choose(blend.id, choice === "template" ? { mode: "template", design_id: design, show_title: showTitle } : choice === "generated" ? { mode: "generated", layout, show_title: showTitle } : { mode: "auto" }),
    onSuccess: (answer) => {
      setFile(null);
      if (fileRef.current) fileRef.current.value = "";
      changed(answer, answer.state === "drawing" ? "Saved. The cover is being drawn." : "The cover is saved.");
    },
    onError: (err) => setError(problemText(err, "Couldn’t save the cover.")),
  });
  const reset = useMutation({
    mutationFn: () => artworkApi.reset(blend.id),
    onSuccess: (answer) => {
      setChoice("auto");
      changed(answer, "The cover is the playlist’s album covers again.");
    },
    onError: (err) => toast.error(problemText(err, "Couldn’t change the cover.")),
  });
  const redraw = useMutation({
    mutationFn: () => artworkApi.redraw(blend.id),
    onSuccess: () => {
      toast.success("The cover is being drawn again.");
      void queryClient.invalidateQueries({ queryKey: artworkKeys.one(blend.id) });
    },
    onError: (err) => toast.error(problemText(err, "Couldn’t draw it again.")),
  });
  const drawn = choice === "generated" || choice === "template";
  const preview = may && drawn && (choice === "generated" || design) ? previewUrl(blend.id, choice === "template" ? { design_id: design, show_title: showTitle } : { layout, show_title: showTitle }) : null;
  const current = { artwork_url: artwork.artwork_url, cover_urls: artwork.cover_urls };
  return (
    <div className="grid max-w-3xl gap-5">
      <div className="flex min-w-0 flex-wrap items-start gap-4">
        <BlendCover blend={current} size={256} className="size-28" />
        <div className="grid min-w-0 flex-1 gap-1 text-sm">
          <p className="font-medium">Now</p>
          <p className="text-muted-foreground text-pretty">{coverText(artwork)}</p>
          {artwork.state === "drawing" && <p className="text-muted-foreground">It’s being drawn.</p>}
          {artwork.state === "failed" && <p className="text-destructive">It couldn’t be drawn. The album covers show until it is.</p>}
          {artwork.mode !== "auto" && artwork.mode !== "uploaded" && !artwork.title_drawn && artwork.show_title && (
            <p className="text-muted-foreground">The name isn’t written on it: it has letters the cover’s font doesn’t have.</p>
          )}
          {may && (artwork.mode === "generated" || artwork.mode === "template") && (
            <Button variant="ghost" size="sm" className="w-fit" disabled={redraw.isPending || artwork.state === "drawing"} onClick={() => redraw.mutate()}>
              <RotateCw aria-hidden /> Draw it again
            </Button>
          )}
        </div>
      </div>
      {!may ? (
        <p className="text-sm text-muted-foreground">{isClosed(blend) ? "The cover can’t change while the Blend is archived or ended." : "People who may change this Blend’s settings choose its cover."}</p>
      ) : (
        <form
          className="grid gap-4"
          onSubmit={(event) => {
            event.preventDefault();
            setError(null);
            if (choice === "upload") {
              if (!file) return setError("Choose a picture.");
              const problem = uploadProblem(file);
              if (problem) return setError(problem);
            }
            if (choice === "template" && !design) return setError("Choose one of your designs.");
            save.mutate();
          }}
        >
          <fieldset className="grid gap-2">
            <legend className="mb-1 text-sm font-medium">The cover</legend>
            <RadioGroup value={choice} onValueChange={(v) => setChoice(v as Choice)}>
              {[
                { value: "auto", label: "Album covers from the playlist", hint: "Each person sees covers of albums they may see." },
                { value: "generated", label: "Drawn by Sonara", hint: "One picture for everybody, drawn again with each playlist." },
                ...(mine.length > 0 ? [{ value: "template", label: "From one of your designs", hint: "Your own design, drawn with this Blend’s name and people." }] : []),
                { value: "upload", label: "A picture", hint: "JPEG, PNG, WebP or GIF, at most 20 MB." },
              ].map((o) => (
                <div key={o.value} className="flex items-start gap-2">
                  <RadioGroupItem value={o.value} id={`${ids}-${o.value}`} className="mt-0.5" aria-describedby={`${ids}-${o.value}-d`} />
                  <div className="grid gap-0.5">
                    <Label htmlFor={`${ids}-${o.value}`} className="font-normal">
                      {o.label}
                    </Label>
                    <p id={`${ids}-${o.value}-d`} className="text-xs text-muted-foreground">
                      {o.hint}
                    </p>
                  </div>
                </div>
              ))}
            </RadioGroup>
          </fieldset>
          {choice === "generated" && (
            <fieldset className="grid gap-2">
              <legend className="mb-1 text-sm font-medium">What it shows</legend>
              <RadioGroup value={layout} onValueChange={(v) => setLayout(v as ArtworkLayout)} className="sm:grid-cols-2">
                {artwork.layouts.map((l) => (
                  <div key={l.id} className="flex items-start gap-2">
                    <RadioGroupItem value={l.id} id={`${ids}-l-${l.id}`} className="mt-0.5" aria-describedby={`${ids}-l-${l.id}-d`} />
                    <div className="grid gap-0.5">
                      <Label htmlFor={`${ids}-l-${l.id}`} className="font-normal">
                        {l.label}
                      </Label>
                      <p id={`${ids}-l-${l.id}-d`} className="text-xs text-muted-foreground">
                        {l.description}
                      </p>
                    </div>
                  </div>
                ))}
              </RadioGroup>
            </fieldset>
          )}
          {choice === "template" && (
            <FormField label="Design">{(control) => <SelectField {...control} value={design} onValueChange={setDesignId} options={mine.map((d) => ({ value: d.id, label: d.name }))} />}</FormField>
          )}
          {drawn && (
            <div className="flex items-center gap-2">
              <Switch id={`${ids}-title`} checked={showTitle} onCheckedChange={setShowTitle} />
              <Label htmlFor={`${ids}-title`} className="font-normal">
                Write the Blend’s name on it
              </Label>
            </div>
          )}
          {preview && (
            <figure className="grid w-fit gap-1.5">
              {/* eslint-disable-next-line @next/next/no-img-element -- a PNG Sonara draws on request; not stored, not optimized by Next */}
              <img src={preview} alt="What Sonara would draw" width={240} height={240} className="size-60 rounded-lg border object-cover" data-testid="blend-artwork-preview" />
              <figcaption className="text-xs text-muted-foreground">A preview, the same picture everybody would see. Nothing is saved yet.</figcaption>
            </figure>
          )}
          {choice === "upload" && (
            <FormField label="Picture" hint="It shows to everyone in the Blend.">
              {(control) => (
                <input
                  {...control}
                  ref={fileRef}
                  type="file"
                  accept={UPLOAD_TYPES.join(",")}
                  onChange={(e) => {
                    const picked = e.target.files?.[0] ?? null;
                    setFile(picked);
                    setError(picked ? uploadProblem(picked) : null);
                  }}
                  className="text-sm file:mr-3 file:rounded-md file:border file:bg-background file:px-3 file:py-1.5 file:text-sm"
                  data-testid="blend-artwork-file"
                />
              )}
            </FormField>
          )}
          {error && (
            <p className="text-sm text-destructive" role="alert">
              {error}
            </p>
          )}
          <div className="flex flex-wrap gap-2">
            <Button type="submit" size="sm" disabled={save.isPending} data-testid="blend-artwork-save">
              {choice === "upload" ? <ImageUp aria-hidden /> : null}
              {save.isPending ? "Saving…" : choice === "upload" ? "Upload" : "Save the cover"}
            </Button>
            {artwork.mode !== "auto" && (
              <Button type="button" variant="outline" size="sm" disabled={reset.isPending} onClick={() => setResetting(true)}>
                Back to album covers
              </Button>
            )}
          </div>
        </form>
      )}
      <ConfirmDialog
        open={resetting}
        onOpenChange={setResetting}
        title="Back to the playlist’s album covers?"
        description={artwork.mode === "uploaded" ? "The uploaded picture is deleted. Each person sees album covers they may see again." : "Sonara stops drawing the cover. Each person sees album covers they may see again."}
        confirmLabel="Back to album covers"
        destructive={artwork.mode === "uploaded"}
        onConfirm={() => reset.mutateAsync()}
      />
    </div>
  );
}

"use client";

/**
 * Sonara Time Machine (Phase 41), W3: an image card of a share preview, drawn on this device (canvas) from the same
 * redacted snapshot recipients would get, so it never says more. Download it as a PNG, copy it, or hand it to the
 * system share sheet; nothing is uploaded and there is no link.
 */
import { Copy, Download, Share2 } from "lucide-react";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { canvasToBlob, SHARE_FORMATS, shareSupport, type ShareFormat } from "@/lib/rewind/share-card";
import { cardContent, cardFileName, cardStrings, drawCard } from "@/lib/timemachine/cards";
import type { SnapshotModel } from "@/lib/timemachine/snapshots";

export function ImageCard({ model }: { model: SnapshotModel }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const id = useId();
  const [format, setFormat] = useState<ShareFormat>("square");
  const [png, setPng] = useState<{ blob: Blob; file: File } | null>(null);
  const content = useMemo(() => cardContent(model), [model]);
  const description = cardStrings(content).join(". ");
  const fileName = cardFileName(content.title, format);

  useEffect(() => {
    const el = canvas.current;
    if (!el) return;
    let cancelled = false;
    const accent = getComputedStyle(document.documentElement).getPropertyValue("--brand").trim() || "#ff7a45";
    drawCard(el, content, format, { accent, fontFamily: getComputedStyle(document.body).fontFamily });
    void canvasToBlob(el).then((blob) => {
      if (!cancelled) setPng(blob ? { blob, file: new File([blob], fileName, { type: "image/png" }) } : null);
    });
    return () => {
      cancelled = true;
    };
  }, [content, format, fileName]);

  const support = useMemo(
    () => (typeof window === "undefined" ? { share: false, copy: false } : shareSupport({ navigator: window.navigator, ClipboardItem: (window as unknown as { ClipboardItem?: unknown }).ClipboardItem }, png?.file ?? null)),
    [png],
  );

  const download = () => {
    if (!png) return;
    const url = URL.createObjectURL(png.blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = fileName;
    document.body.append(a);
    a.click();
    a.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 2000);
  };

  const share = async () => {
    if (!png) return;
    try {
      await navigator.share({ files: [png.file], title: content.title });
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") return;
      toast.error("Couldn’t open the share sheet. Download the image instead.");
    }
  };

  const copy = async () => {
    if (!png) return;
    try {
      await navigator.clipboard.write([new ClipboardItem({ [png.blob.type]: png.blob })]);
      toast.success("Image copied");
    } catch {
      toast.error("Couldn’t copy the image. Download it instead.");
    }
  };

  const { width, height } = SHARE_FORMATS[format];
  return (
    <div className="grid min-w-0 gap-4" data-testid="timemachine-image-card">
      <p className="text-sm text-muted-foreground text-pretty">
        Made on this device from the preview, with the same things left out. It never shows this server’s address or your username, and there’s no link.
      </p>
      <div className="grid min-w-0 place-items-center rounded-2xl bg-muted/40 p-3">
        <canvas
          ref={canvas}
          width={width}
          height={height}
          role="img"
          aria-label={`Image card preview: ${description}`}
          className="h-auto max-h-80 w-auto max-w-full rounded-xl shadow-lg"
          style={{ aspectRatio: `${width} / ${height}` }}
        />
      </div>
      <fieldset className="grid gap-2">
        <legend className="mb-1 text-sm font-medium">Format</legend>
        <RadioGroup value={format} onValueChange={(v) => setFormat(v as ShareFormat)} className="grid gap-2 sm:grid-cols-3">
          {(Object.keys(SHARE_FORMATS) as ShareFormat[]).map((f) => (
            <Label key={f} htmlFor={`${id}-${f}`} className="flex min-h-11 cursor-pointer items-start gap-2 rounded-xl border p-2.5 font-normal has-[[data-state=checked]]:border-brand">
              <RadioGroupItem id={`${id}-${f}`} value={f} className="mt-0.5" />
              <span className="grid gap-0.5">
                <span className="text-sm font-medium">{SHARE_FORMATS[f].label}</span>
                <span className="text-xs text-muted-foreground">{SHARE_FORMATS[f].hint}</span>
              </span>
            </Label>
          ))}
        </RadioGroup>
      </fieldset>
      <div className="flex flex-wrap gap-2">
        <Button onClick={download} disabled={!png} data-testid="timemachine-card-download">
          <Download aria-hidden /> Download PNG
        </Button>
        {support.copy && (
          <Button variant="outline" onClick={() => void copy()} disabled={!png}>
            <Copy aria-hidden /> Copy image
          </Button>
        )}
        {support.share && (
          <Button variant="outline" onClick={() => void share()} disabled={!png}>
            <Share2 aria-hidden /> Share…
          </Button>
        )}
      </div>
    </div>
  );
}

"use client";

import { Copy, Download, Share2 } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import type { RewindReport } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { canvasToBlob, composeShare, drawShare, SHARE_FORMATS, shareData, shareFileName, shareStrings, shareSupport, type ShareFormat } from "@/lib/rewind/share-card";
import { reportTitle } from "@/lib/rewind/rewind";
import { useDeviceWords } from "@/lib/desktop/use-device-words";
import { collectionInsights } from "@/components/collections/rewind-insights";
import { collectionShareLine } from "@/lib/collections/insights";
import { qualityInsightsOf, qualityShareLine } from "@/lib/quality/automation";

/**
 * Draws a share card in the browser (nothing is uploaded) and offers it as a PNG to download, to the system share
 * sheet (Web Share with the image file, where the browser supports it) or to the clipboard, for posts, chats and
 * personal websites alike.
 */
export function SharePanel({ report, periodTitle }: { report: RewindReport; periodTitle: string }) {
  const user = useCurrentUser();
  const canvas = useRef<HTMLCanvasElement>(null);
  const [format, setFormat] = useState<ShareFormat>("story");
  const [withName, setWithName] = useState(false);
  // Phase 35: what the person collected stays off the card unless they add it.
  const [withCollected, setWithCollected] = useState(false);
  const collectedLine = useMemo(() => collectionShareLine(collectionInsights(report)), [report]);
  // Phase 36: lossless listening stays off the card unless they add it.
  const [withQuality, setWithQuality] = useState(false);
  const qualityLine = useMemo(() => qualityShareLine(qualityInsightsOf(report)), [report]);
  const words = useDeviceWords();
  // The finished image, ready before a button is pressed: share sheets and the clipboard need it within the click.
  const [png, setPng] = useState<{ blob: Blob; file: File } | null>(null);
  const content = useMemo(() => {
    const base = composeShare(report, { periodTitle, displayName: withName ? user.display_name : null });
    const extra = [withCollected ? collectedLine : null, withQuality ? qualityLine : null].filter((x): x is string => !!x);
    return extra.length ? { ...base, footer: [base.footer, ...extra].filter(Boolean).join(" · ") } : base;
  }, [report, periodTitle, withName, user.display_name, withCollected, collectedLine, withQuality, qualityLine]);
  const description = shareStrings(content).join(". ");
  const fileName = shareFileName(report.period.key, format, report.scope?.name);

  useEffect(() => {
    const el = canvas.current;
    if (!el) return;
    let cancelled = false;
    const styles = getComputedStyle(document.documentElement);
    const accent = styles.getPropertyValue("--brand").trim() || "#ff7a45";
    const fontFamily = getComputedStyle(document.body).fontFamily;
    void drawShare(el, content, format, { accent, fontFamily })
      .then(() => canvasToBlob(el))
      .then((blob) => {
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
    if (!png) {
      toast.error("The image isn’t ready yet.");
      return;
    }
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
      await navigator.share(shareData(png.file, reportTitle(report.period.key, report.scope)));
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") return; // closed the share sheet
      toast.error("Couldn’t open the share sheet. Download the image instead.");
    }
  };

  const copy = async () => {
    if (!png) return;
    try {
      await navigator.clipboard.write([new ClipboardItem({ [png.blob.type]: png.blob })]);
      toast.success("Image copied. Paste it into a post, a chat or your website editor.");
    } catch {
      toast.error("Couldn’t copy the image. Download it instead.");
    }
  };

  const { width, height } = SHARE_FORMATS[format];
  return (
    <section aria-labelledby="share-title" className="grid min-w-0 gap-4 rounded-3xl border bg-card p-5 md:p-6" data-testid="rewind-share">
      <header className="grid gap-1">
        <h2 id="share-title" className="text-base font-semibold tracking-tight">
          Share card
        </h2>
        <p className="text-sm text-muted-foreground text-pretty">
          Made on this device from your own numbers and artwork. It never shows this server’s address, your username or anyone else.
        </p>
      </header>
      <div className="grid min-w-0 gap-5 md:grid-cols-[minmax(0,1fr)_minmax(0,18rem)]">
        <div className="grid min-w-0 place-items-center rounded-2xl bg-muted/40 p-3">
          <canvas
            ref={canvas}
            width={width}
            height={height}
            role="img"
            aria-label={`Share card preview: ${description}`}
            className="h-auto max-h-[28rem] w-auto max-w-full rounded-xl shadow-lg"
            style={{ aspectRatio: `${width} / ${height}` }}
            data-testid="rewind-share-canvas"
          />
        </div>
        <div className="grid content-start gap-4">
          <fieldset className="grid gap-2">
            <legend className="mb-1 text-sm font-medium">Format</legend>
            <RadioGroup value={format} onValueChange={(v) => setFormat(v as ShareFormat)} className="grid gap-2">
              {(Object.keys(SHARE_FORMATS) as ShareFormat[]).map((f) => (
                <Label key={f} htmlFor={`share-${f}`} className="flex cursor-pointer items-start gap-2 rounded-xl border p-2.5 font-normal has-[[data-state=checked]]:border-brand">
                  <RadioGroupItem id={`share-${f}`} value={f} className="mt-0.5" />
                  <span className="grid gap-0.5">
                    <span className="text-sm font-medium">{SHARE_FORMATS[f].label}</span>
                    <span className="text-xs text-muted-foreground">{SHARE_FORMATS[f].hint}</span>
                  </span>
                </Label>
              ))}
            </RadioGroup>
          </fieldset>
          <div className="flex items-start gap-2">
            <Checkbox id="share-name" checked={withName} onCheckedChange={(v) => setWithName(v === true)} className="mt-0.5" />
            <Label htmlFor="share-name" className="grid gap-0.5 font-normal">
              <span className="text-sm font-medium">Show my display name</span>
              <span className="text-xs text-muted-foreground">As “{user.display_name}”. Off by default.</span>
            </Label>
          </div>
          {collectedLine && (
            <div className="flex items-start gap-2">
              <Checkbox id="share-collected" checked={withCollected} onCheckedChange={(v) => setWithCollected(v === true)} className="mt-0.5" data-testid="rewind-share-collected" />
              <Label htmlFor="share-collected" className="grid gap-0.5 font-normal">
                <span className="text-sm font-medium">Add what I collected</span>
                <span className="text-xs text-muted-foreground">“{collectedLine}”. Off by default.</span>
              </Label>
            </div>
          )}
          {qualityLine && (
            <div className="flex items-start gap-2">
              <Checkbox id="share-quality" checked={withQuality} onCheckedChange={(v) => setWithQuality(v === true)} className="mt-0.5" data-testid="rewind-share-quality" />
              <Label htmlFor="share-quality" className="grid gap-0.5 font-normal">
                <span className="text-sm font-medium">Add my listening quality</span>
                <span className="text-xs text-muted-foreground">“{qualityLine}”. Off by default.</span>
              </Label>
            </div>
          )}
          <div className="flex flex-wrap gap-2">
            {support.share && (
              <Button onClick={() => void share()} disabled={!png} data-testid="rewind-share-native">
                <Share2 aria-hidden /> Share…
              </Button>
            )}
            {support.copy && (
              <Button variant={support.share ? "outline" : "default"} onClick={() => void copy()} disabled={!png} data-testid="rewind-share-copy">
                <Copy aria-hidden /> Copy image
              </Button>
            )}
            <Button variant={support.share || support.copy ? "outline" : "default"} onClick={download} disabled={!png} data-testid="rewind-share-download">
              <Download aria-hidden /> Download PNG
            </Button>
          </div>
          {!support.share && !support.copy && png && <p className="text-xs text-muted-foreground">{words.Software} can’t share or copy images directly, so download the PNG and post it from there.</p>}
          <p className="text-xs text-muted-foreground">For a personal website, the Wide format fits link previews and page headers; upload the PNG or paste the copied image into your site’s editor.</p>
        </div>
      </div>
    </section>
  );
}

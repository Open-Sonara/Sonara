"use client";

import { Download } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import type { RewindReport } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { canvasToBlob, composeShare, drawShare, SHARE_FORMATS, shareFileName, shareStrings, type ShareFormat } from "@/lib/rewind/share-card";

/** Draws a share card in the browser (nothing is uploaded) and offers it as a PNG. */
export function SharePanel({ report, periodTitle }: { report: RewindReport; periodTitle: string }) {
  const user = useCurrentUser();
  const canvas = useRef<HTMLCanvasElement>(null);
  const [format, setFormat] = useState<ShareFormat>("story");
  const [withName, setWithName] = useState(false);
  const content = useMemo(() => composeShare(report, { periodTitle, displayName: withName ? user.display_name : null }), [report, periodTitle, withName, user.display_name]);
  const description = shareStrings(content).join(". ");

  useEffect(() => {
    const el = canvas.current;
    if (!el) return;
    const styles = getComputedStyle(document.documentElement);
    const accent = styles.getPropertyValue("--brand").trim() || "#ff7a45";
    const fontFamily = getComputedStyle(document.body).fontFamily;
    void drawShare(el, content, format, { accent, fontFamily });
  }, [content, format]);

  const download = async () => {
    const el = canvas.current;
    if (!el) return;
    const blob = await canvasToBlob(el);
    if (!blob) {
      toast.error("Couldn’t create the image.");
      return;
    }
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = shareFileName(report.period.key, format);
    document.body.append(a);
    a.click();
    a.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 2000);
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
          <Button onClick={() => void download()} data-testid="rewind-share-download">
            <Download aria-hidden /> Download PNG
          </Button>
        </div>
      </div>
    </section>
  );
}

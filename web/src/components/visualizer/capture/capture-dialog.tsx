"use client";

/**
 * Sonara Visualizer (Phase 44): "Save a picture or clip" (§59.43). A picture at the size of this screen, a wallpaper, or
 * one's own up to 8K, transparent if wanted; a short clip in a format this browser really records. Never with sound and
 * never touching playback. The song's name, cover, lyrics and video are in it only when ticked (the cover, lyrics and video
 * are off at first, with one sentence about whose they are). Saved as a file on this device.
 *
 * `openVizCapture(getter)` (`lib/viz-app/capture/open.ts`) opens it through `<VizCaptureHost />`; pages that keep their
 * own stage (the timeline editor's preview) render `<CaptureDialog>` themselves.
 */
import { Camera, Clapperboard, Download, Loader2, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Progress } from "@/components/ui/progress";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { saveBlob } from "@/lib/insights/w5/save-file";
import {
  captureFileName,
  CLIP_LENGTHS,
  CLIP_QUALITIES,
  CLIP_RATES,
  CLIP_SIZES,
  clipBytes,
  type ClipQuality,
  clipFormats,
  clipMemoryLimit,
  type Includes,
  isChromium,
  MAX_CLIP_SIDE,
  MAX_PICTURE,
  megabytes,
  ownSize,
  PICTURE_SIZES,
  screenSize,
  type SizeChoice,
  sizeText,
} from "@/lib/viz-app/capture/formats";
import { type CaptureSourceGetter, closeVizCapture, useVizCapture } from "@/lib/viz-app/capture/open";
import { type CaptureSource, capturePicture, recordClip, whatIsIn } from "@/lib/viz-app/capture/record";

type Part = "picture" | "clip";

const lookOften = (notify: () => void) => {
  const timer = setInterval(notify, 500);
  return () => clearInterval(timer);
};
type Work = { kind: "idle" } | { kind: "working"; part: Part; seconds: number; bytes: number; slow: boolean } | { kind: "error"; message: string };

const OWN = "own";

function useBrowser() {
  return useMemo(() => {
    if (typeof window === "undefined") return { screen: null, formats: [], memory: clipMemoryLimit(null) };
    const nav = navigator as Navigator & { deviceMemory?: number; userAgentData?: { brands?: { brand: string }[] } };
    return {
      screen: screenSize(window.screen, window.devicePixelRatio),
      formats: clipFormats(typeof MediaRecorder === "undefined" ? null : MediaRecorder, isChromium(nav)),
      memory: clipMemoryLimit(nav.deviceMemory),
    };
  }, []);
}

function SizePicker({ sizes, value, onChange, own, onOwn, most, label }: { sizes: readonly SizeChoice[]; value: string; onChange(id: string): void; own: { width: number; height: number }; onOwn(size: { width: number; height: number }): void; most: number; label: string }) {
  const check = value === OWN ? ownSize(own.width, own.height, most) : null;
  return (
    <div className="grid gap-3">
      <FormField label={label}>
        {(control) => (
          <SelectField
            {...control}
            value={value}
            onValueChange={onChange}
            options={[...sizes.map((s) => ({ value: s.id, label: `${s.label} (${sizeText(s)})` })), { value: OWN, label: "Your own size" }]}
            data-testid="viz-capture-size"
          />
        )}
      </FormField>
      {value === OWN && (
        <div className="grid grid-cols-2 gap-3">
          <FormField label="Width" hint="Pixels" error={check && "error" in check ? check.error : null}>
            {(control) => <Input {...control} inputMode="numeric" value={own.width || ""} onChange={(e) => onOwn({ ...own, width: Number(e.target.value.replace(/\D/g, "")) })} />}
          </FormField>
          <FormField label="Height" hint="Pixels">
            {(control) => <Input {...control} inputMode="numeric" value={own.height || ""} onChange={(e) => onOwn({ ...own, height: Number(e.target.value.replace(/\D/g, "")) })} />}
          </FormField>
        </div>
      )}
    </div>
  );
}

function Tick({ checked, onChange, label, disabled, hint }: { checked: boolean; onChange(on: boolean): void; label: string; disabled?: boolean; hint?: string }) {
  return (
    <label className="flex items-start gap-2 text-sm has-disabled:opacity-60">
      <Checkbox checked={checked} disabled={disabled} onCheckedChange={(v) => onChange(v === true)} className="mt-0.5" />
      <span className="grid gap-0.5">
        <span>{label}</span>
        {hint && <span className="text-xs text-muted-foreground">{hint}</span>}
      </span>
    </label>
  );
}

/** The ticks for what isn't the picture's own. Only what the picture really has gets one. */
function IncludePicker({ has, includes, onChange }: { has: Includes; includes: Includes; onChange(next: Includes): void }) {
  const any = has.cover || has.lyrics || has.video;
  return (
    <fieldset className="grid gap-2">
      <legend className="mb-1 text-sm font-medium">In the picture</legend>
      {has.trackInfo && <Tick checked={includes.trackInfo} onChange={(trackInfo) => onChange({ ...includes, trackInfo })} label="The song’s name" />}
      {has.cover && <Tick checked={includes.cover} onChange={(cover) => onChange({ ...includes, cover })} label="The cover" />}
      {has.lyrics && <Tick checked={includes.lyrics} onChange={(lyrics) => onChange({ ...includes, lyrics })} label="Lyrics" />}
      {has.video && <Tick checked={includes.video} onChange={(video) => onChange({ ...includes, video })} label="The video" />}
      {any ? (
        <p className="text-xs text-muted-foreground text-pretty">Covers, lyrics and videos belong to the people who made them: include them only in what you keep for yourself or may share.</p>
      ) : (
        !has.trackInfo && <p className="text-xs text-muted-foreground">Only the picture itself: there’s no cover, lyrics or video in it.</p>
      )}
    </fieldset>
  );
}

export function CaptureDialog({ open, onOpenChange, source, start = "picture" }: { open: boolean; onOpenChange(open: boolean): void; source: CaptureSourceGetter; start?: Part }) {
  const browser = useBrowser();
  const [part, setPart] = useState<Part>(start);
  const [work, setWork] = useState<Work>({ kind: "idle" });
  const abort = useRef<AbortController | null>(null);
  // What is on screen when the dialog opens: for what to offer (the moment itself is taken when saving).
  const [now, setNow] = useState<CaptureSource | null>(null);
  const [lastOpen, setLastOpen] = useState(false);
  if (open !== lastOpen) {
    setLastOpen(open);
    if (open) {
      setNow(source());
      setPart(start);
      setWork({ kind: "idle" });
    }
  }
  const has = useMemo<Includes>(() => (now ? whatIsIn(now) : { trackInfo: false, cover: false, lyrics: false, video: false }), [now]);
  const [includes, setIncludes] = useState<Includes>({ trackInfo: true, cover: false, lyrics: false, video: false });

  // Picture
  const pictureSizes = useMemo(() => (browser.screen ? [browser.screen, ...PICTURE_SIZES] : PICTURE_SIZES), [browser.screen]);
  const [pictureSize, setPictureSize] = useState(pictureSizes[0].id);
  const [pictureOwn, setPictureOwn] = useState({ width: 3000, height: 2000 });
  const [transparent, setTransparent] = useState(false);

  // Clip
  const [clipSize, setClipSize] = useState("1080p");
  const [clipOwn, setClipOwn] = useState({ width: 1600, height: 900 });
  const [seconds, setSeconds] = useState<number>(10);
  const [fps, setFps] = useState<number>(30);
  const [clipQuality, setClipQuality] = useState<ClipQuality>("standard");
  const [formatId, setFormatId] = useState(browser.formats[0]?.id ?? "");
  const [clipTransparent, setClipTransparent] = useState(false);
  const format = browser.formats.find((f) => f.id === formatId) ?? browser.formats[0] ?? null;
  const anyAlpha = browser.formats.some((f) => f.transparent);

  useEffect(() => () => abort.current?.abort(), []);

  const size = (() => {
    if (part === "picture") return pictureSize === OWN ? ownSize(pictureOwn.width, pictureOwn.height, MAX_PICTURE) : (pictureSizes.find((s) => s.id === pictureSize) ?? null);
    // Video encoders want even sizes.
    return clipSize === OWN ? ownSize(clipOwn.width - (clipOwn.width % 2), clipOwn.height - (clipOwn.height % 2), MAX_CLIP_SIDE) : (CLIP_SIZES.find((s) => s.id === clipSize) ?? null);
  })();
  const sizeOk = size && !("error" in size) ? size : null;
  const bytes = sizeOk && part === "clip" ? clipBytes(sizeOk.width, sizeOk.height, fps, seconds, clipQuality) : 0;
  const tooBig = part === "clip" && bytes > browser.memory;
  const drawing = now?.stage?.stats();
  const slowNow = part === "clip" && drawing && drawing.fps > 0 && drawing.fps < fps * 0.8;
  // A paused song's picture rests: its clip would be one still picture.
  const playing = useSyncExternalStore(lookOften, () => now?.hub.playing ?? true, () => true);
  const busy = work.kind === "working";

  const close = (next: boolean) => {
    if (!next && busy) abort.current?.abort();
    onOpenChange(next);
  };

  const run = async () => {
    const current = source();
    if (!current || !current.preset) {
      setWork({ kind: "error", message: "There is no picture to save: the visualizer isn’t showing anything right now." });
      return;
    }
    if (!sizeOk) return;
    const controller = new AbortController();
    abort.current = controller;
    setWork({ kind: "working", part, seconds: 0, bytes: 0, slow: false });
    try {
      if (part === "picture") {
        const blob = await capturePicture(current, { ...sizeOk, transparent, includes, signal: controller.signal });
        saveBlob(blob, captureFileName(current.title, "png"));
        toast.success("Picture saved", { description: `${sizeText(sizeOk)}, in your downloads.` });
      } else {
        if (!format) throw new Error("This browser can’t record clips.");
        const clip = await recordClip(current, {
          ...sizeOk,
          fps,
          quality: clipQuality,
          seconds,
          format,
          transparent: clipTransparent && format.transparent,
          includes,
          memoryLimit: browser.memory,
          signal: controller.signal,
          onProgress: (p) => setWork({ kind: "working", part: "clip", ...p }),
        });
        saveBlob(clip.blob, captureFileName(current.title, clip.extension));
        const notes = [
          clip.changed ? `The browser recorded it as ${clip.extension.toUpperCase()}.` : null,
          clipTransparent && format.transparent && !clip.transparent ? "The browser didn’t keep the transparent background." : null,
          clip.slow ? "This device drew fewer frames than asked, so the clip skips some." : null,
        ].filter(Boolean);
        toast.success("Clip saved", { description: [`${seconds} seconds without sound, in your downloads.`, ...notes].join(" ") });
      }
      setWork({ kind: "idle" });
      onOpenChange(false);
    } catch (error) {
      if (controller.signal.aborted) {
        setWork({ kind: "idle" });
        return;
      }
      setWork({ kind: "error", message: error instanceof Error && error.message ? error.message : "It couldn’t be saved." });
    } finally {
      if (abort.current === controller) abort.current = null;
    }
  };

  return (
    <Dialog open={open} onOpenChange={close}>
      <DialogContent className="sm:max-w-lg" data-testid="viz-capture">
        <DialogHeader>
          <DialogTitle>Save a picture or clip</DialogTitle>
          <DialogDescription>Saved as a file on this device. Never with sound; the music plays on as it is.</DialogDescription>
        </DialogHeader>
        {!now?.preset ? (
          <p role="status" className="text-sm text-muted-foreground">
            There is no picture to save: the visualizer isn’t showing anything right now.
          </p>
        ) : now.lite ? (
          <p role="status" className="text-sm text-muted-foreground" data-testid="viz-capture-lite">
            The lightweight picture is showing, and it can’t be saved as a picture or clip. {now.lite}
          </p>
        ) : (
          <Tabs value={part} onValueChange={(v) => !busy && setPart(v as Part)}>
            <TabsList className="w-full">
              <TabsTrigger value="picture" disabled={busy}>
                <Camera aria-hidden /> Picture
              </TabsTrigger>
              <TabsTrigger value="clip" disabled={busy || browser.formats.length === 0} data-testid="viz-capture-clip-tab">
                <Clapperboard aria-hidden /> Clip
              </TabsTrigger>
            </TabsList>
            <TabsContent value="picture" className="grid gap-4 pt-2">
              <SizePicker label="Size" sizes={pictureSizes} value={pictureSize} onChange={setPictureSize} own={pictureOwn} onOwn={setPictureOwn} most={MAX_PICTURE} />
              <Tick checked={transparent} onChange={setTransparent} label="Transparent background" hint="Without the background, for stickers and layouts." />
              <IncludePicker has={has} includes={includes} onChange={setIncludes} />
            </TabsContent>
            <TabsContent value="clip" className="grid gap-4 pt-2">
              {browser.formats.length === 0 ? (
                <p className="text-sm text-muted-foreground">This browser can’t record clips.</p>
              ) : (
                <>
                  <SizePicker label="Size" sizes={CLIP_SIZES} value={clipSize} onChange={setClipSize} own={clipOwn} onOwn={setClipOwn} most={MAX_CLIP_SIDE} />
                  <div className="grid grid-cols-2 gap-3">
                    <FormField label="Length">
                      {(control) => <SelectField {...control} value={String(seconds)} onValueChange={(v) => setSeconds(Number(v))} options={CLIP_LENGTHS.map((s) => ({ value: String(s), label: `${s} seconds` }))} />}
                    </FormField>
                    <FormField label="Frames a second">
                      {(control) => <SelectField {...control} value={String(fps)} onValueChange={(v) => setFps(Number(v))} options={CLIP_RATES.map((r) => ({ value: String(r), label: String(r) }))} />}
                    </FormField>
                  </div>
                  <div className="grid grid-cols-2 gap-3">
                    <FormField label="Format" hint="Only formats this browser really records.">
                      {(control) => <SelectField {...control} value={format?.id ?? ""} onValueChange={setFormatId} options={browser.formats.map((f) => ({ value: f.id, label: f.label }))} />}
                    </FormField>
                    <FormField label="Quality" hint="Higher keeps more detail and makes a larger file.">
                      {(control) => <SelectField {...control} value={clipQuality} onValueChange={(v) => setClipQuality(v as ClipQuality)} options={CLIP_QUALITIES.map((q) => ({ value: q.id, label: q.label }))} />}
                    </FormField>
                  </div>
                  {anyAlpha && (
                    <Tick
                      checked={clipTransparent && Boolean(format?.transparent)}
                      disabled={!format?.transparent}
                      onChange={setClipTransparent}
                      label="Transparent background"
                      hint={format?.transparent ? "Kept in WebM by this browser." : "Only WebM keeps a transparent background here."}
                    />
                  )}
                  <IncludePicker has={has} includes={includes} onChange={setIncludes} />
                  {tooBig ? (
                    <p className="text-sm text-destructive" role="alert">
                      About {megabytes(bytes)}: more than this device should hold while recording. Make it shorter, smaller or with fewer frames.
                    </p>
                  ) : (
                    <p className="text-xs text-muted-foreground">About {megabytes(bytes)}. Keep this tab open while it records.</p>
                  )}
                  {!playing && <p className="text-sm text-muted-foreground" data-testid="viz-capture-paused">The song is paused, so the clip would be one still picture. Play it to record the picture moving.</p>}
                  {slowNow && <p className="text-sm text-muted-foreground">This device draws about {Math.round(drawing?.fps ?? 0)} frames a second now, so the clip will skip frames. Fewer frames a second or a smaller size helps.</p>}
                </>
              )}
            </TabsContent>
          </Tabs>
        )}
        {work.kind === "working" && work.part === "clip" && (
          <div className="grid gap-1.5" role="status" aria-live="polite">
            <Progress value={(work.seconds / seconds) * 100} aria-label="Recording" />
            <p className="text-xs text-muted-foreground tabular-nums">
              Recording: {Math.floor(work.seconds)} of {seconds} seconds{work.bytes === 0 ? "" : work.bytes < 1024 * 1024 ? ", under 1 MB" : `, ${megabytes(work.bytes)}`}
              {work.slow ? ". This device draws fewer frames than asked: the clip skips some." : ""}
            </p>
          </div>
        )}
        {work.kind === "working" && work.part === "picture" && (
          <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
            <Loader2 aria-hidden className="size-4 animate-spin motion-reduce:animate-none" /> Drawing the picture…
          </p>
        )}
        {work.kind === "error" && (
          <p role="alert" className="text-sm text-destructive" data-testid="viz-capture-error">
            {work.message}
          </p>
        )}
        <DialogFooter>
          {busy ? (
            <Button variant="outline" onClick={() => abort.current?.abort()} data-testid="viz-capture-cancel">
              <X aria-hidden /> Cancel
            </Button>
          ) : (
            <Button variant="outline" onClick={() => close(false)}>
              Close
            </Button>
          )}
          {now?.preset && !now.lite && (
            <Button onClick={() => void run()} disabled={busy || !sizeOk || (part === "clip" && (!format || tooBig))} data-testid="viz-capture-save">
              {busy ? <Loader2 aria-hidden className="animate-spin motion-reduce:animate-none" /> : <Download aria-hidden />}
              {part === "picture" ? "Save picture" : busy ? "Recording…" : "Record clip"}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** Mount once where a picture is shown (the player's view); `openVizCapture` opens it. */
export function VizCaptureHost() {
  const { source, start } = useVizCapture();
  return <CaptureDialog open={source !== null} onOpenChange={(open) => !open && closeVizCapture()} source={source ?? (() => null)} start={start} />;
}

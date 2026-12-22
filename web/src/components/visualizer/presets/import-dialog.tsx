"use client";

/**
 * Sonara Visualizer (Phase 44), U2: bringing presets in. Files (several at once, chosen or dropped) or pasted text: Sonara's
 * own presets, collections and registry packages, and what this build or a module reads of other programs (MilkDrop,
 * Butterchurn, Shadertoy, ISF …). Each is read and checked before anything is kept, with what works, what doesn't, how it
 * flashes, its license; the person names it and saves. Still pictures are made on this device.
 */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, FileUp, Loader2, X } from "lucide-react";
import Link from "next/link";
import { useEffect, useId, useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { ToneBadge } from "@/components/ui/tone-badge";
import { useDemoRestriction } from "@/lib/auth/use-demo";
import { cn } from "@/lib/utils";
import { acceptedEndings, foreignFormats, formatLabel } from "@/lib/viz-app/center/formats";
import { presetMarks } from "@/lib/viz-app/center/gallery";
import { compatibilityWords, fileText, type ImportItem, importNotes, newItem, readSource, saveItem, sourceWords } from "@/lib/viz-app/center/importing";
import { previews } from "@/lib/viz-app/center/preview";
import { vizKeys } from "@/lib/viz-app/keys";
import { importAccept, vizModuleKeys, vizModulesApi } from "@/lib/viz-app/modules";

/** At most this many files at once. */
const MAX_FILES = 50;

function useFormats() {
  const own = useQuery({ queryKey: ["visualizer", "import-formats"], queryFn: foreignFormats, staleTime: Infinity });
  const modules = useQuery({ queryKey: vizModuleKeys.all, queryFn: vizModulesApi.list, staleTime: 60_000, retry: false });
  const importers = modules.data?.importers ?? [];
  const formats = own.data ?? [];
  return { formats, importers, accept: importAccept(acceptedEndings(formats), importers), ready: own.isFetched };
}

export function ImportDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      {open && (
        <DialogContent className="max-h-[calc(100dvh-2rem)] overflow-y-auto sm:max-w-2xl" data-testid="viz-import">
          <ImportBody onDone={() => onOpenChange(false)} />
        </DialogContent>
      )}
    </Dialog>
  );
}

function ImportBody({ onDone }: { onDone: () => void }) {
  const queryClient = useQueryClient();
  const id = useId();
  const { formats, importers, accept } = useFormats();
  const uploadsBlocked = useDemoRestriction("uploads");
  const [items, setItems] = useState<ImportItem[]>([]);
  const [pasted, setPasted] = useState("");
  const [dragging, setDragging] = useState(false);
  const [saving, setSaving] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const live = useRef(true);
  useEffect(() => {
    live.current = true; // again after a remount (development's double start)
    return () => {
      live.current = false;
    };
  }, []);

  const put = (next: ImportItem) => live.current && setItems((all) => all.map((i) => (i.key === next.key ? next : i)));
  const read = async (sources: { fileName: string | null; text: Promise<{ text: string } | { error: string }> }[]) => {
    const started = sources.slice(0, MAX_FILES).map((s) => ({ ...s, item: newItem(s.fileName) }));
    setItems((all) => [...all, ...started.map((s) => s.item)]);
    if (sources.length > MAX_FILES) toast.error(`Only the first ${MAX_FILES} files are read at once.`);
    // One after the other: each may load a reader and asks the server.
    for (const source of started) {
      const text = await source.text;
      if ("error" in text) {
        put({ ...source.item, phase: "error", error: text.error });
        continue;
      }
      put(await readSource(source.item, { text: text.text, fileName: source.fileName }, importers));
    }
  };
  const readFiles = (files: FileList | File[] | null) => {
    const list = Array.from(files ?? []);
    if (list.length) void read(list.map((file) => ({ fileName: file.name, text: fileText(file) })));
  };
  const readPasted = () => {
    if (!pasted.trim()) return;
    void read([{ fileName: null, text: Promise.resolve({ text: pasted }) }]);
    setPasted("");
  };
  const change = (key: string, changes: Partial<ImportItem>) => setItems((all) => all.map((i) => (i.key === key ? { ...i, ...changes } : i)));

  const ready = items.filter((i) => i.phase === "ready" || i.phase === "failed");
  const reading = items.some((i) => i.phase === "reading");
  const saveAll = async () => {
    setSaving(true);
    let added = 0;
    for (const item of ready) {
      if (!live.current) break;
      put({ ...item, phase: "saving", error: null });
      const done = await saveItem(item, (doc) => previews.still(doc));
      if (done.phase === "saved") added++;
      put(done);
    }
    await queryClient.invalidateQueries({ queryKey: vizKeys.all });
    if (live.current) setSaving(false);
    if (added) toast.success(added === 1 ? "Added it." : `Added ${added}.`);
  };

  const known = ["Sonara presets, collections and packages", ...formats.map((f) => formatLabel(f).replace(/ (preset|shader)$/, "")), ...importers.map((i) => i.label)];
  const nothingYet = items.length === 0;
  const allSaved = items.length > 0 && items.every((i) => i.phase === "saved" || i.phase === "error");
  return (
    <>
      <DialogHeader className="pr-8">
        <DialogTitle className="text-lg">Import presets</DialogTitle>
        <DialogDescription>Sonara reads {known.length > 1 ? `${known.slice(0, -1).join(", ")} and ${known.at(-1)}` : known[0]}. You see what works before anything is kept.</DialogDescription>
      </DialogHeader>

      <div
        className={cn("grid place-items-center gap-2 rounded-lg border border-dashed p-5 text-center transition-colors", dragging && "border-brand bg-brand/5")}
        onDragOver={(e) => {
          if (!e.dataTransfer.types.includes("Files")) return;
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragging(false);
          readFiles(e.dataTransfer.files);
        }}
        data-testid="viz-import-drop"
      >
        <FileUp aria-hidden className="size-6 text-muted-foreground" />
        <p className="text-sm text-muted-foreground">Drop files here, or</p>
        <Button variant="outline" onClick={() => input.current?.click()}>
          Choose files
        </Button>
        <input
          ref={input}
          type="file"
          multiple
          accept={accept}
          className="sr-only"
          tabIndex={-1}
          aria-hidden
          onChange={(e) => {
            readFiles(e.target.files);
            e.target.value = "";
          }}
          data-testid="viz-import-file"
        />
      </div>

      <div className="grid gap-1.5">
        <label htmlFor={`${id}-paste`} className="text-sm font-medium">
          Or paste one
        </label>
        <Textarea
          id={`${id}-paste`}
          value={pasted}
          onChange={(e) => setPasted(e.target.value)}
          rows={nothingYet ? 4 : 2}
          className="max-h-40 font-mono text-xs"
          placeholder="The text of a preset file"
          spellCheck={false}
          data-testid="viz-import-paste"
        />
        <Button variant="outline" size="sm" className="justify-self-end" onClick={readPasted} disabled={!pasted.trim()}>
          Read it
        </Button>
      </div>

      {items.length > 0 && (
        <ul className="grid gap-3" aria-label="To import" data-testid="viz-import-items">
          {items.map((item) => (
            <ImportRow key={item.key} item={item} onChange={(c) => change(item.key, c)} onRemove={() => setItems((all) => all.filter((i) => i.key !== item.key))} uploadsBlocked={Boolean(uploadsBlocked)} onOpen={onDone} />
          ))}
        </ul>
      )}

      <DialogFooter>
        <Button variant="outline" onClick={onDone}>
          {allSaved ? "Done" : "Cancel"}
        </Button>
        {!allSaved && (
          <Button onClick={() => void saveAll()} disabled={!ready.length || reading || saving} data-testid="viz-import-save">
            {saving && <Loader2 aria-hidden className="animate-spin" />}
            {ready.length > 1 ? `Add ${ready.length}` : "Add it"}
          </Button>
        )}
      </DialogFooter>
    </>
  );
}

function ImportRow({ item, onChange, onRemove, uploadsBlocked, onOpen }: { item: ImportItem; onChange: (c: Partial<ImportItem>) => void; onRemove: () => void; uploadsBlocked: boolean; onOpen: () => void }) {
  const id = useId();
  const title = item.name || item.fileName || "Pasted text";
  if (item.phase === "reading") {
    return (
      <li className="flex items-center gap-2 rounded-lg border p-3 text-sm" aria-busy>
        <Loader2 aria-hidden className="size-4 animate-spin text-muted-foreground motion-reduce:animate-none" />
        Reading {item.fileName ?? "the text"}…
      </li>
    );
  }
  if (item.phase === "error") {
    return (
      <li className="flex items-start justify-between gap-3 rounded-lg border border-destructive/40 p-3 text-sm" data-testid="viz-import-error">
        <div className="grid min-w-0 gap-0.5">
          <span className="truncate font-medium">{item.fileName ?? "The pasted text"}</span>
          <span className="text-muted-foreground">{item.error}</span>
        </div>
        <Button variant="ghost" size="icon-sm" onClick={onRemove} aria-label={`Leave out ${item.fileName ?? "the pasted text"}`}>
          <X aria-hidden />
        </Button>
      </li>
    );
  }
  const reading = item.reading!;
  const fits = compatibilityWords(reading);
  const notes = importNotes(item);
  const marks = item.check ? presetMarks(item.check) : item.pkg?.facts?.flashing && item.pkg.facts.motion ? presetMarks({ flashing: item.pkg.facts.flashing, motion: item.pkg.facts.motion, requirements: item.pkg.facts.requirements ?? {} }) : [];
  const done = item.phase === "saved";
  const busy = item.phase === "saving";
  const code = Boolean(item.check?.requirements.code);
  const kindWords = reading.kind === "collection" ? "Collection" : reading.kind === "package" ? (item.pkg?.kind === "visualizer_collection" ? "Collection from the registry" : "Preset from the registry") : sourceWords(item);
  return (
    <li className={cn("grid gap-3 rounded-lg border p-3 text-sm", done && "border-success/40")} data-testid="viz-import-item">
      <div className="flex items-start justify-between gap-3">
        <div className="grid min-w-0 gap-1">
          <span className="truncate font-medium">{title}</span>
          <span className="text-xs text-muted-foreground">
            {kindWords}
            {item.fileName ? ` · ${item.fileName}` : ""}
            {item.pkg?.installed_version ? ` · you have version ${item.pkg.installed_version}, this is ${item.pkg.version}` : item.pkg?.version ? ` · version ${item.pkg.version}` : ""}
          </span>
        </div>
        {done ? (
          <Button variant="outline" size="sm" asChild>
            <Link href={item.saved!.href} onClick={onOpen}>
              <Check aria-hidden />
              {item.saved!.label}
            </Link>
          </Button>
        ) : (
          <Button variant="ghost" size="icon-sm" onClick={onRemove} disabled={busy} aria-label={`Leave out ${title}`}>
            <X aria-hidden />
          </Button>
        )}
      </div>
      {(fits || marks.length > 0) && (
        <ul className="flex flex-wrap gap-1" aria-label="What it is">
          {fits && (
            <li>
              <ToneBadge tone={fits.tone}>{fits.label}</ToneBadge>
            </li>
          )}
          {marks.map((m) => (
            <li key={m.key}>
              <ToneBadge tone={m.tone} className="font-normal">
                {m.label}
              </ToneBadge>
            </li>
          ))}
        </ul>
      )}
      {notes.length > 0 && (
        <ul className="grid list-disc gap-0.5 pl-5 text-xs text-muted-foreground" aria-label="What to know">
          {notes.slice(0, 8).map((note) => (
            <li key={note}>{note}</li>
          ))}
          {notes.length > 8 && <li>And {notes.length - 8} more.</li>}
        </ul>
      )}
      {!done && (
        <>
          <div className="grid gap-3 sm:grid-cols-3">
            <div className="grid gap-1">
              <label htmlFor={`${id}-name`} className="text-xs font-medium">
                Name
              </label>
              <Input id={`${id}-name`} value={item.name} onChange={(e) => onChange({ name: e.target.value.slice(0, 100) })} disabled={busy} />
            </div>
            {reading.kind === "preset" && (
              <>
                <div className="grid gap-1">
                  <label htmlFor={`${id}-author`} className="text-xs font-medium">
                    By
                  </label>
                  <Input id={`${id}-author`} value={item.author} onChange={(e) => onChange({ author: e.target.value.slice(0, 100) })} disabled={busy} placeholder="Not given" />
                </div>
                <div className="grid gap-1">
                  <label htmlFor={`${id}-license`} className="text-xs font-medium">
                    License
                  </label>
                  <Input id={`${id}-license`} value={item.license} onChange={(e) => onChange({ license: e.target.value.slice(0, 60) })} disabled={busy} placeholder="Not given" aria-describedby={`${id}-license-help`} />
                </div>
              </>
            )}
          </div>
          <p id={`${id}-license-help`} className="text-xs text-muted-foreground">
            {item.license.trim()
              ? "Keep the license its maker gave it. Sharing it here or passing it on follows that license."
              : "No license given: it stays yours to use. Ask its maker before you share it or pass it on."}
          </p>
          {reading.kind === "preset" && (
            <label className={cn("flex items-start gap-2 text-sm", uploadsBlocked && "opacity-60")}>
              <Checkbox checked={item.still && !uploadsBlocked} disabled={busy || uploadsBlocked} onCheckedChange={(on) => onChange({ still: on === true })} className="mt-0.5" />
              <span className="grid gap-0.5">
                <span>Make a still picture on this device</span>
                <span className="text-xs text-muted-foreground">
                  {uploadsBlocked
                    ? "Not in the demo: it shows a plain tile."
                    : code
                      ? "It runs the shader code from the file once, off screen, for the picture. Without it, it shows a plain tile."
                      : "It plays for a moment off screen, with sample music, for the picture."}
                </span>
              </span>
            </label>
          )}
        </>
      )}
      {item.phase === "failed" && item.error && (
        <p className="text-destructive" role="alert">
          {item.error}
        </p>
      )}
    </li>
  );
}

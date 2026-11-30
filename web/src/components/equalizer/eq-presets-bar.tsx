"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ClipboardCopy, Download, Ellipsis, FileUp, PencilLine, Save, Trash2 } from "lucide-react";
import { useId, useState, type ChangeEvent, type FormEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectGroup, SelectItem, SelectLabel, SelectSeparator, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { eqApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { EqChain, EqPreset } from "@/lib/api/types";
import { formatDb, parseEqImport, toApoText, toEqFile, type EqImport } from "@/lib/player/eq";
import { EQ_PRESETS, SAVED_PRESET } from "@/lib/player/sound";
import { useEqPresets } from "./use-equalizer";

const savedKey = (preset: Pick<EqPreset, "id">) => `${SAVED_PRESET}${preset.id}`;

function fieldError(error: unknown, field: string): string | null {
  return isApiError(error) ? (error.fields[field]?.[0] ?? null) : null;
}

/** Picks a preset (built-in or the listener's), saves the current curve as one, and imports or exports curves. */
export function EqPresetsBar({
  chain,
  presetKey,
  onApply,
  onImport,
  disabled,
  label,
}: {
  chain: EqChain;
  /** The preset the curve is now (a built-in key, `saved:<id>` or "custom"). */
  presetKey: string;
  onApply: (key: string) => void;
  onImport: (imported: EqImport) => void;
  disabled?: boolean;
  /** "Default EQ", "Night Drive": names the select and downloaded files. */
  label: string;
}) {
  const { presets } = useEqPresets();
  const queryClient = useQueryClient();
  const selectId = useId();
  const [dialog, setDialog] = useState<"save" | "rename" | "delete" | "import" | null>(null);
  const current = presets.find((p) => savedKey(p) === presetKey) ?? null;
  const refresh = () => queryClient.invalidateQueries({ queryKey: queryKeys.eqPresets });

  const remove = useMutation({
    mutationFn: (id: string) => eqApi.removePreset(id),
    onSuccess: () => {
      void refresh();
      toast.success("Preset deleted");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t delete the preset.")),
  });

  const download = () => {
    const name = current?.name ?? (presetKey in EQ_PRESETS ? EQ_PRESETS[presetKey].label : label);
    const blob = new Blob([toEqFile(chain, name)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `sonara-eq-${name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "curve"}.json`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  };
  const copyApo = async () => {
    try {
      await navigator.clipboard.writeText(toApoText(chain));
      toast.success("Copied as Equalizer APO text");
    } catch {
      toast.error("Your browser didn’t allow copying. Download the file instead.");
    }
  };

  return (
    <div className="flex min-w-0 flex-wrap items-end gap-2">
      <div className="grid min-w-0 flex-1 basis-48 gap-1">
        <Label htmlFor={selectId} className="text-xs text-muted-foreground">
          Preset
        </Label>
        <Select value={presetKey} onValueChange={onApply} disabled={disabled}>
          <SelectTrigger id={selectId} className="w-full min-w-0" data-testid="eq-preset">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectGroup>
              <SelectLabel>Built in</SelectLabel>
              {Object.entries(EQ_PRESETS).map(([key, p]) => (
                <SelectItem key={key} value={key}>
                  {p.label}
                </SelectItem>
              ))}
            </SelectGroup>
            {presets.length > 0 && (
              <>
                <SelectSeparator />
                <SelectGroup>
                  <SelectLabel>Your presets</SelectLabel>
                  {presets.map((p) => (
                    <SelectItem key={p.id} value={savedKey(p)}>
                      {p.name}
                    </SelectItem>
                  ))}
                </SelectGroup>
              </>
            )}
            {presetKey === "custom" && (
              <>
                <SelectSeparator />
                <SelectItem value="custom" disabled>
                  Custom
                </SelectItem>
              </>
            )}
          </SelectContent>
        </Select>
      </div>
      <Button type="button" variant="outline" onClick={() => setDialog("save")} disabled={disabled}>
        <Save aria-hidden /> Save as preset…
      </Button>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button type="button" variant="outline" size="icon" aria-label="More preset actions" disabled={disabled}>
            <Ellipsis aria-hidden />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">
          <DropdownMenuItem onSelect={() => setDialog("import")}>
            <FileUp aria-hidden /> Import…
          </DropdownMenuItem>
          <DropdownMenuItem onSelect={download}>
            <Download aria-hidden /> Download as a file
          </DropdownMenuItem>
          <DropdownMenuItem onSelect={() => void copyApo()}>
            <ClipboardCopy aria-hidden /> Copy as Equalizer APO text
          </DropdownMenuItem>
          {current && (
            <>
              <DropdownMenuSeparator />
              <DropdownMenuItem onSelect={() => setDialog("rename")}>
                <PencilLine aria-hidden /> Rename “{current.name}”…
              </DropdownMenuItem>
              <DropdownMenuItem variant="destructive" onSelect={() => setDialog("delete")}>
                <Trash2 aria-hidden /> Delete “{current.name}”…
              </DropdownMenuItem>
            </>
          )}
        </DropdownMenuContent>
      </DropdownMenu>

      {dialog === "save" && <SavePresetDialog chain={chain} presets={presets} initialName={current?.name ?? ""} onClose={() => setDialog(null)} onSaved={(p) => onApply(savedKey(p))} />}
      {dialog === "rename" && current && <RenamePresetDialog preset={current} onClose={() => setDialog(null)} />}
      {dialog === "import" && <ImportEqDialog onClose={() => setDialog(null)} onImport={onImport} />}
      <ConfirmDialog
        open={dialog === "delete" && current !== null}
        onOpenChange={(open) => !open && setDialog(null)}
        title={`Delete “${current?.name ?? ""}”?`}
        description="The preset is removed from your presets. The equalizer keeps its current curve."
        confirmLabel="Delete"
        destructive
        onConfirm={() => (current ? remove.mutateAsync(current.id) : undefined)}
      />
    </div>
  );
}

function SavePresetDialog({ chain, presets, initialName, onClose, onSaved }: { chain: EqChain; presets: EqPreset[]; initialName: string; onClose: () => void; onSaved: (preset: EqPreset) => void }) {
  const queryClient = useQueryClient();
  const nameId = useId();
  const [name, setName] = useState(initialName);
  const same = presets.find((p) => p.name.toLowerCase() === name.trim().replace(/\s+/g, " ").toLowerCase()) ?? null;
  const save = useMutation({
    mutationFn: () => (same ? eqApi.updatePreset(same.id, { bands: chain.bands, preamp_db: chain.preamp_db }) : eqApi.createPreset({ name, bands: chain.bands, preamp_db: chain.preamp_db })),
    onSuccess: (preset) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.eqPresets });
      queryClient.setQueryData<{ items: EqPreset[] }>(queryKeys.eqPresets, (old) => (old ? { items: [...old.items.filter((p) => p.id !== preset.id), preset] } : old));
      toast.success(same ? `“${preset.name}” updated` : `Saved as “${preset.name}”`);
      onSaved(preset);
      onClose();
    },
  });
  const error = save.error ? (fieldError(save.error, "name") ?? errorMessage(save.error, "Couldn’t save the preset.")) : null;
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (name.trim()) save.mutate();
  };
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent>
        <form onSubmit={submit} className="grid gap-4" noValidate>
          <DialogHeader>
            <DialogTitle>Save as preset</DialogTitle>
            <DialogDescription>Keeps this curve and its preamp under a name, for any song or as your default.</DialogDescription>
          </DialogHeader>
          <div className="grid gap-1.5">
            <Label htmlFor={nameId}>Name</Label>
            <Input id={nameId} value={name} maxLength={60} onChange={(e) => setName(e.target.value)} aria-invalid={error ? true : undefined} aria-describedby={error ? `${nameId}-error` : same ? `${nameId}-hint` : undefined} autoFocus />
            {error && (
              <p id={`${nameId}-error`} role="alert" className="text-[0.8rem] text-destructive">
                {error}
              </p>
            )}
            {!error && same && (
              <p id={`${nameId}-hint`} className="text-[0.8rem] text-muted-foreground">
                You have a preset with this name; saving replaces its curve.
              </p>
            )}
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose}>
              Cancel
            </Button>
            <Button type="submit" disabled={!name.trim() || save.isPending}>
              {save.isPending ? "Saving…" : same ? `Replace “${same.name}”` : "Save"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function RenamePresetDialog({ preset, onClose }: { preset: EqPreset; onClose: () => void }) {
  const queryClient = useQueryClient();
  const nameId = useId();
  const [name, setName] = useState(preset.name);
  const rename = useMutation({
    mutationFn: () => eqApi.updatePreset(preset.id, { name }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.eqPresets });
      toast.success("Preset renamed");
      onClose();
    },
  });
  const error = rename.error ? (fieldError(rename.error, "name") ?? errorMessage(rename.error, "Couldn’t rename the preset.")) : null;
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent>
        <form
          onSubmit={(event) => {
            event.preventDefault();
            if (name.trim() && name.trim() !== preset.name) rename.mutate();
          }}
          className="grid gap-4"
          noValidate
        >
          <DialogHeader>
            <DialogTitle>Rename preset</DialogTitle>
            <DialogDescription>“{preset.name}” keeps its curve.</DialogDescription>
          </DialogHeader>
          <div className="grid gap-1.5">
            <Label htmlFor={nameId}>Name</Label>
            <Input id={nameId} value={name} maxLength={60} onChange={(e) => setName(e.target.value)} aria-invalid={error ? true : undefined} aria-describedby={error ? `${nameId}-error` : undefined} autoFocus />
            {error && (
              <p id={`${nameId}-error`} role="alert" className="text-[0.8rem] text-destructive">
                {error}
              </p>
            )}
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose}>
              Cancel
            </Button>
            <Button type="submit" disabled={!name.trim() || name.trim() === preset.name || rename.isPending}>
              {rename.isPending ? "Renaming…" : "Rename"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

/** Paste or choose Equalizer APO / AutoEq "Parametric" text, or a file downloaded from Sonara. */
export function ImportEqDialog({ onClose, onImport }: { onClose: () => void; onImport: (imported: EqImport) => void }) {
  const queryClient = useQueryClient();
  const textId = useId();
  const nameId = useId();
  const fileId = useId();
  const [text, setText] = useState("");
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const result = text.trim() ? parseEqImport(text) : null;
  const usable = result !== null && (result.chain.bands.length > 0 || /preamp/i.test(text));

  const onFile = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;
    if (file.size > 256 * 1024) {
      toast.error("That file is too big to be an equalizer curve.");
      return;
    }
    const content = await file.text();
    setText(content);
    const parsed = parseEqImport(content);
    if (parsed.name && !name) setName(parsed.name);
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!result || !usable) return;
    setBusy(true);
    try {
      if (name.trim()) {
        await eqApi.createPreset({ name, bands: result.chain.bands, preamp_db: result.chain.preamp_db });
        void queryClient.invalidateQueries({ queryKey: queryKeys.eqPresets });
      }
      onImport(result);
      toast.success(`Imported ${result.chain.bands.length} ${result.chain.bands.length === 1 ? "band" : "bands"}${name.trim() ? ` and saved them as “${name.trim()}”` : ""}`);
      onClose();
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t save the imported curve as a preset."));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog open onOpenChange={(open) => !open && !busy && onClose()}>
      <DialogContent className="sm:max-w-lg">
        <form onSubmit={submit} className="grid min-w-0 gap-4" noValidate>
          <DialogHeader>
            <DialogTitle>Import an equalizer curve</DialogTitle>
            <DialogDescription>
              Paste Equalizer APO or AutoEq “Parametric” text (Preamp and Filter lines with PK, LSC, HSC, LP, HP and NO filters), or choose a file. Files downloaded from Sonara work too.
            </DialogDescription>
          </DialogHeader>
          <div className="grid gap-1.5">
            <Label htmlFor={fileId}>File</Label>
            <Input id={fileId} type="file" accept=".txt,.json,text/plain,application/json" onChange={(e) => void onFile(e)} />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor={textId}>Text</Label>
            <Textarea
              id={textId}
              value={text}
              onChange={(e) => setText(e.target.value)}
              rows={7}
              spellCheck={false}
              className="font-mono text-xs"
              placeholder={"Preamp: -6.2 dB\nFilter 1: ON PK Fc 105 Hz Gain 3.1 dB Q 0.70"}
              aria-describedby={result ? `${textId}-result` : undefined}
            />
          </div>
          {result && (
            <div id={`${textId}-result`} className="grid gap-2 text-sm" aria-live="polite">
              <p>
                {result.chain.bands.length === 0 ? "No filters could be read." : `Reads ${result.chain.bands.length} ${result.chain.bands.length === 1 ? "filter" : "filters"}`}
                {result.chain.bands.length > 0 && ` and a preamp of ${formatDb(result.chain.preamp_db)}.`}
              </p>
              {result.problems.length > 0 && (
                <div className="grid gap-1 rounded-lg border border-destructive/40 bg-destructive/5 p-2.5">
                  <p className="font-medium">{result.problems.length === 1 ? "1 line was left out:" : `${result.problems.length} lines were left out:`}</p>
                  <ul className="grid list-disc gap-0.5 pl-5 text-[0.8rem]" data-testid="eq-import-problems">
                    {result.problems.map((p, i) => (
                      <li key={i}>{p.message}</li>
                    ))}
                  </ul>
                </div>
              )}
              {result.notes.length > 0 && (
                <ul className="grid list-disc gap-0.5 pl-5 text-[0.8rem] text-muted-foreground">
                  {result.notes.map((n, i) => (
                    <li key={i}>{n.message}</li>
                  ))}
                </ul>
              )}
            </div>
          )}
          <div className="grid gap-1.5">
            <Label htmlFor={nameId}>
              Save as a preset named <span className="font-normal text-muted-foreground">(optional)</span>
            </Label>
            <Input id={nameId} value={name} maxLength={60} onChange={(e) => setName(e.target.value)} />
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={busy}>
              Cancel
            </Button>
            <Button type="submit" disabled={!usable || busy}>
              {busy ? "Importing…" : "Import"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Switch } from "@/components/ui/switch";
import { libraryApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { CompilationImport } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { fixChoices, initialMode, processRules, type OriginalChoice, type ProcessMode } from "@/lib/compilations/compilations";
import { reviewOf, sourcePlaylistsKey, splitApi, type SourcePlaylist } from "@/lib/compilations/split";
import { cn } from "@/lib/utils";
import { useCompilationOptions } from "./use-compilation-options";

const ORIGINAL_HELP: Record<OriginalChoice, string> = {
  keep: "The long recording stays in your library as it is.",
  archive: "It’s moved out of the library into Sonara’s archive folder (not deleted), once every track is made.",
  remove: "It’s deleted once every track is made and checked. Only for a recording downloaded for this import.",
};

/** Writable, enabled libraries for split files. */
export function useWritableRoots(enabled: boolean) {
  const roots = useQuery({ queryKey: ["library", "roots"], queryFn: libraryApi.roots, enabled });
  return { ...roots, writable: (roots.data?.items ?? []).filter((r) => r.enabled && !r.read_only) };
}

export function ProcessDialog({ imp, onClose, onStarted }: { imp: CompilationImport; onClose: () => void; onStarted: (imp: CompilationImport) => void }) {
  const user = useCurrentUser();
  const options = useCompilationOptions().data;
  const ctx = { canManageLibrary: hasPermission(user, "library.manage"), removable: imp.source.removable, ffmpeg: options?.ffmpeg };
  // Starts on Settings → Compilations' default way to make tracks (when this person can use it).
  const [mode, setMode] = useState<ProcessMode>(() => initialMode(options?.default_mode, ctx));
  const [original, setOriginal] = useState<OriginalChoice>("keep");
  const [rootId, setRootId] = useState<string>("");
  // Started from a download into a playlist (Phase 35): the tracks go there, so no extra playlist by default.
  const [playlist, setPlaylist] = useState(() => reviewOf(imp).createPlaylist ?? true);
  const places = useQuery({ queryKey: sourcePlaylistsKey(imp.id), queryFn: () => splitApi.playlists(imp.id), enabled: Boolean(imp.source.track_id) });
  const [picked, setPicked] = useState<Set<string> | null>(null);
  const holding = places.data?.items ?? [];
  const replacing = picked ?? new Set(holding.filter((p) => p.replaceable && p.suggested).map((p) => p.id));
  const toggle = (id: string, on: boolean) => {
    const next = new Set(replacing);
    if (on) next.add(id);
    else next.delete(id);
    setPicked(next);
  };
  const [accurate, setAccurate] = useState(false);
  const [skipDuplicates, setSkipDuplicates] = useState(true);
  const [problem, setProblem] = useState<string | null>(null);
  const roots = useWritableRoots(ctx.canManageLibrary);
  const rules = processRules(mode, ctx);
  const choose = (m: ProcessMode, o: OriginalChoice) => {
    const fixed = fixChoices(m, o, ctx);
    setMode(fixed.mode);
    setOriginal(fixed.original);
  };
  const start = useMutation({
    mutationFn: () =>
      splitApi.process(imp.id, {
        mode,
        root_id: mode === "split" ? rootId || null : null,
        original,
        create_playlist: playlist,
        accurate: mode === "split" && accurate,
        skip_duplicates: skipDuplicates,
        replace_in_playlists: [...replacing],
      }),
    onSuccess: (started) => onStarted(started),
    onError: (e) => {
      if (isApiError(e) && e.status === 503) setProblem(e.message || "Splitting needs FFmpeg, which isn’t installed on the server. Virtual tracks don’t need it.");
      else if (isApiError(e) && Object.keys(e.fields).length) setProblem(Object.entries(e.fields).map(([k, v]) => `${k}: ${v[0]}`).join(" "));
      else setProblem(errorMessage(e, "Couldn’t start processing."));
    },
  });
  const included = imp.chapters.filter((c) => !c.excluded).length;
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-lg" data-testid="process-dialog">
        <DialogHeader>
          <DialogTitle>Make the tracks</DialogTitle>
          <DialogDescription>
            {included} chapter{included === 1 ? "" : "s"} become track{included === 1 ? "" : "s"}; excluded ones are left out.
          </DialogDescription>
        </DialogHeader>
        <fieldset className="grid gap-2">
          <legend className="pb-1 text-sm font-medium">How</legend>
          <RadioGroup value={mode} onValueChange={(v) => choose(v as ProcessMode, original)} className="grid gap-2" aria-label="How to make the tracks">
            <Label htmlFor="mode-virtual" className="flex cursor-pointer items-start gap-3 rounded-xl border p-3 font-normal has-[[data-state=checked]]:border-brand">
              <RadioGroupItem id="mode-virtual" value="virtual" className="mt-0.5" />
              <span className="grid gap-0.5">
                <span className="text-sm font-medium">Virtual tracks</span>
                <span className="text-xs text-muted-foreground">Keeps one file, no copies: each track plays its part of the original.</span>
              </span>
            </Label>
            <Label htmlFor="mode-split" className={`flex items-start gap-3 rounded-xl border p-3 font-normal has-[[data-state=checked]]:border-brand ${rules.split.allowed ? "cursor-pointer" : "opacity-60"}`}>
              <RadioGroupItem id="mode-split" value="split" disabled={!rules.split.allowed} className="mt-0.5" />
              <span className="grid gap-0.5">
                <span className="text-sm font-medium">Split into files</span>
                <span className="text-xs text-muted-foreground">Cuts each chapter into its own file. Needs FFmpeg and library management permission.{rules.split.reason ? ` ${rules.split.reason}` : ""}</span>
              </span>
            </Label>
          </RadioGroup>
        </fieldset>
        {mode === "split" && (
          <FormField label="Library for the files" hint="Writable libraries only; the folder template of that library is used.">
            {(control) => (
              <SelectField
                {...control}
                value={rootId}
                placeholder="The default download library"
                onValueChange={setRootId}
                options={roots.writable.map((r) => ({ value: r.id, label: r.name }))}
              />
            )}
          </FormField>
        )}
        <fieldset className="grid gap-2">
          <legend className="pb-1 text-sm font-medium">The original recording</legend>
          <RadioGroup value={original} onValueChange={(v) => choose(mode, v as OriginalChoice)} className="grid gap-1.5" aria-label="The original recording">
            {(["keep", "archive", "remove"] as const).map((o) => (
              <Label key={o} htmlFor={`original-${o}`} className={`flex items-start gap-3 rounded-lg px-2 py-1.5 font-normal ${rules.original[o].allowed ? "cursor-pointer" : "opacity-60"}`}>
                <RadioGroupItem id={`original-${o}`} value={o} disabled={!rules.original[o].allowed} className="mt-0.5" />
                <span className="grid gap-0.5">
                  <span className="text-sm font-medium">{o === "keep" ? "Keep it" : o === "archive" ? "Archive it" : "Remove it"}</span>
                  <span className="text-xs text-muted-foreground">
                    {ORIGINAL_HELP[o]}
                    {rules.original[o].reason ? ` ${rules.original[o].reason}` : ""}
                  </span>
                </span>
              </Label>
            ))}
          </RadioGroup>
        </fieldset>
        {holding.length > 0 && <ReplaceInPlaylists playlists={holding} chosen={replacing} onToggle={toggle} />}
        <div className="grid gap-1">
          <SwitchRow
            title="Make a playlist"
            description={replacing.size > 0 ? "Optional: the tracks already go into the playlists you chose." : "The new tracks in their original order."}
            control={(p) => <Switch {...p} checked={playlist} onCheckedChange={setPlaylist} />}
          />
          {mode === "split" && (
            <SwitchRow title="Exact boundaries" description="Re-encodes lossy files so cuts land exactly; lossless files always become FLAC." control={(p) => <Switch {...p} checked={accurate} onCheckedChange={setAccurate} />} />
          )}
          <SwitchRow title="Skip songs already in my library" description="The playlist uses the track you already have instead of a second copy." control={(p) => <Switch {...p} checked={skipDuplicates} onCheckedChange={setSkipDuplicates} />} />
        </div>
        {problem && (
          <p role="alert" className="text-sm text-destructive" data-testid="process-problem">
            {problem}
          </p>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button onClick={() => start.mutate()} disabled={start.isPending || included === 0}>
            {start.isPending ? "Starting…" : mode === "virtual" ? "Make virtual tracks" : "Split into files"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** Phase 35: the playlists holding the recording, where the tracks can take its place. */
function ReplaceInPlaylists({ playlists, chosen, onToggle }: { playlists: SourcePlaylist[]; chosen: Set<string>; onToggle: (id: string, on: boolean) => void }) {
  return (
    <fieldset className="grid gap-2" data-testid="replace-in-playlists">
      <legend className="pb-1 text-sm font-medium">Put the tracks in its place</legend>
      <p className="text-xs text-muted-foreground">
        In the playlists you tick, the tracks replace the recording, in order, once every chapter is made. If the tracks aren’t all made, the playlists stay as they are.
      </p>
      <div className="grid gap-1.5">
        {playlists.map((p) => (
          <Label key={p.id} htmlFor={`replace-${p.id}`} className={cn("flex min-h-6 items-start gap-3 rounded-lg px-2 py-1.5 font-normal", p.replaceable ? "cursor-pointer" : "opacity-60")}>
            <Checkbox id={`replace-${p.id}`} checked={chosen.has(p.id)} disabled={!p.replaceable} onCheckedChange={(on) => onToggle(p.id, on === true)} className="mt-0.5" />
            <span className="grid min-w-0 gap-0.5">
              <span className="truncate text-sm font-medium">{p.name}</span>
              <span className="text-xs text-muted-foreground">
                {p.reason ?? (p.entries > 1 ? `It’s in there ${p.entries} times; the tracks go where it first is.` : p.owned ? "Your playlist." : "A playlist shared with you.")}
              </span>
            </span>
          </Label>
        ))}
      </div>
    </fieldset>
  );
}

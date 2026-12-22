"use client";

/**
 * Sonara Visualizer (Phase 44): the timeline editor (§59.25–59.27). The song's loudness with the parts the stored analysis
 * proposes (Estimated: take one or all, change, dismiss), markers of one's own, tracks for the preset, its colors, the
 * transition and any number of the preset, keys with how they get there; drag and keyboard, exact fields, snapping to the
 * beats when the analysis is sure enough, zoom, a loop, and a preview through the real player. Undo and redo, a draft on
 * this device, and saving with the version it was made from. On phones and for screen readers everything is in a list
 * too, one entry at a time.
 */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Eye,
  FileDown,
  List,
  Magnet,
  MoreHorizontal,
  Pause,
  Play,
  Plus,
  Redo2,
  Repeat,
  Save,
  SlidersHorizontal,
  Trash2,
  Undo2,
  X,
  ZoomIn,
  ZoomOut,
  Copy,
  Flag,
} from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { tracksApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { saveJson } from "@/lib/insights/w5/save-file";
import { playTracks } from "@/lib/library/play";
import { cn } from "@/lib/utils";
import { useMediaQuery } from "@/lib/utils/use-media-query";
import { playerClock } from "@/lib/viz-app/hub";
import { vizApi } from "@/lib/viz-app/api";
import { vizKeys } from "@/lib/viz-app/keys";
import { analysisRefusal, isPending, timelineFileName, timelinesApi, type VizTimelineDetail } from "@/lib/viz-app/timelines/api";
import { keepDismissed, keepPrefs, loadDismissed, loadPrefs } from "@/lib/viz-app/timelines/draft";
import {
  acceptProposals,
  addMarker,
  addTrack,
  clampTime,
  defaultEase,
  formatTime,
  isAccepted,
  isChoiceTarget,
  keyCount,
  lengthOf,
  nextBeat,
  removeKey,
  removeMarker,
  removeTrack,
  round,
  type Selection,
  setKey,
  setTrackEnabled,
  shiftAll,
  TIMELINE_LIMITS,
  updateKey,
  updateMarker,
} from "@/lib/viz-app/timelines/edit";
import type { TimelineEngine } from "@/lib/viz-app/timelines/engine";
import { timelineHref, TIMELINES_HREF } from "@/lib/viz-app/timelines/links";
import { timelinePresetAt } from "@/lib/viz-app/timelines/play";
import { describeTarget, formatValue, type TimelineTarget, targetName, timelineTargets } from "@/lib/viz-app/timelines/targets";
import { useTimelineEditor } from "@/lib/viz-app/timelines/use-editor";
import { useCopyTimeline, useDeleteTimeline, useEditorAnalysis, useProposals } from "@/lib/viz-app/timelines/use-timelines";
import { loudnessOfAnalysis, loudnessOfBars } from "@/lib/viz-app/timelines/wave";
import { usePresets, useVizSettings } from "@/lib/viz-app/use-visualizer";
import type { PresetRef } from "@/lib/viz-app/types";
import type { Marker, PresetDocument, TimelineTrack } from "@/lib/visualizer/scene/types";
import { useConnectStore } from "@/stores/connect-store";
import { selectCurrentEntry, usePlayerStore } from "@/stores/player-store";
import { type ChoiceOption, type EntryContext, EntryForm } from "./entry-form";
import { EntryList } from "./entry-list";
import { CheckTimingNotice, ConflictNotice, DraftNotice, Notice, SaveNotes } from "./notices";
import { songLine, SongPickerDialog, TimelineBadges } from "./parts";
import { TimelinePreviewPanel } from "./preview";
import { type LaneInfo, TimelineStrip } from "./strip";
import { TargetPickerDialog } from "./target-picker";

const ZOOMS = [2, 4, 8, 16, 32, 64, 128, 256] as const;

/** A preset's document, for the names of what a track can change (built-in ones come with the engine). */
function usePresetDocument(ref: PresetRef | null) {
  return useQuery({
    queryKey: ["visualizer", "presets", "document", ref ?? ""],
    queryFn: async (): Promise<PresetDocument | null> => {
      if (!ref) return null;
      if (ref.startsWith("builtin:")) return (await import("@/lib/visualizer/presets/index")).loadBuiltin(ref.slice(8));
      return (await vizApi.preset(ref)).document;
    },
    enabled: ref !== null,
    staleTime: 10 * 60_000,
    retry: false,
  });
}

/** From this width of the editor on, the timeline itself is shown; below it, the list. */
const WIDE_FROM = 560;

/** The width of an element, followed. */
function useWidth(): [(el: HTMLElement | null) => (() => void) | undefined, number | null] {
  const [width, setWidth] = useState<number | null>(null);
  const measure = useCallback((el: HTMLElement | null) => {
    if (!el || typeof ResizeObserver === "undefined") return undefined;
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  return [measure, width];
}

export function TimelineEditor({ timeline, engine, canEdit }: { timeline: VizTimelineDetail; engine: TimelineEngine; canEdit: boolean }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const editable = canEdit && timeline.mine;
  const state = useTimelineEditor(timeline, editable);
  const { doc, saved } = state;
  const song = saved.track;
  const length = lengthOf(doc, (song?.duration_ms ?? 0) / 1000);
  // The timeline itself wants room: the editor's own width counts (a library column may take half a tablet).
  const wideScreen = useMediaQuery("(min-width: 768px)");
  const [measure, width] = useWidth();
  const wide = (width ?? (wideScreen ? WIDE_FROM : 0)) >= WIDE_FROM;

  // --- the song: loudness, beats, proposals --------------------------------------------------------------------------
  const analysisQuery = useEditorAnalysis(song?.id ?? null);
  const answer = analysisQuery.data && !isPending(analysisQuery.data) ? analysisQuery.data : null;
  const pending = analysisQuery.data && isPending(analysisQuery.data) ? analysisQuery.data : null;
  const refusal = analysisQuery.error ? analysisRefusal(analysisQuery.error) : null;
  const waveform = useQuery({
    queryKey: ["tracks", song?.id ?? "", "waveform"],
    queryFn: ({ signal }) => tracksApi.waveform(song!.id, signal),
    // Only when the stored analysis isn't there (yet): the seek bar's coarse loudness meanwhile.
    enabled: Boolean(song) && analysisQuery.isFetched && !answer,
    staleTime: 10 * 60_000,
    retry: false,
  });
  const loudness = useMemo(() => (answer ? loudnessOfAnalysis(answer) : waveform.data ? loudnessOfBars(waveform.data) : null), [answer, waveform.data]);
  const beats = useMemo(() => (answer && answer.bpm !== null && answer.bpm_confidence >= 0.35 ? answer.beats : []), [answer]);
  const proposalsQuery = useProposals(song?.id ?? null, editable);
  const [dismissed, setDismissed] = useState<string[]>(() => loadDismissed(timeline.id));
  const allProposals = useMemo(() => {
    const data = proposalsQuery.data;
    return data && !isPending(data) ? data.items : [];
  }, [proposalsQuery.data]);
  const confidence = useCallback((m: Marker) => allProposals.find((p) => p.marker.id === m.id)?.confidence, [allProposals]);
  const proposals = useMemo(
    () => allProposals.map((p) => ({ ...p.marker, basis: "estimated" as const })).filter((m) => !dismissed.includes(`${m.time}:${m.kind}`) && !isAccepted(doc, m)),
    [allProposals, dismissed, doc],
  );
  const dismiss = (list: readonly Marker[]) => {
    const next = [...new Set([...dismissed, ...list.map((m) => `${m.time}:${m.kind}`)])];
    setDismissed(next);
    keepDismissed(timeline.id, next);
  };

  // --- where we are -------------------------------------------------------------------------------------------------
  const clock = useMemo(() => playerClock(), []);
  const current = usePlayerStore((s) => selectCurrentEntry(s)?.track.id ?? null);
  const isPlaying = usePlayerStore((s) => s.isPlaying);
  const here = song !== null && current === song.id;
  const cursorRef = useRef(0);
  const [cursor, setCursorState] = useState(0);
  const setCursor = useCallback((t: number) => {
    cursorRef.current = t;
    setCursorState(t);
  }, []);
  const position = useCallback(() => {
    if (here) {
      const p = clock.position();
      if (p !== null) return p;
    }
    return cursorRef.current;
  }, [here, clock]);
  // While the song plays here, the cursor follows it (four times a second is enough for the fields and lists).
  useEffect(() => {
    if (!here) return;
    const timer = window.setInterval(() => {
      const p = clock.position();
      if (p !== null && Math.abs(p - cursorRef.current) > 0.2) setCursor(round(p));
    }, 250);
    return () => window.clearInterval(timer);
  }, [here, clock, setCursor]);
  // The preview's stage keeps the clock it was made with: one that asks, every time, whether the song plays here now.
  const now = useRef({ here, length });
  useLayoutEffect(() => {
    now.current = { here, length };
  });
  const previewClock = useMemo(
    () => ({
      position: () => (now.current.here ? (clock.position() ?? cursorRef.current) : cursorRef.current),
      playing: () => now.current.here && clock.playing(),
      rate: () => (now.current.here ? clock.rate() : 1),
      duration: () => now.current.length,
    }),
    [clock],
  );

  const seek = useCallback(
    (t: number) => {
      const time = clampTime(t, length);
      setCursor(time);
      if (here) usePlayerStore.getState().seek(time);
    },
    [here, length, setCursor],
  );
  const playFrom = async (t: number) => {
    if (!song) return;
    if (here) {
      usePlayerStore.getState().seek(t);
      if (!usePlayerStore.getState().isPlaying) usePlayerStore.getState().togglePlay();
      return;
    }
    try {
      const track = await tracksApi.get(song.id);
      if (playTracks([track], 0, { source: { kind: "library" } })) usePlayerStore.getState().seek(t);
      else toast.error("This song can’t play now.");
    } catch (e) {
      toast.error("This song can’t play now", { description: errorMessage(e) });
    }
  };

  // --- loop ---------------------------------------------------------------------------------------------------------
  const [loop, setLoop] = useState<{ from: number; to: number } | null>(null);
  const [looping, setLooping] = useState(false);
  // Beside the strip: what is selected, or everything as a list (the same fields, one entry open at a time).
  const [asList, setAsList] = useState(false);
  useEffect(() => {
    if (!looping || !loop || !here) return;
    const timer = window.setInterval(() => {
      const p = clock.position();
      if (p !== null && clock.playing() && (p >= loop.to || p < loop.from - 0.5)) usePlayerStore.getState().seek(loop.from);
    }, 50);
    return () => window.clearInterval(timer);
  }, [looping, loop, here, clock]);

  // --- view settings ------------------------------------------------------------------------------------------------
  const [prefs, setPrefs] = useState(loadPrefs);
  const changePrefs = (patch: Partial<typeof prefs>) =>
    setPrefs((p) => {
      const next = { ...p, ...patch };
      keepPrefs(next);
      return next;
    });
  const zoom = prefs.zoom ?? 16;
  // Snapping only matters to somebody who moves things.
  const snap = editable && wide && prefs.snap && beats.length > 0;
  const zoomBy = (dir: -1 | 1) => {
    const i = ZOOMS.findIndex((z) => z >= zoom);
    const at = i < 0 ? ZOOMS.length - 1 : i;
    changePrefs({
      zoom: ZOOMS[Math.max(0, Math.min(ZOOMS.length - 1, at + dir))],
    });
  };

  // --- presets and what tracks can change ---------------------------------------------------------------------------
  const settings = useVizSettings().data?.settings;
  // The system's reduced motion counts, whatever the settings say.
  const systemReduced = useMediaQuery("(prefers-reduced-motion: reduce)");
  const safety = useMemo(() => (systemReduced ? { ...settings?.safety, motion: "reduced" as const } : (settings?.safety ?? null)), [settings?.safety, systemReduced]);
  const deviceId = useConnectStore((s) => s.deviceId);
  const device = useQuery({
    queryKey: vizKeys.device(deviceId ?? ""),
    queryFn: () => vizApi.deviceSettings(deviceId!),
    enabled: Boolean(deviceId) && prefs.preview,
    staleTime: 5 * 60_000,
    retry: false,
  });
  const chosen = device.data?.settings.backend;
  const backend = !chosen || chosen === "automatic" ? ("auto" as const) : chosen;
  // The preview starts once it knows how this device draws (a stage can't change that later).
  const previewReady = !deviceId || device.isFetched;
  const startPreset: PresetRef = settings?.start_preset ?? engine.defaultPreset;
  const presetList = usePresets({ limit: 50 });
  const presetNames = useMemo(() => {
    const names = new Map<string, string>();
    for (const page of presetList.data?.pages ?? []) for (const p of page.items) names.set(p.ref, p.name);
    for (const p of saved.presets) if (p.name) names.set(p.ref, p.name);
    return names;
  }, [presetList.data, saved.presets]);
  const presetHere = timelinePresetAt(doc, cursor) ?? startPreset;
  const presetDoc = usePresetDocument(presetHere).data ?? null;
  const targets = useMemo(() => timelineTargets(presetDoc, engine.lookup, engine.lists), [presetDoc, engine]);
  const describe = useCallback((path: string) => describeTarget(path, presetDoc, engine.lookup, engine.lists), [presetDoc, engine]);

  const choices = useCallback(
    (target: "preset" | "palette" | "transition"): ChoiceOption[] => {
      if (target === "preset") return [...presetNames.entries()].map(([value, label]) => ({ value, label })).sort((a, b) => a.label.localeCompare(b.label));
      if (target === "palette")
        return engine.paletteSources.map((s) => ({
          value: s.id,
          label: s.label,
        }));
      return engine.transitions.map((t) => ({ value: t.id, label: t.label }));
    },
    [presetNames, engine],
  );
  const choiceText = useCallback(
    (target: string, value: number | string) => {
      const v = String(value);
      if (target === "preset") return presetNames.get(v) ?? (v.startsWith("builtin:") ? v.slice(8) : "A preset");
      if (target === "palette") return v.includes("#") ? `${v.split(",").length} colors of your own` : (engine.paletteSources.find((s) => s.id === v)?.label ?? v);
      return engine.transitions.find((t) => t.id === v)?.label ?? v;
    },
    [presetNames, engine],
  );
  const markerLabel = useCallback((m: Marker) => m.label || engine.markerKinds.find((k) => k.id === m.kind)?.label || m.kind, [engine]);

  // --- selection ----------------------------------------------------------------------------------------------------
  const [selection, setSelection] = useState<Selection | null>(null);
  const select = useCallback(
    (sel: Selection | null) => {
      setSelection(sel);
      if (!sel) return;
      const t =
        sel.kind === "marker"
          ? doc.markers.find((m) => m.id === sel.id)?.time
          : sel.kind === "proposal"
            ? proposals.find((m) => m.id === sel.id)?.time
            : doc.tracks.find((t) => t.id === sel.track)?.keys[sel.index]?.time;
      if (t !== undefined && !here) setCursor(t);
    },
    [doc, proposals, here, setCursor],
  );
  // What is selected may be gone (undo, a delete elsewhere).
  const selectionValid =
    !selection ||
    (selection.kind === "marker"
      ? doc.markers.some((m) => m.id === selection.id)
      : selection.kind === "proposal"
        ? proposals.some((m) => m.id === selection.id)
        : Boolean(doc.tracks.find((t) => t.id === selection.track)?.keys[selection.index]));
  const sel = selectionValid ? selection : null;

  const change = state.change;
  const editMarkers = (next: typeof doc) => change(next);

  const addMarkerHere = () => {
    const made = addMarker(doc, { time: cursor, kind: "section", label: "" });
    if (!made) return toast.error(`A timeline has at most ${TIMELINE_LIMITS.markers} markers.`);
    change(made.doc);
    setSelection({ kind: "marker", id: made.id });
  };
  const addKeyHere = (trackId: string, time = cursor) => {
    const track = doc.tracks.find((t) => t.id === trackId);
    if (!track) return;
    const target = describe(track.target);
    const value: number | string = isChoiceTarget(track.target)
      ? track.target === "preset"
        ? presetHere
        : track.target === "palette"
          ? (engine.paletteSources[0]?.id ?? "preset")
          : (engine.transitions.find((t) => t.id === "crossfade")?.id ?? engine.transitions[0]?.id ?? "cut")
      : (engine.valueAt(track.keys, time) ?? target.default);
    const made = setKey(doc, trackId, {
      time,
      value,
      ease: target.kind === "switch" ? "hold" : defaultEase(track.target),
    });
    if (!made) return toast.error(`A timeline has at most ${TIMELINE_LIMITS.keys.toLocaleString()} keys.`);
    change(made.doc);
    setSelection({ kind: "key", track: trackId, index: made.index });
  };
  const [picking, setPicking] = useState(false);
  const addTrackFor = (target: TimelineTarget) => {
    const made = addTrack(doc, target.path);
    setPicking(false);
    if (!made) return toast.error(doc.tracks.length >= TIMELINE_LIMITS.tracks ? `A timeline has at most ${TIMELINE_LIMITS.tracks} tracks.` : "That has a track already.");
    // A new track starts with a key at the playhead, so it does something right away.
    const value =
      target.kind === "choice"
        ? target.path === "preset"
          ? presetHere
          : target.path === "palette"
            ? (engine.paletteSources[0]?.id ?? "preset")
            : (engine.transitions.find((t) => t.id === "crossfade")?.id ?? "cut")
        : target.default;
    const keyed = setKey(made.doc, made.id, {
      time: cursor,
      value,
      ease: target.kind === "switch" ? "hold" : defaultEase(target.path),
    });
    change(keyed?.doc ?? made.doc);
    if (keyed) setSelection({ kind: "key", track: made.id, index: keyed.index });
  };

  // --- moving things ------------------------------------------------------------------------------------------------
  const moveTo = (s: Selection, time: number) => {
    if (s.kind === "marker") {
      const m = doc.markers.find((x) => x.id === s.id);
      if (!m) return;
      const span = m.end !== undefined ? m.end - m.time : null;
      change(
        updateMarker(doc, s.id, {
          time,
          end: span === null ? undefined : Math.min(length, time + span),
        }),
      );
    } else if (s.kind === "key") {
      const next = updateKey(doc, s.track, s.index, { time });
      change(next.doc);
      setSelection({ kind: "key", track: s.track, index: next.index });
    }
  };
  const timeOfSel = (s: Selection) =>
    s.kind === "marker" ? doc.markers.find((m) => m.id === s.id)?.time : s.kind === "key" ? doc.tracks.find((t) => t.id === s.track)?.keys[s.index]?.time : undefined;
  const nudge = (s: Selection, dir: -1 | 1, big: boolean) => {
    const t = timeOfSel(s);
    if (t === undefined) return;
    const to = snap && !big ? nextBeat(t, beats, dir) : round(t + dir * (big ? 1 : 0.1));
    moveTo(s, clampTime(to === t ? t + dir * 0.1 : to, length));
  };
  const remove = (s: Selection) => {
    if (s.kind === "marker") change(removeMarker(doc, s.id));
    else if (s.kind === "key") change(removeKey(doc, s.track, s.index));
    else dismiss(proposals.filter((p) => p.id === s.id));
    setSelection(null);
  };

  // --- lanes --------------------------------------------------------------------------------------------------------
  const [removing, setRemoving] = useState<TimelineTrack | null>(null);
  const lanes: LaneInfo[] = doc.tracks.map((track) => {
    const target = describe(track.target);
    const name = targetName(target);
    const number = !isChoiceTarget(track.target) && target.kind === "number" && target.max > target.min;
    return {
      track,
      name,
      valueText: (v) => (isChoiceTarget(track.target) ? choiceText(track.target, v) : formatValue(target, Number(v))),
      norm: number ? (v) => Math.max(0, Math.min(1, (v - target.min) / (target.max - target.min))) : null,
      sample: number
        ? (from, to, count) => {
            const out: (number | null)[] = [];
            for (let i = 0; i < count; i += 1) out.push(engine.valueAt(track.keys, from + ((to - from) * i) / Math.max(1, count - 1)));
            return out;
          }
        : null,
      header: (
        <>
          <span className="min-w-0 flex-1 truncate font-medium" title={name}>
            {name}
          </span>
          {editable && (
            <>
              <Button size="icon-xs" variant="ghost" aria-label={`Add a key to ${name} at the playhead`} onClick={() => addKeyHere(track.id)} data-testid="viz-track-add-key">
                <Plus aria-hidden />
              </Button>
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button size="icon-xs" variant="ghost" aria-label={`More for ${name}`}>
                    <MoreHorizontal aria-hidden />
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="start">
                  <DropdownMenuItem onSelect={() => change(setTrackEnabled(doc, track.id, !track.enabled))}>
                    {track.enabled ? "Turn this track off" : "Turn this track on"}
                  </DropdownMenuItem>
                  <DropdownMenuSeparator />
                  <DropdownMenuItem variant="destructive" onSelect={() => (track.keys.length ? setRemoving(track) : change(removeTrack(doc, track.id)))}>
                    <Trash2 aria-hidden /> Remove track
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            </>
          )}
          {!track.enabled && <span className="sr-only">(off)</span>}
        </>
      ),
    };
  });
  const laneName = useCallback((trackId: string) => lanes.find((l) => l.track.id === trackId)?.name ?? trackId, [lanes]);
  const laneValue = useCallback((trackId: string, v: number | string) => lanes.find((l) => l.track.id === trackId)?.valueText(v) ?? String(v), [lanes]);

  // --- saving and the rest -------------------------------------------------------------------------------------------
  const save = () => void state.save().then((ok) => ok && toast.success("Timeline saved"));
  useEffect(() => {
    const keys = (e: KeyboardEvent) => {
      const typing = e.target instanceof HTMLElement && (e.target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(e.target.tagName));
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s" && editable) {
        e.preventDefault();
        if (state.dirty && !state.tooBig) save();
      } else if ((e.ctrlKey || e.metaKey) && !typing && e.key.toLowerCase() === "z") {
        e.preventDefault();
        if (e.shiftKey) state.redo();
        else state.undo();
      } else if ((e.ctrlKey || e.metaKey) && !typing && e.key.toLowerCase() === "y") {
        e.preventDefault();
        state.redo();
      }
    };
    window.addEventListener("keydown", keys);
    return () => window.removeEventListener("keydown", keys);
  });
  // Leaving with unsaved changes: the browser asks (the draft keeps them anyway).
  useEffect(() => {
    if (!state.dirty) return;
    const ask = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", ask);
    return () => window.removeEventListener("beforeunload", ask);
  }, [state.dirty]);

  const [choosingSong, setChoosingSong] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const del = useDeleteTimeline();
  const copy = useCopyTimeline();
  const [metaBusy, setMetaBusy] = useState(false);
  const meta = async (changes: Parameters<typeof state.setMeta>[0], done?: string) => {
    setMetaBusy(true);
    const ok = await state.setMeta(changes);
    setMetaBusy(false);
    if (ok && done) toast.success(done);
    return ok;
  };
  const download = async () => {
    try {
      if (state.dirty) toast.message("The file has what is saved; your unsaved changes aren’t in it.");
      saveJson(await timelinesApi.export(saved.id), timelineFileName(saved.name));
    } catch (e) {
      toast.error("Couldn’t download the file", {
        description: errorMessage(e),
      });
    }
  };
  const makeCopy = async () => {
    try {
      const made = await copy.mutateAsync({ id: saved.id });
      toast.success("Copy made");
      router.push(timelineHref(made.timeline.id));
    } catch (e) {
      toast.error("Couldn’t make a copy", { description: errorMessage(e) });
    }
  };
  const copyMine = async () => {
    const made = await state.saveAsCopy();
    if (made) {
      toast.success("Your changes are saved as a copy");
      router.push(timelineHref(made.id));
    }
  };

  const context: EntryContext = {
    doc,
    length,
    engine,
    readOnly: !editable,
    proposals,
    describe,
    choices,
    change,
    select,
    seek,
    accept: (p) => {
      change(acceptProposals(doc, [p]));
      setSelection(null);
    },
    dismiss: (p) => {
      dismiss([p]);
      setSelection(null);
    },
  };

  const keys = keyCount(doc);
  const nameField = (
    <Input
      value={doc.meta.name}
      maxLength={TIMELINE_LIMITS.name}
      disabled={!editable}
      aria-label="Name of the timeline"
      onChange={(e) => change({ ...doc, meta: { ...doc.meta, name: e.target.value } }, "name")}
      onBlur={() =>
        !doc.meta.name.trim() &&
        change({
          ...doc,
          meta: { ...doc.meta, name: saved.name || "Untitled" },
        })
      }
      className="h-9 max-w-md text-base font-semibold"
      data-testid="viz-timeline-name"
    />
  );

  return (
    <section ref={measure} aria-labelledby="viz-timeline-editor-title" className="grid min-w-0 gap-4" data-testid="viz-timeline-editor">
      <h2 id="viz-timeline-editor-title" className="sr-only">
        Timeline “{saved.name}”
      </h2>
      {/* What it is and for which song */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="grid min-w-0 flex-1 gap-1.5">
          <Link href={TIMELINES_HREF} className="w-fit text-sm text-muted-foreground hover:text-foreground hover:underline">
            Timelines
          </Link>
          {editable ? nameField : <p className="text-base font-semibold">{saved.name}</p>}
          <p className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
            <span>{songLine(song, saved.recording)}</span>
            <TimelineBadges timeline={saved} />
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {editable && (
            <Button variant={state.dirty ? "default" : "outline"} onClick={save} disabled={!state.dirty || state.saving || state.tooBig} data-testid="viz-timeline-save">
              <Save aria-hidden /> {state.saving ? "Saving…" : state.dirty ? "Save" : "Saved"}
            </Button>
          )}
          {!timeline.mine && canEdit && (
            <Button onClick={() => void makeCopy()} disabled={copy.isPending}>
              <Copy aria-hidden /> Make a copy to change it
            </Button>
          )}
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button variant="outline" size="icon" aria-label="More for this timeline" data-testid="viz-timeline-menu">
                <MoreHorizontal aria-hidden />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuItem onSelect={() => void download()}>
                <FileDown aria-hidden /> Download file
              </DropdownMenuItem>
              {canEdit && timeline.mine && (
                <DropdownMenuItem onSelect={() => void makeCopy()}>
                  <Copy aria-hidden /> Make a copy
                </DropdownMenuItem>
              )}
              {editable && (
                <>
                  <DropdownMenuItem onSelect={() => setChoosingSong(true)}>Choose another song…</DropdownMenuItem>
                  <DropdownMenuSeparator />
                  <DropdownMenuItem variant="destructive" onSelect={() => setDeleting(true)}>
                    <Trash2 aria-hidden /> Delete…
                  </DropdownMenuItem>
                </>
              )}
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      </div>

      {editable && (
        <div className="flex flex-wrap gap-x-6 gap-y-2 text-sm">
          <label className="flex items-center gap-2">
            <Switch checked={saved.enabled} disabled={metaBusy} onCheckedChange={(enabled) => void meta({ enabled })} data-testid="viz-timeline-enabled" />
            Plays whenever the song does
          </label>
          <label className="flex items-center gap-2">
            <Switch
              checked={saved.visibility === "server"}
              disabled={metaBusy}
              onCheckedChange={(on) => void meta({ visibility: on ? "server" : "private" }, on ? "Shared with everyone on this server" : "Only you see it now")}
              data-testid="viz-timeline-shared"
            />
            Shared with others here
          </label>
        </div>
      )}

      {/* What there is to say */}
      {state.draft && <DraftNotice at={state.draft.at} onRestore={state.restoreDraft} onDiscard={state.discardDraft} />}
      {state.conflict && (
        <ConflictNotice
          conflict={state.conflict}
          busy={state.saving}
          onTakeTheirs={state.takeTheirs}
          onKeepMine={() => void state.save({ over: state.conflict!.theirs })}
          onCopy={() => void copyMine()}
        />
      )}
      {!timeline.mine && (
        <Notice title="You can look at it and play it">{canEdit ? "To change it, make a copy of your own." : "Only the person who made it can change it."}</Notice>
      )}
      {saved.needs_check && song && (
        <CheckTimingNotice
          timeline={saved}
          editable={editable}
          busy={metaBusy}
          onShift={(s) => change(shiftAll(doc, s))}
          onFits={() => void meta({ timing_checked: true }, "It plays with the song again")}
          onChooseSong={() => setChoosingSong(true)}
        />
      )}
      {!song && (
        <Notice
          tone="warning"
          title={saved.track_state === "unavailable" ? "The song isn’t available" : "No song chosen"}
          actions={
            editable && (
              <Button size="sm" onClick={() => setChoosingSong(true)}>
                Choose the song
              </Button>
            )
          }
        >
          {saved.track_state === "unavailable" ? "Its song isn’t in the library any more, or you can’t play it." : "It was made for a song that isn’t linked here."} It doesn’t play
          until it has a song.
        </Notice>
      )}
      {state.error && (
        <Notice
          tone="warning"
          title={state.error.title}
          actions={
            <Button size="sm" variant="ghost" onClick={state.clearError}>
              Close
            </Button>
          }
        >
          {state.error.message}
        </Notice>
      )}
      {state.tooBig && (
        <Notice tone="warning" title="Too big to save">
          A timeline can be at most 256 KB. Remove some keys or markers.
        </Notice>
      )}
      <SaveNotes notes={state.notes} />

      {/* Tools */}
      <div className="flex flex-wrap items-center gap-1.5 rounded-xl border bg-card px-2 py-1.5" role="toolbar" aria-label="Timeline tools">
        {song && (
          <>
            {here && isPlaying ? (
              <Button size="sm" variant="ghost" onClick={() => usePlayerStore.getState().togglePlay()} data-testid="viz-timeline-pause">
                <Pause aria-hidden /> Pause
              </Button>
            ) : (
              <Button size="sm" variant="ghost" onClick={() => void playFrom(cursor)} disabled={!song.available} data-testid="viz-timeline-play">
                <Play aria-hidden /> Play from here
              </Button>
            )}
            <span className="px-1 text-sm tabular-nums text-muted-foreground" aria-live="off">
              {formatTime(cursor, 1)}
            </span>
            <Divider />
          </>
        )}
        {editable && (
          <>
            <Button size="icon-sm" variant="ghost" aria-label="Undo" onClick={state.undo} disabled={!state.canUndo} data-testid="viz-timeline-undo">
              <Undo2 aria-hidden />
            </Button>
            <Button size="icon-sm" variant="ghost" aria-label="Redo" onClick={state.redo} disabled={!state.canRedo}>
              <Redo2 aria-hidden />
            </Button>
            <Divider />
            <Button size="sm" variant="ghost" onClick={addMarkerHere} data-testid="viz-timeline-add-marker">
              <Flag aria-hidden /> Marker
            </Button>
            <Button size="sm" variant="ghost" onClick={() => setPicking(true)} disabled={doc.tracks.length >= TIMELINE_LIMITS.tracks} data-testid="viz-timeline-add-track">
              <SlidersHorizontal aria-hidden /> Track
            </Button>
            {proposals.length > 0 && (
              <Button size="sm" variant="ghost" onClick={() => change(acceptProposals(doc, proposals))} data-testid="viz-proposals-accept-all">
                Take all proposals ({proposals.length})
              </Button>
            )}
            <Divider />
          </>
        )}
        {wide && (
          <>
            <Button size="icon-sm" variant="ghost" aria-label="Zoom out" onClick={() => zoomBy(-1)} disabled={zoom <= ZOOMS[0]}>
              <ZoomOut aria-hidden />
            </Button>
            <Button size="icon-sm" variant="ghost" aria-label="Zoom in" onClick={() => zoomBy(1)} disabled={zoom >= ZOOMS[ZOOMS.length - 1]}>
              <ZoomIn aria-hidden />
            </Button>
          </>
        )}
        {editable && wide && beats.length > 0 && (
          <Button
            size="sm"
            variant={prefs.snap ? "secondary" : "ghost"}
            aria-pressed={prefs.snap}
            onClick={() => changePrefs({ snap: !prefs.snap })}
            data-testid="viz-timeline-snap"
          >
            <Magnet aria-hidden /> Snap to beats
          </Button>
        )}
        {loop && (
          <span className="flex items-center gap-0.5">
            <Button
              size="sm"
              variant={looping ? "secondary" : "ghost"}
              aria-pressed={looping}
              onClick={() => setLooping(!looping)}
              disabled={!here}
              title={here ? undefined : "Play the song to loop it"}
              data-testid="viz-timeline-loop-toggle"
            >
              <Repeat aria-hidden /> Loop {formatTime(loop.from, 1)}–{formatTime(loop.to, 1)}
            </Button>
            <Button size="icon-xs" variant="ghost" aria-label="Forget the loop" onClick={() => (setLoop(null), setLooping(false))}>
              <X aria-hidden />
            </Button>
          </span>
        )}
        <span className="ml-auto" />
        {song && (
          <Button
            size="sm"
            variant={prefs.preview ? "secondary" : "ghost"}
            aria-pressed={prefs.preview}
            onClick={() => changePrefs({ preview: !prefs.preview })}
            data-testid="viz-timeline-preview-toggle"
          >
            <Eye aria-hidden /> Preview
          </Button>
        )}
      </div>

      {refusal ? (
        <p className="text-sm text-muted-foreground">{refusal}</p>
      ) : pending ? (
        <p className="text-sm text-muted-foreground" role="status">
          The song is being prepared for the visualizer. Proposals and beats come once it’s ready.
        </p>
      ) : null}

      {wide ? (
        <>
          <TimelineStrip
            doc={doc}
            length={length}
            pxPerSec={zoom}
            loudness={loudness}
            proposals={editable ? proposals : []}
            beats={beats}
            snap={snap}
            selection={sel}
            loop={loop}
            position={position}
            lanes={lanes}
            readOnly={!editable}
            markerLabel={markerLabel}
            onSelect={select}
            onSeek={seek}
            onMove={moveTo}
            onMoveEnd={(id, end) =>
              editMarkers(
                updateMarker(doc, id, {
                  end: end > (doc.markers.find((m) => m.id === id)?.time ?? 0) ? end : null,
                }),
              )
            }
            onNudge={nudge}
            onDelete={remove}
            onRegion={(r) => {
              if (!r || r.to - r.from < 0.2) return;
              setLoop(r);
              setLooping(here);
              seek(r.from);
            }}
            onAddKey={addKeyHere}
          />
          <div className="-mb-2 flex">
            <Button variant={asList ? "secondary" : "ghost"} size="sm" aria-pressed={asList} onClick={() => setAsList(!asList)} data-testid="viz-timeline-list-toggle">
              <List aria-hidden /> Everything as a list
            </Button>
          </div>
          <div className={cn("grid gap-4", prefs.preview && song && (width ?? 0) >= 840 && "grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)]")}>
            {asList ? (
              <EntryList context={context} selection={sel} markerLabel={markerLabel} laneName={laneName} valueText={laneValue} confidence={confidence} className="content-start" />
            ) : (
              <div className="rounded-xl border p-4">
                {sel ? (
                  <EntryForm selection={sel} context={context} confidence={confidence} />
                ) : (
                  <div className="grid gap-1 text-sm text-muted-foreground">
                    <p className="font-medium text-foreground">Nothing selected</p>
                    {editable ? (
                      <p>
                        Choose a marker, a key or a proposal to change it exactly. Click the song to go to a moment, drag across it to loop a part, double-click a track to add a
                        key. Arrow keys move what is selected
                        {snap ? " from beat to beat" : ""} (Shift: a second); Delete removes it.
                      </p>
                    ) : (
                      <p>Choose a marker or a key to see it exactly. Click the song to go to a moment, drag across it to loop a part.</p>
                    )}
                    <p className="tabular-nums">
                      {doc.markers.length} {doc.markers.length === 1 ? "marker" : "markers"}, {doc.tracks.length} {doc.tracks.length === 1 ? "track" : "tracks"},{" "}
                      {keys.toLocaleString()} {keys === 1 ? "key" : "keys"}
                    </p>
                  </div>
                )}
              </div>
            )}
            {prefs.preview && song && previewReady && (
              <TimelinePreviewPanel
                key={backend}
                doc={doc}
                track={{
                  id: song.id,
                  title: song.title,
                  artist: song.artist,
                  album: null,
                  durationS: length,
                  artworkUrl: song.artwork_url,
                }}
                clock={previewClock}
                analysis={analysisQuery.data}
                analysisReason={refusal ?? (pending ? "The song is being prepared: the picture moves once it’s ready." : null)}
                startPreset={startPreset}
                safety={safety}
                backend={backend}
              />
            )}
          </div>
        </>
      ) : (
        <>
          <p className="text-sm text-muted-foreground">The timeline itself needs a wider screen. Here every marker, key and proposal is in a list: open one to change it.</p>
          {doc.tracks.length > 0 && editable && (
            <div className="flex flex-wrap gap-1.5">
              {doc.tracks.map((t) => (
                <Button key={t.id} size="sm" variant="outline" onClick={() => addKeyHere(t.id)}>
                  <Plus aria-hidden /> Key: {laneName(t.id)}
                </Button>
              ))}
            </div>
          )}
          <EntryList context={context} selection={sel} markerLabel={markerLabel} laneName={laneName} valueText={laneValue} confidence={confidence} />
          {prefs.preview && song && previewReady && (
            <TimelinePreviewPanel
              key={backend}
              doc={doc}
              track={{
                id: song.id,
                title: song.title,
                artist: song.artist,
                album: null,
                durationS: length,
                artworkUrl: song.artwork_url,
              }}
              clock={previewClock}
              analysis={analysisQuery.data}
              analysisReason={refusal}
              startPreset={startPreset}
              safety={safety}
              backend={backend}
            />
          )}
        </>
      )}

      {editable && (
        <TargetPickerDialog
          open={picking}
          onOpenChange={setPicking}
          targets={targets}
          taken={new Set(doc.tracks.map((t) => t.target))}
          presetName={presetDoc?.meta.name ?? null}
          onPick={addTrackFor}
        />
      )}
      {editable && (
        <SongPickerDialog
          open={choosingSong}
          onOpenChange={setChoosingSong}
          title="Choose the song"
          description="The timeline plays with the song you choose. Its moments stay where they are: check that they fit."
          confirm="Link to this song"
          busy={metaBusy}
          onChoose={(s) =>
            void meta({ track_id: s.id }, "Linked to the song").then((ok) => {
              if (ok) setChoosingSong(false);
              void queryClient.invalidateQueries({
                queryKey: ["visualizer", "analysis"],
              });
            })
          }
        />
      )}
      <ConfirmDialog
        open={removing !== null}
        onOpenChange={(open) => !open && setRemoving(null)}
        title="Remove this track?"
        description={
          removing ? `“${laneName(removing.id)}” and its ${removing.keys.length} ${removing.keys.length === 1 ? "key" : "keys"} go. Undo brings them back until you leave.` : ""
        }
        confirmLabel="Remove track"
        destructive
        onConfirm={() => {
          if (removing) change(removeTrack(doc, removing.id));
          setRemoving(null);
          setSelection(null);
        }}
      />
      <ConfirmDialog
        open={deleting}
        onOpenChange={setDeleting}
        title="Delete this timeline?"
        description={`“${saved.name}” is deleted for good${saved.visibility === "server" ? ", also for the people you share it with" : ""}.`}
        confirmLabel="Delete"
        destructive
        onConfirm={() =>
          del.mutate(saved.id, {
            onSuccess: () => {
              toast.success("Timeline deleted");
              router.push(TIMELINES_HREF);
            },
            onError: (e) =>
              toast.error("Couldn’t delete it", {
                description: errorMessage(e),
              }),
          })
        }
      />
    </section>
  );
}

function Divider() {
  return <span aria-hidden className="mx-0.5 h-5 w-px bg-border" />;
}

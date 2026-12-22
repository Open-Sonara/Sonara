"use client";

/**
 * Sonara Visualizer (Phase 44): the player's picture on every page of the app. Takes workflows' commands (`onVizCommand`)
 * and `V`, closes the view with the full-screen player, and while a picture is open feeds the session with what plays:
 * the song, the next ones, lyrics (only when the preset shows them), the song's music video, the module visualizers it
 * can show, the person's and this device's settings (also when another device changes them), the presets in the
 * person's order, reduced motion and the theme.
 *
 * Light: the engine comes with the session the first time somebody opens a picture; the layers are loaded then too.
 */
import { useQuery } from "@tanstack/react-query";
import { lazy, Suspense, useEffect, useMemo, useState } from "react";
import { useDisplayedTrack } from "@/components/connect/use-remote";
import { useComponents } from "@/components/modules/use-components";
import { useModuleExtensions } from "@/components/modules/use-extensions";
import { canHandOff } from "@/components/videos/video-stage";
import { useVideoLink } from "@/components/videos/video-toggle";
import { tracksApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import { useAuth } from "@/lib/auth/auth-provider";
import { isTypingTarget } from "@/lib/player/shortcuts";
import { useReducedMotion } from "@/lib/timemachine/motion";
import { useVizCapture } from "@/lib/viz-app/capture/open";
import { provideStarter } from "@/lib/viz-app/center/start";
import { onVizCommand } from "@/lib/viz-app/commands";
import { chooseVizModule, chooseVizPreset, closeViz, loadVizSession, moduleVizRef, playVizCollection, toggleViz, useVizPlayer } from "@/lib/viz-app/player";
import { useVizCapabilities, useVizSettings, vizIsOn } from "@/lib/viz-app/use-visualizer";
import { useLyricsPrefsStore } from "@/stores/lyrics-prefs-store";
import { selectUpNext, usePlayerStore } from "@/stores/player-store";
import { useUiStore } from "@/stores/ui-store";
import { useVizAvailable, useVizDevice } from "./use-viz";
import { usePlayerPresets } from "./viz-presets";

const VizImmersive = lazy(() => import("./viz-immersive").then((m) => ({ default: m.VizImmersive })));
const VizAmbient = lazy(() => import("./viz-ambient").then((m) => ({ default: m.VizAmbient })));
const VizConsentDialog = lazy(() => import("./viz-dialogs").then((m) => ({ default: m.VizConsentDialog })));
const VizCaptureHost = lazy(() => import("@/components/visualizer/capture/capture-dialog").then((m) => ({ default: m.VizCaptureHost })));

/** Dialogs, menus and fields that aren't the player's keep their keys. */
function keyBelongsElsewhere(target: EventTarget | null): boolean {
  if (isTypingTarget(target)) return true;
  const el = target instanceof Element ? target : null;
  const dialog = el?.closest("[role=dialog], [role=alertdialog], [role=menu], [role=listbox]");
  return Boolean(dialog && !dialog.closest("[data-viz-host]"));
}

export function VizPlayerBridge() {
  const available = useVizAvailable();
  if (!available) return null;
  return <Bridge />;
}

function Bridge() {
  const mode = useVizPlayer((s) => s.mode);
  const hosts = useVizPlayer((s) => s.hosts);
  const consent = useVizPlayer((s) => s.consent);
  const { settings: device } = useVizDevice();
  // "Save a picture or clip": loaded the first time somebody asks, then kept (it closes with its own animation).
  const capturing = useVizCapture((s) => s.source !== null);
  const [captureHost, setCaptureHost] = useState(false);
  if (capturing && !captureHost) setCaptureHost(true);
  const openAs = device.open_as;

  // Workflows: answered as soon as it's decided; while the Visualizer is off on this device, "off".
  useEffect(
    () =>
      onVizCommand(async (command) => {
        try {
          const { vizSession } = await loadVizSession();
          return await vizSession().obey(command);
        } catch {
          return "failed";
        }
      }),
    [],
  );

  // The center's Start and Play now open the player's view with what was chosen, while the Visualizer is there.
  useEffect(
    () =>
      provideStarter(
        (ref) => chooseVizPreset(ref),
        (id) => playVizCollection(id),
        (stage) => chooseVizModule(stage),
      ),
    [],
  );

  // V opens and closes the picture where this device opens it (in the full-screen player: in place of the artwork).
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.repeat || event.ctrlKey || event.metaKey || event.altKey) return;
      if (event.key !== "v" && event.key !== "V") return;
      if (keyBelongsElsewhere(event.target)) return;
      const state = useVizPlayer.getState();
      if (state.mode === null && !usePlayerStore.getState().queue.length && !useUiStore.getState().fullScreenPlayerOpen) return;
      event.preventDefault();
      toggleViz(useUiStore.getState().fullScreenPlayerOpen ? "view" : openAs);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [openAs]);

  // "Save a picture or clip" has no button of its own to go back to: the keyboard's focus returns to what opened it.
  useEffect(() => {
    let opener: HTMLElement | null = null;
    const timers: number[] = [];
    const stop = useVizCapture.subscribe((s, prev) => {
      if (s.source && !prev.source) opener = document.activeElement instanceof HTMLElement && document.activeElement !== document.body ? document.activeElement : null;
      if (s.source || !prev.source || !opener) return;
      const el = opener;
      opener = null;
      // Only while the keyboard's focus is still in the closing dialog or lost; never away from where somebody went since.
      const was = document.activeElement;
      const closing = was && was !== document.body ? was.closest("[role=dialog]") : null;
      const home = el.closest("[role=dialog]");
      const back = () => {
        const active = document.activeElement;
        const lost = !active || active === document.body || (closing !== null && closing !== home && closing.contains(active));
        if (el.isConnected && lost) el.focus();
      };
      // Once now, and once more when the dialog's closing is over.
      timers.push(window.setTimeout(back, 0), window.setTimeout(back, 400));
    });
    return () => {
      stop();
      for (const t of timers) clearTimeout(t);
    };
  }, []);

  // Closing the full-screen player closes the view in it.
  useEffect(
    () =>
      useUiStore.subscribe((s, prev) => {
        if (prev.fullScreenPlayerOpen && !s.fullScreenPlayerOpen && useVizPlayer.getState().mode === "view") closeViz({ all: true });
      }),
    [],
  );

  return (
    <>
      {(mode !== null || hosts > 0) && <Feeder />}
      <Suspense>
        {mode === "immersive" && <VizImmersive />}
        {mode === "ambient" && <VizAmbient />}
        {consent && <VizConsentDialog />}
        {captureHost && <VizCaptureHost />}
      </Suspense>
    </>
  );
}

/** Whether the look of the page changed (theme, accent, light or dark): fonts and theme colors are read again. */
function useThemeKey(): string {
  const [key, setKey] = useState("");
  useEffect(() => {
    const root = document.documentElement;
    const read = () => setKey(`${root.className}|${root.getAttribute("style") ?? ""}|${root.dataset.theme ?? ""}`);
    read();
    const observer = new MutationObserver(read);
    observer.observe(root, { attributes: true, attributeFilter: ["class", "style", "data-theme"] });
    return () => observer.disconnect();
  }, []);
  return key;
}

function Feeder() {
  const { user } = useAuth();
  const settings = useVizSettings();
  const on = vizIsOn(settings.data);
  const capabilities = useVizCapabilities(on === true);
  const { deviceId, settings: device } = useVizDevice();
  const { track, remote } = useDisplayedTrack();
  const context = usePlayerStore((s) => s.context);
  const upNext = usePlayerStore((s) => selectUpNext(s)[0]?.track ?? null);
  // The songs after this one (their visualizer timelines are asked for ahead): a string, so the store's updates don't count.
  const upcomingKey = usePlayerStore((s) => (s.index >= 0 ? s.queue.slice(s.index + 1, s.index + 50).map((e) => e.track.id).join(",") : ""));
  const wantsLyrics = useVizPlayer((s) => s.wantsLyrics);
  const trackId = track?.id ?? "";
  const lyrics = useQuery({
    queryKey: queryKeys.lyrics(trackId),
    queryFn: () => tracksApi.lyrics(trackId),
    enabled: wantsLyrics && Boolean(trackId) && track?.lyrics !== "none",
    staleTime: 5 * 60_000,
    retry: false,
  });
  const wordHighlight = useLyricsPrefsStore((s) => s.prefs.word_highlight);
  const estimateWords = useLyricsPrefsStore((s) => s.prefs.estimate_words);
  const lyricsPrefs = useMemo(() => ({ word_highlight: wordHighlight, estimate_words: estimateWords }), [wordHighlight, estimateWords]);
  const { items: presets } = usePlayerPresets();
  const reducedMotion = useReducedMotion();
  const themeKey = useThemeKey();
  const next = useMemo(() => (upNext ? { title: upNext.title, artist: upNext.artists.map((a) => a.name).join(", ") } : null), [upNext]);
  const remoteDevice = useMemo(() => (remote ? { id: remote.id, name: remote.name } : null), [remote]);
  const elsewhere = remote !== null;
  const upcoming = useMemo(() => (elsewhere || !upcomingKey ? [] : upcomingKey.split(",")), [elsewhere, upcomingKey]);
  // The song's music video, for a rule that shows it instead: only where it can take over while the song plays on.
  const { trackId: videoTrackId, link: videoLink } = useVideoLink();
  const video = useMemo(() => {
    if (elsewhere || !videoTrackId || !videoLink) return null;
    let handoff = false;
    try {
      handoff = canHandOff(videoLink);
    } catch {
      // Then the rule leaves the picture as it is.
    }
    return { trackId: videoTrackId, link: videoLink, handoff };
  }, [elsewhere, videoTrackId, videoLink]);
  // The module visualizers this page can show (enabled modules, when custom components may run); null until it's known.
  const extensions = useModuleExtensions();
  const moduleEntries = useComponents("visualizer");
  const known = extensions.data !== undefined;
  const modulesKey = known ? moduleEntries.map((e) => moduleVizRef(e.module.id, e.component.id)).join("\n") : null;
  const modules = useMemo(() => (modulesKey === null ? null : modulesKey ? modulesKey.split("\n") : []), [modulesKey]);

  const inputs = {
    userId: user?.id ?? null,
    deviceId,
    on: on !== false,
    settings: settings.data?.settings ?? null,
    device,
    capabilities: capabilities.data ?? null,
    track,
    remote: remoteDevice,
    context,
    next,
    lyrics: lyrics.data ?? null,
    lyricsPrefs,
    presets,
    upcoming,
    video,
    modules,
    reducedMotion,
    themeKey,
  };
  const values = Object.values(inputs);
  useEffect(() => {
    let alive = true;
    void loadVizSession()
      .then(({ vizSession }) => {
        if (alive) vizSession().update(inputs);
      })
      .catch(() => undefined);
    return () => {
      alive = false;
    };
    // Each input is compared by the session itself; this runs when any of them changed.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, values);
  return null;
}

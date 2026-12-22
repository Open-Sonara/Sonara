"use client";

/**
 * Sonara Visualizer (Phase 44): `/visualizer-display`, another screen that follows one of the person's players (§59.28,
 * VW27, VW32). No player of its own and no device of Connect: it never plays a sound, it only shows. It asks first whether
 * it may (a display in the player's own browser hears it without asking the server), then loads the picture with
 * `import()`: nothing of the engine is in the first load of this page.
 */
import { Maximize, Minimize, Settings2 } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { useAuth } from "@/lib/auth/auth-provider";
import { loginPathFor } from "@/lib/auth/gate";
import { hasPermission } from "@/lib/auth/permissions";
import { readLyricsPrefs } from "@/lib/player/lyrics-display";
import { useReducedMotion } from "@/lib/timemachine/motion";
import { ambientInsets } from "@/lib/viz-app/media";
import { VIZ_SERVER_SETTINGS, VIZ_SETTINGS } from "@/lib/viz-app/nav";
import type { VizCapabilities, VizSettings } from "@/lib/viz-app/types";
import { useVizCapabilities, useVizSettings } from "@/lib/viz-app/use-visualizer";
import { accessWords, displayAccess } from "@/lib/viz-app/display/access";
import { idOf } from "@/lib/viz-app/live/protocol";
import { type DisplayOptions, loadDisplay, saveDisplay, suggestedName } from "@/lib/viz-app/display/options";
import type { DisplayInputs, DisplayRun, DisplayView } from "@/lib/viz-app/display/runtime";
import type { DisplayTone } from "@/lib/viz-app/display/status";
import { createWakeKeeper, type WakeKeeper } from "@/lib/viz-app/display/wake";
import type { Command } from "@/lib/viz-app/live/protocol";
import { DISPLAY_PATH } from "@/lib/viz-app/displays/words";
import { cn } from "@/lib/utils";
import { DisplaySettings } from "./display-settings";

/** The controls go away after this long without a touch, a key or the mouse. */
const CONTROLS_MS = 3500;

export function DisplayPage() {
  const { user, preferences, meError, refetchMe } = useAuth();
  const signedIn = Boolean(user);
  const settings = useVizSettings(signedIn);
  const on = Boolean(settings.data?.server_enabled && settings.data.settings.enabled);
  const capabilities = useVizCapabilities(signedIn && on);
  const access = displayAccess({
    user: user === undefined && meError ? null : user,
    settings: settings.data,
    settingsError: settings.error,
    capabilities: capabilities.data,
    capabilitiesError: capabilities.error,
  });
  const lyricsPrefs = useMemo(() => readLyricsPrefs(preferences?.preferences), [preferences]);

  if (access === "loading")
    return (
      <Screen>
        <p role="status" className="m-auto text-sm text-white/70">
          Loading…
        </p>
      </Screen>
    );
  if (access !== "ok" || !user || !settings.data || !capabilities.data) {
    const words = accessWords(access === "ok" ? "error" : access, hasPermission(user, "system.manage"));
    return (
      <Screen>
        <div className="m-auto max-w-md space-y-4 p-6 text-center">
          <h1 className="text-xl font-semibold">{words.title}</h1>
          <p className="text-white/80">{words.detail}</p>
          {words.action && (
            <div className="flex justify-center">
              {words.action === "retry" ? (
                <Button
                  variant="secondary"
                  onClick={() => {
                    refetchMe();
                    void settings.refetch();
                    void capabilities.refetch();
                  }}
                >
                  Try again
                </Button>
              ) : (
                <Button asChild variant="secondary">
                  <a href={words.action === "sign_in" ? loginPathFor(DISPLAY_PATH) : words.action === "server" ? VIZ_SERVER_SETTINGS : VIZ_SETTINGS}>
                    {words.action === "sign_in" ? "Sign in" : words.action === "server" ? "Server settings" : "Visualizer settings"}
                  </a>
                </Button>
              )}
            </div>
          )}
        </div>
      </Screen>
    );
  }
  return <DisplayScreen userId={user.id} settings={settings.data.settings} capabilities={capabilities.data} lyricsPrefs={lyricsPrefs} />;
}

function Screen({ children, className, ...rest }: React.ComponentProps<"main">) {
  return (
    <main {...rest} className={cn("dark relative flex h-dvh w-full overflow-hidden bg-black text-white", className)}>
      {children}
    </main>
  );
}

/** The options this browser keeps, with what the address asks for (`?follow=` from "Open on another screen"). */
function firstOptions(): DisplayOptions {
  const options = loadDisplay(undefined, suggestedName(navigator.userAgent));
  const follow = idOf(new URLSearchParams(window.location.search).get("follow"));
  return follow ? { ...options, follow } : options;
}

const TONE_DOT: Record<DisplayTone, string> = {
  live: "bg-emerald-400",
  stored: "bg-sky-400",
  still: "bg-amber-300",
  waiting: "bg-white/60",
  trouble: "bg-red-400",
};

function DisplayScreen({ userId, settings, capabilities, lyricsPrefs }: { userId: string; settings: VizSettings; capabilities: VizCapabilities; lyricsPrefs: DisplayInputs["lyricsPrefs"] }) {
  const reduced = useReducedMotion();
  const [options, setOptions] = useState<DisplayOptions>(firstOptions);
  const [view, setView] = useState<DisplayView | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [sheet, setSheet] = useState(false);
  const [awake, setAwake] = useState(true);
  const [full, setFull] = useState(false);
  const [quietSince, setQuietSince] = useState<number | null>(null);
  const [restedAt, setRestedAt] = useState<number | null>(null);
  const [held, setHeld] = useState(false);
  const container = useRef<HTMLDivElement>(null);
  const run = useRef<DisplayRun | null>(null);
  const hideTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const inputs = useMemo<DisplayInputs>(() => ({ userId, options, settings, capabilities, lyricsPrefs, reducedMotion: reduced }), [userId, options, settings, capabilities, lyricsPrefs, reduced]);
  const latest = useRef(inputs);
  useEffect(() => {
    latest.current = inputs;
    saveDisplay(inputs.options);
    run.current?.update(inputs);
  }, [inputs]);

  const onCommand = useCallback((command: Command) => {
    if (command.action === "reload") {
      window.location.reload();
      return;
    }
    setOptions((o) => {
      if (command.action === "preset") return { ...o, preset: command.ref && /^(builtin|preset):/.test(command.ref) ? (command.ref as DisplayOptions["preset"]) : null };
      if (command.action === "brightness") return { ...o, brightness: command.value };
      if (command.action === "name") return { ...o, name: command.name };
      if (command.action === "follow") return { ...o, follow: command.session };
      return o;
    });
  }, []);

  const playing = Boolean(view?.snapshot.state?.playing);
  const onView = useCallback((next: DisplayView) => {
    setView(next);
    const sounding = Boolean(next.snapshot.state?.playing);
    setQuietSince((since) => (sounding ? null : (since ?? Date.now())));
  }, []);

  // The picture: loaded once this screen may show it, stopped when it leaves.
  useEffect(() => {
    let cancelled = false;
    let started: DisplayRun | null = null;
    import("@/lib/viz-app/display/runtime").then(
      (m) => {
        if (cancelled || !container.current) return;
        try {
          started = m.startDisplay(container.current, latest.current, { onView, onCommand });
          run.current = started;
        } catch {
          setFailed("The picture couldn’t start in this browser.");
        }
      },
      () => {
        if (!cancelled) setFailed("The picture couldn’t be loaded. Load the page again.");
      },
    );
    return () => {
      cancelled = true;
      started?.stop();
      run.current = null;
    };
  }, [onView, onCommand]);

  // Going dark after a while without music (the screen rests), and waking at music or a touch.
  const timeout = options.ambient.timeout_min;
  useEffect(() => {
    if (quietSince === null || timeout <= 0) return;
    const left = quietSince + timeout * 60_000 - Date.now();
    const timer = setTimeout(() => setRestedAt(quietSince), Math.max(0, left));
    return () => clearTimeout(timer);
  }, [quietSince, timeout]);
  const resting = timeout > 0 && quietSince !== null && restedAt === quietSince;
  useEffect(() => {
    run.current?.rest(resting);
  }, [resting]);

  // Keeping the screen on: only when switched on, while music plays and the screen isn't resting.
  const keeper = useRef<WakeKeeper | null>(null);
  useEffect(() => {
    const made = createWakeKeeper(navigator as never, document, setHeld);
    keeper.current = made;
    return () => {
      made.dispose();
      keeper.current = null;
    };
  }, []);
  useEffect(() => {
    keeper.current?.want(options.keep_awake && playing && !resting);
  }, [options.keep_awake, playing, resting]);

  // Full screen, as the browser says it is.
  useEffect(() => {
    const changed = () => setFull(Boolean(document.fullscreenElement));
    document.addEventListener("fullscreenchange", changed);
    return () => document.removeEventListener("fullscreenchange", changed);
  }, []);
  const canFull = typeof document !== "undefined" && Boolean(document.fullscreenEnabled);
  const toggleFull = () => {
    if (document.fullscreenElement) void document.exitFullscreen().catch(() => undefined);
    else void document.documentElement.requestFullscreen({ navigationUI: "hide" }).catch(() => undefined);
  };

  // The controls show at a touch, a key or the mouse, and go after a while.
  const wake = useCallback(() => {
    setAwake(true);
    if (hideTimer.current) clearTimeout(hideTimer.current);
    hideTimer.current = setTimeout(() => setAwake(false), CONTROLS_MS);
    setQuietSince((since) => (since === null ? null : Date.now()));
  }, []);
  useEffect(() => {
    hideTimer.current = setTimeout(() => setAwake(false), CONTROLS_MS);
    // Keys wake the controls wherever the focus is (a remote's arrows, Tab).
    window.addEventListener("keydown", wake);
    return () => {
      window.removeEventListener("keydown", wake);
      if (hideTimer.current) clearTimeout(hideTimer.current);
    };
  }, [wake]);
  const shown = awake || sheet;

  const status = view?.status ?? { tone: "waiting" as const, title: failed ? "The picture didn’t start" : "Connecting…", detail: failed, action: null };
  const card = failed !== null || status.tone === "trouble" || status.tone === "waiting";
  const stageNote = view?.stage?.state === "stopped" ? view.stage.reason : view?.stage?.lite ?? null;

  return (
    <Screen onPointerMove={wake} onPointerDown={wake} className={cn(!shown && "cursor-none")} aria-labelledby="display-title">
      <h1 id="display-title" className="sr-only">
        Visualizer on this screen
      </h1>
      <div ref={container} aria-hidden className={cn("absolute inset-0", resting && "invisible")} />
      {options.ambient.dim > 0 && <div aria-hidden className="pointer-events-none absolute inset-0 bg-black" style={{ opacity: options.ambient.dim }} />}
      {resting && <div aria-hidden className="absolute inset-0 bg-black" />}
      {options.ambient.clock && !resting && <Clock shift={options.ambient.shift} />}

      <p role="status" aria-live="polite" className="sr-only">
        {status.title}
        {status.detail ? `. ${status.detail}` : ""}
      </p>

      {card && !resting && (
        <div className={cn("pointer-events-none m-auto max-w-lg space-y-3 rounded-2xl bg-black/60 p-6 text-center backdrop-blur-sm", status.action && "pointer-events-auto")}>
          <p className="text-2xl font-semibold">{status.title}</p>
          {status.detail && <p className="text-white/80">{status.detail}</p>}
          {status.action === "connect" && (
            <Button variant="secondary" onClick={() => run.current?.connectAgain()}>
              Connect again
            </Button>
          )}
          {status.action === "sign_in" && (
            <Button asChild variant="secondary">
              <a href={loginPathFor(DISPLAY_PATH)}>Sign in</a>
            </Button>
          )}
          {status.action === "displays" && (
            <Button asChild variant="secondary">
              <a href="/visualizer/displays">Displays and overlays</a>
            </Button>
          )}
        </div>
      )}

      <div
        className={cn("absolute inset-x-0 top-0 flex items-start gap-3 bg-gradient-to-b from-black/70 to-transparent p-4 sm:p-6", !reduced && "transition-opacity duration-300", shown ? "opacity-100" : "pointer-events-none opacity-0")}
      >
        <div className="min-w-0 space-y-1">
          <p className="flex items-center gap-2 text-sm font-medium" data-testid="display-status" data-state={status.tone}>
            <span aria-hidden className={cn("size-2.5 shrink-0 rounded-full", TONE_DOT[status.tone])} />
            <span className="truncate">{status.title}</span>
          </p>
          {!card && status.detail && <p className="max-w-xl text-sm text-white/75">{status.detail}</p>}
          {view?.preset.name && <p className="text-sm text-white/75">{view.preset.name}</p>}
          {view?.preset.note && <p className="max-w-xl text-sm text-amber-200">{view.preset.note}</p>}
          {stageNote && <p className="max-w-xl text-sm text-white/75">{stageNote}</p>}
          {resting && <p className="text-sm text-white/75">Resting: it wakes when music plays.</p>}
        </div>
      </div>

      <div
        onFocus={wake}
        className={cn("absolute right-0 bottom-0 flex gap-2 p-4 sm:p-6", !reduced && "transition-opacity duration-300", shown ? "opacity-100" : "opacity-0 focus-within:opacity-100")}
      >
        {canFull && (
          <Button variant="secondary" size="lg" className="bg-black/60 text-white hover:bg-black/80" onClick={toggleFull} aria-pressed={full}>
            {full ? <Minimize aria-hidden /> : <Maximize aria-hidden />}
            {full ? "Leave full screen" : "Full screen"}
          </Button>
        )}
        <Button variant="secondary" size="lg" className="bg-black/60 text-white hover:bg-black/80" onClick={() => setSheet(true)} aria-haspopup="dialog">
          <Settings2 aria-hidden />
          Settings
        </Button>
      </div>

      <DisplaySettings
        open={sheet}
        onOpenChange={setSheet}
        options={options}
        onChange={(change) => setOptions((o) => ({ ...o, ...change, ambient: { ...o.ambient, ...change.ambient } }))}
        view={view}
        canFull={canFull}
        held={held}
      />
    </Screen>
  );
}

/** The time in a corner, moved a little every few minutes when the person wants nothing to burn into the screen. */
function Clock({ shift }: { shift: boolean }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 15_000);
    return () => clearInterval(timer);
  }, []);
  const insets = shift ? ambientInsets(now) : { top: 0, right: 0 };
  const time = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit" }).format(now);
  return (
    <p
      className="pointer-events-none absolute text-3xl font-light tabular-nums text-white/85 drop-shadow min-[1920px]:text-5xl"
      style={{ top: `calc(1.5rem + ${insets.top * 100}vh)`, right: `calc(1.5rem + ${insets.right * 100}vw)` }}
    >
      <span className="sr-only">The time: </span>
      {time}
    </p>
  );
}

"use client";

/**
 * Sonara Quality (Phase 36), QX: listening to the compared assets (§52.32). One asset plays at a time, each through a
 * Web Audio gain: level-matched, every asset is turned down to the quietest one's integrated loudness, so the louder
 * one doesn't simply sound "better". Switching continues at the same moment of the music (allowing for a different
 * amount of silence before it starts). The blind test hides which asset is which. Streams are QS's
 * `GET /audio-files/{id}/stream`; the main player pauses while you compare.
 */
import { Pause, Play, RotateCcw } from "lucide-react";
import { type KeyboardEvent, useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { isTypingTarget } from "@/lib/player/shortcuts";
import {
  assetLetter,
  assetStreamUrl,
  assetSummary,
  BLIND_OFF,
  type BlindChoice,
  blindReducer,
  blindTally,
  canLevelMatch,
  type CompareAsset,
  type Comparison,
  levelGains,
  switchPosition,
} from "@/lib/quality/experience";
import { cn } from "@/lib/utils";
import { formatDuration } from "@/lib/utils/format";
import { usePlayerStore } from "@/stores/player-store";

interface Node {
  el: HTMLAudioElement;
  gain: GainNode | null;
}

type AudioContextClass = typeof AudioContext;

function audioContextClass(): AudioContextClass | null {
  if (typeof window === "undefined") return null;
  return window.AudioContext ?? (window as unknown as { webkitAudioContext?: AudioContextClass }).webkitAudioContext ?? null;
}

/** The comparison's audio: one element and gain per asset, created when first needed; one plays at a time. */
export function useCompareAudio(assets: CompareAsset[], gains: Record<string, number>) {
  const ctx = useRef<AudioContext | null>(null);
  const nodes = useRef(new Map<string, Node>());
  const activeRef = useRef(0);
  const playingRef = useRef(false);
  const gainsRef = useRef(gains);
  const [active, setActive] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [time, setTime] = useState({ position: 0, duration: 0 });
  const [error, setError] = useState<string | null>(null);

  const apply = useCallback((id: string, node: Node) => {
    const value = gainsRef.current[id] ?? 1;
    if (node.gain) node.gain.gain.value = value;
    else node.el.volume = Math.min(1, value);
  }, []);

  const node = useCallback(
    (index: number): Node => {
      const asset = assets[index];
      let n = nodes.current.get(asset.audio_file_id);
      if (!n) {
        const el = new Audio();
        // CORS mode, so Web Audio may read it (same origin: the session cookie still goes along). A stream that
        // redirected to storage without CORS fails loudly instead of playing silence through the gain.
        el.crossOrigin = "anonymous";
        el.preload = "metadata";
        el.src = assetStreamUrl(asset.audio_file_id);
        let gain: GainNode | null = null;
        const Ctx = audioContextClass();
        if (Ctx) {
          ctx.current ??= new Ctx();
          const source = ctx.current.createMediaElementSource(el);
          gain = ctx.current.createGain();
          source.connect(gain);
          gain.connect(ctx.current.destination);
        }
        const mine = () => assets[activeRef.current]?.audio_file_id === asset.audio_file_id;
        el.addEventListener("timeupdate", () => mine() && setTime({ position: el.currentTime, duration: Number.isFinite(el.duration) ? el.duration : 0 }));
        el.addEventListener("loadedmetadata", () => mine() && setTime((t) => ({ ...t, duration: Number.isFinite(el.duration) ? el.duration : 0 })));
        el.addEventListener("ended", () => {
          if (!mine()) return;
          playingRef.current = false;
          setPlaying(false);
        });
        el.addEventListener("error", () => mine() && setError(`${assetLetter(index)} couldn’t be played.`));
        n = { el, gain };
        nodes.current.set(asset.audio_file_id, n);
      }
      apply(asset.audio_file_id, n);
      return n;
    },
    [assets, apply],
  );

  useEffect(() => {
    gainsRef.current = gains;
    for (const [id, n] of nodes.current) apply(id, n);
  }, [gains, apply]);

  const pause = useCallback(() => {
    nodes.current.get(assets[activeRef.current]?.audio_file_id)?.el.pause();
    playingRef.current = false;
    setPlaying(false);
  }, [assets]);

  const play = useCallback(async () => {
    setError(null);
    usePlayerStore.getState().pause();
    const n = node(activeRef.current);
    try {
      await ctx.current?.resume();
      await n.el.play();
      playingRef.current = true;
      setPlaying(true);
    } catch {
      playingRef.current = false;
      setPlaying(false);
      setError(`${assetLetter(activeRef.current)} couldn’t be played.`);
    }
  }, [node]);

  const switchTo = useCallback(
    (index: number) => {
      const from = activeRef.current;
      if (index === from || index < 0 || index >= assets.length) return;
      const a = node(from);
      const b = node(index);
      const position = switchPosition(a.el.currentTime, assets[from], assets[index]);
      try {
        b.el.currentTime = position;
      } catch {
        /* not seekable yet: it starts from its default position */
      }
      activeRef.current = index;
      setActive(index);
      setTime((t) => ({ ...t, position }));
      if (playingRef.current) {
        a.el.pause();
        b.el.play().catch(() => setError(`${assetLetter(index)} couldn’t be played.`));
      }
    },
    [assets, node],
  );

  const seek = useCallback(
    (seconds: number) => {
      const n = node(activeRef.current);
      n.el.currentTime = Math.max(0, seconds);
      setTime((t) => ({ ...t, position: n.el.currentTime }));
    },
    [node],
  );

  // The main player starting again pauses the comparison.
  const mainPlaying = usePlayerStore((s) => s.isPlaying);
  useEffect(() => {
    if (mainPlaying && playingRef.current) pause();
  }, [mainPlaying, pause]);

  useEffect(() => {
    const all = nodes.current;
    return () => {
      for (const n of all.values()) {
        n.el.pause();
        n.el.removeAttribute("src");
        n.el.load();
      }
      all.clear();
      void ctx.current?.close().catch(() => undefined);
      ctx.current = null;
    };
  }, []);

  return { active, playing, time, error, play, pause, switchTo, seek, webAudio: audioContextClass() !== null };
}

/** The asset buttons: a radio group (arrow keys move, digits 1-6 jump from anywhere in the listening panel). */
function AssetSwitch({ assets, active, onSelect, labels }: { assets: CompareAsset[]; active: number; onSelect: (index: number) => void; labels?: string[] }) {
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  const move = (index: number) => {
    const next = (index + assets.length) % assets.length;
    onSelect(next);
    refs.current[next]?.focus();
  };
  const onKeyDown = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    if (event.key === "ArrowRight" || event.key === "ArrowDown") {
      event.preventDefault();
      move(index + 1);
    } else if (event.key === "ArrowLeft" || event.key === "ArrowUp") {
      event.preventDefault();
      move(index - 1);
    }
  };
  return (
    <div role="radiogroup" aria-label="Asset to hear" className="flex flex-wrap gap-2" data-testid="compare-switch">
      {assets.map((a, i) => (
        <button
          key={a.audio_file_id}
          ref={(el) => {
            refs.current[i] = el;
          }}
          type="button"
          role="radio"
          aria-checked={i === active}
          tabIndex={i === active || (active < 0 && i === 0) ? 0 : -1}
          onClick={() => onSelect(i)}
          onKeyDown={(e) => onKeyDown(e, i)}
          className={cn(
            "flex min-h-10 min-w-16 flex-col items-start rounded-xl border px-3 py-1.5 text-left text-sm outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ring",
            i === active ? "border-brand bg-accent" : "hover:bg-accent/50",
          )}
        >
          <span className="font-semibold">{labels?.[i] ?? assetLetter(i)}</span>
          {!labels && <span className="text-xs text-muted-foreground">{assetSummary(a)}</span>}
        </button>
      ))}
    </div>
  );
}

function BlindTest({ assets, onListen, listening, matched }: { assets: CompareAsset[]; onListen: (index: number) => void; listening: number; matched: boolean }) {
  const [state, dispatch] = useReducer(blindReducer, BLIND_OFF);
  const [pair, setPair] = useState<[string, string]>([assets[0].audio_file_id, assets[1].audio_file_id]);
  const indexOf = (id: string | null) => assets.findIndex((a) => a.audio_file_id === id);
  const name = (id: string) => {
    const i = indexOf(id);
    return `${assetLetter(i)} (${assetSummary(assets[i])})`;
  };
  const options = assets.map((a, i) => ({ value: a.audio_file_id, label: `${assetLetter(i)} · ${assetSummary(a)}` }));
  if (state.phase === "off") {
    return (
      <div className="grid gap-3" data-testid="blind-test">
        <p className="text-sm text-muted-foreground">Two assets play as X and Y in a random order. Choose the one you prefer before you see which is which.{matched ? "" : " Turn on loudness matching first if you can: a louder version tends to sound better."}</p>
        <div className="grid gap-3 min-[480px]:grid-cols-2">
          {(["First", "Second"] as const).map((label, slot) => (
            <div key={label} className="grid gap-1.5">
              <Label htmlFor={`blind-${slot}`} className="text-xs text-muted-foreground">
                {label} asset
              </Label>
              <SelectField id={`blind-${slot}`} value={pair[slot]} onValueChange={(v) => setPair((p) => (slot === 0 ? [v, p[1]] : [p[0], v]))} options={options} />
            </div>
          ))}
        </div>
        <Button className="justify-self-start" disabled={pair[0] === pair[1]} onClick={() => dispatch({ type: "start", pair, random: Math.random() })}>
          Start the blind test
        </Button>
        {pair[0] === pair[1] && <p className="text-xs text-muted-foreground">Choose two different assets.</p>}
      </div>
    );
  }
  const x = indexOf(state.x);
  const y = indexOf(state.y);
  const tally = blindTally(state);
  return (
    <div className="grid gap-3" data-testid="blind-test">
      <AssetSwitch assets={[assets[x], assets[y]]} active={listening === x ? 0 : listening === y ? 1 : -1} onSelect={(i) => onListen(i === 0 ? x : y)} labels={["X", "Y"]} />
      <fieldset className="grid gap-2">
        <legend className="text-sm font-medium">Which do you prefer?</legend>
        <div className="flex flex-wrap gap-2">
          {(["X", "Y", "same"] as BlindChoice[]).map((choice) => (
            <Button key={choice} variant={state.choice === choice ? "default" : "outline"} aria-pressed={state.choice === choice} disabled={state.phase !== "listening"} onClick={() => dispatch({ type: "choose", choice })}>
              {choice === "same" ? "Can’t tell them apart" : choice}
            </Button>
          ))}
        </div>
      </fieldset>
      <div aria-live="polite" className="grid gap-1 text-sm">
        {state.phase === "revealed" && state.x && state.y && (
          <p data-testid="blind-reveal">
            X was {name(state.x)}, Y was {name(state.y)}.
          </p>
        )}
        {tally.rounds > 0 && (
          <p className="text-muted-foreground" data-testid="blind-tally">
            After {tally.rounds} {tally.rounds === 1 ? "round" : "rounds"}: {Object.entries(tally.picks).map(([id, n]) => `${assetLetter(indexOf(id))} preferred ${n}×`).join(", ")}, no difference heard {tally.same}×.
          </p>
        )}
      </div>
      <div className="flex flex-wrap gap-2">
        {state.phase === "listening" ? (
          <Button disabled={!state.choice} onClick={() => dispatch({ type: "reveal" })}>
            Reveal
          </Button>
        ) : (
          <Button onClick={() => dispatch({ type: "next", random: Math.random() })}>Next round</Button>
        )}
        <Button variant="ghost" onClick={() => dispatch({ type: "stop" })}>
          End the blind test
        </Button>
      </div>
    </div>
  );
}

export function ComparePlayer({ comparison }: { comparison: Comparison }) {
  const assets = comparison.assets;
  const levelable = canLevelMatch(comparison);
  const [matched, setMatched] = useState(levelable);
  const [blind, setBlind] = useState(false);
  const gains = useMemo(() => levelGains(assets, matched && levelable), [assets, matched, levelable]);
  const audio = useCompareAudio(assets, gains);
  const onKeyDown = (event: KeyboardEvent<HTMLElement>) => {
    if (blind || event.ctrlKey || event.metaKey || event.altKey || isTypingTarget(event.target)) return;
    const digit = Number(event.key);
    if (Number.isInteger(digit) && digit >= 1 && digit <= assets.length) {
      event.preventDefault();
      audio.switchTo(digit - 1);
    }
  };
  const source = comparison.level_match_source === "quality_analysis" ? "Sonara’s audio analysis" : "feature analysis";
  return (
    <section aria-labelledby="compare-listen-title" className="grid min-w-0 gap-4 rounded-2xl border bg-card p-4" data-testid="compare-player" onKeyDown={onKeyDown}>
      <div className="grid gap-1">
        <h2 id="compare-listen-title" className="text-base font-semibold">
          Listen
        </h2>
        <p className="text-sm text-muted-foreground">Switch between assets while the music plays: it continues at the same moment.{blind ? "" : " Keys 1 to " + assets.length + " switch too."}</p>
      </div>
      <div className="flex flex-wrap items-center gap-3">
        <Button onClick={() => (audio.playing ? audio.pause() : void audio.play())} aria-label={audio.playing ? "Pause" : "Play"}>
          {audio.playing ? <Pause aria-hidden /> : <Play aria-hidden />} {audio.playing ? "Pause" : "Play"}
        </Button>
        <Button variant="outline" onClick={() => audio.seek(0)} aria-label="Back to the start">
          <RotateCcw aria-hidden /> Start
        </Button>
        <label className="flex min-w-0 flex-1 items-center gap-2 text-xs tabular-nums text-muted-foreground">
          <span className="sr-only">Position</span>
          <span>{formatDuration(audio.time.position)}</span>
          <input
            type="range"
            min={0}
            max={Math.max(1, Math.floor(audio.time.duration))}
            step={1}
            value={Math.floor(audio.time.position)}
            onChange={(e) => audio.seek(Number(e.target.value))}
            className="h-6 min-w-24 flex-1 accent-[var(--brand)]"
            aria-valuetext={`${formatDuration(audio.time.position)} of ${formatDuration(audio.time.duration)}`}
          />
          <span>{formatDuration(audio.time.duration)}</span>
        </label>
      </div>
      {audio.error && (
        <p role="alert" className="text-sm text-destructive">
          {audio.error}
        </p>
      )}
      <div className="flex items-start gap-3">
        <Switch id="compare-matched" checked={matched && levelable} disabled={!levelable} onCheckedChange={(on) => setMatched(on)} />
        <div className="grid gap-0.5">
          <Label htmlFor="compare-matched">Match loudness</Label>
          <p className="text-xs text-muted-foreground" data-testid="compare-level-note">
            {levelable && comparison.level_match_lufs !== null
              ? `Every asset is turned down to the quietest one’s integrated loudness (${comparison.level_match_lufs.toFixed(1)} LUFS, EBU R128, from ${source}), so the louder one doesn’t simply sound better. Matching integrated loudness doesn’t make different masterings identical.`
              : "Not available: not every asset has a loudness measurement of the same kind yet."}
            {levelable && !audio.webAudio ? " This browser can’t apply the gain exactly; levels are approximate." : ""}
          </p>
        </div>
      </div>
      {!blind && <AssetSwitch assets={assets} active={audio.active} onSelect={audio.switchTo} />}
      <div className="grid gap-3 border-t pt-3">
        <div className="flex items-center gap-3">
          <Switch id="compare-blind" checked={blind} onCheckedChange={(on) => setBlind(on)} />
          <Label htmlFor="compare-blind">Blind test</Label>
        </div>
        {blind && <BlindTest assets={assets} onListen={audio.switchTo} listening={audio.active} matched={matched && levelable} />}
      </div>
    </section>
  );
}

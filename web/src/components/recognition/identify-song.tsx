"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AudioLines, Check, ExternalLink, Heart, Loader2, Mic, Play, RotateCcw, X } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { discoveryApi, recognitionApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { ListenMatch, ListenResult } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import {
  LISTEN_SECONDS,
  levelFromSamples,
  listenErrorMessage,
  listenExplanation,
  microphoneProblem,
  pickRecordingType,
  recordingFilename,
  recordingSupport,
  safeHttpsUrl,
} from "@/lib/library/listen";
import { playTracks } from "@/lib/library/play";
import { moduleNamesFromServices, recognitionServiceName, songLinkLabel, type ModuleNames } from "@/lib/library/recognition";
import { useModuleNames } from "@/components/modules/use-extensions";
import { isPlayable } from "@/lib/library/track-mapping";
import { cn } from "@/lib/utils";
import { deviceWords, inDesktopApp } from "@/lib/desktop/bridge";

export const LISTENING_KEY = ["recognition", "listen"] as const;

type Phase =
  | { kind: "idle" }
  | { kind: "starting" }
  | { kind: "recording" }
  | { kind: "identifying" }
  | { kind: "result"; result: ListenResult }
  | { kind: "problem"; message: string; canRetry: boolean };

/**
 * Records once, only after the button is pressed: about ten seconds from the microphone, then every track of the
 * stream is stopped. Nothing records in the background, and the recording is dropped once it's sent.
 */
function useOneShotRecording(onRecorded: (recording: Blob, filename: string) => void) {
  const stream = useRef<MediaStream | null>(null);
  const recorder = useRef<MediaRecorder | null>(null);
  const audio = useRef<AudioContext | null>(null);
  const frame = useRef<number | null>(null);
  const timers = useRef<ReturnType<typeof setTimeout>[]>([]);
  const cancelled = useRef(false);
  const [level, setLevel] = useState(0);
  const [remaining, setRemaining] = useState(LISTEN_SECONDS);

  const release = useCallback(() => {
    stream.current?.getTracks().forEach((t) => t.stop());
    stream.current = null;
    if (frame.current !== null) cancelAnimationFrame(frame.current);
    frame.current = null;
    void audio.current?.close().catch(() => undefined);
    audio.current = null;
    timers.current.forEach((t) => clearTimeout(t));
    timers.current = [];
    setLevel(0);
  }, []);

  /** Stops the recorder and the microphone right away; the recording is handed over unless cancelled. */
  const stop = useCallback(
    (cancel: boolean) => {
      if (cancel) cancelled.current = true;
      const r = recorder.current;
      if (r && r.state !== "inactive") r.stop();
      release();
    },
    [release],
  );

  useEffect(() => () => stop(true), [stop]);

  const start = useCallback(
    (media: MediaStream): string | null => {
      cancelled.current = false;
      stream.current = media;
      const type = pickRecordingType((t) => MediaRecorder.isTypeSupported(t));
      let r: MediaRecorder;
      try {
        r = new MediaRecorder(media, type ? { mimeType: type } : undefined);
      } catch {
        release();
        return `${deviceWords(inDesktopApp()).Software} can’t record audio from the microphone.`;
      }
      recorder.current = r;
      let chunks: Blob[] = [];
      r.ondataavailable = (e) => {
        if (e.data.size > 0) chunks.push(e.data);
      };
      r.onstop = () => {
        recorder.current = null;
        release();
        const parts = chunks;
        chunks = [];
        if (cancelled.current) return;
        // Even an empty recording is handed over: the server says so, rather than this waiting forever.
        const mime = r.mimeType || type || "audio/webm";
        onRecorded(new Blob(parts, { type: mime }), recordingFilename(mime));
      };
      try {
        r.start();
      } catch {
        recorder.current = null;
        release();
        return `${deviceWords(inDesktopApp()).Software} can’t record audio from the microphone.`;
      }
      // A simple level meter, so it's clear the microphone hears something.
      try {
        const ctx = new AudioContext();
        const analyser = ctx.createAnalyser();
        analyser.fftSize = 512;
        ctx.createMediaStreamSource(media).connect(analyser);
        audio.current = ctx;
        const samples = new Uint8Array(analyser.fftSize);
        let last = 0;
        const tick = (now: number) => {
          if (now - last > 80) {
            analyser.getByteTimeDomainData(samples);
            setLevel(levelFromSamples(samples));
            last = now;
          }
          frame.current = requestAnimationFrame(tick);
        };
        frame.current = requestAnimationFrame(tick);
      } catch {
        // The meter is a convenience; recording works without it.
      }
      setRemaining(LISTEN_SECONDS);
      for (let s = 1; s < LISTEN_SECONDS; s++) timers.current.push(setTimeout(() => setRemaining(LISTEN_SECONDS - s), s * 1000));
      timers.current.push(setTimeout(() => stop(false), LISTEN_SECONDS * 1000));
      return null;
    },
    [onRecorded, release, stop],
  );

  return { start, stop, level, remaining };
}

function MatchRow({ match, canStream, modules }: { match: ListenMatch; canStream: boolean; modules: ModuleNames }) {
  const [added, setAdded] = useState(false);
  const title = match.title ?? "Unknown title";
  const track = match.library_track;
  const link = safeHttpsUrl(match.link);
  const linkLabel = songLinkLabel(link);
  const wishlist = useMutation({
    mutationFn: () => discoveryApi.addWishlist({ title, artists: match.artist ? [match.artist] : [], album: match.album ?? null }),
    onSuccess: () => {
      setAdded(true);
      toast.success(`Added “${title}” to your wishlist.`);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t add it to your wishlist.")),
  });
  const details = [match.artist, match.album, match.release_year].filter(Boolean).join(" · ");
  const found = [...new Set((match.providers.length > 0 ? match.providers : [match.provider]).map((p) => recognitionServiceName(p, modules)))].join(" and ");
  return (
    <li className="grid min-w-0 gap-2 rounded-xl border bg-background/40 p-3" data-testid="listen-match">
      <div className="grid min-w-0 gap-0.5">
        <p className="break-words font-medium">{title}</p>
        {details && <p className="break-words text-xs text-muted-foreground">{details}</p>}
        <p className="text-[0.7rem] text-muted-foreground">
          Found by {found}
          {track ? " · In your library" : ""}
        </p>
      </div>
      <div className="flex flex-wrap gap-1.5">
        {track ? (
          <>
            {canStream && (
              <Button size="sm" onClick={() => playTracks([track], 0, { source: { kind: "search" } })} disabled={!isPlayable(track)} aria-label={`Play ${track.title}`}>
                <Play aria-hidden /> Play
              </Button>
            )}
            <Button size="sm" variant="outline" asChild>
              <Link href={`/tracks/${encodeURIComponent(track.id)}`}>
                <AudioLines aria-hidden /> Go to track
              </Link>
            </Button>
          </>
        ) : (
          canStream &&
          (added ? (
            <Button size="sm" variant="outline" asChild>
              <Link href="/wishlist">
                <Check aria-hidden /> On your wishlist
              </Link>
            </Button>
          ) : (
            <Button size="sm" variant="outline" onClick={() => wishlist.mutate()} disabled={wishlist.isPending || !match.title} aria-label={`Add ${title} to your wishlist`}>
              <Heart aria-hidden /> {wishlist.isPending ? "Adding…" : "Add to wishlist"}
            </Button>
          ))
        )}
        {link && linkLabel && (
          <Button size="sm" variant="ghost" asChild>
            <a href={link} target="_blank" rel="noopener noreferrer">
              <ExternalLink aria-hidden /> {linkLabel}
            </a>
          </Button>
        )}
      </div>
    </li>
  );
}

function LevelMeter({ level }: { level: number }) {
  const percent = Math.round(level * 100);
  return (
    <div className="h-2 overflow-hidden rounded-full bg-foreground/15" role="meter" aria-label="Microphone level" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}>
      <div className="h-full rounded-full bg-brand transition-[width] duration-75 motion-reduce:transition-none" style={{ width: `${percent}%` }} />
    </div>
  );
}

function IdentifySong() {
  const queryClient = useQueryClient();
  const { user } = useAuth();
  const canStream = hasPermission(user, "library.stream");
  const listening = useQuery({ queryKey: LISTENING_KEY, queryFn: recognitionApi.listening, staleTime: 0, refetchOnMount: "always" });
  const [phase, setPhase] = useState<Phase>({ kind: "idle" });
  const upload = useRef<AbortController | null>(null);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      upload.current?.abort();
    };
  }, []);

  const identify = useCallback(
    async (recording: Blob, filename: string) => {
      if (!alive.current) return;
      setPhase({ kind: "identifying" });
      const controller = new AbortController();
      upload.current = controller;
      // The recording lives only in this call: nothing else keeps a reference, so it's gone once it's been sent.
      try {
        const result = await recognitionApi.listen(recording, filename, controller.signal);
        if (alive.current) setPhase({ kind: "result", result });
      } catch (error) {
        if (!alive.current || controller.signal.aborted) return;
        // Switched off, or no service / over the daily limit (409 "unavailable"); a service error (409 "service_error") can be retried.
        const unavailable = isApiError(error) && (error.status === 403 || (error.status === 409 && error.details?.reason === "unavailable"));
        setPhase({ kind: "problem", message: listenErrorMessage(error), canRetry: !unavailable });
        if (unavailable) void queryClient.invalidateQueries({ queryKey: LISTENING_KEY });
      } finally {
        upload.current = null;
      }
    },
    [queryClient],
  );
  const recorder = useOneShotRecording(identify);
  const knownModules = useModuleNames();

  const begin = async () => {
    const support = recordingSupport({
      isSecureContext: window.isSecureContext,
      hasGetUserMedia: typeof navigator.mediaDevices?.getUserMedia === "function",
      hasMediaRecorder: typeof MediaRecorder !== "undefined",
      desktop: inDesktopApp(),
    });
    if (!support.ok) return setPhase({ kind: "problem", message: support.message, canRetry: false });
    setPhase({ kind: "starting" });
    let media: MediaStream;
    try {
      // Asked only now, after the click: the browser shows its permission prompt.
      media = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (error) {
      if (alive.current) setPhase({ kind: "problem", message: microphoneProblem(error), canRetry: true });
      return;
    }
    if (!alive.current) {
      media.getTracks().forEach((t) => t.stop());
      return;
    }
    const problem = recorder.start(media);
    setPhase(problem ? { kind: "problem", message: problem, canRetry: false } : { kind: "recording" });
  };

  const cancel = () => {
    recorder.stop(true);
    setPhase({ kind: "idle" });
  };

  if (listening.isPending) return <Skeleton className="h-24" />;
  if (listening.isError) return <ErrorState error={listening.error} title="Couldn’t check whether songs can be identified" onRetry={() => void listening.refetch()} />;
  const state = listening.data;
  if (!state.available && (phase.kind === "idle" || phase.kind === "problem")) {
    return (
      <p className="rounded-xl border bg-muted/40 p-3 text-sm text-pretty" role="status" data-testid="listen-unavailable">
        {state.reason ?? "Identifying songs isn’t available on this server."}
      </p>
    );
  }

  return (
    <div className="grid min-w-0 gap-4" data-testid="identify-song-panel">
      {(phase.kind === "idle" || phase.kind === "starting") && (
        <>
          <p className="text-sm text-muted-foreground text-pretty" data-testid="listen-explanation">
            {listenExplanation(state.services)}
          </p>
          <Button onClick={() => void begin()} disabled={phase.kind === "starting"} className="justify-self-start" data-testid="listen-start">
            {phase.kind === "starting" ? <Loader2 className="animate-spin motion-reduce:animate-none" aria-hidden /> : <Mic aria-hidden />}
            {phase.kind === "starting" ? "Waiting for the microphone…" : "Start listening"}
          </Button>
        </>
      )}
      {phase.kind === "recording" && (
        <div className="grid gap-3" data-testid="listen-recording">
          <p className="flex items-center gap-2 text-sm font-medium" role="status">
            <span className="relative flex size-2.5" aria-hidden>
              <span className="absolute inline-flex size-full animate-ping rounded-full bg-destructive/60 motion-reduce:animate-none" />
              <span className="relative inline-flex size-2.5 rounded-full bg-destructive" />
            </span>
            Listening…
          </p>
          <LevelMeter level={recorder.level} />
          <p className="text-xs tabular-nums text-muted-foreground" data-testid="listen-countdown">
            {recorder.remaining} s left. Hold your device near the music.
          </p>
          <Button variant="outline" onClick={cancel} className="justify-self-start">
            <X aria-hidden /> Cancel
          </Button>
        </div>
      )}
      {phase.kind === "identifying" && (
        <p className="flex items-center gap-2 text-sm" role="status" data-testid="listen-identifying">
          <Loader2 className="size-4 animate-spin motion-reduce:animate-none" aria-hidden /> Identifying…
        </p>
      )}
      {phase.kind === "problem" && (
        <div className="grid gap-3">
          <p className="rounded-xl border border-warning/40 bg-warning/10 p-3 text-sm text-pretty" role="alert" data-testid="listen-problem">
            {phase.message}
          </p>
          {phase.canRetry && (
            <Button variant="outline" onClick={() => setPhase({ kind: "idle" })} className="justify-self-start">
              <RotateCcw aria-hidden /> Try again
            </Button>
          )}
        </div>
      )}
      {phase.kind === "result" &&
        (phase.result.status === "matched" && phase.result.matches.length > 0 ? (
          <div className="grid gap-3" data-testid="listen-result">
            <ul className="grid gap-2" aria-label="What was heard">
              {phase.result.matches.map((m) => (
                <MatchRow key={m.key} match={m} canStream={canStream} modules={{ ...moduleNamesFromServices(state.services, phase.result.providers), ...knownModules }} />
              ))}
            </ul>
            <Button variant="ghost" size="sm" onClick={() => setPhase({ kind: "idle" })} className="justify-self-start">
              <RotateCcw aria-hidden /> Identify another
            </Button>
          </div>
        ) : (
          <div className="grid gap-3" data-testid="listen-no-match">
            <div className="grid gap-1 rounded-xl border bg-background/40 p-3">
              <p className="font-medium">Couldn’t identify it</p>
              <p className="text-sm text-muted-foreground text-pretty">Nothing matched what the microphone heard. Try again closer to the music, while it plays clearly.</p>
              {phase.result.error && <p className="text-xs text-muted-foreground break-words">{phase.result.error}</p>}
            </div>
            <Button variant="outline" onClick={() => setPhase({ kind: "idle" })} className="justify-self-start">
              <RotateCcw aria-hidden /> Try again
            </Button>
          </div>
        ))}
    </div>
  );
}

/** "Identify a song" (the microphone button in the top bar): one dialog, opened from wherever the trigger is. */
export function IdentifySongDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-md" data-testid="identify-song">
        <DialogHeader>
          <DialogTitle>Identify a song</DialogTitle>
          <DialogDescription>Find out what’s playing around you.</DialogDescription>
        </DialogHeader>
        {/* Closing the dialog unmounts this, which stops the microphone and any upload. */}
        {open && <IdentifySong />}
      </DialogContent>
    </Dialog>
  );
}

/** The trigger: a microphone button. Shown only to people who may browse the library (`library.view`). */
export function IdentifySongButton({ onClick, className }: { onClick: () => void; className?: string }) {
  const { user } = useAuth();
  if (!hasPermission(user, "library.view")) return null;
  return (
    <Button type="button" size="icon" variant="ghost" className={cn("rounded-full", className)} aria-label="Identify a song" title="Identify a song" onClick={onClick}>
      <Mic aria-hidden />
    </Button>
  );
}

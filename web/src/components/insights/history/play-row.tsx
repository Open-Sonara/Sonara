"use client";

/**
 * Sonara Insights (Phase 43), W1: one play: what, when, how long, how it ended and where it came from. "Details" has
 * everything that was recorded about it and says what wasn't.
 */
import { ChevronDown, Play } from "lucide-react";
import Link from "next/link";
import { type ReactNode, useId, useState } from "react";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import { useDataset } from "@/lib/insights/use-insights";
import type { PlayedRecording } from "@/lib/insights/w1/types";
import { codeLabel, dayText, heardText, OUTCOMES, playTime } from "@/lib/insights/w1/words";
import { cn } from "@/lib/utils";
import { LINK, placeOf } from "../listening/common";

const NOT_RECORDED = "Not recorded";

/** The words for one play's codes. */
export function usePlayWords(play: PlayedRecording) {
  const dataset = useDataset("listening");
  const outcome = play.outcome && (codeLabel(dataset, "outcome", play.outcome) ?? OUTCOMES[play.outcome]);
  return {
    outcome,
    startedBy: codeLabel(dataset, "source_kind", play.source_kind),
    quality: codeLabel(dataset, "quality", play.quality),
    network: codeLabel(dataset, "network", play.network),
    contextKind: play.context && codeLabel(dataset, "context_type", play.context.type),
  };
}

export interface PlayRowProps {
  play: PlayedRecording;
  zone: string;
  onPlay?: () => void;
  /** What can be done with the play, under its details. */
  actions?: ReactNode;
  id?: string;
  /** What everything in the list was played on, so a row only says it when it's another one. */
  device?: string | null;
}

export function PlayRow({ play, zone, onPlay, actions, id, device }: PlayRowProps) {
  const [open, setOpen] = useState(false);
  const region = useId();
  const words = usePlayWords(play);
  const time = playTime(play, zone);
  const { context } = play;
  const from = context?.label ?? null;
  const whole = play.outcome === "completed";
  const heard = whole ? null : heardText(play);
  const said = [whole ? null : words.outcome, words.outcome ? heard?.replace(/^Heard /, "") : heard, play.client?.label === device ? null : play.client?.label, play.imported_from && `From ${play.imported_from.label}`].filter(Boolean);
  return (
    <li id={id} tabIndex={id ? -1 : undefined} className="grid min-w-0 rounded-lg outline-none focus-visible:ring-2 focus-visible:ring-ring focus:bg-accent/60" data-testid="play-row" data-outcome={play.outcome ?? undefined}>
      <div className="flex min-w-0 items-center gap-3 px-2 py-1.5 max-sm:gap-2 @max-2xs:flex-wrap @max-2xs:gap-y-0">
        <span className={cn("w-14 shrink-0 text-xs @max-2xs:w-full text-muted-foreground tabular-nums", play.time_precision === "day" && "text-[0.7rem] leading-tight")}>{time}</span>
        <Artwork src={play.image} size={64} className="size-10 shrink-0 max-[22rem]:hidden" sizes="40px" />
        <div className="grid min-w-0 flex-1 gap-x-4 @xl:grid-cols-[minmax(0,1fr)_fit-content(60%)] @xl:items-center">
          <div className="grid min-w-0">
            {play.track_id ? (
              <Link href={`/tracks/${play.track_id}`} className={`truncate text-left text-sm font-medium ${LINK}`} dir="auto" title={play.title}>
                {play.title}
              </Link>
            ) : (
              <span className="truncate text-left text-sm font-medium" dir="auto" title={play.title}>
                {play.title}
              </span>
            )}
            <span className="truncate text-left text-xs text-muted-foreground" dir="auto">
              {[play.artist ?? "Unknown artist", play.track_id ? null : "Not in your library"].filter(Boolean).join(" · ")}
            </span>
          </div>
          {said.length > 0 && <span className="text-xs text-pretty wrap-anywhere text-muted-foreground tabular-nums @xl:text-right">{said.join(" · ")}</span>}
        </div>
        <div className="flex shrink-0 items-center">
          {onPlay && (
            <Button variant="ghost" size="icon-sm" className="rounded-full" aria-label={`Play ${play.title}`} onClick={onPlay}>
              <Play fill="currentColor" aria-hidden />
            </Button>
          )}
          <Button variant="ghost" size="icon-sm" className="rounded-full" aria-label={`Details of ${play.title}, ${time}`} aria-expanded={open} aria-controls={open ? region : undefined} onClick={() => setOpen(!open)}>
            <ChevronDown className={cn("transition-transform motion-reduce:transition-none", open && "rotate-180")} aria-hidden />
          </Button>
        </div>
      </div>
      {open && (
        <div id={region} className="mx-2 mb-2 grid gap-2 rounded-lg bg-muted/50 p-3 text-xs sm:ml-16" data-testid="play-details">
          <dl className="grid gap-x-6 gap-y-1.5 sm:grid-cols-2">
            <Fact label="Started">{play.time_precision === "day" ? `${dayText(play.day)}, the time isn’t known` : `${dayText(play.day)}, ${time}`}</Fact>
            <Fact label="Album">{play.album}</Fact>
            <Fact label="Heard">{heardText(play)?.replace(/^Heard /, "")}</Fact>
            <Fact label="How it ended">{words.outcome}</Fact>
            <Fact label="Played from">
              {context && (
                <>
                  {words.contextKind}
                  {from ? (
                    <>
                      {": "}
                      <ContextName type={context.type} id={context.id} label={from} />
                    </>
                  ) : context.id === null && ["playlist", "album", "artist", "collection", "blend"].includes(context.type) ? (
                    " that is gone, or that you can’t open"
                  ) : null}
                </>
              )}
            </Fact>
            <Fact label="Started by">{words.startedBy}</Fact>
            <Fact label="Device or app">{play.client?.label}</Fact>
            <Fact label="Delivered quality">{words.quality}</Fact>
            <Fact label="Network">{words.network}</Fact>
            <Fact label="Recorded by">{play.imported_from ? `Imported from ${play.imported_from.label}` : "Sonara"}</Fact>
          </dl>
          {!play.counted && <p className="text-muted-foreground">Too short to count as a play.</p>}
          {actions && <div className="flex flex-wrap gap-2">{actions}</div>}
        </div>
      )}
    </li>
  );
}

function ContextName({ type, id, label }: { type: string; id: string | null; label: string }) {
  const href = placeOf(type, id);
  return href ? (
    <Link href={href} className={`underline underline-offset-2 ${LINK}`} dir="auto">
      {label}
    </Link>
  ) : (
    <span dir="auto">{label}</span>
  );
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  const known = children !== null && children !== undefined && children !== "" && children !== false;
  return (
    <div className="flex min-w-0 gap-2">
      <dt className="w-28 shrink-0 text-muted-foreground">{label}</dt>
      <dd className={cn("min-w-0 break-words", !known && "text-muted-foreground")}>{known ? children : NOT_RECORDED}</dd>
    </div>
  );
}

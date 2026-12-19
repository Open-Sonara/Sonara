"use client";

/** Sonara Insights (Phase 43), W1: the overview's numbers: the large ones, and the three lists of the others. */
import { ArrowDown, ArrowRight, ArrowUp, Plus } from "lucide-react";
import { ExplainButton } from "@/components/insights/methodology";
import type { ListeningFigure } from "@/lib/insights/w1/types";
import { changeWords, plays, UNKNOWN, valueText } from "@/lib/insights/w1/words";
import type { FigureGroup } from "@/lib/insights/w1/overview";
import { formatCount } from "@/lib/stats/stats";
import { cn } from "@/lib/utils";
import { type Asked, coverageText, Named, NUMBER } from "../listening/common";

const ARROWS = { up: ArrowUp, down: ArrowDown, same: ArrowRight, new: Plus };

/** "↑ Up 12% from 10 h". More isn't better than less here, so it has no color. */
export function FigureChange({ figure, className }: { figure: Pick<ListeningFigure, "key" | "unit" | "value" | "previous" | "change" | "percent" | "new">; className?: string }) {
  const change = changeWords(figure, figure.unit, figure.key);
  if (!change) return null;
  const Arrow = ARROWS[change.direction];
  return (
    <span className={cn("inline-flex flex-wrap items-center gap-x-1", className)}>
      <Arrow className="size-3.5 shrink-0" aria-hidden />
      <span className="font-medium text-foreground">{change.text}</span>
      {change.from && <span>{change.from}</span>}
    </span>
  );
}

/** A number that opens the question behind it; plain text where there is none. */
function Opens({ figure, text, onAsk, className }: { figure: ListeningFigure; text: string; onAsk: (asked: Asked) => void; className?: string }) {
  const { question, value } = figure;
  if (!question || value === null) return <span className={className}>{text}</span>;
  return (
    <button type="button" className={cn(NUMBER, "min-h-6 text-left", className)} onClick={() => onAsk({ title: figure.label, question, about: figure.note })} aria-label={`${figure.label}: ${text}. Show what is behind it`}>
      {text}
    </button>
  );
}

/** Listening time large, and under it how much music that was. */
export function Lead({ figures, onAsk }: { figures: ListeningFigure[]; onAsk: (asked: Asked) => void }) {
  const [first, ...others] = figures;
  if (!first) return null;
  return (
    <div className="grid content-start gap-5" data-testid="insights-lead">
      <dl className="grid gap-1" data-testid={`insights-total-${first.key}`}>
        <dt className="flex items-center gap-1 text-sm text-muted-foreground">
          {first.label}
          <ExplainButton term={first.definition} label={first.label} />
        </dt>
        <dd className="text-3xl leading-tight font-semibold tracking-tight break-words tabular-nums md:text-4xl">
          <Opens figure={first} text={first.value === null ? UNKNOWN : valueText(first.value, first.unit, first.key, first.label)} onAsk={onAsk} />
        </dd>
        <dd className="grid gap-0.5 text-sm text-muted-foreground">
          <FigureChange figure={first} />
          {first.coverage && <span className="text-xs text-pretty">{coverageText(first.coverage)}</span>}
          {first.note && <span className="text-xs text-pretty">{first.note}</span>}
        </dd>
      </dl>
      <dl className="grid gap-4 @2xs:grid-cols-3">
        {others.map((f) => (
          <div key={f.key} className="grid min-w-0 content-start gap-0.5" data-testid={`insights-total-${f.key}`}>
            <dt className="flex items-center gap-0.5 text-xs text-muted-foreground">
              <span className="min-w-0 text-pretty">{f.label}</span>
              <ExplainButton term={f.definition} label={f.label} />
            </dt>
            <dd className="text-lg leading-7 font-semibold break-words tabular-nums">
              <Opens figure={f} text={valueText(f.value, f.unit, f.key, f.label)} onAsk={onAsk} />
            </dd>
            <dd className="text-xs text-muted-foreground">
              <FigureChange figure={f} />
            </dd>
          </div>
        ))}
      </dl>
    </div>
  );
}

/** Figures that are about somebody or something: its name, with its plays, or the length of the session. */
const NAMED = new Set(["favorite_artist", "favorite_track", "most_active_day", "longest_session", "top_hour"]);

function Value({ figure, onAsk }: { figure: ListeningFigure; onAsk: (asked: Asked) => void }) {
  const { about, key } = figure;
  const counted = key === "favorite_artist" || key === "favorite_track";
  const text = counted && typeof figure.value === "number" ? plays(figure.value) : valueText(figure.value, figure.unit, key, figure.label);
  if (!NAMED.has(key) || !about) return <Opens figure={figure} text={text} onAsk={onAsk} />;
  return (
    <span className="grid justify-items-end">
      <Named entity={figure.entity} name={about} className="line-clamp-2 min-h-6 max-w-full break-words" />
      <span className="text-xs font-normal text-muted-foreground">
        {key === "favorite_track" && about.detail && <span dir="auto">by {about.detail}, </span>}
        <Opens figure={figure} text={text} onAsk={onAsk} />
        {key === "most_active_day" && about.detail && `, ${about.detail}`}
      </span>
    </span>
  );
}

function details(figure: ListeningFigure): string[] {
  const { key, about, previous_about: before, coverage, note } = figure;
  const out: string[] = [];
  if ((key === "streak" || key === "longest_streak") && about) out.push(about.detail ? `${about.label} to ${about.detail}` : about.label);
  if (NAMED.has(key) && before && before.id !== about?.id) out.push(`Before: ${before.label}`);
  if (figure.basis === "estimated") out.push("Estimated");
  if (coverage) out.push(coverageText(coverage));
  if (note) out.push(note);
  return out;
}

/** `wide`: where two lists stand side by side, the third goes under both, in two columns. */
export function Figures({ group, days, wide = false, onAsk }: { group: FigureGroup; days: number; wide?: boolean; onAsk: (asked: Asked) => void }) {
  const id = `insights-group-${group.key}`;
  return (
    <section aria-labelledby={id} className={cn("grid min-w-0 content-start gap-2", wide && "@xl:@max-4xl:col-span-2")} data-testid={id}>
      <h3 id={id} className="text-sm font-semibold">
        {group.title}
      </h3>
      <dl className={cn("grid content-start", wide && "@xl:@max-4xl:grid-cols-2 @xl:@max-4xl:gap-x-10")}>
        {group.figures.map((f) => {
          const said = details(f);
          const of = f.key === "active_days" ? `of ${formatCount(days)} ${days === 1 ? "day" : "days"}` : null;
          // The change of a favorite's plays would compare two different artists.
          const change = !NAMED.has(f.key) && changeWords(f, f.unit, f.key) !== null;
          return (
            <div key={f.key} className="grid grid-cols-[minmax(0,1fr)_minmax(0,auto)] content-start items-start gap-x-3 border-t py-2" data-testid={`figure-${f.key}`}>
              <dt className="flex min-h-6 min-w-0 items-center gap-0.5 text-sm text-muted-foreground">
                <span className="min-w-0">{f.label}</span>
                <ExplainButton term={f.definition} label={f.label} />
              </dt>
              <dd className="max-w-full min-w-0 text-right text-sm leading-6 font-semibold tabular-nums">
                <Value figure={f} onAsk={onAsk} />
              </dd>
              {(change || of) && (
                <dd className="col-span-2 flex flex-wrap items-center gap-x-2 text-xs text-muted-foreground">
                  {change && <FigureChange figure={f} />}
                  {of && <span>{of}</span>}
                </dd>
              )}
              {said.map((line) => (
                <dd key={line} className="col-span-2 text-left text-xs text-pretty break-words text-muted-foreground" dir="auto">
                  {line}
                </dd>
              ))}
            </div>
          );
        })}
      </dl>
    </section>
  );
}

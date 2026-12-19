"use client";

/**
 * Sonara Insights (Phase 43), W1: a session drawn in time: every song where it was and as wide as it was heard, as high as
 * its energy where the sound was analysed, hatched where it wasn't. Skipped songs have a line on top. A song leads to its
 * row in the list.
 */
import { useMemo } from "react";
import { type ChartData, formatValue } from "@/lib/insights/chart";
import type { SessionAnswer } from "@/lib/insights/w1/types";
import { stripOf, stripTicks } from "@/lib/insights/w1/strip";
import { heardText, OUTCOMES } from "@/lib/insights/w1/words";
import { clockTime } from "@/lib/timemachine/sessions";
import { ChartFrame } from "../charts";
import { PatternDefs, usePatternId } from "../charts/patterns";
import { type Mark, Plot, usePlotSize } from "../charts/plot";

const HEIGHT = 170;
const TEXT = 11;

export function SessionTimeline({ session, zone, onSelect }: { session: SessionAnswer; zone: string; onSelect?: (index: number) => void }) {
  const [ref, size] = usePlotSize(HEIGHT);
  const pattern = usePatternId();
  const { plays } = session;
  const energies = session.energy.points.map((p) => p.energy);
  const analysed = energies.some((e) => e !== null);
  const text = TEXT * size.scale;
  const { strip, marks, ticks, floor } = useMemo(() => {
    const { started_at: start, ended_at: end } = session.session;
    const made = stripOf(plays, energies, start, end);
    const room = size.width;
    const bottom = size.height - text - 8;
    const top = 8;
    const x = (ms: number) => (ms / made.length) * room;
    const boxes = made.plays.map((p) => {
      const w = Math.max(2, x(p.to) - x(p.from) - 1);
      const h = p.energy === null ? (bottom - top) * (analysed ? 0.35 : 0.6) : Math.max(3, (bottom - top) * p.energy);
      return { x: Math.min(x(p.from), room - 2), y: bottom - h, w, h };
    });
    const list: Mark[] = made.plays.map((p, i) => ({
      row: 0,
      col: i,
      box: { ...boxes[i], y: top, h: bottom - top },
      tip: {
        title: `${clockTime(p.play.started_at, zone)} ${p.play.title}`,
        rows: [
          { value: p.play.artist ?? "Unknown artist" },
          { label: "Energy", value: p.energy === null ? "Not analysed" : `${formatValue(p.energy * 100, "score", { noun: false })} of 100` },
          ...(heardText(p.play) ? [{ value: heardText(p.play)! }] : [{ value: "How long it was heard isn’t known" }]),
        ],
        notes: p.play.outcome && p.play.outcome !== "completed" ? [OUTCOMES[p.play.outcome]] : [],
      },
      choose: onSelect ? { series: { key: "plays", label: "Plays", points: [] }, point: { key: String(i), label: p.play.title, value: null }, label: p.play.title, drill: null } : undefined,
    }));
    const times = stripTicks(start, made.length, Math.floor(room / (52 * size.scale))).map((t) => ({ x: x(t), text: clockTime(new Date(new Date(start).getTime() + t).toISOString(), zone) }));
    return { strip: made.plays.map((p, i) => ({ ...p, box: boxes[i] })), marks: list, ticks: times, floor: bottom };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `energies` is made from the session
  }, [session, size.width, size.height, size.scale, zone, analysed, text]);

  const { outcomes, energy } = session;
  const trend = energy.trend === "rising" ? "rises" : energy.trend === "falling" ? "falls" : energy.trend === "steady" ? "stays about the same" : null;
  const summary = `${plays.length} songs in order${analysed && trend ? `; the energy ${trend} over the session` : ""}. ${outcomes.completed} heard to the end, ${outcomes.partial} partly, ${outcomes.skipped} skipped.`;
  // The table under the drawing: every song with its energy.
  const data: ChartData = {
    axis: "ordinal",
    unit: "score",
    valueLabel: "Energy",
    pointLabel: "Song",
    additive: false,
    missingLabel: "Not analysed",
    series: [{ key: "energy", label: "Energy", points: plays.map((p, i) => ({ key: String(i), label: clockTime(p.started_at, zone), longLabel: `${clockTime(p.started_at, zone)} ${p.title}`, value: energies[i] === null || energies[i] === undefined ? null : Math.round(energies[i]! * 1000) / 10 })) }],
  };
  const known = energy.coverage;
  return (
    <ChartFrame
      type="timeline"
      // A session without any analysed song is still drawn: the frame only looks at whether there are values.
      data={analysed ? data : { ...data, series: [{ ...data.series[0], points: data.series[0].points.map((p) => ({ ...p, value: 0 })) }] }}
      table={analysed}
      title={analysed ? "The session, song by song, with its energy" : "The session, song by song"}
      description={analysed ? `Higher is more energetic, estimated from the sound.${known.known < known.total ? ` Known for ${known.known} of ${known.total} plays.` : ""}` : "None of these songs were analysed, so their energy isn’t known."}
      summary={summary}
      height={HEIGHT}
      testId="session-timeline"
    >
      {(ids) => (
        <>
          <Plot frame={ref} size={size} marks={marks} title="The session, song by song" describedBy={ids.summary} along="x" onSelect={onSelect ? (s) => onSelect(Number(s.point.key)) : undefined}>
            {(active) => (
              <>
                <PatternDefs id={pattern} />
                <line x1={0} x2={size.width} y1={floor + 0.5} y2={floor + 0.5} stroke="var(--ins-base)" />
                {strip.map((p, i) => (
                  <g key={p.play.id} data-testid="strip-play" data-outcome={p.play.outcome ?? undefined}>
                    {p.energy === null ? (
                      <rect x={p.box.x} y={p.box.y} width={p.box.w} height={p.box.h} rx={2} fill={`url(#${pattern}-missing)`} stroke="var(--ins-quiet)" strokeWidth={0.75} />
                    ) : (
                      <rect x={p.box.x} y={p.box.y} width={p.box.w} height={p.box.h} rx={2} fill="var(--ins-one)" opacity={active === null || active === i ? 1 : 0.55} />
                    )}
                    {p.play.outcome === "skipped" && <rect x={p.box.x} y={p.box.y - 5} width={Math.max(4, p.box.w)} height={2.5} rx={1} fill="var(--ins-ink)" />}
                  </g>
                ))}
                {ticks.map((t) => (
                  <text key={t.x} x={t.x} y={size.height - 3} textAnchor={t.x < 18 ? "start" : t.x > size.width - 18 ? "end" : "middle"} fontSize={text} fill="var(--ins-ink-quiet)">
                    {t.text}
                  </text>
                ))}
              </>
            )}
          </Plot>
          <ul className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground" aria-label="Legend">
            {outcomes.skipped > 0 && (
              <li className="flex items-center gap-1.5">
                <span className="h-0.5 w-3 rounded bg-foreground" aria-hidden /> Skipped
              </li>
            )}
            {analysed && strip.some((p) => p.energy === null) && (
              <li className="flex items-center gap-1.5">
                <svg width="12" height="12" aria-hidden focusable="false">
                  <PatternDefs id={`${pattern}-l`} />
                  <rect width="12" height="12" rx="2" fill={`url(#${pattern}-l-missing)`} />
                </svg>
                Not analysed
              </li>
            )}
          </ul>
        </>
      )}
    </ChartFrame>
  );
}

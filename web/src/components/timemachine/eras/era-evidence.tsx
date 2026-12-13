"use client";

/**
 * Sonara Time Machine (Phase 41), W3: what an era rests on, from its measured signals only: how its name was chosen,
 * what changed when it began, Sonara's measured statements (each labelled measured or estimated), the windows it
 * spans and its top artists, genres and release decades. Nothing here is about the person's life.
 */
import { ShareBars } from "@/components/timemachine/story/share-bars";
import { ToneBadge } from "@/components/ui/tone-badge";
import { BASIS_LABELS, changeSignals, ERA_WINDOW_LABELS, percent, SIGNAL_LABELS, signalTop, titleBasisText, type Era, type SignalDistribution } from "@/lib/timemachine/eras";
import { countLabel, formatListening } from "@/lib/timemachine/format";

function Distribution({ title, dist, testId }: { title: string; dist: SignalDistribution | undefined; testId: string }) {
  const top = signalTop(dist, 6);
  if (top.length === 0) return null;
  return (
    <section className="grid content-start gap-2" aria-labelledby={`${testId}-title`}>
      <h4 id={`${testId}-title`} className="text-sm font-semibold">
        {title}
      </h4>
      <ShareBars label={`${title} by share of plays`} items={top.map((v) => ({ key: v.key, label: v.label ?? v.key, share: v.share }))} />
      {typeof dist?.coverage === "number" && dist.coverage < 0.995 && <p className="text-xs text-muted-foreground">Known for {percent(dist.coverage)} of its plays.</p>}
    </section>
  );
}

/** Short facts about an era's measurements ("Rests on 6 quarters", "1,234 plays"…). */
export function eraFacts(era: Pick<Era, "signals">): { label: string; value: string }[] {
  const s = era.signals ?? {};
  const facts: { label: string; value: string }[] = [];
  if (typeof s.windows === "number" && s.window) facts.push({ label: "Rests on", value: `${s.windows.toLocaleString("en-US")} ${s.windows === 1 ? ERA_WINDOW_LABELS[s.window].replace(/s$/, "") : ERA_WINDOW_LABELS[s.window]}` });
  if (typeof s.plays === "number") facts.push({ label: "Plays", value: s.plays.toLocaleString("en-US") });
  if (typeof s.listened_ms === "number") facts.push({ label: "Listening time", value: formatListening(s.listened_ms) });
  if (typeof s.active_days === "number") facts.push({ label: "Days with listening", value: s.active_days.toLocaleString("en-US") });
  if (typeof s.repeat_share === "number") facts.push({ label: "Repeat listening", value: percent(s.repeat_share) });
  if (typeof s.discovery_rate === "number") facts.push({ label: "First known listens per play", value: percent(s.discovery_rate, 1) });
  if (typeof s.artist_diversity === "number") facts.push({ label: "Artist variety (0–1)", value: s.artist_diversity.toFixed(2) });
  if (typeof s.intensity === "number") facts.push({ label: "Plays per active day", value: s.intensity.toFixed(1) });
  return facts;
}

export function EraEvidence({ era }: { era: Era }) {
  const s = era.signals ?? {};
  const basis = titleBasisText(era);
  const changes = changeSignals(era);
  const summary = s.summary ?? [];
  const facts = eraFacts(era);
  const empty = !basis && changes.length === 0 && summary.length === 0 && facts.length === 0 && !s.top_artists && !s.genres;
  if (empty) {
    return <p className="text-sm text-muted-foreground">Sonara has no measurements for this era any more: the listening history it rested on was deleted. Your name and days for it were kept.</p>;
  }
  return (
    <div className="grid min-w-0 gap-5" data-testid="timemachine-era-evidence">
      {basis && <p className="text-sm">{basis}.</p>}
      {era.origin === "user" && <p className="text-sm text-muted-foreground">You named this era. Its measurements are taken over the days you chose.</p>}
      {summary.length > 0 && (
        <ul className="grid gap-1.5" aria-label="Measured statements">
          {summary.map((line, i) => (
            <li key={i} className="flex flex-wrap items-baseline gap-2 text-sm">
              <ToneBadge tone="neutral" className="py-0">
                {BASIS_LABELS[line.basis] ?? line.basis}
              </ToneBadge>
              <span>{line.text}</span>
            </li>
          ))}
        </ul>
      )}
      {changes.length > 0 && (
        <p className="text-sm text-muted-foreground">
          When it began, what changed most: {changes.map((c) => `${SIGNAL_LABELS[c.signal] ?? c.signal}${c.basis === "estimated" ? " (estimated)" : ""}`).join(", ")}.
        </p>
      )}
      {s.change === null && era.origin === "detected" && <p className="text-sm text-muted-foreground">It starts after a gap in your history, or where your history starts.</p>}
      {facts.length > 0 && (
        <dl className="grid grid-cols-1 gap-x-6 gap-y-3 text-sm min-[420px]:grid-cols-2 lg:grid-cols-4">
          {facts.map((f) => (
            <div key={f.label} className="grid gap-0.5">
              <dt className="text-muted-foreground">{f.label}</dt>
              <dd className="font-semibold tabular-nums">{f.value}</dd>
            </div>
          ))}
        </dl>
      )}
      <div className="grid gap-5 md:grid-cols-3">
        <Distribution title="Artists" dist={s.top_artists} testId={`era-${era.id}-artists`} />
        <Distribution title="Genres" dist={s.genres} testId={`era-${era.id}-genres`} />
        <Distribution title="Release decades" dist={s.release_decades} testId={`era-${era.id}-decades`} />
      </div>
      {(s.estimated?.length ?? 0) > 0 && <p className="text-xs text-muted-foreground">Moods and audio features are estimates from audio analysis.</p>}
      {typeof s.hidden === "number" && s.hidden > 0 && <p className="text-xs text-muted-foreground">{countLabel(s.hidden, "play")} of recordings your account can’t access aren’t shown.</p>}
    </div>
  );
}

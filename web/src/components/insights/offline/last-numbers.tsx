/** Sonara Insights (Phase 43), W1: the last numbers, for reading, where Sonara was opened without a connection. */
import { grouped } from "@/lib/insights/w1/overview";
import type { LastAnswers } from "@/lib/insights/w1/last-numbers";
import type { RankingAnswer } from "@/lib/insights/w1/types";
import { plays, UNKNOWN, valueText } from "@/lib/insights/w1/words";
import { daysText } from "@/lib/insights/w4/periods";
import { formatDateTime } from "@/lib/utils/format";

const SHOWN = 5;

function Most({ title, answer }: { title: string; answer: RankingAnswer | null }) {
  const key = answer?.answer.columns.find((c) => c.kind === "dimension")?.key;
  const rows = key ? (answer?.answer.rows ?? []).flatMap((r) => (r.keys[key] ? [{ name: r.keys[key], count: r.values.plays?.value }] : [])).slice(0, SHOWN) : [];
  if (rows.length === 0) return null;
  return (
    <section className="grid min-w-0 content-start gap-2" aria-label={title}>
      <h3 className="text-sm font-semibold">{title}</h3>
      <ol className="grid gap-1 text-sm">
        {rows.map(({ name, count }) => (
          <li key={name.id ?? name.label} className="flex min-w-0 items-baseline justify-between gap-3">
            <span className="min-w-0 truncate" dir="auto">
              {name.label}
              {name.detail && <span className="text-muted-foreground">, {name.detail}</span>}
            </span>
            {typeof count === "number" && <span className="shrink-0 text-xs text-muted-foreground tabular-nums">{plays(count)}</span>}
          </li>
        ))}
      </ol>
    </section>
  );
}

export function LastNumbers({ answers: { at, overview, artists, tracks } }: { answers: LastAnswers }) {
  const { lead } = grouped(overview.figures);
  return (
    <section className="mt-10 grid min-w-0 gap-5 border-t pt-8" aria-labelledby="last-numbers" data-testid="last-numbers">
      <div className="grid gap-0.5">
        <h2 id="last-numbers" className="text-lg font-semibold tracking-tight">
          Your listening, as last seen
        </h2>
        <p className="text-sm text-pretty text-muted-foreground">
          {overview.period.label} ({daysText(overview.period.from, overview.period.to)}). These numbers are from {formatDateTime(new Date(at).toISOString())}; what you played since isn’t in them.
        </p>
      </div>
      <dl className="grid grid-cols-2 gap-4 sm:grid-cols-4">
        {lead.map((f) => (
          <div key={f.key} className="grid min-w-0 content-start gap-0.5">
            <dt className="text-xs text-pretty text-muted-foreground">{f.label}</dt>
            <dd className="text-lg font-semibold break-words tabular-nums">{f.value === null ? UNKNOWN : valueText(f.value, f.unit, f.key, f.label)}</dd>
          </div>
        ))}
      </dl>
      <div className="grid min-w-0 gap-6 sm:grid-cols-2">
        <Most title="Artists you played most" answer={artists} />
        <Most title="Tracks you played most" answer={tracks} />
      </div>
      <p className="text-xs text-pretty text-muted-foreground">Kept on this device only. Signing out deletes it.</p>
    </section>
  );
}

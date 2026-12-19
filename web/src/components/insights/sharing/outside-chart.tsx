"use client";

/**
 * Sonara Insights (Phase 43), W5: a chart others see (`ChartOut`: texts and numbers, with nothing behind them), drawn with the
 * kit: keyboard, tooltip, sentence and table like every chart in the app. It draws only what is in it and loads nothing.
 */
import { useMemo } from "react";
import { AreaChart, BarChart, CalendarHeatmap, type ChartProps, Donut, Heatmap, LineChart, Progress, RankingTable, StackedBars, Stat } from "@/components/insights/charts";
import { chartFrom } from "@/lib/insights/w5/chart";
import type { ChartOut } from "@/lib/insights/w5/types";

export function OutsideChart({ chart, title, headingLevel = 3, bare, height, className }: { chart: ChartOut; title: string } & Pick<ChartProps, "headingLevel" | "bare" | "height" | "className">) {
  const { type, data, weekStarts, numbered } = useMemo(() => chartFrom({ ...chart, title: chart.title || title }), [chart, title]);
  const props = { data, title, description: chart.subtitle || undefined, headingLevel, bare, height, className };
  switch (type) {
    case "stat": {
      const point = data.series[0]?.points[0];
      return (
        <Stat
          label={title}
          value={point?.value ?? null}
          unit={data.unit}
          {...(chart.previous.length > 0 ? { previous: point?.previous ?? null, previousLabel: data.previousLabel, percentages: chart.percentages } : {})}
          estimated={point?.estimated}
          missing={point?.missing}
          note={[chart.subtitle, ...chart.notes].filter(Boolean).join(" · ") || undefined}
          trend={chart.trend.length > 2 ? chart.trend.map((value, at) => ({ key: String(at), label: "", value })) : undefined}
          bare={bare}
          className={className}
        />
      );
    }
    case "line":
      return <LineChart {...props} weekStarts={weekStarts} />;
    case "area":
      return <AreaChart {...props} weekStarts={weekStarts} />;
    case "stacked":
      return <StackedBars {...props} weekStarts={weekStarts} />;
    case "donut":
      return <Donut {...props} />;
    case "heatmap":
      return <Heatmap {...props} weekStarts={weekStarts} />;
    case "calendar":
      return <CalendarHeatmap {...props} weekStarts={weekStarts} />;
    case "progress":
      return <Progress {...props} />;
    case "table":
      return <RankingTable {...props} numbered={numbered} />;
    case "column":
      return <BarChart {...props} orientation="vertical" weekStarts={weekStarts} />;
    default:
      return <BarChart {...props} weekStarts={weekStarts} />;
  }
}

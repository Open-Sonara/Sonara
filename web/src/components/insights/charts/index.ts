/**
 * Sonara Insights: the chart kit. SVG, no library, one look; every chart has a sentence for screen readers, arrow
 * keys, a tooltip for mouse, focus and touch, and the same numbers as a table.
 *
 * Which chart for which question (props and examples: web/docs/CHARTS.md):
 *
 *   How much, and more or less than before?            Stat          <Stat label="Listening time" value={ms} unit="ms" previous={before} />
 *   …and which way is it going, in a word's space?     Sparkline     <Sparkline points={weeks} unit="ms" label="Listening time, last 12 weeks" />
 *   How does it run over time?                         LineChart     <LineChart title="Plays per day" data={data} />
 *   …and how much is it altogether?                    AreaChart     <AreaChart title="Listening time per week" data={data} />
 *   Which is bigger? (names: lying, steps: upright)    BarChart      <BarChart title="Plays per artist" data={data} onSelect={open} />
 *   What is the total made of, step by step?           StackedBars   <StackedBars title="Plays per month and source" data={data} share />
 *   How does one whole split? (few parts)              Donut         <Donut title="Plays per source" data={data} />
 *   …into many parts?                                  Treemap       <Treemap title="Storage per artist" data={data} />
 *   Do two measures go together?                       ScatterPlot   <ScatterPlot title="Tempo and energy" data={data} />
 *   How is one measure spread?                         Histogram     <Histogram title="Tempo" data={histogramData(bpm, {…})} rangeUnit="bpm" />
 *   When in the week or the day?                       Heatmap       <Heatmap title="Hours and weekdays" data={data} />
 *   Which days of the year?                            CalendarHeatmap  <CalendarHeatmap title="2026" data={days} weekStarts="sunday" />
 *   What shape does a profile have?                    RadarChart    <RadarChart title="Audio profile" data={data} />
 *   Where does it come from and go to?                 Sankey        <Sankey title="From provider to quality" data={data} />
 *   Who comes first, and who moved?                    RankingTable  <RankingTable title="Top artists" data={data} href={page} round />
 *   When did it begin and end?                         TimelineChart <TimelineChart title="Artists over the years" data={data} />
 *   How much of the whole or the goal is there?        Progress      <Progress title="Metadata" data={data} />
 *   I have an answer of the query engine and a type:   ResultChart   <ResultChart type="line" title="Plays" result={result} />
 */
export { BarChart, type BarChartProps } from "./bar-chart";
export { CalendarHeatmap, type CalendarHeatmapProps } from "./calendar-heatmap";
export { ChartFrame, type ChartProps, type ChartState, ChartTable, Legend, type LegendEntry } from "./chart-frame";
export { Donut, type DonutProps } from "./donut";
export { Heatmap, type HeatmapProps } from "./heatmap";
export { Histogram, histogramData, type HistogramProps } from "./histogram";
export { AreaChart, LineChart, type LineChartProps } from "./line-chart";
export { Swatch } from "./patterns";
export { Progress, type ProgressProps } from "./progress";
export { RadarChart, type RadarChartProps } from "./radar-chart";
export { RankChange, type RankingSort, RankingTable, type RankingTableProps } from "./ranking-table";
export { ResultChart, type ResultChartProps } from "./result-chart";
export { Sankey, type SankeyProps } from "./sankey";
export { ScatterPlot, type ScatterPlotProps } from "./scatter-plot";
export { Sparkline, type SparklineProps } from "./sparkline";
export { StackedBars, type StackedBarsProps } from "./stacked-bars";
export { Stat, type StatProps } from "./stat";
export { TimelineChart, type TimelineChartProps } from "./timeline-chart";
export { Treemap, type TreemapProps } from "./treemap";

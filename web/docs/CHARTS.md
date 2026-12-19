# Charts

The chart kit of Sonara Insights: SVG drawn by React, no chart library. Components are in `src/components/insights/charts`, the layout and math behind them in `src/lib/insights/chart` (no React, no `next/*`, tested on its own).

```tsx
import { LineChart, ResultChart } from "@/components/insights/charts";

// From an answer of the query engine and the type somebody picked:
<ResultChart type="line" title="Plays per day" result={result} onSelect={(s) => open(s.drill)} />

// From data made by hand:
<LineChart
  title="Plays per day"
  data={{
    axis: "time",
    bucket: "day",
    unit: "plays",
    valueLabel: "Plays",
    pointLabel: "Day",
    series: [{ key: "plays", label: "Plays", points: [{ key: "2026-11-01", label: "", value: 12 }, { key: "2026-11-02", label: "", value: null }] }],
  }}
/>
```

## Which chart for which question

| Question | Chart | Example |
|----------|-------|---------|
| How much, and more or less than before? | `Stat` | `<Stat label="Listening time" value={ms} unit="ms" previous={before} previousLabel="October 2026" />` |
| …and which way is it going, in a word's space? | `Sparkline` | `<Sparkline points={weeks} unit="ms" label="Listening time, last 12 weeks" />` |
| How does it run over time? | `LineChart` | `<LineChart title="Plays per day" data={data} />` |
| …and how much is it altogether? | `AreaChart` | `<AreaChart title="Listening time per week" data={data} />` |
| Which is bigger? | `BarChart` | `<BarChart title="Plays per artist" data={data} onSelect={open} />` |
| What is the total made of, step by step? | `StackedBars` | `<StackedBars title="Plays per month and source" data={data} share />` |
| How does one whole split into a few parts? | `Donut` | `<Donut title="Plays per source" data={data} />` |
| …into many parts? | `Treemap` | `<Treemap title="Storage per artist" data={data} />` |
| Do two measures go together? | `ScatterPlot` | `<ScatterPlot title="Tempo and energy" data={data} />` |
| How is one measure spread? | `Histogram` | `<Histogram title="Tempo" rangeUnit="bpm" data={histogramData(bpm, { rangeUnit: "bpm", rangeLabel: "Tempo", unit: "tracks", valueLabel: "Tracks" })} />` |
| When in the week or the day? | `Heatmap` | `<Heatmap title="Hours and weekdays" data={data} />` |
| Which days of the year? | `CalendarHeatmap` | `<CalendarHeatmap title="2026" data={days} weekStarts="sunday" />` |
| What shape does a profile have? | `RadarChart` | `<RadarChart title="Audio profile" data={data} />` |
| Where does it come from, and where does it go? | `Sankey` | `<Sankey title="From provider to quality" data={data} />` |
| Who comes first, and who moved? | `RankingTable` | `<RankingTable title="Top artists" data={data} href={page} round />` |
| When did it begin and end? | `TimelineChart` | `<TimelineChart title="Artists over the years" data={data} />` |
| How much of the whole or the goal is there? | `Progress` | `<Progress title="Metadata" data={data} />` |

If two would do, take the plainer one: bars are read more exactly than a donut, a treemap or a radar.

## What every chart takes

| Prop | |
|------|---|
| `data` | `ChartData`, or null while there's nothing yet |
| `title` | Its name on the page and for screen readers |
| `description` | One quiet line under the title |
| `state` | `{ kind: "loading" }` (with data from before, that stays, dimmed), `{ kind: "error", error, onRetry }`, `{ kind: "not_enough", why }`, `{ kind: "stale", since, onRetry }` |
| `onSelect` | What a click, the second tap or Enter on a mark opens: `{ series, point, label, drill }` |
| `height` | Of the drawing with its legend, in px. Charts with rows (lying bars, rankings, calendars, timelines, donuts) grow with them |
| `headingLevel` | 2, 3 (default), 4, or null inside something that has a heading |
| `actions` | Buttons at the end of the title row |
| `bare` | Without the card around it |
| `emptyText` | Instead of "Nothing in this period." |

`Stat` takes its value directly (`label`, `value`, `unit`, `previous`, `previousLabel`, `missing`, `note`, `trend`, `good`, `state`, `onSelect`, `actions`). `Sparkline` takes `points`, `unit` and, when it stands alone, a `label`.

Beyond those:

| Chart | Props |
|-------|-------|
| `LineChart`, `AreaChart` | `zero` (start at 0; default except for levels such as tempo), `max` (a fixed top), `weekStarts` |
| `BarChart` | `orientation` (default: lying for names, upright for steps), `limit` (lying bars, default 15), `max`, `weekStarts` |
| `StackedBars` | `share` (every column as 100%), `weekStarts` |
| `Donut` | `centerLabel` |
| `ScatterPlot` | `zero={{ x, y }}` |
| `Histogram` | `rangeUnit` |
| `Heatmap` | `limit` (rows, default 24), `weekStarts` |
| `CalendarHeatmap` | `weekStarts`, `from` and `to` (not past today: days to come would look like gaps), `years` (drawn at first, default 3) |
| `Treemap`, `Sankey`, `TimelineChart` | `limit` (default 24, 8 per step, 40) |
| `RadarChart` | `max` |
| `RankingTable` | `href`, `rows` (default 10), `round`, `numbered`, `sort` with `onSort` for sorting by the server |
| `Progress` | `rows` (default 12) |
| `ResultChart` | `type`, `result`, `options` (`metric`, `absent`, `previousLabel`, `warnings`), `weekStarts`, `rangeUnit`, `href` |

## The data

`ChartData` (`src/lib/insights/chart/types.ts`) is one shape for all of them:

- **`axis`**: `time` (with `bucket`), `ordinal` (steps in order: hours, ranges) or `category` (names).
- **`series`**: each with `points`. Give a series its `slot` (1–7) when people can filter the others away, so its color stays.
- **A point**: `key`, `label` (empty on a time axis: the date is written from the key), `longLabel`, `value`, `previous`, `missing`, `estimated`, `note`, `drill`. Time keys are `2026`, `2026-Q4`, `2026-11`, `2026-11-03` (also the first day of a week) and `2026-11-03T21:00+01:00`.
- **`null` is not 0.** A missing value is a gap, hatched and named, and `missing` says why. A missing step of a time axis is filled in as missing too.
- **`previous`** is the same thing in the earlier period (`previousLabel`). Leave it out when nothing is compared; null when it isn't known. Sums are compared only when it's known for every value in them.
- **`notes`**: what the numbers rest on, in words, under the chart.
- **`additive`**: whether values may be added up ("Other", totals). By default the unit decides: plays, time and bytes do, shares and averages don't.

Units are in `units.ts`: `count` and everything countable (`plays`, `tracks`, `days`…), `ms`, `share` (0–1), `percent` and `score` (0–100), `ratio`, `bytes`, `bytes_per_second`, `money:EUR`, `bpm`, `lufs`, `hz`, `kbps`, `rating`, `year`, `date`. An unknown unit shows the plain number.

## Answers of the query engine

`fromResult(result, { type })` gives `{ ok: true, data }` or `{ ok: false, reason }`. It picks the axes by what the columns are, and refuses what a type can't show truthfully: parts of a whole from a rate or from a grouping where one play counts several times, two units on one axis, more series than can be told apart. The reason is a sentence for the person. `chartTypesFor(result)` says it for every type, for a list to pick from. `ResultChart` does both and draws the chart or the reason.

## What the kit does by itself

- **Too much to draw.** Lines keep their peaks with 400 of their points, bars gather days into weeks, months or years, names beyond the limit become "Other" where they add up, scattered points become dots by how many they are. The chart says so under the drawing and in its sentence, and the table has every value.
- **Keyboard.** One tab stop; arrows, Home, End, Page Up and Page Down move between the marks, Enter opens one, Escape puts the tooltip away. Over time they start at the latest value. `data-arrow-nav` keeps the keys from the player.
- **Screen readers.** A name, one sentence about the whole chart, each mark as it's reached, and every value under "Show as a table".
- **Touch.** The first tap shows a value, the second opens it. Dragging up and down still scrolls.
- **Not by color alone.** Estimates are striped or dotted, gaps are hatched, the earlier period is dashed or stands behind, scattered groups have their own shapes, changes have words and arrows. Marks have at least 3:1 against the card with every accent.
- **High contrast, forced colors, print, reduced motion** are covered in `charts.css`.

## Adding a chart

Put its geometry into `lib/insights/chart` as a pure function with tests. Draw inside `ChartFrame` (title, states, sentence, legend, table) and `Plot` (keyboard, pointer, tooltip), with colors from `seriesColors` and patterns from `patterns.tsx`. Then add it to `CASES` in `charts.test.tsx`, which draws every chart with ordinary data, one point, nothing, 5,000 points, a fall and gaps, and runs axe on it.

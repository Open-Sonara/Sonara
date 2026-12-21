"use client";

/**
 * Sonara Insights (Phase 43), `/insights/server`: whether this server keeps up: its parts, how many streams it serves at the
 * same time, conversions, background work, queues, caches and the Visualizer’s failures. About the machine, never about who
 * listens to what.
 */
import { UsageBar } from "@/components/settings/storage/storage-parts";
import { HealthBadge } from "@/components/ui/health-badge";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { hasAny, withMetrics } from "@/lib/insights/w3/answers";
import type { ServerPage, ServerPart } from "@/lib/insights/w3/types";
import type { InsightsResult } from "@/lib/insights/types";
import { plural } from "@/lib/insights/w3/words";
import { formatDateTime } from "@/lib/utils/format";
import { Chart, KeyNumbers, numbersOf, Quiet, Reasons, SectionBody, SectionPart, StackedMeasures, TextLink, Warnings } from "../w3/parts";
import { CourseChart, PeriodPage, type PeriodPageContext, Ways } from "../w3/period-page";

type Context = PeriodPageContext<"server">;
type Data<K extends keyof ServerPage> = ServerPage[K] extends { data: infer T } ? NonNullable<T> : never;

export function ServerInsights() {
  return (
    <PeriodPage
      page="server"
      dataset="server"
      title="Server"
      name="the server’s numbers"
      description="Whether this server keeps up with streams, conversions and its work in the background."
      manage={{ href: "/settings/system", label: "Open System status" }}
    >
      {(context) => (
        <>
          <div className="grid min-w-0 grid-cols-1 gap-4">
            <Health {...context} />
            <Streams {...context} />
          </div>
          <Conversions {...context} />
          <Tasks {...context} />
          <Queues {...context} />
          <Caches {...context} />
          <Visualizer {...context} />
        </>
      )}
    </PeriodPage>
  );
}

/** One line while everything runs; System status has the rest. */
function Health({ data, retry }: Context) {
  return (
    <SectionBody section={data.health} title="the state of the server" onRetry={retry}>
      {(parts) => {
        const troubled = parts.filter((p) => p.status !== "ok");
        if (troubled.length === 0)
          return (
            <p className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm" data-testid="server-health">
              <HealthBadge status="ok" />
              <span className="text-muted-foreground">{new Intl.ListFormat("en", { type: "conjunction" }).format(parts.map((p) => p.label))} are running.</span>
            </p>
          );
        return (
          <ul className="min-w-0 divide-y rounded-2xl border bg-card px-4 md:px-5" aria-label="Parts of the server that have a problem" data-testid="server-health">
            {troubled.map((p) => (
              <Troubled key={p.key} part={p} />
            ))}
          </ul>
        );
      }}
    </SectionBody>
  );
}

const WITHOUT: Record<string, string> = {
  database: "Without it, nothing can be read or saved.",
  redis: "Without it, background work doesn’t start, and live updates stop.",
  workers: "Without them, scans, conversions and downloads wait, and Sonara’s counts fall behind.",
  scheduler: "Without it, nothing starts by itself, and the numbers on this page have gaps.",
};

function Troubled({ part }: { part: ServerPart }) {
  return (
    <li className="flex min-w-0 items-start justify-between gap-4 py-3 text-sm">
      <div className="grid min-w-0 gap-0.5">
        <span className="font-medium">{part.label}</span>
        <span className="text-pretty break-words text-muted-foreground">
          {part.detail && `${part.detail.replace(/\.$/, "")}. `}
          {part.last_heartbeat_at && `Last seen ${formatDateTime(part.last_heartbeat_at)}. `}
          {WITHOUT[part.key]}
        </span>
      </div>
      <HealthBadge status={part.status} className="min-h-6 shrink-0" />
    </li>
  );
}

function Streams({ data, retry, details }: Context) {
  return (
    <SectionBody section={data.streams} title="the streams" onRetry={retry}>
      {({ now, total, over_time, by_scope }) => {
        const remote = by_scope.rows.find((r) => r.keys.scope.id === "remote")?.values.streams_peak?.value;
        return (
          <div className="grid min-w-0 grid-cols-1 gap-4">
            <KeyNumbers
              testId="server-numbers"
              items={[
                { key: "now", label: "Streams right now", value: now?.streams ?? null, unit: "count", note: now && now.remote > 0 ? `${now.remote} of them away from home` : undefined },
                ...numbersOf(total, ["streams_peak", "streams_average"], {
                  labels: { streams_average: "On average" },
                  notes: { streams_peak: typeof remote === "number" && remote > 0 ? `At most ${remote} away from home` : undefined },
                  href: (m) => (m === "streams_peak" ? details.href("streams", null, { all: true }) : null),
                }),
              ]}
            />
            <Warnings result={total} />
            <CourseChart result={over_time} metrics={["streams_peak", "streams_average"]} param="streams" title={(m) => `${m} over time`} headingLevel={3} />
          </div>
        );
      }}
    </SectionBody>
  );
}

const brief = (result: InsightsResult) => withMetrics(result, ["transcodes", "transcode_failures", "transcode_hits", "transcode_time"], { transcode_failures: "Failed", transcode_hits: "Reused", transcode_time: "Time for one" });

function Conversions({ data, retry, details }: Context) {
  return (
    <>
      <SectionPart
        title="Conversions"
        testId="server-conversions"
        description="Files that were turned into another format or quality because a player, or somebody’s setting, asked for it."
        section={data.conversions}
        name="the conversions"
        onRetry={retry}
      >
        {({ total, over_time }) => (
          <>
            <KeyNumbers
              testId="conversion-numbers"
              again
              items={numbersOf(total, ["transcodes", "transcode_success_rate", "transcode_time", "transcode_hit_rate"], {
                labels: { transcode_success_rate: "Worked", transcode_time: "Time for one", transcode_hit_rate: "Cache hit rate" },
                good: { transcode_success_rate: "up", transcode_time: "down", transcode_hit_rate: "up" },
                href: (m) => (m === "transcodes" ? details.href("conversions", null, { all: true }) : null),
              })}
            />
            <Warnings result={total} />
            <StackedMeasures result={withMetrics(over_time, ["transcodes", "transcode_hits"], { transcodes: "Converted", transcode_hits: "Reused from the cache" })} title="Conversions over time" height={220} />
          </>
        )}
      </SectionPart>
      {data.conversions.data && (
        <Ways<Data<"conversions">>
          title="What was converted"
          testId="server-conversions-by"
          section={data.conversions}
          name="what was converted"
          onRetry={retry}
          param="converted"
          metric="transcodes"
          type="table"
          ways={[
            { value: "codec", label: "Format", result: (d) => brief(d.by_codec) },
            { value: "kind", label: "Kind", result: (d) => brief(d.by_kind) },
          ]}
          chartTitle={(w) => (w.value === "codec" ? "Conversions by format" : "Conversions by kind")}
          open={{ of: "conversions", home: "server" }}
        />
      )}
    </>
  );
}

const TASKS = { tasks: "Tasks", task_failures: "Failed", task_retries: "Tried again", task_success_rate: "Worked", task_time: "Time for one" };
const GOOD = { task_success_rate: "up", task_failures: "down", task_retries: "down" } as const;

function Tasks({ data, retry, details }: Context) {
  return (
    <>
      <SectionPart title="Work in the background" testId="server-tasks" description="Scans, analyses, downloads, backups and everything else that happens while nobody waits for it." section={data.tasks} name="the background work" onRetry={retry}>
        {({ total, over_time, failing_now }) => (
          <>
            {failing_now.length > 0 && (
              <Reasons
                label="Scheduled tasks whose last run failed"
                items={failing_now.map((t) => ({ key: t.task, label: t.label, advice: "It failed the last time it ran. The server’s log says why.", count: t.last_run_at ? formatDateTime(t.last_run_at) : "Not known when" }))}
              />
            )}
            <KeyNumbers
              testId="task-numbers"
              again
              items={numbersOf(total, ["task_success_rate", "tasks", "task_failures", "task_time"], {
                labels: TASKS,
                good: GOOD,
                href: (m) => (m === "tasks" ? details.href("tasks", null, { all: true }) : null),
              })}
            />
            <Warnings result={total} />
            <CourseChart result={withMetrics(over_time, hasAny(over_time, "task_retries") ? ["tasks", "task_failures", "task_retries"] : ["tasks", "task_failures"], TASKS)} param="tasks" title={(m) => `${m} over time`} height={220} />
          </>
        )}
      </SectionPart>
      {data.tasks.data && (
        <Ways<Data<"tasks">>
          title="Which tasks"
          testId="server-tasks-by"
          section={data.tasks}
          name="the tasks"
          onRetry={retry}
          param="which"
          metric="tasks"
          type="table"
          ways={[
            { value: "failures", label: "Most failures", result: (d) => withMetrics(d.by_task, ["tasks", "task_failures", "task_success_rate", "task_time"], TASKS) },
            { value: "slowest", label: "Slowest", result: (d) => withMetrics(d.slowest, ["task_time", "tasks", "task_failures", "task_success_rate"], TASKS) },
          ]}
          chartTitle={(w) => (w.value === "slowest" ? "Tasks that take longest" : "Tasks, the ones that fail most first")}
          open={{ of: "tasks", home: "server" }}
        />
      )}
    </>
  );
}

const WAITING = { queue_peak: "Most waiting", queue_average: "Waiting on average" };

function Queues({ data, retry, details }: Context) {
  return (
    <SectionPart title="Queues" testId="server-queues" description="Work that waits for its turn. A queue that doesn’t get shorter means that the server has more to do than it can." section={data.queues} name="the queues" onRetry={retry}>
      {({ now, by_queue, over_time }) => {
        const waiting = now.filter((q) => q.waiting > 0);
        return (
          <>
            <p className="text-sm text-pretty text-muted-foreground">{waiting.length === 0 ? "Nothing is waiting right now." : `Waiting right now: ${waiting.map((q) => `${plural(q.waiting, "task")} in ${q.label}`).join(", ")}.`}</p>
            {over_time.rows.length > 0 && <CourseChart result={withMetrics(over_time, ["queue_peak", "queue_average"], WAITING)} param="queue" title={(m) => `${m} over time`} height={220} />}
            {by_queue.rows.length > 0 && <Chart type="table" result={withMetrics(by_queue, ["queue_peak", "queue_average"], WAITING)} title="By queue" href={details.link("queues")} />}
          </>
        );
      }}
    </SectionPart>
  );
}

const CACHE_SETTINGS: Record<string, { href: string; permission: "system.manage" | "storage.manage" }> = {
  conversions: { href: "/settings/server", permission: "system.manage" },
  remote: { href: "/settings/storage/cache", permission: "storage.manage" },
};

function Caches({ data, retry }: Context) {
  const user = useCurrentUser();
  return (
    <SectionPart title="Caches" testId="server-caches" description="Files kept so that the same work isn’t done twice. When one is full, the files that weren’t used for longest make room." section={data.caches} name="the caches" onRetry={retry}>
      {(caches) => (
        <ul className="min-w-0 divide-y rounded-2xl border bg-card px-4 md:px-5">
          {caches.map((c) => {
            const settings = CACHE_SETTINGS[c.key];
            return (
              <li key={c.key} className="grid min-w-0 gap-2 py-4 text-sm">
                <div className="flex min-w-0 flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
                  <h4 className="font-medium">{c.label}</h4>
                  {settings && hasPermission(user, settings.permission) && (
                    <TextLink href={settings.href} className="text-xs" label={`Change the limit: ${c.label}`}>
                      Change the limit
                    </TextLink>
                  )}
                </div>
                {c.enabled ? (
                  <>
                    <UsageBar used={c.bytes} quota={c.limit_bytes} />
                    <p className="text-xs text-muted-foreground">{plural(c.files, "file")}</p>
                  </>
                ) : (
                  <Quiet>It’s turned off.</Quiet>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </SectionPart>
  );
}

const PICTURES = { visualizer_starts: "Opened", visualizer_errors: "Couldn’t be drawn", visualizer_stops: "Too slow", visualizer_lost: "Graphics lost", visualizer_fallbacks: "Drawn a simpler way", visualizer_problems_per_100: "Problems per 100" };
const FEWER = { visualizer_errors: "down", visualizer_stops: "down", visualizer_lost: "down", visualizer_problems_per_100: "down" } as const;
const FAILED = ["visualizer_starts", "visualizer_errors", "visualizer_stops", "visualizer_lost"];

/** Sonara Visualizer (Phase 44): pictures that failed on people's devices. Which preset it was, only they see. */
function Visualizer({ data, retry, details }: Context) {
  return (
    <>
      <SectionPart
        title="Visualizer"
        testId="server-visualizer"
        description="Pictures that couldn’t be drawn, were too slow or got lost, as people’s devices reported them."
        section={data.visualizer}
        name="the Visualizer’s failures"
        onRetry={retry}
      >
        {({ total, over_time }) => (
          <>
            <KeyNumbers
              testId="visualizer-numbers"
              again
              items={numbersOf(total, ["visualizer_starts", "visualizer_problems_per_100", "visualizer_errors", "visualizer_stops"], {
                labels: PICTURES,
                good: FEWER,
                href: (m) => (m === "visualizer_starts" ? details.href("visualizer", null, { all: true }) : null),
              })}
            />
            <Warnings result={total} />
            <CourseChart result={withMetrics(over_time, FAILED, PICTURES)} param="pictures" title={(m) => `${m} over time`} height={220} />
          </>
        )}
      </SectionPart>
      {data.visualizer.data && (
        <Ways<Data<"visualizer">>
          title="Where pictures fail"
          testId="server-visualizer-by"
          section={data.visualizer}
          name="where pictures fail"
          onRetry={retry}
          param="where"
          metric="visualizer_starts"
          type="table"
          ways={[
            { value: "client", label: "App", result: (d) => withMetrics(d.by_client, FAILED, PICTURES) },
            { value: "drawing", label: "Drawn with", result: (d) => withMetrics(d.by_drawing, [...FAILED, "visualizer_fallbacks"], PICTURES) },
          ]}
          chartTitle={(w) => (w.value === "client" ? "Pictures by app" : "Pictures by the way they were drawn")}
          open={{ of: "visualizer", home: "server" }}
        />
      )}
    </>
  );
}

"use client";

/**
 * Sonara Insights (Phase 43), `/insights/bandwidth`: what was sent to players, how much of that is counted and how much is
 * estimated, which way it went, to whom, and how well playing worked. What Sonara can't see is said right below the numbers.
 */
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { canOpenPage } from "@/lib/insights/nav";
import { keepPeriod } from "@/lib/insights/period";
import { hasAny, withMetrics } from "@/lib/insights/w3/answers";
import type { BandwidthPage, MeasurementLimit } from "@/lib/insights/w3/types";
import { shareOf, writeValue } from "@/lib/insights/w3/words";
import { useSearchParams } from "next/navigation";
import { Chart, Facts, KeyNumbers, numbersOf, Part, SectionBody, SectionPart, StackedMeasures, TextLink, ViewChoice, Warnings } from "../w3/parts";
import { allEmpty, CourseChart, PeriodPage, type PeriodPageContext, Ways } from "../w3/period-page";
import { useAddressChoice } from "../w3/use-details";

type Context = PeriodPageContext<"bandwidth">;
type Data<K extends keyof BandwidthPage> = BandwidthPage[K] extends { data: infer T } ? NonNullable<T> : never;

export function BandwidthInsights() {
  return (
    <PeriodPage
      page="bandwidth"
      dataset="traffic"
      title="Bandwidth"
      name="the bandwidth"
      description="How much this server and its storage sent to players, which way it went, and how well playing worked."
      manage={{ href: "/settings/storage/streaming", label: "Open Streaming" }}
      nothing={{
        when: (d) => allEmpty(d.traffic, d.breakdown, d.places, d.people, d.cache, d.playback, d.requests),
        title: "Nothing was sent in this period",
        description: "Sonara counts what it sends from the first play on. Choose another period, or play something.",
      }}
    >
      {(context) => (
        <>
          <Sent {...context} />
          <Split {...context} />
          <People {...context} />
          <Playback {...context} />
          <Cache {...context} />
          <Requests {...context} />
          <Conversions />
        </>
      )}
    </PeriodPage>
  );
}

const open = (of: "traffic" | "lookups" | "playback" | "playback_errors" | "requests") => ({ of, home: "bandwidth" as const });

function Sent({ data, retry, details }: Context) {
  return (
    <SectionBody section={data.traffic} title="what was sent" onRetry={retry}>
      {({ total, shares, over_time, by_way_over_time }) => {
        const estimated = Number(total.totals.estimated_bytes?.value ?? 0);
        const all = total.totals.bytes?.value;
        const share = shareOf(estimated, typeof all === "number" ? all : null);
        return (
          <div className="grid min-w-0 grid-cols-1 gap-4">
            <KeyNumbers
              testId="bandwidth-numbers"
              items={numbersOf(total, ["bytes", "counted_bytes", "estimated_bytes"], {
                coverage: false,
                notes: { bytes: estimated > 0 && share ? `${share} of it is estimated` : undefined },
                href: (m) => (m === "bytes" ? details.href("traffic", null, { all: true }) : null),
              }).concat(numbersOf(shares, ["remote_share"], { coverage: false, labels: { remote_share: "Sent away from home" } }))}
            />
            <Limits limits={data.limits.data} />
            <Warnings result={total} />
            <Course overTime={over_time} byWay={by_way_over_time} open={details.open("traffic")} />
            <Facts
              label="Shares of what was sent"
              items={numbersOf(shares, ["cached_share", "direct_share", "converted_share"], { coverage: false }).map((n) => ({ key: n.key, label: n.label, value: writeValue(n.value, n.unit), note: n.estimated ? "Estimated" : undefined, term: n.term }))}
            />
          </div>
        );
      }}
    </SectionBody>
  );
}

/** What these numbers can't show on this server. */
export function Limits({ limits, title = "What these numbers can’t show" }: { limits: MeasurementLimit[] | null; title?: string }) {
  if (!limits || limits.length === 0) return null;
  return (
    <section aria-label={title} className="min-w-0 rounded-xl border bg-muted/40 px-4 py-3 text-sm" data-testid="insights-limits">
      <h3 className="font-medium">{title}</h3>
      <ul className="mt-1 grid list-disc gap-1 pl-5 text-pretty text-muted-foreground">
        {limits.map((l) => (
          <li key={l.code}>{l.message}</li>
        ))}
      </ul>
    </section>
  );
}

function Course({ overTime, byWay, open: select }: { overTime: Data<"traffic">["over_time"]; byWay: Data<"traffic">["by_way_over_time"]; open: ReturnType<Context["details"]["open"]> }) {
  const [split, setSplit] = useAddressChoice("course", ["basis", "way"] as const);
  const drills = byWay.rows.some((r) => r.drill);
  return (
    <div className="grid min-w-0 gap-3">
      <div className="justify-self-start">
        <ViewChoice label="Data sent over time: split by" value={split} options={[{ value: "basis", label: "Counted and estimated" }, { value: "way", label: "Way" }]} onChange={setSplit} testId="bandwidth-course" />
      </div>
      {split === "basis" ? (
        <StackedMeasures result={withMetrics(overTime, ["counted_bytes", "estimated_bytes"], { estimated_bytes: "Through signed links" })} title="Data sent over time" height={260} headingLevel={3} />
      ) : (
        <Chart type="stacked" result={byWay} title="Data sent over time, by way" height={260} headingLevel={3} onSelect={drills ? select : undefined} />
      )}
    </div>
  );
}

function Split({ data, retry }: Context) {
  return (
    <>
      <Ways<Data<"breakdown">>
        title="What was sent"
        testId="bandwidth-breakdown"
        section={data.breakdown}
        name="what was sent"
        onRetry={retry}
        param="by"
        metric="bytes"
        ways={[
          { value: "delivery", label: "Way", result: (d) => d.by_delivery },
          { value: "network", label: "Network", result: (d) => d.by_network },
          { value: "media", label: "Kind", result: (d) => d.by_media },
          { value: "purpose", label: "Purpose", result: (d) => d.by_purpose },
        ]}
        chartTitle={(w) => `Data sent by ${{ delivery: "the way it went", network: "network", media: "kind of file", purpose: "purpose" }[w.value]}`}
        open={open("traffic")}
      />
      <Ways<Data<"places">>
        title="Where it came from"
        testId="bandwidth-places"
        section={data.places}
        name="where it came from"
        onRetry={retry}
        param="from_place"
        metric="bytes"
        ways={[
          { value: "location", label: "Location", result: (d) => d.by_location },
          { value: "provider", label: "Provider", result: (d) => d.by_provider },
          { value: "backend", label: "Type", result: (d) => d.by_backend },
        ]}
        chartTitle={(w) => `Data sent by ${{ location: "storage location", provider: "provider", backend: "type of storage" }[w.value]}`}
        open={open("traffic")}
      />
    </>
  );
}

function People({ data, retry }: Context) {
  return (
    <Ways<Data<"people">>
      title="Who received it"
      testId="bandwidth-people"
      description="How much was sent, not what was played: that stays with each person."
      section={data.people}
      name="who received it"
      onRetry={retry}
      param="to"
      metric="bytes"
      type="table"
      ways={[
        { value: "person", label: "Person", result: (d) => d.by_person },
        { value: "device", label: "Device", result: (d) => d.by_device },
      ]}
      chartTitle={(w) => `Data sent by ${w.value}`}
      open={open("traffic")}
    />
  );
}

const GOOD = { start_time: "down", stalls_per_100: "down", errors_per_100: "down" } as const;

function Playback({ data, retry, details }: Context) {
  return (
    <>
      <SectionPart title="How well playing worked" testId="bandwidth-playback" description="Reported by the players, without who played and what." section={data.playback} name="how well playing worked" onRetry={retry}>
        {({ total, over_time }) => (
          <>
            <KeyNumbers items={numbersOf(total, ["start_time", "stalls_per_100", "errors_per_100", "starts"], { good: GOOD, href: (m) => (m === "starts" ? details.href("playback", null, { all: true }) : null) })} testId="playback-numbers" again />
            <Warnings result={total} />
            <CourseChart result={over_time} metrics={["start_time", "stalls_per_100", "errors_per_100"]} param="playback" title={(m) => `${m} over time`} />
          </>
        )}
      </SectionPart>
      {data.playback.data && (
        <Ways<Data<"playback">>
          title="Where it went less well"
          testId="bandwidth-playback-by"
          section={data.playback}
          name="how well playing worked"
          onRetry={retry}
          param="played_by"
          metric="starts"
          type="table"
          ways={[
            { value: "client", label: "App", result: (d) => d.by_client },
            { value: "delivery", label: "Way", result: (d) => d.by_delivery },
            { value: "network", label: "Network", result: (d) => d.by_network },
            { value: "error", label: "Error", result: (d) => (hasAny(d.by_error, "errors") ? d.by_error : null) },
          ]}
          chartTitle={(w) => ({ client: "Playing by app", delivery: "Playing by the way the music came", network: "Playing by network", error: "What went wrong" })[w.value] ?? ""}
          open={open("playback")}
        />
      )}
    </>
  );
}

function Cache({ data, retry, details }: Context) {
  return (
    <SectionPart
      title="Remote files found on this server"
      testId="bandwidth-cache"
      description="When a file from remote storage is still in this server’s cache, it isn’t fetched again."
      section={data.cache}
      name="the cache"
      onRetry={retry}
    >
      {({ total, over_time }) => (
        <>
          <KeyNumbers items={numbersOf(total, ["cache_hit_rate", "cache_hits", "cache_misses"], { good: { cache_hit_rate: "up" }, href: (m) => (m === "cache_hit_rate" ? details.href("lookups", null, { all: true }) : null) })} testId="cache-numbers" again />
          <Chart type="line" result={withMetrics(over_time, ["cache_hit_rate"])} title="Cache hit rate over time" height={220} />
        </>
      )}
    </SectionPart>
  );
}

function Requests({ data, retry, details }: Context) {
  return (
    <SectionPart title="Requests" testId="bandwidth-requests" section={data.requests} name="the requests" onRetry={retry}>
      {({ total }) => (
        <Facts
          label="Requests"
          items={numbersOf(total, ["stream_requests", "range_requests"]).map((n) => ({
            key: n.key,
            label: n.label,
            value: writeValue(n.value, n.unit),
            term: n.term,
            note: n.key === "range_requests" ? "Players asked for a part of a file, for example to jump ahead." : "Players asked this server for a file.",
            href: n.value ? details.href("requests", null, { all: true }) : null,
          }))}
        />
      )}
    </SectionPart>
  );
}

/** They are work of the server, so they have their place there. */
function Conversions() {
  const search = keepPeriod(useSearchParams());
  if (!canOpenPage(useCurrentUser(), "server")) return null;
  return (
    <Part title="Conversions">
      <p className="text-sm text-muted-foreground">
        How many files were converted for playing, and how long that took, is on the <TextLink href={`/insights/server${search}`}>Server page</TextLink>.
      </p>
    </Part>
  );
}

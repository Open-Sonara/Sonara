"use client";

/**
 * Sonara Insights (Phase 43), `/insights/acquisition`: how many downloads worked, why the others didn't and what can be
 * done about it, where they came from, and whether what arrived is played. One's own, or everybody's for those who manage
 * downloads. Rates only ever come from what was recorded while it happened.
 */
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { formatBytes } from "@/lib/utils/format";
import { withMetrics } from "@/lib/insights/w3/answers";
import type { AcquisitionPage } from "@/lib/insights/w3/types";
import { daysText, FAILURE_ADVICE, plural, writeValue } from "@/lib/insights/w3/words";
import { Chart, type Fact, Facts, KeyNumbers, numbersOf, Part, Reasons, SectionBody, SectionPart, StackedMeasures, TextLink, ViewChoice, Warnings } from "../w3/parts";
import { allEmpty, PeriodPage, type PeriodPageContext, Ways } from "../w3/period-page";
import { useAddressChoice } from "../w3/use-details";

type Context = PeriodPageContext<"acquisition">;
type Data<K extends keyof AcquisitionPage> = AcquisitionPage[K] extends { data: infer T } ? NonNullable<T> : never;

const DOWNLOADS = { of: "downloads", home: "acquisition" } as const;
const GOOD = { success_rate: "up", failed: "down" } as const;

export function AcquisitionInsights() {
  const user = useCurrentUser();
  return (
    <PeriodPage
      page="acquisition"
      dataset="acquisition"
      title="Acquisition"
      name="the downloads"
      description={hasPermission(user, "acquisition.manage") ? "How many downloads worked, why others didn’t, and where they came from. Everybody’s together." : "How many of your downloads worked, why others didn’t, and where they came from."}
      manage={{ href: "/downloads", label: "Open Downloads" }}
      nothing={{
        when: (d) => allEmpty(d.downloads, d.unplayed, d.earlier) && !waiting(d),
        title: "Nothing was downloaded yet",
        description: "Numbers appear with the first download. If there were some earlier, choose a longer period.",
      }}
    >
      {(context) => (
        <>
          <Downloads {...context} />
          <Failures {...context} />
          <Sources {...context} />
          <Formats {...context} />
          <Upgrades {...context} />
          <Matching {...context} />
          <Afterwards {...context} />
        </>
      )}
    </PeriodPage>
  );
}

const waiting = (d: AcquisitionPage) => Object.values(d.pending.data ?? {}).some((n) => n > 0);

function Downloads({ data, retry, details }: Context) {
  return (
    <div className="grid min-w-0 grid-cols-1 gap-4">
      <SectionBody section={data.downloads} title="the downloads" onRetry={retry}>
        {({ total, details: more, over_time }) => {
          const { skipped, cancelled } = total.totals;
          const others = [skipped?.value && `${plural(Number(skipped.value), "file")} ${skipped.value === 1 ? "was" : "were"} already there`, cancelled?.value && `${plural(Number(cancelled.value), "download")} ${cancelled.value === 1 ? "was" : "were"} cancelled`].filter(Boolean);
          return (
            <>
              <KeyNumbers
                testId="acquisition-numbers"
                items={numbersOf(total, ["success_rate", "completed", "failed"], { good: GOOD, href: (m) => (m === "completed" ? details.href("downloads", null, { all: true }) : null) }).concat(numbersOf(more, ["received_bytes", "average_time"], { good: { average_time: "down" } }))}
                note={others.length > 0 ? `${others.join(", and ")}. That doesn’t count for the success rate.` : undefined}
              />
              <Warnings result={total} />
              <Course overTime={over_time} />
            </>
          );
        }}
      </SectionBody>
      <Pending data={data} retry={retry} />
    </div>
  );
}

function Course({ overTime }: { overTime: Data<"downloads">["over_time"] }) {
  const [shown, setShown] = useAddressChoice("course", ["downloads", "data"] as const);
  return (
    <div className="grid min-w-0 gap-3">
      <div className="justify-self-start">
        <ViewChoice label="Over time" value={shown} options={[{ value: "downloads", label: "Downloads" }, { value: "data", label: "Data received" }]} onChange={setShown} testId="acquisition-course" />
      </div>
      {shown === "downloads" ? (
        <StackedMeasures result={withMetrics(overTime, ["completed", "failed"])} title="Downloads over time" height={240} headingLevel={3} />
      ) : (
        <Chart type="column" result={overTime} options={{ metric: "received_bytes" }} title="Data received over time" height={240} headingLevel={3} />
      )}
    </div>
  );
}

/** Now, so it has nothing to do with the period. */
function Pending({ data, retry }: Pick<Context, "data" | "retry">) {
  const { pending } = data;
  if (pending.data && !waiting(data)) return <p className="text-sm text-muted-foreground" data-testid="acquisition-pending">No download is waiting or running right now.</p>;
  return (
    <SectionBody section={pending} title="what is waiting" onRetry={retry}>
      {(now) => (
        <p className="text-sm text-pretty text-muted-foreground" data-testid="acquisition-pending">
          Right now: {[now.running && `${plural(now.running, "download")} running`, now.queued && `${now.queued} waiting${now.waiting_to_retry ? ` (${now.waiting_to_retry} of them to be tried again)` : ""}`, now.paused && `${now.paused} paused`].filter(Boolean).join(", ") || "nothing running"}
          {now.awaiting_approval > 0 && (
            <>
              {", and "}
              <TextLink href="/downloads?filter=approval">{plural(now.awaiting_approval, "download")} waiting for approval</TextLink>
            </>
          )}
          .
        </p>
      )}
    </SectionBody>
  );
}

function Failures({ data, retry, details }: Context) {
  if (data.downloads.status === "empty") return null;
  return (
    <SectionPart
      title="Why downloads failed"
      testId="acquisition-failures"
      description={
        data.failures.data && (
          <>
            Each download counts once, with its last reason. <TextLink href="/downloads?filter=failed">Failed downloads</TextLink> can be tried again.
          </>
        )
      }
      section={data.failures}
      name="why downloads failed"
      onRetry={retry}
    >
      {({ by_reason, by_provider }) => (
        <>
          <Reasons
            label="Why downloads failed"
            items={by_reason.rows.map((r) => {
              const { id, label } = r.keys.failure;
              return { key: id ?? "unknown", label, advice: id ? FAILURE_ADVICE[id] : undefined, count: plural(Number(r.values.failed?.value ?? 0), "download"), href: r.drill ? details.href("downloads", r.drill) : null };
            })}
          />
          {by_provider.rows.length > 1 && new Set(by_provider.rows.map((r) => r.keys.provider.id)).size > 1 && (
            <Chart type="stacked" result={withMetrics(by_provider, ["failed"])} title="Failed downloads by source and reason" onSelect={details.open("downloads")} />
          )}
        </>
      )}
    </SectionPart>
  );
}

function Sources({ data, retry }: Context) {
  if (data.downloads.status === "empty" && data.sources.status === "empty") return null;
  const known = (r: Data<"sources">["by_module"]) => (r.rows.some((x) => x.keys.module?.id) ? r : null);
  return (
    <Ways<Data<"sources">>
      title="Where they came from"
      testId="acquisition-sources"
      section={data.sources}
      name="where downloads came from"
      onRetry={retry}
      param="by"
      metric="completed"
      type="table"
      ways={[
        { value: "provider", label: "Source", result: (d) => d.by_provider },
        { value: "origin", label: "Asked for by", result: (d) => d.by_origin },
        // Without a module among them this would be one row that says "Not known"
        { value: "module", label: "Module", result: (d) => known(d.by_module) },
      ]}
      chartTitle={(w) => ({ provider: "Downloads by source", origin: "Downloads by what asked for them", module: "Downloads by module" })[w.value] ?? ""}
      open={DOWNLOADS}
    />
  );
}

function Formats({ data, retry }: Context) {
  if (data.downloads.status === "empty" && data.formats.status === "empty") return null;
  return (
    <Ways<Data<"formats">>
      title="What arrived"
      testId="acquisition-formats"
      section={data.formats}
      name="what arrived"
      onRetry={retry}
      param="format"
      metric="completed"
      ways={[
        { value: "quality", label: "Quality", result: (d) => d.by_quality },
        { value: "codec", label: "Format", result: (d) => d.by_codec },
        { value: "media", label: "Kind", result: (d) => (d.by_media.rows.length > 1 ? d.by_media : null) },
      ]}
      chartTitle={(w) => ({ quality: "Files that arrived, by quality", codec: "Files that arrived, by format", media: "Files that arrived, by kind" })[w.value] ?? ""}
      open={DOWNLOADS}
    />
  );
}

/** Better files of music that is already there: they belong to the library, so they aren't part of one's own downloads. */
function Upgrades({ data, retry }: Context) {
  if (data.upgrades.status === "not_allowed" || data.upgrades.status === "empty") return null;
  return (
    <SectionPart
      title="Better files"
      testId="acquisition-upgrades"
      description="Files that were downloaded to take the place of one in the library, and whether they were good enough to."
      section={data.upgrades}
      name="the better files"
      onRetry={retry}
    >
      {(u) => (
        <>
          <Facts
            label="Better files"
            items={[
              { key: "taken", label: "Took over", value: writeValue(u.taken, "count"), note: u.success_rate === null ? undefined : `${writeValue(u.success_rate, "percent")} of the ${plural(u.decided, "file")} that were decided about` },
              { key: "refused", label: "Not better, or refused", value: writeValue(u.refused, "count") },
              { key: "failed", label: "Failed", value: writeValue(u.failed, "count") },
              { key: "open", label: "Not decided yet", value: writeValue(u.open, "count") },
            ]}
          />
          <p className="text-sm">
            <TextLink href="/quality/upgrades">Open upgrades</TextLink>
          </p>
        </>
      )}
    </SectionPart>
  );
}

function Matching({ data, retry }: Context) {
  if (data.matching.status === "empty") return null;
  return (
    <SectionPart
      title="Imported lists"
      testId="acquisition-matching"
      description="How often Sonara’s suggestion for an entry of an imported list was right. Only entries that somebody looked at count."
      section={data.matching}
      name="the imported lists"
      onRetry={retry}
    >
      {(m) => (
        <Facts
          label="Imported lists"
          items={[
            { key: "accuracy", label: "Suggestion was right", value: m.accuracy === null ? "Too few to tell" : writeValue(m.accuracy, "percent"), note: m.accuracy === null ? `A share takes ${m.needed} reviewed entries; there ${m.reviewed === 1 ? "is 1" : `are ${m.reviewed}`}.` : `Of ${m.reviewed} reviewed ${m.reviewed === 1 ? "entry" : "entries"}` },
            { key: "suggestion_taken", label: "Suggestion taken", value: writeValue(m.suggestion_taken, "count") },
            { key: "other_track_chosen", label: "Another track chosen", value: writeValue(m.other_track_chosen, "count") },
            { key: "refused", label: "No track fitted", value: writeValue(m.refused, "count") },
          ]}
        />
      )}
    </SectionPart>
  );
}

/** What became of what arrived, whatever the period. */
function Afterwards({ data, retry }: Context) {
  const { unplayed, earlier } = data;
  const failed = unplayed.status === "unavailable" || earlier.status === "unavailable";
  const items: Fact[] = [];
  if (unplayed.data)
    items.push({
      key: "unplayed",
      label: data.scope === "own" ? "Downloads you never played" : "Downloads nobody has played",
      value: writeValue(unplayed.data.never_played, "count"),
      note: `${writeValue(unplayed.data.percent, "percent")} of ${plural(unplayed.data.tracks, "downloaded track")} in the library`,
    });
  if (earlier.data)
    items.push({
      key: "earlier",
      label: "Downloaded before Sonara kept records",
      value: plural(earlier.data.files, "file"),
      note: `${formatBytes(earlier.data.bytes)}, ${daysText(earlier.data.first_at, earlier.data.last_at)}. Only what arrived is known of them, so they aren’t part of any rate.`,
    });
  if (items.length === 0 && !failed) return null;
  return (
    <Part title="Since the beginning" description="Whatever the period above." testId="acquisition-afterwards">
      {unplayed.status === "unavailable" && (
        <SectionBody section={unplayed} title="what was never played" onRetry={retry}>
          {() => null}
        </SectionBody>
      )}
      {earlier.status === "unavailable" && (
        <SectionBody section={earlier} title="what was downloaded before" onRetry={retry}>
          {() => null}
        </SectionBody>
      )}
      {items.length > 0 && <Facts items={items} label="Since the beginning" />}
    </Part>
  );
}

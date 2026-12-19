"use client";

/**
 * Sonara Insights (Phase 43), `/insights/storage`: how much space the library and everything around it take, how long it
 * lasts, how it grew, and what could be saved. The same bytes are shown by kind or by place, one at a time. Removing
 * anything is Storage optimization's own preview and confirmation.
 */
import { useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { OptimizationItems } from "@/components/quality/streaming/storage-optimization";
import { UsageBar } from "@/components/settings/storage/storage-parts";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { w3Keys } from "@/lib/insights/w3/api";
import { withMetrics } from "@/lib/insights/w3/answers";
import { useOptimization } from "@/lib/insights/w3/hooks";
import type { OptimizationPage, StoragePage, StorageRoom } from "@/lib/insights/w3/types";
import { plural, roomBasis, roomName, roomText } from "@/lib/insights/w3/words";
import { canUseQuality } from "@/lib/quality/nav";
import { savingsText } from "@/lib/quality/streaming";
import { formatDay } from "@/lib/stats/stats";
import { formatBytes } from "@/lib/utils/format";
import { Chart, Facts, KeyNumbers, LINK, numbersOf, Part, Quiet, SectionBody, SectionPart, TextLink, Warnings } from "../w3/parts";
import { PeriodPage, type PeriodPageContext, PeriodToolbar, Ways } from "../w3/period-page";

type Now = NonNullable<StoragePage["now"]["data"]>;
type Growth = NonNullable<StoragePage["growth"]["data"]>;

export function StorageInsights() {
  return (
    <PeriodPage
      page="storage"
      dataset="storage_days"
      title="Storage"
      name="the storage"
      description="How much space your music and everything around it take, how long it lasts, and what could be saved."
      manage={{ href: "/settings/storage", label: "Open Storage" }}
      toolbar={false}
    >
      {(context) => (
        <>
          <Totals {...context} />
          <Rooms {...context} />
          <Ways<Now>
            title="What takes the space"
            testId="storage-now"
            description="The same bytes each time, looked at another way. The lists are never added together."
            section={context.data.now}
            name="what takes the space"
            onRetry={context.retry}
            param="by"
            metric="bytes"
            ways={[
              { value: "category", label: "Kind", result: (d) => d.by_category },
              { value: "location", label: "Location", result: (d) => d.by_location },
              { value: "provider", label: "Provider", result: (d) => d.by_provider },
              { value: "backend", label: "Type", result: (d) => d.by_backend },
            ]}
            chartTitle={(way) => ({ category: "Size by kind of data", location: "Size by storage location", provider: "Size by provider", backend: "Size by type of storage" })[way.value] ?? "Size"}
            open={{ of: "storage", home: "storage" }}
          />
          <Grown {...context} />
          <Saving />
          <div className="grid min-w-0 grid-cols-1 gap-8 xl:grid-cols-2 xl:gap-4">
            <Copies {...context} />
            <Database {...context} />
          </div>
        </>
      )}
    </PeriodPage>
  );
}

type Context = PeriodPageContext<"storage">;

const NAMES = { library_bytes: "Your library", bytes: "Everything stored" };

/** The same section as "What takes the space", which says what is wrong when there is nothing. */
function Totals({ data }: Context) {
  const now = data.now.data;
  if (!now) return null;
  return (
    <KeyNumbers
      testId="storage-numbers"
      items={numbersOf(now.by_category, ["library_bytes", "bytes", "files"], { labels: { ...NAMES, files: "Files stored" } })}
      note={`Your library counts each of your files once. Everything stored has their copies, covers, streaming files, caches and backups too. Measured on ${formatDay(now.measured_on)}.`}
    />
  );
}

// --- how long it lasts -----------------------------------------------------------------------------------------------------

function Room({ room }: { room: StorageRoom }) {
  const basis = roomBasis(room);
  const name = roomName(room);
  const place = room.kind === "location" ? room.location_ids[0] : undefined;
  return (
    <li className="grid min-w-0 gap-1.5 border-b py-3 last:border-b-0" data-testid="storage-room">
      <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
        <h4 className="min-w-0 text-sm font-medium break-words">
          {place ? (
            <Link href={`/settings/storage/locations/${encodeURIComponent(place)}`} className={LINK}>
              <bdi>{name}</bdi>
            </Link>
          ) : (
            name
          )}
        </h4>
        {room.near && <ToneBadge tone="warning">{room.note === "full" ? "Full" : "Nearly full"}</ToneBadge>}
      </div>
      {room.kind === "disk" && room.names.length > 0 && <p className="text-xs break-words text-muted-foreground">With {room.names.join(", ")}. Other programs use this disk, too.</p>}
      <UsageBar used={room.used_bytes} quota={room.limit_bytes} />
      <p className="text-sm text-pretty">
        {formatBytes(Math.max(room.free_bytes, 0))} free. {roomText(room)}
      </p>
      {basis && <p className="text-xs text-pretty text-muted-foreground">Estimated: {basis}.</p>}
    </li>
  );
}

function Rooms({ data, retry }: Context) {
  return (
    <SectionPart title="Space left" testId="storage-rooms" section={data.capacity} name="the space left" onRetry={retry}>
      {(rooms) => (
        <ul className="min-w-0 rounded-2xl border bg-card px-4 md:px-5">
          {rooms.map((room) => (
            <Room key={`${room.kind}-${room.location_ids.join()}-${room.names.join()}`} room={room} />
          ))}
        </ul>
      )}
    </SectionPart>
  );
}

// --- growth -----------------------------------------------------------------------------------------------------------------------

function Grown({ data, retry, view }: Context) {
  return (
    <>
      <Part title="Growth" testId="storage-growth" description="From the sizes Sonara measures once a day.">
        <PeriodToolbar view={view} />
        <SectionBody section={data.growth} title="the growth" onRetry={retry}>
          {(growth) => (
            <>
              <KeyNumbers items={numbersOf(growth.total, ["growth_bytes", "bytes"], { labels: { ...NAMES, growth_bytes: "Grew by" }, notes: { bytes: `On ${formatDay(growth.total.period.to)}` } })} testId="storage-growth-numbers" />
              <Warnings result={growth.over_time} />
              <Chart type="line" result={withMetrics(growth.over_time, ["bytes", "library_bytes"], NAMES)} title="Size over time" height={260} />
            </>
          )}
        </SectionBody>
      </Part>
      {data.growth.data && (
        <Ways<Growth>
          title="What grew"
          testId="storage-grew"
          section={data.growth}
          name="what grew"
          onRetry={retry}
          param="grew"
          metric="growth_bytes"
          ways={[
            { value: "category", label: "Kind", result: (d) => d.by_category },
            { value: "location", label: "Location", result: (d) => d.by_location },
          ]}
          chartTitle={(way) => (way.value === "category" ? "Growth by kind of data" : "Growth by storage location")}
          open={{ of: "storage_growth", home: "storage" }}
        />
      )}
    </>
  );
}

// --- what could be saved ---------------------------------------------------------------------------------------------------------------

function Saving() {
  const query = useOptimization(true);
  const canOpen = canUseQuality(useCurrentUser());
  const retry = () => void query.refetch();
  return (
    <Part
      title="What could be saved"
      testId="storage-saving"
      description="Estimated from the library’s records. Nothing is removed without a preview and your confirmation, and original files never are."
    >
      {query.data ? (
        <Report section={query.data.report} onRetry={retry} />
      ) : query.isError ? (
        <ErrorState error={query.error} title="Couldn’t load what could be saved" onRetry={retry} />
      ) : (
        <LoadingRegion label="Loading what could be saved">
          <Skeleton className="h-28 rounded-2xl" aria-hidden />
        </LoadingRegion>
      )}
      {canOpen && (
        <p className="text-sm">
          <TextLink href="/quality/storage">Everything Storage optimization checks</TextLink>
        </p>
      )}
    </Part>
  );
}

function Report({ section, onRetry }: { section: OptimizationPage["report"]; onRetry: () => void }) {
  const queryClient = useQueryClient();
  return (
    <SectionBody section={section} title="what could be saved" onRetry={onRetry}>
      {(report) => {
        const found = report.items.filter((i) => i.available && i.count > 0);
        if (found.length === 0) return <Quiet>Nothing was found: no streaming files nobody needs, no doubles, no copies nobody plays, and no storage that is nearly full.</Quiet>;
        return (
          <>
            <p className="text-sm">{report.savings_bytes > 0 ? `${savingsText(report.savings_bytes)} in all, estimated.` : "Nothing that could simply be removed, but there is something to look at."}</p>
            <OptimizationItems items={found} heading="h4" onCheck={() => void queryClient.invalidateQueries({ queryKey: w3Keys.optimization })} />
          </>
        );
      }}
    </SectionBody>
  );
}

// --- copies and the database --------------------------------------------------------------------------------------------------------------

function Copies({ data, retry }: Context) {
  return (
    <SectionPart title="Files kept more than once" testId="storage-copies" section={data.copies} name="the copies" onRetry={retry}>
      {({ replicated, duplicates }) => (
        <Facts
          label="Files kept more than once"
          items={[
            { key: "copies", label: "Copies made on purpose", value: replicated.copies ? formatBytes(replicated.bytes) : "None", note: !replicated.copies ? undefined : `${plural(replicated.copies, "copy", "copies")} of ${plural(replicated.files, "file")}${replicated.copies_without_size ? `. The size of ${replicated.copies_without_size.toLocaleString("en-US")} isn’t known` : ""}` },
            { key: "duplicates", label: "Duplicates in your library", value: duplicates.groups ? formatBytes(duplicates.bytes) : "None", note: !duplicates.groups ? undefined : `${plural(duplicates.files, "file")} in ${plural(duplicates.groups, "group")}`, href: duplicates.groups > 0 ? "/library/duplicates" : null },
          ]}
        />
      )}
    </SectionPart>
  );
}

function Database({ data, retry }: Context) {
  return (
    <SectionPart title="In the database" testId="storage-database" section={data.database} name="the database" onRetry={retry}>
      {({ bytes, parts }) => <Facts label="In the database" items={[...parts.map((p) => ({ key: p.key, label: p.label, value: formatBytes(p.bytes) })), { key: "all", label: "Together", value: formatBytes(bytes) }]} />}
    </SectionPart>
  );
}


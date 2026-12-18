"use client";

/**
 * Sonara Insights (Phase 43), `/insights/devices`: one's own devices and apps: what was played on each, how it sounded, what
 * was sent to it. Only ever one's own. Names and groups are changed here with the dialog of the Devices settings.
 */
import { useQueryClient } from "@tanstack/react-query";
import { Pencil } from "lucide-react";
import { useState } from "react";
import { DeviceIcon } from "@/components/connect/device-picker";
import { EditDeviceDialog } from "@/components/settings/devices-settings";
import { Button } from "@/components/ui/button";
import type { DeviceType } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { humanize } from "@/lib/flow/run-states";
import { insightsKeys } from "@/lib/insights/keys";
import { useDataset } from "@/lib/insights/use-insights";
import { withMetrics } from "@/lib/insights/w3/answers";
import type { DevicesPage, DeviceUse } from "@/lib/insights/w3/types";
import { coverageText, plural, writeValue } from "@/lib/insights/w3/words";
import { QUALITY_LABELS } from "@/lib/player/quality";
import type { InsightsResult } from "@/lib/insights/types";
import { formatBytes, formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { Limits } from "../bandwidth/bandwidth-page";
import { Chart, Facts, KeyNumbers, numbersOf, Part, SectionPart, TextLink, Warnings } from "../w3/parts";
import { allEmpty, PeriodPage, type PeriodPageContext, Ways } from "../w3/period-page";

type Context = PeriodPageContext<"devices">;
type Data<K extends keyof DevicesPage> = DevicesPage[K] extends { data: infer T } ? NonNullable<T> : never;

export function DevicesInsights() {
  return (
    <PeriodPage
      page="devices"
      dataset="devices"
      title="Devices"
      name="your devices"
      description="What you played on each of your devices and apps, and what was sent to them. Only you see this."
      manage={{ href: "/settings/devices", label: "Open Devices settings" }}
      nothing={{
        when: (d) => allEmpty(d.devices, d.listening, d.traffic),
        title: "No devices yet",
        description: "A browser or app is listed here once you play something on it.",
      }}
    >
      {(context) => (
        <>
          <Devices {...context} />
          <SignIns items={context.data.devices.data?.sign_ins ?? []} />
          <Listening {...context} />
          <Sent {...context} />
          <Limits limits={context.data.limits.data} title="What isn’t known about them" />
        </>
      )}
    </PeriodPage>
  );
}

// --- the list --------------------------------------------------------------------------------------------------------------

const FIRST = 10;

function Devices({ data, retry, details }: Context) {
  const client = useQueryClient();
  const [all, setAll] = useState(false);
  const [editing, setEditing] = useState<DeviceUse | null>(null);
  return (
    <SectionPart title="Your devices and apps" testId="devices-list" description="The ones you listened on longest come first." section={data.devices} name="your devices" onRetry={retry}>
      {({ items, more }) => {
        const shown = all ? items : items.slice(0, FIRST);
        const groups = [...new Set(items.flatMap((d) => d.group ?? []))].sort((a, b) => a.localeCompare(b));
        return (
          <>
            <ul className="min-w-0 divide-y rounded-2xl border bg-card px-4 md:px-5" aria-label="Your devices and apps">
              {shown.map((d) => (
                <DeviceRow key={d.key} device={d} href={d.plays > 0 || d.listened_ms > 0 ? details.href("device_plays", { field: "device", op: "eq", value: d.key }) : null} onEdit={() => setEditing(d)} />
              ))}
            </ul>
            {items.length > FIRST && (
              <div>
                <Button variant="outline" size="sm" onClick={() => setAll(!all)} aria-expanded={all}>
                  {all ? "Show fewer" : `Show all ${items.length}`}
                </Button>
              </div>
            )}
            {more > 0 && <p className="text-xs text-muted-foreground">{plural(more, "device")} more, used less, {more === 1 ? "isn’t" : "aren’t"} listed.</p>}
            <EditDeviceDialog
              device={editing?.device_id ? { id: editing.device_id, name: editing.name, group_name: editing.group } : null}
              groups={groups}
              aboutGroups="What you play on the devices of a group can be added up here."
              onOpenChange={(open) => !open && setEditing(null)}
              // Its name is in every answer about devices
              onSaved={() => void client.invalidateQueries({ queryKey: insightsKeys.numbers })}
            />
          </>
        );
      }}
    </SectionPart>
  );
}

const MOSTLY = { lossless: "mostly lossless", lossy: "mostly compressed", transcoded: "mostly converted by the server" } as const;

/** How it sounded, and what that rests on when not all of it is known. */
function soundText(d: DeviceUse): string | null {
  if (!d.mostly || d.plays_with_quality === 0) return null;
  const sound = d.converted_plays && d.mostly !== "transcoded" ? `${MOSTLY[d.mostly]}, ${writeValue(d.converted_plays, "percent")} converted by the server` : MOSTLY[d.mostly];
  const text = sound[0].toUpperCase() + sound.slice(1);
  return d.plays_with_quality < d.plays ? `${text} (known for ${d.plays_with_quality} of ${plural(d.plays, "play")})` : text;
}

function DeviceRow({ device: d, href, onEdit }: { device: DeviceUse; href: string | null; onEdit: () => void }) {
  const kinds = useDataset("devices")?.dimensions.find((x) => x.key === "type")?.values;
  const kind = kinds?.find((k) => k.id === d.type)?.label ?? (d.type ? humanize(d.type) : null);
  const app = [d.app, d.app_version].filter(Boolean).join(" ");
  const own = d.quality && d.quality in QUALITY_LABELS ? `quality set to ${QUALITY_LABELS[d.quality as keyof typeof QUALITY_LABELS]}` : null;
  const sound = soundText(d);
  const played = d.plays > 0 || d.listened_ms > 0;
  return (
    <li className="flex min-w-0 items-start gap-3 py-3 text-sm" data-testid="device-use" data-device-key={d.key}>
      <DeviceIcon type={(d.type ?? "other") as DeviceType} className="mt-0.5 size-5 shrink-0 text-muted-foreground" />
      <div className="flex min-w-0 flex-1 flex-wrap items-start justify-between gap-x-4 gap-y-1">
        <div className="grid min-w-0 flex-1 basis-48 gap-0.5">
          <span className="font-medium break-words" dir="auto">
            {href ? <TextLink href={href}>{d.name}</TextLink> : d.name}
          </span>
          <span className="text-xs text-pretty break-words text-muted-foreground">
            {[kind, app !== d.name && app, d.group && `in ${d.group}`, own, d.hidden && "not used for a long time", d.last_active_at && `last seen ${formatRelativeTime(d.last_active_at)}`].filter(Boolean).join(" · ")}
          </span>
          {sound && <span className="text-xs text-pretty text-muted-foreground">{sound}</span>}
        </div>
        <div className="flex shrink-0 items-baseline gap-2 sm:grid sm:gap-0.5 sm:text-right">
          {played ? (
            <>
              {/* An import may name a play without saying how long it was */}
              <span className={d.listened_ms > 0 ? "font-medium tabular-nums" : "text-muted-foreground"}>{d.listened_ms > 0 ? writeValue(d.listened_ms, "ms") : "Time not known"}</span>
              <span className="text-xs text-muted-foreground tabular-nums">{plural(d.plays, "play")}</span>
            </>
          ) : (
            <span className="text-muted-foreground">Nothing played</span>
          )}
        </div>
      </div>
      {d.device_id ? (
        <Button variant="ghost" size="icon-sm" onClick={onEdit} aria-label={`Edit ${d.name}`}>
          <Pencil aria-hidden />
        </Button>
      ) : (
        <span className="size-7 shrink-0" aria-hidden />
      )}
    </li>
  );
}

/** External apps say their name with each play, but only the password they sign in with knows when one was last here. */
function SignIns({ items }: { items: Data<"devices">["sign_ins"] }) {
  const user = useCurrentUser();
  if (items.length === 0) return null;
  return (
    <Part
      title="Passwords and keys of external apps"
      testId="devices-sign-ins"
      description={
        hasPermission(user, "subsonic.use") && (
          <>
            They’re made and removed under <TextLink href="/settings/subsonic">Subsonic apps</TextLink>.
          </>
        )
      }
    >
      <Facts label="Passwords and keys of external apps" items={items.map((s) => ({ key: s.key, label: s.name, note: s.app ? `Last used by ${s.app}` : undefined, value: s.last_used_at ? formatDateTime(s.last_used_at) : "Never used" }))} />
    </Part>
  );
}

// --- what was played ----------------------------------------------------------------------------------------------------------

function known(result: InsightsResult, dimension: string) {
  const coverage = result.coverage.find((c) => c.key === dimension && c.known < c.total);
  return coverage ? <p className="text-xs text-muted-foreground">{coverageText(coverage)}</p> : null;
}

const more = (result: InsightsResult, dimension: string) => (result.rows.some((r) => r.keys[dimension]?.id) ? result : null);

function Listening({ data, retry, details }: Context) {
  if (data.listening.status === "empty") return null;
  return (
    <>
      <SectionPart title="What you played on them" testId="devices-listening" section={data.listening} name="what you played" onRetry={retry}>
        {({ total, over_time }) => (
          <>
            <KeyNumbers testId="devices-numbers" items={numbersOf(total, ["listened_ms", "plays", "lossless_plays", "converted_plays"], { labels: { lossless_plays: "In lossless quality", converted_plays: "Converted by the server" }, notes: qualityNotes(total) })} />
            <Warnings result={total} />
            <Chart type="stacked" result={withMetrics(over_time, ["listened_ms"])} title="Listening time by kind of device" height={240} onSelect={details.open("device_plays")} />
          </>
        )}
      </SectionPart>
      {data.listening.data && (
        <Ways<Data<"listening">>
          title="How you listened"
          testId="devices-listening-by"
          section={data.listening}
          name="how you listened"
          onRetry={retry}
          param="by"
          metric="listened_ms"
          ways={[
            { value: "quality", label: "Quality", result: (d) => d.by_quality },
            { value: "source", label: "Started from", result: (d) => d.by_source },
            { value: "network", label: "Network", result: (d) => d.by_network },
            { value: "group", label: "Group", result: (d) => (d.by_group.rows.some((r) => r.keys.group?.id?.startsWith("g:")) ? d.by_group : null) },
            { value: "type", label: "Kind", result: (d) => more(d.by_type, "type") },
          ]}
          chartTitle={(w) => `Listening time by ${{ quality: "quality", source: "what started the music", network: "network", group: "your groups", type: "kind of device" }[w.value]}`}
          open={{ of: "device_plays", home: "devices" }}
        >
          {(d, way) => known(way.result(d)!, way.value)}
        </Ways>
      )}
    </>
  );
}

/** Quality is known for fewer plays than there are: said at the two numbers it is about. */
function qualityNotes(total: InsightsResult) {
  const coverage = total.coverage.find((c) => c.key === "quality" && c.known < c.total);
  const note = coverage ? coverageText(coverage) : undefined;
  return { lossless_plays: note, converted_plays: note };
}

// --- what was sent --------------------------------------------------------------------------------------------------------------

function Sent({ data, retry, details }: Context) {
  if (data.traffic.status === "empty") return null;
  return (
    <>
      <SectionPart title="Data sent to them" testId="devices-traffic" section={data.traffic} name="the data sent" onRetry={retry}>
        {({ total, over_time }) => {
          const counted = total.coverage.find((c) => c.key === "bytes" && c.known < c.total);
          return (
            <>
              <KeyNumbers
                testId="devices-traffic-numbers"
                again={data.listening.data !== null}
                items={numbersOf(total, ["bytes", "remote_share", "converted_share"], {
                  coverage: false,
                  labels: { remote_share: "Away from home" },
                  notes: { bytes: counted ? `${formatBytes(counted.known)} counted, the rest estimated` : undefined },
                  href: (m) => (m === "bytes" ? details.href("device_traffic", null, { all: true }) : null),
                })}
              />
              <Warnings result={total} />
              <Chart type="column" result={over_time} title="Data sent over time" height={220} />
            </>
          );
        }}
      </SectionPart>
      {data.traffic.data && (
        <Ways<Data<"traffic">>
          title="What it was sent to"
          testId="devices-traffic-by"
          section={data.traffic}
          name="what it was sent to"
          onRetry={retry}
          param="sent_by"
          metric="bytes"
          ways={[
            { value: "device", label: "Device", result: (d) => d.by_device },
            { value: "type", label: "Kind", result: (d) => d.by_type },
            { value: "media", label: "Files", result: (d) => d.by_media },
          ]}
          chartTitle={(w) => `Data sent by ${{ device: "device or app", type: "kind of device", media: "kind of file" }[w.value]}`}
          open={{ of: "device_traffic", home: "devices" }}
        />
      )}
    </>
  );
}

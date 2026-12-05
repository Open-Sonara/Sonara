"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, KeyRound, Play, Power, PowerOff, RefreshCw, ShieldCheck, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useMemo, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { CopyButton } from "@/components/ui/copy-button";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { storageApi, storageKeys } from "@/lib/storage/api";
import {
  PURPOSE_LABELS,
  TIER_LABELS,
  capabilityRows,
  corsOriginsError,
  cspMediaOriginsValue,
  directCheckVerdict,
  flavorLabel,
  formatCount,
  formatDurationMs,
  formatPercent,
  healthBuckets,
  parseWebOrigins,
  providerLine,
  referenceLines,
  type LocationReferences,
  type ProbeResult,
} from "@/lib/storage/location-display";
import {
  buildOptionsBody,
  buildWhereBody,
  canEnable,
  optionsFromLocation,
  validateOptions,
  validateWhere,
  type OptionsDraft,
  type WhereDraft,
} from "@/lib/storage/location-form";
import { ENFORCEMENT_LABELS } from "@/lib/storage/metering";
import type { StorageLocation, TestReport } from "@/lib/storage/types";
import { cn } from "@/lib/utils";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { hasErrors } from "@/lib/utils/validation";
import { SettingsSection } from "../settings-section";
import { ColumnChart } from "./column-chart";
import { probeAudio } from "./direct-check";
import { GatewaySettings } from "./gateway-settings";
import { OptionsForm, WhereForm } from "./location-fields";
import { Fact, HealthChip, Segmented, StorageNotice, TestReportView, UsageBar, useStorageFlavors } from "./storage-parts";

function useLocationCache(id: string) {
  const queryClient = useQueryClient();
  return (location?: StorageLocation) => {
    if (location) queryClient.setQueryData(storageKeys.location(id), location);
    void queryClient.invalidateQueries({ queryKey: storageKeys.locations, exact: true });
    void queryClient.invalidateQueries({ queryKey: storageKeys.location(id) });
  };
}

// --- overview -----------------------------------------------------------------------------------------------------

function HealthHistory({ location }: { location: StorageLocation }) {
  const [days, setDays] = useState(7);
  const health = useQuery({ queryKey: storageKeys.health(location.id, days), queryFn: () => storageApi.health(location.id, days) });
  const records = useMemo(() => health.data?.items ?? [], [health.data]);
  const buckets = useMemo(() => healthBuckets(records, days), [records, days]);
  const failures = records.filter((r) => !r.ok);
  return (
    <div className="grid gap-3" data-testid="health-history">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold">Health history</h3>
        <Segmented
          label="Period"
          value={days}
          onChange={setDays}
          options={[
            { value: 7, label: "7 days" },
            { value: 30, label: "30 days" },
          ]}
        />
      </div>
      {health.isPending ? (
        <Skeleton className="h-48" />
      ) : health.isError ? (
        <ErrorState error={health.error} title="Couldn’t load the health history" onRetry={() => void health.refetch()} />
      ) : (
        <>
          <dl className="grid grid-cols-2 gap-3 sm:grid-cols-3">
            <Fact label="Checks">{formatCount(records.length)}</Fact>
            <Fact label="Failed">{formatCount(failures.length)}</Fact>
            <Fact label="Passed">{records.length ? formatPercent((records.length - failures.length) / records.length, 1) : "—"}</Fact>
          </dl>
          <ColumnChart
            title="Response time"
            description={`Median time of the successful checks, ${days <= 7 ? "per six hours" : "per day"}. A dot under a column marks failed checks.`}
            data={buckets}
            format={(v) => formatDurationMs(v)}
            valueHeading="Median response"
            noteHeading="Checks"
            emptyText="No health checks in this period yet."
            testId="health-chart"
          />
          {failures.length > 0 && (
            <div className="grid gap-1.5">
              <h4 className="text-xs font-medium text-muted-foreground">Latest failures</h4>
              <ul className="grid gap-1" aria-label="Latest failed checks">
                {failures
                  .slice(-5)
                  .reverse()
                  .map((f) => (
                    <li key={f.checked_at} className="grid gap-0.5 rounded-lg border px-3 py-2 text-xs">
                      <span className="font-medium">
                        {formatDateTime(f.checked_at)}
                        {f.error_kind && <span className="font-normal text-muted-foreground"> · {f.error_kind}</span>}
                      </span>
                      {f.message && <span className="break-words text-muted-foreground">{f.message}</span>}
                    </li>
                  ))}
              </ul>
            </div>
          )}
        </>
      )}
    </div>
  );
}

function Overview({ location }: { location: StorageLocation }) {
  const update = useLocationCache(location.id);
  const refreshUsage = useMutation({
    mutationFn: () => storageApi.refreshUsage(location.id),
    onSuccess: (l) => {
      update(l);
      toast.success("Usage refreshed.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t refresh the usage.")),
  });
  const caps = capabilityRows(location.capabilities);
  return (
    <div className="grid gap-6">
      <div className="grid gap-2">
        <h3 className="text-sm font-semibold">Health</h3>
        <HealthChip health={location.health} testId="detail-health" />
        <p className="text-xs text-muted-foreground">{location.health.checked_at ? `Last checked ${formatDateTime(location.health.checked_at)}.` : "Not checked yet."} Health is checked in the background; a failing provider never removes anything from the library.</p>
      </div>
      <HealthHistory location={location} />
      <div className="grid gap-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-semibold">Usage</h3>
          <Button variant="outline" size="sm" onClick={() => refreshUsage.mutate()} disabled={refreshUsage.isPending}>
            <RefreshCw className={refreshUsage.isPending ? "animate-spin" : undefined} aria-hidden /> {refreshUsage.isPending ? "Refreshing…" : "Refresh usage"}
          </Button>
        </div>
        <UsageBar used={location.used_bytes} quota={location.quota_bytes} className="max-w-md" />
        <p className="text-xs text-muted-foreground">
          {location.object_count != null ? `${formatCount(location.object_count)} files. ` : ""}
          {location.usage_checked_at ? `Measured ${formatRelativeTime(location.usage_checked_at)}.` : "Not measured yet."}
        </p>
      </div>
      <div className="grid gap-2">
        <h3 className="text-sm font-semibold">Capabilities</h3>
        {caps.length === 0 ? (
          <p className="text-sm text-muted-foreground">Not known yet. Test the connection to detect what this location can do.</p>
        ) : (
          <ul className="grid gap-1 sm:grid-cols-2" aria-label="Capabilities" data-testid="capabilities">
            {caps.map((c) => (
              <li key={c.key} className="flex items-center gap-2 text-sm">
                <ToneBadge tone={c.supported ? "good" : "neutral"}>{c.supported ? "Yes" : "No"}</ToneBadge>
                <span className="min-w-0 break-words">{c.label}</span>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}

// --- settings -----------------------------------------------------------------------------------------------------

function whereFromLocation(l: StorageLocation): WhereDraft {
  return { name: l.name, bucket: l.bucket ?? "", prefix: l.prefix, basePath: l.base_path ?? "", purpose: l.purpose, mode: l.mode };
}

function SettingsTab({ location }: { location: StorageLocation }) {
  const update = useLocationCache(location.id);
  const flavors = useStorageFlavors();
  const kind = location.provider.kind;
  const flavor = flavors.data?.items.find((f) => f.kind === kind && f.flavor === location.provider.flavor);
  const [where, setWhere] = useState<WhereDraft>(() => whereFromLocation(location));
  const [options, setOptions] = useState<OptionsDraft>(() => optionsFromLocation(location));
  const [shown, setShown] = useState(false);
  const whereErrors = validateWhere(where, kind);
  const optionsErrors = validateOptions(options, kind);
  const save = useMutation({
    mutationFn: () => {
      const whereBody = buildWhereBody(where, kind);
      const opts = buildOptionsBody(options, kind);
      // Streaming has its own tab; leave it as it is here.
      delete opts.streaming_mode;
      delete opts.url_expiry_s;
      if (location.library_root) {
        delete whereBody.bucket;
        delete whereBody.prefix;
        delete whereBody.base_path;
        delete whereBody.purpose;
        delete whereBody.mode;
      }
      return storageApi.updateLocation(location.id, { ...whereBody, ...opts });
    },
    onSuccess: (l) => {
      update(l);
      toast.success(`Saved “${l.name}”.`);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save the location.")),
  });
  const placeChanged = !location.library_root && (where.bucket !== (location.bucket ?? "") || where.prefix !== location.prefix || where.basePath !== (location.base_path ?? ""));
  return (
    <form
      noValidate
      className="grid gap-6"
      onSubmit={(e) => {
        e.preventDefault();
        setShown(true);
        if (hasErrors(whereErrors) || hasErrors(optionsErrors)) {
          toast.error("Check the highlighted fields.");
          return;
        }
        save.mutate();
      }}
    >
      <WhereForm
        kind={kind}
        where={where}
        onChange={setWhere}
        errors={shown ? whereErrors : {}}
        providerId={location.provider.id}
        locationId={location.id}
        showPurpose={!location.library_root}
        accessNote={location.library_root ? `${location.mode === "read_only" ? "Read-only" : "Read and write"}, following the library folder “${location.library_root.name}”. Change it under Library folders.` : null}
        lockPlace={
          location.library_root
            ? `This location holds the library folder “${location.library_root.name}”, so where it points can’t change here. To move the music elsewhere, add another location and migrate the files.`
            : null
        }
      />
      {placeChanged && <StorageNotice tone="warning">Sonara will look for this location’s files in the new place. Test the connection again after saving.</StorageNotice>}
      <OptionsForm kind={kind} flavor={flavor} capabilities={location.capabilities} options={options} onChange={setOptions} errors={shown ? optionsErrors : {}} sections={["placement", "content", "limits", "costs"]} />
      <div className="flex justify-end border-t pt-4">
        <Button type="submit" disabled={save.isPending}>
          {save.isPending ? "Saving…" : "Save changes"}
        </Button>
      </div>
    </form>
  );
}

// --- streaming ----------------------------------------------------------------------------------------------------

/** The CORS rule direct playback needs, as the S3 API and R2's dashboard take it, for ``origins``. */
export function corsRuleJson(origins: string[]): string {
  return JSON.stringify(
    [
      {
        AllowedOrigins: origins,
        AllowedMethods: ["GET", "HEAD"],
        AllowedHeaders: ["Range", "If-Range"],
        ExposeHeaders: ["Content-Length", "Content-Range", "Accept-Ranges", "ETag"],
        MaxAgeSeconds: 3600,
      },
    ],
    null,
    2,
  );
}

/** When Sonara can't set the bucket's CORS itself: why, and the rule to add in the provider's console. */
function ManualCors({ location, highlight }: { location: StorageLocation; highlight: boolean }) {
  const origin = typeof window === "undefined" ? "https://music.example.com" : window.location.origin;
  const rule = corsRuleJson([origin]);
  const r2 = location.provider.flavor === "r2";
  return (
    <div className={cn("grid gap-3 rounded-xl border p-3", highlight && "border-warning/40 bg-warning/5")} data-testid="cors-help">
      <h4 className="text-sm font-semibold">Bucket CORS</h4>
      <p className="text-sm text-muted-foreground">
        {location.mode === "read_only"
          ? "The location is read-only, so Sonara doesn’t change the bucket’s settings."
          : r2
            ? "The connection test found that these keys can’t read or change the bucket’s CORS settings: R2 API tokens with object permissions can’t, only Admin Read & Write tokens can."
            : "The connection test found that these credentials can’t read or change the bucket’s CORS settings."}{" "}
        Add this rule in the provider’s console{r2 ? " (R2 → your bucket → Settings → CORS policy)" : ""}, with every address you open Sonara from (at home and from outside), then check direct playback again.
        {r2 && location.mode !== "read_only" ? " Or use an Admin Read & Write token, test the connection again, and Sonara can set it here." : ""}
      </p>
      <div className="flex min-w-0 items-start gap-2">
        <pre className="min-w-0 flex-1 overflow-x-auto rounded-md bg-muted px-2 py-1.5 font-mono text-xs" data-testid="cors-rule">
          {rule}
        </pre>
        <CopyButton value={rule} label="Copy the CORS rule" />
      </div>
    </div>
  );
}

function CorsSettings({ location, highlight }: { location: StorageLocation; highlight: boolean }) {
  const [text, setText] = useState(() => (typeof window === "undefined" ? "" : window.location.origin));
  const [shown, setShown] = useState(false);
  const [cors, setCors] = useState<{ ok: boolean; detail: string | null } | null>(null);
  const error = corsOriginsError(text);
  const configure = useMutation({
    mutationFn: () => storageApi.configureCors(location.id, parseWebOrigins(text).origins),
    onSuccess: (r) => {
      setCors(r);
      if (r.ok) toast.success("CORS configured. Check direct playback again.");
      else toast.error(r.detail ?? "The provider didn’t accept the CORS settings.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t configure CORS.")),
  });
  return (
    <form
      noValidate
      className={cn("grid gap-3 rounded-xl border p-3", highlight && "border-warning/40 bg-warning/5")}
      data-testid="cors-settings"
      onSubmit={(e) => {
        e.preventDefault();
        setShown(true);
        if (!error) configure.mutate();
      }}
    >
      <h4 className="text-sm font-semibold">Bucket CORS</h4>
      <p className="text-sm text-muted-foreground">
        The player processes sound in the browser, so the bucket must let Sonara’s pages read files through signed links (GET and HEAD). Sonara adds one rule for the addresses below and keeps the bucket’s other rules; it never makes the bucket public.
      </p>
      <FormField
        label="Addresses you open Sonara from"
        hint="This page’s address is filled in. Add others separated by spaces, for example the one at home and the one from outside. SONARA_PUBLIC_URL, when set, is always added."
        error={shown ? error : null}
      >
        {(field) => <Input {...field} value={text} onChange={(e) => setText(e.target.value)} placeholder="https://music.example.com" className="font-mono text-xs" spellCheck={false} autoComplete="off" />}
      </FormField>
      <Button type="submit" variant="outline" className="justify-self-start" disabled={configure.isPending}>
        <ShieldCheck aria-hidden /> {configure.isPending ? "Configuring…" : "Configure CORS"}
      </Button>
      {cors && (
        <p className={cors.ok ? "text-sm" : "text-sm text-destructive"} role="status">
          {cors.detail ?? (cors.ok ? "Done." : "It didn’t work.")}
        </p>
      )}
    </form>
  );
}

function DirectCheck({ location }: { location: StorageLocation }) {
  const [result, setResult] = useState<ReturnType<typeof directCheckVerdict> | null>(null);
  const [checkedOrigin, setCheckedOrigin] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const blocked = Boolean(result && result.csp && !result.corsProblem);
  // Asked again for every blocked check: whether Sonara now allows the address the check was blocked from.
  const origins = useQuery({ queryKey: storageKeys.mediaOrigins, queryFn: storageApi.mediaOrigins, enabled: blocked, staleTime: 0 });
  const run = async () => {
    setRunning(true);
    setResult(null);
    try {
      const { url } = await storageApi.directCheck(location.id);
      setCheckedOrigin(new URL(url).origin);
      const plain: ProbeResult = await probeAudio(url);
      const withCors: ProbeResult | null = plain === "ok" ? await probeAudio(url, { crossOrigin: true }) : null;
      setResult(directCheckVerdict(plain, withCors));
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t start the check."));
    } finally {
      setRunning(false);
    }
  };
  const allowed = Boolean(checkedOrigin && origins.data?.origins.includes(checkedOrigin));
  const streamsDirectly = location.enabled && (location.streaming_mode === "direct" || location.streaming_mode === "auto");
  const value = cspMediaOriginsValue(checkedOrigin ? [checkedOrigin] : []);
  const canCors = location.capabilities.cors_config === true && location.mode !== "read_only";
  return (
    <div className="grid gap-3" data-testid="direct-check">
      <h3 className="text-sm font-semibold">Check direct playback</h3>
      <p className="text-sm text-muted-foreground">
        Sonara puts a tiny silent test file at the provider and this browser tries to load it from a signed link, the way the player would. It shows whether this page may load media from the provider (its Content Security Policy) and whether the provider lets this site read it (CORS).
      </p>
      <Button variant="outline" className="justify-self-start" onClick={() => void run()} disabled={running} data-testid="direct-check-run">
        <Play aria-hidden /> {running ? "Checking…" : "Check direct playback"}
      </Button>
      {result && (
        <StorageNotice tone={result.ok ? "info" : "warning"} testId="direct-check-result">
          {result.text}
        </StorageNotice>
      )}
      {blocked && (
        <div className="grid gap-2" data-testid="csp-help">
          {origins.isPending || origins.isFetching ? (
            <Skeleton className="h-9" />
          ) : origins.isError ? (
            <ErrorState error={origins.error} title="Couldn’t load the media addresses" onRetry={() => void origins.refetch()} />
          ) : allowed ? (
            <>
              <p className="text-sm">Sonara allows this provider’s address in the pages it sends now, but this page was loaded before that. Reload it, then check again.</p>
              <Button variant="outline" className="justify-self-start" onClick={() => window.location.reload()} data-testid="csp-reload">
                <RefreshCw aria-hidden /> Reload the page
              </Button>
            </>
          ) : streamsDirectly ? (
            <p className="text-sm">Sonara doesn’t list this provider’s address yet. Test the location’s connection, then reload the page and check again.</p>
          ) : (
            <p className="text-sm">
              {location.enabled && location.streaming_mode === "gateway"
                ? "This location streams through the cloud gateway, so players never load from the provider’s own address and it isn’t allowed. Choose direct or automatic streaming above and save if you want direct playback instead. Reload the page afterwards."
                : location.enabled
                ? "This location streams through Sonara, so its address isn’t allowed. Choose direct or automatic streaming above and save; Sonara then allows the address. Reload the page afterwards."
                : "The location is off, so its address isn’t allowed. Turn it on and choose direct or automatic streaming; Sonara then allows the address. Reload the page afterwards."}
            </p>
          )}
          <p className="text-xs text-muted-foreground">
            Still blocked after reloading? The web server asks the API for these addresses when it sends a page (at <code className="font-mono">SONARA_API_URL</code>, <code className="font-mono">http://api:8000</code> by default), so it may not reach it. You can also list them in <code className="font-mono">SONARA_CSP_MEDIA_ORIGINS</code> on the web and gateway containers
            {value ? (
              <>
                : <code className="font-mono break-all" data-testid="csp-value">{value}</code>
              </>
            ) : null}
            . Until then the player falls back to streaming through Sonara, so music still plays.
          </p>
        </div>
      )}
      {canCors ? <CorsSettings location={location} highlight={Boolean(result?.corsProblem)} /> : <ManualCors location={location} highlight={Boolean(result?.corsProblem)} />}
    </div>
  );
}

function StreamingTab({ location }: { location: StorageLocation }) {
  const update = useLocationCache(location.id);
  const kind = location.provider.kind;
  const [options, setOptions] = useState<OptionsDraft>(() => optionsFromLocation(location));
  const errors = validateOptions(options, kind);
  const save = useMutation({
    mutationFn: () =>
      storageApi.updateLocation(location.id, {
        ...(kind === "s3" ? { streaming_mode: options.streamingMode, url_expiry_s: options.urlExpiryS } : {}),
        route_local: options.routeLocal,
        route_remote: options.routeRemote,
      }),
    onSuccess: (l) => {
      update(l);
      toast.success("Streaming settings saved.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save the streaming settings.")),
  });
  const dirty =
    options.streamingMode !== location.streaming_mode ||
    options.urlExpiryS !== location.url_expiry_s ||
    options.routeLocal !== (location.route_local ?? "allow") ||
    options.routeRemote !== (location.route_remote ?? "allow");
  return (
    <div className="grid gap-6">
      <form
        noValidate
        className="grid gap-4"
        onSubmit={(e) => {
          e.preventDefault();
          if (errors.urlExpiryS) {
            toast.error(errors.urlExpiryS);
            return;
          }
          save.mutate();
        }}
      >
        <OptionsForm
          kind={kind}
          flavor={undefined}
          capabilities={location.capabilities}
          options={options}
          onChange={setOptions}
          errors={errors.urlExpiryS ? { urlExpiryS: errors.urlExpiryS } : {}}
          sections={["streaming"]}
          gateway={kind === "s3" ? { configured: Boolean(location.gateway?.secret) } : undefined}
        />
        <div className="flex justify-end">
          <Button type="submit" disabled={!dirty || save.isPending}>
            {save.isPending ? "Saving…" : "Save streaming settings"}
          </Button>
        </div>
      </form>
      {location.enforcement && kind !== "local" && (
        <StorageNotice
          tone={location.enforcement.effective === "strict" ? "info" : "warning"}
          title={`Transfer limits on this location: ${ENFORCEMENT_LABELS[location.enforcement.effective] ?? location.enforcement.effective}`}
          testId="location-enforcement"
        >
          {location.enforcement.effective === "strict" ? location.enforcement.proxied.note : location.enforcement.direct.note}
        </StorageNotice>
      )}
      {kind === "s3" && location.capabilities.presigned_urls !== false && <DirectCheck location={location} />}
      {kind === "s3" && <GatewaySettings key={location.gateway?.secret?.id ?? "none"} location={location} onSaved={(l) => update(l)} />}
      {kind !== "local" && <PaidFallback location={location} />}
      {location.playback_allowed !== undefined && <PlaybackAllowed location={location} />}
    </div>
  );
}

/**
 * Phase 36: a backup-only location. Playback never reads from it on its own (only someone who manages Quality, playing
 * a backup on purpose); a library location always plays, so the switch is off there.
 */
function PlaybackAllowed({ location }: { location: StorageLocation }) {
  const update = useLocationCache(location.id);
  const library = location.purpose === "library";
  const save = useMutation({
    mutationFn: (on: boolean) => storageApi.updateLocation(location.id, { playback_allowed: on }),
    onSuccess: (l) => {
      update(l);
      toast.success(l.playback_allowed === false ? "This location is now backup-only: playback won’t read from it." : "Playback may read from this location again.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save the setting.")),
  });
  return (
    <div className="rounded-xl border px-4" data-testid="playback-allowed">
      <SwitchRow
        title="Playback may read from here"
        description={
          library
            ? "This location holds a library, and a library always plays. Use a general-purpose location for backups that should stay out of playback."
            : "Turn this off for a backup-only location (the backups Sonara Quality keeps of replaced audio, say): streams, playback fallbacks and stored streaming variants never read from it, so a cloud bucket used for backups isn’t charged for listening. Copies stay where they are; nothing is moved or deleted."
        }
        control={(p) => <Switch {...p} checked={location.playback_allowed !== false} onCheckedChange={(on) => save.mutate(on)} disabled={library || save.isPending} />}
      />
    </div>
  );
}

/** Phase 34: whether an exhausted allowance elsewhere may switch playback to this location. */
function PaidFallback({ location }: { location: StorageLocation }) {
  const update = useLocationCache(location.id);
  const save = useMutation({
    mutationFn: (on: boolean) => storageApi.updateLocation(location.id, { paid_fallback: on }),
    onSuccess: (l) => {
      update(l);
      toast.success(l.paid_fallback ? "This location may serve as a paid fallback." : "This location is no longer a paid fallback.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save the setting.")),
  });
  return (
    <div className="rounded-xl border px-4" data-testid="paid-fallback">
      <SwitchRow
        title="May serve as a paid fallback"
        description="When an allowance for another location runs out and its actions include “Use a paid fallback location”, music plays from here instead (and counts against this location’s own allowances). Without this, Sonara never switches here because an allowance ran out. Failover during an outage doesn’t need it."
        control={(p) => <Switch {...p} checked={location.paid_fallback ?? false} onCheckedChange={(on) => save.mutate(on)} disabled={save.isPending} />}
      />
    </div>
  );
}

// --- events -------------------------------------------------------------------------------------------------------

function CommandBlock({ lines }: { lines: string[] }) {
  const text = lines.join("\n");
  return (
    <div className="flex min-w-0 items-start gap-2">
      <pre className="min-w-0 flex-1 overflow-x-auto rounded-md bg-muted px-2 py-1.5 font-mono text-xs whitespace-pre-wrap break-all">{text}</pre>
      <CopyButton value={text} label="Copy the commands" />
    </div>
  );
}

function EventsTab({ location }: { location: StorageLocation }) {
  const update = useLocationCache(location.id);
  const [url, setUrl] = useState<string | null>(null);
  const [replacing, setReplacing] = useState(false);
  const create = useMutation({
    mutationFn: () => storageApi.eventsToken(location.id),
    onSuccess: (r) => {
      setUrl(r.url);
      update();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t create the address.")),
  });
  if (location.provider.kind !== "s3") {
    return (
      <p className="text-sm text-muted-foreground" data-testid="events-unavailable">
        Provider event notifications are for S3-compatible services. Sonara finds changes here with scheduled scans.
      </p>
    );
  }
  const address = url ?? "<the address>";
  const bucket = location.bucket ?? "<bucket>";
  const declared = location.capabilities.event_notifications;
  return (
    <div className="grid gap-5" data-testid="events-tab">
      <div className="grid gap-1">
        <h3 className="text-sm font-semibold">Provider event notifications</h3>
        <p className="text-sm text-muted-foreground">
          A storage server that sends a notification when files are added or removed lets Sonara update the library right away instead of waiting for the next scan. Removed files are marked missing only after Sonara confirms they’re gone. Scheduled scans still run either way.
        </p>
        {declared === false && <p className="text-sm text-muted-foreground">This provider didn’t report event notifications as supported; if yours can send S3 event notifications to a webhook, the address still works.</p>}
      </div>
      <p className="text-sm" data-testid="events-status">
        {location.events.configured ? (location.events.enabled ? "An address is set up and events are being accepted." : "An address is set up.") : "No address yet."}
      </p>
      {url ? (
        <div className="grid gap-2" data-testid="events-url">
          <StorageNotice tone="warning">Copy the address now: Sonara shows it only once. Anyone with it can ask Sonara to look at files in this location, so treat it like a password.</StorageNotice>
          <div className="flex min-w-0 items-center gap-2">
            <Input readOnly value={url} aria-label="Event notification address" className="font-mono text-xs" onFocus={(e) => e.currentTarget.select()} />
            <CopyButton value={url} label="Copy the address" />
          </div>
        </div>
      ) : (
        <Button variant="outline" className="justify-self-start" onClick={() => (location.events.configured ? setReplacing(true) : create.mutate())} disabled={create.isPending} data-testid="events-create">
          <KeyRound aria-hidden /> {create.isPending ? "Creating…" : location.events.configured ? "Create a new address" : "Create address"}
        </Button>
      )}
      <div className="grid gap-4">
        <div className="grid gap-1.5">
          <h4 className="text-sm font-medium">MinIO</h4>
          <p className="text-xs text-muted-foreground">With the mc client (ALIAS is your server’s alias in mc): add a webhook target named sonara, restart MinIO, then send this bucket’s add and delete events to it.</p>
          <CommandBlock
            lines={[
              `mc admin config set ALIAS notify_webhook:sonara endpoint="${address}"`,
              "mc admin service restart ALIAS",
              `mc event add ALIAS/${bucket} arn:minio:sqs::sonara:webhook --event put,delete${location.prefix ? ` --prefix ${location.prefix}` : ""}`,
            ]}
          />
        </div>
        <div className="grid gap-1.5">
          <h4 className="text-sm font-medium">Garage and other S3-compatible servers</h4>
          <p className="text-xs text-muted-foreground">
            If the server can send S3 event notifications (ObjectCreated and ObjectRemoved) to a webhook, point it at the address. If it can’t, nothing is lost: scheduled scans pick up the changes.
          </p>
        </div>
        <div className="grid gap-1.5">
          <h4 className="text-sm font-medium">Amazon S3</h4>
          <p className="text-xs text-muted-foreground">
            S3 doesn’t call web addresses itself. Create an SNS topic with an HTTPS subscription to the address (Sonara confirms the subscription), then add an event notification on the bucket for “All object create events” and “All object removal events” that publishes to the topic.
          </p>
        </div>
      </div>
      <ConfirmDialog
        open={replacing}
        onOpenChange={setReplacing}
        title="Create a new address?"
        description="The current address stops working at once. Update the provider’s notification settings with the new one."
        confirmLabel="Create a new address"
        onConfirm={() => create.mutateAsync()}
      />
    </div>
  );
}

// --- page ---------------------------------------------------------------------------------------------------------

function DangerZone({ location }: { location: StorageLocation }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [confirming, setConfirming] = useState(false);
  const [references, setReferences] = useState<string[] | null>(null);
  const remove = async () => {
    try {
      await storageApi.deleteLocation(location.id);
      void queryClient.invalidateQueries({ queryKey: storageKeys.all });
      toast.success(`Deleted “${location.name}”. No files were deleted at the provider.`);
      router.push("/settings/storage");
    } catch (error) {
      if (isApiError(error) && error.status === 409) {
        const lines = referenceLines((error.details as { references?: LocationReferences } | null)?.references);
        setReferences(lines.length ? lines : [error.message]);
        toast.error("Something still uses this location.");
        return;
      }
      toast.error(errorMessage(error, "Couldn’t delete the location."));
      throw error;
    }
  };
  return (
    <SettingsSection id="danger-zone" title="Danger zone" className="border-destructive/40">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="max-w-xl text-sm text-muted-foreground">Deleting the location makes Sonara forget it. The files at the provider stay where they are.</p>
        <Button variant="destructive" onClick={() => setConfirming(true)} data-testid="location-delete">
          <Trash2 aria-hidden /> Delete location
        </Button>
      </div>
      {references && (
        <StorageNotice tone="bad" title="This location is still in use" testId="location-references">
          <ul className="grid list-disc gap-0.5 pl-4">
            {references.map((r) => (
              <li key={r}>{r}</li>
            ))}
          </ul>
        </StorageNotice>
      )}
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title={`Delete “${location.name}”?`}
        description="Sonara forgets this location and its settings. No files are deleted at the provider. A location that still holds a library folder, copies, cached files, rules or jobs can’t be deleted."
        confirmLabel="Delete location"
        destructive
        onConfirm={remove}
      />
    </SettingsSection>
  );
}

export function LocationDetailPage({ id }: { id: string }) {
  const detail = useQuery({ queryKey: storageKeys.location(id), queryFn: () => storageApi.location(id) });
  const flavors = useStorageFlavors();
  const update = useLocationCache(id);
  const [tab, setTab] = useState("overview");
  const [report, setReport] = useState<TestReport | null>(null);
  const [disabling, setDisabling] = useState(false);
  const test = useMutation({
    mutationFn: () => storageApi.testLocation(id),
    onSuccess: (r) => {
      setReport(r);
      update();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t run the test.")),
  });
  const enable = useMutation({
    mutationFn: () => storageApi.enableLocation(id),
    onSuccess: (l) => {
      update(l);
      toast.success(`${l.name} is enabled.`);
    },
    onError: (e) => toast.error(isApiError(e) && e.status === 409 ? "Test the connection first: enabling needs a passing test from the last day." : errorMessage(e, "Couldn’t enable it.")),
  });
  if (detail.isPending) return <Skeleton className="h-96" />;
  if (detail.isError)
    return (
      <div className="grid gap-4">
        <ErrorState error={detail.error} title={isApiError(detail.error) && detail.error.status === 404 ? "This storage location doesn’t exist" : "Couldn’t load the storage location"} onRetry={() => void detail.refetch()} />
        <Button asChild variant="outline" className="justify-self-start">
          <Link href="/settings/storage">
            <ArrowLeft aria-hidden /> Storage
          </Link>
        </Button>
      </div>
    );
  const l = detail.data;
  const gate = canEnable(l);
  return (
    <div className="grid min-w-0 gap-6" data-testid="location-page">
      <div className="grid gap-3">
        <Link href="/settings/storage" className="flex w-fit items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
          <ArrowLeft className="size-4" aria-hidden /> Storage
        </Link>
        <div className="flex min-w-0 flex-wrap items-end justify-between gap-3">
          <div className="grid min-w-0 gap-1.5">
            <h2 className="text-lg font-semibold tracking-tight break-words">{l.name}</h2>
            <div className="flex flex-wrap items-center gap-1.5">
              {l.enabled ? <ToneBadge tone="good">Enabled</ToneBadge> : <ToneBadge tone="neutral">Disabled</ToneBadge>}
              <ToneBadge tone="neutral">{PURPOSE_LABELS[l.purpose]}</ToneBadge>
              <ToneBadge tone="neutral">{TIER_LABELS[l.tier]}</ToneBadge>
              {l.mode === "read_only" && <ToneBadge tone="neutral">Read-only</ToneBadge>}
              {l.playback_allowed === false && <ToneBadge tone="neutral">Backup-only</ToneBadge>}
            </div>
            <p className="text-sm text-muted-foreground break-words">
              <Link href={`/settings/storage/providers/${encodeURIComponent(l.provider.id)}`} className="underline-offset-4 hover:underline">
                {l.provider.name}
              </Link>
              {providerLine(l.provider, flavors.data?.items) !== l.provider.name && ` · ${flavorLabel(l.provider.kind, l.provider.flavor, flavors.data?.items)}`}
              {l.library_root && (
                <>
                  {" "}
                  · library folder{" "}
                  <Link href="/settings/library" className="underline-offset-4 hover:underline">
                    “{l.library_root.name}”
                  </Link>
                </>
              )}
            </p>
            <p className="text-xs text-muted-foreground">
              {l.last_test_at ? `Last test ${l.last_test_ok ? "passed" : "failed"} ${formatRelativeTime(l.last_test_at)}.` : "Never tested."}
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" onClick={() => test.mutate()} disabled={test.isPending} data-testid="location-test">
              <Play aria-hidden /> {test.isPending ? "Testing…" : l.last_test_at ? "Test again" : "Test connection"}
            </Button>
            {l.enabled ? (
              <Button variant="outline" onClick={() => setDisabling(true)} data-testid="location-disable">
                <PowerOff aria-hidden /> Disable
              </Button>
            ) : (
              <Button onClick={() => enable.mutate()} disabled={!gate.ok || enable.isPending} aria-describedby={gate.ok ? undefined : "enable-reason"} data-testid="location-enable">
                <Power aria-hidden /> {enable.isPending ? "Enabling…" : "Enable"}
              </Button>
            )}
          </div>
        </div>
        {!l.enabled && !gate.ok && (
          <p id="enable-reason" className="text-sm text-muted-foreground" data-testid="enable-reason">
            {gate.reason}
          </p>
        )}
        {report && (
          <div className="rounded-2xl border bg-card p-4">
            <TestReportView report={report} />
          </div>
        )}
      </div>
      <Tabs value={tab} onValueChange={setTab} className="min-w-0 gap-4">
        <TabsList className="scrollbar-thin h-9 w-full justify-start overflow-x-auto overflow-y-hidden sm:w-fit">
          {[
            ["overview", "Overview"],
            ["settings", "Settings"],
            ["streaming", "Streaming"],
            ["events", "Events"],
          ].map(([value, label]) => (
            <TabsTrigger key={value} value={value} className="flex-none">
              {label}
            </TabsTrigger>
          ))}
        </TabsList>
        <div className="min-w-0 rounded-2xl border bg-card p-5 md:p-6">
          <TabsContent value="overview">
            <Overview location={l} />
          </TabsContent>
          <TabsContent value="settings">
            <SettingsTab key={l.id + l.created_at} location={l} />
          </TabsContent>
          <TabsContent value="streaming">
            <StreamingTab key={`${l.streaming_mode}-${l.url_expiry_s}-${l.route_local}-${l.route_remote}`} location={l} />
          </TabsContent>
          <TabsContent value="events">
            <EventsTab location={l} />
          </TabsContent>
        </div>
      </Tabs>
      <DangerZone location={l} />
      <ConfirmDialog
        open={disabling}
        onOpenChange={setDisabling}
        title={`Disable “${l.name}”?`}
        description={
          l.library_root
            ? "Sonara stops using this location. Music stored only here can’t be played until you enable it again, except copies cached on this server. Nothing is removed from the library."
            : "Sonara stops using this location. Nothing stored there is deleted."
        }
        confirmLabel="Disable"
        onConfirm={async () => {
          try {
            const updated = await storageApi.disableLocation(id);
            update(updated);
            toast.success(`${updated.name} is disabled.`);
          } catch (error) {
            toast.error(errorMessage(error, "Couldn’t disable it."));
            throw error;
          }
        }}
      />
    </div>
  );
}

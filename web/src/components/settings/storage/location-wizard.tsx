"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, ArrowRight, Check, FolderPlus, HardDrive, Play, Power, Puzzle, Server } from "lucide-react";
import Link from "next/link";
import { useMemo, useRef, useState, type ReactNode } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { ToneBadge } from "@/components/ui/tone-badge";
import { settingsApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { storageApi, storageKeys } from "@/lib/storage/api";
import {
  CACHE_PREFERENCE_LABELS,
  CONTENT_TYPE_LABELS,
  PURPOSE_LABELS,
  STREAMING_LABELS,
  TIER_LABELS,
  flavorLabel,
  formatCost,
} from "@/lib/storage/location-display";
import {
  GIB,
  WIZARD_STEPS,
  buildLocationIn,
  buildOptionsBody,
  buildProviderIn,
  buildWhereBody,
  canContinue,
  canEnable,
  groupFlavors,
  initialConnection,
  initialOptions,
  initialWhere,
  localProviderName,
  providerPlan,
  sourceKind,
  testSignature,
  validateConnection,
  validateOptions,
  validateWhere,
  type ConnectionDraft,
  type OptionsDraft,
  type ProviderSource,
  type WhereDraft,
  type WizardStep,
} from "@/lib/storage/location-form";
import type { Flavor, LocalFlavor, Provider, StorageLocation, TestReport } from "@/lib/storage/types";
import { formatBytes } from "@/lib/utils/format";
import { cn } from "@/lib/utils";
import { PageIntro } from "../settings-section";
import { ConnectionForm, OptionsForm, WhereForm } from "./location-fields";
import { locationHref } from "./storage-overview";
import { Fact, StorageNotice, TestReportView, useStorageFlavors } from "./storage-parts";

function sourceValue(source: ProviderSource | null): string {
  if (!source) return "";
  return source.mode === "existing" ? `existing:${source.provider.id}` : `new:${source.kind}:${source.flavor}`;
}

function flavorFor(source: ProviderSource | null, flavors: Flavor[] | undefined, localFlavor: LocalFlavor): Flavor | undefined {
  if (!source || !flavors) return undefined;
  const kind = sourceKind(source);
  const flavor = source.mode === "existing" ? source.provider.flavor : kind === "local" ? localFlavor : source.flavor;
  return flavors.find((f) => f.kind === kind && f.flavor === flavor) ?? (kind === "local" ? flavors.find((f) => f.kind === "local") : undefined);
}

/** The steps as a list: done steps can be revisited, later ones can't be skipped to. */
function Stepper({ step, onGo, maxReached }: { step: WizardStep; onGo: (s: WizardStep) => void; maxReached: number }) {
  const current = WIZARD_STEPS.findIndex((s) => s.id === step);
  return (
    <nav aria-label="Steps">
      <ol className="flex flex-wrap gap-1" data-testid="wizard-steps">
        {WIZARD_STEPS.map((s, i) => {
          const reachable = i <= maxReached && i !== current;
          const inner = (
            <>
              <span className={cn("grid size-5 place-items-center rounded-full text-[0.7rem] font-semibold tabular-nums", i < current ? "bg-brand text-brand-foreground" : i === current ? "bg-foreground text-background" : "bg-muted text-muted-foreground")} aria-hidden>
                {i < current ? <Check className="size-3" /> : i + 1}
              </span>
              {s.label}
            </>
          );
          return (
            <li key={s.id}>
              {reachable ? (
                <button type="button" onClick={() => onGo(s.id)} className="flex h-9 items-center gap-2 rounded-lg px-2.5 text-sm font-medium whitespace-nowrap text-muted-foreground outline-none hover:bg-accent/60 hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">
                  {inner}
                </button>
              ) : (
                <span aria-current={i === current ? "step" : undefined} className={cn("flex h-9 items-center gap-2 rounded-lg px-2.5 text-sm font-medium whitespace-nowrap", i === current ? "bg-accent text-foreground" : "text-muted-foreground opacity-70")}>
                  {inner}
                </span>
              )}
            </li>
          );
        })}
      </ol>
    </nav>
  );
}

function ChoiceTile({ value, title, description, icon: Icon }: { value: string; title: string; description?: string; icon: typeof Server }) {
  const id = `choice-${value.replace(/[^a-z0-9-]/gi, "-")}`;
  return (
    <Label htmlFor={id} className="flex min-w-0 cursor-pointer items-start gap-3 rounded-xl border p-3 has-[[data-state=checked]]:border-brand has-[[data-state=checked]]:bg-brand/5" data-testid="provider-choice" data-value={value}>
      <RadioGroupItem id={id} value={value} className="mt-0.5" />
      <Icon className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />
      <span className="grid min-w-0 gap-0.5">
        <span className="text-sm font-medium">{title}</span>
        {description && <span className="text-xs font-normal text-muted-foreground">{description}</span>}
      </span>
    </Label>
  );
}

function ProviderStep({ source, onSource }: { source: ProviderSource | null; onSource: (source: ProviderSource) => void }) {
  const flavors = useStorageFlavors();
  const providers = useQuery({ queryKey: storageKeys.providers, queryFn: storageApi.providers });
  if (flavors.isPending) return <Skeleton className="h-72" />;
  if (flavors.isError) return <ErrorState error={flavors.error} title="Couldn’t load the provider types" onRetry={() => void flavors.refetch()} />;
  const groups = groupFlavors(flavors.data.items);
  const existing = (providers.data?.items ?? []).filter((p) => !p.builtin);
  const choose = (value: string) => {
    if (value.startsWith("existing:")) {
      const provider = existing.find((p) => `existing:${p.id}` === value);
      if (provider) onSource({ mode: "existing", provider });
      return;
    }
    const [, kind, ...rest] = value.split(":");
    onSource({ mode: "new", kind: kind as Flavor["kind"], flavor: rest.join(":") });
  };
  return (
    <RadioGroup value={sourceValue(source)} onValueChange={choose} aria-label="Where the files are stored" className="grid gap-5">
      <section className="grid gap-2" aria-labelledby="choose-local">
        <h3 id="choose-local" className="text-sm font-semibold">
          On this server
        </h3>
        <ChoiceTile value="new:local:disk" icon={Server} title="This server (folder or mounted share: disk, SMB/CIFS, NFS)" description="A folder the Sonara containers can reach, including Docker-mounted SMB/CIFS and NFS shares." />
      </section>
      {groups.s3.length > 0 && (
        <section className="grid gap-2" aria-labelledby="choose-s3">
          <h3 id="choose-s3" className="text-sm font-semibold">
            S3-compatible services
          </h3>
          <div className="grid gap-2 sm:grid-cols-2">
            {groups.s3.map((f) => (
              <ChoiceTile key={f.flavor} value={`new:s3:${f.flavor}`} icon={HardDrive} title={f.label} description={f.description} />
            ))}
          </div>
        </section>
      )}
      <section className="grid gap-2" aria-labelledby="choose-modules">
        <h3 id="choose-modules" className="text-sm font-semibold">
          From modules
        </h3>
        {groups.module.length > 0 ? (
          <div className="grid gap-2 sm:grid-cols-2">
            {groups.module.map((f) => (
              <ChoiceTile key={f.flavor} value={`new:module:${f.flavor}`} icon={Puzzle} title={f.label} description={f.module ? `${f.description} From ${f.module.name}.` : f.description} />
            ))}
          </div>
        ) : (
          <p className="text-xs text-muted-foreground">
            No enabled module adds storage. Modules can add WebDAV, SFTP, Azure Blob Storage and more; find them under <Link href="/settings/modules?tab=directory" className="font-medium underline underline-offset-4">Modules</Link>.
          </p>
        )}
      </section>
      {existing.length > 0 && (
        <section className="grid gap-2" aria-labelledby="choose-existing">
          <h3 id="choose-existing" className="text-sm font-semibold">
            Or use a provider you already added
          </h3>
          <div className="grid gap-2 sm:grid-cols-2">
            {existing.map((p) => (
              <ChoiceTile
                key={p.id}
                value={`existing:${p.id}`}
                icon={p.kind === "module" ? Puzzle : p.kind === "local" ? Server : HardDrive}
                title={p.name}
                description={`${flavorLabel(p.kind, p.flavor, flavors.data.items)} · ${p.locations} location${p.locations === 1 ? "" : "s"}`}
              />
            ))}
          </div>
        </section>
      )}
    </RadioGroup>
  );
}

function ExistingProviderSummary({ provider, flavors }: { provider: Provider; flavors: Flavor[] | undefined }) {
  return (
    <div className="grid gap-3" data-testid="existing-provider">
      <dl className="grid gap-3 rounded-xl border p-4 sm:grid-cols-2">
        <Fact label="Provider">{provider.name}</Fact>
        <Fact label="Type">{flavorLabel(provider.kind, provider.flavor, flavors)}</Fact>
        {provider.endpoint_url && <Fact label="Endpoint">{<span className="font-mono text-xs break-all">{provider.endpoint_url}</span>}</Fact>}
        {provider.region && <Fact label="Region">{provider.region}</Fact>}
        {provider.credential && (
          <Fact label="Active credential">
            {provider.credential.label || "Credential"}
            {provider.credential.key_hint && <span className="font-mono text-xs text-muted-foreground"> {provider.credential.key_hint}</span>}
          </Fact>
        )}
      </dl>
      <p className="text-xs text-muted-foreground">
        The new location uses this provider’s connection and credentials. To change them, open the provider under{" "}
        <Link href={`/settings/storage/providers/${encodeURIComponent(provider.id)}`} className="font-medium underline underline-offset-4">
          Providers
        </Link>
        .
      </p>
    </div>
  );
}

function Review({ source, flavor, connection, where, options, flavors }: { source: ProviderSource; flavor: Flavor | undefined; connection: ConnectionDraft; where: WhereDraft; options: OptionsDraft; flavors: Flavor[] | undefined }) {
  const kind = sourceKind(source);
  const body = buildOptionsBody(options, kind);
  const whereBody = buildWhereBody(where, kind);
  const providerName = source.mode === "existing" ? source.provider.name : kind === "local" ? localProviderName(connection.localFlavor) : connection.providerName.trim();
  const place = kind === "local" ? whereBody.base_path : kind === "s3" ? `${whereBody.bucket}/${whereBody.prefix ?? ""}` : whereBody.prefix || "The whole storage";
  return (
    <dl className="grid gap-3 rounded-xl border p-4 sm:grid-cols-2" data-testid="wizard-review">
      <Fact label="Name">{whereBody.name}</Fact>
      <Fact label="Provider">
        {source.mode === "new" && kind === "local"
          ? providerName
          : `${providerName} · ${source.mode === "existing" ? flavorLabel(source.provider.kind, source.provider.flavor, flavors) : (flavor?.label ?? flavorLabel(kind, source.flavor))}`}
        {source.mode === "new" && kind !== "local" && <span className="text-muted-foreground"> (new)</span>}
      </Fact>
      <Fact label="Where">
        <span className="font-mono text-xs break-all">{place}</span>
      </Fact>
      <Fact label="For">
        {PURPOSE_LABELS[where.purpose]} · {where.mode === "read_only" ? "read-only" : "read and write"}
      </Fact>
      <Fact label="Tier and priority">
        {TIER_LABELS[options.tier]} · priority {options.priority}
      </Fact>
      <Fact label="Quota">{body.quota_bytes ? formatBytes(body.quota_bytes) : "None"}</Fact>
      <Fact label="Content">{body.media_types && body.media_types.length > 0 ? body.media_types.map((t) => CONTENT_TYPE_LABELS[t]).join(", ") : "Everything it can hold"}</Fact>
      {kind === "s3" && <Fact label="Streaming">{STREAMING_LABELS[options.streamingMode]}</Fact>}
      {kind !== "local" && <Fact label="Cache">{CACHE_PREFERENCE_LABELS[options.cachePolicy]}</Fact>}
      {kind !== "local" && options.pricing.per_gb_month != null && (
        <Fact label="Storage price">
          {formatCost(options.pricing.per_gb_month, options.pricing.currency)} per GB-month
          {body.quota_bytes ? <span className="text-muted-foreground"> · up to about {formatCost((body.quota_bytes / GIB) * options.pricing.per_gb_month, options.pricing.currency)} a month when full (estimate)</span> : null}
        </Fact>
      )}
    </dl>
  );
}

export function LocationWizard() {
  const queryClient = useQueryClient();
  const user = useCurrentUser();
  const flavors = useStorageFlavors();
  const providers = useQuery({ queryKey: storageKeys.providers, queryFn: storageApi.providers });
  const storageSettings = useQuery({ queryKey: queryKeys.settingsGroup("storage"), queryFn: () => settingsApi.get("storage"), retry: false });
  const [step, setStep] = useState<WizardStep>("provider");
  const [maxReached, setMaxReached] = useState(0);
  const [source, setSource] = useState<ProviderSource | null>(null);
  const [connection, setConnection] = useState<ConnectionDraft>(() => initialConnection(undefined));
  const [where, setWhere] = useState<WhereDraft>(initialWhere);
  const [options, setOptions] = useState<OptionsDraft>(() => initialOptions());
  const [shown, setShown] = useState<Partial<Record<WizardStep, boolean>>>({});
  const [test, setTest] = useState<{ report: TestReport; signature: string } | null>(null);
  const [testing, setTesting] = useState(false);
  const [testError, setTestError] = useState<string | null>(null);
  /** The location once it's saved (the existing-provider test saves it, switched off). */
  const [saved, setSaved] = useState<StorageLocation | null>(null);
  /** A provider created by an earlier save attempt, so a retry doesn't create it again. */
  const [createdProvider, setCreatedProvider] = useState<Provider | null>(null);
  /** The saved location and the signature it was last tested with. */
  const [locationTest, setLocationTest] = useState<{ id: string; signature: string; report: TestReport } | null>(null);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const [enabling, setEnabling] = useState(false);
  const [rootAdded, setRootAdded] = useState(false);
  const [addingRoot, setAddingRoot] = useState(false);
  const headingRef = useRef<HTMLHeadingElement>(null);

  const flavor = flavorFor(source, flavors.data?.items, connection.localFlavor);
  const kind = source ? sourceKind(source) : "s3";
  const signature = testSignature(source, connection, where);
  const connectionErrors = useMemo(() => validateConnection(source, connection, flavor), [source, connection, flavor]);
  const whereErrors = useMemo(() => validateWhere(where, kind), [where, kind]);
  const optionsErrors = useMemo(() => validateOptions(options, kind), [options, kind]);
  const gate = { source, connectionErrors, whereErrors, optionsErrors, test: test ? { ok: test.report.ok, signature: test.signature } : null, signature };
  const index = WIZARD_STEPS.findIndex((s) => s.id === step);
  const providerId = source?.mode === "existing" ? source.provider.id : (createdProvider?.id ?? null);
  /** This server needs no credentials, so an unsaved description can be tested; saved providers are tested through the saved location. */
  const testsUnsaved = source !== null && !saved && (source.mode === "new" || source.provider.kind === "local");

  const refresh = () => void queryClient.invalidateQueries({ queryKey: storageKeys.all });

  const go = (next: WizardStep) => {
    setStep(next);
    const i = WIZARD_STEPS.findIndex((s) => s.id === next);
    setMaxReached((m) => Math.max(m, i));
    window.requestAnimationFrame(() => headingRef.current?.focus());
  };

  const next = () => {
    const verdict = canContinue(step, gate);
    if (!verdict.ok) {
      setShown((s) => ({ ...s, [step]: true }));
      if (verdict.reason) toast.error(verdict.reason);
      return;
    }
    go(WIZARD_STEPS[index + 1].id);
  };

  const chooseSource = (s: ProviderSource) => {
    setSource(s);
    // A folder on this server becomes a music library in Library folders, so its location here is general storage.
    if (sourceKind(s) === "local") setWhere((w) => ({ ...w, purpose: "general", mode: "read_write" }));
    const f = flavorFor(s, flavors.data?.items, s.mode === "new" && s.kind === "local" ? (s.flavor as LocalFlavor) : "disk");
    setConnection(initialConnection(f));
    setOptions(initialOptions(f, storageSettings.data?.default_url_expiry_s ?? 300));
    setTest(null);
    setShown({});
    setMaxReached(0);
  };

  const ensureProvider = async (): Promise<string> => {
    if (!source) throw new Error("Choose a provider first.");
    if (createdProvider) return createdProvider.id;
    const plan = providerPlan(source, providers.data?.items ?? [], connection, flavor);
    if (plan.create === null) return plan.providerId;
    const created = await storageApi.createProvider(plan.create);
    setCreatedProvider(created);
    return created.id;
  };

  /** Creates the location (switched off), or updates it when it already exists. */
  const saveLocation = async (): Promise<StorageLocation> => {
    const id = await ensureProvider();
    const location = saved
      ? await storageApi.updateLocation(saved.id, { ...buildWhereBody(where, kind), ...buildOptionsBody(options, kind) })
      : await storageApi.createLocation(buildLocationIn(where, options, kind, id));
    setSaved(location);
    return location;
  };

  const runTest = async () => {
    if (!source) return;
    setTesting(true);
    setTestError(null);
    try {
      if (testsUnsaved) {
        const provider =
          source.mode === "existing"
            ? { name: source.provider.name, kind: source.provider.kind, flavor: source.provider.flavor, credential: { kind: "none" as const } }
            : buildProviderIn(source, connection, flavor);
        const report = await storageApi.testUnsaved(provider, { ...buildWhereBody(where, kind), ...buildOptionsBody(options, kind) });
        setTest({ report, signature });
      } else {
        const location = await saveLocation();
        const report = await storageApi.testLocation(location.id);
        setTest({ report, signature });
        setLocationTest({ id: location.id, signature, report });
        refresh();
      }
    } catch (error) {
      setTestError(errorMessage(error, "Couldn’t run the test."));
      toast.error(errorMessage(error, "Couldn’t run the test."));
    } finally {
      setTesting(false);
    }
  };

  const save = async () => {
    setSaving(true);
    setSaveError(null);
    try {
      let location = await saveLocation();
      if (!locationTest || locationTest.id !== location.id || locationTest.signature !== signature) {
        const report = await storageApi.testLocation(location.id);
        setLocationTest({ id: location.id, signature, report });
        location = await storageApi.location(location.id);
        setSaved(location);
      }
      // The keys are on the server now; drop them from this page.
      setConnection((c) => ({ ...c, secretAccessKey: "", sessionToken: "", values: Object.fromEntries(Object.entries(c.values).map(([k, v]) => [k, flavor?.fields.find((f) => f.key === k)?.type === "secret" ? "" : v])) }));
      setDone(true);
      refresh();
      toast.success(`Saved “${location.name}”. It stays off until you enable it.`);
      window.requestAnimationFrame(() => headingRef.current?.focus());
    } catch (error) {
      const message = errorMessage(error, "Couldn’t save the location.");
      const fields = isApiError(error) ? Object.entries(error.fieldErrors).map(([k, v]) => `${k}: ${v}`) : [];
      setSaveError(fields.length ? `${message} ${fields.join(" ")}` : message);
      toast.error(message);
    } finally {
      setSaving(false);
    }
  };

  const enable = async () => {
    if (!saved) return;
    setEnabling(true);
    try {
      const location = await storageApi.enableLocation(saved.id);
      setSaved(location);
      refresh();
      toast.success(`${location.name} is enabled.`);
    } catch (error) {
      toast.error(isApiError(error) && error.status === 409 ? "Test the connection first: enabling needs a passing test from the last day." : errorMessage(error, "Couldn’t enable it."));
    } finally {
      setEnabling(false);
    }
  };

  const addRoot = async () => {
    if (!saved) return;
    setAddingRoot(true);
    try {
      const root = await storageApi.addLibraryRoot({ storage_location_id: saved.id, name: saved.name });
      setRootAdded(true);
      void queryClient.invalidateQueries({ queryKey: queryKeys.libraryRoots });
      refresh();
      toast.success(`Added “${root.name}” to your library folders. Sonara scans it in the background.`);
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t add it as a music library."));
    } finally {
      setAddingRoot(false);
    }
  };

  const currentTest = test && test.signature === signature ? test : null;
  const staleTest = test && test.signature !== signature;
  const stepTitle: Record<WizardStep, string> = {
    provider: "Choose where the files are stored",
    connection: source?.mode === "existing" ? "Provider" : kind === "local" ? "Kind of folder" : "Connection and credentials",
    where: "Where in the storage",
    test: "Test the connection",
    options: "Options",
    save: "Review and save",
  };

  if (done && saved) {
    const enableGate = canEnable(saved);
    const passed = locationTest?.report.ok ?? saved.last_test_ok ?? false;
    const canAddRoot = saved.purpose === "library" && hasPermission(user, "library.manage") && !saved.library_root;
    return (
      <div className="grid min-w-0 gap-6" data-testid="wizard-done">
        <PageIntro title="Add a storage location" />
        <section className="grid min-w-0 gap-5 rounded-2xl border bg-card p-5 md:p-6" aria-labelledby="wizard-heading">
          <header className="grid gap-1">
            <h2 id="wizard-heading" ref={headingRef} tabIndex={-1} className="text-base font-semibold tracking-tight outline-none">
              Saved “{saved.name}”
            </h2>
            <p className="text-sm text-muted-foreground">
              {saved.enabled ? "It’s enabled: Sonara can use it now." : "It’s switched off. Sonara won’t use it until you enable it, and enabling needs a passing test."}
            </p>
          </header>
          {locationTest && locationTest.id === saved.id && <TestReportView report={locationTest.report} testId="saved-test-report" />}
          <div className="flex flex-wrap items-center gap-2">
            {saved.enabled ? (
              <ToneBadge tone="good">Enabled</ToneBadge>
            ) : (
              <Button onClick={() => void enable()} disabled={!enableGate.ok || !passed || enabling} aria-describedby={!enableGate.ok ? "enable-reason" : undefined} data-testid="wizard-enable">
                <Power aria-hidden /> {enabling ? "Enabling…" : "Enable"}
              </Button>
            )}
            {canAddRoot &&
              (rootAdded ? (
                <Button asChild variant="outline">
                  <Link href="/settings/library">Open library folders</Link>
                </Button>
              ) : (
                <Button variant="outline" onClick={() => void addRoot()} disabled={!saved.enabled || addingRoot} aria-describedby={!saved.enabled ? "add-root-reason" : undefined} data-testid="wizard-add-root">
                  <FolderPlus aria-hidden /> {addingRoot ? "Adding…" : "Add as a music library"}
                </Button>
              ))}
            <Button asChild variant="ghost">
              <Link href={locationHref(saved.id)}>Open the location</Link>
            </Button>
          </div>
          {!saved.enabled && !enableGate.ok && (
            <p id="enable-reason" className="text-sm text-muted-foreground" data-testid="enable-reason">
              {enableGate.reason} Open the location to change it and test again.
            </p>
          )}
          {canAddRoot && !saved.enabled && !rootAdded && (
            <p id="add-root-reason" className="text-sm text-muted-foreground">
              Enable it first, then add it as a music library.
            </p>
          )}
          {rootAdded && <StorageNotice tone="info">It’s a library folder now. Sonara indexes it in the background, reading tags with small partial reads instead of downloading every file.</StorageNotice>}
        </section>
      </div>
    );
  }

  let body: ReactNode = null;
  if (step === "provider")
    body =
      saved || createdProvider ? (
        // Something is saved already: switching providers here would leave it behind half-configured.
        <StorageNotice tone="info" testId="provider-locked">
          {saved ? `The location is already saved, switched off, with the provider “${saved.provider.name}”.` : `The provider “${createdProvider?.name ?? ""}” is already saved.`} To use another
          provider, finish here and delete it afterwards, or add another location.
        </StorageNotice>
      ) : (
        <ProviderStep source={source} onSource={chooseSource} />
      );
  if (step === "connection" && source)
    body =
      source.mode === "existing" ? (
        <ExistingProviderSummary provider={source.provider} flavors={flavors.data?.items} />
      ) : createdProvider ? (
        <StorageNotice tone="info" testId="provider-already-saved">
          The provider “{createdProvider.name}” is already saved. Change its connection or credentials on{" "}
          <Link href={`/settings/storage/providers/${encodeURIComponent(createdProvider.id)}`} className="font-medium underline underline-offset-4">
            its page
          </Link>
          .
        </StorageNotice>
      ) : (
        <ConnectionForm kind={source.kind} flavor={flavor} draft={connection} onChange={setConnection} errors={shown.connection ? connectionErrors : {}} />
      );
  if (step === "where" && source) body = <WhereForm kind={kind} where={where} onChange={setWhere} errors={shown.where ? whereErrors : {}} providerId={providerId} locationId={saved?.id ?? null} />;
  if (step === "test" && source)
    body = (
      <div className="grid gap-4">
        <p className="text-sm text-muted-foreground">
          {testsUnsaved
            ? "Sonara connects with these details, lists the folder, and (for read and write) writes, reads and deletes a small test file. Nothing is saved."
            : "Saved providers are tested through the location, so Sonara saves the location now, switched off, and tests it. You can still change everything before you finish."}
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <Button onClick={() => void runTest()} disabled={testing} data-testid="wizard-test">
            <Play aria-hidden /> {testing ? "Testing…" : testsUnsaved ? (test ? "Test again" : "Test connection") : "Save as disabled and test"}
          </Button>
          {staleTest && <span className="text-sm text-warning">The details changed since the last test. Test again.</span>}
        </div>
        {testError && <StorageNotice tone="bad" testId="wizard-test-error">{testError}</StorageNotice>}
        {currentTest && <TestReportView report={currentTest.report} />}
      </div>
    );
  if (step === "options" && source) body = <OptionsForm kind={kind} flavor={flavor} capabilities={currentTest?.report.capabilities ?? flavor?.capabilities ?? null} options={options} onChange={setOptions} errors={shown.options ? optionsErrors : {}} />;
  if (step === "save" && source)
    body = (
      <div className="grid gap-4">
        <Review source={source} flavor={flavor} connection={connection} where={where} options={options} flavors={flavors.data?.items} />
        <p className="text-sm text-muted-foreground">
          Saving {source.mode === "new" && kind !== "local" && !createdProvider ? "creates the provider, then " : ""}adds the location switched off and tests it again. You can enable it once the test passes.
        </p>
        {saveError && <StorageNotice tone="bad" testId="wizard-save-error">{saveError}</StorageNotice>}
      </div>
    );

  const verdict = canContinue(step, gate);
  return (
    <div className="grid min-w-0 gap-6" data-testid="location-wizard">
      <div className="grid gap-3">
        <Link href="/settings/storage" className="flex w-fit items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
          <ArrowLeft className="size-4" aria-hidden /> Storage
        </Link>
        <PageIntro title="Add a storage location" description="Connect a place to keep music or other files. Nothing changes for your library until you enable the location and use it." />
      </div>
      <Stepper step={step} maxReached={maxReached} onGo={go} />
      <section className="grid min-w-0 gap-5 rounded-2xl border bg-card p-5 md:p-6" aria-labelledby="wizard-heading" data-testid={`wizard-step-${step}`}>
        <h2 id="wizard-heading" ref={headingRef} tabIndex={-1} className="text-base font-semibold tracking-tight outline-none">
          {stepTitle[step]}
        </h2>
        {body}
        <footer className="flex flex-wrap items-center justify-between gap-2 border-t pt-4">
          {index > 0 ? (
            <Button variant="outline" onClick={() => go(WIZARD_STEPS[index - 1].id)} disabled={saving || testing}>
              <ArrowLeft aria-hidden /> Back
            </Button>
          ) : (
            <span />
          )}
          <div className="flex flex-wrap items-center justify-end gap-2">
            {step === "test" && !verdict.ok && verdict.reason && (
              <span id="continue-reason" className="text-sm text-muted-foreground">
                {verdict.reason}
              </span>
            )}
            {step === "save" ? (
              <Button onClick={() => void save()} disabled={saving} data-testid="wizard-save">
                {saving ? "Saving…" : "Save location"}
              </Button>
            ) : (
              <Button
                onClick={next}
                disabled={(step === "test" && !verdict.ok) || (step === "provider" && !source)}
                aria-describedby={step === "test" && !verdict.ok ? "continue-reason" : undefined}
                data-testid="wizard-next"
              >
                Continue <ArrowRight aria-hidden />
              </Button>
            )}
          </div>
        </footer>
      </section>
    </div>
  );
}

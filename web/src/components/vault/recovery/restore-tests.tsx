"use client";

/**
 * Sonara Vault (Phase 40), W2: Restore Tests (`/vault/restore-tests`, `vault.manage`). A test restores a recovery
 * point into a temporary database (and a drill folder for media), checks it and drops both; nothing reaches
 * production. Start one (a point and how much to test), follow it, and read each check, the duration and the
 * throughput. A server whose database role may not create databases answers "couldn't run here" with the reason.
 */
import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, ChevronRight, FlaskConical } from "lucide-react";
import { useId, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { browsable, explorerApi, explorerKeys, pointName } from "@/lib/vault/explorer";
import { errorReason } from "@/lib/vault/protected-action";
import {
  SCOPE_TEXT,
  TEST_SCOPES,
  checkLabel,
  restoreTestKeys,
  restoreTestsApi,
  testRefusal,
  testRunning,
  testStatus,
  throughputText,
  type RestoreTest,
  type TestScope,
} from "@/lib/vault/recovery";
import { durationText } from "@/lib/vault/restores";
import { formatBytes, formatDateTime } from "@/lib/utils/format";
import { Fact, JobProgress, RecoveryPage, RecoverySection, Refusal, ShowMore, When } from "./shared";

function StartTest() {
  const queryClient = useQueryClient();
  const scopeId = useId();
  const points = useInfiniteQuery({
    queryKey: explorerKeys.pointList,
    queryFn: ({ pageParam }) => explorerApi.points(pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  const readable = (points.data?.pages.flatMap((p) => p.items) ?? []).filter((p) => browsable(p) && (p.categories.includes("database") || p.kind === "legacy"));
  const [point, setPoint] = useState("");
  const [scope, setScope] = useState<TestScope>("metadata");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const start = async () => {
    setBusy(true);
    setError(null);
    try {
      await restoreTestsApi.start(point, scope);
      toast.success("The restore test started.");
      void queryClient.invalidateQueries({ queryKey: restoreTestKeys.all });
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
    }
  };
  const options = readable.map((p) => ({ value: p.id, label: pointName(p, formatDateTime) }));
  return (
    <RecoverySection id="vault-restore-test-start" title="Test a recovery point" description="Only points that hold the database can be tested.">
      {points.isPending ? (
        <LoadingRegion label="Loading recovery points">
          <ListSkeleton rows={1} />
        </LoadingRegion>
      ) : points.isError ? (
        <ErrorState error={points.error} title="Couldn’t load recovery points" onRetry={() => void points.refetch()} />
      ) : readable.length === 0 ? (
        <EmptyState title="No recovery point to test" description="Points that hold the database appear here once Sonara Vault has made one." />
      ) : (
        <form
          className="grid gap-4"
          onSubmit={(event) => {
            event.preventDefault();
            if (point) void start();
          }}
        >
          <FormField label="Recovery point" className="w-full sm:max-w-md">
            {(control) => <SelectField {...control} value={point} onValueChange={setPoint} options={options} placeholder="Choose a point" />}
          </FormField>
          {points.hasNextPage && (
            <div>
              <Button type="button" size="sm" variant="ghost" onClick={() => void points.fetchNextPage()} disabled={points.isFetchingNextPage}>
                {points.isFetchingNextPage ? "Loading…" : "Load older points"}
              </Button>
            </div>
          )}
          <fieldset className="grid gap-2">
            <legend className="mb-1 text-sm font-medium">What to test</legend>
            <RadioGroup value={scope} onValueChange={(v) => setScope(v as TestScope)} className="grid gap-2">
              {TEST_SCOPES.map((s) => (
                <div key={s} className="flex items-start gap-2 rounded-lg border p-3">
                  <RadioGroupItem id={`${scopeId}-${s}`} value={s} className="mt-0.5" aria-describedby={`${scopeId}-${s}-hint`} />
                  <div className="grid gap-0.5">
                    <Label htmlFor={`${scopeId}-${s}`}>{SCOPE_TEXT[s].label}</Label>
                    <p id={`${scopeId}-${s}-hint`} className="text-xs text-muted-foreground text-pretty">
                      {SCOPE_TEXT[s].description}
                    </p>
                  </div>
                </div>
              ))}
            </RadioGroup>
          </fieldset>
          {error !== null && <Refusal title="The test didn’t start">{testRefusal(errorReason(error)) ?? errorMessage(error)}</Refusal>}
          <div>
            <Button type="submit" disabled={!point || busy} data-testid="vault-restore-test-run">
              <FlaskConical aria-hidden /> {busy ? "Starting…" : "Start test"}
            </Button>
          </div>
        </form>
      )}
    </RecoverySection>
  );
}

function TestDetail({ test }: { test: RestoreTest }) {
  const live = useQuery({
    queryKey: restoreTestKeys.one(test.id),
    queryFn: () => restoreTestsApi.get(test.id),
    initialData: test,
    refetchInterval: (query) => (query.state.data && testRunning(query.state.data.status) ? 5000 : false),
  });
  const data = live.data ?? test;
  const report = data.report ?? {};
  const throughput = throughputText(report.throughput_bps, (n) => formatBytes(n));
  const checks = Object.entries(data.checks ?? {});
  return (
    <div className="grid gap-3 border-t pt-3" data-testid="vault-restore-test-detail">
      {testRunning(data.status) && <JobProgress jobId={data.job_id} label="Testing" message="The test restores into a temporary database and drops it afterwards." />}
      {data.status === "not_available" && (
        <Refusal title="This server can’t run restore tests" tone="warning">
          <p>{report.error ?? "The database role may not create databases."}</p>
          {report.reason === "createdb" && <p>Restore tests need Sonara’s database role to have the CREATEDB permission. Nothing was restored or changed.</p>}
        </Refusal>
      )}
      {data.status !== "not_available" && report.error && <Refusal title="The test failed">{report.error}</Refusal>}
      <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Fact term="Took">{durationText(data.duration_s ?? report.duration_s) ?? "Not finished"}</Fact>
        <Fact term="Throughput">{throughput ?? "Not measured"}</Fact>
        <Fact term="Restored">{typeof report.bytes_restored === "number" ? formatBytes(report.bytes_restored) : "Not recorded"}</Fact>
        <Fact term="Media checked">
          {data.media_sampled > 0 ? `${data.media_ok.toLocaleString("en-US")} of ${data.media_sampled.toLocaleString("en-US")} fine` : "None"}
        </Fact>
        {report.database && (
          <Fact term="Database">
            {[typeof report.database.tables === "number" ? `${report.database.tables.toLocaleString("en-US")} tables` : null, typeof report.database.rows === "number" ? `${report.database.rows.toLocaleString("en-US")} rows` : null].filter(Boolean).join(", ") || "Restored"}
          </Fact>
        )}
        {report.media && typeof report.media.files === "number" && (
          <Fact term="Media files">
            {[
              `${report.media.files.toLocaleString("en-US")} checked`,
              report.media.missing ? `${report.media.missing} missing` : null,
              report.media.mismatched ? `${report.media.mismatched} damaged` : null,
              typeof report.media.decoded === "number" ? `${report.media.decoded} decoded` : null,
              report.media.decode_failed ? `${report.media.decode_failed} didn’t decode` : null,
            ]
              .filter(Boolean)
              .join(", ")}
          </Fact>
        )}
      </dl>
      {checks.length > 0 && (
        <ul className="grid gap-1.5" aria-label="Checks">
          {checks.map(([name, check]) => {
            const status = testStatus(check.status);
            return (
              <li key={name} className="flex flex-wrap items-start gap-x-3 gap-y-1 rounded-lg border p-2 text-sm">
                <ToneBadge tone={check.status === "passed" ? "good" : check.status === "failed" ? "bad" : check.status === "not_available" ? "warning" : "neutral"}>
                  {check.status === "skipped" ? "Skipped" : check.status === "not_available" ? "Not checked" : status.label}
                </ToneBadge>
                <span className="grid min-w-0 flex-1 basis-48 gap-0.5">
                  <span className="font-medium">{checkLabel(name)}</span>
                  {typeof check.message === "string" && check.message && <span className="text-muted-foreground break-words">{check.message}</span>}
                </span>
              </li>
            );
          })}
        </ul>
      )}
      {(report.media_problems ?? []).length > 0 && (
        <details className="text-sm">
          <summary className="cursor-pointer">{(report.media_problems ?? []).length} media problems</summary>
          <ul className="mt-2 list-disc ps-5 text-muted-foreground">
            {(report.media_problems ?? []).slice(0, 50).map((p, i) => (
              <li key={`${p.audio_file_id ?? i}`}>{p.message ?? p.problem ?? "A problem"}</li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

function TestRow({ test }: { test: RestoreTest }) {
  const [open, setOpen] = useState(false);
  const status = testStatus(test.status);
  const scope = SCOPE_TEXT[test.scope as TestScope]?.label ?? test.scope;
  return (
    <li className="grid gap-2 rounded-xl border p-3" data-testid="vault-restore-test">
      <div className="flex flex-wrap items-center gap-3">
        <div className="grid min-w-0 flex-1 basis-56 gap-0.5">
          <span className="flex flex-wrap items-center gap-2">
            <span className="font-medium">{scope}</span>
            <ToneBadge tone={status.tone}>{status.label}</ToneBadge>
          </span>
          <span className="text-sm text-muted-foreground">
            <When at={test.created_at} prefix="Started" />
            {test.duration_s !== null && ` · took ${durationText(test.duration_s)}`}
          </span>
        </div>
        <Button size="sm" variant="outline" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
          {open ? <ChevronDown aria-hidden /> : <ChevronRight aria-hidden />} {open ? "Hide details" : "Details"}
        </Button>
      </div>
      {open && <TestDetail test={test} />}
    </li>
  );
}

export function RestoreTests() {
  const [status, setStatus] = useState("any");
  const filter = status === "any" ? null : status;
  const list = useInfiniteQuery({
    queryKey: restoreTestKeys.list(filter),
    queryFn: ({ pageParam }) => restoreTestsApi.list(filter, pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    refetchInterval: (query) => (query.state.data?.pages.some((p) => p.items.some((t) => testRunning(t.status))) ? 5000 : false),
  });
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  const options = [
    { value: "any", label: "Any result" },
    { value: "running", label: "Running" },
    { value: "queued", label: "Queued" },
    { value: "passed", label: "Passed" },
    { value: "failed", label: "Failed" },
    { value: "not_available", label: "Couldn’t run here" },
  ];
  return (
    <RecoveryPage
      title="Restore tests"
      permission="vault.manage"
      testId="vault-restore-tests"
      description="A backup is only as good as its restore. A test restores a recovery point into a temporary database, checks it, then drops it; nothing reaches your library."
    >
      <StartTest />
      <RecoverySection id="vault-restore-test-list" title="Tests" action={<FormField label="Result" className="w-full sm:w-56">{(control) => <SelectField {...control} value={status} onValueChange={setStatus} options={options} />}</FormField>}>
        {list.isPending ? (
          <LoadingRegion label="Loading restore tests">
            <ListSkeleton rows={3} />
          </LoadingRegion>
        ) : list.isError ? (
          <ErrorState error={list.error} title="Couldn’t load restore tests" onRetry={() => void list.refetch()} />
        ) : items.length === 0 ? (
          <EmptyState icon={FlaskConical} title={filter ? "No tests with this result" : "No restore tests yet"} description={filter ? "Try another result." : "Start one above to see that a recovery point really restores."} />
        ) : (
          <>
            <ul className="grid gap-2">
              {items.map((test) => (
                <TestRow key={test.id} test={test} />
              ))}
            </ul>
            <ShowMore hasMore={list.hasNextPage} loading={list.isFetchingNextPage} onLoad={() => void list.fetchNextPage()} />
          </>
        )}
      </RecoverySection>
    </RecoveryPage>
  );
}

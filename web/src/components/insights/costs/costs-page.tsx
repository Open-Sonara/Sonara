"use client";

/**
 * Sonara Insights (Phase 43), `/insights/costs`: what storage providers probably cost, by currency and never added up
 * across them; each provider's billing period with what is estimated, projected, billed and reported by a module as four
 * different things; the budgets of Storage's settings; and what the providers were asked for.
 */
import Link from "next/link";
import { StorageNotice } from "@/components/settings/storage/storage-parts";
import { Button } from "@/components/ui/button";
import { ToneBadge } from "@/components/ui/tone-badge";
import type { FilterNode } from "@/lib/insights/types";
import { useReportedCharges } from "@/lib/insights/w3/hooks";
import type { CostsPage, CurrencyCosts, ProviderAccount, ReportedCharge, StorageLimit } from "@/lib/insights/w3/types";
import { limitHref, limitLabel, UNKNOWN, writeLimit, writeValue } from "@/lib/insights/w3/words";
import { formatDay } from "@/lib/stats/stats";
import { cn } from "@/lib/utils";
import { Chart, KeyNumbers, LINK, numbersOf, Part, SectionBody, SectionPart, TextLink, ViewChoice } from "../w3/parts";
import { allEmpty, CourseChart, PeriodPage, type PeriodPageContext, Ways } from "../w3/period-page";
import { useAddressChoice } from "../w3/use-details";

type Context = PeriodPageContext<"costs">;
type Usage = NonNullable<CostsPage["usage"]["data"]>;
type Limits = NonNullable<CostsPage["limits"]["data"]>;

const money = (value: number | null | undefined, currency: string | null) => writeValue(value, `money:${currency ?? ""}`);
const range = (start: string, end: string) => `${formatDay(start)} – ${formatDay(end)}`;
const only = (currency: string): FilterNode => ({ field: "currency", op: "eq", value: currency });

export function CostsInsights() {
  return (
    <PeriodPage
      page="costs"
      dataset="costs"
      title="Costs"
      name="the costs"
      description="What your storage providers probably charge, from what Sonara stored, sent and asked for, and your prices."
      manage={{ href: "/settings/storage/usage", label: "Open Cloud usage" }}
      nothing={{
        when: (d) => allEmpty(d.estimates, d.accounts, d.usage) && d.estimates.message === null,
        title: "No storage provider was used in this period",
        description: "Costs are estimated for providers such as Amazon S3 or Cloudflare R2, with the prices you set for them. Choose another period, or add a storage location.",
      }}
    >
      {(context) => (
        <>
          <Estimates {...context} />
          <Accounts {...context} />
          <Budgets {...context} />
          <Used {...context} />
        </>
      )}
    </PeriodPage>
  );
}

// --- estimates ----------------------------------------------------------------------------------------------------------

function Estimates({ data, retry, details }: Context) {
  return (
    <SectionBody section={data.estimates} title="the estimated costs" onRetry={retry}>
      {({ notice, currencies }) => (
        <div className="grid min-w-0 grid-cols-1 gap-4">
          <KeyNumbers
            testId="costs-numbers"
            items={currencies.flatMap((c) => numbersOf(c.total, ["cost"]).map((n) => ({ ...n, key: `cost-${c.currency}`, label: currencies.length > 1 ? `Estimated cost in ${c.currency}` : "Estimated cost", href: details.href("cost", only(c.currency)) })))}
            note={currencies.length > 1 ? "Amounts in different currencies are never added up." : undefined}
          />
          <StorageNotice tone="info" testId="costs-notice">
            {notice}
          </StorageNotice>
          {currencies.length > 0 && <InCurrency currencies={currencies} retry={retry} section={data.estimates} open={details.open} />}
        </div>
      )}
    </SectionBody>
  );
}

function InCurrency({ currencies, retry, section, open }: { currencies: CurrencyCosts[]; retry: () => void; section: CostsPage["estimates"]; open: Context["details"]["open"] }) {
  const [currency, setCurrency] = useAddressChoice(
    "currency",
    currencies.map((c) => c.currency),
  );
  const costs = currencies.find((c) => c.currency === currency) ?? currencies[0];
  const base = only(costs.currency);
  return (
    <div className="grid min-w-0 grid-cols-1 gap-8">
      <div className="grid min-w-0 gap-3">
        {currencies.length > 1 && (
          <div className="justify-self-start">
            <ViewChoice label="Currency" value={costs.currency} options={currencies.map((c) => ({ value: c.currency, label: c.currency }))} onChange={setCurrency} testId="costs-currency" />
          </div>
        )}
        <Chart type="column" result={costs.over_time} options={{ metric: "cost" }} title={`Estimated cost over time, in ${costs.currency}`} height={240} headingLevel={3} onSelect={open("cost", base)} />
      </div>
      <Ways
        title="What it is for"
        testId="costs-split"
        section={{ ...section, data: costs }}
        name="what it is for"
        onRetry={retry}
        param="by"
        metric="cost"
        ways={[
          { value: "category", label: "Kind", result: (d) => d.by_category },
          { value: "provider", label: "Provider", result: (d) => d.by_provider },
          { value: "location", label: "Location", result: (d) => d.by_location },
        ]}
        chartTitle={(w) => `Estimated cost by ${{ category: "kind", provider: "provider", location: "storage location" }[w.value]}, in ${costs.currency}`}
        open={{ of: "cost", home: "costs", base }}
      />
    </div>
  );
}

// --- billing periods ------------------------------------------------------------------------------------------------------------

function Amount({ label, value, note }: { label: string; value: string; note: string }) {
  return (
    <div className="grid min-w-0 content-start gap-0.5">
      <dt className="text-xs font-medium text-muted-foreground">{label}</dt>
      <dd className={cn("text-lg font-semibold tracking-tight tabular-nums", value === UNKNOWN && "text-base font-medium text-muted-foreground")}>{value}</dd>
      <dd className="text-xs text-pretty text-muted-foreground">{note}</dd>
    </div>
  );
}

function ChargeLine({ charge }: { charge: ReportedCharge }) {
  return (
    <li>
      {range(charge.from, charge.to)}: <span className="font-medium tabular-nums">{money(charge.amount, charge.currency)}</span>, reported by the module {charge.module_name}
      {!charge.final && ", not final yet"}
    </li>
  );
}

function Account({ account, charges }: { account: ProviderAccount; charges: readonly ReportedCharge[] }) {
  const priced = account.prices !== null;
  return (
    <li className="grid min-w-0 gap-3 border-b py-4 last:border-b-0" data-testid="costs-account">
      <div className="grid min-w-0 gap-0.5">
        <h4 className="min-w-0 text-sm font-medium break-words">
          <bdi>{account.name}</bdi>
        </h4>
        <p className="text-xs text-muted-foreground">
          {account.backend} · Billing period {range(account.billing_period.start, account.billing_period.end)}
        </p>
      </div>
      {priced ? (
        <dl className="grid grid-cols-1 gap-x-5 gap-y-3 sm:grid-cols-3">
          <Amount label="So far" value={money(account.estimated, account.currency)} note="Estimated" />
          <Amount label="At the end of the period" value={money(account.projected, account.currency)} note="Projected: if it goes on like this" />
          <Amount label="On the bill" value={account.billed === null ? "Not entered" : money(account.billed, account.currency)} note={account.billed === null ? "Enter it once the bill is here" : "Entered from the bill"} />
        </dl>
      ) : (
        <p className="text-sm text-pretty text-muted-foreground">
          No prices are set, so nothing can be estimated.{" "}
          <TextLink href="/settings/storage/providers" className="text-foreground">
            Set them in Storage
          </TextLink>
        </p>
      )}
      {account.earlier.length > 0 && (
        <div className="grid gap-1 text-sm">
          <p className="text-xs font-medium text-muted-foreground">Earlier bills</p>
          <ul className="grid gap-1">
            {account.earlier.map((e) => (
              <li key={e.period_start} className="tabular-nums">
                {range(e.period_start, e.period_end)}: billed <span className="font-medium">{money(e.billed, e.currency)}</span>, estimated {money(e.estimated, e.currency)}
              </li>
            ))}
          </ul>
        </div>
      )}
      {charges.length > 0 && (
        <div className="grid gap-1 text-sm" data-testid="costs-reported">
          <p className="text-xs font-medium text-muted-foreground">Reported by modules. Sonara doesn’t check it and adds it to nothing.</p>
          <ul className="grid gap-1">
            {charges.map((c) => (
              <ChargeLine key={`${c.module_id}-${c.key}-${c.from}-${c.to}`} charge={c} />
            ))}
          </ul>
        </div>
      )}
    </li>
  );
}

function Accounts({ data, retry }: Context) {
  const reported = useReportedCharges(true);
  const charges = reported.data?.items ?? [];
  const known = new Set((data.accounts.data ?? []).map((a) => a.id));
  const others = charges.filter((c) => !known.has(c.provider));
  return (
    <Part
      title="Billing periods"
      testId="costs-accounts"
      description={
        <>
          The current one of each provider, whatever period is chosen above. <TextLink href="/settings/storage/usage">Enter what a bill said in Cloud usage</TextLink>
        </>
      }
    >
      <SectionBody section={data.accounts} title="the billing periods" onRetry={retry}>
        {(accounts) => (
          <ul className="min-w-0 rounded-2xl border bg-card px-4 md:px-5">
            {accounts.map((a) => (
              <Account key={a.id} account={a} charges={charges.filter((c) => c.provider === a.id)} />
            ))}
          </ul>
        )}
      </SectionBody>
      {others.length > 0 && (
        <div className="grid gap-1 text-sm" data-testid="costs-reported-others">
          <p className="text-muted-foreground">Modules also reported, for providers that aren’t listed here. Sonara doesn’t check it and adds it to nothing.</p>
          <ul className="grid gap-1">
            {others.map((c) => (
              <ChargeLine key={`${c.module_id}-${c.key}-${c.provider}-${c.from}-${c.to}`} charge={c} />
            ))}
          </ul>
        </div>
      )}
      {reported.isError && (
        <p className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground" role="status">
          What modules report couldn’t be loaded.
          <Button variant="outline" size="xs" onClick={() => void reported.refetch()}>
            Try again
          </Button>
        </p>
      )}
    </Part>
  );
}

// --- budgets and alerts -------------------------------------------------------------------------------------------------------------

/** `cache_hit_rate` is a minimum, the others are maximums. */
const isMinimum = (limit: StorageLimit) => limit.kind === "cache_hit_rate";

function LimitRow({ limit }: { limit: StorageLimit }) {
  const label = limitLabel(limit);
  const crossed = limit.used !== null && (isMinimum(limit) ? limit.used < limit.limit : limit.used >= limit.limit);
  const part = limit.percent === null || isMinimum(limit) ? null : Math.min(100, Math.max(0, limit.percent));
  return (
    <li className="grid min-w-0 gap-1.5 border-b py-3 last:border-b-0" data-testid={`limit-${limit.kind}`}>
      <div className="flex min-w-0 flex-wrap items-center justify-between gap-x-4 gap-y-1 text-sm">
        <span className="flex min-w-0 flex-wrap items-center gap-2">
          <Link href={limitHref(limit)} className={cn(LINK, "min-w-0 break-words")}>
            {label}
          </Link>
          {limit.stopped ? <ToneBadge tone="bad">Suspended</ToneBadge> : crossed && <ToneBadge tone={isMinimum(limit) ? "warning" : "bad"}>{isMinimum(limit) ? "Below" : "Reached"}</ToneBadge>}
        </span>
        <span className="tabular-nums">
          {limit.used === null ? `${isMinimum(limit) ? "Minimum" : "Limit"} ${writeLimit(limit.limit, limit)}` : `${writeLimit(limit.used, limit)} ${isMinimum(limit) ? "with a minimum of" : "of"} ${writeLimit(limit.limit, limit)}`}
        </span>
      </div>
      {part !== null && (
        <div className="h-1.5 w-full overflow-hidden rounded-full bg-muted" aria-hidden>
          <div className={cn("h-full rounded-full", crossed ? "bg-destructive" : part >= 90 ? "bg-warning" : "bg-chart")} style={{ width: `${part}%` }} />
        </div>
      )}
      <p className="text-xs text-pretty text-muted-foreground">
        {[
          limit.percent !== null && !isMinimum(limit) ? `${writeValue(limit.percent, "percent")} used` : "",
          limit.basis === "estimated" ? "estimated" : "",
          limit.period ? range(limit.period.start, limit.period.end) : "",
          limit.used === null ? (limit.scope === "person" ? "Counted for each person on their own" : "Storage looks once an hour") : "",
        ]
          .filter(Boolean)
          .join(" · ")}
      </p>
    </li>
  );
}

const list = (percents: readonly number[]) => percents.map((p) => `${p}%`).join(", ");

function Budgets({ data, retry }: Context) {
  return (
    <SectionPart
      title="Budgets and alerts"
      testId="costs-limits"
      description={
        <>
          Set in Storage, shown here. <TextLink href="/settings/storage/usage#usage-budget">Change them in Cloud usage</TextLink>
        </>
      }
      section={data.limits}
      name="the budgets"
      onRetry={retry}
    >
      {({ items, notice, warns_at, suspends_at }: Limits) => (
        <div className="grid min-w-0 gap-2">
          <ul className="min-w-0 rounded-2xl border bg-card px-4 md:px-5">
            {items.map((l, i) => (
              <LimitRow key={`${l.kind}-${l.scope}-${l.scope_id}-${i}`} limit={l} />
            ))}
          </ul>
          <p className="text-xs text-pretty text-muted-foreground">
            {warns_at.length > 0 && `Storage warns at ${list(warns_at)} of a budget. `}
            {suspends_at !== null && `At ${suspends_at}% it suspends cloud playback and pauses background work. `}
            {notice}
          </p>
        </div>
      )}
    </SectionPart>
  );
}

// --- what the providers were asked for ----------------------------------------------------------------------------------------------------

const USED = ["downloaded_bytes", "uploaded_bytes", "read_requests", "write_requests", "list_requests", "background_requests"] as const;

function Used({ data, retry, details }: Context) {
  return (
    <>
      <SectionPart title="What the providers were used for" testId="costs-usage" description="Counted by Sonara: what it sent them, fetched from them and asked them for." section={data.usage} name="the use of providers" onRetry={retry}>
        {({ total, over_time }) => (
          <>
            <KeyNumbers items={numbersOf(total, USED, { href: (m) => (m === "downloaded_bytes" ? details.href("provider_usage", null, { all: true }) : null) })} again testId="costs-usage-numbers" />
            <CourseChart result={over_time} metrics={USED} param="used" title={(m) => `${m} over time`} />
          </>
        )}
      </SectionPart>
      {data.usage.data && (
        <Ways<Usage>
          title="Which provider was used"
          testId="costs-usage-by"
          section={data.usage}
          name="the use of providers"
          onRetry={retry}
          param="used_by"
          metric="downloaded_bytes"
          type="table"
          ways={[
            { value: "provider", label: "Provider", result: (d) => d.by_provider },
            { value: "location", label: "Location", result: (d) => d.by_location },
          ]}
          chartTitle={(w) => `Use by ${w.value === "provider" ? "provider" : "storage location"}`}
          open={{ of: "provider_usage", home: "costs" }}
        />
      )}
    </>
  );
}


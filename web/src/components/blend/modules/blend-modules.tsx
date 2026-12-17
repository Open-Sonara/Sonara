"use client";

/**
 * Sonara Blend (Phase 42), W3: "Extensions" in a Blend's Settings (the `SETTINGS` slot): which modules this Blend uses
 * and for what, whether each worked (when one didn't, Sonara's own way was used instead and it says so), and for people
 * who may configure the Blend: choosing one, its settings, and taking it out. The list is sent whole with
 * `PATCH /blends/{id}` (`settings.rules.extensions`). Taste extensions are each person's own (on "My taste"), not here.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Puzzle, Trash2 } from "lucide-react";
import { useRef, useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { EmptyState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { ConfigFieldSpec } from "@/lib/api/types";
import { blendsApi, retryBlends } from "@/lib/blend/api";
import { blendKeys } from "@/lib/blend/keys";
import { EXTENSION_REASONS, type ExtensionChoice, extensionChoices, MAX_EXTENSIONS, notificationKeys, notificationsApi, type UsedExtension } from "@/lib/blend/notifications";
import { type ExtensionListing, type OfferedExtension, tasteApi, tasteKeys } from "@/lib/blend/taste";
import type { BlendDetail } from "@/lib/blend/types";
import { configBody, configControls, type ConfigDraft, configDraft } from "@/lib/modules/modules";
import { Loading, QueryProblem, readOnlyReason } from "../insights/states";

type Problems = Record<number, { row: string[]; fields: Record<string, string> }>;

/** The PATCH's field errors by position in the list: `settings.rules.extensions.2.config.limit`. */
export function extensionProblems(error: unknown): Problems {
  const out: Problems = {};
  if (!isApiError(error)) return out;
  for (const [key, messages] of Object.entries(error.fields)) {
    const found = /extensions\.(\d+)(?:\.config\.([\w-]+))?$/.exec(key);
    if (!found) continue;
    const n = Number(found[1]);
    const entry = (out[n] ??= { row: [], fields: {} });
    if (found[2]) entry.fields[found[2]] = messages[0] ?? "Check this setting.";
    else entry.row.push(...messages);
  }
  return out;
}

function schemaOf(offered: OfferedExtension | undefined): Record<string, ConfigFieldSpec> {
  return (offered?.fields ?? {}) as unknown as Record<string, ConfigFieldSpec>;
}

export function BlendModules({ blend }: { blend: BlendDetail }) {
  const client = useQueryClient();
  const used = useQuery({ queryKey: notificationKeys.extensions(blend.id), queryFn: () => notificationsApi.extensions(blend.id), retry: retryBlends });
  const listing = useQuery({ queryKey: tasteKeys.extensions, queryFn: tasteApi.extensions, retry: retryBlends });
  const headingRef = useRef<HTMLHeadingElement>(null);
  const [problems, setProblems] = useState<Problems>({});
  const save = useMutation({
    mutationFn: (extensions: ExtensionChoice[]) => blendsApi.update(blend.id, { expected_version: blend.version, settings: { rules: { extensions } } }),
    onSuccess: (updated) => {
      setProblems({});
      client.setQueryData(blendKeys.detail(blend.id), updated);
      void client.invalidateQueries({ queryKey: blendKeys.one(blend.id) });
    },
    onError: (e) => {
      const found = extensionProblems(e);
      setProblems(found);
      if (Object.keys(found).length === 0) toast.error(errorMessage(e, "Couldn’t change the extensions."));
    },
  });

  const blocked = readOnlyReason(blend);
  return (
    <section aria-labelledby="blend-modules" className="grid min-w-0 gap-4" data-testid="blend-modules">
      <div className="grid gap-1">
        <h2 id="blend-modules" ref={headingRef} tabIndex={-1} className="text-lg font-semibold tracking-tight outline-none">
          Extensions
        </h2>
        <p className="max-w-3xl text-sm text-muted-foreground">
          Modules of this server that can help make the playlist, score compatibility, count votes, add statistics or write challenge questions. They only get the taste of people who allow
          extensions, without names. When one doesn’t answer, Sonara uses its own way and says so.
        </p>
      </div>
      {used.isPending || listing.isPending ? (
        <Loading label="Loading the extensions" rows={2} />
      ) : used.isError || listing.isError ? (
        <QueryProblem error={used.error ?? listing.error} what="the extensions" onRetry={() => void (used.isError ? used.refetch() : listing.refetch())} />
      ) : (
        <Body
          blend={blend}
          items={used.data.items}
          canChange={used.data.can_change && !blocked}
          listing={listing.data}
          saving={save.isPending}
          problems={problems}
          onSave={(list) => save.mutateAsync(list)}
          onRemoved={() => headingRef.current?.focus()}
        />
      )}
      {blocked && used.data?.can_change && <p className="text-sm text-muted-foreground">{blocked}</p>}
    </section>
  );
}

function Body({
  blend,
  items,
  canChange,
  listing,
  saving,
  problems,
  onSave,
  onRemoved,
}: {
  blend: BlendDetail;
  items: UsedExtension[];
  canChange: boolean;
  listing: ExtensionListing;
  saving: boolean;
  problems: Problems;
  onSave: (list: ExtensionChoice[]) => Promise<unknown>;
  onRemoved: () => void;
}) {
  const kinds = new Map(listing.kinds.map((k) => [k.id, k]));
  const offered = listing.items.filter((i) => !kinds.get(i.kind)?.personal);
  const find = (e: Pick<UsedExtension, "module_id" | "key">) => offered.find((o) => o.module_id === e.module_id && o.key === e.key);
  const current = extensionChoices(items);
  const remove = async (n: number) => {
    try {
      await onSave(current.filter((_, i) => i !== n));
      toast.success("The extension was taken out.");
      onRemoved();
    } catch {
      // reported by the mutation
    }
  };
  return (
    <div className="grid min-w-0 gap-4">
      {items.length === 0 ? (
        <EmptyState icon={Puzzle} title="This Blend uses no extensions" description="Sonara’s own ways are used for everything." />
      ) : (
        <ul className="grid min-w-0 gap-3" aria-label="Extensions this Blend uses">
          {items.map((item, n) => (
            <UsedRow
              key={`${item.module_id}:${item.key}`}
              item={item}
              kindLabel={item.kind ? (kinds.get(item.kind)?.label ?? item.kind) : null}
              offered={find(item)}
              canChange={canChange}
              saving={saving}
              problem={problems[n]}
              onConfigure={(config) => onSave(current.map((c, i) => (i === n ? { ...c, config } : c)))}
              onRemove={() => void remove(n)}
            />
          ))}
        </ul>
      )}
      {canChange && <AddExtension blend={blend} current={current} offered={offered} kinds={kinds} saving={saving} problems={problems} onSave={onSave} />}
      {!canChange && items.length > 0 && <p className="text-xs text-muted-foreground">Only people who may change this Blend’s settings choose its extensions.</p>}
    </div>
  );
}

function UsedRow({
  item,
  kindLabel,
  offered,
  canChange,
  saving,
  problem,
  onConfigure,
  onRemove,
}: {
  item: UsedExtension;
  kindLabel: string | null;
  offered: OfferedExtension | undefined;
  canChange: boolean;
  saving: boolean;
  problem: Problems[number] | undefined;
  onConfigure: (config: Record<string, unknown>) => Promise<unknown>;
  onRemove: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const hasFields = Object.keys(offered?.fields ?? {}).length > 0;
  return (
    <li className="grid min-w-0 gap-2 rounded-xl border p-4" data-testid="blend-module-row">
      <div className="flex min-w-0 flex-wrap items-start justify-between gap-2">
        <div className="grid min-w-0 gap-0.5">
          <p className="flex flex-wrap items-center gap-2 text-sm font-medium">
            {item.label}
            {kindLabel && <ToneBadge tone="neutral">{kindLabel}</ToneBadge>}
            {!item.available && <ToneBadge tone="warning">Not in use</ToneBadge>}
          </p>
          <p className="text-xs text-muted-foreground">From {item.module_name ?? "a module that isn’t installed anymore"}</p>
          {item.description && <p className="text-sm text-muted-foreground">{item.description}</p>}
        </div>
        {canChange && (
          <div className="flex flex-wrap gap-1">
            {hasFields && (
              <Button variant="outline" size="sm" onClick={() => setEditing((v) => !v)} aria-expanded={editing}>
                Settings<span className="sr-only">: {item.label}</span>
              </Button>
            )}
            <Button variant="ghost" size="sm" onClick={onRemove} disabled={saving} aria-label={`Take out ${item.label}`}>
              <Trash2 aria-hidden /> Take out
            </Button>
          </div>
        )}
      </div>
      {item.failed && (
        <p className="flex items-start gap-2 text-sm" data-testid="blend-module-failed">
          <AlertTriangle aria-hidden className="mt-0.5 size-4 shrink-0 text-warning" />
          {item.kind === "statistics"
            ? "It didn’t answer the last time it was asked, so the statistics show no cards from it until it does."
            : item.kind === "challenge"
              ? "It didn’t answer the last time it was asked, so the questions were Sonara’s own."
              : "It didn’t answer the last time it was asked, so Sonara’s own way was used instead."}
        </p>
      )}
      {!item.available && item.reason && <p className="text-sm">{EXTENSION_REASONS[item.reason] ?? item.reason} Until then Sonara’s own way is used.</p>}
      {problem && problem.row.length > 0 && (
        <p role="alert" className="text-sm text-destructive">
          {problem.row.join(" ")}
        </p>
      )}
      {editing && offered && (
        <ExtensionSettings
          schema={schemaOf(offered)}
          config={item.config ?? {}}
          saving={saving}
          serverErrors={problem?.fields ?? {}}
          onSave={async (config) => {
            await onConfigure(config);
            toast.success("Settings saved.");
            setEditing(false);
          }}
        />
      )}
    </li>
  );
}

/** An extension's settings, from what the module declares. */
function ExtensionSettings({
  schema,
  config,
  saving,
  serverErrors,
  onSave,
  submitLabel = "Save settings",
}: {
  schema: Record<string, ConfigFieldSpec>;
  config: Record<string, unknown>;
  saving: boolean;
  serverErrors: Record<string, string>;
  onSave: (config: Record<string, unknown>) => Promise<unknown>;
  submitLabel?: string;
}) {
  const controls = configControls(schema);
  const [draft, setDraft] = useState<ConfigDraft>(() => configDraft(schema, config));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const shown = { ...serverErrors, ...errors };
  const set = (key: string, value: string | boolean) => setDraft((d) => ({ ...d, [key]: value }));
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const { values, errors: found } = configBody(schema, draft);
    setErrors(found);
    if (Object.keys(found).length === 0) void onSave(values).catch(() => undefined);
  };
  return (
    <form className="grid gap-4 border-t pt-3" noValidate onSubmit={submit}>
      {controls.map((c) =>
        c.kind === "boolean" ? (
          <SwitchRow key={c.key} className="py-0" title={c.title} description={c.description ?? undefined} control={(p) => <Switch {...p} checked={draft[c.key] === true} onCheckedChange={(v) => set(c.key, v)} />} />
        ) : (
          <FormField
            key={c.key}
            label={c.title}
            optional={!c.required}
            error={shown[c.key]}
            hint={[c.description, c.min !== null || c.max !== null ? `From ${c.min ?? "any"} to ${c.max ?? "any"}.` : null].filter(Boolean).join(" ") || undefined}
          >
            {(control) =>
              c.kind === "select" ? (
                <SelectField {...control} className="max-w-sm" value={String(draft[c.key] ?? "")} placeholder="Choose" onValueChange={(v) => set(c.key, v)} options={c.options} />
              ) : (
                <Input
                  {...control}
                  className={c.kind === "integer" || c.kind === "number" ? "max-w-40" : undefined}
                  type={c.kind === "password" ? "password" : "text"}
                  inputMode={c.kind === "integer" ? "numeric" : c.kind === "number" ? "decimal" : undefined}
                  autoComplete="off"
                  maxLength={c.maxLength ?? undefined}
                  value={String(draft[c.key] ?? "")}
                  onChange={(e) => set(c.key, e.target.value)}
                />
              )
            }
          </FormField>
        ),
      )}
      <Button type="submit" className="justify-self-start" disabled={saving}>
        {saving ? "Saving…" : submitLabel}
      </Button>
    </form>
  );
}

function AddExtension({
  current,
  offered,
  kinds,
  saving,
  problems,
  onSave,
}: {
  blend: BlendDetail;
  current: ExtensionChoice[];
  offered: OfferedExtension[];
  kinds: Map<string, ExtensionListing["kinds"][number]>;
  saving: boolean;
  problems: Problems;
  onSave: (list: ExtensionChoice[]) => Promise<unknown>;
}) {
  const choices = offered.filter((o) => !current.some((c) => c.module_id === o.module_id && c.key === o.key));
  const [picked, setPicked] = useState<string>("");
  const chosen = choices.find((o) => `${o.module_id}:${o.key}` === picked);
  if (offered.length === 0) return <p className="text-sm text-muted-foreground">No module on this server offers anything for Blends.</p>;
  if (current.length >= MAX_EXTENSIONS) return <p className="text-sm text-muted-foreground">A Blend uses at most {MAX_EXTENSIONS} extensions. Take one out to add another.</p>;
  if (choices.length === 0) return null;
  const kind = chosen ? kinds.get(chosen.kind) : undefined;
  const replaces = chosen && kind?.single ? current.filter((c) => offered.find((o) => o.module_id === c.module_id && o.key === c.key)?.kind === chosen.kind) : [];
  // the new one goes last, after the ones it doesn't replace: its errors come back at that place
  const problem = problems[current.length - replaces.length];
  const add = async (config: Record<string, unknown>) => {
    if (!chosen) return;
    const rest = current.filter((c) => !replaces.includes(c));
    await onSave([...rest, { module_id: chosen.module_id, key: chosen.key, config }]);
    toast.success(`${chosen.label} is used now.`);
    setPicked("");
  };
  return (
    <div className="grid max-w-3xl gap-3 rounded-xl border p-4" data-testid="blend-module-add">
      <FormField label="Use an extension">
        {(control) => (
          <SelectField
            {...control}
            value={picked}
            placeholder="Choose one"
            onValueChange={setPicked}
            options={choices.map((o) => ({ value: `${o.module_id}:${o.key}`, label: `${o.label} (${kinds.get(o.kind)?.label ?? o.kind}, from ${o.module_name})` }))}
          />
        )}
      </FormField>
      {chosen && (
        <div className="grid gap-2">
          <p className="text-sm text-muted-foreground">{chosen.description}</p>
          {kind?.single && <p className="text-sm">A Blend uses one extension for {kind.label.toLowerCase()}.{replaces.length > 0 ? " This one takes the place of the one in use." : ""}</p>}
          {problem && problem.row.length > 0 && (
            <p role="alert" className="text-sm text-destructive">
              {problem.row.join(" ")}
            </p>
          )}
          {Object.keys(chosen.fields).length > 0 ? (
            <ExtensionSettings key={picked} schema={schemaOf(chosen)} config={{}} saving={saving} serverErrors={problem?.fields ?? {}} onSave={add} submitLabel="Use it" />
          ) : (
            <Button className="justify-self-start" disabled={saving} onClick={() => void add({}).catch(() => undefined)}>
              Use it
            </Button>
          )}
        </div>
      )}
    </div>
  );
}

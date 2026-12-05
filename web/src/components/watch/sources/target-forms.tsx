"use client";

/**
 * Sonara Watch (Phase 37), WS: the forms that start watching something: a composition's versions, a discovery search,
 * a label, an artist's credits, an announcement feed or a module's own kind of target. Each sends `POST /watch/targets`;
 * the server validates everything again (caps, filters, the feed's address) and its message is shown as is.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, type ReactNode, useId, useState } from "react";
import { toast } from "sonner";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { versionsApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import {
  CREDIT_ROLE_LABELS,
  CREDIT_ROLES,
  type CreditRole,
  DEFAULT_MIN_CONFIDENCE,
  DEFAULT_VERSION_TYPES,
  keywordList,
  moduleFilters,
  PRIMARY_TYPE_LABELS,
  PRIMARY_TYPES,
  type PrimaryType,
  SECONDARY_TYPES,
  searchFilters,
  searchProblem,
  sourcesApi,
  sourcesKeys,
  TARGET_ACQUISITION_LABELS,
  type TargetIn,
  type TargetKindInfo,
  VERSION_TYPE_LABELS,
  VERSION_TYPES,
  type VersionType,
} from "@/lib/watch/sources";
import type { TargetKind, TargetView } from "@/lib/watch/types";
import { ChoiceGroup } from "./shared";

const ANY = "__any__";

function useCreate(onDone: (t: TargetView) => void) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: TargetIn) => sourcesApi.create(body),
    onSuccess: (t) => {
      void queryClient.invalidateQueries({ queryKey: sourcesKeys.all });
      toast.success(`Watching ${t.name}.`);
      onDone(t);
    },
  });
}

function FormShell({ title, description, error, pending, submitLabel, onSubmit, onCancel, children, testId }: { title: string; description: string; error: string | null; pending: boolean; submitLabel: string; onSubmit: () => void; onCancel: () => void; children: ReactNode; testId: string }) {
  return (
    <form
      className="grid gap-4"
      data-testid={testId}
      onSubmit={(e: FormEvent) => {
        e.preventDefault();
        onSubmit();
      }}
    >
      <DialogHeader>
        <DialogTitle>{title}</DialogTitle>
        <DialogDescription>{description}</DialogDescription>
      </DialogHeader>
      {children}
      {error && (
        <Alert variant="destructive">
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      )}
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onCancel}>
          Cancel
        </Button>
        <Button type="submit" disabled={pending}>
          {pending ? "Saving…" : submitLabel}
        </Button>
      </DialogFooter>
    </form>
  );
}

/** A searchable single choice (radio list) fed by a query. */
function PickList<T>({ label, items, getKey, render, value, onChange, emptyText }: { label: string; items: T[]; getKey: (item: T) => string; render: (item: T) => ReactNode; value: string | null; onChange: (key: string) => void; emptyText: string }) {
  const id = useId();
  if (items.length === 0) return <p className="text-sm text-muted-foreground">{emptyText}</p>;
  return (
    <RadioGroup aria-label={label} value={value ?? ""} onValueChange={onChange} className="max-h-56 gap-1 overflow-y-auto rounded-lg border p-2">
      {items.map((item) => {
        const key = getKey(item);
        return (
          <div key={key} className="flex items-start gap-2 rounded-md px-1 py-1.5">
            <RadioGroupItem value={key} id={`${id}-${key}`} className="mt-0.5" />
            <Label htmlFor={`${id}-${key}`} className="grid gap-0.5 text-sm font-normal">
              {render(item)}
            </Label>
          </div>
        );
      })}
    </RadioGroup>
  );
}

const CONFIDENCE_OPTIONS = [
  { value: "0.75", label: "Likely versions (75% sure or more)" },
  { value: "0.85", label: "Quite sure (85%)" },
  { value: "0.9", label: "Very sure (90%)" },
];

function acquisitionOptions(canAcquire: boolean) {
  return (["suggest", "wishlist", ...(canAcquire ? ["auto"] : [])] as string[]).map((v) => ({ value: v, label: TARGET_ACQUISITION_LABELS[v] }));
}

type FormProps = { onDone: (t: TargetView) => void; onCancel: () => void };

export function CompositionForm({ onDone, onCancel }: FormProps) {
  const user = useCurrentUser();
  const [q, setQ] = useState("");
  const query = useDebouncedValue(q.trim(), 300);
  const [composition, setComposition] = useState<string | null>(null);
  const [types, setTypes] = useState<VersionType[]>([...DEFAULT_VERSION_TYPES]);
  const [confidence, setConfidence] = useState(String(DEFAULT_MIN_CONFIDENCE));
  const [acquisition, setAcquisition] = useState("suggest");
  const [problem, setProblem] = useState<string | null>(null);
  const found = useQuery({ queryKey: ["watch", "targets", "compositions", query], queryFn: () => versionsApi.compositions({ q: query || undefined, limit: 10 }), staleTime: 30_000 });
  const create = useCreate(onDone);
  const submit = () => {
    setProblem(null);
    if (!composition) return setProblem("Choose a composition.");
    if (types.length === 0) return setProblem("Choose at least one kind of version.");
    create.mutate({ kind: "composition", subject: { composition_id: composition }, filters: { types, min_confidence: Number(confidence) }, acquisition_mode: acquisition });
  };
  return (
    <FormShell
      testId="watch-composition-form"
      title="Watch a composition"
      description="Sonara looks for new covers, remixes and other versions of the song on the music services set up here, and checks each one is really a version of it."
      error={problem ?? (create.isError ? errorMessage(create.error, "Couldn’t start watching it.") : null)}
      pending={create.isPending}
      submitLabel="Watch"
      onSubmit={submit}
      onCancel={onCancel}
    >
      <FormField label="Composition" hint="Songs from your library’s versions and relationships. A composition needs an original artist.">
        {(field) => <Input {...field} type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search by title or original artist" autoComplete="off" />}
      </FormField>
      {found.isPending ? (
        <p className="text-sm text-muted-foreground">Searching…</p>
      ) : (
        <PickList
          label="Compositions"
          items={found.data?.items ?? []}
          getKey={(c) => c.id}
          value={composition}
          onChange={setComposition}
          emptyText="No composition matches. Compositions come from recording relationships in your library."
          render={(c) => (
            <>
              <span>{c.title}</span>
              <span className="text-xs text-muted-foreground">{c.original_artist ?? "No original artist yet"}</span>
            </>
          )}
        />
      )}
      <ChoiceGroup legend="Versions to look for" choices={VERSION_TYPES.map((t) => ({ value: t, label: VERSION_TYPE_LABELS[t] }))} value={types} onChange={setTypes} testId="watch-version-types" />
      <div className="grid gap-4 sm:grid-cols-2">
        <FormField label="How sure Sonara must be">{(field) => <SelectField {...field} value={confidence} onValueChange={setConfidence} options={CONFIDENCE_OPTIONS} />}</FormField>
        <FormField label="What happens with a new version" hint={hasPermission(user, "acquisition.request") ? undefined : "Automatic downloads need the “Request downloads” permission."}>
          {(field) => <SelectField {...field} value={acquisition} onValueChange={setAcquisition} options={acquisitionOptions(hasPermission(user, "acquisition.request"))} />}
        </FormField>
      </div>
    </FormShell>
  );
}

const SEARCH_EMPTY = { provider: "musicbrainz", genre: "", tag: "", label: "", primary_type: "", secondary_type: "", version_type: "", date_from: "", date_to: "", country: "" };

export function SearchForm({ onDone, onCancel }: FormProps) {
  const [form, setForm] = useState<Record<string, string>>(SEARCH_EMPTY);
  const [problem, setProblem] = useState<string | null>(null);
  const create = useCreate(onDone);
  const set = (key: string) => (value: string) => setForm((f) => ({ ...f, [key]: value === ANY ? "" : value }));
  const text = (key: string, label: string, hint?: string, placeholder?: string) => (
    <FormField label={label} optional hint={hint}>
      {(field) => <Input {...field} value={form[key]} onChange={(e) => set(key)(e.target.value)} placeholder={placeholder} autoComplete="off" />}
    </FormField>
  );
  const choose = (key: string, label: string, values: readonly string[], labels?: Record<string, string>) => (
    <FormField label={label} optional>
      {(field) => (
        <SelectField {...field} value={form[key] || ANY} onValueChange={set(key)} options={[{ value: ANY, label: "Any" }, ...values.map((v) => ({ value: v, label: labels?.[v] ?? v.replace(/_/g, " ") }))]} />
      )}
    </FormField>
  );
  const deezer = form.provider === "deezer";
  const submit = () => {
    const filters = searchFilters(form);
    const why = searchProblem(filters);
    setProblem(why);
    if (!why) create.mutate({ kind: "search", subject: {}, filters });
  };
  return (
    <FormShell
      testId="watch-search-form"
      title="New discovery search"
      description="A saved search runs at most once a day and offers what it finds that’s new: never the whole catalog."
      error={problem ?? (create.isError ? errorMessage(create.error, "Couldn’t save the search.") : null)}
      pending={create.isPending}
      submitLabel="Save search"
      onSubmit={submit}
      onCancel={onCancel}
    >
      <FormField label="Search on">
        {(field) => (
          <SelectField
            {...field}
            value={form.provider}
            onValueChange={(v) => setForm({ ...SEARCH_EMPTY, provider: v, label: form.label, version_type: form.version_type })}
            options={[
              { value: "musicbrainz", label: "MusicBrainz (genres, tags, labels, types, dates, country)" },
              { value: "deezer", label: "Deezer (a label or a version type)" },
            ]}
          />
        )}
      </FormField>
      <div className="grid gap-4 sm:grid-cols-2">
        {!deezer && text("genre", "Genre", undefined, "shoegaze")}
        {!deezer && text("tag", "Tag", undefined, "1990s")}
        {text("label", "Label", "A label’s name, or its MusicBrainz id.")}
        {choose("version_type", "Version type", VERSION_TYPES, VERSION_TYPE_LABELS)}
        {!deezer && choose("primary_type", "Release type", PRIMARY_TYPES, PRIMARY_TYPE_LABELS)}
        {!deezer && choose("secondary_type", "Also", SECONDARY_TYPES)}
        {!deezer && text("date_from", "From", "YYYY, YYYY-MM or YYYY-MM-DD", "2026")}
        {!deezer && text("date_to", "Until", "YYYY, YYYY-MM or YYYY-MM-DD")}
        {!deezer && text("country", "Country", "Two letters, like DE or US.")}
      </div>
      <p className="text-xs text-muted-foreground">Searching by composer isn’t possible on MusicBrainz: watch one of their compositions for new versions instead.</p>
    </FormShell>
  );
}

export function LabelForm({ onDone, onCancel }: FormProps) {
  const [q, setQ] = useState("");
  const query = useDebouncedValue(q.trim(), 400);
  const [label, setLabel] = useState<string | null>(null);
  const [types, setTypes] = useState<PrimaryType[]>([]);
  const [problem, setProblem] = useState<string | null>(null);
  const hits = useQuery({ queryKey: sourcesKeys.labels(query), queryFn: ({ signal }) => sourcesApi.labels(query, signal), enabled: query.length >= 2, staleTime: 60_000, retry: false });
  const create = useCreate(onDone);
  const submit = () => {
    setProblem(null);
    if (!label) return setProblem("Search for the label and choose it.");
    create.mutate({ kind: "label", subject: { musicbrainz_label_id: label }, filters: types.length ? { primary_types: types } : {} });
  };
  return (
    <FormShell
      testId="watch-label-form"
      title="Watch a label"
      description="Sonara lists the label’s new releases from MusicBrainz, about once a day."
      error={problem ?? (create.isError ? errorMessage(create.error, "Couldn’t start watching it.") : null)}
      pending={create.isPending}
      submitLabel="Watch"
      onSubmit={submit}
      onCancel={onCancel}
    >
      <FormField label="Label">{(field) => <Input {...field} type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search MusicBrainz labels" autoComplete="off" />}</FormField>
      {query.length >= 2 &&
        (hits.isPending ? (
          <p className="text-sm text-muted-foreground">Searching MusicBrainz…</p>
        ) : hits.isError ? (
          <p className="text-sm text-destructive">{errorMessage(hits.error, "MusicBrainz didn’t answer.")}</p>
        ) : (
          <PickList
            label="Labels"
            items={hits.data?.items ?? []}
            getKey={(l) => l.musicbrainz_label_id}
            value={label}
            onChange={setLabel}
            emptyText="MusicBrainz knows no label by that name."
            render={(l) => (
              <>
                <span>{l.name}</span>
                <span className="text-xs text-muted-foreground">{[l.country, l.type, l.disambiguation].filter(Boolean).join(" · ") || "Label"}</span>
              </>
            )}
          />
        ))}
      <ChoiceGroup legend="Release types" hint="None chosen: every type." choices={PRIMARY_TYPES.map((t) => ({ value: t, label: PRIMARY_TYPE_LABELS[t] }))} value={types} onChange={setTypes} />
    </FormShell>
  );
}

export function CreditForm({ onDone, onCancel }: FormProps) {
  const [mbid, setMbid] = useState("");
  const [name, setName] = useState("");
  const [roles, setRoles] = useState<CreditRole[]>([]);
  const [problem, setProblem] = useState<string | null>(null);
  const create = useCreate(onDone);
  const submit = () => {
    setProblem(null);
    if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(mbid.trim())) return setProblem("Paste the artist’s MusicBrainz id.");
    if (roles.length === 0) return setProblem("Choose at least one role: roles are only watched when you ask.");
    create.mutate({ kind: "credit_role", subject: { musicbrainz_artist_id: mbid.trim(), name: name.trim() || undefined }, filters: { roles } });
  };
  return (
    <FormShell
      testId="watch-credit-form"
      title="Watch an artist’s credits"
      description="New releases where the artist is credited in the roles you choose. For an artist in your library, use the Watch panel on their page."
      error={problem ?? (create.isError ? errorMessage(create.error, "Couldn’t start watching their credits.") : null)}
      pending={create.isPending}
      submitLabel="Watch"
      onSubmit={submit}
      onCancel={onCancel}
    >
      <div className="grid gap-4 sm:grid-cols-2">
        <FormField label="MusicBrainz artist id">{(field) => <Input {...field} value={mbid} onChange={(e) => setMbid(e.target.value)} placeholder="00000000-0000-0000-0000-000000000000" autoComplete="off" />}</FormField>
        <FormField label="Name" optional>
          {(field) => <Input {...field} value={name} onChange={(e) => setName(e.target.value)} autoComplete="off" />}
        </FormField>
      </div>
      <ChoiceGroup legend="Roles" choices={CREDIT_ROLES.map((r) => ({ value: r, label: CREDIT_ROLE_LABELS[r] }))} value={roles} onChange={setRoles} />
    </FormShell>
  );
}

export function FeedForm({ onDone, onCancel }: FormProps) {
  const [url, setUrl] = useState("");
  const [keywords, setKeywords] = useState("");
  const create = useCreate(onDone);
  const submit = () => {
    const words = keywordList(keywords);
    create.mutate({ kind: "feed", subject: { url: url.trim() }, filters: words.length ? { keywords: words } : {} });
  };
  return (
    <FormShell
      testId="watch-feed-form"
      title="Add an announcement feed"
      description="A label’s or artist’s RSS or Atom feed. Its posts show up as unconfirmed announcements: Sonara never follows their links."
      error={create.isError ? errorMessage(create.error, "Couldn’t add the feed.") : null}
      pending={create.isPending}
      submitLabel="Add feed"
      onSubmit={submit}
      onCancel={onCancel}
    >
      <FormField label="Feed address">{(field) => <Input {...field} type="url" required value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://label.example/feed.xml" autoComplete="off" />}</FormField>
      <FormField label="Only posts mentioning" optional hint="Words separated by commas (at most 10).">
        {(field) => <Input {...field} value={keywords} onChange={(e) => setKeywords(e.target.value)} placeholder="vinyl, tour" autoComplete="off" />}
      </FormField>
    </FormShell>
  );
}

export function ModuleForm({ types, onDone, onCancel }: FormProps & { types: TargetKindInfo[] }) {
  const [moduleType, setModuleType] = useState(types[0]?.module_type ?? "");
  const [form, setForm] = useState<Record<string, string | boolean>>({});
  const [errors, setErrors] = useState<Record<string, string>>({});
  const create = useCreate(onDone);
  const spec = types.find((t) => t.module_type === moduleType);
  const submit = () => {
    if (!spec) return;
    const built = moduleFilters(spec.fields, form);
    setErrors(built.errors);
    if (Object.keys(built.errors).length === 0) create.mutate({ kind: "module", module_type: moduleType, subject: {}, filters: built.filters });
  };
  return (
    <FormShell
      testId="watch-module-form"
      title="Watch with a module"
      description="Kinds of targets that installed modules add. What a module finds is shown as unconfirmed; it never learns who watches."
      error={create.isError ? errorMessage(create.error, "Couldn’t start watching it.") : null}
      pending={create.isPending}
      submitLabel="Watch"
      onSubmit={submit}
      onCancel={onCancel}
    >
      <FormField label="Kind">
        {(field) => (
          <SelectField
            {...field}
            value={moduleType}
            onValueChange={(v) => {
              setModuleType(v);
              setForm({});
              setErrors({});
            }}
            options={types.map((t) => ({ value: t.module_type ?? "", label: t.label }))}
          />
        )}
      </FormField>
      {spec?.description && <p className="text-sm text-muted-foreground">{spec.description}</p>}
      {spec &&
        Object.entries(spec.fields).map(([name, field]) =>
          field.type === "boolean" ? (
            <div key={name} className="flex items-center gap-2">
              <Checkbox id={`module-field-${name}`} checked={form[name] === true} onCheckedChange={(on) => setForm((f) => ({ ...f, [name]: on === true }))} />
              <Label htmlFor={`module-field-${name}`} className="text-sm font-normal">
                {field.title}
              </Label>
            </div>
          ) : field.enum && field.enum.length > 0 ? (
            <FormField key={name} label={field.title} optional={!field.required} hint={field.description ?? undefined} error={errors[name]}>
              {(props) => (
                <SelectField {...props} value={String(form[name] ?? field.default ?? "")} onValueChange={(v) => setForm((f) => ({ ...f, [name]: v }))} options={(field.enum ?? []).map((v) => ({ value: String(v), label: String(v) }))} />
              )}
            </FormField>
          ) : (
            <FormField key={name} label={field.title} optional={!field.required} hint={field.description ?? undefined} error={errors[name]}>
              {(props) => (
                <Input
                  {...props}
                  inputMode={field.type === "string" ? undefined : "decimal"}
                  maxLength={field.max_length ?? undefined}
                  value={String(form[name] ?? "")}
                  onChange={(e) => setForm((f) => ({ ...f, [name]: e.target.value }))}
                  autoComplete="off"
                />
              )}
            </FormField>
          ),
        )}
    </FormShell>
  );
}

/** The create dialog for one kind (module types: the installed ones). */
export function NewTargetDialog({ kind, open, onOpenChange, moduleTypes = [] }: { kind: TargetKind; open: boolean; onOpenChange: (open: boolean) => void; moduleTypes?: TargetKindInfo[] }) {
  const close = () => onOpenChange(false);
  const props = { onDone: close, onCancel: close };
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-xl">
        {open &&
          (kind === "composition" ? (
            <CompositionForm {...props} />
          ) : kind === "search" ? (
            <SearchForm {...props} />
          ) : kind === "label" ? (
            <LabelForm {...props} />
          ) : kind === "credit_role" ? (
            <CreditForm {...props} />
          ) : kind === "feed" ? (
            <FeedForm {...props} />
          ) : kind === "module" ? (
            <ModuleForm {...props} types={moduleTypes} />
          ) : null)}
      </DialogContent>
    </Dialog>
  );
}

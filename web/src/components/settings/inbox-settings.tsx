"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, FolderInput, Plus, Trash2 } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { useLibraryRoots } from "@/components/inbox/inbox-shared";
import { WatchedFolders } from "@/components/inbox/watched-folders";
import { Button } from "@/components/ui/button";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { inboxApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { InboxRule, InboxSettings, InboxTemplateKind, LibraryRoot } from "@/lib/api/types";
import {
  inboxDestinations,
  insertPlaceholder,
  MODES,
  moveRule,
  MUSIC_VIDEO_TEMPLATE,
  newRule,
  OPERATIONS,
  PLACEHOLDERS,
  RULE_FIELDS,
  RULE_OPERATORS,
  sortRules,
  templateProblem,
  TEMPLATE_KINDS,
} from "@/lib/inbox/inbox";
import type { FieldErrors } from "@/lib/utils/validation";
import { PageIntro, SettingsSection } from "./settings-section";
import { useSettingsGroup } from "./use-settings-group";

const FIRST_WRITABLE = "first";
/** Every template the editor shows: the conditional ones, then music videos. */
const EDITOR_KINDS = [...TEMPLATE_KINDS, MUSIC_VIDEO_TEMPLATE];
const REQUIRED_KINDS = new Set<InboxTemplateKind>(["default", "music_video"]);

/** Client-side checks with the server's field keys (`templates.default`, `rules.0.value`), so errors land in place. */
function validate(value: InboxSettings): FieldErrors {
  const errors: FieldErrors = {};
  if (!Number.isInteger(value.stable_seconds) || value.stable_seconds < 10 || value.stable_seconds > 86400) errors.stable_seconds = "Use 10–86,400 seconds.";
  if (!value.marker_name.trim()) errors.marker_name = "Enter a file name.";
  for (const t of EDITOR_KINDS) {
    const template = value.templates[t.kind];
    if (!REQUIRED_KINDS.has(t.kind) && !template?.trim()) continue;
    const problem = templateProblem(template ?? "");
    if (problem) errors[`templates.${t.kind}`] = problem;
  }
  value.rules.forEach((rule, i) => {
    if (!rule.name.trim()) errors[`rules.${i}.name`] = "Give the rule a name.";
    if (!rule.value.trim()) errors[`rules.${i}.value`] = "Enter a value to compare.";
    if (rule.root_id.length !== 36) errors[`rules.${i}.root_id`] = "Choose a library.";
  });
  return errors;
}

/** Renumbers priorities in the order shown, so what you see is the order rules are tried in. */
function renumber(rules: InboxRule[]): InboxRule[] {
  return rules.map((r, i) => ({ ...r, priority: (i + 1) * 10 }));
}

function SaveFooter({ dirty, saving, onReset }: { dirty: boolean; saving: boolean; onReset: () => void }) {
  return (
    <>
      {dirty && (
        <Button type="button" variant="ghost" onClick={onReset}>
          Discard changes
        </Button>
      )}
      <Button type="submit" disabled={!dirty || saving}>
        {saving ? "Saving…" : "Save changes"}
      </Button>
    </>
  );
}

function RulesEditor({
  rules,
  destinations,
  errors,
  onChange,
}: {
  rules: InboxRule[];
  destinations: LibraryRoot[];
  errors: FieldErrors;
  onChange: (rules: InboxRule[]) => void;
}) {
  const sorted = sortRules(rules);
  const update = (index: number, patch: Partial<InboxRule>) => onChange(renumber(sorted.map((r, i) => (i === index ? { ...r, ...patch } : r))));
  return (
    <div className="grid gap-3" data-testid="inbox-rules">
      {sorted.length === 0 ? (
        <p className="text-sm text-muted-foreground">No rules: everything goes to the default library.</p>
      ) : (
        <ol className="grid gap-3" aria-label="Routing rules, tried in this order">
          {sorted.map((rule, i) => (
            <li key={i} className="grid min-w-0 gap-3 rounded-xl border bg-background/40 p-3" data-testid="inbox-rule">
              <div className="flex min-w-0 flex-wrap items-center gap-2">
                <span className="text-xs font-medium text-muted-foreground">Rule {i + 1}</span>
                <span className="ml-auto flex gap-1">
                  <Button type="button" size="icon-sm" variant="ghost" aria-label={`Move ${rule.name || `rule ${i + 1}`} up`} disabled={i === 0} onClick={() => onChange(moveRule(sorted, i, -1))}>
                    <ArrowUp aria-hidden />
                  </Button>
                  <Button
                    type="button"
                    size="icon-sm"
                    variant="ghost"
                    aria-label={`Move ${rule.name || `rule ${i + 1}`} down`}
                    disabled={i === sorted.length - 1}
                    onClick={() => onChange(moveRule(sorted, i, 1))}
                  >
                    <ArrowDown aria-hidden />
                  </Button>
                  <Button type="button" size="icon-sm" variant="ghost" aria-label={`Remove ${rule.name || `rule ${i + 1}`}`} onClick={() => onChange(renumber(sorted.filter((_, j) => j !== i)))}>
                    <Trash2 aria-hidden />
                  </Button>
                </span>
              </div>
              <div className="grid min-w-0 gap-3 sm:grid-cols-2">
                <FormField label="Name" error={errors[`rules.${i}.name`]}>
                  {(control) => <Input {...control} value={rule.name} maxLength={60} onChange={(e) => update(i, { name: e.target.value })} />}
                </FormField>
                <FormField label="Send to" error={errors[`rules.${i}.root_id`]}>
                  {(control) => (
                    <SelectField
                      {...control}
                      value={rule.root_id || "none"}
                      onValueChange={(v) => update(i, { root_id: v === "none" ? "" : v })}
                      options={[{ value: "none", label: "Choose a library" }, ...destinations.map((r) => ({ value: r.id, label: r.name }))]}
                    />
                  )}
                </FormField>
                <FormField label="When">
                  {(control) => (
                    <SelectField {...control} value={rule.field} onValueChange={(v) => update(i, { field: v })} options={RULE_FIELDS.map((f) => ({ value: f.value, label: f.label }))} />
                  )}
                </FormField>
                <FormField label="Comparison">
                  {(control) => (
                    <SelectField {...control} value={rule.operator} onValueChange={(v) => update(i, { operator: v })} options={RULE_OPERATORS.map((o) => ({ value: o.value, label: o.label }))} />
                  )}
                </FormField>
                <FormField label="Value" error={errors[`rules.${i}.value`]} hint={RULE_FIELDS.find((f) => f.value === rule.field)?.hint} className="sm:col-span-2">
                  {(control) => <Input {...control} value={rule.value} maxLength={200} onChange={(e) => update(i, { value: e.target.value })} />}
                </FormField>
              </div>
            </li>
          ))}
        </ol>
      )}
      <div>
        <Button type="button" variant="outline" size="sm" disabled={destinations.length === 0 || rules.length >= 50} onClick={() => onChange(renumber([...sorted, newRule(sorted, destinations[0]?.id ?? "")]))}>
          <Plus aria-hidden /> Add rule
        </Button>
      </div>
      <p className="text-xs text-muted-foreground">Rules are tried from top to bottom; the first that matches decides. Comparisons ignore case and accents.</p>
    </div>
  );
}

function TemplatePreview({ template }: { template: string }) {
  const [debounced, setDebounced] = useState(template);
  useEffect(() => {
    const timer = window.setTimeout(() => setDebounced(template), 400);
    return () => window.clearTimeout(timer);
  }, [template]);
  const problem = templateProblem(debounced);
  const preview = useQuery({
    queryKey: queryKeys.inboxTemplate(debounced),
    queryFn: ({ signal }) => inboxApi.previewTemplate(debounced, signal),
    enabled: !problem,
    retry: false,
    staleTime: 30_000,
  });
  return (
    <div className="grid min-w-0 gap-1.5 rounded-xl border bg-background/40 p-3" aria-live="polite" data-testid="template-preview">
      <p className="text-xs font-medium text-muted-foreground">Where your recent tracks would go</p>
      {problem ? (
        <p className="text-sm text-muted-foreground">{problem}</p>
      ) : preview.isPending ? (
        <Skeleton className="h-16" />
      ) : preview.isError ? (
        <p className="text-sm text-destructive">{isApiError(preview.error) && preview.error.status === 422 ? errorMessage(preview.error) : "Couldn’t preview this template."}</p>
      ) : preview.data.examples.length === 0 ? (
        <p className="text-sm text-muted-foreground">Your library has no tracks yet, so there’s nothing to show. The template is valid.</p>
      ) : (
        <ul className="grid gap-1">
          {preview.data.examples.map((e) => (
            <li key={e.track_id} className="min-w-0 font-mono text-xs break-all">
              {e.path}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function TemplatesEditor({ settings, errors, onChange }: { settings: InboxSettings; errors: FieldErrors; onChange: (kind: InboxTemplateKind, value: string | null) => void }) {
  const [active, setActive] = useState<InboxTemplateKind>("default");
  const inputs = useRef<Partial<Record<InboxTemplateKind, HTMLInputElement | null>>>({});
  const insert = (token: string) => {
    const input = inputs.current[active];
    const current = settings.templates[active] ?? "";
    const { value, caret } = insertPlaceholder(current, input?.selectionStart ?? null, input?.selectionEnd ?? null, token);
    onChange(active, value);
    window.requestAnimationFrame(() => {
      input?.focus();
      input?.setSelectionRange(caret, caret);
    });
  };
  const activeInfo = EDITOR_KINDS.find((t) => t.kind === active)!;
  const activeValue = settings.templates[active] ?? "";
  return (
    <div className="grid min-w-0 gap-4" data-testid="inbox-templates">
      <div className="grid gap-1.5">
        <p className="text-sm font-medium" id="placeholder-chips-label">
          Insert into “{activeInfo.label}”
        </p>
        <ul className="flex flex-wrap gap-1.5" aria-labelledby="placeholder-chips-label">
          {PLACEHOLDERS.map((p) => (
            <li key={p.token}>
              <button
                type="button"
                onClick={() => insert(p.token)}
                className="rounded-full border bg-background/40 px-2.5 py-1 font-mono text-xs outline-none transition-colors hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring"
                title={`${p.label}, e.g. ${p.example}`}
                aria-label={`Insert ${p.label} (${p.token})`}
              >
                {p.token}
              </button>
            </li>
          ))}
        </ul>
        <p className="text-xs text-muted-foreground">
          Every template needs {"{title}"}. Empty values disappear with their separators, folder names are made safe for every filesystem, and the real file extension is always used.
        </p>
      </div>
      <div className="grid gap-3">
        {EDITOR_KINDS.map((t) => {
          const value = settings.templates[t.kind];
          const error = errors[`templates.${t.kind}`];
          const required = REQUIRED_KINDS.has(t.kind);
          return (
            <FormField key={t.kind} label={t.label} hint={required ? t.description : `${t.description} Leave empty to use the next one that applies.`} error={error} optional={!required}>
              {(control) => (
                <Input
                  {...control}
                  ref={(el) => {
                    inputs.current[t.kind] = el;
                  }}
                  value={value ?? ""}
                  className="font-mono"
                  spellCheck={false}
                  maxLength={300}
                  onFocus={() => setActive(t.kind)}
                  onChange={(e) => onChange(t.kind, required ? e.target.value : e.target.value.trim() ? e.target.value : null)}
                  data-testid={`template-${t.kind}`}
                />
              )}
            </FormField>
          );
        })}
      </div>
      <div className="grid gap-1">
        <p className="text-sm font-medium">Preview of “{activeInfo.label}”</p>
        {activeValue.trim() ? <TemplatePreview template={activeValue} /> : <p className="text-sm text-muted-foreground">This template is empty, so the next one that applies is used.</p>}
      </div>
    </div>
  );
}

export function InboxSettingsPage() {
  const settings = useSettingsGroup("inbox", validate);
  const queryClient = useQueryClient();
  const roots = useLibraryRoots();
  const destinations = inboxDestinations(roots.data?.items ?? []);
  const value = settings.value;
  const set = (patch: Partial<InboxSettings>) => settings.setDraft((c) => ({ ...c, ...patch }));
  const operation = OPERATIONS.find((o) => o.value === value?.operation);
  const mode = MODES.find((m) => m.value === value?.mode);
  const save = async () => {
    if (await settings.save()) void queryClient.invalidateQueries({ queryKey: queryKeys.inboxAll });
  };
  return (
    <div className="grid min-w-0 gap-6">
      <form
        noValidate
        className="grid min-w-0 gap-6"
        onSubmit={(e) => {
          e.preventDefault();
          void save();
        }}
      >
        <PageIntro
          title="Inbox"
          description="Music dropped into the inbox folder (or a watched folder) is identified, organized and imported into your libraries. Off by default."
          actions={
            <Button asChild variant="outline" size="sm">
              <Link href="/library/inbox">
                <FolderInput aria-hidden /> Open inbox
              </Link>
            </Button>
          }
        />
        {settings.query.isPending ? (
          <Skeleton className="h-96" />
        ) : settings.query.isError ? (
          <ErrorState error={settings.query.error} title="Couldn’t load inbox settings" onRetry={() => void settings.query.refetch()} />
        ) : (
          value && (
            <>
              <SettingsSection title="Processing" footer={<SaveFooter dirty={settings.dirty} saving={settings.saving} onReset={settings.reset} />}>
                <div className="grid gap-4" data-testid="inbox-settings">
                  <SwitchRow
                    className="pt-0"
                    title="Process the inbox automatically"
                    description="The main inbox folder (watched folders below have their own switch). Off: nothing happens on its own, but “Process now” on the inbox page still works."
                    control={(p) => <Switch {...p} checked={value.enabled} onCheckedChange={(enabled) => set({ enabled })} />}
                  />
                  <FormField label="How often" hint={mode?.description}>
                    {(control) => <SelectField {...control} className="max-w-xs" value={value.mode} onValueChange={(v) => set({ mode: v })} options={MODES.map((m) => ({ value: m.value, label: m.label }))} />}
                  </FormField>
                  <FormField
                    label="Continuous folders are watched with"
                    hint={
                      value.watch_method === "auto"
                        ? "Filesystem events where they arrive. Folders on network shares (NFS, SMB…) are detected and checked every minute instead; the inbox page says which."
                        : "No filesystem events: every continuous folder is checked once a minute. Useful for unusual mounts where events go missing."
                    }
                  >
                    {(control) => (
                      <SelectField
                        {...control}
                        className="max-w-xs"
                        value={value.watch_method}
                        onValueChange={(v) => set({ watch_method: v })}
                        options={[
                          { value: "auto", label: "Filesystem events (automatic)" },
                          { value: "polling", label: "A check every minute" },
                        ]}
                      />
                    )}
                  </FormField>
                  <FormField
                    label="A folder is ready when"
                    hint={
                      value.readiness === "stable"
                        ? "Every file was seen twice with the same size and time, that long apart, and nothing in the folder changed meanwhile (files copied with their old dates can’t skip this)."
                        : "It contains the marker file (removed afterwards), and no file changed since the last look."
                    }
                  >
                    {(control) => (
                      <SelectField
                        {...control}
                        className="max-w-xs"
                        value={value.readiness}
                        onValueChange={(v) => set({ readiness: v })}
                        options={[
                          { value: "stable", label: "Nothing changed for a while" },
                          { value: "marker", label: "It contains a marker file" },
                        ]}
                      />
                    )}
                  </FormField>
                  {value.readiness === "stable" ? (
                    <FormField label="Unchanged for" error={settings.errors.stable_seconds} hint="10–86,400 seconds.">
                      {(control) => <NumberInput {...control} className="max-w-40" value={value.stable_seconds} onValueChange={(v) => set({ stable_seconds: v })} suffix="seconds" />}
                    </FormField>
                  ) : (
                    <FormField label="Marker file name" error={settings.errors.marker_name}>
                      {(control) => <Input {...control} className="max-w-xs font-mono" value={value.marker_name} maxLength={100} onChange={(e) => set({ marker_name: e.target.value })} />}
                    </FormField>
                  )}
                  <FormField label="How files get into the library" hint={operation?.description}>
                    {(control) => (
                      <SelectField {...control} className="max-w-xs" value={value.operation} onValueChange={(v) => set({ operation: v })} options={OPERATIONS.map((o) => ({ value: o.value, label: o.label }))} />
                    )}
                  </FormField>
                  <p className="text-xs text-muted-foreground text-pretty">
                    Every placement is written to a journal first, and temporary files never appear under the final name. A move across disks is a copy that’s checked (size
                    and SHA-256) before the original is removed.
                  </p>
                </div>
              </SettingsSection>

              <SettingsSection title="Destination" description="Only enabled, writable libraries marked “managed” can receive files." footer={<SaveFooter dirty={settings.dirty} saving={settings.saving} onReset={settings.reset} />}>
                {destinations.length === 0 && (
                  <p role="note" className="rounded-xl border border-warning/40 bg-warning/10 p-3 text-sm" data-testid="inbox-no-destination">
                    None of your libraries can receive files yet. In{" "}
                    <Link href="/settings/library" className="font-medium underline underline-offset-4">
                      Library folders
                    </Link>
                    , add or edit a library that’s managed and not read-only. Until then, files stay in the inbox (“no library”).
                  </p>
                )}
                <FormField label="Default library" hint="For the main inbox, when no routing rule matches (or the rule’s library can’t receive files). Watched folders can choose their own.">
                  {(control) => (
                    <SelectField
                      {...control}
                      className="max-w-md"
                      value={value.default_root_id ?? FIRST_WRITABLE}
                      onValueChange={(v) => set({ default_root_id: v === FIRST_WRITABLE ? null : v })}
                      options={[
                        { value: FIRST_WRITABLE, label: "The first writable managed library" },
                        ...destinations.map((r) => ({ value: r.id, label: r.name })),
                        ...(value.default_root_id && !destinations.some((r) => r.id === value.default_root_id) ? [{ value: value.default_root_id, label: "A library that can’t receive files" }] : []),
                      ]}
                    />
                  )}
                </FormField>
                <div className="grid gap-2">
                  <h3 className="text-sm font-semibold">Routing rules</h3>
                  <RulesEditor rules={value.rules} destinations={destinations} errors={settings.errors} onChange={(rules) => set({ rules })} />
                </div>
              </SettingsSection>

              <SettingsSection title="Identification and duplicates" footer={<SaveFooter dirty={settings.dirty} saving={settings.saving} onReset={settings.reset} />}>
                <div className="grid gap-4">
                  <SwitchRow
                    className="pt-0"
                    title="Recognize music without useful tags"
                    description="Uses Sonara’s fingerprint database, then AcoustID when the server has a key, like the recognition page. Uncertain matches go to quarantine, where you can pick the right one."
                    control={(p) => <Switch {...p} checked={value.identify} onCheckedChange={(identify) => set({ identify })} />}
                  />
                  <SwitchRow
                    title="Look files up on MusicBrainz before filing"
                    description="By the recording id in the tags, the recognized recording or the ISRC: fills in album, album artist, release type and year for routing and templates. Only when library enrichment uses MusicBrainz (Settings → Metadata)."
                    control={(p) => <Switch {...p} checked={value.lookup_metadata} onCheckedChange={(lookup_metadata) => set({ lookup_metadata })} />}
                  />
                  <FormField label="Music that can’t be identified (or only uncertainly)">
                    {(control) => (
                      <SelectField
                        {...control}
                        className="max-w-md"
                        value={value.unidentified}
                        onValueChange={(v) => set({ unidentified: v })}
                        options={[
                          { value: "quarantine", label: "Goes to quarantine for review" },
                          { value: "import", label: "Is imported with the “unidentified” template" },
                        ]}
                      />
                    )}
                  </FormField>
                  <FormField label="Duplicates of music already in a library">
                    {(control) => (
                      <SelectField
                        {...control}
                        className="max-w-md"
                        value={value.duplicates}
                        onValueChange={(v) => set({ duplicates: v })}
                        options={[
                          { value: "quarantine", label: "Go to quarantine" },
                          { value: "skip", label: "Stay in the inbox and aren’t tried again" },
                          { value: "import", label: "Are imported (the duplicates page lists them)" },
                        ]}
                      />
                    )}
                  </FormField>
                  <FormField
                    label="Files Sonara can’t catalog"
                    hint="Archives, other audio formats and the like. Text, cue sheets, playlists, images and subtitles always stay where they are."
                  >
                    {(control) => (
                      <SelectField
                        {...control}
                        className="max-w-md"
                        value={value.unsupported}
                        onValueChange={(v) => set({ unsupported: v })}
                        options={[
                          { value: "leave", label: "Stay in the inbox" },
                          { value: "quarantine", label: "Go to quarantine (“Unsupported format”)" },
                        ]}
                      />
                    )}
                  </FormField>
                  <FormField label="Files going to quarantine are" hint="Quarantine is a folder in Sonara’s data directory, sorted by date.">
                    {(control) => (
                      <SelectField
                        {...control}
                        className="max-w-xs"
                        value={value.quarantine_operation}
                        onValueChange={(v) => set({ quarantine_operation: v })}
                        options={[
                          { value: "move", label: "Moved there" },
                          { value: "copy", label: "Copied there (originals stay)" },
                        ]}
                      />
                    )}
                  </FormField>
                  <SwitchRow
                    title="Remove emptied inbox folders"
                    description="Only folders this run emptied (and their parents once empty); other folders and other files (.txt, .cue…) are never removed."
                    control={(p) => <Switch {...p} checked={value.remove_empty_folders} onCheckedChange={(remove_empty_folders) => set({ remove_empty_folders })} />}
                  />
                </div>
              </SettingsSection>

              <SettingsSection
                title="Folder templates"
                description="Where files go inside the destination library. The first template that applies wins: unidentified, soundtrack, various artists, compilation, multi-disc, single, album, then default. Tracks of one album folder share one album-level choice. Music videos use their own template, in the music videos folder."
                footer={<SaveFooter dirty={settings.dirty} saving={settings.saving} onReset={settings.reset} />}
              >
                <TemplatesEditor settings={value} errors={settings.errors} onChange={(kind, template) => set({ templates: { ...value.templates, [kind]: template } })} />
              </SettingsSection>
            </>
          )
        )}
      </form>
      <WatchedFolders destinations={destinations} />
    </div>
  );
}

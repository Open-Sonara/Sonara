"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useRef } from "react";
import { metadataApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import { serviceKeysHref } from "@/lib/integrations/service-keys";
import { LASTFM_KEY_MISSING } from "@/lib/metadata/enrichment";
import { Checkbox } from "@/components/ui/checkbox";
import { ListTextarea } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import type { LibrarySettings } from "@/lib/api/types";
import {
  TEMPLATE_PLACEHOLDER_HELP,
  TEMPLATE_PLACEHOLDERS,
  renderTemplatePreview,
  validateOrganizationTemplate,
} from "@/lib/utils/template";
import type { FieldErrors } from "@/lib/utils/validation";
import { VersionTemplates } from "./version-templates";

const ENRICHMENT_PROVIDERS = [
  { id: "embedded", label: "Embedded tags", description: "Metadata already inside your files. Nothing leaves the server." },
  {
    id: "musicbrainz",
    label: "MusicBrainz",
    description: "Contacts musicbrainz.org with each track’s title, artist names and ISRC (never the files) to fill in details, genres and languages. About one request per second.",
  },
  {
    id: "coverartarchive",
    label: "Cover Art Archive",
    description: "Contacts coverartarchive.org to download front covers for matched MusicBrainz releases.",
  },
  {
    id: "lastfm",
    label: "Last.fm tags",
    description: "Optional. Contacts last.fm with title and artist names to read popular tags for moods (and genres for tracks without any).",
  },
];

interface Props {
  value: LibrarySettings;
  onChange: (updater: (current: LibrarySettings) => LibrarySettings) => void;
  errors: FieldErrors;
}

export function LibrarySettingsFields({ value, onChange, errors }: Props) {
  const overview = useQuery({ queryKey: queryKeys.enrichmentOverview, queryFn: metadataApi.enrichmentOverview, retry: false, staleTime: 60_000 });
  const inSetup = usePathname()?.startsWith("/setup") ?? false;
  const templateRef = useRef<HTMLInputElement>(null);
  const preview = renderTemplatePreview(value.organization_template);
  const liveError = validateOrganizationTemplate(value.organization_template);
  const knownIds = new Set(ENRICHMENT_PROVIDERS.map((p) => p.id));
  const extraProviders = value.enrichment.providers.filter((p) => !knownIds.has(p));

  const insertPlaceholder = (name: string) => {
    const input = templateRef.current;
    const token = `{${name}}`;
    const current = value.organization_template;
    const start = input?.selectionStart ?? current.length;
    const end = input?.selectionEnd ?? current.length;
    const next = current.slice(0, start) + token + current.slice(end);
    onChange((c) => ({ ...c, organization_template: next }));
    requestAnimationFrame(() => {
      input?.focus();
      input?.setSelectionRange(start + token.length, start + token.length);
    });
  };

  const setEnrichment = (patch: Partial<LibrarySettings["enrichment"]>) =>
    onChange((c) => ({ ...c, enrichment: { ...c.enrichment, ...patch } }));

  return (
    <div className="grid gap-6">
      <div className="grid gap-3">
        <FormField
          label="Organization template"
          error={errors.organization_template}
          hint="Used only for files Sonara acquires. Existing files are never moved or renamed without your explicit action."
        >
          {(control) => (
            <Input
              {...control}
              ref={templateRef}
              className="font-mono"
              spellCheck={false}
              autoComplete="off"
              value={value.organization_template}
              onChange={(e) => onChange((c) => ({ ...c, organization_template: e.target.value }))}
            />
          )}
        </FormField>
        <div className="grid gap-1 rounded-lg bg-muted/60 px-3 py-2" aria-live="polite">
          <span className="text-xs text-muted-foreground">Example</span>
          <code className="break-all font-mono text-sm">
            {liveError ? <span className="text-muted-foreground">{liveError}</span> : preview}
          </code>
        </div>
        <div className="grid gap-1.5">
          <span className="text-xs text-muted-foreground" id="placeholder-help">
            Insert a placeholder at the cursor:
          </span>
          <div className="flex flex-wrap gap-1.5" role="group" aria-labelledby="placeholder-help">
            {TEMPLATE_PLACEHOLDERS.map((name) => (
              <button
                key={name}
                type="button"
                onClick={() => insertPlaceholder(name)}
                title={TEMPLATE_PLACEHOLDER_HELP[name]}
                className="rounded-md border bg-background/40 px-2 py-1 font-mono text-xs outline-none transition-colors duration-150 hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring"
              >
                {`{${name}}`}
                <span className="sr-only">: {TEMPLATE_PLACEHOLDER_HELP[name]}</span>
              </button>
            ))}
          </div>
        </div>
      </div>

      {!inSetup && <VersionTemplates value={value} onChange={onChange} errors={errors} />}

      <FormField
        label="Excluded patterns"
        error={errors.excluded_patterns}
        hint="One glob pattern per line. Matching files and folders are skipped by scans, e.g. **/.* or **/@eaDir/**."
      >
        {(control) => (
          <ListTextarea
            {...control}
            className="min-h-24 font-mono text-sm"
            spellCheck={false}
            value={value.excluded_patterns}
            onValueChange={(excluded_patterns) => onChange((c) => ({ ...c, excluded_patterns }))}
          />
        )}
      </FormField>

      <div className="grid gap-3 rounded-xl border p-4">
        <SwitchRow
          className="py-0"
          title="Metadata enrichment"
          description="Fill in missing tags and artwork from the sources below. Fields you edit or lock are never overwritten. To keep Sonara from contacting anything, untick MusicBrainz and Cover Art Archive or turn this off."
          control={(p) => <Switch {...p} checked={value.enrichment.enabled} onCheckedChange={(enabled) => setEnrichment({ enabled })} />}
        />
        <fieldset className="grid gap-2" disabled={!value.enrichment.enabled}>
          <legend className="sr-only">Enrichment sources</legend>
          {ENRICHMENT_PROVIDERS.map((provider) => {
            const id = `provider-${provider.id}`;
            const checked = value.enrichment.providers.includes(provider.id);
            // Last.fm needs its API key (Settings → Integrations → API keys); it can always be unticked, but only ticked once the key exists.
            const keyMissing = provider.id === "lastfm" && overview.data?.lastfm_key_configured === false;
            return (
              <div key={provider.id} className="flex items-start gap-3">
                <Checkbox
                  id={id}
                  checked={checked}
                  disabled={!value.enrichment.enabled || (keyMissing && !checked)}
                  onCheckedChange={(on) =>
                    setEnrichment({
                      providers: on
                        ? [...value.enrichment.providers, provider.id]
                        : value.enrichment.providers.filter((p) => p !== provider.id),
                    })
                  }
                  aria-describedby={`${id}-desc`}
                />
                <div className="grid gap-0.5">
                  <Label htmlFor={id} className="text-sm font-medium">
                    {provider.label}
                  </Label>
                  <span id={`${id}-desc`} className="text-xs text-muted-foreground">
                    {provider.description}
                    {keyMissing && (
                      <span className="block text-warning">
                        {LASTFM_KEY_MISSING}
                        {/* Not from the setup wizard: leaving it there would lose its place. */}
                        {!inSetup && (
                          <>
                            {" "}
                            <Link href={serviceKeysHref("lastfm")} className="font-medium text-brand-text underline underline-offset-4">
                              Add it now
                            </Link>
                          </>
                        )}
                      </span>
                    )}
                  </span>
                </div>
              </div>
            );
          })}
          {extraProviders.length > 0 && (
            <p className="text-xs text-muted-foreground">Also enabled: {extraProviders.join(", ")}</p>
          )}
          {errors["enrichment.providers"] && (
            <p role="alert" className="text-[0.8rem] text-destructive">
              {errors["enrichment.providers"]}
            </p>
          )}
        </fieldset>
        <div className="grid gap-0 border-t pt-1">
          <SwitchRow
            title="Fetch artwork"
            description="Download album artwork when a file has none."
            disabled={!value.enrichment.enabled}
            control={(p) => (
              <Switch
                {...p}
                checked={value.enrichment.fetch_artwork}
                disabled={!value.enrichment.enabled}
                onCheckedChange={(fetch_artwork) => setEnrichment({ fetch_artwork })}
              />
            )}
          />
          <SwitchRow
            className="pb-0"
            title="Prefer embedded artwork"
            description="Keep artwork that’s already inside your files over downloaded artwork."
            disabled={!value.enrichment.enabled}
            control={(p) => (
              <Switch
                {...p}
                checked={value.enrichment.prefer_embedded_artwork}
                disabled={!value.enrichment.enabled}
                onCheckedChange={(prefer_embedded_artwork) => setEnrichment({ prefer_embedded_artwork })}
              />
            )}
          />
        </div>
      </div>
    </div>
  );
}

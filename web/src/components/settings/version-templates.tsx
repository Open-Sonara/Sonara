"use client";

import { useQuery } from "@tanstack/react-query";
import { Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { versionsApi } from "@/lib/api/endpoints";
import type { LibrarySettings } from "@/lib/api/types";
import { VERSION_TEMPLATE_SAMPLE, renderTemplatePreview, validateOrganizationTemplate } from "@/lib/utils/template";
import type { FieldErrors } from "@/lib/utils/validation";

const SUGGESTED = "{original_artist}/{version_type}/{title}";

interface Props {
  value: LibrarySettings;
  onChange: (updater: (current: LibrarySettings) => LibrarySettings) => void;
  errors: FieldErrors;
}

/**
 * Phase 33: folders of their own for version types (nightcore → "{original_artist}/Nightcore/{title}"). The track's
 * main version type picks its template; everything else keeps the organization template.
 */
export function VersionTemplates({ value, onChange, errors }: Props) {
  const types = useQuery({ queryKey: ["versions", "types"], queryFn: versionsApi.types, staleTime: 5 * 60_000 });
  const templates = value.version_templates ?? {};
  const names = new Map((types.data?.items ?? []).map((t) => [t.slug, t.name]));
  const unused = (types.data?.items ?? []).filter((t) => t.slug !== "original" && t.slug !== "unknown" && !(t.slug in templates));
  const [adding, setAdding] = useState<string>("");
  const set = (next: Record<string, string>) => onChange((c) => ({ ...c, version_templates: next }));
  const add = () => {
    const slug = adding || unused[0]?.slug;
    if (!slug) return;
    set({ ...templates, [slug]: SUGGESTED });
    setAdding("");
  };
  return (
    <div className="grid gap-3 rounded-xl border p-4" data-testid="version-templates">
      <div className="grid gap-0.5">
        <span className="text-sm font-medium" id="version-templates-title">
          Folders for version types
        </span>
        <p className="text-[0.8rem] text-muted-foreground">
          Give covers, nightcore edits and other versions their own folders. The template of a track’s main version type is used instead of the one above; originals and other versions keep it. The version placeholders come from the track’s confirmed versions and credits. Nothing moves until a file is organized.
        </p>
      </div>
      {Object.keys(templates).length > 0 && (
        <ul className="grid gap-3" aria-labelledby="version-templates-title">
          {Object.entries(templates).map(([slug, template]) => {
            const problem = validateOrganizationTemplate(template);
            const id = `version-template-${slug}`;
            return (
              <li key={slug} className="grid gap-1.5">
                <label htmlFor={id} className="text-sm font-medium">
                  {names.get(slug) ?? slug}
                </label>
                <div className="flex min-w-0 items-center gap-2">
                  <Input
                    id={id}
                    className="min-w-0 flex-1 font-mono"
                    spellCheck={false}
                    autoComplete="off"
                    value={template}
                    aria-invalid={problem ? true : undefined}
                    aria-describedby={`${id}-note`}
                    onChange={(e) => set({ ...templates, [slug]: e.target.value })}
                  />
                  <Button
                    type="button"
                    size="icon-sm"
                    variant="ghost"
                    aria-label={`Remove the folder for ${names.get(slug) ?? slug}`}
                    onClick={() => set(Object.fromEntries(Object.entries(templates).filter(([key]) => key !== slug)))}
                  >
                    <Trash2 aria-hidden />
                  </Button>
                </div>
                <p id={`${id}-note`} className={problem ? "text-[0.8rem] text-destructive" : "break-all font-mono text-[0.8rem] text-muted-foreground"}>
                  {problem ?? `Example: ${renderTemplatePreview(template, VERSION_TEMPLATE_SAMPLE)}`}
                </p>
              </li>
            );
          })}
        </ul>
      )}
      {errors.version_templates && (
        <p role="alert" className="text-[0.8rem] text-destructive">
          {errors.version_templates}
        </p>
      )}
      {types.isError ? (
        <p className="text-[0.8rem] text-muted-foreground">Couldn’t load the version types.</p>
      ) : (
        unused.length > 0 && (
          <div className="flex flex-wrap items-center gap-2">
            <Select value={adding || unused[0].slug} onValueChange={setAdding}>
              <SelectTrigger className="w-56 max-w-full" aria-label="Version type to give a folder">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {unused.map((t) => (
                  <SelectItem key={t.slug} value={t.slug}>
                    {t.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Button type="button" variant="outline" size="sm" onClick={add} data-testid="version-templates-add">
              <Plus aria-hidden /> Add a folder
            </Button>
          </div>
        )
      )}
    </div>
  );
}

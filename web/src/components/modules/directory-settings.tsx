"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Pencil, RotateCcw } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { SettingsSection } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage, isApiError } from "@/lib/api/errors";
import {
  addressProblem,
  bodyOf,
  directorySettingsApi,
  directorySettingsKey,
  draftOf,
  isOfficial,
  officialDraft,
  FIELD_HINTS,
  FIELD_LABELS,
  fieldsOf,
  summaryOf,
  type DirectoryDraft,
  type DirectorySetting,
  type DirectorySettings,
} from "@/lib/modules/directory-settings";

/** After a change, everything read from the directories is read again. */
function useRefreshDirectories() {
  const queryClient = useQueryClient();
  return (data: DirectorySettings) => {
    queryClient.setQueryData(directorySettingsKey, data);
    void queryClient.invalidateQueries({ queryKey: ["modules", "registry"] });
    void queryClient.invalidateQueries({ queryKey: ["registry"] });
    void queryClient.invalidateQueries({ queryKey: ["flow", "templates"] });
  };
}

function fieldErrors(error: unknown): Partial<Record<string, string>> {
  if (!isApiError(error)) return {};
  const fields = (error.details as { fields?: Record<string, string[]> } | null)?.fields ?? {};
  return Object.fromEntries(Object.entries(fields).map(([k, v]) => [k, v.join(" ")]));
}

function DirectoryForm({ setting, project, onDone }: { setting: DirectorySetting; project: DirectorySettings["project_registry"]; onDone: () => void }) {
  const refresh = useRefreshDirectories();
  const [draft, setDraft] = useState<DirectoryDraft>(() => draftOf(setting, project));
  const official = officialDraft(setting, project);
  const [serverErrors, setServerErrors] = useState<Partial<Record<string, string>>>({});
  const save = useMutation({
    mutationFn: () => directorySettingsApi.save(setting.kind, bodyOf(setting.kind, draft)),
    onSuccess: (data) => {
      refresh(data);
      toast.success(`${setting.title} saved.`);
      onDone();
    },
    onError: (e) => {
      setServerErrors(fieldErrors(e));
      toast.error(errorMessage(e, "Couldn’t save the directory."));
    },
  });
  const urlProblem = addressProblem(draft.url);
  return (
    <form
      noValidate
      className="grid gap-3"
      onSubmit={(e) => {
        e.preventDefault();
        if (!urlProblem) save.mutate();
      }}
      data-testid={`directory-form-${setting.kind}`}
    >
      {fieldsOf(setting.kind).map((field) => (
        <FormField key={field} label={FIELD_LABELS[field]} hint={FIELD_HINTS[field]} error={field === "url" ? (urlProblem ?? serverErrors.url ?? null) : (serverErrors[field] ?? null)}>
          {(props) => (
            <Input
              {...props}
              value={draft[field] ?? ""}
              onChange={(e) => {
                setDraft((d) => ({ ...d, [field]: e.target.value }));
                setServerErrors((s) => ({ ...s, [field]: undefined }));
              }}
              placeholder={field === "url" ? "https://example.org/registry.json" : "Empty: none"}
              className="font-mono text-xs"
              spellCheck={false}
              autoComplete="off"
            />
          )}
        </FormField>
      ))}
      <div className="flex flex-wrap gap-2">
        <Button type="submit" disabled={save.isPending}>
          {save.isPending ? "Saving…" : "Save"}
        </Button>
        {official.url && (
          <Button type="button" variant="outline" onClick={() => setDraft(official)}>
            Fill in the official values
          </Button>
        )}
        <Button type="button" variant="ghost" onClick={onDone}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

function DirectoryRow({ setting, project }: { setting: DirectorySetting; project: DirectorySettings["project_registry"] }) {
  const refresh = useRefreshDirectories();
  const [editing, setEditing] = useState(false);
  const reset = useMutation({
    mutationFn: () => directorySettingsApi.reset(setting.kind),
    onSuccess: (data) => {
      refresh(data);
      toast.success(data.directories.find((d) => d.kind === setting.kind)?.source === "default" ? `${setting.title} uses the official directory again.` : `${setting.title} follows the server’s environment again.`);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change the directory.")),
  });
  const envUrl = setting.environment.url ?? null;
  const fallback = setting.environment_source ?? "environment";
  const badge = setting.source === "settings" ? "Set here" : setting.source === "default" ? "Official" : "Server’s environment";
  const problems = Object.entries(setting.problems);
  return (
    <li className="grid min-w-0 gap-3 rounded-xl border bg-background/40 p-3 text-sm" data-testid={`directory-setting-${setting.kind}`}>
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <span className="font-medium">{setting.title}</span>
        <ToneBadge tone="neutral">{badge}</ToneBadge>
        {setting.source === "settings" && isOfficial(setting) && <span className="text-xs text-muted-foreground">the official values</span>}
      </div>
      <p className="text-xs break-all text-muted-foreground" data-testid="directory-summary">
        {summaryOf(setting)}
        {setting.kind === "registry" && setting.url ? (setting.official_public_key ? " · official entries recognized" : " · no official key, so nothing counts as Official") : ""}
      </p>
      {problems.length > 0 && (
        <ul className="grid gap-1 text-xs text-destructive">
          {problems.map(([field, problem]) => (
            <li key={field}>
              {FIELD_LABELS[field as keyof typeof FIELD_LABELS]}: {problem}
            </li>
          ))}
        </ul>
      )}
      {setting.source === "settings" ? (
        fallback === "default" ? (
          <p className="text-xs text-muted-foreground">Replaces the official directory, which applies again with “Use the official directory”.</p>
        ) : (
          <p className="text-xs text-muted-foreground">
            Replaces <code className="font-mono">{setting.env.url}</code>
            {envUrl ? (
              <>
                {" "}
                (<span className="break-all">{envUrl}</span>)
              </>
            ) : (
              " (turned off there)"
            )}{" "}
            and its keys.
          </p>
        )
      ) : setting.source === "default" ? (
        <p className="text-xs text-muted-foreground">
          The Sonara project’s directory, used while nothing is set here or in <code className="font-mono">{setting.env.url}</code>. Setting it here replaces it without a restart.
        </p>
      ) : (
        <p className="text-xs text-muted-foreground">
          From <code className="font-mono">{setting.env.url}</code>
          {envUrl ? "" : " (set to nothing, so it’s off)"} and its keys. Setting it here replaces them without a restart.
        </p>
      )}
      {editing ? (
        <DirectoryForm setting={setting} project={project} onDone={() => setEditing(false)} />
      ) : (
        <div className="flex flex-wrap gap-2">
          <Button size="sm" variant="outline" onClick={() => setEditing(true)}>
            <Pencil aria-hidden /> {setting.source === "settings" ? "Change" : "Set here"}
          </Button>
          {setting.source === "settings" && (
            <Button size="sm" variant="ghost" onClick={() => reset.mutate()} disabled={reset.isPending}>
              <RotateCcw aria-hidden /> {fallback === "default" ? "Use the official directory" : "Use the server’s setting"}
            </Button>
          )}
        </div>
      )}
    </li>
  );
}

/** Settings → Modules → Directory: where the Sonara registry and the older directories are. */
export function DirectorySettingsSection() {
  const settings = useQuery({ queryKey: directorySettingsKey, queryFn: directorySettingsApi.get });
  return (
    <SettingsSection
      id="directory-settings"
      title="Directory addresses"
      description="Where Sonara finds modules, themes and templates, and the keys their lists are signed with. All three are the Sonara project’s official directories unless the server’s environment variables say otherwise; a directory set here replaces both for this server."
    >
      {settings.isPending ? (
        <Skeleton className="h-32" />
      ) : settings.isError ? (
        <ErrorState error={settings.error} title="Couldn’t load the directory settings" onRetry={() => void settings.refetch()} />
      ) : (
        <ul className="grid gap-2" data-testid="directory-settings">
          {settings.data.directories.map((d) => (
            <DirectoryRow key={d.kind} setting={d} project={settings.data.project_registry} />
          ))}
        </ul>
      )}
    </SettingsSection>
  );
}

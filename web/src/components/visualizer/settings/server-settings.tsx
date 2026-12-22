"use client";

/**
 * Sonara Visualizer (Phase 44): Settings → Visualizer in the server's section: the `visualizer` settings group (administrators).
 * What it offers and in which words: `lib/viz-app/settings.ts`. Settings of parts that aren't built are left out.
 */
import Link from "next/link";
import { NumberInput } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { Button } from "@/components/ui/button";
import { PageIntro, SettingsSection } from "@/components/settings/settings-section";
import { useSettingsGroup } from "@/components/settings/use-settings-group";
import type { VisualizerServerSettings } from "@/lib/api/types";
import { vizBuilt } from "@/lib/viz-app/nav";
import { offeredGroups, serverProblems, type ServerSetting } from "@/lib/viz-app/settings";

function Setting({ setting, value, error, onChange }: { setting: ServerSetting; value: VisualizerServerSettings; error?: string; onChange: (changes: Partial<VisualizerServerSettings>) => void }) {
  if (setting.type === "switch")
    return (
      <SwitchRow
        className="py-0"
        title={setting.label}
        description={setting.hint}
        control={(c) => <Switch {...c} checked={value[setting.key]} onCheckedChange={(on) => onChange({ [setting.key]: on })} data-testid={`viz-setting-${setting.key}`} />}
      />
    );
  return (
    <FormField label={setting.label} hint={setting.hint} error={error}>
      {(c) => (
        <NumberInput
          {...c}
          className="max-w-48"
          value={value[setting.key]}
          onValueChange={(n) => onChange({ [setting.key]: n })}
          suffix={setting.unit}
          disabled={setting.with !== undefined && !value[setting.with]}
          data-testid={`viz-setting-${setting.key}`}
        />
      )}
    </FormField>
  );
}

export function VisualizerServerSettingsPage() {
  const settings = useSettingsGroup("visualizer", serverProblems);
  const { value, errors } = settings;
  const set = (changes: Partial<VisualizerServerSettings>) => settings.setDraft((now) => ({ ...now, ...changes }));
  return (
    <div className="grid min-w-0 gap-6" data-testid="viz-server-settings">
      <PageIntro title="Visualizer" description="Moving pictures that follow the music, drawn by each person’s browser. These settings are for everyone on this server." />
      {settings.query.isPending ? (
        <Skeleton className="h-72 rounded-2xl" />
      ) : !value ? (
        <ErrorState error={settings.query.error} title="Couldn’t load the visualizer settings" onRetry={() => void settings.query.refetch()} />
      ) : (
        <form
          noValidate
          onSubmit={(event) => {
            event.preventDefault();
            void settings.save();
          }}
          className="grid min-w-0 gap-6"
        >
          <SettingsSection id="viz-on" title="On this server">
            <SwitchRow
              className="py-0"
              title="Visualizer"
              description="Off: its pages are gone for everyone and nothing can be started. Presets and settings are kept. Visualizers that come with modules and themes go on."
              control={(c) => <Switch {...c} checked={value.enabled} onCheckedChange={(enabled) => set({ enabled })} data-testid="viz-setting-enabled" />}
            />
          </SettingsSection>
          {offeredGroups(vizBuilt).map((group) => (
            <SettingsSection key={group.id} id={`viz-${group.id}`} title={group.title} description={group.description}>
              <div className="grid gap-5">
                {group.settings.map((s) => (
                  <Setting key={s.key} setting={s} value={value} error={errors[s.key]} onChange={set} />
                ))}
                {group.id === "lights" && vizBuilt("lights") && (
                  <p className="text-sm text-muted-foreground">
                    The lights themselves are added, checked and given to people on{" "}
                    <Link href="/visualizer/lights#devices" className="font-medium text-foreground underline underline-offset-4">
                      the Lights page
                    </Link>
                    .
                  </p>
                )}
              </div>
            </SettingsSection>
          ))}
          <div className="flex flex-wrap items-center justify-end gap-2">
            {settings.dirty && (
              <Button type="button" variant="ghost" onClick={settings.reset}>
                Discard changes
              </Button>
            )}
            <Button type="submit" disabled={!settings.dirty || settings.saving} data-testid="viz-server-save">
              {settings.saving ? "Saving…" : "Save changes"}
            </Button>
          </div>
        </form>
      )}
    </div>
  );
}

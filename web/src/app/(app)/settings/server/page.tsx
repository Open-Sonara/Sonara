"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, type ReactNode } from "react";
import { AccountSettingsFields } from "@/components/settings/account-settings-fields";
import { AudioSettingsFields } from "@/components/settings/audio-settings-fields";
import { BackgroundSettingsFields, useSettingsLimits } from "@/components/settings/background-settings-fields";
import { LibrarySettingsFields } from "@/components/settings/library-settings-fields";
import { PageIntro, SettingsSection } from "@/components/settings/settings-section";
import { RequirePermission } from "@/components/settings/settings-nav";
import { SubsonicCredentialsAdmin, SubsonicSettingsFields } from "@/components/settings/subsonic-admin";
import { useSettingsGroup } from "@/components/settings/use-settings-group";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import type { AnySettingsGroup, SettingsGroups } from "@/lib/api/types";
import {
  validateAudioSettings,
  validateBackgroundSettings,
  validateLibrarySettings,
  validateMatchingSettings,
} from "@/lib/utils/settings-validation";
import { MatchingSettingsFields } from "@/components/settings/acquisition-fields";
import type { FieldErrors } from "@/lib/utils/validation";

type FieldsProps<G extends AnySettingsGroup> = {
  value: SettingsGroups[G];
  onChange: (updater: (current: SettingsGroups[G]) => SettingsGroups[G]) => void;
  errors: FieldErrors;
};

function GroupForm<G extends AnySettingsGroup>({
  group,
  title,
  description,
  validate,
  Fields,
}: {
  group: G;
  title: string;
  description: ReactNode;
  validate?: (value: SettingsGroups[G]) => FieldErrors;
  Fields: (props: FieldsProps<G>) => ReactNode;
}) {
  const settings = useSettingsGroup(group, validate);
  return (
    <form
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        void settings.save();
      }}
    >
      <SettingsSection
        title={title}
        description={description}
        footer={
          settings.value && (
            <>
              {settings.dirty && (
                <Button type="button" variant="ghost" onClick={settings.reset}>
                  Discard changes
                </Button>
              )}
              <Button type="submit" disabled={!settings.dirty || settings.saving}>
                {settings.saving ? "Saving…" : "Save changes"}
              </Button>
            </>
          )
        }
      >
        {settings.query.isPending ? (
          <div className="grid gap-3" aria-hidden>
            <Skeleton className="h-24" />
            <Skeleton className="h-40" />
          </div>
        ) : settings.query.isError ? (
          <ErrorState error={settings.query.error} title={`Couldn’t load ${title.toLowerCase()}`} onRetry={() => void settings.query.refetch()} />
        ) : (
          settings.value && <Fields value={settings.value} onChange={settings.setDraft} errors={settings.errors} />
        )}
      </SettingsSection>
    </form>
  );
}

const TABS = ["audio", "library", "background", "accounts", "matching", "subsonic"] as const;

function ServerSettings() {
  const limits = useSettingsLimits();
  const max = limits.data?.max_download_concurrency;
  const params = useSearchParams();
  const router = useRouter();
  const requested = params.get("tab");
  const tab = (TABS as readonly string[]).includes(requested ?? "") ? (requested as string) : "audio";
  return (
    <div className="grid gap-5">
      <PageIntro title="Server settings" description="Preferences that apply to everyone on this server. Each group saves separately." />
      <Tabs value={tab} onValueChange={(v) => router.replace(v === "audio" ? "/settings/server" : `/settings/server?tab=${v}`, { scroll: false })} className="min-w-0 gap-5">
        <TabsList className="scrollbar-thin h-9 w-full justify-start overflow-x-auto overflow-y-hidden sm:w-fit">
          <TabsTrigger value="audio" className="flex-none">Audio</TabsTrigger>
          <TabsTrigger value="library" className="flex-none">Library</TabsTrigger>
          <TabsTrigger value="background" className="flex-none">Background</TabsTrigger>
          <TabsTrigger value="accounts" className="flex-none">Accounts</TabsTrigger>
          <TabsTrigger value="matching" className="flex-none">Matching</TabsTrigger>
          <TabsTrigger value="subsonic" className="flex-none">Subsonic apps</TabsTrigger>
        </TabsList>
        <TabsContent value="audio">
          <GroupForm
            group="audio"
            title="Audio"
            description="Format preferences, default streaming quality and transcoding."
            validate={validateAudioSettings}
            Fields={AudioSettingsFields}
          />
        </TabsContent>
        <TabsContent value="library">
          <GroupForm
            group="library"
            title="Library"
            description="How acquired music is organised, what scans skip, and where metadata comes from."
            validate={validateLibrarySettings}
            Fields={LibrarySettingsFields}
          />
        </TabsContent>
        <TabsContent value="background">
          <GroupForm
            group="background"
            title="Background processing"
            description="Schedules for scans, metadata refresh and maintenance."
            validate={(value) => validateBackgroundSettings(value, max)}
            Fields={BackgroundSettingsFields}
          />
        </TabsContent>
        <TabsContent value="matching">
          <GroupForm
            group="matching"
            title="Import matching"
            description="How confident Sonara must be before linking an imported track to one in your library."
            validate={validateMatchingSettings}
            Fields={MatchingSettingsFields}
          />
        </TabsContent>
        <TabsContent value="accounts">
          <GroupForm group="accounts" title="Accounts" description="Who can create an account on this server." Fields={AccountSettingsFields} />
        </TabsContent>
        <TabsContent value="subsonic">
          <div className="grid gap-5">
            <GroupForm
              group="subsonic"
              title="Subsonic apps"
              description="Apps that speak the Subsonic or OpenSubsonic API (those made for Subsonic, Airsonic or Navidrome) can play the library. Changes apply within seconds."
              Fields={SubsonicSettingsFields}
            />
            <SubsonicCredentialsAdmin />
          </div>
        </TabsContent>
      </Tabs>
    </div>
  );
}

export default function ServerSettingsPage() {
  return (
    <RequirePermission permission="system.manage">
      <Suspense fallback={null}>
        <ServerSettings />
      </Suspense>
    </RequirePermission>
  );
}

"use client";

import { KeyRound } from "lucide-react";
import { Button } from "@/components/ui/button";
import { SwitchRow } from "@/components/ui/form-field";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { PageIntro, SettingsSection } from "./settings-section";
import { useSettingsGroup } from "./use-settings-group";

function LyricsForm() {
  const settings = useSettingsGroup("lyrics");
  const v = settings.value;
  return (
    <form
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        void settings.save();
      }}
    >
      <SettingsSection
        title="Sources"
        description="Lyrics from your files’ tags and .lrc files next to them are always used. LRCLIB is a free online lyrics database; only the title, artist, album and length are sent."
        footer={
          v && (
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
          <Skeleton className="h-40" />
        ) : settings.query.isError ? (
          <ErrorState error={settings.query.error} title="Couldn’t load lyrics settings" onRetry={() => void settings.query.refetch()} />
        ) : (
          v && (
            <div className="grid">
              <SwitchRow
                className="pt-0"
                title="Look lyrics up on LRCLIB"
                description="When a track has no synced lyrics, ask lrclib.net (free, no account). Turn off to keep Sonara from contacting it."
                control={(p) => <Switch {...p} checked={v.lrclib_enabled} onCheckedChange={(lrclib_enabled) => settings.setDraft((c) => ({ ...c, lrclib_enabled }))} />}
              />
              <SwitchRow
                title="Look up in the background"
                description="Work through the library every 15 minutes instead of only when someone opens a track’s lyrics."
                disabled={!v.lrclib_enabled}
                control={(p) => (
                  <Switch {...p} checked={v.prefetch} disabled={!v.lrclib_enabled} onCheckedChange={(prefetch) => settings.setDraft((c) => ({ ...c, prefetch }))} />
                )}
              />
              <SwitchRow
                title="Save .lrc files next to the audio"
                description="Also write fetched synced lyrics as an .lrc file beside the track, in managed library folders only. Existing files are never overwritten."
                control={(p) => <Switch {...p} checked={v.write_sidecar} onCheckedChange={(write_sidecar) => settings.setDraft((c) => ({ ...c, write_sidecar }))} />}
              />
              <SwitchRow
                className="pb-0"
                title="Let people share lyrics with LRCLIB"
                description="People allowed to share lyrics (a role permission) can publish lyrics they synced or that came with their files to lrclib.net, and report wrong ones. LRCLIB is public and keeps everything published: it can’t be taken back. Only the song’s title, artist, album and length go with the lyrics, never who shared them."
                disabled={!v.lrclib_enabled}
                control={(p) => (
                  <Switch {...p} checked={v.sharing} disabled={!v.lrclib_enabled} onCheckedChange={(sharing) => settings.setDraft((c) => ({ ...c, sharing }))} />
                )}
              />
            </div>
          )
        )}
      </SettingsSection>
    </form>
  );
}

export function LyricsSettingsPage() {
  const user = useCurrentUser();
  if (!hasPermission(user, "metadata.edit") && !hasPermission(user, "system.manage")) {
    return <EmptyState icon={KeyRound} title="You don’t have access to this page" description="Lyrics settings are for people who edit metadata or manage the server." />;
  }
  return (
    <div className="grid min-w-0 gap-6">
      <PageIntro title="Lyrics" description="Lyrics are stored in Sonara, so they keep working offline. Editors can add, edit and time them from the lyrics panel." />
      <LyricsForm />
    </div>
  );
}

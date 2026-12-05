"use client";

import { SettingsSection } from "@/components/settings/settings-section";
import { LyricsDisplayFields } from "@/components/settings/lyrics-display-fields";
import { SoundSettings } from "@/components/settings/sound-settings";
import { StreamingQualityForm } from "@/components/settings/streaming-quality";
import { PlaybackModeForm } from "@/components/settings/playback-mode";
import { OfflineSettingsSection } from "@/components/offline/offline";
import { StreamCacheSettings } from "@/components/offline/stream-cache-settings";
import { VersionPreferencesSection } from "@/components/versions/version-settings";
import { useSavePreferences } from "@/components/settings/use-preferences";
import { Skeleton } from "@/components/ui/skeleton";

export default function PlaybackSettingsPage() {
  const { preferences } = useSavePreferences();
  if (!preferences) return <Skeleton className="h-96 rounded-2xl" />;
  return (
    <div className="grid min-w-0 gap-6">
      <PlaybackModeForm preferences={preferences} />
      <StreamingQualityForm preferences={preferences} />
      <SoundSettings />
      <SettingsSection title="Lyrics" description="Where the lyrics button opens lyrics, and how the full lyrics view looks. These are yours: nobody else sees them.">
        <LyricsDisplayFields />
      </SettingsSection>
      <VersionPreferencesSection />
      <SettingsSection title="Offline listening" description="Keep albums and playlists on this device to play them without a connection. Turn on “Available offline” on an album, playlist or Liked Songs.">
        <OfflineSettingsSection />
      </SettingsSection>
      <StreamCacheSettings />
    </div>
  );
}

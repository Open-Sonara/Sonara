"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Suspense } from "react";
import { ActivityFeed } from "@/components/watch/center/activity";
import { CenterIntro } from "@/components/watch/center/shared";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function ActivityPage() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const pick = (key: string) => {
    const value = params.get(key);
    return value && UUID.test(value) ? value : null;
  };
  const fixed = { artist_id: pick("artist_id"), musicbrainz_artist_id: pick("musicbrainz_artist_id"), release_group_id: pick("release_group_id") };
  return (
    <div className="grid min-w-0 gap-4">
      <CenterIntro title="Activity" description="What you did in Watch and what changed in the catalog about the artists and releases you follow or monitor, newest first. Only you see your activity." />
      <ActivityFeed fixed={fixed} onClearFixed={() => router.replace(pathname)} />
    </div>
  );
}

export default function Page() {
  return (
    <Suspense fallback={null}>
      <ActivityPage />
    </Suspense>
  );
}

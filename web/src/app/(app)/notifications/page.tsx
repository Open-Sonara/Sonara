"use client";

import { PageHeader } from "@/components/layout/page-header";
import { NotificationList } from "@/components/notifications/notification-center";

export default function NotificationsPage() {
  return (
    <div className="grid min-w-0 max-w-3xl gap-2 pt-4">
      <PageHeader title="Notifications" description="Playlists shared with you, changes collaborators make to yours, and other updates from this server." />
      <NotificationList />
    </div>
  );
}
